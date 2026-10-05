import json
from unittest.mock import patch

import pytest
import requests
from sqlalchemy import func, select
from youtube_transcript_api import FetchedTranscript, FetchedTranscriptSnippet

from app.core.compression import CompressedContent, decompress_text
from app.core.errors import StorageError
from app.core.normalization import content_hash, normalize_content
from app.core.types import SourceStatus, SourceType
from app.db.database import Database
from app.db.models import StoredContent
from app.db.repositories import SourceRepository
from app.domain.schemas import SourceCreate
from app.domain.sources import SourceService
from app.ingestion.service import YouTubeIngestionService
from app.ingestion.youtube import TranscriptLimits, YouTubeAdapter
from tests.web_fakes import FakeResponse, FakeTransport
from tests.youtube_fakes import (
    SEGMENTS, URL, VIDEO_ID, caption_response, ingestor, json_response,
    player_response, responses, track, watch_response,
)


def test_library_extraction_persistence_compression_and_reopen(service: SourceService, database: Database, public_dns: list[str]) -> None:
    transport = FakeTransport(*responses())
    original = f"https://youtu.be/{VIDEO_ID}?t=17"
    result = ingestor(service, transport).ingest(original, allow_network=True)
    assert result.success, result.error
    assert result.status == SourceStatus.COMPLETED and result.integrity_verified
    source = service.get_source(result.source_id)
    document = service.get_document(result.document_id)
    assert source.original_url == original and source.canonical_url == URL
    assert source.title == document.title == "A useful demonstration"
    assert document.language == "en" and document.extractor_name == "youtube-transcript-api"
    assert document.metadata["original_url"] == original
    assert document.metadata["video_id"] == VIDEO_ID and document.metadata["is_generated"] is False
    assert document.metadata["author_name"] == "Example author"
    assert document.metadata["untrusted_source_content"] is True
    assert document.content_hash == content_hash(document.content)
    assert result.compression_algorithm == "zlib" and result.compressed_bytes < result.uncompressed_bytes
    for location, (text, start, duration) in zip(document.locations, SEGMENTS, strict=True):
        block = document.content[location.start_offset:location.end_offset]
        assert block.split("\n", 1)[1] == normalize_content(text)
        assert location.start_seconds == start and location.end_seconds == start + duration
    assert len(transport.destinations) == 4 and transport.requests[1]["method"] == "POST"
    assert json.loads(transport.requests[1]["body"])["videoId"] == VIDEO_ID
    assert set(public_dns) == {"www.youtube.com"}
    assert "signature" not in document.model_dump_json() and "INNERTUBE" not in document.content
    with database.transaction() as session:
        blob = session.get(StoredContent, result.content_hash)
        assert decompress_text(CompressedContent(blob.compressed_content, blob.compression_algorithm,
                                                blob.uncompressed_bytes, blob.content_hash)) == document.content
    database.dispose()
    database.initialize()
    assert SourceService(database).get_document(document.id) == document
    print(f"Transcript UTF-8: {result.uncompressed_bytes} bytes; zlib: {result.compressed_bytes} bytes")


def test_alias_duplicates_changed_text_retiming_and_reactivation(service: SourceService, public_dns: list[str]) -> None:
    changed = [("New words", 0.0, 2.75), SEGMENTS[1]]
    retimed = [("New words", 0.5, 2.75), SEGMENTS[1]]
    transport = FakeTransport(*responses(), *responses(), *responses(segments=changed),
                              *responses(segments=retimed), *responses())
    pipeline = ingestor(service, transport)
    first = pipeline.ingest(URL, allow_network=True)
    repeat = pipeline.ingest(f"https://youtube.com/shorts/{VIDEO_ID}", allow_network=True)
    second = pipeline.ingest(URL, allow_network=True)
    third = pipeline.ingest(URL, allow_network=True)
    reverted = pipeline.ingest(URL, allow_network=True)
    assert all(result.success for result in [first, repeat, second, third, reverted])
    assert repeat.reused_source and repeat.reused_document and repeat.document_id == first.document_id
    assert second.version == 2 and third.version == 3 and second.content_hash != third.content_hash
    assert service.get_document(third.document_id).locations[0].start_seconds == 0.5
    assert reverted.reused_document and reverted.document_id == first.document_id
    assert service.get_active_document(first.source_id).id == first.document_id
    assert len(service.list_sources()) == 1 and len(service.list_documents(first.source_id)) == 3


def test_identical_transcripts_share_blob_not_provenance(service: SourceService, database: Database, public_dns: list[str]) -> None:
    other_id = "ZbCdEfGh_12"
    pipeline = ingestor(service, FakeTransport(*responses(), *responses(other_id)))
    first = pipeline.ingest(URL, allow_network=True)
    second = pipeline.ingest(f"https://youtu.be/{other_id}", allow_network=True)
    assert first.success and second.success and second.duplicate_source_ids == [first.source_id]
    assert first.content_hash == second.content_hash and first.document_id != second.document_id
    assert service.get_document(first.document_id).metadata["video_id"] != service.get_document(second.document_id).metadata["video_id"]
    with database.transaction() as session:
        assert session.scalar(select(func.count()).select_from(StoredContent)) == 1
    service.delete_source(first.source_id)
    assert service.get_document(second.document_id).content_hash == second.content_hash


@pytest.mark.parametrize("caption_body", [b"<transcript/>", b'<transcript><text start="0" dur="1">  \n </text></transcript>'])
def test_empty_transcript_fails(service: SourceService, public_dns: list[str], caption_body: bytes) -> None:
    result = ingestor(service, FakeTransport(watch_response(), player_response(),
                     FakeResponse(caption_body, headers={"Content-Type": "text/xml"}))).ingest(URL, allow_network=True)
    assert result.error.code == "empty_transcript" and result.status == SourceStatus.FAILED
    assert result.failure_recorded and service.list_documents(result.source_id) == []


@pytest.mark.parametrize(("response", "code", "status"), [
    ({"playabilityStatus": {"status": "OK"}}, "transcripts_disabled", SourceStatus.UNSUPPORTED),
    ({"playabilityStatus": {"status": "ERROR", "reason": "Video unavailable"}}, "video_unavailable", SourceStatus.FAILED),
    ({"playabilityStatus": {"status": "LOGIN_REQUIRED", "reason": "This video may be inappropriate for some users."}}, "video_unavailable", SourceStatus.FAILED),
    ({"playabilityStatus": {"status": "LOGIN_REQUIRED", "reason": "Sign in to confirm you’re not a bot"}}, "youtube_access_blocked", SourceStatus.FAILED),
])
def test_missing_disabled_and_restricted(service: SourceService, public_dns: list[str], response: dict, code: str, status: SourceStatus) -> None:
    result = ingestor(service, FakeTransport(watch_response(), json_response(response))).ingest(URL, allow_network=True)
    assert result.error.code == code and result.status == status
    assert service.get_source(result.source_id).last_error_code == code
    assert service.list_documents(result.source_id) == []


def test_unavailable_language_and_explicit_generated_fallback(service: SourceService, public_dns: list[str]) -> None:
    transport = FakeTransport(watch_response(), player_response([track(language="hi", generated=True)]),
                              watch_response(), player_response([track(language="hi", generated=True)]),
                              caption_response(), json_response({"title": "Title"}))
    unavailable = ingestor(service, transport).ingest(URL, allow_network=True)
    assert unavailable.status == SourceStatus.UNSUPPORTED and unavailable.error.code == "transcript_language_unavailable"
    available = ingestor(service, transport, languages=("en", "hi")).ingest(URL, allow_network=True)
    assert available.success
    doc = service.get_document(available.document_id)
    assert doc.language == "hi" and doc.metadata["is_generated"] is True


def test_manually_created_captions_preferred(service: SourceService, public_dns: list[str]) -> None:
    transport = FakeTransport(watch_response(), player_response([track(generated=True), track()]),
                              caption_response(), json_response({}))
    result = ingestor(service, transport).ingest(URL, allow_network=True)
    assert result.success and service.get_document(result.document_id).metadata["is_generated"] is False


def test_timestamp_order_precision_repetitions_and_unicode(service: SourceService, public_dns: list[str]) -> None:
    segments = [("  Cafe\u0301 日本語\r\n    code  ", 3.1234567890123, 0.0),
                ("repeat", 1.0, 2.0), ("repeat", 1.0, 2.0), (" ", 4.0, 0.1),
                ("<b>bold</b> [music]", 5.0, 1.0)]
    result = ingestor(service, FakeTransport(*responses(segments=segments))).ingest(URL, allow_network=True)
    assert result.success
    doc = service.get_document(result.document_id)
    assert [loc.start_seconds for loc in doc.locations] == [part[1] for part in segments]
    for location, (text, _, _) in zip(doc.locations, segments, strict=True):
        assert doc.content[location.start_offset:location.end_offset].split("\n", 1)[1] == normalize_content(text)


@pytest.mark.parametrize("failure,code", [(TimeoutError("secret"), "timeout"), (OSError("secret"), "network_error"),
                                         (FakeResponse(status=429), "youtube_access_blocked"),
                                         (FakeResponse(status=403), "youtube_api_error")])
def test_network_failures_and_retry_lifecycle(service: SourceService, public_dns: list[str], failure, code: str) -> None:
    pipeline = ingestor(service, FakeTransport(failure, *responses()))
    with patch.object(service, "transition_source", wraps=service.transition_source) as transitions:
        failed = pipeline.ingest(URL, allow_network=True)
    assert failed.error.code == code and "secret" not in failed.error.message
    assert failed.status == SourceStatus.FAILED and failed.failure_recorded
    assert [call.args[1] for call in transitions.call_args_list] == [SourceStatus.PROCESSING, SourceStatus.FAILED]
    with patch.object(service, "transition_source", wraps=service.transition_source) as transitions:
        success = pipeline.ingest(URL, allow_network=True)
    assert success.success and success.source_id == failed.source_id
    assert [call.args[1] for call in transitions.call_args_list] == [SourceStatus.PENDING, SourceStatus.PROCESSING]
    assert service.get_source(success.source_id).last_error_code == code


@pytest.mark.parametrize("failure", [TimeoutError(), FakeResponse(status=404), json_response([]), json_response({"title": "x" * 1001})])
def test_optional_metadata_does_not_discard_captions(service: SourceService, public_dns: list[str], failure) -> None:
    result = ingestor(service, FakeTransport(*responses()[:3], failure)).ingest(URL, allow_network=True)
    assert result.success and service.get_document(result.document_id).title is None


@pytest.mark.parametrize("failure", [ValueError("secret body"), AttributeError("secret field"), TypeError("signature changed"), requests.Timeout("secret")])
def test_library_changes_and_external_errors_are_safe(service: SourceService, failure: Exception) -> None:
    with patch("app.ingestion.youtube.YouTubeTranscriptApi.fetch", side_effect=failure):
        result = YouTubeIngestionService(service).ingest(URL, allow_network=True)
    assert not result.success and result.status == SourceStatus.FAILED and "secret" not in result.error.message


@pytest.mark.parametrize("start,duration", [(-1, 1), (0, -1), (float("nan"), 1), (0, float("inf")), (1e308, 1e308), (True, 1)])
def test_invalid_timestamps_rejected(service: SourceService, start, duration) -> None:
    transcript = FetchedTranscript([FetchedTranscriptSnippet("Text", start, duration)], VIDEO_ID, "English", "en", False)
    with patch("app.ingestion.youtube.YouTubeTranscriptApi.fetch", return_value=transcript):
        result = YouTubeIngestionService(service).ingest(URL, allow_network=True)
    assert result.error.code == "invalid_transcript" and service.list_documents(result.source_id) == []


@pytest.mark.parametrize("limits", [TranscriptLimits(max_segments=1), TranscriptLimits(max_text_bytes=20)])
def test_transcript_limits_fail_without_truncation(service: SourceService, public_dns: list[str], limits: TranscriptLimits) -> None:
    result = ingestor(service, FakeTransport(*responses()[:3]), limits=limits).ingest(URL, allow_network=True)
    assert result.error.code == "transcript_too_large" and service.list_documents(result.source_id) == []


def test_no_consent_busy_and_failed_refresh_leave_content_safe(service: SourceService, public_dns: list[str]) -> None:
    pipeline = ingestor(service, FakeTransport(*responses(), OSError()))
    assert pipeline.ingest(URL).error.code == "network_consent_required" and service.list_sources() == []
    source = service.create_source(SourceCreate(source_type=SourceType.YOUTUBE, original_url=URL))
    processing = service.transition_source(source.id, SourceStatus.PROCESSING)
    assert pipeline.ingest(URL, allow_network=True).error.code == "source_busy"
    assert service.get_source(source.id) == processing
    # Complete the claimed source through the adapter, then test a failed refresh.
    service.complete_source(source.id, pipeline.adapter.extract(processing, allow_network=True))
    before = service.get_active_document(source.id)
    assert pipeline.ingest(URL, allow_network=True).status == SourceStatus.FAILED
    assert service.get_active_document(source.id) == before


def test_atomic_failure_has_no_orphan_content(service: SourceService, database: Database, public_dns: list[str]) -> None:
    real_update = SourceRepository.update

    def fail_completion(repository, source, changes):
        if changes.get("status") == SourceStatus.COMPLETED:
            raise StorageError("Simulated failure")
        return real_update(repository, source, changes)

    with patch.object(SourceRepository, "update", fail_completion):
        result = ingestor(service, FakeTransport(*responses())).ingest(URL, allow_network=True)
    assert result.error.code == "storage_error" and result.failure_recorded
    assert service.list_documents(result.source_id) == []
    with database.transaction() as session:
        assert session.scalar(select(func.count()).select_from(StoredContent)) == 0


@pytest.mark.parametrize("languages", [(), ("",), ("english",), ("en",) * 11, ("en/../../",), (123,)])
def test_invalid_language_configuration(languages) -> None:
    with pytest.raises(ValueError):
        YouTubeAdapter(languages=languages)
