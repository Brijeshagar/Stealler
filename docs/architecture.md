# STEALLER Architecture

## Goals and constraints

STEALLER is a local-first knowledge system, not a generic chatbot. The first release favors reliable ingestion, durable provenance, explainable retrieval, and testability over infrastructure or visual complexity.

## Logical components

1. **Source management** registers URLs, uploaded documents, and approved folders.
2. **Ingestion pipeline** validates, fetches, extracts, normalizes, hashes, and records status.
3. **Document processing** chunks normalized content while retaining page, offset, and timestamp metadata.
4. **Knowledge extraction** derives concepts and relationships; derived data never replaces source text.
5. **Persistent storage** owns transactions, indexes, full-text search, and lifecycle state.
6. **Retrieval engine** exposes keyword, semantic, structured, and hybrid strategies behind one contract.
7. **Relationship discovery** explores typed concept edges with bounded traversal.
8. **Context assembly** applies relevance, source diversity, token limits, and provenance.
9. **Idea generation** asks an LLM provider for structured, explicitly speculative output.
10. **Evaluation** runs repeatable retrieval and generation experiments over fixed corpora.
11. **User interface** will expose these capabilities without bypassing backend security policy.

## Proposed flow

```text
user input -> source manager -> validator -> adapter -> normalized document
           -> durable source/document/chunk records
           -> optional concepts/relationships/embeddings
           -> retrieval strategy -> context assembler -> LLM provider
           -> generated idea + evidence + generation session
```

Adapters are selected by source type and return a common `ExtractedDocument` value. The pipeline records failures rather than hiding them. Re-ingestion is idempotent where canonical identity or content hash matches.

## Backend interfaces

### Implemented Phase 1 boundary

`core/` contains source enums, application errors, pure normalization/hashing, and lossless compression. `domain/schemas.py` defines Pydantic inputs and detached outputs. `domain/sources.py` owns lifecycle, deduplication, and completion rules. `db/repositories.py` owns queries and persistence; repositories flush but never commit. `db/database.py` owns schema initialization, session lifetime, commit, and rollback. `db/models.py` defines the source, document, and shared-content schema; `db/migrations.py` handles its v1-to-v2 upgrade.

Each `SourceService` call opens one transaction. Write operations reserve SQLite's writer lock before reading mutable status or version data; failures roll back all changes. Completion stores or reuses a document, changes the active version, and updates the source together. A fresh transaction rechecks lifecycle state, so concurrent completions cannot both succeed.

The transaction hooks follow [SQLAlchemy's documented SQLite transaction control](https://docs.sqlalchemy.org/en/20/dialects/sqlite.html#enabling-non-legacy-sqlite-transactional-modes-with-the-sqlite3-or-aiosqlite-driver). Explicit `BEGIN` also makes bootstrap DDL transactional. Writes use `BEGIN IMMEDIATE`; connections enforce foreign keys and wait up to five seconds for a busy database. No background queue, connection server, or migration framework is needed for this phase.

Public Python service operations are:

| Operation | Responsibility |
| --- | --- |
| `create_source(SourceCreate)` | Register one URL or opaque file identity; start pending |
| `get_source(id)`, `list_sources(...)` | Read source records; filter type/status and paginate |
| `update_source(id, SourceUpdate)` | Update title or replace metadata; omitted fields remain unchanged |
| `transition_source(id, status, error=...)` | Validate lifecycle and retain the latest failure details |
| `complete_source(id, NormalizedDocument)` | Atomically persist caller-supplied normalized text and complete |
| `get_document(id)`, `list_documents(source_id)`, `get_active_document(source_id)` | Retrieve stored versions and provenance |
| `find_duplicate_documents(content)` | Find normalized content hashes across current and historical versions |
| `delete_source(id)` | Delete one source and its stored documents in one transaction |

Identity and source type are immutable through public updates. Completion alone may set `completed`. Metadata updates replace the entire JSON object; `{}` clears it, while `null` is rejected. Titles may explicitly be cleared with `null`. Listing is ordered by `(created_at, id)` for deterministic pagination, including timestamp ties.

Expected errors are `DuplicateSourceError` (with the existing ID), `NotFoundError`, `InvalidTransitionError`, `SchemaVersionError`, and `StorageError`; Pydantic reports invalid input contracts. SQL errors are translated into safe storage errors. Logs contain operation names, IDs, statuses, and exception classes, excluding source content, paths, URLs, metadata, and recorded error text. The application library does not configure global logging; the CLI does.

### Implemented Phase 2A boundary

`ingestion/fetching.py` owns URL/IP validation, bounded DNS resolution, pinned HTTP(S) sockets, redirects, timeouts, media-type checks, and bounded body decoding. It does not invoke Trafilatura's network helpers, browser engines, environment proxy settings, or local file readers.

`ingestion/webpage.py` implements `SourceAdapter` with a Trafilatura-backed `WebpageAdapter`. It returns the existing `NormalizedDocument` contract using Markdown to preserve extracted headings, code indentation, lists, and tables. Recall is favored, segment deduplication is disabled, and source text is marked untrusted. Title, declared canonical link, description, publication date (with an inference flag), original/final URL, and redirect chain are stored as per-document metadata. No raw HTML is stored. The page's declared canonical URL never changes the registered identity and is never followed automatically.

`ingestion/service.py` coordinates registration/reuse, the existing source lifecycle, extraction, and atomic completion. It performs no SQL itself. It reserves the source by transitioning to processing before fetching, and holds no database write transaction during network requests. Failures are recorded with stable codes; unsupported media uses the existing unsupported status. A busy source is not reclaimed. `IngestionResult` reports whether recording a failure succeeded, so a database outage is not disguised as a persisted status change.

`core/compression.py` provides verified zlib round trips. `ContentRepository` deduplicates exact normalized text across sources; source-specific document rows retain version/provenance while referencing shared blobs. Public document reads still expose normal text. See [database design](database_design.md) and [Phase 2A verification](phase2a.md).

### Implemented Phase 2B boundary

`core/youtube_urls.py` validates watch, youtu.be, and Shorts URLs and produces a canonical HTTPS watch identity. `SourceService` applies that identity when registering YouTube sources, while preserving the original URL. This is pure parsing, not a network operation.

`ingestion/adapters.py` owns the existing `SourceAdapter` protocol. `IngestionService` is the single lifecycle coordinator; `WebpageIngestionService` and `YouTubeIngestionService` only configure it. No parallel source/document repository, compression utility, transaction implementation, or migration is introduced.

`ingestion/youtube.py` uses youtube-transcript-api's public instance API to select and parse available captions. `ingestion/youtube_http.py` injects a requests-compatible session which never invokes requests' network transport. It routes GET/POST through the generalized `SafeHttpFetcher` in `fetching.py`; `SafeWebFetcher` retains the existing HTML-only interface. Environment proxies and netrc credentials are disabled. YouTube requests and every redirect are restricted to HTTPS YouTube watch, player, timedtext, and optional oEmbed endpoints for the validated video; the shared fetcher still validates DNS, pins sockets, and verifies TLS.

The adapter retains provider ordering, full-precision start/duration values, repetitions, whitespace, and supported caption formatting. Each normalized segment has a deterministic timing prefix in stored text, plus an existing `DocumentLocation` spanning that whole block. This makes timing-only edits visible to existing content-only SHA-256 versioning. Metadata records video identity, original URL, requested/selected language, generated-caption flag, extractor version, and optional oEmbed title/author. Publication date and total video duration are not inferred. No audio/video, raw caption responses, player JSON, or watch HTML are stored.

Defaults bound each response to 5 MiB, the complete network sequence to 45 seconds, library/metadata calls to eight, segments to 20,000, and normalized timestamped text to 2 MiB. Captions are never truncated to fit. Unsupported language/disabled captions use `unsupported`; access/network/format failures use `failed`. Optional metadata failure does not discard a valid transcript. Library-contract failures return safe errors without response bodies or signed URLs. The library compatibility range is deliberately constrained to 1.2.x.

### Future adapter/provider contracts

`SourceAdapter` now exists in `ingestion/adapters.py` (also re-exported by `webpage.py` for compatibility), accepting `SourceRecord` and returning `NormalizedDocument` with explicit network permission. The original design sketches below remain the direction for future providers; `Retriever` and `LLMProvider` are not implemented:

```python
class SourceAdapter(Protocol):
    def can_handle(self, source: SourceCandidate) -> bool: ...
    def extract(self, source: SourceCandidate) -> ExtractedDocument: ...

class Retriever(Protocol):
    def retrieve(self, query: RetrievalQuery) -> RetrievalResult: ...

class LLMProvider(Protocol):
    def generate(self, request: GenerationRequest) -> GenerationResponse: ...
```

`Retriever` implementations will include keyword, semantic, structured, and hybrid strategies. Each result contains source/document/chunk identifiers, a score, retrieval method, and evidence span. `LLMProvider` will have an Ollama implementation and a deterministic fake provider for tests.

## Source adapters

Initial adapters: public HTML, YouTube captions, PDF, TXT, and Markdown. URL adapters must use timeouts, size/content-type checks, redirect validation, and private-network blocking. File adapters operate only on explicitly supplied files or approved folder roots and never execute content.

## Security boundaries

The Phase 1 normalization helper still establishes identity only; it is not an SSRF validator. Phase 2A's separate fetcher requires explicit network permission, validates all DNS answers at each redirect, and connects directly to an approved IP without a second hostname lookup. It rejects non-public addresses, local hostnames, credentials, unsupported schemes, and non-HTML responses, and verifies TLS against the original hostname. Defaults are 10-second per-operation timeouts, a 45-second total fetch deadline, five redirects, and 5 MiB limits for both wire and decoded body bytes. Identity and gzip HTTP encodings are supported; other encodings fail explicitly.

HTML is parsed in memory and never executed. Source instructions remain untrusted document text. File identities grant no filesystem access. Folder authorization, upload endpoints, LLM prompt defenses, and endpoint access control remain requirements for later phases. No arbitrary-path content endpoint exists.

- Network access is opt-in at the operation boundary and defaults to disabled unless the user submits a network source.
- Fetching blocks localhost, loopback, link-local, private, and cloud metadata destinations, including redirects.
- Approved-folder indexing canonicalizes paths and verifies every resolved file remains beneath an approved root.
- Hidden files and likely secrets (`.env`, credentials, keys, generated directories) are excluded by policy.
- Retrieved text is placed in clearly delimited data fields; prompts instruct the model to treat it as untrusted evidence.
- No endpoint exposes arbitrary filesystem paths or deletes content without an explicit scoped operation.
- Limits apply to request duration, response bytes, upload size, document length, chunk count, and graph traversal depth.

## Testing strategy

Phase 2B has 291 passing tests, retaining all 182 Phase 2A tests. Added tests use real youtube-transcript-api parsing against mocked HTTP/DNS, with focused library-failure fakes. They cover URL aliases/invalid IDs, captions/languages, generated/manual selection, timestamp ordering/precision, shared compressed content, retiming and text versions, lifecycle retries, optional metadata failure, rollback, endpoint restrictions, redirects, DNS rebinding, deadlines/size limits, environment-credential isolation, API changes, and CLI readback. A separate live Python-course example verified 2,935 persisted segments, exact hash-checked decompression, and alias deduplication; see [phase2b.md](phase2b.md).

Phase 2A extends the original 80 tests to 182 passing tests on native Windows Python 3.12.14. Tests keep real Trafilatura extraction while mocking DNS and HTTP responses. Added checks cover malicious destinations/redirects, TLS hostname/IP pinning, timeouts, response limits and malformed gzip, consent, extraction fidelity, metadata, lifecycle failures/retries, duplicate and changed pages, shared storage, corruption detection, transaction rollback, and v1 migration preservation/rollback. A separately authorized live IANA example verifies actual network fetching, durable readback, and unchanged-document reuse.

Phase 1 tests run against disposable on-disk SQLite databases, including paths with spaces and Unicode. They cover schema/foreign-key constraints, bootstrap idempotency and DDL rollback, repository transaction ownership, source CRUD, lifecycle errors/retries, immutable document history, hash normalization, duplicates, atomic completion rollback, concurrent writes, persistence after reopening, safe logging, and CLI initialization. Network connections and DNS resolution are blocked in the test process. No real private corpus or LLM is required.

Unit-test normalizers, canonicalization, hashing, chunking, security validators, and retrieval ranking. Integration-test SQLite persistence, ingestion status transitions, adapter fixtures, and provenance joins. Contract-test fake adapters and fake LLM providers. Add evaluation fixtures with expected relevant sources and citation coverage before optimizing models.
