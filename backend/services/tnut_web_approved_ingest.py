from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import tempfile
from pathlib import Path
from uuid import uuid4

from services.tnut_web_approvals import (
    approval_db, claim_approved, finish_approval, list_approvals,
)
from services.tnut_web_ingest import (
    BASE_DIR, STORAGE_DIR, SUPPORTED, Article, Attachment,
    download_file, inspect_article, sha256_file, extract_html_preview, check_article_url,
)
from services.tnut_web_registry import (
    choose_existing, load_history, matching_existing_documents,
    register_existing, validate_entry,
)


class ApprovalBlocked(ValueError):
    """Human review needed. Do not auto-retry on subsequent runs."""


def verify_approved_case(case: dict, approval: dict, *, inspector=inspect_article,
                         downloader=download_file, temp_path: Path,
                         html_snapshot: bytes | None = None) -> tuple[Article, Attachment, int, str]:
    """Network work done BEFORE holding any database transactions."""
    if case["detection_kind"] != "new_unregistered":
        raise ApprovalBlocked("Case changed classification; separate version review is required")
    if case["sha256"] != approval["expected_sha256"]:
        raise ApprovalBlocked("Approval SHA differs from recorded review case")
    if case["file_kind"] == "html":
        if case["attachment_url"] != case["article_url"]:
            raise ApprovalBlocked("HTML review source URL mismatch")
        check_article_url(case["article_url"], case["source"])
        if html_snapshot is not None:
            # The reviewed, immutable bytes take precedence over a mutable web page.
            # The exact source URL and digest were bound at audit/approval time.
            data = html_snapshot
            if not 120 <= len(data) <= 800_000:
                raise ApprovalBlocked("Reviewed HTML snapshot size is invalid")
            title = case["file_name"].removeprefix("HTML: ").strip() or "HTML snapshot"
            article = Article(case["source"], case["article_url"], title[:255], len(data), ())
        else:
            # Backwards compatibility for old approvals without captured evidence.
            # Mismatches still block; require an explicit refresh and NEW approval.
            article, html = inspector(case["source"], case["article_url"])
            if article.source != case["source"] or article.url != case["article_url"]:
                raise ApprovalBlocked("Inspected HTML article identity mismatch")
            if article.attachments:
                raise ApprovalBlocked("Article now has supported file attachments; review again")
            content = extract_html_preview(html)
            if not 120 <= len(content) <= 400_000:
                raise ApprovalBlocked("Extracted HTML text outside approved limits")
            data = content.encode("utf-8")
        sha = hashlib.sha256(data).hexdigest()
        if sha != approval["expected_sha256"]:
            raise ApprovalBlocked("HTML text changed after review; approve a NEW case")
        temp_path.write_bytes(data)
        return article, Attachment(1, "HTML", article.url, "HTML snapshot"), len(data), sha
    article, _ = inspector(case["source"], case["article_url"])
    found = [a for a in article.attachments
             if a.url == case["attachment_url"] and SUPPORTED.get(a.kind) == case["file_kind"]]
    if len(found) != 1:
        raise ApprovalBlocked("Approved file URL no longer appears exactly once on the public article")
    attachment = found[0]
    size, sha = downloader(attachment, article.source, temp_path)
    if sha != approval["expected_sha256"]:
        raise ApprovalBlocked("Downloaded content SHA-256 changed: create a NEW review case")
    validate_entry(article, attachment, sha, size)
    if sha256_file(temp_path) != sha or temp_path.stat().st_size != size:
        raise ApprovalBlocked("Downloaded file integrity changed")
    return article, attachment, size, sha


def persist_approved_file(article: Article, attachment: Attachment, path: Path,
                          size: int, sha: str, *, session_factory=None) -> tuple[str, str]:
    """Idempotent: exactly one document, job and version link for the same bytes.

    Cross-source exact-byte duplicate is LINKED to its existing document.
    Changed registered URL is blocked, never promoted to version 2 here.
    """
    import sqlalchemy as sa
    from models.entities import Document, DocumentProcessingJob
    from db_session import SessionLocal

    session_factory = session_factory or SessionLocal
    validate_entry(article, attachment, sha, size)
    if sha256_file(path) != sha or path.stat().st_size != size:
        raise ApprovalBlocked("Staged bytes changed before PostgreSQL transaction")
    destination = None
    try:
        with session_factory.begin() as db:
            if db.get_bind().dialect.name != "postgresql":
                raise ApprovalBlocked("Approved ingestion requires PostgreSQL")
            # Locks in same order as Web Collector v2; never run two imports for same article/bytes.
            db.execute(sa.text("SELECT pg_advisory_xact_lock(hashtext(:k))"),
                       {"k": "tnut-web-article:" + article.url})
            db.execute(sa.text("SELECT pg_advisory_xact_lock(hashtext(:k))"),
                       {"k": "tnut-web:" + sha})
            history = load_history(db, article.source, article.url, attachment.url)
            if history:
                if history[-1].sha256 == sha:
                    return "linked_existing", str(history[-1].document_id)
                raise ApprovalBlocked("Attachment has a registered different version; use v3d manual review")
            matches = matching_existing_documents(db, SUPPORTED[attachment.kind], sha, size)
            existing, match_type = choose_existing(matches, article.url)
            if match_type == "ambiguous_same_hash":
                raise ApprovalBlocked("Multiple stored documents share this SHA; manual resolution required")
            if existing is not None:
                outcome = register_existing(db, article, attachment, sha, size, existing.id)
                if outcome not in ("registered", "unchanged"):
                    raise ApprovalBlocked("Registry conflict when linking existing file")
                return "linked_existing", str(existing.id)

            STORAGE_DIR.mkdir(parents=True, exist_ok=True)
            destination = STORAGE_DIR / f"web_approved_{uuid4().hex}.{SUPPORTED[attachment.kind]}"
            shutil.copyfile(path, destination)
            if destination.stat().st_size != size or sha256_file(destination) != sha:
                raise ApprovalBlocked("Stored file integrity mismatch")
            doc = Document(
                title=f"{article.title[:160]} - {attachment.name[:70]}"[:255],
                document_number=None, category="web_tuyen_sinh" if article.source == "admission" else "web_tnut",
                source_type=SUPPORTED[attachment.kind], source_url=article.url,
                storage_path=destination.relative_to(BASE_DIR).as_posix(),
                issued_at=None, effective_from=None, effective_to=None,
                scope_type="unknown", version_no=1, replaces_document_id=None,
                status="processing", is_active=False, created_by=None,
            )
            db.add(doc)
            db.flush()
            db.add(DocumentProcessingJob(
                document_id=doc.id, requested_by=None, job_type="ingest", status="queued"
            ))
            outcome = register_existing(db, article, attachment, sha, size, doc.id)
            if outcome != "registered":
                raise ApprovalBlocked(f"Registry conflict: {outcome}")
            doc_id = str(doc.id)
        return "queued", doc_id
    except BaseException:
        if destination is not None:
            destination.unlink(missing_ok=True)
        raise



def persist_approved_html(article: Article, attachment: Attachment, path: Path,
                          size: int, sha: str, *, session_factory=None) -> tuple[str, str]:
    """Store the APPROVED immutable text snapshot (never re-fetch in worker).

    No automatic version upgrade: an existing HTML snapshot for this URL with
    different bytes blocks and requires a separately reviewed version workflow.
    """
    import sqlalchemy as sa
    from models.entities import Document, DocumentProcessingJob
    from db_session import SessionLocal

    if attachment.kind != "HTML" or attachment.url != article.url or article.attachments:
        raise ApprovalBlocked("Invalid HTML-only evidence")
    check_article_url(article.url, article.source)
    if not 0 < size <= 800_000 or sha256_file(path) != sha or path.stat().st_size != size:
        raise ApprovalBlocked("Approved HTML snapshot integrity mismatch")
    session_factory = session_factory or SessionLocal
    destination = None
    try:
        with session_factory.begin() as db:
            if db.get_bind().dialect.name != "postgresql":
                raise ApprovalBlocked("HTML ingestion requires PostgreSQL")
            db.execute(sa.text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
                       {"key": "tnut-web-html:" + article.url})
            prior = db.scalars(sa.select(Document).where(
                Document.source_type.in_(("text", "url")), Document.source_url == article.url
            ).limit(3)).all()
            if prior:
                if len(prior) != 1 or prior[0].source_type != "text" or not prior[0].storage_path:
                    raise ApprovalBlocked("Existing HTML history ambiguous; manual resolution required")
                old_path = (BASE_DIR / prior[0].storage_path).resolve()
                if (not old_path.is_relative_to(STORAGE_DIR.resolve()) or
                        old_path.suffix.lower() != ".txt" or not old_path.is_file()):
                    raise ApprovalBlocked("Existing HTML stored snapshot unavailable")
                if sha256_file(old_path) == sha:
                    return "linked_existing", str(prior[0].id)
                raise ApprovalBlocked("HTML content has a previous version; use a reviewed upgrade")
            STORAGE_DIR.mkdir(parents=True, exist_ok=True)
            destination = STORAGE_DIR / f"web_html_approved_{uuid4().hex}.txt"
            shutil.copyfile(path, destination)
            if destination.stat().st_size != size or sha256_file(destination) != sha:
                raise ApprovalBlocked("Stored HTML snapshot integrity mismatch")
            doc = Document(
                title=article.title[:255], document_number=None,
                category="web_tuyen_sinh" if article.source == "admission" else "web_tnut",
                source_type="text", source_url=article.url,
                storage_path=destination.relative_to(BASE_DIR).as_posix(),
                issued_at=None, effective_from=None, effective_to=None,
                scope_type="unknown", version_no=1, replaces_document_id=None,
                status="processing", is_active=False, created_by=None,
            )
            db.add(doc)
            db.flush()
            db.add(DocumentProcessingJob(
                document_id=doc.id, requested_by=None, job_type="ingest", status="queued"))
            doc_id = str(doc.id)
        return "queued", doc_id
    except BaseException:
        if destination is not None:
            destination.unlink(missing_ok=True)
        raise


def process_approved_once(*, db_path=None, inspector=inspect_article,
                          downloader=download_file, persist=persist_approved_file,
                          persist_html=persist_approved_html) -> dict | None:
    with approval_db(db_path) if db_path is not None else approval_db() as db:
        claim = claim_approved(db)
        from services.tnut_html_snapshot import load_snapshot
        try:
            snapshot = load_snapshot(db, claim["case"]["case_id"]) if claim and claim["case"]["file_kind"] == "html" else None
        except ValueError as exc:
            # Claim was acquired: record its failure, not an infinite processing state.
            if claim:
                finish_approval(db, claim["case"]["case_id"], state="blocked", error=str(exc))
            return {"case_id": claim["case"]["case_id"], "state": "blocked"}
    if not claim:
        return None
    case, approval = claim["case"], claim["approval"]
    case_id = case["case_id"]
    try:
        with tempfile.TemporaryDirectory(prefix="tnut_web_approved_") as dirname:
            suffix = "txt" if case["file_kind"] == "html" else case["file_kind"]
            stage = Path(dirname) / ("verified." + suffix)
            article, attachment, size, sha = verify_approved_case(
                case, approval, inspector=inspector, downloader=downloader,
                temp_path=stage, html_snapshot=snapshot)
            adapter = persist_html if case["file_kind"] == "html" else persist
            outcome, document_id = adapter(article, attachment, stage, size, sha)
        state = "queued" if outcome == "queued" else "linked_existing"
        with approval_db(db_path) if db_path is not None else approval_db() as db:
            finish_approval(db, case_id, state=state, document_id=document_id, outcome=outcome)
        return {"case_id": case_id, "state": state, "document_id": document_id}
    except Exception as exc:
        state = "blocked" if isinstance(exc, ApprovalBlocked) else "failed"
        with approval_db(db_path) if db_path is not None else approval_db() as db:
            finish_approval(db, case_id, state=state, error=f"{type(exc).__name__}: {str(exc)[:200]}")
        return {"case_id": case_id, "state": state, "error_type": type(exc).__name__}


def verify_database() -> str:
    import sqlalchemy as sa
    from database import engine
    with engine.connect() as db:
        actual = db.scalar(sa.text("SELECT current_database()"))
    # Fail closed if the test database or an unexpected DB is in the application's config.
    if actual != "tnut_ai":
        raise RuntimeError(f"Approved ingestion refused database {actual!r}: expected 'tnut_ai'")
    return actual


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--run", action="store_true")
    parser.add_argument("--max-cases", type=int, default=1)
    args = parser.parse_args(argv)
    if not 1 <= args.max_cases <= 2:
        parser.error("--max-cases must be 1 or 2")
    try:
        actual = verify_database()
        print("APPROVED_INGEST_DB", actual)
        with approval_db() as db:
            queue = list_approvals(db, "approved", 200)
        print("APPROVED_PENDING", len(queue))
        if args.check:
            print("CHECK_ONLY: no website downloads or PostgreSQL writes (local approval schema may initialize)")
            return 0
        results = []
        for _ in range(args.max_cases):
            result = process_approved_once()
            if result is None:
                break
            results.append(result)
            print("APPROVED_INGEST_RESULT", json.dumps(result, ensure_ascii=False))
        summary = {"attempted": len(results), "queued": sum(r["state"] == "queued" for r in results),
                   "linked_existing": sum(r["state"] == "linked_existing" for r in results),
                   "blocked": sum(r["state"] == "blocked" for r in results),
                   "failed": sum(r["state"] == "failed" for r in results)}
        print("APPROVED_INGEST_SUMMARY", json.dumps(summary))
        print("PUBLICATION_INACTIVE: no documents activated; worker processes queued documents separately")
        return 1 if summary["failed"] else 0
    except Exception as exc:
        print(f"APPROVED_INGEST_ERROR: {type(exc).__name__}: {str(exc)[:220]}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
