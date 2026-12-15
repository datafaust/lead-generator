#!/usr/bin/python3
"""Poll approved main publications; delegate all deployment to the installed engine."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys

REPO = 'datafaust/lead-generator'
API = 'https://api.github.com/repos/' + REPO
WORKFLOW_ID = 455666170
IMAGE = 'ghcr.io/' + REPO
UTILITY = '/usr/local/libexec/lead-generator-deploy'
STATE = Path('/var/lib/lead-generator-auto-deploy')
RELEASE = Path('/srv/lead-generator/deployment/release.env')
ENV = {'PATH': '/usr/bin:/bin', 'HOME': '/root', 'LANG': 'C.UTF-8'}
SHA = r'[0-9a-f]{40}'
DIGEST = r'sha256:[0-9a-f]{64}'


class Unavailable(Exception):
    pass


def command(args, timeout=30):
    if args[:2] != [UTILITY, 'deploy']:
        return subprocess.run(args, capture_output=True, text=True, timeout=timeout, env=ENV)
    # Give the engine SIGTERM so it can use its existing recovery path. If that
    # also times out, leave its lock/journal intact; pending suppresses retries.
    process = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True, env=ENV)
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.terminate()
        process.communicate(timeout=300)
        raise
    return subprocess.CompletedProcess(args, process.returncode, stdout, stderr)


def api(path):
    # curl supplies a total deadline (including body transfer), no implicit config,
    # credentials, redirects or unbounded retries. Next timer tick is the retry.
    result = command(['/usr/bin/curl', '-q', '--fail', '--silent', '--max-time', '15',
                      '--max-filesize', '2097152', '--proto', '=https',
                      '-H', 'Accept: application/vnd.github+json',
                      '-H', 'X-GitHub-Api-Version: 2022-11-28', API + '/' + path], 20)
    if result.returncode:
        raise Unavailable()
    return json.loads(result.stdout)


def protected(path):
    for item in (path, *path.parents):
        info = item.lstat()
        if item.is_symlink() or info.st_uid != 0 or info.st_mode & 0o022:
            raise Unavailable()


def save(path, state):
    temporary = path.with_suffix('.new')
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w') as stream:
        json.dump(state, stream, sort_keys=True)
        stream.write('\n')
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)
    fd = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def status():
    result = command([UTILITY, 'status'])
    if result.returncode:
        raise Unavailable()
    value = json.loads(result.stdout)
    if value['phase'] not in {'idle', 'succeeded', 'rolled_back', 'aborted'} or value['maintenance']:
        return False
    return True


def current():
    # Read the engine's selector; inspect only the locally installed immutable image.
    # The engine independently verifies the running container and admission policy.
    protected(RELEASE)
    line = RELEASE.read_text().splitlines()[0]
    prefix = 'LEAD_GENERATOR_IMAGE='
    image = line.removeprefix(prefix)
    if not line.startswith(prefix) or not re.fullmatch(re.escape(IMAGE) + '@' + DIGEST, image):
        raise Unavailable()
    result = command(['/usr/bin/docker', 'image', 'inspect', '--format',
                      '{{index .Config.Labels "org.opencontainers.image.revision"}}', image])
    revision = result.stdout.strip()
    if result.returncode or not re.fullmatch(SHA, revision):
        raise Unavailable()
    return revision


def candidate():
    revision = api('git/ref/heads/main')['object']['sha']
    if not re.fullmatch(SHA, revision):
        raise Unavailable()
    # Look at the newest run, including incomplete/failed reruns; never fall back
    # to an older success. Bounded query; absence safely waits for a later tick.
    runs = api(f'actions/workflows/{WORKFLOW_ID}/runs?branch=main&event=push&head_sha={revision}&per_page=1')['workflow_runs']
    if not runs:
        return None
    run = runs[0]
    if (run['workflow_id'] != WORKFLOW_ID or run['path'] != '.github/workflows/ci.yaml'
            or run['head_sha'] != revision or run['head_branch'] != 'main'
            or run['event'] != 'push' or run['status'] != 'completed'
            or run['conclusion'] != 'success' or run['repository']['full_name'] != REPO):
        return None
    url = f'https://github.com/{REPO}/actions/runs/{run["id"]}/attempts/{run["run_attempt"]}'
    statuses = api(f'commits/{revision}/statuses?per_page=100')
    # The latest status in this context is authoritative, even if invalid.
    publication = next((s for s in statuses if s['context'] == 'lead-generator/image'), None)
    if (not publication or publication['state'] != 'success'
            or publication['creator']['login'] != 'github-actions[bot]'
            or publication['target_url'] != url
            or not re.fullmatch(DIGEST, publication['description'] or '')):
        return None
    return {'revision': revision, 'image': IMAGE + '@' + publication['description'],
            'run': run['id'], 'attempt': run['run_attempt']}


def ahead(base, revision):
    return base == revision or api(f'compare/{base}...{revision}')['status'] == 'ahead'


def poll(path, state):
    if state['suspended']:
        return 'suspended'
    if not status():
        state['suspended'] = True
        save(path, state)
        return 'suspended'
    # A crash/timeout after intent was persisted must never retry an uncertain
    # deployment. Owner recovery remains explicit; retain failed revision forever.
    if state.get('pending'):
        state['failed'].append(state.pop('pending'))
        save(path, state)
    release = candidate()
    if not release:
        return 'no_release'
    revision = release['revision']
    deployed = current()
    if revision in state['failed'] or revision in {state['processed'], deployed}:
        return 'already_processed'
    if not ahead(state['processed'], revision) or not ahead(deployed, revision):
        return 'stale_release'
    # Refresh workflow, digest, main tip and local selector immediately before
    # invoking the utility. No deployment during an API outage or changed release.
    if candidate() != release or current() != deployed:
        return 'stale_release'
    if not status():
        state['suspended'] = True
        save(path, state)
        return 'suspended'
    state['pending'] = revision
    save(path, state)
    result = command([UTILITY, 'deploy', '--image', release['image'], '--revision', revision], 2400)
    if result.returncode == 75:
        del state['pending']
        save(path, state)
        return 'busy'
    try:
        output = json.loads(result.stdout)
    except ValueError:
        output = {}
    del state['pending']
    if result.returncode == 0 and output.get('phase') == 'succeeded':
        state['processed'] = revision
        outcome = 'deployed'
    else:
        state['failed'].append(revision)
        outcome = 'deployment_failed'
    save(path, state)
    if output.get('phase') == 'recovery_required' or not status():
        state['suspended'] = True
        outcome = 'suspended'
    save(path, state)
    return outcome


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--initialize', metavar='CURRENT_FULL_REVISION')
    parser.add_argument('--resume', action='store_true')
    parser.add_argument('--baseline', type=Path, help='Protected migration table-count baseline required for initialization')
    args = parser.parse_args()
    try:
        if os.geteuid() != 0:
            raise Unavailable()
        os.umask(0o077)
        protected(Path(__file__).absolute())
        protected(Path(UTILITY))
        protected(STATE)
        if STATE.stat().st_mode & 0o077:
            raise Unavailable()
        with (STATE / 'poll.lock').open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                print('busy')
                return 0
            path = STATE / 'state.json'
            if args.initialize:
                if path.exists() or not re.fullmatch(SHA, args.initialize) or not status() or current() != args.initialize:
                    raise Unavailable()
                if args.resume or args.baseline is None:
                    raise Unavailable()
                protected(args.baseline)
                result = command([UTILITY, 'verify-baseline', '--expected', str(args.baseline)])
                verification = json.loads(result.stdout)
                if (result.returncode or verification.get('phase') != 'baseline_verified'
                        or verification.get('revision') != args.initialize
                        or current() != args.initialize or not status()):
                    raise Unavailable()
                save(path, {'processed': args.initialize, 'failed': [], 'suspended': False})
                outcome = 'initialized'
            else:
                protected(path)
                if path.stat().st_mode & 0o077:
                    raise Unavailable()
                state = json.loads(path.read_text())
                if (not re.fullmatch(SHA, state['processed']) or type(state['suspended']) is not bool
                        or not isinstance(state['failed'], list)
                        or any(not re.fullmatch(SHA, s) for s in state['failed'])):
                    raise Unavailable()
                if args.resume:
                    if not status():
                        raise Unavailable()
                    state['suspended'] = False
                    save(path, state)
                    outcome = 'resumed'
                else:
                    outcome = poll(path, state)
            print(outcome)
            return 0
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError,
            Unavailable, subprocess.SubprocessError):
        # Leave pending intact on timeout/crash. Never log remote or utility text.
        print('check_unavailable_or_owner_inspection_required')
        return 1


if __name__ == '__main__':
    sys.exit(main())
