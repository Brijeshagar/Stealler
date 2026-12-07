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


class ConversationMode(StrEnum):
    CHAT = "chat"
    IDEAS = "ideas"


class ConversationMessageRole(StrEnum):
    USER = "user"
    ASSISTANT = "assistant"


class ConversationMessageStatus(StrEnum):
    PENDING = "pending"
    COMPLETED = "completed"
    FAILED = "failed"
    INCOMPLETE = "incomplete"
    CANCELLED = "cancelled"


def utc_now() -> datetime:
    return datetime.now(timezone.utc)
