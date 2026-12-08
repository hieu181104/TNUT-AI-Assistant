from __future__ import annotations

from datetime import datetime, timedelta, timezone
import sqlite3

# Both tables are created by the existing approval services before this runs.
_ACTIVITY_SQL = """
    SELECT 'ingest' AS approval_kind, a.case_id, a.state, a.document_id,
           a.approved_at_utc, a.updated_at_utc, a.attempt_count, a.last_error,
           c.file_name, c.file_kind, c.source, c.detection_kind,
           c.article_url, c.attachment_url
    FROM web_ingest_approvals a
    JOIN review_cases c ON c.case_id=a.case_id
    UNION ALL
    SELECT 'version' AS approval_kind, a.case_id, a.state, a.document_id,
           a.approved_at_utc, a.updated_at_utc, a.attempt_count, a.last_error,
           c.file_name, c.file_kind, c.source, c.detection_kind,
           c.article_url, c.attachment_url
    FROM web_version_approvals a
    JOIN review_cases c ON c.case_id=a.case_id
"""


def list_activity_rows(conn: sqlite3.Connection, *, hours: int = 24,
                       offset: int = 0, limit: int = 30,
                       kind: str = 'all', now: datetime | None = None) -> tuple[int, list[dict]]:
    if not 1 <= hours <= 24 * 365:
        raise ValueError('hours must be between 1 and 8760')
    if offset < 0 or not 1 <= limit <= 100:
        raise ValueError('Invalid pagination')
    if kind not in ('all', 'ingest', 'version'):
        raise ValueError('Invalid approval kind')
    timestamp = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    cutoff = (timestamp - timedelta(hours=hours)).isoformat(timespec='seconds')
    where = 'approved_at_utc >= ?'
    params: list[object] = [cutoff]
    if kind != 'all':
        where += ' AND approval_kind = ?'
        params.append(kind)
    query = f'SELECT * FROM ({_ACTIVITY_SQL}) AS activity WHERE {where}'
    total = int(conn.execute(f'SELECT COUNT(*) FROM ({query})', params).fetchone()[0])
    rows = conn.execute(
        f'{query} ORDER BY approved_at_utc DESC, case_id DESC LIMIT ? OFFSET ?',
        (*params, limit, offset),
    ).fetchall()
    return total, [dict(row) for row in rows]
