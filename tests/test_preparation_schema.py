"""Schema 7 upgrades and isolated review workspace compatibility."""
import sqlite3
from contextlib import closing

import pytest

from nonprofit_leadgen import migrations, pipeline, review
from nonprofit_leadgen.storage import connect


def schema6(db):
    db.execute('BEGIN')
    for index, migration in enumerate(migrations.MIGRATIONS[:6], 1):
        migration(db)
        db.execute(f'PRAGMA user_version={index}')
    db.commit()


def test_upgrade_preserves_data_and_enforces_relationships(tmp_path):
    with closing(sqlite3.connect(tmp_path / 'old.db')) as db:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        schema6(db)
        db.execute("INSERT INTO organizations(organization_id,name,date_ingested,contact_verification_status,lead_qualification_status) VALUES('o','Example','today','none','unreviewed')")
        db.commit()
        migrations.migrate(db)
        assert db.execute('SELECT name FROM organizations WHERE organization_id="o"').fetchone()[0] == 'Example'
        assert db.execute('SELECT count(*) FROM preparation_runs').fetchone()[0] == 0
        assert db.execute('SELECT count(*) FROM prospect_reviews').fetchone()[0] == 0
        campaign, version = db.execute('SELECT campaign_id,version FROM campaigns LIMIT 1').fetchone()
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("INSERT INTO preparation_runs(campaign_id,campaign_version,started_at,status) VALUES(?,?, 'today','running')", (campaign, version + 999))
        db.execute("INSERT INTO preparation_runs(campaign_id,campaign_version,started_at,status) VALUES(?,?, 'today','running')", (campaign, version))
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("INSERT INTO prospect_reviews(organization_id,preparation_run_id,created_at,updated_at) VALUES('missing',1,'today','today')")
        db.execute("INSERT INTO prospect_reviews(organization_id,preparation_run_id,created_at,updated_at) VALUES('o',1,'today','today')")
        assert db.execute('PRAGMA foreign_key_check').fetchall() == []
        assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'


def test_legacy_workspace_migration_and_new_pipeline_copy(tmp_path):
    path = tmp_path / 'legacy.db'
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        schema6(db)
        db.executescript('''CREATE TABLE prospect_reviews (run_id INTEGER PRIMARY KEY, organization_id TEXT NOT NULL,
            payload_json TEXT NOT NULL, payload_sha256 TEXT NOT NULL, draft_id INTEGER REFERENCES outreach_drafts,
            contact_id TEXT, contact_status TEXT NOT NULL DEFAULT 'pending-review', draft_status TEXT NOT NULL DEFAULT 'missing',
            prospect_status TEXT NOT NULL DEFAULT 'pending-review', revision INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE prospect_review_events(event_id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL,
            recorded_at TEXT NOT NULL, action TEXT NOT NULL, details_json TEXT NOT NULL);''')
        payload = {'organization_id': 'o'}
        import json
        from nonprofit_leadgen.research_identity import digest
        db.execute('INSERT INTO prospect_reviews(run_id,organization_id,payload_json,payload_sha256) VALUES(1,?,?,?)', ('o', json.dumps(payload), digest(payload)))
        db.execute("INSERT INTO prospect_review_events VALUES(1,1,'today','defer','{}')")
        db.commit()
        assert review.get_review(db, 1)['events'][0]['action'] == 'defer'
        migrations.migrate(db)
        assert review.get_review(db, 1)['events'][0]['action'] == 'defer'
        assert db.execute('SELECT count(*) FROM prospect_reviews').fetchone()[0] == 0
        assert db.execute('PRAGMA foreign_key_check').fetchall() == []
    source = tmp_path / 'source.db'
    with closing(connect(source)):
        pass
    pipeline.prepare(source, tmp_path / 'workspace')
    with closing(connect(tmp_path / 'workspace' / 'review.db')) as db:
        assert review.review_table(db) == 'workspace_prospect_reviews'
        assert db.execute('SELECT count(*) FROM prospect_reviews').fetchone()[0] == 0
