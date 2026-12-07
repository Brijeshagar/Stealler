"""SQL-only persistence helpers. The calling service owns lifecycle rules and transactions."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy import and_, delete, exists, func, select, update
from sqlalchemy.orm import Session

from app.core.types import SourceStatus, SourceType
from app.core.compression import compress_text
from app.core.errors import ContentIntegrityError
from app.core.normalization import content_hash
from app.db.models import Conversation, ConversationMessage, Document, IdeaFeedback, IdeaRevision, SavedIdea, Source, StoredContent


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

    def list_catalog(
        self, *, status: SourceStatus | None, source_type: SourceType | None,
        search: str | None, sort_by: str, descending: bool, limit: int, offset: int,
    ) -> tuple[list[tuple[Source, str | None, int | None, str | None]], int]:
        """Return source rows plus active-document identity without loading stored text."""
        filters = []
        if status is not None:
            filters.append(Source.status == status)
        if source_type is not None:
            filters.append(Source.source_type == source_type)
        if search:
            filters.append(
                Source.title.contains(search, autoescape=True) |
                Source.original_url.contains(search, autoescape=True) |
                Source.canonical_url.contains(search, autoescape=True)
            )
        active = Document.is_active.is_(True)
        latest_version = select(func.max(Document.version)).where(
            Document.source_id == Source.id,
        ).correlate(Source).correlate_except(Document).scalar_subquery()
        sort_columns = {
            "added_at": Source.created_at,
            "title": func.coalesce(Document.title, Source.title),
            "type": Source.source_type,
            "status": Source.status,
            "latest_version": func.coalesce(latest_version, 0),
        }
        order = sort_columns[sort_by].desc() if descending else sort_columns[sort_by].asc()
        query = (
            select(Source, Document.id, latest_version, Document.title)
            .outerjoin(Document, and_(Document.source_id == Source.id, active))
            .where(*filters)
            .order_by(order, Source.id.asc())
            .limit(limit).offset(offset)
        )
        total = self.session.scalar(select(func.count(Source.id)).where(*filters)) or 0
        return list(self.session.execute(query).tuples()), total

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

    def list_summaries_for_source(
        self, source_id: str, *, limit: int, offset: int,
    ) -> tuple[list[tuple[Any, ...]], int]:
        """Select version metadata only; never join/decompress shared content."""
        columns = (
            Document.id, Document.version, Document.title, Document.language, Document.mime_type,
            Document.extracted_at, Document.created_at, Document.is_active, Document.document_metadata,
        )
        rows = list(self.session.execute(
            select(*columns).where(Document.source_id == source_id)
            .order_by(Document.version.desc(), Document.id).limit(limit).offset(offset)
        ).tuples())
        total = self.session.scalar(
            select(func.count(Document.id)).where(Document.source_id == source_id)
        ) or 0
        return rows, total

    def get_summary_for_source(self, source_id: str, document_id: str) -> tuple[Any, ...] | None:
        columns = (
            Document.id, Document.version, Document.title, Document.language, Document.mime_type,
            Document.extracted_at, Document.created_at, Document.is_active, Document.document_metadata,
        )
        return self.session.execute(
            select(*columns).where(Document.source_id == source_id, Document.id == document_id)
        ).tuples().one_or_none()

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


class ConversationRepository:
    """Conversation persistence only; lifecycle rules stay in the domain service."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def add(self, conversation: Conversation) -> Conversation:
        self.session.add(conversation)
        self.session.flush()
        return conversation

    def get(self, conversation_id: str) -> Conversation | None:
        return self.session.get(Conversation, conversation_id)

    def list(
        self,
        *,
        mode: Any = None,
        search: str | None = None,
        limit: int,
        offset: int,
    ) -> tuple[list[tuple[Conversation, int]], int]:
        filters = []
        if mode is not None:
            filters.append(Conversation.mode == mode)
        if search:
            escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            filters.append(Conversation.title.ilike(f"%{escaped}%", escape="\\"))
        count = select(func.count(ConversationMessage.id)).where(
            ConversationMessage.conversation_id == Conversation.id,
        ).correlate(Conversation).scalar_subquery()
        rows = list(self.session.execute(
            select(Conversation, count).where(*filters)
            .order_by(Conversation.updated_at.desc(), Conversation.id).limit(limit).offset(offset)
        ).tuples())
        total = self.session.scalar(select(func.count(Conversation.id)).where(*filters)) or 0
        return rows, total

    def has_pending_messages(self, conversation_id: str) -> bool:
        pending_id = self.session.scalar(select(ConversationMessage.id).where(
            ConversationMessage.conversation_id == conversation_id,
            ConversationMessage.completion_status == "pending",
        ).limit(1))
        return pending_id is not None

    def update(self, conversation: Conversation, changes: Mapping[str, Any]) -> Conversation:
        for name, value in changes.items():
            setattr(conversation, name, value)
        self.session.flush()
        return conversation

    def delete(self, conversation: Conversation) -> None:
        self.session.delete(conversation)
        self.session.flush()

    def add_message(self, message: ConversationMessage) -> ConversationMessage:
        self.session.add(message)
        self.session.flush()
        return message

    def get_message(self, message_id: str) -> ConversationMessage | None:
        return self.session.get(ConversationMessage, message_id)

    def list_messages(
        self, conversation_id: str, *, limit: int, offset_from_newest: int,
    ) -> tuple[list[ConversationMessage], int]:
        total = self.session.scalar(select(func.count(ConversationMessage.id)).where(
            ConversationMessage.conversation_id == conversation_id,
        )) or 0
        newest_first = list(self.session.scalars(
            select(ConversationMessage).where(ConversationMessage.conversation_id == conversation_id)
            .order_by(ConversationMessage.created_at.desc(), ConversationMessage.id.desc())
            .limit(limit).offset(offset_from_newest)
        ))
        newest_first.reverse()
        return newest_first, total

    def context_messages(self, conversation_id: str, *, limit: int) -> list[ConversationMessage]:
        newest_first = list(self.session.scalars(
            select(ConversationMessage).where(
                ConversationMessage.conversation_id == conversation_id,
                ConversationMessage.completion_status == "completed",
            ).order_by(ConversationMessage.created_at.desc(), ConversationMessage.id.desc()).limit(limit)
        ))
        newest_first.reverse()
        return newest_first

    def pending_messages(self) -> list[ConversationMessage]:
        return list(self.session.scalars(select(ConversationMessage).where(
            ConversationMessage.role == "user", ConversationMessage.completion_status == "pending",
        )))

    def get_idea_feedback(self, message_id: str, idea_id: str) -> IdeaFeedback | None:
        return self.session.scalar(select(IdeaFeedback).where(
            IdeaFeedback.message_id == message_id,
            IdeaFeedback.idea_id == idea_id,
        ))

    def list_idea_feedback(self, conversation_id: str) -> list[IdeaFeedback]:
        return list(self.session.scalars(select(IdeaFeedback).where(
            IdeaFeedback.conversation_id == conversation_id,
        ).order_by(IdeaFeedback.created_at.asc(), IdeaFeedback.id.asc())))

    def add_idea_feedback(self, feedback: IdeaFeedback) -> IdeaFeedback:
        self.session.add(feedback)
        self.session.flush()
        return feedback

    def delete_idea_feedback(self, feedback: IdeaFeedback) -> None:
        self.session.delete(feedback)
        self.session.flush()

    def get_idea_revision(self, revision_id: str) -> IdeaRevision | None:
        return self.session.get(IdeaRevision, revision_id)

    def get_idea_revision_by_message_and_id(self, message_id: str, revision_id: str) -> IdeaRevision | None:
        return self.session.scalar(select(IdeaRevision).where(
            IdeaRevision.parent_message_id == message_id,
            IdeaRevision.id == revision_id,
        ))

    def list_idea_revisions(self, conversation_id: str) -> list[IdeaRevision]:
        return list(self.session.scalars(select(IdeaRevision).where(
            IdeaRevision.conversation_id == conversation_id,
        ).order_by(IdeaRevision.revision_number.asc(), IdeaRevision.created_at.asc(), IdeaRevision.id.asc())))

    def list_idea_revisions_for_root(self, message_id: str, root_idea_id: str) -> list[IdeaRevision]:
        return list(self.session.scalars(select(IdeaRevision).where(
            IdeaRevision.parent_message_id == message_id,
            IdeaRevision.root_idea_id == root_idea_id,
        ).order_by(IdeaRevision.revision_number.asc(), IdeaRevision.created_at.asc(), IdeaRevision.id.asc())))

    def add_idea_revision(self, revision: IdeaRevision) -> IdeaRevision:
        self.session.add(revision)
        self.session.flush()
        return revision

    def get_saved_idea(self, saved_id: str) -> SavedIdea | None:
        return self.session.get(SavedIdea, saved_id)

    def get_saved_idea_by_target(self, message_id: str, idea_id: str) -> SavedIdea | None:
        return self.session.scalar(select(SavedIdea).where(
            SavedIdea.message_id == message_id,
            SavedIdea.idea_id == idea_id,
        ))

    def list_saved_ideas_for_conversation(self, conversation_id: str) -> list[SavedIdea]:
        return list(self.session.scalars(select(SavedIdea).where(
            SavedIdea.conversation_id == conversation_id,
        ).order_by(SavedIdea.created_at.desc(), SavedIdea.id.desc())))

    def list_all_saved_ideas(self) -> list[SavedIdea]:
        return list(self.session.scalars(select(SavedIdea).order_by(
            SavedIdea.created_at.desc(), SavedIdea.id.desc(),
        )))

    def add_saved_idea(self, saved: SavedIdea) -> SavedIdea:
        self.session.add(saved)
        self.session.flush()
        return saved

    def delete_saved_idea(self, saved: SavedIdea) -> None:
        self.session.delete(saved)
        self.session.flush()
