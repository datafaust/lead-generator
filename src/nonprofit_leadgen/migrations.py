"""Explicit ordered migrations. Existing databases are never migrated on open."""
import json
import os
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

BASE_SCHEMA = """
    CREATE TABLE IF NOT EXISTS organizations (
      organization_id TEXT PRIMARY KEY, match_key TEXT UNIQUE,
      name TEXT NOT NULL, description TEXT, borough TEXT, street_address TEXT,
      city TEXT, state TEXT, zip_code TEXT, website TEXT, email TEXT, phone TEXT,
      category TEXT, last_updated TEXT, date_ingested TEXT NOT NULL,
      contact_verification_status TEXT NOT NULL, lead_qualification_status TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS source_records (
      source TEXT NOT NULL, source_record_id TEXT NOT NULL,
      organization_id TEXT NOT NULL REFERENCES organizations(organization_id),
      source_url TEXT NOT NULL, claimed_website TEXT, extracted_at TEXT NOT NULL,
      extraction_method TEXT NOT NULL DEFAULT 'official_csv',
      PRIMARY KEY (source, source_record_id)
    );
    CREATE TABLE IF NOT EXISTS website_checks (
      check_id INTEGER PRIMARY KEY,
      organization_id TEXT NOT NULL REFERENCES organizations(organization_id),
      claimed_url TEXT NOT NULL, checked_at TEXT NOT NULL,
      status TEXT NOT NULL, final_url TEXT, http_status INTEGER,
      error_type TEXT
    );
    CREATE TABLE IF NOT EXISTS website_email_scans (
      scan_id INTEGER PRIMARY KEY,
      organization_id TEXT NOT NULL REFERENCES organizations(organization_id),
      claimed_url TEXT NOT NULL, scanned_at TEXT NOT NULL,
      status TEXT NOT NULL, pages_visited INTEGER NOT NULL,
      emails_found INTEGER NOT NULL
    );
    CREATE TABLE IF NOT EXISTS website_emails (
      organization_id TEXT NOT NULL REFERENCES organizations(organization_id),
      claimed_url TEXT NOT NULL, email TEXT NOT NULL,
      source_url TEXT NOT NULL, discovered_at TEXT NOT NULL,
      extraction_method TEXT NOT NULL,
      verification_status TEXT NOT NULL DEFAULT 'unverified',
      PRIMARY KEY (organization_id, claimed_url, email)
    );
    CREATE TABLE IF NOT EXISTS outreach_drafts (
      draft_id INTEGER PRIMARY KEY,
      organization_id TEXT NOT NULL REFERENCES organizations(organization_id),
      objective TEXT NOT NULL, tone TEXT NOT NULL, length TEXT NOT NULL,
      model TEXT NOT NULL, created_at TEXT NOT NULL,
      generated_subject TEXT NOT NULL, generated_body TEXT NOT NULL,
      edited_subject TEXT, edited_body TEXT,
      personalization_basis TEXT NOT NULL, warnings_json TEXT NOT NULL,
      status TEXT NOT NULL DEFAULT 'generated' CHECK (status IN ('generated', 'edited'))
    );
    CREATE TABLE IF NOT EXISTS email_contacts (
      contact_id INTEGER PRIMARY KEY,
      organization_id TEXT NOT NULL REFERENCES organizations(organization_id),
      sent_at TEXT NOT NULL,
      recorded_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_email_contacts_org ON email_contacts(organization_id, sent_at DESC);
    CREATE INDEX IF NOT EXISTS idx_source_org ON source_records(organization_id);
    CREATE INDEX IF NOT EXISTS idx_org_borough ON organizations(borough);
    CREATE INDEX IF NOT EXISTS idx_website_checks ON website_checks(organization_id, claimed_url, check_id DESC);
    CREATE INDEX IF NOT EXISTS idx_email_scans ON website_email_scans(organization_id, claimed_url, scan_id DESC);
    CREATE INDEX IF NOT EXISTS idx_website_emails_org ON website_emails(organization_id, claimed_url);
    CREATE INDEX IF NOT EXISTS idx_outreach_drafts_org ON outreach_drafts(organization_id, draft_id DESC);
    """


def read_only(path):
    db = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    db.execute("PRAGMA trusted_schema=OFF")
    return db


def version(db):
    return db.execute("PRAGMA user_version").fetchone()[0]


def _baseline(db):
    for statement in BASE_SCHEMA.split(";"):
        if statement.strip():
            db.execute(statement)
    if "claimed_website" not in {r[1] for r in db.execute("PRAGMA table_info(source_records)")}:
        db.execute("ALTER TABLE source_records ADD COLUMN claimed_website TEXT")


def _foundation(db):
    from .normalize import identity_key
    db.execute("ALTER TABLE organizations ADD COLUMN organization_type TEXT NOT NULL DEFAULT 'unknown' CHECK(organization_type IN ('unknown','nonprofit','private_business'))")
    db.execute("ALTER TABLE organizations ADD COLUMN legal_status TEXT NOT NULL DEFAULT 'unverified'")
    # Only the women's source explicitly states nonprofit=Y. Community organizations alone do not establish type.
    db.execute("UPDATE organizations SET organization_type='nonprofit' WHERE organization_id IN (SELECT organization_id FROM source_records WHERE source='womens_resource')")
    statements = [
        "CREATE TABLE campaigns (campaign_id TEXT NOT NULL, version INTEGER NOT NULL CHECK(version>0), profile_json TEXT NOT NULL, PRIMARY KEY(campaign_id,version))",
        """CREATE TABLE campaign_memberships (
            organization_id TEXT NOT NULL REFERENCES organizations, campaign_id TEXT NOT NULL,
            profile_version INTEGER NOT NULL, qualification_status TEXT NOT NULL DEFAULT 'unreviewed',
            ranking REAL, workflow_state TEXT NOT NULL DEFAULT 'pending_review', enrolled_at TEXT NOT NULL,
            enrollment_source TEXT NOT NULL, PRIMARY KEY(organization_id,campaign_id),
            FOREIGN KEY(campaign_id,profile_version) REFERENCES campaigns(campaign_id,version))""",
        "CREATE TABLE contacts (contact_id TEXT PRIMARY KEY, email TEXT UNIQUE, name TEXT, CHECK(email IS NOT NULL OR name IS NOT NULL))",
        """CREATE TABLE contact_observations (
            organization_id TEXT NOT NULL REFERENCES organizations, contact_id TEXT NOT NULL REFERENCES contacts,
            source TEXT NOT NULL, source_record_id TEXT NOT NULL, source_url TEXT NOT NULL,
            observed_at TEXT NOT NULL, extraction_method TEXT NOT NULL, verification_status TEXT NOT NULL DEFAULT 'unverified',
            reported_name TEXT, reported_role TEXT,
            PRIMARY KEY(organization_id,contact_id,source,source_record_id,source_url))""",
        """CREATE TABLE lead_observations (
            source TEXT NOT NULL, source_record_id TEXT NOT NULL, revision TEXT NOT NULL,
            organization_id TEXT NOT NULL REFERENCES organizations, observed_at TEXT NOT NULL,
            reported_contacted INTEGER NOT NULL CHECK(reported_contacted IN (0,1)), payload_json TEXT NOT NULL,
            PRIMARY KEY(source,source_record_id,revision))""",
        """CREATE TABLE import_issues (
            source TEXT NOT NULL, source_record_id TEXT NOT NULL, revision TEXT NOT NULL,
            reason TEXT NOT NULL, details_json TEXT NOT NULL, recorded_at TEXT NOT NULL,
            PRIMARY KEY(source,source_record_id,revision,reason))""",
        "CREATE TABLE import_runs (run_id INTEGER PRIMARY KEY, source TEXT NOT NULL, imported_at TEXT NOT NULL, summary_json TEXT NOT NULL)",
        "CREATE INDEX idx_org_name ON organizations(name COLLATE NOCASE)",
        "CREATE INDEX idx_contact_org ON contact_observations(organization_id)",
        "CREATE INDEX idx_lead_observation_org ON lead_observations(organization_id)",
    ]
    for statement in statements:
        db.execute(statement)
    from .campaigns import load_profiles
    load_profiles(db)
    # Rebuild all keys atomically. Collisions remain separate with no key; never merge legacy identities.
    rows = db.execute("SELECT organization_id,name,street_address,zip_code FROM organizations").fetchall()
    keys = {}
    for row in rows:
        key = identity_key(row[1], row[2], row[3])
        if key:
            keys.setdefault(key, []).append(row[0])
    db.execute("UPDATE organizations SET match_key=NULL")
    for key, ids in keys.items():
        if len(ids) == 1:
            db.execute("UPDATE organizations SET match_key=? WHERE organization_id=?", (key, ids[0]))
        else:
            db.execute("INSERT INTO import_issues VALUES ('migration',?,?, 'identity_collision',?,?)", (key,key,json.dumps({'candidate_ids':ids}),datetime.now(timezone.utc).isoformat()))
    from .contacts import observe_contact
    for row in db.execute("SELECT * FROM website_emails").fetchall():
        observe_contact(db, row['organization_id'], row['email'], None, None, 'website_emails', row['claimed_url'], row['source_url'], row['discovered_at'], row['extraction_method'])
    for row in db.execute("SELECT o.*, s.source,s.source_record_id,s.source_url,s.extracted_at FROM organizations o JOIN source_records s USING(organization_id) WHERE o.email IS NOT NULL").fetchall():
        observe_contact(db,row['organization_id'],row['email'],None,None,row['source'],row['source_record_id'],row['source_url'],row['extracted_at'],'source_reported')


def _qualification(db):
    db.execute("ALTER TABLE organizations ADD COLUMN suppression_reason TEXT")
    for definition in (
        "manual_status TEXT", "manual_reason TEXT NOT NULL DEFAULT ''",
        "manual_priority INTEGER NOT NULL DEFAULT 0 CHECK(manual_priority BETWEEN -100 AND 100)",
        "relationship_context TEXT NOT NULL DEFAULT ''", "ranking_json TEXT",
    ):
        db.execute("ALTER TABLE campaign_memberships ADD COLUMN " + definition)
    db.execute("CREATE TABLE ranking_configurations (version INTEGER PRIMARY KEY, config_json TEXT NOT NULL)")


def _economics(db):
    db.execute("CREATE TABLE geo_data_releases (release_id TEXT PRIMARY KEY, source_url TEXT NOT NULL, vintage TEXT NOT NULL, retrieved_at TEXT NOT NULL, checksum TEXT NOT NULL, parser_version INTEGER NOT NULL, provenance_json TEXT NOT NULL)")
    db.execute("CREATE TABLE acs_zcta_economics (release_id TEXT NOT NULL REFERENCES geo_data_releases, zcta TEXT NOT NULL, income INTEGER, income_moe INTEGER, households INTEGER, per_capita INTEGER, values_json TEXT NOT NULL, PRIMARY KEY(release_id,zcta))")
    db.execute("CREATE TABLE zbp_zip_economics (release_id TEXT NOT NULL REFERENCES geo_data_releases, zip TEXT NOT NULL, state TEXT NOT NULL, county TEXT NOT NULL, establishments INTEGER, employment INTEGER, payroll_thousands INTEGER, values_json TEXT NOT NULL, PRIMARY KEY(release_id,zip))")
    db.execute("CREATE TABLE zbp_zip_industries (release_id TEXT NOT NULL REFERENCES geo_data_releases, zip TEXT NOT NULL, naics TEXT NOT NULL, establishments INTEGER, values_json TEXT NOT NULL, PRIMARY KEY(release_id,zip,naics))")


def _research(db):
    db.execute("""CREATE TABLE research_authorizations (
        authorization_id INTEGER PRIMARY KEY, organization_id TEXT NOT NULL REFERENCES organizations,
        campaign_id TEXT NOT NULL, input_fingerprint TEXT NOT NULL,
        source_permission TEXT NOT NULL CHECK(source_permission IN ('approved','unresolved','denied')),
        external_authorized INTEGER NOT NULL CHECK(external_authorized IN (0,1)),
        reason TEXT NOT NULL, recorded_at TEXT NOT NULL, destinations_json TEXT NOT NULL)""")
    db.execute("""CREATE TABLE research_runs (
        run_id INTEGER PRIMARY KEY, organization_id TEXT NOT NULL REFERENCES organizations,
        campaign_id TEXT NOT NULL, authorization_id INTEGER REFERENCES research_authorizations,
        backend TEXT NOT NULL, model TEXT NOT NULL, prompt_version TEXT NOT NULL, schema_version INTEGER NOT NULL,
        configuration_json TEXT NOT NULL, configuration_fingerprint TEXT NOT NULL, input_fingerprint TEXT NOT NULL,
        started_at TEXT NOT NULL, completed_at TEXT,
        status TEXT NOT NULL CHECK(status IN ('running','completed','failed','incomplete','uncertain','interrupted')),
        dossier_json TEXT, evidence_json TEXT, citations_json TEXT,
        warnings_json TEXT NOT NULL DEFAULT '[]', metrics_json TEXT NOT NULL DEFAULT '{}',
        error_code TEXT, duration_seconds REAL, reserved_cost REAL NOT NULL,
        preferred INTEGER NOT NULL DEFAULT 0 CHECK(preferred IN (0,1)))""")
    db.execute('CREATE INDEX idx_research_org ON research_runs(organization_id,run_id DESC)')
    db.execute('CREATE INDEX idx_research_authorizations ON research_authorizations(organization_id,campaign_id,authorization_id DESC)')
    db.execute('CREATE UNIQUE INDEX idx_research_preferred ON research_runs(organization_id) WHERE preferred=1')
    db.execute("CREATE UNIQUE INDEX idx_research_running ON research_runs(organization_id) WHERE status='running'")


def _research_diagnostics(db):
    db.execute("ALTER TABLE research_runs ADD COLUMN diagnostics_json TEXT CHECK(diagnostics_json IS NULL OR length(CAST(diagnostics_json AS BLOB)) <= 4000000)")


def _preparation_reviews(db):
    # Schema 6 review workspaces used this name for their frozen pilot data.
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='prospect_reviews'").fetchone():
        columns = {r[1] for r in db.execute("PRAGMA table_info(prospect_reviews)")}
        if not {'run_id', 'payload_json', 'payload_sha256', 'revision'} <= columns:
            raise ValueError("unrecognized prospect_reviews table")
        db.execute("ALTER TABLE prospect_reviews RENAME TO workspace_prospect_reviews")
    db.execute("""CREATE TABLE preparation_runs (
        preparation_run_id INTEGER PRIMARY KEY, campaign_id TEXT NOT NULL,
        campaign_version INTEGER NOT NULL, started_at TEXT NOT NULL, completed_at TEXT,
        status TEXT NOT NULL CHECK(status IN ('running','completed','failed','interrupted')),
        settings_json TEXT NOT NULL DEFAULT '{}', summary_json TEXT NOT NULL DEFAULT '{}',
        FOREIGN KEY(campaign_id,campaign_version) REFERENCES campaigns(campaign_id,version))""")
    db.execute("""CREATE TABLE prospect_reviews (
        prospect_review_id INTEGER PRIMARY KEY,
        organization_id TEXT NOT NULL REFERENCES organizations(organization_id),
        preparation_run_id INTEGER NOT NULL REFERENCES preparation_runs(preparation_run_id),
        research_run_id INTEGER REFERENCES research_runs(run_id),
        draft_id INTEGER REFERENCES outreach_drafts(draft_id),
        contact_id TEXT REFERENCES contacts(contact_id),
        email_contact_id INTEGER REFERENCES email_contacts(contact_id),
        status TEXT NOT NULL DEFAULT 'pending-review'
            CHECK(status IN ('pending-review','approved','rejected','deferred')),
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL, reviewed_at TEXT,
        notes TEXT NOT NULL DEFAULT '', details_json TEXT NOT NULL DEFAULT '{}',
        UNIQUE(preparation_run_id,organization_id))""")
    db.execute("CREATE INDEX idx_preparation_runs_campaign ON preparation_runs(campaign_id,campaign_version)")
    db.execute("CREATE INDEX idx_prospect_reviews_org ON prospect_reviews(organization_id)")


MIGRATIONS = (_baseline, _foundation, _qualification, _economics, _research, _research_diagnostics, _preparation_reviews)


def migrate(db):
    if db.in_transaction:
        raise ValueError("commit or rollback before migrating")
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    current = version(db)
    if current > len(MIGRATIONS):
        raise ValueError("database schema is newer than this application")
    db.execute("BEGIN IMMEDIATE")
    try:
        # Re-read after locking: two operators must not both apply the same migration.
        for index in range(version(db), len(MIGRATIONS)):
            MIGRATIONS[index](db)
            db.execute(f"PRAGMA user_version={index + 1}")
        if db.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("foreign key check failed")
        db.commit()
    except BaseException:
        db.rollback()
        raise
    return version(db)


def backup_database(source, destination):
    """Exclusive destination creation; SQLite backup API gives a consistent local snapshot."""
    source, destination = Path(source).resolve(), Path(destination).resolve()
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    try:
        with closing(read_only(source)) as original, closing(sqlite3.connect(destination)) as backup:
            original.backup(backup)
            if backup.execute("PRAGMA integrity_check").fetchall() != [('ok',)] or backup.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("backup verification failed")
    except BaseException:
        destination.unlink(missing_ok=True)
        raise
    return destination
