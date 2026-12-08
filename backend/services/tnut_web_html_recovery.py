"""Explicit, hash-bound recovery of HTML approvals blocked on older releases.

Only an administrator may invoke the route that calls this service. A legacy
approval may be requeued when fresh, validated public HTML is byte-identical to
the originally approved UTF-8 body; otherwise a completely new case is required.
"""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path

from services.tnut_html_snapshot import store_snapshot
from services.tnut_web_approvals import approval_db, get_approval, get_case
from services.tnut_web_ingest import check_article_url, extract_html_preview, inspect_article
from services.tnut_web_review_queue import DEFAULT_DB, utc_now


def recover_blocked_html(case_id: str, *, db_path: Path = DEFAULT_DB,
                         inspector=None, preview=None) -> dict:
    with approval_db(db_path) as db:
        old, approval = get_case(db, case_id), get_approval(db, case_id)
        if not old:
            raise ValueError('Case not found')
        if (old['file_kind'] != 'html' or not approval or approval['state'] != 'blocked'
                or 'HTML text changed after review' not in (approval['last_error'] or '')):
            raise ValueError('Only an HTML approval blocked by text drift can be recovered')
        if approval['expected_sha256'] != old['sha256'] or approval['attempt_count'] >= 3:
            raise ValueError('Approval hash mismatch or retry limit reached')
    check_article_url(old['article_url'], old['source'])
    article, html = (inspector or inspect_article)(old['source'], old['article_url'])
    if article.url != old['article_url'] or article.source != old['source'] or article.attachments:
        raise ValueError('The HTML article URL/source or attachment type has changed')
    content = (preview or extract_html_preview)(html)
    evidence = content.encode('utf-8')
    if not (120 <= len(content) <= 400_000):
        raise ValueError('HTML text outside safety limits')
    if sha256(evidence).hexdigest() != old['sha256']:
        raise ValueError('HTML currently differs from the approved SHA: create a NEW case and review it')
    with approval_db(db_path) as db:
        current = get_approval(db, case_id)
        if not current or current['state'] != 'blocked' or current['expected_sha256'] != old['sha256']:
            raise ValueError('Approval status changed; reload the activity page')
        store_snapshot(db, case_id, evidence)
        with db:
            updated = db.execute('''
                UPDATE web_ingest_approvals SET state='approved', last_error=NULL,
                    updated_at_utc=? WHERE case_id=? AND state='blocked'
                    AND expected_sha256=? AND attempt_count < 3
            ''', (utc_now(), case_id, old['sha256'])).rowcount
        if updated != 1:
            raise ValueError('Another operator changed this approval')
        return {'case_id': case_id, 'state': 'approved',
                'message': 'SHA verified and snapshot saved; queued for INACTIVE ingestion'}
