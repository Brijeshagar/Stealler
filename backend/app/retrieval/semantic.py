"""Index and query a consistent snapshot of the existing active document store."""

import hashlib
import json
import math
from dataclasses import asdict
from pathlib import Path

import numpy as np

from app.core.youtube_urls import parse_youtube_url
from app.core.types import SourceType
from app.domain.schemas import DocumentRecord, SourceRecord
from app.domain.sources import SourceService
from app.retrieval.cache import load_cache, save_cache
from app.retrieval.chunking import ChunkingConfig, chunk_document
from app.retrieval.contracts import ChunkReference, IntelligenceError, RetrievedChunk, RetrievalQuery, RetrievalResult
from app.retrieval.embeddings import EmbeddingProvider, unit_vectors
from app.retrieval.vectors import FaissVectorIndex, VectorIndex

Snapshot = list[tuple[SourceRecord, DocumentRecord]]


def fingerprint(snapshot: Snapshot) -> str:
    values = [{"source_id": source.id, "type": source.source_type.value, "url": source.original_url,
               "title": document.title or source.title, "document_id": document.id,
               "hash": document.content_hash, "locations": [location.model_dump() for location in document.locations]}
              for source, document in snapshot]
    return hashlib.sha256(json.dumps(values, sort_keys=True, ensure_ascii=True).encode()).hexdigest()


class SemanticRetriever:
    def __init__(
        self, sources: SourceService, embedding: EmbeddingProvider, *, vector_index: VectorIndex | None = None,
        chunking: ChunkingConfig | None = None, cache_path: Path | None = None,
    ) -> None:
        self.sources, self.embedding = sources, embedding
        self.vector_index = vector_index or FaissVectorIndex()
        self.chunking, self.cache_path = chunking or ChunkingConfig(), cache_path
        self.references: list[ChunkReference] = []
        self.corpus_fingerprint: str | None = None
        self.embedding_identity: dict[str, str | int] = {}

    def prepare(self, *, rebuild: bool = False) -> dict[str, object]:
        snapshot = self.sources.knowledge_snapshot()
        stamp = fingerprint(snapshot)
        identity = self.embedding.identity if snapshot else {}
        expected = {"corpus_fingerprint": stamp, "embedding": identity, "chunking": asdict(self.chunking)}
        cached = load_cache(self.cache_path) if self.cache_path and not rebuild else None
        # An unversioned local model folder can change in place without a new name.
        # Its vectors must be rebuilt rather than treating a mutable name as identity.
        if identity.get("resolved_revision") == "local/unresolved":
            cached = None
        reused = False
        if cached is not None and all(cached[0].get(key) == value for key, value in expected.items()):
            manifest, vectors = cached
            try:
                references = [ChunkReference.model_validate(value) for value in manifest["chunks"]]
                self._validate_references(references, snapshot)
                vectors = unit_vectors(vectors, rows=len(references))
                if vectors.shape[1] != identity.get("dimension", 1):
                    raise ValueError
            except (ValueError, KeyError, IntelligenceError):
                raise IntelligenceError("index_corrupt", "Derived references/vectors are invalid; rebuild the index.") from None
            reused = True
        else:
            references = []
            texts = []
            for source, document in snapshot:
                chunks = chunk_document(source, document, self.embedding, self.chunking)
                references.extend(chunks)
                texts.extend(document.content[chunk.start_offset:chunk.end_offset] for chunk in chunks)
                if len(references) > self.chunking.max_chunks:
                    raise IntelligenceError("corpus_limit", "Corpus exceeds the chunk limit; no partial index was saved.")
            if texts:
                if len(references) * int(identity.get("dimension", 0)) * 4 > 128 * 1024 * 1024:
                    raise IntelligenceError("index_limit", "Vectors would exceed the 128 MiB derived-index limit.")
                unique = list(dict.fromkeys(texts))
                embeddings = unit_vectors(self.embedding.embed_documents(unique), rows=len(unique))
                if embeddings.shape[1] != identity.get("dimension"):
                    raise IntelligenceError("embedding_mismatch", "Embedding dimensions do not match provider identity.")
                lookup = {text: index for index, text in enumerate(unique)}
                vectors = embeddings[[lookup[text] for text in texts]]
            else:
                vectors = np.empty((0, 1), dtype=np.float32)
            # Do not publish a build based on data superseded during slow inference.
            if fingerprint(self.sources.knowledge_snapshot()) != stamp:
                raise IntelligenceError("index_stale", "Knowledge changed during indexing; retry against the new snapshot.")
            if self.cache_path:
                save_cache(self.cache_path, {**expected, "chunks": [item.model_dump() for item in references]}, vectors)
        self.vector_index.build(vectors)
        self.references, self.corpus_fingerprint, self.embedding_identity = references, stamp, identity
        return {"chunks": len(references), "documents": len(snapshot), "reused_cache": reused,
                "corpus_fingerprint": stamp, "embedding": identity}

    def _validate_references(self, references: list[ChunkReference], snapshot: Snapshot) -> None:
        documents = {doc.id: (source, doc) for source, doc in snapshot}
        if len(references) > self.chunking.max_chunks or len({ref.chunk_id for ref in references}) != len(references):
            raise ValueError("Invalid reference count.")
        if {ref.document_id for ref in references} != set(documents):
            raise ValueError("Cached index omitted active documents.")
        for ref in references:
            source, doc = documents[ref.document_id]
            expected_id = hashlib.sha256(f"chunk-v1:{doc.id}:{doc.content_hash}:{ref.start_offset}:{ref.end_offset}".encode()).hexdigest()
            if (source.id != ref.source_id or ref.content_hash != doc.content_hash or expected_id != ref.chunk_id
                    or not 0 <= ref.start_offset < ref.end_offset <= len(doc.content)):
                raise ValueError("Invalid chunk reference.")

    def retrieve(self, query: RetrievalQuery) -> RetrievalResult:
        snapshot = self.sources.knowledge_snapshot()
        if (
            self.corpus_fingerprint is None
            or fingerprint(snapshot) != self.corpus_fingerprint
            or (snapshot and self.embedding.identity != self.embedding_identity)
        ):
            raise IntelligenceError(
                "index_stale",
                "Index is absent or the knowledge base or embedding model changed; prepare it again.",
            )
        if not self.embedding.fits(query.text, query=True):
            raise IntelligenceError("query_too_long", "Question exceeds the embedding model token limit; use a shorter question.")
        diagnostics = {"source_ids": query.source_ids} if query.source_ids is not None else {}
        if not self.references:
            return RetrievalResult(query=query.text, chunks=[], corpus_fingerprint=self.corpus_fingerprint,
                                   embedding_identity={}, strategy="semantic-cosine/" + self.vector_index.identity,
                                   source_ids=query.source_ids, method_diagnostics=diagnostics)
        allowed_indices: list[int] | None = None
        if query.source_ids is not None:
            allowed_sources = set(query.source_ids)
            allowed_indices = [index for index, ref in enumerate(self.references) if ref.source_id in allowed_sources]
            if not allowed_indices:
                return RetrievalResult(
                    query=query.text, chunks=[], corpus_fingerprint=self.corpus_fingerprint,
                    embedding_identity=self.embedding_identity,
                    strategy="semantic-cosine/" + self.vector_index.identity,
                    source_ids=query.source_ids, method_diagnostics=diagnostics,
                )
        matches = (
            self.vector_index.search(self.embedding.embed_query(query.text), query.top_k, allowed_indices=allowed_indices)
            if allowed_indices is not None
            else self.vector_index.search(self.embedding.embed_query(query.text), query.top_k)
        )
        documents = {doc.id: (source, doc) for source, doc in snapshot}
        results = []
        for index, score in matches:
            if score < query.min_score:
                continue
            ref = self.references[index]
            source, doc = documents[ref.document_id]
            locations = [loc for loc in doc.locations if loc.start_offset < ref.end_offset and loc.end_offset > ref.start_offset]
            timestamp_url = None
            starts = [loc.start_seconds for loc in locations if loc.start_seconds is not None]
            if source.source_type == SourceType.YOUTUBE and starts:
                timestamp_url = parse_youtube_url(source.original_url).canonical_url + f"&t={math.floor(min(starts))}s"
            results.append(RetrievedChunk(
                **ref.model_dump(), source_type=source.source_type, original_url=source.original_url,
                title=doc.title or source.title, text=doc.content[ref.start_offset:ref.end_offset], score=score,
                locations=locations, timestamp_url=timestamp_url,
            ))
        return RetrievalResult(query=query.text, chunks=results, corpus_fingerprint=self.corpus_fingerprint,
                               embedding_identity=self.embedding_identity, strategy="semantic-cosine/" + self.vector_index.identity,
                               source_ids=query.source_ids, method_diagnostics=diagnostics)
