"""Offline publication metadata and delegation tests; never invoke Docker/systemd."""
import importlib.util
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

spec = importlib.util.spec_from_file_location('auto_deploy', Path(__file__).resolve().parents[1] / 'scripts/auto-deploy.py')
a = importlib.util.module_from_spec(spec)
spec.loader.exec_module(a)
OLD, NEW = '1' * 40, '2' * 40
DIGEST = 'sha256:' + 'a' * 64
RELEASE = {'revision': NEW, 'image': a.IMAGE + '@' + DIGEST, 'run': 123, 'attempt': 1}


@pytest.fixture
def metadata(monkeypatch):
    run = dict(workflow_id=a.WORKFLOW_ID, path='.github/workflows/ci.yaml', head_sha=NEW,
               head_branch='main', event='push', status='completed', conclusion='success',
               repository={'full_name': a.REPO}, id=123, run_attempt=1)
    receipt = dict(context='lead-generator/image', state='success',
                   creator={'login': 'github-actions[bot]'}, description=DIGEST,
                   target_url=f'https://github.com/{a.REPO}/actions/runs/123/attempts/1')
    def api(path):
        if path == 'git/ref/heads/main': return {'object': {'sha': NEW}}
        if path.startswith('actions/workflows/'): return {'workflow_runs': [run]}
        if path.startswith('commits/'): return [receipt]
        raise AssertionError(path)
    monkeypatch.setattr(a, 'api', api)
    return run, receipt


def test_successful_detection(metadata):
    assert a.candidate() == RELEASE


@pytest.mark.parametrize('field,value', [
    ('conclusion', 'failure'), ('status', 'in_progress'), ('event', 'pull_request'),
    ('head_branch', 'feature'), ('head_sha', OLD), ('workflow_id', 42),
    ('path', '.github/workflows/other.yaml'), ('run_attempt', 2),
    ('repository', {'full_name': 'someone/fork'}),
])
def test_unpublished_or_untrusted_workflow(metadata, field, value):
    metadata[0][field] = value
    assert a.candidate() is None


@pytest.mark.parametrize('field,value', [
    ('state', 'failure'), ('description', 'latest'), ('description', None),
    ('target_url', 'https://example.com'), ('creator', {'login': 'someone'}),
    ('context', 'other'),
])
def test_invalid_publication_receipt(metadata, field, value):
    metadata[1][field] = value
    assert a.candidate() is None


def test_missing_workflow(monkeypatch):
    def api(path):
        if path.startswith('git/'): return {'object': {'sha': NEW}}
        return {'workflow_runs': []}
    monkeypatch.setattr(a, 'api', api)
    assert a.candidate() is None


@pytest.fixture
def host(monkeypatch, tmp_path):
    state = {'processed': OLD, 'failed': [], 'suspended': False}
    path = tmp_path / 'state.json'
    calls = []
    monkeypatch.setattr(a, 'status', lambda: True)
    monkeypatch.setattr(a, 'current', lambda: OLD)
    monkeypatch.setattr(a, 'candidate', lambda: RELEASE)
    monkeypatch.setattr(a, 'ahead', lambda base, revision: True)
    def command(args, timeout):
        calls.append(args)
        return SimpleNamespace(returncode=0, stdout='{"phase":"succeeded"}')
    monkeypatch.setattr(a, 'command', command)
    return path, state, calls


def test_delegation_and_unchanged_revision(host):
    path, state, calls = host
    assert a.poll(path, state) == 'deployed'
    assert calls == [[a.UTILITY, 'deploy', '--image', RELEASE['image'], '--revision', NEW]]
    assert json.loads(path.read_text())['processed'] == NEW
    assert a.poll(path, state) == 'already_processed'
    assert len(calls) == 1


@pytest.mark.parametrize('code,phase,outcome', [(75, 'aborted', 'busy'), (3, 'rolled_back', 'deployment_failed'),
                                             (2, 'rejected', 'deployment_failed'), (4, 'recovery_required', 'suspended')])
def test_deployment_results(monkeypatch, host, code, phase, outcome):
    path, state, calls = host
    def command(args, timeout):
        calls.append(args)
        return SimpleNamespace(returncode=code, stdout=json.dumps({'phase': phase}))
    monkeypatch.setattr(a, 'command', command)
    assert a.poll(path, state) == outcome
    assert state['failed'] == ([] if code == 75 else [NEW])
    assert state['processed'] == OLD
    assert 'pending' not in json.loads(path.read_text())
    assert a.poll(path, state) == ('busy' if code == 75 else 'suspended' if code == 4 else 'already_processed')
    assert len(calls) == (2 if code == 75 else 1)


def test_missing_release(monkeypatch, host):
    monkeypatch.setattr(a, 'candidate', lambda: None)
    assert a.poll(*host[:2]) == 'no_release'
    assert not host[2]


@pytest.mark.parametrize('stage', ['ancestry', 'recheck', 'selector'])
def test_stale_release(monkeypatch, host, stage):
    if stage == 'ancestry': monkeypatch.setattr(a, 'ahead', lambda *_: False)
    if stage == 'recheck':
        releases = iter([RELEASE, None])
        monkeypatch.setattr(a, 'candidate', lambda: next(releases))
    if stage == 'selector':
        revisions = iter([OLD, NEW])
        monkeypatch.setattr(a, 'current', lambda: next(revisions))
    assert a.poll(*host[:2]) == 'stale_release'
    assert not host[2]


def test_already_installed(monkeypatch, host):
    monkeypatch.setattr(a, 'current', lambda: NEW)
    assert a.poll(*host[:2]) == 'already_processed'
    assert not host[2]


@pytest.mark.parametrize('recheck', [False, True])
def test_recovery_required_latches(monkeypatch, host, recheck):
    values = iter([True, False] if recheck else [False])
    monkeypatch.setattr(a, 'status', lambda: next(values))
    path, state, calls = host
    assert a.poll(path, state) == 'suspended'
    assert json.loads(path.read_text())['suspended']
    assert a.poll(path, state) == 'suspended'
    assert not calls


def test_network_failure_does_not_mark_failed(monkeypatch, host):
    path, state, calls = host
    def unavailable(): raise a.Unavailable()
    monkeypatch.setattr(a, 'candidate', unavailable)
    with pytest.raises(a.Unavailable): a.poll(path, state)
    assert state == {'processed': OLD, 'failed': [], 'suspended': False}
    assert not calls
    monkeypatch.setattr(a, 'candidate', lambda: RELEASE)
    assert a.poll(path, state) == 'deployed'


def test_interrupted_invocation_is_not_repeated(monkeypatch, host):
    path, state, calls = host
    def timeout(*args): raise subprocess.TimeoutExpired('sanitized', 2400)
    monkeypatch.setattr(a, 'command', timeout)
    with pytest.raises(subprocess.TimeoutExpired): a.poll(path, state)
    state = json.loads(path.read_text())
    assert state['pending'] == NEW
    assert a.poll(path, state) == 'already_processed'
    assert state['failed'] == [NEW]


def test_api_failure_is_sanitized_and_bounded(monkeypatch):
    def command(args, timeout):
        assert timeout == 20
        assert args[:2] == ['/usr/bin/curl', '-q']
        assert '--max-time' in args and '--max-filesize' in args
        assert not any('Authorization' in s for s in args)
        return SimpleNamespace(returncode=22, stdout='sensitive remote text')
    monkeypatch.setattr(a, 'command', command)
    with pytest.raises(a.Unavailable) as exc: a.api('git/ref/heads/main')
    assert str(exc.value) == ''


def test_ancestry(monkeypatch):
    monkeypatch.setattr(a, 'api', lambda _: {'status': 'behind'})
    assert not a.ahead(OLD, NEW)
    assert a.ahead(OLD, OLD)


def test_initialize_and_resume(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(a, 'STATE', tmp_path)
    monkeypatch.setattr(a, 'protected', lambda _: None)
    monkeypatch.setattr(a.os, 'geteuid', lambda: 0)
    monkeypatch.setattr(a.os, 'umask', lambda _: 0o022)
    monkeypatch.setattr(a, 'status', lambda: True)
    monkeypatch.setattr(a, 'current', lambda: OLD)
    tmp_path.chmod(0o700)
    monkeypatch.setattr(a.sys, 'argv', ['auto-deploy', '--initialize', OLD, '--baseline', str(tmp_path / 'baseline.json')])
    monkeypatch.setattr(a, 'command', lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout=json.dumps({'phase': 'baseline_verified', 'revision': OLD})))
    assert a.main() == 0
    path = tmp_path / 'state.json'
    assert json.loads(path.read_text())['processed'] == OLD
    assert path.stat().st_mode & 0o777 == 0o600
    assert a.main() == 1  # Cannot overwrite the baseline or failed history.
    state = json.loads(path.read_text())
    state.update(suspended=True, failed=[NEW])
    a.save(path, state)
    monkeypatch.setattr(a.sys, 'argv', ['auto-deploy', '--resume'])
    assert a.main() == 0
    assert json.loads(path.read_text()) == {'processed': OLD, 'failed': [NEW], 'suspended': False}


def test_missing_receipt(monkeypatch, metadata):
    original = a.api
    monkeypatch.setattr(a, 'api', lambda p: [] if p.startswith('commits/') else original(p))
    assert a.candidate() is None


def test_post_deploy_status_failure_preserves_result(monkeypatch, host):
    path, state, calls = host
    count = 0
    def status():
        nonlocal count
        count += 1
        if count == 3: raise a.Unavailable()
        return True
    monkeypatch.setattr(a, 'status', status)
    with pytest.raises(a.Unavailable): a.poll(path, state)
    assert json.loads(path.read_text())['processed'] == NEW
    assert 'pending' not in json.loads(path.read_text())
    assert len(calls) == 1


def test_deployment_timeout_requests_graceful_recovery(monkeypatch):
    class Process:
        returncode = 3
        terminated = False
        waits = []
        def communicate(self, timeout):
            self.waits.append(timeout)
            if not self.terminated: raise subprocess.TimeoutExpired('utility', timeout)
            return '{"phase":"rolled_back"}', ''
        def terminate(self): self.terminated = True
    process = Process()
    monkeypatch.setattr(a.subprocess, 'Popen', lambda *args, **kwargs: process)
    with pytest.raises(subprocess.TimeoutExpired):
        a.command([a.UTILITY, 'deploy'], 2400)
    assert process.terminated
    assert process.waits == [2400, 300]


@pytest.mark.parametrize('failure', ['missing_baseline', 'count_mismatch', 'wrong_revision'])
def test_initialization_requires_verified_production_counts(monkeypatch, tmp_path, failure):
    monkeypatch.setattr(a, 'STATE', tmp_path)
    monkeypatch.setattr(a, 'protected', lambda _: None)
    monkeypatch.setattr(a.os, 'geteuid', lambda: 0)
    monkeypatch.setattr(a.os, 'umask', lambda _: 0o022)
    monkeypatch.setattr(a, 'status', lambda: True)
    monkeypatch.setattr(a, 'current', lambda: OLD)
    tmp_path.chmod(0o700)
    argv = ['auto-deploy', '--initialize', OLD]
    if failure != 'missing_baseline': argv += ['--baseline', str(tmp_path / 'migration-counts.json')]
    monkeypatch.setattr(a.sys, 'argv', argv)
    monkeypatch.setattr(a, 'command', lambda *args, **kwargs: SimpleNamespace(
        returncode=2 if failure == 'count_mismatch' else 0,
        stdout=json.dumps({'phase': 'baseline_verified', 'revision': NEW if failure == 'wrong_revision' else OLD})))
    assert a.main() == 1
    assert not (tmp_path / 'state.json').exists()


def test_latest_invalid_receipt_blocks_older_success(metadata, monkeypatch):
    original = a.api
    _, receipt = metadata
    monkeypatch.setattr(a, 'api', lambda path: [dict(receipt, state='failure'), receipt]
                        if path.startswith('commits/') else original(path))
    assert a.candidate() is None
