"""Experimental research inspection; shared origin/CSRF and deployment access controls."""
import json
from contextlib import closing
from pathlib import Path

from flask import abort, render_template, request, redirect, url_for, Response

from . import hybrid_research as hybrid
from .config import hybrid_batch_budget
from .research import encoded
from .research_schema import SECTIONS, safe_url
from .research_identity import digest
from .migrations import read_only
from .web import MAX_QUERY_LENGTH, _like_pattern
from .verification import load_json
from . import hybrid_evidence as h


def retained_artifact(database, row, name):
    """Read only a manifest-bound artifact, using the existing artifact boundary."""
    config = json.loads(row['configuration_json'])
    root = Path(str(database) + '.preparation') / str(config['preparation_run_id'])
    manifest = json.loads(row['diagnostics_json'] or '{}').get('artifacts', {})
    path = root / name
    if str(path) not in manifest or path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
        raise FileNotFoundError('retained_artifact_unavailable')
    artifact = load_json(path)
    if digest(artifact) != manifest[str(path)]:
        raise ValueError('retained_artifact_integrity_mismatch')
    return artifact


def contact_preview(database, row):
    """Derive contacts from original evidence without writes or provider access."""
    organization = retained_artifact(database, row, 'organization.json')
    evidence = retained_artifact(database, row, 'evidence.json')
    eligible, scope = h.relevance_scope(evidence['sources'], organization)
    candidates = h.extract(eligible, h.host(organization.get('website', '')), organization)
    for contact in candidates['professional_contacts']:
        contact['publications'] = [dict(source_id=c['source_id'], url=s['url'], context=c['context'])
            for c in candidates['email_candidates'] for s in eligible
            if c['email']==contact['email'] and c['source_id'] in contact['evidence_ids'] and s['source_id']==c['source_id']]
    return dict(version='hybrid-contact-preview-1',
        professional_contacts=candidates['professional_contacts'],
        review_candidates=candidates['review_candidates'],
        attribution_diagnostics=[dict(email=c['email'],source_id=c['source_id'],
            url=scope[c['source_id']]['url'],source_type=scope[c['source_id']]['source_type'],context=c['publication_context'],
            **c['attribution']) for c in candidates['email_candidates'] if 'attribution' in c],
        source_scope=scope)


def register(app):
    @app.get('/reviews2/prospects')
    def hybrid_prospects():
        query = request.args.get('q', '').strip()
        campaign = request.args.get('campaign', '')
        if len(query) > MAX_QUERY_LENGTH or len(campaign) > 64:
            abort(400)
        with closing(read_only(app.config['LEAD_DB_PATH'])) as db:
            if not db.execute('SELECT 1 FROM campaigns WHERE campaign_id=? LIMIT 1', (campaign,)).fetchone():
                abort(404)
            # SQLite LIKE only folds ASCII; fold names locally for Unicode names too.
            db.create_function('casefold', 1, str.casefold, deterministic=True)
            matches = []
            if query:
                matches = [dict(r) for r in db.execute("""SELECT o.organization_id,o.name
                    FROM organizations o JOIN campaign_memberships m USING(organization_id)
                    WHERE m.campaign_id=? AND casefold(o.name) LIKE ? ESCAPE '\\'
                    ORDER BY o.name,o.organization_id LIMIT 20""", (campaign, _like_pattern(query.casefold())))]
        return dict(prospects=matches)

    @app.get('/reviews2')
    def hybrid_workspace():
        try:
            budget = hybrid_batch_budget()
        except ValueError as exc:
            return render_template('hybrid_reviews.html', start_error=hybrid.failure_code(exc)), 409
        campaign = request.args.get('campaign', 'business_paid')
        oid = request.args.get('organization_id')
        selected = request.args.get('run_id', type=int)
        with closing(read_only(app.config['LEAD_DB_PATH'])) as db:
            campaigns = [r[0] for r in db.execute('SELECT DISTINCT campaign_id FROM campaigns')]
            if campaign not in campaigns:
                campaign = campaigns[0] if campaigns else ''
            sql = """SELECT o.organization_id,o.name FROM organizations o
                JOIN campaign_memberships m USING(organization_id) WHERE m.campaign_id=?"""
            prospect = db.execute(sql + ' AND o.organization_id=?',
                (campaign, oid)).fetchone() if oid is not None else None
            if oid is not None and prospect is None:
                abort(404)
            oid = prospect['organization_id'] if prospect else None
            runs = [dict(r) for r in db.execute('SELECT * FROM research_runs WHERE organization_id=? AND campaign_id=? AND prompt_version=? ORDER BY run_id DESC', (oid,campaign,hybrid.VERSION))]
            run = next((r for r in runs if r['run_id'] == selected), None) if selected is not None else (runs[0] if runs else None)
            if selected is not None and run is None:
                abort(404)
            artifacts = []
            if run:
                diagnostic = json.loads(run['diagnostics_json'] or '{}')
                artifacts = [Path(p).name for p in diagnostic.get('artifacts', {})]
                for field in ('dossier','evidence','citations','warnings','metrics'):
                    run[field] = json.loads(run[field + '_json'] or 'null')
                run['diagnostics'] = diagnostic.get('validation')
                try:
                    run['contact_preview'] = contact_preview(app.config['LEAD_DB_PATH'], run)
                except (OSError, ValueError, KeyError, TypeError):
                    run['contact_preview_error'] = 'Contact preview unavailable: retained artifacts missing, invalid or integrity check failed.'
        return render_template('hybrid_reviews.html', campaigns=campaigns, campaign=campaign,
            prospect=prospect, oid=oid, runs=runs, research_run=run, research_runs=[run] if run else [],
            research_sections=SECTIONS, safe_research_url=safe_url, artifacts=artifacts,
            hybrid_workspace=True, csrf_token=app.config['DRAFT_CSRF_TOKEN'],
            hybrid_batch_budget=f'{budget:.2f}' if budget == round(budget, 2) else str(budget),
            latest=runs[0]['run_id'] if runs else 0)

    @app.post('/reviews2/research')
    def hybrid_start():
        if request.form.get('authorize_paid') != 'yes':
            abort(400, 'Explicit paid research authorization required')
        try:
            oid = request.form['organization_id']
            expected = int(request.form['expected_run'])
            campaign = request.form['campaign']
            run_id = hybrid.execute(app.config['LEAD_DB_PATH'],oid,campaign,expected_run=expected)
        except (ValueError, KeyError, OSError) as exc:
            # Bounded codes; raw provider/request exceptions never reach the browser.
            return render_template('hybrid_reviews.html', start_error=hybrid.failure_code(exc)), 409
        return redirect(url_for('hybrid_workspace',campaign=campaign,organization_id=oid,run_id=run_id),code=303)

    @app.get('/reviews2/runs/<int:run_id>/artifacts/<name>')
    def hybrid_artifact(run_id, name):
        with closing(read_only(app.config['LEAD_DB_PATH'])) as db:
            row = db.execute('SELECT * FROM research_runs WHERE run_id=? AND prompt_version=?',(run_id,hybrid.VERSION)).fetchone()
            if not row:
                abort(404)
            try:
                artifact = retained_artifact(app.config['LEAD_DB_PATH'], row, name)
            except FileNotFoundError:
                abort(404)
            except (OSError,ValueError,KeyError,TypeError):
                abort(409)
        return Response(encoded(artifact),mimetype='application/json',headers={'X-Content-Type-Options':'nosniff'})

    @app.get('/reviews2/runs/<int:run_id>/contacts')
    def hybrid_contacts(run_id):
        with closing(read_only(app.config['LEAD_DB_PATH'])) as db:
            row = db.execute('SELECT * FROM research_runs WHERE run_id=? AND prompt_version=?', (run_id, hybrid.VERSION)).fetchone()
            if not row:
                abort(404)
            try:
                preview = contact_preview(app.config['LEAD_DB_PATH'], row)
            except (OSError, ValueError, KeyError, TypeError):
                abort(409, 'Retained contact evidence unavailable or invalid')
        return Response(encoded(preview), mimetype='application/json', headers={'X-Content-Type-Options':'nosniff'})
