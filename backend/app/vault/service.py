"""Read and mutate source metadata through existing services and the active index."""

import math
from collections import Counter
from typing import Literal

from app.core.types import SourceStatus, SourceType
from app.core.youtube_urls import parse_youtube_url
from app.domain.schemas import SourceRecord, SourceUpdate
from app.domain.sources import SourceService
from app.retrieval.semantic import SemanticRetriever, fingerprint
from app.vault.contracts import (
    ContentPreview, DocumentVersion, IndexedChunk, Page, SourceUpdateResult, VaultSourceDetails, VaultSourceSummary,
)

SortField = Literal["added_at", "title", "type", "status", "latest_version"]


class KnowledgeVaultService:
    def __init__(self, sources: SourceService, retriever: SemanticRetriever) -> None:
        self.sources, self.retriever = sources, retriever

    def list_sources(
        self, *, page: int, page_size: int, source_type: SourceType | None,
        status: SourceStatus | None, search: str | None, sort_by: SortField, descending: bool,
    ) -> Page[VaultSourceSummary]:
        offset = (page - 1) * page_size
        rows, total = self.sources.list_source_catalog(
            status=status, source_type=source_type, search=search, sort_by=sort_by,
            descending=descending, limit=page_size, offset=offset,
        )
        indexed = Counter(reference.source_id for reference in self.retriever.references)
        items = [VaultSourceSummary(
            id=source.id, source_type=source.source_type,
            title=document_title or source.title, original_url=source.original_url,
            status=source.status, created_at=source.created_at, latest_version=version,
            indexed_chunk_count=indexed[source.id], last_error_code=source.last_error_code,
        ) for source, _, version, document_title in rows]
        return Page(items=items, page=page, page_size=page_size, total=total,
                    has_next=offset + len(items) < total)

    def get_source(self, source_id: str) -> VaultSourceDetails:
        source = self.sources.get_source(source_id)
        versions, total = self.sources.list_document_version_summaries(source_id, limit=1, offset=0)
        indexed_count = sum(reference.source_id == source_id for reference in self.retriever.references)
        return self._details(source, versions[0].version if versions else None, indexed_count, total)

    def list_document_versions(self, source_id: str, *, page: int, page_size: int) -> Page[DocumentVersion]:
        items, total = self.sources.list_document_version_summaries(
            source_id, limit=page_size, offset=(page - 1) * page_size,
        )
        return Page(items=[DocumentVersion.model_validate(item.model_dump()) for item in items],
                    page=page, page_size=page_size, total=total,
                    has_next=page * page_size < total)

    def preview(
        self, source_id: str, document_id: str, *, offset: int, limit: int,
    ) -> ContentPreview:
        document = self.sources.get_document_for_source(source_id, document_id)
        text = document.content[offset:offset + limit]
        return ContentPreview(
            source_id=source_id, document_id=document.id, version=document.version,
            offset=offset, total_characters=len(document.content), text=text,
            has_more=offset + len(text) < len(document.content),
        )

    def list_chunks(
        self, source_id: str, *, document_id: str | None, page: int, page_size: int,
    ) -> Page[IndexedChunk]:
        source = self.sources.get_source(source_id)
        if document_id is not None:
            self.sources.get_document_version_summary(source_id, document_id)
        references = [reference for reference in self.retriever.references
                      if reference.source_id == source_id and
                      (document_id is None or reference.document_id == document_id)]
        total = len(references)
        selected = references[(page - 1) * page_size:(page - 1) * page_size + page_size]
        documents = {reference.document_id for reference in selected}
        records = {identifier: self.sources.get_document_for_source(source_id, identifier)
                   for identifier in documents}
        chunks = []
        for reference in selected:
            document = records[reference.document_id]
            locations = [location for location in document.locations
                         if location.start_offset < reference.end_offset and location.end_offset > reference.start_offset]
            timestamp_url = None
            starts = [location.start_seconds for location in locations if location.start_seconds is not None]
            if source.source_type == SourceType.YOUTUBE and starts and source.original_url:
                timestamp_url = parse_youtube_url(source.original_url).canonical_url + f"&t={math.floor(min(starts))}s"
            chunks.append(IndexedChunk(
                chunk_id=reference.chunk_id, source_id=source_id, document_id=document.id,
                version=document.version, start_offset=reference.start_offset, end_offset=reference.end_offset,
                text=document.content[reference.start_offset:reference.end_offset],
                locations=locations, timestamp_url=timestamp_url,
            ))
        return Page(items=chunks, page=page, page_size=page_size, total=total,
                    has_next=page * page_size < total)

    def update_source(self, source_id: str, request: SourceUpdate) -> SourceUpdateResult:
        self.sources.update_source(source_id, request)
        try:
            # Source title is included in the index fingerprint when a document has no title.
            if fingerprint(self.sources.knowledge_snapshot()) != self.retriever.corpus_fingerprint:
                self.retriever.prepare()
            return SourceUpdateResult(source=self.get_source(source_id), index_ready=True)
        except Exception as error:
            return SourceUpdateResult(
                source=self.get_source(source_id), index_ready=False,
                index_error="Metadata was saved, but the search index needs to be refreshed.",
            )

    @staticmethod
    def _details(
        source: SourceRecord, latest_version: int | None, indexed_count: int, document_count: int,
    ) -> VaultSourceDetails:
        return VaultSourceDetails(
            id=source.id, source_type=source.source_type, title=source.title,
            original_url=source.original_url, canonical_url=source.canonical_url,
            status=source.status, created_at=source.created_at, updated_at=source.updated_at,
            extracted_at=source.extracted_at, metadata=source.metadata,
            latest_version=latest_version, indexed_chunk_count=indexed_count,
            last_error_code=source.last_error_code, document_count=document_count,
        )
