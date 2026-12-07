"""Rebuildable SQLite FTS5 index over offsets into canonical stored documents."""

from __future__ import annotations

import math
import re
import sqlite3
from threading import RLock

from app.core.types import SourceType
from app.core.youtube_urls import parse_youtube_url
from app.domain.schemas import DocumentRecord
from app.domain.sources import SourceService
from app.retrieval.chunking import ChunkingConfig, chunk_document
from app.retrieval.contracts import ChunkReference, IntelligenceError, RetrievedChunk, RetrievalQuery, RetrievalResult
from app.retrieval.embeddings import EmbeddingProvider
from app.retrieval.semantic import Snapshot, fingerprint

_TOKEN = re.compile(r"[^\W_]+", re.UNICODE)


def fts_query(text: str, *, max_terms: int = 64) -> str:
    """Build a bounded, syntax-safe OR query from the user's literal words."""
    tokens = list(dict.fromkeys(_TOKEN.findall(text.casefold())))[:max_terms]
    return " OR ".join('"' + token.replace('"', '""') + '"' for token in tokens)


def _locations(document: DocumentRecord, reference: ChunkReference):
    return [location for location in document.locations
            if location.start_offset < reference.end_offset and location.end_offset > reference.start_offset]


class KeywordRetriever:
    """SQLite FTS5 token index whose hits resolve back to canonical document offsets.

    The FTS5 table is contentless and process-local: it stores token postings, not
    a second readable copy of document text. Each process rebuilds it from the
    same active-document snapshot used by semantic retrieval.
    """

    def __init__(
        self,
        sources: SourceService,
        embedding: EmbeddingProvider,
        *,
        chunking: ChunkingConfig | None = None,
    ) -> None:
        self.sources, self.embedding = sources, embedding
        self.chunking = chunking or ChunkingConfig()
        self.references: list[ChunkReference] = []
        self.corpus_fingerprint: str | None = None
        self._fts: sqlite3.Connection | None = None
        self._lock = RLock()

    def prepare(self, *, rebuild: bool = False) -> dict[str, object]:
        del rebuild  # The transient FTS index is always rebuilt from canonical storage.
        snapshot = self.sources.knowledge_snapshot()
        stamp = fingerprint(snapshot)
        references: list[ChunkReference] = []
        texts: list[str] = []
        for source, document in snapshot:
            chunks = chunk_document(source, document, self.embedding, self.chunking)
            references.extend(chunks)
            texts.extend(document.content[item.start_offset:item.end_offset] for item in chunks)
            if len(references) > self.chunking.max_chunks:
                raise IntelligenceError("corpus_limit", "Corpus exceeds the chunk limit; no partial index was saved.")

        candidate: sqlite3.Connection | None = None
        try:
            candidate = sqlite3.connect(":memory:", check_same_thread=False)
            candidate.execute("CREATE VIRTUAL TABLE chunks USING fts5(text, content='')")
            candidate.execute("CREATE TABLE chunk_sources(rowid INTEGER PRIMARY KEY, source_id TEXT NOT NULL)")
            candidate.execute("CREATE INDEX ix_chunk_sources_source_id ON chunk_sources(source_id)")
            candidate.executemany(
                "INSERT INTO chunks(rowid, text) VALUES (?, ?)",
                ((rowid, text) for rowid, text in enumerate(texts, 1)),
            )
            candidate.executemany(
                "INSERT INTO chunk_sources(rowid, source_id) VALUES (?, ?)",
                ((rowid, ref.source_id) for rowid, ref in enumerate(references, 1)),
            )
            if fingerprint(self.sources.knowledge_snapshot()) != stamp:
                raise IntelligenceError("index_stale", "Knowledge changed during indexing; retry against the new snapshot.")
        except sqlite3.OperationalError:
            if candidate is not None:
                candidate.close()
            raise IntelligenceError("fts5_unavailable", "SQLite FTS5 is unavailable; keyword retrieval cannot be prepared.") from None
        except BaseException:
            if candidate is not None:
                candidate.close()
            raise

        with self._lock:
            previous = self._fts
            self._fts = candidate
            self.references = references
            self.corpus_fingerprint = stamp
            if previous is not None:
                previous.close()
        return {"chunks": len(references), "documents": len(snapshot), "reused_cache": False,
                "corpus_fingerprint": stamp, "strategy": "sqlite-fts5/contentless"}

    def retrieve(self, query: RetrievalQuery) -> RetrievalResult:
        snapshot = self.sources.knowledge_snapshot()
        stamp = fingerprint(snapshot)
        if self._fts is None or self.corpus_fingerprint is None or stamp != self.corpus_fingerprint:
            raise IntelligenceError("index_stale", "Keyword index is absent or knowledge changed; prepare it again.")
        base_diagnostics: dict[str, object] = {"source_ids": query.source_ids} if query.source_ids is not None else {}
        if query.source_ids is not None and not query.source_ids:
            return RetrievalResult(
                query=query.text, chunks=[], corpus_fingerprint=stamp, embedding_identity={},
                strategy="sqlite-fts5", source_ids=query.source_ids,
                method_diagnostics={**base_diagnostics, "keyword_hits": 0, "query_terms": 0},
            )
        expression = fts_query(query.text)
        if not expression:
            return RetrievalResult(
                query=query.text, chunks=[], corpus_fingerprint=stamp, embedding_identity={},
                strategy="sqlite-fts5", source_ids=query.source_ids,
                method_diagnostics={**base_diagnostics, "keyword_hits": 0, "query_terms": 0},
            )
        documents = {document.id: (source, document) for source, document in snapshot}
        try:
            with self._lock:
                if query.source_ids is None:
                    rows = self._fts.execute(
                        "SELECT rowid, bm25(chunks) AS rank_score FROM chunks WHERE chunks MATCH ? "
                        "ORDER BY rank_score ASC, rowid ASC LIMIT ?",
                        (expression, query.top_k),
                    ).fetchall()
                else:
                    placeholders = ", ".join("?" for _ in query.source_ids)
                    rows = self._fts.execute(
                        "SELECT chunks.rowid, bm25(chunks) AS rank_score "
                        "FROM chunks JOIN chunk_sources ON chunk_sources.rowid = chunks.rowid "
                        f"WHERE chunks MATCH ? AND chunk_sources.source_id IN ({placeholders}) "
                        "ORDER BY rank_score ASC, chunks.rowid ASC LIMIT ?",
                        (expression, *query.source_ids, query.top_k),
                    ).fetchall()
        except sqlite3.OperationalError:
            raise IntelligenceError("keyword_query_failed", "Keyword retrieval could not parse the search request.") from None
        results = []
        for rowid, _ in rows:
            reference = self.references[rowid - 1]
            source, document = documents[reference.document_id]
            locations = _locations(document, reference)
            starts = [location.start_seconds for location in locations if location.start_seconds is not None]
            timestamp_url = None
            if source.source_type == SourceType.YOUTUBE and starts:
                timestamp_url = parse_youtube_url(source.original_url).canonical_url + f"&t={math.floor(min(starts))}s"
            results.append(RetrievedChunk(
                **reference.model_dump(), source_type=source.source_type, original_url=source.original_url,
                title=document.title or source.title,
                text=document.content[reference.start_offset:reference.end_offset], score=0.0,
                locations=locations, timestamp_url=timestamp_url, retrieval_methods=["keyword"],
            ))
        return RetrievalResult(
            query=query.text, chunks=results, corpus_fingerprint=stamp, embedding_identity={},
            strategy="sqlite-fts5", source_ids=query.source_ids,
            method_diagnostics={**base_diagnostics, "keyword_hits": len(results),
                                "query_terms": len(expression.split(" OR "))},
        )

    def close(self) -> None:
        with self._lock:
            if self._fts is not None:
                self._fts.close()
                self._fts = None
