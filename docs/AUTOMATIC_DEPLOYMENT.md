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
checks local digest presence, OCI source/revision, `schema6-v1` or `schema7-v1` state contract and
maintenance support. It uses a host flock, atomic/fsynced journals and a persistent
maintenance gate. The gate also selects a root-installed Compose isolation overlay
that removes all published web ports. During replacement, the backend is unavailable
through the unchanged Tailscale HTTPS configuration. Application maintenance remains
an additional control for images that support it. The original baseline is permitted as the previous image without the new gate
label. No other legacy candidate exception is allowed.

Under that lock, before stopping web, the engine checks host free space using the
live read-only database page count, file size and WAL size. It requires six times
that size plus 64 MiB on the deployment filesystem for backup copies, rehearsal
copies, SQLite journals and working space. This is a capacity check, not a disk
reservation; concurrent disk use can still cause a safe failure.

The engine then drains/stops web, invokes the existing CLI's verified
`backup` through a network-disabled helper, and saves a private durable host copy.
The candidate runs `nonprofit-leadgen --db /tmp/rehearsal.sqlite3 migrate` and WSGI
startup on an isolated copy, with no production volume or network. Backup and
rehearsal scratch are private disk-backed bind mounts under `deployment/`, owned
by container UID 10001 beneath root-controlled ancestors. There is no fixed tmpfs
database ceiling. Capacity is checked again after backup (five backup sizes plus
64 MiB); successful helper cleanup removes scratch, while interrupted rehearsal
scratch may remain private in its transaction directory. Without owner opt-in, deployments must retain the current schema and the rehearsal
rejects any changed schema definition. The only supported automatic upgrade is
schema 6 to schema 7 (the preparation/review tables from #16). Both contracts require
an exact database version; unknown contracts and downgrades are rejected.
A schema-changing deployment requires the protected host setting described below.
After successful rehearsal, the engine journals migration intent and runs the same
CLI migration against current data while web is stopped. The migration uses the
existing temporary trial container name so recovery can stop it after interruption.
Migration is transactional; candidate startup, integrity and readiness still follow.
Ordinary schema-7 deployments require no further migration, even if upgrades are
subsequently disabled.

An unpublished trial against current data must pass image/mount checks, health,
integrity/foreign keys, schema, list/research/imports/readiness and sample detail
routes. Activation also has **no published ports**, including when activating the
legacy baseline during rollback. A killed engine leaves this isolation in Docker
container configuration, including across Docker/host restarts. Failure returns
to the previous image against the **current database**, with the same checks, only
when the current schema exactly matches that image's contract. Recovery reads the
actual schema through the network-disabled, read-only backup helper before starting
an application. If schema 7 has committed and the previous image requires schema 6,
recovery keeps web stopped and maintenance active with
`current_database_incompatible_with_previous_image`. Image rollback cannot reverse
a schema migration. No backup is automatically restored; candidate writes survive.

After isolated activation passes readiness, the engine durably commits the terminal
outcome with `publication_pending=true`. Only then does it recreate the same image
with the original loopback port, repeat readiness and clear maintenance. Publication
interruption resumes that committed decision through explicit `recover`; it never
rolls back the decision or restores a database. The legacy image can accept writes
after this commit point when publication begins. Failed final readiness attempts to
stop web and retains pending publication for owner recovery. Readiness of a newly
published process cannot be established before that process starts.

Completion errors re-read the **canonical** `transaction.json`, rather than the
in-memory flag or per-transaction archive. If the matching terminal record still
has `publication_pending=true`, web may stop and explicit `recover` can repeat
publication against current data. If replacement already recorded `false`, the
ready release stays running; repeated `recover` correctly reports no interrupted
transaction. Outer deployment/rollback handlers also preserve that committed
outcome after a late interruption. Exit 4 still reports the filesystem/interruption
uncertainty, without claiming a failed directory fsync succeeded. If the journal
cannot be read, the response uses `publication_pending=null` and requests owner
inspection without making a potentially unrecoverable stop. Inspect storage and
preserve existing journals; do not reset history to bypass the error.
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
   sudo install -o root -g root -m 0644 deploy/production/compose.isolated.yaml /srv/lead-generator/deployment/compose.isolated.yaml
   sudo install -o root -g root -m 0644 deploy/systemd/lead-generator-auto-deploy.service deploy/systemd/lead-generator-auto-deploy.timer /etc/systemd/system/
   ```

   Installed scripts, configuration and ancestors must be regular root-controlled
   paths without group/other write permission or symlinks. Retain container UID/GID
   10001 read access to protected application configuration. Do not overwrite it.
   Finish any pending transaction with its original installed toolset before
   upgrading scripts/overlays; added configuration intentionally blocks recovery
   against an older snapshot.
   Compose must support `ports: !reset []`; preflight renders both configurations
   and rejects an overlay that changes anything except removal of web ports.
   Install both overlays before initialization. Do not alter Tailscale settings.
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

## Owner opt-in and initial schema-7 rollout on qtb-server

Run these commands **on qtb-server**, from the reviewed checkout after this change
is merged and its main CI/image receipt succeeds. These instructions do not grant
production access to development agents. The #17 image incorrectly retained the
schema-6 label; use the corrected schema-7 image built from this change or a later
reviewed main revision, not that older image.

Preconditions: the original installation/baseline verification above is complete,
canonical data is schema 6, all manual writers are stopped, private backups are
retained outside the state volume, disk space is sufficient, and status has no
pending transaction/publication or maintenance gate. Confirm the current digest,
revision, mounts and counts against owner records. Do not reinitialize polling state.
Finish pending work with the original installed engine/configuration first.

1. Stop scheduling and wait for any in-flight service to finish; inspect its result:

   ```sh
   sudo systemctl disable --now lead-generator-auto-deploy.timer
   while systemctl is-active --quiet lead-generator-auto-deploy.service; do sleep 2; done
   sudo /usr/local/libexec/lead-generator-deploy status
   sudo journalctl -u lead-generator-auto-deploy.service -n 20 --no-pager
   ```

2. Install the reviewed engine (existing overlays and poller are unchanged):

   ```sh
   sudo install -o root -g root -m 0755 scripts/deploy-production.py /usr/local/libexec/lead-generator-deploy
   ```

3. Explicitly enable upgrades with a root-only **host file**. Its sole literal line
   must be exactly as shown; neither `config/app.env`, checkout `.env`, exported
   environment variables nor deployment arguments can enable it. Missing means
   disabled. Only `true` and `false` are accepted. The file and its ancestors must
   be root-controlled, without symlinks or group/other write permissions.

   ```sh
   printf '%s\n' 'ALLOW_AUTOMATIC_SCHEMA_UPGRADES=true' | sudo tee /srv/lead-generator/deployment/schema-upgrades.env >/dev/null
   sudo chown root:root /srv/lead-generator/deployment/schema-upgrades.env
   sudo chmod 0600 /srv/lead-generator/deployment/schema-upgrades.env
   ```

   This setting is snapshotted with deployment configuration. Do not add, remove
   or edit it during a pending transaction, including recovery.

4. Substitute the full reviewed main revision and immutable digest from its
   successful `lead-generator/image` receipt (the same completed CI run/attempt):

   ```sh
   REVISION='REPLACE_WITH_40_CHARACTER_REVIEWED_MAIN_SHA'
   IMAGE='ghcr.io/datafaust/lead-generator@sha256:REPLACE_WITH_64_CHARACTER_RECEIPT_DIGEST'
   sudo /usr/local/libexec/lead-generator-deploy deploy --image "$IMAGE" --revision "$REVISION"
   sudo /usr/local/libexec/lead-generator-deploy status
   curl --fail --silent --show-error http://127.0.0.1:5055/readyz
   ```

   Require exit 0, phase `succeeded`, no maintenance/publication pending, the expected
   revision/digest, and readiness `{"status":"ready","schema":7}`. The private
   transaction journal records source/target schema, backup hash and all trial,
   activation and publication checks. Reconcile organization/source/contact/research
   counts with the pre-upgrade baseline and inspect retained review/draft records
   through the existing viewer before accepting rollout. Preserve the transaction
   backup and journal. No new preparation runs or reviews should exist from migration
   alone. Existing workspace review tables, if present, are retained under
   `workspace_prospect_reviews` by the existing migration.

5. Only after owner acceptance, resume polling if previously suspended and re-enable
   its timer. Resume preserves failed revision history; never erase it to force a retry.

   ```sh
   sudo /usr/local/libexec/lead-generator-auto-deploy --resume
   sudo systemctl enable --now lead-generator-auto-deploy.timer
   sudo journalctl -u lead-generator-auto-deploy.service -n 20 --no-pager
   ```

   Later same-schema releases use ordinary backup/rehearsal/readiness deployment.
   To disable future upgrades, first stop/wait as in step 1 and ensure no pending
   transaction, then replace the flag line with `ALLOW_AUTOMATIC_SCHEMA_UPGRADES=false`
   using step 3 and re-enable the timer. Disabling does not downgrade data.

If deployment fails or is interrupted, keep the timer disabled and every writer
stopped. Preserve current data, SQLite companion files, gate, selector, configuration,
journals and backups. Inspect status, then use the installed recovery command:

```sh
sudo /usr/local/libexec/lead-generator-deploy status
sudo /usr/local/libexec/lead-generator-deploy recover
sudo /usr/local/libexec/lead-generator-deploy status
```

Before migration commit, transactional rollback normally leaves schema 6 and recovery
can validate/publish the previous image. After schema 7 commits, a schema-6 previous
image is incompatible: exit 4 and continued maintenance are intentional. Repeated
`recover` will not downgrade, restore a backup or discard committed writes. The owner
must authorize a reviewed forward repair against preserved **current** data and
validate it in isolation before publication; this engine provides no automatic
cross-schema repair or restore command. Do not clear the journal/gate to force a new
deployment or start the old image manually. A committed successful transaction with
pending publication instead resumes the recorded schema-7 candidate through `recover`.
Resume scheduling only after recovery and owner verification succeed.

## Operation and recovery

Disable the timer and wait for its service to finish before manual maintenance:
`sudo systemctl disable --now lead-generator-auto-deploy.timer`. Disabling the
timer does not interrupt an active deployment. Never use `down --volumes` on
production. Keep backups outside the Docker volume, monitor disk space and retain
protected/off-host backups; LG4 performs no automatic pruning or uploads.

`lead-generator-deploy status` reports sanitized phase/reason/readiness diagnostics.
`recover` explicitly reconciles an interrupted transaction using its recorded
previous image and current data. Preserve the gate, journal, transaction backups
and current data; do not delete them to bypass recovery. Recovery compares the
complete current configuration path set and hashes: additions, removals and changes
(including a newly introduced Compose override) block recovery. The mutable release
selector is snapshotted separately and remains governed by the recorded image intent.
A terminal outcome with `publication_pending=true` also requires `recover`; status
reports maintenance until publication completes. Do not manually publish a
nonterminal transaction or run Compose without the installed isolation overlay. If it cannot safely return to the previous image, investigate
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
local images and disposable, randomly assigned **loopback-only** ports; no systemd
or registry access. It rehearses a database over 140 MiB and interrupts immediately
after unpublished legacy baseline activation, checking actual Docker port bindings:

```sh
git archive 1bebc49c89f80df236061e29885822af8933659c | docker build --build-arg REVISION=1bebc49c89f80df236061e29885822af8933659c -t lead-generator:lg4-baseline -
# Preserve the schema-6 candidate for the original rollback/isolation scenarios.
git archive 54add18 | docker build --build-arg REVISION=1111111111111111111111111111111111111111 -t lead-generator:lg4-schema6-candidate -
docker build --build-arg REVISION=2222222222222222222222222222222222222222 -t lead-generator:lg4-candidate .
uv run --locked --extra web python scripts/smoke-deployment.py --schema-upgrade-only
uv run --locked --extra web python scripts/smoke-deployment.py
# Focused completion-boundary smoke (small synthetic DB; reuses local images):
uv run --locked --extra web python scripts/smoke-deployment.py --publication-completion-only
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
  argument arrays, root-only installation, flock, unpublished activation, complete
  configuration-set checks, capacity checks, maintenance and durable journals
  bound these risks. Helpers have no network; only rehearsal receives read-only
  application configuration. The backup helper receives no credentials.
- **Approval needed:** owner-controlled main merge, privileged installation,
  baseline verification and enabling the timer; none performed here.
- **Residual risk:** trusted root/registry/repository ownership remains essential.
  Main merges approve application behavior and the declared schema contract; metadata and
  labels do not prove arbitrary future code safe. Manual writers must respect the
  lock. Port isolation protects the published backend; trusted host/Docker access
  can still reach container networks or volumes directly. Free space is not reserved.
  Host loss, live systemd/Tailscale and published receipt acceptance remain
  owner responsibilities. Tests do not guarantee security.
