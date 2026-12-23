"""SQLite persistence with source provenance and conservative identity links."""
import json
from contextlib import nullcontext
import os
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path

FIELDS = ("name", "description", "borough", "street_address", "city", "state", "zip_code", "website", "email", "phone", "category", "last_updated", "contact_verification_status", "lead_qualification_status")

def connect(path="data/nonprofits.db", *, migrate_existing=False):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        pass
    else:
        os.close(descriptor)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    from .migrations import migrate, version, MIGRATIONS
    exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='organizations'").fetchone()
    if migrate_existing or not exists:
        try:
            migrate(db)
        except BaseException:
            db.close()
            raise
    elif version(db) != len(MIGRATIONS):
        db.close()
        raise ValueError("Explicit migration required: nonprofit-leadgen --db PATH migrate")
    return db


def record_email_contact(db, organization_id, sent_at):
    """Record an operator-reported local wall time; never send email."""
    with db:
        db.execute("""INSERT INTO email_contacts (organization_id, sent_at, recorded_at)
            VALUES (?, ?, ?)""", (organization_id, sent_at, datetime.now(timezone.utc).isoformat()))


def save_outreach_draft(db, organization_id, objective, tone, length, model, result, *, commit=True):
    with db if commit else nullcontext():
        cursor = db.execute("""INSERT INTO outreach_drafts
            (organization_id, objective, tone, length, model, created_at,
             generated_subject, generated_body, personalization_basis, warnings_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (organization_id, objective, tone, length, model, datetime.now(timezone.utc).isoformat(),
             result["subject"], result["body"], result["personalization_basis"],
             json.dumps(result["warnings"])))
    return cursor.lastrowid


def edit_outreach_draft(db, draft_id, organization_id, subject, body, *, commit=True):
    with db if commit else nullcontext():
        cursor = db.execute("""UPDATE outreach_drafts SET edited_subject=?, edited_body=?, status='edited'
            WHERE draft_id=? AND organization_id=?""", (subject, body, draft_id, organization_id))
    return cursor.rowcount == 1

def persist_organization(db, record, org_id=None):
    """Within caller's transaction, fill gaps without overwriting human/source facts."""
    from .normalize import identity_key
    kind = record.get('organization_type', 'nonprofit' if record.get('source') == 'womens_resource' else 'unknown')
    if org_id:
        for field in FIELDS:
            if field not in ('contact_verification_status', 'lead_qualification_status') and record.get(field):
                db.execute(f"UPDATE organizations SET {field}=? WHERE organization_id=? AND ({field} IS NULL OR {field}='')",(record[field],org_id))
        db.execute("UPDATE organizations SET organization_type=? WHERE organization_id=? AND organization_type='unknown'",(kind,org_id))
        db.execute("UPDATE organizations SET contact_verification_status='source_reported' WHERE organization_id=? AND contact_verification_status='none' AND (email IS NOT NULL OR phone IS NOT NULL)",(org_id,))
    else:
        org_id = str(uuid.uuid4())
        columns = ('organization_id', *FIELDS, 'date_ingested', 'organization_type')
        values = dict(record,organization_id=org_id,date_ingested=datetime.now(timezone.utc).isoformat(),organization_type=kind)
        values.setdefault('contact_verification_status','source_reported' if record.get('email') or record.get('phone') else 'none')
        values.setdefault('lead_qualification_status','unreviewed')
        db.execute(f"INSERT INTO organizations ({','.join(columns)}) VALUES ({','.join('?' for _ in columns)})",[values.get(f) for f in columns])
    identity = db.execute('SELECT name,street_address,zip_code FROM organizations WHERE organization_id=?',(org_id,)).fetchone()
    key = identity_key(*identity)
    collision = db.execute('SELECT 1 FROM organizations WHERE match_key=? AND organization_id!=?',(key,org_id)).fetchone() if key else None
    db.execute('UPDATE organizations SET match_key=? WHERE organization_id=?',(None if collision else key,org_id))
    return org_id


def save(db, records):
    count = 0
    now = datetime.now(timezone.utc).isoformat()
    with db:
        for record in records:
            existing = db.execute("SELECT organization_id FROM source_records WHERE source=? AND source_record_id=?", (record["source"], record["source_record_id"])).fetchone()
            matched = db.execute("SELECT organization_id FROM organizations WHERE match_key=?", (record["match_key"],)).fetchone() if record["match_key"] else None
            org_id = existing[0] if existing else matched[0] if matched else None
            org_id = persist_organization(db, record, org_id)
            db.execute("""INSERT INTO source_records (source, source_record_id, organization_id, source_url, claimed_website, extracted_at)
                          VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(source, source_record_id) DO UPDATE SET
                          source_url=excluded.source_url, claimed_website=excluded.claimed_website,
                          extracted_at=excluded.extracted_at""",
                       (record["source"], record["source_record_id"], org_id, record["source_url"], record["website"], now))
            count += 1
    return count

def stats(db):
    return {
        "organizations": db.execute("SELECT COUNT(*) FROM organizations").fetchone()[0],
        "sources": [tuple(r) for r in db.execute("SELECT source, COUNT(*) FROM source_records GROUP BY source ORDER BY source")],
        "boroughs": [tuple(r) for r in db.execute("SELECT COALESCE(borough, 'Unknown'), COUNT(*) FROM organizations GROUP BY borough ORDER BY borough")],
        "websites": db.execute("SELECT COUNT(*) FROM organizations WHERE website IS NOT NULL").fetchone()[0],
        "emails": db.execute("SELECT COUNT(*) FROM organizations WHERE email IS NOT NULL").fetchone()[0],
        "phones": db.execute("SELECT COUNT(*) FROM organizations WHERE phone IS NOT NULL").fetchone()[0],
    }
