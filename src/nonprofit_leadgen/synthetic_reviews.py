"""Offline schema-7 review fixtures for five owner-selected existing businesses.

No research/provider simulation, financial records, contact acceptance or sending.
All fabricated content stays explicitly synthetic and separate from real evidence.
"""
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from .migrations import read_only, version
from .research import check_authorization, input_fingerprint
from .storage import save_outreach_draft

VERSION = 'synthetic-production-review-1'
WARNING = 'SYNTHETIC — fabricated review fixture, not verified research or approved outreach. DO NOT SEND.'


def prepare(database, organization_ids, *, apply=False):
    """Preview by default; append one atomic batch, never migrate or create a DB."""
    ids = list(organization_ids)
    if (len(ids) != 5 or any(not isinstance(oid, str) or not oid or len(oid) > 100 for oid in ids)
            or len(set(ids)) != 5):
        raise ValueError('Select exactly five distinct full business organization IDs')
    path = Path(database).resolve()
    connection = (sqlite3.connect(path.as_uri() + '?mode=rw', uri=True) if apply else read_only(path))
    with closing(connection) as db:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('PRAGMA trusted_schema=OFF')
        try:
            db.execute('BEGIN IMMEDIATE' if apply else 'BEGIN')
            if version(db) != 7:
                raise ValueError('Schema 7 required; use the separate owner migration procedure')
            if db.execute('PRAGMA foreign_key_check').fetchone():
                raise ValueError('Existing foreign-key violation; stop and inspect')
            candidates = []
            for oid in ids:
                row = db.execute('''SELECT o.organization_id,o.name,o.organization_type,m.profile_version
                    FROM organizations o JOIN campaign_memberships m USING(organization_id)
                    WHERE o.organization_id=? AND m.campaign_id='business_paid' ''', (oid,)).fetchone()
                if not row or row['organization_type'] != 'private_business':
                    raise ValueError('Selected business or business_paid membership is missing')
                if not check_authorization(db, oid, 'business_paid')['allowed']:
                    raise ValueError('Selected business has a current eligibility or authorization hold')
                if db.execute('''SELECT 1 FROM prospect_reviews r JOIN preparation_runs p USING(preparation_run_id)
                    WHERE r.organization_id=? AND json_extract(p.settings_json,'$.generator')=?''',
                    (oid, VERSION)).fetchone():
                    raise ValueError('Synthetic review already exists for a selected business')
                candidates.append(dict(row, input_fingerprint=input_fingerprint(db, oid)))
            versions = {c['profile_version'] for c in candidates}
            if len(versions) != 1:
                raise ValueError('Select businesses enrolled in the same campaign profile version')
            report = dict(synthetic=True, generator=VERSION, applied=False,
                          organization_ids=ids, campaign_version=versions.pop(), count=5,
                          warning=WARNING)
            if not apply:
                return report
            now = datetime.now(timezone.utc).isoformat()
            settings = dict(generator=VERSION, synthetic=True, organization_ids=ids, warning=WARNING)
            run = db.execute('''INSERT INTO preparation_runs
                (campaign_id,campaign_version,started_at,completed_at,status,settings_json,summary_json)
                VALUES ('business_paid',?,?,?,'completed',?,?)''',
                (report['campaign_version'], now, now, json.dumps(settings),
                 json.dumps(dict(synthetic=True, count=5, warning=WARNING)))).lastrowid
            for index, candidate in enumerate(candidates, 1):
                oid = candidate['organization_id']
                url = f'https://synthetic.example.invalid/review/{index}'
                evidence = dict(synthetic=True, evidence_id='synthetic-e1', url=url,
                                finding='SYNTHETIC: fictional manual reporting workflow for review layout testing.',
                                citation='SYNTHETIC: invented source excerpt; no page was fetched.',
                                verification_status='synthetic_unverified')
                contact = dict(synthetic=True, candidate_id='synthetic-contact',
                               email=f'review-{index}@synthetic.example.invalid',
                               purpose='SYNTHETIC: fictional general inquiry channel',
                               published_channel_verified=False, status='unaccepted')
                draft = dict(subject='SYNTHETIC: reporting discovery question',
                             body='SYNTHETIC REVIEW FIXTURE — DO NOT SEND. Would a discussion of a fictional reporting workflow be useful?',
                             personalization_basis='SYNTHETIC: fabricated evidence, not a business finding.',
                             warnings=[WARNING])
                draft_id = save_outreach_draft(db, oid, 'general_it', 'professional_warm', 'short',
                                              VERSION, draft, commit=False)
                details = dict(synthetic=True, generator=VERSION, warning=WARNING,
                               candidate=candidate, evidence=[evidence], contacts=[contact],
                               opportunity=dict(synthetic=True, hypothesis='SYNTHETIC: explore fictional reporting needs.'),
                               outreach=dict(synthetic=True, status='unapproved', **draft))
                db.execute('''INSERT INTO prospect_reviews
                    (organization_id,preparation_run_id,draft_id,status,created_at,updated_at,notes,details_json)
                    VALUES (?,?,?,'pending-review',?,?,?,?)''',
                    (oid, run, draft_id, now, now, WARNING, json.dumps(details)))
            if db.execute('PRAGMA foreign_key_check').fetchone():
                raise ValueError('Foreign-key verification failed')
            db.commit()
            return dict(report, applied=True, preparation_run_id=run)
        finally:
            if db.in_transaction:
                db.rollback()
