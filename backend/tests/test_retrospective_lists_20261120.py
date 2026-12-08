"""No PostgreSQL or network needed. Retrospective safety + list presentation."""
from __future__ import annotations

import json
import sys
import types
from datetime import date
from types import SimpleNamespace
from uuid import uuid4

# pgvector is required in production; this stub only allows compiling SQL
# predicates in minimal CI environments that don't have the extension.
try:
    from pgvector.sqlalchemy import VECTOR  # noqa: F401
except ImportError:
    from sqlalchemy.types import UserDefinedType

    pg = types.ModuleType('pgvector')
    sa = types.ModuleType('pgvector.sqlalchemy')

    class VECTOR(UserDefinedType):
        cache_ok = True

        def __init__(self, dimensions):
            self.dimensions = dimensions

        def get_col_spec(self, **kw):
            return f'VECTOR({self.dimensions})'

    sa.VECTOR = VECTOR
    pg.sqlalchemy = sa
    sys.modules['pgvector'] = pg
    sys.modules['pgvector.sqlalchemy'] = sa

from sqlalchemy.dialects.postgresql import dialect
from services.rag_temporal import retrospective_window
from services.rag_history import (
    eligible_snapshot, valid_during_window, cohort_rule_matches)
from services.semantic_search import (
    SearchContext, _retired_publication_filters, _choose_list_rows, _scope_field_match,
)
from services.rag_llm import AnswerResult, annotate_list_count


def test_retrospective_year_requires_past_subject():
    today = date(2026, 11, 20)
    assert retrospective_window('Học phí năm học 2024-2025', '2024-2025', today) == (
        date(2024, 9, 1), date(2025, 8, 31))
    assert retrospective_window('Chỉ tiêu tuyển sinh năm 2025', None, today) == (
        date(2025, 1, 1), date(2025, 12, 31))
    assert retrospective_window('Học phí năm học 2026-2027', '2026-2027', today) is None
    assert retrospective_window('Quy định hiện hành?', None, today) is None
    assert retrospective_window('Văn bản cũ đã hết hiệu lực?', None, today) == (
        date(2000, 1, 1), today)


def test_retired_queries_exclude_withdrawals_and_unknown_jobs():
    sql = str(_retired_publication_filters().compile(
        dialect=dialect(), compile_kwargs={'literal_binds': True}))
    assert 'rag_lifecycle_events' in sql
    assert "'deactivate'" in sql
    assert "'success'" in sql
    assert 'document_processing_jobs' in sql
    assert 'document_chunks.processing_job_id' in sql
    assert 'documents.is_active IS false' in sql


def test_last_approved_snapshot_gates_old_scope_and_dates():
    approval = json.dumps({'scope_type': 'specific', 'rules': [
        {'academic_year': '2024-2025', 'cohort': 'K58', 'major_group': None}],
        'effective_from': '2024-10-01', 'effective_to': '2025-05-31'})
    ctx = SearchContext(academic_year='2024-2025', cohort='K58')
    assert eligible_snapshot(approval, ctx)
    assert valid_during_window(approval, date(2024, 9, 1), date(2025, 8, 31),
                               date(2026, 8, 1), None)  # mutable metadata ignored
    assert not valid_during_window(approval, date(2025, 9, 1), date(2026, 8, 31),
                                   None, None)
    assert not eligible_snapshot(approval, SearchContext(cohort='K62'))
    assert not valid_during_window('{bad json}', date(2024, 1, 1),
                                   date(2025, 1, 1), None, None)


def test_list_candidates_allow_several_sections_per_document():
    d1, d2 = uuid4(), uuid4()
    rows = [SimpleNamespace(document_id=d, chunk_id=uuid4())
            for d in [d1, d1, d1, d1, d1, d2, d2, d2]]
    got = _choose_list_rows(rows, 5)
    assert len(got) == 5
    assert sum(r.document_id == d1 for r in got) == 3
    assert sum(r.document_id == d2 for r in got) == 2


def test_list_count_is_displayed_count_not_unverified_total():
    result = AnswerResult('Danh sách:\n- Ngành A [1]\n- Ngành B [1]\n- Ngành C [2]',
                          'answered', (2, 1), 'model')
    annotated = annotate_list_count(result, listing=True)
    assert annotated.answer.startswith('Đã liệt kê 3 mục')
    assert 'chưa xác nhận là toàn bộ danh mục' in annotated.answer
    assert annotated.source_numbers == (2, 1)
    assert annotate_list_count(result, listing=False) == result
    assert annotate_list_count(AnswerResult('Không đủ nguồn', 'insufficient_context', (), None),
                               listing=True).answer == 'Không đủ nguồn'


def test_cohort_range_is_supported_by_sql_and_historical_snapshot():
    from models.entities import DocumentScope

    assert cohort_rule_matches('K61 trở về trước', 'K58')
    assert cohort_rule_matches('K61 trở về trước', 'K61')
    assert not cohort_rule_matches('K61 trở về trước', 'K62')
    assert cohort_rule_matches('K61 trở lên', 'K64')
    assert not cohort_rule_matches('K61 trở lên', 'K58')
    snapshot = json.dumps({'scope_type': 'specific', 'rules': [
        {'academic_year': '2025-2026', 'cohort': 'K61 trở về trước'}]})
    assert eligible_snapshot(snapshot, SearchContext(cohort='K58'))
    assert not eligible_snapshot(snapshot, SearchContext(cohort='K62'))
    sql = str(_scope_field_match(
        DocumentScope.cohort, 'K58', cohort=True).compile(
        dialect=dialect(), compile_kwargs={'literal_binds': True}))
    assert 'substring' in sql.lower() and '61' not in sql
    assert '58' in sql and 'trở' in sql
