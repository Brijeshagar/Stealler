"""Real ingestion/storage/index composition, only transport and AI providers faked."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock

import pytest

from app.retrieval.answering import AnswerService
from app.retrieval.contracts import IntelligenceError, RetrievalQuery
from app.retrieval.hybrid import HybridRetriever
from app.retrieval.runtime import IntelligenceRuntime
from app.retrieval.semantic import SemanticRetriever
from tests.intelligence_fakes import FakeEmbedding, FakeLLM, INTERPRETATION, answer_from_evidence
from tests.test_webpage_ingestion import ingestor as web_ingestor
from tests.web_fakes import FakeResponse, FakeTransport
from tests.youtube_fakes import URL, VIDEO_ID, ingestor as youtube_ingestor, responses


def make_runtime(database, service, tmp_path):
    semantic = SemanticRetriever(service, FakeEmbedding(), cache_path=tmp_path / "runtime.npz")
    retriever = HybridRetriever(semantic)
    llm = FakeLLM(INTERPRETATION, answer_from_evidence)
    return IntelligenceRuntime(
        database, retriever, retriever.prepare(), llm, AnswerService(retriever, llm), None, None, None,
    )


def test_web_ingestion_refresh_reuse_versioning_and_stored_evidence(database, service, tmp_path, public_dns, article_html):
    runtime = make_runtime(database, service, tmp_path)
    runtime.webpage_ingestion = web_ingestor(service, FakeResponse(article_html), FakeResponse(article_html),
                                           FakeResponse(article_html.replace(b"Researchers collect", b"Researchers now collect")))
    original_retriever = runtime.retriever
    first = runtime.ingest_source("webpage", "https://example.com/article#first")
    assert first.success and first.ready_for_questions and first.chunk_count > 0
    assert first.integrity_verified and first.compression_algorithm == "zlib"
    assert first.canonical_url == "https://example.com/article"
    assert first.metadata["canonical_url"] == "https://example.com/articles/knowledge"
    assert first.title == "Preserving useful knowledge"
    calls = len(runtime.retriever.embedding.document_calls)
    repeated = runtime.ingest_source("webpage", "https://example.com/article#alias")
    assert repeated.reused_source and repeated.reused_document and repeated.version == 1
    assert repeated.document_id == first.document_id and repeated.original_url == first.original_url
    assert len(runtime.retriever.embedding.document_calls) == calls
    changed = runtime.ingest_source("webpage", "https://example.com/article")
    assert changed.version == 2 and not changed.reused_document and changed.ready_for_questions
    assert runtime.retriever is original_retriever
    assert all(ref.document_id == changed.document_id for ref in runtime.retriever.references)
    assert service.get_document(first.document_id).content_hash == first.content_hash
    answer = runtime.ask(RetrievalQuery(text="Preserving knowledge", min_score=-1))
    assert answer.success and answer.sources[0].document_id == changed.document_id
    assert answer.sources[0].quote in service.get_document(changed.document_id).content


def test_youtube_ingestion_shares_runtime_preserves_timestamps(database, service, tmp_path, public_dns):
    runtime = make_runtime(database, service, tmp_path)
    segments = [("Python variables store values.", 45.5, 4.25)]
    runtime.youtube_ingestion = youtube_ingestor(service, FakeTransport(*responses(segments=segments), *responses(segments=segments)))
    original = f"https://youtu.be/{VIDEO_ID}?t=45"
    first = runtime.ingest_source("youtube", original)
    second = runtime.ingest_source("youtube", URL)
    assert first.ready_for_questions and first.chunk_count == 1
    assert second.reused_document and second.original_url == original
    assert second.canonical_url == URL and second.document_id == first.document_id
    assert service.get_document(first.document_id).locations[0].start_seconds == 45.5
    answer = runtime.ask(RetrievalQuery(text="Python variables"))
    assert answer.success and answer.sources[0].timestamp_url.endswith("&t=45s")


@pytest.mark.parametrize("kind,url", [("webpage", "http://127.0.0.1"), ("webpage", "file:///private"),
                                      ("youtube", "https://example.com/watch?v=abcdefghijk")])
def test_invalid_destination_never_extracts_or_indexes(database, service, tmp_path, kind, url):
    runtime = make_runtime(database, service, tmp_path)
    runtime.retriever.prepare = Mock()
    ingestion = runtime.webpage_ingestion if kind == "webpage" else runtime.youtube_ingestion
    ingestion.adapter = Mock()
    result = runtime.ingest_source(kind, url)
    assert not result.success and not result.ready_for_questions
    ingestion.adapter.extract.assert_not_called()
    runtime.retriever.prepare.assert_not_called()
    assert not service.list_sources()


def test_fetch_failure_does_not_refresh_or_call_model(database, service, tmp_path, public_dns):
    runtime = make_runtime(database, service, tmp_path)
    runtime.webpage_ingestion = web_ingestor(service, OSError("Private network details"))
    runtime.retriever.prepare = Mock()
    result = runtime.ingest_source("webpage", "https://example.com/article")
    assert not result.success and result.status == "failed" and result.failure_recorded
    runtime.retriever.prepare.assert_not_called()
    assert runtime.llm.requests == []


@pytest.mark.parametrize("failure", [IntelligenceError("embedding_unavailable", "Private details"), RuntimeError("Private path")])
def test_index_failure_keeps_committed_document_and_retry_recovers(database, service, tmp_path, public_dns, article_html, failure):
    runtime = make_runtime(database, service, tmp_path)
    runtime.webpage_ingestion = web_ingestor(service, FakeResponse(article_html), FakeResponse(article_html))
    prepare = runtime.retriever.prepare
    runtime.retriever.prepare = Mock(side_effect=failure)
    result = runtime.ingest_source("webpage", "https://example.com/article")
    assert result.success and not result.ready_for_questions and result.chunk_count is None
    assert result.status == "completed" and result.index_error
    assert "Private" not in result.model_dump_json()
    assert service.get_document(result.document_id).content_hash == result.content_hash
    runtime.retriever.prepare = prepare
    retry = runtime.ingest_source("webpage", "https://example.com/article")
    assert retry.ready_for_questions and retry.reused_document and retry.document_id == result.document_id


def test_busy_ingestion_blocks_queries_and_other_ingestions_then_releases(database, service, tmp_path, public_dns, article_html):
    runtime = make_runtime(database, service, tmp_path)
    runtime.webpage_ingestion = web_ingestor(service, FakeResponse(article_html))
    entered, release = Event(), Event()
    prepare = runtime.retriever.prepare

    def blocked_prepare():
        entered.set()
        assert release.wait(5)
        return prepare()

    runtime.retriever.prepare = blocked_prepare
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(runtime.ingest_source, "webpage", "https://example.com/article")
        try:
            assert entered.wait(5)
            for operation in (lambda: runtime.ask(RetrievalQuery(text="Python")),
                              lambda: runtime.rank(RetrievalQuery(text="Python")),
                              lambda: runtime.ingest_source("youtube", URL)):
                with pytest.raises(IntelligenceError, match="Another local request"):
                    operation()
        finally:
            release.set()
        assert future.result(timeout=5).ready_for_questions
    assert runtime.ask(RetrievalQuery(text="Preserving knowledge", min_score=-1)).success
