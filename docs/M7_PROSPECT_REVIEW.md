# M7 — Isolated prospect review workflow

M6 is concluded. Its usable outputs are two structurally valid, editorially imperfect
Pace/Naz drafts, J&W's preserved rejected result and veterinary's local abstention.
No additional inference or tuning is authorized or needed to begin human review.
Original outputs, rejected outcomes, historical reviews and billing remain unchanged.
Business/conversion effectiveness is still unmeasured.

## Usable workflow

The existing Flask/Jinja viewer now offers an opt-in `/review` queue and unified
`/review/<run>` page. It joins the existing M3 research/verification audit, M4 contact
refinement, M5 opportunity hypotheses and M6 drafts. Findings include exact source
quotes, URLs and evidence IDs. Qualifications, exclusions, identity scope, candidate
channel purpose, association uncertainty and evaluator corrections stay visible.
Opportunity proposals are explicitly hypotheses; the original overoptimistic or
inappropriate proposals are preserved alongside their corrections.

The operator can explicitly approve the recommended general inquiry contact, edit a
valid draft, approve the saved individual message, reject or defer contacts/drafts,
and reject/defer/resume a prospect. Missing, rejected, pending-review, approved and
deferred states are separate. Approval requires fresh eligibility/evidence/financial
checks. Email draft approval additionally requires an approved email candidate and
an explicit message-review checkbox. Phone approval does not unlock email approval.
The pilot deliberately does not approve other named or purpose-restricted channels.

Original generated subject/body use existing `outreach_drafts` storage; human edits
use its existing edited fields. Immutable evaluation payloads preserve original
results and statuses separately. A small evaluation-only review table and local event
history record revisions and decisions; this is not a production migration or a new
pipeline/accounting system. Each approval binds the saved text and candidate in its
event. Editing, changing/rejecting/deferring the contact or pausing the prospect
clears draft approval. Stale-tab actions fail instead of overwriting another revision.
Rejected model output cannot be promoted through an edit or approval action.

Copy subject/body uses the viewer's existing clipboard code, with manual selection
as fallback. Copying does not approve a recipient or message. There is no send,
Gmail, acquisition, inference, contact export or canonical-contact write action.

## Open the prepared evaluation

The original private workspace was prepared at `data/validation/m7-human-review/`; it is not committed and its current availability is unverified. See [recovery instructions](REVIEW_RECOVERY.md). No listener was
started during implementation or validation. To review locally:

```sh
.venv/bin/python leads_web.py --review-directory data/validation/m7-human-review --port 5057
```

Open `http://127.0.0.1:5057/review`. The ordinary viewer command and CLI are unchanged.
Evaluation mode disables the existing viewer's write endpoints, including generation,
sent-contact recording and qualification changes. Only review actions can write to
the isolated `review.db`. The source evaluation database and canonical database are
never written. Review tables exist only in the copied evaluation database.

To prepare another offline workspace, use a new directory (never overwrite history):

```sh
.venv/bin/python scripts/prepare_prospect_review.py --output data/validation/NEW_REVIEW_DIRECTORY
```

Preparation reuses the existing M4 replay/M5 evidence reconstruction and SQLite backup
helper. Fixed retained artifact locations are selected by code, not model URLs or
request paths. All-history accounting includes both original semantic journals, M5,
original M6 and refined M6. Before approval the app rechecks retained input hashes,
current source-database eligibility and existing cumulative accounting. Changed or
missing evidence, identity bindings, unsettled/duplicate charges, scope problems and
other financial uncertainty block approvals. Ordinary missing/rejected outputs remain
individual outcomes and do not stop review of unrelated prospects. No billing record,
reservation, financial scope or ceiling changes.

## Four-organization demonstration

The real retained outputs were prepared offline and rendered through Flask's test
client with sockets blocked. Queue and all four pages returned HTTP 200; current
approval checks passed for each organization. SQLite integrity/foreign keys passed.
Private `workflow-demonstration.json` records the result. No actual contact or message
was approved, and no human decisions were fabricated.

| Organization | Contact | Draft | Operator next step |
|---|---|---|---|
| J&W | Office phone pending-review | Original rejected result retained, no editable accepted draft | Review evidence; discover an appropriate business email separately if proceeding. |
| Pace | General inquiry email pending-review | Editable, pending-review | Remove unsupported company-experience implication; review recipient and saved message individually. |
| Naz | Office phone pending-review; named mailbox association held | Editable, pending-review | Fix positioning and compound ask; a suitable email remains unestablished. Identity-only adjudication does not clear contacts. |
| Veterinary | Missing suitable business inquiry route | Deferred abstention | Keep client-care channel out of business outreach; no draft forced. |

No new organizational research, provider requests or spending: **$0.00**. Retained
all-history total remains **$0.84379665**; remaining experiment allowance is not new
execution authorization. Local review is not evidence of deliverability or conversion.

## Regression isolation

The seven stale tests assumed Runs 1–13, the original 77 semantic settlements, an
empty later semantic journal and no historical dispatch reviews. Their assertions
are unchanged. The fixture now snapshots the database into a temporary directory,
retains only that historical run cohort, copies only journal entries declared in the
original accounting snapshot after verifying their content hashes, and omits later
review sidecars. Fixture paths and associated configuration fingerprints are rebased
only in temporary copies. Original outputs, diagnostics, metrics, amounts and hashes
are preserved. The fixture checks original files again after each test. No production
accounting exclusion or history-reset path was introduced.

## Validation

Final full suite with socket connections blocked: **1,034 passed**, one existing
pytest parametrize deprecation warning, **48.57 seconds**. The 19 new synthetic
workflow tests cover edit/approval transitions, original-text preservation, rejection
and deferral, missing/hostile input, XSS/link escaping, CSRF, request bounds, stale
edits, record isolation and real current eligibility/financial gates. All seven
formerly stale historical cases pass with unchanged assertions. Retained-data smoke
checks caught the historical `rejected_draft` spelling; the final adapter accepts
only explicit `draft_only`, with regressions for rejected/unknown/unattempted states.

All **1,253** captured pre-existing data-file hashes remain unchanged, including
canonical/retained databases and historical evidence/accounting. Final source-bound
input hashes also match; only the new private evaluation workspace was added.

`uv lock --check --offline`, `uv pip check` (24 compatible installed packages), CLI
help and `git diff --check` pass. No dependencies changed. No advisory vulnerability
scan, real browser clipboard test, operator usability session or deployment check ran.

## Remaining integration gaps and installation decisions

- This is a frozen four-prospect review slice. There is no daily generation scheduler,
  general ingestion of arbitrary new stage outputs or unattended pipeline execution.
- Operational review persistence/migration and the contact-acceptance bridge require
  separately approved installation design and rehearsal on a backup. Evaluation
  approvals never become canonical accepted contacts automatically.
- J&W needs a separately authorized replacement-draft path if wanted; its rejected
  original remains rejected. Naz/J&W need suitable business email discovery before
  email approval; veterinary remains deferred. No research was performed here.
- The operator must edit/review Pace/Naz, confirm channel purpose/currentness,
  deliverability, sender claims and applicable email/site requirements. No message
  has been approved or sent. No real browser clipboard or operator usability session
  was performed; render/transition checks do not establish sales effectiveness.
- The local viewer has no login and assumes one trusted operator. Keep localhost,
  existing CSRF/CSP controls and private filesystem access; review retention is manual.
  No new external service, Gmail connection, systemd unit or deployment was added.

## Security review

- **Data in/out:** retained organizational evidence, public contacts, original model
  outputs and corrections are read locally; an isolated private SQLite copy stores
  review edits/events. Clipboard receives only the selected subject/body on user click.
  Clicking source links makes ordinary browser requests; the server never fetches them.
- **Threats reviewed:** source/model instruction injection and XSS are handled as
  escaped untrusted text, with the existing CSP and safe HTTP(S) link filter. No model
  instructions execute. Existing CSRF/request bounds, parameterized SQL, exact record
  associations, optimistic revisions, separate original/edited content, private files,
  no-follow bounded regular-file checks and existing eligibility/accounting gates
  address forgery, traversal, integrity, privacy and stale approval risks. No new SSRF,
  provider routing, dependency or sending surface was introduced.
- **Approval needed:** none for completed local implementation/testing. Explicit
  operator contact/message approval, operational database installation and deployment
  remain separate decisions. No outbound action is provided here.
- **Residual risk:** trusted local filesystem/operator access remains required. Exact
  citations and validation cannot prove currentness, truth, commercial need or sender
  claim accuracy. Human content/contact review remains mandatory.
