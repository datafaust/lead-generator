# Isolated prospect preparation and review on qtb-server

Normal canonical inspection is available at `/reviews` without these steps; see
[persistent reviews](PERSISTENT_REVIEWS.md). This guide covers only the separate
isolated workspace workflow.

The owner must perform these steps; they have not been run or verified on the
server. The default `web` service does not enable isolated review. Its existing Tailscale
endpoint may be accessible to other users, so leave it in canonical mode. Review
has no login and must be restricted to a trusted operator.

## Prepare a persistent workspace

Use the installed Compose configuration and the same project, image and config
settings as the deployment ([production guide](PRODUCTION.md),
[deployment guide](AUTOMATIC_DEPLOYMENT.md)). On qtb-server the documented project
is `lead-generator-production`, whose `state` volume is mounted at `/app/data`.
Confirm the installed configuration and selected image actually use that volume
and contain this revision before proceeding. Do not use `down --volumes`.
The container runs as UID/GID 10001; protect the volume, configuration and
backups from other users. Stop other database writers and coordinate with the
release engine before preparation, review, backup or deployment.

Run these commands from the directory containing the installed `compose.yaml`,
with its normal `LEAD_GENERATOR_CONFIG_DIR` and validated `LEAD_GENERATOR_IMAGE`
set. Use a unique workspace name; preparation requires the destination not to
exist. The source must be a suitable existing database without bound experimental
accounting scopes, as described in [M8](M8_PIPELINE.md). This example uses the
canonical source at its existing container path; preparation only reads it and
migrates its isolated copy. Do not replace or move that source afterward: approval
checks its current eligibility.

```sh
export COMPOSE_PROJECT_NAME=lead-generator-production
docker compose run --rm --no-deps --entrypoint python web -c \
  "from pathlib import Path; Path('/app/data/review-workspaces').mkdir(mode=0o700, exist_ok=True)"
docker compose run --rm --no-deps --entrypoint nonprofit-leadgen web \
  --db /app/data/nonprofits.db prepare-prospects prepare \
  --directory /app/data/review-workspaces/batch-001
docker compose run --rm --no-deps --entrypoint nonprofit-leadgen web \
  prepare-prospects status --directory /app/data/review-workspaces/batch-001
```

The workspace, source, generated receipts, journals and accounting sidecars must
remain together at their recorded absolute container paths. Keep any settings and
other inputs on persistent protected storage as well. Check the paths in
`pipeline.json` and `review-manifest.json` after preparation and after each run;
if any dependency is outside `/app/data`, arrange a stable protected mount at the
same path before continuing. Do not rewrite bindings or bypass approval holds.
The named volume survives container replacement, but is not a backup. Stop all
writers and back up the complete related volume contents consistently, including
SQLite companion files, source, workspace, receipts, journals and sidecars, to
protected storage outside the volume. Follow the backup and rollback cautions in
[production](PRODUCTION.md).

Place a valid settings JSON at `/app/data/review-workspaces/settings.json` using
an owner-controlled method, then preview without network calls:

```sh
docker compose run --rm --no-deps --entrypoint nonprofit-leadgen web \
  prepare-prospects preview --directory /app/data/review-workspaces/batch-001 \
  --settings /app/data/review-workspaces/settings.json --campaign business_paid --limit 10
```

For `run`, follow [M8](M8_PIPELINE.md) with the same one-off container, project,
image and paths, only after separate authorization and a spending limit. No live
provider calls are needed for preparation or review. Stop the pipeline before review.

## Open the isolated viewer

The following starts a separate one-off viewer with no service ports inherited from
`web`, publishing only host loopback port 5057. It selects the persistent workspace
without changing the normal web service or its Tailscale exposure. Keep the command
running; stop it with Ctrl-C before running the pipeline or deploying. Restart it
after a pipeline run to reload the manifest.

```sh
docker compose run --rm --no-deps -p 127.0.0.1:5057:5055 \
  -e LEAD_GENERATOR_REVIEW_DIRECTORY=/app/data/review-workspaces/batch-001 web
```

Use an authenticated tunnel from the operator's machine, for example
`ssh -L 5057:127.0.0.1:5057 qtb-server`, and open
`http://127.0.0.1:5057/review`. Restrict SSH and filesystem access. The queue is
empty until a run publishes prospects. Inspect evidence, contacts, opportunities,
restrictions and history; save draft edits and approve or defer under the existing
guards. Copy approved saved text for manual use. Copying is not sending; the
viewer does not send messages or modify the source database.

## Owner verification

Before using real results, rehearse with a disposable synthetic source and workspace
on the same volume and paths. Confirm preparation and status, then use synthetic
published records to exercise inspection, editing, approval, deferral and copying.
Record the saved text, decisions and history; stop and recreate the viewer, and
confirm they remain. Stop all writers and the viewer, perform the owner's normal
reviewed deployment, then start the viewer with the same project, volume, image
compatible with the workspace, and paths. Confirm the same records, text, decisions,
history and manifest-bound dependencies are present and that approval guards still
work. Check the canonical source remains unchanged by the rehearsal. If the installed
release engine, image, mounts or access controls differ from these documented
assumptions, stop and have the owner resolve that deployment-specific blocker; no
server verification is claimed here.

## Existing reports

[M6](M6_OUTREACH_PILOT.md) and [M7](M7_PROSPECT_REVIEW.md) document historical
outreach and human-review evaluations. The private historical workspace and actual
`HUMAN_REVIEW.txt` artifacts are not committed. [M8](M8_PIPELINE.md) describes a
separate synthetic demonstration, not a historical evaluation. Historical recovery,
migration and recreation are outside this workflow.
