#!/usr/bin/python3
"""Owner-installed standard-release deployment; adapted from Procurement Guru. Stdlib only; never restores a database."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
import uuid

REPOSITORY = 'ghcr.io/datafaust/lead-generator'
CONTRACT = 'schema6-v1'
SCHEMA_CONTRACTS = {'schema6-v1': 6, 'schema7-v1': 7}
CONTRACT_LABEL = 'com.queenstechbros.lead-generator.state-contract'
MAINTENANCE_LABEL = 'com.queenstechbros.lead-generator.maintenance'
BASELINE_REVISION = '1bebc49c89f80df236061e29885822af8933659c'
DATABASE = '/app/data/nonprofits.db'
TERMINAL = {'succeeded', 'rolled_back', 'aborted'}


# Executed inside either approved image; stdlib only, including the legacy image.
# Output is a fixed JSON protocol. No exception text or HTTP body is emitted.
READINESS_PROBE = r'''
import json, socket, sqlite3, sys, time, urllib.error, urllib.request, urllib.parse
revision, integrity, budget, http_timeout, expected_schema = sys.argv[1:]
end = time.monotonic() + float(budget)
checks = []
def remaining():
    value = end - time.monotonic()
    if value <= 0: raise TimeoutError()
    return value

def check(stage, function, route=None):
    started = time.monotonic()
    item = {'stage': stage}
    if route: item['route'] = route
    try:
        remaining()
        result = function()
        if result is not None: item['http_status'] = result
        item['error_category'] = 'ok'
    except Exception as exc:
        category = 'check_failed'
        if isinstance(exc, urllib.error.HTTPError):
            category = 'http_error'
            item['http_status'] = exc.code
        elif isinstance(exc, (TimeoutError, socket.timeout)):
            category = 'deadline_exceeded' if time.monotonic() >= end else 'http_timeout'
        elif isinstance(exc, urllib.error.URLError):
            category = 'http_timeout' if isinstance(exc.reason, (TimeoutError, socket.timeout)) else 'transport_error'
        elif isinstance(exc, sqlite3.Error):
            category = 'deadline_exceeded' if time.monotonic() >= end else 'sqlite_error'
            code = getattr(exc, 'sqlite_errorcode', None)
            if type(code) is int: item['sqlite_code'] = code
            name = getattr(exc, 'sqlite_errorname', None)
            if name in {k for k in vars(sqlite3) if k.startswith('SQLITE_')}: item['sqlite_name'] = name
        elif isinstance(exc, AssertionError):
            category = {'readiness.healthz': 'health_mismatch', 'readiness.schema': 'schema_mismatch',
                        'readiness.integrity': 'integrity_failed', 'readiness.foreign_keys': 'foreign_keys_failed'}.get(stage, 'check_failed')
        elif isinstance(exc, (ValueError, KeyError, TypeError)):
            category = 'invalid_response'
        item['error_category'] = category
    item['elapsed_seconds'] = round(time.monotonic() - started, 3)
    checks.append(item)
    if item['error_category'] != 'ok':
        print(json.dumps(checks), flush=True)
        raise SystemExit(1)

def health():
    with urllib.request.urlopen('http://127.0.0.1:5055/healthz', timeout=min(float(http_timeout), remaining())) as r:
        h = json.loads(r.read(65536))
        assert h['status'] == 'ok' and h['revision'] == revision
        return r.status
check('readiness.healthz', health, '/healthz')
db = None
row = None
def connect():
    global db
    db = sqlite3.connect('file:/app/data/nonprofits.db?mode=ro', uri=True, timeout=min(5, remaining()))
    db.set_progress_handler(lambda: int(time.monotonic() >= end), 10000)
check('readiness.database', connect)
def schema(): assert db.execute('PRAGMA user_version').fetchone()[0] == int(expected_schema)
check('readiness.schema', schema)
if integrity == 'True':
    def validate(): assert db.execute('PRAGMA integrity_check').fetchall() == [('ok',)]
    check('readiness.integrity', validate)
    def foreign_keys(): assert not db.execute('PRAGMA foreign_key_check').fetchall()
    check('readiness.foreign_keys', foreign_keys)
def sample():
    global row
    row = db.execute('SELECT organization_id FROM organizations ORDER BY organization_id LIMIT 1').fetchone()
check('readiness.sample', sample)
checks[-1]['has_organization'] = bool(row)
db.close()
routes = [(p, p) for p in ('/', '/imports', '/research', '/readyz')]
if row: routes.append(('/leads/' + urllib.parse.quote(str(row[0]), safe=''), '/leads/<id>'))
for path, label in routes:
    def request():
        with urllib.request.urlopen('http://127.0.0.1:5055' + path, timeout=min(float(http_timeout), remaining())) as r:
            assert r.status == 200
            return r.status
    check('readiness.route', request, label)
print(json.dumps(checks), flush=True)
'''


REHEARSAL_PROBE = r'''import sqlite3,sys
with sqlite3.connect('file:/tmp/input.sqlite3?mode=ro',uri=True) as s:
    assert s.execute('PRAGMA user_version').fetchone()[0] == int(sys.argv[1])
    before=s.execute('SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY type,name').fetchall()
    with sqlite3.connect('/tmp/rehearsal.sqlite3') as d: s.backup(d)
import subprocess
subprocess.run(['nonprofit-leadgen', '--db', '/tmp/rehearsal.sqlite3', 'migrate'], check=True)
from nonprofit_leadgen.wsgi import application
application()
with sqlite3.connect('/tmp/rehearsal.sqlite3') as d:
    assert d.execute('PRAGMA user_version').fetchone()[0] == int(sys.argv[2])
    if sys.argv[1] == sys.argv[2]:
        assert d.execute('SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY type,name').fetchall() == before
    assert d.execute('PRAGMA integrity_check').fetchall() == [('ok',)]
    assert not d.execute('PRAGMA foreign_key_check').fetchall()
'''


def probe_diagnostics(output):
    """Validate the helper protocol; unrecognized output is never forwarded."""
    stages = {'readiness.healthz', 'readiness.database', 'readiness.schema', 'readiness.integrity',
              'readiness.foreign_keys', 'readiness.sample', 'readiness.route'}
    routes = {'/healthz', '/', '/imports', '/research', '/readyz', '/leads/<id>'}
    categories = {'ok', 'http_error', 'http_timeout', 'deadline_exceeded', 'transport_error',
                  'sqlite_error', 'health_mismatch', 'schema_mismatch', 'integrity_failed',
                  'foreign_keys_failed', 'check_failed', 'invalid_response'}
    try:
        if len(output) > 16384: return []
        values = json.loads(output)
        if not isinstance(values, list) or not 1 <= len(values) <= 12: return []
        clean = []
        for value in values:
            if value['stage'] not in stages or value['error_category'] not in categories: return []
            elapsed = value['elapsed_seconds']
            if type(elapsed) not in (int, float) or not 0 <= elapsed <= 180: return []
            item = {k: value[k] for k in ('stage', 'error_category', 'elapsed_seconds')}
            if 'route' in value:
                if value['route'] not in routes: return []
                item['route'] = value['route']
            if 'http_status' in value:
                if type(value['http_status']) is not int or not 100 <= value['http_status'] <= 599: return []
                item['http_status'] = value['http_status']
            if 'has_organization' in value:
                if type(value['has_organization']) is not bool: return []
                item['has_organization'] = value['has_organization']
            if type(value.get('sqlite_code')) is int and 0 <= value['sqlite_code'] <= 65535:
                item['sqlite_code'] = value['sqlite_code']
            if value.get('sqlite_name') in {k for k in vars(sqlite3) if k.startswith('SQLITE_')}:
                item['sqlite_name'] = value['sqlite_name']
            clean.append(item)
        return clean
    except (ValueError, KeyError, TypeError):
        return []

class Failure(Exception):
    def __init__(self, reason, code=1, *, stage=None, error_category=None, details=None):
        super().__init__(reason)
        self.reason, self.code = reason, code
        self.stage, self.error_category = stage, error_category
        self.details = details or {}

    def diagnostics(self):
        return {**({'stage': self.stage, 'error_category': self.error_category} if self.stage else {}),
                **self.details}


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse normally echoes rejected arguments, which may contain secrets.
        raise Failure('invalid_arguments', 2)


def identity(image, revision):
    if not re.fullmatch(re.escape(REPOSITORY) + r'@sha256:[0-9a-f]{64}', image or ''):
        raise Failure('invalid_image_reference', 2)
    if not re.fullmatch(r'[0-9a-f]{40}', revision or ''):
        raise Failure('invalid_revision', 2)


def image_schema(labels):
    schema = SCHEMA_CONTRACTS.get(labels.get(CONTRACT_LABEL))
    if schema is None:
        raise Failure('unestablished_state_compatibility', 2)
    return schema


def compatible(image, revision, labels, *, candidate=False):
    identity(image, revision)
    if labels.get('org.opencontainers.image.source') != 'https://github.com/datafaust/lead-generator':
        raise Failure('image_source_mismatch', 2)
    if labels.get('org.opencontainers.image.revision') != revision:
        raise Failure('image_revision_mismatch', 2)
    if not candidate and revision == BASELINE_REVISION and labels.get(CONTRACT_LABEL) == CONTRACT:
        return
    image_schema(labels)
    if labels.get(MAINTENANCE_LABEL) != '1':
        raise Failure('unestablished_state_compatibility', 2)


def atomic(path, value, mode=0o600):
    """Replace + fsync file and parent: journal/marker must survive a power failure."""
    temporary = path.with_name(path.name + '.new')
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, mode)
    try:
        with os.fdopen(fd, 'w') as stream:
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        sync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def verify_backup(path, expected_schema=6):
    with sqlite3.connect(path.as_uri() + '?mode=ro', uri=True) as db:
        if db.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
            raise Failure('backup_integrity_failed')
        if db.execute('PRAGMA foreign_key_check').fetchall():
            raise Failure('backup_foreign_keys_failed')
        if db.execute('PRAGMA user_version').fetchone()[0] != expected_schema:
            raise Failure('backup_schema_unsupported')
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


@contextmanager
def host_lock(path):
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Failure('deployment_busy', 75) from None
        yield
    finally:
        os.close(fd)


def protected(path):
    """All executable/configuration inputs and ancestors must be root-controlled."""
    path = path.absolute()
    for item in (path, *path.parents):
        stat = item.lstat()
        if item.is_symlink() or stat.st_uid != 0 or stat.st_mode & 0o022:
            raise Failure('unsafe_installation_permissions', 2)


class Docker:
    def __init__(self, root=Path('/srv/lead-generator')):
        self.root = root
        self.state = root / 'deployment'
        self.gate = self.state / 'gate' / 'maintenance'
        self.project = 'lead-generator-production'
        self.volume = 'lead-generator-production_state'
        self.guard = 'lead-generator-production-deployment-backup'
        self.trial = 'lead-generator-production-deployment-trial'
        self.rehearsal = 'lead-generator-production-deployment-rehearsal'
        self.files = [root / 'compose.yaml']
        override = root / 'compose.override.yaml'
        if override.exists() or override.is_symlink():
            self.files.append(override)
        self.files.append(self.state / 'compose.deployment.yaml')
        self.isolation = self.state / 'compose.isolated.yaml'
        self.backup_work = self.state / 'backup-scratch'

    def run(self, args, *, timeout=90, check=True):
        # Labels describe the operation, never argv values or configuration.
        if str(args[0]) == '/usr/bin/docker':
            verb = str(args[1]) if len(args) > 1 else 'unknown'
            stage = 'docker.' + (verb if verb in {'compose', 'exec', 'run', 'pull', 'container', 'image', 'volume', 'rm', 'ps'} else 'command')
            if verb in {'container', 'image', 'volume'} and len(args) > 2 and args[2] == 'inspect':
                stage += '.inspect'
            if verb == 'compose':
                stage += '.' + next((str(a) for a in args[2:] if str(a) in {'config', 'ps', 'stop', 'run', 'up'}), 'command')
        else:
            stage = 'command'
        started = time.monotonic()
        try:
            result = subprocess.run(args, cwd=self.root, env={
                'PATH': '/usr/bin:/bin', 'HOME': '/root', 'LANG': 'C.UTF-8'},
                capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise Failure('command_timeout', stage=stage, error_category='timeout',
                          details={'elapsed_seconds': round(time.monotonic()-started, 3)}) from None
        except OSError as exc:
            raise Failure('command_start_failed', stage=stage, error_category='process_error',
                          details={'errno': exc.errno}) from None
        if check and result.returncode:
            # Never return stderr/stdout, argv, config contents or exception text.
            raise Failure('command_failed', stage=stage, error_category='command_failure',
                          details={'exit_code': result.returncode,
                                   'elapsed_seconds': round(time.monotonic()-started, 3)})
        return result

    def docker(self, *args, **kwargs):
        deadline = getattr(self, '_readiness_deadline', None)
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise Failure('readiness_failed', stage='readiness.overall', error_category='deadline_exceeded')
            kwargs['timeout'] = min(kwargs.get('timeout', 90), remaining)
        return self.run(['/usr/bin/docker', *map(str, args)], **kwargs)

    def compose(self, *args, isolated=None, **kwargs):
        command = ['compose', '--project-name', self.project, '--project-directory', self.root,
                   '--env-file', self.state / 'release.env']
        for file in self.files:
            command.extend(['-f', file])
        if isolated is None:
            isolated = self.gate.exists()
        if isolated:
            command.extend(['-f', self.isolation])
        return self.docker(*command, *args, **kwargs)

    def inspect(self, name, kind='container'):
        return json.loads(self.docker(kind, 'inspect', name).stdout)[0]

    def web(self, *, allow_absent=False):
        ids = self.compose('ps', '--all', '--quiet', 'web').stdout.split()
        if not ids and allow_absent:
            return None
        if len(ids) != 1:
            raise Failure('expected_one_web_container')
        return ids[0]

    def validate_mounts(self, container, gate_required=False):
        mounts = self.inspect(container)['Mounts']
        data = [m for m in mounts if m['Destination'] == '/app/data']
        config = [m for m in mounts if m['Destination'] == '/run/config']
        if len(data) != 1 or data[0].get('Name') != self.volume or not data[0]['RW']:
            raise Failure('production_volume_mismatch')
        if len(config) != 1 or config[0]['Source'] != str(self.root / 'config') or config[0]['RW']:
            raise Failure('configuration_mount_mismatch')
        if gate_required:
            gate = [m for m in mounts if m['Destination'] == '/run/lg-deployment']
            if len(gate) != 1 or gate[0]['Source'] != str(self.gate.parent) or gate[0]['RW']:
                raise Failure('maintenance_mount_mismatch')

    def preflight(self):
        stage = 'paths'
        try:
            for path in [Path(__file__), self.state, self.state / 'gate',
                         self.state / 'release.env', self.root / 'config', self.isolation, *self.files]:
                protected(path)
            for path in (self.root / 'config').rglob('*'):
                protected(path)
            stage = 'volume'
            volume = self.inspect(self.volume, 'volume')
            if volume['Driver'] != 'local' or volume.get('Options'):
                raise Failure('nonlocal_state_volume')
            stage = 'compose.render'
            config = json.loads(self.compose('config', '--format', 'json', isolated=False).stdout)
            stage = 'compose.identity'
            if config.get('name') != self.project or config['volumes']['state']['name'] != self.volume:
                raise Failure('compose_project_or_volume_mismatch')
            for service in ('web',):
                stage = 'compose.services.' + service
                definition = config['services'][service]
                if (definition.get('network_mode') == 'host' or definition['image'] != self.selected()
                        or definition['user'] != '10001:10001'):
                    raise Failure('compose_runtime_mismatch')
                if definition['environment'].get('LEAD_GENERATOR_DB') != DATABASE:
                    raise Failure('compose_database_mismatch')
                if (definition['environment'].get('LEAD_GENERATOR_REVIEW_DIRECTORY') != ''
                        or definition['environment'].get('LEAD_GENERATOR_OLLAMA_ENABLED') != 'false'):
                    raise Failure('unsafe_web_mode')
                gate = [m for m in definition['volumes'] if m['target'] == '/run/lg-deployment']
                if (len(gate) != 1 or gate[0]['source'] != str(self.gate.parent)
                        or not gate[0].get('read_only') or definition['environment'].get(
                            'LEAD_GENERATOR_MAINTENANCE_FILE') != '/run/lg-deployment/maintenance'):
                    raise Failure('maintenance_gate_not_installed')
            stage = 'compose.listener'
            ports = config['services']['web'].get('ports', [])
            if (len(ports) != 1 or ports[0].get('host_ip') != '127.0.0.1'
                    or str(ports[0].get('published')) != '5055' or ports[0]['target'] != 5055):
                raise Failure('unsafe_web_listener')
            stage = 'compose.isolation'
            isolated = json.loads(self.compose('config', '--format', 'json', isolated=True).stdout)
            if isolated['services']['web'].get('ports'):
                raise Failure('isolation_ports_not_removed')
            config['services']['web'].pop('ports', None)
            isolated['services']['web'].pop('ports', None)
            if isolated != config:
                raise Failure('isolation_configuration_mismatch')
        except Failure as exc:
            exc.stage = 'preflight.' + stage
            exc.error_category = {'command_failed': 'command_failure',
                                  'command_timeout': 'timeout'}.get(exc.reason, 'validation_failed')
            raise
        except (OSError, ValueError, KeyError, TypeError, IndexError, KeyboardInterrupt) as exc:
            if isinstance(exc, KeyError):
                category = 'missing_field'
            elif isinstance(exc, UnicodeError):
                category = 'invalid_encoding'
            elif isinstance(exc, json.JSONDecodeError):
                category = 'invalid_json'
            elif isinstance(exc, OSError):
                category = 'filesystem_or_process_error'
            elif isinstance(exc, (TypeError, IndexError)):
                category = 'invalid_structure'
            elif isinstance(exc, KeyboardInterrupt):
                category = 'interrupted'
            else:
                category = 'invalid_value'
            # Do not include exception messages, keys, paths, config or subprocess output.
            raise Failure('preflight_failed', 4, stage='preflight.' + stage,
                          error_category=category) from None

    def automatic_schema_upgrades(self):
        path = self.state / 'schema-upgrades.env'
        if not path.exists() and not path.is_symlink():
            return False
        protected(path)
        value = path.read_text()
        if value not in {'ALLOW_AUTOMATIC_SCHEMA_UPGRADES=true\n',
                         'ALLOW_AUTOMATIC_SCHEMA_UPGRADES=false\n'}:
            raise Failure('invalid_schema_upgrade_configuration', 2)
        return value == 'ALLOW_AUTOMATIC_SCHEMA_UPGRADES=true\n'

    def database_schema(self, image):
        # Reuse the network-disabled read-only helper. Never start an application
        # against current data until its schema compatibility is established.
        self.start_backup_helper(image)
        try:
            return int(self.docker('exec', self.guard, 'python', '-c',
                "import sqlite3; "
                "db=sqlite3.connect('file:/app/data/nonprofits.db?mode=ro',uri=True); "
                "print(db.execute('PRAGMA user_version').fetchone()[0])").stdout)
        finally:
            self.remove_backup_helper()

    def migrate(self):
        # Only called after backup/rehearsal, with web stopped and ports absent.
        self.compose('run', '--rm', '-T', '--no-deps', '--pull', 'never',
                     '--name', self.trial, '--entrypoint', 'nonprofit-leadgen', 'web',
                     '--db', DATABASE, 'migrate', timeout=180)

    def selected(self):
        lines = (self.state / 'release.env').read_text().splitlines()
        expected = [f'LEAD_GENERATOR_CONFIG_DIR={self.root}/config', 'LEAD_GENERATOR_PORT=5055']
        if len(lines) != 3 or lines[1:] != expected or not lines[0].startswith('LEAD_GENERATOR_IMAGE='):
            raise Failure('unsafe_release_configuration', 2)
        image = lines[0].split('=', 1)[1]
        identity(image, '0' * 40)
        return image

    def select(self, image):
        identity(image, '0' * 40)
        atomic(self.state / 'release.env', f'LEAD_GENERATOR_IMAGE={image}\n'
               f'LEAD_GENERATOR_CONFIG_DIR={self.root}/config\nLEAD_GENERATOR_PORT=5055\n')

    def metadata(self, image, pull=False):
        if pull:
            self.docker('pull', image, timeout=600)
        item = self.inspect(image, 'image')
        if image not in item.get('RepoDigests', []):
            raise Failure('image_digest_not_present')
        return item['Config'].get('Labels') or {}

    def current(self):
        image = self.selected()
        container = self.inspect(self.web())
        expected = self.inspect(image, 'image')
        if container['Image'] != expected['Id'] or container['Config']['Image'] != image:
            raise Failure('current_image_configuration_mismatch')
        self.validate_mounts(container['Id'])
        return image, expected['Config']['Labels']['org.opencontainers.image.revision']

    def maintenance(self, enabled):
        if enabled:
            atomic(self.gate, 'deployment\n', 0o644)
        else:
            self.gate.unlink(missing_ok=True)
            sync_directory(self.gate.parent)

    def start_backup_helper(self, image):
        # The web is stopped and the host lock excludes every installed writer.
        # This helper has no configuration, credentials, network or published ports.
        self.prepare_scratch(self.backup_work)
        self.docker('run', '-d', '--name', self.guard, '--network', 'none', '--read-only',
                    '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges', '--user', '10001:10001',
                    '--memory', '512m', '--cpus', '1', '--pids-limit', '128',
                    '--mount', f'type=volume,src={self.volume},dst=/app/data,readonly',
                    '--mount', f'type=bind,src={self.backup_work},dst=/tmp', '--entrypoint', 'python', image,
                    '-c', 'import time; time.sleep(1800)')

    def stop_web(self, *, allow_absent=False):
        container = self.web(allow_absent=allow_absent)
        if container is None:
            return
        self.validate_mounts(container)
        self.compose('stop', '--timeout', '40', 'web', timeout=60)
        remaining = self.web(allow_absent=allow_absent)
        if remaining is None:
            return
        if remaining != container:
            raise Failure('web_container_changed')
        if self.inspect(container)['State']['Running']:
            raise Failure('web_not_quiescent')

    def backup(self, destination, *, expected_schema=6):
        self.docker('exec', self.guard, 'nonprofit-leadgen', '--db', DATABASE,
                    'backup', '--output', '/tmp/backup.sqlite3', timeout=180)
        # Docker's archive/cp API does not reliably expose tmpfs contents. Stream
        # through exec directly into a private file; never capture DB bytes in logs.
        try:
            with destination.open('xb') as stream:
                result = subprocess.run(['/usr/bin/docker', 'exec', self.guard, 'cat', '/tmp/backup.sqlite3'],
                    stdout=stream, stderr=subprocess.DEVNULL, timeout=180,
                    env={'PATH': '/usr/bin:/bin', 'HOME': '/root', 'LANG': 'C.UTF-8'})
                if result.returncode:
                    raise Failure('backup_copy_failed')
        except subprocess.TimeoutExpired:
            raise Failure('backup_copy_timeout') from None
        os.chmod(destination, 0o600)
        with destination.open('rb') as stream:
            os.fsync(stream.fileno())
        sync_directory(destination.parent)
        try:
            return verify_backup(destination, expected_schema)
        except sqlite3.Error:
            raise Failure('backup_verification_failed') from None

    def remove(self, name):
        self.docker('rm', '-f', name, check=False)
        if self.docker('container', 'inspect', name, check=False).returncode == 0:
            raise Failure('temporary_container_cleanup_failed')

    def remove_backup_helper(self):
        self.remove(self.guard)
        if self.backup_work.exists():
            shutil.rmtree(self.backup_work)

    def capacity(self):
        # Read-only live sizing before stopping web. Include allocated DB pages,
        # file size and WAL; no contents leave the host.
        code = """import os,sqlite3
with sqlite3.connect('file:/app/data/nonprofits.db?mode=ro',uri=True) as db:
    size = db.execute('PRAGMA page_count').fetchone()[0] * db.execute('PRAGMA page_size').fetchone()[0]
print(max(size, os.path.getsize('/app/data/nonprofits.db')) + (os.path.getsize('/app/data/nonprofits.db-wal') if os.path.exists('/app/data/nonprofits.db-wal') else 0))
"""
        size = int(self.docker('exec', self.web(), 'python', '-c', code).stdout)
        if size <= 0:
            raise Failure('invalid_database_size', 2)
        self.require_capacity(size, copies=6)

    def require_capacity(self, size, *, copies):
        # Backup, two rehearsal copies, journal and SQLite work space, plus slack.
        if shutil.disk_usage(self.state).free < copies * size + 64 * 1024 * 1024:
            raise Failure('insufficient_deployment_storage', 2)

    def prepare_scratch(self, work):
        work.mkdir(mode=0o700)
        os.chown(work, 10001, 10001)

    def rehearse(self, image, backup, *, source_schema=6, target_schema=6):
        # Disk-backed scratch avoids both tmpfs size and memory ceilings. Recheck
        # after backup in case the database grew or host free space changed.
        self.require_capacity(backup.stat().st_size, copies=5)
        work = backup.parent / 'rehearsal'
        self.prepare_scratch(work)
        self.docker('run', '-d', '--name', self.rehearsal, '--network', 'none', '--read-only',
                    '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges', '--user', '10001:10001',
                    '--mount', f'type=bind,src={self.root}/config,dst=/run/config,readonly',
                    '--memory', '512m', '--cpus', '1', '--pids-limit', '128',
                    '--mount', f'type=bind,src={work},dst=/tmp', '--entrypoint', 'python',
                    '-e', 'LEAD_GENERATOR_ENV_FILE=/run/config/app.env',
                    '-e', 'LEAD_GENERATOR_REVIEW_DIRECTORY=',
                    '-e', 'LEAD_GENERATOR_OLLAMA_ENABLED=false',
                    '-e', 'LEAD_GENERATOR_DB=/tmp/rehearsal.sqlite3',
                    image, '-c', 'import time; time.sleep(600)')
        try:
            with backup.open('rb') as stream:
                result = subprocess.run(['/usr/bin/docker', 'exec', '-i', self.rehearsal, 'python', '-c',
                    "import sys,shutil; f=open('/tmp/input.sqlite3','wb'); shutil.copyfileobj(sys.stdin.buffer,f); f.close()"],
                    stdin=stream, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180,
                    env={'PATH': '/usr/bin:/bin', 'HOME': '/root', 'LANG': 'C.UTF-8'})
                if result.returncode:
                    raise Failure('rehearsal_copy_failed')
            self.docker('exec', self.rehearsal, 'python', '-c', REHEARSAL_PROBE, source_schema, target_schema, timeout=180)
        except (Failure, subprocess.TimeoutExpired):
            raise Failure('candidate_initialization_or_schema_rejected', 2) from None
        finally:
            self.remove(self.rehearsal)
            shutil.rmtree(work)

    def trial_start(self):
        # Compose run does not publish service ports. Essential routes are checked
        # before either a legacy rollback image or the new image becomes reachable.
        self.compose('run', '-d', '--no-deps', '--pull', 'never', '--name', self.trial,
                     'web', timeout=90)
        self.validate_mounts(self.trial)

    def readiness(self, container, image, revision, *, integrity=True):
        # Includes mount/image checks, startup health polling, SQL and all routes.
        previous = getattr(self, '_readiness_deadline', None)
        self._readiness_deadline = time.monotonic() + 180
        try:
            return self._readiness(container, image, revision, integrity=integrity)
        finally:
            self._readiness_deadline = previous

    def _readiness(self, container, image, revision, *, integrity=True):
        # The installed baseline predates the gate; only that recorded revision
        # may be inspected before its first overlay-backed replacement.
        self.validate_mounts(container, gate_required=revision != BASELINE_REVISION)
        item = self.inspect(container)
        if item['Image'] != self.inspect(image, 'image')['Id'] or item['Config']['Image'] != image:
            raise Failure('running_image_mismatch')
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            state = self.inspect(container)['State']
            if not state['Running']:
                raise Failure('web_startup_failed', stage='readiness.startup', error_category='container_exited')
            if state.get('Health', {}).get('Status') == 'healthy':
                break
            time.sleep(.5)
        else:
            raise Failure('container_health_timeout', stage='readiness.startup', error_category='health_timeout')
        remaining = max(0.001, self._readiness_deadline - time.monotonic() - 0.25)
        result = self.docker('exec', container, 'python', '-c', READINESS_PROBE,
                             revision, str(integrity), str(remaining), '15', str(image_schema(self.metadata(image))), check=False,
                             timeout=remaining + 0.25)
        checks = probe_diagnostics(result.stdout)
        if not checks:
            raise Failure('readiness_failed', stage='readiness.probe', error_category='invalid_probe_output',
                          details={'exit_code': result.returncode})
        failure = next((c for c in checks if c['error_category'] != 'ok'), None)
        if result.returncode or failure:
            failure = failure or {'stage': 'readiness.probe', 'error_category': 'probe_exit'}
            raise Failure('readiness_failed', stage=failure['stage'], error_category=failure['error_category'],
                          details={**{k: v for k, v in failure.items() if k not in {'stage', 'error_category'}},
                                   'exit_code': result.returncode, 'checks': checks})
        # A truncated but valid prefix must not silently skip required checks.
        expected = ['readiness.healthz', 'readiness.database', 'readiness.schema']
        if integrity: expected += ['readiness.integrity', 'readiness.foreign_keys']
        expected += ['readiness.sample']
        routes = ['/', '/imports', '/research', '/readyz']
        sample = next((c for c in checks if c['stage'] == 'readiness.sample'), {})
        if sample.get('has_organization'): routes += ['/leads/<id>']
        if ([c['stage'] for c in checks[:len(expected)]] != expected
                or 'has_organization' not in sample
                or [c['stage'] for c in checks[len(expected):]] != ['readiness.route'] * len(routes)
                or [c.get('route') for c in checks[len(expected):]] != routes):
            raise Failure('readiness_failed', stage='readiness.probe', error_category='invalid_probe_output')
        return checks

    def activate(self, *, publish=False):
        self.compose('up', '-d', '--no-build', '--pull', 'never', '--no-deps',
                     '--force-recreate', 'web', timeout=90, isolated=not publish)

    def configuration_inputs(self):
        # Rediscover optional inputs even within the same process.
        files = [self.root / 'compose.yaml', self.state / 'compose.deployment.yaml', self.isolation]
        override = self.root / 'compose.override.yaml'
        if override.exists() or override.is_symlink():
            files.append(override)
        flag = self.state / 'schema-upgrades.env'
        if flag.exists() or flag.is_symlink():
            files.append(flag)
        return [*files, *sorted(path for path in (self.root / 'config').rglob('*')
                               if path.is_file() or path.is_symlink())]

    def snapshot(self, directory):
        inputs = self.configuration_inputs()
        for index, file in enumerate([*inputs, self.state / 'release.env']):
            shutil.copyfile(file, directory / f'config-{index}')
            os.chmod(directory / f'config-{index}', 0o600)
            with (directory / f'config-{index}').open('rb') as stream:
                os.fsync(stream.fileno())
        sync_directory(directory)
        # Private snapshots may contain secrets; no content is logged or rendered.
        return {str(file): hashlib.sha256(file.read_bytes()).hexdigest() for file in inputs}

    def verify_baseline(self, expected):
        """Owner-provided migration counts must match the running canonical database."""
        protected(expected)
        if expected.stat().st_size > 16384:
            raise Failure('invalid_count_baseline', 2)
        value = json.loads(expected.read_text())
        if (not isinstance(value, dict) or set(value) != {'schema', 'counts'}
                or type(value['schema']) is not int or value['schema'] != 6
                or not isinstance(value['counts'], dict) or len(value['counts']) != 21
                or any(not re.fullmatch(r'[a-z_]+', k) or type(v) is not int or v < 0
                       for k, v in value['counts'].items())):
            raise Failure('invalid_count_baseline', 2)
        self.preflight()
        journal = Engine(self).load()
        if self.gate.exists() or (journal and journal['phase'] not in TERMINAL):
            raise Failure('interrupted_transaction_requires_recovery', 4)
        image, revision = self.current()
        compatible(image, revision, self.metadata(image))
        self.readiness(self.web(), image, revision)
        code = '''import json
from contextlib import closing
from nonprofit_leadgen.migrations import read_only, version
from nonprofit_leadgen.wsgi import REQUIRED_TABLES
with closing(read_only('/app/data/nonprofits.db')) as db:
    db.execute('BEGIN')
    counts = {t: db.execute('SELECT count(*) FROM "' + t + '"').fetchone()[0] for t in sorted(REQUIRED_TABLES)}
    print(json.dumps({'schema': version(db), 'counts': counts}))
'''
        actual = json.loads(self.docker('exec', self.web(), 'python', '-c', code).stdout)
        if actual != value:
            raise Failure('production_counts_do_not_match_migration_baseline', 2)
        return {'phase': 'baseline_verified', 'revision': revision}

    def configuration_matches(self, journal):
        if {str(path) for path in self.configuration_inputs()} != set(journal['configuration']):
            raise Failure('deployment_configuration_changed', 4)
        for file, digest in journal['configuration'].items():
            protected(Path(file))
            if hashlib.sha256(Path(file).read_bytes()).hexdigest() != digest:
                raise Failure('deployment_configuration_changed', 4)


class Engine:
    def __init__(self, backend):
        self.b = backend
        self.path = backend.state / 'transaction.json'

    def load(self):
        return json.loads(self.path.read_text()) if self.path.exists() else None

    def save(self, journal, phase):
        journal.update(phase=phase, updated_at=datetime.now(timezone.utc).isoformat())
        value = json.dumps(journal, sort_keys=True) + '\n'
        atomic(Path(journal['directory']) / 'journal.json', value)
        atomic(self.path, value)

    def status(self):
        journal = self.load()
        return {'phase': journal['phase'] if journal else 'idle',
                'transaction': journal.get('id') if journal else None,
                'maintenance': self.b.gate.exists() or bool(journal and journal.get('publication_pending')),
                'publication_pending': bool(journal and journal.get('publication_pending')),
                'reason': journal.get('recovery_reason', journal.get('reason')) if journal else None,
                'deployment_reason': journal.get('reason') if journal else None,
                'recovery_reason': journal.get('recovery_reason') if journal else None,
                'deployment_diagnostics': journal.get('deployment_diagnostics') if journal else None,
                'recovery_diagnostics': journal.get('recovery_diagnostics') if journal else None,
                'image': journal.get('image') if journal else None,
                'revision': journal.get('revision') if journal else None,
                'updated_at': journal.get('updated_at') if journal else None}

    def finish(self, journal, phase):
        # Commit the readiness-checked outcome BEFORE exposing any image, including
        # the legacy baseline. A killed engine leaves unpublished web or an already
        # committed release. Never roll back this decision after publication starts.
        journal['publication_pending'] = True
        self.save(journal, phase)
        return self.publish(journal)

    def publish(self, journal):
        try:
            self.b.activate(publish=True)
            image, revision = ((journal['image'], journal['revision']) if journal['phase'] == 'succeeded'
                               else (journal['old_image'], journal['old_revision']))
            journal.setdefault('readiness', {})['published_web'] = self.b.readiness(self.b.web(), image, revision)
            self.b.maintenance(False)
            journal['publication_pending'] = False
            self.save(journal, journal['phase'])
        except (Failure, OSError, ValueError, KeyboardInterrupt):
            return self.publication_failure(journal)
        return {'phase': journal['phase'], 'transaction': journal['id'],
                'reason': journal.get('reason'), 'deployment_reason': journal.get('reason'),
                'recovery_reason': journal.get('recovery_reason'),
                'deployment_diagnostics': journal.get('deployment_diagnostics'),
                'readiness': journal.get('readiness', {})}, 0

    def publication_failure(self, journal):
        # replace() may have succeeded even though save() raised (including TERM
        # or directory fsync failure). Only the canonical journal decides whether
        # stopping web leaves a transaction that explicit recovery can resume.
        pending = None
        phase = journal['phase']
        try:
            recorded = self.load()
            if (recorded and recorded.get('id') == journal['id']
                    and recorded.get('phase') in TERMINAL
                    and type(recorded.get('publication_pending')) is bool):
                phase, pending = recorded['phase'], recorded['publication_pending']
        except (OSError, ValueError, KeyboardInterrupt):
            pass
        if pending is True:
            try:
                self.b.stop_web(allow_absent=True)
            except (Failure, OSError, KeyboardInterrupt):
                pass
        # Completed or unreadable state must not trigger an unrecoverable stop.
        # Keep the ready release alive; report uncertainty without claiming fsync
        # succeeded. Unknown state requires owner inspection, not guessed history.
        return {'phase': phase, 'publication_pending': pending,
                'reason': ('publication_requires_recovery' if pending is True
                           else 'publication_completion_requires_inspection')}, 4

    def deploy(self, image, revision):
        identity(image, revision)
        self.b.preflight()
        previous = self.load()
        if (previous and (previous['phase'] not in TERMINAL or previous.get('publication_pending'))) or self.b.gate.exists():
            raise Failure('interrupted_transaction_requires_recovery', 4)
        old_image, old_revision = self.b.current()
        old_labels = self.b.metadata(old_image)
        labels = self.b.metadata(image, pull=True)
        compatible(old_image, old_revision, old_labels)
        compatible(image, revision, labels, candidate=True)
        source_schema, target_schema = image_schema(old_labels), image_schema(labels)
        upgrade = source_schema != target_schema
        if target_schema < source_schema:
            raise Failure('schema_downgrade_unsupported', 2)
        allow_upgrades = self.b.automatic_schema_upgrades()
        if upgrade and not allow_upgrades:
            raise Failure('automatic_schema_upgrades_disabled', 2)
        self.b.capacity()
        transaction = uuid.uuid4().hex
        directory = self.b.state / 'transactions' / transaction
        directory.mkdir(mode=0o700, parents=True)
        sync_directory(directory.parent)
        sync_directory(self.b.state)
        journal = dict(id=transaction, image=image, revision=revision, old_image=old_image,
                       old_revision=old_revision, touched=False,
                       quiesced=False, source_schema=source_schema, target_schema=target_schema,
                       directory=str(directory), configuration=self.b.snapshot(directory))
        self.save(journal, 'prepared')
        try:
            self.b.maintenance(True)
            # Journal intent first. SIGKILL after stopping web must not be mistaken
            # for a harmless preflight failure on explicit recovery.
            journal['quiesced'] = True
            self.save(journal, 'quiescing')
            self.b.stop_web()
            self.b.start_backup_helper(old_image)
            self.save(journal, 'backing_up')
            backup = directory / 'database.sqlite3'
            journal['backup_sha256'] = self.b.backup(backup, expected_schema=source_schema)
            self.b.remove_backup_helper()
            self.save(journal, 'rehearsing')
            self.b.rehearse(image, backup, source_schema=source_schema, target_schema=target_schema)
            journal['touched'] = True
            self.save(journal, 'candidate_starting')
            self.b.select(image)
            if upgrade:
                self.save(journal, 'migrating')
                self.b.migrate()
                if self.b.database_schema(image) != target_schema:
                    raise Failure('migration_schema_mismatch')
            self.b.trial_start()
            journal.setdefault('readiness', {})['candidate_trial'] = self.b.readiness(self.b.trial, image, revision)
            self.b.remove(self.b.trial)
            self.save(journal, 'activating')
            self.b.activate()
            journal['readiness']['candidate_web'] = self.b.readiness(self.b.web(), image, revision)
            self.save(journal, 'validated')
            return self.finish(journal, 'succeeded')
        except (Failure, OSError, ValueError, KeyboardInterrupt) as exc:
            try:
                recorded = self.load()
            except (OSError, ValueError, KeyboardInterrupt):
                return self.publication_failure(journal)
            if recorded and recorded.get('id') == journal['id'] and recorded.get('phase') in TERMINAL:
                # A late interruption after finish/publish must never rewrite a
                # committed decision as recovery_required and roll its image back.
                return self.publication_failure(journal)
            journal['reason'] = exc.reason if isinstance(exc, Failure) else 'deployment_interrupted'
            journal['deployment_diagnostics'] = exc.diagnostics() if isinstance(exc, Failure) else {}
            self.save(journal, 'recovery_required')
            result, code = self.recover(journal)
            if isinstance(exc, Failure) and exc.code == 75 and result['phase'] == 'aborted':
                code = 75
            return result, code

    def recover(self, journal=None):
        journal = journal or self.load()
        if not journal or (journal['phase'] in TERMINAL and not journal.get('publication_pending')):
            raise Failure('no_interrupted_transaction', 2)
        if journal['phase'] in TERMINAL:
            try:
                self.b.preflight()
                self.b.configuration_matches(journal)
                return self.publish(journal)
            except (Failure, OSError, ValueError, KeyboardInterrupt):
                return self.publication_failure(journal)
        try:
            self.b.preflight()
            self.b.configuration_matches(journal)
            compatible(journal['old_image'], journal['old_revision'], self.b.metadata(journal['old_image']))
            if journal['touched']:
                compatible(journal['image'], journal['revision'], self.b.metadata(journal['image']), candidate=True)
            self.b.maintenance(True)
            # Remove only fixed temporary containers; never the state volume.
            self.b.remove(self.b.rehearsal)
            self.b.remove(self.b.trial)
            self.b.remove_backup_helper()
            if not journal['quiesced']:
                # Pre-quiescence failures leave the existing web alone.
                result, code = self.finish(journal, 'aborted')
                return result, code or 3
            self.b.stop_web(allow_absent=True)
            self.save(journal, 'rolling_back')
            old_schema = image_schema(self.b.metadata(journal['old_image']))
            if self.b.database_schema(journal['old_image']) != old_schema:
                raise Failure('current_database_incompatible_with_previous_image', 4)
            self.b.select(journal['old_image'])
            self.b.remove_backup_helper()
            # Startup and integrity against CURRENT data establish that returning
            # to the previous image is possible, without restoring any backup.
            self.b.trial_start()
            journal.setdefault('readiness', {})['recovery_trial'] = self.b.readiness(self.b.trial, journal['old_image'], journal['old_revision'])
            self.b.remove(self.b.trial)
            self.b.activate()
            journal['readiness']['recovery_web'] = self.b.readiness(self.b.web(), journal['old_image'], journal['old_revision'])
            phase = 'rolled_back' if journal['touched'] else 'aborted'
            result, code = self.finish(journal, phase)
            return result, code or 3
        except (Failure, OSError, ValueError, KeyboardInterrupt) as exc:
            try:
                recorded = self.load()
            except (OSError, ValueError, KeyboardInterrupt):
                return self.publication_failure(journal)
            if recorded and recorded.get('id') == journal['id'] and recorded.get('phase') in TERMINAL:
                return self.publication_failure(journal)
            self.b.maintenance(True)
            try:
                self.b.remove(self.b.trial)
                self.b.stop_web(allow_absent=True)
                self.b.remove_backup_helper()
            except (Failure, OSError):
                pass
            journal['recovery_reason'] = exc.reason if isinstance(exc, Failure) else 'recovery_interrupted'
            journal['recovery_diagnostics'] = exc.diagnostics() if isinstance(exc, Failure) else {}
            if isinstance(exc, Failure):
                journal.update(exc.diagnostics())
            self.save(journal, 'recovery_required')
            return {'phase': 'recovery_required', 'transaction': journal['id'],
                    'reason': journal['recovery_reason'],
                    'deployment_reason': journal.get('reason'),
                    'recovery_reason': journal['recovery_reason'],
                    'deployment_diagnostics': journal.get('deployment_diagnostics'),
                    'recovery_diagnostics': journal['recovery_diagnostics'],
                    **(exc.diagnostics() if isinstance(exc, Failure) else {})}, 4


def main(argv=None):
    parser = Parser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    deploy = commands.add_parser('deploy')
    deploy.add_argument('--image', required=True)
    deploy.add_argument('--revision', required=True)
    commands.add_parser('status')
    commands.add_parser('recover')
    baseline = commands.add_parser('verify-baseline')
    baseline.add_argument('--expected', required=True, type=Path)
    try:
        args = parser.parse_args(argv)
    except Failure as exc:
        print(json.dumps({'phase': 'rejected', 'reason': exc.reason}))
        return exc.code
    try:
        if os.geteuid() != 0:
            raise Failure('owner_root_invocation_required', 2)
        os.umask(0o077)
        backend = Docker()
        protected(Path(__file__))
        protected(backend.state)
        # Convert TERM into recoverable control flow. KILL/power loss is handled
        # by the durable journal + persistent gate, never by optimistic cleanup.
        def interrupted(signum, frame):
            raise KeyboardInterrupt
        signal.signal(signal.SIGTERM, interrupted)
        if args.command == 'status':
            print(json.dumps(Engine(backend).status(), sort_keys=True))
            return 0
        with host_lock(backend.state / 'deployment.lock'):
            engine = Engine(backend)
            if args.command == 'verify-baseline':
                result, code = backend.verify_baseline(args.expected), 0
            elif args.command == 'recover':
                result, code = engine.recover()
            else:
                result, code = engine.deploy(args.image, args.revision)
        print(json.dumps(result, sort_keys=True))
        return code
    except Failure as exc:
        print(json.dumps({'phase': 'rejected', 'reason': exc.reason, **exc.diagnostics()}))
        return exc.code
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, KeyboardInterrupt):
        print(json.dumps({'phase': 'failed', 'reason': 'operator_inspection_required'}))
        return 4


if __name__ == '__main__':
    sys.exit(main())
