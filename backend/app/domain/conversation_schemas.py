"""Public conversation contracts and bounded conversational context."""

from datetime import datetime
from typing import Annotated, Literal, Self

from pydantic import Field, JsonValue, StringConstraints, field_validator, model_validator

from app.core.types import ConversationMessageRole, ConversationMessageStatus, ConversationMode
from app.domain.schemas import Contract
from app.retrieval.contracts import (
    CitedSource, IDEA_EVALUATION_SCORE_SCALE, RankedIdea, RankingWeights,
    RetrievedChunk, normalize_source_ids,
)


class ConversationCreate(Contract):
    title: str | None = Field(default=None, max_length=200)
    mode: ConversationMode = ConversationMode.CHAT

    @field_validator("title")
    @classmethod
    def clean_title(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("Conversation title must not be blank.")
        return value.strip() if value is not None else None


class ConversationUpdate(Contract):
    title: str | None = Field(default=None, max_length=200)
    mode: ConversationMode | None = None

    @field_validator("title")
    @classmethod
    def clean_title(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("Conversation title must not be blank.")
        return value.strip() if value is not None else None


class ConversationSummary(Contract):
    id: str
    title: str
    mode: ConversationMode
    created_at: datetime
    updated_at: datetime
    message_count: int = Field(ge=0)


class ConversationMessageRecord(Contract):
    id: str
    conversation_id: str
    role: ConversationMessageRole
    content: str
    created_at: datetime
    completion_status: ConversationMessageStatus
    result: dict[str, JsonValue] | None = None
    source_refs: list[dict[str, JsonValue]] | None = None


class ConversationDetail(ConversationSummary):
    messages: list[ConversationMessageRecord]
    idea_feedback: list["IdeaFeedbackRecord"] = Field(default_factory=list)
    idea_revisions: list["IdeaRevisionRecord"] = Field(default_factory=list)
    saved_ideas: list["SavedIdeaRecord"] = Field(default_factory=list)
    message_page: int = Field(ge=1)
    message_page_size: int = Field(ge=1)
    total_messages: int = Field(ge=0)
    has_older_messages: bool


IDEA_FEEDBACK_TAGS = (
    "Too expensive",
    "Too complex",
    "Needs originality",
    "Needs detail",
    "Not relevant",
    "Good potential",
)

IdeaFeedbackTag = Literal[
    "Too expensive",
    "Too complex",
    "Needs originality",
    "Needs detail",
    "Not relevant",
    "Good potential",
]


class IdeaFeedbackUpsert(Contract):
    rating: int | None = Field(default=None, ge=1, le=5, strict=True)
    tags: list[IdeaFeedbackTag] = Field(default_factory=list, max_length=6)
    comment: str | None = Field(default=None, max_length=2000)

    @field_validator("tags")
    @classmethod
    def deduplicate_tags(cls, value: list[IdeaFeedbackTag]) -> list[IdeaFeedbackTag]:
        return list(dict.fromkeys(value))

    @field_validator("comment")
    @classmethod
    def normalize_comment(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None

    @model_validator(mode="after")
    def require_meaningful_feedback(self) -> Self:
        if self.rating is None and not self.tags and self.comment is None:
            raise ValueError("Provide a star rating, at least one tag, or a written comment.")
        return self


class IdeaFeedbackRecord(Contract):
    id: str
    conversation_id: str
    message_id: str
    idea_id: str
    rating: int | None = None
    tags: list[IdeaFeedbackTag] = Field(default_factory=list)
    comment: str | None = None
    created_at: datetime
    updated_at: datetime


class IdeaRefinementRequest(Contract):
    instruction: str | None = Field(default=None, max_length=2000)
    source_ids: list[str] | None = Field(default=None, max_length=200)

    @field_validator("instruction")
    @classmethod
    def normalize_instruction(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None

    @field_validator("source_ids")
    @classmethod
    def valid_source_ids(cls, value: list[str] | None) -> list[str] | None:
        return normalize_source_ids(value)


class IdeaRefinementFeedbackSnapshot(Contract):
    rating: int | None = None
    tags: list[IdeaFeedbackTag] = Field(default_factory=list)
    comment: str | None = None


class IdeaRevisionRecord(Contract):
    id: str
    conversation_id: str
    parent_message_id: str
    parent_idea_id: str
    root_idea_id: str
    revision_number: int = Field(ge=1)
    instruction: str | None = None
    source_ids: list[str] | None = None
    feedback_snapshot: IdeaRefinementFeedbackSnapshot | None = None
    ranked_idea: RankedIdea
    sources: list[CitedSource] = Field(default_factory=list)
    retrieved_context: list[RetrievedChunk] = Field(default_factory=list)
    score_scale: str = IDEA_EVALUATION_SCORE_SCALE
    weights: RankingWeights = Field(default_factory=RankingWeights)
    decision_support_note: str
    diagnostics: dict[str, object] = Field(default_factory=dict)
    created_at: datetime


class IdeaRefinementResult(Contract):
    success: bool
    status: Literal["refined", "insufficient_evidence", "failed"]
    revision: IdeaRevisionRecord | None = None
    source_ids: list[str] | None = None
    limitation: str | None = None
    warnings: list[str] = Field(default_factory=list)
    error_code: str | None = None
    diagnostics: dict[str, object] = Field(default_factory=dict)


class SavedIdeaCreate(Contract):
    conversation_id: str = Field(min_length=1, max_length=36)
    message_id: str = Field(min_length=1, max_length=36)
    idea_id: str = Field(min_length=1, max_length=64)


class SavedIdeaRecord(Contract):
    id: str
    conversation_id: str | None = None
    message_id: str | None = None
    revision_id: str | None = None
    idea_id: str
    is_revision: bool = False
    revision_number: int | None = None
    root_idea_id: str | None = None
    parent_idea_id: str | None = None
    conversation_title: str | None = None
    conversation_available: bool = False
    ranked_idea: RankedIdea
    feedback: IdeaRefinementFeedbackSnapshot | None = None
    sources: list[CitedSource] = Field(default_factory=list)
    created_at: datetime


class ConversationCancelResult(Contract):
    cancelled: bool


class ConversationContextMessage(Contract):
    """Context only: previous assistant content is never treated as retrieved evidence."""

    role: Literal["user", "assistant"]
    content: Annotated[str, StringConstraints(min_length=1, max_length=4000)]
