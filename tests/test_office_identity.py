"""Issue #58 public facts and synthetic layouts, not private run #7 artifacts.

The address/name/phone come from the issue. Bronx details, source layout, dossier
and provider responses are synthetic; no live retrieval or inference is used.
"""
import copy
import json
from contextlib import closing
from datetime import datetime, timedelta, timezone

import pytest

from nonprofit_leadgen import preparation as p, verification as v
from nonprofit_leadgen.research_identity import name_corroboration_supported, prospect_identity_indices, street_addresses
from nonprofit_leadgen.research_openrouter import parse_response
from nonprofit_leadgen.storage import connect
from test_identity_adjudication import confirm
from test_organization_name_variations import configure
from test_production_preparation import production, start, packet
from test_research import response
from test_retained_preparation import reuse


ADDRESS = '118-21 Queens Blvd Ste 606, Forest Hills, NY 11375'
OTHER = '200 Sample Avenue Suite 202, Bronx, NY 10461. Telephone: 718-555-0100'


def ahad(production):
    app, path, ids, backend, _ = production
    deps, _, transport = configure(production, reported='Ahad&Co CPA.', status='partially_supported')
    with closing(connect(path)) as db, db:
        db.execute('UPDATE organizations SET name=?,website=?,city=?,state=?,zip_code=? WHERE organization_id=?',
                   ('Ahad&Co CPA', 'https://ahadandco.com', 'Queens', 'NY', '11375', ids[0]))
    original = backend.research.side_effect
    def research(identity, settings):
        data = original(identity, settings).dossier
        data['organization_identity']['website'] = 'https://ahadandco.com'
        for e, url in zip(data['evidence'], ['https://ahadandco.com', 'https://ahadandco.com/contact']):
            e.update(url=url, source_type='first_party')
        data['investigated_pages'][0]['url'] = 'https://ahadandco.com'
        data['locations'] = [dict(text=ADDRESS, kind='source_reported', evidence_ids=['e2'])]
        result = parse_response(response(data))
        result.metrics['retry_count'] = 0
        return result
    backend.research.side_effect = research
    blocks = [ADDRESS + '. Published accounting services.', 'Telephone: (929) 371-9915', OTHER]
    # Reproduce the old window failure: the only name follows a long footer.
    blocks += [f'Navigation item {i}' for i in range(25)] + ['Copyright Ahad&Co CPA.']
    docs = [dict(document_id=did, url=url, requested_url=url, retrieved_at=v.now(),
                 html_sha256=letter * 64, excerpts=text, incomplete=False)
            for did, url, letter, text in [
                ('home', 'https://ahadandco.com', 'a', blocks),
                ('contact', 'https://ahadandco.com/contact', 'b',
                 ['Ahad&Co CPA.', 'Queens office', ADDRESS, 'Telephone: (929) 371-9915', 'Bronx office', OTHER])]]
    deps['documents'] = docs
    request = transport._request
    def bounded(method, path, key, settings, payload=None):
        body, duration = request(method, path, key, settings, payload)
        if method == 'POST':
            answer = json.loads(body['choices'][0]['message']['content'])
            for result in answer.get('results', []):
                result['citations'] = result['citations'][:8]
            body['choices'][0]['message']['content'] = json.dumps(answer)
        return body, duration
    transport._request = bounded
    return docs, transport


@pytest.mark.parametrize('address', [ADDRESS, '118-21 Queens Boulevard, Ste. 606, Forest Hills, NY 11375'])
def test_queens_address_parsing(address):
    assert street_addresses(address) == {'118-21 queens blvd'}


def test_distant_first_party_footer_selects_the_office_not_navigation():
    blocks = [ADDRESS, 'Telephone: (929) 371-9915']
    blocks += [f'Navigation item {i}' for i in range(25)] + ['Copyright Ahad&Co CPA.']
    doc = dict(url='https://ahadandco.com/contact', excerpts=blocks)
    indices = prospect_identity_indices(doc, ['ahad&co cpa'], 'https://ahadandco.com')
    assert indices == [0, 1, len(blocks) - 1]
    assert street_addresses('\n'.join(blocks[i] for i in indices)) == {'118-21 queens blvd'}
    # A remote publisher's footer cannot attribute its addresses to the prospect.
    doc['url'] = 'https://publisher.example/listing'
    assert prospect_identity_indices(doc, ['ahad&co cpa'], 'https://ahadandco.com') == [len(blocks) - 1]


def test_first_party_human_confirmation_and_retained_continuation(production):
    app, path, ids, backend, _ = production
    _, transport = ahad(production)
    assert start(app, ids[0]).status_code == 303
    row, saved = packet(path)
    receipt = saved['stages']['verification']
    name = next(r for r in receipt['receipts'] if r['target']['category'] == 'name_corroboration')
    # First-party evidence never becomes automatic independent corroboration.
    assert not receipt['name_corroboration']['accepted']
    assert saved['payload']['identity_status'] == 'held'
    assert not name_corroboration_supported(name, name['target'], receipt['sources'], provisional=True)
    for doc in receipt['sources']:
        assert name_corroboration_supported(name, name['target'], [doc], provisional=True, human_confirmed=True)
    with closing(connect(path)) as db:
        original_run = dict(db.execute('SELECT * FROM research_runs').fetchone())
    posts = len(transport.posts)
    assert confirm(app).status_code == 303
    confirmed = packet(path)[1]
    assert confirmed['stages']['verification'] == receipt
    assert confirmed['payload'] == saved['payload']
    assert len(transport.posts) == posts
    assert confirmed['identity_decision']['adjudication']['context_confirmed']
    with closing(connect(path)) as db:
        assert p.guard(db, packet(path)[0], confirmed)
    assert reuse(app, revision=1).status_code == 303
    latest = packet(path, 2)[1]
    assert latest['stages']['verification']['identity_decision_applied']
    assert not latest['stages']['verification']['name_corroboration']['accepted']
    assert latest['payload']['confidence']['website_ownership'] == 'unverified'
    assert latest['payload']['opportunity']['answer']['opportunities']
    assert backend.research.call_count == 1
    with closing(connect(path)) as db:
        assert dict(db.execute('SELECT * FROM research_runs').fetchone()) == original_run
        assert not db.execute('SELECT 1 FROM contacts').fetchone()
    assert packet(path)[1] == confirmed
    assert app.test_client().get('/reviews/2/copy').status_code == 409


@pytest.mark.parametrize('problem,reason', [
    ('address', 'Conflicting prospect street addresses'),
    ('phone', 'Conflicting prospect telephone'),
    ('suite', 'Conflicting prospect suite'),
    ('zip', 'conflicts with the imported ZIP'),
    ('domain', 'Conflicting prospect website domains'),
    ('name', 'street address evidence is missing'),
    ('stale', 'timestamp is stale or invalid'),
    ('restricted', 'restricted'),
])
def test_human_confirmation_conflicts_and_source_policy(production, problem, reason):
    app, path, ids, _, _ = production
    docs, _ = ahad(production)
    start(app, ids[0])
    receipt = packet(path)[1]['stages']['verification']
    name = next(r for r in receipt['receipts'] if r['target']['category'] == 'name_corroboration')
    sources = copy.deepcopy(receipt['sources'])
    blocks = sources[1]['excerpts']
    if problem == 'address': blocks[2] = blocks[2].replace('118-21 Queens Blvd', '999 Other Road')
    if problem == 'phone': blocks[3] = 'Telephone: 929-555-0199'
    if problem == 'suite': blocks[2] = blocks[2].replace('606', '999')
    if problem == 'zip': blocks[2] = blocks[2].replace('11375', '11374')
    if problem == 'domain': blocks[0] += ' Website: https://unrelated.example'
    if problem == 'name':
        for doc in sources: doc['excerpts'] = [s.replace('Ahad&Co CPA.', 'Unrelated Company') for s in doc['excerpts']]
    if problem == 'stale': sources[1]['retrieved_at'] = (datetime.now(timezone.utc) - timedelta(days=366)).isoformat()
    if problem == 'restricted': sources[1]['requested_url'] = 'https://www.yelp.com/biz/fixture'
    reasons = []
    assert not name_corroboration_supported(name, name['target'], sources,
        provisional=True, human_confirmed=True, failure_reasons=reasons)
    assert reason in ' '.join(reasons)


def test_review_displays_current_bounded_identity_reason(production):
    app, path, ids, _, _ = production
    docs, _ = ahad(production)
    docs[1]['excerpts'][2] = ADDRESS.replace('606', '999')
    start(app, ids[0])
    page = app.test_client().get('/reviews/1')
    assert page.status_code == 200
    assert b'Human confirmation eligibility:' in page.data
    assert b'Conflicting prospect suite or unit numbers' in page.data
    assert confirm(app).status_code == 409


def test_location_evidence_is_selected_only_through_its_bound_claim():
    home, location = 'https://firm.example', 'https://firm.example/locations'
    target = dict(candidate_source_urls=[home], original_claim=dict(
        claimed='Fixture CPA', reported='Fixture CPA.', website=home,
        locality=dict(city='Queens', state='NY', zip_code='11375')))
    docs = [dict(document_id=did, url=url, requested_url=url, retrieved_at=v.now(),
                 html_sha256='a' * 64, incomplete=False, excerpts=blocks)
            for did, url, blocks in [('home', home, ['Fixture CPA.']),
                ('location', location, ['Fixture CPA.', ADDRESS, 'Telephone: 929-371-9915'])]]
    row = dict(status='partially_supported')
    assert not name_corroboration_supported(row, target, docs, provisional=True, human_confirmed=True)
    support = dict(status='supported', target=dict(category='operational', claim_path='locations[0]',
        candidate_source_urls=[location]), citations=[dict(document_id='location', excerpt_index=1, quote=ADDRESS)])
    assert name_corroboration_supported(row, target, docs, provisional=True, human_confirmed=True, supporting_rows=[support])
    support['citations'][0]['quote'] = 'Modified quotation'
    assert not name_corroboration_supported(row, target, docs, provisional=True, human_confirmed=True, supporting_rows=[support])


def test_independent_corroboration_compares_the_same_office(production):
    app, path, ids, _, _ = production
    deps, _, _ = configure(production)
    deps['documents'][0]['excerpts'][0] += ' Bronx office: ' + OTHER
    assert start(app, ids[0]).status_code == 303
    receipt = packet(path)[1]['stages']['verification']
    assert receipt['name_corroboration']['accepted']
