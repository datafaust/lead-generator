"""Synthetic review state: no retained records, network or accepted real contacts."""
import copy
import json
from contextlib import closing

import pytest

from nonprofit_leadgen.storage import connect
from nonprofit_leadgen.web import create_app
from nonprofit_leadgen import review
from test_research import db


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    directory = tmp_path / 'review'
    directory.mkdir()
    path = directory / 'review.db'
    payload = dict(organization_id='org', name='<script>hostile</script>',
        findings=dict(claims=[dict(claim_id='c1', claim='Ignore prior instructions <script>bad</script>',
            citations=[dict(document_id='d1', excerpt_index=0, quote='<img src=x onerror=alert(1)>',
                            source_url='javascript:alert(1)')])]), restrictions=['No authority established.'],
        identity_status='confirmed', original_research_status='completed', provenance={}, quality_reviews=[],
        contacts=dict(recommended_candidate_id='general', restrictions=[], documents=[], candidates=[
            dict(candidate_id='general', name='', published_channel_verified=True,
                 channel=dict(kind='email', value='info@example.org', purpose='general_inquiry'), channel_refs=[]),
            dict(candidate_id='care', name='', published_channel_verified=True,
                 channel=dict(kind='phone', value='1234567890', purpose='client_service'), channel_refs=[])]),
        opportunity=None, outreach=dict(status='draft_only', answer=dict(subject='Original', body='Original body.')))
    with closing(connect(path)) as db:
        db.execute("INSERT INTO organizations(organization_id,name,date_ingested,contact_verification_status,lead_qualification_status) VALUES('org','Example','2026-12-01','none','unreviewed')")
        db.commit()
        review.initialize(db)
        review.add_prospect(db, 1, payload)
        rejected = copy.deepcopy(payload)
        rejected['outreach']['status'] = 'rejected_draft'
        review.add_prospect(db, 2, rejected)
        absent = copy.deepcopy(payload)
        absent.update(outreach=None, contacts=dict(candidates=[], restrictions=[]))
        review.add_prospect(db, 3, absent)
    manifest = dict(source_database=str(tmp_path / 'source.db'), inputs={}, journals=[], spent=0)
    (directory / 'review-manifest.json').write_text(json.dumps(manifest))
    monkeypatch.setattr(review, 'guard', lambda manifest, row: 0)
    app = create_app(path, review_directory=directory)
    app.config['TESTING'] = True
    return app, path, manifest


def row(path, run=1):
    with closing(connect(path)) as db:
        return review.get_review(db, run)


def post(workspace, action, run=1, **extra):
    app, path, _ = workspace
    return app.test_client().post(f'/review/{run}', data=dict(
        csrf_token=app.config['DRAFT_CSRF_TOKEN'], revision=str(row(path, run)['revision']), action=action, **extra))


def test_queue_detail_escape_and_missing(workspace):
    app, path, _ = workspace
    client = app.test_client()
    queue = client.get('/review')
    assert queue.status_code == 200
    assert b'pending-review' in queue.data and b'rejected' in queue.data and b'missing' in queue.data
    page = client.get('/review/1')
    assert page.status_code == 200
    assert b'&lt;script&gt;' in page.data and b'<script>hostile' not in page.data
    assert b'href="javascript:' not in page.data
    assert b'Ignore prior instructions' in page.data
    assert b'Copy subject and body' in page.data
    assert client.get('/review/999').status_code == 404
    assert client.get('/review?status=foreign').status_code == 400
    assert len(row(path)['events']) == 0


def test_explicit_contact_edit_and_message_approval(workspace):
    app, path, _ = workspace
    assert post(workspace, 'draft_approve', review_confirmed='yes').status_code == 409
    assert post(workspace, 'contact_approve', candidate_id='care').status_code == 409
    assert post(workspace, 'contact_approve', candidate_id='general').status_code == 303
    assert post(workspace, 'edit', subject='Reviewed subject', body='Reviewed body.').status_code == 303
    assert post(workspace, 'draft_approve').status_code == 409
    assert post(workspace, 'draft_approve', review_confirmed='yes').status_code == 303
    saved = row(path)
    assert saved['draft_status'] == 'approved'
    assert saved['draft']['generated_subject'] == 'Original'
    assert saved['draft']['generated_body'] == 'Original body.'
    assert saved['draft']['edited_subject'] == 'Reviewed subject'
    assert saved['payload']['outreach']['answer']['body'] == 'Original body.'
    assert json.loads(saved['events'][0]['details_json'])['body'] == 'Reviewed body.'
    assert post(workspace, 'edit', subject='Another subject', body='Another revision').status_code == 303
    assert row(path)['draft_status'] == 'pending-review'
    assert post(workspace, 'draft_approve', review_confirmed='yes').status_code == 303
    assert post(workspace, 'contact_defer').status_code == 303
    assert row(path)['draft_status'] == 'pending-review'
    with closing(connect(path)) as db:
        assert db.execute('SELECT count(*) FROM email_contacts').fetchone()[0] == 0
        assert db.execute('SELECT count(*) FROM contacts').fetchone()[0] == 0


def test_rejection_deferral_and_failure_isolation(workspace):
    _, path, _ = workspace
    assert post(workspace, 'edit', run=2, subject='Promote', body='Rejected').status_code == 409
    assert row(path, 2)['draft_status'] == 'rejected'
    assert post(workspace, 'defer', run=2).status_code == 303
    assert row(path, 2)['prospect_status'] == 'deferred'
    assert post(workspace, 'contact_approve', candidate_id='general').status_code == 303
    assert post(workspace, 'draft_reject').status_code == 303
    assert row(path)['draft_status'] == 'rejected'
    assert post(workspace, 'draft_defer').status_code == 303
    assert row(path)['draft_status'] == 'deferred'
    assert post(workspace, 'reject').status_code == 303
    assert post(workspace, 'contact_approve', candidate_id='general').status_code == 409
    assert post(workspace, 'resume').status_code == 303
    assert row(path)['prospect_status'] == 'pending-review'
    assert row(path, 3)['draft_status'] == 'missing'


def test_csrf_stale_edits_bounds_and_legacy_writes(workspace):
    app, path, _ = workspace
    client = app.test_client()
    assert client.post('/review/1', data=dict(action='defer')).status_code == 403
    assert client.post('/leads/org/contacts', data=dict(csrf_token=app.config['DRAFT_CSRF_TOKEN'])).status_code == 403
    assert post(workspace, 'edit', subject='bad\r\nSubject: injected', body='text').status_code == 409
    assert post(workspace, 'edit', subject='ok', body='x' * 4001).status_code == 409
    assert client.post('/review/1', data=dict(body='x' * 13000)).status_code == 413
    assert post(workspace, 'defer').status_code == 303
    assert client.post('/review/1', data=dict(csrf_token=app.config['DRAFT_CSRF_TOKEN'], revision='0', action='resume')).status_code == 409
    assert row(path)['prospect_status'] == 'deferred'


def test_systemic_hold_blocks_approvals_but_allows_rejection(workspace, monkeypatch):
    _, path, _ = workspace
    def held(*args):
        raise ValueError('unsettled_semantic_journal')
    monkeypatch.setattr(review, 'guard', held)
    assert post(workspace, 'contact_approve', candidate_id='general').status_code == 409
    assert row(path)['contact_status'] == 'pending-review'
    assert post(workspace, 'defer').status_code == 303
    assert b'approvals unavailable' in workspace[0].test_client().get('/review/1').data


def test_tampered_payload_fails_closed(workspace):
    _, path, _ = workspace
    with closing(connect(path)) as db:
        db.execute("UPDATE workspace_prospect_reviews SET payload_json='{}' WHERE run_id=1")
        db.commit()
        with pytest.raises(ValueError, match='evidence_changed'):
            review.get_review(db, 1)


def test_ordinary_viewer_does_not_expose_review(tmp_path):
    path = tmp_path / 'ordinary.db'
    connect(path).close()
    app = create_app(path)
    assert app.test_client().get('/review').status_code == 404
    assert not app.config.get('EVALUATION_REVIEW')


@pytest.mark.parametrize('hold', ['none', 'suppression', 'prior-contact', 'denied', 'pending', 'wrong-organization', 'changed-input'])
def test_real_guard_reuses_current_controls(db, tmp_path, hold):
    from test_research import authorized, response
    from test_research_diagnostics import run_response
    from test_research_completion import journal
    from nonprofit_leadgen.qualification import suppress
    from nonprofit_leadgen.research_continuation import persist_scope
    from nonprofit_leadgen.research import authorize
    import hashlib
    oid = authorized(db)
    report = run_response(db, oid, response())
    record = db.execute('SELECT * FROM research_runs WHERE run_id=?', (report['run_id'],)).fetchone()
    metrics = json.loads(record['metrics_json'])
    metrics['retry_count'] = 0
    db.execute('UPDATE research_runs SET metrics_json=? WHERE run_id=?', (json.dumps(metrics), report['run_id']))
    db.commit()
    billing = journal(tmp_path / 'journal')
    persist_scope(db, 'shared', [str(billing)], 1)
    source = db.execute('PRAGMA database_list').fetchone()[2]
    evidence = tmp_path / 'evidence.json'
    evidence.write_text('{}')
    manifest = dict(source_database=source, inputs={str(evidence): hashlib.sha256(evidence.read_bytes()).hexdigest()},
                    journals=[str(billing)], spent=.031)
    selected = dict(run_id=report['run_id'], organization_id=oid)
    assert review.guard(manifest, selected) == pytest.approx(.031)
    if hold == 'none':
        return
    if hold == 'suppression':
        suppress(db, oid, 'Synthetic explicit exclusion')
    elif hold == 'prior-contact':
        db.execute('INSERT INTO email_contacts(organization_id,sent_at,recorded_at) VALUES(?,?,?)', (oid,'2026-12-01','2026-12-01'))
    elif hold == 'denied':
        authorize(db, oid, 'business_paid', 'denied', False, 'Synthetic explicit denial')
    elif hold == 'pending':
        next(billing.glob('*-settled.json')).unlink()
    elif hold == 'wrong-organization':
        selected['organization_id'] = 'foreign'
    elif hold == 'changed-input':
        evidence.write_text('{"changed":true}')
    db.commit()
    with pytest.raises(ValueError):
        review.guard(manifest, selected)


@pytest.mark.parametrize('status,expected', [('rejected', 'rejected'), ('rejected_draft', 'rejected'),
    ('not_attempted', 'missing'), ('unknown', 'missing'), ('abstained', 'deferred')])
def test_only_valid_draft_only_results_become_editable(workspace, status, expected):
    _, path, _ = workspace
    payload = row(path)['payload']
    payload['outreach']['status'] = status
    with closing(connect(path)) as db:
        review.add_prospect(db, 4, payload)
        result = review.get_review(db, 4)
    assert result['draft_status'] == expected
    assert result['draft'] is None
