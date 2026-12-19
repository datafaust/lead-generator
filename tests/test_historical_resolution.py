"""Offline historical dispatch review: synthetic policy and read-only originals."""
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from nonprofit_leadgen import research
from nonprofit_leadgen.research_continuation import cumulative_spend, scope_path, stored_scope
from nonprofit_leadgen.research_diagnostics import revalidate
from nonprofit_leadgen.research_history import billing_evidence
from nonprofit_leadgen.research_identity import digest
from test_historical_accounting import retained_history, RetainedRows, ROOT
from test_research import db, authorized, response
from test_research_diagnostics import run_response
from test_research_completion import setup_batch, backend_sequence, SETTINGS, journal


def review_record(db, row, evidence, pointer):
    return dict(version=1, database=str(scope_path(db)).removesuffix('.continuation-scope.json'),
        scope_sha256=digest(stored_scope(db)), runs={str(row['run_id']): dict(
            row_sha256=digest(dict(row)), disposition='historical_dispatch_only',
            billing_settled=True, billing_basis='TEST ONLY: independent retained response usage checked.',
            systemic_security_review='resolved', unresolved_concerns=[],
            concerns_and_resolution='TEST ONLY: reviewed original failure and all systemic/security concerns.',
            reviewer='Synthetic reviewer (not an actual historical approval)',
            reviewed_at=datetime.now(timezone.utc).isoformat(),
            billing_evidence=dict(path=str(evidence.resolve()),
                sha256=hashlib.sha256(evidence.read_bytes()).hexdigest(), metrics_pointer=pointer))})


def save_review(db, record):
    path = Path(str(scope_path(db)).removesuffix('.continuation-scope.json') + '.historical-resolutions.json')
    path.write_text(json.dumps(record)); path.chmod(0o600)
    return path


def failed_history(db, tmp_path, kind='legacy'):
    data = response(); data['output'][0]['content'][0]['text'] = '{}'
    run = run_response(db, authorized(db), data)['run_id']
    metrics = json.loads(db.execute('SELECT metrics_json FROM research_runs WHERE run_id=?', (run,)).fetchone()[0])
    metrics['retry_count'] = 0  # Synthetic transport omits the real adapter's field.
    db.execute('UPDATE research_runs SET metrics_json=? WHERE run_id=?', (json.dumps(metrics), run))
    if kind == 'legacy':
        db.execute('UPDATE research_runs SET diagnostics_json=NULL WHERE run_id=?', (run,))
    elif kind == 'schema':
        # A settled schema rejection alone no longer needs historical recovery.
        # This fixture retains an independent unresolved systemic concern.
        diagnostic = json.loads(db.execute('SELECT diagnostics_json FROM research_runs WHERE run_id=?', (run,)).fetchone()[0])
        diagnostic['systemic'] = True
        db.execute('UPDATE research_runs SET diagnostics_json=? WHERE run_id=?', (json.dumps(diagnostic), run))
    elif kind == 'exhausted':
        db.execute("UPDATE research_runs SET status='failed',error_code='provider_incomplete' WHERE run_id=?", (run,))
    db.commit()
    row = db.execute('SELECT * FROM research_runs WHERE run_id=?', (run,)).fetchone()
    evidence = tmp_path / 'independent-response-billing.json'
    evidence.write_text(json.dumps({'metrics': json.loads(row['metrics_json'])}))
    record = review_record(db, row, evidence, ['metrics'])
    return row, evidence, record


@pytest.mark.parametrize('kind', ['legacy', 'schema', 'exhausted'])
def test_review_clears_only_historical_hold_and_preserves_rows(db, tmp_path, kind):
    row, _, record = failed_history(db, tmp_path, kind)
    before = list(db.iterdump())
    with pytest.raises(ValueError): cumulative_spend(db)
    save_review(db, record)
    assert cumulative_spend(db) == .03
    assert revalidate(db, row['run_id'])['outcome'] != 'passed'
    for accept in (research.accept_contacts,):
        with pytest.raises(ValueError): accept(db, row['run_id'])
    with pytest.raises(ValueError): research.select_preferred(db, row['organization_id'], row['run_id'])
    assert list(db.iterdump()) == before


@pytest.mark.parametrize('field,value', [
    ('row_sha256', '0'*64), ('billing_settled', False), ('billing_settled', 1),
    ('systemic_security_review', 'unresolved'), ('unresolved_concerns', ['tool caps']),
    ('reviewer', ''), ('billing_basis', ''), ('concerns_and_resolution', ''),
    ('disposition', 'accepted'), ('reviewed_at', '2099-01-01T00:00:00Z'),
    ('reviewed_at', '2000-01-01T00:00:00Z'),
])
def test_incomplete_review_blocks(db, tmp_path, field, value):
    row, _, record = failed_history(db, tmp_path)
    record['runs'][str(row['run_id'])][field] = value
    save_review(db, record)
    with pytest.raises(ValueError): cumulative_spend(db)


@pytest.mark.parametrize('problem', ['database', 'scope', 'version', 'missing_evidence', 'tampered_evidence',
    'symlink', 'oversized', 'malformed', 'duplicate_key', 'unknown_cost', 'overrun', 'pending',
    'configuration', 'retry', 'request_id', 'usage_cost', 'row_usage', 'wrong_pointer'])
def test_review_cannot_waive_accounting_or_file_guards(db, tmp_path, problem):
    row, evidence, record = failed_history(db, tmp_path)
    review = record['runs'][str(row['run_id'])]
    if problem in ('database', 'scope', 'version'):
        record[{'scope':'scope_sha256'}.get(problem, problem)] = 'wrong'
    if problem == 'missing_evidence': evidence.unlink()
    if problem == 'tampered_evidence': evidence.write_text('{}')
    if problem == 'wrong_pointer': review['billing_evidence']['metrics_pointer'] = ['missing']
    if problem in ('request_id', 'usage_cost'):
        payload = json.loads(evidence.read_text())
        if problem == 'request_id': payload['metrics']['request_id'] = 'wrong'
        else: payload['metrics']['usage']['cost'] = .02
        evidence.write_text(json.dumps(payload))
        review['billing_evidence']['sha256'] = hashlib.sha256(evidence.read_bytes()).hexdigest()
    if problem in ('unknown_cost', 'overrun', 'retry'):
        metrics = json.loads(row['metrics_json'])
        metrics.update({'unknown_cost': {'actual_cost': None}, 'overrun': {'actual_cost': .3},
                        'retry': {'retry_count': 1}}[problem])
        db.execute('UPDATE research_runs SET metrics_json=?', (json.dumps(metrics),))
    if problem == 'row_usage':
        metrics = json.loads(row['metrics_json']); metrics['usage']['cost'] = .02
        db.execute('UPDATE research_runs SET metrics_json=?', (json.dumps(metrics),))
    if problem == 'pending': db.execute("UPDATE research_runs SET status='running',completed_at=NULL")
    if problem == 'configuration': db.execute("UPDATE research_runs SET configuration_fingerprint='bad'")
    db.commit()
    # Even a correctly rebound review cannot forgive bad billing.
    if problem in ('unknown_cost', 'overrun', 'retry', 'pending', 'configuration', 'row_usage'):
        review['row_sha256'] = digest(dict(db.execute('SELECT * FROM research_runs').fetchone()))
    path = save_review(db, record)
    if problem == 'symlink':
        moved = path.with_suffix('.moved'); path.rename(moved); path.symlink_to(moved)
    if problem == 'oversized': path.write_text(' '*64_001)
    if problem == 'malformed': path.write_text('{')
    if problem == 'duplicate_key': path.write_text('{"version":1,"version":1}')
    with pytest.raises((ValueError, KeyError, OSError, TypeError)): cumulative_spend(db)


def test_review_allows_new_request_but_not_retry_or_scope_reset(db, tmp_path, monkeypatch):
    ids = setup_batch(db, monkeypatch, 2)
    reports = research.run_batch(db, 'business_paid', SETTINGS, organization_id=ids[0],
        backend=backend_sequence(['unknown']), continue_record_failures=True, accounting_mode='research-only')
    row = db.execute('SELECT * FROM research_runs').fetchone()
    evidence = tmp_path / 'billing.json'; evidence.write_text(json.dumps({'metrics': json.loads(row['metrics_json'])}))
    save_review(db, review_record(db, row, evidence, ['metrics']))
    backend = backend_sequence(['good'])
    reports = research.run_batch(db, 'business_paid', SETTINGS, organization_id=ids[1],
        backend=backend, continue_record_failures=True, accounting_mode='research-only')
    assert reports[0]['status'] == 'completed'
    assert cumulative_spend(db) == .06
    assert len(research.history(db, ids[0])) == 1
    stopped = research.run_batch(db, 'business_paid', SETTINGS, organization_id=ids[1],
        backend=backend, continue_record_failures=True, accounting_mode='shared', billing_directories=[tmp_path])
    assert stopped[0]['status'] == 'safety_stopped'


def test_review_does_not_release_unsettled_semantic_reservation(db, tmp_path):
    _, _, record = failed_history(db, tmp_path)
    save_review(db, record)
    directory = journal(tmp_path / 'semantic')
    assert cumulative_spend(db, directory) == .031
    next(directory.glob('*-settled.json')).unlink()
    with pytest.raises(ValueError, match='unsettled_or_unmatched_semantic_journal'):
        cumulative_spend(db, directory)


@pytest.mark.parametrize('pointer', [[-1], [True], ['metrics']*11, 'metrics', ['metrics', 'usage', {}]])
def test_invalid_evidence_pointer_is_data_not_code(db, tmp_path, pointer):
    row, _, record = failed_history(db, tmp_path)
    record['runs'][str(row['run_id'])]['billing_evidence']['metrics_pointer'] = pointer
    save_review(db, record)
    with pytest.raises(ValueError): cumulative_spend(db)


def test_original_security_signal_needs_explicit_bound_resolution(db, tmp_path):
    row, evidence, _ = failed_history(db, tmp_path, 'schema')
    diagnostic = json.loads(row['diagnostics_json']); diagnostic['security_signal'] = True
    db.execute('UPDATE research_runs SET diagnostics_json=?', (json.dumps(diagnostic),)); db.commit()
    row = db.execute('SELECT * FROM research_runs').fetchone()
    record = review_record(db, row, evidence, ['metrics'])
    review = record['runs'][str(row['run_id'])]
    review.update(systemic_security_review='unresolved', unresolved_concerns=['security signal'])
    save_review(db, record)
    with pytest.raises(ValueError): cumulative_spend(db)
    review.update(systemic_security_review='resolved', unresolved_concerns=[],
                  concerns_and_resolution='TEST ONLY: security signal reviewed and underlying issue resolved.')
    save_review(db, record)
    assert cumulative_spend(db) == .03
    assert revalidate(db, row['run_id'])['outcome'] != 'passed'


@pytest.mark.parametrize('run,path,pointer', [
    (1, 'm3.1a-20261204T171626Z/execution-result.json', ['report', 0, 'metrics']),
    (2, 'm3.1a-20261204T171626Z/run2-execution-result.json', [0, 'metrics']),
    (7, 'm316/result.json', [0, 'metrics']),
])
def test_actual_independent_billing_without_inventing_review(retained_history, run, path, pointer):
    connection, _, _ = retained_history
    row = connection.execute('SELECT * FROM research_runs WHERE run_id=?', (run,)).fetchone()
    evidence = ROOT / path
    before = hashlib.sha256(evidence.read_bytes()).hexdigest()
    billing_evidence(dict(path=str(evidence.resolve()), sha256=before, metrics_pointer=pointer), json.loads(row['metrics_json']))
    # Corroborated billing is not a safety resolution. No real approval is created.
    with pytest.raises(ValueError): cumulative_spend(RetainedRows(connection, [run]))
    assert hashlib.sha256(evidence.read_bytes()).hexdigest() == before


def test_all_actual_history_with_simulated_review_preserves_full_scope(retained_history, monkeypatch):
    """Hypothetical approvals exist only in memory; no real review is asserted."""
    from nonprofit_leadgen import research_history
    connection, prior, evaluation = retained_history
    records = {}
    for run, path, pointer in [
        (1, 'm3.1a-20261204T171626Z/execution-result.json', ['report', 0, 'metrics']),
        (2, 'm3.1a-20261204T171626Z/run2-execution-result.json', [0, 'metrics']),
        (7, 'm316/result.json', [0, 'metrics']),
    ]:
        row = connection.execute('SELECT * FROM research_runs WHERE run_id=?', (run,)).fetchone()
        record = review_record(connection, row, ROOT / path, pointer)
        records.update(record['runs'])
    record['runs'] = records
    original_loader = research_history.local_json
    def simulated_loader(path, limit):
        if str(path).endswith('.historical-resolutions.json'):
            return record, 'test-only'
        return original_loader(path, limit)
    monkeypatch.setattr(research_history, 'local_json', simulated_loader)
    # All thirteen research rows plus all 77 semantic settlements, no exclusions.
    assert cumulative_spend(connection, billing_directories=[prior, evaluation / 'billing']) == pytest.approx(
        .72366025, abs=1e-12)
