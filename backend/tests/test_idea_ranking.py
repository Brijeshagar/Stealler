import pytest
from pydantic import ValidationError

from app.retrieval.contracts import (
    CitedSource,
    EvaluationDimension,
    EvaluatedIdea,
    EvidenceQuote,
    GeneratedIdea,
    IdeaEvaluationResult,
    RankingWeights,
    RetrievalQuery,
)
from app.retrieval.ranking import IdeaRankingPipeline, IdeaRankingService
from app.retrieval.semantic import SemanticRetriever
from tests.intelligence_fakes import FakeEmbedding, FakeLLM, INTERPRETATION, add_document
from tests.test_idea_evaluation import evaluate_ideas
from tests.test_idea_generation import diverse_ideas


def dimension(score, label):
    return EvaluationDimension(
        score=score,
        explanation=f"{label} assessment grounded in the retrieved source.",
        supporting_evidence=[EvidenceQuote(evidence_id="E1", quote="A useful source excerpt for this test.")],
    )


def evaluated_item(title, scores):
    novelty, feasibility, value = scores
    return EvaluatedIdea(
        idea=GeneratedIdea(
            title=title,
            approach="testing",
            description=f"A grounded description of {title}.",
            rationale=f"The source supports the rationale for {title}.",
            supporting_evidence=[EvidenceQuote(evidence_id="E1", quote="A useful source excerpt for this test.")],
        ),
        novelty=dimension(novelty, "Novelty"),
        feasibility=dimension(feasibility, "Feasibility"),
        value_impact=dimension(value, "Value"),
    )


def evaluation(*items):
    return IdeaEvaluationResult(success=True, status="evaluated", question="Develop ideas", evaluations=list(items))


def test_equal_weight_ranking_calculates_mean_and_preserves_dimensions():
    result = IdeaRankingService().rank(evaluation(
        evaluated_item("Idea A", (5, 3, 4)),
        evaluated_item("Idea B", (3, 5, 3)),
    ))

    assert result.status == "ranked"
    assert result.weights == RankingWeights()
    assert [(item.rank, item.idea.title, item.aggregate_score) for item in result.ranked_ideas] == [
        (1, "Idea A", 4.0), (2, "Idea B", pytest.approx(11 / 3)),
    ]
    first = result.ranked_ideas[0]
    assert (first.novelty.score, first.feasibility.score, first.value_impact.score) == (5, 3, 4)
    assert first.novelty.explanation and first.feasibility.supporting_evidence[0].quote
    assert "user makes the final decision" in result.decision_support_note


def test_custom_normalized_weights_affect_order_and_aggregate():
    result = IdeaRankingService().rank(
        evaluation(evaluated_item("Novel", (5, 2, 2)), evaluated_item("Practical", (2, 5, 4))),
        RankingWeights(novelty=0.7, feasibility=0.2, value_impact=0.1),
    )

    assert result.ranked_ideas[0].idea.title == "Novel"
    assert result.ranked_ideas[0].aggregate_score == pytest.approx(4.1)
    assert result.weights.novelty == 0.7


@pytest.mark.parametrize("weights", [
    {"novelty": -0.1, "feasibility": 0.5, "value_impact": 0.6},
    {"novelty": 0.2, "feasibility": 0.2, "value_impact": 0.2},
    {"novelty": True, "feasibility": 0.5, "value_impact": 0.5},
    {"novelty": "0.3", "feasibility": 0.3, "value_impact": 0.4},
    {"novelty": float("inf"), "feasibility": 0.0, "value_impact": 0.0},
])
def test_invalid_weights_are_rejected(weights):
    with pytest.raises(ValidationError):
        RankingWeights(**weights)


def test_ties_share_competition_rank_and_keep_generation_order():
    result = IdeaRankingService().rank(evaluation(
        evaluated_item("First", (4, 4, 4)),
        evaluated_item("Second", (5, 3, 4)),
        evaluated_item("Third", (3, 5, 4)),
        evaluated_item("Fourth", (2, 2, 2)),
    ))

    assert [(item.rank, item.idea.title) for item in result.ranked_ideas] == [
        (1, "First"), (1, "Second"), (1, "Third"), (4, "Fourth"),
    ]


def test_results_are_deterministic():
    source = evaluation(evaluated_item("A", (5, 2, 4)), evaluated_item("B", (2, 5, 3)))
    service = IdeaRankingService()
    assert service.rank(source).model_dump(mode="json") == service.rank(source).model_dump(mode="json")


def test_tradeoff_detection_reports_only_score_supported_patterns():
    result = IdeaRankingService().rank(evaluation(
        evaluated_item("Novel but difficult", (5, 2, 4)),
        evaluated_item("Practical", (3, 5, 3)),
        evaluated_item("High impact", (3, 2, 5)),
        evaluated_item("Balanced", (4, 4, 4)),
    ))

    assert any(t.kind == "novelty_feasibility" for t in result.tradeoffs)
    assert any(t.kind == "value_feasibility" for t in result.tradeoffs)
    assert any(t.kind == "balanced_vs_specialized" for t in result.tradeoffs)
    assert all(t.idea_titles[0] != t.idea_titles[1] and t.explanation for t in result.tradeoffs)


def test_no_tradeoffs_are_fabricated_when_dimensions_move_together():
    result = IdeaRankingService().rank(evaluation(
        evaluated_item("Higher across the board", (5, 5, 5)),
        evaluated_item("Lower across the board", (3, 3, 3)),
        evaluated_item("Also balanced", (4, 4, 4)),
    ))
    assert result.tradeoffs == []


def test_insufficient_evaluation_stays_explicit_and_is_not_ranked():
    result = IdeaRankingService().rank(IdeaEvaluationResult(
        success=True, status="insufficient_evidence", question="Develop an idea", limitation="No relevant context."
    ))
    assert result.status == "insufficient_evidence"
    assert result.ranked_ideas == [] and result.tradeoffs == []
    assert result.limitation == "No relevant context."


def test_full_pipeline_retrieves_generates_evaluates_then_ranks(service):
    add_document(service, "Python educators use small examples to teach programming concepts.")
    add_document(service, "Python libraries automate repeated data cleanup and reporting tasks.",
                 url="https://example.com/python-tools")
    retriever = SemanticRetriever(service, FakeEmbedding())
    retriever.prepare()
    llm = FakeLLM(INTERPRETATION, diverse_ideas, evaluate_ideas)

    result = IdeaRankingPipeline(retriever, llm).rank_request(
        RetrievalQuery(text="Generate and rank learning tools from Python knowledge"),
    )

    assert result.success and result.status == "ranked" and len(result.ranked_ideas) == 3
    assert len(llm.requests) == 3
    assert "candidate ideas" in llm.requests[1].system
    assert "three independent dimensions" in llm.requests[2].system
    assert result.ranked_ideas[0].novelty.supporting_evidence[0].quote in result.retrieved_context[0].text
    assert [item.rank for item in result.ranked_ideas] == sorted(item.rank for item in result.ranked_ideas)
