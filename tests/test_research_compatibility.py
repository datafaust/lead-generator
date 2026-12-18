"""Synthetic request/envelope regression fixtures; no live service or lead data."""
import json
from pathlib import Path

import pytest

from nonprofit_leadgen.research_openrouter import OpenRouterBackend, parse_response, response_outline
from nonprofit_leadgen.research_schema import DOSSIER_SCHEMA
from nonprofit_leadgen.research_types import ResearchError
from test_research import SETTINGS, response, mocked_session


def test_serialized_request_preserves_strict_schema_and_tool_limits(monkeypatch):
    monkeypatch.setenv('OPENROUTER_API_KEY', 'synthetic-key-never-live')
    session = mocked_session()
    OpenRouterBackend(session).research({'name': 'Synthetic organization'}, SETTINGS)
    call = session.request.call_args
    # Exercise requests' real JSON serialization, rather than checking Python objects alone.
    import requests
    prepared = requests.Request('POST', call.args[1], json=call.kwargs['json']).prepare()
    actual = json.loads(prepared.body)
    fixture = json.loads((Path(__file__).parent/'fixtures/research-request.json').read_text())
    assert actual == fixture
    fmt = actual['response_format']['json_schema']
    assert fmt == dict(name='organization_dossier_v1', strict=True, schema=DOSSIER_SCHEMA)
    assert set(fmt['schema']['required']) == set(DOSSIER_SCHEMA['properties'])
    assert actual['provider'] == dict(data_collection='deny', zdr=True)
    assert actual['tools'][0]['parameters']['max_uses'] == 3
    assert actual['tools'][1]['parameters']['max_uses'] == 6
    assert actual['max_tool_calls'] == 9
    assert call.kwargs['timeout'] == (10, 180)
    assert not call.kwargs['allow_redirects']


def test_schema_uses_closed_required_objects_and_supported_keywords():
    def walk(schema):
        assert set(schema) <= {'type', 'properties', 'required', 'additionalProperties', 'items', 'maxItems', 'maxLength', 'enum'}
        if schema['type'] == 'object':
            assert schema['additionalProperties'] is False
            assert set(schema['required']) == set(schema['properties'])
            for child in schema['properties'].values(): walk(child)
        elif schema['type'] == 'array': walk(schema['items'])
    walk(DOSSIER_SCHEMA)


def test_output_outline_excludes_unrestricted_content():
    data = response()
    data['output'].insert(0, dict(type='openrouter:web_search', arguments='secret', result='private body', status='completed'))
    data['Authorization'] = 'secret'
    outline = response_outline(data)
    assert outline['items'][0]['type'] == 'openrouter:web_search'
    assert outline['items'][1]['content'][0]['text_bytes'] > 0
    assert 'secret' not in json.dumps(outline) and 'private body' not in json.dumps(outline)
    assert parse_response(data).diagnostics['response_outline'] == outline


def test_output_outline_bounds_and_malformed_items():
    data = dict(output=[None, dict(type='x'*1000, content=[dict(type='output_text', text='x')]*150)]*60)
    outline = response_outline(data)
    assert outline['truncated'] and len(outline['items']) == 100
    assert len(outline['items'][1]['type']) == 80
    assert outline['items'][1]['content_truncated']
    assert response_outline(dict(output=None))['malformed_output']


def test_last_assistant_text_parts_excludes_intermediate_tool_results():
    data = response()
    final = data['output'][0]
    text = final['content'][0]['text']
    final['content'] = [dict(type='output_text', text=text[:50]), dict(type='output_text', text=text[50:])]
    data['output'] = [dict(type='message', role='assistant', content=[dict(type='output_text', text='Searching now')]),
                      dict(type='openrouter:web_search', output='not the answer'), final]
    assert parse_response(data).dossier['schema_version'] == 1


def test_evidence_id_prompt_clarifies_existing_semantic_rule():
    from nonprofit_leadgen.research_schema import PROMPT, PROMPT_VERSION
    assert PROMPT_VERSION == 'organization-research-2'
    assert 'never use URLs as IDs' in PROMPT
    assert 'letters, digits, underscores or hyphens' in PROMPT


def test_chat_completion_metadata_and_annotations():
    from nonprofit_leadgen.research_openrouter import parse_chat_response
    from test_research import chat_response
    data = chat_response()
    parsed = parse_chat_response(data)
    assert parsed.dossier['schema_version'] == 1 and parsed.citations
    assert parsed.diagnostics['provider_completion'] == dict(endpoint='chat/completions', finish_reason='stop', native_finish_reason='stop')
    assert parsed.metrics['provider'] == 'OpenAI'
    assert parsed.metrics['fetch_calls'] is None


@pytest.mark.parametrize('finish', ['length', 'tool_calls', 'content_filter', None])
def test_chat_incomplete_output_quarantined_with_usage(finish):
    from nonprofit_leadgen.research_openrouter import parse_chat_response
    from test_research import chat_response
    data = chat_response()
    data['choices'][0]['finish_reason'] = finish
    with pytest.raises(ResearchError) as caught:
        parse_chat_response(data)
    assert caught.value.metrics['actual_cost'] == .03
    assert caught.value.diagnostics['output_complete']
    assert caught.value.diagnostics['provider_completion']['finish_reason'] == finish
    assert str(caught.value) == 'provider_incomplete'


@pytest.mark.parametrize('change', ['missing', 'null', 'wrong_role', 'refusal', 'tool_calls', 'invalid_json'])
def test_chat_malformed_refusal_and_unfinished_tools(change):
    from nonprofit_leadgen.research_openrouter import parse_chat_response
    from test_research import chat_response
    data = chat_response()
    if change == 'missing': data['choices'] = []
    if change == 'null': data['choices'][0]['message']['content'] = None
    if change == 'wrong_role': data['choices'][0]['message']['role'] = 'tool'
    if change == 'refusal': data['choices'][0]['message']['refusal'] = 'Private refusal content excluded'
    if change == 'tool_calls': data['choices'][0]['message']['tool_calls'] = [dict(arguments='secret')]
    if change == 'invalid_json': data['choices'][0]['message']['content'] = 'not JSON'
    with pytest.raises(ResearchError) as caught:
        parse_chat_response(data)
    assert 'Private refusal content excluded' not in json.dumps(caught.value.diagnostics)
    assert 'secret' not in json.dumps(caught.value.diagnostics)
    assert caught.value.metrics['actual_cost'] == .03
    if change == 'refusal':
        assert caught.value.diagnostics['errors'][0]['code'] == 'provider_refusal'


def test_responses_rejects_explicit_incomplete_message_and_ignores_commentary():
    data = response()
    data['output'].append(dict(type='message',role='assistant',phase='commentary',content=[dict(type='output_text',text='intermediate')]))
    assert parse_response(data).dossier['schema_version'] == 1
    data['output'].pop()
    data['output'][0]['status'] = 'incomplete'
    with pytest.raises(ResearchError, match='provider_incomplete'):
        parse_response(data)


def test_query_counter_is_not_independent_fetch_count():
    from nonprofit_leadgen.research_openrouter import normalize_usage, estimate_usage
    data = response()
    data['usage']['cost'] = None
    data['usage']['server_tool_use_details'] = dict(web_search_requests=5, tool_calls_executed=5)
    metrics = normalize_usage(data)
    assert metrics['search_calls'] == 5 and metrics['tool_calls'] == 5
    assert metrics['fetch_calls'] is None  # Not zero; counters overlap, including error results.
    estimate_usage(metrics, dict(prompt='0.0000004', completion='0.0000016'), SETTINGS)
    assert metrics['actual_cost'] is None and metrics['estimated_cost'] is None
