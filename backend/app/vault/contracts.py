"""Safe, bounded response contracts for the Knowledge Vault."""

from datetime import datetime
from typing import Generic, TypeVar

from pydantic import Field, JsonValue

from app.core.types import SourceStatus, SourceType
from app.domain.schemas import Contract, DocumentLocation

T = TypeVar("T")


class Page(Contract, Generic[T]):
    items: list[T]
    page: int = Field(ge=1)
    page_size: int = Field(ge=1)
    total: int = Field(ge=0)
    has_next: bool


class VaultSourceSummary(Contract):
    id: str
    source_type: SourceType
    title: str | None
    original_url: str | None
    status: SourceStatus
    created_at: datetime
    latest_version: int | None
    indexed_chunk_count: int = Field(ge=0)
    last_error_code: str | None


class VaultSourceDetails(VaultSourceSummary):
    canonical_url: str | None
    updated_at: datetime
    extracted_at: datetime | None
    metadata: dict[str, JsonValue]
    document_count: int = Field(ge=0)


class DocumentVersion(Contract):
    id: str
    version: int = Field(ge=1)
    title: str | None
    language: str | None
    mime_type: str
    extracted_at: datetime
    created_at: datetime
    is_active: bool
    metadata: dict[str, JsonValue]


class ContentPreview(Contract):
    source_id: str
    document_id: str
    version: int = Field(ge=1)
    offset: int = Field(ge=0)
    total_characters: int = Field(ge=0)
    text: str
    has_more: bool


class IndexedChunk(Contract):
    chunk_id: str
    source_id: str
    document_id: str
    version: int = Field(ge=1)
    start_offset: int = Field(ge=0)
    end_offset: int = Field(gt=0)
    text: str
    locations: list[DocumentLocation] = Field(default_factory=list)
    timestamp_url: str | None = None


class SourceDeletion(Contract):
    deleted: bool
    source_id: str
    index_ready: bool
    index_error: str | None = None


class SourceUpdateResult(Contract):
    source: VaultSourceDetails
    index_ready: bool
    index_error: str | None = None
