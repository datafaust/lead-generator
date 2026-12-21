"""Shared serial research orchestration, authorization, history and contact acceptance."""
import copy
import hashlib
import json
import time
from dataclasses import replace
from datetime import datetime, timezone, date

from .contacts import observe_contact
from .qualification import load_config, rank_campaign, select_batch
from .research_types import ResearchError, ResearchResult, ResearchSettings
from .research_openrouter import backend_for
from .research_schema import SCHEMA_VERSION, validate_dossier, safe_url, identity_diagnostics
from .website_check import research_source_restricted

STANDING_DESTINATIONS = dict(backend='openrouter', provider='OpenAI', search_engine='exa', fetch_engine='exa')

INPUT_FIELDS = ('name', 'website', 'category', 'city', 'state', 'zip_code', 'organization_type', 'description')


def now():
    return datetime.now(timezone.utc).isoformat()


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)


def fingerprint(value):
    return hashlib.sha256(encoded(value).encode()).hexdigest()


def prepare_input(db, organization_id, public_input=None):
    row = db.execute('SELECT * FROM organizations WHERE organization_id=?', (organization_id,)).fetchone()
    if row is None:
        raise ValueError('unknown organization')
    if public_input is not None:
        # Independently recovered public facts never fall back to restricted imported fields.
        if (not isinstance(public_input, dict) or set(public_input) != {'fields','source_url','retrieved_at'}
                or not safe_url(public_input['source_url'])
                or not isinstance(public_input['retrieved_at'], str) or len(public_input['retrieved_at']) > 80):
            raise ValueError('independent public input requires source URL and timestamp')
        datetime.fromisoformat(public_input['retrieved_at'])
        if research_source_restricted(public_input['source_url']):
            raise ValueError('restricted independent source')
        row = public_input['fields']
        if not isinstance(row, dict) or set(row) - set(INPUT_FIELDS) or not row.get('name'):
            raise ValueError('only approved public organization fields are allowed')
    result = {}
    for field in INPUT_FIELDS:
        value = row[field] if field in row.keys() else None
        if value is not None and not isinstance(value, str):
            raise ValueError('organization fields must be text')
        if value:
            if not isinstance(value, str) or len(value) > (3000 if field == 'description' else 2048):
                raise ValueError('oversized organization input; review locally')
            result[field] = value
    if result.get('website') and (not safe_url(result['website']) or research_source_restricted(result['website'])):
        raise ValueError('unsafe organization website claim')
    return result


def input_fingerprint(db, organization_id):
    # Historical source-review fingerprints remain available for audit.
    sources = [dict(r) for r in db.execute('SELECT * FROM source_records WHERE organization_id=? ORDER BY source,source_record_id', (organization_id,))]
    return fingerprint({'input':prepare_input(db, organization_id), 'sources':sources})


def destinations(settings):
    return {field:getattr(settings,field) for field in ('backend','provider','search_engine','fetch_engine')}


def authorize(db, organization_id, campaign, source_permission, external_authorized, reason, *, settings=None):
    if source_permission not in ('approved','unresolved','denied') or type(external_authorized) is not bool or not isinstance(reason,str) or not 5 <= len(reason.strip()) <= 1000:
        raise ValueError('explicit source review, operator decision and reason required')
    if not db.execute('SELECT 1 FROM campaign_memberships WHERE organization_id=? AND campaign_id=?', (organization_id,campaign)).fetchone():
        raise ValueError('unknown campaign membership')
    targets = destinations(settings or ResearchSettings())
    if any(not isinstance(value,str) or len(value)>80 for value in targets.values()):
        raise ValueError('invalid research authorization destinations')
    with db:
        cursor = db.execute('''INSERT INTO research_authorizations
            (organization_id,campaign_id,input_fingerprint,source_permission,external_authorized,reason,recorded_at,destinations_json)
            VALUES (?,?,?,?,?,?,?,?)''', (organization_id,campaign,input_fingerprint(db,organization_id),source_permission,int(external_authorized),reason.strip(),now(),encoded(targets)))
    return cursor.lastrowid


def current_config(db, campaign):
    row = db.execute('SELECT profile_json FROM campaigns WHERE campaign_id=? ORDER BY version DESC LIMIT 1', (campaign,)).fetchone()
    config = load_config()
    if row:
        revision = (json.loads(row[0])['qualification'] or {}).get('ranking_config_version')
        if revision:
            saved = db.execute('SELECT config_json FROM ranking_configurations WHERE version=?', (revision,)).fetchone()
            if not saved:
                raise ValueError('missing adopted qualification configuration')
            config = json.loads(saved[0])
    return config


def check_authorization(db, organization_id, campaign, settings=None, public_input=None):
    # Never trust a saved ranking snapshot; M2 recomputes cross-campaign contact/identity holds.
    results, _ = rank_campaign(db, campaign, current_config(db,campaign), date.today().isoformat())
    result = next((r for r in results if r['organization_id'] == organization_id), None)
    return _gate(db, organization_id, campaign, result, settings, public_input)


def _gate(db, organization_id, campaign, result, settings=None, public_input=None):
    blockers = []
    if result is None or result['eligibility'] != 'eligible':
        blockers.append('technical_eligibility')
    grant = db.execute('SELECT * FROM research_authorizations WHERE organization_id=? AND campaign_id=? ORDER BY authorization_id DESC LIMIT 1', (organization_id,campaign)).fetchone()
    permission = result['source_permission'] if result else 'unresolved'
    # Historical explicit organization denials remain holds. Positive grants are no
    # longer required; unresolved dataset permissions are informational.
    if grant and grant['source_permission'] == 'denied':
        blockers.append('source_permission')
    if grant and not grant['external_authorized']:
        blockers.append('operator_authorization')
    if public_input is not None:
        prepare_input(db, organization_id, public_input)
        permission = 'independently_sourced_public'
    elif permission == 'denied':
        blockers.append('source_permission')
    if destinations(settings or ResearchSettings()) != STANDING_DESTINATIONS:
        blockers.append('destination_authorization')
    return dict(allowed=not blockers, blockers=blockers, technical_eligibility=result['eligibility'] if result else 'not_enrolled',
        source_permission=permission, operator_authorized=not bool(grant and not grant['external_authorized']),
        policy='public-organizational-research-2',
        authorization_id=grant['authorization_id'] if grant else None)


def history(db, organization_id=None):
    # Experimental hybrid artifacts never become implicit legacy preparation inputs.
    where, params = (" WHERE prompt_version != 'hybrid-research-3.3' AND organization_id=?", (organization_id,)) if organization_id else (" WHERE prompt_version != 'hybrid-research-3.3'", ())
    return [dict(r) for r in db.execute('SELECT * FROM research_runs' + where + ' ORDER BY run_id DESC', params)]


def select_preferred(db, organization_id, run_id):
    row = db.execute("SELECT * FROM research_runs WHERE run_id=? AND organization_id=? AND status='completed'", (run_id,organization_id)).fetchone()
    if row is None:
        raise ValueError('select a completed dossier belonging to this organization')
    with db:
        db.execute('UPDATE research_runs SET preferred=0 WHERE organization_id=?', (organization_id,))
        db.execute('UPDATE research_runs SET preferred=1 WHERE run_id=?', (run_id,))


def recover(db, run_id):
    """Explicit operator recovery only. A running request might have been billed."""
    with db:
        changed = db.execute("UPDATE research_runs SET status='interrupted',completed_at=?,error_code='operator_recovery_unknown_billing' WHERE run_id=? AND status='running'", (now(),run_id)).rowcount
    if not changed:
        raise ValueError('run is not running')


def execute(db, organization_id, campaign, settings, *, force=False, backend=None, public_input=None, continuation_accounting=None):
    settings.validate()
    if settings.prompt_version in ('organization-research-3', 'organization-research-4', 'organization-research-5') and settings.research_as_of is None:
        settings = replace(settings, research_as_of=datetime.now(timezone.utc).date().isoformat())
    if db.in_transaction:
        raise ValueError('commit local changes before research')
    from .research_continuation import stored_scope
    declared = stored_scope(db)
    if declared is not None and (continuation_accounting is None or declared != continuation_accounting['scope']):
        raise ValueError('bound continuation accounting scope required')
    for prior in db.execute('SELECT configuration_json FROM research_runs'):
        binding = json.loads(prior[0]).get('continuation_accounting')
        if binding is not None and (continuation_accounting is None or binding['scope'] != continuation_accounting['scope']):
            raise ValueError('bound continuation accounting scope required')
    if continuation_accounting is not None:
        from .research_continuation import accounting_scope, cumulative_spend, persist_scope
        scope = continuation_accounting['scope']
        persist_scope(db, scope['mode'], scope['directories'], settings.batch_budget)
        current = accounting_scope(db, scope['mode'], scope['directories'], settings.batch_budget)
        if (force or settings.retries or current != continuation_accounting
                or cumulative_spend(db, billing_directories=scope['directories']) + settings.request_budget
                   > settings.batch_budget + 1e-9):
            raise ValueError('invalid or exhausted continuation accounting')
    gate = check_authorization(db,organization_id,campaign,settings,public_input)
    if not gate['allowed']:
        return dict(status='blocked', **gate)
    previous = history(db,organization_id)
    if any(r['status'] == 'running' for r in previous):
        return dict(status='blocked',blockers=['running_request_requires_explicit_recovery'])
    if previous and not force:
        return dict(status='skipped',run_id=previous[0]['run_id'],reason='existing_history_use_force_after_review')
    prepared = prepare_input(db,organization_id,public_input)
    if len(encoded(prepared).encode()) > settings.max_input_bytes:
        raise ValueError('research input too large')
    configuration = settings.configuration()
    configuration['authorization_policy'] = gate['policy']
    if continuation_accounting is not None:
        configuration['continuation_accounting'] = continuation_accounting
    if public_input is not None:
        configuration['public_input_provenance'] = public_input
    start = time.monotonic()
    # Commit request intent before network; no SQLite write lock spans an API call.
    with db:
        cursor = db.execute('''INSERT INTO research_runs
            (organization_id,campaign_id,authorization_id,backend,model,prompt_version,schema_version,
             configuration_json,configuration_fingerprint,input_fingerprint,started_at,status,reserved_cost)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,'running',?)''',
            (organization_id,campaign,gate['authorization_id'],settings.backend,settings.model,settings.prompt_version,SCHEMA_VERSION,
             encoded(configuration),fingerprint(configuration),fingerprint(public_input) if public_input is not None else input_fingerprint(db,organization_id),now(),settings.request_budget))
        run_id = cursor.lastrowid
    metrics, dossier, evidence, citations, warnings, error = {}, None, [], [], [], None
    diagnostic = None
    from .research_diagnostics import artifact, issue
    try:
        # Recheck after committing intent, immediately before leaving the machine.
        if not check_authorization(db,organization_id,campaign,settings,public_input)['allowed']:
            raise ResearchError('authorization_changed')
        result = (backend or backend_for(settings.backend)).research(prepared,settings)
        metrics = result.metrics
        citations = result.citations
        # Snapshot the original before email normalization or any semantic validation.
        diagnostic = result.diagnostics or artifact(encoded(result.dossier), candidate=result.dossier,
            citations=citations, text_origin='serialized_candidate')
        diagnostic['identity_claims'] = {k:prepared[k] for k in ('name', 'website') if k in prepared}
        diagnostic['stage'] = 'dossier_validation_pending'
        with db:
            db.execute('UPDATE research_runs SET diagnostics_json=?,metrics_json=?,citations_json=? WHERE run_id=?',
                (encoded(diagnostic),encoded(metrics),encoded(citations),run_id))
        dossier, evidence, warnings = validate_dossier(copy.deepcopy(result.dossier),citations,now())
        if any(research_source_restricted(e['url']) for e in evidence + citations):
            dossier, evidence = None, []
            raise ResearchError('restricted_research_source', metrics=metrics, diagnostics=diagnostic)
        status = 'incomplete' if any(w.startswith('identity_') or w == 'no_evidence' for w in warnings) else 'completed'
        for diagnostic_error in identity_diagnostics(dossier, prepared):
            if diagnostic_error['code'] in ('identity_name_differs', 'identity_domain_differs'):
                warnings.append(diagnostic_error['code'] + '_requires_review')
            status = 'incomplete'
    except ResearchError as exc:
        status, error, metrics = ('uncertain' if exc.uncertain else 'failed'), str(exc), exc.metrics
        diagnostic = exc.diagnostics
        if diagnostic:
            citations = diagnostic['citations']
    except (ValueError, TypeError, KeyError, RecursionError) as exc:
        if diagnostic is not None:
            errors = getattr(exc, 'errors', [issue('dossier_validation', 'invalid_dossier', '$', 'Dossier validation failed unexpectedly')])
            diagnostic.update(stage=errors[0]['stage'], errors=errors)
        status, error, dossier = 'incomplete', 'dossier_validation_failed', None
    except BaseException:
        with db:
            db.execute("UPDATE research_runs SET status='interrupted',completed_at=?,error_code='interrupted_unknown_billing',duration_seconds=? WHERE run_id=?", (now(),time.monotonic()-start,run_id))
        raise
    if diagnostic is not None and dossier is not None:
        errors = identity_diagnostics(dossier, prepared)
        if 'no_evidence' in warnings:
            errors.append(issue('dossier_validation', 'missing_evidence', 'evidence', 'No supporting evidence was returned'))
        if errors:
            diagnostic.update(stage=errors[0]['stage'], errors=errors)
        else:
            diagnostic['stage'] = 'accepted'
    with db:
        db.execute('''UPDATE research_runs SET status=?,completed_at=?,dossier_json=?,evidence_json=?,
            citations_json=?,warnings_json=?,metrics_json=?,error_code=?,duration_seconds=?,diagnostics_json=? WHERE run_id=?''',
            (status,now(),encoded(dossier) if dossier else None,encoded(evidence),encoded(citations),
             encoded(warnings),encoded(metrics),error,time.monotonic()-start,encoded(diagnostic) if diagnostic else None,run_id))
    return dict(status=status,run_id=run_id,metrics=metrics,warnings=warnings)


def run_batch(db, campaign, settings, *, organization_id=None, limit=1, force=False, preview=False, backend=None, public_input=None,
              continue_record_failures=False, max_consecutive_failures=2, max_total_failures=3, billing_directory=None,
              accounting_mode=None, billing_directories=()):
    settings.validate()
    if type(limit) is not int or not 1 <= limit <= 10:
        raise ValueError('research batch limit must be 1–10')
    if type(continue_record_failures) is not bool or any(type(n) is not int or not 1 <= n <= 10
            for n in (max_consecutive_failures, max_total_failures)):
        raise ValueError('invalid continuation limits')
    if continue_record_failures and (force or settings.retries):
        raise ValueError('continuation forbids retries and forced history replacement')
    if not isinstance(billing_directories, (list, tuple)):
        raise ValueError('invalid billing directories')
    journals = list(billing_directories) + ([billing_directory] if billing_directory is not None else [])
    if continue_record_failures and accounting_mode not in ('research-only', 'shared'):
        raise ValueError('explicit accounting scope required for continuation')
    if (journals or accounting_mode is not None) and not continue_record_failures:
        raise ValueError('billing journal requires explicit continuation mode')
    if public_input is not None and not organization_id:
        raise ValueError('independent public input requires one organization ID')
    if organization_id:
        ids = [organization_id]
    else:
        results,_ = rank_campaign(db,campaign,current_config(db,campaign),date.today().isoformat())
        candidates = [item for item in results if _gate(db,item['organization_id'],campaign,item,settings)['allowed']
            and (force or not history(db,item['organization_id']))]
        ids = [item['organization_id'] for item in select_batch(results if preview else candidates,limit=limit)]
    reports, charged = [], 0.0
    consecutive = total_failures = 0
    for oid in ids:
        if preview:
            reports.append(dict(organization_id=oid,input=prepare_input(db,oid,public_input),authorization=check_authorization(db,oid,campaign,settings,public_input),settings=settings.configuration(),
                destinations=['OpenRouter',settings.provider,settings.search_engine,settings.fetch_engine],
                cost_limit_warning='Local reservations cannot cap an in-flight provider charge'))
            continue
        if continue_record_failures:
            from .research_continuation import cumulative_spend, quarantinable, accounting_scope, persist_scope
            try:
                persist_scope(db, accounting_mode, journals, settings.batch_budget)
                binding = accounting_scope(db, accounting_mode, journals, settings.batch_budget)
                charged = cumulative_spend(db, billing_directories=journals)
            except (ValueError, TypeError, KeyError, OSError, RecursionError):
                reports.append(dict(status='safety_stopped', reason='unsettled_or_inconsistent_history_or_journal'))
                break
        if charged + settings.request_budget > settings.batch_budget + 1e-9:
            reports.append(dict(status='budget_stopped',reserved_spend=charged)); break
        report = execute(db,oid,campaign,settings,force=force,backend=backend,public_input=public_input,
                         continuation_accounting=binding if continue_record_failures else None)
        reports.append(dict(organization_id=oid,**report))
        if continue_record_failures:
            if 'run_id' not in report or report['status'] not in ('completed', 'incomplete'):
                break
            row = db.execute('SELECT * FROM research_runs WHERE run_id=?', (report['run_id'],)).fetchone()
            from .research_continuation import known_cost
            actual = report.get('metrics', {}).get('actual_cost')
            if not known_cost(actual) or actual > settings.request_budget:
                break
            try:
                cumulative_spend(db, billing_directories=journals)
            except (ValueError, TypeError, KeyError, OSError, RecursionError):
                reports[-1]['stop_reason'] = 'unsettled_or_inconsistent_history_or_journal'
                break
            if report['status'] != 'completed':
                if not quarantinable(db, row):
                    break
                consecutive += 1
                total_failures += 1
                reports[-1].update(quarantined=True, consecutive_quarantined=consecutive, total_quarantined=total_failures)
                if consecutive >= max_consecutive_failures or total_failures >= max_total_failures:
                    reports[-1]['stop_reason'] = 'quarantine_limit'
                    break
            else:
                consecutive = 0
        elif 'metrics' in report:
            actual = report['metrics'].get('actual_cost')
            charged += actual if actual is not None else settings.request_budget
            if actual is None or actual > settings.request_budget or report['status'] != 'completed':
                break  # Unknown billing, invalid result or exceeded reservation: operator review.
    if continue_record_failures and reports and not preview:
        reports[-1]['batch_coverage'] = dict(
            attempted=sum('run_id' in r and r['status'] not in ('skipped', 'blocked') for r in reports),
            completed=sum(r['status'] == 'completed' for r in reports),
            quarantined=sum(bool(r.get('quarantined')) for r in reports))
    return reports or [dict(status='blocked',blockers=['no_permitted_unresearched_candidates'])]


def accept_contacts(db, run_id):
    row = db.execute("SELECT * FROM research_runs WHERE run_id=? AND status='completed'", (run_id,)).fetchone()
    if row is None:
        raise ValueError('only completed dossiers can supply contact candidates')
    dossier = json.loads(row['dossier_json'])
    dossier, evidence, _ = validate_dossier(dossier,json.loads(row['citations_json']),row['completed_at'])
    evidence = {e['id']:e for e in evidence}
    count = 0
    with db:
        for index, candidate in enumerate(dossier['professional_contacts']):
            refs = [evidence[ref] for ref in candidate['evidence_ids']]
            # Provider citation plus a supporting observation is required; human acceptance
            # still establishes neither ownership nor deliverability.
            supported = [e for e in refs if e['verification_status'] == 'provider_citation']
            if not supported:
                raise ValueError('contact lacks provider-supported evidence; review source manually')
            combined = ' '.join(e['observation'] for e in supported).casefold()
            if any(value and value.casefold() not in combined for value in (candidate['name'],candidate['role'],candidate['email'])):
                raise ValueError('contact association not supported by evidence observation')
            # Canonical emails identify channels. Named people use scoped name-only identities,
            # retaining a channel observation separately, so shared mailboxes never merge people.
            sid = str(run_id) + ':' + str(index)
            for e in supported:
                if candidate['name']:
                    count += observe_contact(db,row['organization_id'],None,candidate['name'],candidate['role'],
                        'research',sid,e['url'],row['completed_at'],'research_acceptance')
                if candidate['email']:
                    count += observe_contact(db,row['organization_id'],candidate['email'],None,None,
                        'research',sid,e['url'],row['completed_at'],'research_acceptance')
    return count
