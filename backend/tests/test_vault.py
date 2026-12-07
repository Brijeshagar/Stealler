"""The Vault API reuses SQLite services and only exposes bounded views."""

import asyncio
from collections.abc import Callable, Iterator

import pytest
from fastapi.testclient import TestClient as ASGIClient

from app.api.config import ApiSettings
from app.api.main import create_app
from app.core.types import SourceStatus, SourceType
from app.domain.schemas import NormalizedDocument, SourceCreate
from app.domain.sources import SourceService
from app.retrieval.contracts import IntelligenceError, RetrievalQuery
from app.retrieval.runtime import IntelligenceRuntime, IntelligenceRuntimeConfig
from app.retrieval.semantic import SemanticRetriever
from tests.intelligence_fakes import FakeEmbedding


@pytest.fixture
def network_guard_setup() -> Iterator[asyncio.SelectorEventLoop]:
    loop = asyncio.SelectorEventLoop()
    try:
        yield loop
    finally:
        loop.close()


@pytest.fixture
def api_client(network_guard_setup: asyncio.SelectorEventLoop) -> Callable:
    return lambda app: ASGIClient(app, backend_options={"loop_factory": lambda: network_guard_setup})


def add_source(service, *, url, content, title, source_type=SourceType.WEBSITE,
               metadata=None, locations=None):
    source = service.create_source(SourceCreate(
        source_type=source_type, original_url=url, title=title, metadata=metadata or {},
    ))
    service.transition_source(source.id, SourceStatus.PROCESSING)
    completed = service.complete_source(source.id, NormalizedDocument(
        content=content, title=title, metadata={"origin": "fixture"},
        locations=locations or [],
    ))
    return source, completed.document


def make_runtime(database, service, tmp_path):
    retriever = SemanticRetriever(service, FakeEmbedding(), cache_path=tmp_path / "vault.npz")
    index = retriever.prepare()
    return IntelligenceRuntime(database, retriever, index, None, None, None, None, None)


def client_for(runtime, api_client):
    settings = ApiSettings(runtime=IntelligenceRuntimeConfig(ollama_model="test-model"))
    return api_client(create_app(settings, runtime_factory=lambda _: runtime))


def test_source_listing_pagination_search_filters_and_no_content(database, service, tmp_path, api_client):
    add_source(service, url="https://example.com/alpha", content="ALPHA PRIVATE CONTENT " * 20,
               title="Alpha source")
    add_source(service, url="https://www.youtube.com/watch?v=rfscVS0vtbw", content="Beta content " * 20,
               title="Beta source", source_type=SourceType.YOUTUBE)
    runtime = make_runtime(database, service, tmp_path)
    with client_for(runtime, api_client) as client:
        first = client.get("/api/v1/sources?page=1&page_size=1&sort_by=title&sort_order=asc")
        assert first.status_code == 200
        body = first.json()
        assert body["total"] == 2 and body["page"] == 1 and body["page_size"] == 1
        assert body["has_next"] and body["items"][0]["title"] == "Alpha source"
        assert body["items"][0]["indexed_chunk_count"] > 0
        assert "content" not in body["items"][0] and "file_identity" not in body["items"][0]
        next_page = client.get("/api/v1/sources?page=2&page_size=1&sort_by=title&sort_order=asc").json()
        assert next_page["items"][0]["title"] == "Beta source" and not next_page["has_next"]
        filtered = client.get("/api/v1/sources?source_type=youtube&status=completed&search=beta")
        assert filtered.status_code == 200 and filtered.json()["total"] == 1
        assert filtered.json()["items"][0]["source_type"] == "youtube"
        assert "ALPHA PRIVATE CONTENT" not in first.text


def test_source_details_versions_preview_is_bounded_and_document_scoped(database, service, tmp_path, api_client):
    source, first = add_source(service, url="https://example.com/revisions", content="A" * 5000,
                               title="Revisions", metadata={"category": "research"})
    service.transition_source(source.id, SourceStatus.PENDING)
    service.transition_source(source.id, SourceStatus.PROCESSING)
    second = service.complete_source(source.id, NormalizedDocument(content="B" * 200, title="Revisions" )).document
    runtime = make_runtime(database, service, tmp_path)
    with client_for(runtime, api_client) as client:
        detail = client.get(f"/api/v1/sources/{source.id}")
        assert detail.status_code == 200
        assert detail.json()["metadata"] == {"category": "research"}
        assert detail.json()["latest_version"] == 2 and detail.json()["document_count"] == 2
        versions = client.get(f"/api/v1/sources/{source.id}/documents?page_size=1").json()
        assert versions["total"] == 2 and versions["items"][0]["id"] == second.id
        assert versions["items"][0]["is_active"]
        assert "content" not in versions["items"][0]
        preview = client.get(
            f"/api/v1/sources/{source.id}/documents/{first.id}/preview?offset=4500&limit=4000"
        )
        assert preview.status_code == 200
        assert preview.json()["text"] == "A" * 500 and preview.json()["has_more"] is False
        assert preview.json()["total_characters"] == 5000
        assert client.get(f"/api/v1/sources/{source.id}/documents/{first.id}/preview?limit=4001").status_code == 422
        assert client.get(f"/api/v1/sources/{source.id}/documents/not-this-source/preview").status_code == 404


def test_indexed_chunks_keep_provenance_and_youtube_timestamps(database, service, tmp_path, api_client):
    source, document = add_source(
        service, url="https://www.youtube.com/watch?v=rfscVS0vtbw", content="Python segment " * 90,
        title="Python lesson", source_type=SourceType.YOUTUBE,
        locations=[{
            "start_offset": 0, "end_offset": len("Python segment " * 90),
            "start_seconds": 75.5, "end_seconds": 90.0,
        }],
    )
    runtime = make_runtime(database, service, tmp_path)
    with client_for(runtime, api_client) as client:
        response = client.get(f"/api/v1/sources/{source.id}/chunks?page_size=1")
        assert response.status_code == 200
        body = response.json()
        assert body["total"] > 1 and body["has_next"]
        chunk = body["items"][0]
        assert chunk["source_id"] == source.id and chunk["document_id"] == document.id
        assert chunk["text"] == document.content[chunk["start_offset"]:chunk["end_offset"]]
        assert chunk["locations"][0]["start_seconds"] == 75.5
        assert chunk["timestamp_url"].endswith("&t=75s")
        old_version = client.get(
            f"/api/v1/sources/{source.id}/chunks?document_id={document.id}&page_size=1"
        ).json()
        assert old_version["total"] == len(runtime.retriever.references)


def test_metadata_update_and_scoped_delete_rebuild_index_and_keep_shared_content(
    database, service, tmp_path, api_client,
):
    text = "Shared source knowledge used by two registered webpages. " * 10
    first, first_doc = add_source(service, url="https://example.com/shared-a", content=text, title="Shared A")
    second, second_doc = add_source(service, url="https://example.org/shared-b", content=text, title="Shared B")
    assert first_doc.content_hash == second_doc.content_hash
    runtime = make_runtime(database, service, tmp_path)
    with client_for(runtime, api_client) as client:
        updated = client.patch(f"/api/v1/sources/{first.id}", json={
            "title": "Updated label", "metadata": {"category": "reference"},
        })
        assert updated.status_code == 200 and updated.json()["index_ready"]
        assert updated.json()["source"]["metadata"] == {"category": "reference"}
        deleted = client.delete(f"/api/v1/sources/{first.id}")
        assert deleted.status_code == 200 and deleted.json()["deleted"] and deleted.json()["index_ready"]
        assert deleted.json()["source_id"] == first.id
        assert client.get(f"/api/v1/sources/{first.id}").status_code == 404
        assert client.get(f"/api/v1/sources/{second.id}").status_code == 200
        assert service.get_document(second_doc.id).content == text
        assert all(reference.source_id != first.id for reference in runtime.retriever.references)
        assert service.find_duplicate_documents(text)
        assert runtime.retriever.retrieve(RetrievalQuery(text="shared source", min_score=-1)).chunks


def test_delete_rebuild_failure_marks_index_unready_and_never_serves_stale_refs(
    database, service, tmp_path, api_client,
):
    source, _ = add_source(service, url="https://example.com/delete-fails-index", content="Knowledge " * 30,
                           title="Index retry")
    runtime = make_runtime(database, service, tmp_path)
    runtime.retriever.prepare = lambda **_: (_ for _ in ()).throw(RuntimeError("private failure detail"))
    with client_for(runtime, api_client) as client:
        response = client.delete(f"/api/v1/sources/{source.id}")
        assert response.status_code == 200
        assert response.json()["deleted"] and not response.json()["index_ready"]
        assert "private" not in response.text.lower()
        with pytest.raises(IntelligenceError, match="Index is absent or the knowledge base or embedding model changed"):
            runtime.retriever.retrieve(RetrievalQuery(text="knowledge", min_score=-1))
