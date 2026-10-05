"""The common source-adapter contract, shared by webpage and YouTube ingestion."""

from typing import Protocol

from app.domain.schemas import NormalizedDocument, SourceRecord


class SourceAdapter(Protocol):
    def can_handle(self, source: SourceRecord) -> bool: ...
    def extract(self, source: SourceRecord, *, allow_network: bool = False) -> NormalizedDocument: ...
