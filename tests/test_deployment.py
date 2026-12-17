"""Procurement Guru's transaction/rollback patterns adapted to synthetic LG state."""
import importlib.util
import json
from pathlib import Path
import sqlite3
import subprocess

import pytest

from nonprofit_leadgen.storage import connect
from nonprofit_leadgen.wsgi import REQUIRED_TABLES as CURRENT_TABLES

REQUIRED_TABLES = CURRENT_TABLES - {'preparation_runs', 'prospect_reviews'}
from test_prospect_review import workspace

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/deploy-production.py'
spec = importlib.util.spec_from_file_location('deployment', SCRIPT)
d = importlib.util.module_from_spec(spec)
spec.loader.exec_module(d)
OLD = d.REPOSITORY + '@sha256:' + 'b' * 64
NEW = d.REPOSITORY + '@sha256:' + 'a' * 64
REV = '1' * 40


def labels(revision=REV, schema=6):
    return {'org.opencontainers.image.source': 'https://github.com/datafaust/lead-generator',
            'org.opencontainers.image.revision': revision, d.CONTRACT_LABEL: f'schema{schema}-v1',
            d.MAINTENANCE_LABEL: '1'}


class Fake:
    trial = 'trial'
    rehearsal = 'rehearsal'

    def __init__(self, root):
        self.state = root
        self.gate = root / 'gate' / 'maintenance'
        self.gate.parent.mkdir()
        self.image = self.live_image = OLD
        self.running = self.exists = True
        self.fail = None
        self.calls = []
        self.database = root / 'nonprofits.db'
        with connect(self.database) as db:
            db.execute('DROP TABLE prospect_reviews')
            db.execute('DROP TABLE preparation_runs')
            db.execute('PRAGMA user_version=6')
            db.execute("INSERT INTO organizations(organization_id,name,date_ingested,contact_verification_status,lead_qualification_status) VALUES('synthetic','Synthetic prospect','2026-12-17','none','unreviewed')")
            db.execute("INSERT INTO source_records(source,source_record_id,organization_id,source_url,extracted_at) VALUES('synthetic','1','synthetic','https://example.test','2026-12-17')")
            db.execute('CREATE TABLE preservation(value TEXT)')
            db.execute("INSERT INTO preservation VALUES ('owner data')")
        self.allow_upgrades = False
        self.source_schema = self.target_schema = 6
        self.candidate_writes = False
        self.published = True

    def call(self, name):
        self.calls.append(name)
        if self.fail == name: raise d.Failure(name + '_failed')

    def preflight(self): self.call('preflight')
    def capacity(self): self.call('capacity')
    def current(self): return self.live_image, d.BASELINE_REVISION if self.live_image == OLD else REV
    def metadata(self, image, pull=False):
        return labels(d.BASELINE_REVISION if image == OLD else REV, self.source_schema if image == OLD else self.target_schema)
    def snapshot(self, directory): return {}
    def configuration_matches(self, journal): self.call('configuration_matches')
    def maintenance(self, enabled):
        if enabled: self.gate.touch()
        else: self.gate.unlink(missing_ok=True)
    def start_backup_helper(self, image):
        assert not self.running
        self.call('start_backup_helper')
    def remove_backup_helper(self): self.call('remove_backup_helper')
    def stop_web(self, *, allow_absent=False):
        self.call('stop_web')
        if not self.exists and not allow_absent: raise d.Failure('expected_one_web_container')
        self.running = self.published = False
    def backup(self, destination, *, expected_schema=6):
        self.call('backup')
        assert not self.running
        with sqlite3.connect(self.database) as source, sqlite3.connect(destination) as target:
            source.backup(target)
        return d.verify_backup(destination, expected_schema)
    def rehearse(self, image, backup, **kwargs): self.call('rehearse')
    def automatic_schema_upgrades(self): return self.allow_upgrades
    def database_schema(self, image):
        with sqlite3.connect(self.database) as db:
            return db.execute('PRAGMA user_version').fetchone()[0]
    def migrate(self):
        self.call('migrate')
        from nonprofit_leadgen.migrations import migrate
        with sqlite3.connect(self.database) as db: migrate(db)
    def select(self, image): self.image = image
    def trial_start(self):
        self.call('candidate_start' if self.image == NEW else 'rollback_start')
        assert not self.running
        if self.candidate_writes and self.image == NEW:
            with sqlite3.connect(self.database) as db:
                db.execute("INSERT INTO preservation VALUES ('committed by candidate')")
    def readiness(self, container, image, revision):
        self.call(('candidate_' if image == NEW else 'rollback_') + 'readiness')
        assert self.gate.exists()
    def remove(self, name): self.call('remove_' + name)
    def activate(self, *, publish=False):
        self.call('publish' if publish else 'activate')
        self.published = publish
        self.live_image = self.image
        self.running = self.exists = True
    def web(self): return 'web'


@pytest.fixture
def host(tmp_path): return Fake(tmp_path)


def deploy(host): return d.Engine(host).deploy(NEW, REV)


def test_success_private_durable_journal_and_backup(host):
    result, code = deploy(host)
    assert code == 0 and result['phase'] == 'succeeded'
    assert host.running and host.live_image == NEW and not host.gate.exists()
    journal = d.Engine(host).load()
    assert (Path(journal['directory']) / 'journal.json').exists()
    assert len(journal['backup_sha256']) == 64
    assert d.Engine(host).path.stat().st_mode & 0o077 == 0
    assert host.calls.index('stop_web') < host.calls.index('backup')
    assert host.calls.index('remove_backup_helper') < host.calls.index('rehearse')


@pytest.mark.parametrize('failure', ['candidate_start', 'candidate_readiness', 'activate'])
def test_rollback_keeps_current_database_and_committed_writes(host, failure):
    host.fail, host.candidate_writes = failure, True
    # Fail activation only once, so previous-image activation can succeed.
    if failure == 'activate':
        original = host.activate
        def activate(**kwargs):
            host.fail = None
            raise d.Failure('activate_failed')
        def once(**kwargs):
            host.activate = original
            activate()
        host.activate = once
    result, code = deploy(host)
    assert code == 3 and result['phase'] == 'rolled_back'
    assert host.live_image == OLD and host.running and not host.gate.exists()
    with sqlite3.connect(host.database) as db:
        values = [r[0] for r in db.execute('SELECT value FROM preservation')]
    assert 'owner data' in values
    if failure != 'candidate_start': assert 'committed by candidate' in values
    assert host.calls.index('rollback_readiness') < len(host.calls) - 1


@pytest.mark.parametrize('failure', ['backup', 'rehearse', 'start_backup_helper'])
def test_failure_before_candidate_does_not_touch_database(host, failure):
    before = host.database.read_bytes()
    host.fail = failure
    result, code = deploy(host)
    assert code == 3 and result['phase'] == 'aborted'
    assert 'candidate_start' not in host.calls and host.database.read_bytes() == before
    assert host.running and not host.gate.exists()


def test_failed_recovery_keeps_gate_and_requires_explicit_recovery(host):
    original = host.readiness
    host.readiness = lambda *args: (_ for _ in ()).throw(d.Failure('readiness_failed'))
    result, code = deploy(host)
    assert code == 4 and result['phase'] == 'recovery_required' and host.gate.exists()
    with pytest.raises(d.Failure, match='interrupted_transaction'): deploy(host)
    host.readiness = original
    assert d.Engine(host).recover()[0]['phase'] == 'rolled_back'


@pytest.mark.parametrize('missing_web', [False, True])
def test_interrupted_transaction_requires_recovery_without_restoring_database(host, missing_web):
    before = host.database.read_bytes()
    def interrupted(*args, **kwargs):
        if missing_web: host.exists = False
        raise SystemExit(99)
    if missing_web: host.activate = interrupted
    else: host.rehearse = interrupted
    original_activate = Fake.activate.__get__(host)
    with pytest.raises(SystemExit): deploy(host)
    assert host.gate.exists()
    host.activate = original_activate
    result, code = d.Engine(host).recover()
    assert code == 3 and result['phase'] == ('rolled_back' if missing_web else 'aborted')
    assert host.running and not host.gate.exists() and host.database.read_bytes() == before


def test_configuration_change_blocks_recovery(host):
    host.fail = 'candidate_start'
    host.configuration_matches = lambda *a: (_ for _ in ()).throw(d.Failure('configuration_changed'))
    result, code = deploy(host)
    assert code == 4 and result['phase'] == 'recovery_required' and host.gate.exists()
    assert 'rollback_start' not in host.calls


def test_host_lock_excludes_other_deployments(tmp_path):
    with d.host_lock(tmp_path / 'lock'):
        with pytest.raises(d.Failure) as exc:
            with d.host_lock(tmp_path / 'lock'): pass
        assert exc.value.code == 75


@pytest.mark.parametrize('image', ['lead-generator:local', d.REPOSITORY + ':main',
    'ghcr.io/evil/lead-generator@sha256:' + 'a'*64, NEW + '\n', NEW + ';id'])
def test_unsafe_image_references_rejected(image):
    with pytest.raises(d.Failure): d.identity(image, REV)


def test_contract_and_legacy_rollback_admission():
    metadata = labels()
    metadata.pop(d.MAINTENANCE_LABEL)
    with pytest.raises(d.Failure): d.compatible(NEW, REV, metadata, candidate=True)
    d.compatible(OLD, d.BASELINE_REVISION, labels(d.BASELINE_REVISION) | {d.MAINTENANCE_LABEL: None})
    with pytest.raises(d.Failure):
        d.compatible(OLD, d.BASELINE_REVISION, labels(d.BASELINE_REVISION) | {d.MAINTENANCE_LABEL: None}, candidate=True)
    with pytest.raises(d.Failure): d.compatible(NEW, REV, labels() | {d.CONTRACT_LABEL: 'schema7'})
    with pytest.raises(d.Failure): d.compatible(NEW, REV, labels() | {'org.opencontainers.image.source': 'evil'})


def test_backup_rejects_corrupt_and_unsupported_database(tmp_path):
    path = tmp_path / 'backup.db'
    path.write_bytes(b'not a database')
    with pytest.raises(sqlite3.Error): d.verify_backup(path)
    path.unlink()
    with sqlite3.connect(path) as db: db.execute('PRAGMA user_version=7')
    with pytest.raises(d.Failure, match='backup_schema'): d.verify_backup(path)


@pytest.mark.parametrize('timeout', [False, True])
def test_command_failure_never_exposes_secrets(tmp_path, monkeypatch, timeout):
    def failed(*args, **kwargs):
        if timeout: raise subprocess.TimeoutExpired(['command', 'secret'], 1, stderr='private')
        return subprocess.CompletedProcess(args, 1, 'API_KEY=private', 'secret-password')
    monkeypatch.setattr(subprocess, 'run', failed)
    with pytest.raises(d.Failure) as exc: d.Docker(tmp_path).docker('inspect', 'example')
    assert 'secret' not in str(exc.value) and 'private' not in str(exc.value)


@pytest.mark.parametrize('failure', ['absent', 'mismatch', 'partial', 'schema'])
def test_count_verification_rejects_unverified_baseline(tmp_path, monkeypatch, failure):
    backend = d.Docker(tmp_path)
    baseline = tmp_path / 'baseline.json'
    expected = {'schema': 6, 'counts': {table: 0 for table in REQUIRED_TABLES}}
    if failure == 'schema': expected['schema'] = 2
    if failure == 'partial': expected['counts'].pop('organizations')
    if failure != 'absent': baseline.write_text(json.dumps(expected))
    monkeypatch.setattr(d, 'protected', lambda p: None)
    monkeypatch.setattr(backend, 'preflight', lambda: None)
    monkeypatch.setattr(backend, 'current', lambda: (OLD, d.BASELINE_REVISION))
    monkeypatch.setattr(backend, 'metadata', lambda *a: labels(d.BASELINE_REVISION))
    monkeypatch.setattr(backend, 'web', lambda: 'web')
    monkeypatch.setattr(backend, 'readiness', lambda *a: None)
    monkeypatch.setattr(backend, 'docker', lambda *a: subprocess.CompletedProcess(a, 0, json.dumps({
        'schema': 6, 'counts': {table: 1 for table in REQUIRED_TABLES}}), ''))
    with pytest.raises((d.Failure, FileNotFoundError)): backend.verify_baseline(baseline)


def test_count_verification_success_is_read_only(tmp_path, monkeypatch):
    backend = d.Docker(tmp_path)
    baseline = tmp_path / 'baseline.json'
    value = {'schema': 6, 'counts': {table: 0 for table in REQUIRED_TABLES}}
    baseline.write_text(json.dumps(value))
    monkeypatch.setattr(d, 'protected', lambda p: None)
    monkeypatch.setattr(backend, 'preflight', lambda: None)
    monkeypatch.setattr(backend, 'current', lambda: (OLD, d.BASELINE_REVISION))
    monkeypatch.setattr(backend, 'metadata', lambda *a: labels(d.BASELINE_REVISION))
    monkeypatch.setattr(backend, 'web', lambda: 'web')
    monkeypatch.setattr(backend, 'readiness', lambda *a: None)
    calls = []
    def docker(*args):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, json.dumps(value), '')
    monkeypatch.setattr(backend, 'docker', docker)
    assert backend.verify_baseline(baseline)['phase'] == 'baseline_verified'
    assert len(calls) == 1 and calls[0][:2] == ('exec', 'web')
    assert 'read_only' in calls[0][-1] and "db.execute('BEGIN')" in calls[0][-1]


def test_stop_web_allows_only_confirmed_absence(tmp_path, monkeypatch):
    backend = d.Docker(tmp_path)
    monkeypatch.setattr(backend, 'compose', lambda *args, **kwargs:
                        subprocess.CompletedProcess(args, 0, '', ''))
    backend.stop_web(allow_absent=True)
    with pytest.raises(d.Failure, match='expected_one_web_container'): backend.stop_web()
    monkeypatch.setattr(backend, 'compose', lambda *a, **k: (_ for _ in ()).throw(d.Failure('command_failed')))
    with pytest.raises(d.Failure): backend.stop_web(allow_absent=True)


@pytest.mark.parametrize('problem', ['multiple', 'volume', 'replacement', 'running'])
def test_stop_web_rejects_unsafe_container_states(tmp_path, monkeypatch, problem):
    backend = d.Docker(tmp_path)
    listings = iter(['web-id', 'changed-id' if problem == 'replacement' else 'web-id'])
    def compose(*args, **kwargs):
        output = '' if args[0] == 'stop' else 'one\ntwo' if problem == 'multiple' else next(listings)
        return subprocess.CompletedProcess(args, 0, output, '')
    monkeypatch.setattr(backend, 'compose', compose)
    monkeypatch.setattr(backend, 'inspect', lambda *a, **k: {
        'State': {'Running': problem == 'running'}, 'Mounts': [
            {'Destination': '/app/data', 'Name': 'wrong' if problem == 'volume' else backend.volume, 'RW': True},
            {'Destination': '/run/config', 'Source': str(tmp_path / 'config'), 'RW': False}]})
    with pytest.raises(d.Failure): backend.stop_web(allow_absent=True)


def test_maintenance_blocks_mutations_and_fails_closed(tmp_path, monkeypatch):
    from nonprofit_leadgen.web import create_app
    path = tmp_path / 'synthetic.db'
    connect(path).close()
    app = create_app(path)
    gate = tmp_path / 'gate' / 'maintenance'
    monkeypatch.setenv('LEAD_GENERATOR_MAINTENANCE_FILE', str(gate))
    client = app.test_client()
    form = {'csrf_token': app.config['DRAFT_CSRF_TOKEN']}
    # Unreadable/missing directory is a closed gate, including after restart.
    assert client.post('/leads/unknown/contacts', data=form).status_code == 503
    gate.parent.mkdir()
    assert client.post('/leads/unknown/contacts', data=form).status_code == 404
    gate.touch()
    assert create_app(path).test_client().get('/healthz').status_code == 200
    for route in ('/leads/unknown/qualification', '/leads/unknown/enroll',
                  '/leads/unknown/contacts', '/leads/unknown/drafts', '/leads/unknown/drafts/1/edit'):
        assert client.post(route, data=form).status_code == 503
    assert client.get('/readyz').status_code == 200
    gate.unlink()
    assert client.post('/leads/unknown/contacts', data=form).status_code == 404


def test_preflight_renders_actual_compose_and_rejects_unsafe_modes(tmp_path, monkeypatch):
    backend = d.Docker(tmp_path)
    backend.state.mkdir()
    backend.gate.parent.mkdir()
    (tmp_path / 'config').mkdir()
    (tmp_path / 'config' / 'app.env').write_text('')
    backend.files[0].write_text((SCRIPT.parents[1] / 'compose.yaml').read_text())
    backend.files[1].write_text((SCRIPT.parents[1] / 'deploy/production/compose.deployment.yaml').read_text().replace(
        '/srv/lead-generator/deployment/gate', str(backend.gate.parent)))
    backend.isolation.write_text((SCRIPT.parents[1] / 'deploy/production/compose.isolated.yaml').read_text())
    backend.select(OLD)
    monkeypatch.setattr(d, 'protected', lambda _: None)
    monkeypatch.setattr(backend, 'inspect', lambda *a: {'Driver': 'local', 'Options': None})
    try:
        version = subprocess.run(['/usr/bin/docker', 'compose', 'version'], capture_output=True, timeout=10)
    except FileNotFoundError:
        pytest.skip('Docker Compose CLI unavailable')
    if version.returncode:
        pytest.skip('Docker Compose CLI unavailable')
    def render(args, **kwargs):
        # Use the developer's installed Compose plugin, without production HOME
        # or permissions. Rendering does not contact the daemon or GitHub.
        assert 'config' in args
        return subprocess.run(args, cwd=tmp_path, capture_output=True, text=True, check=True, timeout=10)
    monkeypatch.setattr(backend, 'run', render)
    rendered = backend.compose('config', '--format', 'json')
    assert 'secrets' not in rendered.stdout
    backend.preflight()
    overlay = backend.files[1].read_text()
    for before, after in [('"false"', '"true"'), ('LEAD_GENERATOR_REVIEW_DIRECTORY: ""',
                                                   'LEAD_GENERATOR_REVIEW_DIRECTORY: /app/data/review')]:
        backend.files[1].write_text(overlay.replace(before, after))
        with pytest.raises(d.Failure, match='unsafe_web_mode'): backend.preflight()
    backend.files[1].write_text(overlay)
    isolated = backend.isolation.read_text()
    for contents in ('services: {web: {}}', isolated + '\n    environment: {UNREHEARSED: value}\n'):
        backend.isolation.write_text(contents)
        with pytest.raises(d.Failure, match='isolation_'): backend.preflight()
    backend.isolation.write_text(isolated)
    backend.preflight()


def test_readiness_protocol_rejects_untrusted_output():
    assert d.probe_diagnostics('secret or remote instructions') == []
    assert d.probe_diagnostics(json.dumps([{'stage': 'readiness.route', 'route': 'https://evil.test',
        'error_category': 'ok', 'elapsed_seconds': 1}])) == []
    assert d.probe_diagnostics('[]') == []


@pytest.mark.parametrize('contents', [
    'LEAD_GENERATOR_IMAGE='+NEW+'\nCOMPOSE_FILE=evil.yaml\n',
    'LEAD_GENERATOR_IMAGE='+NEW+'\nLEAD_GENERATOR_CONFIG_DIR=/tmp/evil\nLEAD_GENERATOR_PORT=5055\n',
    'LEAD_GENERATOR_IMAGE='+NEW+'\nLEAD_GENERATOR_CONFIG_DIR=CONFIG\nLEAD_GENERATOR_PORT=0.0.0.0:5055\n',
])
def test_release_file_rejects_configuration_overrides(tmp_path, contents):
    backend = d.Docker(tmp_path)
    backend.state.mkdir()
    (backend.state / 'release.env').write_text(contents)
    with pytest.raises(d.Failure): backend.selected()


def test_root_installation_rejects_symlink(tmp_path):
    link = tmp_path / 'tool'
    link.symlink_to('/usr/bin/python3')
    with pytest.raises(d.Failure, match='unsafe_installation_permissions'): d.protected(link)


def test_cli_rejects_developer_privilege_and_invalid_arguments(monkeypatch, capsys):
    monkeypatch.setattr(d.os, 'geteuid', lambda: 1000)
    assert d.main(['deploy', '--image', NEW, '--revision', REV]) == 2
    assert d.main(['deploy', '--image', 'secret-value']) == 2
    output = capsys.readouterr()
    assert 'secret-value' not in output.out + output.err
    assert 'owner_root_invocation_required' in output.out


def test_ci_publishes_receipt_only_after_validated_image():
    workflow = (SCRIPT.parents[1] / '.github/workflows/ci.yaml').read_text()
    assert 'needs: validate' in workflow and 'statuses: write' in workflow
    assert "'context': 'lead-generator/image'" in workflow
    assert workflow.index('docker push "$tag"') < workflow.index('RELEASE_DIGEST=')
    assert 'GITHUB_RUN_ATTEMPT' in workflow and 'run:' in workflow


def test_successful_readiness_prefix_cannot_skip_routes(tmp_path, monkeypatch):
    backend = d.Docker(tmp_path)
    gate_checks = []
    monkeypatch.setattr(backend, 'validate_mounts', lambda *a, **kw: gate_checks.append(kw['gate_required']))
    monkeypatch.setattr(backend, 'inspect', lambda *args: {
        'Id': 'same', 'Image': 'same', 'Config': {'Image': NEW},
        'State': {'Running': True, 'Health': {'Status': 'healthy'}}})
    monkeypatch.setattr(backend, 'metadata', lambda *a: labels())
    prefix = [{'stage': 'readiness.healthz', 'route': '/healthz', 'error_category': 'ok', 'elapsed_seconds': 0}]
    monkeypatch.setattr(backend, 'docker', lambda *a, **kw:
                        subprocess.CompletedProcess(a, 0, json.dumps(prefix), 'private'))
    for revision in (REV, d.BASELINE_REVISION):
        with pytest.raises(d.Failure) as exc: backend.readiness('trial', NEW, revision)
        assert exc.value.error_category == 'invalid_probe_output'
    assert gate_checks == [True, False]


def test_maintenance_also_blocks_workspace_review(workspace, tmp_path, monkeypatch):
    app, _, _ = workspace
    gate = tmp_path / 'maintenance'
    gate.touch()
    monkeypatch.setenv('LEAD_GENERATOR_MAINTENANCE_FILE', str(gate))
    response = app.test_client().post('/review/1', data={
        'csrf_token': app.config['DRAFT_CSRF_TOKEN'], 'action': 'prospect_defer', 'revision': '0'})
    assert response.status_code == 503


def test_legacy_activation_interruption_stays_unpublished_until_recovered(host):
    host.fail = 'candidate_readiness'
    activate = host.activate
    def interrupted(*, publish=False):
        activate(publish=publish)
        if host.image == OLD and not publish:
            raise SystemExit(99)
    host.activate = interrupted
    with pytest.raises(SystemExit):
        deploy(host)
    assert host.running and host.live_image == OLD
    assert not host.published and host.gate.exists()
    assert d.Engine(host).load()['phase'] == 'rolling_back'
    host.activate = activate
    result, code = d.Engine(host).recover()
    assert code == 3 and result['phase'] == 'rolled_back'
    assert host.published and not host.gate.exists()


@pytest.mark.parametrize('rollback', [False, True])
def test_publication_starts_only_after_durable_terminal_decision(host, rollback):
    if rollback: host.fail = 'candidate_readiness'
    activate = host.activate
    def checked(*, publish=False):
        journal = d.Engine(host).load()
        if publish:
            assert journal['phase'] == ('rolled_back' if rollback else 'succeeded')
            assert journal['publication_pending']
        else:
            assert journal['phase'] not in d.TERMINAL
        activate(publish=publish)
    host.activate = checked
    assert deploy(host)[1] == (3 if rollback else 0)


@pytest.mark.parametrize('after_publication', [False, True])
def test_interrupted_publication_resumes_committed_image_without_rollback(host, after_publication):
    activate = host.activate
    def interrupted(*, publish=False):
        if publish:
            if after_publication: activate(publish=True)
            raise SystemExit(99)
        activate()
    host.activate = interrupted
    with pytest.raises(SystemExit): deploy(host)
    journal = d.Engine(host).load()
    assert journal['phase'] == 'succeeded' and journal['publication_pending']
    assert host.published == after_publication
    assert host.gate.exists()
    host.activate = activate
    assert d.Engine(host).recover()[1] == 0
    assert host.live_image == NEW and host.published
    assert 'rollback_start' not in host.calls


def test_capacity_failure_does_not_quiesce_or_create_transaction(host):
    host.fail = 'capacity'
    with pytest.raises(d.Failure, match='capacity_failed'): deploy(host)
    assert host.running and host.published and not host.gate.exists()
    assert not d.Engine(host).path.exists()
    assert 'stop_web' not in host.calls


@pytest.mark.parametrize('free', [1, 6 * 150 * 1024 * 1024 + 64 * 1024 * 1024])
def test_live_capacity_check_sizes_database_before_shutdown(tmp_path, monkeypatch, free):
    from types import SimpleNamespace
    backend = d.Docker(tmp_path)
    calls = []
    monkeypatch.setattr(backend, 'web', lambda: 'web')
    def docker(*args):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, str(150 * 1024 * 1024), '')
    monkeypatch.setattr(backend, 'docker', docker)
    monkeypatch.setattr(d.shutil, 'disk_usage', lambda path: SimpleNamespace(free=free))
    if free == 1:
        with pytest.raises(d.Failure, match='insufficient_deployment_storage'): backend.capacity()
    else:
        backend.capacity()
    assert calls[0][:2] == ('exec', 'web')
    assert '?mode=ro' in calls[0][-1] and 'nonprofits.db-wal' in calls[0][-1]


@pytest.mark.parametrize('change', ['override_add', 'config_add', 'config_remove', 'hash', 'override_remove'])
@pytest.mark.parametrize('reload', [False, True])
def test_configuration_compares_complete_current_input_set(tmp_path, monkeypatch, change, reload):
    backend = d.Docker(tmp_path)
    backend.state.mkdir()
    (tmp_path / 'config').mkdir()
    (tmp_path / 'config' / 'app.env').write_text('SETTING=old\n')
    for file in [*backend.files, backend.isolation]: file.write_text('services: {}\n')
    override = tmp_path / 'compose.override.yaml'
    if change == 'override_remove': override.write_text('services: {}\n')
    backend.select(OLD)
    snapshots = tmp_path / 'snapshot'
    snapshots.mkdir()
    journal = {'configuration': backend.snapshot(snapshots)}
    monkeypatch.setattr(d, 'protected', lambda _: None)
    backend.configuration_matches(journal)
    if change == 'override_add': override.write_text('services: {}\n')
    elif change == 'override_remove': override.unlink()
    elif change == 'config_add': (tmp_path / 'config' / 'new.env').write_text('NEW=value\n')
    elif change == 'config_remove': (tmp_path / 'config' / 'app.env').unlink()
    else: (tmp_path / 'config' / 'app.env').write_text('SETTING=changed\n')
    if reload: backend = d.Docker(tmp_path)
    with pytest.raises(d.Failure, match='deployment_configuration_changed'):
        backend.configuration_matches(journal)


def test_failed_final_readiness_retains_commit_and_requires_publication_recovery(host):
    readiness = host.readiness
    def fail_published(*args):
        if host.published: raise d.Failure('published_readiness_failed')
        return readiness(*args)
    host.readiness = fail_published
    result, code = deploy(host)
    assert code == 4 and result['publication_pending']
    assert not host.running and host.gate.exists()
    assert d.Engine(host).load()['phase'] == 'succeeded'
    assert 'rollback_start' not in host.calls
    host.readiness = readiness
    assert d.Engine(host).recover()[1] == 0
    assert host.live_image == NEW and host.published


def test_pending_publication_configuration_failure_never_regresses_terminal_commit(host):
    activate = host.activate
    def interrupted(*, publish=False):
        if publish: raise SystemExit(99)
        activate()
    host.activate = interrupted
    with pytest.raises(SystemExit): deploy(host)
    host.configuration_matches = lambda *a: (_ for _ in ()).throw(d.Failure('configuration_changed'))
    result, code = d.Engine(host).recover()
    assert code == 4 and result['publication_pending']
    assert d.Engine(host).load()['phase'] == 'succeeded'
    assert not host.published and host.gate.exists()
    assert 'rollback_start' not in host.calls


@pytest.fixture
def completion_fault(monkeypatch):
    """Fail real atomic replacement/fsync, after the in-memory flag changed."""
    def install(engine, window, exception, count=1):
        original_replace, original_sync = d.os.replace, d.sync_directory
        remaining = [count]
        completion_replaced = [False]
        def final_payload(source):
            return json.loads(Path(source).read_text()).get('publication_pending') is False
        def replace(source, destination):
            target = Path(destination)
            selected = target == engine.path or (window == 'archive_replace' and target.name == 'journal.json')
            if remaining[0] and selected and final_payload(source):
                completion_replaced[0] = target == engine.path
                if window == 'before_replace':
                    remaining[0] -= 1
                    raise exception()
                if window in {'after_replace', 'archive_replace'}:
                    original_replace(source, destination)
                    remaining[0] -= 1
                    raise exception()
            return original_replace(source, destination)
        def sync(path):
            if (window == 'directory_fsync' and remaining[0] and completion_replaced[0] and Path(path) == engine.path.parent
                    and engine.path.exists() and final_payload(engine.path)):
                remaining[0] -= 1
                raise exception()
            return original_sync(path)
        monkeypatch.setattr(d.os, 'replace', replace)
        monkeypatch.setattr(d, 'sync_directory', sync)
        return remaining
    return install


@pytest.mark.parametrize('rollback', [False, True])
@pytest.mark.parametrize('exception', [KeyboardInterrupt, OSError])
@pytest.mark.parametrize('window', ['before_replace', 'after_replace', 'directory_fsync', 'archive_replace'])
def test_completion_fault_uses_canonical_state_and_preserves_writes(host, completion_fault, window, exception, rollback):
    if rollback: host.fail = 'candidate_readiness'
    readiness = host.readiness
    writes = []
    def published_write(container, image, revision):
        if not host.published:
            return readiness(container, image, revision)
        # This is a committed production-volume write after publication. Recovery
        # may recreate a container, but must never restore or replace these rows.
        writes.append(f'published write {len(writes)}')
        with sqlite3.connect(host.database) as db:
            db.execute('INSERT INTO preservation VALUES (?)', (writes[-1],))
    host.readiness = published_write
    engine = d.Engine(host)
    remaining = completion_fault(engine, window, exception, count=2)
    result, code = engine.deploy(NEW, REV)
    assert code == 4 and remaining[0] == 1
    pending = window in {'before_replace', 'archive_replace'}
    assert result['publication_pending'] is pending
    assert engine.load()['publication_pending'] is pending
    assert engine.load()['phase'] == ('rolled_back' if rollback else 'succeeded')
    assert not host.gate.exists()
    assert host.running is not pending
    assert host.published is not pending
    stop_count = host.calls.count('stop_web')
    for _ in range(2):
        if pending:
            result, code = d.Engine(host).recover()
            if remaining[0] == 0 and code == 4:
                assert result['publication_pending'] and not host.running
                continue
            assert code == 0 and host.running and host.published
            pending = False
        else:
            with pytest.raises(d.Failure, match='no_interrupted_transaction'):
                d.Engine(host).recover()
            assert host.running and host.published
            assert host.calls.count('stop_web') == stop_count
        stop_count = host.calls.count('stop_web')
    with sqlite3.connect(host.database) as db:
        assert [r[0] for r in db.execute('SELECT value FROM preservation')] == ['owner data', *writes]


@pytest.mark.parametrize('rollback', [False, True])
def test_late_interruption_cannot_turn_completed_publication_into_rollback(host, rollback):
    if rollback: host.fail = 'candidate_readiness'
    engine = d.Engine(host)
    finish = engine.finish
    def interrupted(journal, phase):
        finish(journal, phase)
        with sqlite3.connect(host.database) as db:
            db.execute("INSERT INTO preservation VALUES ('committed after completion')")
        raise KeyboardInterrupt()
    engine.finish = interrupted
    result, code = engine.deploy(NEW, REV)
    assert code == 4 and result['publication_pending'] is False
    assert engine.load()['phase'] == ('rolled_back' if rollback else 'succeeded')
    assert host.running and host.published and host.live_image == (OLD if rollback else NEW)
    assert host.calls.count('rollback_start') == (1 if rollback else 0)
    with sqlite3.connect(host.database) as db:
        assert db.execute('SELECT value FROM preservation').fetchall() == [('owner data',), ('committed after completion',)]


def test_unreadable_completion_journal_does_not_guess_or_stop_ready_release(host, monkeypatch):
    engine = d.Engine(host)
    original_replace = d.os.replace
    def replace(source, destination):
        original_replace(source, destination)
        if Path(destination) == engine.path and json.loads(Path(destination).read_text()).get('publication_pending') is False:
            monkeypatch.setattr(engine, 'load', lambda: (_ for _ in ()).throw(OSError()))
            raise OSError()
    monkeypatch.setattr(d.os, 'replace', replace)
    result, code = engine.deploy(NEW, REV)
    assert code == 4 and result['publication_pending'] is None
    assert result['reason'] == 'publication_completion_requires_inspection'
    assert host.running and host.published
    assert d.Engine(host).load()['publication_pending'] is False


@pytest.mark.parametrize('window', ['before_replace', 'after_replace', 'archive_replace'])
def test_hard_completion_interruption_keeps_release_or_explicit_recovery(host, completion_fault, window):
    engine = d.Engine(host)
    readiness = host.readiness
    def commit(container, image, revision):
        if not host.published: return readiness(container, image, revision)
        with sqlite3.connect(host.database) as db:
            db.execute("INSERT INTO preservation VALUES ('committed before hard interruption')")
    host.readiness = commit
    completion_fault(engine, window, SystemExit)
    with pytest.raises(SystemExit): engine.deploy(NEW, REV)
    assert host.running and host.published and not host.gate.exists()
    pending = window != 'after_replace'
    assert d.Engine(host).load()['publication_pending'] is pending
    if pending:
        assert d.Engine(host).recover()[1] == 0
    for _ in range(2):
        with pytest.raises(d.Failure, match='no_interrupted_transaction'):
            d.Engine(host).recover()
    with sqlite3.connect(host.database) as db:
        assert db.execute("SELECT count(*) FROM preservation WHERE value='committed before hard interruption'").fetchone()[0] == (2 if pending else 1)
    assert host.running and host.published and host.live_image == NEW


def schema_records(path):
    with sqlite3.connect(path) as db:
        return {t: db.execute('SELECT * FROM "' + t + '"').fetchall()
                for (t,) in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}


def test_upgrade_requires_explicit_owner_setting(host):
    host.target_schema = 7
    with pytest.raises(d.Failure, match='automatic_schema_upgrades_disabled'): deploy(host)
    assert host.running and host.published and not host.gate.exists()
    assert not d.Engine(host).path.exists() and 'backup' not in host.calls


def test_upgrade_preserves_records_and_subsequent_deployment(host):
    host.target_schema, host.allow_upgrades = 7, True
    before = schema_records(host.database)
    assert deploy(host)[1] == 0
    after = schema_records(host.database)
    assert all(after[t] == rows for t, rows in before.items())
    assert {'preparation_runs', 'prospect_reviews'} <= after.keys()
    assert host.database_schema(NEW) == 7
    journal = d.Engine(host).load()
    assert (journal['source_schema'], journal['target_schema']) == (6, 7)
    assert host.calls.index('rehearse') < host.calls.index('migrate') < host.calls.index('candidate_start')
    # No further migration is necessary, even if the owner disables upgrades.
    host.allow_upgrades = False
    assert deploy(host)[1] == 0
    assert host.calls.count('migrate') == 1


@pytest.mark.parametrize('failure', ['rehearse', 'migrate'])
def test_upgrade_failure_before_commit_returns_to_compatible_image(host, failure):
    host.target_schema, host.allow_upgrades, host.fail = 7, True, failure
    before = schema_records(host.database)
    result, code = deploy(host)
    assert code == 3 and result['phase'] == ('aborted' if failure == 'rehearse' else 'rolled_back')
    assert host.running and host.published and host.live_image == OLD
    assert schema_records(host.database) == before


@pytest.mark.parametrize('failure', ['candidate_start', 'candidate_readiness', 'activate', 'integrity'])
def test_failure_after_upgrade_never_starts_incompatible_previous_image(host, failure):
    host.target_schema, host.allow_upgrades, host.candidate_writes = 7, True, True
    host.fail = failure
    if failure == 'integrity':
        def corrupt(*args):
            with sqlite3.connect(host.database) as db:
                db.execute('PRAGMA foreign_keys=OFF')
                db.execute("INSERT INTO source_records(source,source_record_id,organization_id,source_url,extracted_at) VALUES('test','bad','missing','test','test')")
            raise d.Failure('foreign_keys_failed')
        host.readiness = corrupt
    result, code = deploy(host)
    assert code == 4 and result['phase'] == 'recovery_required'
    assert result['recovery_reason'] == 'current_database_incompatible_with_previous_image'
    assert host.gate.exists() and not host.running and not host.published
    assert 'rollback_start' not in host.calls and 'publish' not in host.calls
    assert host.database_schema(NEW) == 7
    rows = schema_records(host.database)
    assert rows['preservation'][0] == ('owner data',)
    if failure not in {'candidate_start', 'integrity'}:
        assert ('committed by candidate',) in rows['preservation']
    # Explicit recovery cannot downgrade or discard the committed rows either.
    assert d.Engine(host).recover()[1] == 4
    assert schema_records(host.database) == rows


@pytest.mark.parametrize('committed', [False, True])
def test_interrupted_migration_checks_actual_database_not_journal_intent(host, committed):
    host.target_schema, host.allow_upgrades = 7, True
    migrate = host.migrate
    def interrupt():
        if committed: migrate()
        raise SystemExit(99)
    host.migrate = interrupt
    with pytest.raises(SystemExit): deploy(host)
    assert d.Engine(host).load()['phase'] == 'migrating'
    result, code = d.Engine(host).recover()
    assert code == (4 if committed else 3)
    assert host.running is not committed
    assert host.gate.exists() is committed
    assert ('rollback_start' in host.calls) is not committed


def test_schema_downgrade_and_unknown_contract_rejected(host):
    host.source_schema, host.allow_upgrades = 7, True
    with pytest.raises(d.Failure, match='schema_downgrade'): deploy(host)
    with pytest.raises(d.Failure, match='unestablished_state'):
        d.compatible(NEW, REV, labels(schema=8), candidate=True)
    assert host.running and 'backup' not in host.calls


def test_owner_flag_is_literal_protected_and_in_configuration_snapshot(tmp_path, monkeypatch):
    backend = d.Docker(tmp_path)
    backend.state.mkdir()
    monkeypatch.setenv('ALLOW_AUTOMATIC_SCHEMA_UPGRADES', 'true')
    assert backend.automatic_schema_upgrades() is False
    flag = backend.state / 'schema-upgrades.env'
    checked = []
    monkeypatch.setattr(d, 'protected', lambda p: checked.append(p))
    for text, expected in [('true', True), ('false', False)]:
        flag.write_text('ALLOW_AUTOMATIC_SCHEMA_UPGRADES=' + text + '\n')
        assert backend.automatic_schema_upgrades() is expected
        assert flag in backend.configuration_inputs() and checked[-1] == flag
    for text in ['1', 'TRUE', 'true\nOTHER=1', '$(true)']:
        flag.write_text('ALLOW_AUTOMATIC_SCHEMA_UPGRADES=' + text + '\n')
        with pytest.raises(d.Failure, match='invalid_schema_upgrade_configuration'):
            backend.automatic_schema_upgrades()
    monkeypatch.setattr(d, 'protected', lambda p: (_ for _ in ()).throw(d.Failure('unsafe_installation_permissions')))
    with pytest.raises(d.Failure, match='unsafe_installation'): backend.automatic_schema_upgrades()


def test_migration_container_is_unpublished_and_removed_by_existing_recovery_cleanup(tmp_path, monkeypatch):
    backend = d.Docker(tmp_path)
    calls = []
    monkeypatch.setattr(backend, 'compose', lambda *a, **k: calls.append(a))
    backend.migrate()
    args = calls[0]
    assert args[:4] == ('run', '--rm', '-T', '--no-deps')
    assert args[args.index('--name') + 1] == backend.trial
    assert args[-3:] == ('--db', d.DATABASE, 'migrate')
    assert '--service-ports' not in args


@pytest.mark.parametrize('target_schema', [6, 7, 8])
def test_real_rehearsal_cli_and_wsgi_validate_schema_without_touching_source(host, target_schema):
    import os
    import sys
    input_path = host.state / 'input.sqlite3'
    rehearsal_path = host.state / 'rehearsal.sqlite3'
    with sqlite3.connect(host.database) as source, sqlite3.connect(input_path) as target:
        source.backup(target)
    before = input_path.read_bytes()
    code = d.REHEARSAL_PROBE.replace('/tmp/input.sqlite3', str(input_path)).replace('/tmp/rehearsal.sqlite3', str(rehearsal_path))
    empty = host.state / 'app.env'
    empty.touch()
    result = subprocess.run([sys.executable, '-c', code, '6', str(target_schema)],
        env={**os.environ, 'LEAD_GENERATOR_DB': str(rehearsal_path),
             'LEAD_GENERATOR_ENV_FILE': str(empty), 'LEAD_GENERATOR_OLLAMA_ENABLED': 'false',
             'LEAD_GENERATOR_REVIEW_DIRECTORY': ''}, capture_output=True, text=True)
    assert (result.returncode == 0) is (target_schema == 7)
    assert input_path.read_bytes() == before
    if target_schema == 7:
        original = schema_records(input_path)
        actual = schema_records(rehearsal_path)
        assert all(actual[t] == rows for t, rows in original.items())
        assert len(d.verify_backup(rehearsal_path, expected_schema=7)) == 64


def test_failed_transactional_migration_preserves_schema6_and_records(host, monkeypatch):
    from nonprofit_leadgen import migrations
    host.target_schema, host.allow_upgrades = 7, True
    original = migrations.MIGRATIONS[-1]
    def fail_after_ddl(db):
        original(db)
        raise ValueError('synthetic migration failure')
    monkeypatch.setattr(migrations, 'MIGRATIONS', (*migrations.MIGRATIONS[:-1], fail_after_ddl))
    before = schema_records(host.database)
    result, code = deploy(host)
    assert code == 3 and result['phase'] == 'rolled_back'
    assert host.database_schema(OLD) == 6 and schema_records(host.database) == before
    assert host.running and host.live_image == OLD


@pytest.mark.parametrize('expected_schema', [6, 7])
def test_real_readiness_probe_checks_image_schema_and_routes(host, expected_schema):
    import os
    import sys
    host.migrate()
    empty = host.state / 'app.env'
    empty.touch()
    # Use the real Flask handlers through an in-process HTTP adapter; no sockets.
    adapter = '''
import io, urllib.request, urllib.parse, urllib.error
from nonprofit_leadgen.wsgi import application
client = application().test_client()
def urlopen(url, **kwargs):
    response = client.get(urllib.parse.urlsplit(url).path)
    if response.status_code != 200:
        raise urllib.error.HTTPError(url, response.status_code, '', {}, None)
    stream = io.BytesIO(response.data)
    stream.status = response.status_code
    return stream
urllib.request.urlopen = urlopen
'''
    code = adapter + d.READINESS_PROBE.replace('/app/data/nonprofits.db', str(host.database))
    result = subprocess.run([sys.executable, '-c', code, REV, 'True', '60', '15', str(expected_schema)],
        env={**os.environ, 'LEAD_GENERATOR_DB': str(host.database), 'LEAD_GENERATOR_REVISION': REV,
             'LEAD_GENERATOR_ENV_FILE': str(empty), 'LEAD_GENERATOR_OLLAMA_ENABLED': 'false',
             'LEAD_GENERATOR_REVIEW_DIRECTORY': ''}, capture_output=True, text=True)
    checks = d.probe_diagnostics(result.stdout)
    assert checks, result.stderr
    if expected_schema == 7:
        assert result.returncode == 0 and all(c['error_category'] == 'ok' for c in checks)
        assert checks[-1]['route'] == '/leads/<id>'
    else:
        assert result.returncode == 1 and checks[-1]['error_category'] == 'schema_mismatch'


def test_migration_command_error_after_commit_requires_owner_recovery(host):
    host.target_schema, host.allow_upgrades = 7, True
    migrate = host.migrate
    def committed_error():
        migrate()
        raise d.Failure('migration_command_failed')
    host.migrate = committed_error
    result, code = deploy(host)
    assert code == 4 and result['deployment_reason'] == 'migration_command_failed'
    assert result['recovery_reason'] == 'current_database_incompatible_with_previous_image'
    assert host.database_schema(NEW) == 7
    assert 'candidate_start' not in host.calls and 'rollback_start' not in host.calls
    assert not host.running and host.gate.exists()


def test_upgrade_publication_recovery_preserves_schema7_and_published_writes(host):
    host.target_schema, host.allow_upgrades = 7, True
    readiness = host.readiness
    def publication_error(container, image, revision):
        if not host.published: return readiness(container, image, revision)
        with sqlite3.connect(host.database) as db:
            db.execute("INSERT INTO preservation VALUES ('committed after upgrade publication')")
        raise d.Failure('publication_readiness_failed')
    host.readiness = publication_error
    result, code = deploy(host)
    assert code == 4 and result['publication_pending'] is True
    assert d.Engine(host).load()['phase'] == 'succeeded'
    host.readiness = readiness
    assert d.Engine(host).recover()[1] == 0
    assert host.running and host.published and host.live_image == NEW
    assert host.database_schema(NEW) == 7
    assert schema_records(host.database)['preservation'] == [('owner data',), ('committed after upgrade publication',)]
    assert 'rollback_start' not in host.calls
