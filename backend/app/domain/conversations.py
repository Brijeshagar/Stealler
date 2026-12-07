"""Conversation lifecycle and bounded context built on short repository transactions."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import hashlib
import json
import re
from threading import Lock
from typing import Any

from sqlalchemy.exc import IntegrityError

from app.core.errors import ConflictError, NotFoundError
from app.core.types import ConversationMessageRole, ConversationMessageStatus, ConversationMode, utc_now
from app.db.database import Database
from app.db.models import Conversation, ConversationMessage, IdeaFeedback, IdeaRevision, SavedIdea, new_id
from app.db.repositories import ConversationRepository
from app.domain.conversation_naming import generate_fallback_title, generate_title_from_interpretation
from app.domain.conversation_schemas import (
    ConversationContextMessage, ConversationCreate, ConversationDetail,
    ConversationMessageRecord, ConversationSummary, ConversationUpdate,
    IdeaFeedbackRecord, IdeaFeedbackUpsert, IdeaRefinementFeedbackSnapshot, IdeaRevisionRecord,
    SavedIdeaCreate, SavedIdeaRecord,
)
from app.retrieval.contracts import (
    AnswerResult, CitedSource, IDEA_EVALUATION_SCORE_SCALE, IdeaRankingResult,
    RankedIdea, RankingWeights, RetrievedChunk,
)

MAX_CONTEXT_MESSAGES = 8
MAX_CONTEXT_CHARACTERS = 4000
MAX_CONTEXT_CANDIDATE_MESSAGES = 40
MAX_STORED_RESULT_BYTES = 1_000_000
_WORD = re.compile(r"[a-z0-9]{3,}", re.IGNORECASE)
_STOP_WORDS = {"the", "and", "for", "with", "from", "that", "this", "what", "how", "could", "would", "about", "into", "have", "are", "was", "were", "you", "your", "make", "give", "tell"}


class RefinementContext:
    def __init__(
        self,
        *,
        conversation_id: str,
        parent_message_id: str,
        parent_idea_id: str,
        root_idea_id: str,
        question: str,
        parent_idea: dict[str, Any],
        effective_source_ids: list[str] | None,
        weights: dict[str, Any] | None,
        feedback_snapshot: dict[str, Any] | None,
    ) -> None:
        self.conversation_id = conversation_id
        self.parent_message_id = parent_message_id
        self.parent_idea_id = parent_idea_id
        self.root_idea_id = root_idea_id
        self.question = question
        self.parent_idea = parent_idea
        self.effective_source_ids = effective_source_ids
        self.weights = weights
        self.feedback_snapshot = feedback_snapshot


class ConversationService:
    def __init__(self, database: Database) -> None:
        self.database = database
        self._title_lock = Lock()
        self._pending_auto_titles: dict[str, tuple[str, datetime]] = {}

    def create(self, request: ConversationCreate) -> ConversationSummary:
        now = utc_now()
        conversation = Conversation(
            id=new_id(), title=request.title or "New conversation", mode=request.mode,
            created_at=now, updated_at=now,
        )
        with self.database.transaction(write=True) as session:
            ConversationRepository(session).add(conversation)
            return self._summary(conversation, 0)

    def list(
        self,
        *,
        page: int,
        page_size: int,
        mode: ConversationMode | None = None,
        search: str | None = None,
    ):
        if page < 1 or not 1 <= page_size <= 100:
            raise ValueError("Invalid conversation page.")
        cleaned_search = search.strip() if isinstance(search, str) and search.strip() else None
        with self.database.transaction() as session:
            rows, total = ConversationRepository(session).list(
                mode=mode, search=cleaned_search, limit=page_size, offset=(page - 1) * page_size,
            )
            return {
                "items": [self._summary(conversation, count) for conversation, count in rows],
                "page": page, "page_size": page_size, "total": total,
                "has_next": page * page_size < total,
            }

    def get_title(self, conversation_id: str) -> str | None:
        with self.database.transaction() as session:
            conversation = ConversationRepository(session).get(conversation_id)
            return conversation.title if conversation is not None else None

    def get(self, conversation_id: str, *, page: int = 1, page_size: int = 100) -> ConversationDetail:
        if page < 1 or not 1 <= page_size <= 100:
            raise ValueError("Invalid conversation message page.")
        with self.database.transaction() as session:
            repository = ConversationRepository(session)
            conversation = self._require(repository, conversation_id)
            _, message_total = repository.list_messages(conversation_id, limit=1, offset_from_newest=0)
            messages, _ = repository.list_messages(
                conversation_id, limit=page_size, offset_from_newest=(page - 1) * page_size,
            )
            summary = self._summary(conversation, message_total)
            feedback_rows = repository.list_idea_feedback(conversation_id)
            revision_rows = repository.list_idea_revisions(conversation_id)
            saved_rows = repository.list_saved_ideas_for_conversation(conversation_id)
            feedback_by_key = {(item.message_id, item.idea_id): item for item in feedback_rows}
            return ConversationDetail(
                **summary.model_dump(),
                messages=[self._message(message) for message in messages],
                idea_feedback=[self._feedback(row) for row in feedback_rows],
                idea_revisions=[self._revision(row) for row in revision_rows],
                saved_ideas=[
                    self._saved_idea_record(
                        row,
                        conversation=conversation,
                        live_feedback=feedback_by_key.get((row.message_id, row.idea_id)) if row.message_id else None,
                    )
                    for row in saved_rows
                ],
                message_page=page, message_page_size=page_size,
                total_messages=message_total,
                has_older_messages=page * page_size < message_total,
            )

    def update(self, conversation_id: str, request: ConversationUpdate) -> ConversationSummary:
        changes: dict[str, Any] = request.model_dump(mode="python", exclude_unset=True)
        with self.database.transaction(write=True) as session:
            repository = ConversationRepository(session)
            conversation = self._require(repository, conversation_id)
            if "mode" in changes and changes["mode"] != conversation.mode:
                _, count = repository.list_messages(conversation_id, limit=1, offset_from_newest=0)
                if count:
                    raise ConflictError("A conversation's mode is fixed after its first message.")
            if changes:
                # Advance updated_at monotonically so concurrent first-turn completion detects manual edits,
                # even when the user picks the same string as the provisional fallback title.
                changes["updated_at"] = max(utc_now(), conversation.updated_at + timedelta(microseconds=1))
                repository.update(conversation, changes)
            _, count = repository.list_messages(conversation_id, limit=1, offset_from_newest=0)
            return self._summary(conversation, count)

    def upsert_idea_feedback(
        self,
        conversation_id: str,
        message_id: str,
        idea_id: str,
        request: IdeaFeedbackUpsert,
    ) -> IdeaFeedbackRecord:
        with self.database.transaction(write=True) as session:
            repository = ConversationRepository(session)
            self._require_ranked_idea(repository, conversation_id, message_id, idea_id)
            existing = repository.get_idea_feedback(message_id, idea_id)
            now = utc_now()
            if existing is not None:
                existing.rating = request.rating
                existing.tags = list(request.tags)
                existing.comment = request.comment
                existing.updated_at = now
                session.flush()
                self._sync_saved_feedback_snapshot(repository, message_id, idea_id, existing)
                return self._feedback(existing)
            created = repository.add_idea_feedback(IdeaFeedback(
                id=new_id(),
                conversation_id=conversation_id,
                message_id=message_id,
                idea_id=idea_id,
                rating=request.rating,
                tags=list(request.tags),
                comment=request.comment,
                created_at=now,
                updated_at=now,
            ))
            self._sync_saved_feedback_snapshot(repository, message_id, idea_id, created)
            return self._feedback(created)

    def delete_idea_feedback(self, conversation_id: str, message_id: str, idea_id: str) -> None:
        with self.database.transaction(write=True) as session:
            repository = ConversationRepository(session)
            self._require_ranked_idea(repository, conversation_id, message_id, idea_id)
            existing = repository.get_idea_feedback(message_id, idea_id)
            if existing is None:
                raise NotFoundError("Idea feedback was not found.")
            repository.delete_idea_feedback(existing)
            self._sync_saved_feedback_snapshot(repository, message_id, idea_id, None)

    def save_idea(self, request: SavedIdeaCreate) -> SavedIdeaRecord:
        try:
            with self.database.transaction(write=True) as session:
                repository = ConversationRepository(session)
                message, ranked_dict, root_idea_id, _, _ = self._require_ranked_idea(
                    repository, request.conversation_id, request.message_id, request.idea_id,
                )
                if repository.get_saved_idea_by_target(request.message_id, request.idea_id) is not None:
                    raise ConflictError("This idea is already saved.")
                conversation = self._require(repository, request.conversation_id)
                revision = repository.get_idea_revision_by_message_and_id(request.message_id, request.idea_id)
                if revision is not None:
                    revision_id = revision.id
                    revision_number = revision.revision_number
                    parent_idea_id = revision.parent_idea_id
                    sources = list((revision.result_json or {}).get("sources", []))
                else:
                    revision_id = None
                    revision_number = None
                    parent_idea_id = None
                    sources = list((message.result_json or {}).get("sources", [])) if isinstance(message.result_json, dict) else []
                live_feedback = repository.get_idea_feedback(request.message_id, request.idea_id)
                feedback_snap = (
                    {
                        "rating": live_feedback.rating,
                        "tags": list(live_feedback.tags or []),
                        "comment": live_feedback.comment,
                    }
                    if live_feedback is not None
                    else None
                )
                snapshot = {
                    "ranked_idea": ranked_dict,
                    "feedback_snapshot": feedback_snap,
                    "revision_number": revision_number,
                    "root_idea_id": root_idea_id,
                    "parent_idea_id": parent_idea_id,
                    "conversation_title": conversation.title,
                    "sources": sources,
                }
                saved = repository.add_saved_idea(SavedIdea(
                    id=new_id(),
                    conversation_id=request.conversation_id,
                    message_id=request.message_id,
                    revision_id=revision_id,
                    idea_id=request.idea_id,
                    idea_json=snapshot,
                    created_at=utc_now(),
                ))
                return self._saved_idea_record(saved, conversation=conversation, live_feedback=live_feedback)
        except IntegrityError:
            raise ConflictError("This idea is already saved.") from None

    def list_saved_ideas(
        self,
        *,
        search: str | None = None,
        sort_by: str = "saved_at",
        sort_order: str = "desc",
        page: int = 1,
        page_size: int = 20,
    ) -> dict[str, Any]:
        if page < 1 or not 1 <= page_size <= 100:
            raise ValueError("Invalid saved ideas page.")
        if sort_by not in {"saved_at", "score", "rating"} or sort_order not in {"asc", "desc"}:
            raise ValueError("Invalid saved ideas sort option.")
        with self.database.transaction() as session:
            repository = ConversationRepository(session)
            rows = repository.list_all_saved_ideas()
            records: list[SavedIdeaRecord] = []
            for row in rows:
                conversation = repository.get(row.conversation_id) if row.conversation_id else None
                live_feedback = (
                    repository.get_idea_feedback(row.message_id, row.idea_id)
                    if row.message_id is not None
                    else None
                )
                records.append(self._saved_idea_record(
                    row, conversation=conversation, live_feedback=live_feedback,
                ))

        term = (search or "").strip().casefold()
        if term:
            records = [item for item in records if self._matches_saved_search(item, term)]

        descending = sort_order == "desc"
        if sort_by == "saved_at":
            records.sort(key=lambda item: (item.created_at, item.id), reverse=descending)
        elif sort_by == "score":
            records.sort(key=lambda item: (item.ranked_idea.aggregate_score, item.created_at, item.id), reverse=descending)
        else:  # sort_by == "rating"
            rated = [item for item in records if item.feedback and item.feedback.rating is not None]
            unrated = [item for item in records if not (item.feedback and item.feedback.rating is not None)]
            rated.sort(
                key=lambda item: (item.feedback.rating, item.created_at, item.id),  # type: ignore[union-attr]
                reverse=descending,
            )
            unrated.sort(key=lambda item: (item.created_at, item.id), reverse=True)
            records = rated + unrated

        total = len(records)
        start = (page - 1) * page_size
        return {
            "items": records[start:start + page_size],
            "page": page,
            "page_size": page_size,
            "total": total,
            "has_next": start + page_size < total,
        }

    def delete_saved_idea(self, saved_id: str) -> None:
        with self.database.transaction(write=True) as session:
            repository = ConversationRepository(session)
            saved = repository.get_saved_idea(saved_id)
            if saved is None:
                raise NotFoundError("Saved idea was not found.")
            repository.delete_saved_idea(saved)

    def prepare_refinement(
        self,
        conversation_id: str,
        message_id: str,
        idea_id: str,
        *,
        has_explicit_source_ids: bool,
        explicit_source_ids: list[str] | None,
    ) -> RefinementContext:
        with self.database.transaction() as session:
            repository = ConversationRepository(session)
            message, parent_idea_dict, root_idea_id, parent_source_ids, weights_dict = self._require_ranked_idea(
                repository, conversation_id, message_id, idea_id,
            )
            feedback_row = repository.get_idea_feedback(message_id, idea_id)
            feedback_snapshot = (
                {
                    "rating": feedback_row.rating,
                    "tags": list(feedback_row.tags or []),
                    "comment": feedback_row.comment,
                }
                if feedback_row is not None
                else None
            )
            effective_source_ids = explicit_source_ids if has_explicit_source_ids else parent_source_ids
            question = (
                message.result_json.get("question")
                if isinstance(message.result_json, dict) and isinstance(message.result_json.get("question"), str)
                else message.content
            )
            return RefinementContext(
                conversation_id=conversation_id,
                parent_message_id=message_id,
                parent_idea_id=idea_id,
                root_idea_id=root_idea_id,
                question=question,
                parent_idea=parent_idea_dict,
                effective_source_ids=list(effective_source_ids) if effective_source_ids is not None else None,
                weights=weights_dict,
                feedback_snapshot=feedback_snapshot,
            )

    def commit_refinement(
        self,
        context: RefinementContext,
        *,
        revision_id: str,
        instruction: str | None,
        source_ids: list[str] | None,
        payload: dict[str, Any],
    ) -> IdeaRevisionRecord:
        serialized = json.dumps(payload, ensure_ascii=True, separators=(",", ":"))
        if len(serialized.encode("utf-8")) > MAX_STORED_RESULT_BYTES:
            raise ConflictError("Refined idea payload exceeds storage limits.")
        with self.database.transaction(write=True) as session:
            repository = ConversationRepository(session)
            self._require_ranked_idea(
                repository, context.conversation_id, context.parent_message_id, context.parent_idea_id,
            )
            existing = repository.list_idea_revisions_for_root(context.parent_message_id, context.root_idea_id)
            next_number = max((item.revision_number for item in existing), default=0) + 1
            created = repository.add_idea_revision(IdeaRevision(
                id=revision_id,
                conversation_id=context.conversation_id,
                parent_message_id=context.parent_message_id,
                parent_idea_id=context.parent_idea_id,
                root_idea_id=context.root_idea_id,
                revision_number=next_number,
                instruction=instruction,
                source_ids=source_ids,
                feedback_snapshot_json=context.feedback_snapshot,
                result_json=payload,
                created_at=utc_now(),
            ))
            return self._revision(created)

    def delete(self, conversation_id: str) -> None:
        with self.database.transaction(write=True) as session:
            repository = ConversationRepository(session)
            conversation = self._require(repository, conversation_id)
            if repository.has_pending_messages(conversation_id):
                raise ConflictError(
                    "Cannot delete a conversation while a request or refinement is still running.",
                    code="conversation_busy",
                )
            repository.delete(conversation)

    def begin_turn(
        self,
        conversation_id: str,
        *,
        mode: ConversationMode,
        original_content: str,
        source_ids: list[str] | None = None,
    ) -> tuple[str, list[ConversationContextMessage]]:
        if not original_content.strip() or len(original_content) > 6000:
            raise ValueError("Conversation message must contain 1 to 6,000 characters.")
        history = self.context(conversation_id, current_message=original_content, source_ids=source_ids)
        message_id = new_id()
        provisional_guard: tuple[str, datetime] | None = None
        with self.database.transaction(write=True) as session:
            repository = ConversationRepository(session)
            conversation = self._require(repository, conversation_id)
            if conversation.mode != mode:
                raise ConflictError("Conversation mode does not match this request.")
            latest_messages, count = repository.list_messages(conversation_id, limit=1, offset_from_newest=0)
            now = max(utc_now(), conversation.updated_at + timedelta(microseconds=1))
            if latest_messages and latest_messages[0].created_at >= now:
                now = latest_messages[0].created_at + timedelta(microseconds=1)
            if (
                count == 0
                and conversation.title == "New conversation"
                and conversation.updated_at <= conversation.created_at
            ):
                provisional = generate_fallback_title(original_content, mode)
                conversation.title = provisional
                provisional_guard = (provisional, now)
            conversation.updated_at = now
            repository.add_message(ConversationMessage(
                id=message_id, conversation_id=conversation_id, role=ConversationMessageRole.USER,
                content=original_content, created_at=now,
                completion_status=ConversationMessageStatus.PENDING,
            ))
        if provisional_guard is not None:
            with self._title_lock:
                self._pending_auto_titles[message_id] = provisional_guard
        return message_id, history

    def finish_turn(
        self,
        user_message_id: str,
        result: AnswerResult | IdeaRankingResult,
        *,
        assistant_message_id: str | None = None,
    ) -> bool:
        with self._title_lock:
            title_guard = self._pending_auto_titles.pop(user_message_id, None)
        data = result.model_dump(mode="json")
        serialized = json.dumps(data, ensure_ascii=True, separators=(",", ":"))
        if len(serialized.encode("utf-8")) > MAX_STORED_RESULT_BYTES:
            self.mark_incomplete(user_message_id)
            return False
        evidence = [source.model_dump(mode="json") for source in result.sources]
        status = ConversationMessageStatus.COMPLETED if result.success else ConversationMessageStatus.FAILED
        content = self._assistant_content(result)
        with self.database.transaction(write=True) as session:
            repository = ConversationRepository(session)
            user_message = repository.get_message(user_message_id)
            if user_message is None:
                raise NotFoundError("Conversation message was not found.")
            if user_message.completion_status == ConversationMessageStatus.CANCELLED:
                return False
            if user_message.completion_status != ConversationMessageStatus.PENDING:
                return False
            user_message.completion_status = status
            conversation = self._require(repository, user_message.conversation_id)
            assistant_time = max(utc_now(), user_message.created_at + timedelta(microseconds=1), conversation.updated_at + timedelta(microseconds=1))
            if title_guard is not None:
                expected_title, expected_updated_at = title_guard
                if conversation.title == expected_title and conversation.updated_at == expected_updated_at:
                    conversation.title = generate_title_from_interpretation(
                        user_message.content, result.interpretation, conversation.mode,
                    )
            conversation.updated_at = assistant_time
            repository.add_message(ConversationMessage(
                id=assistant_message_id or new_id(), conversation_id=user_message.conversation_id,
                role=ConversationMessageRole.ASSISTANT, content=content,
                created_at=assistant_time, completion_status=status,
                result_json=data, source_refs=evidence,
            ))
        return True

    def mark_incomplete(self, user_message_id: str) -> None:
        with self._title_lock:
            self._pending_auto_titles.pop(user_message_id, None)
        with self.database.transaction(write=True) as session:
            repository = ConversationRepository(session)
            message = repository.get_message(user_message_id)
            if message is not None and message.completion_status == ConversationMessageStatus.PENDING:
                message.completion_status = ConversationMessageStatus.INCOMPLETE

    def recover_incomplete(self) -> int:
        """On API startup, mark user requests interrupted by a prior process stop."""
        with self.database.transaction(write=True) as session:
            repository = ConversationRepository(session)
            pending = repository.pending_messages()
            for message in pending:
                message.completion_status = ConversationMessageStatus.INCOMPLETE
                with self._title_lock:
                    self._pending_auto_titles.pop(message.id, None)
            return len(pending)

    def cancel_pending(self, conversation_id: str) -> bool:
        """Record a client stop-waiting request; in-flight model work itself is synchronous."""
        with self.database.transaction(write=True) as session:
            repository = ConversationRepository(session)
            conversation = self._require(repository, conversation_id)
            messages, _ = repository.list_messages(conversation_id, limit=100, offset_from_newest=0)
            latest = next((message for message in reversed(messages)
                           if message.role == ConversationMessageRole.USER
                           and message.completion_status == ConversationMessageStatus.PENDING), None)
            if latest is None:
                return False
            latest.completion_status = ConversationMessageStatus.CANCELLED
            conversation.updated_at = max(utc_now(), conversation.updated_at + timedelta(microseconds=1))
            with self._title_lock:
                self._pending_auto_titles.pop(latest.id, None)
            return True

    def context(
        self,
        conversation_id: str,
        *,
        current_message: str | None = None,
        source_ids: list[str] | None = None,
    ) -> list[ConversationContextMessage]:
        with self.database.transaction() as session:
            repository = ConversationRepository(session)
            self._require(repository, conversation_id)
            if source_ids == []:
                return []
            limit = MAX_CONTEXT_CANDIDATE_MESSAGES if current_message else MAX_CONTEXT_MESSAGES
            rows = repository.context_messages(conversation_id, limit=limit)
        if source_ids is not None:
            rows = self._filter_rows_by_source_ids(rows, source_ids)
        if current_message:
            rows = self._relevant_context(rows, current_message)
        remaining = MAX_CONTEXT_CHARACTERS
        bounded: list[ConversationContextMessage] = []
        for message in rows:
            if remaining <= 0:
                break
            content = message.content[:remaining]
            if content:
                bounded.append(ConversationContextMessage(role=message.role.value, content=content))
                remaining -= len(content)
        return bounded

    @staticmethod
    def _pair_turns(rows: list[ConversationMessage]) -> list[list[ConversationMessage]]:
        turns: list[list[ConversationMessage]] = []
        pending: list[ConversationMessage] = []
        for message in rows:
            if message.role == ConversationMessageRole.USER:
                if pending:
                    turns.append(pending)
                pending = [message]
            elif pending:
                pending.append(message)
                turns.append(pending)
                pending = []
        if pending:
            turns.append(pending)
        return turns

    @classmethod
    def _filter_rows_by_source_ids(
        cls,
        rows: list[ConversationMessage],
        source_ids: list[str],
    ) -> list[ConversationMessage]:
        allowed = set(source_ids)
        if not allowed:
            return []
        return [
            message
            for turn in cls._pair_turns(rows)
            if cls._turn_allowed_for_sources(turn, allowed)
            for message in turn
        ]

    @staticmethod
    def _turn_allowed_for_sources(turn: list[ConversationMessage], allowed: set[str]) -> bool:
        assistants = [message for message in turn if message.role == ConversationMessageRole.ASSISTANT]
        if not assistants:
            return False
        for message in assistants:
            referenced: set[str] = set()
            if isinstance(message.source_refs, list):
                referenced.update(
                    ref["source_id"]
                    for ref in message.source_refs
                    if isinstance(ref, dict) and isinstance(ref.get("source_id"), str) and ref["source_id"]
                )
            result = message.result_json if isinstance(message.result_json, dict) else None
            if result is not None:
                for key in ("sources", "retrieved_context"):
                    items = result.get(key)
                    if isinstance(items, list):
                        referenced.update(
                            item["source_id"]
                            for item in items
                            if isinstance(item, dict) and isinstance(item.get("source_id"), str) and item["source_id"]
                        )
            if referenced:
                if not referenced.issubset(allowed):
                    return False
                continue
            status = result.get("status") if result is not None else None
            if status != "insufficient_evidence":
                return False
        return True

    @classmethod
    def _relevant_context(cls, rows: list[ConversationMessage], current_message: str) -> list[ConversationMessage]:
        """Select up to four complete recent turns, preferring lexical relevance.

        The latest completed turn is always retained for pronouns and short
        elliptical requests. Older turns enter only when their vocabulary or
        numbered idea list matches the current request.
        """
        turns = cls._pair_turns(rows)
        if not turns:
            return []

        query_words = {word.casefold() for word in _WORD.findall(current_message)} - _STOP_WORDS
        has_ordinal = bool(re.search(r"\b(first|second|third|\d+(?:st|nd|rd|th))\b", current_message, re.IGNORECASE))
        scored: list[tuple[float, int, list[ConversationMessage]]] = []
        for index, turn in enumerate(turns):
            text = " ".join(message.content for message in turn)
            words = {word.casefold() for word in _WORD.findall(text)} - _STOP_WORDS
            overlap = len(words & query_words)
            score = float(overlap)
            assistant_text = " ".join(message.content for message in turn if message.role == ConversationMessageRole.ASSISTANT)
            if has_ordinal and re.search(r"(?m)^\s*[1-5][.)]", assistant_text):
                score += 2.0
            if index == len(turns) - 1:
                score += 0.25
            scored.append((score, index, turn))
        selected = sorted(scored, key=lambda item: (item[0], item[1]), reverse=True)[:4]
        return [message for _, _, turn in sorted(selected, key=lambda item: item[1]) for message in turn][-
            MAX_CONTEXT_MESSAGES:
        ]

    @staticmethod
    def _require(repository: ConversationRepository, conversation_id: str) -> Conversation:
        conversation = repository.get(conversation_id)
        if conversation is None:
            raise NotFoundError("Conversation was not found.")
        return conversation

    @classmethod
    def _require_ranked_idea(
        cls,
        repository: ConversationRepository,
        conversation_id: str,
        message_id: str,
        idea_id: str,
    ) -> tuple[ConversationMessage, dict[str, Any], str, list[str] | None, dict[str, Any] | None]:
        conversation = cls._require(repository, conversation_id)
        message = repository.get_message(message_id)
        if message is None or message.conversation_id != conversation_id:
            raise NotFoundError("Conversation message was not found.")
        if conversation.mode != ConversationMode.IDEAS:
            raise ConflictError("Idea feedback is only supported in Idea Studio conversations.")
        if (
            message.role != ConversationMessageRole.ASSISTANT
            or message.completion_status != ConversationMessageStatus.COMPLETED
        ):
            raise ConflictError("Feedback can only be recorded for completed idea results.")
        result = message.result_json
        ranked_ideas = result.get("ranked_ideas") if isinstance(result, dict) else None
        if not isinstance(result, dict) or result.get("status") != "ranked" or not isinstance(ranked_ideas, list):
            raise ConflictError("This message does not contain ranked ideas.")
        for index, item in enumerate(ranked_ideas):
            if not isinstance(item, dict):
                continue
            candidate_id = item.get("idea_id") or legacy_idea_id(message.id, index)
            if idea_id == candidate_id:
                parent_copy = {**item, "idea_id": candidate_id}
                source_ids = result.get("source_ids")
                weights = result.get("weights") if isinstance(result.get("weights"), dict) else None
                return message, parent_copy, candidate_id, source_ids, weights
        revision = repository.get_idea_revision_by_message_and_id(message_id, idea_id)
        if (
            revision is not None
            and isinstance(revision.result_json, dict)
            and isinstance(revision.result_json.get("ranked_idea"), dict)
        ):
            weights = (
                revision.result_json.get("weights")
                if isinstance(revision.result_json.get("weights"), dict)
                else None
            )
            return message, revision.result_json["ranked_idea"], revision.root_idea_id, revision.source_ids, weights
        raise NotFoundError("Target idea was not found in this message.")

    @staticmethod
    def _summary(conversation: Conversation, message_count: int) -> ConversationSummary:
        return ConversationSummary(
            id=conversation.id, title=conversation.title, mode=conversation.mode,
            created_at=conversation.created_at, updated_at=conversation.updated_at,
            message_count=message_count,
        )

    @staticmethod
    def _hydrate_result(message: ConversationMessage) -> dict[str, Any] | None:
        result = message.result_json
        if not isinstance(result, dict) or not isinstance(result.get("ranked_ideas"), list):
            return result
        hydrated_ideas = []
        for index, item in enumerate(result["ranked_ideas"]):
            if isinstance(item, dict) and not item.get("idea_id"):
                hydrated_ideas.append({**item, "idea_id": legacy_idea_id(message.id, index)})
            else:
                hydrated_ideas.append(item)
        return {**result, "ranked_ideas": hydrated_ideas}

    @classmethod
    def _message(cls, message: ConversationMessage) -> ConversationMessageRecord:
        return ConversationMessageRecord(
            id=message.id, conversation_id=message.conversation_id, role=message.role,
            content=message.content, created_at=message.created_at,
            completion_status=message.completion_status, result=cls._hydrate_result(message),
            source_refs=message.source_refs,
        )

    @staticmethod
    def _feedback(feedback: IdeaFeedback) -> IdeaFeedbackRecord:
        return IdeaFeedbackRecord(
            id=feedback.id,
            conversation_id=feedback.conversation_id,
            message_id=feedback.message_id,
            idea_id=feedback.idea_id,
            rating=feedback.rating,
            tags=list(feedback.tags or []),
            comment=feedback.comment,
            created_at=feedback.created_at,
            updated_at=feedback.updated_at,
        )

    @staticmethod
    def _revision(revision: IdeaRevision) -> IdeaRevisionRecord:
        result = revision.result_json if isinstance(revision.result_json, dict) else {}
        feedback_snap = (
            IdeaRefinementFeedbackSnapshot.model_validate(revision.feedback_snapshot_json)
            if isinstance(revision.feedback_snapshot_json, dict)
            else None
        )
        return IdeaRevisionRecord(
            id=revision.id,
            conversation_id=revision.conversation_id,
            parent_message_id=revision.parent_message_id,
            parent_idea_id=revision.parent_idea_id,
            root_idea_id=revision.root_idea_id,
            revision_number=revision.revision_number,
            instruction=revision.instruction,
            source_ids=revision.source_ids,
            feedback_snapshot=feedback_snap,
            ranked_idea=RankedIdea.model_validate(result["ranked_idea"]),
            sources=[CitedSource.model_validate(item) for item in result.get("sources", [])],
            retrieved_context=[RetrievedChunk.model_validate(item) for item in result.get("retrieved_context", [])],
            score_scale=result.get("score_scale") or IDEA_EVALUATION_SCORE_SCALE,
            weights=RankingWeights.model_validate(result["weights"]) if result.get("weights") else RankingWeights(),
            decision_support_note=result.get("decision_support_note") or "",
            diagnostics=result.get("diagnostics") or {},
            created_at=revision.created_at,
        )

    @staticmethod
    def _sync_saved_feedback_snapshot(
        repository: ConversationRepository,
        message_id: str,
        idea_id: str,
        feedback: IdeaFeedback | None,
    ) -> None:
        saved = repository.get_saved_idea_by_target(message_id, idea_id)
        if saved is None:
            return
        snap = (
            {
                "rating": feedback.rating,
                "tags": list(feedback.tags or []),
                "comment": feedback.comment,
            }
            if feedback is not None
            else None
        )
        raw = dict(saved.idea_json) if isinstance(saved.idea_json, dict) else {}
        if "ranked_idea" in raw:
            raw["feedback_snapshot"] = snap
        else:
            raw = {"ranked_idea": raw, "feedback_snapshot": snap}
        saved.idea_json = raw

    @staticmethod
    def _saved_idea_record(
        saved: SavedIdea,
        *,
        conversation: Conversation | None = None,
        live_feedback: IdeaFeedback | None = None,
    ) -> SavedIdeaRecord:
        raw = saved.idea_json if isinstance(saved.idea_json, dict) else {}
        ranked_payload = raw.get("ranked_idea") if "ranked_idea" in raw else raw
        ranked_idea = RankedIdea.model_validate(ranked_payload)
        if ranked_idea.idea_id is None:
            ranked_idea = ranked_idea.model_copy(update={"idea_id": saved.idea_id})

        if live_feedback is not None:
            feedback = IdeaRefinementFeedbackSnapshot(
                rating=live_feedback.rating,
                tags=list(live_feedback.tags or []),
                comment=live_feedback.comment,
            )
        elif isinstance(raw.get("feedback_snapshot"), dict):
            feedback = IdeaRefinementFeedbackSnapshot.model_validate(raw["feedback_snapshot"])
        else:
            feedback = None

        revision_number = raw.get("revision_number")
        sources_raw = raw.get("sources") if isinstance(raw.get("sources"), list) else []
        return SavedIdeaRecord(
            id=saved.id,
            conversation_id=saved.conversation_id,
            message_id=saved.message_id,
            revision_id=saved.revision_id,
            idea_id=saved.idea_id,
            is_revision=bool(saved.revision_id is not None or revision_number is not None),
            revision_number=revision_number if isinstance(revision_number, int) else None,
            root_idea_id=raw.get("root_idea_id") if isinstance(raw.get("root_idea_id"), str) else None,
            parent_idea_id=raw.get("parent_idea_id") if isinstance(raw.get("parent_idea_id"), str) else None,
            conversation_title=conversation.title if conversation is not None else raw.get("conversation_title"),
            conversation_available=conversation is not None,
            ranked_idea=ranked_idea,
            feedback=feedback,
            sources=[CitedSource.model_validate(item) for item in sources_raw],
            created_at=saved.created_at,
        )

    @staticmethod
    def _matches_saved_search(item: SavedIdeaRecord, term: str) -> bool:
        fields = [
            item.ranked_idea.idea.title,
            item.ranked_idea.idea.description,
            item.ranked_idea.idea.rationale,
            item.ranked_idea.idea.approach,
            item.conversation_title or "",
            item.feedback.comment if item.feedback and item.feedback.comment else "",
            " ".join(item.feedback.tags) if item.feedback else "",
        ]
        return any(term in field.casefold() for field in fields)

    @staticmethod
    def _title(content: str) -> str:
        return generate_fallback_title(content, ConversationMode.CHAT)

    @staticmethod
    def _assistant_content(result: AnswerResult | IdeaRankingResult) -> str:
        if isinstance(result, AnswerResult):
            return result.answer[:6000]
        if result.status == "insufficient_evidence":
            return result.limitation or "The stored knowledge did not provide enough evidence to generate grounded ideas."
        if result.status == "failed":
            return result.limitation or "The idea request could not be completed."
        return "\n".join(f"{item.rank}. {item.idea.title}: {item.idea.description}" for item in result.ranked_ideas)[:6000]


def legacy_idea_id(message_id: str, index: int) -> str:
    """Deterministic fallback identifier for legacy ranked ideas lacking persisted idea_id."""
    digest = hashlib.sha256(f"{message_id}:{index}".encode("utf-8")).hexdigest()[:29]
    return f"legacy-{digest}"
