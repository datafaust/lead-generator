# Persistent prospect inspection

Normal application startup includes **Prospect reviews** in navigation at `/reviews`.
It reads `prospect_reviews` and `preparation_runs` from the configured canonical
schema-7 database. `/reviews/<prospect_review_id>` shows organization information,
stored review/preparation status, retained evidence, unaccepted contact candidates,
opportunity hypotheses, notes, provenance and associated drafts. Research and
contact records are shown only when their organization association matches.
Missing optional links or packet fields remain inspectable; an empty database
shows an empty queue. The status filter uses canonical review status.

Synthetic packets and their drafts carry **SYNTHETIC / DO NOT SEND** warnings on
queue, detail, saved-draft history and selected-draft pages. Their source material
is fabricated, their candidates remain unaccepted, and their opportunities remain
hypotheses. A stored status never establishes permission to send. The ordinary
draft editor also rejects synthetic draft edits on the server; it offers no copy
button for those drafts. Fixture markers on either the packet or preparation
batch, and the existing fixture draft model/warning, retain these restrictions.
No records are seeded, regenerated, migrated or updated by inspection.

## Interaction limits

The canonical view is read-only: POST requests cannot approve contacts or drafts,
edit packets, or reject/defer/resume reviews. These actions need separate work to
define canonical authorization, exact-revision approval, eligibility and financial
checks, contact acceptance, and durable history. M7 workspace guards and event
history do not provide those semantics for canonical records. No email sending
is implemented. Existing normal organization workflows remain available; they do
not accept the packet's invented contacts or authorize its draft.

The isolated `/review` workflow, its manifest, approval guards, events and write
restrictions remain separate and unchanged. See [isolated review recovery](REVIEW_RECOVERY.md).

## Release compatibility and validation

This feature retains schema 7 and uses the existing Flask factory and package
layout. The existing automatic build/publish/deployment process includes the new
Python module and templates alongside the existing styles and scripts. With the
current production settings (`LEAD_GENERATOR_REVIEW_DIRECTORY=""` and
`LEAD_GENERATOR_OLLAMA_ENABLED=false`), the application reads already-present
canonical records at startup. No SSH, migration, feature flag, configuration
change, copying, seeding or manual restart is part of enabling this view after
an approved release.

`tests/test_persistent_reviews.py` uses disposable schema-7 synthetic fixtures to
exercise ordinary WSGI startup/restart, all five linked drafts, missing data,
escaping, unsafe links, organization association, and crafted write rejection.
The existing `scripts/smoke-docker.sh`, run by CI against the packaged image,
now prepares disposable fixtures before normal Gunicorn startup and verifies
queue/details/drafts, warnings, rejected writes, assets and persistence after
container recreation. This test setup never targets operational state.

Local validation for issue #24: full socket-blocked suite **1,303 passed,
18 skipped** for unavailable private historical artifacts, with one existing
pytest deprecation warning. The wheel built successfully; an installed-wheel
rehearsal outside the checkout served five existing packets and drafts across two
normal WSGI startups with styles/scripts and unchanged database bytes. Docker
smoke execution was unavailable locally because no Docker daemon socket exists;
current-head CI must run the container checks. No production access or deployment
was performed.

## Security review

- Data in/out: local canonical records rendered to the existing operator browser;
  no providers, email, new services or external data transfer.
- Threats reviewed: stored content is untrusted, Jinja escaping is preserved,
  clickable source links use the existing HTTP(S) URL filter, SQL identities are
  bound, and linked records are scoped to their organization. Canonical review
  routes accept no writes, and synthetic draft edits are rejected server-side.
- Approval needed: none for local implementation/testing; owner approval and
  merge remain required for release. Operational state was not accessed.
- Residual risk: this uses the existing trusted-operator access boundary. Displayed
  research, contacts and hypotheses still require human judgment; synthetic
  material must never be used for outreach.
