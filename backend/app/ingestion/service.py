"""One synchronous ingestion lifecycle shared by all supported source adapters."""

from collections.abc import Callable

from pydantic import Field, ValidationError

from app.core.errors import DuplicateSourceError, InvalidTransitionError, SteallerError, StorageError
from app.core.types import SourceStatus, SourceType
from app.domain.schemas import Contract, SourceCreate, SourceError
from app.domain.sources import SourceService
from app.ingestion.adapters import SourceAdapter
from app.ingestion.errors import IngestionError
from app.ingestion.fetching import validate_web_url
from app.ingestion.webpage import WebpageAdapter
from app.ingestion.youtube import YouTubeAdapter, validate_youtube_url


class IngestionResult(Contract):
    success: bool
    source_id: str | None = None
    status: SourceStatus | None = None
    document_id: str | None = None
    version: int | None = None
    reused_source: bool = False
    reused_document: bool = False
    duplicate_source_ids: list[str] = Field(default_factory=list)
    content_hash: str | None = None
    uncompressed_bytes: int | None = None
    compressed_bytes: int | None = None
    compression_algorithm: str | None = None
    integrity_verified: bool = False
    error: SourceError | None = None
    failure_recorded: bool = False


class IngestionService:
    def __init__(
        self, sources: SourceService, adapter: SourceAdapter, source_type: SourceType,
        validate_url: Callable[[str], object],
    ) -> None:
        self.sources = sources
        self.adapter = adapter
        self.source_type = source_type
        self.validate_url = validate_url

    def ingest(self, url: str, *, allow_network: bool = False) -> IngestionResult:
        if not allow_network:
            return IngestionResult(success=False, error=SourceError(
                code="network_consent_required", message="Pass explicit network permission to ingest a source.",
            ))
        source = None
        reused_source = False
        claimed = False
        try:
            # Fast rejection without DNS or DB writes for malformed/obviously local URLs.
            self.validate_url(url)
            try:
                source = self.sources.create_source(SourceCreate(source_type=self.source_type, original_url=url))
            except DuplicateSourceError as duplicate:
                reused_source = True
                source = self.sources.get_source(duplicate.existing_source_id)
            if not self.adapter.can_handle(source):
                raise IngestionError("source_type_conflict", "This URL already belongs to a different source type.")
            if source.status == SourceStatus.PROCESSING:
                raise IngestionError("source_busy", "This source is already processing.")
            if source.status != SourceStatus.PENDING:
                source = self.sources.transition_source(source.id, SourceStatus.PENDING)
            source = self.sources.transition_source(source.id, SourceStatus.PROCESSING)
            claimed = True
            normalized = self.adapter.extract(source, allow_network=True)
            completed = self.sources.complete_source(source.id, normalized)
            document = completed.document  # Materialized through verified decompression inside the transaction.
            return IngestionResult(
                success=True, source_id=source.id, status=completed.source.status,
                document_id=document.id, version=document.version, reused_source=reused_source,
                reused_document=completed.reused_document, duplicate_source_ids=completed.duplicate_source_ids,
                content_hash=document.content_hash, uncompressed_bytes=document.uncompressed_bytes,
                compressed_bytes=document.compressed_bytes, compression_algorithm=document.compression_algorithm,
                integrity_verified=document.content == normalized.content,
            )
        except InvalidTransitionError:
            failure = IngestionError("source_busy", "Source lifecycle changed during this request; retry when idle.")
        except ValidationError:
            failure = IngestionError("invalid_input", "The URL or extracted document did not satisfy the data contract.")
        except IngestionError as error:
            failure = error
        except StorageError:
            failure = IngestionError("storage_error", "Persistence failed; the document transaction was rolled back.")
        except SteallerError:
            failure = IngestionError("source_unavailable", "The source is no longer available.")
        details = SourceError(code=failure.code, message=failure.message)
        failure_recorded = False
        if claimed and source is not None and failure.code != "source_busy":
            target = SourceStatus.UNSUPPORTED if failure.unsupported else SourceStatus.FAILED
            try:
                source = self.sources.transition_source(source.id, target, error=details)
                failure_recorded = True
            except SteallerError:
                # A database outage or concurrent deletion can prevent recording the failure.
                # The result explicitly exposes this instead of claiming the status persisted.
                return IngestionResult(success=False, source_id=source.id, reused_source=reused_source, error=details)
        elif source is not None:
            try:
                source = self.sources.get_source(source.id)
            except SteallerError:
                return IngestionResult(success=False, source_id=source.id, reused_source=reused_source, error=details)
        return IngestionResult(
            success=False, source_id=source.id if source else None,
            status=source.status if source else None, reused_source=reused_source,
            error=details, failure_recorded=failure_recorded,
        )


class WebpageIngestionService(IngestionService):
    """Compatibility entry point for the existing Phase 2A service."""

    def __init__(self, sources: SourceService, adapter: SourceAdapter | None = None) -> None:
        super().__init__(sources, adapter or WebpageAdapter(), SourceType.WEBSITE, validate_web_url)


class YouTubeIngestionService(IngestionService):
    def __init__(
        self, sources: SourceService, adapter: SourceAdapter | None = None, *, languages: tuple[str, ...] = ("en",),
    ) -> None:
        super().__init__(sources, adapter or YouTubeAdapter(languages=languages), SourceType.YOUTUBE, validate_youtube_url)
