"""Query understanding -> retrieval -> bounded evidence -> validated attributed answer."""

import logging
import math
import re
import time

from pydantic import ValidationError

from app.llm.prompts import PROMPT_VERSION, answer_request, parse_answer_draft, understanding_request
from app.llm.providers import LLMProvider
from app.core.types import SourceType
from app.core.youtube_urls import parse_youtube_url
from app.retrieval.contracts import (
    AnswerResult, CitedSource, IntelligenceError, QueryInterpretation, RetrievalQuery, Retriever,
)

logger = logging.getLogger(__name__)


class AnswerService:
    def __init__(self, retriever: Retriever, llm: LLMProvider, *, context_characters: int = 8000) -> None:
        if not 1000 <= context_characters <= 16000:
            raise ValueError("Invalid evidence context budget.")
        self.retriever, self.llm, self.context_characters = retriever, llm, context_characters

    def ask(self, query: RetrievalQuery) -> AnswerResult:
        start = time.monotonic()
        warnings: list[str] = []
        interpretation = None
        context = []
        diagnostics = {"prompt_version": PROMPT_VERSION, "llm": self.llm.identity,
                       "top_k": query.top_k, "min_score": query.min_score, "context_budget": self.context_characters}
        try:
            try:
                interpretation = QueryInterpretation.model_validate_json(self.llm.generate(understanding_request(query.text)))
            except (IntelligenceError, ValidationError, ValueError, TypeError):
                warnings.append("Query understanding failed; retrieval used the original user question.")
                logger.info("Query interpretation unavailable; using raw query")
            # Preserve the user's words and constraints in the embedding query. Interpretation
            # determines answer task instructions, not an unconstrained LLM query rewrite.
            retrieval = self.retriever.retrieve(query)
            diagnostics.update({"corpus_fingerprint": retrieval.corpus_fingerprint,
                                "embedding": retrieval.embedding_identity, "retrieval_strategy": retrieval.strategy})
            used = 0
            for chunk in retrieval.chunks:
                if used + len(chunk.text) > self.context_characters:
                    warnings.append("Some retrieved evidence did not fit the context budget; omitted whole chunks.")
                    continue
                context.append(chunk)
                used += len(chunk.text)
            diagnostics["context_characters"] = used
            if not context:
                return AnswerResult(
                    success=True, status="insufficient_evidence", question=query.text,
                    answer="The stored knowledge does not contain enough relevant evidence to answer this question.",
                    interpretation=interpretation, warnings=warnings, diagnostics=diagnostics,
                )
            draft = parse_answer_draft(self.llm.generate(answer_request(query.text, interpretation, context)), context)
            available = {f"E{index}": chunk for index, chunk in enumerate(context, 1)}
            cited: dict[tuple[str, str], CitedSource] = {}
            statements = []
            for claim in draft.claims:
                if not claim.text.strip() or re.search(r"\[E\d+\]", claim.text):
                    raise IntelligenceError("invalid_citations", "Answer contains unvalidated citation markers.")
                ids = []
                for evidence in claim.evidence:
                    chunk = available.get(evidence.evidence_id)
                    if chunk is None or not evidence.quote.strip() or evidence.quote not in chunk.text:
                        raise IntelligenceError("invalid_citations", "The generated answer referenced missing evidence or an inexact quote.")
                    ids.append(evidence.evidence_id)
                    quote_start = chunk.start_offset + chunk.text.index(evidence.quote)
                    quote_end = quote_start + len(evidence.quote)
                    quote_locations = [loc for loc in chunk.locations if loc.start_offset < quote_end and loc.end_offset > quote_start]
                    starts = [loc.start_seconds for loc in quote_locations if loc.start_seconds is not None]
                    timestamp_url = None
                    if starts and chunk.source_type == SourceType.YOUTUBE:
                        timestamp_url = parse_youtube_url(chunk.original_url).canonical_url + f"&t={math.floor(min(starts))}s"
                    cited[(evidence.evidence_id, evidence.quote)] = CitedSource(
                        evidence_id=evidence.evidence_id, source_id=chunk.source_id, document_id=chunk.document_id,
                        chunk_id=chunk.chunk_id, source_type=chunk.source_type, original_url=chunk.original_url,
                        title=chunk.title, quote=evidence.quote, locations=quote_locations, timestamp_url=timestamp_url,
                    )
                statements.append(claim.text + " [" + ", ".join(dict.fromkeys(ids)) + "]")
            if not statements and not draft.insufficient_evidence:
                raise IntelligenceError("invalid_citations", "The model supplied no supported claims.")
            diagnostics["elapsed_seconds"] = round(time.monotonic() - start, 3)
            return AnswerResult(
                success=True, status="insufficient_evidence" if draft.insufficient_evidence else "answered",
                question=query.text, answer="\n\n".join(statements) or "Insufficient evidence in the retrieved sources.",
                interpretation=interpretation, sources=list(cited.values()), retrieved_context=context,
                uncertainty="Citation quotes were validated, but claim correctness is not independently verified. " + draft.uncertainty,
                warnings=warnings, diagnostics=diagnostics,
            )
        except (ValidationError, ValueError, TypeError):
            failure = IntelligenceError("malformed_llm_output", "Local model output did not match the required structure.")
        except IntelligenceError as error:
            failure = error
        logger.warning("Question answering failed (code=%s)", failure.code)
        diagnostics["elapsed_seconds"] = round(time.monotonic() - start, 3)
        return AnswerResult(success=False, status="failed", question=query.text, answer=failure.message,
                            interpretation=interpretation, retrieved_context=context, warnings=warnings,
                            error_code=failure.code, diagnostics=diagnostics)
