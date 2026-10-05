from typing import Annotated, Literal, Protocol

from pydantic import Field, StringConstraints, field_validator

from app.core.errors import SteallerError
from app.core.types import SourceType
from app.domain.schemas import Contract, DocumentLocation


class IntelligenceError(SteallerError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class RetrievalQuery(Contract):
    text: str = Field(min_length=1, max_length=6000)
    top_k: int = Field(default=5, ge=1, le=50)
    min_score: float = Field(default=0.25, ge=-1, le=1)

    @field_validator("text")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Question cannot be blank.")
        return value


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


class RetrievalResult(Contract):
    query: str
    chunks: list[RetrievedChunk]
    corpus_fingerprint: str
    embedding_identity: dict[str, str | int]
    strategy: str = "semantic-cosine"


class Retriever(Protocol):
    def retrieve(self, query: RetrievalQuery) -> RetrievalResult: ...


ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]


class QueryInterpretation(Contract):
    intent: ShortText
    task_type: Literal["creative", "research", "decision"]
    topics: list[ShortText] = Field(max_length=15)
    domain: ShortText
    constraints: list[ShortText] = Field(max_length=15)
    desired_output: ShortText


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
    interpretation: QueryInterpretation | None = None
    sources: list[CitedSource] = Field(default_factory=list)
    retrieved_context: list[RetrievedChunk] = Field(default_factory=list)
    uncertainty: str = "Generated claims require verification; similarity and fluency are not factual confidence."
    warnings: list[str] = Field(default_factory=list)
    error_code: str | None = None
    diagnostics: dict[str, object] = Field(default_factory=dict)
