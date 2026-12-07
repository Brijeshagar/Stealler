"""Backend tests for Task 13 Saved Ideas bookmarks, sorting/search, duplicate prevention, and deleted parents."""

import asyncio
import sqlite3

import pytest
from fastapi.testclient import TestClient

from app.api.config import ApiSettings
from app.api.main import create_app
from app.domain.conversation_schemas import ConversationCreate
from app.domain.conversations import ConversationService
from app.retrieval.contracts import RetrievalQuery
from app.retrieval.ranking import IdeaRankingPipeline
from app.retrieval.runtime import IntelligenceRuntime, IntelligenceRuntimeConfig
from app.retrieval.semantic import SemanticRetriever
from tests.intelligence_fakes import FakeEmbedding, FakeLLM, INTERPRETATION, add_document
from tests.test_idea_evaluation import evaluate_ideas
from tests.test_idea_generation import diverse_ideas
from tests.test_idea_refinement import evaluate_lower_score, refine_single_idea


def _app_settings(database_path) -> ApiSettings:
    return ApiSettings(runtime=IntelligenceRuntimeConfig(
        database_path=database_path,
        index_path=database_path.with_suffix(".semantic.npz"),
        ollama_model="qwen3:8b",
    ))


@pytest.fixture
def network_guard_setup():
    loop = asyncio.SelectorEventLoop()
    try:
        yield loop
    finally:
        loop.close()


@pytest.fixture
def saved_client(network_guard_setup):
    def create(app):
        return TestClient(app, base_url="http://127.0.0.1", backend_options={"loop_factory": lambda: network_guard_setup})
    return create


def test_saved_ideas_crud_duplicates_sorting_and_deleted_parent_preservation(database, service, tmp_path, saved_client):
    add_document(service, "Python educators use small interactive labs to teach fundamentals cleanly.")
    add_document(service, "Python packaging workflows keep local dependencies reproducible.", url="https://example.com/pkg")
    retriever = SemanticRetriever(service, FakeEmbedding(), cache_path=tmp_path / "saved.npz")
    llm = FakeLLM(
        INTERPRETATION, diverse_ideas, evaluate_ideas,
        refine_single_idea, evaluate_lower_score,
    )
    runtime = IntelligenceRuntime(
        database, retriever, retriever.prepare(), llm, None, None, None, IdeaRankingPipeline(retriever, llm),
    )
    app = create_app(_app_settings(database.path), runtime_factory=lambda _: runtime)

    with saved_client(app) as client:
        conv = client.post("/api/v1/conversations", json={"mode": "ideas", "title": "Python Lab Ideas"}).json()
        ranked = runtime.rank(
            RetrievalQuery(text="Generate Python ideas.", top_k=5, min_score=-1),
            conversation_id=conv["id"],
        )
        assert ranked.status == "ranked" and ranked.message_id
        orig_first = ranked.ranked_ideas[0]
        orig_second = ranked.ranked_ideas[1]

        # Rate orig_first (5 stars) and refine orig_first -> rev1 (score 2.33, unrated initially).
        assert client.put(
            f"/api/v1/conversations/{conv['id']}/messages/{ranked.message_id}/ideas/{orig_first.idea_id}/feedback",
            json={"rating": 5, "tags": ["Good potential"], "comment": "Strong original pitch."},
        ).status_code == 200

        ref = client.post(
            f"/api/v1/conversations/{conv['id']}/messages/{ranked.message_id}/ideas/{orig_first.idea_id}/refine",
            json={"instruction": "Make it modular."},
        )
        assert ref.status_code == 200
        rev1 = ref.json()["revision"]

        # Rate rev1 (3 stars). Leave orig_second unrated.
        assert client.put(
            f"/api/v1/conversations/{conv['id']}/messages/{ranked.message_id}/ideas/{rev1['id']}/feedback",
            json={"rating": 3, "tags": ["Needs detail"], "comment": "Modular revision note."},
        ).status_code == 200

        # Save original idea, refined revision, and unrated second idea.
        s_orig = client.post("/api/v1/saved-ideas", json={
            "conversation_id": conv["id"], "message_id": ranked.message_id, "idea_id": orig_first.idea_id,
        })
        assert s_orig.status_code == 201
        s_rev = client.post("/api/v1/saved-ideas", json={
            "conversation_id": conv["id"], "message_id": ranked.message_id, "idea_id": rev1["id"],
        })
        assert s_rev.status_code == 201 and s_rev.json()["is_revision"] is True and s_rev.json()["revision_number"] == 1
        s_unrated = client.post("/api/v1/saved-ideas", json={
            "conversation_id": conv["id"], "message_id": ranked.message_id, "idea_id": orig_second.idea_id,
        })
        assert s_unrated.status_code == 201

        # Duplicate bookmark prevented with 409.
        dup = client.post("/api/v1/saved-ideas", json={
            "conversation_id": conv["id"], "message_id": ranked.message_id, "idea_id": orig_first.idea_id,
        })
        assert dup.status_code == 409

        # Invalid target rejected.
        assert client.post("/api/v1/saved-ideas", json={
            "conversation_id": conv["id"], "message_id": ranked.message_id, "idea_id": "missing-id",
        }).status_code == 404
        chat = ConversationService(database).create(ConversationCreate(mode="chat"))
        u_chat, _ = ConversationService(database).begin_turn(chat.id, mode="chat", original_content="Hi")
        assert client.post("/api/v1/saved-ideas", json={
            "conversation_id": chat.id, "message_id": u_chat, "idea_id": "any",
        }).status_code == 409

        # ConversationDetail includes saved_ideas for immediate badge restoration.
        detail = client.get(f"/api/v1/conversations/{conv['id']}").json()
        assert len(detail["saved_ideas"]) == 3

        # Search and sorting by score and rating (unrated stays at end).
        by_score = client.get("/api/v1/saved-ideas?sort_by=score&sort_order=desc").json()
        scores = [item["ranked_idea"]["aggregate_score"] for item in by_score["items"]]
        assert scores == sorted(scores, reverse=True)

        by_rating_asc = client.get("/api/v1/saved-ideas?sort_by=rating&sort_order=asc").json()
        ratings = [item["feedback"]["rating"] if item["feedback"] else None for item in by_rating_asc["items"]]
        assert ratings == [3, 5, None]

        searched = client.get("/api/v1/saved-ideas?search=Modular").json()
        assert [item["id"] for item in searched["items"]] == [s_rev.json()["id"]]

        # Unsave orig_second bookmark without deleting original idea in conversation.
        assert client.delete(f"/api/v1/saved-ideas/{s_unrated.json()['id']}").status_code == 204
        assert client.delete(f"/api/v1/saved-ideas/{s_unrated.json()['id']}").status_code == 404
        after_unsave_detail = client.get(f"/api/v1/conversations/{conv['id']}").json()
        assert len(after_unsave_detail["messages"][1]["result"]["ranked_ideas"]) == len(ranked.ranked_ideas)

        # Updating feedback syncs snapshot; deleting originating conversation leaves bookmarks readable with feedback preserved.
        assert client.put(
            f"/api/v1/conversations/{conv['id']}/messages/{ranked.message_id}/ideas/{rev1['id']}/feedback",
            json={"rating": 4, "tags": ["Good potential"], "comment": "Updated before parent delete."},
        ).status_code == 200

        assert client.delete(f"/api/v1/conversations/{conv['id']}").status_code == 204
        persisted = client.get("/api/v1/saved-ideas?sort_by=rating&sort_order=desc").json()
        assert persisted["total"] == 2
        for entry in persisted["items"]:
            assert entry["conversation_id"] is None
            assert entry["conversation_available"] is False
            assert entry["conversation_title"] == "Python Lab Ideas"
        rev_saved = next(entry for entry in persisted["items"] if entry["id"] == s_rev.json()["id"])
        assert rev_saved["feedback"] == {
            "rating": 4, "tags": ["Good potential"], "comment": "Updated before parent delete.",
        }
        assert rev_saved["ranked_idea"]["aggregate_score"] == pytest.approx((2 + 3 + 2) / 3, rel=1e-6)
        with sqlite3.connect(database.path) as conn:
            assert conn.execute("SELECT count(*) FROM conversations").fetchone()[0] == 1  # only chat remains
    runtime.close()
