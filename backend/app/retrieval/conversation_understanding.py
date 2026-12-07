"""Shared, bounded follow-up resolution for Chat and Ideas retrieval."""

from __future__ import annotations

import re
from dataclasses import dataclass

from pydantic import ValidationError

from app.domain.conversation_schemas import ConversationContextMessage
from app.llm.prompts import parse_conversational_understanding, understanding_request
from app.llm.providers import LLMProvider
from app.retrieval.contracts import IntelligenceError, QueryInterpretation, ResolvedReference


_TOPIC_CHANGE = re.compile(
    r"\b(?:new topic|switch(?:ing)?\s+to|change\s+(?:the\s+)?topic|"
    r"unrelated question|separate question|now\s+(?:let['’]?s\s+)?(?:discuss|talk about))\b",
    re.IGNORECASE,
)
_REFERENCE_CUE = re.compile(
    r"\b(?:it|its|they|them|their|this|that|these|those|one|ones|first|second|third|"
    r"former|latter|another|alternatives?)\b",
    re.IGNORECASE,
)
_PLURAL_REFERENCE_CUE = re.compile(r"\b(?:they|them|their|these|those)\b", re.IGNORECASE)
_ORDINALS = {"first": 1, "second": 2, "third": 3}


@dataclass(frozen=True)
class ConversationResolution:
    standalone_query: str
    interpretation: QueryInterpretation | None
    response_history: list[ConversationContextMessage] | None
    warning: str | None = None


def resolve_conversation_query(
    question: str,
    history: list[ConversationContextMessage] | None,
    llm: LLMProvider,
) -> ConversationResolution:
    """Interpret once for either pipeline and fail closed to the current request.

    Prior turns are offered to understanding only when there is history. They are
    forwarded to answer/idea generation only after the structured resolution is
    valid, context is required, and all quoted targets occur in that history.
    """
    use_history = bool(history) and not _TOPIC_CHANGE.search(question)
    try:
        raw = llm.generate(understanding_request(question, history if use_history else None))
        if use_history:
            standalone, interpretation = parse_conversational_understanding(raw, history, question=question)
            needs_context = interpretation.requires_context
            if needs_context is None:
                # Compatibility with the previous contextual contract.
                needs_context = True
            resolved = list(interpretation.resolved_references)
            ambiguous = list(interpretation.ambiguous_references)
            history_text = "\n".join(item.content for item in history).casefold()

            # Ranked idea references can be resolved deterministically from the
            # app's numbered assistant summary, even when the model omitted them.
            ordinal_targets = _ranked_idea_references(question, history)
            if ordinal_targets:
                # The ranked list returned to the user defines ordinal meaning;
                # ignore a conflicting model-selected title from the same history.
                resolved = ordinal_targets
                ambiguous = []
                needs_context = True
            elif resolved:
                ambiguous = []
                needs_context = True
            elif _PLURAL_REFERENCE_CUE.search(question) and not resolved:
                candidates = _plural_history_topics(interpretation, history_text)
                if len(candidates) >= 2:
                    mention = _reference_mention(question)
                    resolved = [ResolvedReference(mention=mention, resolved_to=value) for value in candidates]
                    ambiguous = []
                    needs_context = True
                elif ambiguous:
                    needs_context = False
            elif _REFERENCE_CUE.search(question) and not resolved:
                candidate = _single_history_topic(interpretation, history_text)
                if candidate:
                    mention = _reference_mention(question)
                    resolved = [ResolvedReference(mention=mention, resolved_to=candidate)]
                    ambiguous = []
                    needs_context = True
                else:
                    ambiguous = ambiguous or [question[:100]]
                    needs_context = False
            elif ambiguous and not resolved:
                candidate = _single_history_topic(interpretation, history_text)
                if candidate:
                    resolved = [ResolvedReference(mention=question[:100], resolved_to=candidate)]
                    ambiguous = []
                    needs_context = True
                else:
                    needs_context = False
            elif needs_context and not resolved:
                candidate = _single_history_topic(interpretation, history_text)
                if candidate:
                    resolved = [ResolvedReference(mention=question[:100], resolved_to=candidate)]
                else:
                    ambiguous = [question[:100]]
                    needs_context = False

            if not needs_context:
                standalone = question
                interpretation = interpretation.model_copy(update={"resolved_references": []})
            else:
                known_topic = _single_history_topic(interpretation, history_text)
                main_topic = interpretation.main_topic
                if main_topic.casefold() not in history_text and known_topic:
                    main_topic = known_topic
                elif main_topic.casefold() not in history_text and resolved:
                    main_topic = _composed_history_topic(interpretation, history_text) or resolved[0].resolved_to
                if len(ordinal_targets) == 1:
                    main_topic = ordinal_targets[0].resolved_to
                elif len(ordinal_targets) > 1:
                    main_topic = _composed_history_topic(interpretation, history_text) or resolved[0].resolved_to
                missing_targets = [reference.resolved_to for reference in resolved
                                   if reference.resolved_to.casefold() not in standalone.casefold()]
                if missing_targets:
                    additions = []
                    for target in missing_targets:
                        candidate = target if len(target) <= 80 else main_topic
                        if candidate and candidate.casefold() not in standalone.casefold() and candidate not in additions:
                            additions.append(candidate)
                    suffix = " (context: " + "; ".join(additions) + ")" if additions else ""
                    if len(standalone) + len(suffix) <= 6000:
                        standalone += suffix
                interpretation = interpretation.model_copy(update={
                    "resolved_references": _deduplicate_references(resolved),
                    "ambiguous_references": [], "main_topic": main_topic,
                })
            if not needs_context and ambiguous:
                interpretation = interpretation.model_copy(update={
                    "ambiguous_references": ambiguous,
                    "resolved_references": [],
                })
            interpretation = _normalize(interpretation, standalone, needs_context)
            return ConversationResolution(
                standalone, interpretation, history if needs_context else None,
                "The follow-up reference was ambiguous; the current request was used without prior context."
                if interpretation.ambiguous_references else None,
            )

        interpretation = QueryInterpretation.model_validate_json(raw)
        interpretation = _normalize(interpretation, question, False)
        return ConversationResolution(question, interpretation, None)
    except (IntelligenceError, ValidationError, ValueError, TypeError):
        return ConversationResolution(
            question, None, None,
            "Query understanding failed; retrieval used the current user message without prior context.",
        )


def _single_history_topic(interpretation: QueryInterpretation, history_text: str) -> str | None:
    candidates = [interpretation.main_topic, *interpretation.topics, *interpretation.entities]
    matches = list(dict.fromkeys(
        value.strip() for value in candidates
        if value and value.casefold() in history_text and len(value.strip()) >= 2
    ))
    maximal = [value for value in matches
               if not any(value.casefold() in other.casefold() and len(other) > len(value) for other in matches)]
    if len(maximal) == 1:
        return maximal[0]
    return None


def _plural_history_topics(interpretation: QueryInterpretation, history_text: str) -> list[str]:
    """Resolve plural pronouns to multiple named entities present in context."""
    candidates = list(dict.fromkeys(value.strip() for value in interpretation.entities
                                    if value and value.casefold() in history_text))
    return [value for value in candidates
            if not any(value.casefold() in other.casefold() and len(other) > len(value) for other in candidates)]


def _composed_history_topic(interpretation: QueryInterpretation, history_text: str) -> str | None:
    """Accept a multiword label only when every content token is in history."""
    for value in [interpretation.main_topic, *interpretation.topics]:
        if not value:
            continue
        words = re.findall(r"[a-z0-9]{3,}", value.casefold())
        if words and all(re.search(rf"\b{re.escape(word)}\b", history_text) for word in words):
            return value
    return None


def _deduplicate_references(references: list[ResolvedReference]) -> list[ResolvedReference]:
    result = []
    targets = set()
    for reference in references:
        target = reference.resolved_to.casefold()
        if target not in targets:
            targets.add(target)
            result.append(reference)
    return result


def _reference_mention(question: str) -> str:
    match = re.search(r"\b(?:it|its|they|them|their|this|that|these|those|one|ones|another|alternatives?)\b",
                      question, re.IGNORECASE)
    if match:
        return match.group(0)
    return question[:100]


def _ranked_idea_references(
    question: str, history: list[ConversationContextMessage],
) -> list[ResolvedReference]:
    requested = []
    for word, number in _ORDINALS.items():
        if re.search(rf"\b{word}\b", question, re.IGNORECASE):
            requested.append((word, number))
    if not requested:
        return []
    ranked: dict[int, str] = {}
    pattern = re.compile(r"(?<!\w)([1-5])[.)]\s*(.*?)(?=(?:\s+[1-5][.)]\s)|\n|$)", re.DOTALL)
    for message in history:
        if message.role != "assistant":
            continue
        # Rank values can tie (e.g. 1, 1, 3), so user-facing ordinal references
        # follow visible list position rather than the repeated rank field.
        matches = list(pattern.finditer(message.content))
        for position, match in enumerate(matches, 1):
            item = match.group(2).strip().split(":", 1)[0].strip().rstrip(".;")
            if item:
                ranked[position] = item
    if not all(number in ranked for _, number in requested):
        return []
    return [ResolvedReference(mention=word, resolved_to=ranked[number]) for word, number in requested]


def _normalize(
    interpretation: QueryInterpretation, standalone: str, needs_context: bool,
) -> QueryInterpretation:
    return QueryInterpretation.model_validate({
        **interpretation.model_dump(mode="python"),
        "main_topic": interpretation.main_topic or (interpretation.topics[0] if interpretation.topics else "unspecified"),
        "expected_output_format": interpretation.expected_output_format or interpretation.desired_output,
        "standalone_query": standalone,
        "requires_context": needs_context,
    })
