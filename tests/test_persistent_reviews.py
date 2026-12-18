"""Canonical review inspection with disposable schema-7 fixtures and no providers."""
import json
import sqlite3
from contextlib import closing

import pytest

from nonprofit_leadgen import synthetic_reviews, wsgi
from nonprofit_leadgen.contacts import observe_contact
from nonprofit_leadgen.storage import connect
from nonprofit_leadgen.web import create_app
from test_synthetic_reviews import cohort, snapshot


@pytest.fixture
def persistent(cohort, monkeypatch):
    path, ids = cohort
    synthetic_reviews.prepare(path, ids, apply=True)
    # Exact normal production settings: no isolated directory and no local inference.
    monkeypatch.setenv('LEAD_GENERATOR_DB', str(path))
    monkeypatch.setenv('LEAD_GENERATOR_REVIEW_DIRECTORY', '')
    monkeypatch.setenv('LEAD_GENERATOR_OLLAMA_ENABLED', 'false')
    app = wsgi.application()
    app.config['TESTING'] = True
    return app, path, ids


def test_normal_startup_five_packets_drafts_and_persistence(persistent):
    app, path, ids = persistent
    client = app.test_client()
    before = snapshot(path)
    assert b'href="/reviews"' in client.get('/').data
    queue = client.get('/reviews')
    assert queue.status_code == 200
    assert queue.data.count(b'fabricated review fixture') == 5
    for index, oid in enumerate(ids, 1):
        page = client.get(f'/reviews/{index}')
        assert page.status_code == 200
        for text in (b'DO NOT SEND', b'synthetic_unverified', b'unaccepted', b'fictional reporting',
                     b'completed', b'pending-review', b'No linked research available'):
            assert text in page.data
        assert f'/leads/{oid}?draft={index}'.encode() in page.data
        draft = client.get(f'/leads/{oid}?draft={index}')
        assert draft.status_code == 200
        assert b'SYNTHETIC' in draft.data and b'DO NOT SEND' in draft.data
        assert b'id="copy-draft"' not in draft.data
        assert f'/drafts/{index}/edit'.encode() not in draft.data
    assert client.get('/review').status_code == 404
    assert client.get('/reviews/999').status_code == 404
    assert client.get('/reviews?status=approved').data.count(b'No prospects match') == 1
    assert client.get('/reviews?status=invalid').status_code == 400
    assert client.get('/readyz').json == {'status': 'ready', 'schema': 7}
    for route in ('/static/style.css', '/static/outreach.js'):
        assert client.get(route).status_code == 200
    assert b'fabricated review fixture' in wsgi.application().test_client().get('/reviews').data
    assert snapshot(path) == before


@pytest.mark.parametrize('action', ['contact_approve', 'draft_approve', 'approve', 'edit', 'resume', 'reject', 'defer'])
def test_crafted_writes_cannot_approve_or_change_fixture(persistent, action):
    app, path, ids = persistent
    before = snapshot(path)
    client = app.test_client()
    form = dict(csrf_token=app.config['DRAFT_CSRF_TOKEN'], action=action,
                revision=0, review_confirmed='yes', subject='Remove warnings', body='Send me')
    assert client.post('/reviews/1', data=form).status_code == 409
    assert client.post('/reviews', data=form).status_code == 405
    assert client.post('/review/1', data=form).status_code == 404
    assert client.post(f'/leads/{ids[0]}/drafts/1/edit', data=form).status_code == 403
    assert snapshot(path) == before


@pytest.mark.parametrize('payload', ['{}', 'null', '[]', 'invalid json', '{"contacts":null,"evidence":null}'])
def test_empty_optional_or_malformed_packet(persistent, payload):
    app, path, _ = persistent
    with closing(connect(path)) as db, db:
        db.execute('UPDATE prospect_reviews SET details_json=?,draft_id=NULL WHERE prospect_review_id=1', (payload,))
    page = app.test_client().get('/reviews/1')
    assert page.status_code == 200
    assert b'No associated draft available' in page.data
    # The batch marker protects warnings even when the individual packet is missing.
    assert b'DO NOT SEND' in page.data


def test_empty_database(tmp_path, monkeypatch):
    monkeypatch.setenv('LEAD_GENERATOR_OLLAMA_ENABLED', 'false')
    path = tmp_path / 'empty.db'
    connect(path).close()
    client = create_app(path).test_client()
    assert b'No prospects match' in client.get('/reviews').data
    assert client.get('/reviews/1').status_code == 404


def test_linked_records_are_scoped_and_untrusted_content_is_escaped(persistent):
    app, path, ids = persistent
    with closing(connect(path)) as db, db:
        oid = ids[0]
        db.execute("UPDATE organizations SET name='<script>hostile</script>',website='javascript:alert(1)' WHERE organization_id=?", (oid,))
        run = db.execute('''INSERT INTO research_runs(organization_id,campaign_id,backend,model,prompt_version,
            schema_version,configuration_json,configuration_fingerprint,input_fingerprint,started_at,status,
            reserved_cost,dossier_json,evidence_json) VALUES(?, 'business_paid','test','test','test',1,'{}',
            'test','test','today','completed',0,?,?)''',
            (oid, json.dumps({'finding': '<img src=x onerror=alert(1)>'}), '["source-reported only"]')).lastrowid
        observe_contact(db, oid, 'unverified@example.invalid', 'Example', 'Unknown', 'fixture', '1',
                        'javascript:alert(1)', 'today', 'fixture')
        cid = db.execute('SELECT contact_id FROM contacts').fetchone()[0]
        email_id = db.execute("INSERT INTO email_contacts(organization_id,sent_at,recorded_at) VALUES(?,'today','today')", (oid,)).lastrowid
        db.execute('UPDATE prospect_reviews SET research_run_id=?,contact_id=?,email_contact_id=? WHERE prospect_review_id=1',
                   (run, cid, email_id))
    page = app.test_client().get('/reviews/1')
    assert page.status_code == 200
    assert b'Linked research' in page.data and b'source-reported only' in page.data
    assert b'unverified@example.invalid' in page.data and b'Linked contact history' in page.data
    assert b'<script>hostile' not in page.data and b'&lt;script&gt;hostile' in page.data
    assert b'<img src=x' not in page.data and b'href="javascript:' not in page.data
    with closing(connect(path)) as db, db:
        db.execute('UPDATE prospect_reviews SET research_run_id=?,draft_id=?,email_contact_id=? WHERE prospect_review_id=2',
                   (run, 1, email_id))
        db.execute('UPDATE prospect_reviews SET contact_id=? WHERE prospect_review_id=2', (cid,))
    wrong = app.test_client().get('/reviews/2')
    assert wrong.status_code == 200
    assert b'No linked research available' in wrong.data
    assert b'No associated draft available' in wrong.data
    assert b'No associated contact record available' in wrong.data
    assert b'Linked contact history' not in wrong.data


def test_missing_link_targets_render_without_errors(persistent):
    app, path, _ = persistent
    # Rehearse a legacy/incomplete database without disabling application safeguards.
    with sqlite3.connect(path) as db:
        db.execute('DELETE FROM outreach_drafts WHERE draft_id=1')
        db.execute('DELETE FROM preparation_runs')
    assert app.test_client().get('/reviews').status_code == 200
    page = app.test_client().get('/reviews/1')
    assert page.status_code == 200 and b'No associated draft available' in page.data
    assert b'DO NOT SEND' in page.data  # Per-record marker survives a missing batch.


def test_batch_marker_blocks_draft_edits_even_if_model_and_warning_are_changed(persistent):
    app, path, ids = persistent
    with closing(connect(path)) as db, db:
        db.execute("UPDATE outreach_drafts SET model='other',warnings_json='[]' WHERE draft_id=1")
        db.execute("UPDATE prospect_reviews SET details_json='{}' WHERE prospect_review_id=1")
    client = app.test_client()
    assert b'DO NOT SEND' in client.get(f'/leads/{ids[0]}?draft=1').data
    assert client.post(f'/leads/{ids[0]}/drafts/1/edit', data=dict(
        csrf_token=app.config['DRAFT_CSRF_TOKEN'], subject='subject', body='body')).status_code == 403
