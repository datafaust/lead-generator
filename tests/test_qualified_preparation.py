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
    assert saved['payload']['identity_status'] in ('held', 'conflicting')
    assert saved['stages']['contacts']['outcome'] == 'skipped'
    assert saved['stages']['opportunities']['outcome'] == 'skipped'
    assert saved['stages']['outreach']['status'] == 'abstained'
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
        if mode == 'unknown_cost':
            assert saved['payload'] is None and 'contacts' not in saved['stages']
        else:
            assert saved['payload']['identity_status'] == 'held'
            assert saved['stages']['opportunities']['outcome'] == 'skipped'
            assert not transport.posts
        assert decide(app, 0, identity_context_confirmed='yes').status_code == (409 if mode == 'unknown_cost' else 303)
        assert app.test_client().get('/reviews/1/copy').status_code == 409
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


def independent_sources(production, *, missing_website=False):
    """Faithful carrier agency listings, distinct professional publisher accounts."""
    from nonprofit_leadgen.research_openrouter import parse_response
    from test_research import response
    app, path, ids, backend, _ = production
    deps, _, transport = configure(production, status='partially_supported',
                                    listing_url='https://progressive.example/agents/aries')
    original = backend.research.side_effect
    def research(identity, settings):
        data = original(identity, settings).dossier
        data['evidence'][0].update(url='https://travelers.example/agency/aries', source_type='directory')
        if missing_website:
            data['organization_identity']['website'] = ''
        result = parse_response(response(data))
        result.metrics['retry_count'] = 0
        return result
    backend.research.side_effect = research
    if missing_website:
        with closing(connect(path)) as db, db:
            db.execute("UPDATE organizations SET website='' WHERE organization_id=?", (ids[0],))
    deps['documents'][0].update(url='https://travelers.example/agency/aries', excerpts=[
        'Travelers authorized agency: Aries Brokerage Services, Inc. Our appointed agent offers commercial '
        'coverage and Published accounting services. Office: 123 Main Street, Springfield, NY 10001. Call 212-555-0100.'])
    deps['documents'][1]['excerpts'] = [
        'Find a Progressive independent insurance agent. Aries Brokerage Services helps customers compare '
        'insurance options. Visit the agency at 123 Main St, Springfield, NY 10001. Telephone 212-555-0100.']
    return deps, transport


@pytest.mark.parametrize('missing_website', [False, True])
def test_independent_carriers_prepare_and_resolve_without_first_party(production, missing_website):
    app, path, ids, backend, _ = production
    _, transport = independent_sources(production, missing_website=missing_website)
    start(app, ids[0])
    row, saved = packet(path)
    assert saved['payload']['identity_status'] == 'provisional'
    assert saved['payload']['confidence']['website_ownership'] == 'unverified'
    assert saved['payload']['findings']['claims']
    assert saved['payload']['opportunity']['answer']['opportunities']
    assert saved['payload']['outreach']['status'] == 'abstained'
    assert row['draft_id'] is None
    assert not saved['payload']['contacts']['recommended_candidate_id']
    assert not saved['stages']['verification']['name_corroboration']['accepted']
    posts = len(transport.posts)
    assert decide(app, 0, identity_context_confirmed='yes').status_code == 303
    reopened = create_app(path).test_client().get('/reviews/1')
    assert reopened.status_code == 200 and b'approved' in reopened.data
    assert packet(path)[1]['payload'] == saved['payload']
    assert len(transport.posts) == posts and backend.research.call_count == 1
    assert action(app, 1, 1, 'draft_approve', review_confirmed='yes').status_code == 409
    with closing(connect(path)) as db, db:
        p.guard(db, packet(path)[0], packet(path)[1])
        db.execute("UPDATE organizations SET city='Changed' WHERE organization_id=?", (ids[0],))
    with closing(connect(path)) as db, pytest.raises(ValueError):
        p.guard(db, packet(path)[0], packet(path)[1])
    assert decide(app, 1, identity_context_confirmed='yes').status_code == 409


@pytest.mark.parametrize('problem', ['copied', 'same_publisher', 'syndicated', 'generic_directory', 'shared_address',
                                    'phone', 'suite', 'locality', 'ambiguous_name', 'branch', 'contradicted'])
def test_independent_provenance_and_identity_safeguards(production, problem):
    app, path, ids, _, _ = production
    deps, transport = independent_sources(production)
    docs = deps['documents']
    if problem == 'copied': docs[1]['excerpts'] = docs[0]['excerpts'][:]
    if problem == 'same_publisher':
        # Same publisher under a different subdomain is never independence.
        original = app.config['PREPARATION_DEPENDENCIES']['research_backend'].research.side_effect
        from nonprofit_leadgen.research_openrouter import parse_response
        from test_research import response
        def research(identity, settings):
            data = original(identity, settings).dossier
            data['evidence'][1]['url'] = 'https://agents.travelers.example/agency/aries'
            result = parse_response(response(data))
            result.metrics['retry_count'] = 0
            return result
        app.config['PREPARATION_DEPENDENCIES']['research_backend'].research.side_effect = research
        docs[1]['url'] = 'https://agents.travelers.example/agency/aries'
    if problem == 'syndicated': docs[1]['excerpts'][0] += ' Data provided by Shared Listings.'
    if problem == 'generic_directory':
        docs[1]['excerpts'][0] = docs[1]['excerpts'][0].replace('independent insurance agent', 'directory entry')
    if problem == 'shared_address': docs[1]['excerpts'][0] = docs[1]['excerpts'][0].replace('Aries Brokerage Services', 'Other Agency')
    if problem == 'phone': docs[1]['excerpts'][0] = docs[1]['excerpts'][0].replace('555-0100', '555-0199')
    if problem == 'suite':
        docs[0]['excerpts'][0] += ' Suite 100.'
        docs[1]['excerpts'][0] += ' Suite 200.'
    if problem == 'locality': docs[1]['excerpts'][0] = docs[1]['excerpts'][0].replace('Springfield', 'Other City')
    if problem == 'ambiguous_name': docs[1]['excerpts'][0] = docs[1]['excerpts'][0].replace('Aries Brokerage Services', 'Aries Brokerage Services LLC')
    if problem == 'branch': docs[1]['excerpts'][0] += ' Parent company branch.'
    if problem == 'contradicted': transport.status = 'contradicted'
    start(app, ids[0])
    saved = packet(path)[1]
    assert saved['payload']['identity_status'] in ('held', 'conflicting')
    assert saved['stages']['opportunities']['outcome'] == 'skipped'
    assert saved['stages']['outreach']['status'] == 'abstained'
    assert saved['stages']['verification']['supported_factual_subset']['facts']
    assert app.test_client().get('/reviews/1').status_code == 200
    assert decide(app, 0, identity_context_confirmed='yes').status_code == 409
    posts = len(transport.posts)
    assert decide(app, 0, 'reject').status_code == 303
    assert decide(app, 1, 'defer').status_code == 303
    assert packet(path)[0]['status'] == 'deferred'
    assert len(transport.posts) == posts


def test_exact_imported_name_does_not_promote_unsupported_identity(production):
    app, path, ids, _, transport = production
    docs = app.config['PREPARATION_DEPENDENCIES']['documents']
    docs[0]['excerpts'][0] = 'Published accounting services. General inquiries: info@example.org'
    start(app, ids[0])
    row, saved = packet(path)
    assert saved['payload']['identity_status'] == 'held'
    assert saved['payload']['findings']['claims']
    assert saved['stages']['opportunities']['outcome'] == 'skipped'
    assert row['draft_id'] is None
    assert not any('opportunities' in post['response_format']['json_schema']['schema']['properties'] for post in transport.posts)
    assert app.test_client().get('/reviews/1').status_code == 200
    assert action(app, 1, 0, 'contact_approve', candidate_id='invented').status_code == 409
    assert decide(app, 0, identity_context_confirmed='yes').status_code == 409
    assert decide(app, 0, 'defer').status_code == 303


def test_independent_identity_reuses_retained_research_without_website(production, monkeypatch):
    import nonprofit_leadgen.research_identity as identity
    app, path, ids, backend, _ = production
    _, transport = independent_sources(production, missing_website=True)
    with monkeypatch.context() as old:
        old.setattr(identity, 'preparation_name_candidate', lambda *a: (_ for _ in ()).throw(ValueError('historical stop')))
        start(app, ids[0])
    assert packet(path)[1]['payload']['identity_status'] == 'unverified'
    assert reuse(app).status_code == 303
    saved = packet(path, 2)[1]
    assert saved['payload']['identity_status'] == 'provisional'
    assert saved['payload']['confidence']['website_ownership'] == 'unverified'
    posts = len(transport.posts)
    assert action(app, 2, 0, 'identity_confirm', reviewer='Synthetic operator', note='Reviewed independent carrier publications.',
                  identity_context_confirmed='yes').status_code == 303
    assert backend.research.call_count == 1 and len(transport.posts) == posts


def split_carriers(production, *, name_only_first=False):
    """Offline retained shape from #46; unrelated copy exercises bounded selection."""
    from nonprofit_leadgen.research_openrouter import parse_response
    from test_research import response
    app, path, ids, backend, _ = production
    deps, transport = independent_sources(production)
    with closing(connect(path)) as db, db:
        db.execute("UPDATE organizations SET city='Middle Village',state='NY',zip_code='11379-2658',website='https://ariesbrokerage.com' WHERE organization_id=?", (ids[0],))
    docs = deps['documents']
    marketing = ['Home and auto coverage options', 'Request a quote online', 'Find local insurance agents',
                 'Claims help and billing support', 'Explore commercial vehicle coverage', 'Privacy and accessibility',
                 'Customer resources and policy documents', 'Insurance products for your business']
    docs[0]['excerpts'] = [f'Travelers {marketing[i % len(marketing)]} (background item {i})' for i in range(98)]
    docs[1]['excerpts'] = [f'Progressive {marketing[(i+3) % len(marketing)]} (background item {i})' for i in range(131)]
    for index, text in {1:'Aries Brokerage Services Inc', 3:'75-34 Metropolitan Ave',
        4:'Middle Village, New York 11379', 5:'Get Directions718.326.2133',
        45:'Travelers authorized agency; our appointed agent offers commercial coverage.',
        50:'Published accounting services.'}.items():
        docs[0]['excerpts'][index] = text
    for index, text in {0:'Aries Brokerage Services, Inc. Insurance, Middle Village: (718) 326-2133',
        13:'Address:',14:'75-34 Metropolitan Av, Middle Village, NY 11379',15:'Phone:',16:'(718) 326-2133',
        17:'Website:',18:'https://ariesbrokerage.com',20:'Office hours',
        33:'After hours contact',34:'By appointment',35:'Languages spoken',36:'English',37:'Italian',
        45:'Find a Progressive independent insurance agent; compare coverage options.',
        50:'Do not use our agent contact form for commercial marketing.'}.items():
        docs[1]['excerpts'][index] = text
    for index, text in enumerate(['Monday','9:00–6:00','Tuesday','9:00–6:00','Wednesday','9:00–6:00',
                                  'Thursday','9:00–6:00','Friday','9:00–6:00','Saturday','Closed','Sunday'], 20):
        docs[1]['excerpts'][index] = text if index != 20 else 'Office hours: Monday'
    docs.append(dict(document_id='doc3', url='https://hagerty.example/agency/aries',
        retrieved_at=docs[0]['retrieved_at'], html_sha256='c'*64,
        excerpts=[f'Hagerty classic coverage background item {i}' for i in range(53)]))
    for index, text in {22:'Aries Brokerage Services, INC',23:'7534 Metropolitan Ave. Middle Village, NY 11379-2658',
        24:'Phone: (718)-326-2133',25:'Email: angela@ariesbrokeragenyc.com',
        40:'Our licensed agency member offers classic vehicle insurance.'}.items():
        docs[2]['excerpts'][index] = text
    original = backend.research.side_effect
    def research(identity, settings):
        data = original(identity, settings).dossier
        data['evidence'].append(dict(data['evidence'][0], id='e3', url=docs[2]['url']))
        data['organization_identity']['website'] = 'https://ariesbrokerage.com'
        if name_only_first:
            data['organization_identity']['evidence_ids'] = ['e1']
        data['locations'] = [dict(text='75-34 Metropolitan Avenue, Middle Village, NY 11379; (718) 326-2133',
                                  kind='source_reported', evidence_ids=['e1','e2','e3'])]
        data['operational_signals'] = [dict(text='Languages spoken: Italian and English', kind='source_reported', evidence_ids=['e2']),
            dict(text='Office hours: Monday through Friday 8:00–5:00', kind='source_reported', evidence_ids=['e2']),
            dict(text='Published email: angela@ariesbrokeragenyc.com', kind='source_reported', evidence_ids=['e3']),
            dict(text='Do not use our agent contact form for commercial marketing.', kind='source_reported', evidence_ids=['e2'])]
        result = parse_response(response(data)); result.metrics['retry_count'] = 0
        return result
    backend.research.side_effect = research
    original_request = transport._request
    def request(method, path, key, settings, payload=None):
        body, duration = original_request(method, path, key, settings, payload)
        if method == 'POST':
            public = json.loads(payload['messages'][1]['content'].split('\n',1)[1])
            if public.get('claims'):
                t = public['claims'][0]
                row = json.loads(body['choices'][0]['message']['content'])['results'][0]
                candidates = [(d['document_id'], b) for d in public['sources'] for b in d['blocks']
                    if 'background item' not in b['text'] and b['text'] not in ('Address:', 'Phone:', 'Website:')]
                row['citations'] = [dict(document_id=did, excerpt_index=b['excerpt_index'])
                    for did, b in candidates][:8]
                if 'Office hours:' in t['claim']:
                    row.update(status='contradicted', explanation='Published weekday hours are 9:00–6:00, differing from the offline 8:00–5:00 claim.')
                elif t['category'] in ('identity', 'name_corroboration'):
                    row['status'] = 'partially_supported'
                body['choices'][0]['message']['content'] = json.dumps(dict(results=[row]))
        return body, duration
    transport._request = request
    return deps, transport


@pytest.mark.parametrize('name_only_first', [False, True])
def test_split_carriers_bounded_preparation_and_durable_confirmation(production, name_only_first):
    app, path, ids, backend, _ = production
    _, transport = split_carriers(production, name_only_first=name_only_first)
    assert start(app, ids[0]).status_code == 303
    row, saved = packet(path)
    receipt = saved['stages']['verification']
    assert saved['payload']['identity_status'] == 'provisional'
    assert [len(d['excerpts']) for d in receipt['sources']] == [98,131,53]
    assert saved['payload']['confidence']['location'] == 'high'
    assert saved['payload']['confidence']['contact_information'].startswith('source-supported')
    assert saved['payload']['confidence']['website_ownership'] == 'unverified'
    assert saved['payload']['confidence']['contact_identity_and_role'] == 'unverified'
    assert saved['payload']['confidence']['website_association'].startswith('source-published')
    assert saved['payload']['opportunity']['answer']['opportunities']
    assert not saved['payload']['contacts']['recommended_candidate_id']
    assert saved['payload']['outreach']['status'] == 'abstained' and row['draft_id'] is None
    rows = receipt['receipts']
    assert next(r for r in rows if r['target']['claim_path'].startswith('locations['))['status'] == 'supported'
    assert next(r for r in rows if 'Languages spoken:' in r['target']['claim'])['status'] == 'supported'
    assert next(r for r in rows if 'Published email:' in r['target']['claim'])['status'] == 'supported'
    assert any('commercial marketing' in c['claim'] for c in saved['payload']['findings']['claims'])
    assert not saved['payload']['contacts']['candidates']
    assert next(r for r in rows if 'Office hours:' in r['target']['claim'])['status'] == 'contradicted'
    for post in transport.posts:
        public = json.loads(post['messages'][1]['content'].split('\n',1)[1])
        if not public.get('claims'): continue
        blocks = [b['text'] for d in public['sources'] for b in d['blocks']]
        assert len(blocks) <= 12
        claim = public['claims'][0]['claim']
        if 'Languages spoken:' in claim: assert {'Languages spoken','English','Italian'} <= set(blocks)
        if 'Office hours:' in claim: assert any('9:00' in b for b in blocks)
        if public['claims'][0]['category'] == 'name_corroboration' and not name_only_first:
            assert '75-34 Metropolitan Av, Middle Village, NY 11379' in blocks
            assert '(718) 326-2133' in blocks
            assert {'Address:', 'Phone:', 'Website:', 'https://ariesbrokerage.com'} <= set(blocks)
    assert action(app, 1, 0, 'contact_approve', candidate_id='mailbox-spelling').status_code == 409
    assert app.test_client().get('/reviews/1/copy').status_code == 409
    posts = len(transport.posts)
    assert decide(app, 0, identity_context_confirmed='yes').status_code == 303
    assert create_app(path).test_client().get('/reviews/1').status_code == 200
    with closing(connect(path)) as db:
        p.guard(db, packet(path)[0], packet(path)[1])
    assert len(transport.posts) == posts and backend.research.call_count == 1


@pytest.mark.parametrize('problem', ['number','street','locality','unit','phone','domain','late_conflict','incomplete'])
def test_split_carrier_contradictions_preserve_supported_attributes_and_block_confirmation(production, problem):
    app, path, ids, _, _ = production
    deps, _ = split_carriers(production)
    doc = deps['documents'][1]
    if problem == 'number': doc['excerpts'][14] = doc['excerpts'][14].replace('75-34', '75-35')
    if problem == 'street': doc['excerpts'][14] = doc['excerpts'][14].replace('Metropolitan', 'Other')
    if problem == 'locality': doc['excerpts'][14] = doc['excerpts'][14].replace('Middle Village', 'Other City')
    if problem == 'unit':
        deps['documents'][0]['excerpts'][3] += ' Apt 1'
        doc['excerpts'][14] += ' Apartment 2'
    if problem == 'phone': doc['excerpts'][16] = '(718) 326-9999'
    if problem == 'domain': doc['excerpts'][18] = 'https://unrelated.example'
    if problem == 'late_conflict':
        doc['excerpts'][120] = 'Aries Brokerage Services Inc, 999 Other Road, Middle Village, NY 11379.'
    if problem == 'incomplete': doc['incomplete'] = True
    assert start(app, ids[0]).status_code == 303
    saved = packet(path)[1]
    if problem == 'incomplete':
        assert saved['payload'] is None  # Existing incomplete-source integrity stop remains intact.
        assert saved['stages']['verification']['status'] == 'identity_held'
        assert decide(app, 0, identity_context_confirmed='yes').status_code == 409
        return
    assert saved['payload']['identity_status'] in ('held','conflicting')
    assert saved['payload']['confidence']['location'] == 'high'
    assert saved['payload']['confidence']['contact_information'].startswith('source-supported')
    assert saved['payload']['confidence']['contact_identity_and_role'] == 'unverified'
    assert saved['stages']['opportunities']['outcome'] == 'skipped'
    assert decide(app, 0, identity_context_confirmed='yes').status_code == 409
    assert app.test_client().get('/reviews/1/copy').status_code == 409


def test_cross_claim_support_requires_original_location_source_bindings(production):
    import copy
    from nonprofit_leadgen.research_identity import name_corroboration_supported
    app, path, ids, _, _ = production
    split_carriers(production, name_only_first=True)
    start(app, ids[0])
    receipt = packet(path)[1]['stages']['verification']
    name = next(r for r in receipt['receipts'] if r['target']['category'] == 'name_corroboration')
    location = next(r for r in receipt['receipts'] if r['target']['claim_path'].startswith('locations['))
    def supported(rows, target=None):
        return name_corroboration_supported(name, target or name['target'], receipt['sources'],
                                            provisional=True, supporting_rows=rows)
    assert not supported([])
    assert supported([location])
    target = copy.deepcopy(name['target'])
    target['original_claim']['locality']['zip_code'] = '11379'
    assert supported([location], target)  # Five-digit claim also accepts ZIP+4 publication.
    for problem in ('unsupported','unrelated','foreign_url','fabricated'):
        row = copy.deepcopy(location)
        if problem == 'unsupported': row['status'] = 'insufficient_evidence'
        if problem == 'unrelated': row['target']['claim_path'] = 'services[0]'
        if problem == 'foreign_url': row['target']['candidate_source_urls'] = ['https://unrelated.example']
        if problem == 'fabricated':
            for c in row['citations']: c['quote'] = 'Invented publication.'
        assert not supported([row]), problem
    assert location['status'] == 'supported' and name['status'] == 'partially_supported'


@pytest.mark.parametrize('locality', [dict(city='Queens', state='', zip_code='11379'),
                                      dict(city='Middle Village', state='', zip_code='11379')])
def test_realistic_aries_publisher_content_prepares_provisionally(production, locality):
    app, path, ids, _, _ = production
    deps, _ = split_carriers(production)
    with closing(connect(path)) as db, db:
        db.execute('UPDATE organizations SET city=?,state=?,zip_code=? WHERE organization_id=?',
                   (*locality.values(), ids[0]))
    deps['documents'][1]['excerpts'][19:19] = [
        'Progressive customer service: 855-347-3939.',
        'Progressive corporate office: 6300 Wilson Mills Road, Mayfield Village, OH 44143.',
        'Our parent company provides insurance through subsidiaries. Website: https://progressive.example']
    deps['documents'][2]['excerpts'][26:26] = [
        'Hagerty customer service: 888-310-8020.',
        'Hagerty headquarters: 121 Drivers Edge, Traverse City, MI 49684.']
    assert start(app, ids[0]).status_code == 303
    row, saved = packet(path)
    assert saved['stages']['verification']['status'] == 'identity_provisional'
    assert saved['payload']['opportunity']['answer']['opportunities']
    assert saved['payload']['confidence']['website_ownership'] == 'unverified'
    assert decide(app, 0, identity_context_confirmed='yes').status_code == 303


@pytest.mark.parametrize('problem,reason', [
    ('phone', 'telephone'), ('address', 'locality'), ('city', 'locality'),
    ('state', 'locality'), ('zip', 'ZIP'), ('legal_form', 'legal forms'),
    ('late_phone', 'telephone'), ('branch', 'branch or parent'), ('domain', 'website domains'),
])
def test_aries_queens_conflicts_remain_held_with_diagnostics(production, problem, reason):
    app, path, ids, _, _ = production
    deps, _ = split_carriers(production)
    with closing(connect(path)) as db, db:
        db.execute("UPDATE organizations SET city='Queens',state='',zip_code='11379' WHERE organization_id=?", (ids[0],))
    blocks = deps['documents'][1]['excerpts']
    if problem == 'phone': blocks[16] = '(718) 326-9999'
    if problem == 'address': blocks[14] = blocks[14].replace('75-34', '75-35')
    if problem == 'city': blocks[14] = blocks[14].replace('Middle Village', 'Other City')
    if problem == 'state': blocks[14] = blocks[14].replace('NY', 'CA')
    if problem == 'zip': blocks[14] = blocks[14].replace('11379', '99999')
    if problem == 'legal_form': blocks[0] = blocks[0].replace('Inc.', 'LLC')
    if problem == 'late_phone': blocks[120] = 'Aries Brokerage Services telephone: 718-326-9999.'
    if problem == 'branch': blocks[120] = 'Aries Brokerage Services is a branch of a separate business.'
    if problem == 'domain': blocks[18] = 'https://other.example'
    start(app, ids[0])
    saved = packet(path)[1]
    assert saved['stages']['verification']['status'] == 'identity_held'
    name = next(r for r in saved['stages']['verification']['receipts'] if r['target']['category'] == 'name_corroboration')
    assert any(reason in message for message in name['eligibility_failure_reasons'])
    assert saved['stages']['opportunities']['outcome'] == 'skipped'
    assert decide(app, 0, identity_context_confirmed='yes').status_code == 409
