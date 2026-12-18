"""Read-only inspection of canonical schema-7 reviews, separate from M7 guards."""
import json
from contextlib import closing

from .migrations import read_only
from .synthetic_reviews import VERSION, WARNING

STATES = ('pending-review', 'approved', 'rejected', 'deferred')


def object_json(value):
    """Optional or malformed retained payloads must not break record inspection."""
    try:
        result = json.loads(value or '{}')
    except (ValueError, TypeError):
        return {}
    return result if isinstance(result, dict) else {}


def synthetic_record(details, settings):
    return bool(details.get('synthetic') or settings.get('synthetic')
                or details.get('generator') == VERSION or settings.get('generator') == VERSION)


def synthetic_draft(db, draft):
    """Keep fixture restrictions when a draft is opened through the ordinary viewer."""
    if draft['model'] == VERSION or WARNING in (draft['warnings_json'] or ''):
        return True
    return any(synthetic_record(object_json(r['details_json']), object_json(r['settings_json']))
               for r in db.execute('''SELECT r.details_json,p.settings_json FROM prospect_reviews r
                   LEFT JOIN preparation_runs p USING(preparation_run_id) WHERE r.draft_id=?''',
                                   (draft['draft_id'],)))


QUEUE_SQL = '''SELECT r.*,o.name,p.status AS preparation_status,p.campaign_id,
    p.campaign_version,p.settings_json FROM prospect_reviews r
    LEFT JOIN organizations o USING(organization_id)
    LEFT JOIN preparation_runs p USING(preparation_run_id)'''


def review_row(record):
    row = dict(record)
    row['details'] = object_json(row['details_json'])
    row['synthetic'] = synthetic_record(row['details'], object_json(row['settings_json']))
    return row


def linked_record(db, table, key, value, organization_id):
    # Table/key names are internal constants; all stored/requested identities are bound.
    record = db.execute(f'SELECT * FROM {table} WHERE {key}=? AND organization_id=?',
                        (value, organization_id)).fetchone() if value is not None else None
    return dict(record) if record else None


def register(app):
    from flask import abort, render_template, request

    @app.get('/reviews')
    def persistent_review_queue():
        status = request.args.get('status', '')
        if status not in ('', *STATES):
            abort(400)
        with closing(read_only(app.config['LEAD_DB_PATH'])) as db:
            rows = [review_row(r) for r in db.execute(QUEUE_SQL + '''
                WHERE (?='' OR r.status=?) ORDER BY r.prospect_review_id DESC''', (status, status))]
        return render_template('persistent_review_queue.html', rows=rows, states=STATES,
                               selected=status, synthetic_warning=WARNING)

    @app.get('/reviews/<int:review_id>')
    def persistent_prospect_review(review_id):
        with closing(read_only(app.config['LEAD_DB_PATH'])) as db:
            record = db.execute(QUEUE_SQL + ' WHERE r.prospect_review_id=?', (review_id,)).fetchone()
            if record is None:
                abort(404)
            row = review_row(record)
            organization = db.execute('SELECT * FROM organizations WHERE organization_id=?',
                                      (row['organization_id'],)).fetchone()
            preparation = db.execute('SELECT * FROM preparation_runs WHERE preparation_run_id=?',
                                     (row['preparation_run_id'],)).fetchone()
            row['organization'] = dict(organization) if organization else {}
            row['preparation'] = dict(preparation) if preparation else {}
            for name, table, key, reference in (
                    ('research', 'research_runs', 'run_id', 'research_run_id'),
                    ('draft', 'outreach_drafts', 'draft_id', 'draft_id'),
                    ('email_contact', 'email_contacts', 'contact_id', 'email_contact_id')):
                row[name] = linked_record(db, table, key, row[reference], row['organization_id'])
            # A contact ID alone does not establish association with this organization.
            contact = db.execute('''SELECT c.* FROM contacts c JOIN contact_observations o USING(contact_id)
                WHERE c.contact_id=? AND o.organization_id=? LIMIT 1''',
                (row['contact_id'], row['organization_id'])).fetchone()
            row['contact'] = dict(contact) if contact else None
            if row['draft'] and synthetic_draft(db, row['draft']):
                row['synthetic'] = True
        return render_template('persistent_prospect_review.html', row=row, synthetic_warning=WARNING)
