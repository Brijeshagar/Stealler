# Local FastAPI Reference

The FastAPI adapter (`app.api.main`) exposes STEALLER's synchronous intelligence, vault, conversation, feedback, refinement, and saved-ideas services strictly on IPv4 loopback (`127.0.0.1`). Every endpoint below is prefixed by `/api/v1`.

## Local-only configuration & startup

FastAPI binds strictly to `127.0.0.1` with no authentication or permissive CORS headers. Responses may contain stored context excerpts, provenance URLs, and conversation text; do not expose this server publicly without designing authentication and access control.

Install intelligence and API dependencies, configure environment variables, and start the backend:

```powershell
# Using installed entry point or uvicorn directly
$env:STEALLER_OLLAMA_MODEL = "qwen3:8b"
$env:STEALLER_OLLAMA_URL = "http://127.0.0.1:11434"
$env:STEALLER_OLLAMA_TIMEOUT = "180"
$env:STEALLER_OLLAMA_CONTEXT_TOKENS = "8192"
$env:STEALLER_OLLAMA_OUTPUT_TOKENS = "1800"
$env:STEALLER_ALLOW_MODEL_DOWNLOAD = "false"
$env:STEALLER_DB_PATH = ".\data\stealler.db"
$env:STEALLER_INDEX_PATH = ".\data\stealler.semantic.npz"
$env:STEALLER_MODEL_CACHE = ".\data\models"
$env:STEALLER_RETRIEVAL_MODE = "hybrid"
$env:STEALLER_API_PORT = "8000"
.\.venv\Scripts\python.exe -u -m uvicorn app.api.main:app --host 127.0.0.1 --port 8000
```

Supported environment settings (`backend/app/api/config.py`):
- **Ollama & generation:** `STEALLER_OLLAMA_MODEL` (required at lifespan startup), `STEALLER_OLLAMA_URL` (default `http://127.0.0.1:11434`), `STEALLER_OLLAMA_TIMEOUT` (default `120`; verified `180`), `STEALLER_OLLAMA_CONTEXT_TOKENS` (default `8192`), `STEALLER_OLLAMA_OUTPUT_TOKENS` (default `3000`; verified `1800`), `STEALLER_CONTEXT_CHARACTERS` (default `8000`).
- **Storage & embeddings:** `STEALLER_DB_PATH` (`data/stealler.db`), `STEALLER_INDEX_PATH` (optional path to `.npz` index cache; recommended `data/stealler.semantic.npz`), `STEALLER_MODEL_CACHE` (`data/models`), `STEALLER_EMBEDDING_MODEL` (`sentence-transformers/all-MiniLM-L6-v2`), `STEALLER_EMBEDDING_REVISION`, `STEALLER_ALLOW_MODEL_DOWNLOAD` (`false`).
- **Retrieval & network:** `STEALLER_RETRIEVAL_MODE` (`hybrid`, `semantic`, or `keyword`), `STEALLER_RRF_SEMANTIC_WEIGHT` (`1`), `STEALLER_RRF_KEYWORD_WEIGHT` (`1`), `STEALLER_RRF_CONSTANT` (`60`), `STEALLER_API_PORT` (`8000`).

---

## `source_ids` semantics

`source_ids` controls retrieval scope identically across semantic FAISS filtering and contentless SQLite FTS5 filtering before `top_k` selection and RRF fusion:

| Endpoint | `source_ids` omitted | `source_ids: null` | `source_ids: []` | `source_ids: ["id1", ...]` |
| --- | --- | --- | --- | --- |
| `POST /api/v1/answer` | Search entire active library (`None`) | Search entire active library (`None`) | **No sources selected**; returns `insufficient_evidence` with 0 retrieved chunks (no LLM call; never falls back to full library) | Restrict retrieval strictly to active sources in list; unknown/deleted IDs return empty context without failing open |
| `POST /api/v1/ideas/rank` | Search entire active library (`None`) | Search entire active library (`None`) | **No sources selected**; returns `insufficient_evidence` with 0 ranked ideas | Restrict retrieval strictly to listed sources |
| `POST /api/v1/conversations/{cid}/messages/{mid}/ideas/{iid}/refine` | **Inherit parent** idea/revision `source_ids` (or full library if parent had none) | Explicitly expand scope to **entire active library** | **No sources selected**; returns `insufficient_evidence` (`limitation` recorded; no LLM call) | Explicitly restrict refinement retrieval and citations to listed sources |

Validation rules (`normalize_source_ids`): up to `200` items; each string trimmed to `1..64` non-whitespace characters; duplicates deduplicated preserving order. Blank items or lengths `>64` return HTTP `422`.

---

## Health & Core Intelligence Endpoints

### `GET /api/v1/health`
- **Response (`200 OK`):** `{"status": "ok"}`. Indicates FastAPI initialized SQLite and the retrieval indexes; does **not** probe Ollama. Returns HTTP `503` (`code: "not_ready"`) if startup failed.

### `POST /api/v1/answer`
Runs grounded question answering (optionally persisted to a conversation).
- **Request (`ConversationAwareQuery`):**
  - `text` *(required, `1..6000` chars, nonblank)*
  - `top_k` *(optional int `1..50`, default `5`)*
  - `min_score` *(optional float `-1..1`, default `0.25`)*
  - `source_ids` *(optional `list[str] | null`)*
  - `conversation_id` *(optional string `1..36`)*
  - `original_message` *(optional string `1..6000`; requires `conversation_id`)*
- **Response (`AnswerResult`, `200 OK`):** Includes `success`, `status` (`answered | insufficient_evidence | failed`), `question`, `answer`, optional `conversation_title`, `interpretation`, `sources` (exact `evidence_id`, `source_id`, `document_id`, `chunk_id`, `quote`, `locations`, `timestamp_url`), `retrieved_context`, `uncertainty`, `source_ids`, `warnings`, `error_code`, `diagnostics`.
- **Failure codes (`502` / `503`):** Returns `AnswerResult` with `status: "failed"` (`503` for `llm_unavailable`, `llm_model_missing`, `embedding_unavailable`, `embedding_model_missing`, `llm_not_configured`, `runtime_busy`; `502` for provider/citation/malformed output errors).

Example request:
```json
{
  "text": "Why are example.com and example.org reserved?",
  "top_k": 5,
  "min_score": 0.25,
  "source_ids": ["9bf39fa6-9217-42b0-9e08-2fb35584a120"],
  "conversation_id": "69dfc77d-99eb-4ce9-a5ee-2be75b6ad6c7",
  "original_message": "Why are example.com and example.org reserved?"
}
```

### `POST /api/v1/ideas/rank`
Runs grounded retrieval → idea generation → 1–5 evaluation → deterministic weighted ranking.
- **Request (`RankIdeasRequest`):** All `ConversationAwareQuery` fields plus optional `weights`: `{"novelty": 1, "feasibility": 1, "value_impact": 1}` (positive finite values).
- **Response (`IdeaRankingResult`, `200 OK`):** Includes `success`, `status` (`ranked | insufficient_evidence | failed`), `question`, optional `conversation_title`, `score_scale`, `weights`, `decision_support_note`, `ranked_ideas` (each carrying UUID `idea_id`, `rank`, `aggregate_score`, `idea`, `novelty`, `feasibility`, `value_impact`), `tradeoffs`, `sources`, `retrieved_context`, `interpretation`, `limitation`, `source_ids`, `warnings`, `diagnostics`.

Example request:
```json
{
  "text": "Generate three remote-team wellness ideas from our indexed notes.",
  "top_k": 5,
  "source_ids": null,
  "weights": {"novelty": 1, "feasibility": 2, "value_impact": 1}
}
```

---

## Ingestion & Knowledge Vault Endpoints

Full ingestion details appear in [source_ingestion_api.md](source_ingestion_api.md) and Vault query parameters appear in [knowledge_vault_api.md](knowledge_vault_api.md):

- `POST /api/v1/sources/webpage` (`{"url": "https://..."}`) → `IndexedIngestionResult` (`200`, `400`, `422`, `502`, `503`).
- `POST /api/v1/sources/youtube` (`{"url": "https://www.youtube.com/watch?v=..."}`) → `IndexedIngestionResult` (`200`, `400`, `422`, `502`, `503`).
- `GET /api/v1/sources` (`page`, `page_size`, `source_type`, `status`, `search`, `sort_by`, `sort_order`) → `Page[VaultSourceSummary]`.
- `GET /api/v1/sources/{source_id}` → `VaultSourceDetails`.
- `GET /api/v1/sources/{source_id}/documents` (`page`, `page_size`) → `Page[DocumentVersion]`.
- `GET /api/v1/sources/{source_id}/documents/{document_id}/preview` (`offset`, `limit` max `4000`) → `ContentPreview`.
- `GET /api/v1/sources/{source_id}/chunks` (`document_id`, `page`, `page_size`) → `Page[IndexedChunk]`.
- `PATCH /api/v1/sources/{source_id}` (`SourceUpdate`: optional `title`, `metadata`) → `SourceUpdateResult`.
- `DELETE /api/v1/sources/{source_id}` → `SourceDeletion` (cascades documents, cleans unreferenced `document_contents` blobs, rebuilds index).

---

## Persistent Conversations Endpoints

- `POST /api/v1/conversations` → `201 Created` (`ConversationSummary`)
  - Body (`ConversationCreate`): `{"mode": "chat" | "ideas", "title": null | "..."}` (trimmed `1..200` chars or `null`).
- `GET /api/v1/conversations` → `200 OK` paginated summaries (`page`, `page_size`, optional `mode`, optional `search` substring `1..200` chars matching `title`).
- `GET /api/v1/conversations/{conversation_id}` → `200 OK` (`ConversationDetail`, query `message_page`, `page_size`):
  - Returns `ConversationSummary` metadata plus `messages` (`ConversationMessageRecord`), `idea_feedback` (`list[IdeaFeedbackRecord]`), `idea_revisions` (`list[IdeaRevisionRecord]`), `saved_ideas` (`list[SavedIdeaRecord]`), and pagination fields (`message_page`, `message_page_size`, `total_messages`, `has_older_messages`).
- `PATCH /api/v1/conversations/{conversation_id}` (`ConversationUpdate`: optional `title`, `mode`) → `200 OK` (`409` if attempting to change `mode` after messages exist). Concurrent manual renames advance `updated_at` monotonically and are protected against overwriting by turn-1 auto-naming.
- `DELETE /api/v1/conversations/{conversation_id}` → `204 No Content` (`409` `conversation_busy` if an active request/refinement or `pending` message exists; otherwise cascades messages, feedback, and revisions while preserving Library sources/documents and setting `saved_ideas` parent FKs to `NULL` so bookmarks retain their snapshot).
- `POST /api/v1/conversations/{conversation_id}/cancel` → `200 OK` `{"cancelled": bool}` (does not acquire the blocking LLM lock so stop requests register immediately while Ollama runs).

> **Concurrency boundary:** Heavy retrieval/generation/refinement/index/Vault/bookmark mutations acquire `_operation_lock` (`503 runtime_busy`). Independent conversation listing/reading/creation/renaming/deletion and `GET /api/v1/saved-ideas` bypass `_operation_lock` via isolated SQLite sessions so browsing and renaming stay responsive during Ollama execution.

---

## Idea Feedback Endpoints

- `PUT /api/v1/conversations/{conversation_id}/messages/{message_id}/ideas/{idea_id}/feedback` → `200 OK` (`IdeaFeedbackRecord`)
  - Upserts one feedback record per `(message_id, idea_id)` covering both original/legacy ranked ideas and refined revision `idea_id`s.
  - **Request (`IdeaFeedbackUpsert`):**
    - `rating`: optional strict integer `1..5` or `null`
    - `tags`: optional list (`max 6`, deduplicated) from exact allowed values: `"Too expensive"`, `"Too complex"`, `"Needs originality"`, `"Needs detail"`, `"Not relevant"`, `"Good potential"`
    - `comment`: optional string (trimmed, `max 2000` chars)
    - At least one of `rating`, `tags`, or `comment` must be non-empty (`422` otherwise).
  - **Errors:** `404` if conversation/message/idea missing; `409` if target assistant message is `pending`/`failed`/`cancelled`. Also synchronizes `feedback_snapshot` on any matching bookmark in `saved_ideas`.
- `DELETE /api/v1/conversations/{conversation_id}/messages/{message_id}/ideas/{idea_id}/feedback` → `204 No Content`
  - Deletes persisted feedback (`404` if absent) and clears matching `feedback_snapshot` in `saved_ideas`.

Example request:
```json
{
  "rating": 5,
  "tags": ["Good potential", "Needs detail"],
  "comment": "Strong core workflow; break onboarding down into 5-minute steps."
}
```

---

## Idea Refinement Endpoint

- `POST /api/v1/conversations/{conversation_id}/messages/{message_id}/ideas/{idea_id}/refine` → `200 OK` (`IdeaRefinementResult`, or `502` / `503` on provider/validation failure)
  - Targets either an original/legacy ranked idea inside `message_id` or an existing `IdeaRevision` (`idea_id = revision.id`) for iterative multi-step refinement.
  - **Request (`IdeaRefinementRequest`):**
    - `instruction` *(optional string `max 2000` chars)*
    - `source_ids` *(optional `list[str] | null`; see `source_ids` table above for omit vs `null` vs `[]` vs `[...]`)*
  - **Response (`IdeaRefinementResult`):** Includes `success`, `status` (`refined | insufficient_evidence | failed`), `revision` (`IdeaRevisionRecord` with `revision_number`, `parent_idea_id`, `root_idea_id`, `feedback_snapshot`, evaluated `ranked_idea`, validated `sources`, `retrieved_context`, `diagnostics`), `source_ids`, `limitation`, `warnings`, `error_code`.
  - **Errors:** `404` if conversation/message/idea missing; `409` if parent turn is incomplete; `503` if Ollama unconfigured or runtime busy.

Example request:
```json
{
  "instruction": "Adapt for solo desk breaks requiring zero equipment.",
  "source_ids": ["9bf39fa6-9217-42b0-9e08-2fb35584a120"]
}
```

---

## Saved Ideas (Bookmarks) Endpoints

- `POST /api/v1/saved-ideas` → `201 Created` (`SavedIdeaRecord`)
  - **Request (`SavedIdeaCreate`):** `{"conversation_id": "...", "message_id": "...", "idea_id": "..."}`
  - Bookmarks either an original/legacy idea or a refined revision. Stores authoritative `idea_json` snapshot (`ranked_idea`, `feedback_snapshot`, `sources`, provenance fields).
  - **Errors:** `404` if target conversation/message/idea does not exist; `409` on duplicate bookmark (`(message_id, idea_id)`) or non-completed parent message.
- `GET /api/v1/saved-ideas` → `200 OK` (`Page[SavedIdeaRecord]`)
  - Query parameters: `page` (`>=1`), `page_size` (`1..100`, default `20`), `search` (`1..200` substring across title/description/rationale/feedback/conversation title), `sort_by` (`saved_at | score | rating`, default `saved_at`), `sort_order` (`asc | desc`, default `desc`).
  - Returns `conversation_available: true|false` so orphaned bookmarks indicate `"Original chat deleted"` safely.
- `DELETE /api/v1/saved-ideas/{saved_idea_id}` → `204 No Content`
  - Removes only the bookmark (`404` if missing). Never deletes originating ranked ideas, revisions, or feedback.

---

## Error conventions & tests

- **Validation errors:** Schema/query constraint violations return FastAPI `422` `{"detail": [...]}`.
- **Domain & storage errors (`handle_service_error` in `app/api/main.py`):**
  - `NotFoundError` → `404` `{"code": "not_found", "message": "The local service could not complete the request."}`
  - `ConflictError` → `409` `{"code": ..., "message": ...}`
  - `StorageError`, `SchemaVersionError`, `runtime_busy`, provider unavailable codes → `503`
  - Other `SteallerError` → `502`
- **Automated verification:**

```powershell
.\.venv\Scripts\python.exe -m pytest backend\tests\test_api.py --basetemp="E:\Stealler\.pytest-tmp" -q
.\.venv\Scripts\python.exe -m pytest --basetemp="E:\Stealler\.pytest-tmp" -ra
```

Follow-up benchmark and live check scripts in the repository:
- `.\.venv\Scripts\python.exe -m app.retrieval.followup_benchmark` (with `PYTHONPATH=backend` or from `backend/`)
- `.\.venv\Scripts\python.exe backend\scripts\live_conversation_check.py` (with `STEALLER_OLLAMA_MODEL=qwen3:8b`, live Ollama + populated DB)
