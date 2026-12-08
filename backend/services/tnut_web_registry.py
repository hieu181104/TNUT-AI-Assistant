from __future__ import annotations

import argparse
import re
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

import sqlalchemy as sa

from services.tnut_web_ingest import (
    Article, Attachment, SUPPORTED, _existing_file_path,
    check_article_url, download_file, inspect_article, sha256_file,
)
from services.tnut_web_discovery import file_kind, safe_url

MAX_FILES = 8
MAX_SCAN_DOCS = 5000
SHA_RE = re.compile(r"^[a-f0-9]{64}$")

metadata = sa.MetaData()
articles = sa.Table(
    "web_article_sources", metadata,
    sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
    sa.Column("source", sa.String(16), nullable=False),
    sa.Column("article_url", sa.Text, nullable=False),
    sa.Column("title", sa.String(255), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column("last_seen_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.UniqueConstraint("source", "article_url", name="uq_web_article_source_url"),
)
attachments = sa.Table(
    "web_attachments", metadata,
    sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
    sa.Column("article_source_id", sa.Uuid(as_uuid=True), sa.ForeignKey("web_article_sources.id"), nullable=False),
    sa.Column("file_url", sa.Text, nullable=False),
    sa.Column("file_name", sa.String(255), nullable=False),
    sa.Column("file_kind", sa.String(8), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column("last_seen_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.UniqueConstraint("article_source_id", "file_url", name="uq_web_attachment_url"),
)
versions = sa.Table(
    "web_attachment_versions", metadata,
    sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
    sa.Column("attachment_id", sa.Uuid(as_uuid=True), sa.ForeignKey("web_attachments.id"), nullable=False),
    sa.Column("document_id", sa.Uuid(as_uuid=True), sa.ForeignKey("documents.id"), nullable=False),
    sa.Column("version_no", sa.Integer, nullable=False),
    sa.Column("sha256", sa.String(64), nullable=False),
    sa.Column("file_bytes", sa.BigInteger, nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.UniqueConstraint("attachment_id", "version_no", name="uq_web_version_sequence"),
    sa.UniqueConstraint("attachment_id", "sha256", name="uq_web_version_content"),
)


@dataclass(frozen=True)
class VersionRow:
    document_id: UUID
    version_no: int
    sha256: str
    file_bytes: int


def validate_entry(article: Article, attachment: Attachment, sha: str, size: int) -> None:
    check_article_url(article.url, article.source)
    if attachment not in article.attachments:
        raise ValueError("Attachment does not belong to inspected article")
    if not 0 < size <= 20 * 1024 * 1024 or not SHA_RE.fullmatch(sha):
        raise ValueError("Invalid file size or SHA-256")
    if attachment.kind not in SUPPORTED:
        raise ValueError("Unsupported attachment kind")
    if safe_url(attachment.url, article.source) != attachment.url:
        raise ValueError("Noncanonical or untrusted attachment URL")
    if file_kind(attachment.url) != attachment.kind:
        raise ValueError("Attachment extension mismatch")


def version_decision(previous_hashes: list[str], new_hash: str) -> str:
    if not SHA_RE.fullmatch(new_hash):
        raise ValueError("Invalid SHA-256")
    if not previous_hashes:
        return "unregistered"
    if previous_hashes[-1] == new_hash:
        return "unchanged"
    if new_hash in previous_hashes:
        return "historical_duplicate"
    return "changed_requires_review"


def load_history(db, source: str, article_url: str, file_url: str) -> list[VersionRow]:
    rows = db.execute(
        sa.select(versions.c.document_id, versions.c.version_no,
                  versions.c.sha256, versions.c.file_bytes)
        .select_from(versions.join(attachments, versions.c.attachment_id == attachments.c.id)
                     .join(articles, attachments.c.article_source_id == articles.c.id))
        .where(articles.c.source == source,
               articles.c.article_url == article_url,
               attachments.c.file_url == file_url)
        .order_by(versions.c.version_no.asc())
    ).all()
    return [VersionRow(row.document_id, int(row.version_no), row.sha256, int(row.file_bytes))
            for row in rows]


def matching_existing_documents(db, kind: str, sha: str, size: int):
    """Exact bytes only; no guesses from titles or article ordering.

    Reads stored bytes confined to backend/storage/documents via v2 guard.
    Fail closed if the scan would be incomplete.
    """
    from models.entities import Document
    found = db.scalars(
        sa.select(Document)
        .where(Document.source_type == kind, Document.storage_path.is_not(None))
        .order_by(Document.created_at.asc()).limit(MAX_SCAN_DOCS + 1)
    ).all()
    if len(found) > MAX_SCAN_DOCS:
        raise RuntimeError("Stored-document scan exceeds safety limit; do not guess a match")
    matches = []
    for doc in found:
        path = _existing_file_path(doc.storage_path)
        if path is None or path.stat().st_size != size:
            continue
        if sha256_file(path) == sha:
            matches.append(doc)
    return matches


def choose_existing(matches, article_url: str):
    """Only one proven document ID; prefer one whose source_url matches article."""
    local = [doc for doc in matches if doc.source_url == article_url]
    candidates = local if local else matches
    ids = {doc.id for doc in candidates}
    if len(ids) == 1:
        return candidates[0], "matched_same_article" if local else "matched_cross_source"
    if not ids:
        return None, "not_imported"
    return None, "ambiguous_same_hash"


def _lock(db, source: str, article_url: str, file_url: str) -> None:
    if db.get_bind().dialect.name == "postgresql":
        # Transaction lock shared across registry invocations, per exact URL.
        db.execute(sa.text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
                   {"key": "tnut-web-registry:" + source + ":" + article_url + ":" + file_url})


def _upsert_identity(db, article: Article, attachment: Attachment) -> UUID:
    source_id = db.scalar(sa.select(articles.c.id).where(
        articles.c.source == article.source, articles.c.article_url == article.url))
    if source_id is None:
        source_id = uuid4()
        db.execute(articles.insert().values(id=source_id, source=article.source,
                                            article_url=article.url, title=article.title))
    else:
        db.execute(articles.update().where(articles.c.id == source_id).values(
            title=article.title, last_seen_at=sa.func.now()))
    attachment_id = db.scalar(sa.select(attachments.c.id).where(
        attachments.c.article_source_id == source_id,
        attachments.c.file_url == attachment.url))
    if attachment_id is None:
        attachment_id = uuid4()
        db.execute(attachments.insert().values(
            id=attachment_id, article_source_id=source_id,
            file_url=attachment.url, file_name=attachment.name[:255],
            file_kind=SUPPORTED[attachment.kind]))
    else:
        db.execute(attachments.update().where(attachments.c.id == attachment_id).values(
            file_name=attachment.name[:255], last_seen_at=sa.func.now()))
    return attachment_id


def register_existing(db, article: Article, attachment: Attachment,
                      sha: str, size: int, document_id: UUID) -> str:
    """Add only an exact verified baseline (version 1) to registry.

    Does not create/modify documents, job rows, or active flags.
    Caller must have already proven bytes against a local stored document.
    This API is intentionally not a general version-writing API.
    """
    validate_entry(article, attachment, sha, size)
    _lock(db, article.source, article.url, attachment.url)
    existing = load_history(db, article.source, article.url, attachment.url)
    decision = version_decision([v.sha256 for v in existing], sha)
    if decision != "unregistered":
        return decision
    attachment_id = _upsert_identity(db, article, attachment)
    db.execute(versions.insert().values(
        id=uuid4(), attachment_id=attachment_id, document_id=document_id,
        version_no=1, sha256=sha, file_bytes=size))
    return "registered"


def _probe_one(article: Article, attachment: Attachment, write: bool) -> str:
    from db_session import SessionLocal
    with tempfile.TemporaryDirectory(prefix="tnut_web_registry_") as directory:
        destination = Path(directory) / ("verified." + SUPPORTED[attachment.kind])
        size, sha = download_file(attachment, article.source, destination)
        validate_entry(article, attachment, sha, size)
        print(f"VERIFIED [{attachment.index}] {attachment.kind} bytes={size} SHA256={sha}")
        with SessionLocal() as db:
            history = load_history(db, article.source, article.url, attachment.url)
            decision = version_decision([v.sha256 for v in history], sha)
            if decision != "unregistered":
                if decision == "unchanged":
                    print(f"  UNCHANGED document={history[-1].document_id} version={history[-1].version_no}")
                else:
                    print(f"  {decision.upper()} latest_document={history[-1].document_id}; no changes")
                return decision
            matches = matching_existing_documents(db, SUPPORTED[attachment.kind], sha, size)
            existing, match_type = choose_existing(matches, article.url)
            if existing is None:
                print(f"  {match_type.upper()}: no registry change; review required")
                return match_type
            if not write:
                print(f"  MATCH_FOUND document={existing.id} ({match_type}); PROBE_READ_ONLY")
                return "match_found"
        # Recheck match under transaction after the initial read. Avoid stale assumptions.
        with SessionLocal.begin() as db:
            candidates = matching_existing_documents(db, SUPPORTED[attachment.kind], sha, size)
            doc, match_type = choose_existing(candidates, article.url)
            if doc is None:
                print(f"  {match_type.upper()}: backfill skipped")
                return match_type
            outcome = register_existing(db, article, attachment, sha, size, doc.id)
            print(f"  BACKFILL_{outcome.upper()} document={doc.id} ({match_type})")
            return outcome


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source", required=True, choices=("admission", "main"))
    p.add_argument("--article-url", required=True)
    p.add_argument("--max-files", type=int, default=2, help="1..8, first N supported files")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--probe", action="store_true", help="Download and verify, no DB writes")
    mode.add_argument("--backfill", action="store_true", help="Register exact-matching existing docs, NO new documents/jobs")
    return p


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    if not 1 <= args.max_files <= MAX_FILES:
        parser().error("--max-files must be 1..8")
    try:
        check_article_url(args.article_url, args.source)
        article, _ = inspect_article(args.source, args.article_url)
        chosen = article.attachments[:args.max_files]
        print(f"ARTICLE [{args.source}] {article.title}")
        print(f"URL {article.url}")
        print(f"SUPPORTED_FILES {len(article.attachments)} SELECTED {len(chosen)}")
        for attachment in chosen:
            print(f"  FILE [{attachment.index}] {attachment.kind} {attachment.name} | {attachment.url}")
        if not (args.probe or args.backfill):
            print("DRY_RUN_ONLY: metadata; no downloads or DB writes")
            return 0
        counts: dict[str, int] = {}
        failures = 0
        for attachment in chosen:
            try:
                outcome = _probe_one(article, attachment, write=args.backfill)
                counts[outcome] = counts.get(outcome, 0) + 1
            except (ValueError, RuntimeError, OSError, sa.exc.SQLAlchemyError) as exc:
                failures += 1
                print(f"  ERROR [{attachment.index}] {type(exc).__name__}: {str(exc)[:240]}")
        import json
        print("SUMMARY " + json.dumps({"mode": "backfill" if args.backfill else "probe",
                                       "files": len(chosen), "outcomes": counts,
                                       "errors": failures}, ensure_ascii=False))
        if args.backfill:
            print("BACKFILL_ONLY: existing document links only; no new docs/jobs/version upgrades/publication")
        else:
            print("PROBE_ONLY: no database changes")
        return 1 if failures else 0
    except (ValueError, RuntimeError, OSError, sa.exc.SQLAlchemyError) as exc:
        print(f"ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
