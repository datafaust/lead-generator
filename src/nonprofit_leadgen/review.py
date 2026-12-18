"""Human review of frozen evaluation outputs in an isolated application database.

No dispatch, acceptance into canonical contacts, acquisition or sending. Original
payloads and existing generated draft fields are immutable through this interface.
"""
import json
import os
import stat
import hashlib
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from .migrations import read_only
from .research import check_authorization
from .research_continuation import cumulative_spend, stored_scope
from .research_history import local_json
from .research_identity import digest
from .storage import connect, save_outreach_draft

STATES = ('missing', 'rejected', 'pending-review', 'approved', 'deferred')


def initialize(db):
    """Evaluation-only extension; never part of operational migrations."""
    db.executescript('''
        CREATE TABLE workspace_prospect_reviews (
            run_id INTEGER PRIMARY KEY, organization_id TEXT NOT NULL,
            payload_json TEXT NOT NULL, payload_sha256 TEXT NOT NULL,
            draft_id INTEGER REFERENCES outreach_drafts(draft_id),
            contact_id TEXT, contact_status TEXT NOT NULL DEFAULT 'pending-review',
            draft_status TEXT NOT NULL DEFAULT 'missing',
            prospect_status TEXT NOT NULL DEFAULT 'pending-review',
            revision INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE prospect_review_events (
            event_id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL,
            recorded_at TEXT NOT NULL, action TEXT NOT NULL, details_json TEXT NOT NULL);
    ''')


def review_table(db):
    """Support schema-6 workspaces until their explicit migration."""
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='workspace_prospect_reviews'").fetchone():
        return 'workspace_prospect_reviews'
    return 'prospect_reviews'


def add_prospect(db, run, payload, *, commit=True):
    original = payload.get('outreach') or {}
    answer = original.get('answer', {})
    draft_id = None
    # A rejected result is displayed as evidence, never promoted into an editable draft.
    status = ('rejected' if original.get('status') in ('rejected', 'rejected_draft') else
              'deferred' if original.get('status') == 'abstained' else
              'pending-review' if original.get('status') == 'draft_only' and answer.get('body') else 'missing')
    if status == 'pending-review':
        draft_id = save_outreach_draft(db, payload['organization_id'], 'general_it', 'professional_warm',
            'short', original.get('metrics', {}).get('actual_model', 'retained'),
            dict(subject=answer['subject'], body=answer['body'],
                 personalization_basis='Retained evidence; human review required.', warnings=payload['restrictions']), commit=commit)
    db.execute(f'''INSERT INTO {review_table(db)}
        (run_id,organization_id,payload_json,payload_sha256,draft_id,draft_status,contact_status)
        VALUES (?,?,?,?,?,?,?)''', (run, payload['organization_id'], json.dumps(payload), digest(payload),
        draft_id, status, 'pending-review' if approvable_contacts(payload) else 'missing'))
    if commit:
        db.commit()


def approvable_contacts(payload):
    contacts = payload.get('contacts') or {}
    # Conservative frozen pilot: only the recommended general inquiry route.
    return [c for c in contacts.get('candidates', [])
            if c['candidate_id'] == contacts.get('recommended_candidate_id')
            and c.get('published_channel_verified') and c.get('channel', {}).get('purpose') == 'general_inquiry'
            and not c.get('name') and not contacts.get('restrictions')]


def get_review(db, run):
    row = db.execute(f'SELECT * FROM {review_table(db)} WHERE run_id=?', (run,)).fetchone()
    if row is None:
        raise LookupError('review_not_found')
    row = dict(row)
    row['payload'] = json.loads(row['payload_json'])
    if digest(row['payload']) != row['payload_sha256']:
        raise ValueError('review_evidence_changed')
    row['draft'] = (dict(db.execute('SELECT * FROM outreach_drafts WHERE draft_id=? AND organization_id=?',
                                  (row['draft_id'], row['organization_id'])).fetchone()) if row['draft_id'] else None)
    row['events'] = [dict(e) for e in db.execute(
        'SELECT * FROM prospect_review_events WHERE run_id=? ORDER BY event_id DESC LIMIT 30', (run,))]
    return row


def guard(manifest, row):
    """Reapply existing holds and reconcile ALL journals; no financial mutation."""
    if manifest.get('pipeline'):
        from .pipeline import guard as pipeline_guard
        return pipeline_guard(manifest, row)
    for path, expected in manifest['inputs'].items():
        # Bounded local regular-file reads, not untrusted URL fetching.
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > 512_000_000:
                raise ValueError('invalid_retained_input')
            fingerprint = hashlib.file_digest(stream, 'sha256').hexdigest()
        if fingerprint != expected:
            raise ValueError('retained_inputs_changed_reprepare_review')
    with closing(read_only(manifest['source_database'])) as db:
        run = db.execute('SELECT * FROM research_runs WHERE run_id=?', (row['run_id'],)).fetchone()
        if not run or run['organization_id'] != row['organization_id']:
            raise ValueError('review_identity_mismatch')
        gate = check_authorization(db, row['organization_id'], run['campaign_id'])
        if not gate['allowed']:
            raise ValueError('current_eligibility_hold')
        scope = stored_scope(db)
        if not scope or scope['mode'] != 'shared':
            raise ValueError('missing_financial_scope')
        total = cumulative_spend(db, billing_directories=manifest['journals'])
        if total > scope['budget'] or abs(total - manifest['spent']) > 1e-9:
            raise ValueError('financial_state_changed')
    return total


def apply(db, run, form, manifest):
    """Atomic optimistic review edits; approvals bind the exact saved revision."""
    db.execute('BEGIN IMMEDIATE')
    try:
        row = get_review(db, run)
        details = apply_action(db, row, form, lambda: guard(manifest, row))
        action = form.get('action')
        db.execute(f'''UPDATE {review_table(db)} SET contact_id=?,contact_status=?,draft_status=?,
            prospect_status=?,revision=revision+1 WHERE run_id=?''',
            (row['contact_id'], row['contact_status'], row['draft_status'], row['prospect_status'], run))
        db.execute('INSERT INTO prospect_review_events(run_id,recorded_at,action,details_json) VALUES(?,?,?,?)',
                   (run, datetime.now(timezone.utc).isoformat(), action, json.dumps(details)))
        db.commit()
    except BaseException:
        db.rollback()
        raise


def register(app, directory):
    """Add review routes to the existing Flask viewer, only for a prepared copy."""
    import hmac
    from flask import abort, render_template, request, redirect, url_for
    directory = Path(directory).resolve()
    manifest, _ = local_json(directory / 'review-manifest.json', 1_000_000)
    database = directory / 'review.db'
    if database != app.config['LEAD_DB_PATH'] or (not manifest.get('pipeline') and database.resolve() == Path(manifest['source_database']).resolve()):
        raise ValueError('isolated_review_database_required')
    app.config['EVALUATION_REVIEW'] = True

    @app.before_request
    def evaluation_writes_only():
        if request.method != 'GET' and request.endpoint != 'prospect_action':
            abort(403)

    def read(run):
        with closing(read_only(database)) as db:
            try:
                row = get_review(db, run)
            except LookupError:
                abort(404)
        try:
            guard(manifest, row)
            row['hold'] = None
        except (ValueError, OSError, KeyError, TypeError, sqlite3.Error):
            row['hold'] = 'Current eligibility, evidence or financial hold: approvals unavailable. Reprepare or inspect retained state.'
        return row

    @app.get('/review')
    def review_queue():
        status = request.args.get('status', '')
        if status not in ('', *STATES):
            abort(400)
        with closing(read_only(database)) as db:
            rows = [get_review(db, r[0]) for r in db.execute(f'SELECT run_id FROM {review_table(db)} ORDER BY run_id')]
        rows = [r for r in rows if not status or status in (r['prospect_status'], r['contact_status'], r['draft_status'])]
        return render_template('review_queue.html', rows=rows, states=STATES, selected=status)

    @app.get('/review/<int:run>')
    def prospect_review(run):
        row = read(run)
        return render_template('prospect_review.html', row=row, csrf_token=app.config['DRAFT_CSRF_TOKEN'],
                               candidates=approvable_contacts(row['payload']))

    @app.post('/review/<int:run>')
    def prospect_action(run):
        if not hmac.compare_digest(request.form.get('csrf_token', ''), app.config['DRAFT_CSRF_TOKEN']):
            abort(403)
        try:
            with closing(connect(database)) as db:
                apply(db, run, request.form, manifest)
        except LookupError:
            abort(404)
        except (ValueError, OSError, KeyError, TypeError, sqlite3.Error) as exc:
            return render_template('prospect_review.html', row=read(run), csrf_token=app.config['DRAFT_CSRF_TOKEN'],
                candidates=approvable_contacts(read(run)['payload']), error='Review not saved. Reload and check the contact, draft and current holds.'), 409
        return redirect(url_for('prospect_review', run=run), code=303)


def apply_action(db, row, form, approval_guard):
    """Shared atomic action logic; caller owns persistence and transaction."""
    if int(form.get('revision', '-1')) != row['revision']:
        raise ValueError('stale_review_reload_before_editing')
    action = form.get('action')
    if action not in ('contact_approve', 'contact_reject', 'contact_defer', 'edit',
                      'draft_approve', 'draft_reject', 'draft_defer', 'reject', 'defer', 'resume'):
        raise ValueError('invalid_review_action')
    details = dict(note=form.get('note', '').strip())
    if len(details['note']) > 1000:
        raise ValueError('review_note_too_long')
    if action in ('contact_approve', 'draft_approve'):
        approval_guard()
        if row['prospect_status'] != 'pending-review':
            raise ValueError('resume_prospect_before_approval')
    if action == 'contact_approve':
        cid = form.get('candidate_id')
        if cid not in [c['candidate_id'] for c in approvable_contacts(row['payload'])]:
            raise ValueError('contact_not_approvable')
        row.update(contact_id=cid, contact_status='approved', draft_status=(
            'pending-review' if row['draft_status'] == 'approved' else row['draft_status']))
        details['candidate_id'] = cid
    elif action.startswith('contact_'):
        row.update(contact_id=None, contact_status='rejected' if action.endswith('reject') else 'deferred')
        if row['draft_status'] == 'approved':
            row['draft_status'] = 'pending-review'
    elif action == 'edit':
        if not row['draft']:
            raise ValueError('no_valid_draft_to_edit')
        subject, body = form.get('subject', '').strip(), form.get('body', '').strip()
        if (not subject or not body or len(subject) > 200 or len(body) > 4000
                or any(ord(c) < 32 for c in subject)
                or any(ord(c) < 32 and c not in '\n\t\r' for c in body)):
            raise ValueError('invalid_draft_text')
        # Same generated/edited separation as the existing viewer. Avoid the
        # helper's internal commit: this transaction also records the review.
        db.execute('UPDATE outreach_drafts SET edited_subject=?,edited_body=?,status=\'edited\' WHERE draft_id=?',
                   (subject, body, row['draft_id']))
        row['draft_status'] = 'pending-review'
        details.update(subject=subject, body=body)
    elif action == 'draft_approve':
        candidate = next((c for c in approvable_contacts(row['payload'])
                          if c['candidate_id'] == row['contact_id']), None)
        if (not row['draft'] or row['draft_status'] != 'pending-review' or row['contact_status'] != 'approved'
                or not candidate or candidate['channel']['kind'] != 'email'):
            raise ValueError('approved_email_contact_and_pending_draft_required')
        if form.get('review_confirmed') != 'yes':
            raise ValueError('confirm_evidence_positioning_and_message_review')
        row['draft_status'] = 'approved'
        details.update(subject=row['draft']['edited_subject'] or row['draft']['generated_subject'],
                       body=row['draft']['edited_body'] or row['draft']['generated_body'], candidate_id=row['contact_id'])
    elif action.startswith('draft_'):
        if not row['draft']:
            raise ValueError('no_valid_draft_to_review')
        row['draft_status'] = 'rejected' if action.endswith('reject') else 'deferred'
    else:
        row['prospect_status'] = {'reject': 'rejected', 'defer': 'deferred', 'resume': 'pending-review'}[action]
        if row['draft_status'] == 'approved':
            row['draft_status'] = 'pending-review'
    return details
