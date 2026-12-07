import json

import pytest

from app.core.types import SourceStatus, SourceType
from app.domain.conversation_schemas import ConversationContextMessage
from app.domain.schemas import DocumentLocation, NormalizedDocument, SourceCreate
from app.retrieval.answering import AnswerService
from app.retrieval.contracts import (
    IntelligenceError, RetrievalQuery, RetrievalResult, RetrievedChunk,
)
from app.retrieval.hybrid import HybridRetriever
from app.retrieval.keyword import KeywordRetriever, fts_query
from app.retrieval.semantic import SemanticRetriever
from tests.intelligence_fakes import FakeEmbedding, FakeLLM, add_document, answer_from_evidence, contextual_understanding


def hybrid(service, *, mode="hybrid", embedding=None, **options):
    embedding = embedding or FakeEmbedding()
    semantic = SemanticRetriever(service, embedding)
    return HybridRetriever(semantic, mode=mode, **options)


def add(service, text, url):
    source = service.create_source(SourceCreate(source_type=SourceType.WEBSITE, original_url=url))
    service.transition_source(source.id, SourceStatus.PROCESSING)
    return service.complete_source(source.id, NormalizedDocument(content=text, title="Reference"))


def test_keyword_only_finds_exact_technical_identifier_and_resolves_canonical_text(service):
    document = add(service, "The function sqlite3_prepare_v2 compiles an SQL statement safely.",
                   "https://example.com/sqlite")
    retriever = hybrid(service, mode="keyword")
    retriever.prepare()

    result = retriever.retrieve(RetrievalQuery(text="sqlite3_prepare_v2", min_score=0.99))

    assert len(result.chunks) == 1
    chunk = result.chunks[0]
    assert chunk.text == document.document.content[chunk.start_offset:chunk.end_offset]
    assert chunk.chunk_id and chunk.document_id == document.document.id and chunk.source_id == document.source.id
    assert chunk.retrieval_methods == ["keyword"] and chunk.score == 0
    assert result.strategy == "sqlite-fts5"


def test_semantic_only_mode_keeps_existing_cosine_behavior(service):
    add_document(service)
    retriever = hybrid(service, mode="semantic")
    retriever.prepare()

    result = retriever.retrieve(RetrievalQuery(text="Python", min_score=0.5))

    assert result.strategy.startswith("semantic-cosine/")
    assert result.chunks and result.chunks[0].score >= 0.5


def test_hybrid_reports_both_methods_and_reciprocal_rank_order(service):
    add(service, "Python privacy reference and shared topic.", "https://example.com/a")
    add(service, "Python privacy shared topic plus education.", "https://example.com/b")
    retriever = hybrid(service)
    retriever.prepare()

    result = retriever.retrieve(RetrievalQuery(text="Python privacy", top_k=5, min_score=-1))

    assert result.strategy == "hybrid-rrf"
    assert result.method_diagnostics["rrf"]["algorithm"] == "reciprocal-rank-fusion"
    assert result.method_diagnostics["unique_candidates"] >= len(result.chunks)
    assert all(chunk.fusion_score is not None for chunk in result.chunks)
    assert all(chunk.retrieval_methods for chunk in result.chunks)
    assert any(chunk.retrieval_methods == ["semantic", "keyword"] for chunk in result.chunks)


def _chunk(identifier: str, score: float) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=identifier, source_id=f"source-{identifier}", document_id=f"doc-{identifier}",
        content_hash="a" * 64, start_offset=0, end_offset=20,
        source_type=SourceType.WEBSITE, original_url=f"https://example.com/{identifier}",
        title=identifier, text=f"Evidence for {identifier}.", score=score,
    )


def _result(chunks: list[RetrievedChunk]) -> RetrievalResult:
    return RetrievalResult(query="question", chunks=chunks, corpus_fingerprint="f" * 64,
                           embedding_identity={"provider": "fake"})


def test_rrf_weighting_deduplicates_by_chunk_id_and_preserves_method_ranks(service):
    retriever = hybrid(service, semantic_weight=2, keyword_weight=1, rrf_constant=10)
    semantic = _result([_chunk("a", .9), _chunk("b", .8)])
    keyword = _result([_chunk("b", 0), _chunk("a", 0)])

    result = retriever._fuse(RetrievalQuery(text="question", top_k=5), semantic, keyword)

    assert [item.chunk_id for item in result.chunks] == ["a", "b"]
    assert len(result.chunks) == 2
    assert result.chunks[0].fusion_score == pytest.approx(2 / 11 + 1 / 12)
    assert result.chunks[0].semantic_rank == 1 and result.chunks[0].keyword_rank == 2
    assert result.chunks[0].retrieval_methods == ["semantic", "keyword"]
    assert result.chunks[0].score == pytest.approx(.9)


def test_rrf_ties_are_deterministic_by_chunk_id(service):
    retriever = hybrid(service, rrf_constant=10)
    semantic = _result([_chunk("z", .5), _chunk("a", .5)])
    keyword = _result([_chunk("a", 0), _chunk("z", 0)])

    first = retriever._fuse(RetrievalQuery(text="question", top_k=5), semantic, keyword)
    second = retriever._fuse(RetrievalQuery(text="question", top_k=5), semantic, keyword)

    assert [item.chunk_id for item in first.chunks] == ["a", "z"]
    assert [item.chunk_id for item in second.chunks] == ["a", "z"]


def test_keyword_index_rebuild_and_document_supersession(service):
    completed = add_document(service, "alphaonly old-version material", url="https://example.com/version")
    retriever = KeywordRetriever(service, FakeEmbedding())
    retriever.prepare()
    assert retriever.retrieve(RetrievalQuery(text="alphaonly")).chunks

    service.transition_source(completed.source.id, SourceStatus.PENDING)
    service.transition_source(completed.source.id, SourceStatus.PROCESSING)
    current = service.complete_source(completed.source.id, NormalizedDocument(content="betaonly replacement release"))
    with pytest.raises(IntelligenceError, match="changed"):
        retriever.retrieve(RetrievalQuery(text="alphaonly"))
    retriever.prepare(rebuild=True)

    assert retriever.retrieve(RetrievalQuery(text="alphaonly")).chunks == []
    results = retriever.retrieve(RetrievalQuery(text="betaonly")).chunks
    assert len(results) == 1 and results[0].document_id == current.document.id


def test_deletion_refresh_respects_shared_content_references(service):
    first = add(service, "shared_exact_token safety material", "https://example.com/first")
    second = add(service, "shared_exact_token safety material", "https://example.com/second")
    retriever = hybrid(service)
    retriever.prepare()
    initial = retriever.retrieve(RetrievalQuery(text="shared_exact_token", min_score=-1))
    assert {chunk.document_id for chunk in initial.chunks} == {first.document.id, second.document.id}

    service.delete_source(first.source.id)
    with pytest.raises(IntelligenceError, match="changed"):
        retriever.retrieve(RetrievalQuery(text="shared_exact_token"))
    retriever.prepare(rebuild=True)
    remaining = retriever.retrieve(RetrievalQuery(text="shared_exact_token", min_score=-1))
    assert [chunk.document_id for chunk in remaining.chunks] == [second.document.id]
    assert service.get_document(second.document.id).content == "shared_exact_token safety material"


def test_youtube_timestamps_and_locations_survive_keyword_hits(service):
    text = "[start=61.5s duration=2s]\nexact_caption_token spoken by the presenter."
    locations = [DocumentLocation(start_offset=0, end_offset=len(text), start_seconds=61.5, end_seconds=63.5)]
    document = add_document(service, text, url="https://youtu.be/AbCdEfGh_12", source_type=SourceType.YOUTUBE,
                            locations=locations)
    retriever = hybrid(service, mode="keyword")
    retriever.prepare()

    chunk = retriever.retrieve(RetrievalQuery(text="exact_caption_token")).chunks[0]

    assert chunk.document_id == document.document.id and chunk.locations == locations
    assert chunk.text == document.document.content[chunk.start_offset:chunk.end_offset]
    assert chunk.timestamp_url == "https://www.youtube.com/watch?v=AbCdEfGh_12&t=61s"


def test_conversation_resolved_query_uses_hybrid_and_exact_citation(service):
    document = add_document(service, "Python privacy depends on local storage controls.",
                            url="https://example.com/privacy")
    retriever = hybrid(service)
    retriever.prepare()
    interpretation = contextual_understanding("What about privacy for Python?", mention="it", resolved_to="Python")
    llm = FakeLLM(interpretation, answer_from_evidence)
    history = [ConversationContextMessage(role="user", content="Explain Python."),
               ConversationContextMessage(role="assistant", content="Python is a programming language.")]

    answer = AnswerService(retriever, llm).ask(
        RetrievalQuery(text="What about privacy for it?", top_k=5, min_score=-1),
        conversation_history=history,
    )

    assert answer.success and answer.interpretation.requires_context is True
    assert answer.sources and all(item.document_id == document.document.id for item in answer.sources)
    assert all(item.quote in document.document.content for item in answer.sources)
    assert answer.diagnostics["retrieval_strategy"] == "hybrid-rrf"
    assert answer.diagnostics["retrieval_methods"]["rrf"]["algorithm"] == "reciprocal-rank-fusion"
    request = json.loads(llm.requests[1].user)
    assert request["user_request"] == "What about privacy for it?"
    assert request["interpreted_query"]["standalone_query"] == "What about privacy for Python?"


def test_contentless_index_does_not_store_readable_chunk_text(service):
    add_document(service, "private canonical text phrase", url="https://example.com/private")
    retriever = KeywordRetriever(service, FakeEmbedding())
    retriever.prepare()

    assert retriever._fts.execute("SELECT text FROM chunks WHERE rowid = 1").fetchone() == (None,)
    assert fts_query('sqlite3_prepare_v2 OR "quoted"') == '"sqlite3" OR "prepare" OR "v2" OR "or" OR "quoted"'
