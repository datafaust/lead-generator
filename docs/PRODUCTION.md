# Production packaging — Lead Generator

For the subsequent owner-installed LG4 release engine/poller, see
[automatic deployment](AUTOMATIC_DEPLOYMENT.md). Its installation and production
count verification are separate from these original packaging rehearsals.

This packages the existing application for owner-controlled private hosting. It
reuses Procurement Guru's pinned Python/uv image, Gunicorn, Compose hardening and
CI image promotion pattern. Internal package/module names, `nonprofit-leadgen`
and the canonical `data/nonprofits.db` remain unchanged. No deployment, scheduler,
release poller, sending integration or production migration is installed here.

## Runtime and configuration

The image runs one Gunicorn worker with four threads at `0.0.0.0:5055` inside the
container. Compose publishes **only `127.0.0.1:5055`** on the host. The owner can
later place Tailscale Serve HTTPS in front of that loopback endpoint. There is no
application login: restrict Tailscale access to the trusted operator; do not expose
the backend publicly or enable Funnel. No proxy headers are required or trusted by
the application to select allowed hosts or CSRF origins.

Compose uses a named `state` volume at `/app/data` and a required read-only external
configuration directory at `/run/config`. Set these Compose inputs in the launching
shell or a separate owner-managed Compose environment file:

```sh
export COMPOSE_PROJECT_NAME=lead-generator
export LEAD_GENERATOR_CONFIG_DIR=/srv/lead-generator/config
export LEAD_GENERATOR_IMAGE=ghcr.io/datafaust/lead-generator@sha256:REPLACE_WITH_VALIDATED_DIGEST
# Optional: LEAD_GENERATOR_PORT=5055; local builds default to lead-generator:local.
```

Create the protected config directory and `app.env` before starting anything. The
container's UID/GID **10001:10001** must be able to traverse/read them; restrict
access to that identity and the owner (for example directory 0750/file 0640 with
an appropriate owner/group). Compose refuses to create a missing host directory.
An empty `app.env` is valid for loopback-only access. Typical contents are:

```dotenv
LEAD_GENERATOR_ALLOWED_HOSTS=lead-generator.example-tailnet.ts.net
LEAD_GENERATOR_OLLAMA_ENABLED=false
```

Allowed hosts are comma-separated exact DNS names, without schemes, ports,
wildcards or leading dots. Localhost addresses are always allowed. For HTTPS on
port 8443, the browser must reach `https://HOST:8443` and Serve must preserve
`Host: HOST:8443`. CSRF checks accept that exact HTTPS authority and a valid form
token, while rejecting another hostname or port. They do not trust
`X-Forwarded-Host`. The same-origin referrer policy preserves form Origin headers
while withholding referrers from external links. Restarting the worker invalidates old form tokens; reload forms.
Do not increase worker count without revisiting the process-local token.

`LEAD_GENERATOR_ENV_FILE` explicitly selects the dotenv file (Compose sets
`/run/config/app.env`). It must exist, be UTF-8 and at most 64 KiB. Only existing
provider settings and the documented `LEAD_GENERATOR_*` application settings are
loaded, literally, without interpolation. Exported/container variables win.
`LEAD_GENERATOR_DB` selects the WSGI database; Compose fixes it to
`/app/data/nonprofits.db`. Optional `LEAD_GENERATOR_REVIEW_DIRECTORY` selects a
prepared M7/M8 workspace and its `review.db`; use stable container paths and mount
all source/evidence/journal dependencies. Historical absolute paths are not
rewritten automatically and can prevent approval.

Gunicorn defaults local Ollama generation **off**; the local development viewer
retains its existing default. Saved drafts remain readable/editable. Explicit
`LEAD_GENERATOR_OLLAMA_ENABLED=true` permits the legacy local generator, but no
Ollama service or host-network bridge is included. No provider key is required for
hosting, health, browsing or review; no hosted inference endpoint is added. Leave
credentials absent for the initial web installation.

The runtime is non-root, with a read-only root filesystem, 64 MiB `/tmp`, dropped
capabilities, no-new-privileges, bounded container logs and resource limits matching
Procurement Guru. Keep all mutable state under `/app/data`. Size limits are an
initial web configuration, not a validated configuration for future research jobs.

## Database preparation, backup and rollback

Startup never migrates an existing database and fails on missing/incompatible
state. Before invoking application helpers, WSGI opens the selected database
read-only and checks the supported schema, all 21 required application tables
and SQLite `quick_check`. Missing, zero-byte, unrelated, corrupt, unsupported-schema
and incomplete databases are rejected without initialization or migration. This
production preflight leaves CLI initialization, explicit migration and interactive
development behavior unchanged. It is not a complete evidence/accounting audit;
keep writers stopped during restoration and startup to avoid concurrent replacement.
Explicitly seed the volume with a **verified isolated backup**, owned by
UID/GID 10001, before starting web. An empty volume intentionally fails startup.
For a separately approved operational migration, stop web and all writers first,
then use the existing CLI in one-off containers:

```sh
docker compose run --rm --no-deps --entrypoint nonprofit-leadgen web \
  --db /app/data/nonprofits.db backup --output /app/data/backups/pre-schema6.db
docker compose run --rm --no-deps --entrypoint nonprofit-leadgen web \
  --db /app/data/nonprofits.db migrate
docker compose up --no-build --wait --wait-timeout 60 web
```

Use a unique backup filename. The existing helper uses SQLite's backup API and
checks integrity/foreign keys. Preserve organization/contact/outreach history and
compare original columns, not just counts, during migration rehearsal. Keep backups
outside the state volume as well; `docker compose down --volumes` destroys that
volume. The smoke script uses this command only for its own disposable project.

`/healthz` is liveness with package version and image revision. `/readyz` checks
read-only access, the supported schema and representative application tables;
missing/corrupt/incompatible databases return sanitized HTTP 503 without creating
a replacement. Docker health uses `/readyz`. It is not a full integrity, writable
disk, free-space or M7 evidence/accounting audit.

Persist canonical SQLite, complete active workspaces, evidence/verification receipts,
append-only billing journals, allowance/configuration files and accounting sidecars.
SQLite and companion files share the writable directory. Quiesce writers for a
consistent backup of related database/filesystem state. Database rollback alone
must never roll back external charges or permit ambiguous requests to be retried.
Older schema-2 application images reject schema 6; restoration may lose later user
changes. Test the chosen image/schema/workspace combination before rollback.
There is no cross-job/deployment maintenance lock in this packaging change: the
owner must stop writers before maintenance. No job scheduling is enabled.

## CI and local verification

```sh
uv sync --locked --extra web
uv run --locked --extra web python scripts/test-offline.py
docker build --build-arg REVISION=local-review --tag lead-generator:local .
scripts/smoke-docker.sh
```

The regression runner blocks socket connections and avoids checkout credentials.
Optional retained-history tests skip in a fresh checkout without private artifacts.
Their local fixture resolves the renamed checkout before checking original hashes;
only temporary copies are rebased. Original artifacts and production accounting
are unchanged.

Docker smoke creates a unique Compose project and synthetic schema-2 state. It
checks real Gunicorn startup rejection and unchanged files for invalid databases,
backup/migration/restoration, actual Gunicorn routes/static files, exact host
and HTTPS-origin restrictions (including port 8443), CSRF rejection, disabled Ollama,
non-root/read-only runtime and committed data across container recreation. It
removes only its own containers, volume and synthetic configuration.

CI runs on pull requests and main pushes, with pinned actions and locked Python
3.12 dependencies. Main publication receives the exact validated Docker image as
a short-lived artifact, then pushes `ghcr.io/datafaust/lead-generator:sha-COMMIT` and
reports its immutable digest. Deploy by digest; tags alone are not immutable. PRs
have no package-write job. Repository/package permissions and the first hosted
GitHub Actions/GHCR execution still need verification after independent review.

## Acceptance and remaining boundaries

Initial viewer hosting can precede M8 live acceptance. Keep paid pipeline execution,
automated jobs and canonical contact acceptance integration disabled until their
separate authorization/acceptance. Existing evidence, source restrictions,
suppression and human recipient/message review remain mandatory.

Local rehearsal results are recorded in PLAN.md. Actual Tailscale TLS termination,
server installation, owner backups/rollback procedures and hosted CI publication
remain untested here. Historical M7 workspaces still need deliberate relocation
review; this change does not rewrite their manifests or financial bindings.

## Security review

- **Data in/out:** image build receives allowlisted application code/configuration
  schemas and locked dependency metadata only. Private SQLite/evidence and config
  stay on local mounts; inference is disabled by default and credentials optional.
  Dependency/image downloads use the same registries as Procurement Guru. CI is
  configured to publish application images to GHCR only after main validation.
- **Threats reviewed:** secret inclusion in image context, host-header forgery,
  cross-origin mutations, Unicode/missing CSRF tokens, proxy-header spoofing,
  missing database creation, schema mismatch, unsafe configuration interpolation,
  filesystem privileges and private artifact integrity. Controls include an
  allowlisted context, exact hosts/origins, existing tokens, bounded literal config,
  explicit migrations, read-only probes, non-root runtime and isolated test state.
- **Approval needed:** operational migration/installation/deployment, public exposure,
  any live experiment and each outbound contact/message retain their existing gates.
- **Residual risk:** trusted operator/filesystem access is required. Runtime controls
  and automated tests do not guarantee security. No live quality, conversion,
  Tailscale/server or hosted publishing claim is made. No full image vulnerability
  scan is included; review before sensitive installation.

### Schema 7 preparation and review foundation

Schema 7 adds empty `preparation_runs` and `prospect_reviews` tables. It does not
start preparation or change approval workflows. Startup and ordinary database opens
reject an older schema; they do not migrate it. After separate operational approval,
the owner must stop all writers, take and verify a fresh backup, rehearse the explicit
`nonprofit-leadgen --db PATH migrate` command on an isolated restore, check integrity,
foreign keys and retained data, then migrate the operational database and restart.
Use a new backup filename and retain the prior image and backup for rollback.
Existing M7/M8 review databases also need an explicit backup and migration before
use with this version; migration preserves their frozen reviews and events.

The LG4 automatic deployment engine is pinned to the `schema6-v1` contract and
requires schema 6 in its readiness, rehearsal and baseline checks. It rejects this
schema-changing release. An owner must separately update and validate the deployment
contract and migration procedure before enabling automatic deployment of schema 7;
merging this change alone does not perform that work.
