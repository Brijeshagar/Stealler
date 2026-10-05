"""Stable string values persisted in SQLite and used by services."""

from datetime import datetime, timezone
from enum import StrEnum


class SourceStatus(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"
    UNSUPPORTED = "unsupported"


class SourceType(StrEnum):
    WEBSITE = "website"
    YOUTUBE = "youtube"
    PDF = "pdf"
    TXT = "txt"
    MARKDOWN = "markdown"


def utc_now() -> datetime:
    return datetime.now(timezone.utc)
