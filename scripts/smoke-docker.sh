#!/usr/bin/env bash
# Disposable synthetic state only. Never mount the checkout's data or credentials.
set -euo pipefail
cd "$(dirname "$0")/.."
export LEAD_GENERATOR_IMAGE="${LEAD_GENERATOR_IMAGE:-lead-generator:local}"
export LEAD_GENERATOR_PORT="${LEAD_GENERATOR_PORT:-15055}"
export COMPOSE_PROJECT_NAME="lg-smoke-$$"
export LEAD_GENERATOR_CONFIG_DIR
LEAD_GENERATOR_CONFIG_DIR=$(mktemp -d)
cleanup() {
  result=$?
  if [ "$result" -ne 0 ]; then docker compose logs --tail 80 web || true; fi
  docker compose down --volumes --remove-orphans
  rm -rf "$LEAD_GENERATOR_CONFIG_DIR"
  exit "$result"
}
trap cleanup EXIT
chmod 755 "$LEAD_GENERATOR_CONFIG_DIR"
cat > "$LEAD_GENERATOR_CONFIG_DIR/app.env" <<'ENV'
LEAD_GENERATOR_ALLOWED_HOSTS=serve.example.test
ENV
chmod 644 "$LEAD_GENERATOR_CONFIG_DIR/app.env"
docker compose config --quiet
# Real Gunicorn must fail before initializing invalid production state.
docker compose run --rm --no-deps -T --entrypoint python web - <<'PY'
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
from nonprofit_leadgen.storage import connect

with tempfile.TemporaryDirectory(dir='/app/data', prefix='startup-rejections-') as directory:
    root = Path(directory)
    for failure in ('missing', 'empty', 'unrelated', 'corrupt', 'older', 'newer', 'missing_table'):
        path = root / (failure + '.db')
        if failure == 'empty':
            path.touch()
        elif failure == 'corrupt':
            path.write_bytes(b'not a SQLite database')
        elif failure == 'unrelated':
            with sqlite3.connect(path) as db:
                db.execute('CREATE TABLE unrelated(value TEXT)')
                db.execute('PRAGMA user_version=7')
        elif failure != 'missing':
            connect(path).close()
            with sqlite3.connect(path) as db:
                if failure == 'missing_table':
                    db.execute('DROP TABLE research_runs')
                else:
                    db.execute('PRAGMA user_version=' + ('2' if failure == 'older' else '8'))
        def snapshot():
            return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in root.iterdir()}
        before = snapshot()
        env = {**os.environ, 'LEAD_GENERATOR_DB': str(path)}
        env.pop('LEAD_GENERATOR_REVIEW_DIRECTORY', None)
        result = subprocess.run([
            'gunicorn', '--bind', '127.0.0.1:5055', '--workers', '1',
            'nonprofit_leadgen.wsgi:application()',
        ], env=env, capture_output=True, timeout=15)
        assert result.returncode == 3, (failure, result.returncode)
        assert b'Production database' in result.stderr, failure
        assert snapshot() == before, failure
print('Gunicorn rejected invalid databases without changing files')
PY
# Build a synthetic schema-2 database, then use the existing backup/migration CLI.
docker compose run --rm --no-deps -T --entrypoint python web - <<'PY'
from nonprofit_leadgen import migrations
from nonprofit_leadgen.storage import connect
migrations.MIGRATIONS = migrations.MIGRATIONS[:2]
with connect('/app/data/nonprofits.db') as db:
    db.execute("INSERT INTO organizations(organization_id,name,date_ingested,contact_verification_status,lead_qualification_status) VALUES('smoke','Synthetic organization','2026-12-15','none','unreviewed')")
PY
docker compose run --rm --no-deps --entrypoint nonprofit-leadgen web --db /app/data/nonprofits.db backup --output /app/data/pre-migration.db
docker compose run --rm --no-deps --entrypoint nonprofit-leadgen web --db /app/data/nonprofits.db migrate
# Already-present schema-7 packets must be visible at normal startup, without setup in web.
docker compose run --rm --no-deps -T --entrypoint python web - <<'PYREVIEW'
from nonprofit_leadgen.storage import connect, persist_organization
from nonprofit_leadgen.campaigns import enroll
from nonprofit_leadgen.synthetic_reviews import prepare
ids = []
with connect('/app/data/nonprofits.db') as db:
    for index in range(5):
        oid = persist_organization(db, dict(name=f'Synthetic review business {index}',
            category='accounting firm',city='Queens',state='NY',zip_code='11101'))
        db.execute("UPDATE organizations SET organization_type='private_business' WHERE organization_id=?", (oid,))
        enroll(db, oid, 'business_paid')
        ids.append(oid)
    db.commit()
prepare('/app/data/nonprofits.db', ids, apply=True)
PYREVIEW
docker compose up --no-build --wait --wait-timeout 60 web
docker compose exec -T web python - <<'PY'
import http.client
import os
from pathlib import Path
import re
import sqlite3
import urllib.parse
assert os.getuid() == 10001
assert not os.environ.get('OPENROUTER_API_KEY')
status = Path('/proc/self/status').read_text()
assert 'CapEff:\t0000000000000000' in status and 'NoNewPrivs:\t1' in status
try:
    Path('/app/rootfs-write-test').touch()
except OSError:
    pass
else:
    raise AssertionError('Root filesystem must be read-only')
# Real HTTP requests to Gunicorn, including TLS termination on port 8443.
conn = http.client.HTTPConnection('127.0.0.1', 5055, timeout=10)
def request(method, path, host='serve.example.test:8443', origin=None, form=None, extra=None):
    headers = {'Host': host, **(extra or {})}
    if origin is not None:
        headers['Origin'] = origin
    if form is not None:
        headers['Content-Type'] = 'application/x-www-form-urlencoded'
    conn.request(method, path, urllib.parse.urlencode(form) if form is not None else None, headers)
    response = conn.getresponse()
    if response.status == 200:
        assert response.getheader('Referrer-Policy') == 'same-origin'
    return response.status, response.read()
for path in ('/healthz', '/readyz', '/', '/imports', '/research', '/leads/smoke', '/reviews', '/static/style.css', '/static/outreach.js'):
    assert request('GET', path)[0] == 200, path
for host in ('localhost', '127.0.0.1', 'serve.example.test', 'serve.example.test:8443'):
    assert request('GET', '/healthz', host)[0] == 200
for host in ('evil.test', 'sub.serve.example.test'):
    assert request('GET', '/healthz', host, extra={'X-Forwarded-Host': 'serve.example.test'})[0] == 400
_, body = request('GET', '/leads/smoke')
assert b'Local draft generation is disabled' in body
csrf = re.search(rb'name="csrf_token" value="([^"]+)"', body)[1].decode()
form = dict(csrf_token=csrf, sent_at='2026-12-15T10:00')
for origin, token in [('https://evil.test', csrf), ('https://serve.example.test', csrf),
                      ('https://serve.example.test:9443', csrf), ('https://serve.example.test:8443', ''),
                      ('https://serve.example.test:8443', 'wrong')]:
    assert request('POST', '/leads/smoke/contacts', origin=origin, form={**form, 'csrf_token': token})[0] == 403
assert request('POST', '/leads/smoke/drafts', form={'csrf_token': csrf})[0] == 403
assert request('POST', '/leads/smoke/contacts', origin='https://serve.example.test:8443', form=form)[0] == 303
_, queue = request('GET', '/reviews')
assert queue.count(b'fabricated review fixture') == 5
for review_id in range(1, 6):
    code, review = request('GET', f'/reviews/{review_id}')
    assert code == 200 and b'DO NOT SEND' in review and b'unaccepted' in review
    assert request('POST', f'/reviews/{review_id}', form={'csrf_token': csrf, 'action': 'draft_approve'})[0] == 409
with sqlite3.connect('/app/data/nonprofits.db') as db:
    for oid, draft_id in db.execute('SELECT organization_id,draft_id FROM prospect_reviews'):
        code, draft = request('GET', f'/leads/{oid}?draft={draft_id}')
        assert code == 200 and b'DO NOT SEND' in draft and b'id="copy-draft"' not in draft
        assert request('POST', f'/leads/{oid}/drafts/{draft_id}/edit',
                       form={'csrf_token': csrf, 'subject': 'edited', 'body': 'edited'})[0] == 403
conn.close()
with sqlite3.connect('/app/data/pre-migration.db') as db:
    assert db.execute('PRAGMA user_version').fetchone()[0] == 2
    assert db.execute('SELECT count(*) FROM organizations').fetchone()[0] == 1
    with sqlite3.connect('/app/data/restored.db') as restored:
        db.backup(restored)
        assert restored.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
        assert restored.execute('SELECT count(*) FROM organizations').fetchone()[0] == 1
PY
docker compose up --no-build --force-recreate --wait --wait-timeout 60 web
docker compose exec -T web python - <<'PY'
import json
import sqlite3
import urllib.request
from pathlib import Path
with sqlite3.connect('/app/data/nonprofits.db') as db:
    assert db.execute('PRAGMA user_version').fetchone()[0] == 7
    assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    assert not db.execute('PRAGMA foreign_key_check').fetchall()
    assert db.execute('SELECT count(*) FROM organizations').fetchone()[0] == 6
    assert db.execute('SELECT count(*) FROM email_contacts').fetchone()[0] == 1
with urllib.request.urlopen('http://127.0.0.1:5055/readyz', timeout=5) as response:
    assert json.load(response) == {'status': 'ready', 'schema': 7}
with urllib.request.urlopen('http://127.0.0.1:5055/reviews', timeout=5) as response:
    assert response.read().count(b'fabricated review fixture') == 5
# Readiness notices a missing database; liveness stays independent, no empty DB created.
p = Path('/app/data/nonprofits.db')
p.rename(p.with_suffix('.held'))
try:
    with urllib.request.urlopen('http://127.0.0.1:5055/healthz', timeout=5) as response:
        assert response.status == 200
    try:
        urllib.request.urlopen('http://127.0.0.1:5055/readyz', timeout=5)
    except urllib.error.HTTPError as error:
        assert error.code == 503
    else:
        raise AssertionError('Missing database must fail readiness')
    assert not p.exists()
finally:
    p.with_suffix('.held').rename(p)
print('Docker smoke passed: schema migration/restore, routes, TLS origins, persistence, runtime controls')
PY
