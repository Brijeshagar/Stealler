import asyncio
import socket
from collections.abc import Callable, Iterator
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient as ASGIClient

from app.api.config import ApiSettings
from app.api.main import create_app
from app.retrieval.answering import AnswerService
from app.retrieval.contracts import AnswerResult, IdeaRankingResult, RetrievalQuery
from app.retrieval.ranking import IdeaRankingPipeline
from app.retrieval.runtime import IntelligenceRuntimeConfig
from app.retrieval.semantic import SemanticRetriever
from tests.intelligence_fakes import FakeEmbedding, FakeLLM, INTERPRETATION, add_document, answer_from_evidence
from tests.test_idea_evaluation import evaluate_ideas
from tests.test_idea_generation import diverse_ideas


@pytest.fixture
def network_guard_setup() -> Iterator[asyncio.SelectorEventLoop]:
    # Windows implements socketpair() with a loopback connect. Prepare only the
    # loop's wakeup pipe before the guard; all lifespan/request code stays guarded.
    # SelectorEventLoop can move to TestClient's thread without Proactor's
    # main-thread signal-wakeup side effects. Production loop policy is unchanged.
    loop = asyncio.SelectorEventLoop()
    try:
        yield loop
    finally:
        loop.close()


@pytest.fixture
def api_client(network_guard_setup: asyncio.SelectorEventLoop) -> Callable[[FastAPI], ASGIClient]:
    def create_client(app: FastAPI) -> ASGIClient:
        return ASGIClient(app, backend_options={"loop_factory": lambda: network_guard_setup})

    return create_client


@pytest.fixture(autouse=True)
def forbid_real_providers(monkeypatch: pytest.MonkeyPatch, block_network: None) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("API unit tests must inject fake runtime/providers.")

    monkeypatch.setattr("app.retrieval.runtime.Database", forbidden)
    monkeypatch.setattr("app.retrieval.embeddings.SentenceTransformerEmbeddings", forbidden)
    monkeypatch.setattr("app.llm.providers.OllamaProvider", forbidden)


class RuntimeStub:
    def __init__(self, answer_service=None, idea_ranking_pipeline=None):
        self.answer_service = answer_service
        self.idea_ranking_pipeline = idea_ranking_pipeline
        self.closed = False

    def rank(self, query: RetrievalQuery, weights=None) -> IdeaRankingResult:
        return self.idea_ranking_pipeline.rank_request(query, weights)

    def close(self):
        self.closed = True


def app_settings():
    return ApiSettings(runtime=IntelligenceRuntimeConfig(ollama_model="test-model"))


def create_test_runtime(service):
    add_document(service, "Python educators use small examples to teach programming concepts.")
    add_document(service, "Python libraries automate repeated data cleanup and reporting tasks.",
                 url="https://example.com/python-tools")
    retriever = SemanticRetriever(service, FakeEmbedding())
    retriever.prepare()
    answer = AnswerService(retriever, FakeLLM(INTERPRETATION, answer_from_evidence))
    ranking = IdeaRankingPipeline(retriever, FakeLLM(INTERPRETATION, diverse_ideas, evaluate_ideas))
    answer.ask = Mock(wraps=answer.ask)
    ranking.rank_request = Mock(wraps=ranking.rank_request)
    return RuntimeStub(answer, ranking)


def test_health_route_and_lifespan_construct_and_close_runtime_once(api_client):
    runtime = RuntimeStub()
    calls = []

    def factory(config):
        calls.append(config)
        return runtime

    app = create_app(app_settings(), runtime_factory=factory)
    assert calls == []
    with api_client(app) as client:
        assert client.get("/api/v1/health").status_code == 200
        assert client.get("/api/v1/health").json() == {"status": "ok"}
        assert len(calls) == 1 and not runtime.closed
    assert runtime.closed


def test_valid_answer_uses_existing_service_and_preserves_citations(service, api_client):
    runtime = create_test_runtime(service)
    app = create_app(app_settings(), runtime_factory=lambda _: runtime)
    with api_client(app) as client:
        response = client.post("/api/v1/answer", json={"text": "Python learning tools", "min_score": -1})

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "answered" and body["interpretation"] is not None
    assert body["sources"] and body["retrieved_context"]
    assert body["sources"][0]["quote"] in body["retrieved_context"][0]["text"]
    assert runtime.answer_service.ask.call_count == 1
    assert runtime.closed


@pytest.mark.parametrize("payload", [
    {"text": "Python", "top_k": 0},
    {"text": "   "},
    {"text": "Python", "unexpected": "value"},
])
def test_invalid_answer_request_returns_422(payload, api_client):
    runtime = RuntimeStub(answer_service=Mock())
    app = create_app(app_settings(), runtime_factory=lambda _: runtime)
    with api_client(app) as client:
        response = client.post("/api/v1/answer", json=payload)
    assert response.status_code == 422
    runtime.answer_service.ask.assert_not_called()


def test_valid_rank_request_reuses_pipeline_and_preserves_evidence(service, api_client):
    runtime = create_test_runtime(service)
    app = create_app(app_settings(), runtime_factory=lambda _: runtime)
    with api_client(app) as client:
        response = client.post("/api/v1/ideas/rank", json={
            "text": "Generate learning tools from Python knowledge",
            "min_score": -1,
            "weights": {"novelty": 0.5, "feasibility": 0.25, "value_impact": 0.25},
        })

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ranked" and len(body["ranked_ideas"]) == 3
    assert body["weights"] == {"novelty": 0.5, "feasibility": 0.25, "value_impact": 0.25}
    assert body["ranked_ideas"][0]["novelty"]["explanation"]
    assert body["ranked_ideas"][0]["novelty"]["supporting_evidence"]
    chunks = {f"E{index}": chunk["text"] for index, chunk in enumerate(body["retrieved_context"], 1)}
    for ranked in body["ranked_ideas"]:
        for dimension in (ranked["novelty"], ranked["feasibility"], ranked["value_impact"]):
            for citation in dimension["supporting_evidence"]:
                assert citation["quote"] in chunks[citation["evidence_id"]]
    assert runtime.idea_ranking_pipeline.rank_request.call_count == 1
    assert runtime.closed


@pytest.mark.parametrize("weights", [
    {"novelty": -0.1, "feasibility": 0.5, "value_impact": 0.6},
    {"novelty": 0.2, "feasibility": 0.2, "value_impact": 0.2},
    {"novelty": True, "feasibility": 0.5, "value_impact": 0.5},
])
def test_invalid_ranking_weights_return_422(weights, api_client):
    runtime = RuntimeStub(idea_ranking_pipeline=Mock())
    app = create_app(app_settings(), runtime_factory=lambda _: runtime)
    with api_client(app) as client:
        response = client.post("/api/v1/ideas/rank", json={"text": "Rank ideas", "weights": weights})
    assert response.status_code == 422
    runtime.idea_ranking_pipeline.rank_request.assert_not_called()


def test_service_failure_maps_to_documented_http_status_and_keeps_result_contract(api_client):
    failed_answer = AnswerResult(
        success=False,
        status="failed",
        question="Python?",
        answer="The local model is unavailable.",
        error_code="llm_unavailable",
    )

    class FailingAnswer:
        def ask(self, query):
            return failed_answer

    runtime = RuntimeStub(answer_service=FailingAnswer())
    app = create_app(app_settings(), runtime_factory=lambda _: runtime)
    with api_client(app) as client:
        response = client.post("/api/v1/answer", json={"text": "Python?"})

    assert response.status_code == 503
    assert response.json()["error_code"] == "llm_unavailable"
    assert response.json()["status"] == "failed"


def test_network_guard_stays_active_during_lifespan_and_requests(api_client):
    def assert_blocked() -> None:
        for address in ("127.0.0.1", "93.184.216.34"):
            with socket.socket() as connection:
                with pytest.raises(AssertionError, match="Tests must not access the network"):
                    connection.connect((address, 11434))
        with pytest.raises(AssertionError, match="Tests must not access the network"):
            socket.getaddrinfo("example.com", 443)

    class GuardedRuntime(RuntimeStub):
        def close(self):
            assert_blocked()
            super().close()

    runtime = GuardedRuntime()

    def factory(config):
        assert_blocked()
        return runtime

    app = create_app(app_settings(), runtime_factory=factory)

    @app.get("/guard-check")
    def guard_check():
        assert_blocked()
        return {"guarded": True}

    with api_client(app) as client:
        assert client.get("/guard-check").json() == {"guarded": True}
        assert_blocked()
    assert runtime.closed
