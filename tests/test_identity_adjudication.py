"""Offline Sidakis-shaped evidence; no production artifacts or provider calls."""
import copy
import json
from contextlib import closing
from html import escape
from pathlib import Path

import pytest

from nonprofit_leadgen import preparation as p, verification as v
from nonprofit_leadgen.research_identity import adjudicated_name, digest, sha256, name_corroboration_supported
from nonprofit_leadgen.research_openrouter import parse_response
from nonprofit_leadgen.storage import connect
from test_organization_name_variations import configure
from test_production_preparation import production, start, packet, action
from test_research import response
from test_retained_preparation import reuse


def sidakis(production, monkeypatch, *, acquire=False):
    app, path, ids, backend, _ = production
    carrier = 'https://agent.travelers.com/ny/astoria/3113-23rd-ave-30755-51'
    services = 'https://www.sidakisagency.com/insurance'
    home = 'https://www.sidakisagency.com/'
    deps, _, transport = configure(production, reported='Sidakis Insurance Agency, Inc.',
                                   status='partially_supported', listing_url=carrier)
    with closing(connect(path)) as db, db:
        db.execute('UPDATE organizations SET name=?,website=?,city=?,state=?,zip_code=? WHERE organization_id=?',
                   ('Sidakis Insurance Agency', 'http://www.sidakisagency.com', 'Queens', 'NY', '11105', ids[0]))
    original = backend.research.side_effect
    def research(identity, settings):
        data = original(identity, settings).dossier
        data['organization_identity']['website'] = home
        data['evidence'][0]['url'] = services
        data['evidence'].append(dict(data['evidence'][0], id='e3', url=home))
        data['organization_identity']['evidence_ids'].append('e3')
        data['investigated_pages'][0]['url'] = services
        data['locations'] = [dict(text='3113 23rd Avenue, Astoria, NY 11105',
                                  kind='source_reported', evidence_ids=['e1', 'e2'])]
        result = parse_response(response(data))
        result.metrics['retry_count'] = 0
        return result
    backend.research.side_effect = research
    blocks = [f'Insurance products and navigation item {i}' for i in range(59)]
    for index, text in {2:'SIDAKIS INSURANCE AGENCY, INC.', 10:'Published accounting services.',
                        47:'3113 23rd Avenue', 48:'Astoria, NY 11105', 49:'Contact our office',
                        50:'Tel: 718-431-4381', 51:'Fax: 718-555-0199',
                        58:'Copyright Sidakis Insurance Agency, Inc.'}.items():
        blocks[index] = text
    docs = [dict(document_id=did, url=url, requested_url=url, retrieved_at=v.now(),
                 html_sha256=letter * 64, excerpts=text, incomplete=False)
            for did, url, letter, text in [
                ('e731a263ab88d606', services, 'a', blocks),
                ('carrier', carrier, 'b', ['Sidakis Insurance Agency, Inc.', '3113 23rd Avenue',
                    'Astoria, NY 11105', 'Tel: 718-431-4381', 'Fax:', '718-555-0198',
                    'Travelers authorized agency; our appointed agent offers insurance.',
                    'Travelers customer service: 800-555-0100.',
                    'Travelers corporate office: 999 Other Road, Hartford, CT 06183.']),
                ('home', home, 'c', ['Sidakis Insurance Agency, Inc.',
                    '3113 23rd Avenue, Astoria, NY 11105. Tel: 718-431-4381. Fax: 718-555-0199.'])]]
    # Keep mocked semantic answers within the existing citation limit.
    request = transport._request
    def bounded(method, path, key, settings, payload=None):
        body, duration = request(method, path, key, settings, payload)
        if method == 'POST':
            answer = json.loads(body['choices'][0]['message']['content'])
            if 'results' in answer:
                for row in answer['results']:
                    row['citations'] = row['citations'][:8]
                body['choices'][0]['message']['content'] = json.dumps(answer)
        return body, duration
    transport._request = bounded
    if acquire:
        pages = {d['url']: ''.join('<p>' + escape(b) + '</p>' for b in d['excerpts']).encode() for d in docs}
        monkeypatch.setattr(v, '_fetch_html', lambda url, *a, **k: (pages[url], url))
    deps.update(documents=[] if acquire else docs, acquire=acquire)
    return docs, transport


def confirm(app, rid=1, revision=0, **changes):
    form = dict(reviewer='Fixture operator', note='Reviewed acquired name and address evidence.',
                identity_context_confirmed='yes')
    form.update(changes)
    return action(app, rid, revision, 'identity_confirm', **form)


@pytest.mark.parametrize('acquire', [False, True])
def test_sidakis_preparation_and_canonical_confirmation(production, monkeypatch, acquire):
    app, path, ids, backend, _ = production
    _, transport = sidakis(production, monkeypatch, acquire=acquire)
    assert start(app, ids[0]).status_code == 303
    row, saved = packet(path)
    receipt = saved['stages']['verification']
    assert saved['payload']['identity_status'] == 'provisional'
    assert saved['payload']['confidence']['website_ownership'] == 'unverified'
    assert saved['payload']['opportunity']['answer']['opportunities']
    assert not any('ZIP' in reason for r in receipt['receipts'] for reason in r.get('eligibility_failure_reasons', []))
    posts = len(transport.posts)
    assert confirm(app).status_code == 303
    updated = packet(path)[1]
    decision = updated['identity_decision']
    adjudication = decision['adjudication']
    assert updated['revision'] == 1
    assert adjudication['reviewer'] == 'Fixture operator' and adjudication['rationale']
    assert adjudication['disposition'] == 'approved' and adjudication['context_confirmed']
    assert decision['receipt_sha256'] == digest(receipt)
    assert decision['payload_sha256'] == saved['payload_sha256']
    docs = {d['document_id']: d for d in v.validate_documents(receipt['sources'])}
    refs = adjudication['source_refs']
    assert {r['document_id'] for r in refs} == set(docs)
    for ref in refs:
        doc = docs[ref['document_id']]
        assert ref['document_sha256'] == digest(doc)
        assert ref['excerpt_sha256'] == sha256(doc['excerpts'][ref['excerpt_index']])
        assert 'navigation item' not in doc['excerpts'][ref['excerpt_index']]
    if acquire:
        raw = next(d for d in receipt['sources'] if d['url'].endswith('/insurance'))
        ref = next(r for r in refs if r['document_id'] == raw['document_id'])
        assert 'artifact' in raw and 'selection' in raw
        assert digest(raw) != ref['document_sha256']  # Exact former failing predicate.
    with closing(connect(path)) as db:
        p.guard(db, packet(path)[0], updated)
    assert confirm(app).status_code == 409
    assert not updated['approval'] and not packet(path)[0]['contact_id']
    assert app.test_client().get('/reviews/1/copy').status_code == 409
    assert len(transport.posts) == posts and backend.research.call_count == 1


@pytest.mark.parametrize('problem', ['phone', 'zip', 'state', 'address', 'domain', 'legal_form', 'name'])
def test_sidakis_conflicts_are_vetoes(production, monkeypatch, caplog, problem):
    app, path, ids, _, _ = production
    docs, _ = sidakis(production, monkeypatch)
    blocks = docs[1]['excerpts']
    if problem == 'phone': blocks[3] = 'Tel: 718-431-9999'
    if problem == 'zip': blocks[2] = 'Astoria, NY 99999'
    if problem == 'state': blocks[2] = 'Astoria, CA 11105'
    if problem == 'address': blocks[1] = '999 Other Road'
    if problem == 'domain': blocks.insert(4, 'Website: https://unrelated.example')
    if problem == 'legal_form': blocks[0] = 'Sidakis Insurance Agency LLC'
    if problem == 'name':
        blocks[0] = 'Unrelated Agency'
        app.config['PREPARATION_DEPENDENCIES']['completion_transport'].citation_mode = 'identity_conflict'
    assert start(app, ids[0]).status_code == 303
    saved = packet(path)[1]
    assert saved['payload']['identity_status'] in ('held', 'conflicting')
    assert saved['stages']['opportunities']['outcome'] == 'skipped'
    result = confirm(app)
    assert result.status_code == 409
    assert b'material_identity_contradiction' in result.data
    assert 'Review operation refused: material_identity_contradiction' in caplog.text
    assert packet(path)[1]['revision'] == 0


def test_sidakis_retained_revalidation_continues_without_original_research(production, monkeypatch):
    import nonprofit_leadgen.research_identity as identity
    app, path, ids, backend, _ = production
    sidakis(production, monkeypatch, acquire=True)
    with monkeypatch.context() as old:
        old.setattr(identity, 'preparation_name_candidate', lambda *a: (_ for _ in ()).throw(ValueError('historical stop')))
        assert start(app, ids[0]).status_code == 303
    assert reuse(app).status_code == 303
    saved = packet(path, 2)[1]
    assert saved['payload']['identity_status'] == 'provisional'
    assert saved['payload']['opportunity']['answer']['opportunities']
    assert confirm(app, rid=2).status_code == 303
    assert backend.research.call_count == 1


@pytest.mark.parametrize('problem,code', [('revision', 'stale_review_revision'),
    ('reviewer', 'identity_confirmation_required'), ('note', 'identity_confirmation_required'),
    ('context', 'identity_confirmation_required'), ('hold', 'current_review_hold'),
    ('accounting', 'current_review_hold'), ('missing', 'missing_identity_evidence')])
def test_review_diagnostics_are_actionable(production, monkeypatch, caplog, problem, code):
    app, path, ids, _, _ = production
    docs, _ = sidakis(production, monkeypatch)
    if problem == 'missing':
        for d in docs: d['excerpts'] = ['Sidakis Insurance Agency, Inc.']
    start(app, ids[0])
    changes = {}
    if problem in ('reviewer', 'note'): changes[problem] = ''
    if problem == 'context': changes['identity_context_confirmed'] = ''
    if problem == 'hold':
        with closing(connect(path)) as db, db:
            db.execute("UPDATE organizations SET suppression_reason='Excluded'")
    if problem == 'accounting':
        with closing(connect(path)) as db:
            Path(p.journals(db)[0], 'unsettled-reserved.json').write_text('{}')
    result = confirm(app, revision=99 if problem == 'revision' else 0, **changes)
    assert result.status_code == 409 and code.encode() in result.data
    assert 'Review operation refused: ' + code in caplog.text
    assert packet(path)[1]['revision'] == 0


@pytest.mark.parametrize('change', ['document_hash', 'excerpt_hash', 'url', 'excerpt', 'index', 'duplicate'])
def test_adjudication_reference_integrity_and_endpoint_diagnostic(production, monkeypatch, caplog, change):
    app, path, ids, _, _ = production
    sidakis(production, monkeypatch, acquire=True)
    start(app, ids[0])
    assert confirm(app).status_code == 303
    row, saved = packet(path)
    adjudication = copy.deepcopy(saved['identity_decision']['adjudication'])
    sources = copy.deepcopy(saved['stages']['verification']['sources'])
    ref = adjudication['source_refs'][0]
    doc = next(d for d in sources if d['document_id'] == ref['document_id'])
    if change == 'document_hash': ref['document_sha256'] = '0' * 64
    if change == 'excerpt_hash': ref['excerpt_sha256'] = '0' * 64
    if change == 'url': doc.update(url='https://foreign.example', requested_url='https://foreign.example')
    if change == 'excerpt': doc['excerpts'][ref['excerpt_index']] = 'Changed evidence'
    if change == 'index': ref['excerpt_index'] = 1000
    if change == 'duplicate': adjudication['source_refs'].append(copy.deepcopy(ref))
    with closing(connect(path)) as db:
        run = dict(db.execute('SELECT * FROM research_runs').fetchone())
    diagnostic = json.loads(run['diagnostics_json'])
    candidate = json.loads(diagnostic['output_text'])
    with pytest.raises(ValueError, match='invalid_identity_source_reference'):
        adjudicated_name(run, diagnostic, candidate, adjudication, sources, preparation=True)
    # The same immutable decision is rechecked by the endpoint's guard.
    if change in ('document_hash', 'excerpt_hash', 'index', 'duplicate'):
        saved['identity_decision']['adjudication'] = adjudication
        with closing(connect(path)) as db, db:
            db.execute('UPDATE prospect_reviews SET details_json=?', (json.dumps(saved),))
        result = confirm(app, revision=1)
        assert result.status_code == 409 and b'invalid_identity_source_reference' in result.data
        assert 'Review operation refused: invalid_identity_source_reference' in caplog.text


def test_unselected_zip_is_missing_evidence_not_a_contradiction(production, monkeypatch):
    app, path, ids, _, _ = production
    docs, _ = sidakis(production, monkeypatch)
    for d in docs: d['excerpts'] = ['Sidakis Insurance Agency, Inc.']
    start(app, ids[0])
    receipt = packet(path)[1]['stages']['verification']
    name = next(r for r in receipt['receipts'] if r['target']['category'] == 'name_corroboration')
    reasons = []
    assert not name_corroboration_supported(name, name['target'], receipt['sources'], provisional=True, failure_reasons=reasons)
    assert reasons and not any('ZIP' in r or 'conflict' in r.casefold() for r in reasons)


def test_acquired_reference_hash_regression_independent_of_block_selection(production, monkeypatch):
    app, path, ids, _, _ = production
    deps, _, transport = configure(production, status='partially_supported')
    pages = {d['url']: ('<p>' + escape(d['excerpts'][0]) + '</p>').encode() for d in deps['documents']}
    monkeypatch.setattr(v, '_fetch_html', lambda url, *a, **k: (pages[url], url))
    deps.update(documents=[], acquire=True)
    start(app, ids[0])
    assert packet(path)[1]['payload']['identity_status'] == 'provisional'
    posts = len(transport.posts)
    assert confirm(app).status_code == 303
    assert len(transport.posts) == posts


def test_review_diagnostics_never_echo_exception_payloads(production, monkeypatch, caplog):
    from nonprofit_leadgen import persistent_reviews
    app = production[0]
    payload = 'untrusted-secret-or-source-payload'
    def fail(*args):
        raise ValueError(payload)
    monkeypatch.setattr(persistent_reviews, 'apply', fail)
    result = confirm(app)
    assert result.status_code == 409 and b'invalid_review_request' in result.data
    assert payload not in result.text and payload not in caplog.text
    assert 'Review operation refused: invalid_review_request' in caplog.text


def test_split_publisher_footer_is_not_prospect_contact_evidence(production, monkeypatch):
    app, path, ids, _, _ = production
    docs, _ = sidakis(production, monkeypatch)
    docs[1]['excerpts'][7:] = ['Travelers customer service', '999 Other Road',
                              'Hartford, CT 06183', '800-555-0100']
    start(app, ids[0])
    assert packet(path)[1]['payload']['identity_status'] == 'provisional'
    assert confirm(app).status_code == 303
