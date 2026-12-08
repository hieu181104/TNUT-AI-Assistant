"""Bulk-publish imported TNUT web documents (scope 'general').

Uses the SAME publication code as Admin -> Documents (routers.admin_rag_publication.publish):
readiness checks (ready, embeddings complete, no running job), lifecycle event and the audit row
(rag_publication_decisions) are all written exactly as for a single publication.

Default is a DRY RUN that lists what would be published and what is skipped and why.
Publishing needs the three confirmations that the admin UI asks for, given explicitly:

    python -m tools.publish_web_documents --admin <username>
    python -m tools.publish_web_documents --admin <username> --apply ^
        --confirm-read-extracted-content --confirm-no-private-data --confirm-validity-and-scope

Automatic screening (documents are SKIPPED and listed, never published):
  * title that looks like a personal-data listing (danh sách, điểm trúng tuyển, ...)
  * extracted text with many 12-digit IDs, student-number table rows or "ngày sinh" columns
  * announcements "năm YYYY" older than --oldest-year (default 2025) unless --include-old
The screening is a safety net, not proof: you still confirm the content is public.
"""
from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
WEB_CATEGORIES = ("web_tnut", "web_tuyen_sinh")
PUBLISHABLE_TYPES = ("text", "pdf", "docx", "pptx")
YEAR_IN_TITLE = re.compile(r"\bnăm(?:\s+học)?\s+(20\d{2})(?:\s*[-–/]\s*(20\d{2}))?", re.I)
LONG_ID = re.compile(r"(?<!\d)\d{12}(?!\d)")
STUDENT_ROW = re.compile(r"(?m)^\s*\d{1,4}[\s|]+\d{8,10}[\s|]+\S+")
BIRTH_COLUMN = re.compile(r"ngày sinh", re.I)
MAX_CHUNK_CHARS_SCANNED = 400_000


# --------------------------------------------------------------------------- pure screening
def title_years(title: str) -> list[int]:
    years: list[int] = []
    for match in YEAR_IN_TITLE.finditer(title or ""):
        years += [int(g) for g in match.groups() if g]
    return years


def outdated_year(title: str, oldest_year: int) -> int | None:
    """Newest 'năm YYYY' in an announcement title when it is older than oldest_year, else None."""
    years = title_years(title)
    return max(years) if years and max(years) < oldest_year else None


def personal_data_signal(text: str) -> str | None:
    if len(LONG_ID.findall(text)) >= 3:
        return "3+ twelve-digit ID numbers in the text"
    if len(STUDENT_ROW.findall(text)) >= 5:
        return "table rows with student numbers"
    if len(BIRTH_COLUMN.findall(text)) >= 8:
        return "many 'ngày sinh' (birth date) entries"
    return None


def screen(title: str, text: str, *, oldest_year: int, include_old: bool) -> str | None:
    """Reason to skip a document, or None when it may be published."""
    from services.tnut_web_ingest import sensitive_candidate
    if sensitive_candidate(title):
        return "title looks like a personal-data listing"
    signal = personal_data_signal(text)
    if signal:
        return f"possible personal data: {signal}"
    year = outdated_year(title, oldest_year)
    if year is not None and not include_old:
        return f"outdated announcement (năm {year} < {oldest_year}); use --include-old to publish it"
    return None


@dataclass
class Row:
    id: str
    title: str
    source_type: str
    source_url: str
    skip_reason: str | None = None
    blocking: list[str] = field(default_factory=list)
    result: str = ""


def reviewer_note(admin: str, extra: str) -> str:
    base = (f"Bulk publication by {admin} on {date.today().isoformat()}: official public TNUT web page/file, "
            "scope general; extracted text screened for personal data.")
    return (base + (" " + extra.strip() if extra.strip() else ""))[:2000]


# --------------------------------------------------------------------------- database part
def load_candidates(db, args) -> list[tuple[Row, str]]:
    import sqlalchemy as sa
    from models.entities import Document, DocumentChunk
    query = (sa.select(Document)
             .where(Document.category.in_(WEB_CATEGORIES), Document.is_active.is_(False),
                    Document.status == "ready", Document.scope_type == "unknown",
                    Document.source_type.in_(PUBLISHABLE_TYPES))
             .order_by(Document.created_at.asc()))
    if args.title_contains:
        query = query.where(Document.title.ilike(f"%{args.title_contains}%"))
    if args.limit:
        query = query.limit(args.limit)
    out: list[tuple[Row, str]] = []
    for doc in db.scalars(query).all():
        contents = db.scalars(sa.select(DocumentChunk.content).where(DocumentChunk.document_id == doc.id)
                              .order_by(DocumentChunk.chunk_index).limit(300)).all()
        text = "\n".join(contents)[:MAX_CHUNK_CHARS_SCANNED]
        out.append((Row(str(doc.id), doc.title, doc.source_type, doc.source_url or ""), text))
    return out


def run(args, *, session_factory, publish_fn, readiness_fn, load_admin, loader=load_candidates,
        approval_factory=None, http_error=None) -> int:
    """Injectable seams: tests pass fakes; the real CLI passes the backend's own functions."""
    if http_error is None:
        from fastapi import HTTPException as http_error  # noqa: N813
    if approval_factory is None:
        from routers.admin_rag_publication import PublishApproval

        def approval_factory(note):
            return PublishApproval(scope_type="general", scope_rules=[], confirmed_read_extracted_content=True,
                                   confirmed_no_private_data=True, confirmed_validity_and_scope=True,
                                   reviewer_note=note)
    return _run(args, session_factory=session_factory, publish_fn=publish_fn, readiness_fn=readiness_fn,
                load_admin=load_admin, loader=loader, http_error=http_error, approval_factory=approval_factory)


def _run(args, *, session_factory, publish_fn, readiness_fn, load_admin, loader, http_error, approval_factory) -> int:
    with session_factory() as db:
        admin = load_admin(db, args.admin)
        if admin is None:
            print(f"ERROR: no active admin user named {args.admin!r}", file=sys.stderr)
            return 2
        admin_name = args.admin
        candidates = loader(db, args)
        for row, text in candidates:
            row.skip_reason = screen(row.title, text, oldest_year=args.oldest_year, include_old=args.include_old)
            if row.skip_reason is None:
                row.blocking = readiness_fn(db, row.id)

    ready = [r for r, _ in candidates if not r.skip_reason and not r.blocking]
    print(f"Imported web documents waiting for scope: {len(candidates)}")
    print(f"  publishable now : {len(ready)}")
    print(f"  skipped by screen: {sum(1 for r, _ in candidates if r.skip_reason)}")
    print(f"  not ready yet    : {sum(1 for r, _ in candidates if not r.skip_reason and r.blocking)}")
    for row, _ in candidates:
        tag = ("SKIP" if row.skip_reason else "WAIT" if row.blocking else "OK  ")
        why = row.skip_reason or "; ".join(row.blocking)
        print(f"  {tag} [{row.source_type}] {row.title[:90]}" + (f"  <- {why}" if why else ""))

    if not args.apply:
        print("\nDRY RUN. Nothing was published. Add --apply with the three --confirm-* flags to publish "
              f"the {len(ready)} OK document(s) with scope 'general'.")
        return 0
    if not (args.confirm_read_extracted_content and args.confirm_no_private_data
            and args.confirm_validity_and_scope):
        print("ERROR: --apply needs --confirm-read-extracted-content --confirm-no-private-data "
              "--confirm-validity-and-scope (the same three confirmations as the admin screen).", file=sys.stderr)
        return 2

    note = reviewer_note(admin_name, args.note or "")
    done = failed = 0
    for row in ready:
        payload = approval_factory(note)
        with session_factory() as db:
            try:
                publish_fn(row.id, payload, db, load_admin(db, args.admin))
                row.result = "published"
                done += 1
            except http_error as exc:
                db.rollback()
                row.result = f"refused: {exc.detail}"
                failed += 1
            except Exception as exc:  # noqa: BLE001 - keep going with the other documents
                db.rollback()
                row.result = f"error: {type(exc).__name__}: {str(exc)[:120]}"
                failed += 1
        print(f"  {row.result.upper()[:9]:<9} {row.title[:90]}" + ("" if row.result == "published" else f"  <- {row.result}"))
    print(f"\nPublished: {done}   Refused/failed: {failed}   Skipped by screen: "
          f"{sum(1 for r, _ in candidates if r.skip_reason)}   Not ready: "
          f"{sum(1 for r, _ in candidates if not r.skip_reason and r.blocking)}")
    return 1 if failed else 0


def parse_args(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--admin", required=True, help="username of an active admin (recorded in the audit trail)")
    p.add_argument("--apply", action="store_true", help="publish (default: dry run)")
    p.add_argument("--confirm-read-extracted-content", action="store_true")
    p.add_argument("--confirm-no-private-data", action="store_true")
    p.add_argument("--confirm-validity-and-scope", action="store_true")
    p.add_argument("--note", default="", help="extra text for the audit note")
    p.add_argument("--title-contains", default="", help="only documents whose title contains this text")
    p.add_argument("--limit", type=int, default=0, help="at most N documents (0 = all)")
    p.add_argument("--oldest-year", type=int, default=2025,
                   help="skip announcements 'năm YYYY' older than this (default 2025)")
    p.add_argument("--include-old", action="store_true", help="do not skip outdated announcements")
    a = p.parse_args(argv)
    if not 0 <= a.limit <= 1000 or not 2000 <= a.oldest_year <= 2100:
        p.error("--limit 0..1000, --oldest-year 2000..2100")
    return a


def main(argv=None) -> int:
    args = parse_args(argv)
    sys.path.insert(0, str(BACKEND))
    import sqlalchemy as sa
    from db_session import SessionLocal
    from models.entities import User
    from models.entities import Document
    from routers.admin_rag_publication import inspect_readiness, publish

    def load_admin(db, username):
        return db.scalar(sa.select(User).where(User.username == username, User.role == "admin",
                                               User.is_active.is_(True)))

    def readiness(db, document_id):
        from uuid import UUID
        return inspect_readiness(db, db.get(Document, UUID(document_id)))["blocking_reasons"]

    return run(args, session_factory=SessionLocal, publish_fn=publish, readiness_fn=readiness,
               load_admin=load_admin)


if __name__ == "__main__":
    raise SystemExit(main())
