#!/usr/bin/env python3
"""Disposable local adaptation of Procurement Guru's deployment harness.

Only disposable loopback ports; no registry pulls, systemd, credentials or production access.
Production admission/permissions are separately tested with deterministic fixtures.
"""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import socket
import tempfile
import uuid

spec = importlib.util.spec_from_file_location('deployment', Path(__file__).with_name('deploy-production.py'))
d = importlib.util.module_from_spec(spec)
spec.loader.exec_module(d)
OLD = d.REPOSITORY + '@sha256:' + 'b' * 64
NEW = d.REPOSITORY + '@sha256:' + 'a' * 64
REV = '1' * 40
UPGRADE = d.REPOSITORY + '@sha256:' + 'c' * 64
UPGRADE_REV = '2' * 40


class Disposable(d.Docker):
    images = {OLD: 'lead-generator:lg4-baseline', NEW: 'lead-generator:lg4-schema6-candidate', UPGRADE: 'lead-generator:lg4-candidate'}

    def __init__(self, root):
        super().__init__(root)
        self.project = 'lg-deploy-smoke-' + uuid.uuid4().hex[:10]
        self.volume = self.project + '_state'
        self.guard, self.trial, self.rehearsal = [self.project + '-' + n for n in ('backup', 'trial', 'rehearsal')]
        self.files = [root / 'compose.json']
        self.fail_candidate = self.fail_start = self.schema_change = False
        self.allow_upgrades = False

    def automatic_schema_upgrades(self): return self.allow_upgrades

    def configuration_inputs(self):
        return [*self.files, self.isolation, self.root / 'config' / 'app.env']

    def prepare_scratch(self, work):
        # Synthetic-only scratch: allow container UID 10001 without host sudo.
        work.mkdir()
        work.chmod(0o707)

    def run(self, args, **kwargs):
        result = subprocess.run(list(map(str, args)), cwd=self.root, capture_output=True,
                                text=True, timeout=kwargs.get('timeout', 90))
        if kwargs.get('check', True) and result.returncode:
            raise d.Failure('disposable_command_failed')
        return result

    def docker(self, *args, **kwargs):
        if (self.fail_candidate and self.chosen == NEW and len(args) > 4
                and args[0] == 'exec' and args[4] == d.READINESS_PROBE):
            args = (*args[:4], args[4].replace('for path, label in routes:',
                "routes = [('/__synthetic_failure__', '/research')]\nfor path, label in routes:"), *args[5:])
        return super().docker(*[self.images.get(str(arg), arg) for arg in args], **kwargs)

    def select(self, image):
        self.chosen = image
        d.atomic(self.state / 'release.env', 'LEAD_GENERATOR_IMAGE=' + self.images[image] + '\n')
    def selected(self): return self.chosen
    def metadata(self, image, pull=False): return self.inspect(image, 'image')['Config']['Labels']
    def current(self):
        item = self.inspect(self.web())
        assert item['Config']['Image'] == self.images[self.chosen]
        self.validate_mounts(item['Id'])
        return self.chosen, self.metadata(self.chosen)['org.opencontainers.image.revision']
    def preflight(self):
        assert self.project.startswith('lg-deploy-smoke-') and self.volume == self.project + '_state'
    def configuration_matches(self, journal):
        for filename, digest in journal['configuration'].items():
            assert hashlib.sha256(Path(filename).read_bytes()).hexdigest() == digest
    def readiness(self, container, image, revision):
        if self.fail_candidate and image == NEW:
            self.docker('exec', container, 'python', '-c',
                "import sqlite3; d=sqlite3.connect('/app/data/nonprofits.db'); "
                "d.execute(\"INSERT INTO preservation VALUES ('candidate write')\"); d.commit()")
        return super().readiness(container, self.images[image], revision)
    def rehearse(self, image, backup, **kwargs):
        return super().rehearse('lead-generator:lg4-schema-change' if self.schema_change else image, backup, **kwargs)
    def trial_start(self):
        if self.fail_start and self.chosen == NEW:
            self.compose('run', '-d', '--no-deps', '--name', self.trial,
                         '--entrypoint', 'python', 'web', '-c', 'raise SystemExit(1)')
        else:
            super().trial_start()


def check_data(backend, expected, schema=6):
    output = backend.docker('exec', backend.web(), 'python', '-c', """import json,sqlite3,sys
with sqlite3.connect('file:/app/data/nonprofits.db?mode=ro',uri=True) as db:
    assert db.execute('PRAGMA user_version').fetchone()[0] == int(sys.argv[1])
    assert db.execute('SELECT count(*) FROM organizations').fetchone()[0] == 100
    print(json.dumps([r[0] for r in db.execute('SELECT value FROM preservation')]))
""", str(schema)).stdout
    assert json.loads(output) == expected


def publication_completion_smoke(backend):
    """Exercise the canonical completion boundary with real containers/current data."""
    def values():
        output = backend.docker('exec', backend.web(), 'python', '-c',
            "import sqlite3,json; db=sqlite3.connect('/app/data/nonprofits.db'); "
            "print(json.dumps([r[0] for r in db.execute('SELECT value FROM preservation')]))").stdout
        return json.loads(output)
    expected = values()
    readiness = backend.readiness
    def write_after_readiness(container, image, revision):
        checks = readiness(container, image, revision)
        if backend.inspect(container)['HostConfig'].get('PortBindings'):
            backend.docker('exec', container, 'python', '-c',
                "import sqlite3; db=sqlite3.connect('/app/data/nonprofits.db'); "
                "db.execute(\"INSERT INTO preservation VALUES ('committed publication write')\"); db.commit()")
            expected.append('committed publication write')
        return checks
    backend.readiness = write_after_readiness
    try:
        for window in ('before_replace', 'after_replace', 'directory_fsync'):
            backend.select(OLD)
            backend.activate(publish=True)
            readiness(backend.web(), OLD, d.BASELINE_REVISION)
            backend.fail_start = window == 'after_replace'  # Exercise legacy rollback publication too.
            engine = d.Engine(backend)
            replace, sync = d.os.replace, d.sync_directory
            remaining = [2 if window == 'before_replace' else 1]
            completion_replaced = [False]
            def final(path):
                return json.loads(Path(path).read_text()).get('publication_pending') is False
            def fault_replace(source, destination):
                if remaining[0] and Path(destination) == engine.path and final(source):
                    completion_replaced[0] = True
                    if window == 'before_replace':
                        remaining[0] -= 1
                        raise KeyboardInterrupt()
                    if window == 'after_replace':
                        replace(source, destination)
                        remaining[0] -= 1
                        raise KeyboardInterrupt()
                return replace(source, destination)
            def fault_sync(path):
                if (window == 'directory_fsync' and remaining[0] and completion_replaced[0] and Path(path) == backend.state
                        and engine.path.exists() and final(engine.path)):
                    remaining[0] -= 1
                    raise OSError()
                return sync(path)
            d.os.replace, d.sync_directory = fault_replace, fault_sync
            try:
                result, code = engine.deploy(NEW, REV)
                assert code == 4, result
                if window == 'before_replace':
                    assert result['publication_pending'] and not backend.inspect(backend.web())['State']['Running']
                    # The same injected fault during recovery must remain recoverable.
                    assert d.Engine(backend).recover()[1] == 4
                    assert d.Engine(backend).load()['publication_pending']
                    assert d.Engine(backend).recover()[1] == 0
                else:
                    assert result['publication_pending'] is False
                    assert backend.inspect(backend.web())['State']['Running']
                for _ in range(2):
                    try:
                        d.Engine(backend).recover()
                    except d.Failure as exc:
                        assert exc.reason == 'no_interrupted_transaction'
                    else:
                        raise AssertionError('Completed release must not be republished by recovery')
                current_image, revision = backend.current()
                readiness(backend.web(), current_image, revision)
                assert values() == expected
                assert not backend.gate.exists()
                assert not d.Engine(backend).status()['publication_pending']
                print('PASS: publication completion ' + window + ', recovery and committed writes', flush=True)
            finally:
                d.os.replace, d.sync_directory = replace, sync
                backend.fail_start = False
    finally:
        backend.readiness = readiness


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--publication-completion-only', action='store_true')
    parser.add_argument('--schema-upgrade-only', action='store_true')
    args = parser.parse_args()
    # Simulates an incompatible candidate while using a trusted local build only.
    dockerfile = '''FROM lead-generator:lg4-schema6-candidate
USER root
RUN python -c "from pathlib import Path; import nonprofit_leadgen.migrations as m; p=Path(m.__file__); p.write_text(p.read_text()+'\\nMIGRATIONS += (lambda db: db.execute(\\\"CREATE TABLE synthetic_future(value TEXT)\\\"),)\\n')"
USER 10001:10001
'''
    if not args.publication_completion_only and not args.schema_upgrade_only:
        subprocess.run(['/usr/bin/docker', 'build', '-q', '-t', 'lead-generator:lg4-schema-change', '-'],
                       input=dockerfile, text=True, stdout=subprocess.DEVNULL, check=True, timeout=120)
    with tempfile.TemporaryDirectory(prefix='lg-deploy-smoke-') as temporary:
        root = Path(temporary)
        root.chmod(0o755)
        backend = Disposable(root)
        backend.state.mkdir()
        backend.gate.parent.mkdir(mode=0o755)
        backend.isolation.write_text(Path(__file__).resolve().parents[1].joinpath(
            'deploy/production/compose.isolated.yaml').read_text())
        config = root / 'config'
        config.mkdir(mode=0o755)
        (config / 'app.env').write_text('')
        app = {'image': '${LEAD_GENERATOR_IMAGE}', 'user': '10001:10001', 'read_only': True,
            'tmpfs': ['/tmp:size=64m,mode=1777'], 'cap_drop': ['ALL'], 'mem_limit': '512m',
            'cpus': 1, 'pids_limit': 128, 'init': True, 'security_opt': ['no-new-privileges:true'],
            'stop_grace_period': '40s',
            'healthcheck': {'interval': '1s', 'timeout': '5s', 'start_period': '1s', 'retries': 3},
            'environment': {'LEAD_GENERATOR_DB': d.DATABASE, 'LEAD_GENERATOR_ENV_FILE': '/run/config/app.env',
                'LEAD_GENERATOR_OLLAMA_ENABLED': 'false', 'LEAD_GENERATOR_REVIEW_DIRECTORY': '',
                'LEAD_GENERATOR_MAINTENANCE_FILE': '/run/lg-deployment/maintenance'},
            'ports': ['127.0.0.1::5055'],
            'volumes': ['state:/app/data', str(config)+':/run/config:ro',
                        str(backend.gate.parent)+':/run/lg-deployment:ro']}
        backend.files[0].write_text(json.dumps({'services': {'web': app}, 'volumes': {'state': {}}}))
        backend.select(OLD)
        try:
            seed = """import sys
from nonprofit_leadgen.storage import connect
with connect('/app/data/nonprofits.db') as db:
    for i in range(100):
        db.execute("INSERT INTO organizations(organization_id,name,date_ingested,contact_verification_status,lead_qualification_status) VALUES(?,?,'2026-12-15','none','unreviewed')", (str(i), 'Synthetic '+str(i)))
    db.execute('CREATE TABLE rehearsal_padding(value BLOB)')
    db.execute('INSERT INTO rehearsal_padding VALUES (zeroblob(?))', (int(sys.argv[1]),))
    db.execute('CREATE TABLE preservation(value TEXT)')
    db.execute("INSERT INTO preservation VALUES ('owner data')")
"""
            backend.compose('run', '--rm', '--no-deps', '--entrypoint', 'python', 'web', '-c', seed, str(0 if args.publication_completion_only or args.schema_upgrade_only else 140 * 1024 * 1024))
            backend.activate(publish=True)
            backend.readiness(backend.web(), OLD, d.BASELINE_REVISION)
            if args.schema_upgrade_only:
                engine = d.Engine(backend)
                try:
                    engine.deploy(UPGRADE, UPGRADE_REV)
                except d.Failure as exc:
                    assert exc.reason == 'automatic_schema_upgrades_disabled'
                else:
                    raise AssertionError('Upgrade was enabled by default')
                backend.allow_upgrades = True
                result, code = engine.deploy(UPGRADE, UPGRADE_REV)
                assert code == 0 and result['phase'] == 'succeeded', result
                check_data(backend, ['owner data'], schema=7)
                # Ordinary schema-7 deployments need no upgrade permission.
                backend.allow_upgrades = False
                result, code = engine.deploy(UPGRADE, UPGRADE_REV)
                assert code == 0 and result['phase'] == 'succeeded', result
                check_data(backend, ['owner data'], schema=7)
                print('PASS: opt-in schema 6->7 migration, preservation, readiness and subsequent deployment', flush=True)
                return
            if args.publication_completion_only:
                publication_completion_smoke(backend)
                return
            assert int(backend.docker('exec', backend.web(), 'python', '-c',
                "import os; print(os.path.getsize('/app/data/nonprofits.db'))").stdout) > 128 * 1024 * 1024
            result, code = d.Engine(backend).deploy(NEW, REV)
            assert code == 0 and result['phase'] == 'succeeded', result
            check_data(backend, ['owner data'])
            print('PASS: >128 MiB baseline bootstrap, disk-backed CLI backup/rehearsal, readiness and deployment', flush=True)
            # Maintenance persists across application processes; reads stay available.
            backend.maintenance(True)
            code = """import urllib.request, urllib.error
try:
    urllib.request.urlopen(urllib.request.Request('http://127.0.0.1:5055/leads/0/contacts', data=b''), timeout=5)
except urllib.error.HTTPError as e: assert e.code == 503
else: raise AssertionError('Mutation accepted under maintenance')
"""
            backend.docker('exec', backend.web(), 'python', '-c', code)
            backend.maintenance(False)
            backend.select(OLD)
            backend.activate(publish=True)
            backend.fail_candidate = True
            result, code = d.Engine(backend).deploy(NEW, REV)
            assert code == 3 and result['phase'] == 'rolled_back', result
            check_data(backend, ['owner data', 'candidate write'])
            assert result['deployment_diagnostics']['http_status'] == 404
            print('PASS: real HTTP failure rolls back image while retaining committed candidate writes', flush=True)
            backend.fail_candidate = False
            backend.schema_change = True
            result, code = d.Engine(backend).deploy(NEW, REV)
            assert code == 3 and result['phase'] == 'aborted', result
            check_data(backend, ['owner data', 'candidate write'])
            print('PASS: schema-changing candidate rejected on isolated copy', flush=True)
            backend.schema_change = False
            backend.fail_start = True
            result, code = d.Engine(backend).deploy(NEW, REV)
            assert code == 3 and result['phase'] == 'rolled_back', result
            check_data(backend, ['owner data', 'candidate write'])
            print('PASS: failed startup restores previous image using current database', flush=True)
            backend.fail_start = False
            original = backend.activate
            def legacy_interruption(*, publish=False):
                original(publish=publish)
                if backend.chosen == OLD and not publish:
                    raise SystemExit(99)
            published_port = int(backend.inspect(backend.web())['NetworkSettings']['Ports']['5055/tcp'][0]['HostPort'])
            backend.fail_candidate = True
            backend.activate = legacy_interruption
            try:
                d.Engine(backend).deploy(NEW, REV)
            except SystemExit as exc:
                assert exc.code == 99
            else:
                raise AssertionError('Expected legacy activation interruption')
            item = backend.inspect(backend.web())
            assert item['State']['Running']
            assert not item['HostConfig'].get('PortBindings')
            assert not any(item['NetworkSettings']['Ports'].values())
            assert backend.gate.exists()
            assert d.Engine(backend).load()['phase'] == 'rolling_back'
            try:
                connection = socket.create_connection(('127.0.0.1', published_port), timeout=2)
            except OSError:
                pass
            else:
                connection.close()
                raise AssertionError('Legacy backend remained externally reachable')
            backend.readiness(backend.web(), OLD, d.BASELINE_REVISION)
            # The baseline ignores the application gate. Real isolation is Docker's
            # lack of published bindings, not an HTTP 503 from the application.
            backend.docker('exec', backend.web(), 'python', '-c',
                "import urllib.request,urllib.error; "
                "r=urllib.request.urlopen('http://127.0.0.1:5055/healthz',timeout=5); assert r.status==200")
            backend.activate = original
            backend.fail_candidate = False
            assert d.Engine(backend).recover()[1] == 3
            assert backend.inspect(backend.web())['HostConfig']['PortBindings']
            print('PASS: interrupted legacy activation remains unpublished; explicit recovery republishes', flush=True)
            original = backend.activate
            def interrupted(**kwargs):
                backend.docker('rm', '-f', backend.web())
                raise SystemExit(99)
            backend.activate = interrupted
            try:
                d.Engine(backend).deploy(NEW, REV)
            except SystemExit as exc:
                assert exc.code == 99
            else:
                raise AssertionError('Expected interrupted replacement')
            backend.activate = original
            assert backend.gate.exists()
            result, code = d.Engine(backend).recover()
            assert code == 3 and result['phase'] == 'rolled_back', result
            check_data(backend, ['owner data', 'candidate write', 'candidate write'])
            assert not backend.gate.exists()
            print('PASS: explicit recovery after interrupted container replacement', flush=True)
            publication_completion_smoke(backend)
        finally:
            for name in (backend.guard, backend.trial, backend.rehearsal): backend.remove(name)
            assert backend.project.startswith('lg-deploy-smoke-')
            backend.compose('down', '--volumes', '--remove-orphans')


if __name__ == '__main__':
    main()
