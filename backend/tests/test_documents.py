from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

import pytest

from app.core.errors import InvalidTransitionError, NotFoundError
from app.core.normalization import content_hash
from app.core.types import SourceStatus, SourceType
from app.db.database import Database
from app.db.repositories import SourceRepository
from app.domain.schemas import DocumentLocation, NormalizedDocument, SourceCreate
from app.domain.sources import SourceService


def test_complete_round_trip_with_provenance(service: SourceService) -> None:
    source = service.create_source(SourceCreate(source_type=SourceType.PDF, file_identity="upload:report.pdf"))
    assert service.get_active_document(source.id) is None
    service.transition_source(source.id, SourceStatus.PROCESSING)
    normalized = NormalizedDocument(
        content="Page one\r\nPage two", title="Report", language="en", mime_type="application/pdf",
        extractor_name="test-fixture", extractor_version="1",
        locations=[DocumentLocation(start_offset=0, end_offset=8, page_number=1)],
        metadata={"author": "Author", "page_count": 2},
    )
    result = service.complete_source(source.id, normalized)
    assert result.document.content == "Page one\nPage two"
    assert result.document.content_hash == content_hash(normalized.content)
    assert result.source.content_hash == result.document.content_hash
    assert result.document.source_id == source.id
    assert result.document.version == 1
    assert result.document.metadata == normalized.metadata
    assert result.document.locations == normalized.locations
    assert result.document.extracted_at == normalized.extracted_at
    assert result.source.title == "Report"
    assert result.duplicate_source_ids == [] and not result.reused_document
    assert service.get_document(result.document.id) == result.document
    assert service.get_active_document(source.id) == result.document


def test_versioning_duplicate_reuse_and_return_to_old_content(service: SourceService) -> None:
    source = service.create_source(SourceCreate(source_type=SourceType.TXT, file_identity="notes"))
    service.transition_source(source.id, SourceStatus.PROCESSING)
    original = service.complete_source(source.id, NormalizedDocument(content="Original\r\n", metadata={"revision": 1}))
    service.transition_source(source.id, SourceStatus.PENDING)
    service.transition_source(source.id, SourceStatus.PROCESSING)
    repeated = service.complete_source(source.id, NormalizedDocument(content="Original\n", metadata={"revision": 2}))
    assert repeated.reused_document
    assert repeated.document.id == original.document.id
    assert repeated.document.metadata == {"revision": 1}
    assert len(service.list_documents(source.id)) == 1
    service.transition_source(source.id, SourceStatus.PENDING)
    service.transition_source(source.id, SourceStatus.PROCESSING)
    changed = service.complete_source(source.id, NormalizedDocument(content="Changed"))
    assert changed.document.version == 2
    assert not service.get_document(original.document.id).is_active
    service.transition_source(source.id, SourceStatus.PENDING)
    service.transition_source(source.id, SourceStatus.PROCESSING)
    restored = service.complete_source(source.id, NormalizedDocument(content="Original\n"))
    assert restored.document.id == original.document.id
    assert restored.document.version == 1
    versions = service.list_documents(source.id)
    assert [document.version for document in versions] == [1, 2]
    assert sum(document.is_active for document in versions) == 1
    assert service.get_source(source.id).content_hash == original.document.content_hash


def test_cross_source_duplicate_retains_both_origins(service: SourceService) -> None:
    first = service.create_source(SourceCreate(source_type=SourceType.TXT, file_identity="one"))
    second = service.create_source(SourceCreate(source_type=SourceType.WEBSITE, original_url="https://example.com/article"))
    service.transition_source(first.id, SourceStatus.PROCESSING)
    service.transition_source(second.id, SourceStatus.PROCESSING)
    one = service.complete_source(first.id, NormalizedDocument(content="Same knowledge"))
    two = service.complete_source(second.id, NormalizedDocument(content="Same knowledge"))
    assert two.duplicate_source_ids == [first.id]
    assert one.document.id != two.document.id
    assert {document.source_id for document in service.find_duplicate_documents("Same knowledge")} == {first.id, second.id}
    service.delete_source(first.id)
    assert service.get_document(two.document.id).source_id == second.id


def test_completion_failure_rolls_back_document_and_status(service: SourceService) -> None:
    source = service.create_source(SourceCreate(source_type=SourceType.TXT, file_identity="notes"))
    service.transition_source(source.id, SourceStatus.PROCESSING)
    original = service.complete_source(source.id, NormalizedDocument(content="Original"))
    service.transition_source(source.id, SourceStatus.PENDING)
    before = service.transition_source(source.id, SourceStatus.PROCESSING)
    # Fail AFTER the replacement document was flushed to SQLite.
    with patch.object(SourceRepository, "update", side_effect=RuntimeError("simulated service failure")):
        with pytest.raises(RuntimeError):
            service.complete_source(source.id, NormalizedDocument(content="Replacement"))
    assert service.get_source(source.id) == before
    assert service.get_active_document(source.id) == original.document
    assert len(service.list_documents(source.id)) == 1
    retried = service.complete_source(source.id, NormalizedDocument(content="Replacement"))
    assert retried.document.version == 2


def test_delete_cascades_only_database_records(service: SourceService, tmp_path: Path) -> None:
    original_file = tmp_path / "original.txt"
    original_file.write_text("Keep this original", encoding="utf-8")
    source = service.create_source(SourceCreate(source_type=SourceType.TXT, file_identity=str(original_file)))
    service.transition_source(source.id, SourceStatus.PROCESSING)
    result = service.complete_source(source.id, NormalizedDocument(content="Keep this original"))
    service.delete_source(source.id)
    with pytest.raises(NotFoundError):
        service.get_document(result.document.id)
    assert service.find_duplicate_documents("Keep this original") == []
    assert original_file.read_text(encoding="utf-8") == "Keep this original"


def test_data_survives_engine_disposal_and_reinitialization(database: Database, service: SourceService) -> None:
    source = service.create_source(SourceCreate(source_type=SourceType.TXT, file_identity="notes"))
    service.transition_source(source.id, SourceStatus.PROCESSING)
    result = service.complete_source(source.id, NormalizedDocument(content="Durable content"))
    database.dispose()
    reopened = Database(database.path)
    try:
        reopened.initialize()
        assert SourceService(reopened).get_source(source.id) == result.source
        assert SourceService(reopened).get_document(result.document.id) == result.document
    finally:
        reopened.dispose()


def test_concurrent_completions_cannot_create_conflicting_versions(service: SourceService) -> None:
    source = service.create_source(SourceCreate(source_type=SourceType.TXT, file_identity="notes"))
    service.transition_source(source.id, SourceStatus.PROCESSING)
    barrier = Barrier(2)

    def complete(content: str) -> str:
        barrier.wait(timeout=5)
        try:
            service.complete_source(source.id, NormalizedDocument(content=content))
            return "completed"
        except InvalidTransitionError:
            return "rejected"

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(complete, ["One candidate", "Another candidate"]))
    assert sorted(outcomes) == ["completed", "rejected"]
    assert len(service.list_documents(source.id)) == 1
    assert service.get_source(source.id).content_hash == service.get_active_document(source.id).content_hash
