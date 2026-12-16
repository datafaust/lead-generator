# M8 — Repeatable prospect preparation

Implemented plain serial Python orchestration for existing campaign organizations:
research → source verification → contact refinement → opportunity analysis → outreach
→ the existing M7 review queue. No scheduler, framework, model comparison, dependency,
operational installation, Gmail or sending was added. This milestone authorizes
**no live calls**. Synthetic evaluation cost is **$0.00**.

## Operator workflow

Prepare a new private workspace from an existing database. Preparation reads the
source using SQLite read-only mode, makes a verified backup, and migrates **only the
copy**. Existing source databases with bound experimental accounting scopes are
rejected rather than silently rebased. Historical artifacts stay where they are.

```sh
.venv/bin/nonprofit-leadgen --db SOURCE_DB prepare-prospects prepare --directory NEW_DIRECTORY
.venv/bin/nonprofit-leadgen prepare-prospects preview --directory NEW_DIRECTORY --settings SETTINGS_JSON --campaign business_paid --limit 10
.venv/bin/nonprofit-leadgen prepare-prospects status --directory NEW_DIRECTORY
```

`preview` performs no network or inference. `--id UUID` can be repeated to select
specific campaign members; otherwise existing ranking and diversified batch selection
choose eligible members. Limits are 1–30. Existing source/operator denials,
suppression, prior contact and identity/technical holds remain mandatory. Both the
copy and original source are checked before stages and completion dispatches.
The source must remain available for these checks and review approvals.

After separately authorizing live execution and an explicit current spending limit,
the execution command would be:

```text
.venv/bin/nonprofit-leadgen prepare-prospects run --directory NEW_DIRECTORY \
  --settings SETTINGS_JSON --campaign business_paid --limit 25 \
  --completion-budget 0.25 --max-failures 3
```

**Do not run this live command for M8 implementation.** No approval is implied by
this example. The settings JSON uses existing `ResearchSettings` fields; no new env
variables or provider settings are needed. An explicit model is required. Prompt 3
also requires a pinned `research_as_of` date. No retry, force or fallback path exists.
The first run binds settings, source snapshot inputs, acquisition mode, failure limit,
cohort and journals. Resume with the same settings and cohort; use another isolated
workspace for a new batch. `--limit` bounds work per invocation. `--batch-size` can process a smaller initial slice of the declared cohort. Smaller invocations
prioritize unfinished members of an already declared larger cohort; completed stages incur no further calls.

Open the prepared queue using the existing viewer command. It is empty until a run publishes prospects; restart the viewer after a run to load its updated manifest:

```sh
.venv/bin/python leads_web.py --review-directory NEW_DIRECTORY --port 5057
```

No listener was started during validation. Review remains opt-in, localhost and for
one trusted operator. Review actions never accept canonical contacts or send messages.

## Persistence, reuse and failure handling

The copied database retains `research_runs`, original `outreach_drafts` and M7
review tables. One workspace-only `pipeline_stages` table stores committed stage
intents, input/configuration/upstream hashes, result hashes, bounded outputs and
explicit statuses: completed, unsuitable_contact, insufficient_evidence,
no_opportunity, abstained, rejected, running and safety_stopped. Changed inputs
produce `stale_requires_review`; rejected stages are never automatically retried.
Existing applicable completed research is reused after all-history reconciliation.
Verification receipts remain in the existing private receipt format.

A process lock prevents concurrent runners. Research, verification, opportunity and
outreach intents are committed before dispatch. An interruption in these stages
blocks automatic redispatch, even if a response was received but its stage result
was not committed. A local contacts/review interruption can resume safely; review
publication, original draft insertion and stage completion share one transaction.
No charge is released, reconstructed or hidden to make resumption possible.

All per-prospect completion journals are declared before the first research call.
Each uses the existing $0.25 maximum allowance, reservations, settlements, rate
checks, routing and lock. Existing cumulative accounting includes **all** copied
research and **all** declared journals. The cumulative ceiling is checked before
research and each completion reservation, and actual costs are reconciled afterward.
No second accounting implementation exists. In-flight provider overruns remain
possible; they stop subsequent dispatch rather than being described as hard caps.

Record rejection preserves charges and results. Under a pipeline-only opt-in,
completed known-cost malformed JSON and a narrow allowlist of schema-shape failures
become `completion_structure_rejected`; existing draft quality rejections also remain
record-level. Foreign evidence, organization mismatches, injection, unexpected tools,
unknown charges, pending/unmatched reservations, duplicate charges, inconsistent
history, provider failures and other unclassified exceptions stop execution. Default
historical completion behavior is unchanged. Three rejected records persist a batch safety stop
by default; the initially bound `--max-failures` can be 1–10. Resumption after that threshold requires explicit review; it does not reset on restart. Research continues only
for failures already admitted by existing research quarantine/accounting rules.

## General adapters and review limits

Supported verification facts supply exact source-block references to M5. Excluded,
partial and unsupported claims stay in the receipt; people/contact/identity facts
are omitted from opportunity inference. Automated support is not an independent
human audit. Current prompts, validators, approved positioning and capabilities are
reused. No new evaluator or claim of independent semantic verification is added.

M4's deterministic ranker receives complete first-party blocks with explicit general
or business inquiry labels and exactly one same-domain email. Ambiguous purposes,
multiple mailboxes, support/emergency/client-care labels and unnamed person-mailbox
associations cannot become recipients. Missing websites or channels yield abstention.
This narrow adapter will miss legitimate channels and roles; human review remains
necessary. The top M5 hypothesis supplies a tentative discovery topic with explicit
conditional guidance, **not fabricated evaluator approval or a corrected factual
claim**. No suitable contact, no supported facts, zero opportunities and model
abstention all permit no outreach. Drafts are never forced.

Review approval checks current source/copy eligibility, stage/upstream bindings,
research-row and receipt integrity, original result associations and all financial
journals. Valid drafts remain editable, unapproved and separate from original
outputs. Rejected outreach stays rejected in the queue. No contact acceptance,
deliverability, buying authority, current truth or commercial effectiveness is implied.

## Proposed live pilot — not executed or authorized

Propose **25 previously unresearched organizations**, with an acceptable selection
range of 20–30, from `business_paid`. Use existing eligible A/A+ priorities and
category/geographic diversification; require a public organizational website, no
research history in the source or retained research inventory, no source/operator
denials, suppression, prior-contact or identity holds. Exclude the M3–M7 evaluated
organizations and failed attempts. Freeze the selected UUIDs in the new workspace
only after reconciling inventory/history; no hardcoded IDs enter application code.
No actual candidate list or new research was produced in this implementation.

Proposed research configuration reuses the evaluated GPT-5.4 Mini/OpenAI, prompt
`organization-research-3`, omitted reasoning, Exa search/fetch 10/15, four results,
25 aggregate tool steps, 6,000 output tokens, 12,000 input bytes, 1 MB response,
300-second timeout, zero retries and $0.25 request reservation. Pin the execution's
UTC research date. Verification/opportunities/outreach retain GPT-5 Mini, minimal
reasoning, no tools, OpenAI-only, no fallback and existing privacy restrictions.

Based on retained M3–M6 observations, plan approximately **$0.08–$0.15 per prospect**,
**$2–$4 for 25**, and **1–3 hours serial runtime**, excluding operator review. These
are historical planning estimates, not current provider quotes or completion promises.
Sparse sources, identity holds and no-contact outcomes may substantially reduce yield.
A proposed **$12.50 cumulative ceiling for 25** covers 25 × ($0.25 research reserve +
$0.25 maximum completion allowance); equivalent ceilings are $10 for 20 or $15 for
30. These are **new proposed authorizations**, not available historical balances.
Existing per-call capability/rate checks still apply; verify current research pricing
and routing before seeking execution approval. Stop rather than enlarge ceilings.

First run `--limit 25 --batch-size 5` to declare 25 members and process five for operator inspection,
then resume the same cohort if execution remains authorized and accounting is clear.
The journal/configuration scope never changes. Stop at the bound failure threshold,
any security/financial/systemic concern or applicable ceiling. No automatic retries
or substitution of failed organizations. Report actual costs, elapsed time, stage
yield, unsupported claims, appropriate-channel yield, useful discovery topics,
editable drafts and operator correction/review time. Aim to assess whether the
workflow can supply 7–10 credible daily candidates; do not infer sales performance
from schema success. Scheduling/systemd and operational installation remain separate.

## Evaluation

Synthetic tests use isolated source databases, verified database copies, actual M3
validation/reconciliation, actual completion reservation/settlement writers, M4/M5/M6
validators and M7 Flask routes. Coverage includes success, abstention, content rejection,
malformed output, bounded continuation, interruptions between stages and during
execution, atomic local recovery, duplicate prevention, changed inputs/receipts,
source suppression, locks, pending/duplicate charges, spending stops and injection.
Socket connections are blocked; no real credentials or organization inputs are used.

A private synthetic demonstration is retained at
`data/validation/m8-synthetic-pipeline-validated/`, with separate success, content-failure,
abstention and rejected-draft workspaces, plus `demonstration.json`. Simulated provider
costs are explicitly separate from actual spending ($0). Original evaluation files
remain untouched. This demonstrates mechanics, not real-world research quality.
Final full socket-blocked suite: **1,057 passed**, one existing warning, **62.46 s**;
**23 new pipeline cases**. Focused stage/review/transport run: 135 passed, followed
by the additional schema-2 compatibility case and final full suite. Offline lock,
24-package installed compatibility, CLI help, ignored-artifact and whitespace checks
pass. All 1,265 captured pre-existing data files remain hash-identical. Further
check details are recorded in PLAN.

## Security review

- **Data in/out:** source database read locally; private isolated SQLite, stage results,
  receipts and existing journals written locally. Only a future authorized live run
  sends existing allowlisted public identity/evidence and approved QTB context to
  OpenRouter/OpenAI/Exa. This milestone used synthetic transports only.
- **Threats reviewed:** prompt injection, exfiltration, source/identity/evidence integrity,
  SSRF/redirects, SQL injection, XSS, duplicate spending and interrupted execution.
  Reused bounded acquisition/DNS/TLS/source controls, quoted allowlisted inference,
  schema/reference checks, parameterized SQL, escaped M7 rendering, private files,
  hashed journal path components, serial locking and all-history accounting. No new
  service, network listener, remote destination, dependency or outbound action.
- **Approval needed:** none for local implementation/evaluation. Live-pilot spending,
  operational database modification/deployment, contact acceptance and each outbound
  message require their applicable separate authorization.
- **Residual risk:** source publication and machine support can be wrong or stale;
  contact-purpose matching is conservative lexical guidance. Human content/contact
  review is mandatory. Unknown in-flight outcomes stop safely but need explicit
  investigation; automatic recovery of external stages is intentionally unavailable.
  Workspace files assume trusted local access. No advisory vulnerability scan or
  live quality/conversion claim is made.
