# Hybrid Research V3.3 — Integration Reference

## Objective

Generate sufficient, evidence-backed business intelligence for
personalized B2B outreach while minimizing API costs and research time.

## Validated architecture

1. Direct Exa retrieval of the official website and up to three subpages.
2. Lightweight LLM assessment of outreach research sufficiency.
3. Adaptive selection of external research depth.
4. Local evidence normalization, filtering and passage construction.
5. Structured LLM analysis.
6. Dossier assembly and non-blocking validation warnings.

## Research routes

| Route | External searches |
|---|---:|
| website_only | 0 |
| website_plus_targeted | 2 |
| full_fallback | 4 |

Missing leadership, revenue, employee counts or internal technology
details do not independently justify additional research.

## Experimental results

| Metric | Website-only | Website + targeted |
|---|---:|---:|
| Direct website pages | 4 | 1 |
| External searches | 0 | 2 |
| Processing time | 25.73s | 37.95s |
| Actual API cost | $0.009804 | $0.023162 |
| Estimated uncached cost | $0.014144 | $0.023162 |
| Schema errors | 0 | 0 |
| Outreach readiness | High | High |

Both adaptive routes were successfully tested against real businesses.

Full fallback was tested using mocked API responses in V3.3.
Website retrieval failure and continued external research were also
demonstrated in a live V3.2 run.

The sample size is small and does not establish production-wide
cost or research quality averages.

## Production integration requirements

- Treat the Python file as a reference implementation, not a
  production-ready module.
- Inspect and reuse existing Lead Generator research abstractions,
  including the experimental V5 implementation.
- Preserve the existing production dossier schema.
- Integrate with existing configuration, billing, budgeting,
  persistence, artifacts and research history.
- Use production-managed API credentials.
- Preserve uncertainty, evidence provenance and human review.
- Retain legacy research for comparison and rollback.
- Do not copy interactive prompts or standalone CLI infrastructure.
- Do not add automatic sending or redesign unrelated workflows.

## Known limitations

- Occasional source-level citation warnings.
- Potential email extraction artifacts.
- Potential numeric extraction false positives.
- Website retrieval can fail or return limited content.
- Missing website URLs require a production fallback path.

These are reference findings, not instructions to expand the
integration scope into comprehensive research verification.

