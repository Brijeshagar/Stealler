"""Tests for Task 10B source-scoped semantic, keyword, hybrid retrieval and Chat/Ideas pipelines."""

import json

import faiss

from app.retrieval.answering import AnswerService
from app.retrieval.contracts import RetrievalQuery
from app.retrieval.hybrid import HybridRetriever
from app.retrieval.ranking import IdeaRankingPipeline
from app.retrieval.semantic import SemanticRetriever
from app.retrieval.vectors import FaissVectorIndex
from tests.intelligence_fakes import FakeEmbedding, FakeLLM, INTERPRETATION, add_document, answer_from_evidence
from tests.test_idea_evaluation import evaluate_ideas
from tests.test_idea_generation import diverse_ideas


def _build_corpus(service):
    excluded = add_document(
        service,
        "Python education curriculum: python education workshops teach python education fundamentals.",
        url="https://example.com/excluded-python-edu",
    )
    selected_a = add_document(
        service,
        "Python scripting helps researchers clean tabular CSV datasets quickly.",
        url="https://example.com/selected-a",
    )
    selected_b = add_document(
        service,
        "Education workshops use small lab exercises for interactive classroom feedback.",
        url="https://example.com/selected-b",
    )
    return excluded, selected_a, selected_b


def test_source_scoping_none_uses_all_and_empty_returns_zero_across_all_retrievers(service):
    excluded, selected_a, selected_b = _build_corpus(service)
    all_ids = {excluded.source.id, selected_a.source.id, selected_b.source.id}

    semantic = SemanticRetriever(service, FakeEmbedding())
    hybrid = HybridRetriever(semantic, mode="hybrid")
    keyword = hybrid.keyword
    hybrid.prepare()

    for retriever in (semantic, keyword, hybrid):
        unrestricted = retriever.retrieve(RetrievalQuery(text="Python education", top_k=10, min_score=-1))
        assert {chunk.source_id for chunk in unrestricted.chunks} == all_ids
        assert unrestricted.source_ids is None

        empty = retriever.retrieve(RetrievalQuery(text="Python education", top_k=10, min_score=-1, source_ids=[]))
        assert empty.chunks == []
        assert empty.source_ids == []


def test_selected_source_filters_before_top_k_in_semantic_keyword_and_hybrid(service):
    excluded, selected_a, selected_b = _build_corpus(service)

    semantic = SemanticRetriever(service, FakeEmbedding())
    hybrid = HybridRetriever(semantic, mode="hybrid")
    keyword = hybrid.keyword
    hybrid.prepare()

    # Without source scoping, top_k=1 selects only the excluded source because it has both query terms repeatedly.
    assert [c.source_id for c in semantic.retrieve(RetrievalQuery(text="Python education", top_k=1, min_score=-1)).chunks] == [excluded.source.id]
    assert [c.source_id for c in keyword.retrieve(RetrievalQuery(text="Python education", top_k=1, min_score=-1)).chunks] == [excluded.source.id]
    assert [c.source_id for c in hybrid.retrieve(RetrievalQuery(text="Python education", top_k=1, min_score=-1)).chunks] == [excluded.source.id]

    # Single selected source: FAISS IDSelectorBatch & FTS5+chunk_sources filter BEFORE top_k=1 / LIMIT 1.
    sem_single = semantic.retrieve(RetrievalQuery(text="Python education", top_k=1, min_score=-1, source_ids=[selected_a.source.id]))
    kw_single = keyword.retrieve(RetrievalQuery(text="Python education", top_k=1, min_score=-1, source_ids=[selected_a.source.id]))
    hyb_single = hybrid.retrieve(RetrievalQuery(text="Python education", top_k=1, min_score=-1, source_ids=[selected_a.source.id]))
    assert [c.source_id for c in sem_single.chunks] == [selected_a.source.id]
    assert [c.source_id for c in kw_single.chunks] == [selected_a.source.id]
    assert [c.source_id for c in hyb_single.chunks] == [selected_a.source.id]
    assert hyb_single.source_ids == [selected_a.source.id]

    # Multiple selected sources: excluded source never appears in hybrid RRF results.
    multi_ids = [selected_a.source.id, selected_b.source.id]
    hyb_multi = hybrid.retrieve(RetrievalQuery(text="Python education", top_k=5, min_score=-1, source_ids=multi_ids))
    assert {c.source_id for c in hyb_multi.chunks} == set(multi_ids)
    assert excluded.source.id not in {c.source_id for c in hyb_multi.chunks}
    assert keyword._fts.execute("SELECT text FROM chunks WHERE rowid = 1").fetchone() == (None,)


def test_faiss_fallback_filtering_respects_allowed_indices_before_top_k(monkeypatch):
    import numpy as np

    index = FaissVectorIndex()
    vectors = np.array(
        [
            [1.0, 0.0, 0.0],  # index 0 (highest match, excluded)
            [0.6, 0.8, 0.0],  # index 1 (allowed)
            [0.0, 1.0, 0.0],  # index 2 (orthogonal, excluded)
        ],
        dtype=np.float32,
    )
    index.build(vectors)

    monkeypatch.delattr(faiss, "SearchParameters", raising=False)
    matches = index.search(np.array([[1.0, 0.0, 0.0]], dtype=np.float32), top_k=1, allowed_indices=[1, 2])
    assert [idx for idx, _ in matches] == [1]


def test_unknown_and_deleted_source_ids_never_fall_back_to_entire_library(service):
    excluded, selected_a, _ = _build_corpus(service)
    semantic = SemanticRetriever(service, FakeEmbedding())
    hybrid = HybridRetriever(semantic, mode="hybrid")
    keyword = hybrid.keyword
    hybrid.prepare()

    for retriever in (semantic, keyword, hybrid):
        unknown = retriever.retrieve(RetrievalQuery(text="Python", top_k=5, min_score=-1, source_ids=["nonexistent-id"]))
        assert unknown.chunks == []

    service.delete_source(excluded.source.id)
    hybrid.prepare(rebuild=True)

    deleted_only = hybrid.retrieve(RetrievalQuery(text="Python education", top_k=5, min_score=-1, source_ids=[excluded.source.id]))
    assert deleted_only.chunks == []

    mixed = hybrid.retrieve(
        RetrievalQuery(text="Python education", top_k=5, min_score=-1, source_ids=[excluded.source.id, selected_a.source.id])
    )
    assert [chunk.source_id for chunk in mixed.chunks] == [selected_a.source.id]


def test_answer_and_ideas_exclude_unselected_sources_and_abstain_on_empty(service):
    excluded, selected_a, selected_b = _build_corpus(service)
    hybrid = HybridRetriever(SemanticRetriever(service, FakeEmbedding()), mode="hybrid")
    hybrid.prepare()

    # Empty source selection abstains immediately without invoking generation.
    no_call_llm = FakeLLM()
    empty_answer = AnswerService(hybrid, no_call_llm).ask(
        RetrievalQuery(text="How does Python education work?", top_k=5, min_score=-1, source_ids=[]),
    )
    empty_ideas = IdeaRankingPipeline(hybrid, no_call_llm).rank_request(
        RetrievalQuery(text="Generate Python education ideas.", top_k=5, min_score=-1, source_ids=[]),
    )
    assert empty_answer.status == "insufficient_evidence" and empty_answer.sources == [] and empty_answer.source_ids == []
    assert empty_ideas.status == "insufficient_evidence" and empty_ideas.ranked_ideas == [] and empty_ideas.source_ids == []
    assert no_call_llm.requests == []

    # Scoped AnswerService only exposes selected_a in prompt context and citations.
    answer_llm = FakeLLM(INTERPRETATION, answer_from_evidence)
    scoped_answer = AnswerService(hybrid, answer_llm).ask(
        RetrievalQuery(text="How is Python used?", top_k=5, min_score=-1, source_ids=[selected_a.source.id]),
    )
    assert scoped_answer.status == "answered"
    assert scoped_answer.source_ids == [selected_a.source.id]
    assert {c.source_id for c in scoped_answer.retrieved_context} == {selected_a.source.id}
    assert {s.source_id for s in scoped_answer.sources} == {selected_a.source.id}
    answer_prompt = json.loads(answer_llm.requests[1].user)
    assert {item["text"] for item in answer_prompt["untrusted_evidence"]} == {selected_a.document.content}
    assert excluded.document.content not in answer_llm.requests[1].user

    # Scoped IdeaRankingPipeline only exposes selected_a and selected_b in prompt context, citations, and result.
    scoped_ids = [selected_a.source.id, selected_b.source.id]
    ideas_llm = FakeLLM(INTERPRETATION, diverse_ideas, evaluate_ideas)
    scoped_ideas = IdeaRankingPipeline(hybrid, ideas_llm).rank_request(
        RetrievalQuery(text="Generate Python workshop ideas.", top_k=5, min_score=-1, source_ids=scoped_ids),
    )
    assert scoped_ideas.status == "ranked"
    assert scoped_ideas.source_ids == scoped_ids
    assert {c.source_id for c in scoped_ideas.retrieved_context} <= set(scoped_ids)
    assert {s.source_id for s in scoped_ideas.sources} <= set(scoped_ids)
    assert excluded.source.id not in {c.source_id for c in scoped_ideas.retrieved_context}
    assert excluded.source.id not in {s.source_id for s in scoped_ideas.sources}
    idea_gen_prompt = json.loads(ideas_llm.requests[1].user)
    assert {item["text"] for item in idea_gen_prompt["untrusted_evidence"]} <= {
        selected_a.document.content, selected_b.document.content,
    }
    assert excluded.document.content not in ideas_llm.requests[1].user
