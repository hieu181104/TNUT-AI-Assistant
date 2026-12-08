"""Publication-time evidence for temporal RAG.

Only versions that had a recorded active publication at the requested date
can be retrieved. Never infer history from a current `is_active` flag.
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import select
from models.entities import DocumentScope, RagLifecycleEvent

VN_TZ = timezone(timedelta(hours=7))
ACTIVE_ACTIONS = frozenset({'activate', 'publish'})


def end_of_day_utc(day: date) -> datetime:
    # Bound is exclusive. PostgreSQL timestamptz comparisons are unambiguous.
    return datetime.combine(day + timedelta(days=1), time.min, VN_TZ).astimezone(timezone.utc)


def write_event(db, doc, action: str, *, actor=None) -> None:
    if action not in ('activate', 'publish', 'deactivate', 'withdraw'):
        raise ValueError('Unrecognized RAG lifecycle event')
    scopes = db.scalars(select(DocumentScope).where(DocumentScope.document_id == doc.id)).all()
    snapshot = {'scope_type': doc.scope_type,
                'effective_from': doc.effective_from.isoformat() if doc.effective_from else None,
                'effective_to': doc.effective_to.isoformat() if doc.effective_to else None,
                'rules': [
        {'academic_year': s.academic_year, 'cohort': s.cohort,
         'major_group': s.major_group, 'description': s.description}
        for s in scopes]}
    db.add(RagLifecycleEvent(document_id=doc.id, action=action,
                             scope_snapshot=json.dumps(snapshot, ensure_ascii=False), actor_id=actor))


def cohort_rule_matches(rule: str, chosen: str) -> bool:
    """Support explicit K61-and-earlier / K61-and-later cohort rules.

    Unknown free-form cohort notation is treated as exact-match-only; never
    guess a range from arbitrary text.
    """
    a, b = rule.strip().casefold(), chosen.strip().casefold()
    if a == b:
        return True
    actual = re.fullmatch(r'k\s*(\d{2,3})', b)
    if not actual:
        return False
    earlier = re.fullmatch(r'k\s*(\d{2,3})\s*(?:trở\s+về\s+trước|đổ\s+về\s+trước)', a)
    if earlier:
        return int(actual[1]) <= int(earlier[1])
    later = re.fullmatch(r'k\s*(\d{2,3})\s*trở\s+lên', a)
    return bool(later and int(actual[1]) >= int(later[1]))


def eligible_snapshot(snapshot_text: str | None, context) -> bool:
    """Missing historical scope => do not claim applicability to a specific student."""
    if not snapshot_text:
        return not any((context.academic_year, context.cohort, context.major_group))
    try:
        scope = json.loads(snapshot_text)
    except (ValueError, TypeError):
        return False
    if scope.get('scope_type') == 'general':
        return True
    if scope.get('scope_type') != 'specific':
        return False
    rules = scope.get('rules') or []
    if not rules:
        # Legacy Web publication audit recorded scope_type, but not its exact rules.
        return not any((context.academic_year, context.cohort, context.major_group))
    def rule_matches(rule):
        for key in ('academic_year', 'cohort', 'major_group'):
            selected = (rule.get(key) or '').strip().casefold()
            chosen = (getattr(context, key) or '').strip().casefold()
            if selected and chosen and (
                not cohort_rule_matches(selected, chosen) if key == 'cohort'
                else selected != chosen
            ):
                return False
            # Missing cohort/major is intentionally an open dimension: the
            # assistant may summarize all matching groups, but cannot claim
            # that a cohort-specific amount applies to every student.
        return True
    # Broad requests can describe all groups, but never pretend one group is universal.
    return not any((context.academic_year, context.cohort, context.major_group)) or any(map(rule_matches, rules))


def scope_label(snapshot_text: str | None) -> str:
    if not snapshot_text:
        return 'Phạm vi lịch sử chưa được lưu đầy đủ; cần đối chiếu văn bản gốc'
    try:
        scope = json.loads(snapshot_text)
    except (ValueError, TypeError):
        return 'Chưa rõ phạm vi'
    if scope.get('scope_type') == 'general':
        return 'Áp dụng chung'
    rules = scope.get('rules') or []
    if not rules:
        return 'Specific: thiếu dữ liệu quy tắc lịch sử'
    return '; '.join(', '.join(f'{k}={v}' for k,v in r.items() if k in ('academic_year','cohort','major_group') and v) for r in rules)[:500]


def valid_on_date(snapshot_text: str | None, day: date, current_from: date | None,
                  current_to: date | None) -> bool:
    """Prefer approved event-time effective dates to mutable current metadata."""
    start, finish = current_from, current_to  # Legacy publication lacked date snapshots.
    if snapshot_text:
        try:
            record = json.loads(snapshot_text)
            if 'effective_from' in record:
                start = date.fromisoformat(record['effective_from']) if record['effective_from'] else None
            if 'effective_to' in record:
                finish = date.fromisoformat(record['effective_to']) if record['effective_to'] else None
        except (ValueError, TypeError, AttributeError):
            return False
    return (start is None or start <= day) and (finish is None or finish >= day)


def valid_during_window(snapshot_text: str | None, start: date, end: date,
                        current_from: date | None, current_to: date | None) -> bool:
    """Retrospective topic, not an as-of publication snapshot.

    Use the approved publication-time validity metadata when available.
    A policy qualifies when its effective interval overlaps the topic period.
    """
    if start > end:
        return False
    begin, finish = current_from, current_to
    if snapshot_text:
        try:
            record = json.loads(snapshot_text)
            if not isinstance(record, dict):
                return False
            if 'effective_from' in record:
                begin = date.fromisoformat(record['effective_from']) if record['effective_from'] else None
            if 'effective_to' in record:
                finish = date.fromisoformat(record['effective_to']) if record['effective_to'] else None
        except (TypeError, ValueError, AttributeError):
            return False
    return (begin is None or begin <= end) and (finish is None or finish >= start)
