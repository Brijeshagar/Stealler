import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy import func, select

from app.core.errors import StorageError
from app.core.normalization import content_hash
from app.core.types import SourceStatus, SourceType
from app.db.database import Database
from app.db.models import StoredContent
from app.db.repositories import SourceRepository
from app.domain.schemas import SourceCreate
from app.domain.sources import SourceService
from app.ingestion.fetching import SafeWebFetcher
from app.ingestion.service import WebpageIngestionService
from app.ingestion.webpage import WebpageAdapter
from tests.web_fakes import FakeResponse, FakeTransport


def ingestor(service: SourceService, *responses: FakeResponse | Exception) -> WebpageIngestionService:
    return WebpageIngestionService(service, WebpageAdapter(SafeWebFetcher(transport=FakeTransport(*responses))))


def test_successful_extraction_persistence_and_exact_readback(
    service: SourceService, database: Database, public_dns: list[str], article_html: bytes,
) -> None:
    result = ingestor(service, FakeResponse(article_html)).ingest("HTTPS://Example.com:443/news#section", allow_network=True)
    assert result.success and result.integrity_verified
    assert result.status == SourceStatus.COMPLETED
    source = service.get_source(result.source_id)
    stored = service.get_document(result.document_id)
    assert source.original_url == "HTTPS://Example.com:443/news#section"
    assert source.canonical_url == "https://example.com/news"
    assert stored.metadata["canonical_url"] == "https://example.com/articles/knowledge"
    assert stored.metadata["declared_canonical_url"] == "/articles/knowledge"
    assert stored.metadata["description"] == "A practical guide to keeping original research text."
    assert stored.metadata["publication_date"] == "2026-01-15"
    assert stored.metadata["publication_date_raw"] == "2026-01-15T09:00:00Z"
    assert stored.metadata["publication_date_is_inferred"] is False
    assert stored.title == source.title == "Preserving useful knowledge"
    assert stored.language == "en"
    assert stored.extractor_name == "trafilatura"
    assert stored.content_hash == content_hash(stored.content)
    assert "# Preserving useful knowledge" in stored.content
    assert "## Store the evidence" in stored.content
    assert 'def preserve(text):\n    if text:\n        return text + "\\n"' in stored.content
    assert "Several websites can publish identical text." in stored.content
    assert "| Lossless compression | Yes |" in stored.content
    assert "Ελληνικά" in stored.content and "日本語" in stored.content
    assert "throw new Error" not in stored.content
    assert stored.metadata["untrusted_source_content"] is True
    assert result.compression_algorithm == "zlib" and result.compressed_bytes < result.uncompressed_bytes
    with database.transaction() as session:
        assert session.scalar(select(func.count()).select_from(StoredContent)) == 1
    database.dispose()
    database.initialize()
    assert SourceService(database).get_document(stored.id).content == stored.content


def test_repeated_and_changed_webpage_versions(service: SourceService, public_dns: list[str], article_html: bytes, database: Database) -> None:
    changed = article_html.replace(b"Researchers collect ideas", b"Researchers now collect NEW evidence and ideas")
    pipeline = ingestor(service, FakeResponse(article_html), FakeResponse(article_html), FakeResponse(changed))
    first = pipeline.ingest("https://example.com/article", allow_network=True)
    repeated = pipeline.ingest("HTTPS://EXAMPLE.COM:443/article#new", allow_network=True)
    updated = pipeline.ingest("https://example.com/article", allow_network=True)
    assert repeated.success and repeated.reused_source and repeated.reused_document
    assert first.source_id == repeated.source_id == updated.source_id
    assert first.document_id == repeated.document_id
    assert updated.success and updated.version == 2 and not updated.reused_document
    assert "NEW evidence" in service.get_document(updated.document_id).content
    assert "NEW evidence" not in service.get_document(first.document_id).content
    assert service.get_active_document(first.source_id).id == updated.document_id
    assert len(service.list_sources()) == 1
    with database.transaction() as session:
        assert session.scalar(select(func.count()).select_from(StoredContent)) == 2


def test_identical_articles_share_text_not_provenance(service: SourceService, database: Database, public_dns: list[str], article_html: bytes) -> None:
    pipeline = ingestor(service, FakeResponse(article_html), FakeResponse(article_html))
    first = pipeline.ingest("https://one.example.com/article", allow_network=True)
    second = pipeline.ingest("https://two.example.com/article", allow_network=True)
    assert first.success and second.success
    assert first.content_hash == second.content_hash
    assert second.duplicate_source_ids == [first.source_id]
    assert first.document_id != second.document_id
    one = service.get_document(first.document_id)
    two = service.get_document(second.document_id)
    assert one.metadata["original_url"] != two.metadata["original_url"]
    assert one.metadata["canonical_url"] != two.metadata["canonical_url"]
    with database.transaction() as session:
        assert session.scalar(select(func.count()).select_from(StoredContent)) == 1


@pytest.mark.parametrize("url", ["file:///secret", "https://", "https://user:password@example.com", "http://127.0.0.1", "http://localhost"])
def test_invalid_urls_create_no_source(service: SourceService, url: str) -> None:
    result = ingestor(service).ingest(url, allow_network=True)
    assert not result.success and result.error is not None and result.source_id is None
    assert service.list_sources() == []


def test_no_network_consent_changes_nothing(service: SourceService) -> None:
    result = ingestor(service).ingest("https://example.com")
    assert result.error.code == "network_consent_required"
    assert service.list_sources() == []


@pytest.mark.parametrize("body", [b"", b"<html><body></body></html>", b"<html><script>window.location='file:///secret';</script></html>"])
def test_unreadable_pages_fail_without_documents(service: SourceService, public_dns: list[str], body: bytes) -> None:
    result = ingestor(service, FakeResponse(body)).ingest("https://example.com", allow_network=True)
    assert not result.success and result.status == SourceStatus.FAILED
    assert result.failure_recorded and result.error.code == "unreadable_page"
    assert service.get_source(result.source_id).last_error_code == "unreadable_page"
    assert service.list_documents(result.source_id) == []


def test_network_failure_retry_and_lifecycle(service: SourceService, public_dns: list[str], article_html: bytes) -> None:
    pipeline = ingestor(service, TimeoutError("private error"), FakeResponse(article_html))
    with patch.object(service, "transition_source", wraps=service.transition_source) as transitions:
        failed = pipeline.ingest("https://example.com", allow_network=True)
        assert [call.args[1] for call in transitions.call_args_list] == [SourceStatus.PROCESSING, SourceStatus.FAILED]
    assert failed.status == SourceStatus.FAILED and failed.error.code == "timeout"
    assert "private" not in failed.error.message
    with patch.object(service, "transition_source", wraps=service.transition_source) as transitions:
        success = pipeline.ingest("https://example.com", allow_network=True)
        assert [call.args[1] for call in transitions.call_args_list] == [SourceStatus.PENDING, SourceStatus.PROCESSING]
    assert success.success and success.source_id == failed.source_id
    assert service.get_source(success.source_id).last_error_code == "timeout"


def test_unsupported_response_uses_existing_status(service: SourceService, public_dns: list[str]) -> None:
    result = ingestor(service, FakeResponse(b"%PDF", headers={"Content-Type": "application/pdf"})).ingest("https://example.com", allow_network=True)
    assert result.status == SourceStatus.UNSUPPORTED and result.failure_recorded
    assert result.error.code == "unsupported_content_type"
    assert service.list_documents(result.source_id) == []


def test_busy_source_is_not_requeued_or_failed(service: SourceService) -> None:
    source = service.create_source(SourceCreate(source_type=SourceType.WEBSITE, original_url="https://example.com"))
    before = service.transition_source(source.id, SourceStatus.PROCESSING)
    result = ingestor(service).ingest("https://example.com", allow_network=True)
    assert result.error.code == "source_busy" and not result.failure_recorded
    assert service.get_source(source.id) == before


def test_failed_refetch_keeps_previous_successful_content(service: SourceService, public_dns: list[str], article_html: bytes) -> None:
    pipeline = ingestor(service, FakeResponse(article_html), OSError("connection lost"))
    first = pipeline.ingest("https://example.com", allow_network=True)
    failed = pipeline.ingest("https://example.com", allow_network=True)
    assert failed.status == SourceStatus.FAILED
    assert service.get_active_document(first.source_id).id == first.document_id


def test_persistence_failure_returns_failure_and_leaves_no_orphan_blob(service: SourceService, database: Database, public_dns: list[str], article_html: bytes) -> None:
    real_update = SourceRepository.update

    def fail_completion(repository, source, changes):
        if changes.get("status") == SourceStatus.COMPLETED:
            raise StorageError("Simulated database failure")
        return real_update(repository, source, changes)

    with patch.object(SourceRepository, "update", fail_completion):
        result = ingestor(service, FakeResponse(article_html)).ingest("https://example.com", allow_network=True)
    assert not result.success and result.failure_recorded and result.error.code == "storage_error"
    assert service.list_documents(result.source_id) == []
    with database.transaction() as session:
        assert session.scalar(select(func.count()).select_from(StoredContent)) == 0


def test_private_canonical_link_is_never_followed(service: SourceService, public_dns: list[str], article_html: bytes) -> None:
    article_html = article_html.replace(b'href="/articles/knowledge"', b'href="http://127.0.0.1/secret"')
    result = ingestor(service, FakeResponse(article_html)).ingest("https://example.com", allow_network=True)
    assert result.success
    assert public_dns == ["example.com"]
    document = service.get_document(result.document_id)
    assert document.metadata["canonical_url"] is None
    assert document.metadata["declared_canonical_url"] == "http://127.0.0.1/secret"


def test_cli_requires_consent_before_initializing(tmp_path: Path) -> None:
    path = tmp_path / "not-created.db"
    process = subprocess.run([
        sys.executable, "-m", "app.ingestion.cli", "ingest", "https://example.com", "--path", str(path),
    ], capture_output=True, text=True, timeout=20)
    assert process.returncode == 2
    assert "--allow-network" in process.stderr
    assert not path.exists()


def test_cli_shows_persisted_content_without_network(service: SourceService, database: Database, public_dns: list[str], article_html: bytes) -> None:
    stored = ingestor(service, FakeResponse(article_html)).ingest("https://example.com", allow_network=True)
    process = subprocess.run([
        sys.executable, "-m", "app.ingestion.cli", "show", stored.source_id,
        "--path", str(database.path), "--include-text",
    ], capture_output=True, text=True, timeout=20)
    assert process.returncode == 0, process.stderr
    data = json.loads(process.stdout)
    assert data["document"]["content"] == service.get_document(stored.document_id).content
    assert data["source"]["original_url"] == "https://example.com"
