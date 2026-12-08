from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from uuid import UUID, uuid4

import sqlalchemy as sa

from services.tnut_web_ingest import (
    Article, Attachment, BASE_DIR, STORAGE_DIR, SUPPORTED, _existing_file_path,
    download_file, inspect_article, sha256_file, validate_downloaded_file,
)
from services.tnut_web_registry import (
    _lock, attachments, load_history, matching_existing_documents,
    validate_entry, version_decision, versions,
)


@dataclass(frozen=True)
class ExpectedChange:
    previous_document_id: UUID
    previous_sha256: str
    new_sha256: str


def determine_next(history, latest_doc, current_sha: str, article_url: str | None = None) -> dict:
    """Pure plan, shared by CLI audit and writing mode."""
    state = version_decision([row.sha256 for row in history], current_sha)
    if state != 'changed_requires_review':
        return {'status': state}
    old = history[-1]
    if latest_doc is None:
        return {'status': 'missing_previous_document'}
    if getattr(latest_doc, 'status', None) != 'ready':
        return {'status': 'previous_not_ready'}
    if article_url and getattr(latest_doc, 'source_url', None) != article_url:
        state = 'cross_source_requires_review'
    return {'status': state, 'previous_document_id': str(old.document_id),
            'previous_sha256': old.sha256,
            'next_registry_version': old.version_no + 1}


def create_review_version(db, article: Article, attachment: Attachment, staged: Path,
                          sha: str, size: int, expected: ExpectedChange) -> tuple[str, str | None]:
    """Transactional, explicit upgrade for one SAME-SOURCE attachment only.

    Caller owns transaction; caller must roll it back on any exception. Caller
    must also remove the copied file if commit raises (see queue_upgrade).
    SQL constraints protect attachment version uniqueness. Advisory locks apply
    to v3d and v3b operations (old one-file importer is not a registry writer).
    """
    from models.entities import Document, DocumentProcessingJob

    validate_entry(article, attachment, sha, size)
    validate_downloaded_file(staged, SUPPORTED[attachment.kind])
    if staged.stat().st_size != size or sha256_file(staged) != sha:
        raise ValueError('Staged file failed integrity recheck')
    if sha != expected.new_sha256:
        raise ValueError('New SHA256 differs from explicitly approved SHA256')

    # Compatible with the v2 import lock ordering: article before content;
    # then the v3b per-attachment registry lock.
    if db.get_bind().dialect.name == 'postgresql':
        db.execute(sa.text('SELECT pg_advisory_xact_lock(hashtext(:k))'),
                   {'k': 'tnut-web-article:' + article.url})
        db.execute(sa.text('SELECT pg_advisory_xact_lock(hashtext(:k))'),
                   {'k': 'tnut-web:' + sha})
    _lock(db, article.source, article.url, attachment.url)
    history = load_history(db, article.source, article.url, attachment.url)
    state = version_decision([h.sha256 for h in history], sha)
    if state != 'changed_requires_review':
        return state, str(history[-1].document_id) if history else None
    old = history[-1]
    if old.document_id != expected.previous_document_id or old.sha256 != expected.previous_sha256:
        raise ValueError('Registry baseline changed since approval; re-audit before trying again')
    prev = db.get(Document, old.document_id)
    if prev is None or prev.status != 'ready':
        raise ValueError('Previous document is missing or not ready')
    if prev.source_url != article.url:
        # Cross-source links (e.g. Portal -> Admissions) must not silently
        # change another source's version chain.
        return 'cross_source_requires_review', str(prev.id)
    if prev.source_type != SUPPORTED[attachment.kind]:
        raise ValueError('Previous document type mismatch')
    old_file = _existing_file_path(prev.storage_path)
    if old_file is None or not old_file.is_file() or old_file.stat().st_size != old.file_bytes or sha256_file(old_file) != old.sha256:
        raise ValueError('Previous stored file does not match registry baseline')

    # Do not create another document if new bytes are already stored anywhere.
    other = matching_existing_documents(db, SUPPORTED[attachment.kind], sha, size)
    if other:
        return 'existing_bytes_require_review', str(other[0].id)

    # Current attachment must exist exactly once. Never create identity here:
    # that is handled by registry backfill before any version upgrade.
    # Simple qualified select with existing registry table avoids ambiguous IDs.
    from services.tnut_web_registry import articles
    attachment_id = db.scalar(sa.select(attachments.c.id).select_from(
        attachments.join(articles, attachments.c.article_source_id == articles.c.id)
    ).where(articles.c.source == article.source,
            articles.c.article_url == article.url,
            attachments.c.file_url == attachment.url))
    if attachment_id is None:
        raise ValueError('Attachment is not registered; backfill first')

    next_registry_version = old.version_no + 1
    doc_version_no = max(int(prev.version_no or 1) + 1, next_registry_version)
    STORAGE_DIR.mkdir(parents=True, exist_ok=True)
    destination = STORAGE_DIR / f'web_version_{uuid4().hex}.{SUPPORTED[attachment.kind]}'
    # Copy before DB insert; caller cleans up on commit error.
    shutil.copyfile(staged, destination)
    if sha256_file(destination) != sha or destination.stat().st_size != size:
        destination.unlink(missing_ok=True)
        raise RuntimeError('Copied file integrity check failed')
    try:
        doc = Document(
            title=prev.title, document_number=None, category=prev.category,
            source_type=SUPPORTED[attachment.kind], source_url=article.url,
            storage_path=destination.relative_to(BASE_DIR).as_posix(),
            issued_at=None, effective_from=None, effective_to=None,
            scope_type='unknown', version_no=doc_version_no,
            replaces_document_id=prev.id, status='processing', is_active=False,
            created_by=None,
        )
        db.add(doc)
        db.flush()
        db.add(DocumentProcessingJob(document_id=doc.id, requested_by=None,
                                     job_type='ingest', status='queued'))
        db.execute(versions.insert().values(id=uuid4(), attachment_id=attachment_id,
                                            document_id=doc.id, version_no=next_registry_version,
                                            sha256=sha, file_bytes=size))
    except BaseException:
        destination.unlink(missing_ok=True)
        raise
    # path returned to outer transaction so it can be removed on failed COMMIT
    return 'version_queued', f'{doc.id}|{destination}'


def queue_upgrade(article: Article, attachment: Attachment, staged: Path, sha: str,
                  size: int, expected: ExpectedChange) -> tuple[str, str | None]:
    from db_session import SessionLocal
    result = None
    stored_path = None
    try:
        with SessionLocal.begin() as db:
            result = create_review_version(db, article, attachment, staged, sha, size, expected)
            if result[0] == 'version_queued':
                doc_id, path = result[1].split('|', 1)
                stored_path = Path(path)
                result = (result[0], doc_id)
        return result
    except BaseException:
        if stored_path is not None:
            stored_path.unlink(missing_ok=True)
        raise


def audit_change(article: Article, attachment: Attachment, staged: Path, sha: str, size: int) -> dict:
    from db_session import SessionLocal
    validate_entry(article, attachment, sha, size)
    with SessionLocal() as db:
        history = load_history(db, article.source, article.url, attachment.url)
        if history:
            from models.entities import Document
            latest_doc = db.get(Document, history[-1].document_id)
        else:
            latest_doc = None
        return {'bytes': size, 'sha256': sha, **determine_next(history, latest_doc, sha, article.url)}


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--source', required=True, choices=('main', 'admission'))
    p.add_argument('--article-url', required=True)
    p.add_argument('--attachment-index', type=int, default=1)
    g = p.add_mutually_exclusive_group()
    g.add_argument('--audit', action='store_true', help='Download, SHA256, SELECT only')
    g.add_argument('--queue-upgrade', action='store_true', help='Explicit verified changed-file upgrade, inactive')
    p.add_argument('--accept-inactive-review', action='store_true')
    p.add_argument('--expect-previous-document-id')
    p.add_argument('--expect-previous-sha256')
    p.add_argument('--expect-new-sha256')
    return p


def main(argv=None) -> int:
    p = build_parser()
    args = p.parse_args(argv)
    try:
        if args.attachment_index < 1 or args.attachment_index > 8:
            raise ValueError('--attachment-index must be 1..8')
        if args.queue_upgrade and not all((args.accept_inactive_review,
                                          args.expect_previous_document_id,
                                          args.expect_previous_sha256,
                                          args.expect_new_sha256)):
            raise ValueError('Upgrade requires --accept-inactive-review and all three --expect-* fields')
        article, _ = inspect_article(args.source, args.article_url)
        if args.attachment_index > len(article.attachments):
            raise ValueError('No supported attachment at that index')
        attachment = article.attachments[args.attachment_index - 1]
        print(f'ARTICLE [{article.source}] {article.title}')
        print(f'SELECTED [{attachment.index}] {attachment.kind} {attachment.name} | {attachment.url}')
        if not (args.audit or args.queue_upgrade):
            print('PREVIEW_ONLY: no downloads or DB changes')
            return 0
        with tempfile.TemporaryDirectory(prefix='tnut_web_v3d_') as dirname:
            staged = Path(dirname) / ('verified.' + SUPPORTED[attachment.kind])
            size, digest = download_file(attachment, article.source, staged)
            if args.audit:
                report = audit_change(article, attachment, staged, digest, size)
                print('AUDIT ' + json.dumps(report, ensure_ascii=False))
                print('AUDIT_READ_ONLY: no documents/jobs/registry writes or publication changes')
                return 0
            expected = ExpectedChange(UUID(args.expect_previous_document_id),
                                      args.expect_previous_sha256, args.expect_new_sha256)
            status, doc_id = queue_upgrade(article, attachment, staged, digest, size, expected)
            print(f'UPGRADE {status} | document={doc_id} | publication=INACTIVE')
            return 0 if status in {'version_queued', 'unchanged', 'historical_duplicate'} else 2
    except (ValueError, RuntimeError, OSError, sa.exc.SQLAlchemyError) as exc:
        print(f'ERROR: {type(exc).__name__}: {str(exc)[:260]}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
