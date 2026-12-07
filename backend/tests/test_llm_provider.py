import json
from unittest.mock import patch

import pytest

from app.llm.providers import LLMRequest, OllamaConfig, OllamaProvider, ollama_schema
from app.retrieval.contracts import IntelligenceError
from tests.web_fakes import FakeResponse, FakeTransport


def request():
    return LLMRequest("System instructions", '{"untrusted_evidence": "Text"}', {"type": "object"})


def response(**changes):
    return FakeResponse(json.dumps({"message": {"role": "assistant", "content": '{"answer":"Text"}'},
                                   "done": True, "done_reason": "stop", **changes}).encode(),
                        headers={"Content-Type": "application/json"})


def test_ollama_local_request_contract_and_no_tools():
    transport = FakeTransport(response())
    provider = OllamaProvider(OllamaConfig(model="test-local", base_url="http://localhost:11434"), transport=transport)
    assert json.loads(provider.generate(request())) == {"answer": "Text"}
    destination = transport.destinations[0]
    assert destination.addresses == ("127.0.0.1",) and destination.url == "http://127.0.0.1:11434/api/chat"
    payload = json.loads(transport.requests[0]["body"])
    assert payload["stream"] is False and payload["think"] is False
    assert payload["model"] == "test-local" and payload["format"] == {"type": "object"}
    assert payload["options"]["temperature"] == 0 and "tools" not in payload
    assert payload["options"]["num_ctx"] == 8192
    assert [message["role"] for message in payload["messages"]] == ["system", "user"]


def test_ollama_context_window_can_be_reduced_explicitly():
    transport = FakeTransport(response())
    provider = OllamaProvider(OllamaConfig(model="test-local", context_tokens=4096), transport=transport)
    provider.generate(request())
    assert json.loads(transport.requests[0]["body"])["options"]["num_ctx"] == 4096


@pytest.mark.parametrize("url", ["https://ollama.com", "http://192.168.1.1:11434", "http://example.com", "file:///secret",
                                 "http://localhost.evil.example", "http://user:password@localhost:11434",
                                 "http://127.0.0.1:11434/path", "http://127.0.0.1:11434?next=remote", "http://127.0.0.1:0"])
def test_nonlocal_or_ambiguous_ollama_endpoints_rejected(url):
    with pytest.raises(ValueError):
        OllamaConfig(model="local", base_url=url)


@pytest.mark.parametrize("model", ["", "model-cloud", "model:cloud", "../ model", "bad\nmodel"])
def test_invalid_or_cloud_model_rejected(model):
    with pytest.raises(ValueError):
        OllamaConfig(model=model)


@pytest.mark.parametrize("status,code", [(302, "llm_unavailable"), (404, "llm_model_missing"), (500, "llm_unavailable")])
def test_error_status_no_redirects(status, code):
    transport = FakeTransport(FakeResponse(status=status, headers={"Location": "https://evil.example"}))
    with pytest.raises(IntelligenceError) as error:
        OllamaProvider(OllamaConfig(model="local"), transport=transport).generate(request())
    assert error.value.code == code and len(transport.destinations) == 1


@pytest.mark.parametrize("failure", [OSError("private details"), TimeoutError("private details")])
def test_network_failure_safe(failure):
    with pytest.raises(IntelligenceError) as error:
        OllamaProvider(OllamaConfig(model="local"), transport=FakeTransport(failure)).generate(request())
    assert error.value.code == "llm_unavailable" and "private" not in str(error.value)


@pytest.mark.parametrize("reply", [response(done=False), response(done_reason="length"), response(message={"role": "user", "content": "unsafe"}),
                                   response(message={"role": "assistant", "content": "", "tool_calls": ["bad"]}),
                                   FakeResponse(b"bad", headers={"Content-Type": "application/json"}),
                                   FakeResponse(b"<html>body</html>")])
def test_malformed_or_incomplete_ollama_response(reply):
    with pytest.raises(IntelligenceError) as error:
        OllamaProvider(OllamaConfig(model="local"), transport=FakeTransport(reply)).generate(request())
    assert error.value.code == "llm_invalid_response"


def test_ollama_response_and_request_size_bounds():
    reply = FakeResponse(b"unused", headers={"Content-Type": "application/json", "Content-Length": str(2 * 1024 * 1024)})
    with pytest.raises(IntelligenceError) as error:
        OllamaProvider(OllamaConfig(model="local"), transport=FakeTransport(reply)).generate(request())
    assert error.value.code == "llm_response_too_large" and reply.reads == 0
    with pytest.raises(IntelligenceError) as error:
        OllamaProvider(OllamaConfig(model="local")).generate(LLMRequest("x" * 140000, "", {}))
    assert error.value.code == "llm_input_limit"


def test_ollama_grammar_compatibility_keeps_full_application_validation():
    from app.retrieval.contracts import AnswerDraft
    full = AnswerDraft.model_json_schema()
    grammar = ollama_schema(full)
    assert "pattern" not in str(grammar) and "maxLength" not in str(grammar)
    assert "$defs" in grammar and "required" in grammar and grammar["additionalProperties"] is False
    assert "pattern" in str(full) and "maxLength" in str(full)
    with pytest.raises(ValueError):
        AnswerDraft.model_validate({"claims": [{"text": "Test", "evidence": [{"evidence_id": "evil", "quote": "short"}]}],
                                    "insufficient_evidence": False, "uncertainty": "Test"})
