"""Read-only reporting over retained pipeline accounting; never reconciles holds."""
import json
from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo

from .migrations import read_only

NY = ZoneInfo('America/New_York')
STEPS = ('Website acquisition', 'Website sufficiency assessment', 'External search planning',
         'External search execution', 'Dossier generation', 'Personalized draft generation',
         'Other / unattributed')
STAGES = {'assessment-output.json': STEPS[1], 'planner-output.json': STEPS[2],
          'analysis-output.json': STEPS[4]}
TOKENS = ('input_tokens', 'output_tokens', 'cached_input_tokens', 'reasoning_tokens', 'wall_seconds')


def number(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        result = Decimal(str(value))
        return result if result.is_finite() and result >= 0 else None
    except (InvalidOperation, ValueError):
        return None


def unpack(value):
    try:
        result = json.loads(value or '{}')
        return result if isinstance(result, dict) else {}
    except (ValueError, TypeError):
        return {}


def timestamp(value):
    try:
        result = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return result.replace(tzinfo=timezone.utc) if result.tzinfo is None else result
    except (ValueError, TypeError, AttributeError):
        return None


def boundaries(period, now=None):
    local = (now or datetime.now(timezone.utc)).astimezone(NY)
    if period == 'all':
        return None, None
    days = {'today': 1, '7': 7, '30': 30}[period]
    end = local.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    return end - timedelta(days=days), end


def identity(metrics):
    # Exa and OpenRouter have independent request-id namespaces. Model/provider
    # aliases within OpenRouter must not turn a duplicate request into a new charge.
    service = 'exa' if metrics.get('provider') == 'Exa' else 'openrouter'
    identifier = metrics.get('request_id')
    return (service, identifier) if isinstance(identifier, str) and identifier else None


def file_json(path, root):
    if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
        raise ValueError('unsafe accounting path')
    from .research_history import local_json
    value, _ = local_json(path, 1_000_000)
    return value if isinstance(value, dict) else {}


def requests_for(database, execution):
    """Journals first, then DB metrics and integrity-checked artifacts as fallbacks."""
    from .hybrid_reviews import retained_artifact
    from .research_openrouter import normalize_usage

    metrics = execution['metrics'] if isinstance(execution['metrics'], dict) else {}
    candidates, stages, warnings = [], {}, []
    root = Path(str(database) + '.preparation')
    pid = execution['preparation_id']
    directory = root / (str(pid) if type(pid) is int and pid > 0 else 'unavailable') / 'billing'
    journal_found = False

    def journal(path):
        try:
            return file_json(path, root)
        except (OSError, ValueError):
            warnings.append('Billing journal unavailable or invalid')
            return {}

    for path in sorted(directory.glob('*-settled.json')):
        record = journal(path)
        m = record.get('metrics')
        if not isinstance(m, dict):
            warnings.append('Unreadable request metrics')
            m = {}
        intent_path = path.with_name(path.name.replace('-settled', '-reserved'))
        intent = journal(intent_path) if intent_path.exists() else {}
        candidates.append((m, intent, path.stem))
        journal_found = True
    for path in sorted(directory.glob('*-reserved.json')):
        if not path.with_name(path.name.replace('-reserved', '-settled')).exists():
            intent = journal(path)
            candidates.append((dict(input_sha256=intent.get('input_sha256')), intent, path.stem))
            journal_found = True

    calls = metrics.get('calls')
    if isinstance(calls, list):
        candidates.extend((m, {}, 'stored call') for m in calls if isinstance(m, dict))
    elif metrics and not journal_found and execution['pipeline'] == 'email':
        candidates.append((metrics, {}, 'stored metrics'))

    if execution['pipeline'] == 'research':
        manifest = unpack(execution['row']['diagnostics_json']).get('artifacts', {})
        if not isinstance(manifest, dict):
            manifest = {}
            warnings.append('Invalid retained artifact manifest')
        for name in sorted({Path(p).name for p in manifest}):
            if name not in STAGES and not name.startswith(('completion-', 'acquisition-')):
                continue
            try:
                artifact = retained_artifact(database, execution['row'], name)
                if name in STAGES:
                    m = artifact['metrics']
                    if not isinstance(m, dict):
                        raise ValueError('Invalid retained metrics')
                    if identity(m):
                        stages[identity(m)] = STAGES[name]
                elif name.startswith('completion-'):
                    m = normalize_usage(artifact)
                else:
                    cost = artifact.get('costDollars')
                    m = dict(provider='Exa', request_id=artifact.get('requestId'),
                             actual_cost=cost.get('total') if isinstance(cost, dict) else cost,
                             cost_kind='actual')
                if not isinstance(m, dict):
                    raise ValueError('Invalid retained metrics')
                candidates.append((m, {}, name))
            except (OSError, ValueError, KeyError, TypeError):
                warnings.append('Retained usage artifact unavailable or invalid')

    if not candidates and metrics and execution['pipeline'] == 'research':
        candidates.append((metrics, {}, 'stored aggregate'))

    # A fallback without an id may match a journal via its input fingerprint.
    result, seen_ids, seen_inputs = [], {}, {}
    for m, intent, source in candidates:
        key, binding = identity(m), m.get('input_sha256') or intent.get('input_sha256')
        binding = binding if isinstance(binding, str) else None
        prior = seen_ids.get(key) if key else None
        if prior is None and binding:
            match = seen_inputs.get(binding)
            if match is not None and (key is None or identity(result[match]['metrics']) is None):
                prior = match
        if prior is not None:
            old = result[prior]['metrics']
            if (number(old.get('actual_cost')) is not None and number(m.get('actual_cost')) is not None
                    and number(old['actual_cost']) != number(m['actual_cost'])):
                warnings.append('Conflicting retained charges for one request')
            # Recover missing fields without replacing authoritative journal values.
            recovered_actual = (old.get('actual_cost') is None and number(m.get('actual_cost')) is not None
                                and m.get('cost_kind') != 'estimated')
            for field, value in m.items():
                if old.get(field) is None:
                    old[field] = value
            if recovered_actual:
                old['cost_kind'] = 'actual'
            if key:
                seen_ids[key] = prior
            continue
        index = len(result)
        if key:
            seen_ids[key] = index
        if binding:
            seen_inputs[binding] = index
        result.append(dict(metrics=dict(m), intent=intent, source=source))

    # A retained run rollup can establish the remainder when request artifacts
    # are missing. Never add the whole rollup on top of its request records.
    aggregate = number(metrics.get('actual_cost')) if metrics.get('cost_kind') != 'estimated' else None
    if execution['pipeline'] == 'research' and aggregate is not None and result:
        known = sum((number(i['metrics'].get('actual_cost')) or Decimal(0)
                     for i in result if i['metrics'].get('cost_kind') != 'estimated'), Decimal(0))
        # Legacy rollups were summed as binary floats; ignore sub-picodollar drift.
        if aggregate - known > Decimal('1e-12'):
            result.append(dict(metrics=dict(actual_cost=aggregate-known, cost_kind='actual'),
                               intent={}, source='Stored aggregate remainder'))
            warnings.append('Some expenditure has only aggregate attribution; request counts are incomplete')
        elif known - aggregate > Decimal('1e-12'):
            warnings.append('Stored aggregate disagrees with retained request costs')
    if not journal_found and candidates:
        warnings.append('Request journals unavailable; reporting retained metrics and artifacts only')

    for item in result:
        m, intent = item['metrics'], item['intent']
        completion = m.get('provider_completion')
        endpoint = intent.get('endpoint') or (completion.get('endpoint') if isinstance(completion, dict) else None)
        item['step'] = (STEPS[5] if execution['pipeline'] == 'email' else
                        stages.get(identity(m), STEPS[0] if endpoint == 'exa/contents' else
                                   STEPS[3] if endpoint == 'exa/search' else STEPS[6]))
    if not result:
        # Lack of billing evidence is not evidence of a free execution.
        result.append(dict(metrics={}, intent={}, source='No retained usage', step=STEPS[6]))
    return result, warnings


def bucket(name):
    return dict(name=name, actual=Decimal(0), estimated=Decimal(0), unknown=0, requests=0,
                **{field: None for field in TOKENS})


def accumulate(target, item):
    m = item['metrics']
    cost = number(m.get('actual_cost')) if m.get('cost_kind') != 'estimated' else None
    target['requests'] += 1
    if cost is None:
        target['unknown'] += 1
        target['estimated'] += number(m.get('estimated_cost')) or Decimal(0)
    else:
        target['actual'] += cost
    for field in TOKENS:
        value = number(m.get(field))
        if value is not None:
            target[field] = (target[field] or Decimal(0)) + value


def share(value, total):
    return value * 100 / total if total else Decimal(0)


def report(database, period='all', now=None):
    start, end = boundaries(period, now)
    executions = []
    with closing(read_only(database)) as db:
        for row in db.execute('SELECT r.*,o.name FROM research_runs r JOIN organizations o USING(organization_id) ORDER BY r.run_id'):
            config = unpack(row['configuration_json'])
            if not str(row['prompt_version']).startswith('hybrid-research-'):
                continue
            executions.append(dict(pipeline='research', id=row['run_id'], name=row['name'], date=row['started_at'],
                status=row['status'], success=row['status']=='completed', model=row['model'], row=dict(row),
                preparation_id=config.get('preparation_run_id'), metrics=unpack(row['metrics_json'])))
        for row in db.execute('SELECT r.*,o.name FROM prospect_reviews r JOIN organizations o USING(organization_id) ORDER BY r.prospect_review_id'):
            details = unpack(row['details_json'])
            if details.get('generator') != 'daily-outreach-1':
                continue
            executions.append(dict(pipeline='email', id=row['prospect_review_id'], name=row['name'], date=row['created_at'],
                status=details.get('state', 'unknown'), success=bool(row['draft_id']), model=details.get('model'),
                preparation_id=row['preparation_run_id'], metrics=details.get('metrics') or {}))
    pipelines = {key: dict(bucket(label), executions=[], steps={}, successes=0, warnings=[])
                 for key, label in [('research', 'Research & dossier generation'), ('email', 'Personalized email generation')]}
    # Consolidate duplicate request copies before filtering, so a later retained
    # receipt can recover a missing charge on the original execution's date.
    prepared, seen = [], {}
    for execution in executions:
        items, warnings = requests_for(database, execution)
        owned = []
        for item in items:
            key = identity(item['metrics'])
            if key and key in seen:
                original, original_warnings = seen[key]
                old, new = original['metrics'], item['metrics']
                old_cost, new_cost = number(old.get('actual_cost')), number(new.get('actual_cost'))
                if old_cost is not None and new_cost is not None and old_cost != new_cost:
                    message = 'Duplicate request has conflicting charges; earliest execution owns the charge'
                    original_warnings.append(message)
                    warnings.append(message)
                for field, value in new.items():
                    if old.get(field) is None:
                        old[field] = value
                if old_cost is None and new_cost is not None and new.get('cost_kind') != 'estimated':
                    old['cost_kind'] = 'actual'
                continue
            if key:
                seen[key] = item, warnings
            owned.append(item)
        prepared.append((execution, owned, warnings))
    for execution, items, warnings in prepared:
        pipeline = pipelines[execution['pipeline']]
        date = timestamp(execution['date'])
        included = start is None or date is not None and start <= date.astimezone(NY) < end
        summary = bucket(execution['name'])
        summary.update(execution, providers=set(),
                       display_date=date.astimezone(NY).strftime('%Y-%m-%d %H:%M:%S %Z') if date else 'Unknown')
        for item in items:
            if not included:
                continue
            accumulate(summary, item)
            accumulate(pipeline, item)
            step = pipeline['steps'].setdefault(item['step'], bucket(item['step']))
            accumulate(step, item)
            m = item['metrics']
            summary['providers'].add(m['provider'] if isinstance(m.get('provider'), str) else 'Unknown provider')
            if isinstance(m.get('actual_model'), str):
                summary['model'] = m['actual_model']
        if not included:
            continue
        pipeline['executions'].append(summary)
        pipeline['successes'] += int(execution['success'])
        pipeline['warnings'].extend(warnings)
        if date is None:
            pipeline['warnings'].append('Execution has no usable timestamp; included only in all time')
    total = sum((p['actual'] for p in pipelines.values()), Decimal(0))
    for p in pipelines.values():
        p['share'] = share(p['actual'], total)
        p['average'] = p['actual'] / p['successes'] if p['successes'] else None
        p['warnings'] = sorted(set(p['warnings']))
        p['steps'] = sorted(p['steps'].values(), key=lambda s: s['actual'], reverse=True)
        for step in p['steps']:
            step['share'] = share(step['actual'], p['actual'])
    unknown = sum(p['unknown'] for p in pipelines.values())
    return dict(total=total, unknown=unknown, incomplete=bool(unknown or any(p['warnings'] for p in pipelines.values())),
                pipelines=pipelines, period=period)


def register(app):
    from flask import abort, render_template, request

    @app.get('/usage')
    def usage_dashboard():
        period = request.args.get('period', 'all')
        if period not in ('all', 'today', '7', '30'):
            abort(400)
        return render_template('usage.html', **report(app.config['LEAD_DB_PATH'], period))
