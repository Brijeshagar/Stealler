"""Grounded candidate-idea generation over the existing semantic retrieval pipeline."""

import logging
import math
import time

from pydantic import ValidationError

from app.core.types import SourceType
from app.core.youtube_urls import parse_youtube_url
from app.llm.idea_generation import idea_generation_request, parse_idea_draft
from app.llm.prompts import answer_quote_options
from app.llm.providers import LLMProvider
from app.domain.conversation_schemas import ConversationContextMessage
from app.retrieval.conversation_understanding import resolve_conversation_query
from app.retrieval.contracts import (
    CitedSource,
    IdeaGenerationResult,
    IntelligenceError,
    RetrievalQuery,
    Retriever,
)

logger = logging.getLogger(__name__)


class IdeaGenerationService:
    def __init__(self, retriever: Retriever, llm: LLMProvider, *, context_characters: int = 8000) -> None:
        if not 1000 <= context_characters <= 16000:
            raise ValueError("Invalid evidence context budget.")
        self.retriever, self.llm, self.context_characters = retriever, llm, context_characters

    def generate(
        self, query: RetrievalQuery, *,
        conversation_history: list[ConversationContextMessage] | None = None,
    ) -> IdeaGenerationResult:
        start = time.monotonic()
        warnings: list[str] = []
        interpretation = None
        retrieval_query = query
        response_history = None
        context = []
        diagnostics = {"prompt_version": "grounded-ideas-v1", "llm": self.llm.identity,
                       "top_k": query.top_k, "min_score": query.min_score,
                       "context_budget": self.context_characters}
        if query.source_ids is not None:
            diagnostics["source_ids"] = list(query.source_ids)
        try:
            if query.source_ids != []:
                resolution = resolve_conversation_query(query.text, conversation_history, self.llm)
                interpretation = resolution.interpretation
                response_history = resolution.response_history
                retrieval_query = query.model_copy(update={"text": resolution.standalone_query})
                if resolution.warning:
                    warnings.append(resolution.warning)
                    logger.info("Idea query interpretation unavailable or ambiguous; using safe request text")

            retrieval = self.retriever.retrieve(retrieval_query)
            diagnostics.update({"corpus_fingerprint": retrieval.corpus_fingerprint,
                                "embedding": retrieval.embedding_identity,
                                "retrieval_strategy": retrieval.strategy})
            diagnostics["retrieval_methods"] = retrieval.method_diagnostics
            used = 0
            for chunk in retrieval.chunks:
                if used + len(chunk.text) > self.context_characters:
                    warnings.append("Some retrieved evidence did not fit the context budget; omitted whole chunks.")
                    continue
                context.append(chunk)
                used += len(chunk.text)
            diagnostics["context_characters"] = used
            if not context:
                diagnostics["elapsed_seconds"] = round(time.monotonic() - start, 3)
                return IdeaGenerationResult(
                    success=True,
                    status="insufficient_evidence",
                    question=query.text,
                    interpretation=interpretation,
                    limitation="No relevant stored evidence was retrieved, so no ideas can be grounded.",
                    source_ids=query.source_ids,
                    warnings=warnings,
                    diagnostics=diagnostics,
                )

            raw = self.llm.generate(idea_generation_request(query.text, interpretation, context, response_history))
            ideas, limitation = parse_idea_draft(raw, context, warnings=warnings)
            diagnostics["elapsed_seconds"] = round(time.monotonic() - start, 3)
            if limitation:
                return IdeaGenerationResult(
                    success=True,
                    status="insufficient_evidence",
                    question=query.text,
                    retrieved_context=context,
                    interpretation=interpretation,
                    limitation=limitation,
                    source_ids=query.source_ids,
                    warnings=warnings,
                    diagnostics=diagnostics,
                )

            chunk_by_evidence = {f"E{index}": chunk for index, chunk in enumerate(context, 1)}
            cited: dict[tuple[str, str], CitedSource] = {}
            for idea in ideas:
                for evidence in idea.supporting_evidence:
                    key = (evidence.evidence_id, evidence.quote)
                    if key in cited:
                        continue
                    chunk = chunk_by_evidence[evidence.evidence_id]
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

            return IdeaGenerationResult(
                success=True,
                status="generated",
                question=query.text,
                ideas=ideas,
                sources=list(cited.values()),
                retrieved_context=context,
                interpretation=interpretation,
                source_ids=query.source_ids,
                warnings=warnings,
                diagnostics=diagnostics,
            )
        except (ValidationError, ValueError, TypeError):
            failure = IntelligenceError("malformed_idea_output", "Local model output did not match the required idea structure.")
        except IntelligenceError as error:
            failure = error
        logger.warning("Idea generation failed (code=%s)", failure.code)
        diagnostics["elapsed_seconds"] = round(time.monotonic() - start, 3)
        return IdeaGenerationResult(
            success=False,
            status="failed",
            question=query.text,
            retrieved_context=context,
            interpretation=interpretation,
            source_ids=query.source_ids,
            warnings=warnings,
            error_code=failure.code,
            limitation=failure.message,
            diagnostics=diagnostics,
        )
