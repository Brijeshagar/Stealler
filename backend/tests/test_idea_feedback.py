"""Backend tests for Task 11B persistent idea ratings and feedback."""

import asyncio
import copy
import sqlite3
import uuid

import pytest

from app.api.config import ApiSettings
from app.api.main import create_app
from app.core.types import ConversationMessageRole, ConversationMessageStatus, ConversationMode, utc_now
from app.db.models import ConversationMessage
from app.domain.conversation_schemas import ConversationCreate
from app.domain.conversations import ConversationService, legacy_idea_id
from app.retrieval.contracts import IdeaRankingResult, RetrievalQuery
from app.retrieval.ranking import IdeaRankingPipeline
from app.retrieval.runtime import IntelligenceRuntime, IntelligenceRuntimeConfig
from app.retrieval.semantic import SemanticRetriever
from fastapi.testclient import TestClient
from tests.intelligence_fakes import FakeEmbedding, FakeLLM, INTERPRETATION, add_document
from tests.test_idea_evaluation import evaluate_ideas
from tests.test_idea_generation import diverse_ideas


def _app_settings(database_path) -> ApiSettings:
    return ApiSettings(runtime=IntelligenceRuntimeConfig(
        database_path=database_path,
        index_path=database_path.with_suffix(".semantic.npz"),
        ollama_model="qwen3:8b",
    ))


def _make_runtime(database, service, tmp_path):
    add_document(service, "Python educators use small examples to teach programming concepts.")
    add_document(service, "Python libraries automate repeated data cleanup and reporting tasks.",
                 url="https://example.com/python-tools")
    retriever = SemanticRetriever(service, FakeEmbedding(), cache_path=tmp_path / "feedback.npz")
    llm = FakeLLM(INTERPRETATION, diverse_ideas, evaluate_ideas)
    pipeline = IdeaRankingPipeline(retriever, llm)
    return IntelligenceRuntime(
        database, retriever, retriever.prepare(), llm, None, None, None, pipeline,
    )


@pytest.fixture
def network_guard_setup():
    loop = asyncio.SelectorEventLoop()
    try:
        yield loop
    finally:
        loop.close()


@pytest.fixture
def feedback_client(network_guard_setup):
    def create(app):
        return TestClient(app, base_url="http://127.0.0.1", backend_options={"loop_factory": lambda: network_guard_setup})
    return create


def test_idea_feedback_crud_validation_cascade_and_score_preservation(database, service, tmp_path, feedback_client):
    runtime = _make_runtime(database, service, tmp_path)
    app = create_app(_app_settings(database.path), runtime_factory=lambda _: runtime)
    with feedback_client(app) as client:
        conv = client.post("/api/v1/conversations", json={"mode": "ideas"}).json()
        ranked = runtime.rank(
            RetrievalQuery(text="Generate distinct Python education ideas."),
            conversation_id=conv["id"],
        )
        assert ranked.message_id is not None
        assert len(ranked.ranked_ideas) >= 2
        idea_ids = [item.idea_id for item in ranked.ranked_ideas]
        assert all(uuid.UUID(item_id) for item_id in idea_ids)
        assert len(set(idea_ids)) == len(idea_ids)

        with sqlite3.connect(database.path) as conn:
            original_json = conn.execute(
                "SELECT result_json FROM conversation_messages WHERE id = ?",
                (ranked.message_id,),
            ).fetchone()[0]

        base = f"/api/v1/conversations/{conv['id']}/messages/{ranked.message_id}/ideas/{idea_ids[0]}/feedback"

        # Invalid payloads rejected with 422
        assert client.put(base, json={}).status_code == 422
        assert client.put(base, json={"comment": "   "}).status_code == 422
        assert client.put(base, json={"rating": 0}).status_code == 422
        assert client.put(base, json={"rating": 6}).status_code == 422
        assert client.put(base, json={"rating": True}).status_code == 422
        assert client.put(base, json={"tags": ["Not a real tag"]}).status_code == 422
        assert client.put(base, json={"comment": "x" * 2001}).status_code == 422

        # Unknown conversation / message / idea rejected with 404
        assert client.put(
            f"/api/v1/conversations/missing/messages/{ranked.message_id}/ideas/{idea_ids[0]}/feedback",
            json={"rating": 5},
        ).status_code == 404
        assert client.put(
            f"/api/v1/conversations/{conv['id']}/messages/{ranked.message_id}/ideas/unknown-idea/feedback",
            json={"rating": 5},
        ).status_code == 404

        # Create rating + tags + comment
        created = client.put(
            base,
            json={"rating": 4, "tags": ["Too complex", "Good potential", "Too complex"], "comment": "Strong core concept."},
        )
        assert created.status_code == 200
        created_data = created.json()
        assert created_data["rating"] == 4
        assert created_data["tags"] == ["Too complex", "Good potential"]
        assert created_data["comment"] == "Strong core concept."

        # Upsert edits existing single row without creating duplicates
        updated = client.put(
            base,
            json={"rating": 5, "tags": ["Good potential"], "comment": "Refined after review."},
        )
        assert updated.status_code == 200
        assert updated.json()["id"] == created_data["id"]
        assert updated.json()["created_at"] == created_data["created_at"]
        assert updated.json()["rating"] == 5

        # Optional rating: comment-only feedback on second idea
        second_url = f"/api/v1/conversations/{conv['id']}/messages/{ranked.message_id}/ideas/{idea_ids[1]}/feedback"
        comment_only = client.put(second_url, json={"comment": "Needs clearer timeline."})
        assert comment_only.status_code == 200
        assert comment_only.json()["rating"] is None
        assert comment_only.json()["tags"] == []
        assert comment_only.json()["comment"] == "Needs clearer timeline."

        # Conversation detail returns feedback while preserving AI scores & result_json
        detail = client.get(f"/api/v1/conversations/{conv['id']}").json()
        assert len(detail["idea_feedback"]) == 2
        with sqlite3.connect(database.path) as conn:
            after_json = conn.execute(
                "SELECT result_json FROM conversation_messages WHERE id = ?",
                (ranked.message_id,),
            ).fetchone()[0]
            assert after_json == original_json

        # Delete feedback
        assert client.delete(second_url).status_code == 204
        assert client.delete(second_url).status_code == 404
        assert len(client.get(f"/api/v1/conversations/{conv['id']}").json()["idea_feedback"]) == 1

        # Deleting conversation cascades to remaining idea_feedback
        assert client.delete(f"/api/v1/conversations/{conv['id']}").status_code == 204
        with sqlite3.connect(database.path) as conn:
            assert conn.execute("SELECT count(*) FROM idea_feedback").fetchone()[0] == 0
    runtime.close()


def test_legacy_ideas_without_idea_id_and_lifecycle_rejections(database, service, tmp_path, feedback_client):
    runtime = _make_runtime(database, service, tmp_path)
    conv_service = ConversationService(database)
    app = create_app(_app_settings(database.path), runtime_factory=lambda _: runtime)
    with feedback_client(app) as client:
        # Chat conversation rejects idea feedback
        chat_conv = conv_service.create(ConversationCreate(mode=ConversationMode.CHAT))
        user_chat_id, _ = conv_service.begin_turn(chat_conv.id, mode=ConversationMode.CHAT, original_content="Hi")
        assert client.put(
            f"/api/v1/conversations/{chat_conv.id}/messages/{user_chat_id}/ideas/any/feedback",
            json={"rating": 3},
        ).status_code == 409

        # Pending and insufficient_evidence ideas reject feedback with 409
        ideas_conv = conv_service.create(ConversationCreate(mode=ConversationMode.IDEAS))
        pending_user_id, _ = conv_service.begin_turn(ideas_conv.id, mode=ConversationMode.IDEAS, original_content="Pending")
        assert client.put(
            f"/api/v1/conversations/{ideas_conv.id}/messages/{pending_user_id}/ideas/any/feedback",
            json={"rating": 3},
        ).status_code == 409

        ranked = runtime.rank(
            RetrievalQuery(text="Generate distinct Python education ideas."),
            conversation_id=ideas_conv.id,
        )
        # Insert a simulated legacy v3 message lacking idea_id inside result_json
        legacy_result = copy.deepcopy(ranked.model_dump(mode="json"))
        for item in legacy_result["ranked_ideas"]:
            item.pop("idea_id", None)
        legacy_msg_id = "legacy-assistant-msg-1"
        with database.transaction(write=True) as session:
            session.add(ConversationMessage(
                id=legacy_msg_id,
                conversation_id=ideas_conv.id,
                role=ConversationMessageRole.ASSISTANT,
                content="1. Legacy idea",
                created_at=utc_now(),
                completion_status=ConversationMessageStatus.COMPLETED,
                result_json=legacy_result,
                source_refs=[],
            ))

        # Conversation detail deterministically hydrates legacy idea_ids
        detail = client.get(f"/api/v1/conversations/{ideas_conv.id}").json()
        legacy_msg = next(m for m in detail["messages"] if m["id"] == legacy_msg_id)
        expected_legacy_id = legacy_idea_id(legacy_msg_id, 0)
        assert legacy_msg["result"]["ranked_ideas"][0]["idea_id"] == expected_legacy_id

        # Feedback works seamlessly against the legacy deterministic ID without mutating result_json
        saved = client.put(
            f"/api/v1/conversations/{ideas_conv.id}/messages/{legacy_msg_id}/ideas/{expected_legacy_id}/feedback",
            json={"rating": 3, "tags": ["Needs detail"]},
        )
        assert saved.status_code == 200 and saved.json()["idea_id"] == expected_legacy_id
        with sqlite3.connect(database.path) as conn:
            raw_json = conn.execute(
                "SELECT result_json FROM conversation_messages WHERE id = ?",
                (legacy_msg_id,),
            ).fetchone()[0]
            assert '"idea_id"' not in raw_json

        # Failed / insufficient_evidence message rejects feedback
        insufficient_id, _ = conv_service.begin_turn(ideas_conv.id, mode=ConversationMode.IDEAS, original_content="None")
        conv_service.finish_turn(
            insufficient_id,
            IdeaRankingResult(
                success=True, status="insufficient_evidence", question="None",
                decision_support_note="Decision support.",
            ),
            assistant_message_id="insufficient-assistant-1",
        )
        assert client.put(
            f"/api/v1/conversations/{ideas_conv.id}/messages/insufficient-assistant-1/ideas/{expected_legacy_id}/feedback",
            json={"rating": 2},
        ).status_code == 409
    runtime.close()
