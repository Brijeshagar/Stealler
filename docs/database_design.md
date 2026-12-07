# Database Design

STEALLER uses **SQLite** as its single durable embedded database, managed with **SQLAlchemy 2**, UUID string IDs, timezone-aware UTC Python datetimes (`UTCDateTime`, stored naive UTC in SQLite), and explicit `BEGIN` / `BEGIN IMMEDIATE` transaction boundaries (`backend/app/db/database.py`).

Every SQLite connection runs:
- `PRAGMA foreign_keys = ON`
- `PRAGMA busy_timeout = 5000`
- `PRAGMA secure_delete = ON`

Current schema version: **`SCHEMA_VERSION = 5`** (`PRAGMA user_version = 5`), **8 tables** (`sources`, `documents`, `document_contents`, `conversations`, `conversation_messages`, `idea_feedback`, `idea_revisions`, `saved_ideas`).

## Entity-relationship overview

```mermaid
erDiagram
    sources ||--o{ documents : "has versions (CASCADE)"
    document_contents ||--o{ documents : "shared zlib blob (RESTRICT)"
    conversations ||--o{ conversation_messages : "contains (CASCADE)"
    conversations ||--o{ idea_feedback : "owns (CASCADE)"
    conversation_messages ||--o{ idea_feedback : "rated in (CASCADE)"
    conversations ||--o{ idea_revisions : "owns (CASCADE)"
    conversation_messages ||--o{ idea_revisions : "refined from (CASCADE)"
    conversations ||--o{ saved_ideas : "optional parent (SET NULL)"
    conversation_messages ||--o{ saved_ideas : "optional parent (SET NULL)"
    idea_revisions ||--o{ saved_ideas : "optional revision (SET NULL)"
```

---

## Tables, constraints, and indexes (schema v5)

### 1. `sources`
Stores registered source identities, current ingestion lifecycle status, and latest failure diagnostics (`backend/app/db/models.py`).
- **Columns:** `id` (PK `String(36)`), `source_type` (`website | youtube | pdf | txt | markdown`), `original_url`, `canonical_url` (unique), `file_identity` (unique), `title`, `status` (`pending | processing | completed | failed | unsupported`, indexed), `content_hash` (indexed SHA-256), `metadata` (JSON), `extracted_at` (UTC), `last_error_code`, `last_error_message`, `last_error_at` (UTC), `created_at` (UTC), `updated_at` (UTC).
- **Constraints & Indexes:**
  - `ck_source_identity`: Either `(original_url, canonical_url)` OR `file_identity` must be non-null (mutually exclusive).
  - `ck_source_hash`: Null or 64-char lowercase hex.
  - `ck_completed_metadata`: `status = 'completed'` requires non-null `content_hash` and `extracted_at`.
  - `ck_error_details` & `ck_failure_reason`: Error fields are all-null or all-non-null; `failed`/`unsupported` requires `last_error_code`.
  - `ix_sources_listing` on `(created_at, id)`.

### 2. `document_contents`
Content-addressable lossless `zlib`-compressed text blobs shared across identical documents (`ContentRepository`).
- **Columns:** `content_hash` (PK `String(64)`), `compressed_content` (`LargeBinary`), `compression_algorithm` (`String(16)`), `uncompressed_bytes` (`Integer`), `created_at` (UTC).
- **Constraints:** `ck_compression_algorithm` (`'zlib'`), `ck_uncompressed_bytes` (`> 0`), `ck_compressed_content` (`length > 0`), `ck_stored_content_hash` (64-char hex).
- Integrity verified before write (`compress_text()`) and on every read (`decompress_text()`): stream validity, uncompressed byte count, strict UTF-8, and SHA-256 match. Text blobs are capped at 64 MiB.

### 3. `documents`
Versioned immutable extraction records pointing to shared compressed content (`documents.content_hash -> document_contents.content_hash` with `ON DELETE RESTRICT`).
- **Columns:** `id` (PK), `source_id` (FK `sources.id` `ON DELETE CASCADE`, indexed), `version` (`>= 1`), `content_hash` (FK `document_contents.content_hash` `ON DELETE RESTRICT`, indexed), `title`, `language`, `mime_type`, `extractor_name`, `extractor_version`, `metadata` (JSON), `locations` (JSON), `is_active` (bool), `extracted_at`, `created_at`.
- **Constraints & Indexes:**
  - `uq_document_version(source_id, version)`, `uq_document_content(source_id, content_hash)`
  - `ck_document_version`, `ck_document_hash`
  - Partial unique index `uq_active_document(source_id) WHERE is_active = 1` enforcing at most one active document version per source.

### 4. `conversations` (v3)
- **Columns:** `id` (PK), `title` (`String(200)`), `mode` (`chat | ideas`), `created_at`, `updated_at`.
- **Constraints & Indexes:** `ck_conversation_title` (`length(trim(title)) BETWEEN 1 AND 200`), `ix_conversations_updated(updated_at, id)`, `ix_conversations_mode_updated(mode, updated_at, id)`.

### 5. `conversation_messages` (v3)
- **Columns:** `id` (PK), `conversation_id` (FK `conversations.id` `ON DELETE CASCADE`, indexed), `role` (`user | assistant`), `content` (`Text`), `created_at`, `completion_status` (`pending | completed | failed | cancelled`), `result_json` (JSON, nullable, serialized limit `MAX_STORED_RESULT_BYTES = 1_000_000`), `source_refs` (JSON, nullable).
- **Constraints & Indexes:** `ck_conversation_message_content_length` (`length(content) <= 6000`), `ix_conversation_messages_order(conversation_id, created_at, id)`.

### 6. `idea_feedback` (v4)
Stores user star ratings, tags, and written comments separately from AI evaluation scores.
- **Columns:** `id` (PK), `conversation_id` (FK `conversations.id` `ON DELETE CASCADE`), `message_id` (FK `conversation_messages.id` `ON DELETE CASCADE`), `idea_id` (`String(64)` — UUID for newly ranked ideas or `legacy-<sha256[:28]>` for pre-UUID original ideas or `idea_revisions.id` for refined ideas), `rating` (nullable int `1..5`), `tags` (JSON list), `comment` (nullable text), `created_at`, `updated_at`.
- **Constraints & Indexes:** `uq_idea_feedback_target(message_id, idea_id)`, `ck_idea_feedback_rating` (`rating BETWEEN 1 AND 5` or NULL), `ck_idea_feedback_comment_length` (`<= 2000` or NULL), `ix_idea_feedback_conversation(conversation_id, created_at, id)`.

### 7. `idea_revisions` (v5)
Stores individually refined idea generations preserving lineage and parent AI scores.
- **Columns:** `id` (PK), `conversation_id` (FK `ON DELETE CASCADE`), `parent_message_id` (FK `conversation_messages.id` `ON DELETE CASCADE`), `parent_idea_id` (`String(64)` indexed), `root_idea_id` (`String(64)` indexed), `revision_number` (`Integer >= 1`), `instruction` (nullable text `<= 2000`), `source_ids` (JSON `list[str] | None`), `feedback_snapshot_json` (JSON), `result_json` (JSON containing `RankedIdea`, `sources`, `retrieved_context`, weights, score scale, note, diagnostics), `created_at`.
- **Constraints & Indexes:** `uq_idea_revision_number(parent_message_id, root_idea_id, revision_number)`, `ck_idea_revision_number`, `ck_idea_revision_instruction_length`, `ix_idea_revisions_conversation_order(conversation_id, created_at, id)`.

### 8. `saved_ideas` (v5)
Stores user bookmarks for both original ideas and refined revisions with survival across parent deletion.
- **Columns:** `id` (PK), `conversation_id` (nullable FK `conversations.id` `ON DELETE SET NULL`), `message_id` (nullable FK `conversation_messages.id` `ON DELETE SET NULL`), `revision_id` (nullable FK `idea_revisions.id` `ON DELETE SET NULL`), `idea_id` (`String(64)` indexed), `idea_json` (JSON snapshot storing `ranked_idea`, `feedback_snapshot`, `sources`, `is_revision`, `revision_number`, `root_idea_id`, `parent_idea_id`, `conversation_title`), `created_at`.
- **Constraints & Indexes:** `uq_saved_idea_target(message_id, idea_id)`, `ix_saved_ideas_created(created_at, id)`.
- Because parent FKs use `ON DELETE SET NULL`, deleting an originating conversation or message sets `conversation_id` / `message_id` / `revision_id` to `NULL` rather than cascading deletion of bookmarks, leaving `idea_json` readable in **Saved Ideas** (`conversation_available = false`). While parent messages remain live, upserting/deleting feedback updates `idea_json["feedback_snapshot"]` synchronously.

---

## Schema migrations (v1 through v5)

`Database.initialize()` (`backend/app/db/database.py`, `migrations.py`) checks `PRAGMA user_version` and exact expected table sets inside a `BEGIN IMMEDIATE` write transaction:
- **Empty database (`version == 0`):** Creates all 8 schema v5 tables and sets `PRAGMA user_version = 5`.
- **v1 → v2 (`migrate_v1_to_v2`):** Compresses inline `documents.content` into `document_contents`, verifies hashes, rebuilds `documents` without plaintext `content`, preserves IDs/versions/metadata, runs `PRAGMA foreign_key_check`.
- **v2 → v3 (`migrate_v2_to_v3`):** Adds `conversations` and `conversation_messages`.
- **v3 → v4 (`migrate_v3_to_v4`):** Adds `idea_feedback`.
- **v4 → v5 (`migrate_v4_to_v5`):** Adds `idea_revisions` and `saved_ideas`.
- Chained upgrades (`v1→v5`, `v2→v5`, `v3→v5`, `v4→v5`) execute atomically inside the single initialization transaction; any unrecognized schema or integrity error rolls back completely and raises `SchemaVersionError` / `ContentIntegrityError`.

---

## Source lifecycle, conversations & snapshot rules

- **Source transitions (`SourceService`):** `pending -> processing | unsupported`, `processing -> completed (with NormalizedDocument) | failed | unsupported`, `completed | failed | unsupported -> pending`. Identical `content_hash` within a source reactivates its matching `Document` version; new content increments `version`. Deleting a source cascades its `documents` and removes orphaned `document_contents` blobs only when zero remaining documents reference that hash.
- **Conversation lifecycle (`ConversationService`):** User message and pending assistant turn commit before network/LLM execution; completed assistant results or failures commit afterward unless `cancel_pending()` flipped `completion_status` to `cancelled`. Startup executes `recover_incomplete()` to transition any orphaned `pending` assistant turns cleanly to `failed`.

---

## Backup, verification & semantic index rebuilding

### Online safe SQLite backup

Always back up SQLite using SQLite's online `.backup()` API (not raw file copy while the backend may hold transactions):

```powershell
Set-Location E:\Stealler
$ts = Get-Date -Format "yyyyMMdd-HHmmss"
New-Item -ItemType Directory -Force -Path "D:\Antigravity\backups\stealler-$ts" | Out-Null
.\.venv\Scripts\python.exe -c "import shutil, sqlite3; s=sqlite3.connect('E:/Stealler/data/stealler.db'); d=sqlite3.connect('D:/Antigravity/backups/stealler-$ts/stealler.db'); s.backup(d); d.close(); s.close(); shutil.copy2('E:/Stealler/data/stealler.semantic.npz', 'D:/Antigravity/backups/stealler-$ts/stealler.semantic.npz')"
```

### Integrity verification

```powershell
.\.venv\Scripts\python.exe -c "import sqlite3; c=sqlite3.connect('E:/Stealler/data/stealler.db'); print('integrity:', c.execute('PRAGMA integrity_check').fetchall()); c.execute('PRAGMA foreign_keys=ON'); print('fk:', c.execute('PRAGMA foreign_key_check').fetchall()); print('version:', c.execute('PRAGMA user_version').fetchone()[0])"
```

Verified result on `data/stealler.db`: `integrity_check = [('ok',)]`, `foreign_key_check = []`, `user_version = 5`.

### Rebuilding the semantic index cache & FTS5 postings

- `data/stealler.semantic.npz` is a derived FAISS vector + JSON chunk-manifest cache keyed by `fingerprint(knowledge_snapshot())`, embedding model identity, and chunking config.
- `KeywordRetriever` builds its contentless SQLite `FTS5` table (`chunks`) and `chunk_sources` lookup **in memory on each startup** directly from `knowledge_snapshot()`.
- To force a clean semantic index rebuild from canonical SQLite storage:
  1. Stop STEALLER (`.\stop-stealler.ps1`).
  2. Delete or rename `data\stealler.semantic.npz`.
  3. Restart STEALLER (`Start STEALLER.cmd`); `SemanticRetriever.prepare()` recomputes embeddings locally from `data\models` for all active `documents` (`is_active = 1`) and writes a fresh verified `.npz` cache matching the DB corpus fingerprint.
