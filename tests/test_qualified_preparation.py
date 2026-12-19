"""Qualified canonical preparation and local human decisions; synthetic inputs only."""
import json
from contextlib import closing
from pathlib import Path

import pytest

from nonprofit_leadgen import preparation as p
from nonprofit_leadgen.storage import connect
from nonprofit_leadgen.web import create_app
from test_organization_name_variations import configure
from test_production_preparation import production, start, packet, action
from test_retained_preparation import reuse


def decide(app, revision, disposition='confirm', **extra):
    return action(app, 1, revision, 'identity_' + disposition, reviewer='Synthetic operator',
                  note='Acquired first-party and independent address evidence reviewed.', **extra)


@pytest.mark.parametrize('status', ['partially_supported', 'insufficient_evidence'])
def test_qualified_packet_and_all_decisions_use_retained_work(production, status):
    app, path, ids, backend, _ = production
    _, _, transport = configure(production, status=status)
    assert start(app, ids[0]).status_code == 303
    row, saved = packet(path)
    assert row['draft_id'] and saved['payload']['identity_status'] == 'provisional'
    assert set(saved['stages']) == {'research', 'verification', 'contacts', 'opportunities', 'outreach'}
    receipt = saved['stages']['verification']
    assert receipt['name_corroboration'] == dict(accepted=False, human_review_status='pending', provisional=True)
    assert receipt['supported_factual_subset']['facts']
    assert any(g['status'] == status for g in saved['payload']['findings']['information_gaps'])
    assert all('name-corroboration' not in c['claim_id'] for c in saved['payload']['findings']['claims'])
    assert any('Provisional organization' in r for r in saved['payload']['restrictions'])
    # Both downstream prompts receive the conditional identity qualification.
    downstream = [q for q in transport.posts if 'results' not in q['response_format']['json_schema']['schema']['properties']]
    assert len(downstream) == 2 and all('Provisional organization' in json.dumps(q) for q in downstream)
    page = app.test_client().get('/reviews/1')
    assert page.status_code == 200
    for text in (b'Confirm organization match', b'Reject organization match', b'Defer identity decision',
                 b'Partial and unsupported findings', b'provisional', b'info@example.org', b'Reporting question'):
        assert text in page.data
    cid = saved['payload']['contacts']['recommended_candidate_id']
    assert cid and not saved['payload']['contacts']['accepted']
    assert action(app, 1, 0, 'contact_approve', candidate_id=cid).status_code == 409
    assert action(app, 1, 0, 'draft_approve', review_confirmed='yes').status_code == 409
    assert app.test_client().get('/reviews/1/copy').status_code == 409
    assert decide(app, 0).status_code == 409  # Explicit context confirmation required.
    assert action(app, 1, 0, 'identity_confirm', identity_context_confirmed='yes').status_code == 409
    with closing(connect(path)) as db:
        original = dict(db.execute('SELECT * FROM research_runs').fetchone())
        spent = p.reconcile(db)
    posts = len(transport.posts)
    assert decide(app, 0, identity_context_confirmed='yes').status_code == 303
    assert decide(app, 0, identity_context_confirmed='yes').status_code == 409
    assert action(app, 1, 1, 'contact_approve', candidate_id=cid).status_code == 303
    assert action(app, 1, 2, 'draft_approve', review_confirmed='yes').status_code == 303
    assert app.test_client().get('/reviews/1/copy').status_code == 200
    # Later rejection revokes recipient acceptance and copying; resume cannot clear identity.
    assert decide(app, 3, 'reject').status_code == 303
    assert packet(path)[0]['contact_id'] is None
    assert packet(path)[1]['candidate_id'] is None
    assert action(app, 1, 4, 'resume').status_code == 303
    assert action(app, 1, 5, 'contact_approve', candidate_id=cid).status_code == 409
    assert action(app, 1, 5, 'draft_approve', review_confirmed='yes').status_code == 409
    assert decide(app, 5, 'defer').status_code == 303
    assert create_app(path).test_client().get('/reviews/1/copy').status_code == 409
    final = packet(path)[1]
    decisions = [json.loads(e['details_json']) for e in final['events'] if e['action'].startswith('identity_')]
    assert [d['adjudication']['disposition'] for d in decisions] == ['approved', 'rejected', 'unresolved']
    assert all(d['adjudication']['rationale'] and d['adjudication']['source_refs'] for d in decisions)
    assert final['payload'] == saved['payload'] and final['stages'] == saved['stages']
    assert backend.research.call_count == 1 and len(transport.posts) == posts
    assert start(app, ids[0]).status_code == 409
    with closing(connect(path)) as db:
        assert dict(db.execute('SELECT * FROM research_runs').fetchone()) == original
        assert p.reconcile(db) == spent
        assert not db.execute('SELECT 1 FROM email_contacts').fetchone()


@pytest.mark.parametrize('hold', ['suppression', 'input', 'receipt', 'accounting', 'interrupted', 'payload_status'])
def test_identity_decision_cannot_clear_other_holds(production, hold):
    app, path, ids, backend, _ = production
    _, _, transport = configure(production, status='partially_supported')
    start(app, ids[0])
    posts = len(transport.posts)
    with closing(connect(path)) as db, db:
        row, saved = packet(path)
        if hold == 'suppression': db.execute("UPDATE organizations SET suppression_reason='Excluded'")
        if hold == 'input': db.execute("UPDATE organizations SET name='Changed'")
        if hold == 'receipt':
            receipt_path = Path(saved['stages']['verification']['receipt_path'])
            receipt_path.write_text('{}')
        if hold == 'accounting':
            Path(p.journals(db)[0], 'unsettled-reserved.json').write_text('{}')
        if hold == 'interrupted': db.execute("UPDATE preparation_runs SET status='interrupted'")
        if hold == 'payload_status':
            saved['payload']['identity_status'] = 'confirmed'
            saved['payload_sha256'] = p.digest(saved['payload'])
            db.execute('UPDATE prospect_reviews SET details_json=?', (json.dumps(saved),))
    assert decide(app, 0, identity_context_confirmed='yes').status_code == 409
    assert app.test_client().get('/reviews/1/copy').status_code == 409
    assert len(transport.posts) == posts and backend.research.call_count == 1


@pytest.mark.parametrize('problem', ['address', 'phone', 'legal_form', 'branch', 'no_sources', 'conflict'])
def test_provisional_gate_retains_hard_identity_stops(production, problem):
    app, path, ids, _, _ = production
    deps, _, _ = configure(production, status='contradicted' if problem == 'conflict' else 'insufficient_evidence')
    docs = deps['documents']
    if problem == 'address': docs[1]['excerpts'][0] = docs[1]['excerpts'][0].replace('123 Main St', '999 Other St')
    if problem == 'phone': docs[1]['excerpts'][0] = docs[1]['excerpts'][0].replace('555-0100', '555-0199')
    if problem == 'legal_form': docs[1]['excerpts'][0] = docs[1]['excerpts'][0].replace('Services', 'Services LLC')
    if problem == 'branch': docs[1]['excerpts'][0] += ' Parent organization; separate branch.'
    if problem == 'no_sources': docs.clear()
    start(app, ids[0])
    saved = packet(path)[1]
    assert saved['payload'] is None and 'contacts' not in saved['stages']
    assert decide(app, 0, identity_context_confirmed='yes').status_code == 409


def test_retained_revalidation_can_prepare_provisionally_and_decide_without_paid_replay(production, monkeypatch):
    import nonprofit_leadgen.research_identity as identity
    app, path, ids, backend, _ = production
    _, _, transport = configure(production, status='partially_supported')
    with monkeypatch.context() as old:
        old.setattr(identity, 'preparation_name_candidate', lambda *a: (_ for _ in ()).throw(ValueError('historical stop')))
        start(app, ids[0])
    assert reuse(app).status_code == 303
    saved = packet(path, 2)[1]
    assert saved['payload']['identity_status'] == 'provisional'
    posts = len(transport.posts)
    assert action(app, 2, 0, 'identity_confirm', reviewer='Synthetic operator', note='Reviewed acquired evidence.',
                  identity_context_confirmed='yes').status_code == 303
    assert backend.research.call_count == 1 and len(transport.posts) == posts


@pytest.mark.parametrize('mode', ['unsupported', 'unsuitable_contact', 'unknown_cost', 'budget'])
def test_qualified_work_preserves_claim_contact_and_financial_limits(production, mode, monkeypatch):
    from dataclasses import replace
    app, path, ids, _, _ = production
    deps, _, transport = configure(production, status='partially_supported')
    if mode == 'unsuitable_contact':
        deps['documents'][0]['excerpts'][0] = deps['documents'][0]['excerpts'][0].replace('General inquiries', 'Patient support')
    if mode == 'budget':
        deps['research_settings'] = replace(deps['research_settings'], request_budget=.03, batch_budget=.03)
    original = transport._request
    def request(method, path, key, settings, payload=None):
        body, duration = original(method, path, key, settings, payload)
        if method == 'POST':
            public = json.loads(payload['messages'][1]['content'].split('\n', 1)[1])
            if mode == 'unknown_cost': body['usage'].pop('cost', None)
            if mode == 'unsupported' and public.get('claims') and public['claims'][0]['category'] not in ('identity', 'name_corroboration'):
                answer = json.loads(body['choices'][0]['message']['content'])
                answer['results'][0]['status'] = 'insufficient_evidence'
                body['choices'][0]['message']['content'] = json.dumps(answer)
        return body, duration
    monkeypatch.setattr(transport, '_request', request)
    start(app, ids[0])
    row, saved = packet(path)
    if mode in ('unknown_cost', 'budget'):
        assert saved['payload'] is None and 'contacts' not in saved['stages']
        assert decide(app, 0, identity_context_confirmed='yes').status_code == 409
    else:
        assert saved['payload']['outreach']['status'] == 'abstained' and row['draft_id'] is None
        if mode == 'unsupported': assert not saved['payload']['findings']['claims']
        else: assert not saved['payload']['contacts']['recommended_candidate_id']
    with closing(connect(path)) as db:
        assert not db.execute('SELECT 1 FROM contacts').fetchone()


@pytest.mark.parametrize('reported', ['ARIES BROKERAGE SERVICES', 'Aries Brokerage Services.', 'Aries Brokerage Services, Inc.'])
def test_name_only_confirmation_reuses_preparation_relationships(production, reported):
    app, path, ids, _, _ = production
    configure(production, reported=reported, status='partially_supported')
    start(app, ids[0])
    assert packet(path)[1]['payload']['identity_status'] == 'provisional'
    assert decide(app, 0, identity_context_confirmed='yes').status_code == 303
    row, saved = packet(path)
    with closing(connect(path)) as db:
        p.guard(db, row, saved)


@pytest.mark.parametrize('gap', ['missing_phone', 'first_citation_only'])
def test_independent_acquired_evidence_can_support_only_a_provisional_match(production, gap):
    app, path, ids, _, _ = production
    deps, _, _ = configure(production, citation_mode='first_only' if gap == 'first_citation_only' else 'both')
    if gap == 'missing_phone':
        for doc in deps['documents']:
            doc['excerpts'][0] = doc['excerpts'][0].replace('Telephone: (212) 555-0100.', '').replace('Telephone: 212-555-0100.', '')
    start(app, ids[0])
    row, saved = packet(path)
    assert row['draft_id'] and saved['payload']['identity_status'] == 'provisional'
    assert not saved['stages']['verification']['name_corroboration']['accepted']
    assert action(app, 1, 0, 'draft_approve', review_confirmed='yes').status_code == 409
