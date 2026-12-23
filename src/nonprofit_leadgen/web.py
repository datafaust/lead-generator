"""Local-only lead browser and human-reviewed outreach drafts."""
import hmac
import json
import os
from importlib.metadata import version as package_version
import secrets
import sqlite3
from datetime import date, datetime
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

from flask import Flask, abort, current_app, g, redirect, render_template, request, url_for

from .research import history as research_history
from .research_schema import SECTIONS as RESEARCH_SECTIONS, safe_url as safe_research_url
from .config import load_project_env, allowed_hosts, ollama_enabled
from .maintenance import active as maintenance_active
from .economics import context, load_reference
from .qualification import enriched_geography, OUTCOMES, PRIORITIES, load_config, rank_campaign, select_batch, set_override, suppress, validate_config
from .campaigns import enroll
from .categories import UNCATEGORIZED, category_counts_by_type, category_filter, normalize_category
from .migrations import read_only as _connect_read_only, version, MIGRATIONS
from .normalize import BOROUGHS
from .outreach import DraftError, LENGTHS, OBJECTIVES, TONES, generate_draft, list_installed_models, preferred_model
from .storage import connect, edit_outreach_draft, record_email_contact, save_outreach_draft
from .persistent_reviews import synthetic_draft, draft_review_id

PAGE_SIZE = 50
MAX_QUERY_LENGTH = 100
WEBSITE_EMAIL_EXISTS = """EXISTS (SELECT 1 FROM website_emails e
    WHERE e.organization_id=o.organization_id AND e.claimed_url=o.website)"""


def _like_pattern(value: str) -> str:
    return "%" + value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _website_href(value):
    """Validate stored, untrusted URLs for browser navigation; never fetch them."""
    if not isinstance(value, str) or not value or len(value) > 2000:
        return None
    if any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in value) or "\\" in value:
        return None
    try:
        parts = urlsplit(value)
        if parts.scheme.lower() not in ("http", "https") or not parts.hostname or parts.username is not None or parts.password is not None:
            return None
        parts.port  # Reject malformed ports too.
    except ValueError:
        return None
    return value


def _list_state():
    """Allowlisted local list navigation state from untrusted query parameters."""
    if 'lead_list_state' in g:
        return g.lead_list_state
    query = request.args.get("q", "", type=str).strip()
    if len(query) > MAX_QUERY_LENGTH:
        abort(400)
    borough = request.args.get("borough", "", type=str).strip()
    if borough and borough.casefold() not in BOROUGHS:
        abort(400)
    borough = BOROUGHS.get(borough.casefold(), "")
    website_status = request.args.get("website_status", "", type=str).strip()
    if website_status not in ("", "reachable"):
        abort(400)
    email_status = request.args.get("email_status", "", type=str).strip()
    if email_status not in ("", "with_email", "without_email"):
        abort(400)
    page = request.args.get("page", 1, type=int)
    if page < 1 or page > 100_000:
        abort(400)
    extra = {key: request.args.get(key,'').strip() for key in ('organization_type','source','campaign','contacted')}
    if extra['organization_type'] not in ('','unknown','nonprofit','private_business') or extra['contacted'] not in ('','yes','no'):
        abort(400)
    if any(len(extra[key])>64 or any(not (ch.isascii() and (ch.isalnum() or ch=='_')) for ch in extra[key]) for key in ('source','campaign')):
        abort(400)
    # One discovery query per request, reused by validation, rendering and navigation.
    with closing(_connect_read_only(current_app.config['LEAD_DB_PATH'])) as db:
        g.category_counts = category_counts_by_type(db)
    try:
        category = normalize_category(request.args.get('category', ''), g.category_counts[''])
    except ValueError:
        abort(400)
    g.lead_list_state = dict(**extra, q=query, borough=borough, category=category, website_status=website_status, email_status=email_status, page=page)
    return g.lead_list_state


def create_app(db_path="data/nonprofits.db", *, review_directory=None):
    load_project_env()
    path = Path(db_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Database not found: {path}. Run 'uv run nonprofit-leadgen ingest' first.")
    # Existing databases require explicit migration before viewer startup.
    connect(path).close()
    app = Flask(__name__)
    app.config["LEAD_DB_PATH"] = path
    app.config["RELEASE_REVISION"] = os.environ.get('LEAD_GENERATOR_REVISION', '').strip() or 'unknown'
    app.jinja_env.filters["website_href"] = _website_href
    app.config["TRUSTED_HOSTS"] = allowed_hosts()
    app.config["OLLAMA_ENABLED"] = ollama_enabled()
    app.config["MAX_CONTENT_LENGTH"] = 12_000
    app.config["DRAFT_CSRF_TOKEN"] = secrets.token_urlsafe(32)

    @app.get('/healthz')
    def health():
        return dict(status='ok', version=package_version('nonprofit-ai-leadgen'),
                    revision=app.config["RELEASE_REVISION"])

    @app.get('/readyz')
    def readiness():
        try:
            with closing(_connect_read_only(path)) as db:
                if version(db) != len(MIGRATIONS):
                    raise ValueError('incompatible_schema')
                db.execute('SELECT organization_id FROM organizations LIMIT 1').fetchone()
                db.execute('SELECT run_id, diagnostics_json FROM research_runs LIMIT 1').fetchone()
            return dict(status='ready', schema=len(MIGRATIONS))
        except (OSError, sqlite3.Error, ValueError):
            return dict(status='unavailable'), 503

    @app.before_request
    def validate_origin():
        if request.endpoint is None:
            return
        if request.method not in ('GET', 'HEAD', 'OPTIONS'):
            if maintenance_active():
                abort(503)
            # TLS terminates at Tailscale Serve. Match the complete validated Host,
            # including a nonstandard port; never trust forwarded host headers.
            origins = {request.host_url.rstrip('/')}
            if request.scheme == 'http':
                origins.add(f'https://{request.host}')
            origin = request.headers.get('Origin')
            if origin is not None and origin not in origins:
                abort(403)
            token = request.form.get('csrf_token', '')
            if not token.isascii() or not hmac.compare_digest(token, app.config['DRAFT_CSRF_TOKEN']):
                abort(403)

    @app.before_request
    def validate_navigation():
        if request.endpoint in ("index", "detail", "create_draft", "save_draft_edit", "record_contact", "qualification_override"):
            _list_state()

    @app.context_processor
    def navigation_context():
        state = _list_state() if request.endpoint in ("index", "detail", "create_draft", "save_draft_edit", "record_contact", "qualification_override") else {}
        # Do not propagate arbitrary parameters or accept a user-supplied destination.
        state = {key: value for key, value in state.items() if value and not (key == "page" and value == 1)}
        return dict(list_state=state, results_url=url_for("index", **state))

    @app.after_request
    def security_headers(response):
        response.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        # Preserve same-origin form Origin headers behind HTTPS termination.
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get('/research')
    def research():
        # Read-only live preview: reapply current holds even if a stored rank is stale.
        campaign=request.args.get('campaign','business_paid')
        evaluation=request.args.get('date',date.today().isoformat())
        try:
            page=int(request.args.get('page','1'))
            limit=int(request.args.get('limit','30'))
            ready=int(request.args.get('readiness','0'))
            if not 1<=page<=100000 or not 0<=ready<=3:
                raise ValueError()
            with closing(_connect_read_only(path)) as db:
                config=load_config()
                profile=db.execute('SELECT profile_json FROM campaigns WHERE campaign_id=? ORDER BY version DESC LIMIT 1',(campaign,)).fetchone()
                if profile:
                    revision=(json.loads(profile[0])['qualification'] or {}).get('ranking_config_version')
                    if revision:
                        stored=db.execute('SELECT config_json FROM ranking_configurations WHERE version=?',(revision,)).fetchone()
                        if not stored:
                            raise ValueError()
                        config=json.loads(stored[0]); validate_config(config)
                economic_mode=request.args.get('economics','disabled')
                zip_geography=request.args.get('zip_geography','no')
                if economic_mode not in ('disabled','residential','commercial','industry') or zip_geography not in ('yes','no'):
                    raise ValueError()
                # Read-only experiment; no profile adoption or saved configuration mutation.
                config=dict(config,economics={**config.get('economics',{}),'geography':zip_geography=='yes','mode':economic_mode})
                rows,_=rank_campaign(db,campaign,config,evaluation)
                names=dict(db.execute('SELECT organization_id,name FROM organizations'))
                research_states=dict(db.execute('SELECT organization_id,status FROM research_runs WHERE run_id IN (SELECT max(run_id) FROM research_runs GROUP BY organization_id)'))
            research_status=request.args.get('research_status','')
            if research_status not in ('','not_started','running','completed','failed','incomplete','uncertain','interrupted'):
                raise ValueError()
            for row in rows:
                row['research_status']=research_states.get(row['organization_id'],'not_started')
            if research_status:
                rows=[row for row in rows if row['research_status']==research_status]
            eligibility=request.args.get('eligibility','')
            priority=request.args.get('priority','')
            market=request.args.get('geography','')
            category=request.args.get('category','')
            industry=request.args.get('industry','')
            order=request.args.get('sort','rank')
            income_min=float(request.args.get('income_min') or 0)
            income_max=float(request.args.get('income_max') or 1e12)
            income_tier=request.args.get('income_tier','')
            commercial_tier=request.args.get('commercial_tier','')
            if not 0<=income_min<=income_max<=1e12 or income_tier not in ('','1','2','3','4','unknown') or commercial_tier not in ('','1','2','3','4','unknown'):
                raise ValueError()
            def economic_match(r):
                c=r['economic_context']
                income=c['income']
                return ((not request.args.get('income_min') and not request.args.get('income_max')) or (c['income_status']=='published' and income is not None and income_min<=income<=income_max)) and (not income_tier or str(c['income_quartile'] or 'unknown')==income_tier) and (not commercial_tier or str(c['establishments_quartile'] or 'unknown')==commercial_tier)
            rows=[r for r in rows if economic_match(r)]
            if eligibility not in ('',*OUTCOMES) or priority not in ('',*PRIORITIES) or order not in ('rank','category','geography','readiness','income','establishments') or any(len(v)>300 for v in (market,category,industry)):
                raise ValueError()
            markets=sorted({r['geography'] for r in rows})
            industries=sorted({r['industry'] for r in rows})
            categories=sorted({c for r in rows for c in r['categories']})
            if request.args.get('batch')=='yes':
                rows=[r for r in rows if r['research_readiness']>=ready]
                rows=select_batch(rows,limit=limit,category=category or None,industry=industry or None,geography=market or None,minimum=priority or None,diversify=request.args.get('diversify')=='yes')
            else:
                rows=[r for r in rows if (not eligibility or r['eligibility']==eligibility) and (not priority or r['priority']==priority) and (not market or r['geography']==market) and (not category or category in r['categories']) and (not industry or industry==r['industry']) and r['research_readiness']>=ready]
            if order in ('income','establishments'):
                rows.sort(key=lambda r:(r['economic_context'][order] is None,-(r['economic_context'][order] or 0),r['rank']))
            elif order=='geography':
                rows.sort(key=lambda r:(r['geography'],r['rank']))
            elif order=='readiness':
                rows.sort(key=lambda r:(-r['research_readiness'],r['rank']))
            elif order=='category':
                rows.sort(key=lambda r:(PRIORITIES.index(r['priority']),r['rank']))
            total=len(rows); pages=max(1,(total+PAGE_SIZE-1)//PAGE_SIZE)
            if page>pages:
                abort(404)
            state=request.args.to_dict(); state.pop('page',None)
            for r in rows[(page-1)*PAGE_SIZE:page*PAGE_SIZE]:
                r['name']=names[r['organization_id']]
            return render_template('research.html',rows=rows[(page-1)*PAGE_SIZE:page*PAGE_SIZE],total=total,page=page,pages=pages,state=state,campaign=campaign,evaluation=evaluation,priorities=PRIORITIES,outcomes=OUTCOMES,markets=markets,industries=industries,categories=categories,config_version=config['version'])
        except (ValueError,TypeError,KeyError):
            abort(400)

    @app.post('/leads/<lead_id>/qualification')
    def qualification_override(lead_id):
        try:
            with connect(path) as db:
                if request.form.get('action')=='suppression':
                    suppress(db,lead_id,request.form.get('suppression_reason',''))
                else:
                    set_override(db,lead_id,request.form.get('campaign',''),status=request.form.get('status') or None,reason=request.form.get('reason',''),priority=int(request.form.get('priority','0')),relationship=request.form.get('relationship',''))
        except (ValueError,sqlite3.IntegrityError):
            abort(400)
        return redirect(url_for('detail',lead_id=lead_id,**_list_state()),code=303)

    @app.get("/")
    def index():
        state = _list_state()
        query, borough = state["q"], state["borough"]
        website_status, email_status, page = state["website_status"], state["email_status"], state["page"]
        filters, params = [], []
        if query:
            filters.append("(o.name LIKE ? ESCAPE '\\' OR o.description LIKE ? ESCAPE '\\')")
            pattern = _like_pattern(query)
            params.extend((pattern, pattern))
        if borough:
            filters.append("o.borough = ?")
            params.append(borough)
        if state["category"]:
            predicate, values = category_filter(state["category"])
            filters.append(predicate)
            params.extend(values)
        if website_status == "reachable":
            filters.append("""(SELECT w.status FROM website_checks w
                              WHERE w.organization_id=o.organization_id AND w.claimed_url=o.website
                              ORDER BY w.check_id DESC LIMIT 1) = ?""")
            params.append("reachable")
        if email_status == "with_email":
            filters.append(WEBSITE_EMAIL_EXISTS)
        elif email_status == "without_email":
            filters.append("NOT " + WEBSITE_EMAIL_EXISTS)
        if state['organization_type']:
            filters.append('o.organization_type=?')
            params.append(state['organization_type'])
        if state['source']:
            filters.append('EXISTS (SELECT 1 FROM source_records s WHERE s.organization_id=o.organization_id AND s.source=?)')
            params.append(state['source'])
        if state['campaign']:
            filters.append('EXISTS (SELECT 1 FROM campaign_memberships m WHERE m.organization_id=o.organization_id AND m.campaign_id=?)')
            params.append(state['campaign'])
        prior = "(EXISTS (SELECT 1 FROM email_contacts c WHERE c.organization_id=o.organization_id) OR EXISTS (SELECT 1 FROM lead_observations h WHERE h.organization_id=o.organization_id AND h.reported_contacted=1))"
        if state['contacted']:
            filters.append(prior if state['contacted']=='yes' else 'NOT '+prior)
        where = " WHERE " + " AND ".join(filters) if filters else ""
        with closing(_connect_read_only(path)) as db:
            campaign_options=db.execute('SELECT DISTINCT campaign_id FROM campaigns ORDER BY campaign_id').fetchall()
            source_options=db.execute('SELECT DISTINCT source FROM source_records ORDER BY source').fetchall()
            total = db.execute("SELECT COUNT(*) FROM organizations o" + where, params).fetchone()[0]
            pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
            if page > pages:
                abort(404)
            rows = db.execute(
                "SELECT o.organization_type, " + prior + " AS previously_contacted, o.organization_id, o.name, o.borough, o.category, o.website, o.phone, o.contact_verification_status, "
                "(SELECT MAX(c.sent_at) FROM email_contacts c WHERE c.organization_id=o.organization_id) AS last_contacted_at, "
                "(SELECT w.status FROM website_checks w WHERE w.organization_id=o.organization_id AND w.claimed_url=o.website ORDER BY w.check_id DESC LIMIT 1) AS website_status, "
                + WEBSITE_EMAIL_EXISTS + " AS has_website_email "
                "FROM organizations o" + where + " ORDER BY o.name COLLATE NOCASE, o.organization_id LIMIT ? OFFSET ?",
                (*params, PAGE_SIZE, (page - 1) * PAGE_SIZE),
            ).fetchall()
        counts = g.category_counts[state['organization_type']]
        categories = sorted((label for label in counts if label is not None), key=lambda label: (label.casefold(), label))
        return render_template("leads.html", category_counts=counts, uncategorized=UNCATEGORIZED, state=state, campaign_options=campaign_options, source_options=source_options, leads=rows, total=total, page=page, pages=pages, q=query, borough=borough, boroughs=BOROUGHS.values(), category=state["category"], categories=categories, website_status=website_status, email_status=email_status)

    def detail_page(lead_id, error=None, form=None, models=None, contact_error=None):
        if len(lead_id) > 64:
            abort(404)
        with closing(_connect_read_only(path)) as db:
            lead = db.execute("SELECT * FROM organizations WHERE organization_id=?", (lead_id,)).fetchone()
            if lead is None:
                abort(404)
            contacts = db.execute("""SELECT sent_at, recorded_at FROM email_contacts
                WHERE organization_id=? ORDER BY sent_at DESC, contact_id DESC LIMIT 30""", (lead_id,)).fetchall()
            sources = db.execute(
                "SELECT source, source_record_id, source_url, claimed_website, extracted_at, extraction_method "
                "FROM source_records WHERE organization_id=? ORDER BY source, source_record_id", (lead_id,)
            ).fetchall()
            checks = db.execute("""SELECT claimed_url, checked_at, status, final_url, http_status, error_type
                                   FROM website_checks WHERE organization_id=? AND claimed_url=?
                                   ORDER BY check_id DESC LIMIT 5""", (lead_id, lead["website"])).fetchall()
            website_emails = db.execute("""SELECT email, source_url, discovered_at, verification_status
                FROM website_emails WHERE organization_id=? AND claimed_url=? ORDER BY email""",
                (lead_id, lead["website"])).fetchall()
            drafts = db.execute("""SELECT *
                FROM outreach_drafts WHERE organization_id=? ORDER BY draft_id DESC LIMIT 30""", (lead_id,)).fetchall()
            drafts = [dict(d, synthetic=synthetic_draft(db, d)) for d in drafts]
            research_runs=research_history(db,lead_id)
            research_run=None
            requested_run=request.args.get('research_run')
            if requested_run:
                try:
                    selected_run=int(requested_run)
                except ValueError:
                    abort(400)
                research_run=next((r for r in research_runs if r['run_id']==selected_run),None)
                if research_run is None:
                    abort(404)
            elif research_runs:
                research_run=next((r for r in research_runs if r['preferred']),None) or next((r for r in research_runs if r['status']=='completed'),research_runs[0])
            if research_run:
                research_run=dict(research_run)
                for field in ('dossier','evidence','warnings','metrics','diagnostics'):
                    research_run[field]=json.loads(research_run[field+'_json']) if research_run[field+'_json'] else None
            canonical_contacts=db.execute('SELECT c.*,obs.* FROM contacts c JOIN contact_observations obs USING(contact_id) WHERE obs.organization_id=? ORDER BY c.email,c.name',(lead_id,)).fetchall()
            memberships=[dict(r) for r in db.execute('SELECT * FROM campaign_memberships WHERE organization_id=? ORDER BY campaign_id',(lead_id,))]
            latest_preparation = db.execute('SELECT max(prospect_review_id) FROM prospect_reviews WHERE organization_id=?', (lead_id,)).fetchone()[0] or 0
            from .preparation import settings as preparation_settings
            from .research import check_authorization
            for item in memberships:
                item['preparation_allowed'] = check_authorization(db, lead_id, item['campaign_id'], preparation_settings())['allowed']
                item['result'] = json.loads(item['ranking_json']) if item['ranking_json'] else None
            campaign_options=db.execute('SELECT DISTINCT campaign_id FROM campaigns ORDER BY campaign_id').fetchall()
            observations=db.execute('SELECT * FROM lead_observations WHERE organization_id=? ORDER BY observed_at DESC',(lead_id,)).fetchall()
            observations=[dict(row, payload=json.loads(row['payload_json'])) for row in observations]
            issues=db.execute('SELECT reason,source,source_record_id,details_json FROM import_issues WHERE (source,source_record_id) IN (SELECT source,source_record_id FROM source_records WHERE organization_id=?)',(lead_id,)).fetchall()
            refs=load_reference(db)
            category=(lead['category'] or '').casefold()
            from .economics import NAICS
            economic_context=context(dict(lead),refs,category if category in NAICS else None)
            market,geo_warnings=enriched_geography(dict(lead),load_config(),economic_context)
            economic_context.update(geographic_classification=market,geographic_warnings=geo_warnings)
            economic_releases=[dict(r) for r in db.execute('SELECT * FROM geo_data_releases')] if refs['acs'] or refs['zbp'] or refs['industry'] else []
            selected = request.args.get("draft", type=int)
            draft = db.execute("SELECT * FROM outreach_drafts WHERE draft_id=? AND organization_id=?", (selected, lead_id)).fetchone() if selected else None
            draft_synthetic = bool(draft and synthetic_draft(db, draft))
            canonical_review_id = draft_review_id(db, selected, lead_id) if selected else None
            if selected and draft is None:
                abort(404)
        model_error = None
        if not app.config["OLLAMA_ENABLED"]:
            models = []
            model_error = "Local draft generation is disabled. Saved drafts remain available for review."
        if models is None:
            try:
                models = list_installed_models()
            except DraftError as exc:
                models = []
                model_error = str(exc)
        if not models and model_error is None:
            model_error = "No writing models are installed in Ollama. Install one manually, then reload."
        return render_template("detail.html", research_runs=research_runs, research_run=research_run, research_sections=RESEARCH_SECTIONS, safe_research_url=safe_research_url, economic_context=economic_context, economic_releases=economic_releases, canonical_contacts=canonical_contacts, memberships=memberships, observations=observations, issues=issues, campaign_options=campaign_options, lead=lead, sources=sources, checks=checks, website_emails=website_emails,
                               drafts=drafts, draft=draft, draft_synthetic=draft_synthetic, canonical_review_id=canonical_review_id, latest_preparation=latest_preparation, preparation_settings=preparation_settings(), warnings=json.loads(draft["warnings_json"]) if draft else [],
                               objectives=OBJECTIVES, tones=TONES, lengths=LENGTHS, csrf_token=app.config["DRAFT_CSRF_TOKEN"],
                               models=models, default_model=preferred_model(models), model_error=model_error,
                               error=error, form=form or {}, contacts=contacts, contact_error=contact_error)

    @app.get("/leads/<lead_id>")
    def detail(lead_id):
        return detail_page(lead_id)

    @app.post('/leads/<lead_id>/enroll')
    def enroll_lead(lead_id):
        _list_state()
        try:
            with closing(connect(path)) as db, db:
                enroll(db,lead_id,request.form.get('campaign',''))
        except (ValueError,sqlite3.IntegrityError):
            abort(400)
        return redirect(url_for('detail',lead_id=lead_id,**_list_state()),code=303)

    @app.get('/imports')
    def import_results():
        with closing(_connect_read_only(path)) as db:
            runs=db.execute('SELECT * FROM import_runs ORDER BY run_id DESC LIMIT 20').fetchall()
            # Includes rejected/ambiguous rows that have no canonical organization.
            issues=db.execute('SELECT * FROM import_issues ORDER BY recorded_at DESC LIMIT 200').fetchall()
        return render_template('imports.html',runs=runs,issues=issues)

    @app.post("/leads/<lead_id>/drafts")
    def create_draft(lead_id):
        if not app.config["OLLAMA_ENABLED"]:
            abort(403)
        form = {key: request.form.get(key, "") for key in ("objective", "tone", "length", "instructions", "model")}
        if len(lead_id) > 64:
            abort(404)
        with closing(_connect_read_only(path)) as db:
            lead = db.execute("SELECT * FROM organizations WHERE organization_id=?", (lead_id,)).fetchone()
        if lead is None:
            abort(404)
        try:
            models = list_installed_models()
            if form["model"] not in models:
                raise DraftError("Choose an installed Ollama model from the list.")
            model, result = generate_draft(lead, **form)
        except DraftError as exc:
            return detail_page(lead_id, error=str(exc), form=form), 400
        with closing(connect(path)) as db:
            draft_id = save_outreach_draft(db, lead_id, form["objective"], form["tone"], form["length"], model, result)
        return redirect(url_for("detail", lead_id=lead_id, draft=draft_id, **_list_state()) + "#outreach", code=303)

    @app.post("/leads/<lead_id>/contacts")
    def record_contact(lead_id):
        if len(lead_id) > 64:
            abort(404)
        with closing(_connect_read_only(path)) as db:
            if db.execute("SELECT 1 FROM organizations WHERE organization_id=?", (lead_id,)).fetchone() is None:
                abort(404)
        value = request.form.get("sent_at", "")
        try:
            sent_at = datetime.strptime(value, "%Y-%m-%dT%H:%M")
            if len(value) != 16 or sent_at.isoformat(timespec="minutes") != value:
                raise ValueError
        except ValueError:
            return detail_page(lead_id, contact_error="Enter a valid sent date and time."), 400
        with closing(connect(path)) as db:
            record_email_contact(db, lead_id, value)
        return redirect(url_for("detail", lead_id=lead_id, **_list_state()) + "#contact-history", code=303)

    @app.post("/leads/<lead_id>/drafts/<int:draft_id>/edit")
    def save_draft_edit(lead_id, draft_id):
        subject = request.form.get("subject", "")
        body = request.form.get("body", "")
        if len(lead_id) > 64 or not subject.strip() or not body.strip() or len(subject) > 200 or len(body) > 4000:
            abort(400)
        with closing(connect(path)) as db:
            draft = db.execute('SELECT * FROM outreach_drafts WHERE draft_id=? AND organization_id=?',
                               (draft_id, lead_id)).fetchone()
            if draft and synthetic_draft(db, draft):
                abort(403)
            review_id = draft_review_id(db, draft_id, lead_id)
            if review_id is not None:
                return redirect(url_for('persistent_prospect_review', review_id=review_id), code=303)
            if not edit_outreach_draft(db, draft_id, lead_id, subject, body):
                abort(404)
        return redirect(url_for("detail", lead_id=lead_id, draft=draft_id, **_list_state()) + "#outreach", code=303)

    if review_directory is None:
        from .persistent_reviews import register as register_persistent_reviews
        register_persistent_reviews(app)
        from .hybrid_reviews import register as register_hybrid_reviews
        register_hybrid_reviews(app)
        from .daily_outreach import register as register_daily_outreach
        register_daily_outreach(app)
        from .usage import register as register_usage
        register_usage(app)
    if review_directory is not None:
        from .review import register
        register(app, review_directory)
    return app
