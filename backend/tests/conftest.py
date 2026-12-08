import pytest


@pytest.fixture(autouse=True)
def _reset_llm_json_breaker():
    """The provider-JSON circuit breaker is process-global: isolate every test."""
    from services import rag_llm

    rag_llm._json_mode_paused_until = 0.0
    yield
    rag_llm._json_mode_paused_until = 0.0
