"""Normal application research-to-review, with simulated providers and disposable state."""
import json
from contextlib import closing
from dataclasses import replace

import pytest

from nonprofit_leadgen import preparation as p
from nonprofit_leadgen.storage import connect
from nonprofit_leadgen.web import create_app
from nonprofit_leadgen import wsgi
from test_pipeline import Transport, documents, research_backend
from test_qualification import add
from test_research import SETTINGS


@pytest.fixture
def production(tmp_path, monkeypatch):
    monkeypatch.setenv('OPENROUTER_API_KEY', 'synthetic-preparation-key')
    monkeypatch.setenv('LEAD_GENERATOR_OLLAMA_ENABLED', 'false')
    path = tmp_path / 'canonical.db'
    with closing(connect(path)) as db:
        ids = [add(db, name=f'Production fixture {i}', website='https://example.org') for i in range(2)]
        db.commit()
    backend, transport = research_backend(), Transport()
    monkeypatch.setenv('LEAD_GENERATOR_DB', str(path))
    monkeypatch.setenv('LEAD_GENERATOR_REVIEW_DIRECTORY', '')
    app = wsgi.application()
    app.config['PREPARATION_DEPENDENCIES'] = dict(research_settings=replace(SETTINGS, batch_budget=.5),
        research_backend=backend, completion_transport=transport, documents=documents(), acquire=False)
    return app, path, ids, backend, transport


def start(app, oid, latest=0):
    return app.test_client().post('/reviews/prepare', data=dict(csrf_token=app.config['DRAFT_CSRF_TOKEN'],
        organization_id=oid, campaign='business_paid', expected_attempt=latest))


def action(app, rid, revision, name, **extra):
    return app.test_client().post(f'/reviews/{rid}', data=dict(csrf_token=app.config['DRAFT_CSRF_TOKEN'],
        revision=revision, action=name, **extra))


def packet(path, rid=1):
    with closing(connect(path)) as db:
        row = dict(db.execute('SELECT * FROM prospect_reviews WHERE prospect_review_id=?', (rid,)).fetchone())
        return row, json.loads(row['details_json'])


def test_normal_end_to_end_review_edit_approve_copy_and_reopen(production):
    app, path, ids, backend, transport = production
    client = app.test_client()
    assert b'Start bounded preparation' in client.get('/reviews').data
    assert start(app, ids[0]).status_code == 303
    row, saved = packet(path)
    assert set(saved['stages']) == {'research', 'verification', 'contacts', 'opportunities', 'outreach'}
    assert row['research_run_id'] and row['draft_id']
    with closing(connect(path)) as db:
        assert db.execute('SELECT dossier_json FROM research_runs').fetchone()[0]
        assert not db.execute('SELECT 1 FROM contacts').fetchone()
    assert client.get('/reviews/1/copy').status_code == 409
    page = client.get('/reviews/1')
    assert page.status_code == 200 and b'Explicitly approve contact' in page.data
    posts = len(transport.posts)
    assert action(app, 1, 0, 'edit', subject='Human subject', body='Human saved body?').status_code == 303
    assert action(app, 1, 0, 'defer').status_code == 409
    cid = saved['payload']['contacts']['recommended_candidate_id']
    assert action(app, 1, 1, 'contact_approve', candidate_id=cid).status_code == 303
    assert action(app, 1, 2, 'draft_approve', review_confirmed='yes').status_code == 303
    assert b'Human saved body?' in client.get('/reviews/1/copy').data
    row, saved = packet(path)
    assert row['status'] == 'approved' and row['contact_id'] and len(saved['events']) == 3
    assert saved['payload']['outreach']['answer']['subject'] != 'Human subject'
    with closing(connect(path)) as db:
        assert db.execute('SELECT count(*) FROM contact_observations').fetchone()[0] == 1
        assert not db.execute('SELECT 1 FROM email_contacts').fetchone()
    assert b'Human saved body?' in create_app(path).test_client().get('/reviews/1/copy').data
    assert len(transport.posts) == posts and backend.research.call_count == 1
    assert action(app, 1, 3, 'edit', subject='Another edit', body='Another body?').status_code == 303
    assert client.get('/reviews/1/copy').status_code == 409
    assert packet(path)[0]['status'] == 'pending-review'


def test_explicit_subsequent_attempt_reuses_research_and_retains_all_results(production):
    app, path, ids, backend, transport = production
    assert start(app, ids[0]).status_code == 303
    before = packet(path)[1]['payload']
    assert start(app, ids[0]).status_code == 409  # stale POST is not another paid attempt
    assert start(app, ids[0], 1).status_code == 303
    assert backend.research.call_count == 1
    assert packet(path)[1]['payload'] == before
    assert packet(path, 2)[1]['stages']['research']['reused']
    assert start(app, ids[1]).status_code == 303
    with closing(connect(path)) as db:
        assert len(p.journals(db)) == 3
        assert p.reconcile(db) > 0


@pytest.mark.parametrize('mode', ['no_opportunity', 'abstain'])
def test_abstention_is_reviewable_and_can_be_deferred(production, mode):
    app, path, ids, _, _ = production
    app.config['PREPARATION_DEPENDENCIES']['completion_transport'] = Transport(mode)
    assert start(app, ids[0]).status_code == 303
    row, saved = packet(path)
    assert not row['draft_id'] and saved['payload']['outreach']['status'] == 'abstained'
    assert b'No editable accepted model draft' in app.test_client().get('/reviews/1').data
    assert action(app, 1, 0, 'defer').status_code == 303
    assert action(app, 1, 1, 'draft_approve', review_confirmed='yes').status_code == 409


def test_failure_retains_partial_results_and_stops_unknown_costs(production):
    app, path, ids, backend, _ = production
    app.config['PREPARATION_DEPENDENCIES']['completion_transport'] = Transport('unknown_cost')
    assert start(app, ids[0]).status_code == 303
    row, saved = packet(path)
    assert row['research_run_id'] and saved['failure']['systemic']
    assert saved['failure']['stage'] == 'verification'
    assert b'preparation_stopped' in app.test_client().get('/reviews/1').data or saved['failure']['code']
    assert start(app, ids[1]).status_code == 409
    assert backend.research.call_count == 1


def test_suppression_evidence_change_and_other_draft_edit_invalidate_copy(production):
    app, path, ids, _, _ = production
    start(app, ids[0])
    cid = packet(path)[1]['payload']['contacts']['recommended_candidate_id']
    action(app, 1, 0, 'contact_approve', candidate_id=cid)
    action(app, 1, 1, 'draft_approve', review_confirmed='yes')
    client = app.test_client()
    assert client.get('/reviews/1/copy').status_code == 200
    with closing(connect(path)) as db, db:
        db.execute("UPDATE outreach_drafts SET edited_body='Changed outside review' WHERE draft_id=1")
    assert client.get('/reviews/1/copy').status_code == 409
    # A current hold is enforced server-side, not only by disabled buttons.
    with closing(connect(path)) as db, db:
        db.execute("UPDATE organizations SET suppression_reason='Operator exclusion' WHERE organization_id=?", (ids[0],))
    assert action(app, 1, 2, 'contact_approve', candidate_id=cid).status_code == 409
    assert start(app, ids[0], 1).status_code == 409


def test_origin_csrf_eligibility_and_lock(production):
    import fcntl
    app, path, ids, backend, _ = production
    client = app.test_client()
    assert client.post('/reviews/prepare', data={}).status_code == 403
    assert start(app, 'foreign').status_code == 409
    directory = path.parent / (path.name + '.preparation')
    directory.mkdir(exist_ok=True)
    with open(directory / 'lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert start(app, ids[0]).status_code == 409
    backend.research.assert_not_called()


def test_budget_failure_is_retained_and_allows_intentional_attempt(production):
    app, path, ids, backend, _ = production
    app.config['PREPARATION_DEPENDENCIES']['research_settings'] = replace(SETTINGS, batch_budget=.03, request_budget=.03)
    assert start(app, ids[0]).status_code == 303
    row, saved = packet(path)
    assert 'preparation_budget_exhausted' in json.dumps(saved['stages']['verification'])
    assert saved['draft_status'] == 'deferred'
    assert not production[4].posts
    assert not row['draft_id']
    assert action(app, 1, 0, 'defer').status_code == 303
    app.config['PREPARATION_DEPENDENCIES']['research_settings'] = replace(SETTINGS, batch_budget=.5)
    assert start(app, ids[0], 1).status_code == 303
    assert packet(path, 2)[1]['payload']


def test_explicit_settled_recovery_without_paid_retry(production, monkeypatch):
    app, path, ids, backend, transport = production
    original = p.pipeline.stage_result
    monkeypatch.setattr(p.pipeline, 'stage_result', lambda *a, **kw: (_ for _ in ()).throw(OSError('local failure')))
    start(app, ids[0])
    assert packet(path)[1]['failure']['systemic']
    posts = len(transport.posts)
    assert start(app, ids[1]).status_code == 409
    client = app.test_client()
    assert client.post('/reviews/1/reconcile', data=dict(csrf_token=app.config['DRAFT_CSRF_TOKEN'], revision=0, review_confirmed='yes')).status_code == 303
    assert len(transport.posts) == posts and backend.research.call_count == 1
    monkeypatch.setattr(p.pipeline, 'stage_result', original)
    assert start(app, ids[0], 1).status_code == 303
    assert backend.research.call_count == 1


def test_unknown_charge_cannot_be_cleared_by_recovery(production):
    app, path, ids, _, _ = production
    app.config['PREPARATION_DEPENDENCIES']['completion_transport'] = Transport('unknown_cost')
    start(app, ids[0])
    assert app.test_client().post('/reviews/1/reconcile', data=dict(csrf_token=app.config['DRAFT_CSRF_TOKEN'], revision=0, review_confirmed='yes')).status_code == 409
    assert packet(path)[1].get('hold_closed_at') is None


def test_missing_credentials_never_create_a_preparation_intent(production, monkeypatch):
    app, path, ids, backend, _ = production
    monkeypatch.delenv('OPENROUTER_API_KEY')
    assert start(app, ids[0]).status_code == 409
    backend.research.assert_not_called()
    with closing(connect(path)) as db:
        assert not db.execute('SELECT 1 FROM preparation_runs').fetchone()


def test_removed_or_changed_billing_history_cannot_restart_spending(production):
    from pathlib import Path
    app, path, ids, backend, _ = production
    start(app, ids[0])
    with closing(connect(path)) as db:
        directory = Path(p.journals(db)[0])
    for f in directory.glob('*-settled.json'):
        f.unlink()
    for f in directory.glob('*-reserved.json'):
        f.unlink()
    assert start(app, ids[1]).status_code == 409
    assert backend.research.call_count == 1


def test_failed_completion_journals_are_fingerprinted(production):
    from pathlib import Path
    app, path, ids, backend, _ = production
    app.config['PREPARATION_DEPENDENCIES']['completion_transport'] = Transport('malformed')
    start(app, ids[0])
    assert packet(path)[1]['failure']['systemic'] is False
    with closing(connect(path)) as db:
        directory = Path(p.journals(db)[0])
        summary = json.loads(db.execute('SELECT summary_json FROM preparation_runs').fetchone()[0])
    settlements = sorted(directory.glob('*-settled.json'), key=lambda f: f.stat().st_mtime_ns)
    last = settlements[-1]
    assert str(last) in summary['journal_snapshots']
    last.with_name(last.name.replace('-settled.json', '-reserved.json')).unlink()
    last.unlink()
    assert start(app, ids[1]).status_code == 409
    assert backend.research.call_count == 1


def test_alternate_editor_cannot_change_an_approved_prepared_draft(production):
    app, path, ids, _, _ = production
    start(app, ids[0])
    cid = packet(path)[1]['payload']['contacts']['recommended_candidate_id']
    action(app, 1, 0, 'contact_approve', candidate_id=cid)
    action(app, 1, 1, 'draft_approve', review_confirmed='yes')
    response = app.test_client().post(f'/leads/{ids[0]}/drafts/1/edit', data=dict(
        csrf_token=app.config['DRAFT_CSRF_TOKEN'], subject='Bypass', body='Bypass body'))
    assert response.status_code == 303 and response.location == '/reviews/1'
    assert b'Bypass body' not in app.test_client().get('/reviews/1/copy').data



def test_running_partial_packet_does_not_accept_human_actions(production, monkeypatch):
    app, path, ids, _, _ = production
    original = p.pipeline.stage_result
    checked = []
    def during(*args, **kwargs):
        if args[1] == 'verification':
            assert action(app, 1, 0, 'defer', note='During preparation').status_code == 409
            assert action(app, 1, 0, 'reject').status_code == 409
            assert b'Defer prospect' not in app.test_client().get('/reviews/1').data
            checked.append(True)
        return original(*args, **kwargs)
    monkeypatch.setattr(p.pipeline, 'stage_result', during)
    assert start(app, ids[0]).status_code == 303 and checked
    assert packet(path)[1]['events'] == []
    assert action(app, 1, 0, 'defer', note='After preparation').status_code == 303
    assert len(packet(path)[1]['events']) == 1
