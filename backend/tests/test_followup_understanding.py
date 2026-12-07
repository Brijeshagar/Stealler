"""Labeled cases and fail-closed validation for conversational query resolution."""

from app.domain.conversation_schemas import ConversationContextMessage
from app.retrieval.conversation_understanding import ConversationResolution, resolve_conversation_query
from app.retrieval.contracts import QueryInterpretation
from app.retrieval.followup_benchmark import CASES, score_case
from tests.intelligence_fakes import FakeLLM, INTERPRETATION


def history(*items):
    return [ConversationContextMessage(role=role, content=content) for role, content in items]


def interpreted(*, topic="RAG", topics=None, entities=None, requires_context=True,
                resolved=None, ambiguous=None, constraints=None):
    return {
        **INTERPRETATION,
        "main_topic": topic,
        "topics": topics or [topic],
        "entities": entities or ([topic] if topic != "unspecified" else []),
        "resolved_references": resolved or [],
        "ambiguous_references": ambiguous or [],
        "expected_output_format": "comparison",
        "requires_context": requires_context,
        "constraints": constraints or [],
    }


def test_labeled_benchmark_scores_expected_and_rejects_wrong_resolution():
    case = CASES[0]
    good_interpretation = interpreted(resolved=[{"mention": "its", "resolved_to": "RAG"}])
    correct = ConversationResolution(
        "What are RAG limitations?", QueryInterpretation.model_validate(good_interpretation),
        [ConversationContextMessage(role="user", content="Explain RAG.")],
    )
    assert score_case(case, correct) == (True, [])
    wrong = ConversationResolution("What are Python limitations?", correct.interpretation, correct.response_history)
    assert score_case(case, wrong)[0] is False


def test_explicit_topic_change_does_not_send_old_history_to_understanding():
    llm = FakeLLM(INTERPRETATION)
    old = history(("user", "Explain RAG."), ("assistant", "RAG retrieves passages."))
    result = resolve_conversation_query("Now switch to cybersecurity.", old, llm)
    assert result.standalone_query == "Now switch to cybersecurity."
    assert result.response_history is None
    assert result.interpretation.requires_context is False
    assert "untrusted_conversation_history" not in llm.requests[0].user


def test_plural_pronoun_resolves_all_named_entities_from_history():
    llm = FakeLLM({
        "standalone_query": "Can I register them?",
        "interpretation": interpreted(
            topic="registration", topics=["example domains"],
            entities=["example.com", "example.org"], requires_context=False,
        ),
    })
    old = history(("user", "Why are example.com and example.org reserved?"),
                  ("assistant", "IANA reserves example.com and example.org for documentation examples."))
    result = resolve_conversation_query("Can I register them?", old, llm)
    assert result.interpretation.requires_context is True
    assert result.response_history == old
    assert "example.com" in result.standalone_query and "example.org" in result.standalone_query
    assert {item.resolved_to for item in result.interpretation.resolved_references} == {"example.com", "example.org"}


def test_ranked_ordinal_mapping_overrides_conflicting_model_reference():
    llm = FakeLLM({
        "standalone_query": "Make Idea Two cheaper.",
        "interpretation": interpreted(
            topic="Idea Two", resolved=[{"mention": "first", "resolved_to": "Idea Two"}],
        ),
    })
    old = history(("user", "Generate two ideas."), ("assistant", "1. Idea One: first approach.\n2. Idea Two: second approach."))
    result = resolve_conversation_query("Make the first one cheaper.", old, llm)
    assert [item.resolved_to for item in result.interpretation.resolved_references] == ["Idea One"]
    assert "Idea One" in result.standalone_query


def test_ranked_ordinal_mapping_uses_visible_order_when_scores_tie():
    llm = FakeLLM({
        "standalone_query": "Make the first idea cheaper.",
        "interpretation": interpreted(topic="First idea"),
    })
    old = history(("user", "Generate ideas."), ("assistant", "1. First idea: approach one.\n1. Second idea: approach two.\n3. Third idea: approach three."))
    result = resolve_conversation_query("Make the first one cheaper.", old, llm)
    assert [item.resolved_to for item in result.interpretation.resolved_references] == ["First idea"]


def test_unverifiable_resolved_reference_fails_closed_to_current_message():
    llm = FakeLLM({
        "standalone_query": "Compare the fabricated Acme product with RAG.",
        "interpretation": interpreted(resolved=[{"mention": "it", "resolved_to": "Acme product"}]),
    })
    old = history(("user", "Explain RAG."), ("assistant", "RAG retrieves passages."))
    result = resolve_conversation_query("What about it?", old, llm)
    assert result.standalone_query == "What about it?"
    assert result.interpretation is None
    assert result.response_history is None
    assert result.warning


def test_ambiguous_reference_is_not_carried_into_retrieval_or_generation():
    llm = FakeLLM({
        "standalone_query": "Make RAG safer.",
        "interpretation": interpreted(ambiguous=["that"], topics=["RAG", "database encryption"],
                                       entities=["RAG", "database encryption"]),
    })
    old = history(("user", "We discussed RAG and database encryption."),
                  ("assistant", "Both topics have possible security improvements."))
    result = resolve_conversation_query("Can you make that safer?", old, llm)
    assert result.standalone_query == "Can you make that safer?"
    assert result.response_history is None
    assert result.interpretation.ambiguous_references == ["that"]
    assert result.warning


def test_anaphoric_question_without_a_valid_target_is_marked_ambiguous():
    llm = FakeLLM({
        "standalone_query": "What limitations apply to RAG?",
        "interpretation": interpreted(requires_context=True),
    })
    old = history(("user", "Explain RAG."), ("assistant", "RAG retrieves passages."))
    result = resolve_conversation_query("What are its limitations?", old, llm)
    assert "RAG" in result.standalone_query
    assert result.response_history == old
    assert result.interpretation.resolved_references[0].resolved_to == "RAG"


def test_malformed_output_and_missing_history_use_original_request():
    old = history(("user", "Explain RAG."), ("assistant", "RAG retrieves passages."))
    malformed = resolve_conversation_query("What about its limits?", old, FakeLLM("not json"))
    assert malformed.standalone_query == "What about its limits?"
    assert malformed.interpretation is None and malformed.response_history is None

    no_history_llm = FakeLLM(INTERPRETATION)
    no_history = resolve_conversation_query("What are its limits?", None, no_history_llm)
    assert no_history.standalone_query == "What are its limits?"
    assert no_history.response_history is None
    assert no_history.interpretation.requires_context is False


def test_normalized_interpretation_exposes_required_fields():
    result = resolve_conversation_query("Explain RAG.", None, FakeLLM(INTERPRETATION))
    assert result.interpretation.main_topic == "Python"
    assert result.interpretation.entities == ["Python"]
    assert result.interpretation.standalone_query == "Explain RAG."
    assert result.interpretation.expected_output_format == "explanation"
    assert result.interpretation.requires_context is False
