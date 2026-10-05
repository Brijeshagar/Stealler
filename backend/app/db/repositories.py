"""SQL-only persistence helpers. The calling service owns lifecycle rules and transactions."""

from collections.abc import Mapping
from typing import Any

from sqlalchemy import delete, exists, func, select, update
from sqlalchemy.orm import Session

from app.core.types import SourceStatus, SourceType
from app.core.compression import compress_text
from app.core.errors import ContentIntegrityError
from app.core.normalization import content_hash
from app.db.models import Document, Source, StoredContent


class SourceRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def add(self, source: Source) -> Source:
        self.session.add(source)
        self.session.flush()
        return source

    def get(self, source_id: str) -> Source | None:
        return self.session.get(Source, source_id)

    def find_by_identity(self, *, canonical_url: str | None, file_identity: str | None) -> Source | None:
        if canonical_url is not None:
            condition = Source.canonical_url == canonical_url
        elif file_identity is not None:
            condition = Source.file_identity == file_identity
        else:
            raise ValueError("An identity is required.")
        return self.session.scalar(select(Source).where(condition))

    def list(
        self, *, status: SourceStatus | None = None, source_type: SourceType | None = None,
        limit: int = 50, offset: int = 0,
    ) -> list[Source]:
        query = select(Source)
        if status is not None:
            query = query.where(Source.status == status)
        if source_type is not None:
            query = query.where(Source.source_type == source_type)
        query = query.order_by(Source.created_at, Source.id).limit(limit).offset(offset)
        return list(self.session.scalars(query))

    def update(self, source: Source, changes: Mapping[str, Any]) -> Source:
        for name, value in changes.items():
            setattr(source, name, value)
        self.session.flush()
        return source

    def delete(self, source: Source) -> None:
        # Database FK cascade removes documents; no filesystem operation occurs.
        hashes = list(self.session.scalars(select(Document.content_hash).where(Document.source_id == source.id)))
        self.session.delete(source)
        self.session.flush()
        if hashes:
            self.session.execute(delete(StoredContent).where(
                StoredContent.content_hash.in_(hashes),
                ~exists().where(Document.content_hash == StoredContent.content_hash),
            ))


class ContentRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get_or_create(self, normalized_text: str) -> StoredContent:
        digest = content_hash(normalized_text)
        stored = self.session.get(StoredContent, digest)
        if stored is not None:
            if stored.text != normalized_text:
                raise ContentIntegrityError("Shared content does not match its normalized text.")
            return stored
        compressed = compress_text(normalized_text)
        if compressed.content_hash != digest:
            raise ContentIntegrityError("Only normalized text may enter the shared content store.")
        stored = StoredContent(
            content_hash=digest, compressed_content=compressed.payload,
            compression_algorithm=compressed.algorithm, uncompressed_bytes=compressed.uncompressed_bytes,
        )
        self.session.add(stored)
        self.session.flush()
        return stored


class DocumentRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def add(self, document: Document) -> Document:
        self.session.add(document)
        self.session.flush()
        return document

    def get(self, document_id: str) -> Document | None:
        return self.session.get(Document, document_id)

    def list_for_source(self, source_id: str) -> list[Document]:
        query = select(Document).where(Document.source_id == source_id).order_by(Document.version)
        return list(self.session.scalars(query))

    def get_active(self, source_id: str) -> Document | None:
        return self.session.scalar(select(Document).where(
            Document.source_id == source_id, Document.is_active.is_(True),
        ))

    def active_with_sources(self, *, limit: int) -> list[tuple[Source, Document]]:
        """One consistent snapshot; the last successful document survives failed refreshes."""
        return list(self.session.execute(
            select(Source, Document).join(Document, Document.source_id == Source.id)
            .where(Document.is_active.is_(True), Source.source_type.in_([SourceType.WEBSITE, SourceType.YOUTUBE]))
            .order_by(Source.id, Document.id).limit(limit)
        ).tuples())

    def find_by_hash(self, digest: str) -> list[Document]:
        return list(self.session.scalars(
            select(Document).where(Document.content_hash == digest).order_by(Document.source_id, Document.version)
        ))

    def next_version(self, source_id: str) -> int:
        maximum = self.session.scalar(select(func.max(Document.version)).where(Document.source_id == source_id))
        return (maximum or 0) + 1

    def deactivate_for_source(self, source_id: str) -> None:
        self.session.execute(update(Document).where(
            Document.source_id == source_id, Document.is_active.is_(True),
        ).values(is_active=False))

    def activate(self, document: Document) -> Document:
        document.is_active = True
        self.session.flush()
        return document
