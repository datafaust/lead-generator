"""Independent V3.3 execution on canonical prospects, storage and spending controls."""
import copy
import fcntl
import json
import os
import re
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from . import hybrid_evidence as h, preparation, research, verification as v
from .config import hybrid_batch_budget
from .hybrid_exa import ExaClient
from .research_schema import DOSSIER_SCHEMA, DossierValidationError, SECTIONS, _shape, validate_dossier
from .research_diagnostics import artifact
from .research_identity import digest
from .storage import connect
from .verification_openrouter import OpenRouterVerifier, CompletionStructureError, content_rejection, ordinary_failure
from .website_check import research_source_restricted

VERSION = 'hybrid-research-3.3'


def normalize_dossier(dossier):
    """Omit only well-formed optional factual findings without evidence."""
    # Check the original shape first so normalization cannot hide malformed data.
    _shape(dossier, DOSSIER_SCHEMA)
    canonical = copy.deepcopy(dossier)
    warnings = []
    for section in SECTIONS:
        canonical[section] = []
        for index, finding in enumerate(dossier[section]):
            if finding['kind'] in ('source_reported', 'observed') and finding['evidence_ids'] == []:
                warnings.append(f'Omitted unsupported factual finding: {section}[{index}]; '
                    'empty evidence_ids (original finding retained in assembly.json)')
            else:
                canonical[section].append(copy.deepcopy(finding))
    return canonical, warnings


def failure_code(exc):
    code = str(exc)
    return code if re.fullmatch(r'[a-z][a-z0-9_]{0,120}', code) else 'hybrid_execution_failed_' + type(exc).__name__


def authorized(db, oid, campaign):
    """Retain membership, exclusions and denials, without preparation eligibility."""
    from .qualification import rank_campaign
    rows, _ = rank_campaign(db, campaign, research.current_config(db, campaign), datetime.now(timezone.utc).date().isoformat())
    row = next((r for r in rows if r['organization_id'] == oid), None)
    if not row or row['source_permission'] == 'denied' or row['eligibility'] in ('excluded', 'on_hold'):
        raise ValueError('hybrid_source_or_operator_hold')
    grant = db.execute('SELECT * FROM research_authorizations WHERE organization_id=? AND campaign_id=? ORDER BY authorization_id DESC LIMIT 1', (oid, campaign)).fetchone()
    if grant and (grant['source_permission'] == 'denied' or not grant['external_authorized']):
        raise ValueError('hybrid_source_or_operator_hold')
    return research.prepare_input(db, oid)


def validate_accounting_run(db, row, directories):
    """Hybrid research is a projection of per-call journals, never a second charge."""
    config = json.loads(row['configuration_json'])
    prep = db.execute('SELECT * FROM preparation_runs WHERE preparation_run_id=?', (config.get('preparation_run_id'),)).fetchone()
    if (not prep or prep['status'] not in ('completed', 'failed') or row['status'] not in ('completed', 'failed')
            or config.get('strategy') != VERSION or digest(config) != row['configuration_fingerprint']
            or config.get('request_budget') != row['reserved_cost'] or not row['completed_at']):
        raise ValueError('hybrid_accounting_hold')
    declaration, summary = json.loads(prep['settings_json']), json.loads(prep['summary_json'])
    if (declaration.get('mode') != VERSION or declaration.get('generator') != preparation.VERSION
            or config.get('billing_directory') != declaration.get('billing_directory')
            or config['billing_directory'] not in [str(p) for p in directories]
            or summary.get('hybrid_run_sha256') != digest(dict(row))):
        raise ValueError('hybrid_accounting_hold')


class Pipeline:
    def __init__(self, llm, exa, save):
        self.llm, self.exa, self.save = llm, exa, save
        self.calls = []
        self.route = None

    def chat(self, stage, prompt, data, schema):
        self.save(stage + '-input', data)
        def validate(text, metrics):
            self.save(stage + '-output', dict(text=text, metrics=metrics))
            try:
                result = json.loads(text)
                if h.validate(result, schema):
                    raise ValueError()
            except (ValueError, TypeError, KeyError):
                raise CompletionStructureError('invalid_hybrid_completion') from None
            return result
        return self.llm._complete(research.encoded(data), prompt, schema, validate)

    def retrieve(self, endpoint, payload):
        body, metrics = self.exa.call(endpoint, payload)
        self.calls.append(metrics)
        return body

    def run(self, organization):
        organization = dict(organization, website=organization.get('website', ''))
        website = organization['website']
        pages = []
        if website:
            response = self.retrieve('contents', dict(urls=[website], text=True, subpages=3,
                subpageTarget=['about', 'services', 'contact', 'quote', 'forms'], livecrawlTimeout=10000))
            seen = set()
            for parent in response['results']:
                for page in [parent] + (parent.get('subpages') or [])[:3]:
                    url, text = page.get('url'), page.get('text')
                    if (h.public_url(url) and h.official(url, h.host(website)) and url not in seen
                            and isinstance(text, str) and text.strip() and len(pages) < 4):
                        pages.append(dict(url=url, title=str(page.get('title') or '')[:500], highlights=[text[:6000]]))
                        seen.add(url)
        retrieval = [dict(search_number=0, results=pages)]
        assessment = dict(status='unavailable', decision='insufficient', gaps=[])
        if pages:
            schema = dict(type='object', properties=dict(
                decision=dict(type='string', enum=['sufficient','insufficient']),
                identity=dict(type='string', enum=['supported','uncertain']),
                reason=dict(type='string', maxLength=1000),
                observations=dict(type='array', maxItems=3, items=dict(type='object', properties={
                    **{k:dict(type='string', maxLength=500 if k != 'url' else 2048) for k in ('url','quote','fact')},
                    'kind':dict(type='string', enum=list(h.WEBSITE_KINDS))},
                    required=['kind','url','quote','fact'], additionalProperties=False)),
                gaps=dict(type='array', maxItems=3, items=dict(type='string', maxLength=300))),
                required=['decision','identity','reason','observations','gaps'], additionalProperties=False)
            try:
                assessment = self.chat('assessment', h.WEBSITE_GATE, dict(organization=organization, pages=pages), schema)
                assessment['model_decision'] = assessment['decision']
                by_url = {p['url']: '\n'.join(p['highlights']) for p in pages}
                observations = [o for o in assessment['observations'] if o['url'] in by_url
                    and 15 <= len(o['quote'].strip()) <= 500 and o['fact'].strip()
                    and h.norm(o['quote'].strip()) in h.norm(by_url[o['url']])]
                assessment['observations'] = observations
                reasons = []
                if not observations:
                    reasons.append('no_valid_observations')
                if assessment['identity'] != 'supported':
                    reasons.append('identity_not_supported')
                if not any(h.meaningful_website_observation(o, organization) for o in observations):
                    reasons.append('no_meaningful_qualifying_observation')
                if assessment['decision'] == 'sufficient' and reasons:
                    assessment['decision'] = 'insufficient'
                    assessment['override_reasons'] = reasons
                else:
                    assessment['override_reasons'] = []
                assessment['status'] = 'assessed'
            except v.SemanticFailure as exc:
                # Only a settled content rejection can fall back. Unknown charges stop.
                if not (content_rejection(exc.diagnostic) or ordinary_failure(exc.diagnostic)):
                    raise
                self.llm.stopped = False
                assessment = dict(status='invalid', decision='insufficient', gaps=[])
        count = 0 if assessment['decision'] == 'sufficient' else 2 if assessment['status'] == 'assessed' else 4
        self.route = 'website_only' if count == 0 else 'website_plus_targeted' if count == 2 else 'full_fallback'
        self.save('assessment', assessment)
        self.save('route', dict(research_route=self.route, external_search_limit=count))
        if count:
            item = dict(type='object', properties={k:dict(type='string', maxLength=500) for k in ('query','objective')},
                required=['query','objective'], additionalProperties=False)
            schema = dict(type='object', properties=dict(queries=dict(type='array', maxItems=count, items=item)),
                required=['queries'], additionalProperties=False)
            plan = self.chat('planner', h.PLANNER, dict(organization=organization, search_count=count, website_assessment=assessment), schema)
            queries = plan['queries']
            if len(queries) != count or len({h.norm(q['query']) for q in queries}) != count or any(not q['query'].strip() for q in queries):
                raise ValueError('invalid_hybrid_search_plan')
            for i, query in enumerate(queries, 1):
                response = self.retrieve('search', dict(query=query['query'], type='auto', numResults=10,
                    contents=dict(highlights=dict(maxCharacters=2000))))
                results = []
                for r in response['results'][:10]:
                    if h.public_url(r.get('url')):
                        results.append(dict(url=r['url'], title=str(r.get('title') or '')[:500],
                            highlights=[x[:2000] for x in (r.get('highlights') or [])[:5] if isinstance(x, str)]))
                retrieval.append(dict(search_number=i, results=results))
                self.save('retrieval-' + str(i), retrieval[-1])
        self.save('retrieval', retrieval)
        sources = h.normalize(retrieval)
        eligible, scope = h.relevance_scope(sources, organization)
        candidates = h.extract(eligible, h.host(website), organization)
        filtered = h.filter_sources(eligible, 40000, h.host(website))
        if not filtered:
            raise ValueError('no_relevant_hybrid_evidence')
        passages, scale, unresolved = h.build_passages(filtered, candidates, sources)
        self.save('evidence', dict(sources=sources, scope=scope, candidates=candidates,
            filtered=filtered, passages=passages))
        as_of = datetime.now(timezone.utc).date().isoformat()
        data = dict(organization=organization, trusted_as_of=as_of, passages=list(passages.values()),
            deterministic_leadership=candidates['leadership'], deterministic_published_contacts=candidates['professional_contacts'],
            unresolved_same_domain_emails=unresolved, scale_candidates=scale,
            source_catalog=[{k:s[k] for k in ('source_id','url','title','provider_date')} for s in sources
                if s['source_id'] in {p['source_id'] for p in passages.values()}])
        if len(research.encoded(data).encode()) > 160000:
            raise ValueError('hybrid_analysis_input_too_large')
        schema = h.partial_schema(DOSSIER_SCHEMA, bool(unresolved))
        analysis = self.chat('analysis', h.ANALYST, data, schema)
        dossier, validation, associations = h.assemble(DOSSIER_SCHEMA, organization, sources, filtered, candidates, analysis, passages, as_of)
        self.save('assembly', dict(dossier=dossier, validation=validation, claim_passages=associations))
        if validation['schema_errors']:
            raise ValueError('invalid_hybrid_dossier')
        citations = [dict(url=s['url']) for s in sources]
        try:
            dossier, normalization_warnings = normalize_dossier(dossier)
            # Original claim/passages remain tied to the original assembly. The
            # canonical dossier retains evidence_ids on every surviving finding.
            self.save('normalized-assembly', dict(dossier=dossier, warnings=normalization_warnings))
            dossier, evidence, warnings = validate_dossier(dossier, citations, research.now())
        except DossierValidationError as exc:
            diagnostic = artifact(research.encoded(dossier), candidate=dossier,
                citations=citations, text_origin='hybrid_assembly')
            # Validator errors contain fixed messages and schema paths, never
            # provider payloads, offending values or arbitrary exception text.
            diagnostic.update(stage='dossier_validation', errors=exc.errors)
            self.save('validation-diagnostic', diagnostic)
            raise
        if any(research_source_restricted(e['url']) for e in evidence):
            raise ValueError('restricted_hybrid_evidence')
        return dossier, evidence, citations, warnings + validation['warnings'] + normalization_warnings


def execute(database, oid, campaign, *, expected_run=0, completion_transport=None, exa_transport=None):
    budget = hybrid_batch_budget()
    database = Path(database).resolve()
    directory = Path(str(database) + '.preparation')
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(directory / 'lock', 'a', opener=lambda p, f: os.open(p, f, 0o600)) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with closing(connect(database)) as db:
            org = authorized(db, oid, campaign)
            latest = db.execute('SELECT max(run_id) FROM research_runs WHERE organization_id=? AND prompt_version=?', (oid, VERSION)).fetchone()[0] or 0
            if latest != expected_run:
                raise ValueError('hybrid_changed_reload_before_rerun')
            if any(r['status'] in ('running', 'interrupted') for r in preparation.records(db)):
                raise ValueError('unresolved_preparation_requires_recovery')
            for key in ('OPENROUTER_API_KEY', 'EXA_API_KEY'):
                if not re.fullmatch(r'[A-Za-z0-9_.-]{12,512}', os.environ.get(key, '')):
                    raise ValueError('missing_or_invalid_' + key.lower())
            before = preparation.reconcile(db)
            if before + .25 > budget + 1e-9:
                raise ValueError('hybrid_budget_stopped')
            version = db.execute('SELECT profile_version FROM campaign_memberships WHERE organization_id=? AND campaign_id=?', (oid,campaign)).fetchone()[0]
            started = time.monotonic()
            with db:
                pid = db.execute("INSERT INTO preparation_runs(campaign_id,campaign_version,started_at,status) VALUES(?,?,?,'running')", (campaign,version,v.now())).lastrowid
                root = directory / str(pid)
                client = OpenRouterVerifier(root, .25, completion_transport)
                client.isolate_content_failures = True
                v.write_json(client.directory / 'allowance.json', dict(budget=.25, model=client.settings.model, started_at=v.now()))
                declaration = dict(generator=preparation.VERSION, mode=VERSION, billing_directory=str(client.directory), spent_before=before, budget=budget)
                db.execute('UPDATE preparation_runs SET settings_json=? WHERE preparation_run_id=?', (research.encoded(declaration),pid))
                config = dict(strategy=VERSION, preparation_run_id=pid, billing_directory=str(client.directory), request_budget=.25, retries=0)
                run_id = db.execute('''INSERT INTO research_runs(organization_id,campaign_id,backend,model,prompt_version,schema_version,
                    configuration_json,configuration_fingerprint,input_fingerprint,started_at,status,reserved_cost)
                    VALUES(?,?,'openrouter',?,?,1,?,?,?,?,'running',.25)''', (oid,campaign,client.settings.model,VERSION,
                    research.encoded(config),digest(config),research.input_fingerprint(db,oid),v.now())).lastrowid
            artifacts = {}
            diagnostics = dict(strategy=VERSION, artifacts=artifacts)
            def save(name, value):
                path = root / (name + '.json')
                v.write_json(path, value)
                artifacts[str(path)] = digest(value)
                if name == 'validation-diagnostic':
                    diagnostics['validation'] = value
                with db:
                    db.execute('UPDATE research_runs SET diagnostics_json=? WHERE run_id=?', (research.encoded(diagnostics),run_id))
                preparation.checkpoint(db,pid)
            def before_dispatch(reservation):
                authorized(db,oid,campaign)
                preparation.checkpoint(db,pid)
                from .research_continuation import semantic_spend
                charged = semantic_spend(client.directory, set(), [])
                if before + charged + reservation > budget + 1e-9:
                    raise client.failure('hybrid_cumulative_budget_stopped')
            completion_count = 0
            def retain_completion(body):
                nonlocal completion_count
                completion_count += 1
                save('completion-' + str(completion_count), body)
            client.retain_completion = retain_completion
            acquisition_count = 0
            def retain_acquisition(body):
                nonlocal acquisition_count
                acquisition_count += 1
                save('acquisition-' + str(acquisition_count), body)
            client.retain_acquisition = retain_acquisition
            client.before_dispatch = before_dispatch
            pipeline = Pipeline(client, ExaClient(client, exa_transport), save)
            dossier, evidence, citations, warnings = None, [], [], []
            error = None
            status = 'failed'
            try:
                save('organization', org)
                dossier, evidence, citations, warnings = pipeline.run(org)
                status = 'completed'
            except (Exception, KeyboardInterrupt) as exc:
                # Never expose request payloads, credentials or raw exception messages.
                error = failure_code(exc)
            finally:
                calls = [v.load_json(p)['metrics'] for p in client.directory.glob('*-settled.json')]
                costs = [m.get('actual_cost') for m in calls]
                from .research_continuation import known_cost
                metrics = dict(research_route=pipeline.route, calls=calls,
                    actual_cost=sum(costs) if all(known_cost(c) for c in costs) else None,
                    input_tokens=sum(m.get('input_tokens') or 0 for m in calls),
                    output_tokens=sum(m.get('output_tokens') or 0 for m in calls),
                    search_calls=sum(m.get('search_calls') or 0 for m in calls),
                    wall_seconds=time.monotonic()-started)
                with db:
                    db.execute('''UPDATE research_runs SET status=?,completed_at=?,dossier_json=?,evidence_json=?,citations_json=?,
                        warnings_json=?,metrics_json=?,error_code=?,duration_seconds=? WHERE run_id=?''',
                        (status,v.now(),research.encoded(dossier) if dossier else None,research.encoded(evidence),research.encoded(citations),
                         research.encoded(warnings),research.encoded(metrics),error,time.monotonic()-started,run_id))
                    row = dict(db.execute('SELECT * FROM research_runs WHERE run_id=?',(run_id,)).fetchone())
                    summary = json.loads(db.execute('SELECT summary_json FROM preparation_runs WHERE preparation_run_id=?',(pid,)).fetchone()[0])
                    summary.update(hybrid_run_id=run_id,hybrid_run_sha256=digest(row))
                    db.execute('UPDATE preparation_runs SET status=?,completed_at=?,summary_json=? WHERE preparation_run_id=?',
                        (status,v.now(),research.encoded(summary),pid))
                preparation.checkpoint(db,pid)
            return run_id
