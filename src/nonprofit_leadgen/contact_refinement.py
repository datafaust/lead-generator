"""Offline advisory ranking of trusted, evidence-reviewed contact candidates.

Inputs are local operator/verification annotations, never raw model output. Evidence
verification is an upstream trust boundary: exact quotes prove retained publication,
not truth, current employment, mailbox ownership or purchasing authority. No writes,
network, acceptance or outreach entry point exists here.
"""
import copy
import hashlib
import json
import re
from urllib.parse import urlsplit

from .contacts import email_address

VERSION = 'contact-refinement-1'
# Narrow pilot remit: routing a technology/operations inquiry. Titles confer no
# purchasing authority. Unknown titles stay unclassified instead of fuzzy matching.
ROLE_PRIORITY = {
    'Chief Technology Officer (CTO)': 40,
    'Administrative Manager': 30,
    'Business Operations Assistant': 20,
    'Co-Owner': 30,
    'principal and owner': 30,
    'veterinarian': 10,
}


def text(value, maximum=500, empty=False):
    if (not isinstance(value, str) or len(value) > maximum
            or (not empty and not value.strip())
            or any(ord(c) < 32 for c in value)):
        raise ValueError('invalid_contact_text')
    return value


def evidence(refs, documents, host):
    """Resolve bounded exact references; never fetch a referenced URL."""
    if not isinstance(refs, list) or len(refs) > 12:
        raise ValueError('invalid_contact_references')
    for ref in refs:
        if not isinstance(ref, dict) or set(ref) != {'document_id', 'excerpt_index', 'quote'}:
            raise ValueError('invalid_contact_reference')
        doc = documents.get(ref['document_id'])
        i = ref['excerpt_index']
        if (doc is None or type(i) is not int or i < 0 or i >= len(doc['excerpts'])
                or doc['excerpts'][i] != ref['quote']):
            raise ValueError('unresolved_contact_reference')
        if urlsplit(doc['url']).hostname.removeprefix('www.') != host:
            raise ValueError('contact_source_attribution_mismatch')
        text(ref['quote'], 4000)
    return bool(refs)


def rank_candidates(bundle):
    """Return advisory recommendations; retain all provenance and restrictions.

    A role/channel review must explicitly say source_verified or human_reviewed.
    Association needs its own review and a single supporting block containing both
    person and channel; page-wide co-occurrence never joins people to mailboxes.
    Callers must keep these annotations separate from untrusted dossier assertions.
    """
    if not isinstance(bundle, dict) or bundle.get('version') != 1:
        raise ValueError('invalid_contact_bundle')
    for key in ('organization_id', 'organization_name'):
        text(bundle.get(key), 4000)
    provenance = bundle.get('research_provenance')
    if not isinstance(provenance, dict) or len(json.dumps(provenance, allow_nan=False)) > 12_000:
        raise ValueError('invalid_contact_provenance')
    if type(bundle.get('run_id')) is not int or bundle['run_id'] < 1:
        raise ValueError('invalid_contact_run')
    if bundle.get('identity_status') not in ('confirmed', 'reviewed_alias', 'provisional', 'held'):
        raise ValueError('invalid_contact_identity')
    website = urlsplit(text(bundle.get('verified_website'), 2000))
    if website.scheme not in ('http', 'https') or not website.hostname or website.username or website.password:
        raise ValueError('invalid_contact_website')
    host = website.hostname.removeprefix('www.')
    restrictions = bundle.get('restrictions')
    candidates, docs = bundle.get('candidates'), bundle.get('documents')
    if not isinstance(restrictions, list) or len(restrictions) > 30:
        raise ValueError('invalid_contact_restrictions')
    for restriction in restrictions:
        text(restriction)
    if not isinstance(candidates, list) or len(candidates) > 50 or not isinstance(docs, list) or len(docs) > 20:
        raise ValueError('invalid_contact_bounds')
    documents = {}
    for doc in docs:
        did = text(doc.get('document_id'), 100)
        if did in documents or not isinstance(doc.get('excerpts'), list) or len(doc['excerpts']) > 240:
            raise ValueError('invalid_contact_document')
        url = urlsplit(text(doc.get('url'), 2000))
        if url.scheme not in ('http', 'https') or not url.hostname or url.username or url.password:
            raise ValueError('invalid_contact_source_url')
        text(doc.get('retrieved_at'), 100)
        for quote in doc['excerpts']:
            text(quote, 4000, empty=True)
        if sum(map(len, doc['excerpts'])) > 120_000:
            raise ValueError('oversized_contact_document')
        documents[did] = doc
    ranked, seen = [], set()
    verified = ('source_verified', 'human_reviewed')
    for candidate in candidates:
        if not isinstance(candidate, dict):
            raise ValueError('invalid_contact_candidate')
        row = copy.deepcopy(candidate)
        cid = text(row.get('candidate_id'), 100)
        if cid in seen:
            raise ValueError('duplicate_contact_candidate')
        seen.add(cid)
        name, role = text(row.get('name'), empty=True), text(row.get('role'), empty=True)
        for field in ('role_review', 'channel_review', 'association_review'):
            if row.get(field) not in (*verified, 'unverified'):
                raise ValueError('invalid_contact_review')
        role_refs = row.get('role_refs')
        role_supported = evidence(role_refs, documents, host)
        channel_refs = row.get('channel_refs')
        channel_supported = evidence(channel_refs, documents, host)
        association_refs = row.get('association_refs')
        evidence(association_refs, documents, host)
        confirmed = bool(name and role and role_supported and row['role_review'] in verified)
        role_text = ' '.join(r['quote'] for r in role_refs).casefold()
        if confirmed and (name.casefold() not in role_text or role.casefold() not in role_text):
            raise ValueError('role_not_in_retained_evidence')
        channel = row.get('channel')
        if channel is not None:
            if not isinstance(channel, dict) or set(channel) != {'kind', 'value', 'purpose'}:
                raise ValueError('invalid_contact_channel')
            kind, value = channel['kind'], text(channel['value'])
            if kind not in ('email', 'phone', 'form') or channel['purpose'] not in ('general_inquiry', 'client_service', 'person'):
                raise ValueError('invalid_contact_channel')
            if kind == 'email' and email_address(value) != value:
                raise ValueError('invalid_contact_email')
            if kind == 'phone' and not re.fullmatch(r'[+()0-9 .-]{7,40}', value):
                raise ValueError('invalid_contact_phone')
            if kind == 'form':
                url = urlsplit(value)
                if url.scheme != 'https' or not url.hostname or url.username or url.password:
                    raise ValueError('invalid_contact_form')
            # Published value must occur verbatim, even in a reviewed annotation.
            channel_supported = channel_supported and any(value in r['quote'] for r in channel_refs)
        else:
            channel_supported = False
        public_channel = bool(channel_supported and row['channel_review'] in verified)
        associated = bool(confirmed and public_channel and row['association_review'] in verified
                          and any(name in r['quote'] and channel['value'] in r['quote'] for r in association_refs))
        suitability = ROLE_PRIORITY.get(role, 0) if confirmed else 0
        score = (100 + suitability if associated else
                 80 if public_channel and channel['purpose'] == 'general_inquiry' and not name else
                 suitability if confirmed else 0)
        row.update(confirmed_role=confirmed, verified_contact_association=associated,
                   published_channel_verified=public_channel,
                   inferred_suitability=('possible_technology_or_operations_routing' if suitability >= 20 else
                                         'practice_context_only' if suitability else 'unknown'),
                   purchasing_authority='not_established', score=score,
                   acceptance_status='pending_explicit_human_approval',
                   uncertainty=['Historical source publication; currentness and deliverability untested.',
                                'Role suitability is an inference, not purchasing authority.'])
        ranked.append(row)
    ranked.sort(key=lambda r: (-r['score'], r['candidate_id']))
    eligible = [r for r in ranked if r['score'] >= 80]
    blocked = bool(restrictions or bundle['identity_status'] == 'held')
    result = copy.deepcopy(bundle)
    result.update(ranking_version=VERSION, candidates=ranked,
                  input_sha256=hashlib.sha256(json.dumps(bundle, sort_keys=True, allow_nan=False).encode()).hexdigest(),
                  outcome='recommended_for_human_review' if eligible and not blocked else 'insufficient_evidence',
                  recommended_candidate_id=eligible[0]['candidate_id'] if eligible and not blocked else None,
                  accepted=False, human_approval_required=True,
                  evidence_gaps=['No verified purchasing authority or current deliverability.',
                                 'Confirm channel purpose and recipient before explicit contact acceptance.']
                  + (['Organization association unresolved; candidate only, acceptance blocked.']
                     if bundle['identity_status'] == 'provisional' else [])
                  + (['Identity or operator restriction prevents recommendation.'] if blocked else [])
                  + ([] if eligible else ['No verified person-channel association or general inquiry channel.']))
    return result
