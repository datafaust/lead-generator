"""Canonical preparation inspection and human review, with synthetic safeguards."""
import json
from contextlib import closing
from itertools import islice

from .migrations import read_only
from .storage import connect
from .synthetic_reviews import VERSION, WARNING

STATES = ('pending-review', 'approved', 'rejected', 'deferred')

START_FAILURES = {
    'invalid_preparation_mode': 'Select strict or research-only preparation. Exploratory opportunities require research-only mode.',
    'missing_or_invalid_openrouter_key': 'Ask the operator to check OPENROUTER_API_KEY in the application environment; never share the key.',
    'invalid_preparation_settings': 'Ask the operator to check the configured research model, provider and search/fetch settings.',
    'invalid_production_budget': 'Preparation requires no retries, at most $0.25 per research request and $0.50 total.',
    'preparation_changed_reload_before_starting': 'Reload /reviews and inspect the latest attempt before intentionally starting another.',
    'prospect_not_eligible': 'Reload /reviews and check this prospect\'s current eligibility and holds in the selected campaign.',
    'organization not in campaign': 'Reload /reviews and select a prospect in the chosen campaign.',
    'unresolved_preparation_requires_recovery': 'Open the running or interrupted attempt in /reviews. Wait for active work; for a stopped attempt, inspect its error and use Reconcile and close stopped attempt. Unknown charges must remain blocked.',
    'preparation_accounting_hold': 'Retained accounting could not reconcile. Ask the operator to inspect research charges, billing journals and any bound experiment scope through existing recovery. Do not delete history or retry spending.',
    'preparation_busy': 'Another preparation or recovery holds the lock. Wait, then reload /reviews to inspect progress before starting again.',
    'preparation_storage_unavailable': 'Ask the operator to check application access to the database and preparation directory, including permissions and available disk space.',
    'invalid_preparation_request': 'Reload /reviews and use its current preparation form.',
    'invalid_retained_revalidation_request': 'Reload the latest review. Submit settled, nonsynthetic retained research in the same campaign from a pending review or an explicit identity rejection/defer.',
    'preparation_start_failed': 'The start could not be validated. Reload /reviews to check for a saved attempt; share this code and the deployed revision with the operator for diagnosis.',
}


def start_failure(exc):
    """Only fixed diagnostics may reach the page or ordinary application logs."""
    if isinstance(exc, BlockingIOError):
        code = 'preparation_busy'
    elif isinstance(exc, OSError):
        code = 'preparation_storage_unavailable'
    else:
        code = str(exc)
        if code not in START_FAILURES:
            code = 'preparation_start_failed'
    return code, START_FAILURES[code]


REVIEW_FAILURES = {
    'stale_review_revision': 'Reload this review and submit again using its saved revision.',
    'identity_source_changed': 'The source identity review changed. Inspect its latest decision and explicitly revalidate from the applicable approved review.',
    'inherited_identity_evidence_changed': 'Inherited identity confirmation no longer matches the retained evidence. Inspect the source review and reconsider the identity before revalidation.',
    'invalid_identity_source_reference': 'The acquired source binding or fingerprint is invalid. Reload and inspect the retained verification evidence before revalidation.',
    'identity_decision_binding_changed': 'The saved decision no longer matches its original receipt or payload. Inspect the original review and retained artifacts before recovery.',
    'identity_decision_event_changed': 'The saved decision does not match its recorded human review event. Inspect the review history before recovery.',
    'stage_source_changed': 'A reused stage no longer matches its source artifact or input binding. Inspect the retained source review before preparing again.',
    'missing_identity_evidence': 'Acquired organization name, address and contact corroboration is missing. Inspect the identity eligibility reasons and retained sources.',
    'material_identity_contradiction': 'Published identity details conflict. Inspect the identity evidence; reject or defer until the conflict is resolved.',
    'current_review_hold': 'Current evidence, eligibility or accounting prevents this operation. Reload and inspect current holds and settled accounting before continuing.',
    'identity_confirmation_required': 'Enter a reviewer and rationale, and explicitly confirm the identity context before confirming the match.',
    'review_storage_unavailable': 'Ask the operator to check access to the database and retained preparation files.',
    'invalid_review_request': 'Reload and use the current review controls; check the selected contact and required confirmations.',
}


def review_failure(exc):
    """Bounded diagnostics only: never expose exception payloads or raw evidence."""
    code = str(exc)
    if code in REVIEW_FAILURES:
        pass
    elif code in ('stale_review_reload_before_editing',):
        code = 'stale_review_revision'
    elif code in ('identity_reviewer_and_rationale_required', 'identity_confirmation_requires_acquired_name_and_context'):
        code = 'identity_confirmation_required'
    elif code in ('invalid, stale or unsupported identity adjudication', 'invalid source inventory',
                  'invalid source provenance', 'invalid source URL', 'invalid retained request URL'):
        code = 'invalid_identity_source_reference'
    elif code in ('current_evidence_or_eligibility_hold', 'current_eligibility_hold',
                  'financial_state_changed', 'accounting_history_changed', 'unresolved_preparation',
                  'bound_experiment_requires_existing_recovery', 'unsettled_or_inconsistent_research_journal',
                  'prior_systemic_or_unknown_failure', 'invalid_cumulative_spend',
                  'unsettled_or_unmatched_semantic_journal',
                  'accounting_scope_or_history_changed', 'organization_identity_requires_confirmation',
                  'preparation_evidence_changed', 'stage_evidence_changed', 'retained_revalidation_changed'):
        code = 'current_review_hold'
    elif isinstance(exc, OSError):
        code = 'review_storage_unavailable'
    else:
        code = 'invalid_review_request'
    return code, REVIEW_FAILURES[code]


def object_json(value):
    """Optional or malformed retained payloads must not break record inspection."""
    try:
        result = json.loads(value or '{}')
    except (ValueError, TypeError):
        return {}
    return result if isinstance(result, dict) else {}


def synthetic_record(details, settings):
    return bool(details.get('synthetic') or settings.get('synthetic')
                or details.get('generator') == VERSION or settings.get('generator') == VERSION)


def synthetic_draft(db, draft):
    """Keep fixture restrictions when a draft is opened through the ordinary viewer."""
    if draft['model'] == VERSION or WARNING in (draft['warnings_json'] or ''):
        return True
    return any(synthetic_record(object_json(r['details_json']), object_json(r['settings_json']))
               for r in db.execute('''SELECT r.details_json,p.settings_json FROM prospect_reviews r
                   LEFT JOIN preparation_runs p USING(preparation_run_id) WHERE r.draft_id=?''',
                                   (draft['draft_id'],)))


def draft_review_id(db, draft_id, organization_id):
    row = db.execute('SELECT prospect_review_id FROM prospect_reviews WHERE draft_id=? AND organization_id=? ORDER BY prospect_review_id DESC LIMIT 1',
                     (draft_id, organization_id)).fetchone()
    return row[0] if row else None


QUEUE_SQL = '''SELECT r.*,o.name,p.status AS preparation_status,p.campaign_id,
    p.campaign_version,p.settings_json FROM prospect_reviews r
    LEFT JOIN organizations o USING(organization_id)
    LEFT JOIN preparation_runs p USING(preparation_run_id)'''


def review_row(record):
    row = dict(record)
    row['details'] = object_json(row['details_json'])
    row['synthetic'] = synthetic_record(row['details'], object_json(row['settings_json']))
    return row


def linked_record(db, table, key, value, organization_id):
    # Table/key names are internal constants; all stored/requested identities are bound.
    record = db.execute(f'SELECT * FROM {table} WHERE {key}=? AND organization_id=?',
                        (value, organization_id)).fetchone() if value is not None else None
    return dict(record) if record else None


def register(app):
    from flask import abort, render_template, request, redirect, url_for, Response
    from . import preparation, review

    @app.get('/reviews')
    def persistent_review_queue():
        status = request.args.get('status', '')
        if status not in ('', *STATES):
            abort(400)
        with closing(read_only(app.config['LEAD_DB_PATH'])) as db:
            rows = [review_row(r) for r in db.execute(QUEUE_SQL + '''
                WHERE (?='' OR r.status=?) ORDER BY r.prospect_review_id DESC''', (status, status))]
            campaign = request.args.get('campaign', 'business_paid')
            candidates = []
            if db.execute('SELECT 1 FROM campaigns WHERE campaign_id=?', (campaign,)).fetchone():
                for oid in preparation.pipeline.selection(db, campaign, preparation.settings(), 30):
                    org = db.execute('SELECT name FROM organizations WHERE organization_id=?', (oid,)).fetchone()
                    latest = db.execute('SELECT max(prospect_review_id) FROM prospect_reviews WHERE organization_id=?', (oid,)).fetchone()[0] or 0
                    candidates.append(dict(organization_id=oid, name=org[0], latest=latest))
            campaigns = [r[0] for r in db.execute('SELECT DISTINCT campaign_id FROM campaigns')]
        return render_template('persistent_review_queue.html', rows=rows, states=STATES,
                               selected=status, synthetic_warning=WARNING, candidates=candidates, campaign=campaign, campaigns=campaigns,
                               csrf_token=app.config['DRAFT_CSRF_TOKEN'], preparation_settings=preparation.settings())

    @app.get('/reviews/<int:review_id>')
    def persistent_prospect_review(review_id):
        with closing(read_only(app.config['LEAD_DB_PATH'])) as db:
            record = db.execute(QUEUE_SQL + ' WHERE r.prospect_review_id=?', (review_id,)).fetchone()
            if record is None:
                abort(404)
            row = review_row(record)
            if row['details'].get('generator') == 'daily-outreach-1':
                return redirect(url_for('outreach_inbox', draft=review_id), code=303)
            organization = db.execute('SELECT * FROM organizations WHERE organization_id=?',
                                      (row['organization_id'],)).fetchone()
            preparation = db.execute('SELECT * FROM preparation_runs WHERE preparation_run_id=?',
                                     (row['preparation_run_id'],)).fetchone()
            row['organization'] = dict(organization) if organization else {}
            row['preparation'] = dict(preparation) if preparation else {}
            for name, table, key, reference in (
                    ('research', 'research_runs', 'run_id', 'research_run_id'),
                    ('draft', 'outreach_drafts', 'draft_id', 'draft_id'),
                    ('email_contact', 'email_contacts', 'contact_id', 'email_contact_id')):
                row[name] = linked_record(db, table, key, row[reference], row['organization_id'])
            # A contact ID alone does not establish association with this organization.
            contact = db.execute('''SELECT c.* FROM contacts c JOIN contact_observations o USING(contact_id)
                WHERE c.contact_id=? AND o.organization_id=? LIMIT 1''',
                (row['contact_id'], row['organization_id'])).fetchone()
            row['contact'] = dict(contact) if contact else None
            if row['draft'] and synthetic_draft(db, row['draft']):
                row['synthetic'] = True
            latest = db.execute('SELECT max(prospect_review_id) FROM prospect_reviews WHERE organization_id=?',
                                (row['organization_id'],)).fetchone()[0]
            row['revalidation_expected_attempt'] = latest
            row['can_revalidate'] = bool(not row['synthetic'] and (row['status'] == 'pending-review'
                or row['status'] in ('rejected', 'deferred') and row['details'].get('identity_decision', {}).get('adjudication', {}).get('disposition') in ('rejected', 'unresolved'))
                and row['preparation_status'] in ('failed', 'completed')
                and row['research'] and row['research']['status'] in ('incomplete', 'completed')
                and row['research']['error_code'] in (None, 'dossier_validation_failed'))
            active = actionable(db, row)
        if active is not None:
            return render_template('prospect_review.html', row=active, canonical=True,
                candidates=review.approvable_contacts(active['payload']), csrf_token=app.config['DRAFT_CSRF_TOKEN'])
        return render_template('persistent_prospect_review.html', row=row, synthetic_warning=WARNING,
            csrf_token=app.config['DRAFT_CSRF_TOKEN'], partial_review=(not row['synthetic'] and row['details'].get('generator') == 'production-preparation-1'))


    @app.get('/research/<int:run_id>/export/<format>')
    def export_research(run_id, format):
        from .research_quality import export_run, text_export, benchmark_template
        if format not in ('json', 'txt', 'benchmark'):
            abort(404)
        try:
            with closing(read_only(app.config['LEAD_DB_PATH'])) as db:
                artifact = export_run(db, run_id)
        except (ValueError, TypeError, KeyError):
            abort(409, 'Research export unavailable; inspect original diagnostics.')
        body = (text_export(artifact) if format == 'txt' else json.dumps(
            benchmark_template(artifact) if format == 'benchmark' else artifact, ensure_ascii=False, indent=2))
        extension = 'txt' if format == 'txt' else 'json'
        return Response(body, mimetype='text/plain' if format == 'txt' else 'application/json',
            headers={'Content-Disposition': f'attachment; filename="research-{run_id}-{format}.{extension}"',
                     'X-Content-Type-Options': 'nosniff', 'Cache-Control': 'no-store'})

    @app.post('/reviews/prepare')
    def prepare_prospect():
        try:
            expected_attempt = int(request.form.get('expected_attempt', '-1'))
        except ValueError:
            return 'Preparation not started [invalid_preparation_request]. ' + START_FAILURES['invalid_preparation_request'], 409
        try:
            rid = preparation.execute(app.config['LEAD_DB_PATH'], request.form.get('organization_id', ''),
                request.form.get('campaign', ''), expected_attempt=expected_attempt,
                mode=request.form.get('mode'), exploratory=request.form.get('exploratory') == 'yes',
                **app.config.get('PREPARATION_DEPENDENCIES', {}))
        except (ValueError, OSError, TypeError) as exc:
            code, message = start_failure(exc)
            app.logger.warning('Preparation start refused: %s', code)
            return f'Preparation not started [{code}]. {message}', 409
        return redirect(url_for('persistent_prospect_review', review_id=rid), code=303)

    @app.post('/reviews/<int:review_id>/revalidate')
    def revalidate_prospect(review_id):
        if request.form.get('reuse_confirmed') != 'yes':
            return 'Explicit authorization to revalidate and prepare is required.', 409
        try:
            revision = int(request.form.get('revision', '-1'))
            expected_attempt = int(request.form.get('expected_attempt', '-1'))
            with closing(read_only(app.config['LEAD_DB_PATH'])) as db:
                source = db.execute(QUEUE_SQL + ' WHERE r.prospect_review_id=?', (review_id,)).fetchone()
                if source is None:
                    abort(404)
                oid, campaign = source['organization_id'], source['campaign_id']
            rid = preparation.execute(app.config['LEAD_DB_PATH'], oid, campaign,
                expected_attempt=expected_attempt, retained_review_id=review_id, retained_revision=revision,
                mode=request.form.get('mode'), exploratory=request.form.get('exploratory') == 'yes',
                **app.config.get('PREPARATION_DEPENDENCIES', {}))
        except (ValueError, OSError, KeyError, TypeError) as exc:
            code, message = start_failure(exc)
            app.logger.warning('Retained revalidation refused: %s', code)
            return f'Revalidation not started [{code}]. {message}', 409
        return redirect(url_for('persistent_prospect_review', review_id=rid), code=303)

    @app.post('/reviews/<int:review_id>')
    def persistent_review_action(review_id):
        try:
            with closing(connect(app.config['LEAD_DB_PATH'])) as db:
                apply(db, review_id, request.form)
        except (ValueError, OSError, KeyError, TypeError) as exc:
            code, message = review_failure(exc)
            app.logger.warning('Review operation refused: %s', code)
            return f'Review not saved [{code}]. {message}', 409
        except LookupError:
            abort(404)
        return redirect(url_for('persistent_prospect_review', review_id=review_id), code=303)

    @app.post('/reviews/<int:review_id>/reconcile')
    def reconcile_preparation(review_id):
        if request.form.get('review_confirmed') != 'yes':
            abort(409)
        try:
            preparation.close_interrupted(app.config['LEAD_DB_PATH'], review_id, int(request.form.get('revision', '-1')))
        except (ValueError, OSError, KeyError, TypeError):
            return 'Stop retained. Accounting must reconcile and active preparation must finish before closing this hold.', 409
        return redirect(url_for('persistent_prospect_review', review_id=review_id), code=303)

    @app.get('/reviews/<int:review_id>/copy')
    def approved_copy(review_id):
        with closing(read_only(app.config['LEAD_DB_PATH'])) as db:
            record = db.execute(QUEUE_SQL + ' WHERE r.prospect_review_id=?', (review_id,)).fetchone()
            if not record:
                abort(404)
            row = review_row(record)
            row['draft'] = linked_record(db, 'outreach_drafts', 'draft_id', row['draft_id'], row['organization_id'])
            if row['draft'] and synthetic_draft(db, row['draft']):
                row['synthetic'] = True
            active = actionable(db, row)
            if not active or active['hold'] or row['status'] != 'approved' or not approval_matches(row, row['details']):
                abort(409)
            approval = row['details']['approval']
            return Response('Subject: ' + approval['subject'] + '\n\n' + approval['body'], mimetype='text/plain',
                            headers={'Cache-Control': 'no-store'})


def actionable(db, row):
    """Adapt a genuine canonical packet to the shared human review controls."""
    from . import preparation
    from .research_identity import digest
    packet = row['details']
    if row['synthetic'] or packet.get('mode') == 'research-only' or packet.get('generator') != preparation.VERSION or not packet.get('payload'):
        return None
    if digest(packet['payload']) != packet.get('payload_sha256'):
        return None
    result = dict(row, payload=packet['payload'], revision=packet['revision'],
                  contact_id=packet['candidate_id'], contact_status=packet['contact_status'],
                  draft_status=packet['draft_status'], prospect_status=row['status'], events=packet['events'],
                  identity_receipt=packet['stages'].get('verification') if packet['payload'].get('identity_status') in ('provisional', 'held', 'conflicting') else None,
                  identity_decision=packet.get('identity_decision'))
    try:
        preparation.guard(db, row, packet)
        result['hold'] = None
    except (ValueError, OSError, KeyError, TypeError):
        result['hold'] = 'Current evidence, eligibility or accounting hold; approval and copying unavailable.'
    if result['identity_receipt']:
        result['identity_eligibility_reasons'] = []
        try:
            # Recompute eligibility from intact retained evidence, including old
            # receipts whose generic rejection predates the current validator.
            preparation.guard(db, row, packet, require_identity=False)
            from .research_identity import name_corroboration_supported
            from .verification import validate_documents
            receipt = result['identity_receipt']
            name = next(r for r in receipt['receipts'] if r['target']['category'] == 'name_corroboration')
            reasons = []
            name_corroboration_supported(dict(status='partially_supported'), name['target'], validate_documents(receipt['sources']),
                provisional=True, human_confirmed=True, supporting_rows=receipt['receipts'], failure_reasons=reasons)
            result['identity_eligibility_reasons'] = [r.split(': ', 1)[-1][:300] for r in reasons[:8]]
        except (ValueError, OSError, KeyError, TypeError, StopIteration):
            result['identity_eligibility_reasons'] = ['Current evidence or eligibility could not be validated. Inspect retained sources and current holds.']
    if row['status'] == 'approved' and not approval_matches(row, packet):
        result.update(draft_status='pending-review', prospect_status='pending-review')
    return result


def approval_matches(row, packet):
    from .research_identity import digest
    draft = row['draft']
    return bool(draft and packet.get('approval') == dict(
        subject=draft['edited_subject'] if draft['edited_subject'] is not None else draft['generated_subject'],
        body=draft['edited_body'] if draft['edited_body'] is not None else draft['generated_body'],
        candidate_id=packet['candidate_id'], contact_id=row['contact_id'],
        payload_sha256=digest(packet['payload']), draft_id=row['draft_id']))


def apply(db, review_id, form):
    from . import preparation, review
    from .contacts import observe_contact
    from .research import encoded
    from .verification import now
    db.execute('BEGIN IMMEDIATE')
    try:
        record = db.execute(QUEUE_SQL + ' WHERE r.prospect_review_id=?', (review_id,)).fetchone()
        if not record:
            raise LookupError('review_not_found')
        row = review_row(record)
        row['draft'] = linked_record(db, 'outreach_drafts', 'draft_id', row['draft_id'], row['organization_id'])
        if row['draft'] and synthetic_draft(db, row['draft']):
            row['synthetic'] = True
        packet = row['details']
        try:
            revision = int(form.get('revision', '-1'))
        except (ValueError, TypeError):
            raise ValueError('invalid_review_request') from None
        if revision != packet['revision']:
            raise ValueError('stale_review_revision')
        adapted = actionable(db, row)
        if adapted is None:
            if (row['synthetic'] or packet.get('generator') != preparation.VERSION or (packet.get('payload') and packet.get('mode') != 'research-only')
                    or row['preparation_status'] == 'running'
                    or form.get('action') not in ('reject', 'defer', 'resume')
                    or int(form.get('revision', '-1')) != packet['revision']):
                raise ValueError('packet_not_actionable')
            note = form.get('note', '').strip()
            if len(note) > 1000:
                raise ValueError('review_note_too_long')
            action = form['action']
            packet['revision'] += 1
            packet['events'].append(dict(recorded_at=now(), action=action, details_json=encoded(dict(note=note))))
            db.execute('UPDATE prospect_reviews SET status=?,details_json=?,updated_at=?,reviewed_at=? WHERE prospect_review_id=?',
                ({'reject': 'rejected', 'defer': 'deferred', 'resume': 'pending-review'}[action], encoded(packet), now(), now(), review_id))
            db.commit()
            return
        if form.get('action') in ('identity_confirm', 'identity_reject', 'identity_defer'):
            decide_identity(db, row, packet, form)
            db.commit()
            return
        details = review.apply_action(db, adapted, form, lambda: preparation.guard(db, row, packet))
        action = form.get('action')
        cid = row['contact_id']
        if action == 'contact_approve':
            candidate = next(c for c in review.approvable_contacts(adapted['payload']) if c['candidate_id'] == adapted['contact_id'])
            docs = {d['document_id']: d for d in adapted['payload']['contacts']['documents']}
            for ref in candidate['channel_refs']:
                observe_contact(db, row['organization_id'], candidate['channel']['value'], None, None,
                    'preparation_review', str(review_id), docs[ref['document_id']]['url'], now(), 'human_acceptance')
            cid = db.execute('SELECT contact_id FROM contacts WHERE email=?', (candidate['channel']['value'],)).fetchone()[0]
        elif action.startswith('contact_'):
            cid = None
        packet.update(candidate_id=adapted['contact_id'], contact_status=adapted['contact_status'],
                      draft_status=adapted['draft_status'], revision=packet['revision']+1, approval=None)
        status = adapted['prospect_status']
        if action == 'draft_approve':
            approval_row = dict(row, contact_id=cid)
            draft = approval_row['draft']
            packet['approval'] = dict(subject=draft['edited_subject'] if draft['edited_subject'] is not None else draft['generated_subject'],
                body=draft['edited_body'] if draft['edited_body'] is not None else draft['generated_body'],
                candidate_id=packet['candidate_id'], contact_id=cid, payload_sha256=packet['payload_sha256'], draft_id=row['draft_id'])
            details['approval'] = packet['approval']
            status = 'approved'
        elif status == 'approved':
            status = 'pending-review'
        packet['events'].append(dict(recorded_at=now(), action=action, details_json=encoded(details)))
        db.execute('''UPDATE prospect_reviews SET status=?,contact_id=?,details_json=?,updated_at=?,reviewed_at=?
            WHERE prospect_review_id=?''', (status, cid, encoded(packet), now(), now(), review_id))
        db.commit()
    except BaseException:
        db.rollback()
        raise


def decide_identity(db, row, packet, form):
    """Local evidence-bound human adjudication; no research or verification dispatch."""
    from . import preparation
    from .research_identity import digest, sha256, adjudicated_name, prospect_identity_indices, SPACE
    from .research_diagnostics import parse_original
    from .research_schema import validate_dossier
    from .research import encoded
    from .verification import now, validate_documents
    if packet['payload'].get('identity_status') not in ('provisional', 'held', 'conflicting'):
        raise ValueError('identity_decision_not_applicable')
    preparation.guard(db, row, packet, require_identity=False)
    rationale, reviewer = form.get('note', '').strip(), form.get('reviewer', '').strip()
    if not 1 <= len(rationale) <= 1000 or not 1 <= len(reviewer) <= 200:
        raise ValueError('identity_reviewer_and_rationale_required')
    run = dict(db.execute('SELECT * FROM research_runs WHERE run_id=?', (row['research_run_id'],)).fetchone())
    diagnostic = json.loads(run['diagnostics_json'])
    candidate, _, _ = validate_dossier(parse_original(diagnostic['output_text']), diagnostic['citations'])
    receipt = packet['stages']['verification']
    urls = {e['url'] for e in candidate['evidence']}
    # Acquisition metadata (artifact/selection) is retained in the receipt, but
    # adjudication binds the same allowlisted representation as its validator.
    documents = validate_documents(receipt['sources'])
    claims = diagnostic['identity_claims']
    names = [SPACE.sub(' ', n.translate(str.maketrans('', '', ".,'")).casefold()).strip()
             for n in (claims['name'], candidate['organization_identity']['name'])]
    selected = [(d, prospect_identity_indices(d, names, claims.get('website', '')))
                for d in documents if d['url'] in urls or d['requested_url'] in urls]
    # Round-robin retains meaningful evidence from each source within the bound.
    refs = list(islice((dict(document_id=d['document_id'], document_sha256=digest(d), excerpt_index=indices[i],
                 excerpt_sha256=sha256(d['excerpts'][indices[i]]))
            for i in range(max((len(indices) for _, indices in selected), default=0))
            for d, indices in selected if i < len(indices)), 20))
    disposition = {'identity_confirm': 'approved', 'identity_reject': 'rejected', 'identity_defer': 'unresolved'}[form['action']]
    adjudication = dict(version=1, scope='identity_name_only', organization_id=row['organization_id'],
        run_id=run['run_id'], input_sha256=run['input_fingerprint'], output_sha256=sha256(diagnostic['output_text']),
        diagnostic_sha256=digest(diagnostic), reviewer=reviewer, reviewed_at=now(), rationale=rationale,
        disposition=disposition, context_confirmed=form.get('identity_context_confirmed') == 'yes',
        contradictions=[], source_refs=refs)
    if disposition == 'approved' and not adjudication['context_confirmed']:
        raise ValueError('identity_confirmation_required')
    if disposition == 'approved' and packet['payload']['identity_status'] == 'conflicting':
        raise ValueError('material_identity_contradiction')
    failures = []
    confirmed = disposition == 'approved' and adjudicated_name(run, diagnostic, candidate, adjudication, receipt['sources'], preparation=True, supporting_rows=receipt['receipts'], failure_reasons=failures,
        locality={k: val for k, val in preparation.research.prepare_input(db, row['organization_id']).items() if k in ('city', 'state', 'zip_code')})
    if disposition == 'approved' and not confirmed:
        code = ('material_identity_contradiction' if any(
            any(word in reason.casefold() for word in ('conflict', 'ambiguous', 'branch or parent'))
            for reason in failures) else 'missing_identity_evidence')
        raise ValueError(code)
    decision = dict(adjudication=adjudication, receipt_sha256=digest(receipt), payload_sha256=packet['payload_sha256'])
    packet.update(identity_decision=decision, revision=packet['revision']+1, approval=None, candidate_id=None,
                  contact_status='pending-review' if packet['contact_status'] == 'approved' else packet['contact_status'],
                  draft_status='pending-review' if packet['draft_status'] == 'approved' else packet['draft_status'])
    packet['events'].append(dict(recorded_at=now(), action=form['action'], details_json=encoded(decision)))
    status = {'approved': 'pending-review', 'rejected': 'rejected', 'unresolved': 'deferred'}[disposition]
    db.execute('UPDATE prospect_reviews SET status=?,contact_id=NULL,details_json=?,updated_at=?,reviewed_at=? WHERE prospect_review_id=?',
               (status, encoded(packet), now(), now(), row['prospect_review_id']))
