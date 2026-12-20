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
    # Publish the claimed identity as well as the service/channel. The old fixture
    # supplied no identity block and accidentally exercised an invalid citation.
    app.config['PREPARATION_DEPENDENCIES']['documents'][0]['excerpts'][0] += (
        ' Production fixture 0 and Production fixture 1 https://example.org')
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


@pytest.mark.parametrize('published', ['2023-04', '2023', '', '2026-11-01', '2027-01'])
def test_publication_precision_continues_normal_preparation(production, published):
    from test_research import response
    from nonprofit_leadgen.research_openrouter import parse_response
    app, path, ids, backend, transport = production
    original = backend.research.side_effect
    retained = []
    def partial_date(identity, settings):
        data = original(identity, settings).dossier
        data['evidence'][0]['published_at'] = published
        data['recent_activity'] = [dict(text='Published announcement', kind='source_reported', evidence_ids=['e1'])]
        body = response(data)
        retained.append(body['output'][0]['content'][0]['text'])
        result = parse_response(body)
        result.metrics['retry_count'] = 0
        return result
    backend.research.side_effect = partial_date
    assert start(app, ids[0]).status_code == 303
    row, saved = packet(path)
    assert row['draft_id'] and set(saved['stages']) == {'research', 'verification', 'contacts', 'opportunities', 'outreach'}
    assert backend.research.call_count == 1 and transport.posts
    recent = next(r for r in saved['stages']['verification']['receipts'] if r['target']['category'] == 'recent_activity')
    assert recent['status'] != 'supported'  # Dossier dates cannot date the undated source excerpt.
    with closing(connect(path)) as db:
        research = db.execute('SELECT * FROM research_runs WHERE run_id=?', (row['research_run_id'],)).fetchone()
        assert research['status'] == 'completed'
        assert json.loads(research['dossier_json'])['evidence'][0]['published_at'] == published
        assert json.loads(research['evidence_json'])[0]['published_at'] == published
        assert json.loads(research['diagnostics_json'])['output_text'] == retained[0]
        assert json.loads(research['citations_json'])
        assert not db.execute('SELECT 1 FROM contacts').fetchone()
    assert app.test_client().get('/reviews/1/copy').status_code == 409


def test_explicit_subsequent_attempt_reuses_research_and_retains_all_results(production):
    app, path, ids, backend, transport = production
    assert start(app, ids[0]).status_code == 303
    before = packet(path)[1]['payload']
    response = start(app, ids[0])  # stale POST is not another paid attempt
    assert response.status_code == 409
    assert b'preparation_changed_reload_before_starting' in response.data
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
    response = start(app, 'foreign')
    assert response.status_code == 409 and b'organization not in campaign' in response.data
    directory = path.parent / (path.name + '.preparation')
    directory.mkdir(exist_ok=True)
    with open(directory / 'lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        response = start(app, ids[0])
        assert response.status_code == 409 and b'preparation_busy' in response.data
    backend.research.assert_not_called()


def test_invalid_settings_and_request_do_not_dispatch(production):
    app, path, ids, backend, transport = production
    app.config['PREPARATION_DEPENDENCIES']['research_settings'] = replace(SETTINGS, model='invalid')
    response = start(app, ids[0])
    assert response.status_code == 409 and b'invalid_preparation_settings' in response.data
    response = start(app, ids[0], latest='not-an-integer')
    assert response.status_code == 409 and b'invalid_preparation_request' in response.data
    backend.research.assert_not_called()
    assert not transport.posts
    with closing(connect(path)) as db:
        assert not db.execute('SELECT 1 FROM preparation_runs').fetchone()


@pytest.mark.parametrize('error,code', [
    (ValueError, 'preparation_start_failed'),
    (TypeError, 'preparation_start_failed'),
    (PermissionError, 'preparation_storage_unavailable'),
])
def test_start_diagnostics_never_expose_exception_content(production, monkeypatch, caplog, error, code):
    app, _, ids, backend, transport = production
    secret = '<script>private-key-and-local-path</script>'
    def fail(*args, **kwargs):
        raise error(secret)
    monkeypatch.setattr(p, 'execute', fail)
    response = start(app, ids[0])
    assert response.status_code == 409 and code.encode() in response.data
    assert code in caplog.text
    assert secret not in response.get_data(as_text=True) + caplog.text
    backend.research.assert_not_called()
    assert not transport.posts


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
    response = start(app, ids[0])
    assert response.status_code == 409
    assert b'missing_or_invalid_openrouter_key' in response.data
    assert b'OPENROUTER_API_KEY' in response.data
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
    response = start(app, ids[1])
    assert response.status_code == 409
    assert b'preparation_accounting_hold' in response.data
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


def reconcile_action(app, rid=1, revision=0):
    return app.test_client().post(f'/reviews/{rid}/reconcile', data=dict(
        csrf_token=app.config['DRAFT_CSRF_TOKEN'], revision=revision, review_confirmed='yes'))


@pytest.mark.parametrize('status', [400, 401, 402, 403, 404, 422, 429])
def test_uncharged_api_rejection_allows_intentional_recovery(production, status):
    from nonprofit_leadgen.research_openrouter import OpenRouterBackend
    from test_research import mocked_session
    app, path, ids, backend, transport = production
    session = mocked_session(status=status)
    app.config['PREPARATION_DEPENDENCIES']['completion_transport'] = OpenRouterBackend(session)
    assert start(app, ids[0]).status_code == 303
    assert session.request.call_count == 1  # No catalog call, automatic retry or later claim dispatch.
    saved = packet(path)[1]
    assert {k: saved['failure'][k] for k in ('stage', 'code', 'systemic')} == dict(stage='verification', code=f'provider_http_{status}', systemic=False)
    assert saved['payload']['incomplete_stages']
    assert saved['stages']['verification']['receipt_path'] == saved['failure']['receipt_path']
    assert f'provider_http_{status}'.encode() in app.test_client().get('/reviews/1').data
    with closing(connect(path)) as db:
        assert p.reconcile(db) == .03  # Completed research only; no invented completion charge.
    app.config['PREPARATION_DEPENDENCIES']['completion_transport'] = transport
    assert start(app, ids[0], 1).status_code == 303
    assert packet(path, 2)[1]['payload']
    assert packet(path, 2)[1]['stages']['research']['reused']
    assert backend.research.call_count == 1
    assert packet(path)[1] == saved  # Original failure and its review findings remain unchanged.


def test_legacy_preflight_hold_recovery_rechecks_accounting_and_reuses_research(production, monkeypatch):
    from nonprofit_leadgen import verification as v
    app, path, ids, backend, transport = production
    original = p.OpenRouterVerifier.verify
    def old_preflight(*args):
        raise v.SemanticFailure('model_capabilities_or_pricing_changed', systemic=True)
    monkeypatch.setattr(p.OpenRouterVerifier, 'verify', old_preflight)
    start(app, ids[0])
    saved = packet(path)[1]
    assert saved['failure']['code'] == 'model_capabilities_or_pricing_changed'
    assert saved['failure']['systemic'] and not transport.posts
    with closing(connect(path)) as db:
        from pathlib import Path
        journal = Path(p.journals(db)[0])
        assert not list(journal.glob('*-reserved.json'))
        assert not list(journal.glob('*-settled.json'))
        assert p.reconcile(db) == .03
    response = start(app, ids[1])
    assert response.status_code == 409
    assert b'unresolved_preparation_requires_recovery' in response.data
    assert b'Reconcile and close stopped attempt' in response.data
    assert reconcile_action(app, revision=1).status_code == 409  # Stale review is never recovery.
    assert reconcile_action(app).status_code == 303
    assert saved['stages'] == packet(path)[1]['stages']
    assert not transport.posts and backend.research.call_count == 1
    monkeypatch.setattr(p.OpenRouterVerifier, 'verify', original)
    assert start(app, ids[0], 1).status_code == 303
    assert packet(path, 2)[1]['payload'] and packet(path, 2)[1]['stages']['research']['reused']
    assert backend.research.call_count == 1


@pytest.mark.parametrize('status', [500, 502])
def test_uncertain_http_charge_keeps_recovery_hold(production, status):
    from nonprofit_leadgen.research_openrouter import OpenRouterBackend
    from test_research import mocked_session
    app, path, ids, _, _ = production
    session = mocked_session(status=status)
    app.config['PREPARATION_DEPENDENCIES']['completion_transport'] = OpenRouterBackend(session)
    start(app, ids[0])
    assert packet(path)[1]['failure']['systemic']
    assert session.request.call_count == 1
    assert reconcile_action(app).status_code == 409
    assert start(app, ids[1]).status_code == 409


def test_azure_routing_normal_research_verification_opportunities_and_draft(production):
    from nonprofit_leadgen.research_openrouter import OpenRouterBackend
    from test_research import mocked_session, chat_response
    app, path, ids, backend, _ = production
    dependencies = app.config['PREPARATION_DEPENDENCIES']
    # Existing simulated research supplies the organization-specific dossier.
    with closing(connect(path)) as db:
        identity = p.research.prepare_input(db, ids[0])
    result = backend.research(identity, dependencies['research_settings'])
    body = chat_response(result.dossier)
    body['provider'] = 'Azure'
    session = mocked_session(body)
    dependencies['research_backend'] = OpenRouterBackend(session)
    class AzureTransport(Transport):
        def _request(self, method, route, key, settings, payload=None):
            assert method == 'POST'  # Azure/max_completion_tokens catalog is never a gate.
            assert payload['provider'] == dict(data_collection='deny', zdr=True)
            assert not {'tools', 'plugins', 'tool_choice'} & payload.keys()
            body, retries = super()._request(method, route, key, settings, payload)
            body['provider'] = 'Azure'
            return body, retries
    transport = AzureTransport()
    dependencies['completion_transport'] = transport
    assert start(app, ids[0]).status_code == 303
    row, saved = packet(path)
    assert row['draft_id'] and set(saved['stages']) == {'research', 'verification', 'contacts', 'opportunities', 'outreach'}
    assert session.request.call_count == 1 and len(transport.posts) >= 3
    assert session.request.call_args.kwargs['json']['provider'] == dict(data_collection='deny', zdr=True)
    with closing(connect(path)) as db:
        assert p.reconcile(db) > 0
        assert not db.execute('SELECT 1 FROM contacts').fetchone()
    assert app.test_client().get('/reviews/1/copy').status_code == 409


def test_settled_completion_exhaustion_is_not_a_financial_hold(production):
    app, path, ids, backend, transport = production
    class Exhausted(Transport):
        def _request(self, *args, **kwargs):
            body, retries = super()._request(*args, **kwargs)
            body['choices'][0]['finish_reason'] = 'length'
            return body, retries
    exhausted = Exhausted()
    app.config['PREPARATION_DEPENDENCIES']['completion_transport'] = exhausted
    start(app, ids[0])
    saved = packet(path)[1]
    assert {k: saved['failure'][k] for k in ('stage', 'code', 'systemic')} == dict(stage='verification', code='provider_incomplete', systemic=False)
    assert len(exhausted.posts) == 1
    with closing(connect(path)) as db:
        assert p.reconcile(db) == pytest.approx(.031)
    app.config['PREPARATION_DEPENDENCIES']['completion_transport'] = transport
    assert start(app, ids[0], 1).status_code == 303
    assert packet(path, 2)[1]['payload'] and backend.research.call_count == 1


@pytest.mark.parametrize('failure', ['uncharged', 'invalid_output', 'exhausted'])
def test_ordinary_research_failure_retains_accounting_and_allows_explicit_attempt(production, failure):
    from nonprofit_leadgen.research_openrouter import OpenRouterBackend
    from test_research import mocked_session, chat_response
    app, path, ids, backend, _ = production
    body = chat_response()
    body['choices'][0]['message']['content'] = '{invalid'
    if failure == 'exhausted':
        body['choices'][0]['finish_reason'] = 'length'
    session = mocked_session(body, status=400 if failure == 'uncharged' else 200)
    app.config['PREPARATION_DEPENDENCIES']['research_backend'] = OpenRouterBackend(session)
    start(app, ids[0])
    saved = packet(path)[1]
    assert saved['failure']['systemic'] is False
    assert saved['failure']['stage'] == 'research'
    assert saved['failure']['code'] == dict(uncharged='provider_http_400',
        invalid_output='invalid_provider_output', exhausted='provider_incomplete')[failure]
    with closing(connect(path)) as db:
        assert p.reconcile(db) == (0 if failure == 'uncharged' else .03)
    app.config['PREPARATION_DEPENDENCIES']['research_backend'] = backend
    assert start(app, ids[0], 1).status_code == 303
    assert packet(path, 2)[1]['payload']
    with closing(connect(path)) as db:
        assert db.execute('SELECT count(*) FROM research_runs').fetchone()[0] == 2
        assert db.execute('SELECT status FROM research_runs ORDER BY run_id LIMIT 1').fetchone()[0] == 'failed'


def test_unsupported_parameter_error_is_actionable_and_sanitized(production):
    from nonprofit_leadgen.research_openrouter import OpenRouterBackend
    from test_research import mocked_session
    app, path, ids, _, _ = production
    secret = 'PRIVATE-KEY-MUST-NOT-BE-RETAINED'
    session = mocked_session(dict(error=dict(code=400,
        message=f'Unsupported parameter reasoning for selected endpoint. Authorization: Bearer {secret}')), status=400)
    app.config['PREPARATION_DEPENDENCIES']['completion_transport'] = OpenRouterBackend(session)
    start(app, ids[0])
    assert packet(path)[1]['failure']['provider_error'] == 'unsupported_parameter'
    page = app.test_client().get('/reviews/1').data
    assert b'unsupported parameter' in page and secret.encode() not in page
    with closing(connect(path)) as db:
        from pathlib import Path
        assert p.reconcile(db) == .03
        assert all(secret not in f.read_text() for f in Path(p.journals(db)[0]).glob('*.json'))
    assert secret not in json.dumps(packet(path)[1])


def evidence_backend():
    """Distinct missing/partial claims beside a supported service and general channel."""
    from test_research import response
    from nonprofit_leadgen.research_openrouter import parse_response
    backend = research_backend()
    original = backend.research.side_effect
    def call(identity, settings):
        d = original(identity, settings).dossier
        for section, text in (
            ('observed_workflows', 'Published intake workflow with automated routing'),
            ('technology_indicators', 'Uses a proprietary reporting platform'),
            ('leadership', 'Absent Person — Director')):
            d[section] = [dict(text=text, kind='source_reported', evidence_ids=['e1'])]
        result = parse_response(response(d))
        result.metrics['retry_count'] = 0
        return result
    backend.research.side_effect = call
    return backend


def test_length_limited_verification_retains_subset_and_explicit_attempt_reuses_research(production):
    from pathlib import Path
    from nonprofit_leadgen import verification as v
    app, path, ids, _, good = production
    backend = evidence_backend()
    dependencies = app.config['PREPARATION_DEPENDENCIES']
    dependencies['research_backend'] = backend
    dependencies['documents'][0]['excerpts'][0] += ' Production fixture 0 https://example.org'
    class LengthLimited(Transport):
        def _request(self, *args, **kwargs):
            body, retries = super()._request(*args, **kwargs)
            body['provider'] = 'Azure'
            if len(self.posts) == 2:
                body['usage'].update(cost=.006335, prompt_tokens=1340, completion_tokens=3000)
                body['choices'][0].update(finish_reason='length', native_finish_reason='max_output_tokens')
                body['choices'][0]['message']['content'] = '{"results":['
            else:
                body['usage'].update(cost=.000750, prompt_tokens=784, completion_tokens=277)
            return body, retries
    exhausted = LengthLimited()
    dependencies['completion_transport'] = exhausted
    assert start(app, ids[0]).status_code == 303
    failed = packet(path)[1]
    assert {k: failed['failure'][k] for k in ('stage', 'code', 'systemic')} == dict(stage='verification', code='provider_incomplete', systemic=False)
    assert failed['payload']['identity_status'] == 'unverified'
    assert failed['payload']['incomplete_stages']
    assert failed['stages']['verification']['supported_factual_subset']['facts']
    assert app.test_client().get('/reviews/1').status_code == 200
    assert action(app, 1, 0, 'contact_approve', candidate_id='invented').status_code == 409
    assert len(exhausted.posts) == 2  # No retry or further semantic dispatch.
    with closing(connect(path)) as db:
        journal = Path(p.journals(db)[0])
        receipts = list(journal.parent.joinpath('verification').glob('*.json'))
        assert p.reconcile(db) == pytest.approx(.037085)
    assert len(receipts) == 1
    original_bytes = receipts[0].read_bytes()
    receipt = v.load_json(receipts[0])
    assert receipt['status'] == 'completed_with_gaps'
    assert receipt['supported_factual_subset']['facts']
    assert receipt['metrics']['semantic_assessed'] == 2
    assert receipt['metrics']['semantic_unassessed'] > 0
    assert receipt['metrics']['actual_cost'] == pytest.approx(.007085)
    failed_row = next(r for r in receipt['receipts'] if r['status'] == 'invalid_verification_output')
    metrics = failed_row['runtime']
    assert metrics['requested_output_tokens'] == 8000 and metrics['output_tokens'] == 3000
    assert metrics['provider'] == 'Azure'
    assert metrics['provider_completion']['native_finish_reason'] == 'max_output_tokens'
    assert metrics['reservation'] > metrics['actual_cost']
    assert all(not v.load_json(f)['stop'] for f in journal.glob('*-settled.json'))
    dependencies['completion_transport'] = good
    assert start(app, ids[0], 1).status_code == 303
    row, completed = packet(path, 2)
    assert row['draft_id'] and completed['stages']['research']['reused']
    assert backend.research.call_count == 1
    assert receipts[0].read_bytes() == original_bytes
    assert all(post['max_tokens'] == 8000 for post in exhausted.posts + good.posts)


def test_supported_subset_reaches_outreach_with_partial_unsupported_and_unassessed_gaps(production):
    app, path, ids, _, _ = production
    dependencies = app.config['PREPARATION_DEPENDENCIES']
    dependencies['research_backend'] = evidence_backend()
    class PartialEvidence(Transport):
        def _request(self, *args, **kwargs):
            body, retries = super()._request(*args, **kwargs)
            public = json.loads(self.posts[-1]['messages'][1]['content'].split('\n', 1)[1])
            if 'claims' in public:
                claim = public['claims'][0]
                answer = json.loads(body['choices'][0]['message']['content'])
                result = answer['results'][0]
                if 'observed_workflows' in claim['claim_path']:
                    result.update(status='partially_supported', explanation='Routing is not established.')
                if 'technology_indicators' in claim['claim_path']:
                    result.update(status='insufficient_evidence', citations=[], explanation='No platform evidence.')
                body['choices'][0]['message']['content'] = json.dumps(answer)
            return body, retries
    transport = PartialEvidence()
    dependencies['completion_transport'] = transport
    assert start(app, ids[0]).status_code == 303
    row, saved = packet(path)
    assert row['draft_id'] and saved['stages']['outreach']['status'] == 'draft_only'
    verification = saved['stages']['verification']
    assert verification['status'] == 'completed_with_gaps'
    receipts = {r['target']['claim_path']: r for r in verification['receipts']}
    assert receipts['observed_workflows[0]']['status'] == 'partially_supported'
    assert receipts['technology_indicators[0]']['status'] == 'insufficient_evidence'
    assert receipts['leadership[0]']['semantic_assessment'] == 'person_absent_from_retained_text'
    assert verification['metrics']['semantic_unassessed'] > 0
    facts = verification['supported_factual_subset']['facts']
    assert facts
    assert not {f['claim_path'] for f in facts} & {
        'observed_workflows[0]', 'technology_indicators[0]', 'leadership[0]'}
    for post in transport.posts:
        public = json.loads(post['messages'][1]['content'].split('\n', 1)[1])
        evidence = public.get('reviewed_evidence', public.get('evidence'))
        if evidence:
            assert evidence['claims']
            assert all(c['claim_id'] in {f['claim_id'] for f in facts} for c in evidence['claims'])
    assert app.test_client().get('/reviews/1/copy').status_code == 409


@pytest.mark.parametrize('problem', ['date', 'missing_field', 'duplicate_id', 'email', 'missing_evidence'])
def test_settled_dossier_rejection_isolated_and_diagnostic_visible(production, monkeypatch, problem):
    from nonprofit_leadgen import research_continuation as continuation
    from nonprofit_leadgen.research_openrouter import OpenRouterBackend
    from test_research import chat_response, mocked_session, dossier
    app, path, ids, backend, transport = production
    data = dossier()
    if problem == 'date':
        data['evidence'].append(dict(data['evidence'][0], id='e2', published_at='2023-13'))
    elif problem == 'missing_field':
        del data['services']
    elif problem == 'duplicate_id':
        data['evidence'] *= 2
    elif problem == 'email':
        data['professional_contacts'][0]['email'] = 'invalid@'
    else:
        data['services'][0]['evidence_ids'] = []
    body = chat_response(data)
    body['usage']['cost'] = .010574
    session = mocked_session(body)
    app.config['PREPARATION_DEPENDENCIES']['research_backend'] = OpenRouterBackend(session)
    # Accounting must use the original rejection, not replay historical validation.
    original_revalidate = continuation.revalidate
    monkeypatch.setattr(continuation, 'revalidate', lambda *a, **k: pytest.fail('replayed rejected output'))
    assert start(app, ids[0]).status_code == 303
    row, saved = packet(path)
    assert saved['failure']['systemic'] is False
    assert saved['failure']['code'] == 'dossier_validation_failed'
    error = saved['failure']['validation_errors'][0]
    assert error['code'] == dict(date='invalid_date', missing_field='missing_required_field',
        duplicate_id='duplicate_evidence_identifier', email='invalid_email', missing_evidence='missing_evidence')[problem]
    if problem == 'date':
        assert error['path'] == 'evidence[1].published_at'
    page = app.test_client().get('/reviews/1').data
    assert error['code'].encode() in page and error['path'].encode() in page
    assert not transport.posts and session.request.call_count == 1
    with closing(connect(path)) as db:
        original = dict(db.execute('SELECT * FROM research_runs').fetchone())
        assert original['status'] == 'incomplete' and original['dossier_json'] is None
        assert json.loads(original['diagnostics_json'])['output_text'] == body['choices'][0]['message']['content']
        assert json.loads(original['citations_json'])
        assert p.reconcile(db) == .010574
        assert db.execute('SELECT status FROM preparation_runs').fetchone()[0] == 'failed'
    # Browsing and stale starts never retry the paid failure.
    assert start(app, ids[0]).status_code == 409
    assert session.request.call_count == 1
    monkeypatch.setattr(continuation, 'revalidate', original_revalidate)
    app.config['PREPARATION_DEPENDENCIES']['research_backend'] = backend
    assert start(app, ids[1]).status_code == 303
    assert packet(path, 2)[0]['draft_id'] and backend.research.call_count == 1
    with closing(connect(path)) as db:
        assert dict(db.execute('SELECT * FROM research_runs WHERE run_id=?', (row['research_run_id'],)).fetchone()) == original
        assert p.reconcile(db) > .010574


@pytest.mark.parametrize('hold', ['unknown_cost', 'overrun', 'unsafe_url', 'restricted', 'systemic',
                                 'security', 'snapshot', 'database', 'auth', 'transport'])
def test_dossier_failure_does_not_clear_financial_or_systemic_holds(production, hold):
    from nonprofit_leadgen.research_openrouter import OpenRouterBackend
    from test_research import chat_response, mocked_session, dossier
    app, path, ids, _, transport = production
    data = dossier()
    data['evidence'][0]['published_at'] = '2023-13'
    if hold == 'unsafe_url':
        data['investigated_pages'][0]['url'] = 'http://127.0.0.1/'
    if hold == 'restricted':
        data['investigated_pages'][0]['url'] = 'https://www.yelp.com/biz/example'
    body = chat_response(data)
    if hold == 'unknown_cost': body['usage'].pop('cost')
    if hold == 'overrun': body['usage']['cost'] = .26
    session = mocked_session(body, status=401 if hold == 'auth' else 200)
    backend = OpenRouterBackend(session)
    original = backend.research
    def call(identity, settings):
        if hold == 'database': raise OSError('synthetic database failure')
        if hold == 'transport': raise p.research.ResearchError('provider_transport_error', uncertain=True)
        result = original(identity, settings)
        if hold in ('systemic', 'security'):
            result.diagnostics['systemic' if hold == 'systemic' else 'security_signal'] = True
        if hold == 'snapshot': result.diagnostics['output_text'] += ' '
        return result
    backend.research = call
    dependencies = app.config['PREPARATION_DEPENDENCIES']
    dependencies['research_backend'] = backend
    assert start(app, ids[0]).status_code == 303
    assert packet(path)[1]['failure']['systemic'] is True
    assert start(app, ids[1]).status_code == 409
    assert not transport.posts
