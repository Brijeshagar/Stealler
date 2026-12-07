# STEALLER Architecture

## Goals and design principles

STEALLER is a local-first knowledge workspace built around strict grounding, transparent decision support, and explicit module boundaries:

- **Canonical provenance:** Original extracted text lives deduplicated and zlib-compressed in SQLite; derived chunks, FAISS vectors, and FTS5 postings never become the primary store or invent content.
- **Untrusted source & history isolation:** Source passages and conversation history are serialized as delimited JSON data fields; only verified spans from retrieved Vault chunks are valid citations.
- **Authoritative backend contracts:** Retrieval, citation substring verification, 1–5 evaluation, weighted deterministic ranking, conversation persistence, feedback, refinement, and bookmarks are owned by the Python backend—never duplicated in browser JavaScript.
- **Single-user loopback security:** FastAPI binds strictly to `127.0.0.1`; Vite enforces host/origin checks and an exact method + path allowlist.

## System architecture

See also the standalone [STEALLER Workspace Diagram (SVG)](architecture-diagram.svg).

```mermaid
flowchart TD
    User["User Browser<br/>http://127.0.0.1:5173"] -->|Same-origin /api/v1/*| Vite["Vite Dev/Preview Server<br/>Local-Origin + Allowlist Proxy"]
    Vite -->|http://127.0.0.1:8000| API["FastAPI App (app.api.main)<br/>Thin Routes + Scoped Operation Lock"]

    API --> Runtime["IntelligenceRuntime (retrieval/runtime.py)"]

    Runtime --> Ingestion["Webpage & YouTube Adapters<br/>SSRF DNS/IP Pinning + SafeHttpFetcher"]
    Ingestion --> SourceSvc["SourceService (domain/sources.py)<br/>SHA-256 + zlib + Lifecycle"]

    Runtime --> ConvSvc["ConversationService (domain/conversations.py)<br/>Chats, Feedback, Revisions, Bookmarks"]
    Runtime --> VaultSvc["KnowledgeVaultService (vault/service.py)"]

    SourceSvc --> DB[("SQLite Database (schema v5)<br/>data/stealler.db")]
    ConvSvc --> DB
    VaultSvc --> DB

    Runtime --> Hybrid["HybridRetriever (retrieval/hybrid.py)"]
    Hybrid --> Semantic["SemanticRetriever<br/>SentenceTransformers + FAISS + .npz Cache"]
    Hybrid --> Keyword["KeywordRetriever<br/>Contentless SQLite FTS5 + chunk_sources"]
    Semantic --> SourceSvc
    Keyword --> SourceSvc

    Runtime --> Answer["AnswerService (retrieval/answering.py)"]
    Runtime --> Ideas["IdeaRankingPipeline (retrieval/ranking.py)"]
    Runtime --> Refine["IdeaRefinementService (retrieval/refinement.py)"]

    Answer --> Ollama["Local Ollama Runtime<br/>http://127.0.0.1:11434 (qwen3:8b)"]
    Ideas --> Ollama
    Refine --> Ollama
```

## Frontend and backend separation

### Frontend (`frontend/src/`)

- Modular vanilla JavaScript + CSS built cleanly with Vite (no external UI framework or CDN dependencies):
  - `main.js`: Top-level view routing (`workspace`, `vault`, `saved-ideas`), mode switching (`chat`, `ideas`), request lifecycle with active-view isolation across conversation switches, elapsed timer updates, sidebar `Show older` pagination, inline rename sync, and conversation resumption.
  - `conversation-ui.js`: Shared three-dot (`⋮`) action menus, accessible inline rename inputs (`Enter` save / `Escape` cancel), and in-app delete confirmation dialogs.
  - `api.js`: Strictly validated HTTP client wrapping `/api/v1/*`, timeouts, abort handling, and safe error translation (including `409 conversation_busy` and searchable conversation listing).
  - `render.js`: Safe escaped Markdown subset (`paragraphs`, `headings`, bullet and grouped ordered `<ol>` lists, `bold`, `inline/fenced code`, individually clickable `[E#]` citation buttons), exact preserved source blockquotes, and `Idea Studio` card rendering.
  - `source-picker.js`: Collapsible composer source picker (`Use entire library` default, searchable checkboxes, removable source chips, empty-selection guard, and drag-and-drop / My Library **Use in Idea Studio** wiring).
  - `feedback.js`: Inline 1–5 star selector, 6 bounded feedback tags, 2,000-character comment editor, save/clear state.
  - `refinement.js`: **Improve idea** composer, instruction input, source-scope selection, revision tabs (`v1`, `v2`, ...), side-by-side Original vs Revision comparison, and bookmark toggle integration.
  - `saved-ideas.js`: **Saved Ideas** view (`data-view="saved-ideas"`), search, sort (`saved_at`, `score`, `rating`), orphaned indicator (`Original chat deleted`), jump-back navigation, and bookmark removal.
  - `vault.js` & `history.js`: **My Library** table/inspector and searchable, paginated **Conversation History** drawer with `Active` indicator, three-dot action menus, and cross-view rename/delete sync.
- **Security boundary (`frontend/vite.config.js`):** Rejects non-local `Host` or foreign `Origin` headers (`403`) and rejects any `/api/*` request outside `API_ROUTE_RULES` (`404`), preventing open SSRF or accidental proxying to Ollama/local files.

### Backend (`backend/app/`)

`IntelligenceRuntime` composes long-lived singletons during FastAPI `lifespan` startup (`app/api/main.py`) and recovers interrupted `pending` conversation messages left behind by prior crashes. Heavy retrieval, index, Vault, feedback, refinement, bookmark, and generation mutations acquire an in-process nonblocking operation lock (`_operation_lock`, failing fast with `runtime_busy`). Independent read-only SQLite queries (`list_conversations`, `get_conversation`, `list_saved_ideas`) and short conversation metadata operations (`create_conversation`, `update_conversation`, `delete_conversation`) bypass `_operation_lock` using isolated sessions so users can browse, search, switch, and rename conversations while Ollama runs. An `_activity_lock` + `_active_conversations` tracker alongside pending-message checks ensures deleting a currently active or `pending` conversation fails cleanly with `ConflictError(code="conversation_busy")`. Automatic 3–7 word conversation naming (`domain/conversation_naming.py`) reuses existing `QueryInterpretation` output plus deterministic fallbacks on turn 1 only and checks `(expected_title, expected_updated_at)` guards so concurrent manual `PATCH` renames are never overwritten. Route handlers use synchronous `def` functions so FastAPI executes blocking SQLite/FAISS/Ollama work cleanly in its worker pool without stalling the event loop.

## Hybrid retrieval & source-scoped filtering

```mermaid
flowchart LR
    Query["RetrievalQuery(text, top_k, min_score, source_ids)"] --> Check{"source_ids?"}
    Check -->|"[]" (empty explicit list)| Empty["Return empty chunks immediately<br/>(Never fallback to full library)"]
    Check -->|"None or non-empty list"| FanOut["Parallel Logical Retrieval<br/>(Single Corpus Fingerprint Check)"]
    FanOut --> FAISS["SemanticRetriever<br/>Pre-filter allowed_indices before FAISS top_k"]
    FanOut --> FTS["KeywordRetriever<br/>JOIN chunk_sources BEFORE ORDER BY LIMIT"]
    FAISS --> StampCheck{"Corpus fingerprints match?"}
    FTS --> StampCheck
    StampCheck -->|"Yes"| RRF["Reciprocal Rank Fusion<br/>weight / (rrf_constant + rank)<br/>Tie break: chunk_id ascending"]
    StampCheck -->|"No"| Stale["Raise IntelligenceError(index_stale)"]
```

- **`source_ids` enforcement before ranking:**
  - `None`: Searches the entire active corpus.
  - `[]`: Returns empty context immediately (`insufficient_evidence`) without hitting vector search or LLM generation; **never** falls back to the entire library.
  - Non-empty `[id, ...]`:
    - **Semantic (`semantic.py`):** Maps allowed `source_ids` to chunk indices `allowed_indices`, checks early for empty intersection, and passes `allowed_indices` into `vector_index.search(..., allowed_indices=allowed_indices)` so excluded sources cannot consume `top_k` slots or survive into results.
    - **Keyword (`keyword.py`):** Maintains an in-memory `chunk_sources(rowid, source_id)` table alongside the contentless `chunks` FTS5 table (`content=''`) and joins `WHERE chunks MATCH ? AND chunk_sources.source_id IN (...)` before `ORDER BY rank_score ASC LIMIT ?`.
- **Tokenization (`fts_query`):** Splits on Unicode non-word/underscore boundaries (`r"[^\W_]+"`), deduplicates tokens preserving order, and combines terms with `OR` over double-quoted escaped tokens.
- **Stale detection:** `SemanticRetriever` and `KeywordRetriever` both compute `fingerprint(knowledge_snapshot())`. Any mismatch fails closed (`index_stale`) rather than serving stale passages.

## Grounded Chat & Idea Studio pipelines

### Grounded Chat (`retrieval/answering.py`, `retrieval/conversation_intent.py`)

1. `resolve_conversation_query()` extracts `interaction_kind`, optional `clarifying_question`, intent, topic, entities, user constraints (location, platform, audience, counts), resolved/ambiguous references, and standalone query—checking literal history grounding when prior context exists (**prior turns are never forwarded as factual evidence**).
2. `maybe_conversational_reply()` handles greetings, capability questions, offer-to-share messages, and concise clarifications using only the single understanding pass without unnecessary retrieval or fabricated citations.
3. For knowledge and personalized creative requests, `HybridRetriever.retrieve()` returns bounded chunks fitting within `STEALLER_CONTEXT_CHARACTERS` (default `8000`). Empty context returns `status="insufficient_evidence"` without calling generation.
4. Prompt builder `answer_request()` (`grounded-qa-v4`) passes numbered `evidence_id` passages (`E1`, `E2`, ...) and pre-extracted substring `quote_options` (`E1Q1`, ...), instructing multi-source synthesis and practical application tailored to user constraints while distinguishing cited principles from suggested applications.
5. `parse_answer_draft()` and `AnswerService.ask()` verify every citation ID exists and its `quote` is an exact substring of the corresponding chunk (`chunk.text`), resolving character offsets and YouTube timestamps deterministically.

### Idea Studio: generation, evaluation & deterministic ranking (`ideas.py`, `evaluation.py`, `ranking.py`)

1. **Generation:** Produces 1–5 (targeting 3) distinct, practical, grounded candidate ideas (`approach`, `title`, `description`, `rationale`, `supporting_evidence`), rejecting invalid citations first and gracefully deduplicating overlapping candidates into distinct options (keeping at least 1 valid representative with friendly warnings when fewer than 3 remain).
2. **Evaluation:** Evaluates each kept idea concisely (`1–2` brief sentences and `1–2` strongest evidence citations per dimension) on integer scales `1–5` for `novelty` (UI: *Originality*), `feasibility` (UI: *Ease of implementation*), and `value_impact` (UI: *Potential impact*) so evaluation stays within the 1,800-token output budget.
3. **Deterministic ranking:** Computes `aggregate_score` as the weighted arithmetic mean (`RankingWeights` normalized weights, defaulting to equal `1/3` weights), preserves exact ties in rank (`#1`, `#2`, `#2`), and derives score-supported `tradeoffs` algorithmically from opposing score directions or balanced-vs-specialized spreads. **The LLM never computes aggregate scores or rank order.**

### Feedback, refinement & saved ideas (`conversations.py`, `refinement.py`)

1. **Idea identity:** Newly ranked ideas receive UUID identifiers; pre-v4 legacy ideas receive deterministic IDs derived from `(message_id, original_index)` (`legacy-<sha256[:28]>`). Refined revisions use their `idea_revisions.id` UUID.
2. **Feedback:** `idea_feedback` enforces one record per `(message_id, idea_id)` with optional 1–5 rating, deduplicated tags from `IDEA_FEEDBACK_TAGS`, and up to 2,000-character comment (requiring at least one populated field). Feedback never alters original AI evaluation scores.
3. **Refinement:** `IdeaRefinementService.refine()` loads the target original idea or previous revision, attaches its saved `feedback_snapshot`, resolves `source_ids` inheritance (omitted → parent selection, `null` → entire library, `[]` → blocked/insufficient, `[...]` → explicit subset), runs hybrid retrieval + exact citation validation + 1–5 evaluation + deterministic score comparison (`score_delta`), and commits one new `IdeaRevision` row (`revision_number = max + 1`).
4. **Bookmarks:** `saved_ideas` stores an authoritative `idea_json` snapshot (`ranked_idea`, optional `feedback_snapshot`, `sources`, provenance fields) with `ON DELETE SET NULL` foreign keys to `conversations`, `conversation_messages`, and `idea_revisions` so bookmarks remain inspectable after parent conversation deletion and sync live whenever feedback on an existing conversation changes.

## Database schema v5 & transaction boundaries

See [Database Design](database_design.md) for full column/constraint tables, v1→v5 migrations, and backup/rebuild operations. Summary of boundaries:

- **Explicit SQLite pragmas (`db/database.py`):** Every connection enables `PRAGMA foreign_keys = ON`, `PRAGMA busy_timeout = 5000`, `PRAGMA secure_delete = ON`, and `isolation_level = None` so SQLAlchemy manages `BEGIN` / `BEGIN IMMEDIATE`.
- **Short write transactions:** `ConversationService` commits user messages first (`BEGIN IMMEDIATE`), releases SQLite locks during slow Ollama/network operations, and commits final results/feedback/revisions/bookmarks in separate short write transactions. Concurrent conflicting writes or cancellations are checked atomically before saving final results.
- **Zero-network-in-transaction rule:** Network calls (webpage fetching, YouTube transcript APIs, Ollama HTTP generation) never hold open database write locks.

## Security & local-first design

- **Network fetching (`ingestion/fetching.py`, `ingestion/youtube_http.py`):** Opt-in only on explicit URL ingestion; resolves DNS upfront, rejects private/loopback/link-local/reserved IPs, pins TCP connections directly to validated public IPs, re-validates every HTTP redirect (max 5), restricts YouTube fetches strictly to HTTPS endpoints for the single video, enforces 10s per-step timeout / 45s total deadline / 5 MiB body limit, and disables environment proxies and `.netrc`.
- **Offline model guarantees:** `_model_network_policy(allow_download=False)` sets `HF_HUB_OFFLINE=1`, disables telemetry/implicit tokens, and forces `local_files_only=True` during `SentenceTransformer` load.
- **No unsafe HTML/paths:** Markdown and source excerpts are HTML-escaped; links are scheme-filtered to credential-free HTTP(S) URLs; logs record IDs/statuses/error classes rather than source text, private URLs, or exception traces.

## Historical implementation boundaries (preserved)

Early design phases originally proposed `document_chunks`, graph tables (`knowledge_items`, `knowledge_relationships`), folder indexing (`indexed_folders`), and a Next.js UI. The implemented system fulfills chunk indexing deterministically in derived FAISS/`.npz` + in-memory contentless SQLite `FTS5` indexes over canonical `documents`/`document_contents`, replaces Next.js with a lighter zero-runtime-dependency Vite + ES-module workspace, and defers multi-hop knowledge graphs and local folder watchers to future milestones. Detailed Phase 1 / 2A / 2B verification records remain in [phase2a.md](phase2a.md) and [phase2b.md](phase2b.md).
