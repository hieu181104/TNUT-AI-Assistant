from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path
from uuid import UUID, uuid4

import sqlalchemy as sa

from services.tnut_web_approvals import approval_db, get_case, ReviewDecisionError
from services.tnut_web_review_queue import utc_now
from services.tnut_web_approved_ingest import ApprovalBlocked, verify_database
from services.tnut_web_ingest import (
    BASE_DIR, STORAGE_DIR, SUPPORTED, Article, Attachment,
    check_article_url, download_file, inspect_article, extract_html_preview, sha256_file,
)
from services.tnut_web_registry import load_history
from services.tnut_web_versioning import ExpectedChange, queue_upgrade

SHA_RE = re.compile(r"[0-9a-f]{64}\Z")
STATES = ('approved', 'processing', 'queued', 'blocked', 'failed')


def ensure_schema(db):
    db.execute('''CREATE TABLE IF NOT EXISTS web_version_approvals (
        case_id TEXT PRIMARY KEY REFERENCES review_cases(case_id) ON DELETE RESTRICT,
        expected_sha256 TEXT NOT NULL, previous_document_id TEXT NOT NULL,
        previous_sha256 TEXT NOT NULL, approved_by TEXT NOT NULL,
        reviewer_note TEXT NOT NULL,
        state TEXT NOT NULL CHECK (state IN ('approved','processing','queued','blocked','failed')),
        document_id TEXT, attempt_count INTEGER NOT NULL DEFAULT 0,
        last_error TEXT, approved_at_utc TEXT NOT NULL, updated_at_utc TEXT NOT NULL
    )''')
    db.execute('CREATE INDEX IF NOT EXISTS ix_web_version_approvals_state ON web_version_approvals(state)')
    db.commit()


def version_baseline(case: dict, *, session_factory=None) -> tuple[str, str]:
    """Read exact, same-article registry/snapshot baseline; refuse ambiguous history."""
    from db_session import SessionLocal
    from models.entities import Document

    factory = session_factory or SessionLocal
    if case['source'] not in ('admission', 'main') or case['detection_kind'] != 'changed_requires_review':
        raise ReviewDecisionError('Not a same-source changed version case')
    check_article_url(case['article_url'], case['source'])
    with factory() as db:
        if case['file_kind'] == 'html':
            if case['article_url'] != case['attachment_url']:
                raise ReviewDecisionError('HTML article URL mismatch')
            docs = db.scalars(sa.select(Document).where(
                Document.source_url == case['article_url'], Document.source_type == 'text'
            ).order_by(Document.version_no.desc(), Document.created_at.desc()).limit(2)).all()
            if not docs:
                raise ReviewDecisionError('HTML predecessor not found')
            # Only one current tip: same-page chains must be linear.
            old = docs[0]
            if len(docs) > 1 and old.replaces_document_id != docs[1].id:
                raise ReviewDecisionError('Ambiguous HTML version chain')
            sha = stored_baseline(old)
        elif case['file_kind'] in ('pdf','docx','pptx'):
            history = load_history(db, case['source'], case['article_url'], case['attachment_url'])
            if not history:
                raise ReviewDecisionError('Attachment has no registered version history')
            entry = history[-1]
            old = db.get(Document, entry.document_id)
            if old is None or old.source_url != case['article_url']:
                raise ReviewDecisionError('Cross-source version update requires separate manual handling')
            if old.source_type != case['file_kind']:
                raise ReviewDecisionError('Previous document kind mismatch')
            sha = stored_baseline(old)
            if sha != entry.sha256:
                raise ReviewDecisionError('Prior document no longer matches registry SHA-256')
        else:
            raise ReviewDecisionError('Unsupported version file kind')
        if old.category != ('web_tuyen_sinh' if case['source'] == 'admission' else 'web_tnut'):
            raise ReviewDecisionError('Prior document is not a matching Web Collector document')
        if old.status != 'ready':
            raise ReviewDecisionError('Previous document is not ready')
        if sha == case['sha256']:
            raise ReviewDecisionError('Contents are unchanged; new version not needed')
        return str(old.id), sha


def stored_baseline(doc) -> str:
    if not doc.storage_path:
        raise ReviewDecisionError('Previous stored document missing')
    path = (BASE_DIR / doc.storage_path).resolve()
    if not path.is_relative_to(STORAGE_DIR.resolve()) or not path.is_file():
        raise ReviewDecisionError('Previous stored file outside approved storage or missing')
    suffix = '.txt' if doc.source_type == 'text' else '.' + doc.source_type
    if path.suffix.lower() != suffix:
        raise ReviewDecisionError('Previous stored file extension mismatch')
    return sha256_file(path)


def approve_version(db, case_id: str, admin_id: str, note: str, *, baseline=None) -> dict:
    ensure_schema(db)
    case = get_case(db, case_id)
    if not case or case['review_status'] not in ('pending', 'reviewed'):
        raise ReviewDecisionError('No reviewable case found')
    if case['detection_kind'] != 'changed_requires_review':
        raise ReviewDecisionError('Version approval requires changed_requires_review')
    if case['file_kind'] not in ('pdf','docx','pptx','html') or not SHA_RE.fullmatch(case['sha256']):
        raise ReviewDecisionError('Untrusted review evidence')
    if not admin_id or not 10 <= len(note.strip()) <= 2000:
        raise ReviewDecisionError('Administrator and substantive note required')
    if db.execute('SELECT 1 FROM web_ingest_approvals WHERE case_id=?', (case_id,)).fetchone():
        raise ReviewDecisionError('Already approved for first-version ingest')
    if get_version_approval(db, case_id) is not None:
        raise ReviewDecisionError('Version update has already been approved or processed')
    previous_doc_id, previous_sha = baseline or version_baseline(case)
    UUID(previous_doc_id)
    if not SHA_RE.fullmatch(previous_sha) or previous_sha == case['sha256']:
        raise ReviewDecisionError('Invalid previous version baseline')
    now = utc_now()
    try:
        db.execute('BEGIN IMMEDIATE')
        db.execute('''INSERT INTO web_version_approvals
            (case_id, expected_sha256, previous_document_id, previous_sha256,
             approved_by, reviewer_note, state, approved_at_utc, updated_at_utc)
            VALUES (?,?,?,?,?,?,'approved',?,?)''',
            (case_id, case['sha256'], previous_doc_id, previous_sha, admin_id, note.strip(), now, now))
        db.execute("UPDATE review_cases SET review_status='reviewed', reviewer_note=? WHERE case_id=?",
                   (note.strip(), case_id))
        db.commit()
    except Exception:
        db.rollback()
        raise
    return get_version_approval(db, case_id)


def get_version_approval(db, case_id):
    ensure_schema(db)
    row = db.execute('SELECT * FROM web_version_approvals WHERE case_id=?', (case_id,)).fetchone()
    return dict(row) if row else None


def version_summary(db):
    ensure_schema(db)
    counts = {s: 0 for s in STATES}
    counts.update({r[0]: r[1] for r in db.execute('SELECT state, COUNT(*) FROM web_version_approvals GROUP BY state')})
    return counts


def claim_version(db):
    ensure_schema(db)
    try:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute('''SELECT v.case_id FROM web_version_approvals v
            JOIN review_cases c ON c.case_id=v.case_id
            WHERE v.state='approved' AND c.review_status='reviewed'
            ORDER BY v.approved_at_utc, v.case_id LIMIT 1''').fetchone()
        if not row:
            db.commit()
            return None
        cid = row[0]
        db.execute("UPDATE web_version_approvals SET state='processing', attempt_count=attempt_count+1, updated_at_utc=? WHERE case_id=?",
                   (utc_now(), cid))
        db.commit()
        return get_case(db, cid), get_version_approval(db, cid)
    except Exception:
        db.rollback()
        raise


def finish_version(db, case_id, state, document_id=None, error=None):
    if state not in ('queued','blocked','failed'):
        raise ReviewDecisionError('Invalid version completion state')
    with db:
        n = db.execute('''UPDATE web_version_approvals SET state=?, document_id=?, last_error=?, updated_at_utc=?
            WHERE case_id=? AND state='processing' ''',
            (state, document_id, (error or '')[:300], utc_now(), case_id)).rowcount
        if n != 1:
            raise ReviewDecisionError('Version approval is not processing')


def verify_changed(case, approval, stage: Path, *, inspector=inspect_article,
                   downloader=download_file, html_snapshot: bytes | None = None):
    if case['detection_kind'] != 'changed_requires_review' or case['sha256'] != approval['expected_sha256']:
        raise ApprovalBlocked('Changed version no longer matches approval')
    check_article_url(case['article_url'], case['source'])
    if case['file_kind'] == 'html' and html_snapshot is not None:
        if case['attachment_url'] != case['article_url']:
            raise ApprovalBlocked('HTML case URL mismatch')
        content = html_snapshot
        title = case['file_name'].removeprefix('HTML: ').strip() or 'HTML snapshot'
        article = Article(case['source'], case['article_url'], title[:255], len(content), ())
        if not 120 <= len(content) <= 800_000:
            raise ApprovalBlocked('HTML snapshot failed length check')
    else:
        article, html = inspector(case['source'], case['article_url'])
        if article.url != case['article_url'] or article.source != case['source']:
            raise ApprovalBlocked('Article source changed')
    if case['file_kind'] == 'html':
        if case['attachment_url'] != article.url or article.attachments:
            raise ApprovalBlocked('HTML article attachments changed')
        if html_snapshot is None:
            text = extract_html_preview(html)
            if not 120 <= len(text) <= 400_000:
                raise ApprovalBlocked('HTML snapshot failed length check')
            content = text.encode('utf-8')
        size, sha = len(content), hashlib.sha256(content).hexdigest()
        stage.write_bytes(content)
        attachment = Attachment(1, 'HTML', article.url, 'HTML: ' + article.title[:110])
    else:
        found = [a for a in article.attachments if a.url == case['attachment_url'] and
                 SUPPORTED.get(a.kind) == case['file_kind']]
        if len(found) != 1:
            raise ApprovalBlocked('Approved attachment no longer on source page')
        attachment = found[0]
        size, sha = downloader(attachment, article.source, stage)
    if sha != approval['expected_sha256'] or sha256_file(stage) != sha or stage.stat().st_size != size:
        raise ApprovalBlocked('Source content changed after approval')
    return article, attachment, size, sha


def persist_html_upgrade(article, attachment, staged, size, sha, approval, *, session_factory=None):
    """Atomic DB version chain, new immutable text snapshot, old version unchanged."""
    from db_session import SessionLocal
    from models.entities import Document, DocumentProcessingJob

    if attachment.kind != 'HTML' or attachment.url != article.url or article.attachments:
        raise ApprovalBlocked('HTML version source identity mismatch')
    if sha256_file(staged) != sha or staged.stat().st_size != size or size > 800_000:
        raise ApprovalBlocked('HTML stage integrity mismatch')
    session_factory = session_factory or SessionLocal
    dest = None
    try:
        with session_factory.begin() as db:
            if db.get_bind().dialect.name != 'postgresql':
                raise ApprovalBlocked('Requires PostgreSQL')
            db.execute(sa.text('SELECT pg_advisory_xact_lock(hashtext(:k))'), {'k': 'tnut-web-html:' + article.url})
            old = db.get(Document, UUID(approval['previous_document_id']))
            if old is None or old.source_type != 'text' or old.source_url != article.url or old.status != 'ready' or old.category != ('web_tuyen_sinh' if article.source == 'admission' else 'web_tnut'):
                raise ApprovalBlocked('HTML version baseline no longer valid')
            if stored_baseline(old) != approval['previous_sha256']:
                raise ApprovalBlocked('Old HTML snapshot changed')
            # Ensure old is the only current tip (no new successor inserted in the meantime).
            descendants = db.scalar(sa.select(Document.id).where(Document.replaces_document_id == old.id).limit(1))
            if descendants is not None:
                raise ApprovalBlocked('A newer version already exists; re-review')
            STORAGE_DIR.mkdir(parents=True, exist_ok=True)
            dest = STORAGE_DIR / ('web_html_version_' + uuid4().hex + '.txt')
            shutil.copyfile(staged, dest)
            if sha256_file(dest) != sha:
                raise ApprovalBlocked('Snapshot copy failed integrity check')
            doc = Document(title=article.title[:255], document_number=None, category=old.category,
                           source_type='text', source_url=article.url,
                           storage_path=dest.relative_to(BASE_DIR).as_posix(),
                           scope_type='unknown', version_no=int(old.version_no or 1) + 1,
                           replaces_document_id=old.id, status='processing', is_active=False,
                           issued_at=None, effective_from=None, effective_to=None, created_by=None)
            db.add(doc)
            db.flush()
            db.add(DocumentProcessingJob(document_id=doc.id, requested_by=None, job_type='ingest', status='queued'))
            document_id = str(doc.id)
        return 'queued', document_id
    except BaseException:
        if dest is not None:
            dest.unlink(missing_ok=True)
        raise


def process_version_once(*, db_path=None, inspector=inspect_article, downloader=download_file,
                         binary_writer=queue_upgrade, html_writer=persist_html_upgrade):
    with approval_db(db_path) if db_path else approval_db() as db:
        claim = claim_version(db)
        from services.tnut_html_snapshot import load_snapshot
        try:
            snapshot = load_snapshot(db, claim[0]['case_id']) if claim and claim[0]['file_kind']=='html' else None
        except ValueError as exc:
            if claim:
                finish_version(db, claim[0]['case_id'], 'blocked', error=str(exc))
            return {'case_id':claim[0]['case_id'],'state':'blocked'}
    if not claim:
        return None
    case, approval = claim
    case_id = case['case_id']
    try:
        with tempfile.TemporaryDirectory(prefix='tnut_web_version_') as directory:
            ext = 'txt' if case['file_kind'] == 'html' else case['file_kind']
            stage = Path(directory) / ('verified.' + ext)
            article, attachment, size, sha = verify_changed(case, approval, stage,
                                                               inspector=inspector, downloader=downloader,
                                                               html_snapshot=snapshot)
            if case['file_kind'] == 'html':
                outcome, docid = html_writer(article, attachment, stage, size, sha, approval)
            else:
                outcome, docid = binary_writer(article, attachment, stage, sha, size, ExpectedChange(
                    UUID(approval['previous_document_id']), approval['previous_sha256'], approval['expected_sha256']))
            if outcome != 'version_queued' and outcome != 'queued':
                raise ApprovalBlocked(f'Version upgrade refused: {outcome}')
        with approval_db(db_path) if db_path else approval_db() as db:
            finish_version(db, case_id, 'queued', document_id=docid)
        return {'case_id': case_id, 'state': 'queued', 'document_id': docid}
    except Exception as exc:
        state = 'blocked' if isinstance(exc, (ApprovalBlocked, ReviewDecisionError, ValueError)) else 'failed'
        with approval_db(db_path) if db_path else approval_db() as db:
            finish_version(db, case_id, state, error=f'{type(exc).__name__}: {str(exc)[:180]}')
        return {'case_id': case_id, 'state': state, 'error_type': type(exc).__name__}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument('--check', action='store_true')
    mode.add_argument('--run', action='store_true')
    p.add_argument('--max-cases', type=int, default=1, choices=(1, 2))
    args = p.parse_args(argv)
    try:
        print('WEB_VERSION_DB', verify_database())
        with approval_db() as db:
            pending = version_summary(db)['approved']
        print('WEB_VERSION_APPROVED_PENDING', pending)
        if args.check:
            print('CHECK_ONLY: No website downloads, PostgreSQL changes or new versions')
            return 0
        results = []
        for _ in range(args.max_cases):
            result = process_version_once()
            if result is None:
                break
            results.append(result)
            print('WEB_VERSION_RESULT ' + json.dumps(result, ensure_ascii=False))
        return 1 if any(r['state'] == 'failed' for r in results) else 0
    except Exception as exc:
        print(f'WEB_VERSION_ERROR {type(exc).__name__}: {str(exc)[:140]}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
