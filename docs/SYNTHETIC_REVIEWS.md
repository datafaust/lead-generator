# Synthetic production review fixtures (schema 7)

This is an owner-operated procedure, not a deployment or permission to write to
production. The developer used only disposable synthetic databases. The private
`data/validation/m8-synthetic-pipeline-validated/` demonstration was not available
in the implementation checkout. No historical real evaluations were recovered.
The fallback generates five new, deterministic synthetic packets from five existing
business identities. It does not import M8 provider results or simulated billing.

## Mapping and limits

```text
five existing business_paid members (one campaign profile version)
  → one preparation_runs row (settings_json.generator=synthetic-production-review-1)
  → five prospect_reviews rows (pending-review, details_json.synthetic=true)
      → five outreach_drafts rows (model=synthetic-production-review-1)
```

Each packet retains the candidate ID/name and existing input fingerprint as identity
provenance; these identity fields are existing data, not fabricated findings.
Every invented finding, citation, contact candidate, opportunity and draft is marked
synthetic. Citations and contact addresses use reserved `.invalid` domains. There
are no source downloads or provider calls. Evidence and unaccepted contact candidates
are embedded in `details_json`; no external files are required. `research_run_id`,
`contact_id` and `email_contact_id` remain NULL. No research, contact acceptance,
review approval, sending, financial records or M7/M8 workspace records are written.
The original M7 review interface is unchanged; these rows support future production
review interface work. Drafts are labeled DO NOT SEND even in the existing viewer.

The command refuses missing businesses/membership, nonbusinesses, mixed campaign
versions, current eligibility/authorization holds, existing foreign-key violations,
other schema versions, and repeated synthetic seeding of any selected business.
All five reviews, their drafts and the run commit together or roll back together.
It never creates a missing database, migrates, replaces records, or retries research.

## Owner prerequisites and rehearsal

1. Use a trusted checkout/environment containing this command (`uv sync --locked`).
   Confirm the deployed image/code also contains it before production use. Follow
   [PRODUCTION.md](PRODUCTION.md) for schema inspection, backup and explicit migration
   if needed. This command requires **deployed schema 7**, not just schema 7 in a
   development checkout. Do not bypass the automatic deployer's schema blocker.
2. Keep the database, source identities, campaign profiles, source records, existing
   research/evidence, journals and any M7/M8 retained inputs private and intact.
   Confirm original artifact paths still exist for existing workflows; this command
   neither repairs missing real inputs nor turns them into synthetic originals.
   The fallback requires existing business identities and campaign memberships,
   not the missing private M8 demonstration. Do not export candidates to GitHub.
3. Exclude other writers using the established maintenance procedure. Take a verified
   backup, then create a separate disposable rehearsal copy with a new destination:

   ```sh
   uv run nonprofit-leadgen --db OWNER_DB migrate --status
   uv run nonprofit-leadgen --db OWNER_DB backup --output PRIVATE_BACKUP.db
   uv run nonprofit-leadgen --db PRIVATE_BACKUP.db backup --output REHEARSAL.db
   ```

4. Select five full organization IDs privately from existing `business_paid`
   memberships. For example, inspect this query through a local read-only SQLite
   client; do not paste results into issues or PRs:

   ```sql
   SELECT o.organization_id,o.name,m.profile_version
   FROM organizations o JOIN campaign_memberships m USING(organization_id)
   WHERE m.campaign_id='business_paid' AND o.organization_type='private_business'
   ORDER BY o.name;
   ```

   Selection does not waive holds. Use five distinct eligible businesses with the
   same profile version. Set local shell variables `ID1` through `ID5` to their
   full IDs and `TARGET_DB=REHEARSAL.db`. Preview first, then append:

   ```sh
   uv run nonprofit-leadgen --db "$TARGET_DB" prepare-synthetic-reviews \
     --id "$ID1" --id "$ID2" --id "$ID3" --id "$ID4" --id "$ID5"
   uv run nonprofit-leadgen --db "$TARGET_DB" prepare-synthetic-reviews \
     --id "$ID1" --id "$ID2" --id "$ID3" --id "$ID4" --id "$ID5" --apply
   ```

5. Record the returned `preparation_run_id` privately. Verify locally with the
   following queries (bind `:run` to that ID). Expect five rows, five linked drafts,
   pending review status, synthetic warnings, NULL research/contact links, no FK
   violations and `ok` integrity. Inspect the complete packets, not just counts:

   ```sql
   SELECT * FROM preparation_runs WHERE preparation_run_id=:run;
   SELECT r.*,d.model,d.generated_subject,d.generated_body,d.warnings_json
   FROM prospect_reviews r JOIN outreach_drafts d
     ON d.draft_id=r.draft_id AND d.organization_id=r.organization_id
   WHERE r.preparation_run_id=:run;
   PRAGMA foreign_key_check;
   PRAGMA integrity_check;
   ```

   Compare existing rows and accounting tables to the backup; only the three tables
   in the mapping gain rows. Repeating the command must fail without another batch.
   Missing inputs or holds are blockers: inspect them, never clear holds to seed data.

## Owner production operation

After successful rehearsal and separate owner authorization for the production
write, confirm the deployed schema/code again, exclude writers, take a fresh
verified production backup, and repeat preview/apply against the explicit production
path with the same five IDs. Eligibility is rechecked inside the write transaction.
Verify the new run as above before restoring service. No installation, deployment,
production access or production write was performed by the developer.

Keep the backup and rehearsal private. On uncertainty stop and inspect; do not
restore an old backup over later writes or delete historical reviews to force a rerun.
Synthetic records must never become verified research or approved outreach. This
rehearses storage mechanics only, not business truth or commercial usefulness.

## Security review

- Data in/out: local identities read; local synthetic review JSON and drafts appended.
  No network, inference, credentials, accounting mutation or exported prospect files.
- Threats reviewed: parameterized SQL, bounded explicit ID selection, existing
  eligibility checks, schema/FK checks, atomic writes and duplicate rejection protect
  relationships. No untrusted content is executed or treated as instructions.
- Approval needed: owner authorization for the actual operational write/deployment.
- Residual risk: a trusted operator can edit database rows manually; downstream UI
  must preserve synthetic warnings and must not interpret these fixtures as approval.
