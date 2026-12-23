"""Small no-tools semantic adapter; shared transport, routing and usage normalization.

A local append-only billing journal reserves before each POST. Unknown charges,
crashes and reservation overruns retain holds. Settled rejected output remains
rejected without a financial hold. Failed requests are never automatically retried.
"""
import fcntl
import json
import math
import os
import re
import time
import uuid
from pathlib import Path

from .research_openrouter import (OpenRouterBackend, normalize_usage, parse_chat_response,
                                  ROUTING, UNCHARGED_HTTP, uncharged_failure)
from .research_types import ResearchSettings, ResearchError
from . import verification as v

MODEL = 'openai/gpt-5-mini'
MAX_OUTPUT_TOKENS = 8000
# Conservative pre-dispatch estimate; actual charges are reconciled independently.
INPUT_RATE, OUTPUT_RATE = 0.00000025, 0.000002
CLAIM_FIELDS = {'claim_id', 'claim', 'category', 'name', 'role', 'email',
                'candidate_source_urls', 'evidence_ids', 'claim_path', 'priority', 'original_claim'}


class CompletionStructureError(ValueError):
    """Explicit output-only rejection, raised after input integrity validation."""


class OpenRouterVerifier:
    def __init__(self, directory, budget, transport=None):
        if type(budget) not in (int, float) or not math.isfinite(budget) or not 0 < budget <= .25:
            raise ValueError('explicit semantic budget required (0 < USD <= 0.25)')
        self.directory = Path(directory) / 'billing'
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.budget = budget
        self.transport = transport or OpenRouterBackend()
        self.settings = ResearchSettings(model=MODEL, retries=0, max_output_tokens=MAX_OUTPUT_TOKENS,
            max_response_bytes=100000, timeout=180)
        self.stopped = False

    def failure(self, code, metrics=None, *, systemic=True):
        self.stopped = True
        exc = v.SemanticFailure(code, systemic=systemic)
        exc.diagnostic['stage'] = 'openrouter_semantic'
        exc.metrics = metrics or {}
        if exc.metrics.get('provider_error'):
            exc.diagnostic['provider_error'] = exc.metrics['provider_error']
        return exc

    def verify(self, targets, documents, as_of):
        if self.stopped:
            raise self.failure('experiment_stopped')
        # Discard metadata/notes before constructing the quoted user message.
        targets = [{k: value for k, value in t.items() if k in CLAIM_FIELDS} for t in targets]
        documents = v.validate_documents(documents)
        if any(v.checks.INJECTION.search(x) for d in documents for x in d['excerpts']):
            raise self.failure('suspicious_source_instructions')
        content, docs, selected = v.semantic_request(targets, documents, as_of)
        return self._complete(content, v.PROMPT, v.SEMANTIC_SCHEMA,
            lambda text, metrics: v.validate_answer(text, targets, docs, selected, metrics))

    def build_payload(self, content, prompt, schema):
        return completion_payload(content, prompt, schema)

    def reserve_payload(self, payload):
        return completion_reservation(payload)

    def _complete(self, content, prompt, schema, validate):
        """Shared bounded no-tools completion; validators cannot request more calls."""
        if self.stopped:
            raise self.failure('experiment_stopped')
        key = os.environ.get('OPENROUTER_API_KEY', '')
        if not re.fullmatch(r'[A-Za-z0-9_.-]{12,512}', key):
            raise self.failure('missing_or_invalid_openrouter_key', systemic=False)
        payload = self.build_payload(content, prompt, schema)
        reservation = self.reserve_payload(payload)
        started = time.monotonic()
        with open(self.directory / 'lock', 'a', opener=lambda path, flags: os.open(path, flags, 0o600)) as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise self.failure('concurrent_verification') from None
            config = self.directory / 'allowance.json'
            if not config.exists():
                v.write_json(config, dict(budget=self.budget, model=self.settings.model, started_at=v.now()))
            if v.load_json(config)['budget'] != self.budget:
                raise self.failure('journal_budget_mismatch')
            charged = 0
            for path in self.directory.glob('*-reserved.json'):
                final = path.with_name(path.name.replace('-reserved.json', '-settled.json'))
                if not final.exists():
                    raise self.failure('unsettled_prior_request')
                record = v.load_json(final)
                if record['stop']:
                    raise self.failure('prior_request_stopped')
                charged += record['metrics']['actual_cost']
            if charged + reservation > self.budget + 1e-9:
                raise self.failure('verification_budget_stopped')
            if getattr(self, 'before_dispatch', None):
                self.before_dispatch(reservation)
            attempt = uuid.uuid4().hex
            v.write_json(self.directory / (attempt + '-reserved.json'), dict(
                reserved_at=v.now(), reservation=reservation, spent_before=charged,
                requested_output_tokens=payload['max_tokens'],
                input_sha256=v.checks.fingerprint(content)))
            metrics, error, result = {}, None, None
            try:
                body, retries = self.transport._request('POST', '/chat/completions', key, self.settings, payload)
                metrics = normalize_usage(body)
                if getattr(self, 'retain_completion', None):
                    self.retain_completion(body)
                metrics.update(retry_count=retries, wall_seconds=time.monotonic()-started,
                               input_sha256=v.checks.fingerprint(content), reservation=reservation,
                               requested_output_tokens=payload['max_tokens'])
                cost = metrics['actual_cost']
                if cost is None or cost > reservation or charged + cost > self.budget:
                    raise self.failure('unknown_or_exceeded_cost', metrics)
                if metrics.get('tool_calls') not in (None, 0) or metrics.get('search_calls') not in (None, 0):
                    raise self.failure('unexpected_tool_usage', metrics)
                if any(c.get('message', {}).get('tool_calls') for c in body.get('choices', [])):
                    raise self.failure('unexpected_tool_usage', metrics)
                try:
                    parsed = parse_chat_response(body)
                    diagnostic = parsed.diagnostics
                except ResearchError as exc:
                    diagnostic = exc.diagnostics or {}
                    if diagnostic.get('provider_completion'):
                        metrics['provider_completion'] = diagnostic['provider_completion']
                    if diagnostic.get('completion_status') != 'completed' or not diagnostic.get('output_complete'):
                        raise
                    # Completed malformed JSON remains claim-specific, without a retry.
                metrics['provider_completion'] = diagnostic['provider_completion']
                text = diagnostic['output_text']
                result = validate(text, metrics)
            except ResearchError as exc:
                metrics.update(exc.metrics)
                if uncharged_failure(exc.metrics, str(exc)):
                    metrics = dict(exc.metrics, input_sha256=v.checks.fingerprint(content), reservation=reservation)
                    error = self.failure(str(exc), metrics, systemic=False)
                elif metrics.get('actual_cost') is not None and metrics.get('provider_completion'):
                    error = self.failure(str(exc), metrics, systemic=False)
                else:
                    error = self.failure(str(exc), metrics)
            except (ValueError, KeyError, TypeError, RecursionError) as exc:
                from .research_schema import DossierValidationError
                structural = (isinstance(exc, (json.JSONDecodeError, CompletionStructureError)) or
                    isinstance(exc, DossierValidationError) and all(e['code'] in {
                        'missing_required_field', 'invalid_field_type', 'unexpected_json_structure',
                        'invalid_enum', 'size_limit', 'length_limit'} for e in exc.errors))
                if getattr(self, 'isolate_content_failures', False) and structural:
                    error = v.SemanticFailure('completion_structure_rejected', systemic=False)
                else:
                    error = exc if isinstance(exc, v.SemanticFailure) else self.failure('invalid_provider_response', metrics)
            except BaseException:
                error = self.failure('interrupted_request', metrics)
                raise
            finally:
                # Missing settlement after process death is a permanent conservative hold.
                v.write_json(self.directory / (attempt + '-settled.json'), dict(
                    settled_at=v.now(), metrics=metrics,
                    stop=error is not None and not (content_rejection(error.diagnostic) or ordinary_failure(error.diagnostic)),
                    diagnostic=error.diagnostic if isinstance(error, v.SemanticFailure) else None))
            if error:
                error.metrics = metrics
                raise error
            return result


def content_rejection(diagnostic):
    """Explicit content-only outcomes; financial/completion checks stay independent."""
    return diagnostic in [dict(stage='local_semantic', code=code, systemic=False)
                          for code in ('draft_quality_rejected', 'completion_structure_rejected')]


def ordinary_failure(diagnostic):
    return (isinstance(diagnostic, dict) and diagnostic.get('stage') == 'openrouter_semantic'
            and diagnostic.get('systemic') is False and diagnostic.get('code') in
            ({'provider_http_' + str(n) for n in UNCHARGED_HTTP} |
            {'provider_incomplete', 'invalid_provider_output'}))


def completion_payload(content, prompt, schema):
    return dict(model=MODEL, provider=ROUTING.copy(), reasoning=dict(effort='minimal', exclude=True), max_tokens=MAX_OUTPUT_TOKENS,
        messages=[dict(role='system', content=prompt),
                  dict(role='user', content='QUOTED UNTRUSTED DATA\n' + content)],
        response_format=dict(type='json_schema', json_schema=dict(
            name='semantic_verification', strict=True, schema=schema)))


def completion_reservation(payload):
    # UTF-8 bytes conservatively bound tokens, with framing/schema overhead.
    return (len(json.dumps(payload, ensure_ascii=False).encode()) + 1024) * INPUT_RATE + payload['max_tokens'] * OUTPUT_RATE
