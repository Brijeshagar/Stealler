# Database Design

SQLite is the initial durable store. SQLAlchemy models should use UUID/string identifiers, UTC timestamps, foreign keys, and explicit status enums. SQLite foreign-key enforcement must be enabled for every connection.

## Implemented schema version 2

Phase 1 created `sources` and `documents`. Phase 2A adds `document_contents` and replaces inline document text with a foreign key to shared compressed content. The full table list below remains the target design. Initialization checks `PRAGMA user_version` and the table set, migrates recognized v1 databases, and refuses unrecognized databases. It does not audit arbitrary manual column/index edits.

### sources

| Column | Storage and rule |
| --- | --- |
| `id` | UUID string primary key |
| `source_type` | Checked string: website, youtube, pdf, txt, markdown |
| `original_url`, `canonical_url` | Original URL retained; canonical URL unique when present |
| `file_identity` | Unique opaque file/upload identifier when present; case-sensitive |
| `title` | Nullable text |
| `status` | Checked string: pending, processing, completed, failed, unsupported; indexed |
| `content_hash` | Nullable indexed SHA-256; latest successful content |
| `metadata` | Required JSON object |
| `extracted_at` | Latest successful caller-supplied extraction timestamp |
| `last_error_code`, `last_error_message`, `last_error_at` | Nullable together; latest failure retained after retry/success |
| `created_at`, `updated_at` | Required UTC timestamps; `(created_at, id)` listing index |

Each source has exactly one identity: a URL pair or a file identity. Registration normalizes HTTP(S) scheme/host/default ports/empty paths and removes fragments, preserving query order and path semantics. It rejects embedded credentials and malformed URLs; it neither fetches nor authorizes a URL. File identity comparison does not resolve paths, case-fold Windows filenames, or read files; the later authorized indexer supplies canonical identities.

Phase 2B adds a source-type-specific identity rule: valid YouTube watch/youtu.be/Shorts links register as `https://www.youtube.com/watch?v=VIDEO_ID`, ignoring playback/share parameters for identity only. The first original submitted URL remains unchanged. Existing pre-2B manually registered rows are not silently rewritten or merged. Schema version remains 2; no new migration, tables, or columns are needed.

### documents

| Column | Storage and rule |
| --- | --- |
| `id` | UUID string primary key |
| `source_id` | Indexed FK to sources; `ON DELETE CASCADE` |
| `version` | Positive integer; unique with source ID |
| `content_hash` | Indexed FK to document_contents; unique with source ID; deletion restricted |
| `title`, `language` | Nullable descriptive metadata |
| `mime_type` | Declared original media type; no content sniffing in this phase |
| `extractor_name`, `extractor_version` | Extractor identity/version; manual input defaults to `manual` |
| `metadata`, `locations` | JSON object and list of normalized location records |
| `is_active` | Checked boolean; partial unique index allows at most one active document per source |
| `extracted_at`, `created_at` | Required UTC timestamps |

The Python `Document.content` property and `DocumentRecord.content` still return text, now verified and decompressed from the shared record. No plaintext `content` column remains in `documents`.

Locations carry half-open character offsets into the normalized text, optional 1-based page numbers, and optional paired video timestamps in seconds. Pydantic validates bounds. Supplied locations remain supported; webpage extraction does not produce page, video, or chunk locations.

YouTube ingestion produces one location per ordered caption segment. Its character span includes a deterministic `[start=...s duration=...s]` prefix and the exact NFC/LF-normalized caption text. Full-precision float representations preserve the library's timings; the JSON location stores start and end seconds. Including timing in the compressed content makes retiming alone create a new version under the existing content-hash policy. Repeated words/segments and overlapping timestamps are retained. The `timestamped-transcript-v1` metadata marker identifies this representation; no raw caption JSON/XML is retained. Identical text **and timings** share one blob across videos, with separate provenance and location metadata. Plain words with different timings intentionally do not share a hash.

### document_contents

| Column | Storage and rule |
| --- | --- |
| `content_hash` | SHA-256 primary key of normalized UTF-8 bytes; globally unique |
| `compressed_content` | Required zlib-compressed BLOB |
| `compression_algorithm` | Checked string: zlib |
| `uncompressed_bytes` | Original UTF-8 byte length, not character count; positive |
| `created_at` | Required UTC timestamp |

`DocumentRecord` additionally exposes compression algorithm, original byte length, and compressed payload length. There is no duplicate raw HTML or uncompressed text record. Multiple source-specific documents reference the same content hash, while their metadata remains separate.

Compression operates after the existing NFC/LF text normalization. It does not remove whitespace, headings, paragraphs, code, or repeated article passages. `compress_text()` verifies an exact round trip; `decompress_text()` verifies the complete zlib stream, byte length, strict UTF-8, and SHA-256. Trailing/truncated streams, corrupt payloads, incorrect lengths/hashes, and unknown algorithms raise `ContentIntegrityError`. Storage accepts at most 64 MiB of text per blob; exceeding the limit fails rather than truncating. Webpage fetching has a smaller 5 MiB default limit.

### v1 to v2 migration

The migration runs within initialization's `BEGIN IMMEDIATE`. It checks the legacy document columns, compresses and verifies each original text, deduplicates blobs, rebuilds document rows without plaintext, and preserves all IDs, versions, active flags, timestamps, and provenance. Foreign keys are checked before version 2 is committed. A mismatched legacy hash or any rebuild failure rolls the entire schema/data change back to version 1.

`secure_delete` is enabled for SQLite deletion and migration. Existing file allocation may include free pages afterward; SQLite can reuse those pages, but the file is not automatically compacted with `VACUUM`. Payload savings do not imply equal filesystem-size savings. No extra database service or compression dependency is introduced.

Python values always have aware UTC timestamps. SQLite stores naive UTC through a dedicated SQLAlchemy type that restores timezone information on reads. Schema constraints enforce identities, status/type values, hash shape, required completion metadata, failure details, version/hash uniqueness, and foreign keys. The source service enforces transition rules and completion/document consistency; repositories are internal persistence helpers, not an alternate public API.

### Lifecycle and duplicate policy

| Current status | Allowed next status |
| --- | --- |
| pending | processing, unsupported |
| processing | completed (with document), failed, unsupported |
| completed | pending (explicit reprocessing) |
| failed | pending (explicit retry) |
| unsupported | pending (explicit retry) |

Repeated status assignments are rejected. Failed and unsupported require a nonblank error code/message. Retry and success retain the latest failure fields; these are historical diagnostics, not the current status. Old successful content remains active through reprocessing and failed attempts. If a process stops while processing, a caller can record a failure and requeue; no automatic recovery worker exists yet.

Text is normalized to Unicode NFC with LF line endings before SHA-256 hashing. Other whitespace is preserved. An identical hash within a source reuses its existing document and original extraction metadata; changed metadata alone does not create a new version. Reverting to older content reactivates that version. Source `extracted_at` records the latest successful attempt; document `extracted_at` records its original capture. Changed content gets the next version. Matching text from other sources is reported via `duplicate_source_ids`; origins keep their own document metadata and share one globally unique content blob.

Source deletion is a permanent, ID-scoped database operation that cascades to its document history, without touching original files. Only blobs referenced by those deleted documents and now unreferenced are removed in the same transaction. Shared blobs survive while another source/version references them. There is no individual document update/delete service. Future knowledge/idea evidence foreign keys must restrict or otherwise explicitly manage deletion to prevent silent provenance loss; those tables do not yet exist.

## Planned complete schema

- `sources`: submitted identity, type, canonical URL/file identity, title, status, content hash, metadata, timestamps, and error details.
- `documents`: normalized source content, title, language, extraction metadata, and version.
- `document_chunks`: document reference, ordinal, text, start/end offsets, page number, video timestamps, and token estimate.
- `knowledge_items`: extracted concepts/entities with type, normalized label, description, and confidence.
- `knowledge_evidence`: links knowledge items to source/document/chunk evidence spans and extraction run.
- `knowledge_relationships`: typed directed edges between knowledge items, confidence, and provenance.
- `embeddings_metadata`: chunk or knowledge-item target, embedding model, dimensions, vector index key, and status; vectors remain in FAISS initially.
- `conversations`: user conversation metadata and retrieval strategy.
- `messages`: conversation role, content, context metadata, and timestamps.
- `generation_sessions`: request scope, strategy, model, prompt/version metadata, and status.
- `generated_ideas`: structured idea fields, speculative label, assumptions, limitations, and generation session.
- `idea_evidence`: links ideas to supporting concepts, chunks, and sources with rationale.
- `indexed_folders`: approved canonical root, display name, policy, and active status.
- `indexed_files`: folder reference, canonical path, file identity, size/mtime/hash, source reference, and indexing status.

## Relationships and invariants

`source 1--* document 1--* document_chunk`. A source may have multiple document versions, but only one active version should be used by default. Evidence links are many-to-many and must retain the exact supporting location. `knowledge_relationships` links two knowledge items and may have multiple evidence rows. Conversations contain messages; generation sessions may be attached to conversations and own generated ideas. Indexed files point to their source record.

Canonical URL and content hash should be indexed for duplicate detection. Status/error fields must preserve the latest failure. Deleting a source must be an explicit, transactionally scoped operation; provenance should not silently disappear from generated records.

## Search and vector storage

SQLite FTS5 will index chunk text and selected titles. A retrieval repository will combine FTS results with FAISS scores without leaking index implementation details. `embeddings_metadata` makes later migration to pgvector possible.
