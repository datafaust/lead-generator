"""OpenRouter adapter: hosted adaptive research, no client-side fetching/tool loop."""
import json
import math
import os
import re
import time
from datetime import datetime, timezone

import requests

from .research_types import ResearchSettings, ResearchResult, ResearchError
from .research_schema import DOSSIER_SCHEMA, safe_url
from .research_prompts import research_prompt
from .website_check import RESTRICTED_RESEARCH_DOMAINS

API = 'https://openrouter.ai/api/v1'
ROUTING = dict(data_collection='deny', zdr=True)
UNCHARGED_HTTP = {400, 401, 402, 403, 404, 422, 429}
PROVIDER_ERRORS = {'unsupported_parameter', 'model_unavailable', 'no_eligible_provider'}
UNCHARGED_ERRORS = {'provider_http_' + str(n) for n in UNCHARGED_HTTP} | {
    'missing_or_invalid_openrouter_key', 'research_input_limit'}


def uncharged_metrics(code):
    return dict(actual_cost=0, cost_kind='actual', retry_count=0,
                billing_status='uncharged', rejection_code=code)


def uncharged_failure(metrics, code):
    if not isinstance(metrics, dict):
        return False
    clean = {k: value for k, value in metrics.items() if k != 'provider_error'}
    return (code in UNCHARGED_ERRORS and clean == uncharged_metrics(code)
            and ('provider_error' not in metrics or metrics['provider_error'] in PROVIDER_ERRORS))


def provider_error(response):
    """Classify bounded API errors without retaining arbitrary messages or credentials."""
    try:
        raw = bytearray()
        for chunk in response.iter_content(4096):
            raw.extend(chunk)
            if len(raw) > 8192:
                return None
        message = json.loads(raw).get('error', {}).get('message', '')
        if not isinstance(message, str):
            return None
        if re.search(r'unsupported|not supported|unrecognized', message, re.I):
            if re.search(r'parameter|reasoning|tool_choice|max_tokens|max_completion_tokens|response_format', message, re.I):
                return 'unsupported_parameter'
            if re.search(r'model', message, re.I):
                return 'model_unavailable'
        if re.search(r'no (?:available )?(?:endpoints|providers)', message, re.I):
            return 'no_eligible_provider'
    except (ValueError, AttributeError, TypeError, requests.RequestException):
        pass
    return None


def _number(value):
    return value if type(value) in (int,float) and math.isfinite(value) and value >= 0 else None


def normalize_usage(data):
    usage = data.get('usage') or {}
    if not isinstance(usage, dict):
        usage = {}
    tools = usage.get('server_tool_use_details') or usage.get('server_tool_use') or {}
    if not isinstance(tools, dict):
        tools = {}
    cost = _number(usage.get('cost'))
    completion_details = usage.get('output_tokens_details', usage.get('completion_tokens_details'))
    input_details = usage.get('input_tokens_details', usage.get('prompt_tokens_details'))
    return dict(provider=data.get('provider')[:300] if isinstance(data.get('provider'),str) else None,
        actual_model=data.get('model')[:300] if isinstance(data.get('model'),str) else None,
        request_id=data.get('id')[:300] if isinstance(data.get('id'),str) else None,
        input_tokens=_number(usage.get('input_tokens', usage.get('prompt_tokens'))),
        output_tokens=_number(usage.get('output_tokens', usage.get('completion_tokens'))),
        reasoning_tokens=_number(completion_details.get('reasoning_tokens')) if isinstance(completion_details, dict) else None,
        cached_input_tokens=_number(input_details.get('cached_tokens')) if isinstance(input_details, dict) else None,
        search_calls=_number(tools.get('web_search_requests')),
        tool_calls=_number(tools.get('tool_calls_executed')),
        # OpenRouter currently reports no independent fetch counter. Aggregate
        # executed calls include limit/error results; subtraction invents fetches.
        fetch_calls=None,
        actual_cost=cost, estimated_cost=None, cost_kind='actual' if cost is not None else 'unknown',
        # Only numeric usage metadata: never persist arbitrary provider strings/payloads.
        usage={k:v for k,v in usage.items() if _number(v) is not None},
        tool_usage={k:v for k,v in tools.items() if _number(v) is not None})


def estimate_usage(metrics, pricing, settings):
    """Dated rate-based estimate, separate from reported charges. Missing data stays unknown."""
    if metrics['actual_cost'] is not None:
        return
    counts = [metrics.get(k) for k in ('input_tokens','output_tokens','search_calls','fetch_calls')]
    if any(value is None for value in counts):
        return
    try:
        prompt_rate, completion_rate = float(pricing['prompt']), float(pricing['completion'])
    except (KeyError, TypeError, ValueError):
        return
    if not all(math.isfinite(x) and x >= 0 for x in (prompt_rate, completion_rate)):
        return
    inputs, outputs, searches, fetches = counts
    search_rate = {'exa':.007,'parallel':.005,'perplexity':.005}[settings.search_engine]
    fetch_rate = {'exa':.001,'parallel':.001,'openrouter':0}[settings.fetch_engine]
    metrics.update(estimated_cost=inputs*prompt_rate + outputs*completion_rate + searches*search_rate + fetches*fetch_rate,
                   cost_kind='estimated', estimate_basis='endpoint token rates; hosted tool rates checked 2026-12-04; excludes credits/discounts')


def response_outline(data):
    """Bounded envelope metadata only: no tool arguments/results, IDs or headers."""
    output = data.get('output') if isinstance(data, dict) else None
    if not isinstance(output, list):
        return dict(items=[], malformed_output=True, truncated=False)
    def label(value):
        return value[:80] if isinstance(value, str) else None
    items = []
    for index, item in enumerate(output[:100]):
        if not isinstance(item, dict):
            items.append(dict(index=index, malformed=True))
            continue
        content = item.get('content')
        parts = content if isinstance(content, list) else []
        items.append(dict(index=index, type=label(item.get('type')), role=label(item.get('role')),
            status=label(item.get('status')), phase=label(item.get('phase')),
            content=[dict(type=label(p.get('type')),
                          text_bytes=len(p['text'].encode()) if isinstance(p.get('text'), str) else None)
                     for p in parts[:100] if isinstance(p, dict)], content_truncated=len(parts) > 100))
    return dict(items=items, malformed_output=False, truncated=len(output) > 100)


def parse_response(data):
    try:
        result = _parse_response(data)
    except ResearchError as exc:
        if exc.diagnostics is not None:
            exc.diagnostics['response_outline'] = response_outline(data)
        raise
    result.diagnostics['response_outline'] = response_outline(data)
    return result


def _parse_response(data):
    from .research_diagnostics import artifact, issue, parse_original
    metrics = normalize_usage(data) if isinstance(data, dict) else {}
    diagnostic = artifact()
    citations = []
    path = '$'
    try:
        status = data.get('status')
        details = data.get('incomplete_details') or {}
        reason = details.get('reason') if isinstance(details, dict) else None
        diagnostic = artifact(completion_status=status, termination_reason=reason)
        path = 'output'
        messages = [x for x in data.get('output', []) if x.get('type') == 'message' and x.get('role') == 'assistant'
                    and x.get('phase') not in ('commentary', 'analysis')]
        path = 'output.assistant.content'
        parts = messages[-1]['content'] if messages else []
        text = ''.join(p['text'] for p in parts if p.get('type') == 'output_text')
        diagnostic = artifact(text if text else None, completion_status=status, termination_reason=reason)
        path = 'output.assistant.content.annotations'
        for message in messages:
            for part in message.get('content', []):
                for annotation in part.get('annotations', []):
                    if annotation.get('type') != 'url_citation':
                        continue
                    c = annotation.get('url_citation', annotation)
                    if safe_url(c.get('url')):
                        citations.append({'url':c['url'], 'title':str(c.get('title',''))[:500], 'origin':'provider_annotation'})
        diagnostic = artifact(text if text else None, citations=citations,
            completion_status=status, termination_reason=reason)
        if data.get('error') or status != 'completed' or (messages and messages[-1].get('status') not in (None, 'completed')):
            diagnostic.update(stage='provider_completion', errors=[issue('provider_completion', 'incomplete_provider_output', '$', 'Provider output did not complete; inspect completion metadata')])
            raise ResearchError('provider_incomplete', metrics=metrics, diagnostics=diagnostic)
        if any(p.get('type') == 'refusal' for p in parts):
            diagnostic.update(stage='provider_completion', errors=[issue('provider_completion', 'provider_refusal', '$', 'Provider refused structured output')])
            raise ResearchError('invalid_provider_output', metrics=metrics, diagnostics=diagnostic)
        if not text:
            diagnostic.update(stage='structured_output', errors=[issue('structured_output', 'missing_structured_output', '$', 'No assistant structured-output text was returned')])
            raise ResearchError('invalid_provider_output', metrics=metrics, diagnostics=diagnostic)
        try:
            candidate = parse_original(text)
        except (ValueError, RecursionError):
            diagnostic.update(stage='structured_output', errors=[issue('structured_output', 'invalid_json', '$', 'Structured-output text is not valid JSON')])
            raise ResearchError('invalid_provider_output', metrics=metrics, diagnostics=diagnostic) from None
        diagnostic = artifact(text, candidate=candidate, citations=citations,
            completion_status=status, termination_reason=reason)
        return ResearchResult(candidate, diagnostic['citations'], metrics, diagnostic)
    except ResearchError:
        raise
    except (KeyError, TypeError, ValueError, IndexError, AttributeError, RecursionError):
        # Keep normalized annotations already extracted before a later envelope error.
        partial = artifact(citations=citations)
        diagnostic.update(citations=partial['citations'], citations_truncated=partial['citations_truncated'])
        diagnostic.update(stage='provider_response_parsing', errors=[issue('provider_response_parsing', 'invalid_provider_structure', path, 'Provider response envelope has an unexpected structure')])
        raise ResearchError('invalid_provider_output', metrics=metrics, diagnostics=diagnostic) from None


def parse_chat_response(data):
    """Normalize the final Chat choice into the existing bounded output parser."""
    from .research_diagnostics import artifact, issue
    metrics = normalize_usage(data) if isinstance(data, dict) else {}
    try:
        choice = data['choices'][0]
        message = choice['message']
        if message['role'] != 'assistant' or not isinstance(message.get('content'), (str, type(None))):
            raise ValueError()
        finish = choice.get('finish_reason')
        native = choice.get('native_finish_reason')
        metadata = dict(endpoint='chat/completions', finish_reason=finish[:80] if isinstance(finish, str) else None,
                        native_finish_reason=native[:80] if isinstance(native, str) else None)
        parts = [dict(type='output_text', text=message.get('content') or '', annotations=message.get('annotations') or [])]
        if message.get('refusal'):
            parts.append(dict(type='refusal'))
        normalized = dict(data, status='completed' if finish == 'stop' and not message.get('tool_calls') else 'incomplete',
            incomplete_details=dict(reason=finish),
            output=[dict(type='message', role='assistant', content=parts)])
    except (KeyError, TypeError, IndexError, AttributeError, ValueError):
        diagnostic = artifact()
        diagnostic.update(stage='provider_response_parsing', errors=[issue('provider_response_parsing', 'invalid_provider_structure', 'choices[0].message', 'Provider response envelope has an unexpected structure')])
        raise ResearchError('invalid_provider_output', metrics=metrics, diagnostics=diagnostic) from None
    try:
        result = parse_response(normalized)
    except ResearchError as exc:
        exc.diagnostics['provider_completion'] = metadata
        raise
    result.diagnostics['provider_completion'] = metadata
    return result


class OpenRouterBackend:
    def __init__(self, session=None):
        self.session = session or requests.Session()
        self.session.trust_env = False  # Do not forward API credentials via ambient proxies.

    def _request(self, method, path, key, settings, payload=None):
        start = time.monotonic()
        for attempt in range(settings.retries + 1):
            try:
                with self.session.request(method, API + path,
                        headers={'Authorization':'Bearer ' + key, 'Content-Type':'application/json',
                                 'User-Agent':'QTB-OrganizationResearch/1'},
                        json=payload, timeout=(10, settings.timeout), allow_redirects=False, stream=True) as response:
                    # Only explicit rate-limit rejection can be retried. Never retry timeouts/5xx.
                    if response.status_code == 429 and attempt < settings.retries:
                        time.sleep(min(2 ** attempt, 4))
                        continue
                    if response.status_code != 200:
                        code = 'provider_http_' + str(response.status_code)
                        metrics = (uncharged_metrics(code) if method == 'POST'
                                   and response.status_code in UNCHARGED_HTTP and attempt == 0
                                   else {'retry_count':attempt})
                        reason = provider_error(response)
                        if reason:
                            metrics['provider_error'] = reason
                        raise ResearchError(code,
                            uncertain=method == 'POST' and response.status_code >= 500,
                            metrics=metrics)
                    chunks, size = [], 0
                    for chunk in response.iter_content(16384):
                        size += len(chunk)
                        if size > settings.max_response_bytes or time.monotonic() - start > settings.timeout:
                            raise ResearchError('response_limit', uncertain=method == 'POST')
                        chunks.append(chunk)
                    data = json.loads(b''.join(chunks))
                    if not isinstance(data, dict):
                        raise ValueError()
                    return data, attempt
            except ResearchError:
                raise
            except requests.RequestException:
                raise ResearchError('provider_transport_error', uncertain=method == 'POST') from None
            except (ValueError, UnicodeError, RecursionError):
                from .research_diagnostics import artifact, issue
                diagnostic = artifact()
                diagnostic.update(stage='provider_response_parsing', errors=[issue('provider_response_parsing', 'invalid_provider_json', '$', 'HTTP response body is not a JSON object; envelope not retained')])
                raise ResearchError('invalid_provider_json', uncertain=method == 'POST', diagnostics=diagnostic) from None

    def research(self, organization, settings):
        settings.validate()
        from .research import INPUT_FIELDS, STANDING_DESTINATIONS, destinations
        if destinations(settings) != STANDING_DESTINATIONS:
            raise ResearchError('destination_authorization')
        if not isinstance(organization, dict) or set(organization) - set(INPUT_FIELDS):
            raise ResearchError('unapproved_research_fields')
        if any(not isinstance(v, str) or len(v) > (3000 if k == 'description' else 2048)
               for k,v in organization.items()):
            raise ResearchError('invalid_research_fields')
        if organization.get('website') and not safe_url(organization['website']):
            raise ResearchError('unsafe_research_website')
        key = os.environ.get('OPENROUTER_API_KEY', '')
        if not key or not re.fullmatch(r'[A-Za-z0-9_.-]{12,512}', key):
            raise ResearchError('missing_or_invalid_openrouter_key',
                                metrics=uncharged_metrics('missing_or_invalid_openrouter_key'))
        user = json.dumps({'quoted_organization_claims': organization}, ensure_ascii=True)
        if len(user.encode()) > settings.max_input_bytes:
            raise ResearchError('research_input_limit', metrics=uncharged_metrics('research_input_limit'))
        as_of = settings.research_as_of
        if settings.prompt_version in ('organization-research-3', 'organization-research-4', 'organization-research-5') and as_of is None:
            as_of = datetime.now(timezone.utc).date().isoformat()
        prompt = research_prompt(settings.prompt_version, as_of)
        payload = dict(model=settings.model,
            provider=ROUTING.copy(),
            messages=[{'role':'system','content':prompt}, {'role':'user','content':user}],
            tools=[{'type':'openrouter:web_search','parameters':dict(engine=settings.search_engine,
                       max_uses=settings.max_searches, max_results=settings.max_results,
                       max_total_results=settings.max_searches * settings.max_results, search_context_size='low',
                       excluded_domains=list(RESTRICTED_RESEARCH_DOMAINS))},
                   {'type':'openrouter:web_fetch','parameters':dict(engine=settings.fetch_engine,
                       max_uses=settings.max_fetches, max_content_tokens=4000, blocked_domains=list(RESTRICTED_RESEARCH_DOMAINS))}],
            max_tool_calls=settings.max_tool_calls, max_tokens=settings.max_output_tokens,
            response_format=dict(type='json_schema', json_schema=dict(name='organization_dossier_v1', strict=True, schema=DOSSIER_SCHEMA)))
        if settings.reasoning_effort is not None:
            # Exclude private reasoning text without disabling internal reasoning.
            payload['reasoning'] = dict(effort=settings.reasoning_effort, exclude=True)
        data, retries = self._request('POST', '/chat/completions', key, settings, payload)
        try:
            result = parse_chat_response(data)
        except ResearchError as exc:
            exc.metrics['retry_count'] = retries
            raise
        result.metrics['retry_count'] = retries
        return result


def backend_for(name):
    if name != 'openrouter':
        raise ValueError('unsupported research backend')
    return OpenRouterBackend()
