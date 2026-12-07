"""Real runtime composition with deterministic fake providers and SQLite."""

import json
import sqlite3

from app.core.types import ConversationMode
from app.domain.conversation_schemas import ConversationCreate
from app.retrieval.answering import AnswerService
from app.retrieval.contracts import RetrievalQuery
from app.retrieval.ranking import IdeaRankingPipeline
from app.retrieval.runtime import IntelligenceRuntime
from app.retrieval.semantic import SemanticRetriever
from tests.intelligence_fakes import FakeEmbedding, FakeLLM, INTERPRETATION, add_document, answer_from_evidence, contextual_understanding
from tests.test_idea_evaluation import evaluate_ideas
from tests.test_idea_generation import diverse_ideas


def test_runtime_commits_user_before_generation_and_persists_grounded_followup(database, service, tmp_path):
    add_document(service, "Python educators use small examples to teach programming concepts.")
    retriever = SemanticRetriever(service, FakeEmbedding(), cache_path=tmp_path / "conversation.npz")
    retriever.prepare()
    visibility = []

    def inspect_committed_user(_request):
        with sqlite3.connect(database.path) as connection:
            visibility.append(connection.execute(
                "SELECT completion_status FROM conversation_messages WHERE role='user' ORDER BY created_at LIMIT 1",
            ).fetchone()[0])
        return INTERPRETATION

    def contextual_answer(request):
        data = json.loads(request.user)
        assert data["untrusted_conversation_history"][-1]["role"] == "assistant"
        assert "not evidence" in request.system
        return answer_from_evidence(request)

    llm = FakeLLM(
        inspect_committed_user, answer_from_evidence,
        contextual_understanding(
            "What limitations apply to Python education examples?", mention="its", resolved_to="Python",
        ),
        contextual_answer,
    )
    runtime = IntelligenceRuntime(
        database, retriever, retriever.prepare(), llm, AnswerService(retriever, llm), None, None, None,
    )
    conversation = runtime.create_conversation(ConversationCreate(mode=ConversationMode.CHAT))
    first = runtime.ask(RetrievalQuery(text="Explain Python learning."), conversation_id=conversation.id,
                        original_message="Explain Python learning.")
    followup = runtime.ask(RetrievalQuery(text="What about its limitations?"), conversation_id=conversation.id,
                           original_message="What about its limitations?")

    assert first.success and followup.success
    assert visibility == ["pending"]
    assert retriever.embedding.query_calls == [
        "Explain Python learning.", "What limitations apply to Python education examples?",
    ]
    detail = runtime.get_conversation(conversation.id)
    assert len(detail.messages) == 4
    assert all(message.completion_status.value == "completed" for message in detail.messages)
    assert detail.messages[-1].result["sources"][0]["quote"] == followup.sources[0].quote
    runtime.close()


def test_ideas_runtime_persists_structured_ranking_and_citations(database, service, tmp_path):
    add_document(service, "Python educators use small examples to teach programming concepts.")
    add_document(service, "Python libraries automate repeated data cleanup and reporting tasks.",
                 url="https://example.com/python-tools")
    retriever = SemanticRetriever(service, FakeEmbedding(), cache_path=tmp_path / "ideas.npz")
    llm = FakeLLM(INTERPRETATION, diverse_ideas, evaluate_ideas)
    pipeline = IdeaRankingPipeline(retriever, llm)
    runtime = IntelligenceRuntime(database, retriever, retriever.prepare(), llm, None, None, None, pipeline)
    conversation = runtime.create_conversation(ConversationCreate(mode=ConversationMode.IDEAS))
    result = runtime.rank(RetrievalQuery(text="Generate distinct Python education ideas."),
                          conversation_id=conversation.id)
    detail = runtime.get_conversation(conversation.id)

    assert result.success and result.status == "ranked"
    assert len(detail.messages) == 2
    assert detail.messages[1].result["ranked_ideas"][0]["idea"]["title"]
    assert detail.messages[1].source_refs
    runtime.close()


def test_runtime_persists_source_ids_and_prevents_excluded_history_reuse(database, service, tmp_path):
    doc_a = add_document(
        service,
        "Python AURA_SECRET_TOKEN is used for local calibration in source A.",
        url="https://example.com/source-a",
    )
    doc_b = add_document(
        service,
        "Python workshop modules focus on telemetry plots in source B.",
        url="https://example.com/source-b",
    )
    doc_c = add_document(
        service,
        "Interactive notebooks organize experiment checklists in source C.",
        url="https://example.com/source-c",
    )
    retriever = SemanticRetriever(service, FakeEmbedding(), cache_path=tmp_path / "scoped_conv.npz")
    seen_histories: list[tuple[list[dict[str, str]] | None, str]] = []

    def recording_answer(request):
        data = json.loads(request.user)
        seen_histories.append((data.get("untrusted_conversation_history"), request.user))
        return answer_from_evidence(request)

    llm = FakeLLM(
        INTERPRETATION,
        recording_answer,
        # Turn 2 with source B must see NO prior history from source A (and no query resolution needed).
        INTERPRETATION,
        recording_answer,
        # Turn 4 returning to source A CAN see Turn 1 from source A, while still excluding Turn 2 from source B.
        contextual_understanding("What about calibration in source A?", mention="it", resolved_to="calibration"),
        recording_answer,
    )
    runtime = IntelligenceRuntime(
        database, retriever, retriever.prepare(), llm, AnswerService(retriever, llm),
        None, None, IdeaRankingPipeline(retriever, FakeLLM(INTERPRETATION, diverse_ideas, evaluate_ideas)),
    )

    chat = runtime.create_conversation(ConversationCreate(mode=ConversationMode.CHAT))
    turn1 = runtime.ask(
        RetrievalQuery(text="What calibration token exists?", top_k=5, min_score=-1, source_ids=[doc_a.source.id]),
        conversation_id=chat.id,
        original_message="What calibration token exists?",
    )
    assert turn1.success and turn1.source_ids == [doc_a.source.id]
    assert {s.source_id for s in turn1.sources} == {doc_a.source.id}

    # Turn 2 restricts to doc_b: Turn 1 (grounded in doc_a) must NOT enter history or evidence.
    turn2 = runtime.ask(
        RetrievalQuery(text="What about its telemetry plots?", top_k=5, min_score=-1, source_ids=[doc_b.source.id]),
        conversation_id=chat.id,
        original_message="What about its telemetry plots?",
    )
    assert turn2.success and turn2.source_ids == [doc_b.source.id]
    assert {s.source_id for s in turn2.sources} == {doc_b.source.id}
    assert seen_histories[1][0] is None
    assert "AURA_SECRET_TOKEN" not in seen_histories[1][1]

    # Turn 3 with explicit empty source_ids=[] abstains with no history and no LLM call.
    llm_calls_before_empty = len(llm.requests)
    turn3 = runtime.ask(
        RetrievalQuery(text="Tell me more about calibration.", top_k=5, min_score=-1, source_ids=[]),
        conversation_id=chat.id,
    )
    assert turn3.status == "insufficient_evidence" and turn3.source_ids == []
    assert len(llm.requests) == llm_calls_before_empty

    # Turn 4 selects doc_a again: sees Turn 1 (doc_a), excludes Turn 2 (doc_b).
    turn4 = runtime.ask(
        RetrievalQuery(text="Remind me about it.", top_k=5, min_score=-1, source_ids=[doc_a.source.id]),
        conversation_id=chat.id,
    )
    assert turn4.success and turn4.source_ids == [doc_a.source.id]
    assert seen_histories[2][0] is not None
    history_text = json.dumps(seen_histories[2][0])
    assert "What calibration token exists?" in history_text
    assert "What about its telemetry plots?" not in history_text

    # Persisted conversation messages retain source_ids in result_json.
    detail = runtime.get_conversation(chat.id)
    assistant_results = [m.result for m in detail.messages if m.role.value == "assistant"]
    assert [r["source_ids"] for r in assistant_results] == [
        [doc_a.source.id], [doc_b.source.id], [], [doc_a.source.id],
    ]

    # Ideas mode also persists source_ids in result_json and excludes unselected sources.
    ideas_conv = runtime.create_conversation(ConversationCreate(mode=ConversationMode.IDEAS))
    scoped_ideas_ids = [doc_b.source.id, doc_c.source.id]
    ideas_res = runtime.rank(
        RetrievalQuery(text="Generate Python workshop ideas.", top_k=5, min_score=-1, source_ids=scoped_ideas_ids),
        conversation_id=ideas_conv.id,
    )
    assert ideas_res.status == "ranked" and ideas_res.source_ids == scoped_ideas_ids
    assert {s.source_id for s in ideas_res.sources} <= set(scoped_ideas_ids)
    assert doc_a.source.id not in {c.source_id for c in ideas_res.retrieved_context}
    ideas_detail = runtime.get_conversation(ideas_conv.id)
    assert ideas_detail.messages[1].result["source_ids"] == scoped_ideas_ids
    runtime.close()


def test_runtime_allows_browsing_and_renaming_during_generation_and_blocks_active_delete(database, service, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    import pytest
    from app.core.errors import ConflictError
    from app.domain.conversation_schemas import ConversationUpdate

    add_document(service, "Python programming relies on clear modular functions.")
    retriever = SemanticRetriever(service, FakeEmbedding(), cache_path=tmp_path / "concurrency.npz")
    retriever.prepare()

    entered, release = Event(), Event()

    def slow_answer(request):
        entered.set()
        assert release.wait(5)
        return answer_from_evidence(request)

    llm = FakeLLM(INTERPRETATION, slow_answer)
    runtime = IntelligenceRuntime(
        database, retriever, retriever.prepare(), llm, AnswerService(retriever, llm), None, None, None,
    )
    active = runtime.create_conversation(ConversationCreate(mode=ConversationMode.CHAT))
    older = runtime.create_conversation(ConversationCreate(mode=ConversationMode.CHAT, title="Older Archive Chat"))

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(
            lambda: runtime.ask(
                RetrievalQuery(text="How does Python modularize code?", min_score=-1),
                conversation_id=active.id,
                original_message="How does Python modularize code?",
            )
        )
        try:
            assert entered.wait(5)
            # Independent read-only queries and safe metadata renames succeed while generation runs.
            listed = runtime.list_conversations(page=1, page_size=20, search="Older")
            assert [item.id for item in listed["items"]] == [older.id]
            fetched = runtime.get_conversation(older.id)
            assert fetched.title == "Older Archive Chat"

            renamed = runtime.update_conversation(active.id, ConversationUpdate(title="User Manual Title"))
            assert renamed.title == "User Manual Title"

            # Deleting the active generating conversation is blocked cleanly.
            with pytest.raises(ConflictError) as exc:
                runtime.delete_conversation(active.id)
            assert exc.value.code == "conversation_busy"
        finally:
            release.set()
        result = future.result(timeout=5)

    assert result.success
    # Manual rename performed during generation is preserved on completion.
    assert result.conversation_title == "User Manual Title"
    assert runtime.get_conversation(active.id).title == "User Manual Title"
    runtime.close()
