"""Deterministic semantic, keyword, and reciprocal-rank-fusion retrieval."""

from __future__ import annotations

import math
from typing import Literal

from app.retrieval.chunking import ChunkingConfig
from app.retrieval.contracts import IntelligenceError, RetrievedChunk, RetrievalQuery, RetrievalResult
from app.retrieval.embeddings import EmbeddingProvider
from app.retrieval.keyword import KeywordRetriever
from app.retrieval.semantic import SemanticRetriever

RetrievalMode = Literal["semantic", "keyword", "hybrid"]


class HybridRetriever:
    """Compose existing FAISS retrieval with a contentless SQLite FTS5 index."""

    def __init__(
        self,
        semantic: SemanticRetriever,
        *,
        mode: RetrievalMode = "hybrid",
        semantic_weight: float = 1.0,
        keyword_weight: float = 1.0,
        rrf_constant: int = 60,
        chunking: ChunkingConfig | None = None,
    ) -> None:
        if mode not in ("semantic", "keyword", "hybrid"):
            raise ValueError("Retrieval mode must be semantic, keyword, or hybrid.")
        if (isinstance(semantic_weight, bool) or not math.isfinite(semantic_weight) or semantic_weight < 0
                or isinstance(keyword_weight, bool) or not math.isfinite(keyword_weight) or keyword_weight < 0
                or semantic_weight + keyword_weight <= 0):
            raise ValueError("RRF weights must be finite, nonnegative, and not both zero.")
        if isinstance(rrf_constant, bool) or not isinstance(rrf_constant, int) or not 1 <= rrf_constant <= 1000:
            raise ValueError("RRF constant must be between 1 and 1000.")
        self.semantic, self.mode = semantic, mode
        self.sources, self.embedding = semantic.sources, semantic.embedding
        self.keyword = KeywordRetriever(self.sources, self.embedding, chunking=chunking or semantic.chunking)
        self.semantic_weight, self.keyword_weight, self.rrf_constant = (
            float(semantic_weight), float(keyword_weight), rrf_constant,
        )

    @property
    def references(self):
        """Expose the canonical chunk manifest used by the Knowledge Vault."""
        return self.semantic.references

    @property
    def corpus_fingerprint(self) -> str | None:
        return self.semantic.corpus_fingerprint

    def prepare(self, *, rebuild: bool = False) -> dict[str, object]:
        semantic_info = self.semantic.prepare(rebuild=rebuild)
        if self.mode == "semantic":
            return {**semantic_info, "retrieval_mode": self.mode}
        keyword_info = self.keyword.prepare(rebuild=rebuild)
        if semantic_info["corpus_fingerprint"] != keyword_info["corpus_fingerprint"]:
            raise IntelligenceError("index_stale", "Knowledge changed while retrieval indexes were being prepared.")
        return {**semantic_info, "keyword_chunks": keyword_info["chunks"], "retrieval_mode": self.mode,
                "keyword_strategy": keyword_info["strategy"], "rrf": self._policy()}

    def retrieve(self, query: RetrievalQuery) -> RetrievalResult:
        if self.mode == "semantic":
            return self.semantic.retrieve(query)
        if self.mode == "keyword":
            return self.keyword.retrieve(query)
        semantic = self.semantic.retrieve(query)
        keyword = self.keyword.retrieve(query)
        if semantic.corpus_fingerprint != keyword.corpus_fingerprint:
            raise IntelligenceError("index_stale", "Knowledge changed while retrieval was running; retry the request.")
        return self._fuse(query, semantic, keyword)

    def _fuse(self, query: RetrievalQuery, semantic: RetrievalResult, keyword: RetrievalResult) -> RetrievalResult:
        candidates: dict[str, dict[str, object]] = {}
        for rank, chunk in enumerate(semantic.chunks, 1):
            candidates[chunk.chunk_id] = {"chunk": chunk, "semantic_rank": rank, "keyword_rank": None,
                                          "methods": ["semantic"]}
        overlap = 0
        for rank, chunk in enumerate(keyword.chunks, 1):
            candidate = candidates.get(chunk.chunk_id)
            if candidate is None:
                candidates[chunk.chunk_id] = {"chunk": chunk, "semantic_rank": None, "keyword_rank": rank,
                                              "methods": ["keyword"]}
            else:
                overlap += 1
                candidate["keyword_rank"] = rank
                candidate["methods"] = ["semantic", "keyword"]

        fused: list[tuple[float, str, RetrievedChunk]] = []
        for chunk_id, candidate in candidates.items():
            semantic_rank = candidate["semantic_rank"]
            keyword_rank = candidate["keyword_rank"]
            score = 0.0
            if semantic_rank is not None:
                score += self.semantic_weight / (self.rrf_constant + semantic_rank)
            if keyword_rank is not None:
                score += self.keyword_weight / (self.rrf_constant + keyword_rank)
            chunk = candidate["chunk"]
            assert isinstance(chunk, RetrievedChunk)
            annotated = chunk.model_copy(update={
                "retrieval_methods": candidate["methods"],
                "semantic_rank": semantic_rank,
                "keyword_rank": keyword_rank,
                "fusion_score": score,
            })
            fused.append((score, chunk_id, annotated))
        fused.sort(key=lambda item: (-item[0], item[1]))
        selected = [item[2] for item in fused[:query.top_k]]
        diagnostics = {
            "semantic_candidates": len(semantic.chunks), "keyword_candidates": len(keyword.chunks),
            "overlap": overlap, "unique_candidates": len(fused), "returned": len(selected),
            "rrf": self._policy(),
        }
        if query.source_ids is not None:
            diagnostics["source_ids"] = query.source_ids
        return RetrievalResult(
            query=query.text, chunks=selected, corpus_fingerprint=semantic.corpus_fingerprint,
            embedding_identity=semantic.embedding_identity, strategy="hybrid-rrf",
            source_ids=query.source_ids, method_diagnostics=diagnostics,
        )

    def _policy(self) -> dict[str, float | int | str]:
        return {"algorithm": "reciprocal-rank-fusion", "constant": self.rrf_constant,
                "semantic_weight": self.semantic_weight, "keyword_weight": self.keyword_weight,
                "tie_break": "chunk_id_ascending"}

    def close(self) -> None:
        self.keyword.close()
