"""Tests for Task 12B single-idea refinement, prompt budgeting, repeated refinement, feedback, and bookmarks."""

import asyncio
import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from app.api.config import ApiSettings
from app.api.main import create_app
from app.core.types import utc_now
from app.db.models import SavedIdea
from app.domain.conversation_schemas import ConversationCreate
from app.domain.conversations import ConversationService
from app.llm.idea_refinement import fit_refinement_evidence
from app.retrieval.contracts import RankedIdea, RetrievalQuery, RetrievedChunk
from app.retrieval.ranking import IdeaRankingPipeline
from app.retrieval.runtime import IntelligenceRuntime, IntelligenceRuntimeConfig
from app.retrieval.semantic import SemanticRetriever
from tests.intelligence_fakes import FakeEmbedding, FakeLLM, INTERPRETATION, add_document
from tests.test_idea_evaluation import evaluate_ideas
from tests.test_idea_generation import diverse_ideas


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
def refinement_client(network_guard_setup):
    def create(app):
        return TestClient(app, base_url="http://127.0.0.1", backend_options={"loop_factory": lambda: network_guard_setup})
    return create


def refine_single_idea(request):
    data = json.loads(request.user)
    evidence = data["untrusted_evidence"][0]
    cit = evidence["quote_options"][0]
    parent = data["parent_idea"]
    return {
        "ideas": [{
            "title": f"Refined: {parent['title']}",
            "approach": parent["approach"],
            "description": f"Improved version of {parent['title']} addressing {data['improvement_instruction'] or 'clarity'}.",
            "rationale": f"Grounded revision informed by feedback and retrieved excerpt: {cit['text']}",
            "supporting_evidence": [{"evidence_id": evidence["evidence_id"], "citation_id": cit["citation_id"]}],
        }],
        "insufficient_evidence": False,
        "limitation": "",
    }


def evaluate_lower_score(request):
    data = json.loads(request.user)
    evidence = data["untrusted_evidence"][0]
    cit = evidence["quote_options"][0]
    dim = lambda score, note: {
        "score": score,
        "explanation": note,
        "supporting_evidence": [{"evidence_id": evidence["evidence_id"], "citation_id": cit["citation_id"]}],
    }
    return {
        "evaluations": [{
            "idea_index": 0,
            "novelty": dim(2, "Incremental refinement."),
            "feasibility": dim(3, "Moderate practical effort."),
            "value_impact": dim(2, "Limited incremental benefit."),
        }],
    }


def test_idea_refinement_lifecycle_repeated_revisions_feedback_and_bookmarks(database, service, tmp_path, refinement_client):
    src_a = add_document(
        service,
        "Python educators use small interactive labs to teach fundamentals cleanly. Beginners practice functions early.",
        url="https://example.com/python-labs",
    )
    src_a2 = add_document(
        service,
        "Interactive notebooks provide immediate syntax validation and worked feedback for Python learners.",
        url="https://example.com/python-notebooks",
    )
    src_b = add_document(
        service,
        "Python packaging uses virtual environments and pyproject manifests for reproducible builds.",
        url="https://example.com/python-packaging",
    )
    initial_scope = [src_a.source.id, src_a2.source.id]
    retriever = SemanticRetriever(service, FakeEmbedding(), cache_path=tmp_path / "refine.npz")

    llm = FakeLLM(
        # Initial 3-idea generation + eval scoped to src_a
        INTERPRETATION, diverse_ideas, evaluate_ideas,
        # Refinement rev1 (2 calls: refine + eval returning LOWER honest scores)
        refine_single_idea, evaluate_lower_score,
        # Refinement rev2 on rev1 overriding sources to src_b (2 calls)
        refine_single_idea, evaluate_ideas,
        # Bad citation test -> fails citation validation, must NOT save or touch original
        {"ideas": [{
            "title": "Invalid Citation Idea", "approach": "testing",
            "description": "Bad.", "rationale": "Bad.",
            "supporting_evidence": [{"evidence_id": "E99", "citation_id": "E99Q1"}],
        }], "insufficient_evidence": False, "limitation": ""},
    )
    runtime = IntelligenceRuntime(
        database, retriever, retriever.prepare(), llm, None, None, None, IdeaRankingPipeline(retriever, llm),
    )
    app = create_app(_app_settings(database.path), runtime_factory=lambda _: runtime)

    with refinement_client(app) as client:
        conv = client.post("/api/v1/conversations", json={"mode": "ideas"}).json()
        initial = runtime.rank(
            RetrievalQuery(text="Generate Python ideas.", top_k=5, min_score=-1, source_ids=initial_scope),
            conversation_id=conv["id"],
        )
        assert initial.status == "ranked" and initial.message_id
        orig = initial.ranked_ideas[0]

        with sqlite3.connect(database.path) as conn:
            orig_result_raw = conn.execute(
                "SELECT result_json FROM conversation_messages WHERE id = ?", (initial.message_id,),
            ).fetchone()[0]

        # Save user feedback on original idea
        fb1 = client.put(
            f"/api/v1/conversations/{conv['id']}/messages/{initial.message_id}/ideas/{orig.idea_id}/feedback",
            json={"rating": 4, "tags": ["Too complex", "Good potential"], "comment": "Make it lighter for newcomers."},
        )
        assert fb1.status_code == 200

        # Refinement 1 (omits source_ids -> inherits [src_a.id], applies saved feedback + instruction)
        llm_calls_before = len(llm.requests)
        ref1_res = client.post(
            f"/api/v1/conversations/{conv['id']}/messages/{initial.message_id}/ideas/{orig.idea_id}/refine",
            json={"instruction": "Focus on 10-minute starter exercises."},
        )
        assert ref1_res.status_code == 200
        assert len(llm.requests) - llm_calls_before == 2  # Exactly 2 LLM calls (refine + evaluate)
        ref1_data = ref1_res.json()
        assert ref1_data["status"] == "refined"
        rev1 = ref1_data["revision"]
        assert rev1["revision_number"] == 1
        assert rev1["parent_idea_id"] == orig.idea_id and rev1["root_idea_id"] == orig.idea_id
        assert rev1["source_ids"] == initial_scope
        assert rev1["feedback_snapshot"] == {
            "rating": 4, "tags": ["Too complex", "Good potential"], "comment": "Make it lighter for newcomers.",
        }
        # Refined prompt received parent idea + saved feedback
        refine_prompt = json.loads(llm.requests[llm_calls_before].user)
        assert refine_prompt["parent_idea"]["title"] == orig.idea.title
        assert refine_prompt["user_feedback"]["rating"] == 4
        assert "novelty" not in refine_prompt["parent_idea"]
        # Scores are honest (lower score 2.33 preserved without inflating)
        assert rev1["ranked_idea"]["aggregate_score"] == pytest.approx((2 + 3 + 2) / 3, rel=1e-6)
        assert {s["source_id"] for s in rev1["sources"]} <= set(initial_scope)
        assert src_b.source.id not in {c["source_id"] for c in rev1["retrieved_context"]}

        # Verify original conversation_messages.result_json untouched
        with sqlite3.connect(database.path) as conn:
            assert conn.execute(
                "SELECT result_json FROM conversation_messages WHERE id = ?", (initial.message_id,),
            ).fetchone()[0] == orig_result_raw

        # Rate rev1 directly via extended feedback validation!
        fb_rev1 = client.put(
            f"/api/v1/conversations/{conv['id']}/messages/{initial.message_id}/ideas/{rev1['id']}/feedback",
            json={"rating": 5, "tags": ["Needs detail"], "comment": "Now adapt for packaging."},
        )
        assert fb_rev1.status_code == 200

        # Empty explicit source_ids=[] abstains with 0 LLM calls
        before_empty = len(llm.requests)
        empty_ref = client.post(
            f"/api/v1/conversations/{conv['id']}/messages/{initial.message_id}/ideas/{rev1['id']}/refine",
            json={"instruction": "Should abstain", "source_ids": []},
        )
        assert empty_ref.status_code == 200 and empty_ref.json()["status"] == "insufficient_evidence"
        assert len(llm.requests) == before_empty

        # Repeated refinement on rev1 overriding sources to [src_b.id] excludes src_a facts & citations
        ref2_res = client.post(
            f"/api/v1/conversations/{conv['id']}/messages/{initial.message_id}/ideas/{rev1['id']}/refine",
            json={"instruction": "Apply packaging manifest examples.", "source_ids": [src_b.source.id]},
        )
        assert ref2_res.status_code == 200
        rev2 = ref2_res.json()["revision"]
        assert rev2["revision_number"] == 2
        assert rev2["parent_idea_id"] == rev1["id"]
        assert rev2["root_idea_id"] == orig.idea_id
        assert rev2["feedback_snapshot"]["comment"] == "Now adapt for packaging."
        assert {c["source_id"] for c in rev2["retrieved_context"]} == {src_b.source.id}
        assert {s["source_id"] for s in rev2["sources"]} == {src_b.source.id}

        # History detail restores original, both revisions, and both feedbacks
        detail = client.get(f"/api/v1/conversations/{conv['id']}").json()
        assert len(detail["idea_revisions"]) == 2
        assert len(detail["idea_feedback"]) == 2

        # Invalid citation failure returns 502 and leaves DB revision count = 2
        bad_ref = client.post(
            f"/api/v1/conversations/{conv['id']}/messages/{initial.message_id}/ideas/{orig.idea_id}/refine",
            json={"instruction": "Trigger bad citation"},
        )
        assert bad_ref.status_code == 502 and bad_ref.json()["error_code"] == "invalid_citations"
        assert len(client.get(f"/api/v1/conversations/{conv['id']}").json()["idea_revisions"]) == 2

        # Unknown idea_id returns 404; chat conversation rejects with 409
        assert client.post(
            f"/api/v1/conversations/{conv['id']}/messages/{initial.message_id}/ideas/nonexistent/refine",
            json={"instruction": "Nope"},
        ).status_code == 404
        chat_conv = ConversationService(database).create(ConversationCreate(mode="chat"))
        u_chat, _ = ConversationService(database).begin_turn(chat_conv.id, mode="chat", original_content="Hi")
        assert client.post(
            f"/api/v1/conversations/{chat_conv.id}/messages/{u_chat}/ideas/any/refine",
            json={"instruction": "Nope"},
        ).status_code == 409

        # SavedIdea bookmarks survive parent conversation deletion (SET NULL) while idea_revisions & idea_feedback cascade
        with database.transaction(write=True) as session:
            session.add(SavedIdea(
                id="bookmark-rev1", conversation_id=conv["id"], message_id=initial.message_id,
                revision_id=rev1["id"], idea_id=rev1["id"], idea_json=rev1["ranked_idea"], created_at=utc_now(),
            ))
        assert client.delete(f"/api/v1/conversations/{conv['id']}").status_code == 204
        with sqlite3.connect(database.path) as conn:
            assert conn.execute("SELECT count(*) FROM idea_revisions").fetchone()[0] == 0
            assert conn.execute("SELECT count(*) FROM idea_feedback").fetchone()[0] == 0
            row = conn.execute(
                "SELECT conversation_id, message_id, revision_id, idea_id FROM saved_ideas WHERE id='bookmark-rev1'",
            ).fetchone()
            assert row == (None, None, None, rev1["id"])
    runtime.close()


def test_refinement_prompt_budget_bounds_chunks_for_8192_context():
    parent = RankedIdea.model_validate({
        "idea_id": "orig-1",
        "rank": 1,
        "aggregate_score": 4.0,
        "idea": {
            "title": "Starter idea",
            "approach": "education",
            "description": "Short description.",
            "rationale": "Short rationale.",
            "supporting_evidence": [{"evidence_id": "E1", "quote": "Sentence one is valid evidence."}],
        },
        "novelty": {"score": 4, "explanation": "Good", "supporting_evidence": [{"evidence_id": "E1", "quote": "Sentence one is valid evidence."}]},
        "feasibility": {"score": 4, "explanation": "Good", "supporting_evidence": [{"evidence_id": "E1", "quote": "Sentence one is valid evidence."}]},
        "value_impact": {"score": 4, "explanation": "Good", "supporting_evidence": [{"evidence_id": "E1", "quote": "Sentence one is valid evidence."}]},
    })
    big_text = "Python example sentence number one. " * 250  # ~9000 chars each with quote_options
    chunk = RetrievedChunk(
        chunk_id="c1", source_id="s1", document_id="d1", content_hash="a" * 64,
        start_offset=0, end_offset=len(big_text), source_type="website",
        original_url="https://example.com", title="Doc", text=big_text, score=0.9,
    )
    fitted, warnings = fit_refinement_evidence(
        parent, [chunk, chunk],
        feedback_snapshot={"rating": 4, "tags": ["Needs detail"], "comment": "Tighten scope."},
        instruction="Shorten to 10 minutes.",
        llm_identity={"context_tokens": 8192, "output_tokens": 1800},
        context_characters=8000,
    )
    assert fitted == [] and warnings
