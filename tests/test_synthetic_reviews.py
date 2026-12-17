"""Production-table rehearsal on disposable copies, never operational inputs."""
import json
import socket
from contextlib import closing

import pytest

from nonprofit_leadgen import synthetic_reviews as s
from nonprofit_leadgen.cli import main
from nonprofit_leadgen.migrations import backup_database, read_only
from nonprofit_leadgen.storage import connect
from nonprofit_leadgen.qualification import suppress
from test_qualification import add


@pytest.fixture
def cohort(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError('No network allowed')
    monkeypatch.setattr(socket.socket, 'connect', forbidden)
    monkeypatch.setattr(socket, 'create_connection', forbidden)
    source = tmp_path / 'source.db'
    with closing(connect(source)) as db:
        ids = [add(db, name=f'Synthetic business {i}') for i in range(5)]
        db.commit()
    copy = tmp_path / 'rehearsal.db'
    backup_database(source, copy)
    before = source.read_bytes()
    yield copy, ids
    assert source.read_bytes() == before


def snapshot(path):
    with closing(read_only(path)) as db:
        return {r[0]: [tuple(row) for row in db.execute(f'SELECT * FROM "{r[0]}"')]
                for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def test_five_linked_reviews_preserve_existing_data(cohort):
    path, ids = cohort
    before = snapshot(path)
    assert s.prepare(path, ids)['applied'] is False
    assert snapshot(path) == before
    result = s.prepare(path, ids, apply=True)
    assert result['count'] == 5 and result['applied']
    after = snapshot(path)
    for table in before:
        if table not in ('preparation_runs', 'prospect_reviews', 'outreach_drafts'):
            assert after[table] == before[table]
    with closing(read_only(path)) as db:
        rows = db.execute('''SELECT r.*,d.model,d.generated_subject FROM prospect_reviews r
            JOIN outreach_drafts d ON r.draft_id=d.draft_id AND r.organization_id=d.organization_id''').fetchall()
        assert len(rows) == 5
        for row in rows:
            details = json.loads(row['details_json'])
            assert row['status'] == 'pending-review' and row['reviewed_at'] is None
            assert row['research_run_id'] is row['contact_id'] is row['email_contact_id'] is None
            assert details['synthetic'] and details['evidence'][0]['synthetic']
            assert details['contacts'][0]['published_channel_verified'] is False
            assert details['contacts'][0]['email'].endswith('.invalid')
            assert row['model'] == s.VERSION and row['generated_subject'].startswith('SYNTHETIC:')
        assert not db.execute('PRAGMA foreign_key_check').fetchall()
        assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    with pytest.raises(ValueError, match='already exists'):
        s.prepare(path, ids, apply=True)
    assert snapshot(path) == after


@pytest.mark.parametrize('problem', ['missing', 'duplicate', 'four', 'nonbusiness', 'hold', 'schema', 'membership'])
def test_invalid_inputs_leave_no_partial_batch(cohort, problem):
    path, ids = cohort
    with closing(connect(path)) as db:
        if problem == 'missing': ids[-1] = 'missing'
        if problem == 'duplicate': ids[-1] = ids[0]
        if problem == 'four': ids.pop()
        if problem == 'nonbusiness':
            db.execute("UPDATE organizations SET organization_type='nonprofit' WHERE organization_id=?", (ids[-1],))
        if problem == 'membership':
            db.execute('DELETE FROM campaign_memberships WHERE organization_id=?', (ids[-1],))
        if problem == 'hold':
            suppress(db, ids[-1], 'Synthetic operator hold')
        if problem == 'schema': db.execute('PRAGMA user_version=6')
        db.commit()
    before = snapshot(path)
    with pytest.raises(ValueError): s.prepare(path, ids, apply=True)
    assert snapshot(path) == before


def test_transaction_failure_rolls_back_drafts_and_run(cohort):
    path, ids = cohort
    with closing(connect(path)) as db:
        db.execute("CREATE TRIGGER fail_review BEFORE INSERT ON prospect_reviews BEGIN SELECT RAISE(ABORT,'fixture failure'); END")
        db.commit()
    before = snapshot(path)
    import sqlite3
    with pytest.raises(sqlite3.IntegrityError): s.prepare(path, ids, apply=True)
    assert snapshot(path) == before


def test_cli_and_missing_database(cohort, tmp_path, capsys):
    path, ids = cohort
    args = ['--db', str(path), 'prepare-synthetic-reviews']
    for oid in ids: args += ['--id', oid]
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out)['applied'] is False
    assert main([*args, '--apply']) == 0
    assert json.loads(capsys.readouterr().out)['applied'] is True
    import sqlite3
    missing = tmp_path / 'absent.db'
    with pytest.raises(sqlite3.OperationalError): s.prepare(missing, ids, apply=True)
    assert not missing.exists()
