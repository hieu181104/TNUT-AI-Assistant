from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from collections import Counter
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable

from services.tnut_web_audit import audit_one
from services.tnut_web_sync import (Candidate, SyncSummary, discover_candidates,
                                    MAX_PAGES, MAX_ARTICLES, MAX_FILES_PER_ARTICLE)

SOURCES = ('admission', 'main')
MAX_DOWNLOADS_PER_SOURCE = 8
DEFAULT_OUTPUT = Path(__file__).resolve().parents[1] / 'logs' / 'web_audit_ops'


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def candidate_key(c: Candidate) -> str:
    data = '\n'.join((c.article.source, c.article.url, c.attachment.url))
    return hashlib.sha256(data.encode('utf-8')).hexdigest()


def stable_unique(candidates: Iterable[Candidate]) -> list[Candidate]:
    out, seen = [], set()
    for item in candidates:
        key = candidate_key(item)
        if key not in seen:
            seen.add(key)
            out.append(item)
    return out


def scope_key(source: str, args: argparse.Namespace) -> str:
    return '|'.join(map(str, (source, args.max_pages, args.max_articles,
                              args.max_files_per_article)))


def rotating_batch(candidates: list[Candidate], count: int, saved: dict | None
                   ) -> tuple[list[Candidate], dict]:
    """At most one pass over each candidate. next_key survives most reorderings."""
    ordered = stable_unique(candidates)
    if not ordered:
        return [], {'next_key': None, 'offset': 0}
    keys = [candidate_key(c) for c in ordered]
    saved = saved if isinstance(saved, dict) else {}
    try:
        offset = int(saved.get('offset', 0))
    except (TypeError, ValueError):
        offset = 0
    offset %= len(ordered)
    next_key = saved.get('next_key')
    if isinstance(next_key, str) and next_key in keys:
        offset = keys.index(next_key)
    n = min(count, len(ordered))
    result = [ordered[(offset + i) % len(ordered)] for i in range(n)]
    next_offset = (offset + n) % len(ordered)
    return result, {'next_key': keys[next_offset], 'offset': next_offset}


@contextmanager
def exclusive_lock(lock_path: Path):
    """Non-blocking cross-process lock. Windows uses msvcrt, POSIX flock."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open('a+b') as f:
        if os.name == 'nt':
            import msvcrt
            f.seek(0, os.SEEK_END)
            if f.tell() == 0:
                f.write(b'0')
                f.flush()
            f.seek(0)
            try:
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise RuntimeError('Another Web audit run holds the lock') from exc
            try:
                yield
            finally:
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            try:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise RuntimeError('Another Web audit run holds the lock') from exc
            try:
                yield
            finally:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)


def load_state(path: Path) -> dict:
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data, dict) or not isinstance(data.get('scopes', {}), dict):
        raise ValueError('Invalid audit cursor state; refusing to reset it silently')
    return data.get('scopes', {})


def atomic_json(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f'.{os.getpid()}.tmp')
    try:
        tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding='utf-8')
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def append_log(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Only summary counters, no sensitive article titles/urls or document bodies.
    with path.open('a', encoding='utf-8') as fp:
        fp.write(json.dumps(payload, ensure_ascii=False, separators=(',', ':')) + '\n')


@dataclass
class SourceResult:
    source: str
    html_pages: int = 0
    discovered_articles: int = 0
    sensitive_skipped: int = 0
    candidates: int = 0
    attempted: int = 0
    outcomes: dict[str, int] = field(default_factory=dict)
    errors: int = 0
    skipped: int = 0


def evaluate_source(source: str, args: argparse.Namespace, cursors: dict,
                    auditor: Callable = audit_one, discover: Callable = discover_candidates,
                    sleeper: Callable = time.sleep) -> SourceResult:
    source_summary = SyncSummary(source)
    result = SourceResult(source)
    try:
        candidates = stable_unique(discover(source, args, source_summary))
    except Exception as exc:
        result.errors += 1
        print(f'SOURCE_ERROR [{source}] {type(exc).__name__}: {str(exc)[:140]}')
        return result
    result.html_pages = source_summary.html_pages
    result.discovered_articles = source_summary.discovered_articles
    result.sensitive_skipped = source_summary.sensitive_skipped
    result.candidates = len(candidates)
    result.errors = source_summary.error_count
    if not args.audit:
        print(f'PREVIEW [{source}] candidates={len(candidates)} (no file downloads or database access)')
        return result
    key = scope_key(source, args)
    selected, cursor = rotating_batch(candidates, args.max_downloads_per_source, cursors.get(key))
    outcome_counter = Counter()
    for i, c in enumerate(selected):
        if i:
            sleeper(1)
        result.attempted += 1
        try:
            inspected = auditor(c.article, c.attachment)
            status = inspected['status']
            # Do not accidentally print or log raw exception / personal data.
            outcome_counter[status] += 1
            doc = inspected.get('document_id', '-')
            digest = str(inspected.get('sha256', '-'))[:16]
            print(f'AUDIT [{source}] [{c.attachment.index}] {c.attachment.kind} '
                  f'{c.attachment.name[:70]} | {status} | SHA256={digest}... | document={doc}')
        except Exception as exc:
            result.errors += 1
            print(f'AUDIT_ERROR [{source}] {type(exc).__name__}: see worker/admin logs')
    result.outcomes = dict(outcome_counter)
    result.skipped = max(0, len(candidates) - len(selected))
    # Even failed files rotate so a single bad file cannot starve other files.
    # They will be retried on the next completed circuit.
    if selected:
        cursors[key] = cursor
    return result


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--source', choices=(*SOURCES, 'both'), default='both')
    p.add_argument('--max-pages', type=int, default=12)
    p.add_argument('--max-articles', type=int, default=8)
    p.add_argument('--max-files-per-article', type=int, default=3)
    p.add_argument('--max-downloads-per-source', type=int, default=2)
    p.add_argument('--audit', action='store_true', help='Opt in to READ-ONLY file downloads and DB lookup')
    p.add_argument('--output-dir', type=Path, default=DEFAULT_OUTPUT,
                   help='Local cursor and JSONL summaries only, not Postgres')
    return p


def validate(args: argparse.Namespace) -> None:
    for field_name, maximum in (
        ('max_pages', MAX_PAGES), ('max_articles', MAX_ARTICLES),
        ('max_files_per_article', MAX_FILES_PER_ARTICLE),
        ('max_downloads_per_source', MAX_DOWNLOADS_PER_SOURCE)
    ):
        val = getattr(args, field_name)
        if not isinstance(val, int) or not 1 <= val <= maximum:
            raise ValueError(f'--{field_name.replace("_", "-")} must be 1..{maximum}')


def run(argv=None, *, auditor: Callable = audit_one,
        discover: Callable = discover_candidates, sleeper: Callable = time.sleep) -> int:
    p = parser()
    args = p.parse_args(argv)
    try:
        validate(args)
    except ValueError as exc:
        p.error(str(exc))
    start = time.monotonic()
    output = args.output_dir.expanduser().resolve()
    sources = SOURCES if args.source == 'both' else (args.source,)
    record: dict = {
        'started_utc': utc_now(), 'mode': 'audit' if args.audit else 'preview',
        'sources': [], 'status': 'error', 'pid': os.getpid(),
    }
    try:
        with exclusive_lock(output / '.audit.lock'):
            state_path = output / 'rotation_state.json'
            cursors = load_state(state_path) if args.audit else {}
            for src in sources:
                result = evaluate_source(src, args, cursors, auditor, discover, sleeper)
                record['sources'].append(asdict(result))
                print('SUMMARY ' + json.dumps(asdict(result), ensure_ascii=False))
                # Commit progress of EACH source immediately; the next audit
                # won't keep restarting from the first source after a crash.
                if args.audit and result.attempted:
                    atomic_json(state_path, {'schema': 1, 'scopes': cursors})
            record['status'] = ('ok' if all(item['errors'] == 0 and item['html_pages'] > 0
                                           for item in record['sources']) else 'error')
            review_kinds = {'changed_requires_review', 'cross_source_requires_review',
                            'existing_bytes_require_review', 'new_unregistered',
                            'unregistered_existing', 'ambiguous_same_hash',
                            'historical_duplicate'}
            record['review_cases'] = sum(sum(v for k, v in item['outcomes'].items()
                                             if k in review_kinds) for item in record['sources'])
            record['finished_utc'] = utc_now()
            record['elapsed_seconds'] = round(time.monotonic() - start, 3)
            append_log(output / 'run_history.jsonl', record)
    except (RuntimeError, OSError, ValueError, json.JSONDecodeError) as exc:
        print(f'OPS_ERROR: {type(exc).__name__}: {str(exc)[:160]}', file=sys.stderr)
        return 2
    print('WEB_AUDIT_OPS ' + json.dumps({'status': record['status'],
                                      'mode': record['mode'], 'log': str(output / 'run_history.jsonl')},
                                     ensure_ascii=False))
    if record.get('review_cases'):
        print(f"REVIEW_REQUIRED: {record['review_cases']} candidate result(s); see audit output")
    print('READ_ONLY: No document/job/registry writes, no version queue or activation.')
    return 0 if record['status'] == 'ok' else 1


if __name__ == '__main__':
    raise SystemExit(run())
