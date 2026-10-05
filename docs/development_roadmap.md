# Development Roadmap

## Phase 0 — architecture (complete)

Create repository documentation, entities, interfaces, schema, boundaries, testing approach, and experimental plan.

## Phase 1 — persistence and source lifecycle (complete)

Implemented the installable Python package, configurable SQLite path, version-1 bootstrap, source/document models and repositories, explicit transaction handling, source lifecycle service, normalized document contracts, versioning, hashing, duplicate detection, and tests. Verification at this milestone: 80 tests passed on native Windows Python 3.12.14; dependency consistency check passed. The first schema upgrade was introduced in Phase 2A.

Phase 1 introduced SQLAlchemy and Pydantic, plus optional pytest. The public surface is a Python service and a database initialization CLI.

## Phase 2A — webpage ingestion and efficient storage (complete)

Implemented a safe public-webpage fetcher, Trafilatura adapter, lifecycle orchestration, structured results, and ingestion/inspection CLI. Introduced schema version 2 with shared zlib content, SHA-256 deduplication, byte-length/hash verification, and a transactional migration preserving Phase 1 data. No raw HTML is stored.

Verification: 182 tests pass; dependency consistency passes. The live IANA example persisted 870 normalized UTF-8 bytes as a 463-byte compressed payload, verified decompression, and reused the same document on a second successful ingestion. Full commands, changed files, and limits are in [phase2a.md](phase2a.md).

## Phase 2B — YouTube transcript ingestion (complete)

Implemented strict watch/youtu.be/Shorts URL identity, youtube-transcript-api caption extraction, optional oEmbed metadata, ordered timestamped text and locations, safe same-video endpoint restrictions, bounded requests/transcripts, and explicit failures. Webpage and YouTube adapters share one ingestion coordinator and protected transport. Existing schema 2, migration, repositories, compression, deduplication, and document versioning are reused unchanged.

Verification: 291 tests pass, including all 182 Phase 2A tests; dependency consistency passes. The live freeCodeCamp Python-course example preserved 2,935 segments, stored 355,010 UTF-8 bytes as 88,146 compressed bytes, verified readback, and reused the same source/document through its youtu.be alias. Commands, changed files, and limitations are in [phase2b.md](phase2b.md).

Work stops after Phase 2B. PDFs, other document adapters, embeddings, FAISS, RAG, LLMs, frontend, and idea synthesis remain out of scope and require separate authorization.

## Phase 3 — local LLM and knowledge extraction

Add Ollama provider, fake provider, structured extraction schemas, validation, and provenance persistence.

## Phase 4 — conventional RAG

Add chunking, FTS5, Sentence Transformers, FAISS, score normalization, and cited context assembly.

## Phase 5 — structured retrieval

Add concept/relationship retrieval and bounded multi-hop exploration.

## Phase 6 — hybrid synthesis

Combine strategies behind explicit configuration and store structured generated ideas with evidence.

## Phase 7 — approved folders

Implement the standalone read-only folder indexer, exclusions, change detection, removal, and security tests.

## Phase 8 — frontend

Build the Next.js dark-mode interface around working backend contracts.

## Phase 9 — evaluation and release hardening

Run benchmark corpora, citation/provenance checks, failure tests, documentation review, and local deployment demonstration.

Each phase ends with tests, documentation updates, and a verified summary. No later phase is implied to be implemented by this document.
