# STEALLER Requirements

## Phase 0 acceptance criteria

- Architecture and module boundaries are documented.
- Core entities and relationships are defined.
- Source, retrieval, and LLM interfaces are provider-independent.
- Local-first and folder/network security boundaries are explicit.
- A phased roadmap and reproducible experiment plan exist.

## Functional requirements

The system will register URLs and files; ingest HTML, YouTube captions, PDF, TXT, and Markdown; persist normalized documents; support keyword and semantic retrieval; extract concepts and typed relationships; assemble cited context; and generate stored, provenance-linked ideas. It will later support approved folder indexing, conversations, source selection, domain filters, and retrieval strategy comparison.

## Non-functional requirements

Local operation must work without a paid AI API. Processing is observable through durable statuses and errors. Operations are idempotent where practical. Components are independently testable, beginner-readable, and replaceable. Source claims, derived knowledge, and speculative ideas remain distinct.

## Phase 1 implementation and acceptance

- SQLite schema version 1 implements sources and documents with UUID IDs, UTC timestamps, foreign keys, indexes, and constraints.
- Separate repositories and a source service implement registration, reading, filtering/listing, updates, and scoped database deletion.
- The lifecycle supports pending, processing, completed, failed, and unsupported; invalid transitions fail without partial updates.
- Completion requires normalized content and atomically stores its document/version and source status.
- Normalized metadata supports language, MIME type, extractor/version, extraction timestamp, JSON metadata, and supplied page/video/character locations.
- Canonical identity avoids repeated registration; SHA-256 detects repeated normalized content while preserving distinct source origins.
- Exceptions roll back the unit of work; latest failure details survive retries and later success.
- The Windows package installs with SQLAlchemy and Pydantic, plus pytest for testing. Eighty tests passed on native Windows Python 3.12.14.

Phase 1 exposes a Python service API and database initialization CLI. It does not expose HTTP endpoints or read/extract source files. The remaining planned schema entities and search indexes are introduced in their relevant phases.

## Phase 2A implementation and acceptance

- Accept one public HTTP(S) webpage with explicit network consent, through Python or `stealler-web ingest`.
- Validate DNS/IP destinations and redirects; pin connections to public addresses; verify HTTPS certificates; bound request duration and wire/decoded bytes.
- Use Trafilatura to extract readable article text and available metadata. Preserve original identity, final URL, redirects, and declared canonical URL separately.
- Reuse existing source lifecycle, normalization, hashing, repositories, and document versions. Return a structured success/failure result and retain durable errors.
- Store exact normalized UTF-8 text as zlib, with original byte length and SHA-256; verify compression round trips and every decompression.
- Deduplicate shared content across sources without merging provenance. Keep raw HTML out of persistent storage. Keep all extracted text rather than replacing it with summaries or keywords.
- Migrate v1 data transactionally; shared-content references, versions, statuses, and deletion remain consistent on failure.
- Verification: 182 tests pass, plus a successful real IANA ingestion/readback/re-ingestion. Text payload measured 870 bytes before and 463 bytes after compression.

This milestone does not implement YouTube, PDF/document adapters, JavaScript execution, local folder access, embeddings, FAISS, LLMs, frontend, or idea generation. Publication dates are website-supplied or heuristically inferred and are not verified facts. Extraction is heuristic; storage is lossless with respect to the resulting normalized text.

## Phase 2B implementation and acceptance

- Accept strictly validated YouTube watch, youtu.be, and Shorts URLs; preserve the original URL while deduplicating by video ID.
- Retrieve available manual or generated captions using youtube-transcript-api, with explicit ordered language preferences and no automatic translation.
- Preserve segment order, normalized caption text, start/duration precision, and mapped character/timestamp locations. Timing-only changes participate in existing content versioning.
- Retrieve reliable title/author metadata through optional oEmbed; do not invent publication dates or total video duration.
- Reuse the shared ingestion coordinator, protected network transport, lifecycle, existing schema 2, repositories, SHA-256, verified zlib, and transactional completion.
- Restrict all requests/redirects to supported HTTPS YouTube endpoints for the requested video; enforce public DNS/IP policy, TLS verification, timeouts, response/segment/text limits, and no environment credentials/proxies.
- Return durable structured errors for missing/disabled/unsupported-language transcripts, empty data, malformed responses, and access/network failures. Never save truncated transcripts as successful documents.
- Store no media, raw caption payloads, watch HTML, player JSON, or summaries. Transcript content remains untrusted.
- Verification: 291 tests pass, dependencies are consistent, and a real 2,935-segment transcript round-tripped with a 75.17% text-payload reduction and successful alias deduplication.

This milestone stops after captions. No PDFs, embeddings, FAISS, RAG, LLMs, frontend, or idea synthesis are implemented. Detailed limitations and commands are in [phase2b.md](phase2b.md).

## Explicit exclusions from Phase 0

No frontend, network fetcher, transcript extractor, PDF parser, embeddings, vector index, Ollama integration, graph traversal implementation, or idea-generation endpoint is claimed as implemented.
