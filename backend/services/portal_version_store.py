from __future__ import annotations

import hashlib
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert

PORTAL_ORIGIN = "https://portal.tnut.edu.vn"
SOURCE_RE = re.compile(
    r"^https://portal\.tnut\.edu\.vn/#/home/listbaiviet/"
    r"(tb|hd)/page/([1-9][0-9]*)/baivietct/(-?[0-9]{1,20})/?$"
)
SHA_RE = re.compile(r"^[a-f0-9]{64}$")

metadata = sa.MetaData()
sources = sa.Table(
    "portal_article_sources", metadata,
    sa.Column("section", sa.String(2), primary_key=True),
    sa.Column("article_id", sa.String(25), primary_key=True),
    sa.Column("latest_source_url", sa.Text, nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.now()),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.now()),
    sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.now()),
    sa.CheckConstraint("section IN ('tb', 'hd')", name="ck_portal_sources_section"),
)
versions = sa.Table(
    "portal_article_versions", metadata,
    sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
    sa.Column("section", sa.String(2), nullable=False),
    sa.Column("article_id", sa.String(25), nullable=False),
    sa.Column("document_id", sa.Uuid(as_uuid=True),
              sa.ForeignKey("documents.id", ondelete="RESTRICT"),
              nullable=False, unique=True),
    sa.Column("version_no", sa.Integer, nullable=False),
    sa.Column("sha256", sa.String(64), nullable=False),
    sa.Column("file_bytes", sa.Integer, nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.now()),
    sa.ForeignKeyConstraint(
        ["section", "article_id"],
        ["portal_article_sources.section", "portal_article_sources.article_id"],
        ondelete="RESTRICT", name="fk_portal_versions_article",
    ),
    sa.UniqueConstraint("section", "article_id", "version_no",
                        name="uq_portal_versions_sequence"),
    sa.UniqueConstraint("section", "article_id", "sha256",
                        name="uq_portal_versions_content"),
    sa.CheckConstraint("version_no >= 1", name="ck_portal_versions_positive"),
    sa.CheckConstraint("file_bytes > 0", name="ck_portal_versions_bytes"),
)


class NeedsBackfill(RuntimeError):
    """Existing Portal document predates the v2.3 registry."""


@dataclass(frozen=True)
class VersionInfo:
    document_id: UUID
    version_no: int
    sha256: str
    file_bytes: int
    storage_path: str | None
    is_active: bool
    status: str


def identity_from_url(url: str) -> tuple[str, str]:
    if not isinstance(url, str):
        raise ValueError("Portal detail URL must be a string")
    match = SOURCE_RE.fullmatch(url)
    if not match:
        raise ValueError("Not a supported public Portal detail URL")
    return match.group(1), match.group(3)


def article_url_pattern(section: str, article_id: str) -> str:
    """SQL LIKE: only the page number changes; IDs cannot contain wildcard."""
    if section not in {"tb", "hd"} or not re.fullmatch(r"-?[0-9]{1,20}", article_id):
        raise ValueError("Invalid Portal article identity")
    return (f"{PORTAL_ORIGIN}/#/home/listbaiviet/{section}/page/%"
            f"/baivietct/{article_id}")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for block in iter(lambda: file.read(64 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def version_decision(existing_hashes: list[str], incoming_sha: str) -> str:
    """Pure version rule: compare newest first, then all history."""
    if not SHA_RE.fullmatch(incoming_sha):
        raise ValueError("Invalid SHA-256")
    if not existing_hashes:
        return "new"
    if incoming_sha == existing_hashes[-1]:
        return "unchanged"
    if incoming_sha in existing_hashes:
        return "historical_duplicate"
    return "updated"


def _stored_pdf(storage_path: str | None) -> Path | None:
    # Reuse the strict v2.2 path validation, confined to storage/documents.
    from services.portal_auto_sync import resolve_stored_pdf
    return resolve_stored_pdf(storage_path)


def _legacy_documents(db, section: str, article_id: str):
    from models.entities import Document
    return db.scalars(
        sa.select(Document)
        .where(Document.source_type == "pdf")
        .where(sa.or_(
            Document.source_url.like(article_url_pattern(section, article_id)),
            Document.source_url.like(article_url_pattern(section, article_id) + "/"),
        ))
        .order_by(Document.created_at.asc())
    ).all()


def _latest_for_db(db, section: str, article_id: str) -> VersionInfo | None:
    from models.entities import Document
    row = db.execute(
        sa.select(versions)
        .where(versions.c.section == section,
               versions.c.article_id == article_id)
        .order_by(versions.c.version_no.desc())
        .limit(1)
    ).mappings().first()
    if not row:
        return None
    doc = db.get(Document, row["document_id"])
    if doc is None:
        raise RuntimeError("Portal version points to a missing document")
    return VersionInfo(doc.id, int(row["version_no"]), str(row["sha256"]),
                       int(row["file_bytes"]), doc.storage_path,
                       bool(doc.is_active), doc.status)


def read_latest(post_url: str) -> VersionInfo | None:
    """Check stable identity rather than changing page/N URL.

    If a pre-v2.3 doc exists but lacks a registry row, fail closed rather
    than importing a duplicate document. Run --backfill once to migrate it.
    """
    from db_session import SessionLocal
    section, article_id = identity_from_url(post_url)
    with SessionLocal() as db:
        latest = _latest_for_db(db, section, article_id)
        if latest:
            return latest
        if _legacy_documents(db, section, article_id):
            raise NeedsBackfill(
                "Legacy Portal PDF not registered; run --backfill before --ingest"
            )
        return None


def backfill_existing() -> dict[str, int]:
    """Register existing v1/v2.2 PDF docs without touching their chunks/status.

    Ambiguous groups (multiple old docs for one article) need manual review;
    this function will NOT guess the correct order. Re-running is idempotent.
    """
    from db_session import SessionLocal
    from models.entities import Document

    counters = {"registered": 0, "already": 0, "ambiguous": 0,
                "missing_pdf": 0, "ignored": 0}
    with SessionLocal() as db:
        records = db.scalars(
            sa.select(Document)
            .where(Document.source_type == "pdf")
            .where(Document.source_url.like(
                f"{PORTAL_ORIGIN}/#/home/listbaiviet/%"))
            .order_by(Document.created_at.asc())
        ).all()

    groups: dict[tuple[str, str], list] = {}
    for document in records:
        try:
            identity = identity_from_url(document.source_url)
        except ValueError:
            counters["ignored"] += 1
            continue
        groups.setdefault(identity, []).append(document)

    for (section, article_id), docs in groups.items():
        if len(docs) != 1:
            counters["ambiguous"] += 1
            print(f"BACKFILL_AMBIGUOUS [{section}] article={article_id} documents={len(docs)}")
            continue
        doc = docs[0]
        stored_pdf = _stored_pdf(doc.storage_path)
        if stored_pdf is None:
            counters["missing_pdf"] += 1
            print(f"BACKFILL_MISSING_PDF document={doc.id}")
            continue
        digest = sha256_file(stored_pdf)
        size = stored_pdf.stat().st_size
        from db_session import SessionLocal
        with SessionLocal.begin() as db:
            _lock_source(db, section, article_id, doc.source_url)
            if _latest_for_db(db, section, article_id) is not None:
                counters["already"] += 1
                continue
            db.execute(versions.insert().values(
                id=uuid4(), section=section, article_id=article_id,
                document_id=doc.id, version_no=doc.version_no,
                sha256=digest, file_bytes=size,
            ))
            counters["registered"] += 1
            print(f"BACKFILL_REGISTERED document={doc.id} article={article_id}"
                  f" version={doc.version_no}")
    return counters


def mark_seen(post_url: str) -> None:
    """Update the latest page URL during an explicitly writable ingest cycle.

    Does not alter any historical Document.source_url or RAG chunks.
    Dry-run and --audit-updates never call this function.
    """
    from db_session import SessionLocal
    section, article_id = identity_from_url(post_url)
    with SessionLocal.begin() as db:
        db.execute(sources.update().where(
            sources.c.section == section,
            sources.c.article_id == article_id,
        ).values(latest_source_url=post_url,
                 last_seen_at=sa.func.now(), updated_at=sa.func.now()))


def _lock_source(db, section: str, article_id: str, url: str) -> None:
    """Upsert then row lock: concurrent collectors serialize per article."""
    db.execute(pg_insert(sources).values(
        section=section, article_id=article_id, latest_source_url=url,
    ).on_conflict_do_nothing(index_elements=["section", "article_id"]))
    locked = db.execute(sa.select(sources)
                        .where(sources.c.section == section,
                               sources.c.article_id == article_id)
                        .with_for_update()).mappings().one()
    if locked is None:
        raise RuntimeError("Could not lock Portal article")


def save_pdf_version(*, post_url: str, staged_pdf: Path, title: str,
                     category: str, digest: str, size: int,
                     allow_update: bool) -> tuple[str | None, str]:
    """Atomic DB import + immutable PDF copy. Return (document_id, outcome).

    Races: source row is locked; unique DB constraints protect document
    versions. Existing/active docs are never overwritten/deactivated.
    New documents are ALWAYS scope_type='unknown', is_active=False.
    """
    from db_session import SessionLocal
    from models.entities import Document, DocumentProcessingJob
    from services.portal_collector import BASE_DIR, STORAGE

    section, article_id = identity_from_url(post_url)
    if not 1 <= len(title.strip()) <= 255 or not 1 <= len(category.strip()) <= 100:
        raise ValueError("Invalid title or category")
    if not SHA_RE.fullmatch(digest) or size <= 0 or size > 20 * 1024 * 1024:
        raise ValueError("Invalid PDF digest/size")
    if (not staged_pdf.is_file() or staged_pdf.stat().st_size != size
            or sha256_file(staged_pdf) != digest):
        raise ValueError("Staged PDF changed after download")

    destination: Path | None = None
    try:
        with SessionLocal.begin() as db:
            _lock_source(db, section, article_id, post_url)
            prev = _latest_for_db(db, section, article_id)
            if prev is None and _legacy_documents(db, section, article_id):
                raise NeedsBackfill("Legacy Portal PDF exists; run --backfill first")
            all_hashes = list(db.scalars(
                sa.select(versions.c.sha256)
                .where(versions.c.section == section,
                       versions.c.article_id == article_id)
                .order_by(versions.c.version_no.asc())
            ))
            decision = version_decision(all_hashes, digest)
            if decision in {"unchanged", "historical_duplicate"}:
                db.execute(sources.update().where(
                    sources.c.section == section,
                    sources.c.article_id == article_id
                ).values(latest_source_url=post_url,
                         last_seen_at=sa.func.now(), updated_at=sa.func.now()))
                return str(prev.document_id) if prev else None, decision
            if prev and not allow_update:
                return str(prev.document_id), "changed"

            STORAGE.mkdir(parents=True, exist_ok=True)
            destination = STORAGE / f"portal_{uuid4().hex}.pdf"
            shutil.copy2(staged_pdf, destination)
            if (destination.stat().st_size != size
                    or sha256_file(destination) != digest):
                raise RuntimeError("Copied PDF SHA-256 mismatch")
            document = Document(
                title=title.strip(), document_number=None,
                category=category.strip(), source_type="pdf",
                source_url=post_url,
                storage_path=destination.relative_to(BASE_DIR).as_posix(),
                issued_at=None, effective_from=None, effective_to=None,
                scope_type="unknown", version_no=prev.version_no + 1 if prev else 1,
                replaces_document_id=prev.document_id if prev else None,
                status="processing", is_active=False, created_by=None,
            )
            db.add(document)
            db.flush()
            db.add(DocumentProcessingJob(
                document_id=document.id, requested_by=None,
                job_type="ingest", status="queued",
            ))
            db.execute(versions.insert().values(
                id=uuid4(), section=section, article_id=article_id,
                document_id=document.id, version_no=document.version_no,
                sha256=digest, file_bytes=size,
            ))
            db.execute(sources.update().where(
                sources.c.section == section,
                sources.c.article_id == article_id
            ).values(latest_source_url=post_url,
                         last_seen_at=sa.func.now(), updated_at=sa.func.now()))
            outcome = "version_queued" if prev else "queued"
            doc_id = str(document.id)
        return doc_id, outcome
    except Exception:
        if destination is not None:
            destination.unlink(missing_ok=True)
        raise
