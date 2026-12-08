from __future__ import annotations

import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from services.tnut_web_review_queue import DEFAULT_DB, connect, utc_now

CASE_ID = re.compile(r"[a-f0-9]{64}\Z")
APPROVAL_STATES = ("approved", "processing", "queued", "linked_existing", "failed", "blocked")


class ReviewDecisionError(ValueError):
    pass


@contextmanager
def approval_db(path: Path = DEFAULT_DB) -> Iterator[sqlite3.Connection]:
    """Use the SAME SQLite file as v3f; do not modify its old table or data."""
    with connect(path) as db:
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("""
            CREATE TABLE IF NOT EXISTS web_ingest_approvals (
                case_id TEXT PRIMARY KEY REFERENCES review_cases(case_id) ON DELETE RESTRICT,
                expected_sha256 TEXT NOT NULL,
                approved_by TEXT NOT NULL,
                reviewer_note TEXT NOT NULL,
                state TEXT NOT NULL CHECK (
                    state IN ('approved','processing','queued','linked_existing','failed','blocked')
                ),
                document_id TEXT,
                outcome TEXT,
                attempt_count INTEGER NOT NULL DEFAULT 0,
                last_error TEXT,
                approved_at_utc TEXT NOT NULL,
                updated_at_utc TEXT NOT NULL
            )
        """)
        db.execute("CREATE INDEX IF NOT EXISTS ix_web_approvals_state ON web_ingest_approvals(state, approved_at_utc)")
        db.commit()
        yield db


def validate_case_id(case_id: str) -> None:
    if CASE_ID.fullmatch(case_id) is None:
        raise ReviewDecisionError("Invalid case ID")


def get_case(db: sqlite3.Connection, case_id: str) -> dict | None:
    validate_case_id(case_id)
    row = db.execute("SELECT * FROM review_cases WHERE case_id=?", (case_id,)).fetchone()
    return dict(row) if row else None


def get_approval(db: sqlite3.Connection, case_id: str) -> dict | None:
    validate_case_id(case_id)
    row = db.execute("SELECT * FROM web_ingest_approvals WHERE case_id=?", (case_id,)).fetchone()
    return dict(row) if row else None


def approve_ingest(db: sqlite3.Connection, case_id: str, approved_by: str, note: str) -> dict:
    """Only new_unregistered. Version changes and cross-source require separate review."""
    case = get_case(db, case_id)
    if not case:
        raise ReviewDecisionError("Review case not found")
    if case["review_status"] not in ("pending", "reviewed"):
        raise ReviewDecisionError("Case is not awaiting a decision")
    if case["detection_kind"] != "new_unregistered":
        raise ReviewDecisionError("Only new_unregistered can use this approval path; changes require manual version review")
    if case["source"] not in ("admission", "main") or case["file_kind"] not in ("pdf", "docx", "pptx", "html"):
        raise ReviewDecisionError("Untrusted source or file format")
    if not approved_by.strip() or len(note.strip()) < 10 or len(note) > 2000:
        raise ReviewDecisionError("Reviewer and a substantive note (10–2000 chars) are required")
    if get_approval(db, case_id):
        raise ReviewDecisionError("This case has already been approved or processed")
    now = utc_now()
    # BEGIN IMMEDIATE locks the local inbox for one decision; do not double-approve.
    try:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""
            INSERT INTO web_ingest_approvals
            (case_id, expected_sha256, approved_by, reviewer_note, state, approved_at_utc, updated_at_utc)
            VALUES (?, ?, ?, ?, 'approved', ?, ?)
        """, (case_id, case["sha256"], approved_by, note.strip(), now, now))
        db.execute("UPDATE review_cases SET review_status='reviewed', reviewer_note=? WHERE case_id=?",
                   (note.strip(), case_id))
        db.commit()
    except sqlite3.IntegrityError as exc:
        db.rollback()
        raise ReviewDecisionError("Approval already exists") from exc
    except Exception:
        db.rollback()
        raise
    return get_approval(db, case_id)


def list_approvals(db: sqlite3.Connection, state: str = "all", limit: int = 50) -> list[dict]:
    if state not in (*APPROVAL_STATES, "all") or not (1 <= limit <= 200):
        raise ReviewDecisionError("Invalid approval filter")
    if state == "all":
        rows = db.execute("SELECT * FROM web_ingest_approvals ORDER BY approved_at_utc DESC LIMIT ?", (limit,)).fetchall()
    else:
        rows = db.execute("SELECT * FROM web_ingest_approvals WHERE state=? ORDER BY approved_at_utc DESC LIMIT ?",
                          (state, limit)).fetchall()
    return [dict(r) for r in rows]


def claim_approved(db: sqlite3.Connection) -> dict | None:
    """Take one approved case. A crash leaves it 'processing', never auto-retries a risky action."""
    try:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("""
            SELECT a.case_id FROM web_ingest_approvals AS a
            JOIN review_cases AS c ON c.case_id=a.case_id
            WHERE a.state='approved' AND c.review_status='reviewed'
              AND c.detection_kind='new_unregistered'
            ORDER BY a.approved_at_utc, a.case_id LIMIT 1
        """).fetchone()
        if not row:
            db.commit()
            return None
        case_id = row[0]
        db.execute("""UPDATE web_ingest_approvals
                      SET state='processing', attempt_count=attempt_count+1, updated_at_utc=?
                      WHERE case_id=? AND state='approved'""", (utc_now(), case_id))
        db.commit()
        return {"case": get_case(db, case_id), "approval": get_approval(db, case_id)}
    except Exception:
        db.rollback()
        raise


def finish_approval(db: sqlite3.Connection, case_id: str, *, state: str,
                    document_id: str | None = None, outcome: str | None = None,
                    error: str | None = None) -> None:
    if state not in ("queued", "linked_existing", "failed", "blocked"):
        raise ReviewDecisionError("Invalid completion state")
    with db:
        result = db.execute("""
            UPDATE web_ingest_approvals SET state=?, document_id=?, outcome=?,
                   last_error=?, updated_at_utc=? WHERE case_id=? AND state='processing'
        """, (state, document_id, outcome, (error or "")[:300], utc_now(), case_id))
        if result.rowcount != 1:
            raise ReviewDecisionError("Cannot complete a case that is not processing")


def retry_failed(db: sqlite3.Connection, case_id: str) -> dict:
    """Requires explicit administrator action; never auto-resume an ambiguous crash."""
    if get_case(db, case_id) is None:
        raise ReviewDecisionError("Case not found")
    with db:
        result = db.execute("""
            UPDATE web_ingest_approvals SET state='approved', last_error=NULL, updated_at_utc=?
            WHERE case_id=? AND state='failed' AND attempt_count < 3
        """, (utc_now(), case_id))
        if result.rowcount != 1:
            raise ReviewDecisionError("Only failed cases with fewer than three attempts can be retried")
    return get_approval(db, case_id)
