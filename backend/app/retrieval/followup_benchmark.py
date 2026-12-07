"""Small labeled follow-up benchmark for repeatable local-model checks.

Run from ``backend`` with ``python -m app.retrieval.followup_benchmark``.
The fixed suite checks conversational resolution only; retrieval and citations
remain separately covered by the grounded pipeline tests and live smoke run.
"""

from __future__ import annotations

import json
import os

from app.domain.conversation_schemas import ConversationContextMessage
from app.llm.providers import OllamaConfig, OllamaProvider
from app.retrieval.conversation_understanding import ConversationResolution, resolve_conversation_query


CASES = (
    {
        "id": "pronoun-rag",
        "history": [("user", "Explain RAG."), ("assistant", "Retrieval-augmented generation (RAG) retrieves relevant passages for a model.")],
        "question": "What are its limitations?",
        "topic": "RAG", "context": True, "required": ["RAG", "limitations"], "forbidden": [],
        "references": {"its": ["RAG", "retrieval-augmented generation"]}, "ambiguous": False,
    },
    {
        "id": "plural-pronoun-domains",
        "history": [("user", "Why are example.com and example.org reserved?"),
                    ("assistant", "IANA reserves example.com and example.org for documentation examples.")],
        "question": "Can I register them?",
        "topic": "example", "context": True, "required": ["example.com", "example.org", "register"], "forbidden": [],
        "references": {}, "reference_groups": [{"mention": "them", "targets": ["example.com", "example.org"]}],
        "ambiguous": False,
    },
    {
        "id": "elliptical-privacy",
        "history": [("user", "Explain RAG."), ("assistant", "RAG retrieves relevant passages for a model.")],
        "question": "What about privacy?",
        "topic": "RAG", "context": True, "required": ["RAG", "privacy"], "forbidden": [],
        "references": {}, "ambiguous": False,
    },
    {
        "id": "followup-constraint",
        "history": [("user", "Design a RAG service."), ("assistant", "A RAG service retrieves passages before generating a response.")],
        "question": "Keep it under $50 per user.",
        "topic": "RAG", "context": True, "required": ["RAG", "$50"], "forbidden": [],
        "references": {"it": ["RAG service"]}, "ambiguous": False,
    },
    {
        "id": "ranked-ideas",
        "history": [("user", "Give me ideas for RAG."), ("assistant", "1. Cache-first RAG. 2. Rerank-before-generation. 3. Federated retrieval.")],
        "question": "Compare the second and third ideas.",
        "topic": "RAG", "context": True, "required": ["Rerank-before-generation", "Federated retrieval"], "forbidden": [],
        "references": {"second": ["Rerank-before-generation"], "third": ["Federated retrieval"]}, "ambiguous": False,
    },
    {
        "id": "ranked-idea-constraint",
        "history": [("user", "Give me ideas for RAG."), ("assistant", "1. Cache-first RAG. 2. Rerank-before-generation. 3. Federated retrieval.")],
        "question": "Make the first one cheaper.",
        "topic": "RAG", "context": True, "required": ["Cache-first RAG", "cheaper"], "forbidden": [],
        "references": {"first": ["Cache-first RAG"]}, "ambiguous": False,
    },
    {
        "id": "topic-change",
        "history": [("user", "Explain RAG."), ("assistant", "RAG retrieves passages for a model.")],
        "question": "Now switch to cybersecurity.",
        "topic": "cybersecurity", "context": False, "required": ["cybersecurity"], "forbidden": ["RAG"],
        "references": {}, "ambiguous": False,
    },
    {
        "id": "ambiguous-reference",
        "history": [("user", "We discussed RAG and database encryption."), ("assistant", "Both topics have several possible security improvements.")],
        "question": "Can you make that safer?",
        "topic": "", "context": False, "required": ["that safer"], "forbidden": [],
        "references": {}, "ambiguous": True,
    },
)


def score_case(case: dict, result: ConversationResolution) -> tuple[bool, list[str]]:
    """Score labeled semantic checks, not exact phrasing or generated answer quality."""
    issues: list[str] = []
    interpretation = result.interpretation
    if interpretation is None:
        return False, ["no_valid_interpretation"]
    query = result.standalone_query.casefold()
    if case["topic"] and case["topic"].casefold() not in (interpretation.main_topic or "").casefold():
        issues.append("wrong_main_topic")
    if interpretation.requires_context is not case["context"]:
        issues.append("wrong_context_requirement")
    if any(phrase.casefold() not in query for phrase in case["required"]):
        issues.append("missing_required_query_content")
    if any(phrase.casefold() in query for phrase in case["forbidden"]):
        issues.append("stale_topic_carryover")
    if bool(interpretation.ambiguous_references) is not case["ambiguous"]:
        issues.append("wrong_ambiguity_status")
    actual = {reference.mention.casefold(): reference.resolved_to.casefold()
              for reference in interpretation.resolved_references}
    for mention, expected_targets in case["references"].items():
        target = actual.get(mention.casefold(), "")
        if not target:
            target = next((value for key, value in actual.items()
                           if mention.casefold() in key.split()), "")
        if not any(expected.casefold() in target for expected in expected_targets):
            issues.append(f"unresolved_reference:{mention}")
    for group in case.get("reference_groups", []):
        resolved = [reference.resolved_to.casefold() for reference in result.interpretation.resolved_references
                    if group["mention"].casefold() in reference.mention.casefold().split()]
        if any(not any(expected.casefold() in target for target in resolved) for expected in group["targets"]):
            issues.append(f"unresolved_plural_reference:{group['mention']}")
    if not case["context"] and result.response_history is not None:
        issues.append("unsafe_history_forwarding")
    return not issues, issues


def run_live_benchmark() -> dict:
    model = os.environ.get("STEALLER_OLLAMA_MODEL", "qwen3:8b")
    provider = OllamaProvider(OllamaConfig(
        model=model,
        base_url=os.environ.get("STEALLER_OLLAMA_URL", "http://127.0.0.1:11434"),
        timeout_seconds=float(os.environ.get("STEALLER_OLLAMA_TIMEOUT", "120")),
        context_tokens=int(os.environ.get("STEALLER_OLLAMA_CONTEXT_TOKENS", "8192")),
        output_tokens=int(os.environ.get("STEALLER_OLLAMA_OUTPUT_TOKENS", "1800")),
    ))
    results = []
    for case in CASES:
        history = [ConversationContextMessage(role=role, content=content)
                   for role, content in case["history"]]
        resolution = resolve_conversation_query(case["question"], history, provider)
        correct, issues = score_case(case, resolution)
        results.append({"id": case["id"], "correct": correct, "issues": issues,
                        "interpretation": resolution.interpretation.model_dump(mode="json")
                        if resolution.interpretation else None,
                        "warning": resolution.warning})
    correct_count = sum(result["correct"] for result in results)
    return {"model": model, "correct": correct_count, "total": len(results),
            "accuracy": correct_count / len(results), "cases": results}


if __name__ == "__main__":
    print(json.dumps(run_live_benchmark(), ensure_ascii=True, indent=2))
