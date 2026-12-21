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
reasoning, no tools/retries/fallback and existing routing/privacy controls. Each
shared downstream completion requests up to 8,000 output tokens; reservations
include that allowance and input/schema overhead within the existing budgets.
No per-run configuration files or new secrets are needed. Startup, deployment,
migration and browsing never dispatch model calls.

Preparation runs serially in the existing Flask worker's request thread, with a
nonblocking file lock preventing concurrent preparations. It may take several
minutes; other threads serve saved results. Do not resubmit a slow request.
Reload `/reviews` to inspect progress. Stale start forms cannot create duplicate
attempts. A later attempt requires a fresh explicit start, reuses applicable
completed research and retains every earlier packet. No batch scheduler or
separate queue is introduced.

Starts use `POST /reviews/prepare` (plural); `/review` is the separate isolated
workspace interface. A refused start returns HTTP 409 with a fixed diagnostic code
and next step. Missing credentials/settings, stale forms, ineligible prospects,
concurrent work, unavailable storage and retained accounting holds have distinct
messages. Ordinary logs contain only the fixed code, never raw exception text,
credentials or filesystem paths. Inspect `/reviews` before trying again.

The generic error reported in issue #30 alone does not establish the deployed
cause. Offline reproduction confirms that the legacy preflight interruption can
block a new start until the existing **Reconcile and close stopped attempt** action
succeeds; completed research is then reused. This is a possible cause, not a
verified diagnosis of the current installation. If it persists, provide the
deployed revision, exact request route/status, fixed diagnostic code, and the
relevant preparation/review IDs, status and stage/error code. Do not share keys,
raw provider responses, private evidence, database dumps or billing file contents.
An accounting refusal requires inspection through existing recovery, not deletion
of records or automatic release of reservations.

## Revalidate retained research

On a nonsynthetic pending prospect review linked to completed or eligible incomplete research,
use **Revalidate retained output and prepare**, with its authorization checkbox.
This is separate from starting new research: it never calls the research backend
or falls back to a new research request. Reopen the relevant historical review to
select its original run; the form binds the current latest attempt and review
revision to prevent duplicate submissions. An explicit identity reject/defer can
also be submitted for fresh adjudication; other deferred/rejected reviews must
first be explicitly resumed. Browsing and startup never reprocess history.

The action appends a preparation/review attempt containing the revalidation result,
current validator version, original run hash, original diagnostic, and source review
reference. Original research, failure, output, citations, diagnostics and actual cost
remain unchanged. Revalidation requires complete original model text, consistent
retention/completion metadata and candidate/citation snapshots, compatible schema,
prompt and provider configuration, the same organization input and campaign, and
research started/completed within the last 365 days (also checking a declared
research-as-of date). Missing or incompatible historical artifacts fail closed.

A passing structural validator does not establish factual identity or contact
suitability. Automatic name corroboration still requires independent publication;
explicit human association may use the first-party evidence described below.
Conflicting or material identity differences remain blocked. The qualified preparation path below also applies to eligible
retained output. Eligible derived output enters the existing source verification,
contact qualification, opportunity and draft stages. Freshness and source-support
checks, current eligibility/suppression/identity/campaign restrictions, serial locks,
all-history reconciliation, reservations and existing attempt budgets still apply.
Downstream verification/inference can incur new costs; the original research is not
charged again. Failed revalidation displays its diagnostic in the new packet and
stops. No original run is promoted or selected as preferred research. Human contact
acceptance and draft approval remain mandatory, and there is no sending.

## Qualified preparation and identity review

Canonical preparation retains the existing first-party plus independent-listing
corroboration path. Narrow name variations can also continue provisionally without
a website when acquired professional publishers describe their relationship to the
business and agree on name, full street address and imported locality, with
consistent phones where available. Separate publisher domains and distinct accounts
are required; copied/syndicated listings, generic URL counts, shared addresses,
conflicting legal forms and branch/parent ambiguity do not qualify. The bounded
recognizer supports common US street suffixes and explicit professional relationship
language; unfamiliar formats remain available for human review. Missing imported
locality fields are not conflicts. A Queens borough/neighborhood variation requires
corroborated street, NY and ZIP evidence. Identity comparisons use named prospect
passages and nearby address/contact fields, excluding publisher contact sections;
ambiguous or conflicting prospect attributes retain their holds. Rejected eligibility
records specific reasons in the name-corroboration verification receipt.

Human confirmation can also establish organizational association from acquired
first-party name, matching website and full local office evidence, without claiming
independent corroboration. Queens postal neighborhoods are compatible with an
imported Queens locality only with matching NY and Queens ZIP evidence. Named
first-party contact sections can be associated with a distant footer name; directory
and professional listings still require a nearby preceding prospect heading.
Comparisons keep each street's following ZIP, suite and phone together. A separately
published office in a different locality does not contradict the imported office;
unlocated extra addresses and conflicting details for that office remain blocked.
The review displays current, bounded human eligibility reasons even for older
receipts. Stale, restricted, incomplete, changed or fingerprint-mismatched evidence
does not qualify. No organization-specific exceptions are used.

Held or conflicting identities now reach the same consolidated review with supported
findings preserved, while contacts, opportunities and drafting are explicitly skipped.
An exact imported name alone does not establish identity. Settled incomplete attempts
also expose available stage results, failure reasons and retained-research controls;
absent stages remain absent. Systemic, security and accounting failures still stop.

Qualitative confidence comes from existing claim statuses (all supported: high;
mixed supported: medium; only partial support: low; no support: unverified;
contradictions: conflicting). Identity has its own overall assessment and remains
separate from website ownership, contact suitability and opportunity quality.
Location confidence follows the location claim's source support even while the
organization association awaits confirmation. Website association is shown separately
from ownership, and published contact information separately from a qualified
person/role. Website ownership remains unverified; human name confirmation does not
upgrade it.

The normal review shows the provisional association, original identity receipts,
all supporting/conflicting source blocks, supported findings, verification gaps,
unaccepted contact candidates, conditional opportunity hypotheses and any draft.
Only supported nonidentity claims reach opportunity and draft generation. Missing
facts or a suitable general inquiry channel can still produce abstention.

Enter a reviewer name and rationale to **Confirm organization match**, **Reject
organization match**, or **Defer identity decision**. Confirmation also requires
the explicit context/contradictions checkbox and acquired evidence through
one of the eligible source paths. Held identities offer the same controls, but
confirmation cannot override conflicting evidence or missing corroboration. Decisions persist in the existing review JSON
and event history, bound to the original input/output/diagnostic, source snapshots,
verification receipt and preparation payload. The original packet, research and
charges are unchanged. Recording a decision makes no provider calls and never
repeats verification, research or historical processing.

Unresolved or rejected identity blocks contact acceptance, draft approval and
approved-text copying, including direct requests and prospect resume. Confirmation
clears only the identity requirement; current evidence, authorization, suppression,
financial and systemic holds still apply. Contact and message approval remain
separate explicit actions. Changing an identity decision clears existing approval
and the selected accepted contact. Review history retains earlier decisions. No
sending, identity merge, migration, new configuration or manual release setup is
introduced.

Explicit retained revalidation reuses an applicable approved identity decision,
including independent-publisher confirmation under the preparation policy. The new
review preserves the decision's original receipt and payload bindings and records
its source review, revision and packet fingerprint. Verification uses the approved
source snapshots without new acquisition or organization research, and rechecks
identity corroboration and contradictions before applying the confirmation. The
revalidation details show whether the decision was applied, unavailable, stale,
rejected or conflicting, with guidance for reconsideration. Approval and copying
recheck the source review; changed evidence, revisions or revoked decisions block
inherited confirmation. Contact suitability, contact acceptance, opportunity quality
and message approval remain independent requirements.

### Repeat preparation and identity recovery (issue #56)

Identity inheritance validates the original decision, event, receipt, organization,
research run and acquired evidence under the current identity corroboration policy.
It does not rerun downstream findings projection or depend on the original draft
remaining approvable. No whole-application revision invalidates an identity decision.
The precise rejection predicate was previously discarded by the catch in
`preparation.execute`; the production #6/#21 packet is not distributed, so its
exact predicate cannot be established from the repository alone. New attempts
retain `identity_decision.reason_code` and evidence-specific reconsideration reasons.

An intact decision that no longer meets identity policy, or an explicitly recorded
identity rejection/defer, produces fresh verification and a new human review using
the retained eligible evidence. It never copies the old approval. Confirm the new
association only after reviewing its evidence; conflicts remain non-overridable.
These ordinary reconsiderations do not create a global preparation hold. Changed
decision bindings, missing decision events, invalid source references, altered
receipts and unresolved accounting remain integrity/systemic holds. Inspect the
reason code and original artifacts; use the existing reconciliation/close workflow
only after resolving the underlying hold, without modifying original records.

New attempts record stage input bindings and `stage_reuse` provenance. An explicitly
authorized successor reuses completed stages only with matching original research,
source snapshots, identity decision, upstream inputs, applicable implementation and
stage policy. Cache validity is conservatively limited to the same UTC day. Failed
verification is not cached. Opportunity/outreach implementation or prompt changes
invalidate their affected stages without expiring identity adjudication or valid
verification. Shared orchestration policy changes must bump the affected
`STAGE_POLICIES` version. Older packets without bindings are validated normally
and recomputed once; their artifacts are never rewritten. Reuse creates no provider
request or settlement; accounting continues to reconcile the original journals.
Every successor requires separate contact acceptance and message approval.
Successors retain the approved identity origin rather than growing a recursive
approval chain on every preparation; the selected source attempt remains recorded
separately. Ordinary generated rank, organization and draft-reference errors retain
their rejected output and settled costs without holding unrelated prospects.
Unsafe draft instructions/content, input-integrity failures and unknown charges
continue to stop execution.

## Persistence and review

Schema 7 remains unchanged. `preparation_runs` holds settings, accounting
provenance and status; `prospect_reviews` holds stage outputs, hashes, partial
failures, review revisions and history in its existing JSON field. Research and
drafts use their existing canonical tables. Completion billing journals and
verification receipts live beside the database in `<database>.preparation/` on
the existing persistent state volume. Preserve this directory with database
backups; losing or modifying accounting/evidence files causes a hold. Historical
isolated accounting scopes are not silently converted into production scopes.

New preparation attempts resolve narrow organization-name variations using the
existing acquisition and semantic verifier, with the provisional independent-source
path described above. Semantic requests remain capped at 12 blocks and 6,500 excerpt
characters, with structured headings and adjacent values prioritized. Complete
acquisition can support provisional association even when only a bounded subset was
sent to the verifier. Identity also reuses independently supported identity/location
claims through their original source bindings; original assessments remain unchanged.
All relevant acquired evidence is inspected for contradictions, provenance and safety.
Queens hyphenated/compact street numbers require matching street and NY locality/ZIP
context; common suffix and ZIP+4 representations are supported. Incomplete acquisition
and unsupported address formats retain their existing holds.

The verification receipt binds both names, original research and acquired sources.
It permits only the current preparation to proceed; original research status,
outputs, imported names and historical failures are unchanged. This organization
decision does not accept contacts, establish mailbox ownership or deliverability,
or authorize outreach. Existing explicit contact and draft approval still apply.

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

Settled dossier content failures (including invalid publication dates) retain the
rejected output, citations, actual cost and specific validation code/path in the
partial review. Safe reconciliation permits an explicit start for an unrelated
prospect without replaying or accepting that rejected dossier. Unsafe/restricted
URLs, systemic signals and inconsistent retained artifacts remain holds,
independently of the first validation error. Authentication and provider credit
failures stop research preparation even when the rejection was uncharged.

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

## Rejected opportunity evidence and historical holds (issue #54)

Unknown model-generated opportunity evidence IDs now produce
`completion_structure_rejected` in production preparation after independent billing,
completion and tool checks pass. The opportunity output remains rejected, with its
original bounded text, usage, actual cost and `unknown_opportunity_evidence_id`
reason in the private `rejected-*.json` artifact beside the billing directory.
Completed research, verification, contact qualification and inherited identity
adjudication remain in the partial review. Opportunities and outreach are explicitly
incomplete; no IDs are repaired, no paid retry runs, and no draft is approved.
Input integrity, unsafe sources, unexpected tools and unresolved accounting still
fail closed.

The existing Sidakis preparation #19 / review #23 predates this classification.
Deploying the fix does not rewrite its `stop: true` settlement or automatically
release its hold. A trusted operator can use the existing semantic historical
resolution contract (`research_history.resolved_semantic`):

1. Preserve the database and its `.preparation/` directory together. Inspect the
   original rejected output and the opportunity request's reserved/settled files
   under `/app/data/nonprofits.db.preparation/19/billing/`. Confirm that
   `run6-office_hours[1]` is absent from the supplied claims, completion is `stop`
   with native `completed`, and independent retained billing agrees on request ID,
   actual cost and `usage.cost` ($0.00246050 for this request). Review all 16
   reservations/settlements and the reported $0.01429822 total against retained
   evidence; these reported figures alone do not prove settlement. Resolve any
   security, tool-use, integrity or accounting concerns before proceeding.
2. With operational authorization, create the existing private, mode-0600
   `historical-resolutions.json` inside that **billing directory**. Do not change
   any original reservation, settlement, rejected output or accounting snapshot.
   The root has `version: 1`, `journal` equal to the absolute resolved billing
   directory, and `attempts` keyed by the request filename stem
   (`34c80120a65b4f97bc5f263f4b30067b` for the reported failure).
   Its entry requires `intent_sha256` and `settlement_sha256`, computed with
   `research_identity.digest` on the parsed original JSON; `disposition` equal to
   `historical_dispatch_only`; `failure_class` equal to `content_only`;
   `billing_settled: true`; `systemic_security_review: resolved`;
   `unresolved_concerns: []`; nonempty human `reviewer`, `billing_basis` and
   `concerns_and_resolution`; and a timezone-aware `reviewed_at` between settlement
   and now. `billing_evidence` contains an absolute local `path`, the SHA-256 of
   that file's original bytes in `sha256`, and a `metrics_pointer` list locating
   its retained metrics (for example `["metrics"]` for an independently retained
   rejected-output artifact). The metrics must corroborate request ID,
   `cost_kind: actual`, `actual_cost` and original `usage.cost`. Do not fabricate
   missing evidence or treat a copied settlement as independent corroboration.
   See [the shared billing-evidence contract](HISTORICAL_DISPATCH.md#local-operator-record-contract)
   for bounds and safety checks; this semantic sidecar uses `journal`/`attempts`,
   rather than the research-only `database`/`runs` fields.
3. Open review #23 in `/reviews`, confirm the stopped attempt has been reviewed,
   and select **Reconcile and close stopped attempt**. All-history reconciliation
   still checks costs, request uniqueness, reservations, tool/completion metadata
   and immutable journal snapshots. Unknown charges, missing evidence, changed
   bindings or unresolved concerns continue to block closure. Closing records a
   review event and releases only the dispatch hold; it neither accepts the
   opportunities nor dispatches a request.
4. If further preparation is wanted, explicitly authorize a new attempt through
   the normal review controls. Applicable completed research and approved identity
   can be reused through retained revalidation. The old journal remains historical
   and cannot itself dispatch again. Original charges remain in cumulative spend;
   contact acceptance and each message approval remain separate human actions.

No production resolution is installed by this change.
