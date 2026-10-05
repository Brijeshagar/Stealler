import io
import zipfile
from unittest.mock import patch

import numpy as np
import pytest

from app.core.types import SourceStatus, SourceType
from app.domain.schemas import DocumentLocation, NormalizedDocument, SourceError
from app.retrieval.cache import load_cache, save_cache
from app.retrieval.chunking import ChunkingConfig, chunk_document
from app.retrieval.contracts import IntelligenceError, RetrievalQuery
from app.retrieval.embeddings import unit_vectors
from app.retrieval.semantic import SemanticRetriever
from app.retrieval.vectors import FaissVectorIndex
from tests.intelligence_fakes import FakeEmbedding, add_document


def test_exact_faiss_cosine_and_top_k():
    index = FaissVectorIndex()
    index.build(np.array([[3, 0], [0, 4], [1, 1]], dtype=np.float32))
    matches = index.search(np.array([[2, 0]], dtype=np.float32), 2)
    assert [index for index, score in matches] == [0, 2]
    assert matches[0][1] == pytest.approx(1)
    assert matches[1][1] == pytest.approx(2 ** -0.5)
    assert len(index.search(np.array([[1, 1]], dtype=np.float32), 50)) == 3


@pytest.mark.parametrize("vectors", [np.array([[0., 0.]]), np.array([[np.nan, 1]]), np.array([[np.inf, 1]]), np.array([1, 2]), np.zeros((1, 0)), np.array([[1e38, 1e38]])])
def test_invalid_embedding_vectors(vectors):
    with np.errstate(over="ignore"):
        with pytest.raises(IntelligenceError):
            unit_vectors(vectors)


def test_invalid_embedding_dimension():
    index = FaissVectorIndex()
    index.build(np.array([[1, 1]], dtype=np.float32))
    with pytest.raises(IntelligenceError, match="dimensions"):
        index.search(np.array([[1, 1, 1]], dtype=np.float32), 1)


@pytest.mark.parametrize("top_k", [0, -1, 51])
def test_invalid_top_k(top_k):
    with pytest.raises(ValueError):
        RetrievalQuery(text="question", top_k=top_k)


def test_metadata_cache_reopen_and_no_plaintext_duplication(service, tmp_path):
    doc = add_document(service)
    add_document(service, "Education improves access to classroom materials.", url="https://example.com/education")
    cache = tmp_path / "index.npz"
    embedding = FakeEmbedding()
    retriever = SemanticRetriever(service, embedding, cache_path=cache)
    assert retriever.prepare()["reused_cache"] is False
    result = retriever.retrieve(RetrievalQuery(text="Python", top_k=1))
    chunk = result.chunks[0]
    assert chunk.document_id == doc.document.id and chunk.source_id == doc.source.id
    assert chunk.original_url == doc.source.original_url and chunk.source_type == SourceType.WEBSITE
    assert chunk.title == "Learning" and chunk.text == doc.document.content
    assert chunk.score == pytest.approx(1) and chunk.content_hash == doc.document.content_hash
    manifest, vectors = load_cache(cache)
    assert all("text" not in item for item in manifest["chunks"])
    new_embedding = FakeEmbedding()
    reopened = SemanticRetriever(service, new_embedding, cache_path=cache)
    assert reopened.prepare()["reused_cache"] is True and new_embedding.document_calls == []
    assert reopened.retrieve(RetrievalQuery(text="Python", top_k=1)).chunks == result.chunks


def test_timestamps_unicode_offsets_and_provenance(service):
    text = "[start=12.5s duration=2.0s]\nPython café 日本語\n\n[start=2.0s duration=1.0s]\nEducation matters."
    boundary = text.index("\n\n")
    locations = [DocumentLocation(start_offset=0, end_offset=boundary, start_seconds=12.5, end_seconds=14.5),
                 DocumentLocation(start_offset=boundary + 2, end_offset=len(text), start_seconds=2, end_seconds=3)]
    doc = add_document(service, text, url="https://youtu.be/AbCdEfGh_12", source_type=SourceType.YOUTUBE, locations=locations)
    retriever = SemanticRetriever(service, FakeEmbedding())
    retriever.prepare()
    chunk = retriever.retrieve(RetrievalQuery(text="Python", min_score=0)).chunks[0]
    assert chunk.locations == locations
    assert chunk.timestamp_url == "https://www.youtube.com/watch?v=AbCdEfGh_12&t=2s"
    assert chunk.original_url == "https://youtu.be/AbCdEfGh_12"
    assert chunk.text == doc.document.content[chunk.start_offset:chunk.end_offset]


def test_token_bounded_chunks_cover_original_content(service):
    text = "日本語 café. Python code:\n    print('hello')\n\n" * 15
    completed = add_document(service, text)
    embedding = FakeEmbedding(max_chars=120)
    chunks = chunk_document(completed.source, completed.document, embedding, ChunkingConfig())
    covered = set()
    for chunk in chunks:
        assert embedding.fits(text[chunk.start_offset:chunk.end_offset])
        covered.update(range(chunk.start_offset, chunk.end_offset))
    assert covered == set(range(len(text)))
    assert chunks == chunk_document(completed.source, completed.document, embedding, ChunkingConfig())


@pytest.mark.parametrize("change", ["update", "delete", "title"])
def test_stale_index_never_returns_superseded_or_deleted_data(service, tmp_path, change):
    completed = add_document(service)
    retriever = SemanticRetriever(service, FakeEmbedding(), cache_path=tmp_path / "cache.npz")
    retriever.prepare()
    if change == "delete":
        service.delete_source(completed.source.id)
    elif change == "title":
        # Document title is immutable; use a real content version for the corpus fingerprint.
        service.transition_source(completed.source.id, SourceStatus.PENDING)
        service.transition_source(completed.source.id, SourceStatus.PROCESSING)
        service.complete_source(completed.source.id, NormalizedDocument(content="New Python evidence", title="New title"))
    else:
        service.transition_source(completed.source.id, SourceStatus.PENDING)
        service.transition_source(completed.source.id, SourceStatus.PROCESSING)
        service.complete_source(completed.source.id, NormalizedDocument(content="New Python evidence"))
    with pytest.raises(IntelligenceError, match="changed"):
        retriever.retrieve(RetrievalQuery(text="Python"))
    assert retriever.prepare()["reused_cache"] is False
    chunks = retriever.retrieve(RetrievalQuery(text="Python")).chunks
    assert not chunks if change == "delete" else chunks[0].document_id != completed.document.id


def test_failed_refresh_still_searches_last_success(service):
    completed = add_document(service)
    retriever = SemanticRetriever(service, FakeEmbedding())
    retriever.prepare()
    service.transition_source(completed.source.id, SourceStatus.PENDING)
    service.transition_source(completed.source.id, SourceStatus.PROCESSING)
    service.transition_source(completed.source.id, SourceStatus.FAILED, error=SourceError(code="network", message="Unavailable"))
    assert retriever.retrieve(RetrievalQuery(text="Python")).chunks[0].document_id == completed.document.id


def test_embedding_changes_invalidate_cache_and_live_index(service, tmp_path):
    add_document(service)
    embedding = FakeEmbedding()
    retriever = SemanticRetriever(service, embedding, cache_path=tmp_path / "cache.npz")
    retriever.prepare()
    embedding.name = "fake-v2"
    with pytest.raises(IntelligenceError, match="changed"):
        retriever.retrieve(RetrievalQuery(text="Python"))
    assert retriever.prepare()["reused_cache"] is False


def test_empty_corpus_and_threshold(service):
    retriever = SemanticRetriever(service, FakeEmbedding())
    assert retriever.prepare()["chunks"] == 0
    assert retriever.retrieve(RetrievalQuery(text="Python")).chunks == []
    add_document(service)
    retriever.prepare()
    assert retriever.retrieve(RetrievalQuery(text="education", min_score=0.5)).chunks == []


def test_no_partial_publish_when_embedding_fails_or_corpus_changes(service, tmp_path):
    completed = add_document(service)
    path = tmp_path / "cache.npz"
    embedding = FakeEmbedding()
    retriever = SemanticRetriever(service, embedding, cache_path=path)
    retriever.prepare()
    before = path.read_bytes()
    with patch.object(embedding, "embed_documents", side_effect=IntelligenceError("embedding_failed", "failed")):
        with pytest.raises(IntelligenceError):
            retriever.prepare(rebuild=True)
    assert path.read_bytes() == before
    original = embedding.embed_documents

    def delete_during_build(texts):
        service.delete_source(completed.source.id)
        return original(texts)

    with patch.object(embedding, "embed_documents", side_effect=delete_during_build):
        with pytest.raises(IntelligenceError, match="changed"):
            retriever.prepare(rebuild=True)
    assert path.read_bytes() == before


def test_identical_chunks_embedded_once_but_preserve_both_origins(service):
    add_document(service)
    add_document(service, url="https://other.example/python")
    embedding = FakeEmbedding()
    retriever = SemanticRetriever(service, embedding)
    retriever.prepare()
    assert len(embedding.document_calls[0]) == 1
    assert len(retriever.retrieve(RetrievalQuery(text="Python")).chunks) == 2


def test_corrupt_cache_refused_and_explicit_rebuild(service, tmp_path):
    add_document(service)
    path = tmp_path / "cache.npz"
    path.write_bytes(b"not an index")
    retriever = SemanticRetriever(service, FakeEmbedding(), cache_path=path)
    with pytest.raises(IntelligenceError, match="rebuild"):
        retriever.prepare()
    assert retriever.prepare(rebuild=True)["reused_cache"] is False


def test_corrupt_references_are_not_used(service, tmp_path):
    add_document(service)
    path = tmp_path / "cache.npz"
    retriever = SemanticRetriever(service, FakeEmbedding(), cache_path=path)
    retriever.prepare()
    manifest, vectors = load_cache(path)
    manifest["chunks"][0]["document_id"] = "invented"
    save_cache(path, manifest, vectors)
    with pytest.raises(IntelligenceError):
        retriever.prepare()


def test_atomic_cache_write_failure_preserves_old_file(service, tmp_path):
    add_document(service)
    path = tmp_path / "cache.npz"
    retriever = SemanticRetriever(service, FakeEmbedding(), cache_path=path)
    retriever.prepare()
    before = path.read_bytes()
    with patch("app.retrieval.cache.os.replace", side_effect=OSError):
        with pytest.raises(IntelligenceError):
            retriever.prepare(rebuild=True)
    assert path.read_bytes() == before and not list(tmp_path.glob("*.tmp"))


def test_query_and_corpus_limits(service):
    add_document(service, "Python. " * 100)
    retriever = SemanticRetriever(service, FakeEmbedding(max_chars=100), chunking=ChunkingConfig(max_chunks=1))
    with pytest.raises(IntelligenceError, match="chunk limit"):
        retriever.prepare()
    retriever = SemanticRetriever(service, FakeEmbedding(max_chars=100))
    retriever.prepare()
    with pytest.raises(IntelligenceError, match="shorter"):
        retriever.retrieve(RetrievalQuery(text="x" * 101))


def test_cache_rejects_oversized_npy_shape_before_allocation(tmp_path):
    path = tmp_path / "malicious.npz"
    header = io.BytesIO()
    np.lib.format.write_array_header_1_0(header, {"descr": "<f4", "fortran_order": False, "shape": (10**12, 384)})
    manifest = io.BytesIO()
    np.save(manifest, np.frombuffer(b"{}", dtype=np.uint8))
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("manifest.npy", manifest.getvalue())
        archive.writestr("vectors.npy", header.getvalue())
    with patch("app.retrieval.cache.np.load", side_effect=AssertionError("must validate before allocation")):
        with pytest.raises(IntelligenceError):
            load_cache(path)


def test_cache_never_unpickles(tmp_path):
    path = tmp_path / "objects.npz"
    np.savez(path, manifest=np.frombuffer(b"{}", dtype=np.uint8), vectors=np.array([[object()]], dtype=object))
    with pytest.raises(IntelligenceError):
        load_cache(path)
