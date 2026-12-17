"""Gunicorn factory, created in one worker without preloading or migration."""
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from .config import load_project_env
from .migrations import MIGRATIONS, read_only, version
from .web import create_app


REQUIRED_TABLES = frozenset({
    'organizations', 'source_records', 'website_checks', 'website_email_scans',
    'website_emails', 'outreach_drafts', 'email_contacts', 'campaigns',
    'campaign_memberships', 'contacts', 'contact_observations', 'lead_observations',
    'import_issues', 'import_runs', 'ranking_configurations', 'geo_data_releases',
    'acs_zcta_economics', 'zbp_zip_economics', 'zbp_zip_industries',
    'research_authorizations', 'research_runs', 'preparation_runs', 'prospect_reviews',
})


def preflight_database(path):
    """Inspect production state without creating, initializing or migrating it."""
    if not path.is_file():
        raise FileNotFoundError('Production database is missing')
    try:
        with closing(read_only(path)) as db:
            if version(db) != len(MIGRATIONS):
                raise ValueError('Production database requires an explicit schema migration')
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not REQUIRED_TABLES <= tables:
                raise ValueError('Production database is missing required application tables')
            if [row[0] for row in db.execute('PRAGMA quick_check')] != ['ok']:
                raise ValueError('Production database integrity check failed')
    except sqlite3.Error:
        raise ValueError('Production database cannot be read or is corrupt') from None


def application():
    load_project_env()
    os.environ.setdefault('LEAD_GENERATOR_OLLAMA_ENABLED', 'false')
    review = os.environ.get('LEAD_GENERATOR_REVIEW_DIRECTORY') or None
    database = Path(review) / 'review.db' if review else os.environ.get('LEAD_GENERATOR_DB', '/app/data/nonprofits.db')
    database = Path(database).expanduser().resolve()
    preflight_database(database)
    return create_app(database, review_directory=review)
