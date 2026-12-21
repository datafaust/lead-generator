"""Bounded direct Exa acquisition using the existing reservation journal contract."""
import fcntl
import json
import os
import re
import time
import uuid

import requests

from . import verification as v
from .research import encoded, fingerprint
from .research_continuation import known_cost
from .research_schema import safe_url
from .website_check import research_source_restricted


def exa_metrics_valid(metrics, completion, intent):
    return (isinstance(completion, dict) and completion.get('endpoint') in ('exa/contents', 'exa/search')
            and completion.get('status') == 'completed'
            and intent.get('provider') == 'Exa' and intent.get('endpoint') == completion['endpoint']
            and metrics.get('provider') == 'Exa'
            and type(metrics.get('search_calls')) is int
            and metrics['search_calls'] == int(completion['endpoint'] == 'exa/search')
            and metrics.get('tool_calls') == 0)


class ExaClient:
    def __init__(self, journal, transport=None):
        self.journal = journal
        self.transport = transport or requests.Session()
        if transport is None:
            self.transport.trust_env = False

    def call(self, endpoint, payload):
        if endpoint not in ('contents', 'search'):
            raise ValueError('invalid_exa_endpoint')
        if endpoint == 'contents' and any(not safe_url(u) or research_source_restricted(u) for u in payload['urls']):
            raise ValueError('unsafe_exa_url')
        key = os.environ.get('EXA_API_KEY', '')
        if not re.fullmatch(r'[A-Za-z0-9_.-]{12,512}', key):
            raise ValueError('missing_or_invalid_exa_key')
        client = self.journal
        if client.stopped:
            raise client.failure('experiment_stopped')
        reservation = .05
        started = time.monotonic()
        with open(client.directory / 'lock', 'a', opener=lambda p, f: os.open(p, f, 0o600)) as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            allowance = v.load_json(client.directory / 'allowance.json')['budget']
            spent = 0
            for prior in client.directory.glob('*-reserved.json'):
                settled = prior.with_name(prior.name.replace('-reserved', '-settled'))
                if not settled.exists():
                    raise client.failure('unsettled_prior_request')
                final = v.load_json(settled)
                if final['stop'] or not known_cost(final['metrics'].get('actual_cost')):
                    raise client.failure('prior_request_stopped')
                spent += final['metrics']['actual_cost']
            if allowance != client.budget or spent + reservation > allowance + 1e-9:
                raise client.failure('verification_budget_stopped')
            client.before_dispatch(reservation)
            attempt = uuid.uuid4().hex
            binding = fingerprint(payload)
            v.write_json(client.directory / (attempt + '-reserved.json'), dict(
                reserved_at=v.now(), reservation=reservation, spent_before=spent, input_sha256=binding,
                provider='Exa', endpoint='exa/' + endpoint))
            metrics = dict(actual_cost=None, cost_kind='unknown', retry_count=0, provider='Exa',
                reservation=reservation, input_sha256=binding, tool_calls=0, search_calls=int(endpoint == 'search'))
            error = None
            try:
                with self.transport.post('https://api.exa.ai/' + endpoint, json=payload,
                        headers={'x-api-key': key, 'Content-Type': 'application/json'},
                        timeout=(10, 180), allow_redirects=False, stream=True) as response:
                    if response.status_code != 200:
                        raise ValueError('exa_http_failure_unknown_charge')
                    chunks, size = [], 0
                    for chunk in response.iter_content(65536):
                        size += len(chunk)
                        if size > 1_000_000 or time.monotonic()-started > 180:
                            raise ValueError('exa_response_too_large')
                        chunks.append(chunk)
                    body = json.loads(b''.join(chunks))
                cost = body.get('costDollars')
                cost = cost.get('total') if isinstance(cost, dict) else cost
                metrics.update(actual_cost=cost, cost_kind='actual' if known_cost(cost) else 'unknown',
                    request_id=body.get('requestId'), wall_seconds=time.monotonic()-started,
                    provider_completion=dict(endpoint='exa/' + endpoint, status='completed'))
                # Snapshot paid response before interpreting content; bounded by transport.
                if getattr(client, 'retain_acquisition', None):
                    client.retain_acquisition(body)
                else:
                    v.write_json(client.directory.parent / (attempt + '-exa.json'), body)
                if (not known_cost(cost) or cost > reservation or spent + cost > allowance
                        or not isinstance(metrics['request_id'], str) or not metrics['request_id']):
                    raise ValueError('exa_unknown_or_exceeded_charge')
                if not isinstance(body.get('results'), list):
                    raise ValueError('exa_invalid_results')
                return body, metrics
            except BaseException:
                error = client.failure('exa_execution_failed', metrics)
                raise error from None
            finally:
                metrics['wall_seconds'] = time.monotonic()-started
                v.write_json(client.directory / (attempt + '-settled.json'), dict(
                    settled_at=v.now(), metrics=metrics, stop=error is not None,
                    diagnostic=error.diagnostic if error else None))
