"""Readiness information added by the shared ingestion/index coordinator."""

from pydantic import Field, JsonValue

from app.domain.schemas import Contract, SourceError
from app.ingestion.service import IngestionResult


class IngestSourceRequest(Contract):
    url: str = Field(min_length=1, max_length=8192, pattern=r"\S")


class IndexedIngestionResult(IngestionResult):
    """Success means persisted; readiness additionally requires a refreshed index.

    A failed index refresh never pretends the completed ingestion was rolled back.
    Metadata belongs to the stored document, not a fresh extraction on a reused version.
    """

    original_url: str | None = None
    canonical_url: str | None = None
    title: str | None = None
    metadata: dict[str, JsonValue] = Field(default_factory=dict)
    ready_for_questions: bool = False
    chunk_count: int | None = Field(default=None, ge=0)
    index_error: SourceError | None = None
