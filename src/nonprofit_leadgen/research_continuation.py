"""Fail-closed serial batch isolation; no retry, repair, or reservation release."""
import json
import math
import os
import stat
import re
import copy
from pathlib import Path
from datetime import datetime, timezone

from .research_diagnostics import revalidate, parse_original, validate_retention, completed_chat
from .research_identity import classify_names
from .research_schema import safe_url
from .website_check import research_source_restricted

RECORD_ERRORS = {'identity_name_differs', 'identity_domain_differs', 'identity_uncertain',
                 'identity_conflicting', 'unknown_evidence_reference'}
DOSSIER_CONTENT_ERRORS = {'missing_required_field', 'invalid_field_type', 'unexpected_json_structure',
                         'unexpected_field', 'invalid_enum', 'size_limit', 'length_limit', 'invalid_date',
                         'invalid_evidence_identifier', 'duplicate_evidence_identifier',
                         'missing_evidence', 'empty_contact', 'invalid_email'}


def rejected_dossier(row, diagnostic):
    """Classify retained rejection only; never replay or accept historical output."""
    if row['status'] != 'incomplete' or row['error_code'] != 'dossier_validation_failed':
        return False
    try:
        validate_retention(diagnostic)
        errors = diagnostic['errors']
        if not errors or any(e['stage'] != 'dossier_validation' or e['code'] not in DOSSIER_CONTENT_ERRORS
                             for e in errors):
            return False
        # Validation stops at the first error. Inspect URL fields independently so
        # a content error cannot conceal a later security/source restriction.
        pending = [diagnostic['candidate_json'], diagnostic['citations']]
        while pending:
            value = pending.pop()
            if isinstance(value, dict):
                for key, child in value.items():
                    if key in ('url', 'website') and child != '':
                        if not safe_url(child) or research_source_restricted(child):
                            return False
                    pending.append(child)
            elif isinstance(value, list):
                pending.extend(value)
        return True
    except (ValueError, TypeError, KeyError, RecursionError):
        return False


def known_cost(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def quarantinable(db, row):
    if row['status'] != 'incomplete' or row['error_code'] not in (None, 'dossier_validation_failed'):
        return False
    try:
        d = json.loads(row['diagnostics_json'])
        if rejected_dossier(row, d):
            return True
        validate_retention(d)
        replay = revalidate(db, row['run_id'])
        errors = replay['errors']
        if not errors or any(e['code'] not in RECORD_ERRORS for e in errors):
            return False
        if d['errors'] != errors:
            return False  # Receipt and replay must agree.
        candidate = parse_original(d['output_text'])
        relation = classify_names(d['identity_claims'].get('name'), candidate['organization_identity']['name'])
        if relation['classification'] == 'unclassifiable':
            return False
        # The validator returns its first error. A dangling ref must not mask later
        # unsafe pages, invalid contacts, or explicit source restrictions.
        urls = ([e['url'] for e in candidate['evidence']] + [c['url'] for c in d['citations']]
                + [p['url'] for p in candidate['investigated_pages']])
        if candidate['organization_identity']['website']:
            urls.append(candidate['organization_identity']['website'])
        if any(not safe_url(u) or research_source_restricted(u) for u in urls):
            return False
        from .contacts import email_address
        if any((not c['name'].strip() and not c['email'].strip()) or
               (c['email'] and not email_address(c['email'])) for c in candidate['professional_contacts']):
            return False
        from .research_schema import SECTIONS
        findings = [candidate['organization_identity'], candidate['organization_summary']]
        for section in ('professional_contacts', 'investigated_pages', *SECTIONS):
            findings.extend(candidate[section])
        if any(not f['evidence_ids'] and f.get('kind') not in ('hypothesis', 'unknown')
               and f.get('status') not in ('inaccessible', 'missing') for f in findings):
            return False
        return True
    except (ValueError, TypeError, KeyError, RecursionError):
        return False


def timestamp(value):
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise ValueError('timezone_required')
    return stamp


def charge_id(metrics, seen):
    identifier = metrics.get('request_id')
    if not isinstance(identifier, str) or not identifier.strip() or identifier in seen:
        raise ValueError('missing_or_duplicate_provider_charge')
    seen.add(identifier)


def semantic_spend(directory, seen, intervals):
    """Read the actual OpenRouterVerifier reservation/settlement contract."""
    from .verification import load_json
    directory = Path(directory)
    if not directory.is_dir():
        raise ValueError('missing_semantic_journal')
    reserved = {p.name.removesuffix('-reserved.json'): p for p in directory.glob('*-reserved.json')}
    settled = {p.name.removesuffix('-settled.json'): p for p in directory.glob('*-settled.json')}
    if reserved.keys() != settled.keys():
        raise ValueError('unsettled_or_unmatched_semantic_journal')
    allowance = load_json(directory / 'allowance.json')['budget']
    if not known_cost(allowance) or not 0 < allowance <= .25:
        raise ValueError('invalid_semantic_allowance')
    total = 0.0
    entries = [(key, load_json(path), load_json(settled[key])) for key, path in reserved.items()]
    for key, intent, final in sorted(entries, key=lambda item: timestamp(item[1]['reserved_at'])):
        m = final['metrics']
        if not isinstance(m, dict):
            raise ValueError('invalid_semantic_metrics')
        from .verification_openrouter import ordinary_failure
        from .research_openrouter import uncharged_failure
        diagnostic = final.get('diagnostic') or {}
        if not isinstance(diagnostic, dict):
            raise ValueError('invalid_semantic_diagnostic')
        uncharged = uncharged_failure({k: value for k, value in m.items()
            if k not in ('input_sha256', 'reservation')}, diagnostic.get('code'))
        ordinary = ordinary_failure(diagnostic)
        from .hybrid_exa import exa_metrics_valid
        exa = exa_metrics_valid(m, m.get('provider_completion'), intent)
        if not uncharged and not isinstance(m.get('provider_completion'), dict):
            raise ValueError('invalid_semantic_metrics')
        cost, reservation = m['actual_cost'], intent['reservation']
        start, end = timestamp(intent['reserved_at']), timestamp(final['settled_at'])
        completion = m.get('provider_completion')
        binding = intent['input_sha256']
        from .verification_openrouter import content_rejection
        from .research_history import resolved_semantic
        cleared = (final['stop'] is False and
                   (final['diagnostic'] is None or content_rejection(final['diagnostic']) or ordinary))
        if not cleared:
            cleared = resolved_semantic(directory, key, intent, final)
        if (not isinstance(binding, str) or not re.fullmatch('[a-f0-9]{64}', binding)
                or m['input_sha256'] != binding or m['reservation'] != reservation
                or m['cost_kind'] != 'actual' or type(m['retry_count']) is not int or m['retry_count'] != 0
                or not (exa or uncharged or completed_chat(completion) or ordinary and
                        completion.get('endpoint') == 'chat/completions' and
                        completion.get('finish_reason') in ('length', 'content_filter'))
                or m.get('tool_calls') not in (None, 0) or (not exa and m.get('search_calls') not in (None, 0))
                or not cleared
                or not known_cost(cost) or not known_cost(reservation) or reservation <= 0
                or cost > reservation or not start <= end <= datetime.now(timezone.utc) or not known_cost(intent['spent_before'])
                or abs(intent['spent_before'] - total) > 1e-9
                or total + reservation > allowance + 1e-9):
            raise ValueError('inconsistent_semantic_journal')
        if not uncharged:
            charge_id(m, seen)
        intervals.append((start, end))
        total += cost
    return total


def scope_path(db):
    database = next(row[2] for row in db.execute('PRAGMA database_list') if row[1] == 'main')
    return Path(str(Path(database).resolve()) + '.continuation-scope.json') if database else None


def stored_scope(db):
    """Read bounded database-bound local state; never follow a sidecar symlink."""
    path = scope_path(db)
    if path is None:
        return None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise ValueError('invalid_accounting_scope_file')
    with os.fdopen(fd, 'rb') as stream:
        raw = stream.read(64_001)
    if len(raw) > 64_000:
        raise ValueError('oversized_accounting_scope')
    record = json.loads(raw)
    if (not isinstance(record, dict) or set(record) != {'version', 'database', 'scope'}
            or type(record['version']) is not int or record['version'] != 1
            or record['database'] != str(path).removesuffix('.continuation-scope.json')
            or not isinstance(record['scope'], dict)):
        raise ValueError('invalid_stored_accounting_scope')
    return record['scope']


def scope_declaration(db, mode, directories, budget):
    if mode not in ('research-only', 'shared') or not known_cost(budget) or not 0 < budget <= 20:
        raise ValueError('explicit valid accounting scope and budget required')
    if not isinstance(directories, (list, tuple)):
        raise ValueError('invalid_accounting_journals')
    paths = sorted(str(Path(p).resolve()) for p in directories)
    if (len(paths) != len(set(paths)) or (mode == 'shared') != bool(paths)
            or any(not Path(p).is_dir() for p in paths)):
        raise ValueError('invalid_accounting_journal_declaration')
    declaration = dict(mode=mode, directories=paths, budget=budget)
    prior = stored_scope(db)
    if prior is not None and prior != declaration:
        raise ValueError('accounting_scope_changed')
    for row in db.execute('SELECT configuration_json FROM research_runs'):
        config = json.loads(row[0])
        if not isinstance(config, dict):
            raise ValueError('invalid_research_configuration')
        prior = config.get('continuation_accounting')
        if prior is not None and prior['scope'] != declaration:
            raise ValueError('accounting_scope_changed')
    return declaration


def persist_scope(db, mode, directories, budget):
    """Durably bind a valid declaration before reading/reconciling journal contents.

    An exclusive, immutable sidecar also survives stops without research intents.
    Partial writes are deliberately left as fail-closed local state, never reset.
    """
    declaration = scope_declaration(db, mode, directories, budget)
    path = scope_path(db)
    if path is None or db.in_transaction:
        raise ValueError('durable_file_database_and_committed_changes_required')
    record = dict(version=1, database=str(path).removesuffix('.continuation-scope.json'), scope=declaration)
    raw = json.dumps(record, sort_keys=True, allow_nan=False).encode('utf-8')
    if len(raw) > 64_000:
        raise ValueError('oversized_accounting_scope')
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
    if stored_scope(db) != declaration:
        raise ValueError('accounting_scope_persistence_mismatch')
    # Also sync existing state: an earlier interrupted sync must not be assumed durable.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def accounting_scope(db, mode, directories, budget):
    """Explicit immutable declaration, recorded in existing research configuration.

    Persist journal snapshots with each new intent so removing an earlier charge or
    changing declared scope cannot reset accounting on a later invocation.
    """
    from .verification import load_json
    from .research_identity import digest
    declaration = scope_declaration(db, mode, directories, budget)
    paths = declaration['directories']
    snapshots = {}
    for path in paths:
        directory = Path(path)
        if not directory.is_dir():
            raise ValueError('missing_semantic_journal')
        for p in [directory / 'allowance.json', *directory.glob('*-reserved.json'), *directory.glob('*-settled.json')]:
            snapshots[str(p)] = digest(load_json(p))
    for row in db.execute('SELECT configuration_json FROM research_runs'):
        config = json.loads(row[0])
        if not isinstance(config, dict):
            raise ValueError('invalid_research_configuration')
        prior = config.get('continuation_accounting')
        if prior is not None and (prior['scope'] != declaration or any(
                snapshots.get(k) != v for k, v in prior['journal_snapshots'].items())):
            raise ValueError('accounting_scope_or_history_changed')
    return dict(scope=declaration, journal_snapshots=snapshots)


def settled_content_failure(row, diagnostic):
    """Financial clearance for rejected output, never acceptance of its contents."""
    if rejected_dossier(row, diagnostic):
        return True
    if not isinstance(diagnostic, dict) or diagnostic.get('systemic') or diagnostic.get('security_signal'):
        return False
    completion = diagnostic.get('provider_completion')
    if not isinstance(completion, dict) or completion.get('endpoint') != 'chat/completions':
        return False
    codes = {e.get('code') for e in diagnostic.get('errors', [])}
    return (row['error_code'] in ('invalid_provider_output', 'provider_incomplete')
            and bool(codes) and codes <= {
                'invalid_json', 'missing_structured_output', 'provider_refusal', 'incomplete_provider_output',
                'missing_required_field', 'invalid_field_type', 'unexpected_json_structure',
                'invalid_enum', 'size_limit', 'length_limit'}
            and (completed_chat(completion) or completion.get('finish_reason') in ('length', 'content_filter')))


def cumulative_spend(db, billing_directory=None, *, billing_directories=()):
    """Reconcile retained research and declared semantic journals, without repair."""
    total, seen, intervals = 0.0, set(), []
    for row in db.execute('SELECT * FROM research_runs'):
        if row['prompt_version'] == 'hybrid-research-3.3':
            from .hybrid_research import validate_accounting_run
            validate_accounting_run(db, row, [*billing_directories, *([billing_directory] if billing_directory is not None else [])])
            continue  # Charges are reconciled exactly once from declared per-call journals.
        metrics = json.loads(row['metrics_json'])
        if not isinstance(metrics, dict):
            raise ValueError('invalid_research_metrics')
        configuration = json.loads(row['configuration_json'])
        from .research_identity import digest
        if (not isinstance(configuration, dict) or digest(configuration) != row['configuration_fingerprint']
                or configuration.get('request_budget') != row['reserved_cost']
                or type(configuration.get('retries')) is not int or configuration['retries'] != 0):
            raise ValueError('inconsistent_research_configuration')
        diagnostic = json.loads(row['diagnostics_json'] or 'null')
        cost = metrics.get('actual_cost')
        if (metrics.get('cost_kind') != 'actual' or not known_cost(cost) or not known_cost(row['reserved_cost'])
                or cost > row['reserved_cost'] or row['reserved_cost'] <= 0 or not row['completed_at']
                or type(metrics.get('retry_count')) is not int or metrics['retry_count'] != 0
                or row['status'] not in ('completed', 'incomplete', 'failed')):
            raise ValueError('unsettled_or_inconsistent_research_journal')
        from .research_openrouter import uncharged_failure
        uncharged = row['status'] == 'failed' and uncharged_failure(metrics, row['error_code'])
        if not uncharged:
            charge_id(metrics, seen)
        start, end = timestamp(row['started_at']), timestamp(row['completed_at'])
        if not start <= end <= datetime.now(timezone.utc):
            raise ValueError('inconsistent_research_chronology')
        intervals.append((start, end))
        if uncharged:
            continue
        from .research_history import resolved_history
        if resolved_history(db, row, metrics):
            total += cost
            continue  # Financial clearance only; never replay/accept this dossier.
        if row['status'] in ('failed', 'incomplete') and settled_content_failure(row, diagnostic):
            total += cost
            continue
        validate_retention(diagnostic)
        if row['status'] != 'completed':
            if not quarantinable(db, row):
                raise ValueError('prior_systemic_or_unknown_failure')
        else:
            from .research_schema import validate_dossier
            replay = revalidate(db, row['run_id'])
            candidate, evidence, _ = validate_dossier(copy.deepcopy(parse_original(diagnostic['output_text'])), diagnostic['citations'])
            if (row['error_code'] is not None or diagnostic['errors'] != [] or diagnostic['stage'] != 'accepted'
                    or replay['outcome'] != 'passed' or replay['adjudication_applied']
                    or not replay['identity_checked'] or candidate != json.loads(row['dossier_json'])
                    or json.loads(row['citations_json']) != diagnostic['citations']
                    or [{k: v for k, v in e.items() if k != 'researched_at'} for e in json.loads(row['evidence_json'])]
                       != [{k: v for k, v in e.items() if k != 'researched_at'} for e in evidence]):
                raise ValueError('inconsistent_completed_research')
        candidate = parse_original(diagnostic['output_text'])
        urls = ([e['url'] for e in candidate['evidence']] + [p['url'] for p in candidate['investigated_pages']]
                + [c['url'] for c in diagnostic['citations']])
        if any(not safe_url(u) or research_source_restricted(u) for u in urls):
            raise ValueError('unsafe_completed_source')
        total += cost
    paths = list(billing_directories) + ([billing_directory] if billing_directory is not None else [])
    if len({str(Path(p).resolve()) for p in paths}) != len(paths):
        raise ValueError('duplicate_semantic_journal')
    for directory in paths:
        total += semantic_spend(directory, seen, intervals)
    previous_end = None
    for start, end in sorted(intervals):
        if previous_end is not None and start < previous_end:
            raise ValueError('overlapping_serial_reservations')
        previous_end = end
    if not known_cost(total):
        raise ValueError('invalid_cumulative_spend')
    return total
