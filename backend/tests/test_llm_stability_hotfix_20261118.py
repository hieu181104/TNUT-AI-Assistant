"""Offline tests. No live Groq/DB access or API credentials required."""
import json
from types import SimpleNamespace

import pytest

from services import rag_llm


class FakeClient:
    def __init__(self, output=None, error=None):
        self.calls = []
        self.output = output or '{"answer_status":"answered","answer":"Học phí như văn bản [1]","source_numbers":[1]}'
        self.error = error
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=self.output))],
                               usage=SimpleNamespace(prompt_tokens=1234, completion_tokens=100))


def hit(n, length=1800):
    return SimpleNamespace(
        document_title=f"Quy định học phí {n} năm học 2025-2026", document_number=None,
        version_no=1, page_number=n, section_reference=None, content="Mức thu "+("tiền học phí và điều kiện áp dụng "*100),
        scope_description="Áp dụng chung", effective_from=None, effective_to=None,
    )


def configure(monkeypatch, client, *, mode="true", model="qwen/qwen3.8-27b", base_url="https://api.groq.com/openai/v1"):
    monkeypatch.setattr(rag_llm, 'llm_configuration', lambda: ('fake-not-a-secret', model, base_url))
    monkeypatch.setattr(rag_llm, '_cached_client', lambda *_: client)
    monkeypatch.setenv('LLM_JSON_MODE', mode)
    monkeypatch.setenv('LLM_RAG_CONTEXT_CHARS', '4200')
    monkeypatch.setenv('LLM_MAX_TOKENS', '1100')


def test_groq_qwen_one_strict_schema_call(monkeypatch):
    client = FakeClient()
    configure(monkeypatch, client)
    result = rag_llm.generate_answer('học phí 2025-2026', [hit(i) for i in range(5)], [('user', 'Hỏi')] * 5, {'academic_year': '2025-2026'})
    assert result.answer_status == 'answered'
    assert result.source_numbers == (1,)
    assert len(client.calls) == 1
    args = client.calls[0]
    assert args['response_format']['type'] == 'json_schema'
    assert args['response_format']['json_schema']['strict'] is True
    assert args['reasoning_effort'] == 'none'
    assert args['max_tokens'] == 1100
    payload = json.loads(args['messages'][1]['content'])
    assert len(payload['retrieved_sources']) == 5
    assert sum(len(x['content']) for x in payload['retrieved_sources']) < 4500
    assert len(payload['prior_turns_for_reference_only']) <= 2


def test_bad_json_generation_400_retries_once_without_response_format(monkeypatch):
    class BadJson(Exception):
        status_code = 400
    client = FakeClient(error=BadJson('Failed to generate JSON'))
    configure(monkeypatch, client)
    with pytest.raises(BadJson):
        rag_llm.generate_answer('học phí', [hit(1)], [], {})
    # One schema call + ONE plain retry; never an unbounded retry loop.
    assert len(client.calls) == 2
    assert 'response_format' in client.calls[0]
    assert 'response_format' not in client.calls[1]


def test_false_mode_keeps_prompt_json_with_no_provider_format(monkeypatch):
    client = FakeClient()
    configure(monkeypatch, client, mode='false')
    result = rag_llm.generate_answer('mức học phí', [hit(1)], [], {})
    assert result.answer_status == 'answered'
    assert 'response_format' not in client.calls[0]


def test_non_groq_forced_json_remains_compatible(monkeypatch):
    client = FakeClient()
    configure(monkeypatch, client, model='another-model', base_url='https://api.example.org/v1')
    rag_llm.generate_answer('mức học phí', [hit(1)], [], {})
    assert client.calls[0]['response_format'] == {'type': 'json_object'}
    assert 'reasoning_effort' not in client.calls[0]


def test_invalid_source_numbers_still_rejected(monkeypatch):
    client = FakeClient(output='{"answer_status":"answered","answer":"Trả lời [2]","source_numbers":[2]}')
    configure(monkeypatch, client)
    with pytest.raises(rag_llm.LLMResponseError):
        rag_llm.generate_answer('mức học phí', [hit(1)], [], {})


def test_no_hits_does_not_call_provider(monkeypatch):
    client = FakeClient()
    configure(monkeypatch, client)
    result = rag_llm.generate_answer('mức học phí', [], [], {})
    assert result.answer_status == 'insufficient_context'
    assert len(client.calls) == 0


def test_source_budget_lower_bound():
    limits = rag_llm._source_limits(5, 4200)
    assert len(limits) == 5
    assert sum(limits) <= 4200
    assert all(x > 0 for x in limits)


def test_groq_host_must_be_exact():
    assert rag_llm._is_groq_qwen('qwen/qwen3.8-27b', 'https://api.groq.com/openai/v1')
    assert not rag_llm._is_groq_qwen('qwen/qwen3.8-27b', 'https://api.groq.com.evil.test/v1')


def test_citation_remap_is_validated():
    result=rag_llm.parse_response('{"answer_status":"answered","answer":"A [2] B [1]","source_numbers":[2,1]}',3,'qwen/qwen3.8-27b')
    assert result.source_numbers == (2,1)
    assert result.answer == 'A [1] B [2]'
