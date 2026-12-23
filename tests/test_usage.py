"""Offline accounting and normal-page regressions using disposable retained runs."""
import json
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from nonprofit_leadgen import daily_outreach as daily, hybrid_research as hybrid
from nonprofit_leadgen import usage
from nonprofit_leadgen.storage import connect
from nonprofit_leadgen.web import create_app
from test_hybrid_research import prospect, CompletionTransport, ExaTransport
from test_daily_outreach import retained, DraftTransport


def snapshot(path):
    with closing(connect(path)) as db:
        rows = {table: list(map(tuple, db.execute('SELECT * FROM ' + table)))
                for table in ('research_runs', 'preparation_runs', 'prospect_reviews', 'outreach_drafts')}
    from pathlib import Path
    files = {str(p): p.read_bytes() for p in Path(str(path) + '.preparation').rglob('*.json')}
    return rows, files


def test_pipeline_totals_steps_reuse_and_read_only(retained, monkeypatch):
    path, oid, run = retained
    rid, = daily.prepare(path, 'business_paid', 1, .10, transport=DraftTransport())
    before = snapshot(path)
    import socket
    monkeypatch.setattr(socket.socket, 'connect', lambda *a: pytest.fail('report attempted network'))
    result = usage.report(path)
    research, email = result['pipelines'].values()
    with closing(connect(path)) as db:
        m = json.loads(db.execute('SELECT metrics_json FROM research_runs').fetchone()[0])
    expected = sum((Decimal(str(c['actual_cost'])) for c in m['calls']), Decimal(0))
    assert research['actual'] == expected
    assert email['actual'] == Decimal('.001')
    assert result['total'] == expected + Decimal('.001')
    assert result['unknown'] == 0
    assert research['share'] + email['share'] == Decimal(100)
    assert research['average'] == expected
    assert email['successes'] == 1
    assert len(research['executions']) == 1  # Reused dossier isn't an email charge.
    assert {s['name'] for s in research['steps']} == {usage.STEPS[0], usage.STEPS[1], usage.STEPS[4]}
    assert sum(s['actual'] for s in research['steps']) == expected
    assert sum(s['requests'] for s in research['steps']) == len(m['calls'])
    app = create_app(path)
    page = app.test_client().get('/usage')
    assert page.status_code == 200
    for text in (b'Usage &amp; Costs', b'Synthetic business', b'Website acquisition', b'/outreach?draft=', b'/reviews2?', b'EST'):
        assert text in page.data
    assert app.test_client().get('/usage?period=invalid').status_code == 400
    assert snapshot(path) == before


def test_historical_artifact_recovery_and_unknown(retained):
    path, oid, run = retained
    baseline = usage.report(path)
    # Simulate lost journals and stored rollup, preserving authoritative artifacts.
    from pathlib import Path
    for p in Path(str(path) + '.preparation').rglob('billing/*.json'):
        p.unlink()
    with closing(connect(path)) as db, db:
        db.execute("UPDATE research_runs SET metrics_json='{}'")
    recovered = usage.report(path)
    assert recovered['total'] == baseline['total']
    assert recovered['unknown'] == 0
    assert len(recovered['pipelines']['research']['steps']) == 3
    # Lost evidence must remain unknown, never a confirmed zero.
    with closing(connect(path)) as db, db:
        db.execute("UPDATE research_runs SET diagnostics_json='{}'")
    missing = usage.report(path)
    assert missing['total'] == 0 and missing['unknown'] == 1


def test_failed_email_unknown_and_reservation_excluded(retained):
    path, _, _ = retained
    daily.prepare(path, 'business_paid', 1, .10, transport=DraftTransport(bad=True))
    result = usage.report(path)
    email = result['pipelines']['email']
    assert email['actual'] == Decimal('.001')
    assert email['successes'] == 0 and email['average'] is None
    assert email['executions'][0]['status'] == 'failed'
    from pathlib import Path
    billing = next(p for p in Path(str(path) + '.preparation').glob('*/billing')
                   if any('draft-' in f.read_text() for f in p.glob('*-settled.json')))
    for p in billing.glob('*-settled.json'):
        p.unlink()
    # Error metrics also retained by the review; remove to model a process death.
    with closing(connect(path)) as db, db:
        row = db.execute('SELECT details_json FROM prospect_reviews').fetchone()
        d = json.loads(row[0]); d.pop('metrics', None)
        db.execute('UPDATE prospect_reviews SET details_json=?', (json.dumps(d),))
    email = usage.report(path)['pipelines']['email']
    assert email['actual'] == 0 and email['unknown'] == 1


def test_estimates_zero_and_empty(prospect):
    path, oid = prospect
    assert usage.report(path)['total'] == 0
    assert create_app(path).test_client().get('/usage').status_code == 200
    run = hybrid.execute(path, oid, 'business_paid', completion_transport=CompletionTransport(), exa_transport=ExaTransport())
    from pathlib import Path
    for p in Path(str(path) + '.preparation').rglob('billing/*.json'):
        p.unlink()
    with closing(connect(path)) as db, db:
        db.execute("UPDATE research_runs SET diagnostics_json='{}', metrics_json=?", (json.dumps(dict(actual_cost=None, cost_kind='estimated', estimated_cost=.02)),))
    result = usage.report(path)
    assert result['total'] == 0 and result['unknown'] == 1
    assert result['pipelines']['research']['estimated'] == Decimal('.02')
    with closing(connect(path)) as db, db:
        db.execute('UPDATE research_runs SET metrics_json=?', (json.dumps(dict(actual_cost=0, cost_kind='actual')),))
    result = usage.report(path)
    assert result['total'] == 0 and result['unknown'] == 0
    assert result['pipelines']['research']['share'] == 0


def test_request_deduplication_and_partial_actuals():
    target = usage.bucket('test')
    usage.accumulate(target, dict(metrics=dict(actual_cost=.001, input_tokens=12)))
    usage.accumulate(target, dict(metrics=dict(cost_kind='estimated', actual_cost=.5, estimated_cost=.7)))
    assert target['actual'] == Decimal('.001') and target['estimated'] == Decimal('.7')
    assert target['unknown'] == 1 and target['input_tokens'] == 12
    assert usage.identity(dict(request_id='a',provider='OpenAI')) == usage.identity(dict(request_id='a',provider=None))
    assert usage.identity(dict(request_id='a',provider='Exa')) != usage.identity(dict(request_id='a',provider='OpenAI'))


@pytest.mark.parametrize('instant,period,hours', [
    ('2026-03-08T16:00:00+00:00','today',23),
    ('2026-11-01T16:00:00+00:00','today',25),
    ('2026-12-23T02:00:00+00:00','7',168),
    ('2026-12-23T02:00:00+00:00','30',720),
])
def test_calendar_boundaries(instant, period, hours):
    start, end = usage.boundaries(period, datetime.fromisoformat(instant))
    assert start.hour == end.hour == 0
    assert (end.astimezone(timezone.utc)-start.astimezone(timezone.utc)).total_seconds() == hours*3600


def test_date_filter_inclusion(retained):
    path, _, _ = retained
    now = datetime.fromisoformat('2026-12-23T02:00:00+00:00')  # Still Dec 22 NY.
    with closing(connect(path)) as db, db:
        db.execute("UPDATE research_runs SET started_at='2026-12-22T05:00:00Z'")
    total = usage.report(path)['total']
    assert usage.report(path, 'today', now)['total'] == total
    with closing(connect(path)) as db, db:
        db.execute("UPDATE research_runs SET started_at='2026-12-23T05:00:00Z'")
    assert usage.report(path, 'today', now)['total'] == 0
    assert usage.report(path, 'all', now)['total'] == total


def test_five_step_reconciliation_from_retained_sources(prospect):
    path, oid = prospect
    class Costs(CompletionTransport):
        def _request(self, *args):
            body, retry = super()._request(*args)
            body['usage']['cost'] = [.00080375, .0004095, .00365575][len(self.calls)-1]
            body['usage']['prompt_tokens_details'] = dict(cached_tokens=8)
            body['usage']['completion_tokens_details'] = dict(reasoning_tokens=5)
            return body, retry
    class AcquisitionCosts(ExaTransport):
        def post(self, url, **kwargs):
            response = super().post(url, **kwargs)
            response.body['costDollars']['total'] = .002 if url.endswith('/contents') else .007
            return response
    hybrid.execute(path, oid, 'business_paid', completion_transport=Costs('insufficient'), exa_transport=AcquisitionCosts())
    result = usage.report(path)
    steps = {step['name']: step for step in result['pipelines']['research']['steps']}
    assert result['total'] == Decimal('.020869')
    for name, expected in zip(usage.STEPS, ['.002', '.00080375', '.0004095', '.014', '.00365575']):
        assert steps[name]['actual'] == Decimal(expected)
        assert steps[name]['share'] == Decimal(expected)*100/Decimal('.020869')
    assert steps[usage.STEPS[3]]['requests'] == 2
    assert steps[usage.STEPS[1]]['cached_input_tokens'] == 8
    assert steps[usage.STEPS[1]]['reasoning_tokens'] == 5
    assert steps[usage.STEPS[1]]['wall_seconds'] > 0


def test_unknown_actual_email_charge(retained):
    path, _, _ = retained
    daily.prepare(path, 'business_paid', 1, .10, transport=DraftTransport(unknown=True))
    email = usage.report(path)['pipelines']['email']
    assert email['unknown'] == 1 and email['actual'] == 0
    assert email['executions'][0]['status'] == 'failed'


def test_corrupt_artifact_is_not_used(retained):
    path, _, _ = retained
    from pathlib import Path
    root = Path(str(path) + '.preparation')
    expected = usage.report(path)['total']
    next(root.glob('*/analysis-output.json')).write_text('{"metrics":{"actual_cost":999}}')
    result = usage.report(path)
    assert result['total'] == expected  # Authoritative journal survives artifact loss.
    assert result['pipelines']['research']['warnings']
    steps = {s['name']: s for s in result['pipelines']['research']['steps']}
    assert usage.STEPS[4] not in steps
    assert steps[usage.STEPS[6]]['actual'] == Decimal('.001')


def test_duplicate_provider_request_across_executions(retained):
    path, oid, run = retained
    with closing(connect(path)) as db, db:
        # Historical duplicate execution rollup with the same retained request ids.
        row = dict(db.execute('SELECT * FROM research_runs WHERE run_id=?', (run,)).fetchone())
        row.pop('run_id')
        row['diagnostics_json'] = '{}'
        row['configuration_json'] = '{}'
        columns = ','.join(row)
        db.execute(f"INSERT INTO research_runs({columns}) VALUES({','.join('?' for _ in row)})", list(row.values()))
    result = usage.report(path)
    research = result['pipelines']['research']
    assert research['actual'] == Decimal('.004')
    assert research['requests'] == 3
    assert len(research['executions']) == 2


def test_distinct_requests_with_identical_inputs_are_not_collapsed(tmp_path):
    root = str(tmp_path / 'state.db')
    execution = dict(pipeline='email', preparation_id=None, metrics=dict(calls=[
        dict(request_id='one', input_sha256='same', actual_cost=.001),
        dict(request_id='two', input_sha256='same', actual_cost=.002)]))
    items, _ = usage.requests_for(root, execution)
    assert len(items) == 2
    assert sum(Decimal(str(i['metrics']['actual_cost'])) for i in items) == Decimal('.003')


def test_partial_historical_rollup_keeps_unattributed_remainder(tmp_path):
    execution = dict(pipeline='research', preparation_id=None,
        row=dict(diagnostics_json='{}'),
        metrics=dict(actual_cost=.02, calls=[dict(request_id='one', actual_cost=.005)]))
    items, warnings = usage.requests_for(tmp_path / 'state.db', execution)
    assert len(items) == 2
    assert sum(Decimal(str(i['metrics']['actual_cost'])) for i in items) == Decimal('.02')
    assert items[1]['step'] == usage.STEPS[6]
    assert warnings


def test_bad_journal_does_not_hide_other_charges(tmp_path):
    directory = tmp_path / 'state.db.preparation' / '1' / 'billing'
    directory.mkdir(parents=True)
    (directory / 'a-settled.json').write_text('broken')
    (directory / 'b-settled.json').write_text(json.dumps(dict(metrics=dict(request_id='b', actual_cost=.01))))
    execution = dict(pipeline='email', preparation_id=1, metrics={})
    items, warnings = usage.requests_for(tmp_path / 'state.db', execution)
    target = usage.bucket('test')
    for item in items:
        usage.accumulate(target, item)
    assert target['actual'] == Decimal('.01')
    assert target['unknown'] == 1 and warnings


def test_journal_path_cannot_escape_artifact_root(tmp_path):
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'charge-settled.json').write_text(json.dumps(dict(metrics=dict(actual_cost=100))))
    directory = tmp_path / 'state.db.preparation' / '1'
    directory.mkdir(parents=True)
    (directory / 'billing').symlink_to(outside, target_is_directory=True)
    execution = dict(pipeline='email', preparation_id=1, metrics={})
    items, warnings = usage.requests_for(tmp_path / 'state.db', execution)
    target = usage.bucket('test')
    for item in items:
        usage.accumulate(target, item)
    assert target['actual'] == 0 and target['unknown'] == 1 and warnings


def test_later_duplicate_receipt_recovers_unknown_original(retained):
    path, _, run = retained
    with closing(connect(path)) as db, db:
        row = dict(db.execute('SELECT * FROM research_runs WHERE run_id=?', (run,)).fetchone())
        metrics = json.loads(row['metrics_json'])
        unknown = json.loads(row['metrics_json'])
        unknown['actual_cost'] = None
        for call in unknown['calls']:
            call['actual_cost'] = None
            call['cost_kind'] = 'unknown'
        db.execute("UPDATE research_runs SET configuration_json='{}',diagnostics_json='{}',metrics_json=?", (json.dumps(unknown),))
        row.pop('run_id')
        row['configuration_json'] = row['diagnostics_json'] = '{}'
        db.execute(f"INSERT INTO research_runs({','.join(row)}) VALUES({','.join('?' for _ in row)})", list(row.values()))
    result = usage.report(path)
    assert result['total'] == Decimal('.004') and result['unknown'] == 0
    executions = result['pipelines']['research']['executions']
    assert executions[0]['actual'] == Decimal('.004')
    assert executions[1]['actual'] == 0
