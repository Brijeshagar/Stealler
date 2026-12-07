"""Single-idea refinement service reusing retrieval, citation verification, evaluation, and ranking."""

import logging
import math
import time

from pydantic import ValidationError

from app.core.types import SourceType
from app.core.youtube_urls import parse_youtube_url
from app.db.models import new_id
from app.domain.conversation_schemas import IdeaRefinementRequest, IdeaRefinementResult
from app.domain.conversations import ConversationService
from app.llm.idea_refinement import (
    REFINEMENT_PROMPT_VERSION,
    fit_refinement_evidence,
    idea_refinement_request,
    parse_refined_idea,
)
from app.llm.providers import LLMProvider
from app.retrieval.contracts import (
    CitedSource,
    GeneratedIdea,
    IDEA_EVALUATION_SCORE_SCALE,
    IdeaGenerationResult,
    IntelligenceError,
    RankedIdea,
    RankingWeights,
    RetrievalQuery,
    RetrievedChunk,
    Retriever,
)
from app.retrieval.evaluation import IdeaEvaluationService
from app.retrieval.ranking import DECISION_SUPPORT_NOTE, IdeaRankingService

logger = logging.getLogger(__name__)


class IdeaRefinementService:
    def __init__(
        self,
        retriever: Retriever,
        llm: LLMProvider,
        conversations: ConversationService,
        *,
        context_characters: int = 8000,
    ) -> None:
        if not 1000 <= context_characters <= 16000:
            raise ValueError("Invalid evidence context budget.")
        self.retriever = retriever
        self.llm = llm
        self.conversations = conversations
        self.context_characters = context_characters

    def refine(
        self,
        conversation_id: str,
        message_id: str,
        idea_id: str,
        request: IdeaRefinementRequest,
    ) -> IdeaRefinementResult:
        start = time.monotonic()
        ctx = self.conversations.prepare_refinement(
            conversation_id,
            message_id,
            idea_id,
            has_explicit_source_ids=("source_ids" in request.model_fields_set),
            explicit_source_ids=request.source_ids,
        )
        parent_ranked = RankedIdea.model_validate(ctx.parent_idea)
        weights = RankingWeights.model_validate(ctx.weights) if ctx.weights else RankingWeights()
        warnings: list[str] = []
        diagnostics: dict[str, object] = {
            "prompt_version": REFINEMENT_PROMPT_VERSION,
            "llm": self.llm.identity,
            "context_budget": self.context_characters,
        }
        if ctx.effective_source_ids is not None:
            diagnostics["source_ids"] = list(ctx.effective_source_ids)

        if ctx.effective_source_ids == []:
            diagnostics["elapsed_seconds"] = round(time.monotonic() - start, 3)
            return IdeaRefinementResult(
                success=True,
                status="insufficient_evidence",
                source_ids=[],
                limitation="No sources are selected, so the idea cannot be refined with grounded evidence.",
                warnings=warnings,
                diagnostics=diagnostics,
            )

        try:
            search_text = self._retrieval_query_text(
                ctx.question, parent_ranked, request.instruction, ctx.feedback_snapshot,
            )
            retrieval = self.retriever.retrieve(RetrievalQuery(
                text=search_text, top_k=5, min_score=0.25, source_ids=ctx.effective_source_ids,
            ))
            diagnostics.update({
                "corpus_fingerprint": retrieval.corpus_fingerprint,
                "embedding": retrieval.embedding_identity,
                "retrieval_strategy": retrieval.strategy,
                "retrieval_methods": retrieval.method_diagnostics,
            })
            context, budget_warnings = fit_refinement_evidence(
                parent_ranked,
                retrieval.chunks,
                feedback_snapshot=ctx.feedback_snapshot,
                instruction=request.instruction,
                llm_identity=self.llm.identity,
                context_characters=self.context_characters,
            )
            warnings.extend(budget_warnings)
            diagnostics["context_characters"] = sum(len(chunk.text) for chunk in context)
            if not context:
                diagnostics["elapsed_seconds"] = round(time.monotonic() - start, 3)
                return IdeaRefinementResult(
                    success=True,
                    status="insufficient_evidence",
                    source_ids=ctx.effective_source_ids,
                    limitation="No relevant stored evidence was retrieved from the selected sources to ground a refinement.",
                    warnings=warnings,
                    diagnostics=diagnostics,
                )

            raw = self.llm.generate(idea_refinement_request(
                parent_ranked,
                context,
                feedback_snapshot=ctx.feedback_snapshot,
                instruction=request.instruction,
            ))
            refined_idea, limitation = parse_refined_idea(raw, context)
            if limitation or refined_idea is None:
                diagnostics["elapsed_seconds"] = round(time.monotonic() - start, 3)
                return IdeaRefinementResult(
                    success=True,
                    status="insufficient_evidence",
                    source_ids=ctx.effective_source_ids,
                    limitation=limitation or "Insufficient evidence to refine this idea.",
                    warnings=warnings,
                    diagnostics=diagnostics,
                )

            generation_sources = self._idea_sources(refined_idea, context)
            single_generated = IdeaGenerationResult(
                success=True,
                status="generated",
                question=ctx.question,
                ideas=[refined_idea],
                sources=generation_sources,
                retrieved_context=context,
                source_ids=ctx.effective_source_ids,
                warnings=warnings,
            )
            evaluated = IdeaEvaluationService(self.llm).evaluate(single_generated)
            if not evaluated.success or evaluated.status != "evaluated" or not evaluated.evaluations:
                raise IntelligenceError(
                    evaluated.error_code or "idea_evaluation_failed",
                    evaluated.limitation or "Evaluated refinement could not be scored.",
                )

            eval_item = evaluated.evaluations[0]
            aggregate = IdeaRankingService._aggregate(eval_item, weights)
            revision_id = new_id()
            ranked_idea = IdeaRankingService._ranked(eval_item, 1, aggregate).model_copy(
                update={"idea_id": revision_id},
            )
            diagnostics["elapsed_seconds"] = round(time.monotonic() - start, 3)
            payload = {
                "ranked_idea": ranked_idea.model_dump(mode="json"),
                "sources": [source.model_dump(mode="json") for source in evaluated.sources],
                "retrieved_context": [chunk.model_dump(mode="json") for chunk in context],
                "score_scale": IDEA_EVALUATION_SCORE_SCALE,
                "weights": weights.model_dump(mode="json"),
                "decision_support_note": DECISION_SUPPORT_NOTE,
                "diagnostics": diagnostics,
            }
            revision = self.conversations.commit_refinement(
                ctx,
                revision_id=revision_id,
                instruction=request.instruction,
                source_ids=ctx.effective_source_ids,
                payload=payload,
            )
            return IdeaRefinementResult(
                success=True,
                status="refined",
                revision=revision,
                source_ids=ctx.effective_source_ids,
                warnings=warnings,
                diagnostics=diagnostics,
            )
        except (ValidationError, ValueError, TypeError):
            failure = IntelligenceError("malformed_idea_output", "Local model output did not match the required refinement structure.")
        except IntelligenceError as error:
            failure = error
        logger.warning("Idea refinement failed (code=%s)", failure.code)
        diagnostics["elapsed_seconds"] = round(time.monotonic() - start, 3)
        return IdeaRefinementResult(
            success=False,
            status="failed",
            source_ids=ctx.effective_source_ids,
            limitation=failure.message,
            warnings=warnings,
            error_code=failure.code,
            diagnostics=diagnostics,
        )

    @staticmethod
    def _retrieval_query_text(
        question: str,
        parent: RankedIdea,
        instruction: str | None,
        feedback: dict[str, object] | None,
    ) -> str:
        parts: list[str] = [question[:160], parent.idea.title, parent.idea.description[:140]]
        if instruction:
            parts.append(instruction[:140])
        if feedback:
            comment = feedback.get("comment")
            if isinstance(comment, str) and comment.strip():
                parts.append(comment[:100])
            tags = feedback.get("tags")
            if isinstance(tags, list) and tags:
                parts.append(" ".join(str(tag) for tag in tags[:4]))
        return " ".join(part.strip() for part in parts if part and part.strip())[:450]

    @staticmethod
    def _idea_sources(idea: GeneratedIdea, context: list[RetrievedChunk]) -> list[CitedSource]:
        chunks = {f"E{index}": chunk for index, chunk in enumerate(context, 1)}
        cited: dict[tuple[str, str], CitedSource] = {}
        for evidence in idea.supporting_evidence:
            key = (evidence.evidence_id, evidence.quote)
            if key in cited:
                continue
            chunk = chunks[evidence.evidence_id]
            quote_start = chunk.start_offset + chunk.text.index(evidence.quote)
            quote_end = quote_start + len(evidence.quote)
            locations = [
                loc for loc in chunk.locations if loc.start_offset < quote_end and loc.end_offset > quote_start
            ]
            starts = [loc.start_seconds for loc in locations if loc.start_seconds is not None]
            timestamp_url = None
            if starts and chunk.source_type == SourceType.YOUTUBE:
                timestamp_url = parse_youtube_url(chunk.original_url).canonical_url + f"&t={math.floor(min(starts))}s"
            cited[key] = CitedSource(
                evidence_id=evidence.evidence_id,
                source_id=chunk.source_id,
                document_id=chunk.document_id,
                chunk_id=chunk.chunk_id,
                source_type=chunk.source_type,
                original_url=chunk.original_url,
                title=chunk.title,
                quote=evidence.quote,
                locations=locations,
                timestamp_url=timestamp_url,
            )
        return list(cited.values())
