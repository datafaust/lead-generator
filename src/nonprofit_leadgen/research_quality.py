"""Read-only research exports and human-scored, artifact-bound comparisons.

No acquisition, model dispatch, verification or contact promotion occurs here.
"""
import json
import math

from .research_identity import digest
from .research_schema import SECTIONS, validate_dossier

RESTRICTIONS = ['All reported facts are source-reported and unverified, including model-reported identity matches; hypotheses remain inferences.',
                'Provider citations do not establish independent acquisition or verification.',
                'No verified identity, contact acceptance or outreach eligibility. Human review required.']
SCORES = ('factual_accuracy', 'research_completeness', 'identity_correctness',
          'contact_correctness', 'commercial_usefulness')
COUNTS = ('assessed_claims', 'unsupported_claims', 'verification_true_positives',
          'verification_false_positives', 'verification_true_negatives', 'verification_false_negatives')


def export_run(db, run_id):
    row = db.execute('SELECT * FROM research_runs WHERE run_id=?', (run_id,)).fetchone()
    if row is None:
        raise ValueError('research_run_not_found')
    row = dict(row)
    dossier = json.loads(row['dossier_json'] or 'null')
    citations = json.loads(row['citations_json'] or '[]')
    if dossier is not None:
        # Structural validation only. Never rewrite historical status or bytes.
        dossier, _, _ = validate_dossier(dossier, citations)
    metrics = json.loads(row['metrics_json'] or '{}')
    attempts = [dict(preparation_run_id=r['preparation_run_id'],
                     mode=json.loads(r['settings_json']).get('mode', 'strict'),
                     status=r['status'], summary=json.loads(r['summary_json']))
                for r in db.execute('''SELECT DISTINCT p.* FROM preparation_runs p
                    JOIN prospect_reviews v USING(preparation_run_id) WHERE v.research_run_id=?''', (run_id,))]
    return dict(version='research-export-1', status='source_reported_unverified',
        restrictions=RESTRICTIONS.copy(), dossier=dossier,
        provenance=dict(run_id=run_id, organization_id=row['organization_id'], original_status=row['status'],
            original_run_sha256=digest(row), model=row['model'], prompt_version=row['prompt_version'],
            schema_version=row['schema_version'], configuration=json.loads(row['configuration_json']),
            started_at=row['started_at'], completed_at=row['completed_at'],
            duration_seconds=row['duration_seconds'], actual_cost=metrics.get('actual_cost'),
            metrics=metrics, provider_citations=citations,
            source_references=(dossier or {}).get('evidence', [])),
        preparations=attempts)


def text_export(artifact):
    p = artifact['provenance']
    lines = ['RESEARCH DOSSIER — SOURCE-REPORTED AND UNVERIFIED', *artifact['restrictions'],
             f"Run {p['run_id']} | {p['model']} | prompt {p['prompt_version']}",
             f"Duration: {p['duration_seconds']} seconds | actual cost USD: {p['actual_cost']}",
             f"Original artifact SHA256: {p['original_run_sha256']}"]
    d = artifact['dossier']
    if d is None:
        return '\n'.join(lines + ['No structurally accepted dossier; inspect original diagnostics.']) + '\n'
    lines += [d['organization_identity']['name'], d['organization_identity']['website']]
    for section in ('organization_summary', *SECTIONS, 'professional_contacts', 'information_gaps', 'research_limitations'):
        values = d[section] if isinstance(d[section], list) else [d[section]]
        if values:
            lines += ['', section.replace('_', ' ').title() + ' (unverified)']
            for value in values:
                if isinstance(value, dict):
                    text = value.get('text') or ' | '.join(value.get(k, '') for k in ('name', 'role', 'email'))
                    lines.append(f"- {text} ({value.get('kind', 'source_reported')}; unverified) [evidence: {', '.join(value.get('evidence_ids', []))}]")
                else:
                    lines.append('- ' + value)
    lines += ['', 'Source references (provider-reported; not independently acquired)']
    for e in d['evidence']:
        lines.append(f"{e['id']}: {e['title']} | {e['url']} | {e['published_at']}\n  {e['observation']}")
    return '\n'.join(lines) + '\n'


def opportunity_bundle(artifact):
    """Bounded public dossier evidence for a separately labeled exploration.

    References point to model-reported observations, never acquired quotations.
    The existing analyzer validates references, injection signals and size limits.
    """
    d = artifact['dossier']
    if not d:
        raise ValueError('structurally_valid_dossier_required')
    evidence = {e['id']: e for e in d['evidence']}
    claims = []
    for section in ('organization_summary', *SECTIONS):
        values = d[section] if isinstance(d[section], list) else [d[section]]
        for i, finding in enumerate(values):
            if finding['kind'] not in ('observed', 'source_reported') or not finding['text']:
                continue
            refs = [evidence[e] for e in finding['evidence_ids'] if evidence[e]['observation']]
            if not refs:
                continue
            claims.append(dict(claim_id=f'{section}-{i}', claim=finding['text'],
                disposition='retain_source_reported', citations=[dict(document_id=e['id'][:40],
                    excerpt_index=0, source_url=e['url'], quote=e['observation']) for e in refs[:12]]))
    return dict(organization=d['organization_identity']['name'], claims=claims[:80],
        restrictions=artifact['restrictions'] + [
            'Exploratory research only. All claims and reference observations are model-reported, not acquired quotations. No buying intent established.'])


def benchmark_template(artifact):
    return dict(version='research-benchmark-1', run_sha256=artifact['provenance']['original_run_sha256'],
        comparator='', evaluator='', reference_sources=[], notes='',
        scores={k: None for k in SCORES}, counts={k: None for k in COUNTS},
        comparator_duration_seconds=None, comparator_cost_usd=None)


def benchmark(artifact, assessment):
    """Null means unassessed; never infer factual quality from structural validity."""
    template = benchmark_template(artifact)
    if (not isinstance(assessment, dict) or set(assessment) != set(template)
            or assessment['version'] != template['version'] or assessment['run_sha256'] != template['run_sha256']):
        raise ValueError('benchmark_artifact_mismatch')
    for k in ('comparator', 'evaluator', 'notes'):
        if not isinstance(assessment[k], str) or len(assessment[k]) > 4000:
            raise ValueError('invalid_benchmark_text')
    if not assessment['comparator'].strip() or not assessment['evaluator'].strip():
        raise ValueError('benchmark_reference_required')
    refs = assessment['reference_sources']
    if not isinstance(refs, list) or len(refs) > 100 or any(not isinstance(r, str) or len(r) > 2048 for r in refs):
        raise ValueError('invalid_benchmark_references')
    for group, keys in (('scores', SCORES), ('counts', COUNTS)):
        values = assessment[group]
        if not isinstance(values, dict) or set(values) != set(keys):
            raise ValueError('invalid_benchmark_metrics')
        for val in values.values():
            if val is not None and (type(val) is not int or val < 0 or (group == 'scores' and val > 5)):
                raise ValueError('invalid_benchmark_metric')
    c = assessment['counts']
    if c['unsupported_claims'] is not None and (c['assessed_claims'] is None or c['unsupported_claims'] > c['assessed_claims']):
        raise ValueError('invalid_unsupported_claim_count')
    for key in ('comparator_duration_seconds', 'comparator_cost_usd'):
        val = assessment[key]
        if val is not None and (type(val) not in (int, float) or not math.isfinite(val) or val < 0):
            raise ValueError('invalid_comparator_metric')
    def rate(n, other):
        return n / (n + other) if n is not None and other is not None and n + other else None
    return dict(assessment=assessment, research=artifact['provenance'],
        unsupported_claim_rate=(c['unsupported_claims'] / c['assessed_claims']
            if c['unsupported_claims'] is not None and c['assessed_claims'] else None),
        verification_false_positive_rate=rate(c['verification_false_positives'], c['verification_true_negatives']),
        verification_false_negative_rate=rate(c['verification_false_negatives'], c['verification_true_positives']),
        restrictions=RESTRICTIONS.copy())
