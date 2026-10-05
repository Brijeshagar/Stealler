"""Offset-only chunks; canonical text remains in the existing compressed store."""

import hashlib
from dataclasses import dataclass

from app.domain.schemas import DocumentRecord, SourceRecord
from app.retrieval.contracts import ChunkReference, IntelligenceError
from app.retrieval.embeddings import EmbeddingProvider


@dataclass(frozen=True)
class ChunkingConfig:
    max_characters: int = 800
    overlap_characters: int = 100
    max_chunks: int = 20_000

    def __post_init__(self) -> None:
        if not 64 <= self.max_characters <= 4000 or not 0 <= self.overlap_characters < self.max_characters // 2:
            raise ValueError("Invalid chunk length or overlap.")
        if not 1 <= self.max_chunks <= 100_000:
            raise ValueError("Invalid chunk count limit.")


def chunk_document(
    source: SourceRecord, document: DocumentRecord, embedding: EmbeddingProvider, config: ChunkingConfig,
) -> list[ChunkReference]:
    text, start = document.content, 0
    chunks = []
    while start < len(text):
        end = min(start + config.max_characters, len(text))
        # Shrink until the model can encode every character in the selected span.
        while end > start and not embedding.fits(text[start:end]):
            end = start + (end - start) // 2
        if end == start:
            raise IntelligenceError("embedding_input_limit", "Model cannot represent even the smallest chunk.")
        if end < len(text):
            # Prefer a whole transcript block / paragraph, then a word boundary.
            boundary = text.rfind("\n\n", start + (end - start) // 2, end)
            if boundary >= 0:
                end = boundary + 2
            else:
                boundary = text.rfind(" ", start + (end - start) // 2, end)
                if boundary >= 0:
                    end = boundary + 1
        if text[start:end].strip():
            identifier = hashlib.sha256(f"chunk-v1:{document.id}:{document.content_hash}:{start}:{end}".encode()).hexdigest()
            chunks.append(ChunkReference(
                chunk_id=identifier, source_id=source.id, document_id=document.id,
                content_hash=document.content_hash, start_offset=start, end_offset=end,
            ))
        if len(chunks) > config.max_chunks:
            raise IntelligenceError("corpus_limit", "Corpus exceeds the chunk limit; nothing was partially indexed.")
        if end == len(text):
            break
        start = max(start + 1, end - min(config.overlap_characters, (end - start) // 4))
    return chunks
