"""Regression tests: complete answers must not be cut, cut-off JSON must be recovered."""
import json
from types import SimpleNamespace

import pytest

from services import rag_llm

LIST_ANSWER = (
    "Năm 2026, TNUT tuyển sinh các ngành sau [1]:\n"
    "- Công nghệ thông tin: 120 chỉ tiêu [1]\n"
    "- Kỹ thuật cơ khí: 90 chỉ tiêu [1]\n"
    "- Kỹ thuật điện: 80 chỉ tiêu [1]"
)


class Client:
    """Plays back a list of responses / exceptions, recording every request."""

    def __init__(self, *outcomes):
        self.outcomes, self.calls = list(outcomes), []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        self.calls.append(kwargs)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        content, finish = outcome
        return SimpleNamespace(usage=None, choices=[SimpleNamespace(
            finish_reason=finish, message=SimpleNamespace(content=content))])


class JsonFailure(Exception):
    status_code = 400

    def __init__(self, failed_generation=None):
        super().__init__("Error code: 400 - Failed to generate JSON. Please adjust your prompt.")
        self.body = {"error": {"code": "json_validate_failed", "failed_generation": failed_generation}} \
            if failed_generation else None


def j(answer, nums=(1,), status="answered"):
    return json.dumps({"answer_status": status, "answer": answer, "source_numbers": list(nums)},
                      ensure_ascii=False)


def hits(n=1):
    return [SimpleNamespace(
        document_title="Ngành và chỉ tiêu tuyển sinh năm 2026", document_number=None, version_no=1,
        page_number=1, section_reference=None, content="Công nghệ thông tin 120. " * 20,
        scope_description=None, effective_from=None, effective_to=None) for _ in range(n)]


def run(monkeypatch, client, question="Các ngành tuyển sinh năm 2026", mode="true"):
    monkeypatch.setattr(rag_llm, "llm_configuration", lambda: ("k", "qwen/qwen3.8-27b", "https://api.groq.com/openai/v1"))
    monkeypatch.setattr(rag_llm, "_cached_client", lambda *_: client)
    monkeypatch.setenv("LLM_JSON_MODE", mode)   # "true" = strict schema, "auto" = plain JSON
    return rag_llm.generate_answer(question, hits(), [], {})


def test_complete_bullet_list_is_not_shortened(monkeypatch):
    """The reported bug: a finished list (no final period) was cut to its first sentence."""
    result = run(monkeypatch, Client((j(LIST_ANSWER), "stop")))
    assert "Kỹ thuật điện: 80 chỉ tiêu" in result.answer
    assert "rút gọn" not in result.answer and "chưa hiển thị hết" not in result.answer
    assert result.source_numbers == (1,)


def test_length_cut_drops_only_the_unfinished_last_line(monkeypatch):
    cut = LIST_ANSWER + "\n- Kỹ thuật ô tô: 7"          # cut in the middle of a number
    result = run(monkeypatch, Client((j(cut), "length")))
    assert "Kỹ thuật điện: 80 chỉ tiêu" in result.answer
    assert "Kỹ thuật ô tô" not in result.answer
    assert "chưa hiển thị hết" in result.answer
    assert result.answer_status == "answered" and result.source_numbers == (1,)


def test_cut_off_json_is_recovered_instead_of_502(monkeypatch):
    raw = '{"answer_status":"answered","answer":"' + LIST_ANSWER.replace("\n", "\\n") + '\\n- Kỹ thuật ô'
    result = run(monkeypatch, Client((raw, "length")))
    assert "Kỹ thuật điện: 80 chỉ tiêu" in result.answer
    assert "Kỹ thuật ô" not in result.answer
    assert result.source_numbers == (1,)


def test_400_failed_generation_is_recovered_without_second_call(monkeypatch):
    raw = '{"answer_status":"answered","answer":"' + LIST_ANSWER.replace("\n", "\\n") + '\\n- Kỹ thuật ô'
    client = Client(JsonFailure(raw))
    result = run(monkeypatch, client)
    assert len(client.calls) == 1
    assert "Kỹ thuật cơ khí: 90 chỉ tiêu" in result.answer
    assert result.answer_status == "answered"


def test_400_with_raw_newlines_and_quotes_is_recovered(monkeypatch):
    raw = '{"answer_status":"answered","answer":"Ngành "Công nghệ"\n- A [1]","source_numbers":[1]}'
    client = Client(JsonFailure(raw))
    result = run(monkeypatch, client)
    assert len(client.calls) == 1
    assert 'Ngành "Công nghệ"' in result.answer


def test_400_without_failed_generation_retries_once_in_plain_mode(monkeypatch):
    client = Client(JsonFailure(), (j(LIST_ANSWER), "stop"))
    result = run(monkeypatch, client)
    assert len(client.calls) == 2
    assert "response_format" in client.calls[0] and "response_format" not in client.calls[1]
    assert "Kỹ thuật điện" in result.answer


def test_recovery_still_rejects_fabricated_citations(monkeypatch):
    raw = '{"answer_status":"answered","answer":"Thông tin [3]","source_numbers":[3]}'
    client = Client(JsonFailure(raw), JsonFailure())
    with pytest.raises(JsonFailure):
        run(monkeypatch, client)


def test_sentence_ending_with_a_year_is_a_safe_cut():
    text = "Tuyển sinh năm 2026. Kỹ thuật điện: chỉ"
    assert rag_llm._last_safe_cut(text) == len("Tuyển sinh năm 2026.")
    # list numbering and decimals are not sentence ends
    assert rag_llm._last_safe_cut("1. Ngành A\n2. Ngành B") == len("1. Ngành A")
    assert rag_llm._last_safe_cut("Điểm 2.5 trở lên là") is None


def test_list_questions_get_more_output_and_context(monkeypatch):
    client = Client((j("Ngành A [1]."), "stop"), (j("Học phí [1]."), "stop"))
    monkeypatch.delenv("LLM_MAX_TOKENS", raising=False)
    monkeypatch.delenv("LLM_LIST_MAX_TOKENS", raising=False)
    monkeypatch.delenv("LLM_GROQ_OUTPUT_CAP", raising=False)
    run(monkeypatch, client, "Các ngành tuyển sinh năm 2026")
    run(monkeypatch, client, "Học phí là bao nhiêu")
    assert client.calls[0]["max_tokens"] == 1600
    assert client.calls[1]["max_tokens"] == 1000
    assert rag_llm.is_list_question("Danh sách ngành và chỉ tiêu")
    assert not rag_llm.is_list_question("Học phí là bao nhiêu")


class SchemaMismatch(Exception):
    """The exact message Groq returned when the model produced an empty string."""
    status_code = 400

    def __init__(self):
        super().__init__("Error code: 400 - Generated JSON does not match the expected schema. "
                         "Please adjust your prompt. See 'failed_generation' for more details. "
                         "Error: jsonschema: '' does not validate with /required: missing properties: "
                         "'answer_status', 'answer', 'source_numbers'")
        self.body = {"error": {"code": "json_validate_failed", "failed_generation": ""}}


def test_empty_generation_400_falls_back_to_plain_mode(monkeypatch):
    """Reported log: 400 'does not match the expected schema', failed_generation == ''."""
    client = Client(SchemaMismatch(), (j(LIST_ANSWER), "stop"))
    result = run(monkeypatch, client)
    assert len(client.calls) == 2
    assert "response_format" in client.calls[0] and "response_format" not in client.calls[1]
    assert "Kỹ thuật điện: 80 chỉ tiêu" in result.answer


def test_after_failure_next_questions_skip_strict_mode(monkeypatch):
    client = Client(SchemaMismatch(), (j(LIST_ANSWER), "stop"), (j("Có 4 phương thức [1]."), "stop"))
    run(monkeypatch, client)
    run(monkeypatch, client, "Phương thức xét tuyển?")
    assert len(client.calls) == 3          # no wasted strict attempt on the 2nd question
    assert "response_format" not in client.calls[2]


def test_plain_mode_reply_with_think_block_is_parsed(monkeypatch):
    raw = "<think>\nsuy nghĩ {nháp}\n</think>\n" + j(LIST_ANSWER)
    client = Client(SchemaMismatch(), (raw, "stop"))
    result = run(monkeypatch, client)
    assert "Kỹ thuật điện: 80 chỉ tiêu" in result.answer


def test_empty_content_raises_clear_error(monkeypatch):
    client = Client(("", "stop"))
    with pytest.raises(rag_llm.LLMResponseError):
        run(monkeypatch, client)


def test_default_auto_mode_on_groq_is_plain_json_with_reasoning_off(monkeypatch):
    """Probe result: strict schema was flaky, plain + reasoning_effort=none worked."""
    client = Client((j(LIST_ANSWER), "stop"))
    result = run(monkeypatch, client, mode="auto")
    assert "response_format" not in client.calls[0]
    assert client.calls[0]["reasoning_effort"] == "none"
    assert "Kỹ thuật điện: 80 chỉ tiêu" in result.answer


def test_pretty_printed_plain_json_reply_is_parsed(monkeypatch):
    raw = '{\n  "answer_status": "answered",\n  "answer": "Có 4 phương thức [1].",\n  "source_numbers": [\n    1\n  ]\n}'
    result = run(monkeypatch, Client((raw, "stop")), mode="auto")
    assert result.answer == "Có 4 phương thức [1]." and result.source_numbers == (1,)
