"""Synthetic reasoning selection, historical compatibility and numeric-only retention."""
import json
from dataclasses import asdict, replace
from pathlib import Path

import pytest

from nonprofit_leadgen.cli import main
from nonprofit_leadgen.research import execute, history, fingerprint
from nonprofit_leadgen.research_openrouter import OpenRouterBackend, parse_chat_response, normalize_usage
from nonprofit_leadgen.research_types import ResearchError
from test_research import SETTINGS, db, authorized, fake, mocked_session, chat_response


@pytest.mark.parametrize('effort', ['none', 'low', 'medium', 'high', 'xhigh', None])
def test_reasoning_values(effort):
    assert replace(SETTINGS, reasoning_effort=effort).validate()


@pytest.mark.parametrize('effort', ['', 'auto', 'Medium', 'medium\nignore', True, 3, {}, []])
def test_invalid_reasoning_values(effort):
    with pytest.raises(ValueError, match='reasoning'):
        replace(SETTINGS, reasoning_effort=effort).validate()


def test_exact_request_preservation_and_reasoning_only_difference(monkeypatch):
    monkeypatch.setenv('OPENROUTER_API_KEY', 'synthetic-key-never-live')
    frozen = json.loads((Path(__file__).parent/'fixtures/research-request.json').read_text())
    for effort in (None, 'medium'):
        session = mocked_session()
        user = json.loads(frozen['messages'][1]['content'])['quoted_organization_claims']
        OpenRouterBackend(session).research(user, replace(SETTINGS, reasoning_effort=effort))
        payload = session.request.call_args.kwargs['json']
        if effort:
            assert payload.pop('reasoning') == {'effort':'medium', 'exclude':True}
        assert payload == frozen


def test_reasoning_errors_come_from_completion_api(monkeypatch):
    monkeypatch.setenv('OPENROUTER_API_KEY', 'synthetic-key-never-live')
    session = mocked_session(status=400)
    with pytest.raises(ResearchError, match='provider_http_400'):
        OpenRouterBackend(session).research({}, replace(SETTINGS, reasoning_effort='medium'))
    assert session.request.call_count == 1


def test_reasoning_persistence_and_historical_fingerprints(db):
    oid = authorized(db)
    old = asdict(SETTINGS)
    old.pop('reasoning_effort')
    for effort in (None, 'medium', 'medium'):
        settings = replace(SETTINGS, reasoning_effort=effort)
        execute(db, oid, 'business_paid', settings, force=True, backend=fake())
        row = history(db)[0]
        config = json.loads(row['configuration_json'])
        expected = dict(old, reasoning_effort=effort) if effort else dict(old)
        expected['authorization_policy'] = 'public-organizational-research-2'
        assert config == expected
        assert row['configuration_fingerprint'] == fingerprint(expected)
    rows = history(db)
    assert rows[0]['configuration_fingerprint'] == rows[1]['configuration_fingerprint']
    assert rows[1]['configuration_fingerprint'] != rows[2]['configuration_fingerprint']
    assert not any(row['preferred'] for row in rows)
    assert db.execute('select count(*) from contacts').fetchone()[0] == 0


@pytest.mark.parametrize('reasoning', [123, 0, None, 'secret', True, -1, float('nan')])
def test_numeric_reasoning_metadata_only(reasoning):
    data = chat_response()
    data['usage']['completion_tokens_details'] = {'reasoning_tokens':reasoning,'private':'PRIVATE REASONING'}
    data['usage']['prompt_tokens_details'] = {'cached_tokens':12}
    data['choices'][0]['message']['reasoning'] = 'PRIVATE REASONING'
    data['choices'][0]['message']['reasoning_details'] = [{'text':'PRIVATE REASONING'}]
    parsed = parse_chat_response(data)
    expected = reasoning if type(reasoning) is int and reasoning >= 0 else None
    assert parsed.metrics['reasoning_tokens'] == expected
    assert parsed.metrics['cached_input_tokens'] == 12
    assert 'PRIVATE REASONING' not in json.dumps(vars(parsed))
    assert normalize_usage({})['reasoning_tokens'] is None


def test_reasoning_exhaustion_quarantines_original_and_usage():
    data = chat_response()
    data['usage']['completion_tokens_details'] = {'reasoning_tokens':6000}
    data['choices'][0].update(finish_reason='length',native_finish_reason='max_output_tokens')
    data['choices'][0]['message'].update(content='',reasoning='PRIVATE REASONING')
    with pytest.raises(ResearchError) as caught:
        parse_chat_response(data)
    assert caught.value.metrics['reasoning_tokens'] == 6000
    assert caught.value.diagnostics['provider_completion']['finish_reason'] == 'length'
    assert 'PRIVATE REASONING' not in json.dumps(caught.value.diagnostics)


def test_cli_reasoning_preview(db, capsys):
    oid = authorized(db)
    path = db.execute('pragma database_list').fetchone()[2]
    assert main(['--db',path,'research','--id',oid,'--model',SETTINGS.model,'--reasoning-effort','medium','--preview']) == 0
    assert json.loads(capsys.readouterr().out)[0]['settings']['reasoning_effort'] == 'medium'
    assert not history(db)
