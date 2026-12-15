"""Offline compatibility: synthetic negatives and optional read-only local history.

Retained artifacts stay ignored/local; no live records are copied into fixtures.
The test-only row projection exercises validation, never declares dispatch scope.
"""
import hashlib
import json
import sqlite3
import shutil
from pathlib import Path

import pytest

from nonprofit_leadgen.research_continuation import (
    accounting_scope, cumulative_spend, semantic_spend, stored_scope,
)
from nonprofit_leadgen.research_diagnostics import (
    artifact, completed_chat, validate_retention,
)
from nonprofit_leadgen.research_identity import digest
from nonprofit_leadgen.verification import load_json
from test_completion_remediation import mutate
from test_evidence_verification import target, source
from test_research import db
from test_research_completion import journal
from test_verification_openrouter import client, transport


@pytest.mark.parametrize('native', [None, 'stop', 'completed'])
def test_original_writer_success_labels_reconcile(tmp_path, monkeypatch, native):
    backend = transport(lambda body: body['choices'][0].update(native_finish_reason=native))
    verifier = client(tmp_path, monkeypatch, backend)
    verifier.verify([target()], [source()], '2026-12-05')
    directory = tmp_path / 'billing'
    assert semantic_spend(directory, set(), []) == .001
    final = load_json(next(directory.glob('*-settled.json')))
    assert final['metrics']['provider_completion']['native_finish_reason'] == native
    assert final['stop'] is False and final['diagnostic'] is None


@pytest.mark.parametrize('change', [
    lambda s: s['metrics']['provider_completion'].pop('native_finish_reason'),
    lambda s: s['metrics']['provider_completion'].update(native_finish_reason='unknown'),
    lambda s: s['metrics']['provider_completion'].update(native_finish_reason='max_output_tokens'),
    lambda s: s['metrics']['provider_completion'].update(finish_reason='length'),
    lambda s: s['metrics']['provider_completion'].pop('finish_reason'),
    lambda s: s['metrics']['provider_completion'].update(endpoint='responses'),
    lambda s: s['metrics'].update(provider_completion=None),
    lambda s: s['metrics'].update(actual_cost=None),
    lambda s: s['metrics'].update(actual_cost=.3),
    lambda s: s['metrics'].update(cost_kind='estimated'),
    lambda s: s['metrics'].update(input_sha256='0' * 64),
    lambda s: s['metrics'].update(reservation=.2),
    lambda s: s['metrics'].update(retry_count=1),
    lambda s: s['metrics'].update(retry_count=False),
    lambda s: s['metrics'].update(tool_calls=1),
    lambda s: s['metrics'].update(search_calls=1),
    lambda s: s.update(stop=True),
    lambda s: s.update(diagnostic={'systemic': True}),
    lambda s: s.update(settled_at='2099-01-01T00:00:00Z'),
])
def test_native_completed_does_not_bypass_accounting(db, tmp_path, change):
    directory = journal(tmp_path)
    path = next(directory.glob('*-settled.json'))
    mutate(path, lambda s: s['metrics']['provider_completion'].update(native_finish_reason='completed'))
    assert cumulative_spend(db, directory) == .001
    mutate(path, change)
    with pytest.raises((ValueError, KeyError, TypeError)):
        cumulative_spend(db, directory)


@pytest.mark.parametrize('problem', ['pending', 'unmatched', 'chain', 'duplicate'])
def test_native_completed_keeps_pair_chain_and_duplicate_guards(db, tmp_path, problem):
    directory = journal(tmp_path / 'one')
    settled = next(directory.glob('*-settled.json'))
    mutate(settled, lambda s: s['metrics']['provider_completion'].update(native_finish_reason='completed'))
    directories = [directory]
    if problem == 'pending':
        settled.unlink()
    elif problem == 'unmatched':
        next(directory.glob('*-reserved.json')).unlink()
    elif problem == 'chain':
        mutate(next(directory.glob('*-reserved.json')), lambda r: r.update(spent_before=.01))
    else:
        directories.append(journal(tmp_path / 'two'))
    with pytest.raises(ValueError):
        cumulative_spend(db, billing_directories=directories)


def test_legacy_absence_is_distinct_from_contradictory_chat_metadata():
    retained = artifact('{"synthetic": true}', candidate={'synthetic': True}, completion_status='completed')
    # Original Responses version-1 writer did not emit provider_completion.
    assert 'provider_completion' not in retained
    validate_retention(retained)
    with pytest.raises(ValueError, match='missing_chat_completion_metadata'):
        validate_retention(dict(retained, termination_reason='stop'))
    missing_reason = dict(retained)
    del missing_reason['termination_reason']
    with pytest.raises(ValueError, match='unsafe_or_inconsistent_retention'):
        validate_retention(missing_reason)
    for invalid in (None, {}, [], {'endpoint': 'chat/completions', 'finish_reason': 'stop'}):
        with pytest.raises(ValueError, match='inconsistent_provider_completion'):
            validate_retention(dict(retained, provider_completion=invalid))
    completion = dict(endpoint='chat/completions', finish_reason='stop', native_finish_reason='completed')
    complete = dict(retained, provider_completion=completion, termination_reason='stop')
    validate_retention(complete)
    for change in ({'completion_status': 'incomplete'}, {'output_complete': False},
                   {'security_signal': True}, {'systemic': True}, {'retained_bytes': 0},
                   {'candidate_json': {}}, {'artifact_version': 2},
                   {'termination_reason': None}, {'termination_reason': 'length'}):
        with pytest.raises(ValueError):
            validate_retention(dict(complete, **change))
    for finish in (None, 'length', 'tool_calls', 'unknown'):
        assert not completed_chat(dict(completion, finish_reason=finish))


ROOT = Path(__file__).resolve().parents[1] / 'data' / 'validation'


@pytest.fixture
def retained_history(tmp_path):
    evaluation = ROOT / 'm325-naz'
    prior = ROOT / 'm323' / 'billing'
    database = evaluation / 'isolated.db'
    if not database.exists() or not prior.exists():
        pytest.skip('retained local artifacts are not distributed')
    paths = [database, *evaluation.glob('*.json'), *prior.glob('*.json'),
             *evaluation.joinpath('billing').glob('*.json')]
    def hashes():
        return {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}
    before = hashes()
    # Freeze the compatibility era (Runs 1–13, the original 77 settlements,
    # and the then-empty later journal). Never use mutable dispatch reviews.
    # Only temporary fixture copies are rebased; all evidence/metrics stay exact.
    frozen = tmp_path / 'history'
    frozen.mkdir()
    snapshot = load_json(evaluation / 'accounting-scope-snapshot.json')
    evaluation_copy = frozen / '1-evaluation'
    evaluation_copy.mkdir()
    def relocated(value):
        # The checkout was renamed. Resolve retained inputs locally without
        # rewriting historical path bindings or trusting a different file's hash.
        parts = Path(value).parts
        marker = next(i for i in range(len(parts) - 1) if parts[i:i+2] == ('data', 'validation'))
        relative = Path(*parts[marker+2:])
        assert '..' not in relative.parts
        return ROOT / relative
    directories = {old: str(evaluation_copy / 'billing' if relocated(old).parent == evaluation.resolve() else frozen / f'0-journal-{i}')
                   for i, old in enumerate(snapshot['scope']['directories'])}
    def rebase(value):
        if isinstance(value, str):
            for old, new in directories.items():
                value = value.replace(old, new)
            return value
        if isinstance(value, list):
            return [rebase(v) for v in value]
        if isinstance(value, dict):
            return {rebase(k): rebase(v) for k, v in value.items()}
        return value
    for original, fingerprint in snapshot['journal_snapshots'].items():
        source = relocated(original)
        assert digest(load_json(source)) == fingerprint
        destination = Path(rebase(original))
        destination.parent.mkdir(exist_ok=True)
        shutil.copyfile(source, destination)
    temporary_database = frozen / 'isolated.db'
    with sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True) as original:
        with sqlite3.connect(temporary_database) as copied:
            original.backup(copied)
    with sqlite3.connect(temporary_database) as copied:
        copied.execute('DELETE FROM research_runs WHERE run_id > 13')
        for run, raw in copied.execute('SELECT run_id,configuration_json FROM research_runs').fetchall():
            config = rebase(json.loads(raw))
            copied.execute('UPDATE research_runs SET configuration_json=?, configuration_fingerprint=? WHERE run_id=?',
                           (json.dumps(config), digest(config), run))
    declaration = rebase(snapshot['scope'])
    Path(str(temporary_database) + '.continuation-scope.json').write_text(json.dumps(
        dict(version=1, database=str(temporary_database), scope=declaration)))
    # The expected snapshot is path-rebased only; original content hashes unchanged.
    (frozen / 'accounting-scope-snapshot.json').write_text(json.dumps(rebase(snapshot)))
    shutil.copyfile(frozen / 'accounting-scope-snapshot.json', evaluation_copy / 'accounting-scope-snapshot.json')
    connection = sqlite3.connect(temporary_database.resolve().as_uri() + '?mode=ro', uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute('PRAGMA query_only=ON')
    prior = Path(next(new for old, new in directories.items() if relocated(old) == prior.resolve()))
    evaluation = evaluation_copy

    try:
        yield connection, prior, evaluation
    finally:
        connection.close()
        assert hashes() == before


class RetainedRows:
    """Test-only projection of original rows, with all replay queries read-only.

    This is deliberately not a production accounting scope/exclusion feature.
    """
    def __init__(self, connection, run_ids):
        self.connection, self.run_ids = connection, run_ids

    def execute(self, sql, parameters=()):
        if sql == 'SELECT * FROM research_runs':
            return self.connection.execute(
                'SELECT * FROM research_runs WHERE run_id IN (' + ','.join('?' for _ in self.run_ids) + ')',
                self.run_ids)
        return self.connection.execute(sql, parameters)


def test_all_77_actual_settlements_reconcile_read_only(retained_history):
    connection, prior, evaluation = retained_history
    reservations = list(prior.glob('*-reserved.json'))
    settlements = list(prior.glob('*-settled.json'))
    assert len(reservations) == len(settlements) == 77
    for path in settlements:
        metrics = load_json(path)['metrics']
        assert metrics['provider_completion'] == dict(
            endpoint='chat/completions', finish_reason='stop', native_finish_reason='completed')
        assert metrics['provider'] == 'OpenAI' and metrics['actual_model'] == 'openai/gpt-5-mini'
        assert metrics['usage']['cost'] == metrics['actual_cost']
    seen, intervals = set(), []
    assert semantic_spend(prior, seen, intervals) == pytest.approx(.05605425, abs=1e-12)
    assert len(seen) == len(intervals) == 77
    assert semantic_spend(evaluation / 'billing', seen, intervals) == 0
    # Original scope/snapshot survives compatibility changes without a write.
    declaration = stored_scope(connection)
    current = accounting_scope(connection, declaration['mode'], declaration['directories'], declaration['budget'])
    assert digest(current) == digest(load_json(evaluation / 'accounting-scope-snapshot.json'))
    for first, second in zip(sorted(intervals), sorted(intervals)[1:]):
        assert first[1] <= second[0]


@pytest.mark.parametrize('run_id,cost', [
    (3, .0264308), (4, .04086165), (5, .03795375), (6, .05388065), (8, .0707264),
    (9, .07813730), (10, .07109765), (11, .04364115), (12, .02138195), (13, .03371445),
])
def test_legitimate_actual_research_rows_reconcile(retained_history, run_id, cost):
    connection, _, _ = retained_history
    assert cumulative_spend(RetainedRows(connection, [run_id])) == pytest.approx(cost, abs=1e-12)


def test_actual_missing_and_incomplete_history_remains_blocked(retained_history):
    connection, prior, _ = retained_history
    records = {r['run_id']: r for r in connection.execute('SELECT * FROM research_runs')}
    assert records[1]['diagnostics_json'] is None
    failed = json.loads(records[7]['diagnostics_json'])
    assert failed['provider_completion']['native_finish_reason'] == 'max_output_tokens'
    assert failed['completion_status'] == 'incomplete' and failed['output_text'] is None
    for run_id in (1, 7):
        with pytest.raises(ValueError, match='unsafe_or_inconsistent_retention'):
            cumulative_spend(RetainedRows(connection, [run_id]))
    # Run 2 has legitimate legacy Responses retention but a nonallowlisted schema
    # failure. Compatibility must not turn known billing into continuation approval.
    validate_retention(json.loads(records[2]['diagnostics_json']))
    with pytest.raises(ValueError, match='prior_systemic_or_unknown_failure'):
        cumulative_spend(RetainedRows(connection, [2]))
    with pytest.raises(ValueError, match='unsafe_or_inconsistent_retention'):
        cumulative_spend(connection, billing_directories=[prior])


def test_frozen_cohort_cost_evidence_does_not_rebind_dispatch_scope(retained_history):
    connection, prior, evaluation = retained_history
    original = stored_scope(connection)
    cost = cumulative_spend(RetainedRows(connection, [9, 10, 11, 12, 13]), billing_directories=[prior])
    assert cost == pytest.approx(.30402675, abs=1e-12)
    assert 1.55589250 - cost == pytest.approx(1.25186575, abs=1e-12)
    assert stored_scope(connection) == original
    with pytest.raises(ValueError, match='accounting_scope_changed'):
        accounting_scope(connection, 'research-only', [], original['budget'])
    with pytest.raises(ValueError, match='unsafe_or_inconsistent_retention'):
        cumulative_spend(connection, billing_directories=[prior, evaluation / 'billing'])
