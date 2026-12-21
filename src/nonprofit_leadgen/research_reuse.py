"""Read-only retained-output eligibility for explicitly authorized preparation."""
import json
from datetime import datetime, timezone, timedelta

from . import research
from .research_continuation import DOSSIER_CONTENT_ERRORS, timestamp
from .research_diagnostics import revalidate, validate_retention, parse_original
from .research_identity import digest, preparation_name_relationship
from .research_schema import SCHEMA_VERSION, validate_dossier
from .research_types import ResearchSettings
from .website_check import research_source_restricted


def candidate(db, run_id, organization_id, campaign):
    """Return a derived candidate, never promote or rewrite the original run.

    Financial reconciliation and current authorization belong to the caller's
    existing preparation gate. This contract is also reapplied by verification
    and human review, before positive use of the retained bytes.
    """
    row = db.execute('SELECT * FROM research_runs WHERE run_id=? AND organization_id=? AND campaign_id=?',
                     (run_id, organization_id, campaign)).fetchone()
    if row is not None and row['prompt_version'] == 'hybrid-research-3.3':
        raise ValueError('hybrid_research_is_unverified')
    if row is None or row['status'] not in ('completed', 'incomplete') or row['error_code'] not in (None, 'dossier_validation_failed'):
        raise ValueError('retained_validation_failure_required')
    diagnostic = json.loads(row['diagnostics_json'])
    validate_retention(diagnostic)
    errors = diagnostic['errors']
    if (bool(errors) != (row['status'] == 'incomplete')
            or any(e['code'] not in DOSSIER_CONTENT_ERRORS | {'identity_name_differs'} for e in errors)):
        raise ValueError('retained_validation_failure_required')
    config = json.loads(row['configuration_json'])
    original = ResearchSettings(**{k: v for k, v in config.items() if k in ResearchSettings.__dataclass_fields__}).validate()
    if (row['schema_version'] != SCHEMA_VERSION or row['backend'] != original.backend
            or row['model'] != original.model or row['prompt_version'] != original.prompt_version
            or research.fingerprint(config) != row['configuration_fingerprint']
            or research.destinations(original) != research.STANDING_DESTINATIONS
            or config.get('public_input_provenance') or config.get('continuation_accounting')):
        raise ValueError('incompatible_retained_research')
    now = datetime.now(timezone.utc)
    if not now - timedelta(days=365) <= timestamp(row['started_at']) <= timestamp(row['completed_at']) <= now:
        raise ValueError('stale_retained_research')
    if original.research_as_of is not None:
        as_of = datetime.fromisoformat(original.research_as_of).replace(tzinfo=timezone.utc)
        if not now.date() - timedelta(days=365) <= as_of.date() <= now.date():
            raise ValueError('stale_retained_research')
    current = research.prepare_input(db, organization_id)
    claims = diagnostic['identity_claims']
    if row['input_fingerprint'] != research.input_fingerprint(db, organization_id):
        raise ValueError('retained_identity_changed')
    if (any(claims.get(k) != current.get(k) for k in ('name', 'website'))
            or json.loads(row['citations_json']) != diagnostic['citations']):
        raise ValueError('retained_provenance_changed')
    replay = dict(revalidate(db, run_id), original_run_sha256=digest(dict(row)),
                  original_validator_version=diagnostic.get('validator_version'),
                  input_sha256=row['input_fingerprint'])
    if any(e['code'] != 'identity_name_differs' for e in replay['errors']):
        return None, None, None, replay
    dossier, evidence, _ = validate_dossier(parse_original(diagnostic['output_text']), diagnostic['citations'])
    if row['dossier_json'] is None and json.loads(row['evidence_json']) != []:
        raise ValueError('inconsistent_retained_research')
    if row['dossier_json'] is not None and (
            dossier != json.loads(row['dossier_json'])
            or [{k: v for k, v in e.items() if k != 'researched_at'} for e in evidence]
               != [{k: v for k, v in e.items() if k != 'researched_at'} for e in json.loads(row['evidence_json'])]):
        raise ValueError('inconsistent_retained_research')
    urls = ([e['url'] for e in dossier['evidence']] + [c['url'] for c in diagnostic['citations']]
            + [p['url'] for p in dossier['investigated_pages']])
    if dossier['organization_identity']['website']:
        urls.append(dossier['organization_identity']['website'])
    if any(research_source_restricted(u) for u in urls):
        raise ValueError('restricted_retained_source')
    claims = dict(claims, **{k: current[k] for k in ('city', 'state', 'zip_code') if current.get(k)})
    relation = preparation_name_relationship(claims.get('name'), dossier['organization_identity']['name'])
    if replay['errors'] and (relation['classification'] not in (
            'normalized_equal', 'legal_suffix_variant', 'punctuation_variant')):
        return None, None, None, replay
    replay = dict(replay, outcome='name_verification_required' if replay['errors'] else 'passed')
    return dossier, claims, relation, replay
