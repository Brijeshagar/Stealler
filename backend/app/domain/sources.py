"""Source CRUD and lifecycle orchestration; all SQL stays in repositories."""

import logging

from app.core.errors import DuplicateSourceError, InvalidTransitionError, NotFoundError
from app.core.normalization import canonicalize_url, content_hash
from app.core.youtube_urls import parse_youtube_url
from app.core.types import SourceStatus, SourceType, utc_now
from app.db.database import Database
from app.db.models import Document, Source
from app.db.repositories import ContentRepository, DocumentRepository, SourceRepository
from app.domain.schemas import (
    CompletionResult, DocumentRecord, NormalizedDocument, SourceCreate,
    SourceError, SourceRecord, SourceUpdate,
)

logger = logging.getLogger(__name__)

TRANSITIONS: dict[SourceStatus, frozenset[SourceStatus]] = {
    SourceStatus.PENDING: frozenset({SourceStatus.PROCESSING, SourceStatus.UNSUPPORTED}),
    SourceStatus.PROCESSING: frozenset({SourceStatus.COMPLETED, SourceStatus.FAILED, SourceStatus.UNSUPPORTED}),
    SourceStatus.COMPLETED: frozenset({SourceStatus.PENDING}),
    SourceStatus.FAILED: frozenset({SourceStatus.PENDING}),
    SourceStatus.UNSUPPORTED: frozenset({SourceStatus.PENDING}),
}


def _require_source(repository: SourceRepository, source_id: str) -> Source:
    source = repository.get(source_id)
    if source is None:
        raise NotFoundError(f"Source {source_id} was not found.")
    return source


def _check_transition(current: SourceStatus, target: SourceStatus) -> None:
    if target not in TRANSITIONS[current]:
        raise InvalidTransitionError(f"Cannot transition from {current.value} to {target.value}.")


def _source_record(source: Source) -> SourceRecord:
    return SourceRecord(
        id=source.id, source_type=source.source_type,
        original_url=source.original_url, canonical_url=source.canonical_url,
        file_identity=source.file_identity, title=source.title, status=source.status,
        content_hash=source.content_hash, metadata=source.source_metadata,
        extracted_at=source.extracted_at, last_error_code=source.last_error_code,
        last_error_message=source.last_error_message, last_error_at=source.last_error_at,
        created_at=source.created_at, updated_at=source.updated_at,
    )


def _document_record(document: Document) -> DocumentRecord:
    return DocumentRecord(
        id=document.id, source_id=document.source_id, version=document.version,
        content=document.content, content_hash=document.content_hash, title=document.title,
        language=document.language, mime_type=document.mime_type,
        extractor_name=document.extractor_name, extractor_version=document.extractor_version,
        extracted_at=document.extracted_at, metadata=document.document_metadata,
        locations=document.locations, is_active=document.is_active, created_at=document.created_at,
        compression_algorithm=document.stored_content.compression_algorithm,
        uncompressed_bytes=document.stored_content.uncompressed_bytes,
        compressed_bytes=len(document.stored_content.compressed_content),
    )


class SourceService:
    """Each public operation owns one transaction and returns detached validated data."""

    def __init__(self, database: Database) -> None:
        self.database = database

    def create_source(self, request: SourceCreate) -> SourceRecord:
        canonical = canonicalize_url(request.original_url) if request.original_url else None
        if request.source_type == SourceType.YOUTUBE and request.original_url is not None:
            canonical = parse_youtube_url(request.original_url).canonical_url
        with self.database.transaction(write=True) as session:
            repository = SourceRepository(session)
            existing = repository.find_by_identity(canonical_url=canonical, file_identity=request.file_identity)
            if existing is not None:
                raise DuplicateSourceError(existing.id)
            source = repository.add(Source(
                source_type=request.source_type, original_url=request.original_url,
                canonical_url=canonical, file_identity=request.file_identity, title=request.title,
                source_metadata=request.model_dump(mode="json")["metadata"],
            ))
            result = _source_record(source)
        logger.info("Source created (id=%s)", result.id)
        return result

    def get_source(self, source_id: str) -> SourceRecord:
        with self.database.transaction() as session:
            return _source_record(_require_source(SourceRepository(session), source_id))

    def list_sources(
        self, *, status: SourceStatus | None = None, source_type: SourceType | None = None,
        limit: int = 50, offset: int = 0,
    ) -> list[SourceRecord]:
        if not 1 <= limit <= 1000 or offset < 0:
            raise ValueError("Limit must be between 1 and 1000 and offset must be nonnegative.")
        with self.database.transaction() as session:
            return [_source_record(source) for source in SourceRepository(session).list(
                status=status, source_type=source_type, limit=limit, offset=offset,
            )]

    def update_source(self, source_id: str, request: SourceUpdate) -> SourceRecord:
        changes = request.model_dump(mode="json", exclude_unset=True)
        if "metadata" in changes:
            changes["source_metadata"] = changes.pop("metadata")
        with self.database.transaction(write=True) as session:
            repository = SourceRepository(session)
            source = _require_source(repository, source_id)
            if changes:
                changes["updated_at"] = utc_now()
                repository.update(source, changes)
            result = _source_record(source)
        logger.info("Source updated (id=%s)", source_id)
        return result

    def transition_source(
        self, source_id: str, target: SourceStatus, *, error: SourceError | None = None,
    ) -> SourceRecord:
        target = SourceStatus(target)
        if target == SourceStatus.COMPLETED:
            raise InvalidTransitionError("Use complete_source() to persist a document and complete atomically.")
        is_failure = target in {SourceStatus.FAILED, SourceStatus.UNSUPPORTED}
        if is_failure != (error is not None):
            raise ValueError("Error details are required only for failed or unsupported transitions.")
        with self.database.transaction(write=True) as session:
            repository = SourceRepository(session)
            source = _require_source(repository, source_id)
            _check_transition(source.status, target)
            changes = {"status": target, "updated_at": utc_now()}
            if error is not None:
                changes.update(
                    last_error_code=error.code, last_error_message=error.message, last_error_at=utc_now(),
                )
            repository.update(source, changes)
            result = _source_record(source)
        # Log identifiers and statuses, never source URLs, paths, content, or error messages.
        logger.info("Source status changed (id=%s, status=%s)", source_id, target.value)
        return result

    def complete_source(self, source_id: str, document: NormalizedDocument) -> CompletionResult:
        """Store normalized text supplied by the caller. This does not perform extraction."""
        digest = content_hash(document.content)
        with self.database.transaction(write=True) as session:
            sources = SourceRepository(session)
            documents = DocumentRepository(session)
            source = _require_source(sources, source_id)
            _check_transition(source.status, SourceStatus.COMPLETED)
            matches = documents.find_by_hash(digest)
            existing = next((match for match in matches if match.source_id == source_id), None)
            duplicate_ids = sorted({match.source_id for match in matches if match.source_id != source_id})
            shared = ContentRepository(session).get_or_create(document.content)
            documents.deactivate_for_source(source_id)
            if existing is not None:
                stored = documents.activate(existing)
            else:
                values = document.model_dump(mode="json")
                stored = documents.add(Document(
                    source_id=source_id, version=documents.next_version(source_id),
                    content_hash=digest, stored_content=shared, title=document.title,
                    language=document.language, mime_type=document.mime_type,
                    extractor_name=document.extractor_name, extractor_version=document.extractor_version,
                    extracted_at=document.extracted_at, document_metadata=values["metadata"],
                    locations=values["locations"], is_active=True,
                ))
            changes = {
                "status": SourceStatus.COMPLETED, "content_hash": digest,
                "extracted_at": document.extracted_at, "updated_at": utc_now(),
            }
            if document.title is not None:
                changes["title"] = document.title
            sources.update(source, changes)
            result = CompletionResult(
                source=_source_record(source), document=_document_record(stored),
                reused_document=existing is not None, duplicate_source_ids=duplicate_ids,
            )
        logger.info("Source completed (id=%s, reused_document=%s)", source_id, result.reused_document)
        return result

    def get_document(self, document_id: str) -> DocumentRecord:
        with self.database.transaction() as session:
            document = DocumentRepository(session).get(document_id)
            if document is None:
                raise NotFoundError(f"Document {document_id} was not found.")
            return _document_record(document)

    def knowledge_snapshot(self, *, max_documents: int = 1000) -> list[tuple[SourceRecord, DocumentRecord]]:
        """Read active ingested knowledge atomically, verifying compressed content on read."""
        if not 1 <= max_documents <= 10_000:
            raise ValueError("Invalid knowledge snapshot limit.")
        with self.database.transaction() as session:
            rows = DocumentRepository(session).active_with_sources(limit=max_documents + 1)
            if len(rows) > max_documents:
                raise ValueError("Knowledge base exceeds the configured document limit.")
            if sum(document.stored_content.uncompressed_bytes for _, document in rows) > 64 * 1024 * 1024:
                raise ValueError("Knowledge snapshot exceeds the 64 MiB text limit.")
            return [(_source_record(source), _document_record(document)) for source, document in rows]

    def list_documents(self, source_id: str) -> list[DocumentRecord]:
        with self.database.transaction() as session:
            _require_source(SourceRepository(session), source_id)
            return [_document_record(document) for document in DocumentRepository(session).list_for_source(source_id)]

    def get_active_document(self, source_id: str) -> DocumentRecord | None:
        with self.database.transaction() as session:
            _require_source(SourceRepository(session), source_id)
            document = DocumentRepository(session).get_active(source_id)
            return _document_record(document) if document else None

    def find_duplicate_documents(self, content: str) -> list[DocumentRecord]:
        """Include historical versions so origins of matching content remain visible."""
        with self.database.transaction() as session:
            return [_document_record(document) for document in DocumentRepository(session).find_by_hash(content_hash(content))]

    def delete_source(self, source_id: str) -> None:
        """Explicitly delete database records for this source; never remove original files."""
        with self.database.transaction(write=True) as session:
            repository = SourceRepository(session)
            repository.delete(_require_source(repository, source_id))
        logger.info("Source and its stored documents deleted (id=%s)", source_id)
