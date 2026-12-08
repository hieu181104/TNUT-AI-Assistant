from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Callable

from services import tnut_web_audit_ops as baseline
from services.tnut_web_audit import audit_one
from services.tnut_web_sync import discover_candidates
from services.tnut_web_review_queue import (
    REVIEW_KINDS, case_counts, connect, resolve_if_unchanged, upsert_case,
)


def run(argv=None, *, auditor: Callable = audit_one,
        discover: Callable = discover_candidates, sleeper: Callable = time.sleep) -> int:
    args = baseline.parser().parse_args(argv)
    if not args.audit:
        # Preserve v3e preview, which performs no downloads and no PG lookup.
        return baseline.run(argv, auditor=auditor, discover=discover, sleeper=sleeper)
    db_path = args.output_dir.expanduser().resolve() / 'review_inbox.sqlite3'
    counts = {'new': 0, 'seen_again': 0, 'resolved': 0}
    try:
        # Verify the local inbox is writable before spending time on website downloads.
        with connect(db_path):
            pass
    except Exception as exc:
        print(f'INBOX_INIT_ERROR: {type(exc).__name__}: {str(exc)[:130]}', file=sys.stderr)
        return 2

    def recorded_auditor(article, attachment):
        decision = auditor(article, attachment)
        status = decision.get('status')
        if status in REVIEW_KINDS:
            with connect(db_path) as db:
                _, created = upsert_case(db, article=article, attachment=attachment, audit=decision)
            counts['new' if created else 'seen_again'] += 1
        elif status == 'unchanged':
            with connect(db_path) as db:
                counts['resolved'] += resolve_if_unchanged(
                    db, article=article, attachment=attachment, audit=decision)
        return decision

    rc = baseline.run(argv, auditor=recorded_auditor, discover=discover, sleeper=sleeper)
    try:
        with connect(db_path) as db:
            total = case_counts(db)
        report = {'status': 'ok' if rc == 0 else 'error',
                  'new': counts['new'], 'seen_again': counts['seen_again'],
                  'auto_resolved': counts['resolved'], 'pending_total': total['pending'],
                  'inbox': str(db_path)}
        print('REVIEW_INBOX ' + json.dumps(report, ensure_ascii=False))
    except Exception as exc:
        print(f'INBOX_REPORT_ERROR: {type(exc).__name__}: {str(exc)[:120]}', file=sys.stderr)
        return 2
    print('READ_ONLY_POSTGRES: audit may write LOCAL SQLite review records only')
    return rc


if __name__ == '__main__':
    raise SystemExit(run())
