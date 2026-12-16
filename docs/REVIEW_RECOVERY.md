# Isolated review and historical recovery

The default production deployment intentionally disables review. Do not change its
configuration to expose this unauthenticated interface. On a trusted machine with a
checkout and the project's Python environment, prepare and run the M8 workspace as
described in [M8](M8_PIPELINE.md). The source database must remain available at its
original path. After preparation the queue is empty until a run publishes prospects;
restart the viewer after a run so it loads the updated manifest. Review decisions are
stored in `review.db` and survive a viewer restart. Stop the pipeline before reviewing.

```sh
.venv/bin/python leads_web.py --review-directory /absolute/path/to/workspace --port 5057
```

Open `http://127.0.0.1:5057/review`. On a remote trusted host, keep the listener on
loopback and use an authenticated SSH tunnel (for example, `ssh -L 5057:127.0.0.1:5057 HOST`),
then open that URL locally. Restrict account and filesystem access; the app has no
login. Review evidence and restrictions, save edits, approve or defer individual
contacts and drafts, and copy saved text for manual use. Copying is not approval or
sending. The viewer does not send messages or modify the source database.

## Restore the original M7 evaluation

The repository does **not** contain the private artifacts, and their presence on the
old host or server has not been checked. The owner must locate an authorized backup
or old server containing `data/validation/m7-human-review/` (including `review.db`
and `review-manifest.json`) and the original source database and all retained inputs
and journals named in that manifest. Also locate the private actual evaluation at
`data/validation/m6-outreach-refinement/execution/HUMAN_REVIEW.txt`, and the original
rejected-draft evaluation at `data/validation/m6-outreach-pilot/execution/HUMAN_REVIEW.txt`.
The committed [M6 report](M6_OUTREACH_PILOT.md) summarizes them but does not replace
those artifacts. The [M7 report](M7_PROSPECT_REVIEW.md) records the four outcomes;
[M8](M8_PIPELINE.md) describes a separate synthetic demonstration, not the real M7
evaluation. No historical evaluation should be regenerated or invented.

Stop all writers and preserve an untouched backup of the complete directory tree,
including SQLite WAL/SHM files, sidecars, evidence, receipts and journals. Restore a
copy with restrictive owner-only permissions. Use SQLite's backup API or a consistent
stopped database copy; do not copy only a live database file. Preserve the existing
`review.db`: preparing a replacement loses its review history. Check `PRAGMA
integrity_check` returns `ok`, `PRAGMA foreign_key_check` returns no rows, and compare
four rows in `prospect_reviews`, two linked editable drafts, and the existing
`prospect_review_events` with the backup. Compare hashes of restored files with the
backup, including the manifest and the evaluation text. Do not publish private files.

Inspect `review-manifest.json`: `source_database`, every path in `inputs`, and every
`journals` directory must be available at the recorded absolute paths. The source
may also reference accounting scope sidecars and their paths; restore those and their
dependencies unchanged. The guard checks input SHA-256 values, identity, current
eligibility and complete cumulative accounting on approval. Restoring the original
absolute layout is safest. If moving it, retain an untouched original and have the
owner map the old paths to identical protected files (for example with read-only
mounts); do not edit hashes, rewrite historical bindings, or bypass holds. Embedded
paths in receipts and accounting configuration can also require the original layout.
Start the viewer against the restored copy and inspect all four pages and history;
any hold means the required source/evidence/accounting state is missing or changed
and approval remains blocked. Do not infer clearance from database integrity alone.

If the backup is unavailable, the exact blocker is the missing original workspace
and/or its manifest-bound source database, inputs, journals and scope sidecars; the
actual M6 commentary additionally requires its private `HUMAN_REVIEW.txt`. Obtain
those original files and their recorded paths from an authorized backup. Their
integrity, the two drafts and any historical decisions cannot be verified from Git.
