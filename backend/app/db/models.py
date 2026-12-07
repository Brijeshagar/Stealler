"""Source provenance, document versions, and shared losslessly compressed text."""

from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import (
    JSON, Boolean, CheckConstraint, DateTime, Enum, ForeignKey, Index,
    Integer, LargeBinary, String, Text, UniqueConstraint, text,
)
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import TypeDecorator

from app.core.types import (
    ConversationMessageRole, ConversationMessageStatus, ConversationMode,
    SourceStatus, SourceType, utc_now,
)
from app.core.compression import CompressedContent, decompress_text


class UTCDateTime(TypeDecorator[datetime]):
    """SQLite stores naive UTC; Python callers always receive timezone-aware UTC."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Database timestamps must include a timezone.")
        return value.astimezone(timezone.utc).replace(tzinfo=None)

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        return value.replace(tzinfo=timezone.utc) if value is not None else None


class Base(DeclarativeBase):
    pass


def new_id() -> str:
    return str(uuid4())


class Source(Base):
    __tablename__ = "sources"
    __table_args__ = (
        CheckConstraint(
            "(original_url IS NOT NULL AND canonical_url IS NOT NULL AND file_identity IS NULL) "
            "OR (original_url IS NULL AND canonical_url IS NULL AND file_identity IS NOT NULL)",
            name="ck_source_identity",
        ),
        CheckConstraint(
            "content_hash IS NULL OR (length(content_hash) = 64 AND content_hash NOT GLOB '*[^0-9a-f]*')",
            name="ck_source_hash",
        ),
        CheckConstraint(
            "status != 'completed' OR (content_hash IS NOT NULL AND extracted_at IS NOT NULL)",
            name="ck_completed_metadata",
        ),
        CheckConstraint(
            "(last_error_code IS NULL AND last_error_message IS NULL AND last_error_at IS NULL) "
            "OR (last_error_code IS NOT NULL AND last_error_message IS NOT NULL AND last_error_at IS NOT NULL)",
            name="ck_error_details",
        ),
        CheckConstraint(
            "status NOT IN ('failed', 'unsupported') OR last_error_code IS NOT NULL",
            name="ck_failure_reason",
        ),
        Index("ix_sources_listing", "created_at", "id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    source_type: Mapped[SourceType] = mapped_column(Enum(
        SourceType, native_enum=False, create_constraint=True, validate_strings=True,
        values_callable=lambda values: [value.value for value in values], name="source_type",
    ))
    original_url: Mapped[str | None] = mapped_column(Text)
    canonical_url: Mapped[str | None] = mapped_column(Text, unique=True)
    file_identity: Mapped[str | None] = mapped_column(Text, unique=True)
    title: Mapped[str | None] = mapped_column(Text)
    status: Mapped[SourceStatus] = mapped_column(Enum(
        SourceStatus, native_enum=False, create_constraint=True, validate_strings=True,
        values_callable=lambda values: [value.value for value in values], name="source_status",
    ), default=SourceStatus.PENDING, index=True)
    content_hash: Mapped[str | None] = mapped_column(String(64), index=True)
    source_metadata: Mapped[dict[str, Any]] = mapped_column("metadata", JSON, default=dict)
    extracted_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    last_error_code: Mapped[str | None] = mapped_column(String(100))
    last_error_message: Mapped[str | None] = mapped_column(Text)
    last_error_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, onupdate=utc_now)


class StoredContent(Base):
    __tablename__ = "document_contents"
    __table_args__ = (
        CheckConstraint("compression_algorithm = 'zlib'", name="ck_compression_algorithm"),
        CheckConstraint("uncompressed_bytes > 0", name="ck_uncompressed_bytes"),
        CheckConstraint("length(compressed_content) > 0", name="ck_compressed_content"),
        CheckConstraint(
            "length(content_hash) = 64 AND content_hash NOT GLOB '*[^0-9a-f]*'",
            name="ck_stored_content_hash",
        ),
    )

    content_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    compressed_content: Mapped[bytes] = mapped_column(LargeBinary)
    compression_algorithm: Mapped[str] = mapped_column(String(16))
    uncompressed_bytes: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)

    @property
    def text(self) -> str:
        return decompress_text(CompressedContent(
            self.compressed_content, self.compression_algorithm, self.uncompressed_bytes, self.content_hash,
        ))


class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint("source_id", "version", name="uq_document_version"),
        UniqueConstraint("source_id", "content_hash", name="uq_document_content"),
        CheckConstraint("version >= 1", name="ck_document_version"),
        CheckConstraint(
            "length(content_hash) = 64 AND content_hash NOT GLOB '*[^0-9a-f]*'",
            name="ck_document_hash",
        ),
        Index("uq_active_document", "source_id", unique=True, sqlite_where=text("is_active = 1")),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    source_id: Mapped[str] = mapped_column(ForeignKey("sources.id", ondelete="CASCADE"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    content_hash: Mapped[str] = mapped_column(
        ForeignKey("document_contents.content_hash", ondelete="RESTRICT"), index=True,
    )
    stored_content: Mapped[StoredContent] = relationship(lazy="joined")
    title: Mapped[str | None] = mapped_column(Text)
    language: Mapped[str | None] = mapped_column(String(35))
    mime_type: Mapped[str] = mapped_column(String(255))
    extractor_name: Mapped[str] = mapped_column(String(100))
    extractor_version: Mapped[str | None] = mapped_column(String(100))
    document_metadata: Mapped[dict[str, Any]] = mapped_column("metadata", JSON, default=dict)
    locations: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    is_active: Mapped[bool] = mapped_column(Boolean(create_constraint=True), default=True)
    extracted_at: Mapped[datetime] = mapped_column(UTCDateTime())
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)

    @property
    def content(self) -> str:
        """Maintain the readable-document interface without a duplicate plaintext column."""
        return self.stored_content.text


class Conversation(Base):
    __tablename__ = "conversations"
    __table_args__ = (
        CheckConstraint("length(trim(title)) BETWEEN 1 AND 200", name="ck_conversation_title"),
        Index("ix_conversations_updated", "updated_at", "id"),
        Index("ix_conversations_mode_updated", "mode", "updated_at", "id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    title: Mapped[str] = mapped_column(String(200))
    mode: Mapped[ConversationMode] = mapped_column(Enum(
        ConversationMode, native_enum=False, create_constraint=True, validate_strings=True,
        values_callable=lambda values: [value.value for value in values], name="conversation_mode",
    ))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, onupdate=utc_now)


class ConversationMessage(Base):
    __tablename__ = "conversation_messages"
    __table_args__ = (
        CheckConstraint("length(content) <= 6000", name="ck_conversation_message_content_length"),
        Index("ix_conversation_messages_order", "conversation_id", "created_at", "id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"), index=True)
    role: Mapped[ConversationMessageRole] = mapped_column(Enum(
        ConversationMessageRole, native_enum=False, create_constraint=True, validate_strings=True,
        values_callable=lambda values: [value.value for value in values], name="conversation_message_role",
    ))
    content: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)
    completion_status: Mapped[ConversationMessageStatus] = mapped_column(Enum(
        ConversationMessageStatus, native_enum=False, create_constraint=True, validate_strings=True,
        values_callable=lambda values: [value.value for value in values], name="conversation_message_status",
    ), default=ConversationMessageStatus.COMPLETED)
    result_json: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    source_refs: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON)


class IdeaFeedback(Base):
    __tablename__ = "idea_feedback"
    __table_args__ = (
        UniqueConstraint("message_id", "idea_id", name="uq_idea_feedback_target"),
        CheckConstraint("rating IS NULL OR (rating BETWEEN 1 AND 5)", name="ck_idea_feedback_rating"),
        CheckConstraint("comment IS NULL OR length(comment) <= 2000", name="ck_idea_feedback_comment_length"),
        Index("ix_idea_feedback_conversation", "conversation_id", "created_at", "id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"), index=True)
    message_id: Mapped[str] = mapped_column(ForeignKey("conversation_messages.id", ondelete="CASCADE"), index=True)
    idea_id: Mapped[str] = mapped_column(String(64))
    rating: Mapped[int | None] = mapped_column(Integer)
    tags: Mapped[list[str]] = mapped_column(JSON, default=list)
    comment: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, onupdate=utc_now)


class IdeaRevision(Base):
    __tablename__ = "idea_revisions"
    __table_args__ = (
        UniqueConstraint("parent_message_id", "root_idea_id", "revision_number", name="uq_idea_revision_number"),
        CheckConstraint("revision_number >= 1", name="ck_idea_revision_number"),
        CheckConstraint("instruction IS NULL OR length(instruction) <= 2000", name="ck_idea_revision_instruction_length"),
        Index("ix_idea_revisions_conversation_order", "conversation_id", "created_at", "id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"), index=True)
    parent_message_id: Mapped[str] = mapped_column(ForeignKey("conversation_messages.id", ondelete="CASCADE"), index=True)
    parent_idea_id: Mapped[str] = mapped_column(String(64), index=True)
    root_idea_id: Mapped[str] = mapped_column(String(64), index=True)
    revision_number: Mapped[int] = mapped_column(Integer)
    instruction: Mapped[str | None] = mapped_column(Text)
    source_ids: Mapped[list[str] | None] = mapped_column(JSON)
    feedback_snapshot_json: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    result_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)


class SavedIdea(Base):
    """Minimal bookmark table supporting both original ideas and refined versions."""

    __tablename__ = "saved_ideas"
    __table_args__ = (
        UniqueConstraint("message_id", "idea_id", name="uq_saved_idea_target"),
        Index("ix_saved_ideas_created", "created_at", "id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    conversation_id: Mapped[str | None] = mapped_column(ForeignKey("conversations.id", ondelete="SET NULL"), index=True)
    message_id: Mapped[str | None] = mapped_column(ForeignKey("conversation_messages.id", ondelete="SET NULL"), index=True)
    revision_id: Mapped[str | None] = mapped_column(ForeignKey("idea_revisions.id", ondelete="SET NULL"), index=True)
    idea_id: Mapped[str] = mapped_column(String(64), index=True)
    idea_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)
