"""Evaluate each grounded idea on separate novelty, feasibility, and value dimensions."""

import logging
import math
import time

from pydantic import ValidationError

from app.core.types import SourceType
from app.core.youtube_urls import parse_youtube_url
from app.llm.idea_evaluation import IDEA_EVALUATION_PROMPT_VERSION, idea_evaluation_request, parse_idea_evaluations
from app.llm.providers import LLMProvider
from app.domain.conversation_schemas import ConversationContextMessage
from app.retrieval.contracts import (
    CitedSource,
    IdeaEvaluationResult,
    IdeaGenerationResult,
    IntelligenceError,
    RetrievalQuery,
    Retriever,
)
from app.retrieval.ideas import IdeaGenerationService

logger = logging.getLogger(__name__)


class IdeaEvaluationService:
    """Evaluate an existing IdeaGenerationResult without retrieving or regenerating ideas."""

    def __init__(self, llm: LLMProvider) -> None:
        self.llm = llm

    def evaluate(self, generated: IdeaGenerationResult) -> IdeaEvaluationResult:
        start = time.monotonic()
        diagnostics = {"prompt_version": IDEA_EVALUATION_PROMPT_VERSION, "llm": self.llm.identity}
        if generated.source_ids is not None:
            diagnostics["source_ids"] = list(generated.source_ids)
        if generated.status == "insufficient_evidence":
            return IdeaEvaluationResult(
                success=True,
                status="insufficient_evidence",
                question=generated.question,
                retrieved_context=generated.retrieved_context,
                interpretation=generated.interpretation,
                limitation=generated.limitation or "Idea generation reported insufficient evidence.",
                source_ids=generated.source_ids,
                warnings=generated.warnings,
                diagnostics=diagnostics,
            )
        if not generated.success or generated.status != "generated":
            return IdeaEvaluationResult(
                success=False,
                status="failed",
                question=generated.question,
                retrieved_context=generated.retrieved_context,
                interpretation=generated.interpretation,
                limitation=generated.limitation,
                source_ids=generated.source_ids,
                warnings=generated.warnings,
                error_code=generated.error_code or "idea_generation_failed",
                diagnostics=diagnostics,
            )

        try:
            if not generated.ideas or not generated.retrieved_context:
                raise IntelligenceError("malformed_idea_input", "Evaluation requires generated ideas and retrieved evidence.")
            raw = self.llm.generate(idea_evaluation_request(generated, generated.retrieved_context))
            evaluations = parse_idea_evaluations(raw, generated, generated.retrieved_context)
            sources = self._evaluation_sources(generated, evaluations)
            diagnostics["elapsed_seconds"] = round(time.monotonic() - start, 3)
            return IdeaEvaluationResult(
                success=True,
                status="evaluated",
                question=generated.question,
                evaluations=evaluations,
                sources=sources,
                retrieved_context=generated.retrieved_context,
                interpretation=generated.interpretation,
                source_ids=generated.source_ids,
                warnings=generated.warnings,
                diagnostics=diagnostics,
            )
        except (ValidationError, ValueError, TypeError):
            failure = IntelligenceError("malformed_evaluation_output", "Local model output did not match the required evaluation structure.")
        except IntelligenceError as error:
            failure = error
        logger.warning("Idea evaluation failed (code=%s)", failure.code)
        diagnostics["elapsed_seconds"] = round(time.monotonic() - start, 3)
        return IdeaEvaluationResult(
            success=False,
            status="failed",
            question=generated.question,
            retrieved_context=generated.retrieved_context,
            interpretation=generated.interpretation,
            source_ids=generated.source_ids,
            warnings=generated.warnings,
            error_code=failure.code,
            limitation=failure.message,
            diagnostics=diagnostics,
        )

    @staticmethod
    def _evaluation_sources(generated: IdeaGenerationResult, evaluations) -> list[CitedSource]:
        chunks = {f"E{index}": chunk for index, chunk in enumerate(generated.retrieved_context, 1)}
        cited = {(source.evidence_id, source.quote): source for source in generated.sources}
        for evaluation in evaluations:
            for dimension in (evaluation.novelty, evaluation.feasibility, evaluation.value_impact):
                for evidence in dimension.supporting_evidence:
                    key = (evidence.evidence_id, evidence.quote)
                    if key in cited:
                        continue
                    chunk = chunks[evidence.evidence_id]
                    quote_start = chunk.start_offset + chunk.text.index(evidence.quote)
                    quote_end = quote_start + len(evidence.quote)
                    locations = [loc for loc in chunk.locations
                                 if loc.start_offset < quote_end and loc.end_offset > quote_start]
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


class IdeaEvaluationPipeline:
    """Run the existing idea-generation pipeline followed by structured evaluation."""

    def __init__(self, retriever: Retriever, llm: LLMProvider, *, context_characters: int = 8000) -> None:
        self.retriever, self.llm, self.context_characters = retriever, llm, context_characters

    def evaluate_request(
        self, query: RetrievalQuery, *,
        conversation_history: list[ConversationContextMessage] | None = None,
    ) -> IdeaEvaluationResult:
        generated = IdeaGenerationService(
            self.retriever, self.llm, context_characters=self.context_characters,
        ).generate(query, conversation_history=conversation_history)
        return IdeaEvaluationService(self.llm).evaluate(generated)
