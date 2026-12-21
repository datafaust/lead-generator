"""Serial prospect preparation in an isolated workspace using M3–M7 components.

Stage intents prevent automatic retries after ambiguous interruptions. Financial
truth remains in research_runs and the existing append-only completion journals.
"""
import fcntl
import json
import os
import re
from contextlib import closing
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

from . import research, review, verification as v
from .contact_refinement import rank_candidates
from .migrations import backup_database, read_only
from .opportunity_analysis import OpportunityAnalyzer
from .outreach_generation import OutreachGenerator
from .qualification import rank_campaign, select_batch
from .research_continuation import (accounting_scope, cumulative_spend, persist_scope,
                                    stored_scope, known_cost)
from .research_identity import digest
from .research_types import ResearchSettings
from .storage import connect
from .verification_openrouter import OpenRouterVerifier

VERSION = 'prospect-pipeline-1'
STAGES = ('research', 'verification', 'contacts', 'opportunities', 'outreach', 'review')


def prepare(source, directory):
    """Explicit backup only; never migrate or write the selected source database."""
    source, directory = Path(source).resolve(), Path(directory).resolve()
    if source == directory / 'review.db':
        raise ValueError('isolated_source_required')
    with closing(read_only(source)) as db:
        if stored_scope(db) is not None:
            raise ValueError('bound_experiment_requires_separate_installation_rehearsal')
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='research_runs'").fetchone() and any(
                json.loads(r[0]).get('continuation_accounting') for r in db.execute('SELECT configuration_json FROM research_runs')):
            raise ValueError('cannot_rebase_existing_financial_scope')
    directory.mkdir(mode=0o700, parents=False, exist_ok=False)
    backup_database(source, directory / 'review.db')
    with closing(connect(directory / 'review.db', migrate_existing=True)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='workspace_prospect_reviews'").fetchone():
            review.initialize(db)
        db.executescript('''
            CREATE TABLE pipeline_stages (
                organization_id TEXT NOT NULL, stage TEXT NOT NULL,
                input_sha256 TEXT NOT NULL, status TEXT NOT NULL,
                result_json TEXT, result_sha256 TEXT, updated_at TEXT NOT NULL,
                PRIMARY KEY (organization_id, stage));
        ''')
    v.write_json(directory / 'pipeline.json', dict(version=VERSION, source_database=str(source)))
    # An empty queue is reviewable before execution; approvals remain guarded.
    v.write_json(directory / 'review-manifest.json', dict(
        version=1, pipeline=VERSION, source_database=str(directory / 'review.db'),
        eligibility_database=str(source), inputs={}, journals=[], spent=0))
    return dict(directory=str(directory), database=str(directory / 'review.db'))


def selection(db, campaign, settings, limit=10, organization_ids=None):
    if type(limit) is not int or not 1 <= limit <= 30:
        raise ValueError('pipeline limit must be 1–30')
    ranked, _ = rank_campaign(db, campaign, research.current_config(db, campaign), date.today().isoformat())
    if organization_ids is not None:
        if (not isinstance(organization_ids, list) or len(organization_ids) > 30
                or len(set(organization_ids)) != len(organization_ids)
                or any(not isinstance(x, str) for x in organization_ids)):
            raise ValueError('invalid organization selection')
        if set(organization_ids) - {r['organization_id'] for r in ranked}:
            raise ValueError('organization not in campaign')
        ranked = [r for r in ranked if r['organization_id'] in organization_ids]
    excluded = set()
    if organization_ids is None and db.execute("SELECT 1 FROM sqlite_master WHERE name='pipeline_stages'").fetchone():
        excluded = {r[0] for r in db.execute("SELECT organization_id FROM pipeline_stages WHERE stage='review' OR status='rejected'")}
    candidates = [r for r in ranked if r['organization_id'] not in excluded and research._gate(db, r['organization_id'], campaign, r, settings)['allowed']]
    return [r['organization_id'] for r in select_batch(candidates, limit=limit)]


def findings(report, name):
    """Supported exact-source subset, with gaps retained; no frozen audit adapter."""
    docs = {d['document_id']: d for d in report['sources']}
    claims = []
    for fact in report['supported_factual_subset']['facts']:
        if fact['category'] in ('contact', 'leader', 'identity', 'name_corroboration'):
            continue
        citations = []
        for ref in fact['source_support']:
            doc = docs[ref['document_id']]
            if doc['incomplete'] or doc['excerpts'][ref['excerpt_index']] != ref['quote'] or doc['url'] != ref['source_url']:
                raise ValueError('source_receipt_integrity_failure')
            citations.append({k: ref[k] for k in ('document_id', 'excerpt_index', 'quote', 'source_url')})
        if citations:
            claims.append(dict(claim_id=fact['claim_id'], claim=fact['verified_claim'],
                               disposition='retain_source_reported', citations=citations))
    restrictions = (["Provisional organization association: name equivalence is unresolved. Findings and hypotheses are conditional on this match; draft only, no acceptance or outreach approval."]
                    if report.get('status') == 'identity_provisional' else
                    ['Organization association held: findings retained for review only; downstream generation unavailable.']
                    if report.get('status') in ('identity_held', 'identity_conflicting') else [])
    return dict(organization=name, claims=claims,
                information_gaps=report['supported_factual_subset']['information_gaps'],
                restrictions=restrictions + ['Automated source support; human review pending. Published workflows do not establish deficiencies, budgets or buying intent.'])


def contacts(report, oid, run, identity, name):
    """Conservative general-channel discovery from complete first-party blocks.

    No role/person joining. Only explicit general/business inquiry labels qualify;
    unknown purpose and client-care channels remain unsuitable.
    """
    host = urlsplit(identity['website']).hostname
    if not host:
        return dict(outcome='insufficient_evidence', recommended_candidate_id=None,
                    candidates=[], documents=[], restrictions=[], accepted=False,
                    human_approval_required=True, evidence_gaps=['No verified organizational website.'])
    candidates = []
    for doc in report['sources'][:20]:
        if doc['incomplete'] or urlsplit(doc['url']).hostname.removeprefix('www.') != host.removeprefix('www.'):
            continue
        for index, quote in enumerate(doc['excerpts']):
            if v.checks.INJECTION.search(quote):
                raise ValueError('suspicious_source_instructions')
            if (not re.search(r'\b(general (information|inquir(?:y|ies))|business inquir(?:y|ies))\b', quote, re.I)
                    or re.search(r'\b(support|emergency|patient|client care|appointments?)\b', quote, re.I)):
                continue
            emails = re.findall(r'[A-Za-z0-9_.+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}', quote)
            if len(set(emails)) != 1:
                continue
            for email in emails[:1]:
                from .contacts import email_address
                if email_address(email) != email or email.split('@')[1] != host.removeprefix('www.'):
                    continue
                candidates.append(dict(candidate_id=f'{doc["document_id"]}:{index}:{len(candidates)}',
                    name='', role='', role_review='unverified', association_review='unverified',
                    channel_review='source_verified', role_refs=[], association_refs=[],
                    channel_refs=[dict(document_id=doc['document_id'], excerpt_index=index, quote=quote)],
                    channel=dict(kind='email', value=email, purpose='general_inquiry')))
    return rank_candidates(dict(version=1, organization_id=oid, organization_name=name, run_id=run,
        verified_website=identity['website'],
        identity_status='provisional' if report.get('status') == 'identity_provisional' else 'confirmed', restrictions=[],
        research_provenance=dict(run_id=run, receipt_path=report['receipt_path'],
            original_status=report.get('input_binding', {}).get('original_status', 'completed')),
        documents=report['sources'][:20], candidates=candidates[:50]))


def execute(directory, campaign, settings, *, limit=10, organization_ids=None,
            research_backend=None, completion_transport=None,
            documents=(), acquire=True, completion_budget=.25, max_failures=3, batch_size=None):
    """Operator-controlled execution. Dependencies can use synthetic transports.

    No automatic retry of any stored stage, failed record or ambiguous intent.
    """
    directory = Path(directory).resolve()
    settings.validate()
    if not known_cost(completion_budget) or not 0 < completion_budget <= .25 or type(acquire) is not bool:
        raise ValueError('invalid pipeline completion budget or acquisition setting')
    documents = v.validate_documents(list(documents))
    if settings.prompt_version in ('organization-research-3', 'organization-research-4', 'organization-research-5') and not settings.research_as_of:
        raise ValueError('pipeline requires a pinned research_as_of date')
    if batch_size is not None and (type(batch_size) is not int or not 1 <= batch_size <= 30):
        raise ValueError('pipeline batch size must be 1–30')
    if settings.retries or type(max_failures) is not int or not 1 <= max_failures <= 10:
        raise ValueError('invalid pipeline continuation settings')
    if v.load_json(directory / 'pipeline.json')['version'] != VERSION:
        raise ValueError('unsupported pipeline workspace')
    # One lock spans all stages, including local transitions and provider calls.
    with open(directory / 'pipeline.lock', 'a', opener=lambda p, f: os.open(p, f, 0o600)) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with closing(connect(directory / 'review.db')) as db:
            config = dict(version=VERSION, campaign=campaign, settings=settings.configuration(),
                          completion_budget=completion_budget, acquire=acquire, documents_sha256=digest(documents), max_failures=max_failures)
            config_path = directory / 'pipeline-config.json'
            if config_path.exists():
                saved_config = v.load_json(config_path)
                cohort = saved_config['cohort']
                config['cohort'] = cohort
                if saved_config != config or organization_ids is not None and set(organization_ids) != set(cohort):
                    raise ValueError('pipeline_configuration_changed')
            else:
                cohort = selection(db, campaign, settings, limit, organization_ids)
                if not cohort:
                    return dict(results=[], spent=0)
                config['cohort'] = cohort
                v.write_json(config_path, config)
            journals = []
            for oid in cohort:
                root = directory / 'completion' / digest(oid)
                # Existing constructor validates the per-journal ceiling.
                client = OpenRouterVerifier(root, completion_budget, completion_transport)
                allowance = client.directory / 'allowance.json'
                if not allowance.exists():
                    v.write_json(allowance, dict(budget=completion_budget, model='openai/gpt-5-mini', started_at=v.now()))
                journals.append(str(client.directory))
            persist_scope(db, 'shared', journals, settings.batch_budget)

            def reconcile():
                accounting_scope(db, 'shared', journals, settings.batch_budget)
                total = cumulative_spend(db, billing_directories=journals)
                if total > settings.batch_budget:
                    raise ValueError('pipeline_budget_exceeded')
                return total

            def before_dispatch(reservation):
                if reconcile() + reservation > settings.batch_budget + 1e-9:
                    raise ValueError('pipeline_reservation_exceeds_remaining_budget')
            reconcile()
            if db.execute("SELECT 1 FROM pipeline_stages WHERE status='safety_stopped' OR (status='running' AND stage NOT IN ('contacts','review'))").fetchone():
                raise ValueError('unresolved_pipeline_intent_or_stop_requires_review')
            ids = selection(db, campaign, settings, 30, cohort)
            finished = {r[0] for r in db.execute("SELECT organization_id FROM pipeline_stages WHERE stage='review' OR status='rejected'")}
            ids.sort(key=lambda oid: oid in finished)
            ids = ids[:batch_size or limit]
            results, failures = [], 0
            for oid in ids:
                root = directory / 'completion' / digest(oid)
                semantic_client = OpenRouterVerifier(root, completion_budget, completion_transport)
                opportunity_client = OpportunityAnalyzer(root, completion_budget, completion_transport)
                outreach_client = OutreachGenerator(root, completion_budget, completion_transport)
                for client in (semantic_client, opportunity_client, outreach_client):
                    def dispatch_gate(reservation):
                        if not current_allowed(db, directory, oid, campaign, settings):
                            raise ValueError('eligibility_changed_before_dispatch')
                        before_dispatch(reservation)
                    client.before_dispatch = dispatch_gate
                    client.isolate_content_failures = True
                if not current_allowed(db, directory, oid, campaign, settings):
                    continue
                input_hash = research.input_fingerprint(db, oid)
                prior = {}
                run = None
                name = research.prepare_input(db, oid)['name']
                outcome = 'completed'
                for stage in STAGES:
                    binding = digest(dict(config=config, identity=input_hash, previous=prior))
                    row = db.execute('SELECT * FROM pipeline_stages WHERE organization_id=? AND stage=?', (oid, stage)).fetchone()
                    if row and row['input_sha256'] != binding:
                        outcome = 'stale_requires_review'
                        break
                    if row and not (row['status'] == 'running' and stage in ('contacts', 'review')):
                        value = json.loads(row['result_json'])
                        if digest(value) != row['result_sha256']:
                            raise ValueError('pipeline_result_integrity_failure')
                        if row['status'] == 'rejected':
                            outcome = 'rejected'
                            if stage in ('research', 'verification', 'contacts'):
                                break
                    else:
                        reconcile()
                        if not current_allowed(db, directory, oid, campaign, settings):
                            outcome = 'blocked'
                            break
                        with db:
                            db.execute('''INSERT INTO pipeline_stages VALUES(?,?,?,?,NULL,NULL,?)
                                ON CONFLICT(organization_id,stage) DO UPDATE SET updated_at=excluded.updated_at''',
                                       (oid, stage, binding, 'running', v.now()))
                        status = 'completed'
                        try:
                            if stage == 'research':
                                history = research.history(db, oid)
                                if history:
                                    latest = history[0]
                                    if (latest['status'] != 'completed' or latest['input_fingerprint'] != input_hash
                                            or latest['campaign_id'] != campaign):
                                        raise v.SemanticFailure('existing_research_not_applicable', systemic=False)
                                    value = dict(run_id=latest['run_id'])
                                else:
                                    reports = research.run_batch(db, campaign, settings, organization_id=oid, limit=1,
                                        backend=research_backend, continue_record_failures=True,
                                        accounting_mode='shared', billing_directories=journals)
                                    reconcile()
                                    if not reports or reports[0].get('status') in ('safety_stopped', 'budget_stopped', 'blocked', 'skipped'):
                                        raise ValueError('research_dispatch_stopped')
                                    if reports[0].get('status') != 'completed':
                                        raise v.SemanticFailure('research_insufficient_evidence', systemic=False)
                                    value = dict(run_id=reports[0]['run_id'])
                            elif stage in ('verification', 'contacts', 'opportunities', 'outreach'):
                                value = stage_result(db, stage, prior, run, oid, name, directory / 'verification',
                                    documents, acquire, semantic_client, opportunity_client, outreach_client, completion_budget)
                            else:
                                payload = dict(organization_id=oid, name=name, findings=findings(prior['verification'], name),
                                    restrictions=findings(prior['verification'], name)['restrictions'], contacts=prior['contacts'],
                                    opportunity=prior['opportunities'], outreach=prior['outreach'], quality_reviews=[],
                                    original_research_status='completed', identity_status='confirmed',
                                    provenance=dict(pipeline=VERSION, run_id=run, input_sha256=input_hash,
                                                    verification=prior['verification']['receipt_path']))
                                # Atomic publication + stage finalization below.
                                value = dict(run_id=run, published=True)
                            if stage == 'contacts' and value['outcome'] == 'insufficient_evidence':
                                status = 'unsuitable_contact'
                            elif stage == 'opportunities' and not value['answer']['opportunities']:
                                status = 'no_opportunity'
                            elif stage == 'outreach' and value.get('status') == 'abstained':
                                status = 'abstained'
                            elif stage == 'verification' and not value['supported_factual_subset']['facts']:
                                status = 'insufficient_evidence'
                            reconcile()
                        except v.SemanticFailure as exc:
                            if exc.diagnostic['systemic']:
                                with db:
                                    db.execute("UPDATE pipeline_stages SET status='safety_stopped',updated_at=? WHERE organization_id=? AND stage=?", (v.now(), oid, stage))
                                raise
                            reconcile()  # Settled content failure only; never mask financial holds.
                            status, value = 'rejected', dict(reason=exc.diagnostic['code'], status='rejected', answer=dict(opportunities=[]))
                        except BaseException:
                            # A crash or unclassified failure leaves the durable running
                            # intent. Resumption cannot redispatch it automatically.
                            raise
                        with db:
                            if stage == 'review':
                                review.add_prospect(db, run, payload, commit=False)
                            db.execute('UPDATE pipeline_stages SET status=?,result_json=?,result_sha256=?,updated_at=? WHERE organization_id=? AND stage=?',
                                       (status, research.encoded(value), digest(value), v.now(), oid, stage))
                        if status == 'rejected':
                            outcome = 'rejected'
                            if stage in ('research', 'verification', 'contacts'):
                                break
                    if stage == 'verification':
                        current_run = dict(db.execute('SELECT * FROM research_runs WHERE run_id=?', (run,)).fetchone())
                        if (v.checks.fingerprint(json.dumps(current_run, sort_keys=True)) != value['research_run_fingerprint']
                                or digest(v.load_json(value['receipt_path'])) != digest(value)):
                            raise ValueError('cached_verification_no_longer_applicable')
                    prior[stage] = value
                    if stage == 'research':
                        run = value['run_id']
                results.append(dict(organization_id=oid, run_id=run, status=outcome))
                failures += outcome == 'rejected'
                if failures >= max_failures:
                    stopped = dict(reason='repeated_content_failures_require_review', failures=failures)
                    with db:
                        db.execute('INSERT INTO pipeline_stages VALUES(?,?,?,?,?,?,?)',
                            (oid, 'batch', digest(config), 'safety_stopped', research.encoded(stopped), digest(stopped), v.now()))
                    break
            spent = reconcile()
            # Live approval guard reads this DB as the source, and compares the
            # immutable stage bindings; the UI itself only writes review decisions.
            manifest = dict(version=1, pipeline=VERSION, source_database=str(directory / 'review.db'),
                            eligibility_database=v.load_json(directory / 'pipeline.json')['source_database'],
                            inputs={}, journals=journals, spent=spent)
            temporary = directory / 'review-manifest.tmp'
            with open(temporary, 'w', opener=lambda p, f: os.open(p, f, 0o600)) as stream:
                json.dump(manifest, stream)
            os.replace(temporary, directory / 'review-manifest.json')
            return dict(results=results, spent=spent)


def current_allowed(db, directory, oid, campaign, settings):
    if not research.check_authorization(db, oid, campaign, settings)['allowed']:
        return False
    with closing(read_only(v.load_json(directory / 'pipeline.json')['source_database'])) as source:
        if research.input_fingerprint(source, oid) != research.input_fingerprint(db, oid):
            return False
        return source_allowed(source, oid, campaign, settings)


def source_allowed(source, oid, campaign, settings):
    if source.execute("SELECT 1 FROM sqlite_master WHERE name='research_authorizations'").fetchone():
        return research.check_authorization(source, oid, campaign, settings)['allowed']
    ranked, _ = rank_campaign(source, campaign, research.current_config(source, campaign), date.today().isoformat())
    candidate = next((r for r in ranked if r['organization_id'] == oid), None)
    return bool(candidate and candidate['eligibility'] == 'eligible' and candidate['source_permission'] != 'denied')


def guard(manifest, row):
    """Approval-time evidence, live source holds and all-history reconciliation."""
    database = Path(manifest['source_database'])
    with closing(read_only(database)) as db:
        config = v.load_json(database.parent / 'pipeline-config.json')
        if db.execute("SELECT 1 FROM pipeline_stages WHERE status='safety_stopped' OR (status='running' AND stage NOT IN ('contacts','review'))").fetchone():
            raise ValueError('unresolved_pipeline_safety_hold')
        previous = {}
        oid = row['organization_id']
        for stage in STAGES:
            saved = db.execute('SELECT * FROM pipeline_stages WHERE organization_id=? AND stage=?', (oid, stage)).fetchone()
            if not saved or saved['status'] not in ('completed', 'unsuitable_contact', 'no_opportunity', 'abstained', 'insufficient_evidence'):
                raise ValueError('pipeline_incomplete_or_rejected')
            value = json.loads(saved['result_json'])
            if (digest(value) != saved['result_sha256'] or saved['input_sha256'] != digest(dict(
                    config=config, identity=research.input_fingerprint(db, oid), previous=previous))):
                raise ValueError('pipeline_evidence_changed')
            previous[stage] = value
        if previous['research']['run_id'] != row['run_id']:
            raise ValueError('pipeline_run_association_changed')
        receipt = previous['verification']
        if digest(v.load_json(receipt['receipt_path'])) != digest(receipt):
            raise ValueError('verification_receipt_changed')
        run = dict(db.execute('SELECT * FROM research_runs WHERE run_id=?', (row['run_id'],)).fetchone())
        if v.checks.fingerprint(json.dumps(run, sort_keys=True)) != receipt['research_run_fingerprint']:
            raise ValueError('research_evidence_changed')
        payload = row['payload']
        for key, stage in [('contacts', 'contacts'), ('opportunity', 'opportunities'), ('outreach', 'outreach')]:
            if payload[key] != previous[stage]:
                raise ValueError('review_stage_association_changed')
        settings = ResearchSettings(**config['settings'])
        if not research.check_authorization(db, oid, config['campaign'], settings)['allowed']:
            raise ValueError('current_eligibility_hold')
        scope = stored_scope(db)
        accounting_scope(db, scope['mode'], scope['directories'], scope['budget'])
        total = cumulative_spend(db, billing_directories=manifest['journals'])
        if total > scope['budget'] or abs(total - manifest['spent']) > 1e-9:
            raise ValueError('financial_state_changed')
        expected = research.input_fingerprint(db, oid)
    with closing(read_only(manifest['eligibility_database'])) as source:
        if research.input_fingerprint(source, oid) != expected:
            raise ValueError('source_identity_changed')
        allowed = source_allowed(source, oid, config['campaign'], settings)
        if not allowed:
            raise ValueError('source_eligibility_hold')
    return total


def stage_result(db, stage, prior, run, oid, name, verification_directory, documents, acquire,
                 semantic_client, opportunity_client, outreach_client, completion_budget, *, corroborate_name=False, retained_revalidation=False, qualified_preparation=False, identity_confirmation=None):
    """Shared M8 stages for isolated evaluation and canonical preparation."""
    if stage == 'verification':
        value = v.verify_research_run(db, run, directory=verification_directory,
            documents=documents, approved_urls=None if acquire else [], semantic=True,
            semantic_client=semantic_client, semantic_budget=completion_budget, corroborate_name=corroborate_name,
            retained_revalidation=retained_revalidation, qualified_preparation=qualified_preparation,
            identity_confirmation=identity_confirmation)
        if value.get('semantic_stop'):
            stop = value['semantic_stop']
            raise v.SemanticFailure(stop['code'], systemic=stop['systemic'], receipt_path=value['receipt_path'],
                **({'provider_error': stop['provider_error']} if stop.get('provider_error') else {}))
        if value['status'] in ('failed', 'interrupted'):
            raise v.SemanticFailure('verification_invalid_input_or_receipt', systemic=True)
        if qualified_preparation and any(r['target']['category'] == 'identity'
                and r['status'] in ('contradicted', 'source_mismatch') for r in value['receipts']):
            if value['status'] != 'identity_conflicting':
                raise ValueError('identity_conflict_receipt_mismatch')
        if value['status'] == 'identity_held' and not qualified_preparation:
            raise v.SemanticFailure('organization_name_requires_review', receipt_path=value['receipt_path'])
        if any(v.checks.INJECTION.search(q) for d in value['sources'] for q in d['excerpts']):
            raise ValueError('suspicious_source_instructions')
    elif qualified_preparation and prior['verification']['status'] in ('identity_held', 'identity_conflicting'):
        reason = 'Organization identity requires review; no safe downstream association.'
        if stage == 'contacts':
            value = dict(outcome='skipped', reason=reason, candidates=[], documents=[],
                         recommended_candidate_id=None, accepted=False, human_approval_required=True)
        elif stage == 'opportunities':
            value = dict(outcome='skipped', reason=reason, answer=dict(opportunities=[]))
        else:
            value = dict(status='abstained', abstention_reason=reason)
    elif stage == 'contacts':
        if retained_revalidation:
            from .research_reuse import candidate
            campaign = db.execute('SELECT campaign_id FROM research_runs WHERE run_id=?', (run,)).fetchone()[0]
            dossier, _, _, _ = candidate(db, run, oid, campaign)
            if dossier is None:
                raise ValueError('retained_revalidation_changed')
        else:
            dossier = json.loads(db.execute('SELECT dossier_json FROM research_runs WHERE run_id=?', (run,)).fetchone()[0])
        value = contacts(prior['verification'], oid, run, dossier['organization_identity'], name)
    elif stage == 'opportunities':
        evidence = findings(prior['verification'], name)
        value = (opportunity_client.analyze(evidence) if evidence['claims'] else
                 dict(answer=dict(opportunities=[]), outcome='insufficient_evidence'))
    elif stage == 'outreach':
        opportunities = prior['opportunities']['answer']['opportunities']
        if not opportunities or not prior['contacts']['recommended_candidate_id']:
            value = dict(status='abstained', abstention_reason='No suitable contact or supported opportunity.')
        else:
            value = outreach_client.generate(dict(evidence=findings(prior['verification'], name),
                topic=opportunities[0]['hypothesis'], opportunity_reference=f'run{run}:opportunity:1',
                corrections=['This is an unreviewed hypothesis, not an established problem. Ask whether existing tools already address this workflow; do not propose implementation before discovery.'],
                contact_readiness='pending_explicit_human_approval'))
    return value
