import asyncio
import socket
from collections.abc import Callable, Iterator
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient as ASGIClient

from app.api.config import ApiSettings
from app.api.main import create_app
from app.domain.schemas import SourceError
from app.domain.conversation_schemas import ConversationCreate, ConversationUpdate
from app.domain.conversations import ConversationService
from app.core.types import ConversationMode
from app.ingestion.contracts import IndexedIngestionResult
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

    def ask(self, query):
        return self.answer_service.ask(query)

    def close(self):
        self.closed = True


def app_settings():
    return ApiSettings(runtime=IntelligenceRuntimeConfig(ollama_model="test-model"))


def test_context_window_is_configurable_without_changing_default(monkeypatch):
    monkeypatch.delenv("STEALLER_OLLAMA_CONTEXT_TOKENS", raising=False)
    assert ApiSettings.from_environment().runtime.context_tokens == 8192
    monkeypatch.setenv("STEALLER_OLLAMA_CONTEXT_TOKENS", "4096")
    assert ApiSettings.from_environment().runtime.context_tokens == 4096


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


@pytest.mark.parametrize("kind", ["webpage", "youtube"])
def test_ingestion_routes_reuse_injected_runtime(kind, api_client):
    runtime = RuntimeStub()
    result = IndexedIngestionResult(
        success=True, source_id="source-1", document_id="doc-1", version=2,
        status="completed", reused_source=True, ready_for_questions=True, chunk_count=3,
        original_url="https://example.com/original", canonical_url="https://example.com/original",
        title="Stored title", metadata={"description": "Stored metadata"},
    )
    runtime.ingest_source = Mock(return_value=result)
    factory = Mock(return_value=runtime)
    with api_client(create_app(app_settings(), runtime_factory=factory)) as client:
        for _ in range(2):
            response = client.post(f"/api/v1/sources/{kind}", json={"url": "https://example.com/original"})
            assert response.status_code == 200
            assert response.json() == result.model_dump(mode="json")
            assert "access-control-allow-origin" not in response.headers
    factory.assert_called_once()
    assert runtime.ingest_source.call_count == 2
    runtime.ingest_source.assert_called_with(kind, "https://example.com/original")


@pytest.mark.parametrize("kind", ["webpage", "youtube"])
@pytest.mark.parametrize("payload", [{}, {"url": ""}, {"url": "   "}, {"url": 4},
                                    {"url": "x" * 8193}, {"url": "https://example.com", "extra": True}])
def test_invalid_ingestion_shape_does_not_call_services(kind, payload, api_client):
    runtime = RuntimeStub()
    runtime.ingest_source = Mock()
    with api_client(create_app(app_settings(), runtime_factory=lambda _: runtime)) as client:
        assert client.post(f"/api/v1/sources/{kind}", json=payload).status_code == 422
    runtime.ingest_source.assert_not_called()


@pytest.mark.parametrize("code,status,expected", [
    ("invalid_url", None, 400), ("blocked_destination", None, 400),
    ("invalid_youtube_url", None, 400), ("transcripts_disabled", "unsupported", 422),
    ("source_busy", "processing", 503), ("network_error", "failed", 502),
])
def test_ingestion_failure_preserves_service_contract(code, status, expected, api_client):
    runtime = RuntimeStub()
    result = IndexedIngestionResult(success=False, status=status, error=SourceError(code=code, message="Safe failure."))
    runtime.ingest_source = Mock(return_value=result)
    with api_client(create_app(app_settings(), runtime_factory=lambda _: runtime)) as client:
        response = client.post("/api/v1/sources/youtube", json={"url": "https://youtu.be/abcdefghijk"})
    assert response.status_code == expected
    assert response.json() == result.model_dump(mode="json")


def test_persisted_but_not_searchable_is_not_http_success(api_client):
    runtime = RuntimeStub()
    runtime.ingest_source = Mock(return_value=IndexedIngestionResult(
        success=True, source_id="source-1", document_id="doc-1", status="completed",
        index_error=SourceError(code="embedding_unavailable", message="Source saved, search preparation failed."),
    ))
    with api_client(create_app(app_settings(), runtime_factory=lambda _: runtime)) as client:
        response = client.post("/api/v1/sources/webpage", json={"url": "https://example.com"})
    assert response.status_code == 503
    assert response.json()["success"] and not response.json()["ready_for_questions"]


def test_busy_runtime_returns_safe_retryable_error(api_client):
    from app.retrieval.contracts import IntelligenceError

    runtime = RuntimeStub()
    runtime.ingest_source = Mock(side_effect=IntelligenceError("runtime_busy", "Busy"))
    with api_client(create_app(app_settings(), runtime_factory=lambda _: runtime)) as client:
        response = client.post("/api/v1/sources/webpage", json={"url": "https://example.com"})
    assert response.status_code == 503 and response.json()["code"] == "runtime_busy"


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


def test_conversation_crud_api_persists_messages_and_paginates(database, api_client):
    service = ConversationService(database)
    runtime = RuntimeStub()
    runtime.create_conversation = service.create
    runtime.list_conversations = service.list
    runtime.get_conversation = service.get
    runtime.update_conversation = service.update
    runtime.delete_conversation = service.delete
    runtime.cancel_conversation_request = service.cancel_pending
    with api_client(create_app(app_settings(), runtime_factory=lambda _: runtime)) as client:
        created = client.post("/api/v1/conversations", json={"mode": "chat"})
        assert created.status_code == 201
        conversation_id = created.json()["id"]
        user_id, _ = service.begin_turn(conversation_id, mode=ConversationMode.CHAT,
                                        original_content="Explain this source.")
        service.finish_turn(user_id, AnswerResult(
            success=True, status="answered", question="Explain this source.", answer="A grounded answer.",
        ))
        listed = client.get("/api/v1/conversations?page=1&page_size=10&mode=chat")
        assert listed.status_code == 200 and listed.json()["items"][0]["message_count"] == 2
        searched = client.get("/api/v1/conversations?page=1&page_size=10&search=Source")
        assert searched.status_code == 200 and searched.json()["total"] == 1
        none_found = client.get("/api/v1/conversations?page=1&page_size=10&search=NoMatchTerm")
        assert none_found.status_code == 200 and none_found.json()["total"] == 0
        details = client.get(f"/api/v1/conversations/{conversation_id}")
        assert details.status_code == 200
        assert [message["role"] for message in details.json()["messages"]] == ["user", "assistant"]
        assert details.json()["messages"][1]["result"]["answer"] == "A grounded answer."
        renamed = client.patch(f"/api/v1/conversations/{conversation_id}", json={"title": "Source notes"})
        assert renamed.status_code == 200 and renamed.json()["title"] == "Source notes"
        assert client.delete(f"/api/v1/conversations/{conversation_id}").status_code == 204
        assert client.get("/api/v1/conversations").json()["total"] == 0


def test_delete_active_conversation_returns_409_conversation_busy(database, api_client):
    service = ConversationService(database)
    runtime = RuntimeStub()
    runtime.create_conversation = service.create
    runtime.delete_conversation = service.delete
    conv = service.create(ConversationCreate(mode=ConversationMode.CHAT, title="Active chat"))
    service.begin_turn(conv.id, mode=ConversationMode.CHAT, original_content="Working prompt")
    with api_client(create_app(app_settings(), runtime_factory=lambda _: runtime)) as client:
        resp = client.delete(f"/api/v1/conversations/{conv.id}")
        assert resp.status_code == 409
        assert resp.json()["code"] == "conversation_busy"


def test_chat_and_ideas_routes_accept_conversation_metadata(api_client):
    from app.retrieval.contracts import IdeaRankingResult

    answer = AnswerResult(success=True, status="answered", question="What about those?", answer="Grounded.")
    ranking = IdeaRankingResult(success=True, status="insufficient_evidence", question="What about those?",
                                decision_support_note="Scores guide; user decides.")
    runtime = RuntimeStub(answer_service=object(), idea_ranking_pipeline=object())
    runtime.ask = Mock(return_value=answer)
    runtime.rank = Mock(return_value=ranking)
    with api_client(create_app(app_settings(), runtime_factory=lambda _: runtime)) as client:
        payload = {"text": "What about those?", "conversation_id": "conversation-id",
                   "original_message": "Here is the URL. What about those?"}
        assert client.post("/api/v1/answer", json=payload).status_code == 200
        runtime.ask.assert_called_once()
        assert runtime.ask.call_args.kwargs == {
            "conversation_id": "conversation-id", "original_message": payload["original_message"],
        }
        assert client.post("/api/v1/ideas/rank", json=payload).status_code == 200
        assert runtime.rank.call_args.kwargs["conversation_id"] == "conversation-id"
        assert client.post("/api/v1/answer", json={"text": "No id", "original_message": "No id"}).status_code == 422


def test_chat_and_ideas_routes_forward_and_validate_source_ids(api_client):
    from app.retrieval.contracts import IdeaRankingResult

    answer = AnswerResult(
        success=True, status="answered", question="Question", answer="Grounded.", source_ids=["src-1", "src-2"],
    )
    ranking = IdeaRankingResult(
        success=True, status="insufficient_evidence", question="Question",
        decision_support_note="Scores guide; user decides.", source_ids=[],
    )
    runtime = RuntimeStub(answer_service=object(), idea_ranking_pipeline=object())
    runtime.ask = Mock(return_value=answer)
    runtime.rank = Mock(return_value=ranking)
    with api_client(create_app(app_settings(), runtime_factory=lambda _: runtime)) as client:
        # Backward-compatible omission keeps source_ids=None.
        assert client.post("/api/v1/answer", json={"text": "Question"}).status_code == 200
        assert runtime.ask.call_args.args[0].source_ids is None

        # Explicit source_ids are deduplicated and forwarded on both routes.
        resp = client.post("/api/v1/answer", json={"text": "Question", "source_ids": [" src-1 ", "src-2", "src-1"]})
        assert resp.status_code == 200
        assert runtime.ask.call_args.args[0].source_ids == ["src-1", "src-2"]
        assert resp.json()["source_ids"] == ["src-1", "src-2"]

        empty_ideas = client.post("/api/v1/ideas/rank", json={"text": "Question", "source_ids": []})
        assert empty_ideas.status_code == 200
        assert runtime.rank.call_args.args[0].source_ids == []
        assert empty_ideas.json()["source_ids"] == []

        # Blank, overly long, or oversized source_ids lists are rejected with 422.
        assert client.post("/api/v1/answer", json={"text": "Question", "source_ids": ["   "]}).status_code == 422
        assert client.post("/api/v1/answer", json={"text": "Question", "source_ids": ["x" * 65]}).status_code == 422
        too_many = [f"src-{i}" for i in range(201)]
        assert client.post("/api/v1/ideas/rank", json={"text": "Question", "source_ids": too_many}).status_code == 422
