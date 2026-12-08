from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_OUTPUT = Path(__file__).resolve().parents[1] / "logs" / "web_audit_ops"
DEFAULT_DB = DEFAULT_OUTPUT / "review_inbox.sqlite3"
REVIEW_KINDS = frozenset({
    "new_unregistered", "unregistered_existing", "changed_requires_review",
    "historical_duplicate", "ambiguous_same_hash", "cross_source_requires_review",
    "existing_bytes_require_review",
})
STATUSES = frozenset({"pending", "reviewed", "dismissed", "resolved"})
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
CASE_ID = re.compile(r"[0-9a-f]{64}\Z")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def build_case_id(source: str, article_url: str, attachment_url: str, sha256: str) -> str:
    # Separator cannot occur in canonical HTTPS URLs or a SHA-256 string.
    return hashlib.sha256("\n".join((source, article_url, attachment_url, sha256)).encode()).hexdigest()


@contextmanager
def connect(db_path: Path):
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=10000")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS review_cases (
            case_id TEXT PRIMARY KEY,
            source TEXT NOT NULL,
            article_url TEXT NOT NULL,
            attachment_url TEXT NOT NULL,
            file_name TEXT NOT NULL,
            file_kind TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            detection_kind TEXT NOT NULL,
            document_id TEXT,
            review_status TEXT NOT NULL DEFAULT 'pending'
                CHECK (review_status IN ('pending','reviewed','dismissed','resolved')),
            first_seen_utc TEXT NOT NULL,
            last_seen_utc TEXT NOT NULL,
            seen_count INTEGER NOT NULL DEFAULT 1,
            reviewer_note TEXT NOT NULL DEFAULT ''
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_review_status ON review_cases (review_status, last_seen_utc)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_review_attachment ON review_cases (source, attachment_url)")
    conn.commit()
    try:
        yield conn
    finally:
        conn.close()


def upsert_case(conn: sqlite3.Connection, *, article: Any, attachment: Any,
                audit: dict) -> tuple[str, bool]:
    """Persist one verified audit finding. Returns (case_id, is_new).

    The caller must supply a real SHA-256 from successful downloaded file
    verification. Missing/invalid evidence is rejected, never silently queued.
    """
    status = audit.get("status")
    if status not in REVIEW_KINDS:
        raise ValueError(f"Not a reviewable audit result: {status}")
    sha = audit.get("sha256")
    if not isinstance(sha, str) or not SHA256.fullmatch(sha):
        raise ValueError("Review case requires a verified 64-digit lowercase SHA-256")
    source = article.source
    if source not in ("main", "admission") or not article.url.startswith("https://"):
        raise ValueError("Unexpected TNUT source/article")
    if not attachment.url.startswith("https://"):
        raise ValueError("Unexpected attachment URL")
    kind = attachment.kind
    if kind not in ("PDF", "DOCX", "PPTX", "HTML"):
        raise ValueError("Unsupported attachment type")
    case_id = build_case_id(source, article.url, attachment.url, sha)
    doc_id = audit.get("document_id")
    now = utc_now()
    present = conn.execute("SELECT 1 FROM review_cases WHERE case_id=?", (case_id,)).fetchone() is not None
    with conn:
        conn.execute("""
            INSERT INTO review_cases
            (case_id, source, article_url, attachment_url, file_name, file_kind,
             sha256, detection_kind, document_id, first_seen_utc, last_seen_utc)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(case_id) DO UPDATE SET
                last_seen_utc = excluded.last_seen_utc,
                seen_count = review_cases.seen_count + 1,
                detection_kind = excluded.detection_kind,
                document_id = excluded.document_id,
                file_name = excluded.file_name
        """, (case_id, source, article.url, attachment.url,
              str(attachment.name)[:120], kind.lower(), sha, status,
              str(doc_id) if doc_id else None, now, now))
    return case_id, not present


def resolve_if_unchanged(conn: sqlite3.Connection, *, article: Any, attachment: Any, audit: dict) -> int:
    """Close pending cases for exact URL+hash after registry says unchanged.

    Does NOT imply a document has been approved/published; only its registry
    relationship is now consistent. Never touches dismissed/reviewed cases.
    """
    if audit.get("status") != "unchanged":
        return 0
    sha = audit.get("sha256")
    if not isinstance(sha, str) or not SHA256.fullmatch(sha):
        return 0
    cid = build_case_id(article.source, article.url, attachment.url, sha)
    with conn:
        cursor = conn.execute("""
            UPDATE review_cases SET review_status='resolved', last_seen_utc=?
            WHERE case_id=? AND review_status='pending'
        """, (utc_now(), cid))
    return cursor.rowcount


def case_counts(conn: sqlite3.Connection) -> dict[str, int]:
    rows = conn.execute("SELECT review_status, COUNT(*) AS n FROM review_cases GROUP BY review_status")
    out = {s: 0 for s in ("pending", "reviewed", "dismissed", "resolved")}
    out.update({row[0]: row[1] for row in rows})
    return out


def fetch_rows(conn: sqlite3.Connection, status: str, limit: int = 100) -> list[sqlite3.Row]:
    if status not in (*STATUSES, "all"):
        raise ValueError("Invalid status filter")
    if not 1 <= limit <= 5000:
        raise ValueError("Limit must be 1..5000")
    if status == "all":
        return conn.execute("SELECT * FROM review_cases ORDER BY last_seen_utc DESC, case_id LIMIT ?", (limit,)).fetchall()
    return conn.execute("SELECT * FROM review_cases WHERE review_status=? "
                        "ORDER BY last_seen_utc DESC, case_id LIMIT ?", (status, limit)).fetchall()


def change_status(conn: sqlite3.Connection, case_id: str, new_status: str) -> bool:
    if not CASE_ID.fullmatch(case_id):
        raise ValueError("Case ID must be a full 64-character hex digest")
    if new_status not in {"reviewed", "dismissed", "pending"}:
        raise ValueError("Manual review status must be reviewed, dismissed or pending")
    with conn:
        n = conn.execute("UPDATE review_cases SET review_status=? WHERE case_id=?", (new_status, case_id)).rowcount
    return n == 1


def export_csv(conn: sqlite3.Connection, output: Path, status: str) -> int:
    # CSV contains public-source URLs but may reveal names in filenames.
    # Keep the export on a private, local drive and do not publish it.
    rows = fetch_rows(conn, status, limit=5000)
    columns = ("case_id", "review_status", "source", "detection_kind",
               "file_kind", "file_name", "article_url", "attachment_url",
               "sha256", "document_id", "first_seen_utc", "last_seen_utc", "seen_count")
    output.parent.mkdir(parents=True, exist_ok=True)
    # Guard spreadsheet software against CSV formula injection on arbitrary filenames/URLs.
    def safe_cell(value):
        text = "" if value is None else str(value)
        return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) else text
    with output.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.writer(fh)
        writer.writerow(columns)
        for row in rows:
            writer.writerow([safe_cell(row[c]) for c in columns])
    return len(rows)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db", type=Path, default=DEFAULT_DB)
    action = p.add_mutually_exclusive_group(required=True)
    action.add_argument("--list", action="store_true", help="List detected cases")
    action.add_argument("--show", metavar="CASE_ID", help="Show exact case")
    action.add_argument("--mark-reviewed", metavar="CASE_ID")
    action.add_argument("--dismiss", metavar="CASE_ID")
    action.add_argument("--reopen", metavar="CASE_ID")
    action.add_argument("--export-csv", type=Path, metavar="PATH")
    p.add_argument("--status", choices=("pending", "reviewed", "dismissed", "resolved", "all"), default="pending")
    p.add_argument("--limit", type=int, default=30)
    args = p.parse_args(argv)
    try:
        with connect(args.db) as conn:
            if args.list:
                cases = fetch_rows(conn, args.status, args.limit)
                print("COUNTS " + json.dumps(case_counts(conn)))
                for row in cases:
                    print("CASE " + json.dumps({k: row[k] for k in (
                        "case_id", "source", "file_kind", "file_name", "detection_kind", "review_status", "seen_count")}, ensure_ascii=False))
                print(f"LISTED {len(cases)}")
            elif args.show:
                if not CASE_ID.fullmatch(args.show):
                    raise ValueError("Invalid CASE_ID")
                row = conn.execute("SELECT * FROM review_cases WHERE case_id=?", (args.show,)).fetchone()
                if row is None:
                    raise ValueError("Case not found")
                print("CASE_DETAIL " + json.dumps(dict(row), ensure_ascii=False, indent=2))
            elif args.export_csv:
                num = export_csv(conn, args.export_csv, args.status)
                print(f"CSV_EXPORTED rows={num} path={args.export_csv.resolve()}")
            else:
                case_id = args.mark_reviewed or args.dismiss or args.reopen
                status = "reviewed" if args.mark_reviewed else ("dismissed" if args.dismiss else "pending")
                if not change_status(conn, case_id, status):
                    raise ValueError("Case not found")
                print(f"CASE_UPDATED id={case_id} status={status}")
        print("LOCAL_INBOX_ONLY: no document, job, registry or RAG publication changes")
        return 0
    except (OSError, sqlite3.Error, ValueError) as exc:
        p.exit(1, f"REVIEW_ERROR: {type(exc).__name__}: {str(exc)[:160]}\n")


if __name__ == "__main__":
    raise SystemExit(main())
