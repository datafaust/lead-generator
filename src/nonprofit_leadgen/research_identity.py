"""Descriptive name relationships, preparation corroboration and human replay.

These functions never overwrite canonical identity. Source text is untrusted data;
historical replay still requires an explicit operator-supplied adjudication.
"""
import hashlib
import json
import re
from difflib import SequenceMatcher
from urllib.parse import urlsplit
from datetime import datetime, timezone

NAME_VERSION = 'name-relationship-2'
# No transliteration, fuzzy matching, general punctuation stripping or Unicode folding.
SUFFIX = re.compile(r'^(?P<base>.+?)(?:, *| +)(?P<suffix>inc\.?|incorporated|llc|l\.l\.c\.|pllc|p\.l\.l\.c\.)$', re.I)
DESIGNATOR = re.compile(r'(?:inc\.?|incorporated|llc|l\.l\.c\.|pllc|p\.l\.l\.c\.)', re.I)
SPACE = re.compile(r'[ \t\r\n]+')


def sha256(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True, allow_nan=False))


def classify_names(claimed, reported):
    result = dict(version=NAME_VERSION, claimed=claimed, reported=reported,
                  classification='unclassifiable', acceptance='unresolved', differing_tokens={})
    def normalize(value):
        if (not isinstance(value, str) or not 0 < len(value) <= 300
                or any(ord(c) < 32 and c not in '\t\r\n' for c in value)
                or any(ord(c) > 126 for c in value)):
            return None
        normalized = SPACE.sub(' ', value).strip().lower()
        return normalized if any(c.isalnum() for c in normalized) else None
    left, right = normalize(claimed), normalize(reported)
    if left is None or right is None:
        return result
    def split(value):
        match = SUFFIX.fullmatch(value)
        if match:
            base = match['base']
            suffix = match['suffix']
            # Empty/designator-only bases and stacked legal forms are ambiguous.
            if not any(c.isalnum() for c in base) or DESIGNATOR.fullmatch(base.strip(', ')) or SUFFIX.fullmatch(base):
                return None, suffix
            return base, suffix
        if DESIGNATOR.fullmatch(value):
            return None, value
        return value, None
    lb, ls = split(left); rb, rs = split(right)
    differing = dict(claimed=[], reported=[])
    left_tokens, right_tokens = left.split(), right.split()
    for tag, i, j, k, end in SequenceMatcher(None, left_tokens, right_tokens, autojunk=False).get_opcodes():
        if tag != 'equal':
            differing['claimed'].extend(left_tokens[i:j])
            differing['reported'].extend(right_tokens[k:end])
    result.update(normalized_claimed=left, normalized_reported=right,
                  claimed_suffix=ls, reported_suffix=rs,
                  differing_tokens=differing)
    if not lb or not rb:
        return result
    if left == right:
        result['classification'] = 'normalized_equal'
    elif lb == rb and ((ls is None) != (rs is None) or
            (ls and rs and ls.replace('.', '').replace('incorporated', 'inc') ==
             rs.replace('.', '').replace('incorporated', 'inc'))):
        result['classification'] = 'legal_suffix_variant'
    else:
        result['classification'] = 'material_difference'
    return result


def preparation_name_relationship(claimed, reported):
    """Narrow punctuation variants, without changing historical replay policy."""
    relation = classify_names(claimed, reported)
    if relation['classification'] == 'material_difference':
        # Preserve word boundaries, ampersands, hyphens and every substantive token.
        clean = lambda s: s.translate(str.maketrans('', '', ".,'"))
        punctuated = classify_names(clean(claimed), clean(reported))
        if punctuated['classification'] in ('normalized_equal', 'legal_suffix_variant'):
            return dict(relation, classification='punctuation_variant')
    return relation


def preparation_name_candidate(db, run_id):
    """Read-only eligibility for a new attempt's name-only derived verification."""
    from .research_diagnostics import revalidate, validate_retention, parse_original
    from .research_schema import validate_dossier
    from .website_check import research_source_restricted
    row = db.execute('SELECT * FROM research_runs WHERE run_id=?', (run_id,)).fetchone()
    if row is None or row['status'] not in ('completed', 'incomplete') or row['error_code'] is not None:
        raise ValueError('retained name-only research required')
    diagnostic = json.loads(row['diagnostics_json'])
    validate_retention(diagnostic)
    replay = revalidate(db, run_id)
    errors = replay['errors']
    if (any(e['code'] != 'identity_name_differs' for e in errors)
            or bool(errors) != (row['status'] == 'incomplete')
            or errors != diagnostic['errors']):
        raise ValueError('independent identity or evidence hold')
    candidate, evidence, _ = validate_dossier(parse_original(diagnostic['output_text']), diagnostic['citations'])
    if (candidate != json.loads(row['dossier_json']) or json.loads(row['citations_json']) != diagnostic['citations']
            or [{k: v for k, v in e.items() if k != 'researched_at'} for e in evidence]
               != [{k: v for k, v in e.items() if k != 'researched_at'} for e in json.loads(row['evidence_json'])]):
        raise ValueError('inconsistent retained research')
    from .research import prepare_input, input_fingerprint
    current = prepare_input(db, row['organization_id'])
    claims = dict(diagnostic['identity_claims'])
    if (row['input_fingerprint'] != input_fingerprint(db, row['organization_id'])
            or any(claims.get(k) != current.get(k) for k in ('name', 'website'))):
        raise ValueError('changed organization identity')
    claims.update({k: current[k] for k in ('city', 'state', 'zip_code') if current.get(k)})
    if claims.get('name') == candidate['organization_identity']['name']:
        raise ValueError('no name variation')
    relation = preparation_name_relationship(claims.get('name'), candidate['organization_identity']['name'])
    if relation['classification'] not in ('normalized_equal', 'legal_suffix_variant', 'punctuation_variant'):
        raise ValueError('material or ambiguous name difference')
    urls = ([e['url'] for e in candidate['evidence']] + [c['url'] for c in diagnostic['citations']]
            + [p['url'] for p in candidate['investigated_pages']])
    if any(research_source_restricted(u) for u in urls):
        raise ValueError('restricted evidence')
    return candidate, claims, relation


def name_corroboration_target(run_id, dossier, claims):
    identity = dossier['organization_identity']
    evidence = {e['id']: e for e in dossier['evidence']}
    locality = {k: claims[k] for k in ('city', 'state', 'zip_code') if claims.get(k)}
    return dict(claim_id=f'run{run_id}-name-corroboration', claim_path='organization_identity.name',
        category='name_corroboration', priority=0, evidence_ids=identity['evidence_ids'],
        candidate_source_urls=sorted({evidence[e]['url'] for e in identity['evidence_ids']}),
        original_claim=dict(claimed=claims['name'], reported=identity['name'], website=claims.get('website', ''), locality=locality),
        claim=(f'Assess whether {claims["name"]!r} and {identity["name"]!r} identify the same business, '
               f'consistent with imported locality {json.dumps(locality)} and website {claims.get("website")!r}. '
               'Full support requires first-party and independent third-party publication of the same '
               'full street address and telephone, with the listing identifying that website. '
               'Report partial support when independent commercial or professional publishers name '
               'the business and agree on full address, locality and available telephone without '
               'first-party website evidence. This supports provisional association, never verified '
               'website ownership. Missing website ownership alone is not a contradiction. '
               'Conflicting names, legal forms, addresses, phones or domains, branch versus parent '
               'ambiguity, or unrelated businesses require explicit explanation; material conflict '
               'requires contradicted. Missing association evidence requires insufficient_evidence.'))


STREET = re.compile(r'(?<![\w-])\d+(?:-\d+)?[A-Za-z]?[ \t]+(?:[A-Za-z0-9]+[ \t]+){1,6}?'
                    r'(?:Street|St|Avenue|Ave|Av|Road|Rd|Boulevard|Blvd|Drive|Dr|Lane|Ln|Way|Court|Ct)\b', re.I)


def street_addresses(text):
    from .verification_checks import normalized
    addresses = set()
    for street in STREET.findall(text):
        address = normalized(street).rstrip('.')
        for long, short in (('street', 'st'), ('avenue', 'ave'), ('av', 'ave'), ('road', 'rd'),
                            ('boulevard', 'blvd'), ('drive', 'dr'), ('lane', 'ln'), ('court', 'ct')):
            address = re.sub(r'\b' + long + r'$', short, address)
        addresses.add(address)
    return addresses


def office_sections(text):
    """Keep a street and its following locality/contact fields together."""
    starts = [m.start() for m in STREET.finditer(text)]
    return [text[start:end] for start, end in zip(starts, starts[1:] + [len(text)])]


def prospect_identity_indices(doc, names, website):
    """Select named passages and associated address/contact runs, never page text.

    First-party footer names can anchor distant contact sections. This is
    publication association only: it does not establish ownership of the domain.
    Publisher listings still require a preceding prospect heading.
    """
    def named(block):
        text = SPACE.sub(' ', block.translate(str.maketrans('', '', ".,'")).casefold()).strip()
        return any(re.search(r'(?<!\w)' + re.escape(name) + r'(?!\w)', text) for name in names)
    blocks = doc['excerpts']
    anchors = [i for i, block in enumerate(blocks) if named(block)]
    selected = set(anchors)
    source_host = (urlsplit(doc['url']).hostname or '').removeprefix('www.')
    host = (urlsplit(website).hostname or '').removeprefix('www.')
    first_party = bool(host and source_host == host)
    parts = source_host.split('.')
    publisher_names = {parts[0], parts[-2] if len(parts) > 1 else parts[0]}
    def publisher_content(block):
        return (not named(block) and any(re.search(r'\b' + re.escape(publisher)
            + r'\s+(?:customer service|corporate|headquarters|support)\b', block, re.I)
            for publisher in publisher_names))
    field = re.compile(r'\b(?:address|phone|telephone|tel|fax|website|suite|ste|unit|apt)\b|'
                       r'\d{5}|https?://|\d[\d ().+-]{7,}\d', re.I)
    for i, block in enumerate(blocks):
        if (street_addresses(block) and not publisher_content(block)
                and any((0 <= i - anchor <= 20 or first_party)
                        and not any(publisher_content(b) for b in blocks[min(i, anchor):max(i, anchor)])
                        for anchor in anchors)):
            selected.add(i)
            for j in range(i + 1, min(i + 6, len(blocks))):
                if publisher_content(blocks[j]):
                    break
                if field.search(blocks[j]):
                    selected.add(j)
                elif not first_party:
                    break
    return sorted(selected)


PHONE = r'(?<!\d)(?:\+?1[ .-]?)?\(?\d{3}\)?[ .-]?\d{3}[ .-]?\d{4}(?!\d)'


def identity_phones(text):
    # Fax labels apply to their number, including split label/value blocks; a fax
    # beside a telephone is not a second assertion about the prospect's telephone.
    text = re.sub(r'\bfax(?: number)?\s*:?\s*' + PHONE, '', text, flags=re.I)
    return {re.sub(r'\D', '', p)[-10:] for p in re.findall(PHONE, text)}


def name_corroboration_supported(row, target, documents, *, provisional=False, human_confirmed=False, supporting_rows=(), failure_reasons=None):
    """Acquired publication gates remain independent of the semantic judgment.

    Provisional preparation still requires independent publication. Only explicit
    human adjudication may use first-party name, website and office association.
    """
    def reject(reason):
        if failure_reasons is not None:
            failure_reasons.append(reason)
        return False
    from . import verification_checks as checks
    from .website_check import research_source_restricted
    if provisional:
        if row['status'] not in ('supported', 'partially_supported', 'insufficient_evidence'):
            return reject('Semantic name support is not eligible.')
    elif row['status'] != 'supported' or row.get('local_validation') != 'passed':
        return reject('Full semantic support and local validation are required.')
    docs = {d['document_id']: d for d in documents}
    def name_text(value):
        return SPACE.sub(' ', value.translate(str.maketrans('', '', ".,'")).casefold()).strip()
    names = [name_text(target['original_claim'][k]) for k in ('claimed', 'reported')]
    def named(text):
        return any(re.search(r'(?<!\w)' + re.escape(name) + r'(?!\w)', name_text(text)) for name in names)
    def prospect_blocks(doc):
        return [doc['excerpts'][i] for i in prospect_identity_indices(
            doc, names, target['original_claim']['website'])]
    host = (urlsplit(target['original_claim']['website']).hostname or '').removeprefix('www.')
    urls = set(target['candidate_source_urls'])
    # Reuse publication evidence, never another claim's conclusion about identity.
    # Only original identity/location claims and their own bound citations qualify.
    for support in supporting_rows:
        t = support['target']
        if t['category'] == 'name_corroboration' and (support['status'] in ('contradicted', 'source_mismatch')
                or support['status'] == 'invalid_verification_output' and support.get('semantic_assessment') == 'attempted'
                and support.get('diagnostic', {}).get('code') != 'preparation_budget_exhausted'):
            return reject('An identity claim conflicts with the prospect or is invalid.')
        if not (t['category'] == 'identity' or t['claim_path'].startswith('locations[')):
            continue
        if support['status'] in ('contradicted', 'source_mismatch'):
            return reject('An identity or location claim conflicts with the prospect.')
        if support['status'] != 'supported':
            continue
        for citation in support['citations']:
            doc = docs.get(citation['document_id'])
            index = citation['excerpt_index']
            if (doc and 0 <= index < len(doc['excerpts']) and citation['quote'] == doc['excerpts'][index]
                    and any(checks.source_matches(doc, u) for u in t['candidate_source_urls'])):
                urls.update(u for u in t['candidate_source_urls'] if checks.source_matches(doc, u))
    relevant = [d for d in documents if any(checks.source_matches(d, u) for u in urls)]
    if not relevant or any(d['incomplete'] for d in relevant):
        return reject('Source acquisition is missing or incomplete.')  # Incomplete acquisition differs from bounded semantic selection.
    relevant_blocks = {d['document_id']: prospect_blocks(d) for d in relevant}
    locality = target['original_claim']['locality']
    def local_text(value):
        return re.sub(r'\bnew york\b', 'ny', value.casefold())
    def contains(text, value, postal=False):
        value = local_text(value).split('-')[0] if postal else local_text(value)
        return bool(re.search(r'(?<!\w)' + re.escape(value) + r'(?!\w)', local_text(text)))
    def matches_fields(text):
        return all(contains(text, locality[k], k == 'zip_code')
                   for k in ('state', 'zip_code') if locality.get(k))
    # Queens neighborhood names may replace the borough in postal addresses.
    # Require the imported Queens ZIP and explicit NY publication. Automatic
    # corroboration also requires independently repeated street/locality evidence.
    queens_addresses = {}
    def published_city(text):
        return set(re.findall(r'([a-z]+(?:[ \t]+[a-z]+){0,3}),\s*ny\s+'
                              + re.escape(locality.get('zip_code', '').split('-')[0]) + r'(?!\d)', local_text(text)))
    for doc in relevant:
        text = '\n'.join(relevant_blocks[doc['document_id']])
        if (local_text(locality.get('city', '')) == 'queens'
                and re.fullmatch(r'11\d{3}(?:-\d{4})?', locality.get('zip_code', ''))
                and matches_fields(text) and contains(text, 'NY')):
            for address in street_addresses(text):
                for city in published_city(text):
                    queens_addresses.setdefault((address.replace('-', '', 1), city), set()).add(urlsplit(doc['url']).hostname)
    corroborated = {a for a, hosts in queens_addresses.items() if len(hosts) >= 2 or human_confirmed and host in hosts}
    def matches_locality(text):
        return matches_fields(text) and (not locality.get('city') or contains(text, locality['city'])
            or any(address.replace('-', '', 1) == other.replace('-', '', 1)
                   and city in published_city(text)
                   for address in street_addresses(text) for other, city in corroborated) and contains(text, 'NY'))
    # Compact Queens numbers need an explicitly hyphenated counterpart and NY/ZIP context.
    hyphenated = set()
    for doc in relevant:
        text = '\n'.join(relevant_blocks[doc['document_id']])
        if (contains(text, 'NY')
                and re.fullmatch(r'11\d{3}(?:-\d{4})?', locality.get('zip_code', ''))
                and matches_locality(text)):
            hyphenated.update(street_addresses(text))
    def addresses_in(text):
        addresses = street_addresses(text)
        if matches_locality(text):
            for address in list(addresses):
                equivalents = [counterpart for counterpart in hyphenated
                    if '-' in counterpart.split(' ', 1)[0] and address == counterpart.replace('-', '', 1)]
                if len(equivalents) == 1:
                    addresses.remove(address)
                    addresses.add(equivalents[0])
        return addresses
    # An additional office is not a contradictory assertion about the imported
    # office. Exclude it only when first-party publication establishes both offices
    # and its own explicit locality differs. Unlocated extra addresses stay blocked.
    first_party_offices = [section for d in relevant
        if (urlsplit(d['url']).hostname or '').removeprefix('www.') == host
        for section in office_sections('\n'.join(relevant_blocks[d['document_id']]))]
    has_local_office = any(matches_locality(s) for s in first_party_offices)
    local_addresses = set().union(*(street_addresses(s) for s in first_party_offices if matches_locality(s)))
    def office_text(text):
        sections = office_sections(text)
        if not sections:
            return text
        prefix = text[:STREET.search(text).start()]
        kept = []
        for section in sections:
            other_postal = re.search(r'\b(?:[A-Z]{2}|New York)\s+\d{5}(?:-\d{4})?\b', section, re.I)
            if (has_local_office and other_postal and not matches_fields(section)
                    and not street_addresses(section) & local_addresses
                    and any(street_addresses(section) == street_addresses(s)
                            and other_postal.group().casefold() in s.casefold()
                            for s in first_party_offices)):
                continue
            kept.append(section)
        return prefix + '\n'.join(kept)
    reported = name_text(target['original_claim']['reported'])
    base = re.sub(r' (inc|incorporated|llc|pllc)$', '', reported)
    legal_forms = set()
    for text in [reported, *(name_text(x) for blocks in relevant_blocks.values() for x in blocks)]:
        for suffix in re.findall(r'(?<!\w)' + re.escape(base) + r' (incorporated|inc|llc|pllc)(?!\w)', text):
            legal_forms.add('inc' if suffix == 'incorporated' else suffix)
    if len(legal_forms) > 1:
        return reject('Conflicting prospect legal forms were published.')
    if any(re.search(r'\b(parent|subsidiary|separate business)\b|\bbranch (?:of|identity)\b', x, re.I)
                           for blocks in relevant_blocks.values() for x in blocks):
        return reject('Prospect branch or parent identity is ambiguous.')
    first, third, independent, observed, units, websites = [], [], [], [], set(), set()
    human_first = False
    missing_locality = []
    for doc in relevant:
        document_id = doc['document_id']
        if (doc['incomplete'] or any(research_source_restricted(doc[k]) for k in ('url', 'requested_url'))
                or any(checks.INJECTION.search(x) for x in doc['excerpts'])):
            return reject(f'{document_id}: Source is incomplete, restricted or contains injection content.')
        stamp = datetime.fromisoformat(doc['retrieved_at'])
        if stamp.tzinfo is None or not 0 <= (datetime.now(timezone.utc) - stamp).days <= 365:
            return reject(f'{document_id}: Source timestamp is stale or invalid.')
        blocks = relevant_blocks[document_id]
        text = '\n'.join(blocks)
        postal = target['original_claim']['locality'].get('zip_code')
        # A source must actually name this organization, not merely share a domain.
        if not named(text):
            continue
        websites.update((urlsplit(u.rstrip('.,')).hostname or '').removeprefix('www.')
                        for u in re.findall(r'\bwebsite:\s*(https?://[^\s]+)', text, re.I))
        if len(websites) > 1 or host and any(site != host for site in websites):
            return reject(f'{document_id}: Conflicting prospect website domains were published.')
        text = office_text(text)
        blocks = office_sections(text) or [text]
        published_zips = set(re.findall(
            r'\b(?:[A-Z]{2}|New York|ZIP(?: code)?\s*:?)\s+(\d{5}(?:-\d{4})?)\b', text, re.I))
        published_zips.update(b.strip() for b in blocks if re.fullmatch(r'\d{5}(?:-\d{4})?', b.strip()))
        if postal and any(z.split('-')[0] != postal.split('-')[0] for z in published_zips):
            return reject(f'{document_id}: Prospect address conflicts with the imported ZIP.')
        published_states = re.findall(r'\b([A-Z]{2}|New York)\s+\d{5}(?:-\d{4})?\b', text, re.I)
        if locality.get('state') and any(local_text(state) != local_text(locality['state']) for state in published_states):
            return reject(f'{document_id}: Prospect address conflicts with imported locality.')
        phones = identity_phones(text)
        # Full address meaning and contradictions are checked semantically; require
        # an acquired street address as well as telephone before considering support.
        for block in blocks:
            if (street_addresses(block) and re.search(r'\b\d{5}(?:-\d{4})?\b', block)
                    and not matches_locality(block)):
                return reject(f'{document_id}: Prospect address conflicts with imported locality.')  # A matching city elsewhere cannot repair a conflicting address.
        addresses = addresses_in(text)
        item = (phones, addresses)
        observed.append(item)
        units.update(re.findall(r'\b(?:suite|ste|unit|apartment|apt)\.?\s*#?\s*([A-Za-z0-9-]+)\b', text.casefold()))
        source_host = (urlsplit(doc['url']).hostname or '').removeprefix('www.')
        # A professional publisher must describe its relationship to this business.
        # Different URLs or generic directory entries alone are not corroboration.
        professional = re.search(r'\b(?:appointed|authorized|independent(?: insurance)?) (?:agent|agency)\b|'
                                 r'\b(?:member of|licensed (?:agency|broker|professional)|registered with|agent representing)\b', '\n'.join(doc['excerpts']), re.I)
        full_locality = matches_locality(text)
        if host and source_host == host and full_locality and addresses and named('\n'.join(relevant_blocks[document_id])):
            human_first = True
        if addresses and locality and not full_locality:
            missing_locality.append(document_id)
        if (provisional and professional and full_locality and addresses
                and source_host and (not host or source_host != host and
                    not source_host.endswith('.' + host) and not host.endswith('.' + source_host))):
            independent.append((source_host, phones, addresses, name_text(text)))
        if not provisional:
            cited = office_text('\n'.join(c['quote'] for c in row['citations'] if c['document_id'] == document_id
                              and c['quote'] in relevant_blocks[document_id]))
            item = (identity_phones(cited), addresses_in(cited))
            text = cited
        if host and urlsplit(doc['url']).hostname.removeprefix('www.') == host:
            published = re.sub(r'\bincorporated\b', 'inc', name_text(text))
            reported_name = re.sub(r'\bincorporated\b', 'inc', reported)
            if re.search(r'(?<!\w)' + re.escape(reported_name) + r'(?!\w)', published):
                first.append(item)
        else:
            source_host = urlsplit(doc['url']).hostname.removeprefix('www.')
            if (host and not source_host.endswith('.' + host) and not host.endswith('.' + source_host)
                    and (re.search(r'(?<![\w.-])(?:www\.)?' + re.escape(host) + r'(?![\w.-])', text, re.I)
                         or provisional and professional and full_locality and addresses)):
                third.append(item)
    if len(units) > 1:
        return reject('Conflicting prospect suite or unit numbers; review the published office units.')
    addresses = set().union(*(b for _, b in observed))
    if not addresses:
        return reject('Prospect street address evidence is missing; review the agency address blocks.')
    if len(addresses) > 1:
        return reject('Conflicting prospect street addresses; review the agency address blocks.')
    if len(set().union(*(a for a, _ in observed))) > 1:
        return reject('Conflicting prospect telephone numbers; review the agency contact blocks.')
    if missing_locality:
        return reject('Prospect locality evidence is missing or could not be corroborated.')
    if human_confirmed and human_first:
        return True
    if any(re.search(r'\b(?:powered by|data (?:provided|supplied) by|syndicated|copied from)\b',
                     x, re.I) for d in relevant for x in d['excerpts']):
        return reject('Publisher provenance indicates copied or syndicated evidence; acquire independent accounts.')
    if provisional and independent:
        # Require independent publisher provenance and non-copied accounts. A
        # shared address without compatible names, locality and phones is unsafe.
        addresses = set().union(*(b for _, _, b, _ in independent))
        phones = set().union(*(a for _, a, _, _ in independent))
        def publisher(hostname):
            parts = hostname.split('.')
            return '.'.join(parts[-3:] if parts[-2:] in (['co', 'uk'], ['com', 'au']) else parts[-2:])
        for i, (left, _, _, text) in enumerate(independent):
            for right, _, _, other in independent[i + 1:]:
                if (publisher(left) != publisher(right) and len(addresses) == 1 and len(phones) <= 1
                        and SequenceMatcher(None, text, other, autojunk=False).ratio() < .85):
                    return True
    supported = (len(set().union(*(b for _, b in first + third))) == 1
            and any(b & d and (a & c or provisional and (not a or not c))
                    for a, b in first for c, d in third))

    return supported or reject('Insufficient independent publisher or first-party address and telephone corroboration.')


def adjudicated_name(row, diagnostic, candidate, adjudication, sources, *, preparation=False, locality=None, supporting_rows=(), failure_reasons=None):
    """Validate explicit human decision, immutable bindings and acquired block refs.

    Reject on any ambiguity. This resolves only identity_name_differs; domain,
    conflict, structural and evidence errors remain independent vetoes.
    """
    from .verification import validate_documents
    from .website_check import research_source_restricted
    required = {'version', 'scope', 'organization_id', 'run_id', 'input_sha256', 'output_sha256',
                'diagnostic_sha256', 'reviewer', 'reviewed_at', 'rationale', 'disposition',
                'context_confirmed', 'contradictions', 'source_refs'}
    a = adjudication
    def reject(code='invalid, stale or unsupported identity adjudication'):
        raise ValueError(code)
    if not isinstance(a, dict) or set(a) != required or len(json.dumps(a).encode()) > 32000:
        reject()
    if (type(a['version']) is not int or a['version'] != 1 or a['scope'] != 'identity_name_only'
            or type(a['run_id']) is not int or a['run_id'] != row['run_id']
            or a['organization_id'] != row['organization_id']
            or a['input_sha256'] != row['input_fingerprint']
            or a['output_sha256'] != sha256(diagnostic['output_text'])
            or a['diagnostic_sha256'] != digest(diagnostic)):
        reject()
    for field, bound in (('reviewer', 200), ('rationale', 4000), ('reviewed_at', 80)):
        if not isinstance(a[field], str) or not 1 <= len(a[field].strip()) <= bound:
            reject()
    try:
        stamp = datetime.fromisoformat(a['reviewed_at'])
        started = datetime.fromisoformat(row['completed_at'])
        if stamp.tzinfo is None or started.tzinfo is None or not started <= stamp <= datetime.now(timezone.utc):
            reject()
    except (ValueError, TypeError):
        reject()
    if (a['disposition'] not in ('approved', 'rejected', 'unresolved')
            or type(a['context_confirmed']) is not bool or not isinstance(a['contradictions'], list)):
        reject()
    if (row['status'] not in (('incomplete', 'completed') if preparation else ('incomplete',)) or row['error_code'] not in (None, 'dossier_validation_failed')
            or diagnostic.get('completion_status') != 'completed' or not diagnostic.get('output_complete')
            or diagnostic.get('text_origin') != 'model' or diagnostic.get('artifact_version') != 1
            or row['schema_version'] != 1):
        reject()
    from .research_diagnostics import validate_retention
    validate_retention(diagnostic)
    docs = {d['document_id']: d for d in validate_documents(sources)}
    refs = a['source_refs']
    if not isinstance(refs, list) or not 1 <= len(refs) <= 20:
        reject('missing_identity_evidence')
    seen = set()
    urls_to_check = ([e['url'] for e in candidate['evidence']]
                     + [p['url'] for p in candidate['investigated_pages']]
                     + [c['url'] for c in diagnostic['citations']])
    if any(research_source_restricted(u) for u in urls_to_check):
        reject()
    urls = {e['url'] for e in candidate['evidence'] if preparation or e['source_type'] == 'first_party'}
    website = diagnostic.get('identity_claims', {}).get('website')
    claimed_host = urlsplit(website or '').hostname
    if not preparation and not claimed_host:
        reject()
    acquired_blocks = []
    for ref in refs:
        if not isinstance(ref, dict) or set(ref) != {'document_id', 'document_sha256', 'excerpt_index', 'excerpt_sha256'}:
            reject('invalid_identity_source_reference')
        doc = docs.get(ref['document_id'])
        index = ref['excerpt_index']
        if (doc is None or doc['incomplete'] or not (doc['url'] in urls or preparation and doc['requested_url'] in urls)
                or research_source_restricted(doc['url']) or research_source_restricted(doc['requested_url'])
                or type(index) is not int or not 0 <= index < len(doc['excerpts'])
                or (ref['document_id'], index) in seen
                or ref['document_sha256'] != digest(doc)
                or ref['excerpt_sha256'] != sha256(doc['excerpts'][index])):
            reject('invalid_identity_source_reference')
        try:
            retrieved = datetime.fromisoformat(doc['retrieved_at'])
            if retrieved.tzinfo is None or retrieved > stamp:
                reject()
        except (ValueError, TypeError):
            reject()
        source_host = urlsplit(doc['url']).hostname
        if not source_host or not preparation and source_host.removeprefix('www.') != claimed_host.removeprefix('www.'):
            reject()
        acquired_blocks.append(doc['excerpts'][index])
        seen.add((ref['document_id'], index))
    classify = preparation_name_relationship if preparation else classify_names
    relationship = classify(diagnostic.get('identity_claims', {}).get('name'), candidate['organization_identity']['name'])
    # Historical replay requires an acquired first-party name. Preparation also
    # revalidates first-party association and contradictions; annotations alone never qualify.
    from .verification_checks import normalized
    named = any(' ' + normalized(candidate['organization_identity']['name']) + ' ' in
                ' ' + normalized(block) + ' ' for block in acquired_blocks)
    if preparation:
        claims = dict(diagnostic['identity_claims'], **(locality or {}))
        target = name_corroboration_target(row['run_id'], candidate, claims)
        named = name_corroboration_supported(dict(status='partially_supported'),
            target, sources, provisional=True, human_confirmed=True, supporting_rows=supporting_rows, failure_reasons=failure_reasons)
    return (named and a['disposition'] == 'approved' and a['context_confirmed'] and not a['contradictions']
            and relationship['classification'] in (('normalized_equal', 'legal_suffix_variant', 'punctuation_variant')
                                                  if preparation else ('normalized_equal', 'legal_suffix_variant')))
