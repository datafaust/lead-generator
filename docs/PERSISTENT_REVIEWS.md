# Production prospect preparation and review

Normal application startup exposes `/reviews`. Open an existing organization's
page and start bounded preparation under an eligible campaign, or select a
prospect from the queue's top 30 eligible choices. Start authorizes **one prospect
and one attempt**. Each attempt reserves up to $0.25 for research and shares a
$0.25 allowance across verification, opportunities and outreach, within $0.50
total. These are local dispatch controls; an in-flight provider charge may exceed
its reservation. No email is sent.

```text
operator start → canonical preparation + review intent
  → applicable saved research OR bounded OpenRouter / hosted Exa research
  → bounded source acquisition + tool-free verification
  → local contact ranking → opportunity hypotheses → personalized draft
  → /reviews: accept contact, edit, approve/defer/reject → approved text to copy
```

`OPENROUTER_MODEL` selects research; if absent, the application uses
`openai/gpt-4.1-mini`, with the existing OpenAI / Exa settings. The model and
allowance appear before start. The existing `OPENROUTER_API_KEY` is used.
Verification, opportunities and outreach retain `openai/gpt-5-mini`, minimal
reasoning, no tools/retries/fallback and existing routing/privacy controls.
No per-run configuration files or new secrets are needed. Startup, deployment,
migration and browsing never dispatch model calls.

Preparation runs serially in the existing Flask worker's request thread, with a
nonblocking file lock preventing concurrent preparations. It may take several
minutes; other threads serve saved results. Do not resubmit a slow request.
Reload `/reviews` to inspect progress. Stale start forms cannot create duplicate
attempts. A later attempt requires a fresh explicit start, reuses applicable
completed research and retains every earlier packet. No batch scheduler or
separate queue is introduced.

## Persistence and review

Schema 7 remains unchanged. `preparation_runs` holds settings, accounting
provenance and status; `prospect_reviews` holds stage outputs, hashes, partial
failures, review revisions and history in its existing JSON field. Research and
drafts use their existing canonical tables. Completion billing journals and
verification receipts live beside the database in `<database>.preparation/` on
the existing persistent state volume. Preserve this directory with database
backups; losing or modifying accounting/evidence files causes a hold. Historical
isolated accounting scopes are not silently converted into production scopes.

Every dispatch reconciles all research and completion history, checks prior
journal snapshots, current identity and eligibility, and the attempt's remaining
allowance. Unknown costs, unsettled reservations, overruns and interrupted or
systemic failures stop further dispatch. An interrupted attempt can be explicitly closed from its partial review after
human confirmation and successful all-history reconciliation, under the same lock.
Active work cannot be closed; no charges are released or rewritten. Unknown or
unsettled charges must first use existing accounting recovery. Closing only makes
a later operator start possible; it never dispatches or retries.
Original evidence and model output stay
unchanged. Ordinary content failures and abstentions remain visible; missing
contact/opportunity/evidence never forces a message. Partial packets can be
deferred or rejected and show the stopped stage. They cannot authorize outreach.

On a completed genuine packet, explicitly accept a supported recommended general
inquiry contact, save human edits, then confirm evidence, positioning, recipient
and saved text before approving. Acceptance records an organization-scoped
canonical contact observation; it does not establish deliverability or buying
authority. Approval binds the exact saved draft, recipient and evidence. Edits or
contact/prospect decisions clear approval. Stale review forms fail without writes.
Prepared drafts opened in the ordinary viewer link back to their canonical review
for editing. Only a currently valid approval offers the text-copy endpoint; that
endpoint rechecks evidence, eligibility and accounting without provider calls.

Synthetic packets remain conspicuously **SYNTHETIC / DO NOT SEND** and cannot be
edited, approved, accepted or copied as actionable text, including through direct
requests. Older packets remain inspectable without being promoted to genuine
production output. Existing isolated `/review` behavior remains available.

## Delivery and validation

Normal CI/CD packages the modules/templates and uses the existing writable state
volume and configured credentials. No schema migration, feature flag, manual
initialization, historical artifact or operational data access is needed.
Tests use disposable databases and simulated providers, including normal WSGI
startup, stage persistence, human actions, reuse/retry, abstention, partial failure,
spending stops, stale requests, synthetic safeguards and existing functionality.
The Docker smoke checks packaged synthetic inspection and direct write rejection.
No integrated live pilot or production deployment is claimed.

## Security review

Only existing allowlisted public identity, bounded public claims/excerpts and
approved QTB context reach existing OpenRouter/OpenAI/Exa infrastructure. Stored
and source/model content stays untrusted: existing schema validation, source
acquisition restrictions, Jinja escaping, safe links, parameterized SQL, origin and
CSRF checks remain in force. No sending capability is added. Owner merge is
required for release; humans must assess research quality, recipient suitability
and each message. Local tests do not establish live-provider factual quality.
