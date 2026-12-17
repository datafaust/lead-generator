"""Synthetic production boundaries; no local credentials or external requests."""
import os
import sqlite3

import pytest

from nonprofit_leadgen.config import allowed_hosts, load_project_env
from nonprofit_leadgen.storage import connect
from nonprofit_leadgen.web import create_app
from nonprofit_leadgen.wsgi import REQUIRED_TABLES, application
from test_web import app
from test_prospect_review import workspace


def test_explicit_environment_is_literal_allowlisted_and_required(tmp_path, monkeypatch):
    path = tmp_path / 'app.env'
    path.write_text('LEAD_GENERATOR_ALLOWED_HOSTS=serve.example.test\nLEAD_GENERATOR_OLLAMA_ENABLED=false\nPATH=untrusted\n')
    monkeypatch.setenv('LEAD_GENERATOR_ENV_FILE', str(path))
    monkeypatch.delenv('LEAD_GENERATOR_ALLOWED_HOSTS', raising=False)
    monkeypatch.delenv('LEAD_GENERATOR_OLLAMA_ENABLED', raising=False)
    load_project_env()
    assert allowed_hosts()[-1] == 'serve.example.test'
    assert os.environ['PATH'] != 'untrusted'
    path.unlink()
    with pytest.raises(ValueError, match='Cannot load environment file'):
        load_project_env()


@pytest.mark.parametrize('host', ['.example.test', '*.example.test', 'https://example.test',
                                  'example.test:8443', 'example.test/path', 'bad\nname', '-bad.test'])
def test_reject_host_wildcards_urls_and_ports(host, monkeypatch):
    monkeypatch.setenv('LEAD_GENERATOR_ALLOWED_HOSTS', host)
    with pytest.raises(ValueError):
        allowed_hosts()


def test_wsgi_without_inference_and_fail_closed_configuration(tmp_path, monkeypatch):
    path = tmp_path / 'database.db'
    connect(path).close()
    monkeypatch.setenv('LEAD_GENERATOR_DB', str(path))
    monkeypatch.setenv('LEAD_GENERATOR_OLLAMA_ENABLED', 'false')
    monkeypatch.setattr('nonprofit_leadgen.web.list_installed_models', lambda: pytest.fail('Ollama contacted'))
    web = application()
    assert not web.config['OLLAMA_ENABLED']
    assert web.test_client().get('/readyz').json == dict(status='ready', schema=7)
    monkeypatch.setenv('LEAD_GENERATOR_OLLAMA_ENABLED', 'maybe')
    with pytest.raises(ValueError):
        application()
    monkeypatch.setenv('LEAD_GENERATOR_DB', str(tmp_path / 'absent.db'))
    with pytest.raises(FileNotFoundError):
        application()
    assert not (tmp_path / 'absent.db').exists()


def test_no_ollama_discovery_or_generation(app, monkeypatch):
    app.config['OLLAMA_ENABLED'] = False
    monkeypatch.setattr('nonprofit_leadgen.web.list_installed_models', lambda: pytest.fail('Ollama contacted'))
    client = app.test_client()
    assert b'Local draft generation is disabled' in client.get('/leads/lead-0').data
    assert client.post('/leads/lead-0/drafts', data={'csrf_token': app.config['DRAFT_CSRF_TOKEN']}).status_code == 403


@pytest.mark.parametrize('failure', ['missing', 'empty', 'unrelated', 'corrupt', 'corrupt_page',
                                      'older_schema', 'newer_schema', 'unrelated_schema6',
                                      *sorted(REQUIRED_TABLES)])
@pytest.mark.parametrize('review', [False, True])
def test_wsgi_rejects_invalid_state_before_application_helpers(tmp_path, monkeypatch, failure, review):
    path = tmp_path / ('review.db' if review else 'database.db')
    if failure == 'empty':
        path.touch()
    elif failure == 'corrupt':
        path.write_bytes(b'not a SQLite database')
    elif failure in ('unrelated', 'unrelated_schema6'):
        with sqlite3.connect(path) as db:
            db.execute('CREATE TABLE unrelated(value TEXT)')
            if failure == 'unrelated_schema6':
                db.execute('PRAGMA user_version=6')
    elif failure != 'missing':
        connect(path).close()
        with sqlite3.connect(path) as db:
            if failure in ('older_schema', 'newer_schema'):
                db.execute('PRAGMA user_version=' + ('2' if failure == 'older_schema' else '8'))
            elif failure == 'corrupt_page':
                page = db.execute("SELECT rootpage FROM sqlite_master WHERE name='organizations'").fetchone()[0]
                page_size = db.execute('PRAGMA page_size').fetchone()[0]
            else:
                # Constants, never untrusted input. Views must not satisfy table checks.
                db.execute(f'DROP TABLE {failure}')
                db.execute(f'CREATE VIEW {failure} AS SELECT 1 AS placeholder')
        if failure == 'corrupt_page':
            # Keep the SQLite header, schema version and table catalog readable.
            with path.open('r+b') as stream:
                stream.seek((page - 1) * page_size)
                stream.write(b'\x00')
    monkeypatch.setenv('LEAD_GENERATOR_DB', str(path))
    monkeypatch.setenv('LEAD_GENERATOR_OLLAMA_ENABLED', 'false')
    if review:
        monkeypatch.setenv('LEAD_GENERATOR_REVIEW_DIRECTORY', str(tmp_path))
    else:
        monkeypatch.delenv('LEAD_GENERATOR_REVIEW_DIRECTORY', raising=False)
    monkeypatch.setattr('nonprofit_leadgen.wsgi.create_app',
                        lambda *a, **kw: pytest.fail('Initializing application helper reached'))
    def snapshot():
        return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in tmp_path.iterdir()}
    before = snapshot()
    with pytest.raises((FileNotFoundError, ValueError)):
        application()
    assert snapshot() == before


def test_wsgi_valid_schema7_starts_without_changing_database(tmp_path, monkeypatch):
    path = tmp_path / 'database.db'
    connect(path).close()
    before = path.read_bytes(), path.stat().st_mtime_ns
    monkeypatch.setenv('LEAD_GENERATOR_DB', str(path))
    monkeypatch.setenv('LEAD_GENERATOR_OLLAMA_ENABLED', 'false')
    monkeypatch.delenv('LEAD_GENERATOR_REVIEW_DIRECTORY', raising=False)
    assert application().test_client().get('/readyz').status_code == 200
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ['database.db']


@pytest.mark.parametrize('failure', ['missing', 'schema', 'table', 'corrupt'])
def test_readiness_fails_without_leaking_or_creating_database(app, failure):
    path = app.config['TEST_DB_PATH']
    if failure == 'missing':
        path.unlink()
    elif failure == 'corrupt':
        path.write_bytes(b'not a database')
    else:
        with sqlite3.connect(path) as db:
            db.execute('PRAGMA user_version=8' if failure == 'schema' else 'DROP TABLE research_runs')
    client = app.test_client()
    assert client.get('/healthz').status_code == 200
    response = client.get('/readyz')
    assert response.status_code == 503 and response.json == {'status': 'unavailable'}
    if failure == 'missing':
        assert not path.exists()


@pytest.mark.parametrize('authority', ['serve.example.test', 'serve.example.test:8443'])
def test_https_csrf_exact_authority(app, monkeypatch, authority):
    # Recreate to exercise the same configurable hosts used by Gunicorn.
    monkeypatch.setenv('LEAD_GENERATOR_ALLOWED_HOSTS', 'serve.example.test')
    app = create_app(app.config['TEST_DB_PATH'])
    client = app.test_client()
    base = 'http://' + authority
    form = dict(csrf_token=app.config['DRAFT_CSRF_TOKEN'], sent_at='2026-12-15T10:00')
    response = client.get('/healthz', base_url=base)
    assert response.status_code == 200
    assert response.headers['Referrer-Policy'] == 'same-origin'
    for origin, token in [('https://evil.test', form['csrf_token']),
                          ('https://' + authority + ':9999', form['csrf_token']),
                          ('https://' + authority, ''), ('https://' + authority, 'é')]:
        assert client.post('/leads/lead-0/contacts', base_url=base,
                           headers={'Origin': origin}, data={**form, 'csrf_token': token}).status_code == 403
    assert client.post('/leads/lead-0/contacts', base_url=base,
                       headers={'Origin': 'https://' + authority}, data=form).status_code == 303
    assert client.get('/healthz', headers={'Host': 'evil.test', 'X-Forwarded-Host': authority}).status_code == 400
    assert client.get('/healthz', headers={'Host': 'sub.serve.example.test'}).status_code == 400


def test_review_actions_share_origin_protection(workspace):
    app, _, _ = workspace
    response = app.test_client().post('/review/1', data={
        'csrf_token': app.config['DRAFT_CSRF_TOKEN'], 'action': 'prospect_defer', 'revision': '0'},
        headers={'Origin': 'https://evil.test'})
    assert response.status_code == 403
