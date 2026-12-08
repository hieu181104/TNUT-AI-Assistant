"""Immutable UTF-8 evidence for HTML-only review cases (same trusted SQLite inbox).

The content is captured at audit time, before a human approves its SHA-256.
No live re-download is used for a case with a stored snapshot. This table is
additive and does not alter the existing approvals/review records.
"""
from __future__ import annotations

import hashlib
import sqlite3
from datetime import datetime, timezone

MAX_HTML_BYTES = 800_000


def create_snapshot_table(db: sqlite3.Connection) -> None:
    db.execute("""CREATE TABLE IF NOT EXISTS web_html_snapshots (
        case_id TEXT PRIMARY KEY REFERENCES review_cases(case_id) ON DELETE RESTRICT,
        sha256 TEXT NOT NULL,
        content BLOB NOT NULL,
        captured_at_utc TEXT NOT NULL
    )""")


def store_snapshot(db: sqlite3.Connection, case_id: str, data: bytes) -> bool:
    create_snapshot_table(db)
    if not isinstance(data, bytes) or not (120 <= len(data) <= MAX_HTML_BYTES):
        raise ValueError('HTML evidence size is invalid')
    sha = hashlib.sha256(data).hexdigest()
    row = db.execute("SELECT sha256, file_kind, article_url, attachment_url "
                     "FROM review_cases WHERE case_id=?", (case_id,)).fetchone()
    if (not row or row['sha256'] != sha or row['file_kind'] != 'html'
            or row['article_url'] != row['attachment_url']):
        raise ValueError('HTML evidence does not match its review case')
    previous = db.execute('SELECT sha256, content FROM web_html_snapshots WHERE case_id=?',
                          (case_id,)).fetchone()
    if previous:
        if previous['sha256'] != sha or previous['content'] != data:
            raise ValueError('Immutable HTML snapshot conflict')
        return False
    with db:
        db.execute('INSERT INTO web_html_snapshots '
                   '(case_id, sha256, content, captured_at_utc) VALUES (?,?,?,?)',
                   (case_id, sha, data, datetime.now(timezone.utc).isoformat()))
    return True


def load_snapshot(db: sqlite3.Connection, case_id: str) -> bytes | None:
    create_snapshot_table(db)
    row = db.execute('SELECT sha256, content FROM web_html_snapshots WHERE case_id=?',
                     (case_id,)).fetchone()
    if not row:
        return None  # Legacy case: do not silently invent missing evidence.
    data = bytes(row['content'])
    case = db.execute('SELECT sha256 FROM review_cases WHERE case_id=?', (case_id,)).fetchone()
    if (not case or not (120 <= len(data) <= MAX_HTML_BYTES)
            or row['sha256'] != case['sha256']
            or hashlib.sha256(data).hexdigest() != row['sha256']):
        raise ValueError('Stored HTML snapshot fails integrity verification')
    return data
