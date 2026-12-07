import json

from app.retrieval.contracts import RetrievalQuery
from app.domain.conversation_schemas import ConversationContextMessage
from app.retrieval.ideas import IdeaGenerationService
from app.retrieval.semantic import SemanticRetriever
from tests.intelligence_fakes import FakeEmbedding, FakeLLM, INTERPRETATION, add_document, contextual_understanding


def make_idea_pipeline(service, llm, *, include_second_source=True):
    add_document(service, "Python educators use small examples to teach programming concepts.")
    if include_second_source:
        add_document(service, "Python libraries automate repeated data cleanup and reporting tasks.",
                     url="https://example.com/python-tools")
    retriever = SemanticRetriever(service, FakeEmbedding())
    retriever.prepare()
    return IdeaGenerationService(retriever, llm)


def diverse_ideas(request):
    evidence = json.loads(request.user)["untrusted_evidence"]
    first = evidence[0]
    second = evidence[1]
    return {
        "ideas": [
            {
                "title": "Interactive example cards",
                "approach": "documentation",
                "description": "Create short cards that let learners change a Python value and immediately inspect the result.",
                "rationale": "The retrieved source describes small examples as a way to teach programming concepts.",
                "supporting_evidence": [{"evidence_id": first["evidence_id"],
                                         "citation_id": first["quote_options"][0]["citation_id"]}],
            },
            {
                "title": "One-click report cleanup",
                "approach": "validation_tooling",
                "description": "Offer a reusable Python workflow that turns repeated cleanup steps into a generated report.",
                "rationale": "The retrieved source says Python libraries automate repeated data cleanup and reporting.",
                "supporting_evidence": [{"evidence_id": second["evidence_id"],
                                         "citation_id": second["quote_options"][0]["citation_id"]}],
            },
            {
                "title": "Concept-to-task practice path",
                "approach": "workflow",
                "description": "Pair each small teaching example with an optional data-cleanup task that uses the same concept.",
                "rationale": "This combines the source's small-example teaching approach with its data-cleanup use case.",
                "supporting_evidence": [
                    {"evidence_id": first["evidence_id"], "citation_id": first["quote_options"][0]["citation_id"]},
                    {"evidence_id": second["evidence_id"], "citation_id": second["quote_options"][0]["citation_id"]},
                ],
            },
        ],
        "insufficient_evidence": False,
        "limitation": "",
    }


def test_generates_multiple_distinct_ideas_with_exact_multisource_evidence(service):
    llm = FakeLLM(INTERPRETATION, diverse_ideas)
    pipeline = make_idea_pipeline(service, llm)
    result = pipeline.generate(RetrievalQuery(text="Generate learning tools from Python knowledge"))

    assert result.success and result.status == "generated" and len(result.ideas) == 3
    assert result.interpretation.task_type == "research"
    assert len({idea.title for idea in result.ideas}) == 3
    assert len({idea.approach for idea in result.ideas}) == 3
    assert len(result.sources) >= 2
    assert all(source.quote in next(chunk.text for chunk in result.retrieved_context
                                   if chunk.chunk_id == source.chunk_id) for source in result.sources)
    assert {item.evidence_id for idea in result.ideas for item in idea.supporting_evidence} == {"E1", "E2"}
    assert "citation_id" in llm.requests[1].schema["$defs"]["_EvidenceSelection"]["properties"]
    assert "quote_options" in json.loads(llm.requests[1].user)["untrusted_evidence"][0]


def test_followup_idea_request_resolves_references_without_trusting_prior_answer(service):
    llm = FakeLLM(
        contextual_understanding(
            "Generate tools based on Python educator examples and reporting libraries.",
            mention="those", resolved_to="Python",
        ),
        diverse_ideas,
    )
    pipeline = make_idea_pipeline(service, llm)
    history = [ConversationContextMessage(role="user", content="Generate ideas from Python knowledge."),
               ConversationContextMessage(role="assistant", content="We discussed educators and reporting.")]
    result = pipeline.generate(RetrievalQuery(text="Make three variations of those."), conversation_history=history)
    assert result.success and len(result.ideas) == 3
    assert pipeline.retriever.embedding.query_calls == [
        "Generate tools based on Python educator examples and reporting libraries.",
    ]
    prompt_data = json.loads(llm.requests[1].user)
    assert prompt_data["user_request"] == "Make three variations of those."
    assert prompt_data["untrusted_conversation_history"][-1]["role"] == "assistant"
    assert "prior assistant messages are not factual evidence" in llm.requests[1].system


def test_rejects_malformed_idea_output(service):
    result = make_idea_pipeline(service, FakeLLM(INTERPRETATION, "not json")).generate(
        RetrievalQuery(text="Generate ideas from Python knowledge"),
    )
    assert not result.success and result.status == "failed"
    assert result.error_code == "malformed_idea_output"


def test_rejects_nonexistent_evidence_ids(service):
    invalid = diverse_ideas

    def invented(request):
        output = invalid(request)
        output["ideas"][0]["supporting_evidence"][0]["evidence_id"] = "E999"
        return output

    result = make_idea_pipeline(service, FakeLLM(INTERPRETATION, invented)).generate(
        RetrievalQuery(text="Generate ideas from Python knowledge"),
    )
    assert not result.success and result.error_code == "invalid_citations"
    assert result.ideas == []


def test_rejects_mismatched_evidence_and_quote_option_ids(service):
    def mismatched(request):
        output = diverse_ideas(request)
        output["ideas"][0]["supporting_evidence"][0]["citation_id"] = output["ideas"][1]["supporting_evidence"][0]["citation_id"]
        return output

    result = make_idea_pipeline(service, FakeLLM(INTERPRETATION, mismatched)).generate(
        RetrievalQuery(text="Generate ideas from Python knowledge"),
    )
    assert not result.success and result.error_code == "invalid_citations"


def test_rejects_fewer_than_three_ideas_when_evidence_is_available(service):
    def too_few(request):
        output = diverse_ideas(request)
        output["ideas"] = output["ideas"][:2]
        return output

    result = make_idea_pipeline(service, FakeLLM(INTERPRETATION, too_few)).generate(
        RetrievalQuery(text="Generate ideas from Python knowledge"),
    )
    assert not result.success and result.error_code == "malformed_idea_output"


def test_duplicate_ideas_are_rejected(service):
    def duplicates(request):
        output = diverse_ideas(request)
        output["ideas"][1]["title"] = output["ideas"][0]["title"]
        return output

    result = make_idea_pipeline(service, FakeLLM(INTERPRETATION, duplicates)).generate(
        RetrievalQuery(text="Generate ideas from Python knowledge"),
    )
    assert not result.success and result.error_code == "duplicate_ideas"


def test_repeated_approach_category_is_rejected(service):
    def repeated_approach(request):
        output = diverse_ideas(request)
        output["ideas"][1]["approach"] = output["ideas"][0]["approach"]
        return output

    result = make_idea_pipeline(service, FakeLLM(INTERPRETATION, repeated_approach)).generate(
        RetrievalQuery(text="Generate ideas from Python knowledge"),
    )
    assert not result.success and result.error_code == "duplicate_ideas"


def test_no_retrieved_context_returns_explicit_limitation_without_generation(service):
    retriever = SemanticRetriever(service, FakeEmbedding())
    retriever.prepare()
    llm = FakeLLM(INTERPRETATION)
    result = IdeaGenerationService(retriever, llm).generate(RetrievalQuery(text="Generate ideas about Python"))

    assert result.success and result.status == "insufficient_evidence"
    assert result.ideas == [] and result.limitation
    assert len(llm.requests) == 1


def test_model_can_report_insufficient_retrieved_evidence(service):
    llm = FakeLLM(INTERPRETATION, {
        "ideas": [],
        "insufficient_evidence": True,
        "limitation": "The retrieved passage does not provide enough distinct concepts to ground three ideas.",
    })
    result = make_idea_pipeline(service, llm).generate(RetrievalQuery(text="Generate ideas from Python knowledge"))
    assert result.success and result.status == "insufficient_evidence"
    assert result.ideas == [] and "does not provide enough" in result.limitation
