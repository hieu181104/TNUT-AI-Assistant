"""Regression tests: applicability year vs publication-time, JSON error retry."""
from datetime import date
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects.postgresql import dialect

# Offline CI may lack pgvector; production still requires the real extension.
import sys
import types
try:
    from pgvector.sqlalchemy import VECTOR
except ImportError:
    from sqlalchemy.types import UserDefinedType
    vector_mod=types.ModuleType('pgvector')
    vector_sql=types.ModuleType('pgvector.sqlalchemy')
    class VECTOR(UserDefinedType):
        cache_ok=True
        def __init__(self, dim): self.dim=dim
        def get_col_spec(self, **kw): return f'VECTOR({self.dim})'
    vector_sql.VECTOR=VECTOR
    vector_mod.sqlalchemy=vector_sql
    sys.modules['pgvector']=vector_mod
    sys.modules['pgvector.sqlalchemy']=vector_sql

from services.rag_temporal import extract_academic_year, infer_historical_date
from services.rag_history import eligible_snapshot
from services.semantic_search import SearchContext, _academic_year_interval, _eligibility_filters, _prefer_academic_year
from services import rag_llm


def test_academic_year_does_not_force_as_of():
    today = date(2026, 11, 17)
    question = 'Mức học phí cho năm học 2025-2026 hệ đại học là bao nhiêu?'
    assert extract_academic_year(question) == '2025-2026'
    assert extract_academic_year('Học phí năm học 2025–2026?') == '2025-2026'
    assert infer_historical_date(question, today) is None
    assert infer_historical_date('Quyết định ban hành ngày 23/06/2026', today) is None
    assert infer_historical_date('Tra cứu lịch sử tại ngày 2025-09-01', today) == date(2025, 9, 1)
    assert infer_historical_date('Tính đến ngày 01/09/2025 tài liệu nào đã công bố?', today) == date(2025, 9, 1)
    assert infer_historical_date('Học phí năm 2025?', today) is None


def test_academic_year_current_publication_effective_window():
    assert _academic_year_interval('2025-2026') == (date(2025, 9, 1), date(2026, 8, 31))
    assert _academic_year_interval('2025-2027') is None
    conditions = _eligibility_filters(SearchContext(academic_year='2025-2026'))
    compiled = '\n'.join(str(c.compile(dialect=dialect(), compile_kwargs={'literal_binds': True})) for c in conditions)
    assert '2025-09-01' in compiled and '2026-08-31' in compiled
    assert 'documents.is_active' in compiled and 'document_chunks.is_active' in compiled
    assert 'rag_lifecycle_events' not in compiled


def test_exact_academic_year_title_gets_small_priority_not_hard_filter():
    other=SimpleNamespace(document_title='Học phí 2026-2027', distance=0.32)
    wanted=SimpleNamespace(document_title='Học phí năm học 2025-2026', distance=0.35)
    worse=SimpleNamespace(document_title='Học phí năm học 2025-2026', distance=0.70)
    ranked=_prefer_academic_year([other, wanted, worse], SearchContext(academic_year='2025-2026'))
    assert ranked == [wanted, other, worse]
    assert _prefer_academic_year([other, wanted], SearchContext()) == [other, wanted]


def test_partial_scope_can_enumerate_cohorts():
    import json
    snapshot = json.dumps({'scope_type': 'specific', 'rules': [
        {'academic_year':'2025-2026', 'cohort':'K61', 'major_group':'technical'}]})
    assert eligible_snapshot(snapshot, SearchContext(academic_year='2025-2026'))
    assert eligible_snapshot(snapshot, SearchContext(academic_year='2025-2026', cohort='K61'))
    assert not eligible_snapshot(snapshot, SearchContext(academic_year='2025-2026', cohort='K62'))
    assert not eligible_snapshot(snapshot, SearchContext(academic_year='2024-2025'))


class ProviderError(Exception):
    status_code = 400


class FakeLLM:
    def __init__(self, first_error: str, answer: str):
        self.calls = []
        self.first_error = first_error
        self.answer = answer
        self.chat = SimpleNamespace(completions=self)

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if len(self.calls) == 1:
            raise ProviderError(self.first_error)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=self.answer))])


def hit():
    return SimpleNamespace(document_title='Học phí 2025-2026', document_number=None,
        version_no=1, page_number=1, section_reference=None, content='Học phí kỹ thuật: 100 đồng.',
        scope_description='general', effective_from=None, effective_to=None)


def test_llm_does_not_retry_unrelated_http_400(monkeypatch):
    client=FakeLLM('Bad Request: unknown model name', '')
    monkeypatch.setenv('LLM_JSON_MODE','true')
    monkeypatch.setattr(rag_llm,'llm_configuration',lambda:('test-key','test-model',None))
    monkeypatch.setattr(rag_llm,'_cached_client',lambda *_:client)
    with pytest.raises(ProviderError):
        rag_llm.generate_answer('Học phí?', [hit()], [], {})
    assert len(client.calls)==1
