"""Command line entry point."""
import argparse
import csv
import json
import sqlite3
import zipfile
import requests
from datetime import datetime, timezone
from pathlib import Path

from .qualification import CONFIG_PATH, OUTCOMES, PRIORITIES, load_config, rank_campaign, select_batch, set_override, summarize, suppress
from .campaigns import enroll, load_profiles
from .importers import import_yelp, import_tracker
from .migrations import version, read_only, backup_database, MIGRATIONS
import logging
import re

from .config import load_project_env
from .export import export_csv
from .ingest import ingest_all
from .storage import connect, stats
from .website_check import run_all, run_batch

def main(argv=None):
    parser = argparse.ArgumentParser(prog="nonprofit-leadgen")
    try:
        load_project_env()
    except ValueError as exc:
        parser.error(str(exc))
    parser.add_argument("--db", default="data/nonprofits.db", help=argparse.SUPPRESS)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("ingest")
    sub.add_parser("stats")
    websites = sub.add_parser("validate-websites", help="Manually check a small batch of listed websites")
    scope = websites.add_mutually_exclusive_group()
    scope.add_argument("--limit", type=int, default=None, help="Number of sites to check (1-25; default: 5)")
    scope.add_argument("--all", action="store_true", help="Check every eligible website once, saving progress after each site")
    history = sub.add_parser("website-checks", help="Inspect recent stored checks by organization ID prefix")
    history.add_argument("--id", required=True, help="Organization ID or its first eight characters")
    exp = sub.add_parser("export")
    exp.add_argument("--borough")
    exp.add_argument("--category", help="Source category label, or __uncategorized__ for missing categories")
    exp.add_argument("--output", required=True)
    migration = sub.add_parser('migrate', help='Explicitly migrate this database, or inspect its version')
    migration.add_argument('--status', action='store_true')
    backup = sub.add_parser('backup', help='Verified local SQLite backup (exclusive, mode 0600)')
    backup.add_argument('--output')
    for command, default in [('import-yelp','data/imports/businesses.db'),('import-tracker','data/imports/outreach_tracker.csv')]:
        imp = sub.add_parser(command)
        imp.add_argument('--source', default=default)
        imp.add_argument('--dry-run',action='store_true')
        if command == 'import-tracker':
            imp.add_argument('--mapping',help='JSON object mapping canonical field names to CSV headers')
    census = sub.add_parser('census', help='Pinned public reference acquisition/import/status; local only')
    census.add_argument('action', choices=('download','import','status'))
    census.add_argument('--release', choices=('acs-2024','zbp-2023','industry-2023'))
    census.add_argument('--directory',default='data/census')
    census.add_argument('--dry-run',action='store_true')
    sub.add_parser('import-results', help='Aggregate import summaries and conflict reasons')
    campaigns = sub.add_parser('campaigns')
    campaigns.add_argument('--load', help='Load immutable versioned JSON profiles')
    enrollment = sub.add_parser('enroll')
    enrollment.add_argument('--id',required=True,help='Full organization UUID')
    enrollment.add_argument('--campaign',required=True)
    for command in ('rank','research-queue'):
        ranking = sub.add_parser(command, help='Local qualification preview; never authorizes research')
        ranking.add_argument('--campaign', required=True)
        ranking.add_argument('--date', required=True, help='Explicit YYYY-MM-DD evaluation date')
        ranking.add_argument('--config', default=str(CONFIG_PATH))
        ranking.add_argument('--economic-mode',choices=('disabled','residential','commercial','industry'),help='Read-only experiment; persistence requires a versioned config')
        ranking.add_argument('--zip-geography',action='store_true',help='Read-only ZIP geography experiment')
        if command == 'rank':
            ranking.add_argument('--persist', action='store_true')
            ranking.add_argument('--adopt-config', action='store_true', help='Explicitly adopt config through a new campaign profile version')
        else:
            ranking.add_argument('--limit',type=int,default=30)
            ranking.add_argument('--category')
            ranking.add_argument('--industry')
            ranking.add_argument('--geography')
            ranking.add_argument('--minimum',choices=PRIORITIES)
            ranking.add_argument('--diversify',action='store_true')
            ranking.add_argument('--allocations',help='JSON object of industry:reserved slots; remaining capacity fills by ranking')
    decision = sub.add_parser('qualify', help='Explicit human membership decision; does not bypass safety gates')
    decision.add_argument('--id', required=True)
    decision.add_argument('--campaign',required=True)
    decision.add_argument('--status',choices=(*OUTCOMES,'clear'))
    decision.add_argument('--reason')
    decision.add_argument('--priority',type=int)
    decision.add_argument('--relationship')
    suppression = sub.add_parser('suppress',help='Global do-not-contact; empty reason clears suppression explicitly')
    suppression.add_argument('--id',required=True)
    suppression.add_argument('--reason',required=True)
    research = sub.add_parser('research', help='Explicit bounded external research; preview makes no API calls')
    research.add_argument('--id')
    research.add_argument('--public-input', help='Independent public fields and source provenance JSON; requires --id')
    research.add_argument('--campaign', default='business_paid')
    research.add_argument('--limit', type=int, default=1)
    research.add_argument('--force', action='store_true')
    research.add_argument('--continue-record-failures', action='store_true', help='Opt in to bounded quarantine; budget becomes cumulative database research spending')
    research.add_argument('--accounting-scope', choices=('research-only', 'shared'), help='Required explicit cumulative scope for continuation; bound to later invocations')
    research.add_argument('--billing-directory', action='append', default=[], help='Declare every applicable semantic billing directory for shared scope; repeat for multiple journals')
    research.add_argument('--preview', '--dry-run', action='store_true')
    research.add_argument('--backend', default='openrouter')
    research.add_argument('--model')
    research.add_argument('--prompt-version', choices=['organization-research-2','organization-research-3','organization-research-4','organization-research-5'], default='organization-research-2')
    research.add_argument('--reasoning-effort', choices=['none','low','medium','high','xhigh'], help='Explicit reasoning selection; omitted preserves provider default')
    research.add_argument('--provider')
    research.add_argument('--search-engine')
    research.add_argument('--fetch-engine')
    for option in ('max-searches','max-fetches','max-results','max-tool-calls','max-output-tokens','max-input-bytes','max-response-bytes','timeout','retries'):
        research.add_argument('--'+option, type=int)
    research.add_argument('--budget', type=float, help='Explicit USD batch reservation limit required for live calls')
    research.add_argument('--request-budget', type=float, help='Explicit USD per-request reservation required for live calls')
    authorization = sub.add_parser('research-authorize', help='Legacy audit decisions/revocations; routine standing-policy research needs no grant')
    authorization.add_argument('--id', required=True)
    authorization.add_argument('--campaign', default='business_paid')
    authorization.add_argument('--source-permission', choices=('approved','unresolved','denied'), required=True)
    authorization.add_argument('--external-approved', action='store_true', help='Legacy audit decision; omission records an explicit hold. Routine research needs no grant; destinations stay restricted.')
    authorization.add_argument('--reason', required=True)
    for option in ('backend','provider','search-engine','fetch-engine'):
        authorization.add_argument('--'+option)
    status = sub.add_parser('research-status')
    status.add_argument('--recover-run', type=int, help='Mark an abandoned running request interrupted; billing remains unknown')
    rh = sub.add_parser('research-history')
    rh.add_argument('--id', required=True)
    for command in ('research-prefer','research-accept-contacts','research-diagnostics','research-revalidate'):
        rp = sub.add_parser(command)
        rp.add_argument('--run', required=True, type=int)
        if command == 'research-revalidate':
            rp.add_argument('--adjudication', help='Explicit local human identity-name adjudication JSON')
            rp.add_argument('--sources', help='Acquired local source document inventory JSON')
    for command in ('research-verify', 'research-verification-history'):
        vp = sub.add_parser(command, help='Explicit verification receipts; no database writes')
        vp.add_argument('--run', type=int, required=True)
        vp.add_argument('--directory', default='data/verification')
        if command == 'research-verify':
            vp.add_argument('--adjudication', help='Explicit local human name-only decision; verify a derived input without promoting research')
            vp.add_argument('--sources', help='Retained source document JSON; no review labels')
            vp.add_argument('--approved-urls', help='Optional narrowing URL list; [] disables acquisition')
            vp.add_argument('--restricted-urls', help='JSON list of prohibited source URLs, including retained sources')
            vp.add_argument('--semantic', action='store_true', help='Enable semantic verification')
            vp.add_argument('--semantic-backend', choices=('openrouter','ollama'), default='openrouter')
            vp.add_argument('--semantic-budget', type=float, help='Cumulative USD ceiling for this receipt directory (maximum 0.25)')
            vp.add_argument('--local-semantic', action='store_true', help='Use installed local Ollama model; no hosted fallback')
    pipeline = sub.add_parser('prepare-prospects', help='Isolated M8 pipeline; prepare, preview or execute explicitly')
    pipeline.add_argument('action', choices=('prepare', 'preview', 'run', 'status'))
    pipeline.add_argument('--directory', required=True)
    pipeline.add_argument('--campaign', default='business_paid')
    pipeline.add_argument('--settings', help='Local JSON ResearchSettings; explicit model and cumulative budget')
    pipeline.add_argument('--id', action='append', dest='organization_ids')
    pipeline.add_argument('--limit', type=int, default=10)
    pipeline.add_argument('--completion-budget', type=float, default=.25)
    pipeline.add_argument('--max-failures', type=int, default=3)
    pipeline.add_argument('--batch-size', type=int, help='Process at most this many members of the declared cohort')
    synthetic = sub.add_parser('prepare-synthetic-reviews', help='Offline schema-7 fixtures for five existing businesses; preview by default')
    synthetic.add_argument('--id', action='append', required=True, dest='organization_ids')
    synthetic.add_argument('--apply', action='store_true', help='Append synthetic records to the explicitly selected database')
    quality = sub.add_parser('research-export', help='Read-only unverified dossier export or offline benchmark')
    quality.add_argument('--run', type=int, required=True)
    quality.add_argument('--format', choices=('json', 'txt', 'benchmark'), default='json')
    quality.add_argument('--assessment', help='Completed local benchmark JSON; emits comparison without model calls')
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    if args.command == 'research-export':
        from .research_quality import export_run, text_export, benchmark_template, benchmark
        from .research_history import local_json
        try:
            with read_only(args.db) as db:
                artifact = export_run(db, args.run)
            if args.assessment:
                value, _ = local_json(args.assessment, 100000)
                print(json.dumps(benchmark(artifact, value), indent=2))
            elif args.format == 'txt':
                print(text_export(artifact), end='')
            else:
                print(json.dumps(benchmark_template(artifact) if args.format == 'benchmark' else artifact, indent=2))
            return 0
        except (ValueError, OSError, KeyError, TypeError, sqlite3.Error):
            parser.error('Research export/benchmark unavailable; inspect run or assessment structure and artifact binding.')
    if args.command == 'prepare-synthetic-reviews':
        from .synthetic_reviews import prepare
        try:
            report = prepare(args.db, args.organization_ids, apply=args.apply)
            print(json.dumps(report, indent=2))
            return 0
        except (ValueError, OSError, sqlite3.Error) as exc:
            parser.error(f'Synthetic preparation stopped: {exc}')
    if args.command == 'prepare-prospects':
        from . import pipeline as preparation
        from .research_types import ResearchSettings
        from .verification import load_json
        try:
            directory = Path(args.directory).resolve()
            if args.action == 'prepare':
                report = preparation.prepare(args.db, directory)
            elif args.action == 'status':
                with read_only(directory / 'review.db') as db:
                    report = [dict(r) for r in db.execute('SELECT organization_id,stage,status,updated_at FROM pipeline_stages ORDER BY organization_id,rowid')]
            else:
                if not args.settings:
                    raise ValueError('--settings required for preview/run')
                settings = ResearchSettings(**load_json(args.settings))
                settings.validate()
                if args.action == 'preview':
                    with read_only(directory / 'review.db') as db:
                        report = dict(organization_ids=preparation.selection(db, args.campaign, settings,
                            args.limit, args.organization_ids), settings=settings.configuration(), paid_calls=0)
                else:
                    report = preparation.execute(directory, args.campaign, settings, limit=args.limit,
                        organization_ids=args.organization_ids, completion_budget=args.completion_budget, max_failures=args.max_failures, batch_size=args.batch_size)
            print(json.dumps(report, indent=2))
            return 0
        except (ValueError, TypeError, KeyError, OSError, sqlite3.Error):
            parser.error('Pipeline stopped; inspect stage statuses and existing financial journals. No automatic retry.')
    if args.command in ('research-verify', 'research-verification-history'):
        from .verification import verify_research_run, verification_history, load_json
        try:
            with read_only(args.db) as db:
                if args.command == 'research-verify':
                    urls = load_json(args.approved_urls) if args.approved_urls else None
                    if urls is not None and (not isinstance(urls, list) or len(urls) > 25 or any(not isinstance(u,str) for u in urls)):
                        raise ValueError('approved URLs must be a list of at most 25 exact source URLs')
                    report = verify_research_run(db, args.run, directory=args.directory,
                        documents=load_json(args.sources) if args.sources else [], approved_urls=urls,
                        semantic=args.semantic or args.local_semantic,
                        semantic_backend='ollama' if args.local_semantic else args.semantic_backend,
                        semantic_budget=args.semantic_budget, adjudication=load_json(args.adjudication,32000) if args.adjudication else None, restricted_urls=load_json(args.restricted_urls) if args.restricted_urls else ())
                    print(json.dumps({k:report[k] for k in ('verification_id','research_run_id','status','receipt_path','metrics')}))
                    return 1 if report['status']=='failed' else 0
                report = verification_history(db,args.run,args.directory)
                print(json.dumps(report,ensure_ascii=True))
                return 0
        except (ValueError, OSError, KeyError):
            parser.error('Verification input or receipt store unavailable; inspect local files.')
    if args.command in ('research','research-authorize','research-status','research-history','research-prefer','research-accept-contacts','research-diagnostics','research-revalidate'):
        import os
        from .research import ResearchSettings, authorize, run_batch, history, recover, select_preferred, accept_contacts
        try:
            writing = args.command not in ('research-history','research-status','research-diagnostics','research-revalidate') or bool(getattr(args,'recover_run',None))
            if args.command == 'research' and args.preview:
                writing = False
            opener = connect if writing else read_only
            with opener(args.db) as db:
                if args.command == 'research':
                    if not args.preview and (args.budget is None or args.request_budget is None):
                        raise ValueError('live research requires --budget and --request-budget in USD')
                    values = {'model':args.model or os.environ.get('OPENROUTER_MODEL',''), 'backend':args.backend, 'prompt_version':args.prompt_version}
                    if args.reasoning_effort is not None:
                        values['reasoning_effort'] = args.reasoning_effort
                    for field in ('provider','search_engine','fetch_engine'):
                        value = getattr(args,field) or os.environ.get('OPENROUTER_'+field.upper())
                        if value:
                            values[field] = value
                    for field in ('max_searches','max_fetches','max_results','max_tool_calls','max_output_tokens','max_input_bytes','max_response_bytes','timeout','retries','request_budget'):
                        value = getattr(args,field)
                        if value is not None:
                            values[field] = value
                    if args.budget is not None:
                        values['batch_budget'] = args.budget
                    from .verification import load_json
                    report = run_batch(db,args.campaign,ResearchSettings(**values),organization_id=args.id,limit=args.limit,force=args.force,preview=args.preview,continue_record_failures=args.continue_record_failures,accounting_mode=args.accounting_scope,billing_directories=args.billing_directory,public_input=load_json(args.public_input,12000) if args.public_input else None)
                elif args.command == 'research-authorize':
                    targets = {field:getattr(args,field) or os.environ.get('OPENROUTER_'+field.upper()) or getattr(ResearchSettings(),field) for field in ('backend','provider','search_engine','fetch_engine')}
                    report = {'authorization_id':authorize(db,args.id,args.campaign,args.source_permission,args.external_approved,args.reason,settings=ResearchSettings(**targets))}
                elif args.command in ('research-diagnostics','research-revalidate'):
                    from .research_diagnostics import inspection, revalidate
                    if args.command == 'research-diagnostics':
                        report = inspection(db, args.run)
                    else:
                        from .verification import load_json
                        if bool(args.adjudication) != bool(args.sources):
                            raise ValueError('adjudication and acquired sources must be supplied together')
                        report = revalidate(db, args.run,
                            adjudication=load_json(args.adjudication, 32000) if args.adjudication else None,
                            sources=load_json(args.sources) if args.sources else ())
                elif args.command == 'research-accept-contacts':
                    report = {'new_contacts':accept_contacts(db,args.run), 'verification_status':'unverified'}
                elif args.command == 'research-prefer':
                    row = db.execute('SELECT organization_id FROM research_runs WHERE run_id=?',(args.run,)).fetchone()
                    if not row:
                        raise ValueError('unknown run')
                    select_preferred(db,row[0],args.run)
                    report = {'preferred_run':args.run}
                elif args.command == 'research-history':
                    report = [{k:v for k,v in r.items() if k not in ('dossier_json','evidence_json','citations_json','configuration_json','diagnostics_json')} for r in history(db,args.id)]
                else:
                    if args.recover_run:
                        recover(db,args.recover_run)
                    report = dict(db.execute('SELECT status,count(*) FROM research_runs GROUP BY status'))
                print(json.dumps(report,sort_keys=True))
                if args.command == 'research' and not args.preview and (not report or any(r.get('status') not in ('completed','skipped') for r in report)):
                    return 1
        except ValueError as exc:
            # Only local curated errors are exposed, never upstream bodies/credentials.
            parser.error(str(exc))
        except (TypeError,KeyError,OSError,sqlite3.Error):
            parser.error('research failed; check schema, configuration and local permissions')
        return 0
    if args.command == 'census':
        from .economics import RELEASES, download, import_release, load_reference, context
        try:
            if args.action=='download':
                if not args.release:
                    raise ValueError('release required')
                print(json.dumps([download(k,args.directory) for k in RELEASES[args.release][1]]))
            elif args.action=='import':
                with connect(args.db) as db:
                    print(json.dumps(import_release(db,args.release,args.directory,args.dry_run)))
            else:
                with read_only(args.db) as db:
                    refs=load_reference(db)
                    from collections import Counter
                    coverage=Counter()
                    for row in db.execute('SELECT zip_code FROM organizations'):
                        c=context(dict(row),refs)
                        for k in ('acs_match','zbp_match'):
                            coverage[k]+=int(c[k])
                        coverage['usable_income']+=int(c['income_status']=='published')
                    releases=[dict(r) for r in db.execute('SELECT * FROM geo_data_releases')] if version(db)>=4 else []
                    print(json.dumps({'releases':releases,'coverage':dict(coverage),'thresholds':refs['thresholds']}))
        except (ValueError,OSError,sqlite3.Error,csv.Error,UnicodeError,zipfile.BadZipFile,requests.RequestException):
            parser.error('Census operation failed; check pinned release/files/schema; import rolled back')
        return 0
    if args.command == 'migrate':
        if args.status:
            with read_only(args.db) as db:
                print(f'Schema version: {version(db)}; available: {len(MIGRATIONS)}')
        else:
            with connect(args.db, migrate_existing=True) as db:
                print(f'Schema version: {version(db)}')
        return 0
    if args.command == 'backup':
        output=args.output or f"data/backups/nonprofits-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')}.db"
        print(f'Verified backup: {backup_database(args.db,output)}')
        return 0
    if args.command in ('rank','research-queue','qualify','suppress'):
        writing = args.command in ('qualify','suppress') or getattr(args,'persist',False)
        opener = connect if writing else read_only
        try:
            with opener(args.db) as db:
                if args.command == 'qualify':
                    old=db.execute('SELECT * FROM campaign_memberships WHERE organization_id=? AND campaign_id=?',(args.id,args.campaign)).fetchone()
                    if old is None:
                        raise ValueError('unknown membership')
                    status=old['manual_status'] if args.status is None else (None if args.status=='clear' else args.status)
                    set_override(db,args.id,args.campaign,status=status,
                        reason=old['manual_reason'] if args.reason is None else args.reason,
                        priority=old['manual_priority'] if args.priority is None else args.priority,
                        relationship=old['relationship_context'] if args.relationship is None else args.relationship)
                    print('Manual decision saved; rerank to refresh stored results')
                elif args.command == 'suppress':
                    suppress(db,args.id,args.reason)
                    print('Global suppression updated; rerank to refresh stored results')
                else:
                    config=load_config(args.config)
                    if args.economic_mode is not None or args.zip_geography:
                        if writing:
                            raise ValueError('persist experiments through a versioned configuration')
                        config=dict(config,economics={**config.get('economics',{}),'geography':args.zip_geography or config.get('economics',{}).get('geography',False),'mode':args.economic_mode or 'disabled'})
                    results,changed=rank_campaign(db,args.campaign,config,args.date,persist=getattr(args,'persist',False),adopt=getattr(args,'adopt_config',False))
                    if args.command == 'research-queue':
                        allocations=json.loads(args.allocations) if args.allocations else None
                        results=select_batch(results,limit=args.limit,category=args.category,industry=args.industry,geography=args.geography,minimum=args.minimum,diversify=args.diversify,allocations=allocations)
                    report=summarize(results)
                    report.update(changed=changed,preview=not writing,research_authorized=False,config_version=config['version'])
                    if args.command=='research-queue':
                        # IDs enable local selection without exposing lead names or contact details.
                        report['candidates']=[{k:r[k] for k in ('organization_id','rank','priority','industry','geography','source_permission')} for r in results]
                    print(json.dumps(report,sort_keys=True))
        except (ValueError,TypeError,KeyError,UnicodeError,OSError,sqlite3.Error) as exc:
            parser.error(f'qualification failed ({type(exc).__name__}); check configuration, schema and explicit adoption')
        return 0
    with connect(args.db) as db:
        if args.command in ('import-yelp','import-tracker'):
            if Path(args.source).resolve() == Path(args.db).resolve():
                parser.error('source and destination must differ')
            try:
                if args.command == 'import-yelp':
                    report=import_yelp(db,args.source,args.dry_run)
                else:
                    mapping=json.loads(Path(args.mapping).read_text()) if args.mapping else None
                    report=import_tracker(db,args.source,args.dry_run,mapping)
            except (ValueError, UnicodeError, sqlite3.Error, csv.Error, OSError) as exc:
                # Avoid leaking source data through parser exceptions.
                parser.error(f'import failed ({type(exc).__name__}); transaction rolled back')
            print(json.dumps(dict(dry_run=args.dry_run,**report),sort_keys=True))
            return 0
        if args.command == 'import-results':
            for row in db.execute('SELECT run_id,source,imported_at,summary_json FROM import_runs ORDER BY run_id DESC LIMIT 20'):
                print(json.dumps(dict(row)))
            print('Review issues: '+json.dumps(dict(db.execute('SELECT reason,COUNT(*) FROM import_issues GROUP BY reason'))))
            return 0
        if args.command == 'campaigns':
            with db:
                if args.load:
                    load_profiles(db,args.load)
            for row in db.execute('SELECT campaign_id,version FROM campaigns ORDER BY campaign_id,version'):
                print(f'{row[0]} v{row[1]}')
            return 0
        if args.command == 'enroll':
            try:
                with db:
                    count=enroll(db,args.id,args.campaign)
            except (ValueError,sqlite3.IntegrityError):
                parser.error('unknown organization or campaign')
            print(f'Created {count} membership(s); qualification remains unreviewed')
            return 0
        if args.command == "ingest":
            results = ingest_all(db)
            for source, count, skipped, error in results:
                print(f"{source}: {count} source records imported, {skipped} skipped" + (f", error: {error}" if error else ""))
            return 1 if any(error for _, _, _, error in results) else 0
        if args.command == "stats":
            report = stats(db)
            print(f"Organizations: {report['organizations']}")
            print("Sources: " + ", ".join(f"{k}={n}" for k, n in report["sources"]))
            print("Boroughs: " + ", ".join(f"{k}={n}" for k, n in report["boroughs"]))
            print(f"Contact completeness: websites={report['websites']}, emails={report['emails']}, phones={report['phones']}")
            return 0
        if args.command == "validate-websites":
            if args.all:
                def progress(done, total, org_id, result):
                    detail = f"HTTP {result.http_status}" if result.http_status else result.error_type
                    print(f"{done}/{total} {org_id[:8]}: {result.status}" + (f" ({detail})" if detail else ""), flush=True)
                try:
                    done, total, summary = run_all(db, on_progress=progress)
                except KeyboardInterrupt:
                    print("Interrupted. Completed checks were saved; rerun --all to resume.")
                    return 130
                print(f"Checked {done}/{total} eligible websites. " +
                      (", ".join(f"{key}={value}" for key, value in sorted(summary.items())) if summary else "No sites pending."))
                return 0
            try:
                results = run_batch(db, limit=args.limit if args.limit is not None else 5)
            except ValueError as exc:
                parser.error(str(exc))
            if not results:
                print("No unchecked websites in this batch window.")
            for org_id, result in results:
                detail = f"HTTP {result.http_status}" if result.http_status else result.error_type
                print(f"{org_id[:8]}: {result.status}" + (f" ({detail})" if detail else ""))
            print(f"Checked {len(results)} websites; results describe reachability, not organization identity.")
            return 0
        if args.command == "website-checks":
            if not re.fullmatch(r"[0-9a-f-]{8,36}", args.id):
                parser.error("id must be an organization ID or an eight-character hex prefix")
            rows = db.execute("""SELECT substr(organization_id, 1, 8), checked_at, status, http_status, error_type
                                 FROM website_checks WHERE organization_id LIKE ?
                                 ORDER BY check_id DESC LIMIT 10""", (args.id + "%",)).fetchall()
            if not rows:
                print("No stored website checks match that ID.")
            for row in rows:
                detail = f"HTTP {row['http_status']}" if row["http_status"] else row["error_type"]
                print(f"{row[0]} {row['checked_at'][:19]}: {row['status']}" + (f" ({detail})" if detail else ""))
            return 0
        try:
            count = export_csv(db, args.output, args.borough, args.category)
        except ValueError as exc:
            parser.error(str(exc))
        print(f"Exported {count} organizations to {args.output}")
        return 0

if __name__ == "__main__":
    raise SystemExit(main())
