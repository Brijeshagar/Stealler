"""Replaceable exact cosine vector search. No native FAISS file deserialization."""

from collections.abc import Sequence
from typing import Protocol

import numpy as np

from app.retrieval.contracts import IntelligenceError
from app.retrieval.embeddings import unit_vectors


class VectorIndex(Protocol):
    @property
    def identity(self) -> str: ...
    def build(self, vectors: np.ndarray) -> None: ...
    def search(
        self, query: np.ndarray, top_k: int, *, allowed_indices: Sequence[int] | None = None,
    ) -> list[tuple[int, float]]: ...


class FaissVectorIndex:
    identity = "faiss-flat-ip-v1"

    def __init__(self) -> None:
        self._index = None

    def build(self, vectors: np.ndarray) -> None:
        try:
            import faiss
        except ImportError:
            raise IntelligenceError("faiss_unavailable", "Install the intelligence extra to use FAISS.") from None
        matrix = unit_vectors(vectors)
        index = faiss.IndexFlatIP(matrix.shape[1])
        index.add(matrix)
        self._index = index

    def search(
        self, query: np.ndarray, top_k: int, *, allowed_indices: Sequence[int] | None = None,
    ) -> list[tuple[int, float]]:
        if not 1 <= top_k <= 50:
            raise ValueError("top_k must be between 1 and 50.")
        if self._index is None or self._index.ntotal == 0:
            return []
        if allowed_indices is not None and len(allowed_indices) == 0:
            return []
        query = unit_vectors(query, rows=1)
        if query.shape[1] != self._index.d:
            raise IntelligenceError("embedding_mismatch", "Query and document embedding dimensions differ.")
        if allowed_indices is None:
            scores, indices = self._index.search(query, min(top_k, self._index.ntotal))
            return [(int(index), float(np.clip(score, -1, 1))) for index, score in zip(indices[0], scores[0], strict=True) if index >= 0]

        unique_indices = list(dict.fromkeys(index for index in allowed_indices if 0 <= index < self._index.ntotal))
        if not unique_indices:
            return []
        try:
            import faiss

            params = faiss.SearchParameters(sel=faiss.IDSelectorBatch(unique_indices))
            scores, indices = self._index.search(query, min(top_k, len(unique_indices)), params=params)
            return [(int(index), float(np.clip(score, -1, 1))) for index, score in zip(indices[0], scores[0], strict=True) if index >= 0]
        except (AttributeError, TypeError):
            allowed_set = set(unique_indices)
            scores, indices = self._index.search(query, self._index.ntotal)
            filtered = [
                (int(index), float(np.clip(score, -1, 1)))
                for index, score in zip(indices[0], scores[0], strict=True)
                if index in allowed_set
            ]
            return filtered[:top_k]
