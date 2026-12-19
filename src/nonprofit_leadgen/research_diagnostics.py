"""Bounded local quarantine, never a source of accepted organization facts."""
import copy
import json

from .research_schema import SCHEMA_VERSION, validate_dossier

VALIDATOR_VERSION = 'dossier-validator-3'
OUTPUT_LIMIT = 250_000  # UTF-8 bytes; a prefix is explicitly marked, never replayed.
CANDIDATE_LIMIT = 250_000
CITATIONS_LIMIT = 250_000


def issue(stage, code, path, message, expected=None):
    result = dict(stage=stage, code=code, path=path, message=message)
    if expected is not None:
        result['expected'] = expected
    return result


def artifact(text=None, *, candidate=None, citations=(), completion_status=None, termination_reason=None, text_origin='model'):
    """Only allowlisted model output/normalized metadata, never an HTTP envelope."""
    raw = text.encode('utf-8') if isinstance(text, str) else None
    retained = raw[:OUTPUT_LIMIT].decode('utf-8', errors='ignore') if raw is not None else None
    parsed = None
    if candidate is not None:
        try:
            serialized = json.dumps(candidate, ensure_ascii=True, allow_nan=False)
            if len(serialized.encode()) <= CANDIDATE_LIMIT:
                parsed = json.loads(serialized)
        except (ValueError, TypeError, RecursionError):
            pass
    # Sanitize even callers other than the OpenRouter adapter; discard arbitrary keys.
    from .research_schema import safe_url
    normalized = []
    citation_bytes = 2
    citations_truncated = len(citations) > 150
    for c in citations[:150]:
        if isinstance(c, dict) and safe_url(c.get('url')):
            citation = dict(url=c['url'], title=str(c.get('title', ''))[:500], origin='provider_annotation')
            size = len(json.dumps(citation, ensure_ascii=True).encode()) + 1
            if citation_bytes + size > CITATIONS_LIMIT:
                citations_truncated = True
                break
            normalized.append(citation)
            citation_bytes += size
    def bounded(value):
        return value[:100] if isinstance(value, str) else None
    return dict(artifact_version=1, output_text=retained, output_bytes=len(raw) if raw is not None else None,
        retained_bytes=len(retained.encode()) if retained is not None else 0,
        output_retained=raw is not None, output_complete=raw is not None and len(raw) <= OUTPUT_LIMIT,
        artifact_truncated=raw is not None and len(raw) > OUTPUT_LIMIT, output_limit_bytes=OUTPUT_LIMIT,
        text_origin=text_origin, candidate_json=parsed, candidate_omitted=candidate is not None and parsed is None,
        citations=normalized, citations_truncated=citations_truncated, completion_status=bounded(completion_status), termination_reason=bounded(termination_reason),
        stage=None, errors=[], validator_version=VALIDATOR_VERSION)


def parse_original(text):
    """Strict JSON only. Non-finite constants and excessive nesting are rejected."""
    def invalid_constant(_):
        raise ValueError('non-finite JSON number')
    return json.loads(text, parse_constant=invalid_constant)


def completed_chat(completion):
    """Retained Chat metadata, including OpenAI's native Responses finish label.

    The original Chat writer normalized success from finish_reason=stop with no
    outstanding tools; it retained native_finish_reason verbatim (or explicit
    null). Native 'completed' is corroboration, never a substitute for 'stop'.
    Missing keys are not equivalent to the writer's explicit null.
    """
    return (isinstance(completion, dict)
            and completion.get('endpoint') == 'chat/completions'
            and completion.get('finish_reason') == 'stop'
            and 'native_finish_reason' in completion
            and completion['native_finish_reason'] in (None, 'stop', 'completed'))


def validate_retention(d):
    """Safety/retention contract for positive derived use and continuation."""
    if (not isinstance(d, dict) or type(d.get('artifact_version')) is not int or d['artifact_version'] != 1
            or d.get('completion_status') != 'completed' or 'termination_reason' not in d
            or d['termination_reason'] not in (None, 'stop')
            or d.get('text_origin') != 'model'
            or d.get('systemic') or d.get('security_signal')
            or any(d.get(k) is not True for k in ('output_retained', 'output_complete'))
            or any(d.get(k) is not False for k in ('artifact_truncated', 'citations_truncated', 'candidate_omitted'))
            or not isinstance(d.get('output_text'), str)):
        raise ValueError('unsafe_or_inconsistent_retention')
    # Version-1 Responses artifacts predate Chat metadata. Absence is legitimate;
    # an explicitly present null/malformed/incomplete Chat record is not.
    if 'provider_completion' in d and (d['termination_reason'] != 'stop'
            or not completed_chat(d['provider_completion'])):
        raise ValueError('inconsistent_provider_completion')
    if 'provider_completion' not in d and d['termination_reason'] is not None:
        raise ValueError('missing_chat_completion_metadata')
    size = len(d['output_text'].encode('utf-8'))
    if (type(d.get('output_bytes')) is not int or type(d.get('retained_bytes')) is not int
            or size != d['output_bytes'] or size != d['retained_bytes']
            or d.get('output_limit_bytes') != OUTPUT_LIMIT or not 0 < size <= OUTPUT_LIMIT
            or d.get('candidate_json') != parse_original(d['output_text'])):
        raise ValueError('inconsistent_retained_snapshot')


def inspection(db, run_id):
    row = db.execute('SELECT * FROM research_runs WHERE run_id=?', (run_id,)).fetchone()
    if row is None:
        raise ValueError('unknown research run')
    row = dict(row)
    diagnostic = json.loads(row.get('diagnostics_json') or 'null')
    return dict(run_id=run_id, status=row['status'], error_code=row['error_code'], backend=row['backend'], model=row['model'],
        prompt_version=row['prompt_version'], schema_version=row['schema_version'], metrics=json.loads(row['metrics_json']),
        duration_seconds=row['duration_seconds'], diagnostic=diagnostic,
        original_output_available=bool(diagnostic and diagnostic.get('output_retained') and diagnostic.get('text_origin') == 'model'),
        note=None if diagnostic else 'Original output unavailable; this run predates diagnostic retention')


def revalidate(db, run_id, *, adjudication=None, sources=()):
    """Read-only; imports no backend and never repairs, promotes, or rewrites history."""
    report = inspection(db, run_id)
    d = report['diagnostic']
    result = dict(run_id=run_id, validator_version=VALIDATOR_VERSION, schema_version=SCHEMA_VERSION,
        original_prompt_version=report['prompt_version'], original_schema_version=report['schema_version'],
        original_status=report['status'], promoted=False)
    if not d or not d.get('output_retained') or d.get('text_origin') != 'model':
        return dict(result, outcome='unavailable', errors=[issue('retention', 'output_unavailable', '$', 'Original output is unavailable')])
    if not d['output_complete']:
        return dict(result, outcome='unavailable', errors=[issue('retention', 'artifact_truncated', '$', 'Only an output prefix was retained; cannot reproduce original validation')])
    try:
        candidate = parse_original(d['output_text'])
    except (ValueError, RecursionError):
        return dict(result, outcome='failed', errors=[issue('structured_output', 'invalid_json', '$', 'Output is not valid JSON')])
    try:
        _, _, validation_warnings = validate_dossier(copy.deepcopy(candidate), d['citations'])
    except ValueError as exc:
        errors = getattr(exc, 'errors', [issue('dossier_validation', 'invalid_dossier', '$', 'Dossier validation failed')])
        return dict(result, outcome='failed', errors=errors)
    # Reapply original input identity checks from locally retained input claims when available.
    from .research_schema import identity_diagnostics
    errors = identity_diagnostics(candidate, d.get('identity_claims', {}))
    if 'no_evidence' in validation_warnings:
        errors.append(issue('dossier_validation', 'missing_evidence', 'evidence', 'No supporting evidence was returned'))
    from .research_identity import classify_names, adjudicated_name
    relationship = classify_names(d.get('identity_claims', {}).get('name'), candidate['organization_identity']['name'])
    applied = False
    if adjudication is not None:
        row = dict(db.execute('SELECT * FROM research_runs WHERE run_id=?', (run_id,)).fetchone())
        try:
            approved = adjudicated_name(row, d, candidate, adjudication, sources)
        except (ValueError, TypeError, KeyError, RecursionError):
            errors.append(issue('adjudication', 'invalid_adjudication', '$', 'Adjudication bindings or acquired evidence are invalid'))
        else:
            # No adjudication can erase contradictory identity/domain evidence.
            if approved and errors == d.get('errors') and all(e['code'] == 'identity_name_differs' for e in errors):
                applied = bool(errors)
                errors = []
    warnings = []
    if d.get('citations_truncated'):
        warnings.append('Provider citation metadata was truncated to the diagnostic storage limit')
    if d.get('completion_status') not in (None, 'completed'):
        warnings.append('Provider output was incomplete; structural validation does not establish provider completion')
    return dict(result, outcome='failed' if errors else 'passed', errors=errors, warnings=warnings,
        identity_checked=bool(d.get('identity_claims')), name_relationship=relationship,
        adjudication_applied=applied, original_errors=d.get('errors', []))
