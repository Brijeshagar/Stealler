"""Inputs and detached outputs; ORM objects never escape the service layer."""

import json
from datetime import datetime, timezone
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator, model_validator

from app.core.normalization import canonicalize_url, normalize_content
from app.core.types import SourceStatus, SourceType, utc_now


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class MetadataContract(Contract):
    metadata: dict[str, JsonValue] = Field(default_factory=dict)

    @field_validator("metadata")
    @classmethod
    def finite_json(cls, value: dict[str, JsonValue]) -> dict[str, JsonValue]:
        json.dumps(value, allow_nan=False)
        return value


class SourceCreate(MetadataContract):
    source_type: SourceType
    original_url: str | None = Field(default=None, min_length=1, max_length=8192)
    file_identity: str | None = Field(default=None, min_length=1, max_length=4096)
    title: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def validate_identity(self) -> Self:
        if (self.original_url is None) == (self.file_identity is None):
            raise ValueError("Provide exactly one original_url or file_identity.")
        if self.original_url is not None:
            canonicalize_url(self.original_url)
        if self.file_identity is not None:
            if not self.file_identity.strip() or "\x00" in self.file_identity:
                raise ValueError("File identity must be nonblank and contain no NUL characters.")
            if self.source_type in {SourceType.WEBSITE, SourceType.YOUTUBE}:
                raise ValueError("Website and YouTube sources require a URL.")
        return self


class SourceUpdate(Contract):
    """Omitted fields stay unchanged; metadata is replaced, not merged."""

    title: str | None = Field(default=None, max_length=1000)
    metadata: dict[str, JsonValue] | None = None

    @model_validator(mode="after")
    def validate_metadata(self) -> Self:
        if "metadata" in self.model_fields_set:
            if self.metadata is None:
                raise ValueError("Use {} to clear metadata; null is not allowed.")
            json.dumps(self.metadata, allow_nan=False)
        return self


class SourceError(Contract):
    code: str = Field(min_length=1, max_length=100)
    message: str = Field(min_length=1, max_length=2000)

    @field_validator("code", "message")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Error details must not be blank.")
        return value


class DocumentLocation(Contract):
    """Half-open character offsets into the NORMALIZED text; page numbers start at 1."""

    start_offset: int = Field(ge=0)
    end_offset: int = Field(ge=0)
    page_number: int | None = Field(default=None, ge=1)
    start_seconds: float | None = Field(default=None, ge=0)
    end_seconds: float | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def ordered_bounds(self) -> Self:
        if self.end_offset <= self.start_offset:
            raise ValueError("Location end must be after its start.")
        if (self.start_seconds is None) != (self.end_seconds is None):
            raise ValueError("Provide both video timestamps or neither.")
        if self.start_seconds is not None and self.end_seconds < self.start_seconds:
            raise ValueError("Video timestamps must be ordered.")
        return self


class NormalizedDocument(MetadataContract):
    content: str = Field(min_length=1)
    title: str | None = Field(default=None, max_length=1000)
    language: str | None = Field(default=None, max_length=35)
    mime_type: str = Field(default="text/plain", min_length=1, max_length=255)
    extractor_name: str = Field(default="manual", min_length=1, max_length=100)
    extractor_version: str | None = Field(default=None, max_length=100)
    extracted_at: datetime = Field(default_factory=utc_now)
    locations: list[DocumentLocation] = Field(default_factory=list)

    @field_validator("content")
    @classmethod
    def normalize_text(cls, value: str) -> str:
        value = normalize_content(value)
        if not value.strip():
            raise ValueError("Document content must not be blank.")
        return value

    @field_validator("extracted_at")
    @classmethod
    def aware_timestamp(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Extraction timestamp must include a timezone.")
        return value.astimezone(timezone.utc)

    @model_validator(mode="after")
    def locations_in_content(self) -> Self:
        if any(location.end_offset > len(self.content) for location in self.locations):
            raise ValueError("Location exceeds normalized document length.")
        return self


class SourceRecord(MetadataContract):
    id: str
    source_type: SourceType
    original_url: str | None
    canonical_url: str | None
    file_identity: str | None
    title: str | None
    status: SourceStatus
    content_hash: str | None
    extracted_at: datetime | None
    last_error_code: str | None
    last_error_message: str | None
    last_error_at: datetime | None
    created_at: datetime
    updated_at: datetime


class DocumentRecord(NormalizedDocument):
    id: str
    source_id: str
    version: int
    content_hash: str
    is_active: bool
    created_at: datetime
    compression_algorithm: str
    uncompressed_bytes: int
    compressed_bytes: int


class DocumentVersionSummary(MetadataContract):
    """Version metadata without decompressed document content or storage internals."""

    id: str
    version: int = Field(ge=1)
    title: str | None
    language: str | None
    mime_type: str
    extracted_at: datetime
    created_at: datetime
    is_active: bool


class CompletionResult(Contract):
    source: SourceRecord
    document: DocumentRecord
    reused_document: bool
    duplicate_source_ids: list[str]
