"""HTTP routes are thin adapters over the existing service objects."""

from typing import Annotated, Literal, Self

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import Field, model_validator

from app.retrieval.contracts import AnswerResult, IdeaRankingResult, RankingWeights, RetrievalQuery
from app.retrieval.runtime import IntelligenceRuntime
from app.ingestion.contracts import IndexedIngestionResult, IngestSourceRequest
from app.core.types import ConversationMode, SourceStatus, SourceType
from app.domain.schemas import SourceUpdate
from app.domain.conversation_schemas import (
    ConversationCancelResult, ConversationCreate, ConversationDetail,
    ConversationSummary, ConversationUpdate, IdeaFeedbackRecord, IdeaFeedbackUpsert,
    IdeaRefinementRequest, IdeaRefinementResult, SavedIdeaCreate, SavedIdeaRecord,
)
from app.vault.contracts import (
    ContentPreview, DocumentVersion, IndexedChunk, Page, SourceDeletion,
    SourceUpdateResult, VaultSourceDetails, VaultSourceSummary,
)
from app.vault.service import SortField

router = APIRouter(prefix="/api/v1")


class RankIdeasRequest(RetrievalQuery):
    weights: RankingWeights | None = None
    conversation_id: str | None = Field(default=None, min_length=1, max_length=36)
    original_message: str | None = Field(default=None, min_length=1, max_length=6000)

    @model_validator(mode="after")
    def conversation_fields(self) -> Self:
        if self.original_message is not None and self.conversation_id is None:
            raise ValueError("original_message requires conversation_id.")
        return self


class ConversationAwareQuery(RetrievalQuery):
    conversation_id: str | None = Field(default=None, min_length=1, max_length=36)
    original_message: str | None = Field(default=None, min_length=1, max_length=6000)

    @model_validator(mode="after")
    def conversation_fields(self) -> Self:
        if self.original_message is not None and self.conversation_id is None:
            raise ValueError("original_message requires conversation_id.")
        return self


def get_runtime(request: Request) -> IntelligenceRuntime:
    runtime = getattr(request.app.state, "intelligence", None)
    if runtime is None:
        raise HTTPException(status_code=503, detail={"code": "not_ready", "message": "The local intelligence service is not ready."})
    return runtime


def _failure_status(error_code: str | None) -> int:
    unavailable = {"llm_unavailable", "llm_model_missing", "embedding_unavailable", "embedding_model_missing"}
    return 503 if error_code in unavailable else 502


@router.get("/health")
def health(runtime: Annotated[IntelligenceRuntime, Depends(get_runtime)]) -> dict[str, str]:
    """Readiness check: startup has initialized the local database and index."""
    return {"status": "ok"}


@router.post("/conversations", response_model=ConversationSummary, status_code=201)
def create_conversation(
    payload: ConversationCreate,
    runtime: Annotated[IntelligenceRuntime, Depends(get_runtime)],
) -> ConversationSummary:
    return runtime.create_conversation(payload)


@router.get("/conversations")
def list_conversations(
    runtime: Annotated[IntelligenceRuntime, Depends(get_runtime)],
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    mode: ConversationMode | None = None,
    search: str | None = Query(default=None, min_length=1, max_length=200),
) -> dict:
    return runtime.list_conversations(page=page, page_size=page_size, mode=mode, search=search)


@router.get("/conversations/{conversation_id}", response_model=ConversationDetail)
def get_conversation(
    conversation_id: str,
    runtime: Annotated[IntelligenceRuntime, Depends(get_runtime)],
    message_page: int = Query(default=1, ge=1),
    page_size: int = Query(default=100, ge=1, le=100),
) -> ConversationDetail:
    return runtime.get_conversation(conversation_id, page=message_page, page_size=page_size)


@router.patch("/conversations/{conversation_id}", response_model=ConversationSummary)
def update_conversation(
    conversation_id: str,
    payload: ConversationUpdate,
    runtime: Annotated[IntelligenceRuntime, Depends(get_runtime)],
) -> ConversationSummary:
    return runtime.update_conversation(conversation_id, payload)


@router.delete("/conversations/{conversation_id}", status_code=204)
def delete_conversation(
    conversation_id: str,
    runtime: Annotated[IntelligenceRuntime, Depends(get_runtime)],
) -> Response:
    runtime.delete_conversation(conversation_id)
    return Response(status_code=204)


@router.post("/conversations/{conversation_id}/cancel", response_model=ConversationCancelResult)
def cancel_conversation_request(
    conversation_id: str,
    runtime: Annotated[IntelligenceRuntime, Depends(get_runtime)],
) -> ConversationCancelResult:
    return ConversationCancelResult(cancelled=runtime.cancel_conversation_request(conversation_id))


@router.put(
    "/conversations/{conversation_id}/messages/{message_id}/ideas/{idea_id}/feedback",
    response_model=IdeaFeedbackRecord,
)
def upsert_idea_feedback(
    conversation_id: str,
    message_id: str,
    idea_id: str,
    payload: IdeaFeedbackUpsert,
    runtime: Annotated[IntelligenceRuntime, Depends(get_runtime)],
) -> IdeaFeedbackRecord:
    return runtime.upsert_idea_feedback(conversation_id, message_id, idea_id, payload)


@router.delete(
    "/conversations/{conversation_id}/messages/{message_id}/ideas/{idea_id}/feedback",
    status_code=204,
)
def delete_idea_feedback(
    conversation_id: str,
    message_id: str,
    idea_id: str,
    runtime: Annotated[IntelligenceRuntime, Depends(get_runtime)],
) -> Response:
    runtime.delete_idea_feedback(conversation_id, message_id, idea_id)
    return Response(status_code=204)


@router.post(
    "/conversations/{conversation_id}/messages/{message_id}/ideas/{idea_id}/refine",
    response_model=IdeaRefinementResult,
    responses={502: {"model": IdeaRefinementResult}, 503: {"model": IdeaRefinementResult}},
)
def refine_idea(
    conversation_id: str,
    message_id: str,
    idea_id: str,
    payload: IdeaRefinementRequest,
    response: Response,
    runtime: Annotated[IntelligenceRuntime, Depends(get_runtime)],
) -> IdeaRefinementResult:
    if runtime.llm is None and runtime.idea_refinement_service is None:
        raise HTTPException(
            status_code=503,
            detail={"code": "llm_not_configured", "message": "Configure a local Ollama model and restart the API."},
        )
    result = runtime.refine_idea(conversation_id, message_id, idea_id, payload)
    if result.status == "failed":
        response.status_code = _failure_status(result.error_code)
    return result


@router.get("/sources", response_model=Page[VaultSourceSummary])
def list_sources(
    runtime: Annotated[IntelligenceRuntime, Depends(get_runtime)],
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    source_type: SourceType | None = None,
    status: SourceStatus | None = None,
    search: str | None = Query(default=None, min_length=1, max_length=200),
    sort_by: SortField = "added_at",
    sort_order: Literal["asc", "desc"] = "desc",
) -> Page[VaultSourceSummary]:
    return runtime.list_vault_sources(
        page=page, page_size=page_size, source_type=source_type, status=status,
        search=search, sort_by=sort_by, descending=sort_order == "desc",
    )


@router.get("/sources/{source_id}", response_model=VaultSourceDetails)
def get_source(
    source_id: str,
    runtime: Annotated[IntelligenceRuntime, Depends(get_runtime)],
) -> VaultSourceDetails:
    return runtime.get_vault_source(source_id)


@router.get("/sources/{source_id}/documents", response_model=Page[DocumentVersion])
def list_source_documents(
    source_id: str,
    runtime: Annotated[IntelligenceRuntime, Depends(get_runtime)],
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=50),
) -> Page[DocumentVersion]:
    return runtime.list_vault_documents(source_id, page=page, page_size=page_size)


@router.get("/sources/{source_id}/documents/{document_id}/preview", response_model=ContentPreview)
def preview_source_document(
    source_id: str,
    document_id: str,
    runtime: Annotated[IntelligenceRuntime, Depends(get_runtime)],
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=2000, ge=1, le=4000),
) -> ContentPreview:
    return runtime.preview_vault_document(source_id, document_id, offset=offset, limit=limit)


@router.get("/sources/{source_id}/chunks", response_model=Page[IndexedChunk])
def list_source_chunks(
    source_id: str,
    runtime: Annotated[IntelligenceRuntime, Depends(get_runtime)],
    document_id: str | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=10, ge=1, le=20),
) -> Page[IndexedChunk]:
    return runtime.list_vault_chunks(source_id, document_id=document_id, page=page, page_size=page_size)


@router.patch("/sources/{source_id}", response_model=SourceUpdateResult)
def update_source(
    source_id: str,
    payload: SourceUpdate,
    runtime: Annotated[IntelligenceRuntime, Depends(get_runtime)],
) -> SourceUpdateResult:
    return runtime.update_vault_source(source_id, payload)


@router.delete("/sources/{source_id}", response_model=SourceDeletion)
def delete_source(
    source_id: str,
    runtime: Annotated[IntelligenceRuntime, Depends(get_runtime)],
) -> SourceDeletion:
    return runtime.delete_vault_source(source_id)


@router.post(
    "/answer",
    response_model=AnswerResult,
    responses={502: {"model": AnswerResult}, 503: {"model": AnswerResult}},
)
def answer(
    query: ConversationAwareQuery,
    response: Response,
    runtime: Annotated[IntelligenceRuntime, Depends(get_runtime)],
) -> AnswerResult:
    if runtime.answer_service is None:
        raise HTTPException(status_code=503, detail={"code": "llm_not_configured", "message": "Configure a local Ollama model and restart the API."})
    request = RetrievalQuery(
        text=query.text, top_k=query.top_k, min_score=query.min_score, source_ids=query.source_ids,
    )
    result = (runtime.ask(request, conversation_id=query.conversation_id, original_message=query.original_message)
              if query.conversation_id else runtime.ask(request))
    if result.status == "failed":
        response.status_code = _failure_status(result.error_code)
    return result


def _ingestion_response(result: IndexedIngestionResult, response: Response) -> IndexedIngestionResult:
    if result.success and result.ready_for_questions:
        return result
    code = result.error.code if result.error else None
    if result.success or code in {"source_busy", "storage_error", "source_unavailable"}:
        response.status_code = 503
    elif code in {"invalid_url", "invalid_input", "blocked_destination", "invalid_youtube_url", "source_type_conflict"}:
        response.status_code = 400
    elif result.status == "unsupported":
        response.status_code = 422
    else:
        response.status_code = 502
    return result


_INGESTION_RESPONSES = {code: {"model": IndexedIngestionResult} for code in (400, 502, 503)}


@router.post("/sources/webpage", response_model=IndexedIngestionResult, responses=_INGESTION_RESPONSES)
def ingest_webpage(
    payload: IngestSourceRequest,
    response: Response,
    runtime: Annotated[IntelligenceRuntime, Depends(get_runtime)],
) -> IndexedIngestionResult:
    """Submitting a URL authorizes its existing, security-checked public fetch."""
    return _ingestion_response(runtime.ingest_source("webpage", payload.url), response)


@router.post("/sources/youtube", response_model=IndexedIngestionResult, responses=_INGESTION_RESPONSES)
def ingest_youtube(
    payload: IngestSourceRequest,
    response: Response,
    runtime: Annotated[IntelligenceRuntime, Depends(get_runtime)],
) -> IndexedIngestionResult:
    return _ingestion_response(runtime.ingest_source("youtube", payload.url), response)


@router.post(
    "/ideas/rank",
    response_model=IdeaRankingResult,
    responses={502: {"model": IdeaRankingResult}, 503: {"model": IdeaRankingResult}},
)
def rank_ideas(
    payload: RankIdeasRequest,
    response: Response,
    runtime: Annotated[IntelligenceRuntime, Depends(get_runtime)],
) -> IdeaRankingResult:
    if runtime.idea_ranking_pipeline is None:
        raise HTTPException(status_code=503, detail={"code": "llm_not_configured", "message": "Configure a local Ollama model and restart the API."})
    query = RetrievalQuery(
        text=payload.text, top_k=payload.top_k, min_score=payload.min_score, source_ids=payload.source_ids,
    )
    result = (runtime.rank(query, payload.weights, conversation_id=payload.conversation_id,
                           original_message=payload.original_message)
              if payload.conversation_id else runtime.rank(query, payload.weights))
    if result.status == "failed":
        response.status_code = _failure_status(result.error_code)
    return result


SavedIdeaSortField = Literal["saved_at", "score", "rating"]


@router.post("/saved-ideas", response_model=SavedIdeaRecord, status_code=201)
def save_idea(
    payload: SavedIdeaCreate,
    runtime: Annotated[IntelligenceRuntime, Depends(get_runtime)],
) -> SavedIdeaRecord:
    return runtime.save_idea(payload)


@router.get("/saved-ideas", response_model=Page[SavedIdeaRecord])
def list_saved_ideas(
    runtime: Annotated[IntelligenceRuntime, Depends(get_runtime)],
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    search: str | None = Query(default=None, min_length=1, max_length=200),
    sort_by: SavedIdeaSortField = "saved_at",
    sort_order: Literal["asc", "desc"] = "desc",
) -> dict:
    return runtime.list_saved_ideas(
        search=search, sort_by=sort_by, sort_order=sort_order, page=page, page_size=page_size,
    )


@router.delete("/saved-ideas/{saved_idea_id}", status_code=204)
def delete_saved_idea(
    saved_idea_id: str,
    runtime: Annotated[IntelligenceRuntime, Depends(get_runtime)],
) -> Response:
    runtime.delete_saved_idea(saved_idea_id)
    return Response(status_code=204)
