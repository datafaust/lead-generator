"""Offline normal-app research-only preparation and immutable quality comparison."""
import json
from contextlib import closing
from dataclasses import replace

import pytest

from nonprofit_leadgen import preparation as p
from nonprofit_leadgen.research_quality import export_run, benchmark_template, benchmark
from nonprofit_leadgen.storage import connect
from test_production_preparation import production, packet, action


def start(app, oid, latest=0, **extra):
    return app.test_client().post('/reviews/prepare', data=dict(
        csrf_token=app.config['DRAFT_CSRF_TOKEN'], organization_id=oid,
        campaign='business_paid', expected_attempt=latest, mode='research-only', **extra))


@pytest.mark.parametrize('version', ['organization-research-2', 'organization-research-3', 'organization-research-4', 'organization-research-5'])
def test_research_only_normal_path_reuse_export_and_approval_denial(production, monkeypatch, version):
    app, path, ids, backend, transport = production
    deps = app.config['PREPARATION_DEPENDENCIES']
    deps['research_settings'] = replace(deps['research_settings'], prompt_version=version)
    def forbidden(*a, **k):
        pytest.fail('downstream acquisition or verification dispatched')
    monkeypatch.setattr(p.pipeline, 'stage_result', forbidden)
    assert start(app, ids[0]).status_code == 303
    row, saved = packet(path)
    assert row['draft_id'] is None and row['contact_id'] is None
    assert set(saved['stages']) == {'research'}
    assert saved['payload']['identity_status'] == 'unverified'
    assert saved['skipped_stages']['verification'] == 'deliberately_skipped_research_only'
    assert not transport.posts
    client = app.test_client()
    assert b'Research only' in client.get('/reviews/1').data
    for operation in ('contact_approve', 'draft_approve', 'identity_confirm'):
        assert action(app, 1, 0, operation, candidate_id='invented').status_code == 409
    assert client.get('/reviews/1/copy').status_code == 409
    with closing(connect(path)) as db:
        before = dict(db.execute('SELECT * FROM research_runs').fetchone())
        prep = db.execute('SELECT * FROM preparation_runs').fetchone()
        assert prep['status'] == 'completed'
        assert json.loads(prep['settings_json'])['mode'] == 'research-only'
        assert json.loads(prep['summary_json'])['spent'] == .03
        assert not db.execute('SELECT 1 FROM contacts').fetchone()
    monkeypatch.delenv('OPENROUTER_API_KEY')
    for format in ('json', 'txt', 'benchmark'):
        response = client.get(f'/research/{row["research_run_id"]}/export/{format}')
        assert response.status_code == 200
        assert response.headers['Cache-Control'] == 'no-store'
    exported = client.get(f'/research/{row["research_run_id"]}/export/json').json
    assert exported['status'] == 'source_reported_unverified'
    assert exported['provenance']['model'] == before['model']
    assert before['prompt_version'] == version
    assert exported['provenance']['source_references']
    monkeypatch.setenv('OPENROUTER_API_KEY', 'synthetic-preparation-key')
    assert start(app, ids[0], 1).status_code == 303
    assert backend.research.call_count == 1
    with closing(connect(path)) as db:
        assert dict(db.execute('SELECT * FROM research_runs').fetchone()) == before
        assert p.reconcile(db) == .03
    assert packet(path, 2)[1]['stages']['research']['reused']


def test_separate_optional_exploration(production):
    app, path, ids, backend, transport = production
    assert start(app, ids[0], exploratory='yes').status_code == 303
    row, saved = packet(path)
    assert not saved.get('failure')
    assert set(saved['stages']) == {'research', 'exploratory_opportunities'}
    stage = saved['stages']['exploratory_opportunities']
    assert stage['status'] == 'unverified_exploration'
    assert not stage['accepted'] and not stage['outreach_eligible']
    assert len(transport.posts) == 1 and backend.research.call_count == 1
    assert row['draft_id'] is None
    assert b'Exploratory opportunities' in app.test_client().get('/reviews/1').data


def test_benchmark_is_bound_explicit_and_unknown_by_default(production):
    app, path, ids, _, _ = production
    start(app, ids[0])
    with closing(connect(path)) as db:
        artifact = export_run(db, packet(path)[0]['research_run_id'])
    assessment = benchmark_template(artifact)
    assessment.update(comparator='Independent human research', evaluator='Fixture evaluator',
                      reference_sources=['Local reference dossier'])
    result = benchmark(artifact, assessment)
    assert result['verification_false_positive_rate'] is None
    assert result['unsupported_claim_rate'] is None
    assessment['scores']['commercial_usefulness'] = 4
    assessment['counts'].update(assessed_claims=10, unsupported_claims=2,
        verification_true_positives=3, verification_false_positives=1,
        verification_true_negatives=4, verification_false_negatives=2)
    result = benchmark(artifact, assessment)
    assert result['unsupported_claim_rate'] == .2
    assert result['verification_false_positive_rate'] == .2
    assert result['verification_false_negative_rate'] == .4
    assessment['run_sha256'] = 'wrong'
    with pytest.raises(ValueError, match='artifact_mismatch'):
        benchmark(artifact, assessment)


@pytest.mark.parametrize('field,value', [('factual_accuracy', 6), ('contact_correctness', True)])
def test_invalid_benchmark_scores_rejected(production, field, value):
    app, path, ids, _, _ = production
    start(app, ids[0])
    with closing(connect(path)) as db:
        artifact = export_run(db, packet(path)[0]['research_run_id'])
    assessment = benchmark_template(artifact)
    assessment.update(comparator='ChatGPT', evaluator='Human')
    assessment['scores'][field] = value
    with pytest.raises(ValueError, match='invalid_benchmark_metric'):
        benchmark(artifact, assessment)


def test_existing_strict_run_reused_without_downstream_work(production):
    from test_production_preparation import start as strict_start
    app, path, ids, backend, transport = production
    assert strict_start(app, ids[0]).status_code == 303
    calls = len(transport.posts)
    with closing(connect(path)) as db:
        before = dict(db.execute('SELECT * FROM research_runs').fetchone())
    assert start(app, ids[0], 1).status_code == 303
    assert backend.research.call_count == 1 and len(transport.posts) == calls
    assert packet(path, 2)[1]['stages']['research']['reused']
    with closing(connect(path)) as db:
        assert dict(db.execute('SELECT * FROM research_runs').fetchone()) == before


def test_research_only_preserves_unknown_billing_hold(production):
    from nonprofit_leadgen.research_openrouter import OpenRouterBackend
    from test_research import mocked_session, chat_response
    app, path, ids, _, transport = production
    body = chat_response()
    body['usage'].pop('cost')
    app.config['PREPARATION_DEPENDENCIES']['research_backend'] = OpenRouterBackend(mocked_session(body))
    assert start(app, ids[0]).status_code == 303
    assert packet(path)[1]['failure']['systemic']
    assert not transport.posts
    assert start(app, ids[1]).status_code == 409


def test_default_mode_and_offline_cli_exports(production, monkeypatch, capsys, tmp_path):
    from nonprofit_leadgen.cli import main
    app, path, ids, _, transport = production
    monkeypatch.setenv('LEAD_GENERATOR_PREPARATION_MODE', 'research-only')
    from test_production_preparation import start as configured_start
    assert configured_start(app, ids[0]).status_code == 303
    assert packet(path)[1]['mode'] == 'research-only' and not transport.posts
    run = packet(path)[0]['research_run_id']
    monkeypatch.delenv('OPENROUTER_API_KEY')
    assert main(['--db', str(path), 'research-export', '--run', str(run), '--format', 'benchmark']) == 0
    template = json.loads(capsys.readouterr().out)
    template.update(comparator='ChatGPT reference', evaluator='Human evaluator')
    target = tmp_path / 'assessment.json'
    target.write_text(json.dumps(template))
    assert main(['--db', str(path), 'research-export', '--run', str(run), '--assessment', str(target)]) == 0
    assert json.loads(capsys.readouterr().out)['research']['run_id'] == run
    assert main(['--db', str(path), 'research-export', '--run', str(run), '--format', 'txt']) == 0
    assert 'SOURCE-REPORTED AND UNVERIFIED' in capsys.readouterr().out


def test_retained_review_can_choose_research_only(production):
    from test_production_preparation import start as strict_start
    app, path, ids, backend, transport = production
    assert strict_start(app, ids[0]).status_code == 303
    before = len(transport.posts)
    response = app.test_client().post('/reviews/1/revalidate', data=dict(
        csrf_token=app.config['DRAFT_CSRF_TOKEN'], revision=0, expected_attempt=1,
        reuse_confirmed='yes', mode='research-only'))
    assert response.status_code == 303
    saved = packet(path, 2)[1]
    assert not saved.get('failure')
    assert saved['revalidation']['promoted'] is False
    assert saved['payload']['identity_status'] == 'unverified'
    assert backend.research.call_count == 1 and len(transport.posts) == before


def test_exports_keep_hostile_text_as_data_and_reject_unsafe_urls(production):
    app, path, ids, backend, transport = production
    start(app, ids[0])
    run = packet(path)[0]['research_run_id']
    hostile = '<script>alert("untrusted")</script>'
    with closing(connect(path)) as db:
        dossier = json.loads(db.execute('SELECT dossier_json FROM research_runs WHERE run_id=?', (run,)).fetchone()[0])
        dossier['organization_summary']['text'] = hostile
        db.execute('UPDATE research_runs SET dossier_json=? WHERE run_id=?', (json.dumps(dossier), run))
        db.commit()
    client = app.test_client()
    response = client.get(f'/research/{run}/export/txt')
    assert response.status_code == 200 and response.mimetype == 'text/plain'
    assert response.headers['X-Content-Type-Options'] == 'nosniff'
    assert hostile.encode() in response.data
    page = client.get(f'/leads/{ids[0]}')
    assert page.status_code == 200 and b'<script>' not in page.data
    with closing(connect(path)) as db:
        dossier['evidence'][0]['url'] = 'http://127.0.0.1/private'
        db.execute('UPDATE research_runs SET dossier_json=? WHERE run_id=?', (json.dumps(dossier), run))
        db.commit()
    assert client.get(f'/research/{run}/export/json').status_code == 409
    assert backend.research.call_count == 1 and not transport.posts
