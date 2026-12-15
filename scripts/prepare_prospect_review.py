"""Prepare the four retained organizations for offline M7 human review.

Creates a new private evaluation directory and application DB copy. No inference,
network, research, historical edits, operational writes or automatic approvals.
"""
import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from evaluate_contact_refinement import load, sha, ROOT
from evaluate_opportunities import bundles, DATABASE
from nonprofit_leadgen.migrations import read_only, backup_database
from nonprofit_leadgen.research_continuation import stored_scope, cumulative_spend
from nonprofit_leadgen.review import initialize, add_prospect
from nonprofit_leadgen.storage import connect
from nonprofit_leadgen.verification import write_json

M5 = ROOT / 'm5-opportunity-pilot/execution'
M6 = ROOT / 'm6-outreach-pilot/execution'
REFINED = ROOT / 'm6-outreach-refinement/execution'


def prepare(directory):
    directory = directory.resolve()
    directory.mkdir(mode=0o700, parents=False, exist_ok=False)
    # Reuse existing deterministic evidence/contact/identity replay.
    evidence = dict(bundles(directory))
    inputs = load(directory / 'm4-recheck/manifest.json')['inputs']
    for source in (M5, M6, REFINED):
        inputs.update({str(p.resolve()): sha(p) for p in source.rglob('*') if p.is_file()})
    inputs = {str(Path(p).resolve()): h for p, h in inputs.items()}
    with closing(read_only(DATABASE)) as original:
        scope = stored_scope(original)
        journals = [*scope['directories'], str((M5 / 'billing').resolve()),
                    str((M6 / 'billing').resolve()), str((REFINED / 'billing').resolve())]
        spent = cumulative_spend(original, billing_directories=journals)
        if spent > scope['budget']:
            raise ValueError('financial_hold')
        sidecar = Path(str(DATABASE) + '.continuation-scope.json')
        inputs[str(sidecar.resolve())] = sha(sidecar)
        for journal in journals:
            inputs.update({str(p.resolve()): sha(p) for p in Path(journal).glob('*.json')})
        review_db = directory / 'review.db'
        backup_database(DATABASE, review_db)
        with closing(connect(review_db)) as copied:
            initialize(copied)
            for run, findings in evidence.items():
                contacts = load(directory / 'm4-recheck' / f'run-{run}.json')
                opportunity = load(M5 / f'result-{run}.json') if (M5 / f'result-{run}.json').exists() else None
                draft_path = (M6 if run == 10 else REFINED) / f'result-{run}.json'
                outreach = load(draft_path) if draft_path.exists() else None
                reviews = []
                for stage, root in [('opportunity', M5), ('outreach', REFINED if run != 10 else M6)]:
                    quality = root / 'quality-review.json'
                    if quality.exists():
                        reviews.extend(dict(stage=stage, **r) for r in load(quality).get('items', []) if r['run_id'] == run)
                payload = dict(organization_id=contacts['organization_id'], name=contacts['organization_name'],
                    findings=findings, restrictions=findings['restrictions'], contacts=contacts,
                    opportunity=opportunity, outreach=outreach, quality_reviews=reviews,
                    original_research_status=contacts['research_provenance']['original_status'],
                    identity_status=contacts['identity_status'], provenance=contacts['research_provenance'])
                add_prospect(copied, run, payload)
    if any(sha(path) != h for path, h in inputs.items()):
        raise ValueError('retained_inputs_changed')
    manifest = dict(version=1, source_database=str(DATABASE.resolve()), inputs=inputs,
                    journals=journals, spent=spent, paid_calls=0, acquisition_calls=0,
                    evaluation_only=True, runs=list(evidence))
    write_json(directory / 'review-manifest.json', manifest)
    return dict(directory=str(directory), runs=list(evidence), paid_calls=0, acquisition_calls=0)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(prepare(args.output), indent=2))
