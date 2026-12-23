M4's offline contact-refinement pilot and M3 evaluation conclusion are documented in
[the pilot report](docs/M4_CONTACT_PILOT.md). Recommendations require explicit human
contact approval. The pilot adds no operational workflow or external service.

> Current policy: M3.1d.1 supersedes historical authorization instructions in milestone reports.
> Routine bounded public organizational research/verification, including bulk and future
> scheduled execution, is preauthorized. Unknown imported permissions are informational;
> licensing assessment is the owner's separate responsibility. Explicit restrictions and
> all security, privacy, spending, eligibility and human outreach controls remain.
> See [M3.1d.1](docs/M3.1d.1.md).

# QTB local business lead foundation

The existing nonprofit application now supports local private-business and curated tracker imports, canonical contacts, campaigns, and preserved outreach history. The operational database remains `data/nonprofits.db`. M1 is deployed locally. M1.1 and M2 are merged. Operational M2 deployment remains pending; the canonical database is schema 2.

See [M1 inventory, validation, commands, deployment and rollback](docs/M1.md) and the [living roadmap](PLAN.md). Existing databases require explicit `uv run nonprofit-leadgen --db PATH migrate` after a verified backup; opening the viewer or running an import will not silently migrate legacy data. Rehearse with an isolated restored copy first. Imported leads remain unreviewed, and outreach is always human-reviewed.

# Nonprofit AI Lead Generator

The project provides a local Python CLI for importing two public NYC datasets, normalizing records, storing provenance in SQLite, and exporting safe CSV. A local web viewer displays leads and creates editable outreach drafts with Ollama. Manually invoked commands check website reachability and extract public general contact inboxes. Deterministic campaign ranking supports local research previews. The application never sends messages.

## Production access and development workflow

The private production viewer is at https://qtb-server.tail62897c.ts.net:8443/
for authorized Tailscale users. See [production configuration](docs/PRODUCTION.md)
for access, operation and local verification details.

Develop locally with Python 3.12+ and `uv`. Use a disposable database with synthetic
or fixture data for development and testing; do not use the production database or
real credentials. From the project root:

```sh
uv sync --locked --extra web
uv run python leads_web.py --db /tmp/lead-generator-dev.db
# In another terminal, run the offline regression suite:
uv run --locked --extra web python scripts/test-offline.py
```

The local viewer listens at http://127.0.0.1:5055/. The offline test runner blocks
network connections and isolates test configuration. See [setup and commands](#setup-and-commands)
for more local options.

Open a pull request for review. CI validates pull requests and main pushes with
locked dependencies, offline tests, an image build and fixture-based smoke tests.
After a change is merged to `main`, CI publishes the validated image and its
revision-bound receipt. If the owner has installed and enabled the automatic
poller, it can deploy an eligible validated main revision; installation and enabling
require owner review and baseline verification. See [automatic deployment](docs/AUTOMATIC_DEPLOYMENT.md)
for admission, operation and recovery.

## Setup and commands

Requires Python 3.12+ and `uv`. The recommended setup creates `.venv` and installs the locked project and test dependencies:

```sh
uv sync
uv run nonprofit-leadgen ingest
uv run nonprofit-leadgen stats
uv run nonprofit-leadgen export --borough Queens --output data/exports/queens_nonprofits.csv
uv run nonprofit-leadgen export --output data/exports/all_nonprofits.csv
uv run nonprofit-leadgen validate-websites --limit 5
uv run python email_grabber.py --limit 5
uv run python leads_web.py
uv run pytest
```

To install from the pinned requirements files in a fresh environment instead:

```sh
uv venv --python 3.12
uv pip install -r requirements-dev.txt
.venv/bin/python -m pytest
.venv/bin/python leads_web.py
```

Standard `venv` and `pip` also work (use a `python3` executable that is version 3.12 or newer):

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m pytest
```

`requirements.txt` installs the application in editable mode plus its pinned runtime dependencies. `requirements-dev.txt` adds pinned test dependencies. For a runtime-only environment, install `requirements.txt` instead. Keep `pyproject.toml` and `uv.lock` as the dependency source of truth; after changing dependencies, regenerate the runtime file with `uv export --format requirements.txt --no-dev --no-hashes --locked --output-file requirements.txt` and update the development file from `uv export --format requirements.txt --only-dev --no-hashes --no-emit-project --locked`, retaining its `-r requirements.txt` line. Run installs from the project root because the runtime file contains `-e .`.

Open `http://127.0.0.1:5055/` for the local lead viewer. The list shows 50 organizations per page, with search, borough, website check, and website email filters; click an organization name for its details and source records. `uv run python leads_web.py --port 5056` uses another local port. Ingest data first. Website and source-page links open in a new tab when clicked; only valid HTTP(S) URLs are clickable. Links suppress referrer information and prevent access to the original tab. Clicking sends a browser request to the destination website. The viewer makes no organization website requests; checking and extraction happen only through manually invoked commands.

### Recording sent emails

On an organization's detail page, click **Record sent email**, enter the local date and time the email was sent, and click **Save contact record**. The landing-page row shows **Contacted** and the latest sent date and time; the detail page lists the latest 30 entries. Earlier entries remain stored. This is a manual record only and sends no email. Dates are stored as entered local wall times without a timezone; use the same timezone consistently. Contact history and UTC recording timestamps stay in the local `email_contacts` SQLite table until the database is removed. Existing databases gain this table automatically without changing imported records. The form uses the viewer's existing per-process form token and request-size limit, and accepts only a valid date and time. No new external dependencies or services are used.

### Daily Outreach inbox

Open `/outreach` to prepare and edit drafts from existing completed Hybrid Research
V3.3 dossiers. Expand **Prepare from completed hybrid research**, select a campaign,
choose 1–20 prospects, enter an explicit additional spending allowance (up to $0.25),
and check the authorization box. This synchronous operation uses retained artifacts
only: no new searches, research runs, contact acceptance or email sending. Keep the
page open until it returns; inspect the inbox before submitting again after a timeout.
Successful drafts remain available if another prospect fails. Three consecutive
unusable results stop preparation. Unknown charges and existing accounting holds
stop further dispatch without retries; use the existing accounting review process.

The default is OpenRouter `openai/gpt-5-mini`, pinned to the existing OpenAI routing
and privacy policy, minimal reasoning, 2,000 output tokens and zero retries. Optional
`LEAD_GENERATOR_OUTREACH_MODEL` selects another `openai/…` model compatible with
that routing and structured output. For another model, explicitly set conservative
`LEAD_GENERATOR_OUTREACH_INPUT_USD_PER_MILLION` and
`LEAD_GENERATOR_OUTREACH_OUTPUT_USD_PER_MILLION` reservation rates. Default model
rates are $0.25 input / $2 output per million tokens; actual provider charges are
reconciled with the existing persistent journals. Reservations cannot hard-cap an
in-flight provider charge.

Select a queue row to edit recipient selection, subject and body beside the selected
opportunity, exact supporting findings/passages, URLs, contact provenance and research
limitations. **Save changes**, **Defer** and **Skip** each retain a revision; save before
**Next prospect**. Missing recipients stay **needs-contact**. Published candidates are
unverified and deliverability is untested. Generation audit shows model, prompt,
settings, usage and actual cost; original text and saved revisions remain inspectable.
All email claims require human review: valid evidence references do not prove entailment.

Canonical `outreach_drafts`, `prospect_reviews` and `preparation_runs` retain these
records without a schema change or deployment setup. Preparation uses the existing
production lock and shared accounting. Organizations with any existing canonical draft,
a previous inbox attempt, prior-contact history, suppression or applicable holds are
excluded, including across campaigns. Failed and skipped attempts are not implicitly
retried (a budget stop before dispatch permits a new explicit allowance); regeneration never overwrites edits. Source-only citations lacking exact
retained supporting passages cannot ground these drafts. Evidence and bounded public
contact publications reach the existing OpenRouter/OpenAI destination; private notes
and outreach history remain local.

Post-deployment acceptance using existing production research (owner only):

1. Open `/outreach`; choose a campaign with an eligible completed V3.3 dossier and
   no earlier draft/contact history. Authorize one draft with an explicit allowance.
2. Open its row. Compare the displayed observation, exact passages, source links,
   recipient provenance and limitations with **Complete hybrid research dossier**.
   Inspect model, usage and cost under **Generation audit**.
3. Edit and save twice, reload, and check **Original generated draft** and **Saved
   revisions**. Clear the recipient and save; confirm **needs-contact**. Restore a
   published candidate only after reviewing its provenance and suitability.
4. Prepare again: the same organization must not receive another initial draft.
   Confirm `/reviews` and `/reviews2` still work and no research run was added.
   Use **Defer**, **Skip** and **Next prospect** to check queue navigation. No sending
   action exists. Real draft quality still needs owner evaluation; development uses
   offline synthetic providers and disposable databases only.

### Usage & Costs dashboard

Open **Usage & Costs** (`/usage`) for known actual USD spending across Hybrid
research/dossiers and Daily Outreach draft preparation. All time is the default;
Today, Last 7 days and Last 30 days use America/New_York calendar days, including
today. An entire execution belongs to its start date. Stored timestamps are not
changed; legacy timestamps without an offset are interpreted as UTC.

Expand each pipeline for steps sorted by cost, token/duration summaries, and
individual executions linked to existing research/outreach inspection pages.
Successful results mean completed research runs or retained generated drafts;
abstentions/failures still contribute incurred charges. Average cost per successful
result is **all known pipeline charges / successful results**, not just charges on
successful requests. Zero successful results displays N/A.

Reporting sources and assumptions:

- Reads canonical research runs (`hybrid-research-*`), Daily Outreach prospect
  reviews, and their existing preparation billing journals. It does not include
  legacy research modes, isolated pilot workspaces or local manual Ollama drafts.
- Settled per-request journals take precedence; stored call metrics and
  manifest/hash-checked completion/acquisition/stage artifacts recover missing
  historical usage. A known run aggregate can supply an unattributed remainder;
  it is never added again on top of its constituent requests. Sub-picodollar
  binary-float drift in legacy rollups is ignored for remainder comparisons.
- Provider request IDs deduplicate across journals, database metrics, artifacts
  and executions (Exa/OpenRouter have separate namespaces). Input fingerprints
  match copies lacking IDs within an execution; distinct known request IDs remain
  distinct even with identical inputs. Duplicate execution records retain the
  charge on the earliest encountered research/review record. Conflicting amounts
  are disclosed, using journal precedence within an execution. Aggregate-only
  records without request identity cannot be reconciled across executions.
- Reservation amounts never enter spending. Unsettled requests and executions
  without usage remain unknown. Estimates are shown separately and excluded from
  actual expenditure and percentage denominators. Known zero is distinct from
  unknown. Missing/corrupt sources and conflicts display incomplete-accounting
  warnings; token and duration sums include available fields only.
- Research stages use verified assessment/planner/analysis output bindings and
  Exa endpoint receipts. Unsupported attribution remains Other / unattributed.
  Draft costs include only their own paid generation, never reused research.
  Aggregate/fallback rows are records, not reliable provider-request counts.
- Reporting uses read-only SQLite and bounded local journal reads. It does not
  reconcile holds, modify historical records, call providers, create jobs, or
  require a migration, additional configuration or external service.

Post-deployment acceptance (read-only; use existing production runs, no generation):

1. Open `/usage`; verify All time is selected, both pipelines appear, and expand
   their steps/executions. Check that `/reviews`, `/reviews2` and `/outreach` still
   open and the execution links select the associated research or draft.
2. Locate existing AH Law Firm research run 41. Where the retained receipts are
   available, reconcile acquisition $0.002, assessment $0.00080375, planning
   $0.0004095, searches $0.014 and dossier $0.00365575: total $0.020869.
   Missing evidence must show warnings/unattributed or unknown costs, not an
   invented step allocation. This is an acceptance example, not application data.
3. Compare a previously prepared Daily Outreach draft's generation audit with its
   execution cost; confirm reuse adds no research charge. Inspect any failed paid
   attempts and unknown charges. Shares should use known actual amounts only.
4. Switch date filters and confirm New York calendar boundaries, then restore
   All time. Opening/filtering pages must not create runs, change holds or alter
   historical records. Do not prepare new paid work for this acceptance check.

Offline validation: `uv run --locked --extra web pytest -q tests/test_usage.py`
covers the synthetic five-step reconciliation, both pipelines, reuse, failures,
estimates/unknowns/zero, reservations, deduplication, artifact fallback/integrity,
read-only normal Flask navigation and New York DST boundaries. Run the complete
suite with `uv run --locked --extra web python scripts/test-offline.py`.
Validation results: 19 focused tests and 1,824 full offline tests passed, with
18 expected private-artifact skips and one existing pytest deprecation warning.
Lock/dependency and whitespace checks passed. Docker build/smoke checks were
unavailable because the local Docker daemon socket is absent. Private production
artifacts were not accessed during development.

### Local outreach drafts

Start your locally installed Ollama service before generating a draft. The detail page reads Ollama's local installed-model list and offers available generation models in a dropdown. Embedding models are excluded. The default selection is `OLLAMA_MODEL` when installed, otherwise `qwen2.5:7b` when installed, otherwise the first available model. If Ollama is unavailable or no generation model is installed, generation is disabled with an explanation. The app never downloads a model. The detail page also offers five outreach objectives, three tones, short or medium length, and optional instructions. Generate creates a new saved draft; it never replaces an earlier one. Edit the subject and body and choose **Save edits** to persist changes, or use **Copy subject and body** to copy the current text. There is no send action.

The model dropdown reads names from `http://127.0.0.1:11434/api/tags`; the selected name is checked against that list again before generation. Only the organization's name, category, borough, and filtered description are sent to `http://127.0.0.1:11434/api/chat` along with your drafting settings. Email addresses, phone numbers, websites, other records, and credentials are excluded. The app disables proxy settings for these local requests, forbids redirects, caps response sizes, and times out generation after 90 seconds. Ollama must be trusted as a local service; do not expose it or the viewer through port forwarding. Source text is treated as untrusted quoted data and filtered for common prompt-injection patterns. Filtering and model instructions cannot guarantee factual output. Review every claim, sender capability, contact address, and applicable outreach law or site terms before using a draft.

Drafts are stored in the local `outreach_drafts` SQLite table with objective, tone, length, model, UTC creation time, original and edited text, status, personalization basis, and warnings. They remain there until the database is removed; there is no automatic retention cleanup. The browser uses a per-process form token for write requests. The viewer is intended for one trusted local operator and has no login.

To filter geographically, choose **Bronx**, **Brooklyn**, **Manhattan**, **Queens**, or **Staten Island** from **Borough**, then click **Apply**. Choose **All boroughs** to include records with no borough recorded. Borough selection stays active across pages and combines with the other filters. Opening an organization preserves all filters and the page number in the URL; **Back to results** restores that list, including after drafting or editing outreach. Each browser tab keeps its own navigation state. For CSV output, use `uv run nonprofit-leadgen export --borough "Staten Island" --output data/exports/staten_island.csv` (quote names containing spaces).

The lead list defaults to all organizations. Use **Website check → Reachable website only** to focus on organizations whose current listed URL had a latest check result of `reachable`. The **Website email** column shows **Found** when at least one extracted address is stored for the current listed URL. Filter by **With email** or **Without email**; the latter includes sites that have not been scanned yet. These filters combine with search and borough selection and remain active across pages. A reachable result or extracted address does not verify organization identity or approve outreach.

The viewer binds to `127.0.0.1` with debug mode off. It has no login because it is designed only for a trusted local machine; anyone with access to that machine can read the displayed data. Do not expose it through a public listener or port forward. HTML is escaped by Jinja, and the app sends restrictive browser security headers. Request access logs are suppressed to avoid logging search terms.

## Website reachability checks

`uv run nonprofit-leadgen validate-websites --limit 5` checks up to five currently listed organization websites and stores the results in SQLite. The command runs only when invoked; the maximum batch is 25. It skips URLs checked for the current claim within the last 30 days. Run `ingest` once after upgrading an older database to populate each source record's website claim. The lead list and detail page show the latest check for the currently listed URL.

To check **all currently eligible listed URLs in one manually started run**, use:

```sh
uv run nonprofit-leadgen validate-websites --all
```

This may take a long time across the full dataset. It prints and commits each result as it finishes, shows a status summary at the end, and respects per-host pacing and robots rules. Press Ctrl+C to stop; rerun the same command to resume. URLs with a check for the current claim in the last 30 days are skipped, including earlier errors. `--all` and `--limit` cannot be combined. The command does not run on a schedule or send outreach.

To inspect saved diagnostics for an ID printed by the checker, run `uv run nonprofit-leadgen website-checks --id 1234abcd` (replace the example prefix with yours). This reads recent checks without making new network requests. The CLI and detail page show bounded error categories such as `TimeoutError` or `DNS failed`; no raw response body or full page is logged.

Checks distinguish `reachable`, HTTP errors, network errors, robots restrictions, unsafe URLs, redirects to another domain, and non-HTML responses. A reachable site **does not verify organization identity, nonprofit status, or contact details**. A failed check does not remove the organization or its source-reported URL. Only check metadata (status, time, HTTP code, final URL, error type) is retained; page content is discarded. Check history remains local until the operator removes the database.

Website checking sends a GET for `robots.txt` and, if allowed, a bounded GET to the listed URL. The organization site sees the requester's IP address, requested path, and crawler user agent. The checker accepts only HTTP(S) domain names on standard ports, rejects private or reserved DNS answers, connects to the validated IP, verifies TLS hostnames, and checks redirects again. Redirects to other domains are not followed. It reads at most 1 KiB of a page and waits at least one second before requesting it. Review website terms before larger batches; some sites may block checks or have restrictive robots rules. No page links, scripts, or instructions are followed.

## Website email extraction

Run `uv run python email_grabber.py --limit 5` after `validate-websites`. It processes only organizations whose **latest check for the current website URL** is `reachable`. The default is five sites per run; `--limit` accepts 1–25. Use `--all` for one manually started run across all sites not yet scanned, or `--force` with a limited batch to rescan. Each site is committed separately; rerunning after interruption skips completed sites. `--db PATH` selects another local database. The script prints counts, never addresses or page contents.

It reads the homepage and up to four discovered contact/about pages on the same site. It respects robots.txt and per-host delays, rejects private DNS addresses and external redirects, and caps each HTML response at 256 KiB. It extracts visible text, including addresses split across inline HTML elements, and `mailto:` links; scripts and comments are ignored. To avoid collecting staff's personal addresses, it stores only general role inboxes such as `info@`, `contact@`, and `hello@`; it may miss other legitimate addresses and does not verify ownership. Review website terms and applicable outreach requirements before broad runs.

Emails are stored in `website_emails`, one row per organization, claimed URL, and address, with the source page, UTC extraction time, method, and `unverified` status. `website_email_scans` records scan status and counts. The lead detail page shows current-site emails. To join all emails for a current site:

```sql
SELECT o.organization_id, o.name, e.email, e.source_url
FROM organizations AS o
JOIN website_emails AS e
  ON e.organization_id = o.organization_id AND e.claimed_url = o.website
WHERE o.organization_id = ?
ORDER BY e.email;
```

The extracted addresses and scan history remain in the local SQLite database until removed by the operator. No HTML is retained, and no email is sent. A reachable website and posted address do not prove the website still belongs to the listed organization; verify both manually before use.

The database is automatically created at `data/nonprofits.db`. Database and exports stay local and are ignored by Git. No credentials or `.env` file are needed.

## Sources and data flow

- [NYC Community Based Organizations](https://data.cityofnewyork.us/Social-Services/NYC-Community-Based-Organizations/i4kb-6ab6): official Socrata CSV `i4kb-6ab6`; maps `organization_name`, `mission`, `street_address`, `city`, `state`, `postcode`, `website`, `borough`. No contact email or phone field.
- [NYC Women's Resource Network Database](https://catalog.data.gov/dataset/nyc-womens-resource-network-database): official Socrata CSV `pqg4-dm6b`; maps `organizationname`, `description`, `address1`, `city`, `postcode`, `url`, `phone`, `borough` and borough flags. Only rows marked `nonprofit=Y` are imported. The catalog says this dataset was last updated in 2018.

CSV downloads come only from fixed NYC Open Data API endpoints over HTTPS, requesting the built-in stable `:id` field. Downloads are bounded to 30 MiB with timeouts, a retry, a one-second delay between sources, and no redirects. Input columns are validated before storing. The `organizations` table holds normalized facts; `source_records` links every imported source row and its page URL, extraction method, and ingestion time. Matching across sources requires exact normalized name, street and ZIP. Missing fields remain null. Repeated imports of the same source ID update records. CSV exports prefix dangerous spreadsheet formula cells with an apostrophe.

Source-reported website and phone values are **unverified**. A listed URL is never fetched in Phase 1. No general organizational email is supplied by these fields. The women’s directory may be stale; verify contacts and organization status manually before outreach. Exact identity matching may leave real duplicates separate, by design. A website is only stored as a source claim, not proof of domain ownership.

Phone normalization removes numeric `.0` suffixes and formats US numbers as `212-555-0100` or `1-212-555-0100`, preserving a supplied country code. Other accepted phone formats, including extensions, retain their source formatting. Formatting does not verify a number.

The fixed API request has a 50,000-row limit; ingestion fails if that limit is reached, so pagination must be added before larger datasets are supported. The downloader rejects non-public DNS answers and redirects, but DNS resolution is not pinned to the connection, so DNS rebinding remains a limitation. Human review and a dependency vulnerability scan are recommended before sensitive deployment.

The CLI prints counts and error types, not raw records. Raw downloaded CSV is held in memory and not persisted. Any generated CSV may contain publicly listed contact details; handle it as local research data. Review the source terms and applicable outreach requirements before using the results.

The database and exports persist locally until the operator removes them. No automatic cleanup or remote backup is configured.

### Category filtering

Choose **Category** in the local viewer and click **Apply**. Options come from the database and include business categories and the existing nonprofit categories. New imported labels appear on the next request without code changes or a restart. Labels sort case-insensitively, while original source values remain unchanged. Existing comma-and-space separated category lists are read as individual labels; selecting a label matches its complete membership, never an unintended substring.

Choose **Organization type**, then **Apply**, to scope category options and counts. Counts show organizations in that type before applying borough, search, source, campaign or other filters; an organization counts once for each of its labels. **Uncategorized** selects missing, empty or whitespace-only category fields. **All categories** includes every organization, including uncategorized ones. If a retained selection has no matches in the selected type, it stays selected with a zero count. Filters, pagination and detail/draft/contact navigation retain selection state. Existing nonprofit category URLs remain valid even when that label currently has no rows.

CSV exports share dynamic category validation and complete-label filtering: `uv run nonprofit-leadgen export --category "dental office" --borough Queens --output data/exports/dental_queens.csv`. For missing categories use `--category __uncategorized__`. Category selections are case-insensitive. All category discovery/filtering reads local SQLite only; no migrations, new dependencies, standardized taxonomy or AI classification are needed.


## M2: local qualification and research previews

See [the M2 implementation report](docs/M2.md) for configuration, methodology, inventory metrics and deployment/rollback. M2 uses existing campaign memberships and database evidence only; it performs no network requests or inference. Source permission review remains separate from technical eligibility. Research lists never authorize external activity.

```bash
# Preview only; reads the operational database without migrating or writing it:
uv run nonprofit-leadgen --db data/nonprofits.db rank --campaign business_paid --date 2026-12-04
# Rehearse M2 persistence and selections on verified isolated copies (current migrations include schema 5):
uv run python scripts/validate_m2.py
# Use the isolated.db path printed/reported by the rehearsal:
uv run nonprofit-leadgen --db data/validation/REPLACE/isolated.db rank --campaign business_paid --date 2026-12-04 --persist --adopt-config
uv run nonprofit-leadgen --db data/validation/REPLACE/isolated.db research-queue --campaign business_paid --date 2026-12-04 --limit 100 --minimum B- --diversify
uv run python leads_web.py --db data/validation/REPLACE/isolated.db
```

The viewer's **Research priorities** link opens a paginated read-only preview with campaign, original category, industry, priority, geography, eligibility and readiness filters. Detail pages show saved ranking snapshots and CSRF-protected manual campaign decisions/global suppression. CLI `qualify` supports the same decisions. Changed configuration must increment its version and be adopted explicitly with `rank --persist --adopt-config --config local.json`; it creates a new campaign profile version and preserves prior definitions/decisions. No automatic campaign enrollment is performed.


## M2.1: Census ZIP/ZCTA context

See [M2.1 sources, methodology, comparison results and deployment/rollback](docs/M2.1.md). Shared schema-4 references add ACS 2020–2024 residential context and 2023 ZIP Business Patterns commercial/selected-industry context. Downloading sends only fixed public dataset requests to Census; names, addresses, contacts and ZIP lists stay local. Economics and ZIP-derived ranking are opt-in. The unchanged bundled configuration reproduces original M2.

```bash
# Public files only; cached under ignored data/census/ (no API key).
uv run nonprofit-leadgen census download --release acs-2024
uv run nonprofit-leadgen census download --release zbp-2023
uv run nonprofit-leadgen census download --release industry-2023
# Verified backup, isolated restore, imports, comparisons and aggregate report:
uv run python scripts/validate_m21.py
# Substitute the rehearsal path printed by validation; never develop on the operational DB.
uv run nonprofit-leadgen --db data/validation/REPLACE/isolated.db census import --release acs-2024 --directory data/census --dry-run
uv run nonprofit-leadgen --db data/validation/REPLACE/isolated.db census status
uv run nonprofit-leadgen --db data/validation/REPLACE/isolated.db rank --campaign business_paid --date 2026-12-04 --zip-geography
uv run nonprofit-leadgen --db data/validation/REPLACE/isolated.db research-queue --campaign business_paid --date 2026-12-04 --zip-geography --economic-mode residential --limit 100 --category 'dental office'
uv run python leads_web.py --db data/validation/REPLACE/isolated.db
```

`--economic-mode disabled|residential|commercial|industry` and `--zip-geography` are read-only experiment switches. Persist through the existing versioned configuration/adoption flow; see the report's JSON example. Research viewer filters include derived market, area income range, regional income/establishment-count quartiles and economic mode, with explicit unknowns and income/establishment sorting. Details show units, MOE, raw distribution/suppression values, county approximation warnings and release provenance. ZIP/ZCTA context describes areas, never an organization's budget, staffing or purchasing intent. Category fit, manual decisions and safety gates remain authoritative. Source-use permission review remains unresolved.

## M3.1b.2: explicit research prompts

Research keeps `organization-research-2` as its default, byte-for-byte reproducible.
Use `research --prompt-version organization-research-3` with the existing campaign,
model, authorization and explicit budget options to select the operational research
prompt. Version 3 prioritizes leadership, workflows, public systems, recent activity
and page-specific evidence; it does not assess opportunities. The UTC execution date
is added as trusted context and persisted in the existing run configuration. Python
callers may supply a validated `research_as_of` ISO date for replay. No new environment
variables, data destinations, schema fields or provider settings are introduced.
See [the controlled comparison](docs/M3.1b.2.md). Research artifacts remain local.

Experimental V4 is explicitly selectable with
`research --prompt-version organization-research-4` using the same model, campaign
and budget options. Its directed passes cover identity, leadership/contact discovery,
then external operational and technology intelligence, with selective fetch allocation
and final reconciliation of published emails into `professional_contacts`. These are
objectives within the existing single request, not additional application stages.
V4 uses the same validated trusted UTC date, configuration serialization/fingerprinting,
schema version 1, privacy/routing controls and research-only retention/reuse paths.
V2 and V3 text and historical configurations remain unchanged; CLI defaults to V2
and normal preparation retains its existing V3 default. No automatic contact acceptance
or outreach is introduced.

Experimental V5 is explicitly selectable with
`research --prompt-version organization-research-5` and the existing model, campaign
and budget options. It preserves V3 and adds three distinct search objectives
(identity/primary sources, leadership/emails/ownership, external operations/technology),
subject to configured limits, permissions and genuine tool failures. It also explicitly
restricts `professional_contacts.email` to source-published email addresses and requires
review of investigated-page URLs against their evidence IDs. V5 uses the same trusted
date, configuration fingerprints, schema, validation and artifact retention; all existing
prompts and production defaults remain unchanged.

After approved deployment, the owner will benchmark V5 against retained V3/V4 runs
for Ahad&Co CPA and Sidakis Insurance Agency using `openai/gpt-4.1-mini`, Exa search
and fetch, 3 searches, 10 results per search, 6 fetches, 9 tool calls, low search context
and 6000 output tokens (issue #64). Compare actual search execution, leadership,
contacts, operational/technology intelligence, evidence accuracy, cost, runtime and
successful completion. No paid benchmark is run by automated tests.

Offline instruction and integration checks do not establish live research quality.
After review, approval and deployment, the owner should compare paired V3/V4 runs
with identical retrieval/model/budget settings as described in issue #62, assessing
contact completeness/accuracy and operational intelligence separately from cost and
tool counts. No live paid research is part of automated validation.

Reasoning is an explicit CLI option: `research --reasoning-effort medium` (also
`none`, `low`, `high`, `xhigh`, subject to the selected endpoint). Omit it to keep
the exact existing provider request and configuration fingerprint. Explicit choices
are saved in the existing run configuration; endpoints must advertise reasoning,
tools and structured outputs. Private reasoning text is excluded and discarded;
only numeric reasoning/cache usage is retained, with missing usage left unknown.
Reasoning shares the completion allowance and output-token price, so it can leave
less space for the dossier. Incomplete output remains quarantined without repair
or automatic escalation. See [the reasoning evaluation](docs/M3.1b.4.md).

## M3: controlled organization research

M3.1c.1 evaluates separate evidence verification without changing the research
pipeline. The standalone `scripts/evaluate_verification.py` reads retained local
artifacts; its optional `--local` step uses only installed loopback Ollama, with no
tools or hosted requests. Outputs contain source excerpts and professional contact
details and must stay ignored/local. Existing output files are never overwritten.
See [the feasibility report](docs/M3.1c.1.md) for inputs, results, limitations and
human review requirements. This is an experiment, not a production acceptance step.

[The M3 report](docs/M3.md) describes architecture, official OpenRouter references,
limits, validation and deployment. M3 adds schema 5, structured evidence dossiers,
research history and optional OpenRouter research. It adds one runtime dependency, `python-dotenv`, for local configuration. All
execution is manual through the CLI; the existing viewer reads dossiers and filters
research status. No sending, scheduling, fit assessment or opportunity recommendations.

For local setup, create `.env` alongside `pyproject.toml` in the project root, copy
settings from `.env.example`, and enter your key there:

```dotenv
OPENROUTER_API_KEY=your-key-here
OPENROUTER_MODEL=openai/gpt-4.1-mini
```

Run `chmod 600 .env` to restrict access to your account. `.env` is already ignored
by Git; only `.env.example` belongs in version control. The CLI and viewer factory
read this checkout's `.env` regardless of the working directory, without searching
parent directories. Exported variables take precedence, including explicitly empty
values. Restart the application after editing `.env`.

Only the OpenRouter settings shown in `.env.example` and `OLLAMA_MODEL` are loaded.
Values are literal: `${VARIABLE}` and shell commands are not expanded or executed.
Missing files are harmless; files larger than 64 KiB or with unreadable/invalid UTF-8
content fail with a redacted error. Malformed assignments are skipped with a
line-number warning from the parser. Loading credentials does not authorize research
or spending. Plaintext `.env` files still need protection from other local users and
unapproved backups. For source or editable installs, configuration stays anchored to
the checkout; standalone wheel deployments should use exported environment variables.

The backend sends only the reviewed name, website claim, category, city/state/ZIP,
organization type and public description to OpenRouter, the explicitly configured
model provider and hosted search/fetch executors. Notes, outreach history, unrelated
contacts and Census context remain local. Preview the actual fields first. The owner’s standing authorization covers these public fields for OpenRouter, OpenAI
inference and Exa search/fetch. No per-organization external grant is required. Dataset
licensing assessments are managed separately by the owner. Unknown or unresolved
`source_permissions` do not block research; explicit denied sources remain blocked.
No recurring source-permission or individual approval is required. See
[M3.1d.1 policy and evaluation](docs/M3.1d.1.md).

```bash
# Use an isolated, explicitly migrated database; do not develop on data/nonprofits.db.
# Set OPENROUTER_API_KEY in the project-root .env or your shell/secret manager.
export OPENROUTER_MODEL=openai/gpt-4.1-mini
uv run nonprofit-leadgen --db data/validation/REPLACE/isolated.db research --id ORGANIZATION_ID --preview
# Imported public identity fields need no individual grant, including unknown permissions.
# For explicitly restricted imported fields, use independently sourced facts:
# add --public-input /path/to/local-public-input.json (format below).
uv run nonprofit-leadgen --db data/validation/REPLACE/isolated.db research --id ORGANIZATION_ID --budget 0.25 --request-budget 0.25
uv run nonprofit-leadgen --db data/validation/REPLACE/isolated.db research-history --id ORGANIZATION_ID
uv run nonprofit-leadgen --db data/validation/REPLACE/isolated.db research-status
# Human review of evidence and associations precedes each acceptance/selection:
uv run nonprofit-leadgen --db data/validation/REPLACE/isolated.db research-prefer --run RUN_ID
uv run nonprofit-leadgen --db data/validation/REPLACE/isolated.db research-accept-contacts --run RUN_ID
```

The model above is a low-cost evaluation candidate, not an evaluated recommendation.
Select `--model` or `OPENROUTER_MODEL` explicitly. The existing standing authorization
configuration remains `OpenAI` with `exa` search/fetch through `openrouter`; the legacy
provider setting is retained for historical configuration compatibility and does not
pin the actual inference endpoint. Other destination settings are blocked. Native/auto engines are deliberately unavailable in M3:
their search limits vary by provider. OpenRouter routes the selected model across eligible endpoints with data collection
denied and ZDR required. Endpoint catalogs and provider names do not block dispatch;
unsupported models or parameters surface as API errors, and output is validated locally.
Combination quality still needs live evaluation. No API calls occur during preview.

M3.1a.2 uses OpenRouter **Chat Completions** with strict `response_format.json_schema`.
Controlled Responses API calls lost the requested structure after hosted tools ran;
the comparable Chat configuration preserved it. Prompt `organization-research-2`
only clarifies the existing evidence-ID syntax. Dossier schema 1 and local validation
are unchanged. See [the compatibility investigation](docs/M3.1a.2.md) for experiments,
costs, the isolated successful run and remaining factual-review limitations.

Research defaults to one organization, maximum ten per batch. A campaign batch uses
`research --campaign business_paid --limit 3 --budget 0.75 --request-budget 0.25`.
It selects currently eligible candidates without explicit source denials and skips prior
research history. `--force` creates a new run after operator review; it cannot bypass
explicit restrictions, approved provider/executor destinations, suppression, prior-contact holds or an active run. Historical grants cannot authorize destinations outside the standing policy. For an abandoned
request, inspect billing, stop the original process and use `research-status
--recover-run RUN_ID`; recovery never retries the request. Limits are configurable;
unknown costs/errors stop the batch, and local reservations cannot cap an in-flight
charge. Use a separately credit-limited provider key for a stronger spending boundary.
Reported search queries overlap aggregate executed tool calls; never add them or
subtract them to invent a fetch count. Missing fetch counts remain unknown. Without
independent counts, a missing actual charge also leaves the full cost estimate unknown.
Hosted limits are requested controls, not a locally enforceable spending guarantee.

Dossiers, citations, accepted unverified contacts and numeric usage metadata stay in
local SQLite until manually removed. No automatic retention cleanup or cloud backup
is added. Provider citations support source provenance, not independent verification;
model-only URLs, identity differences and information gaps remain explicit. Hosted
fetching/search privacy, source restrictions and factual associations require human
review. M3's initial implementation used mocked tests; M3.1a.2 subsequently produced
one locally validated live dossier in an isolated store. Validation does not establish
the accuracy of claims or contact associations.

Evidence publication dates retain source precision: `YYYY`, `YYYY-MM`, `YYYY-MM-DD`,
or an empty string for unknown dates. Missing months/days are never filled in.
Calendar validation does not establish recency: partial, ambiguous, future or conflicting
dates cannot establish recent activity. Publication dates do not establish event dates
or customer-review activity; retained source evidence and human review remain required.

Research diagnostics (database schema 6): rejected model output is quarantined locally in the existing research run, with validation stage/code/field path, completion metadata and bounded original text. Use these read-only commands on an explicitly migrated isolated database:

```bash
uv run nonprofit-leadgen --db ISOLATED_DB research-diagnostics --run RUN_ID
uv run nonprofit-leadgen --db ISOLATED_DB research-revalidate --run RUN_ID
```

Revalidation makes no network calls, incurs no API cost and never promotes output or alters history. It reports the current validator/dossier schema versions; older runs without original output report `unavailable`. Output remains untrusted even when current validation passes. The detail viewer shows failed-run diagnostics and escaped rejected text in a collapsed panel. No web mutation endpoint was added.

Offline replay also accepts an explicit version-1 local human name adjudication
with `research-revalidate --run RUN_ID --adjudication LOCAL_JSON --sources ACQUIRED_DOCUMENTS_JSON`.
Exact run/input/output/diagnostic and acquired block hashes are required. Classification
alone never accepts an identity; structural/reference/domain/conflict errors remain vetoes.
Replay never changes stored status, contacts or canonical identities.

`research --continue-record-failures` explicitly enables bounded quarantine (two
consecutive or three total failures). In this mode `--budget` is cumulative across
all research history in the isolated database. Explicit `--accounting-scope research-only`
or `--accounting-scope shared` is required. Shared scope requires every applicable
semantic journal via repeated `--billing-directory` options. The scope, ceiling and
observed journal snapshots bind subsequent invocations; omission or change stops.
Before reconciliation or budget checks, a valid declaration is durably stored in
`DATABASE.continuation-scope.json` beside the database, including attempts that never
dispatch. Keep this private local sidecar with that database; it is not a charge
journal. Invalid declarations create no binding; persistence failures stop execution.
Unknown costs, unsettled journals and systemic
failures stop; force and retries are forbidden. Default batches and existing evaluation
drivers retain their current stops. These options do not authorize resuming the frozen
cohort. See [the implementation and artifact contract](docs/M3.1d.5.md).

Limits: 250,000 UTF-8 bytes of original structured text; excess is an explicitly marked prefix that cannot reproduce the original offline. Parsed candidate JSON is retained separately only within 250,000 encoded bytes; otherwise `candidate_omitted` is true. Normalized citations are capped at 150 and 250,000 encoded bytes with `citations_truncated` on overflow. Completion status and termination reason are capped at 100 characters. A 4,000,000-byte database constraint bounds the complete JSON artifact, including escaping. No HTTP bodies/envelopes, request headers, cookies, credentials or environment are archived. Local retention/cleanup remains manual; do not commit or upload diagnostic artifacts. See [the diagnostic report](docs/M3.1a.1.md) for failure semantics, schema audit and the separately authorized live-test procedure. Operational migration/deployment is separate from this change.

Diagnostics additionally retain bounded item metadata (at most 100 output items and
100 content summaries per item: type/status/role/phase and text byte lengths, with
80-character labels) and Chat finish reasons. Chat summaries describe the normalized
final choice, not a hidden server-tool transcript. Tool arguments/results and unrestricted
response envelopes remain excluded.

Historical accounting accepts the retained Chat native finish `completed` only
with normalized `stop` and all existing billing checks. Missing legacy Responses
Chat metadata remains distinct from contradictory/incomplete records. The 77
retained semantic charges reconcile. An explicit local historical dispatch review
can now separate settled billing from failed-result acceptance, including missing
legacy diagnostics and exhausted output. It requires independently retained billing
evidence and resolved systemic/security concerns; it never promotes a dossier or
excludes spending. No real historical approvals are installed by this change.
See the [review contract and actual-artifact checks](docs/HISTORICAL_DISPATCH.md)
and [original compatibility findings](docs/HISTORICAL_ACCOUNTING.md).


### Explicit research verification

A separate retained-input path accepts `research-verify --run RUN_ID --adjudication
LOCAL_JSON --sources ACQUIRED_DOCUMENTS_JSON`. It requires a fresh successful replay
with `adjudication_applied=True`; retained safety flags, incomplete retention and
structural errors veto it. It verifies the original derived candidate through the
existing checks and writes a separate hash-bound receipt, preserving the original
name mismatch, status and dossier. This path disables acquisition and rejects nonempty
`--approved-urls`. Semantic verification remains explicit and uses existing controls.
It cannot select preference, accept contacts or update canonical data. Human review
remains pending. See [the review remediation](docs/M3.1d.5.md#review-remediation-and-derived-verification).

Verification is separate from original research and human approval. It writes UUID
JSON receipts under ignored `data/verification/`, with source blocks, outcomes,
configuration and a separate supported factual subset. It never writes SQLite,
selects a preferred dossier or accepts a contact. Keep receipts local; inspect every
material claim before using it downstream. See [M3.1c.2](docs/M3.1c.2.md) for evaluation,
limitations, source authorization and isolated operator instructions.

```bash
uv run nonprofit-leadgen --db data/validation/m319/isolated.db research-verify \
  --run 6 --sources data/validation/m318/sources.json \
  --directory data/validation/m319/operator-offline --approved-urls /path/to/empty-list.json
uv run nonprofit-leadgen --db data/validation/m319/isolated.db research-verification-history \
  --run 6 --directory data/validation/m319/operator-offline
```

Default execution reuses retained sources and acquires missing relevant public evidence
URLs under the standing policy (maximum 25 URLs per execution). To guarantee offline
source reuse, pass `--approved-urls` pointing to a local JSON file containing `[]`.
Semantic verification is opt-in with `--semantic`. Its default backend is
`--semantic-backend openrouter`, using `openai/gpt-5-mini` at minimal supported
reasoning effort (the model requires reasoning). Supply `--semantic-budget 0.25`
(or a smaller positive USD ceiling) for the cumulative spend in that receipt directory.
The adapter reuses existing OpenRouter authentication/transport and data-collection-denied, ZDR routing
across eligible providers for the selected model. It sends only the selected public
claim and bounded public-source blocks; web/search/fetch and all other tools/plugins
are disabled. It never sends private notes, whole databases or human audit labels.
The original prompt, 12-block/6,500-character selection, schema, IDs and local
validation are shared with Ollama. Acquisition and receipts remain local.

A local append-only `billing/` journal reserves bounded input/output cost before
serial POSTs and settles actual reported cost. Missing/unknown charges, interrupted
requests or reservation overruns keep a financial hold. Explicit uncharged API
rejections and settled invalid output retain the error without a financial hold.
There are no automatic paid retries or model fallbacks. Token rates are estimates,
not endpoint pricing ceilings; actual reported charges remain authoritative. Reuse the same directory to share its
ceiling across runs; changing directories does not create new spending authorization.
Reservations cannot guarantee a hard cap on a provider's in-flight charge. Keep the
journal with the receipts; do not clear holds to resume an incomplete experiment.

`--semantic --semantic-backend ollama` or the compatible `--local-semantic`
explicitly enables the installed `qwen3.8-27b-16k:latest` model
at loopback Ollama; it never downloads or switches models. Optional `--approved-urls`
optionally narrows acquisition to a JSON list of at most 25 exact URLs; individual
URL approval is unnecessary. `--restricted-urls` supplies exact URL prohibitions that
also exclude retained material and apply at every redirect. Yelp is excluded from local
acquisition and hosted search/fetch; provider compliance remains an external boundary.
Candidate model URLs must pass the existing bounded robots-aware transport and
source/identity checks. No automatic research hook or scheduler is included.
Only the existing `OPENROUTER_API_KEY` is needed for hosted semantics; research-model
environment settings do not change the semantic model. See [remote evaluation](docs/M3.1d.3.md).

Verification uses a **2 MiB** HTML response cap through the shared transport;
email extraction and other consumers retain their **256 KiB** default. Streaming
reads stop at the cap plus one overflow byte; oversized bodies never reach parsing.
Receipts record requested/final URLs, HTTP status/type, declared content length,
observed body bytes, applicable cap, failure reason and acquisition time. Byte counts
exclude headers and robots requests and describe the last attempted page response;
unknown page metadata is null when policy prevents retrieval. On overflow the byte
count is a lower bound on the full body. Retained evidence is bounded to 240 separate blocks of at most 2,000 characters,
with the original 120,000-character total budget per document. Navigation links and
repeated text are removed; whole-page claim relevance selects blocks when the bounds
are exceeded. Source order, content fingerprints and selected block indices are
retained. Any omitted substantive blocks are flagged for human review;
raw HTML is discarded. Acquisition success does not establish factual support.
Local inference still sees at most 12 blocks / 6,500 source characters per claim.
Identity, relevant decision-makers, contact channels and operational/technology facts
precede generic background. Absent named leaders and contact-association holds are
explicit evidence gaps. Malformed JSON, schema errors and invalid citations quarantine
only that claim, without retry. Transport/runtime unavailability, resource bounds and
suspicious source instructions stop subsequent inference. Diagnostics retain controlled
stage/code/path or JSON offsets, bounded rejected model output and its hash; no HTTP
bodies or exception strings are logged. Original receipts are never rewritten.
See [the extraction and isolation evaluation](docs/M3.1d.2b.md) for results and limits.

Independent public inputs are a small local JSON document, supplied with `research
--id ORGANIZATION_ID --public-input PATH`. Only `fields` go to the provider; provenance
is retained locally in the run configuration. Omitted fields never fall back to imports.
For example (synthetic data):

```json
{"fields":{"name":"Example Organization","website":"https://example.org/"},"source_url":"https://example.org/about","retrieved_at":"2026-12-04T12:00:00+00:00"}
```

The source and timestamp document evidence, not proof of ownership or licensing.
Do not copy restricted imports into this document. Human source/identity review remains
necessary where ambiguous; no manual external-processing approval is needed. The
legacy `research-authorize` command remains for historical source decisions and explicit
holds; routine research does not require it. No schema migration or new service is needed.


### Isolated M5 opportunity pilot

The [M5 evaluation](docs/M5_OPPORTUNITY_PILOT.md) uses the four existing reviewed
dossiers to produce unaccepted consulting hypotheses. Run
`.venv/bin/python scripts/evaluate_opportunities.py --output data/validation/NEW_DIRECTORY`
for offline preparation only. It rechecks retained identity/eligibility and original
billing read-only; it does not research, accept contacts or draft messages.
The completed hosted experiment used four serial OpenRouter/OpenAI GPT-5 Mini calls,
no tools/retries and a $0.10 incremental ceiling. Its permanent dispatch checkpoint
blocks another paid execution. No new environment settings are needed; existing
`OPENROUTER_API_KEY` applies only to an explicitly executed hosted run.

Only allowlisted reviewed public organizational claims/excerpts, restrictions and
QTB delivery assumptions reach the existing provider. Provenance, private notes,
full dossiers/databases and credentials remain local. Exact references and schema
validation establish structure, not opportunity truth. Review the full generated
outputs and separate evaluator findings before considering any future discovery.
No CLI/viewer, operational data, schema or outreach flow is changed.


### M6 draft-only evaluation

The isolated M6 generator uses approved personal founder positioning, a 50–100-word
target with no minimum and a 125-word maximum. Evidence and contact restrictions
remain mandatory. Content-quality rejection with settled billing permits bounded
unrelated continuation; financial, security and systemic failures retain stops.
The Pace/Naz refinement evaluation is complete; its checkpoint prevents repeats.
Neither generated draft is approved for outreach. No contact is accepted or message
sent. See [results, accounting and limitations](docs/M6_OUTREACH_PILOT.md). Existing
OpenRouter settings suffice; no dependencies or configuration were added.

### M7 isolated prospect review

For a separate loopback review process and recovery of private historical artifacts, see
[review access and recovery](docs/REVIEW_RECOVERY.md). The default production deployment
does not enable review.

The retained four-prospect evaluation can be reviewed in the existing viewer:

```sh
.venv/bin/python leads_web.py --review-directory data/validation/m7-human-review --port 5057
```

Open `http://127.0.0.1:5057/review`. The queue joins evidence, qualifications, contacts,
opportunities and editable drafts. Explicit contact/message review, rejection and
deferral are saved only in the isolated copy. Original model text remains separate;
editing clears message approval. Copy subject/body for manual use. No sending or
Gmail integration exists, and evaluation approvals never update canonical contacts.
All existing viewer write actions are disabled in this mode.

If all required retained artifacts are present, a new workspace can be prepared (it will not contain prior review history):
`.venv/bin/python scripts/prepare_prospect_review.py --output data/validation/m7-human-review`.
No inference, research or provider calls are made. See [workflow, retained outcomes,
limitations and installation decisions](docs/M7_PROSPECT_REVIEW.md).

### Integrated prospect preparation (M8, isolated workspaces)

`nonprofit-leadgen prepare-prospects` offers `prepare`, `preview`, `run` and `status`.
It combines existing research, verification, contact refinement, opportunity analysis
and drafting into the M7 review queue, with persisted stage statuses, bounded serial
execution and resumability. `prepare` backs up the selected database and migrates
only the copy; `preview` makes no provider calls. A live `run` requires a separately
authorized scope/budget and explicit settings JSON. No live execution is authorized
by the implementation milestone. See [M8 workflow and pilot proposal](docs/M8_PIPELINE.md)
for commands, accounting/interruption limits, synthetic evaluation and security review.

### Synthetic production review data

The offline `prepare-synthetic-reviews` command previews or appends five clearly
marked synthetic packets for owner-selected existing businesses in schema 7.
See [selection, backup, rehearsal and owner operation](docs/SYNTHETIC_REVIEWS.md).
It makes no provider calls and writes no financial records.

### Production Docker packaging

See [production configuration, migration, backup and CI](docs/PRODUCTION.md).
Compose provides persistent data and loopback port 5055, single-worker Gunicorn,
private external configuration and health/readiness checks. Web hosting needs no
Ollama or paid inference credentials. CI tests and smoke-tests the image before
main-only GHCR publication. Operational migration/deployment and live M8 acceptance
remain separate; no scheduling or server installation is included.

Owner-controlled automatic schema upgrades default to disabled. The existing
[deployment engine](docs/AUTOMATIC_DEPLOYMENT.md#owner-opt-in-and-initial-schema-7-rollout-on-qtb-server)
supports an explicit schema 6→7 opt-in with backup, rehearsal and transactional
migration. Recovery retains current data and stops if the previous image cannot
read the upgraded schema. Installation and the initial rollout remain owner-operated.

LG4 adds owner-installed [automatic production deployment](docs/AUTOMATIC_DEPLOYMENT.md),
adapted from Procurement Guru: validated-main publication receipts, immutable
digests, a systemd poller, private backups, readiness checks and image rollback
against current data. Installation and enabling require owner review and successful
production count verification against the migration baseline; nothing deploys from
the development checkout.

Deployment and rollback activation use unpublished containers, including the legacy
baseline; port publication follows a durable readiness-checked decision. Recovery
checks the complete configuration input set. Backup/rehearsal use private disk
scratch with capacity checks before web shutdown. Tailscale configuration is retained.

Production prospect preparation and human review are available in normal navigation at
`/reviews` and from eligible organization pages. Explicit starts prepare one prospect
with a $0.50 allowance, using existing OpenRouter credentials and configured research
model (default `openai/gpt-4.1-mini`). Saved evidence, contacts and drafts support
human editing, approval/defer/reject, review history and approved text copying.
Synthetic packets remain inspection only; no email is sent. See
[Persistent prospect reviews](docs/PERSISTENT_REVIEWS.md) for behavior, safeguards
and the read-only interaction limits.

Stopped production attempts retain their partial results. For an interrupted attempt,
review its error in `/reviews`, correct the cause, and use **Reconcile and close stopped
attempt**. The application checks all retained research charges, completion journals,
and accounting snapshots before closing the hold; unknown charges remain blocked.
Then explicitly start a new preparation attempt. Matching completed research is reused,
and failed output is never promoted or approved by recovery. No database edits or
server configuration changes are required for an uncharged endpoint-preflight failure.

### Research-only preparation and quality benchmarks (#60)

Select **Research only — unverified** in the normal preparation form or set
`LEAD_GENERATOR_PREPARATION_MODE=research-only` in the existing application environment
file. Strict verification remains the default and is always selectable. Research-only
uses the same research model, prompt, schema and search/fetch settings. It skips
independent acquisition, semantic verification, contact qualification and outreach
preparation deliberately, rather than recording verification failure. Existing
structural, source restriction, spending and accounting checks still apply.

A matching completed run is reused. The retained-output form can also select this
mode, using existing read-only revalidation without promoting the original artifact.
Optional exploratory opportunities use the existing bounded analyzer and public
research observations in a separate unverified stage within the existing $0.50
attempt budget. They never establish identity, accepted contacts or outreach eligibility.
No sending occurs. Original dossiers, citations, status and billing remain unchanged.

Every retained research view offers human-readable text, JSON/provenance and a
benchmark template download. These read-only exports need no inference key or new
paid request, including when verification failed or sources are unavailable. Invalid
or incomplete runs without accepted dossier JSON export metadata only; inspect the
original diagnostics separately. Export files contain public contact candidates and
should stay in the ignored `exports/` directory.

Equivalent offline CLI usage (run IDs refer to the selected database):

```bash
nonprofit-leadgen --db data/nonprofits.db research-export --run 8 --format txt
nonprofit-leadgen --db data/nonprofits.db research-export --run 8 --format json
nonprofit-leadgen --db data/nonprofits.db research-export --run 8 --format benchmark
nonprofit-leadgen --db data/nonprofits.db research-export --run 8 --assessment exports/assessment.json
```

Save the template locally and fill it from independent human or ChatGPT research.
Record evaluator, comparator, reference sources and notes. Score factual accuracy,
completeness, identity correctness, contact correctness and commercial usefulness on
0–5 (0 unacceptable, 3 useful with material gaps, 5 excellent). Count assessed and
unsupported claims; use null for unassessed metrics. For verification, a positive is
a claim marked supported: count false positives against the independent reference,
and false negatives when a reference-supported claim was rejected. Deliberately
skipped or unavailable verification remains unassessed, not a negative result.
The comparison reports unsupported-claim rate, FP/(FP+TN), FN/(FN+TP), original
execution duration/cost and optional comparator duration/cost. Null denominators
remain unknown. The original run SHA256 binds assessments to retained artifacts;
a mismatched assessment is rejected. Scores are human judgments, never automatic
verification or approval. No reference research or live quality evaluation is run
by this command.


### Experimental hybrid research (`/reviews2`, issue #66)

The normal application now includes **Hybrid research** in navigation. Select an
existing campaign and prospect at `/reviews2`, explicitly authorize the bounded
paid run, and inspect its status, dossier, route, sources, limitations, published
contact candidates, per-call costs/tokens/timing and retained execution artifacts.
The prospect picker searches names within the selected campaign after a short
pause, showing up to 20 matches with organization IDs. Select a match with the
mouse or arrow keys and Enter to load its history automatically. No prospect is
selected on initial load or campaign change. Editing the search disables the previous
paid authorization controls until a selected prospect’s workspace loads.
Search and selection are local and never start paid research.
History links preserve previous runs; **Rerun hybrid research for …** creates a new
run and rejects stale forms. Reload the workspace to inspect a running request.
Execution uses the existing synchronous production request model and shared lock;
there is no automatic retry or additional worker service.

Configure `EXA_API_KEY` alongside the existing `OPENROUTER_API_KEY` in the normal
production-managed environment/secret file. Both keys are checked before starting.
No migration, manual data initialization or standalone POC directory is required.
Hybrid analysis uses the existing no-tools OpenRouter `openai/gpt-5-mini` adapter,
including its OpenAI routing/privacy policy and token reservations; legacy research
model settings and `/reviews` preparation remain unchanged.

The algorithm adapts the reference at pinned commit
`eb68bdcb1258c5373a74dfb2ff7cf0fab5c07f43`: Exa Contents retrieves the official
website and up to three linked subpages; a small sufficiency assessment selects
zero external searches (`website_only`), two material-gap searches
(`website_plus_targeted`), or four searches when the website/assessment is
unavailable or invalid (`full_fallback`). Exact assessment quotes must appear in
retrieved pages. Each new assessment observation requires a categorical `kind`.
Website-only routing requires supported identity and at least one surviving
qualifying service, specialty, workflow, digital feature, customer segment or
business development observation. Contact/location/identity, generic industry or
marketing, leadership and ratings cannot qualify on their own. A local guard
rejects obvious mislabeled contact boilerplate and hypothetical recommendations;
it checks for grounded content beyond identity metadata without a provider call.
It is a conservative lexical check, not proof of semantic entailment or live model
accuracy. `assessment-output.json` retains the raw response; `assessment.json`
records the `model_decision`, effective `decision` and `override_reasons`. An
insufficient model decision is never promoted. Existing artifacts remain unchanged.
Local V3.3 filtering, extraction, bounded passages, structured
analysis and dossier assembly preserve source associations. Missing names,
headcounts or other optional intelligence do not force escalation. Failed
acquisition with a known settled response and no usable pages uses fallback;
unknown charges or systemic failures stop execution, preserving available output.

Before production validation, hybrid research omits optional `observed` or
`source_reported` findings with empty evidence IDs and records a quality warning
with the original section and index. Original analysis and `assembly.json` remain
intact; `normalized-assembly.json` retains the canonical candidate. Required
identity/summary fields, malformed data and unknown references still fail
validation. Production validation failures retain a bounded `validation-diagnostic.json`
and show the specific validator error in the hybrid workspace. These artifacts use
the existing fingerprints and integrity checks.

Runs use the existing `research_runs` dossier/evidence/metrics storage with prompt
version `hybrid-research-3.3`, plus existing preparation reservation journals and
private artifacts under `<database>.preparation/<attempt>/`. Each paid call reserves
before dispatch and settles actual reported charges. Exa reserves $0.05 per call;
the run allowance stays $0.25. Set `LEAD_GENERATOR_HYBRID_BATCH_BUDGET` in the
normal production-managed environment file to authorize an absolute cumulative
hybrid spending ceiling in USD (default $0.50 when unset). The value must be finite
and positive; empty, zero, negative or invalid values block execution. This is not
a fresh allowance: all historical spending reconciled through the shared ledger
counts toward the ceiling. `/reviews2` displays the effective ceiling; each new
run records it in its accounting declaration. Existing declarations and journals
remain unchanged and reconcile against their recorded authorization context.
Legacy preparation budgets remain unchanged. These are local dispatch controls,
not hard caps on an in-flight provider request. Budget exhaustion, unsettled reservations, unknown
charges, duplicates, overruns and changed accounting artifacts retain financial
holds. The application never resets history or increases spending ceilings.
Interrupted work remains visibly running/failed and must be investigated before
further paid work; there is no automatic recovery or inferred charge settlement.

Dossiers are structurally validated; identity uncertainty and non-blocking quality
warnings remain visible with completed research. Identity/contact claims are
**unverified**. Hybrid runs are excluded from legacy history/reuse and cannot be
used as retained legacy preparation inputs. No legacy review, preferred dossier,
canonical contact, qualification or outreach approval is updated.

After review and normal deployment, the owner can pilot approximately 10–20
prospects, subject to the configured ceiling less reconciled historical spending.
Inspect each route, source passage, personalization usefulness, contact publication, failure outcome and
actual cost/time before explicitly choosing another run. Existing accounting holds
must be resolved with independently established billing; do not delete journals or
restart allowances to continue the pilot. No live paid evaluation was performed
during implementation; offline tests use synthetic records and mocked providers.
Direct Exa calls send only bounded public identity/search data to `api.exa.ai`;
bounded public excerpts go through the existing OpenRouter transport. The app does
not directly crawl returned URLs. Provider acquisition is not independent source
verification and does not establish factual accuracy or outreach permission.

### Hybrid retained contact recovery (issues #76 and #78)

After normal deployment, open `/reviews2`, choose the original campaign and
prospect, and select **Run 32**, **Run 35**, **Run 36**, **Run 38** or **Run 39** in its history. The
**Retained-evidence contact preview** appears alongside the original dossier.
Select **Contact preview JSON and provenance** for a read-only JSON view, or open
these paths directly on the existing viewer (using its normal authentication):

- `/reviews2/runs/32/contacts`
- `/reviews2/runs/35/contacts`
- `/reviews2/runs/36/contacts`
- `/reviews2/runs/38/contacts`
- `/reviews2/runs/39/contacts`

These GET requests only read the selected database and hash-checked
`organization.json` and `evidence.json` in its existing `.preparation` directory.
They work with pre-fix artifacts, do not require Exa/OpenRouter credentials and
never run acquisition, analysis or paid research. Do not click **Rerun hybrid
research** to recover historical contacts. No dossier, run record, canonical
website/contact, accounting artifact or hash is rewritten; the derived preview
is not persisted. Missing or changed retained artifacts produce an unavailable
preview rather than reconstructed evidence.

The original omission occurred because extraction discarded addresses whose email
domain differed from the seed website. Same-domain extraction remains intact.
Additional observations use original/possible alternative website relationships,
target-specific titles or explicit business names together with local publication
context. Retained public phone/address fields support attribution when present. An Email label is optional: bare mailbox lists, Markdown, plural labels,
comma-separated addresses and site contact sentences can establish publication.
Business-name/domain similarity supports review even with a generic SEO title; it
does not establish official ownership. Unrelated article prose or another business
heading cannot borrow attribution from a relevant source title. Observations are
deduplicated without case sensitivity and retain publication text, source URLs and evidence IDs.
Alternate-domain, public-provider and third-party contacts appear separately as
**unverified, review required**. Source classification stays relative to the
original website; alternate ownership and uncertain identity are never confirmed.
No personal identity is inferred from a mailbox and no acceptance, deliverability
verification or outreach approval is granted.

Expected pilot equivalents: run 32 retains `info@448management.com`; run 35 can
expose `212contracting@gmail.com` while retaining identity uncertainty; run 36 can
expose `attorney@ahlawfirmpllc.com` and directory-published `ahlawny@aol.com` with
review reasons and provenance. Run 38 preserves `support@ahlawny.com` and exposes
`ahlawny@aol.com`; run 39 exposes the same Gmail contact as run 35. Placeholder-only
evidence remains unavailable.
The heuristic deliberately abstains on ambiguous prose, missing target attribution,
publisher/platform mailboxes and guesses. The JSON preview includes
`attribution_diagnostics` (per-publication `accepted`, machine-readable
`reason_codes`, source classification, URL and excerpt) and `source_scope`
(including excluded sources). Here `accepted` means eligible for candidate review,
not contact approval. These diagnostics are also retained on extracted cross-domain
email observations for new runs. There are no calibrated probability scores.
Offline regressions use the public production passages supplied in issue #78;
actual retained production artifacts are not included in the checkout and must
be inspected locally with the steps above.
