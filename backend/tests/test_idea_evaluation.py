import json

import pytest

from app.retrieval.contracts import IDEA_EVALUATION_SCORE_SCALE, IdeaGenerationResult, RetrievalQuery
from app.retrieval.evaluation import IdeaEvaluationPipeline, IdeaEvaluationService
from app.retrieval.ideas import IdeaGenerationService
from app.retrieval.semantic import SemanticRetriever
from tests.intelligence_fakes import FakeEmbedding, FakeLLM, INTERPRETATION, add_document
from tests.test_idea_generation import diverse_ideas


def build_retriever(service):
    add_document(service, "Python educators use small examples to teach programming concepts.")
    add_document(service, "Python libraries automate repeated data cleanup and reporting tasks.",
                 url="https://example.com/python-tools")
    retriever = SemanticRetriever(service, FakeEmbedding())
    retriever.prepare()
    return retriever


def evaluate_ideas(request):
    data = json.loads(request.user)
    evidence = data["untrusted_evidence"]
    first = evidence[0]
    return {
        "evaluations": [
            {
                "idea_index": index,
                "novelty": {"score": 4, "explanation": "The approach differs from the source's described examples.",
                            "supporting_evidence": [{"evidence_id": first["evidence_id"],
                                                     "citation_id": first["quote_options"][0]["citation_id"]}]},
                "feasibility": {"score": 3, "explanation": "The context gives a relevant Python use, but no implementation resources.",
                                "supporting_evidence": [{"evidence_id": first["evidence_id"],
                                                         "citation_id": first["quote_options"][0]["citation_id"]}]},
                "value_impact": {"score": 5, "explanation": "The idea directly addresses the request's learning purpose.",
                                 "supporting_evidence": [{"evidence_id": first["evidence_id"],
                                                          "citation_id": first["quote_options"][0]["citation_id"]}]},
            }
            for index, _ in enumerate(data["ideas"])
        ],
    }


def generated_result(service):
    retriever = build_retriever(service)
    generated = IdeaGenerationService(retriever, FakeLLM(INTERPRETATION, diverse_ideas)).generate(
        RetrievalQuery(text="Generate learning tools from Python knowledge"),
    )
    assert generated.success and generated.status == "generated"
    return retriever, generated


def test_evaluates_one_idea_with_all_independent_dimensions(service):
    _, generated = generated_result(service)
    generated = generated.model_copy(update={"ideas": generated.ideas[:1]})
    llm = FakeLLM(evaluate_ideas)
    result = IdeaEvaluationService(llm).evaluate(generated)

    assert result.success and result.status == "evaluated" and len(result.evaluations) == 1
    item = result.evaluations[0]
    assert (item.novelty.score, item.feasibility.score, item.value_impact.score) == (4, 3, 5)
    assert item.novelty.explanation and item.feasibility.explanation and item.value_impact.explanation
    assert item.idea == generated.ideas[0]
    assert result.score_scale == IDEA_EVALUATION_SCORE_SCALE
    for dimension in (item.novelty, item.feasibility, item.value_impact):
        for citation in dimension.supporting_evidence:
            evidence_index = int(citation.evidence_id[1:]) - 1
            assert citation.quote in result.retrieved_context[evidence_index].text


def test_evaluates_multiple_ideas_without_combining_scores(service):
    _, generated = generated_result(service)
    result = IdeaEvaluationService(FakeLLM(evaluate_ideas)).evaluate(generated)

    assert result.success and len(result.evaluations) == 3
    assert [item.novelty.score for item in result.evaluations] == [4, 4, 4]
    assert [item.feasibility.score for item in result.evaluations] == [3, 3, 3]
    assert [item.value_impact.score for item in result.evaluations] == [5, 5, 5]
    assert all(not hasattr(item, "overall_score") for item in result.evaluations)
    assert all(len(item.novelty.supporting_evidence) == 1
               and len(item.feasibility.supporting_evidence) == 1
               and len(item.value_impact.supporting_evidence) == 1 for item in result.evaluations)


@pytest.mark.parametrize("invalid_score", [0, 6, 2.5, "high", True])
def test_rejects_scores_outside_integer_one_to_five(service, invalid_score):
    _, generated = generated_result(service)

    def invalid(request):
        value = evaluate_ideas(request)
        value["evaluations"][0]["novelty"]["score"] = invalid_score
        return value

    result = IdeaEvaluationService(FakeLLM(invalid)).evaluate(generated)
    assert not result.success and result.error_code == "malformed_evaluation_output"


def test_rejects_malformed_evaluation_output(service):
    _, generated = generated_result(service)
    result = IdeaEvaluationService(FakeLLM("not json")).evaluate(generated)
    assert not result.success and result.error_code == "malformed_evaluation_output"


def test_rejects_invented_evidence_id(service):
    _, generated = generated_result(service)

    def invented(request):
        value = evaluate_ideas(request)
        value["evaluations"][0]["feasibility"]["supporting_evidence"][0]["evidence_id"] = "E999"
        return value

    result = IdeaEvaluationService(FakeLLM(invented)).evaluate(generated)
    assert not result.success and result.error_code == "invalid_citations"


def test_rejects_invalid_quote_option_id(service):
    _, generated = generated_result(service)

    def invented_quote(request):
        value = evaluate_ideas(request)
        value["evaluations"][0]["novelty"]["supporting_evidence"][0]["citation_id"] = "E1Q999"
        return value

    result = IdeaEvaluationService(FakeLLM(invented_quote)).evaluate(generated)
    assert not result.success and result.error_code == "invalid_citations"


def test_requires_one_evaluation_for_each_idea(service):
    _, generated = generated_result(service)

    def missing(request):
        value = evaluate_ideas(request)
        value["evaluations"].pop()
        return value

    result = IdeaEvaluationService(FakeLLM(missing)).evaluate(generated)
    assert not result.success and result.error_code == "malformed_evaluation_output"


def test_full_request_reuses_idea_generation_then_evaluates(service):
    retriever = build_retriever(service)
    llm = FakeLLM(INTERPRETATION, diverse_ideas, evaluate_ideas)
    result = IdeaEvaluationPipeline(retriever, llm).evaluate_request(
        RetrievalQuery(text="Generate and evaluate learning tools from Python knowledge"),
    )

    assert result.success and result.status == "evaluated" and len(result.evaluations) == 3
    assert [request for request in llm.requests][0].system.startswith("Interpret")
    assert "candidate ideas" in llm.requests[1].system
    assert "three independent dimensions" in llm.requests[2].system
    assert json.loads(llm.requests[2].user)["ideas"][0]["title"] == result.evaluations[0].idea.title


def test_insufficient_idea_generation_skips_evaluation(service):
    retriever = SemanticRetriever(service, FakeEmbedding())
    retriever.prepare()
    llm = FakeLLM({**INTERPRETATION, "intent": "Evaluate existing ideas"})
    result = IdeaEvaluationPipeline(retriever, llm).evaluate_request(RetrievalQuery(text="Evaluate ideas"))
    assert result.status == "insufficient_evidence" and result.limitation
    assert result.evaluations == [] and len(llm.requests) == 1
