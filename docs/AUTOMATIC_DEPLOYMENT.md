# LG4 — automatic production deployment

Adapted from Procurement Guru's installed deployment engine and its
`feat/pg-m7-auto-deploy` poller/receipt implementation. No deployment or host changes
are performed by development/CI. The owner installs reviewed scripts once; the
scripts never update themselves or the installed Compose/configuration files.

Target: qtb-server (`100.113.232.19`), `/srv/lead-generator`, project
`lead-generator-production`, existing volume `lead-generator-production_state`,
loopback backend 5055, existing Tailscale HTTPS 8443. The starting revision is
`1bebc49c89f80df236061e29885822af8933659c`. Preserve existing Tailscale access controls.

## Release admission and state safety

The existing validate job still tests and smoke-tests the exact image transferred
to publication. Only main pushes publish. After pushing, the publish job records a
`lead-generator/image` commit status containing the immutable digest and exact
run/attempt URL. It uses the job's ephemeral `GITHUB_TOKEN` with `packages: write`
and `statuses: write`; PR validation has no publishing credentials.

The five-minute poller reads public GitHub metadata without a token. It requires
the current main tip, successful completed main-push workflow `455666170`
(`.github/workflows/ci.yaml`), matching repository, bot-created successful receipt
and exact run/attempt. It rechecks immediately before delegation. Older successes
cannot override an incomplete rerun or invalid newest receipt. Only descendants of
both the processed and currently selected revisions qualify. API outages/rate
limits defer deployment; public metadata reads have bounded deadlines/size. If the
repository becomes private, stop and review a separate credential change.

The root-installed engine pulls only `ghcr.io/datafaust/lead-generator@sha256:...`,
checks local digest presence, OCI source/revision, `schema6-v1` state contract and
maintenance support. It uses a host flock, atomic/fsynced journals and a persistent
maintenance gate. Web mutations return 503 under the gate; reads remain available.
The original baseline is permitted as the previous image without the new gate
label. No other legacy candidate exception is allowed.

Under that lock, the engine drains/stops web, invokes the existing CLI's verified
`backup` through a network-disabled helper, and saves a private durable host copy.
The candidate runs `nonprofit-leadgen --db /tmp/rehearsal.sqlite3 migrate` and WSGI
startup on an isolated copy, with no production volume or network. Any changed
schema or schema version is rejected. **Automatic LG4 releases retain schema 6**;
future schema upgrades need a separately reviewed maintenance procedure.

An unpublished trial against current data must pass image/mount checks, health,
integrity/foreign keys, schema, list/research/imports/readiness and sample detail
routes. Activation repeats readiness before clearing maintenance. Failure returns
to the previous image against the **current database**, with the same checks.
The engine never restores a backup or overwrites configuration. If compatibility,
integrity or recovery is uncertain, web stays stopped/gated and the journal requires
explicit owner recovery. Committed candidate writes survive image rollback.

LG has no installed nightly ingestion/background-worker scheduler to inhibit.
All manual database writers must remain stopped during deployment. Do not add jobs
outside this host lock; revisit coordination before introducing them. The overlay
selects canonical mode and disables Ollama without changing `config/app.env`.
Keep workspaces, evidence, journals and accounting bindings in the existing state;
LG4 does not relocate them or enable paid pipeline execution.

## Owner installation (after independent review)

These steps have not been run on production. Use a reviewed checkout. Docker
Engine/Compose, systemd, `/usr/bin/python3` and `/usr/bin/curl` are already used by
the reference architecture; no pip packages are needed on the host. Development
agents and CI receive no SSH, Docker-host, sudo, GHCR pull or deployment credentials.
Existing owner-managed registry authentication stays on the host under root.

1. Keep all manual writers stopped. Record the current running immutable digest,
   revision, volume and configuration mounts. Preserve the existing base
   `compose.yaml`, optional `compose.override.yaml`, protected `config/`, volume and
   Tailscale configuration. Compare the engine's rendered configuration with the
   running installation; reconcile other custom overrides before installing.
   The utility always passes its explicit project, release env and Compose files.
   Stop using stale checkout `.env` selectors for production commands.
2. Install the reviewed files and protected directories:

   ```sh
   sudo install -d -o root -g root -m 0700 /srv/lead-generator/deployment /var/lib/lead-generator-auto-deploy
   sudo install -d -o root -g root -m 0755 /srv/lead-generator/deployment/gate
   sudo install -o root -g root -m 0755 scripts/deploy-production.py /usr/local/libexec/lead-generator-deploy
   sudo install -o root -g root -m 0755 scripts/auto-deploy.py /usr/local/libexec/lead-generator-auto-deploy
   sudo install -o root -g root -m 0644 deploy/production/compose.deployment.yaml /srv/lead-generator/deployment/compose.deployment.yaml
   sudo install -o root -g root -m 0644 deploy/systemd/lead-generator-auto-deploy.service deploy/systemd/lead-generator-auto-deploy.timer /etc/systemd/system/
   ```

   Installed scripts, configuration and ancestors must be regular root-controlled
   paths without group/other write permission or symlinks. Retain container UID/GID
   10001 read access to protected application configuration. Do not overwrite it.
3. Create root-only `deployment/release.env` with exactly these three literal lines,
   substituting the **actual current immutable digest** (not a tag). Do not reset
   an existing selector, transaction or polling history on later installations:

   ```dotenv
   LEAD_GENERATOR_IMAGE=ghcr.io/datafaust/lead-generator@sha256:CURRENT_VERIFIED_DIGEST
   LEAD_GENERATOR_CONFIG_DIR=/srv/lead-generator/config
   LEAD_GENERATOR_PORT=5055
   ```

4. **Verify production counts before enabling automation.** Prepare protected
   `deployment/migration-counts.json` from the verified schema-6 migration baseline,
   with exactly `schema` (integer 6) and `counts` (all 21 application table names,
   nonnegative integer counts). The 21 names are listed in `wsgi.REQUIRED_TABLES`.
   Do not generate expected counts from the current production database: that
   would merely compare production with itself. Preserve the original baseline;
   investigate and explicitly reconcile any legitimate subsequent writes before
   supplying a reviewed expected-count file. No baseline values are fabricated or
   distributed with this implementation.

   ```sh
   sudo /usr/local/libexec/lead-generator-deploy verify-baseline --expected /srv/lead-generator/deployment/migration-counts.json
   sudo /usr/local/libexec/lead-generator-auto-deploy --initialize 1bebc49c89f80df236061e29885822af8933659c --baseline /srv/lead-generator/deployment/migration-counts.json
   ```

   Initialization repeats live read-only count verification and checks the current
   revision, then atomically creates polling state. Any missing/mismatched baseline
   prevents initialization; existing state cannot be overwritten. If production
   has advanced, use its independently verified full revision. **Production counts
   have not been verified by this implementation task; enabling remains blocked
   until these owner-run checks succeed.**
5. Only after successful initialization and owner acceptance:

   ```sh
   sudo systemctl daemon-reload
   sudo systemctl enable --now lead-generator-auto-deploy.timer
   systemctl list-timers lead-generator-auto-deploy.timer
   sudo journalctl -u lead-generator-auto-deploy.service -n 20 --no-pager
   ```

   First receipt publication, root/systemd integration, registry pulls and the
   resulting HTTPS `:8443` installation require owner-run acceptance. The initial
   eligible main release may be the LG4 merge commit itself.

## Operation and recovery

Disable the timer and wait for its service to finish before manual maintenance:
`sudo systemctl disable --now lead-generator-auto-deploy.timer`. Disabling the
timer does not interrupt an active deployment. Never use `down --volumes` on
production. Keep backups outside the Docker volume, monitor disk space and retain
protected/off-host backups; LG4 performs no automatic pruning or uploads.

`lead-generator-deploy status` reports sanitized phase/reason/readiness diagnostics.
`recover` explicitly reconciles an interrupted transaction using its recorded
previous image and current data. Preserve the gate, journal, transaction backups
and current data; do not delete them to bypass recovery. Configuration hash changes
block recovery. If it cannot safely return to the previous image, investigate
before separately authorized manual recovery; assess possible lost writes first.

Engine exit codes: 0 success; 1 command failure; 2 rejected input/compatibility;
3 safely aborted or image rolled back; 4 recovery/inspection required; 75 lock busy.
The poller defers busy attempts, durably suppresses failed or uncertain revisions,
and suspends on nonterminal engine state. Ship a corrected main commit instead of
retrying failed images. After explicit successful recovery, use
`lead-generator-auto-deploy --resume` to clear suspension without clearing failure
history. Resume does not deploy. Re-enable the timer only after owner review.
A 40-minute deployment timeout requests TERM/recovery, with five more minutes;
KILL/power loss leaves durable intent for explicit recovery. Logs never contain raw
subprocess output, configuration, credentials, database bytes or remote API text.

## Local verification

Focused offline tests: `tests/test_auto_deploy.py`, `tests/test_deployment.py`,
`tests/test_production.py`, plus existing configuration/web/foundation tests.
The disposable Docker harness uses a random project, synthetic organizations,
local images and no published ports/systemd/registry access:

```sh
git archive 1bebc49c89f80df236061e29885822af8933659c | docker build --build-arg REVISION=1bebc49c89f80df236061e29885822af8933659c -t lead-generator:lg4-baseline -
docker build --build-arg REVISION=1111111111111111111111111111111111111111 -t lead-generator:lg4-candidate .
uv run --locked --extra web python scripts/smoke-deployment.py
```

Production permission/admission and GitHub responses are separately mocked in unit
tests; local smoke does not claim hosted CI/publication or production acceptance.

## Security review

- **Data in/out:** public revision/run/status metadata from GitHub; approved image
  downloads from GHCR on the owner host. Database backups/config snapshots stay
  root-private on that host; no organizational data or credentials go to GitHub.
- **Threats reviewed:** untrusted receipts/identities, mutable tags, shell injection,
  unsafe host files/config overrides, concurrent deployments, interrupted writes
  and destructive recovery. Fixed destinations, strict digest/revision admission,
  argument arrays, root-only installation, flock, maintenance and durable journals
  bound these risks. Helpers have no network; only rehearsal receives read-only
  application configuration. The backup helper receives no credentials.
- **Approval needed:** owner-controlled main merge, privileged installation,
  baseline verification and enabling the timer; none performed here.
- **Residual risk:** trusted root/registry/repository ownership remains essential.
  Main merges approve application behavior and the schema-6 contract; metadata and
  labels do not prove arbitrary future code safe. Manual writers must respect the
  lock. Host loss, live systemd/Tailscale and published receipt acceptance remain
  owner responsibilities. Tests do not guarantee security.
