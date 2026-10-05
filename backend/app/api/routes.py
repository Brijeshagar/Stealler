"""HTTP routes are thin adapters over the existing service objects."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from app.retrieval.contracts import AnswerResult, IdeaRankingResult, RankingWeights, RetrievalQuery
from app.retrieval.runtime import IntelligenceRuntime

router = APIRouter(prefix="/api/v1")


class RankIdeasRequest(RetrievalQuery):
    weights: RankingWeights | None = None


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


@router.post(
    "/answer",
    response_model=AnswerResult,
    responses={502: {"model": AnswerResult}, 503: {"model": AnswerResult}},
)
def answer(
    query: RetrievalQuery,
    response: Response,
    runtime: Annotated[IntelligenceRuntime, Depends(get_runtime)],
) -> AnswerResult:
    if runtime.answer_service is None:
        raise HTTPException(status_code=503, detail={"code": "llm_not_configured", "message": "Configure a local Ollama model and restart the API."})
    result = runtime.answer_service.ask(query)
    if result.status == "failed":
        response.status_code = _failure_status(result.error_code)
    return result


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
    query = RetrievalQuery(text=payload.text, top_k=payload.top_k, min_score=payload.min_score)
    result = runtime.rank(query, payload.weights)
    if result.status == "failed":
        response.status_code = _failure_status(result.error_code)
    return result
