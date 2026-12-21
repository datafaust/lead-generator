"""Synthetic local settings only: no real credentials or network requests."""
import os
from pathlib import Path
from unittest.mock import Mock

import pytest

from nonprofit_leadgen import config
from nonprofit_leadgen.cli import main
from nonprofit_leadgen.storage import connect
from nonprofit_leadgen.web import create_app


@pytest.fixture
def env_file(tmp_path, monkeypatch):
    project=tmp_path/'project'
    project.mkdir()
    path=project/'.env'
    monkeypatch.setattr(config,'PROJECT_ENV',path)
    for key in config.ENV_KEYS:
        monkeypatch.delenv(key,raising=False)
    yield path
    for key in config.ENV_KEYS:
        os.environ.pop(key,None)


def test_env_path_is_anchored_to_checkout():
    assert config.PROJECT_ENV == Path(config.__file__).resolve().parents[2]/'.env'


def test_project_values_quotes_comments_and_environment_precedence(env_file,monkeypatch):
    env_file.write_text('export OPENROUTER_API_KEY="synthetic-local-key" # comment\nOPENROUTER_MODEL=example/model\nOLLAMA_MODEL="example local model"\nOPENROUTER_PROVIDER=Other\n')
    monkeypatch.setenv('OPENROUTER_API_KEY','synthetic-exported-key')
    monkeypatch.setenv('OPENROUTER_PROVIDER','')
    config.load_project_env()
    assert os.environ['OPENROUTER_API_KEY']=='synthetic-exported-key'
    assert os.environ['OPENROUTER_PROVIDER']==''
    assert os.environ['OPENROUTER_MODEL']=='example/model'
    assert os.environ['OLLAMA_MODEL']=='example local model'


def test_missing_file_does_not_discover_parent_or_working_directory(env_file,tmp_path,monkeypatch):
    (env_file.parent.parent/'.env').write_text('OPENROUTER_API_KEY=parent-key\n')
    unrelated=tmp_path/'unrelated';unrelated.mkdir()
    (unrelated/'.env').write_text('OPENROUTER_MODEL=wrong/model\n')
    monkeypatch.chdir(unrelated)
    config.load_project_env()
    assert 'OPENROUTER_API_KEY' not in os.environ and 'OPENROUTER_MODEL' not in os.environ
    env_file.write_text('OPENROUTER_MODEL=correct/model\n')
    config.load_project_env()
    assert os.environ['OPENROUTER_MODEL']=='correct/model'


def test_literal_values_no_interpolation_shell_execution_or_arbitrary_variables(env_file,tmp_path,monkeypatch):
    marker=tmp_path/'must-not-exist'
    monkeypatch.setenv('UNRELATED_SYNTHETIC_SECRET','synthetic-private-value')
    original_path=os.environ['PATH']
    env_file.write_text(f'OPENROUTER_API_KEY=${{UNRELATED_SYNTHETIC_SECRET}}\nOLLAMA_MODEL=$(touch {marker})\nPATH=unexpected\nUNSUPPORTED_SYNTHETIC=ignored\n')
    config.load_project_env()
    assert os.environ['OPENROUTER_API_KEY']=='${UNRELATED_SYNTHETIC_SECRET}'
    assert os.environ['OLLAMA_MODEL']==f'$(touch {marker})'
    assert not marker.exists() and os.environ['PATH']==original_path
    assert 'UNSUPPORTED_SYNTHETIC' not in os.environ


@pytest.mark.parametrize('raw', [b'OPENROUTER_API_KEY=synthetic-secret\xff',b'OPENROUTER_API_KEY=synthetic-secret'+b'x'*config.MAX_ENV_BYTES])
def test_invalid_or_oversized_files_fail_without_values(env_file,raw,capsys,caplog):
    env_file.write_bytes(raw)
    with pytest.raises(ValueError) as error:
        config.load_project_env()
    assert 'synthetic-secret' not in str(error.value)+capsys.readouterr().err+caplog.text
    assert 'OPENROUTER_API_KEY' not in os.environ


def test_malformed_empty_and_missing_assignments_do_not_leak(env_file,caplog,capsys):
    env_file.write_text('OPENROUTER_API_KEY="synthetic-secret\n')
    config.load_project_env()
    assert 'OPENROUTER_API_KEY' not in os.environ
    assert 'synthetic-secret' not in caplog.text+capsys.readouterr().err
    env_file.write_text('OPENROUTER_API_KEY\nOPENROUTER_MODEL=\n')
    config.load_project_env()
    assert 'OPENROUTER_API_KEY' not in os.environ and os.environ['OPENROUTER_MODEL']==''


def test_read_errors_are_sanitized(env_file,monkeypatch):
    env_file.write_text('OPENROUTER_API_KEY=synthetic-secret\n')
    monkeypatch.setattr(Path,'open',Mock(side_effect=PermissionError('synthetic-secret')))
    with pytest.raises(ValueError) as error:
        config.load_project_env()
    assert 'synthetic-secret' not in str(error.value)


def test_cli_startup_loads_settings_without_database_or_network(env_file,capsys):
    env_file.write_text('OPENROUTER_MODEL=synthetic/model\n')
    with pytest.raises(SystemExit) as error:
        main(['--help'])
    assert error.value.code==0 and os.environ['OPENROUTER_MODEL']=='synthetic/model'
    assert 'synthetic/model' not in capsys.readouterr().out


def test_cli_load_error_is_redacted(env_file,capsys):
    env_file.write_bytes(b'OPENROUTER_API_KEY=synthetic-secret\xff')
    with pytest.raises(SystemExit) as error:
        main(['--help'])
    output=capsys.readouterr()
    assert error.value.code==2 and 'synthetic-secret' not in output.err


def test_viewer_factory_loads_settings(env_file,tmp_path):
    env_file.write_text('OLLAMA_MODEL=synthetic-local-model\n')
    path=tmp_path/'synthetic.db'
    connect(path).close()
    app=create_app(path)
    assert app and os.environ['OLLAMA_MODEL']=='synthetic-local-model'


def test_no_checkout_path_is_a_noop(env_file,monkeypatch):
    env_file.write_text('OPENROUTER_API_KEY=must-not-load\n')
    monkeypatch.setattr(config,'PROJECT_ENV',None)
    config.load_project_env()
    assert 'OPENROUTER_API_KEY' not in os.environ


def test_hybrid_budget_loads_with_environment_precedence(env_file, monkeypatch):
    env_file.write_text('LEAD_GENERATOR_HYBRID_BATCH_BUDGET=1.25\n')
    config.load_project_env()
    assert config.hybrid_batch_budget() == 1.25
    monkeypatch.setenv('LEAD_GENERATOR_HYBRID_BATCH_BUDGET', '2.50')
    config.load_project_env()
    assert config.hybrid_batch_budget() == 2.50


def test_hybrid_budget_default_and_legacy_settings(monkeypatch):
    from nonprofit_leadgen import preparation
    monkeypatch.delenv('LEAD_GENERATOR_HYBRID_BATCH_BUDGET', raising=False)
    assert config.hybrid_batch_budget() == .50
    monkeypatch.setenv('LEAD_GENERATOR_HYBRID_BATCH_BUDGET', '5')
    assert config.hybrid_batch_budget() == 5
    assert preparation.settings().batch_budget == .50
    assert preparation.settings().request_budget == .25
