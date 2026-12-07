# Development Roadmap

This roadmap tracks implemented milestones, current limitations, and deferred future enhancements for STEALLER. Claims regarding completed features reflect verified codebase state (**534 backend tests** in the complete `ea78f2a` baseline; **148 targeted backend tests** and **74 non-live frontend Playwright tests** passing on the current Task 18 checkpoint, **SQLite schema version 5**).

## Completed phases & milestones

### Phase 0 — Architecture & specification (complete)
Established package boundaries, domain entities, SQLite storage contracts, security/SSRF rules, local-first LLM rules, and historical experiment documentation ([requirements.md](requirements.md), [experiment_plan.md](experiment_plan.md)).

### Phase 1 — Persistence & source lifecycle (complete)
Implemented the installable Python package, schema v1 bootstrap, SQLAlchemy models/repositories, `BEGIN IMMEDIATE` transaction management, `SourceService` CRUD/lifecycle rules, Unicode NFC/LF normalization, SHA-256 content hashing, duplicate detection, and initial 80-test suite.

### Phase 2A — Webpage ingestion & compressed storage (complete)
Implemented SSRF-hardened `SafeHttpFetcher` / DNS-pinned sockets, Trafilatura HTML-to-Markdown adapter, schema v2 (`document_contents` shared `zlib` blobs with exact hash/byte verification), and transactional v1→v2 migration ([phase2a.md](phase2a.md)).

### Phase 2B — YouTube transcript ingestion (complete)
Added canonical video ID normalization (`watch`, `youtu.be`, `Shorts`), `youtube-transcript-api` extraction with strict same-video HTTPS transport isolation, segment timing/location preservation (`timestamped-transcript-v1`), optional oEmbed metadata, and content versioning on transcript/timing updates ([phase2b.md](phase2b.md)).

### Local LLM, RAG & Hybrid Retrieval (complete)
- Implemented `OllamaProvider` (verified with local `qwen3:8b`, offline `STEALLER_ALLOW_MODEL_DOWNLOAD=false`, 8,192 context tokens) and deterministic `FakeLLM` / `FakeEmbedding` test doubles.
- Built `SentenceTransformerEmbeddings` (`all-MiniLM-L6-v2`), `FaissVectorIndex`, `.npz` manifest/vector cache with corpus fingerprinting, contentless SQLite `FTS5` `KeywordRetriever`, and Reciprocal Rank Fusion (`HybridRetriever`).
- Implemented grounded `AnswerService` (exact quote/substring citation verification), `IdeaGenerationService`, `IdeaEvaluationService` (`1–5` scoring with supporting quotes), and deterministic weighted `IdeaRankingService`.

### Loopback FastAPI & Knowledge Vault (complete)
Implemented loopback-only FastAPI application (`app.api.main`), shared `IntelligenceRuntime` with in-process operation lock, live `/api/v1/sources/webpage` & `/api/v1/sources/youtube` endpoints, and full Knowledge Vault endpoints (`/api/v1/sources*`) for browsing, filtering, sorting, document versions, bounded previews, chunk inspection, updates, and reference-safe deletions.

### Persistent Conversations & Follow-Up Understanding (complete)
Added SQLite schema v3 (`conversations`, `conversation_messages`), conversation CRUD + cooperative cancel endpoint, crash recovery for interrupted `pending` turns, and bounded follow-up resolution (`resolve_conversation_query`) that validates resolved targets against supplied history without treating prior assistant prose as factual evidence.

### Modern Responsive Frontend Workspace (complete)
Built zero-framework modular Vite + ES-module workspace (`frontend/src/`) featuring dedicated **Chat** and **Idea Studio** modes, **My Library** source manager, **Conversation History** drawer, individually clickable `[E#]` inline citations, auto-opening **Sources used** drawer, elapsed-time feedback, mobile/tablet/desktop responsive layouts, strict Vite local-origin + allowlist proxy, and automated backend-fixture contract checking.

### Source Selection & Drag-and-Drop Scoping (complete)
Added `source_ids` support across semantic FAISS pre-filtering (`allowed_indices`), contentless FTS5 `chunk_sources` pre-filtering, Chat/Ideas persistence, and a collapsible Source Picker UI with searchable checkboxes, removable chips, empty-selection protection, drag-and-drop from **My Library**, and mobile/keyboard click alternatives.

### Idea Ratings, Refinement & Saved Ideas Collection (complete)
- Added SQLite schema v4 (`idea_feedback`) and schema v5 (`idea_revisions`, `saved_ideas`) with verified transactional migrations (`v1→v2→v3→v4→v5`).
- Implemented persistent 1–5 star ratings, bounded feedback tags, and written comments per idea (`PUT`/`DELETE .../feedback`), kept strictly separate from AI evaluation scores.
- Implemented single-idea AI refinement (`POST .../refine`) supporting repeated revisions, parent/root tracking, feedback snapshots, explicit/inherited `source_ids` scoping, citation validation, evaluation, and side-by-side comparison tabs.
- Implemented the **Saved Ideas** collection (`POST`/`GET`/`DELETE /api/v1/saved-ideas`), bookmark toggles on original and refined idea cards, search/sort/pagination, jump-back navigation to originating revisions, and orphaned snapshot display when parent conversations are deleted.

### Windows One-Command Startup & Stabilization (complete)
Added `Start STEALLER.cmd`, `start-stealler.ps1`, and `stop-stealler.ps1` with Ollama readiness checks, non-`C:` logging, port-conflict detection, and PID/creation-tick ownership tracking. Completed stabilization regression testing and schema v5 integrity/FK/index verification.

### Conversation Management & Automatic Naming (complete)
- Added `domain/conversation_naming.py` to generate concise 3–7 word titles for Chat and Idea Studio from existing `QueryInterpretation` output + deterministic fallback (no extra LLM call), guarded against overwriting manual `PATCH` renames and never re-running on follow-up turns.
- Added sidebar **Show older** pagination, pinned active indicator, searchable/paginated Conversation History (`GET /api/v1/conversations?search=...`), shared three-dot (`⋮`) menus across sidebar/History/header, inline renaming (`Enter`/`Escape`) synced across views, surfaced API error messages, and accessible in-app deletion confirmation dialogs.
- Scoped `IntelligenceRuntime._operation_lock` to heavy generation/refinement/index/Vault/bookmark writes so read-only conversation/saved-idea queries and metadata updates remain responsive concurrently, added `_activity_lock` active-conversation deletion protection (`409 conversation_busy`), isolated switched frontend views during background generation, and verified **534 backend passed** and **73 non-live Playwright passed** alongside live Ollama browser tests.

### Conversational Intelligence & Idea Generation Reliability (complete)
- Updated `llm/idea_generation.py` and `llm/idea_evaluation.py` to generate 3 practical, non-repetitive candidate ideas (`1..5` accepted), gracefully deduplicate overlapping ideas while keeping `1` valid representative and emitting friendly warnings, preserve strict citation & source-scope checks, and keep evaluation concise within the 1,800-token output cap.
- Added single-call conversational intent routing (`retrieval/conversation_intent.py`, `QueryInterpretation.interaction_kind` / `clarifying_question`) for greetings, capability questions, offer-to-share replies, and clarifications without unnecessary retrieval or fabricated citations, plus `grounded-qa-v4` multi-source personalized synthesis (`prompts.py`) avoiding raw transcript timestamps in claim text.
- Upgraded `render.js` ordered-list rendering (`<ol>`), singular single-idea summaries, duplicate/insufficient-evidence copy, and truthful composer notes; verified **148 targeted backend tests**, **74 non-live Playwright tests**, and live Ollama presentation checks.

---

## Remaining limitations (current release)

- **Single-user loopback deployment only:** No authentication, authorization roles, HTTPS termination, or multi-user data separation. Not hardened or intended for public hosting.
- **Supported source formats:** UI and HTTP ingestion support HTTP(S) webpages and YouTube transcripts (`watch`, `youtu.be`, `Shorts` with available captions). Direct PDF uploads, DOCX/Markdown file ingestion UI, and local folder indexing are not yet implemented.
- **Synchronous local inference:** Blocking Ollama HTTP generation holds the runtime lock and cannot be preempted mid-generation; cancellation stops browser waiting and prevents storing late assistant results.
- **No external corpus search/live verification in CI:** The automated regression baseline uses deterministic mocks/fakes (`534` full backend baseline at `ea78f2a`; `148` targeted backend tests and `74` non-live frontend tests on Task 18). Updated live Playwright specs (`workspace.live.spec.js`, `ingestion.live.spec.js`) were aligned to current UI terminology, while full public-web E2E specs are left as an optional manual run (targeted live browser verification against Ollama `qwen3:8b` passed).
- **Heuristic extraction & LLM judgment bounds:** Webpage extraction is heuristic, YouTube retrieval requires captions without upstream restrictions, and AI scores/claims remain unverified decision support.

---

## Deferred future enhancements

- **Local document & folder indexing:** Read-only approved-folder ingestion with canonical path enforcement, hidden/secret file exclusions, and PDF/TXT/Markdown adapters exposed via UI upload/folder workflows.
- **Structured knowledge extraction:** Persisting extracted entities and typed directed concept edges (`knowledge_items`, `knowledge_relationships`) for bounded multi-hop retrieval beyond chunk vectors/keywords.
- **Streaming & preemptive cancellation:** Token-streaming UI updates and cancellable local LLM inference execution.
- **Retrieval benchmarking & automated live evaluations:** Fixed evaluation corpora comparing semantic-only, keyword-only, and RRF parameter settings systematically.
