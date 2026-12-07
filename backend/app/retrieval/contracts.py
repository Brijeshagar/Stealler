import math
from typing import Annotated, Literal, Protocol, Self

from pydantic import Field, StringConstraints, field_validator, model_validator

from app.core.errors import SteallerError
from app.core.types import SourceType
from app.domain.schemas import Contract, DocumentLocation


class IntelligenceError(SteallerError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def normalize_source_ids(value: list[str] | None) -> list[str] | None:
    """Validate, strip, and deduplicate optional source ID lists without coalescing [] to None."""
    if value is None:
        return None
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in value:
        source_id = item.strip()
        if not source_id or len(source_id) > 64:
            raise ValueError("Each source_id must contain 1 to 64 non-whitespace characters.")
        if source_id not in seen:
            seen.add(source_id)
            cleaned.append(source_id)
    return cleaned


class RetrievalQuery(Contract):
    text: str = Field(min_length=1, max_length=6000)
    top_k: int = Field(default=5, ge=1, le=50)
    min_score: float = Field(default=0.25, ge=-1, le=1)
    source_ids: list[str] | None = Field(default=None, max_length=200)

    @field_validator("text")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Question cannot be blank.")
        return value

    @field_validator("source_ids")
    @classmethod
    def valid_source_ids(cls, value: list[str] | None) -> list[str] | None:
        return normalize_source_ids(value)


class ChunkReference(Contract):
    chunk_id: str
    source_id: str
    document_id: str
    content_hash: str
    start_offset: int = Field(ge=0)
    end_offset: int = Field(gt=0)


class RetrievedChunk(ChunkReference):
    source_type: SourceType
    original_url: str
    title: str | None
    text: str
    score: float = Field(ge=-1, le=1)
    locations: list[DocumentLocation] = Field(default_factory=list)
    timestamp_url: str | None = None
    retrieval_methods: list[Literal["semantic", "keyword"]] = Field(default_factory=list, max_length=2)
    semantic_rank: int | None = Field(default=None, ge=1)
    keyword_rank: int | None = Field(default=None, ge=1)
    fusion_score: float | None = Field(default=None, ge=0)


class RetrievalResult(Contract):
    query: str
    chunks: list[RetrievedChunk]
    corpus_fingerprint: str
    embedding_identity: dict[str, str | int]
    strategy: str = "semantic-cosine"
    source_ids: list[str] | None = None
    method_diagnostics: dict[str, object] = Field(default_factory=dict)


class Retriever(Protocol):
    def retrieve(self, query: RetrievalQuery) -> RetrievalResult: ...


ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
IdeaApproach = Literal["documentation", "testing", "validation_tooling", "education", "workflow"]


class ResolvedReference(Contract):
    """A conversational reference and its verbatim target from prior context."""

    mention: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    resolved_to: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]


class QueryInterpretation(Contract):
    intent: ShortText
    task_type: Literal["creative", "research", "decision"]
    topics: list[ShortText] = Field(max_length=15)
    domain: ShortText
    constraints: list[ShortText] = Field(max_length=15)
    desired_output: ShortText
    # Defaults preserve the existing interpretation contract; the resolver fills these consistently.
    main_topic: ShortText | None = None
    entities: list[ShortText] = Field(default_factory=list, max_length=20)
    resolved_references: list[ResolvedReference] = Field(default_factory=list, max_length=8)
    ambiguous_references: list[ShortText] = Field(default_factory=list, max_length=8)
    standalone_query: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=6000)] | None = None
    expected_output_format: ShortText | None = None
    requires_context: bool | None = None
    interaction_kind: Literal[
        "greeting",
        "capability",
        "offer_to_share",
        "needs_clarification",
        "knowledge_question",
        "creative_request",
        "followup",
    ] | None = None
    clarifying_question: ShortText | None = None


class EvidenceQuote(Contract):
    evidence_id: str = Field(pattern=r"^E[1-9][0-9]*$")
    quote: str = Field(min_length=8, max_length=1000)


class GroundedClaim(Contract):
    text: str = Field(min_length=1, max_length=2000)
    evidence: list[EvidenceQuote] = Field(min_length=1, max_length=5)


class AnswerDraft(Contract):
    claims: list[GroundedClaim] = Field(max_length=12)
    insufficient_evidence: bool
    uncertainty: str = Field(min_length=1, max_length=1000)


class CitedSource(Contract):
    evidence_id: str
    source_id: str
    document_id: str
    chunk_id: str
    source_type: SourceType
    original_url: str
    title: str | None
    quote: str
    locations: list[DocumentLocation]
    timestamp_url: str | None


class AnswerResult(Contract):
    success: bool
    status: Literal["answered", "insufficient_evidence", "failed"]
    question: str
    answer: str
    conversation_title: str | None = None
    interpretation: QueryInterpretation | None = None
    sources: list[CitedSource] = Field(default_factory=list)
    retrieved_context: list[RetrievedChunk] = Field(default_factory=list)
    uncertainty: str = "Generated claims require verification; similarity and fluency are not factual confidence."
    source_ids: list[str] | None = None
    warnings: list[str] = Field(default_factory=list)
    error_code: str | None = None
    diagnostics: dict[str, object] = Field(default_factory=dict)


class GeneratedIdea(Contract):
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    approach: IdeaApproach
    description: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2400)]
    rationale: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1600)]
    supporting_evidence: list[EvidenceQuote] = Field(min_length=1, max_length=5)


class IdeaGenerationResult(Contract):
    success: bool
    status: Literal["generated", "insufficient_evidence", "failed"]
    question: str
    ideas: list[GeneratedIdea] = Field(default_factory=list)
    sources: list[CitedSource] = Field(default_factory=list)
    retrieved_context: list[RetrievedChunk] = Field(default_factory=list)
    interpretation: QueryInterpretation | None = None
    limitation: str | None = None
    source_ids: list[str] | None = None
    warnings: list[str] = Field(default_factory=list)
    error_code: str | None = None
    diagnostics: dict[str, object] = Field(default_factory=dict)


IDEA_EVALUATION_SCORE_SCALE = "1–5: 1 very low, 2 low, 3 moderate, 4 high, 5 very high"


class EvaluationDimension(Contract):
    score: int = Field(ge=1, le=5, strict=True)
    explanation: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1600)]
    supporting_evidence: list[EvidenceQuote] = Field(min_length=1, max_length=5)


class EvaluatedIdea(Contract):
    idea: GeneratedIdea
    novelty: EvaluationDimension
    feasibility: EvaluationDimension
    value_impact: EvaluationDimension


class IdeaEvaluationResult(Contract):
    success: bool
    status: Literal["evaluated", "insufficient_evidence", "failed"]
    question: str
    evaluations: list[EvaluatedIdea] = Field(default_factory=list)
    sources: list[CitedSource] = Field(default_factory=list)
    retrieved_context: list[RetrievedChunk] = Field(default_factory=list)
    interpretation: QueryInterpretation | None = None
    limitation: str | None = None
    score_scale: str = IDEA_EVALUATION_SCORE_SCALE
    source_ids: list[str] | None = None
    warnings: list[str] = Field(default_factory=list)
    error_code: str | None = None
    diagnostics: dict[str, object] = Field(default_factory=dict)


class RankingWeights(Contract):
    """Normalized nonnegative ranking weights; equal weighting is the default."""

    novelty: float = 1 / 3
    feasibility: float = 1 / 3
    value_impact: float = 1 / 3

    @field_validator("novelty", "feasibility", "value_impact", mode="before")
    @classmethod
    def numeric_weight(cls, value: object) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("Ranking weights must be numeric values.")
        if not math.isfinite(value) or value < 0:
            raise ValueError("Ranking weights must be finite and non-negative.")
        return float(value)

    @model_validator(mode="after")
    def normalized(self) -> Self:
        total = math.fsum((self.novelty, self.feasibility, self.value_impact))
        if not math.isclose(total, 1.0, rel_tol=0.0, abs_tol=1e-9):
            raise ValueError("Ranking weights must sum to 1.")
        return self


class RankedIdea(Contract):
    idea_id: str | None = Field(default=None, min_length=1, max_length=64)
    rank: int = Field(ge=1)
    aggregate_score: float = Field(ge=1, le=5)
    idea: GeneratedIdea
    novelty: EvaluationDimension
    feasibility: EvaluationDimension
    value_impact: EvaluationDimension


class TradeoffInsight(Contract):
    kind: Literal["novelty_feasibility", "value_feasibility", "balanced_vs_specialized"]
    idea_titles: list[str] = Field(min_length=2, max_length=2)
    explanation: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class IdeaRankingResult(Contract):
    success: bool
    status: Literal["ranked", "insufficient_evidence", "failed"]
    question: str
    message_id: str | None = None
    conversation_title: str | None = None
    ranked_ideas: list[RankedIdea] = Field(default_factory=list)
    tradeoffs: list[TradeoffInsight] = Field(default_factory=list)
    weights: RankingWeights = Field(default_factory=RankingWeights)
    score_scale: str = IDEA_EVALUATION_SCORE_SCALE
    decision_support_note: str
    sources: list[CitedSource] = Field(default_factory=list)
    retrieved_context: list[RetrievedChunk] = Field(default_factory=list)
    interpretation: QueryInterpretation | None = None
    limitation: str | None = None
    source_ids: list[str] | None = None
    warnings: list[str] = Field(default_factory=list)
    error_code: str | None = None
    diagnostics: dict[str, object] = Field(default_factory=dict)
