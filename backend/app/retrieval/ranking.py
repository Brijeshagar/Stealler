"""Deterministic ranking and score-supported trade-off analysis.

Aggregate score is the weighted arithmetic mean of the three 1–5 model-based
evaluation scores. Trade-offs are emitted only for observed opposing score
directions, or for a pair whose score spread classifies one profile as balanced
(range <= 1) and the other as specialized (range >= 2).
"""

import math
import uuid

from app.retrieval.contracts import (
    EvaluatedIdea,
    IdeaEvaluationResult,
    IdeaRankingResult,
    RankingWeights,
    RetrievalQuery,
    Retriever,
    RankedIdea,
    TradeoffInsight,
)
from app.llm.providers import LLMProvider
from app.domain.conversation_schemas import ConversationContextMessage
from app.retrieval.evaluation import IdeaEvaluationPipeline

DECISION_SUPPORT_NOTE = (
    "Aggregate scores are used for ranking only. This ranking is decision support based on the selected weights "
    "and model-based evaluation scores; it does not identify an objectively best choice. The user makes the final decision."
)


class IdeaRankingService:
    """Rank evaluated ideas without asking a model to select the ordering."""

    def rank(
        self,
        evaluation: IdeaEvaluationResult,
        weights: RankingWeights | None = None,
    ) -> IdeaRankingResult:
        weights = weights or RankingWeights()
        base = {
            "question": evaluation.question,
            "weights": weights,
            "decision_support_note": DECISION_SUPPORT_NOTE,
            "sources": evaluation.sources,
            "retrieved_context": evaluation.retrieved_context,
            "interpretation": evaluation.interpretation,
            "limitation": evaluation.limitation,
            "source_ids": evaluation.source_ids,
            "warnings": evaluation.warnings,
            "diagnostics": {**evaluation.diagnostics, "ranking": "weighted-arithmetic-mean-v1"},
        }
        if evaluation.status == "insufficient_evidence":
            return IdeaRankingResult(success=True, status="insufficient_evidence", **base)
        if not evaluation.success or evaluation.status != "evaluated":
            return IdeaRankingResult(
                success=False,
                status="failed",
                error_code=evaluation.error_code or "idea_evaluation_failed",
                **base,
            )

        scored = [
            (self._aggregate(item, weights), index, item)
            for index, item in enumerate(evaluation.evaluations)
        ]
        # Generation order is the deterministic tie breaker; equal aggregate scores share rank.
        scored.sort(key=lambda row: (-row[0], row[1]))
        ranked: list[RankedIdea] = []
        previous_score: float | None = None
        previous_rank = 0
        for position, (score, _, item) in enumerate(scored, 1):
            rank = previous_rank if score == previous_score else position
            ranked.append(self._ranked(item, rank, score))
            previous_score, previous_rank = score, rank

        base["diagnostics"] = {
            **base["diagnostics"],
            "idea_count": len(ranked),
        }
        return IdeaRankingResult(
            success=True,
            status="ranked",
            ranked_ideas=ranked,
            tradeoffs=self._tradeoffs(ranked),
            **base,
        )

    @staticmethod
    def _aggregate(item: EvaluatedIdea, weights: RankingWeights) -> float:
        raw = math.fsum((
            weights.novelty * item.novelty.score,
            weights.feasibility * item.feasibility.score,
            weights.value_impact * item.value_impact.score,
        ))
        return round(raw, 12)

    @staticmethod
    def _ranked(item: EvaluatedIdea, rank: int, score: float) -> RankedIdea:
        stable_uuid = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"stealler-idea-v1:{item.idea.approach}:{item.idea.title}:{item.idea.description}",
        )
        return RankedIdea(
            idea_id=str(stable_uuid),
            rank=rank,
            aggregate_score=score,
            idea=item.idea,
            novelty=item.novelty,
            feasibility=item.feasibility,
            value_impact=item.value_impact,
        )

    @staticmethod
    def _tradeoffs(ideas: list[RankedIdea]) -> list[TradeoffInsight]:
        insights: list[TradeoffInsight] = []
        for left_index, left in enumerate(ideas):
            left_scores = (left.novelty.score, left.feasibility.score, left.value_impact.score)
            left_range = max(left_scores) - min(left_scores)
            for right in ideas[left_index + 1:]:
                right_scores = (right.novelty.score, right.feasibility.score, right.value_impact.score)
                right_range = max(right_scores) - min(right_scores)

                novelty_delta = left.novelty.score - right.novelty.score
                feasibility_delta = left.feasibility.score - right.feasibility.score
                if novelty_delta * feasibility_delta < 0:
                    more_novel, less_feasible = (left, right) if novelty_delta > 0 else (right, left)
                    insights.append(TradeoffInsight(
                        kind="novelty_feasibility",
                        idea_titles=[more_novel.idea.title, less_feasible.idea.title],
                        explanation=(
                            f"{more_novel.idea.title} has higher novelty ({more_novel.novelty.score}) but lower "
                            f"feasibility ({more_novel.feasibility.score}) than {less_feasible.idea.title} "
                            f"(novelty {less_feasible.novelty.score}, feasibility {less_feasible.feasibility.score})."
                        ),
                    ))

                value_delta = left.value_impact.score - right.value_impact.score
                if value_delta * feasibility_delta < 0:
                    higher_value, lower_feasibility = (left, right) if value_delta > 0 else (right, left)
                    insights.append(TradeoffInsight(
                        kind="value_feasibility",
                        idea_titles=[higher_value.idea.title, lower_feasibility.idea.title],
                        explanation=(
                            f"{higher_value.idea.title} has higher value/impact ({higher_value.value_impact.score}) "
                            f"but lower feasibility ({higher_value.feasibility.score}) than {lower_feasibility.idea.title} "
                            f"(value/impact {lower_feasibility.value_impact.score}, "
                            f"feasibility {lower_feasibility.feasibility.score})."
                        ),
                    ))

                if (left_range <= 1 and right_range >= 2) or (right_range <= 1 and left_range >= 2):
                    balanced, specialized = (left, right) if left_range <= 1 else (right, left)
                    insights.append(TradeoffInsight(
                        kind="balanced_vs_specialized",
                        idea_titles=[balanced.idea.title, specialized.idea.title],
                        explanation=(
                            f"{balanced.idea.title} has a balanced score profile (range {min(left_range, right_range)}), "
                            f"while {specialized.idea.title} is more specialized (range {max(left_range, right_range)}). "
                            "This describes score spread, not overall quality."
                        ),
                    ))
        return insights


class IdeaRankingPipeline:
    """Run retrieval, grounded idea generation, evaluation, then Python ranking."""

    def __init__(
        self,
        retriever: Retriever,
        llm: LLMProvider,
        *,
        context_characters: int = 8000,
        weights: RankingWeights | None = None,
    ) -> None:
        self.evaluation_pipeline = IdeaEvaluationPipeline(
            retriever, llm, context_characters=context_characters,
        )
        self.weights = weights or RankingWeights()

    def rank_request(
        self,
        query: RetrievalQuery,
        weights: RankingWeights | None = None,
        *,
        conversation_history: list[ConversationContextMessage] | None = None,
    ) -> IdeaRankingResult:
        evaluation = self.evaluation_pipeline.evaluate_request(query, conversation_history=conversation_history)
        return IdeaRankingService().rank(evaluation, weights or self.weights)
