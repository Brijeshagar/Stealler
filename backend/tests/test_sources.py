import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import timezone
from threading import Barrier

import pytest

from app.core.errors import DuplicateSourceError, InvalidTransitionError, NotFoundError
from app.core.types import SourceStatus, SourceType
from app.domain.schemas import NormalizedDocument, SourceCreate, SourceError, SourceRecord, SourceUpdate
from app.domain.sources import SourceService


def make_source(service: SourceService, identity: str = "upload:notes") -> SourceRecord:
    return service.create_source(SourceCreate(source_type=SourceType.TXT, file_identity=identity))


def test_source_create_read_update_and_delete(service: SourceService) -> None:
    source = service.create_source(SourceCreate(
        source_type=SourceType.WEBSITE, original_url="HTTPS://Example.com:443#section",
        title="Original", metadata={"tags": ["reference"], "nested": {"author": "someone"}},
    ))
    assert source.status == SourceStatus.PENDING
    assert source.canonical_url == "https://example.com/"
    assert source.original_url == "HTTPS://Example.com:443#section"
    assert source.created_at.tzinfo == timezone.utc
    assert source.content_hash is None
    assert service.get_source(source.id) == source
    updated = service.update_source(source.id, SourceUpdate(title="New"))
    assert updated.title == "New"
    assert updated.metadata == source.metadata
    assert updated.created_at == source.created_at
    assert updated.updated_at >= source.updated_at
    cleared = service.update_source(source.id, SourceUpdate(title=None, metadata={}))
    assert cleared.title is None and cleared.metadata == {}
    assert service.update_source(source.id, SourceUpdate()) == cleared
    service.delete_source(source.id)
    assert service.list_sources() == []
    with pytest.raises(NotFoundError):
        service.get_source(source.id)


def test_canonical_and_file_identity_duplicates(service: SourceService) -> None:
    first = service.create_source(SourceCreate(source_type=SourceType.WEBSITE, original_url="https://example.com"))
    with pytest.raises(DuplicateSourceError) as duplicate:
        service.create_source(SourceCreate(source_type=SourceType.WEBSITE, original_url="HTTPS://EXAMPLE.COM:443/#new"))
    assert duplicate.value.existing_source_id == first.id
    file_source = make_source(service)
    with pytest.raises(DuplicateSourceError) as duplicate:
        make_source(service)
    assert duplicate.value.existing_source_id == file_source.id
    assert len(service.list_sources()) == 2


def test_listing_filtering_and_pagination(service: SourceService) -> None:
    first = make_source(service, "one")
    second = service.create_source(SourceCreate(source_type=SourceType.PDF, file_identity="two"))
    third = make_source(service, "three")
    service.transition_source(second.id, SourceStatus.PROCESSING)
    # Windows clocks can give adjacent inserts identical timestamps. IDs break ties.
    ordered = sorted([first, second, third], key=lambda source: (source.created_at, source.id))
    assert [source.id for source in service.list_sources()] == [source.id for source in ordered]
    assert [source.id for source in service.list_sources(limit=1, offset=1)] == [ordered[1].id]
    assert [source.id for source in service.list_sources(status=SourceStatus.PENDING)] == [source.id for source in ordered if source.id != second.id]
    assert [source.id for source in service.list_sources(source_type=SourceType.PDF)] == [second.id]
    assert service.list_sources(offset=50) == []


@pytest.mark.parametrize(("limit", "offset"), [(0, 0), (1001, 0), (1, -1)])
def test_invalid_pagination(service: SourceService, limit: int, offset: int) -> None:
    with pytest.raises(ValueError):
        service.list_sources(limit=limit, offset=offset)


def test_fail_retry_complete_preserves_latest_error(service: SourceService) -> None:
    source = make_source(service)
    service.transition_source(source.id, SourceStatus.PROCESSING)
    failure = SourceError(code="empty", message="No usable text was supplied.")
    failed = service.transition_source(source.id, SourceStatus.FAILED, error=failure)
    assert failed.last_error_code == "empty"
    assert failed.last_error_at.tzinfo == timezone.utc
    pending = service.transition_source(source.id, SourceStatus.PENDING)
    assert pending.last_error_message == failure.message
    service.transition_source(source.id, SourceStatus.PROCESSING)
    complete = service.complete_source(source.id, NormalizedDocument(content="A source claim."))
    assert complete.source.status == SourceStatus.COMPLETED
    assert complete.source.last_error_at == failed.last_error_at
    service.transition_source(source.id, SourceStatus.PENDING)
    service.transition_source(source.id, SourceStatus.PROCESSING)
    new_failure = service.transition_source(source.id, SourceStatus.FAILED, error=SourceError(code="timeout", message="Timed out."))
    assert new_failure.last_error_code == "timeout"
    assert service.get_active_document(source.id).id == complete.document.id


@pytest.mark.parametrize("start_processing", [False, True])
def test_unsupported_and_retry(service: SourceService, start_processing: bool) -> None:
    source = make_source(service)
    if start_processing:
        service.transition_source(source.id, SourceStatus.PROCESSING)
    result = service.transition_source(source.id, SourceStatus.UNSUPPORTED, error=SourceError(code="format", message="Unsupported format."))
    assert result.status == SourceStatus.UNSUPPORTED
    assert service.transition_source(source.id, SourceStatus.PENDING).status == SourceStatus.PENDING


def test_invalid_transitions_do_not_modify_source(service: SourceService) -> None:
    source = make_source(service)
    with pytest.raises(InvalidTransitionError):
        service.transition_source(source.id, SourceStatus.PENDING)
    with pytest.raises(InvalidTransitionError):
        service.transition_source(source.id, SourceStatus.FAILED, error=SourceError(code="failure", message="Failed."))
    with pytest.raises(InvalidTransitionError):
        service.complete_source(source.id, NormalizedDocument(content="content"))
    service.transition_source(source.id, SourceStatus.PROCESSING)
    with pytest.raises(InvalidTransitionError):
        service.transition_source(source.id, SourceStatus.COMPLETED)
    with pytest.raises(InvalidTransitionError):
        service.transition_source(source.id, SourceStatus.PENDING)
    assert service.get_source(source.id).status == SourceStatus.PROCESSING
    assert service.list_documents(source.id) == []


def test_error_details_required_only_for_failures(service: SourceService) -> None:
    source = make_source(service)
    with pytest.raises(ValueError):
        service.transition_source(source.id, SourceStatus.UNSUPPORTED)
    with pytest.raises(ValueError):
        service.transition_source(source.id, SourceStatus.PROCESSING, error=SourceError(code="unexpected", message="Unexpected."))
    assert service.get_source(source.id) == source


@pytest.mark.parametrize("operation", ["get", "update", "delete", "transition", "documents", "active", "document", "complete"])
def test_missing_records(service: SourceService, operation: str) -> None:
    with pytest.raises(NotFoundError):
        match operation:
            case "get": service.get_source("missing")
            case "update": service.update_source("missing", SourceUpdate(title="new"))
            case "delete": service.delete_source("missing")
            case "transition": service.transition_source("missing", SourceStatus.PROCESSING)
            case "documents": service.list_documents("missing")
            case "active": service.get_active_document("missing")
            case "document": service.get_document("missing")
            case "complete": service.complete_source("missing", NormalizedDocument(content="test"))


def test_logs_do_not_include_source_data(service: SourceService, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    source = service.create_source(SourceCreate(source_type=SourceType.TXT, file_identity="PRIVATE_FILE_NAME", metadata={"secret": "PRIVATE_METADATA"}))
    service.transition_source(source.id, SourceStatus.PROCESSING)
    service.transition_source(source.id, SourceStatus.FAILED, error=SourceError(code="failed", message="PRIVATE_ERROR"))
    service.transition_source(source.id, SourceStatus.PENDING)
    service.transition_source(source.id, SourceStatus.PROCESSING)
    service.complete_source(source.id, NormalizedDocument(content="PRIVATE_CONTENT"))
    assert "Source completed" in caplog.text
    assert "PRIVATE_" not in caplog.text


def test_concurrent_registration_has_one_winner(service: SourceService) -> None:
    barrier = Barrier(2)

    def register() -> str:
        barrier.wait(timeout=5)
        try:
            return make_source(service).id
        except DuplicateSourceError as error:
            return error.existing_source_id

    with ThreadPoolExecutor(max_workers=2) as executor:
        ids = list(executor.map(lambda _: register(), range(2)))
    assert ids[0] == ids[1]
    assert len(service.list_sources()) == 1
