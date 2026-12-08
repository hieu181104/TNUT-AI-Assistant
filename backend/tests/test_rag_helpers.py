from dataclasses import dataclass

import pytest

from services.chat_security import issue_token, verify_token
from services.rag_llm import LLMResponseError, parse_response, generate_answer, NO_CONTEXT_ANSWER


def test_issued_token_verifies_but_other_token_fails():
    token, digest = issue_token()
    assert verify_token(token, digest)
    assert not verify_token(token + "x", digest)
    assert token != digest


def test_llm_references_only_real_sources():
    raw = '{"answer_status":"answered","answer":"Theo nguồn [1].","source_numbers":[1]}'
    out = parse_response(raw, 1, "test-model")
    assert out.source_numbers == (1,)
    assert out.answer_status == "answered"


@pytest.mark.parametrize("raw", [
    '{"answer_status":"answered","answer":"x","source_numbers":[2]}',
    '{"answer_status":"answered","answer":"x","source_numbers":[]}',
    'not json',
])
def test_invalid_references_rejected(raw):
    with pytest.raises(LLMResponseError):
        parse_response(raw, 1, "test-model")


def test_empty_retrieval_has_no_model_call():
    result = generate_answer("Question", [], [], {})
    assert result.answer == NO_CONTEXT_ANSWER
    assert result.answer_status == "insufficient_context"
    assert result.source_numbers == ()
