"""Deterministic providers, with real FAISS/SQLite in integration tests."""

import json

import numpy as np

from app.core.types import SourceStatus, SourceType
from app.domain.schemas import NormalizedDocument, SourceCreate
from app.domain.sources import SourceService


class FakeEmbedding:
    def __init__(self, *, max_chars: int = 1000, name: str = "fake-v1") -> None:
        self.max_chars, self.name = max_chars, name
        self.document_calls: list[list[str]] = []
        self.query_calls: list[str] = []

    @property
    def identity(self):
        return {"provider": self.name, "dimension": 3, "max_tokens": self.max_chars}

    def fits(self, text, *, query=False):
        return len(text) <= self.max_chars

    @staticmethod
    def vector(text):
        text = text.lower()
        return [float("python" in text), float("education" in text), 0.01]

    def embed_documents(self, texts):
        self.document_calls.append(list(texts))
        return np.array([self.vector(text) for text in texts], dtype=np.float32)

    def embed_query(self, text):
        self.query_calls.append(text)
        return np.array([self.vector(text)], dtype=np.float32)


INTERPRETATION = {"intent": "understand", "task_type": "research", "topics": ["Python"], "domain": "programming",
                  "constraints": [], "desired_output": "explanation", "main_topic": "Python",
                  "entities": ["Python"], "resolved_references": [], "ambiguous_references": [],
                  "expected_output_format": "explanation", "requires_context": False}


def contextual_understanding(standalone_query, *, mention, resolved_to, **overrides):
    interpretation = {
        **INTERPRETATION,
        "resolved_references": [{"mention": mention, "resolved_to": resolved_to}],
        "requires_context": True,
    }
    interpretation.update(overrides)
    return {"standalone_query": standalone_query, "interpretation": interpretation}


class FakeLLM:
    identity = {"provider": "fake", "model": "deterministic-test"}

    def __init__(self, *responses):
        self.responses, self.requests = list(responses), []

    def generate(self, request):
        self.requests.append(request)
        result = self.responses.pop(0)
        if isinstance(result, Exception):
            raise result
        if callable(result):
            result = result(request)
        return json.dumps(result) if isinstance(result, dict) else result


def answer_from_evidence(request):
    data = json.loads(request.user)
    evidence = data["untrusted_evidence"][0]
    return {"claims": [{"text": "The source describes Python learning.",
                        "evidence": [{"evidence_id": evidence["evidence_id"], "quote": evidence["text"][:80]}]}],
            "insufficient_evidence": False, "uncertainty": "One source; not independently verified."}


def add_document(service: SourceService, text="Python helps people learn programming.", *, url="https://example.com/python", locations=None, source_type=SourceType.WEBSITE):
    source = service.create_source(SourceCreate(source_type=source_type, original_url=url))
    service.transition_source(source.id, SourceStatus.PROCESSING)
    return service.complete_source(source.id, NormalizedDocument(content=text, title="Learning", locations=locations or []))
