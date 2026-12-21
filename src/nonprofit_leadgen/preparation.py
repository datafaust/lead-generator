"""Operator-started canonical preparation; existing stages and accounting, no sending."""
import fcntl
import json
import os
import re
import inspect
import time
from contextlib import closing
from datetime import date
from pathlib import Path

from . import pipeline, research, review, verification as v
from .opportunity_analysis import OpportunityAnalyzer
from .outreach_generation import OutreachGenerator
from .research_continuation import cumulative_spend, stored_scope
from .research_identity import digest
from .research_types import ResearchSettings
from .storage import connect, save_outreach_draft
from .verification_openrouter import OpenRouterVerifier

VERSION = 'production-preparation-1'
# Bump the affected policy when shared orchestration changes its validation contract.
STAGE_POLICIES = dict(verification=1, contacts=1, opportunities=1, outreach=1)


class IdentityReconsideration(ValueError):
    """Intact approval whose evidence no longer passes current identity policy."""
    def __init__(self, reasons):
        super().__init__('identity_evidence_requires_reconsideration')
        self.reasons = reasons or ['Name relationship or human identity context no longer qualifies; review the retained identity evidence.']


def stage_binding(stage, prior, run, documents, acquire, decision, *, retained, corroborate_name):
    """Stage-scoped cache key; downstream changes cannot expire identity evidence."""
    from . import (opportunity_analysis, outreach_generation, research_identity,
                   verification_openrouter, contacts, research_reuse, research_diagnostics, research_schema)
    modules = [v, v.checks, research_identity, verification_openrouter,
               research_reuse, research_diagnostics, research_schema]
    if stage == 'contacts':
        modules += [contacts]
    if stage == 'opportunities':
        modules += [opportunity_analysis]
    if stage == 'outreach':
        modules += [outreach_generation]
    # Shared orchestration uses an explicit stage policy; downstream modules
    # never enter the verification key. Historical artifacts remain unchanged.
    return digest(dict(stage=stage, run=dict(run), as_of=date.today().isoformat(),
        documents=documents, acquire=acquire, decision=decision,
        retained=retained, corroborate_name=corroborate_name,
        previous={k: ({field: value for field, value in val.items()
                       if field not in ('receipt_path', 'verification_id', 'identity_confirmation')}
                      if k == 'verification' else val)
                  for k, val in prior.items() if k != 'research'},
        implementation={m.__name__: digest(Path(m.__file__).read_text()) for m in modules},
        policy=STAGE_POLICIES[stage],
        helpers=([inspect.getsource(pipeline.findings)] if stage in ('opportunities', 'outreach') else
                 [inspect.getsource(pipeline.contacts)] if stage == 'contacts' else [])))


def settings():
    return ResearchSettings(model=os.environ.get('OPENROUTER_MODEL') or 'openai/gpt-4.1-mini',
        provider=os.environ.get('OPENROUTER_PROVIDER') or 'OpenAI',
        search_engine=os.environ.get('OPENROUTER_SEARCH_ENGINE') or 'exa',
        fetch_engine=os.environ.get('OPENROUTER_FETCH_ENGINE') or 'exa',
        prompt_version='organization-research-3', research_as_of=date.today().isoformat(),
        request_budget=.25, batch_budget=.50)


def records(db):
    return [dict(r) for r in db.execute('SELECT * FROM preparation_runs ORDER BY preparation_run_id')
            if json.loads(r['settings_json']).get('generator') == VERSION]


def journals(db):
    return [json.loads(r['settings_json'])['billing_directory'] for r in records(db)]


def reconcile(db):
    # Never silently rebase an isolated experiment's immutable accounting scope.
    if stored_scope(db) is not None:
        raise ValueError('bound_experiment_requires_existing_recovery')
    total = cumulative_spend(db, billing_directories=journals(db))
    for record in records(db):
        summary = json.loads(record['summary_json'])
        for path, expected in summary.get('journal_snapshots', {}).items():
            if digest(v.load_json(path)) != expected:
                raise ValueError('accounting_history_changed')
    return total


def checkpoint(db, pid):
    record = db.execute('SELECT * FROM preparation_runs WHERE preparation_run_id=?', (pid,)).fetchone()
    summary = json.loads(record['summary_json'])
    directory = Path(json.loads(record['settings_json'])['billing_directory'])
    for path, expected in summary.get('journal_snapshots', {}).items():
        if digest(v.load_json(path)) != expected:
            raise ValueError('accounting_history_changed')
    summary['journal_snapshots'] = {str(p): digest(v.load_json(p)) for p in
        [directory / 'allowance.json', *directory.glob('*-reserved.json'), *directory.glob('*-settled.json')]}
    with db:
        db.execute('UPDATE preparation_runs SET summary_json=? WHERE preparation_run_id=?', (research.encoded(summary), pid))


def save(db, rid, packet):
    with db:
        db.execute('UPDATE prospect_reviews SET details_json=?,updated_at=? WHERE prospect_review_id=?',
                   (research.encoded(packet), v.now(), rid))


def inherited_identity(db, row, packet, seen=(), active_preparation=None):
    """Validate the original approval in its own review, never rebind its hashes."""
    binding = packet['identity_inheritance']
    source = db.execute('SELECT * FROM prospect_reviews WHERE prospect_review_id=?',
                        (binding['source_review_id'],)).fetchone()
    if not source or source['prospect_review_id'] in seen or len(seen) >= 20:
        raise ValueError('identity_source_changed')
    original = json.loads(source['details_json'])
    if (source['organization_id'] != row['organization_id']
            or source['research_run_id'] != row['research_run_id']
            or source['status'] != 'pending-review'
            or original['revision'] != binding['source_revision']
            or digest(original) != binding['source_packet_sha256']
            or original.get('identity_decision') != packet.get('identity_decision')):
        raise ValueError('identity_source_changed')
    if not guard(db, source, original, require_identity=False, identity_only=True,
                 _seen=(*seen, source['prospect_review_id']), _active_preparation=active_preparation):
        raise ValueError('organization_identity_requires_confirmation')
    return original['stages']['verification']


def review_payload(oid, name, run, identity_hash, stages, failure=None):
    """One review projection, including absent stages without inventing success."""
    receipt = stages.get('verification')
    status = (receipt or {}).get('status')
    identity = {'identity_provisional': 'provisional', 'identity_held': 'held',
                'identity_conflicting': 'conflicting'}.get(status, 'confirmed' if status in (
                    'completed', 'completed_with_gaps') else 'unverified')
    if failure and failure['stage'] == 'verification' and identity == 'confirmed':
        identity = 'unverified'
    findings = (pipeline.findings(receipt, name) if receipt else
                dict(organization=name, claims=[], information_gaps=[], restrictions=['Incomplete preparation; human review required.']))
    rows = (receipt or {}).get('receipts', [])
    def confidence(categories=(), selected=None):
        rows = selected if selected is not None else [r for r in (receipt or {}).get('receipts', []) if r['target']['category'] in categories]
        statuses = {r['status'] for r in rows}
        return ('conflicting' if statuses & {'contradicted', 'source_mismatch'} else
                'high' if statuses == {'supported'} else 'medium' if 'supported' in statuses else
                'low' if 'partially_supported' in statuses else 'unverified')
    location_rows = [r for r in rows if r['target']['claim_path'].startswith('locations[')]
    published = '\n'.join(c['quote'] for r in rows if r['status'] in ('supported', 'partially_supported')
                          for c in r['citations'])
    contact_publication = bool(re.search(r'[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}|\(?\d{3}\)?[ .-]\d{3}[ .-]\d{4}', published))
    website = next((r['target']['original_claim'].get('website', '') for r in rows
                    if r['target']['category'] == 'name_corroboration'), '')
    return dict(organization_id=oid, name=name, findings=findings, restrictions=findings['restrictions'],
        contacts=stages.get('contacts'), opportunity=stages.get('opportunities'), outreach=stages.get('outreach'),
        quality_reviews=[], identity_status=identity,
        identity_assessment={
            'confirmed': 'Acquired sources support the organization claim; human review remains required.',
            'provisional': 'Names and locality plausibly identify the same organization. Association remains conditional until human confirmation.',
            'held': 'Identity support is incomplete or ambiguous. Retained findings are for review; downstream work was skipped.',
            'conflicting': 'Identity sources materially conflict. Human confirmation cannot override this contradiction.',
            'unverified': 'Preparation is incomplete; available artifacts do not establish the organization association.'}[identity],
        confidence=dict(organization_identity=identity if identity != 'confirmed' else confidence({'identity'}),
            location=confidence(selected=location_rows),
            attribute_association='conditional; organization confirmation required' if identity in ('provisional', 'held') else identity,
            website_association='source-published; ownership unverified' if website and re.search(re.escape(website.rstrip('/')) + r'(?![\w.-])', published) else 'unverified',
            organizational_facts=confidence({'operational', 'recent_activity', 'numerical'}),
            website_ownership='unverified',
            contact_identity_and_role=confidence(selected=[r for r in rows
                if r['target']['category'] in ('contact', 'leader') and r['target'].get('name') and r['target'].get('role')]),
            contact_information='source-supported; separate acceptance required' if contact_publication else 'unverified',
            opportunities='hypotheses; buying intent unverified'),
        incomplete_stages=[dict(stage=stage, reason=(failure or {}).get('code', 'Not completed'))
                           for stage in pipeline.STAGES[:-1] if stage not in stages],
        original_research_status=(receipt or {}).get('input_binding', {}).get('original_status', 'completed' if receipt else 'unknown'),
        provenance=dict(pipeline=VERSION, run_id=run, input_sha256=identity_hash,
                        verification=(receipt or {}).get('receipt_path')))


def execute(database, oid, campaign, *, expected_attempt=0, research_settings=None,
            research_backend=None, completion_transport=None, documents=(), acquire=True, retained_review_id=None, retained_revision=None,
            mode=None, exploratory=False):
    """One explicit start, one prospect, no implicit retry or paid browsing.

    Each attempt retains all stage outputs; all-history reconciliation precedes
    each dispatch. The new allowance is measured from reconciled cumulative spend.
    The lock covers both database intents and the existing append-only journals.
    """
    mode = mode or os.environ.get('LEAD_GENERATOR_PREPARATION_MODE', 'strict')
    if mode not in ('strict', 'research-only') or (exploratory and mode != 'research-only'):
        raise ValueError('invalid_preparation_mode')
    started = time.monotonic()
    database = Path(database).resolve()
    try:
        config = (research_settings or settings()).validate()
    except ValueError:
        raise ValueError('invalid_preparation_settings') from None
    if not re.fullmatch(r'[A-Za-z0-9_.-]{12,512}', os.environ.get('OPENROUTER_API_KEY', '')):
        raise ValueError('missing_or_invalid_openrouter_key')
    if config.retries or config.batch_budget > .50 or config.request_budget > .25:
        raise ValueError('invalid_production_budget')
    documents = v.validate_documents(list(documents))
    directory = Path(str(database) + '.preparation')
    directory.mkdir(mode=0o700, exist_ok=True)
    with open(directory / 'lock', 'a', opener=lambda p, f: os.open(p, f, 0o600)) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with closing(connect(database)) as db:
            latest = db.execute('SELECT max(prospect_review_id) FROM prospect_reviews WHERE organization_id=?', (oid,)).fetchone()[0] or 0
            if latest != expected_attempt:
                raise ValueError('preparation_changed_reload_before_starting')
            if not pipeline.selection(db, campaign, config, 1, [oid]):
                raise ValueError('prospect_not_eligible')
            if any(r['status'] in ('running', 'interrupted') for r in records(db)):
                raise ValueError('unresolved_preparation_requires_recovery')
            try:
                before = reconcile(db)
            except (ValueError, OSError, TypeError):
                raise ValueError('preparation_accounting_hold') from None
            member = db.execute('SELECT profile_version FROM campaign_memberships WHERE organization_id=? AND campaign_id=?', (oid, campaign)).fetchone()
            retained_run = None
            identity_confirmation = None
            identity_reuse = dict(status='unavailable', diagnostic='No saved identity decision; review the resulting identity assessment.')
            if retained_review_id is not None:
                source = db.execute('SELECT * FROM prospect_reviews WHERE prospect_review_id=? AND organization_id=?',
                                    (retained_review_id, oid)).fetchone()
                from .persistent_reviews import synthetic_record, object_json
                source_prep = db.execute('SELECT * FROM preparation_runs WHERE preparation_run_id=?',
                                        (source['preparation_run_id'],)).fetchone() if source else None
                source_packet = object_json(source['details_json']) if source else {}
                if (not source_prep or source_prep['campaign_id'] != campaign
                        or source_prep['status'] not in ('failed', 'completed')
                        or (source['status'] != 'pending-review' and not (
                            source['status'] in ('rejected', 'deferred')
                            and source_packet.get('identity_decision', {}).get('adjudication', {}).get('disposition') in ('rejected', 'unresolved')))
                        or source_packet.get('revision', 0) != retained_revision
                        or synthetic_record(source_packet, object_json(source_prep['settings_json']))
                        or source['research_run_id'] is None):
                    raise ValueError('invalid_retained_revalidation_request')
                retained_run = source['research_run_id']
                if mode == 'strict' and source_packet.get('identity_decision'):
                    decision = source_packet['identity_decision']
                    try:
                        disposition = decision['adjudication']['disposition']
                        decision_action = {'rejected': 'identity_reject', 'unresolved': 'identity_defer'}.get(disposition)
                        if disposition != 'approved' and not any(
                                e['action'] == decision_action and json.loads(e['details_json']) == decision
                                for e in source_packet['events']):
                            raise ValueError('identity_decision_rejected')
                        if not source_packet.get('identity_inheritance') and source_packet['payload'].get('identity_status') not in ('provisional', 'held'):
                            raise ValueError('identity_decision_not_applicable')
                        if not guard(db, source, source_packet, require_identity=False, identity_only=True):
                            raise ValueError('organization_identity_requires_confirmation')
                    except (ValueError, TypeError, KeyError, OSError, RecursionError) as exc:
                        reason = str(exc)
                        identity_reuse = dict(status='rejected' if str(exc) == 'identity_decision_rejected' else 'stale',
                            reason_code=reason if isinstance(exc, ValueError) and re.fullmatch(r'[a-z][a-z0-9_]{0,100}', reason) else 'invalid_identity_artifact',
                            diagnostic='Saved identity decision could not be validated. Inspect the reason code and original evidence; explicitly prepare retained evidence for fresh identity review.')
                        # An ordinary evidence/policy reconsideration can obtain a
                        # fresh review using the retained sources. Integrity failures
                        # remain stopped, with their original predicate visible.
                        if isinstance(exc, IdentityReconsideration):
                            identity_reuse['status'] = 'reconsideration_required'
                            identity_reuse['evidence_reasons'] = exc.reasons
                            documents = v.validate_documents(source_packet['stages']['verification']['sources'])
                            acquire = False
                    else:
                        # Preserve the approved origin instead of adding an
                        # inheritance layer on every development/operational run.
                        identity_confirmation = (dict(source_packet['identity_inheritance'])
                            if source_packet.get('identity_inheritance') else
                            dict(source_review_id=retained_review_id, source_revision=retained_revision,
                                 source_packet_sha256=digest(source_packet)))
                        identity_reuse = dict(status='unavailable', diagnostic='Saved decision validated; successor verification has not yet applied it.',
                            **identity_confirmation)
                        # Keep exactly the approved source snapshots. New evidence needs
                        # reconsideration, not a silent rebinding of the old approval.
                        documents = v.validate_documents(source_packet['stages']['verification']['sources'])
                        acquire = False
            # Publish intent and a reviewable packet before any external operation.
            with db:
                pid = db.execute('''INSERT INTO preparation_runs(campaign_id,campaign_version,started_at,status)
                    VALUES(?,?,?,'running')''', (campaign, member[0], v.now())).lastrowid
                root = directory / str(pid)
                client = OpenRouterVerifier(root, .25, completion_transport)
                v.write_json(client.directory / 'allowance.json', dict(budget=.25, model='openai/gpt-5-mini', started_at=v.now()))
                declaration = dict(generator=VERSION, mode=mode, exploratory=exploratory, settings=config.configuration(), billing_directory=str(client.directory),
                                   spent_before=before, budget=config.batch_budget, identity=research.input_fingerprint(db, oid))
                db.execute('UPDATE preparation_runs SET settings_json=? WHERE preparation_run_id=?', (research.encoded(declaration), pid))
                packet = dict(generator=VERSION, mode=mode, stages={}, stage_hashes={}, stage_bindings={}, stage_reuse={}, payload=None, revision=0, events=[],
                              contact_status='missing', draft_status='missing', candidate_id=None, approval=None)
                if identity_confirmation:
                    packet.update(identity_inheritance=identity_confirmation, identity_decision=source_packet['identity_decision'])
                rid = db.execute('''INSERT INTO prospect_reviews(organization_id,preparation_run_id,created_at,updated_at,details_json)
                    VALUES(?,?,?,?,?)''', (oid, pid, v.now(), v.now(), research.encoded(packet))).lastrowid
            clients = (client, OpportunityAnalyzer(root, .25, completion_transport), OutreachGenerator(root, .25, completion_transport))

            retained_binding = None

            def gate(reservation=0):
                if (research.input_fingerprint(db, oid) != declaration['identity']
                        or not research.check_authorization(db, oid, campaign, config)['allowed']):
                    raise ValueError('current_eligibility_or_identity_hold')
                if retained_binding is not None:
                    current_run = db.execute('SELECT * FROM research_runs WHERE run_id=?', (retained_run,)).fetchone()
                    if not current_run or digest(dict(current_run)) != retained_binding:
                        raise ValueError('retained_research_changed')
                if packet['stage_reuse']:
                    current_source = db.execute('SELECT details_json FROM prospect_reviews WHERE prospect_review_id=?',
                                                (retained_review_id,)).fetchone()
                    if not current_source or digest(json.loads(current_source[0])) != digest(source_packet):
                        raise ValueError('stage_source_changed')
                if identity_confirmation:
                    inherited_identity(db, dict(organization_id=oid, research_run_id=retained_run), packet, active_preparation=pid)
                spent = reconcile(db)
                checkpoint(db, pid)
                if spent + reservation > before + config.batch_budget + 1e-9:
                    raise v.SemanticFailure('preparation_budget_exhausted', systemic=False)
                return spent

            for c in clients:
                c.before_dispatch = gate
                c.isolate_content_failures = True
            prior, run, stage = {}, None, 'research'
            corroborate_name = False
            name = research.prepare_input(db, oid)['name']
            try:
                for stage in (('research',) if mode == 'research-only' else pipeline.STAGES[:-1]):
                    packet['active_stage'] = stage
                    save(db, rid, packet)
                    gate()
                    if stage == 'research' and retained_run is not None:
                        from .research_reuse import candidate
                        from .research_diagnostics import VALIDATOR_VERSION, issue
                        run = retained_run
                        with db:
                            db.execute('UPDATE prospect_reviews SET research_run_id=? WHERE prospect_review_id=?', (run, rid))
                        packet['revalidation'] = dict(run_id=run, source_review_id=retained_review_id,
                            source_revision=retained_revision, validator_version=VALIDATOR_VERSION,
                            identity_decision=identity_reuse,
                            recorded_at=v.now(), outcome='started', promoted=False,
                            original_run_sha256=digest(dict(db.execute('SELECT * FROM research_runs WHERE run_id=?', (run,)).fetchone())))
                        save(db, rid, packet)
                        if identity_reuse['status'] in ('stale', 'rejected'):
                            packet['revalidation'].update(outcome='failed', errors=[
                                issue('adjudication', 'saved_identity_decision_requires_reconsideration', '$', identity_reuse['diagnostic'])])
                            raise v.SemanticFailure('saved_identity_decision_requires_reconsideration',
                                systemic=identity_reuse['status'] != 'rejected' and identity_reuse.get('reason_code') not in (
                                    'stale_retained_research', 'retained_identity_changed', 'restricted_retained_source'))
                        try:
                            dossier, _, _, replay = candidate(db, run, oid, campaign)
                        except (ValueError, TypeError, KeyError, RecursionError) as exc:
                            code = str(exc) if str(exc) in (
                                'retained_validation_failure_required', 'incompatible_retained_research',
                                'stale_retained_research', 'retained_provenance_changed', 'retained_identity_changed',
                                'inconsistent_retained_research', 'restricted_retained_source') else 'unsafe_retained_artifact'
                            packet['revalidation'].update(outcome='failed', errors=[
                                issue('retention', code, '$', 'Retained output is not eligible for reuse.')])
                            raise v.SemanticFailure(code, systemic=code in (
                                'unsafe_retained_artifact', 'inconsistent_retained_research',
                                'retained_provenance_changed')) from None
                        packet['revalidation'].update(replay)
                        packet['revalidation']['recorded_at'] = v.now()
                        save(db, rid, packet)
                        if dossier is None:
                            raise v.SemanticFailure('retained_revalidation_failed')
                        retained_binding = replay['original_run_sha256']
                        value = dict(run_id=run, reused=True, revalidation=json.loads(research.encoded(packet['revalidation'])))
                    elif stage == 'research':
                        applicable = [r for r in research.history(db, oid) if r['status'] == 'completed'
                                      and r['input_fingerprint'] == declaration['identity'] and r['campaign_id'] == campaign
                                      and json.loads(r['dossier_json'])['organization_identity']['name'] == name]
                        if applicable:
                            run = applicable[0]['run_id']
                            value = dict(run_id=run, reused=True)
                        else:
                            gate(config.request_budget)
                            value = research.execute(db, oid, campaign, config, force=True, backend=research_backend)
                            run = value.get('run_id')
                            with db:
                                db.execute('UPDATE prospect_reviews SET research_run_id=? WHERE prospect_review_id=?', (run, rid))
                            gate()  # Unknown costs or unsettled results remain systemic holds.
                            from .research_identity import preparation_name_candidate
                            stored = db.execute('SELECT dossier_json FROM research_runs WHERE run_id=?', (run,)).fetchone()[0]
                            name_differs = bool(stored and json.loads(stored)['organization_identity']['name'] != name)
                            try:
                                if name_differs or value['status'] != 'completed':
                                    preparation_name_candidate(db, run)
                            except (ValueError, TypeError, KeyError):
                                error = db.execute('SELECT error_code FROM research_runs WHERE run_id=?', (run,)).fetchone()[0]
                                raise v.SemanticFailure(error or 'research_insufficient_evidence',
                                    systemic=error not in (None, 'dossier_validation_failed', 'invalid_provider_output',
                                        'provider_incomplete', 'provider_http_400', 'provider_http_422', 'research_input_limit'),
                                    **({'provider_error': value['metrics']['provider_error']}
                                       if value['metrics'].get('provider_error') else {})) from None
                            else:
                                corroborate_name = name_differs
                                if corroborate_name:
                                    value['name_verification_required'] = True
                        with db:
                            db.execute('UPDATE prospect_reviews SET research_run_id=? WHERE prospect_review_id=?', (run, rid))
                    else:
                        binding = stage_binding(stage, prior,
                            db.execute('SELECT * FROM research_runs WHERE run_id=?', (run,)).fetchone(),
                            documents, acquire, packet.get('identity_decision'),
                            retained=retained_run is not None, corroborate_name=corroborate_name)
                        cached = None
                        if (retained_run is not None and identity_reuse['status'] != 'reconsideration_required'
                                and source_packet.get('stage_bindings', {}).get(stage) == binding):
                            cached = source_packet['stages'].get(stage)
                            if stage == 'verification' and cached is not None and (
                                    cached['status'] not in ('completed', 'completed_with_gaps', 'identity_provisional')
                                    or cached.get('semantic_stop') or cached['metrics'].get('remote_failures')
                                    or cached['metrics'].get('local_failures')):
                                cached = None
                            if cached is not None:
                                guard(db, source, source_packet, require_identity=False, identity_only=True,
                                      _active_preparation=pid)
                                if digest(cached) != source_packet['stage_hashes'][stage]:
                                    raise ValueError('stage_evidence_changed')
                        if cached is not None:
                            value = json.loads(research.encoded(cached))
                            if stage == 'verification' and identity_confirmation:
                                value['identity_confirmation'] = identity_confirmation
                                (root / 'verification').mkdir(mode=0o700, exist_ok=True)
                                value['receipt_path'] = str(root / 'verification' / 'reused.json')
                                v.write_json(value['receipt_path'], value)
                            packet['stage_reuse'][stage] = dict(source_review_id=retained_review_id,
                                source_sha256=digest(cached), input_sha256=binding)
                        else:
                            value = pipeline.stage_result(db, stage, prior, run, oid, name, root / 'verification',
                                documents, acquire, *clients, .25, corroborate_name=corroborate_name,
                                retained_revalidation=retained_run is not None, qualified_preparation=True,
                                identity_confirmation=(dict(provenance=identity_confirmation,
                                    decision=packet['identity_decision'], sources=documents) if identity_confirmation else None))
                        packet['stage_bindings'][stage] = binding
                        if stage == 'verification' and identity_confirmation:
                            applied = value.get('identity_decision_applied') is True
                            packet['revalidation'].update(adjudication_applied=applied,
                                adjudication_policy='production-preparation')
                            packet['revalidation']['identity_decision'].update(
                                status='applied' if applied else 'conflicting' if value['status'] == 'identity_conflicting' else 'stale',
                                diagnostic=('Validated saved organization identity only; contact acceptance and outreach approval remain required.' if applied else
                                    'Current verification does not support the saved identity decision. Review the evidence and reconsider the identity.'))
                    prior[stage] = value
                    packet['stages'][stage] = value
                    packet['stage_hashes'][stage] = digest(value)
                    save(db, rid, packet)
                    gate()
                if mode == 'research-only':
                    from .research_quality import export_run, opportunity_bundle
                    artifact = export_run(db, run)
                    packet['research_export'] = artifact
                    packet['skipped_stages'] = {s: 'deliberately_skipped_research_only'
                        for s in ('verification', 'contacts', 'opportunities', 'outreach')}
                    if exploratory:
                        stage = 'exploratory_opportunities'
                        packet['active_stage'] = stage
                        save(db, rid, packet)
                        value = clients[1].analyze(opportunity_bundle(artifact))
                        value.update(status='unverified_exploration', identity_status='unverified',
                                     contact_eligible=False, outreach_eligible=False)
                        packet['stages'][stage] = value
                        packet['stage_hashes'][stage] = digest(value)
                    payload = review_payload(oid, name, run, declaration['identity'], prior)
                    payload.update(identity_status='unverified',
                        identity_assessment='Source-reported and unverified; verification deliberately skipped.',
                        restrictions=artifact['restrictions'], incomplete_stages=[])
                    packet.update(payload=payload, payload_sha256=digest(payload), active_stage=None)
                    spent = gate()
                    summary = json.loads(db.execute('SELECT summary_json FROM preparation_runs WHERE preparation_run_id=?', (pid,)).fetchone()[0])
                    summary.update(mode=mode, outcome='research_only_completed', spent=spent-before,
                                   duration_seconds=time.monotonic()-started, research=artifact['provenance'])
                    save(db, rid, packet)
                    with db:
                        db.execute("UPDATE preparation_runs SET status='completed',completed_at=?,summary_json=? WHERE preparation_run_id=?",
                            (v.now(), research.encoded(summary), pid))
                    return rid
                payload = review_payload(oid, name, run, declaration['identity'], prior)
                if packet.get('revalidation'):
                    payload['provenance']['revalidation'] = packet['revalidation']
                packet.update(payload=payload, payload_sha256=digest(payload), active_stage=None,
                    contact_status='pending-review' if review.approvable_contacts(payload) else 'missing')
                original, draft_id = prior['outreach'], None
                packet['draft_status'] = ('pending-review' if original.get('status') == 'draft_only' else
                                          'deferred' if original.get('status') == 'abstained' else 'rejected')
                spent = gate()
                summary = json.loads(db.execute('SELECT summary_json FROM preparation_runs WHERE preparation_run_id=?', (pid,)).fetchone()[0])
                summary.update(mode=mode, duration_seconds=time.monotonic()-started,
                               spent=spent-before, outcome=packet['draft_status'])
                with db:
                    if packet['draft_status'] == 'pending-review':
                        draft_id = save_outreach_draft(db, oid, 'general_it', 'professional_warm', 'short',
                            original.get('metrics', {}).get('actual_model', 'openai/gpt-5-mini'),
                            dict(subject=original['answer']['subject'], body=original['answer']['body'],
                                 personalization_basis='Verified public evidence; human review required.', warnings=payload['restrictions']), commit=False)
                    db.execute('UPDATE prospect_reviews SET draft_id=?,details_json=?,updated_at=? WHERE prospect_review_id=?',
                               (draft_id, research.encoded(packet), v.now(), rid))
                    db.execute("UPDATE preparation_runs SET status='completed',completed_at=?,summary_json=? WHERE preparation_run_id=?",
                        (v.now(), research.encoded(summary), pid))
            except BaseException as exc:
                # Retain partial outputs and stop ambiguities; never redispatch an intent.
                systemic = not isinstance(exc, v.SemanticFailure) or exc.diagnostic['systemic']
                if isinstance(exc, v.SemanticFailure) and exc.diagnostic['code'] == 'verification_budget_stopped':
                    reconcile(db)
                    systemic = False
                try:
                    reconcile(db)
                    checkpoint(db, pid)
                except (ValueError, OSError, KeyError, TypeError):
                    systemic = True
                packet['failure'] = dict(stage=stage, code=exc.diagnostic['code'] if isinstance(exc, v.SemanticFailure) else 'preparation_stopped',
                                         systemic=systemic)
                if isinstance(exc, v.SemanticFailure) and exc.diagnostic.get('provider_error'):
                    packet['failure']['provider_error'] = exc.diagnostic['provider_error']
                if isinstance(exc, v.SemanticFailure) and exc.diagnostic.get('receipt_path'):
                    packet['failure']['receipt_path'] = exc.diagnostic['receipt_path']
                if stage == 'research' and run is not None:
                    diagnostic = db.execute('SELECT diagnostics_json FROM research_runs WHERE run_id=?', (run,)).fetchone()[0]
                    packet['failure']['validation_errors'] = (packet.get('revalidation') or
                        json.loads(diagnostic or 'null') or {}).get('errors', [])
                if not systemic:
                    if stage == 'verification' and packet['failure'].get('receipt_path'):
                        retained_receipt = v.load_json(packet['failure']['receipt_path'])
                        packet['stages']['verification'] = retained_receipt
                        packet['stage_hashes']['verification'] = digest(retained_receipt)
                    payload = review_payload(oid, name, run, declaration['identity'], packet['stages'], packet['failure'])
                    packet.update(payload=payload, payload_sha256=digest(payload), active_stage=None)
                save(db, rid, packet)
                summary = json.loads(db.execute('SELECT summary_json FROM preparation_runs WHERE preparation_run_id=?', (pid,)).fetchone()[0])
                summary.update(packet['failure'], mode=mode, duration_seconds=time.monotonic()-started)
                with db:
                    db.execute('UPDATE preparation_runs SET status=?,completed_at=?,summary_json=? WHERE preparation_run_id=?',
                        ('interrupted' if systemic else 'failed', v.now(), research.encoded(summary), pid))
                if not isinstance(exc, Exception):
                    raise
            return rid


def guard(db, row, packet, *, require_identity=True, identity_only=False, _seen=(), _active_preparation=None):
    """Approval/copy binding: canonical identities, unchanged evidence and accounting."""
    prep = db.execute('SELECT * FROM preparation_runs WHERE preparation_run_id=?', (row['preparation_run_id'],)).fetchone()
    declaration = json.loads(prep['settings_json'])
    if declaration.get('mode') == 'research-only':
        raise ValueError('research_only_not_eligible')
    payload = packet['payload']
    if (prep['status'] not in (('completed',) if require_identity else ('completed', 'failed')) or declaration.get('generator') != VERSION
            or digest(payload) != packet['payload_sha256'] or payload['organization_id'] != row['organization_id']
            or payload['provenance']['run_id'] != row['research_run_id']):
        raise ValueError('preparation_evidence_changed')
    for stage, value in packet['stages'].items():
        if digest(value) != packet['stage_hashes'][stage]:
            raise ValueError('stage_evidence_changed')
    for stage, provenance in packet.get('stage_reuse', {}).items():
        source = db.execute('SELECT * FROM prospect_reviews WHERE prospect_review_id=?',
                            (provenance['source_review_id'],)).fetchone()
        if (not source or source['organization_id'] != row['organization_id']
                or source['research_run_id'] != row['research_run_id']):
            raise ValueError('stage_source_changed')
        original = json.loads(source['details_json'])
        if (digest(original['stages'][stage]) != provenance['source_sha256']
                or original['stage_hashes'][stage] != provenance['source_sha256']
                or original['stage_bindings'][stage] != provenance['input_sha256']
                or packet['stage_bindings'][stage] != provenance['input_sha256']):
            raise ValueError('stage_source_changed')
    for key, stage in ([] if identity_only else [('contacts', 'contacts'), ('opportunity', 'opportunities'), ('outreach', 'outreach')]):
        if payload[key] != packet['stages'].get(stage):
            raise ValueError('review_stage_association_changed')
    if not identity_only and row['draft_id'] is not None:
        draft = db.execute('SELECT * FROM outreach_drafts WHERE draft_id=? AND organization_id=?',
                           (row['draft_id'], row['organization_id'])).fetchone()
        original = payload['outreach'].get('answer', {})
        if not draft or draft['generated_subject'] != original.get('subject') or draft['generated_body'] != original.get('body'):
            raise ValueError('original_draft_association_changed')
    if not identity_only and packet['contact_status'] == 'approved':
        candidate = next((c for c in review.approvable_contacts(payload) if c['candidate_id'] == packet['candidate_id']), None)
        if not candidate or not db.execute('''SELECT 1 FROM contacts c JOIN contact_observations o USING(contact_id)
            WHERE c.contact_id=? AND c.email=? AND o.organization_id=?''',
            (row['contact_id'], candidate['channel']['value'], row['organization_id'])).fetchone():
            raise ValueError('accepted_recipient_association_changed')
    receipt = packet['stages']['verification']
    status = receipt['status']
    identity = {'identity_provisional': 'provisional', 'identity_held': 'held',
                'identity_conflicting': 'conflicting'}.get(status, 'confirmed' if status in (
                    'completed', 'completed_with_gaps') else 'unverified')
    if not identity_only:
        identity = review_payload(row['organization_id'], payload['name'], row['research_run_id'],
                                  declaration['identity'], packet['stages'])['identity_status']
    if identity != payload.get('identity_status'):
        raise ValueError('identity_status_association_changed')
    run = dict(db.execute('SELECT * FROM research_runs WHERE run_id=? AND organization_id=?',
                         (row['research_run_id'], row['organization_id'])).fetchone())
    if (digest(v.load_json(receipt['receipt_path'])) != digest(receipt)
            or v.checks.fingerprint(json.dumps(run, sort_keys=True)) != receipt['research_run_fingerprint']
            or research.input_fingerprint(db, row['organization_id']) != declaration['identity']
            or not research.check_authorization(db, row['organization_id'], prep['campaign_id'], ResearchSettings(**declaration['settings']))['allowed']):
        raise ValueError('current_evidence_or_eligibility_hold')
    if packet.get('revalidation'):
        from .research_reuse import candidate
        dossier, _, _, replay = candidate(db, row['research_run_id'], row['organization_id'], prep['campaign_id'])
        if (dossier is None or (not identity_only and replay != receipt['input_binding']['revalidation'])
                or replay['original_run_sha256'] != receipt['input_binding']['revalidation']['original_run_sha256']
                or replay['original_run_sha256'] != packet['revalidation']['original_run_sha256']):
            raise ValueError('retained_revalidation_changed')
    if any(r['status'] in ('running', 'interrupted') and r['preparation_run_id'] != _active_preparation for r in records(db)):
        raise ValueError('unresolved_preparation')
    reconcile(db)
    if packet.get('identity_inheritance'):
        original_receipt = inherited_identity(db, row, packet, _seen, _active_preparation)
        if (not receipt.get('identity_decision_applied')
                or receipt.get('identity_confirmation') != packet['identity_inheritance']
                or v.validate_documents(receipt['sources']) != v.validate_documents(original_receipt['sources'])):
            raise ValueError('inherited_identity_evidence_changed')
    if payload.get('identity_status') in ('provisional', 'held', 'conflicting', 'unverified'):
        from .research_identity import adjudicated_name
        from .research_diagnostics import parse_original
        from .research_schema import validate_dossier
        diagnostic = json.loads(run['diagnostics_json'])
        candidate, _, _ = validate_dossier(parse_original(diagnostic['output_text']), diagnostic['citations'])
        decision = packet.get('identity_decision')
        if decision and not packet.get('identity_inheritance'):
            if (decision.get('receipt_sha256') != digest(receipt)
                    or decision.get('payload_sha256') != packet['payload_sha256']):
                raise ValueError('identity_decision_binding_changed')
        failures = []
        confirmed = bool(payload.get('identity_status') in ('provisional', 'held') and decision and decision.get('receipt_sha256') == digest(receipt)
            and decision.get('payload_sha256') == packet['payload_sha256']
            and adjudicated_name(run, diagnostic, candidate, decision['adjudication'], receipt['sources'], preparation=True, supporting_rows=receipt['receipts'],
                failure_reasons=failures,
                locality={k: val for k, val in research.prepare_input(db, row['organization_id']).items() if k in ('city', 'state', 'zip_code')}))
        if decision and not packet.get('identity_inheritance'):
            decision_action = {'approved': 'identity_confirm', 'rejected': 'identity_reject',
                               'unresolved': 'identity_defer'}.get(decision['adjudication']['disposition'])
            if not any(e['action'] == decision_action and json.loads(e['details_json']) == decision
                       for e in packet['events']):
                raise ValueError('identity_decision_event_changed')
        confirmed = confirmed and any(e['action'] == 'identity_confirm' and json.loads(e['details_json']) == decision
                                      for e in packet['events'])
        if identity_only and decision and not confirmed:
            raise IdentityReconsideration(failures)
        if require_identity and not confirmed:
            raise ValueError('organization_identity_requires_confirmation')
        return confirmed
    return True


def close_interrupted(database, review_id, revision):
    """Explicit human recovery, only after existing accounting proves settlement."""
    database = Path(database).resolve()
    directory = Path(str(database) + '.preparation')
    with open(directory / 'lock', 'a', opener=lambda p, f: os.open(p, f, 0o600)) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with closing(connect(database)) as db:
            db.execute('BEGIN IMMEDIATE')
            try:
                row = db.execute('SELECT * FROM prospect_reviews WHERE prospect_review_id=?', (review_id,)).fetchone()
                if not row:
                    raise ValueError('review_not_found')
                prep = db.execute('SELECT * FROM preparation_runs WHERE preparation_run_id=?', (row['preparation_run_id'],)).fetchone()
                packet = json.loads(row['details_json'])
                if (json.loads(prep['settings_json']).get('generator') != VERSION
                        or packet.get('generator') != VERSION or packet.get('synthetic')
                        or prep['status'] not in ('running', 'interrupted') or packet['revision'] != revision):
                    raise ValueError('not_an_interrupted_production_attempt')
                reconcile(db)  # Does not release, reset, remove or invent financial records.
                packet['revision'] += 1
                packet['events'].append(dict(recorded_at=v.now(), action='close_interrupted',
                    details_json=research.encoded(dict(note='Operator reviewed the retained stop; all accounting reconciled. No dispatch or retry.'))))
                packet['hold_closed_at'] = v.now()
                db.execute("UPDATE preparation_runs SET status='failed',completed_at=? WHERE preparation_run_id=?", (v.now(), prep['preparation_run_id']))
                db.execute('UPDATE prospect_reviews SET details_json=?,updated_at=? WHERE prospect_review_id=?',
                           (research.encoded(packet), v.now(), review_id))
                db.commit()
            except BaseException:
                db.rollback()
                raise
