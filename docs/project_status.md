# Project Status & Developer Handover

**Status date:** 7 December 2026

**Milestone:** Feature-complete local single-user workspace (Schema v5, Hybrid Retrieval, Conversations & Auto-Naming, Feedback, Idea Refinement, Saved Ideas, Windows Launcher, Full Regression Passing)

---

## 1. Executive Summary

STEALLER is a working local-first personal knowledge and idea-engineering workspace running on Windows with loopback-only **FastAPI**, **SQLite (schema v5)**, **FAISS + contentless SQLite FTS5 hybrid retrieval**, local **Ollama (`qwen3:8b`)**, and a modular **Vite 8 + native ES-module JavaScript** frontend.

> **Deployment scope:** STEALLER is intended strictly for local loopback single-user operation (`127.0.0.1`). It does not include authentication, TLS server hosting, or multi-tenant isolation and should **not** be presented as production-ready for public exposure.

---

## 2. Implemented Capabilities

- **Ingestion & Deduplicated Storage:** SSRF-hardened webpage (`Trafilatura`) and YouTube caption (`youtube-transcript-api` + optional oEmbed) ingestion; NFC/LF normalization; SHA-256 deduplication; verified `zlib` compression in `document_contents`; immutable document versioning in `documents`.
- **Hybrid & Source-Scoped Retrieval:** Dense `FAISS` search (`sentence-transformers/all-MiniLM-L6-v2`) combined with contentless SQLite `FTS5` BM25 search via deterministic Reciprocal Rank Fusion (`HybridRetriever`). Supports `source_ids` semantics (`None` = entire library, `[]` = zero results without fallback, `[...]` = pre-filtered before `top_k` / RRF).
- **Grounded Chat & Idea Studio:** Citation-verified answering (`[E#]` substring check), 1–5 scoring (`Originality`, `Ease of implementation`, `Potential impact`), deterministic weighted ranking preserving ties, and score-supported trade-offs.
- **Persistence, Conversation Management, Feedback, Refinement & Bookmarks:** SQLite schema v5 supporting multi-turn follow-up resolution (`conversations`, `conversation_messages`), crash recovery of incomplete `pending` messages, cooperative cancellation (`POST .../cancel`), 3–7 word automatic naming reusing `QueryInterpretation` + deterministic fallback with manual-rename protection, searchable paginated History, sidebar `Show older` pagination & active highlight, three-dot inline renaming & confirmed deletion, active-conversation deletion protection (`409 conversation_busy`), independent user feedback (`idea_feedback`), iterative refinement history (`idea_revisions`), and orphan-surviving bookmarks (`saved_ideas`).
- **Modern Responsive Workspace:** Dedicated **Chat**, **Idea Studio**, **Saved Ideas**, and **My Library** views, collapsible source picker + drag-and-drop, clickable inline citations, responsive mobile layout, and strict Vite origin/route allowlist proxy.
- **One-Command Windows Launcher:** [Start STEALLER.cmd](../Start%20STEALLER.cmd), [start-stealler.ps1](../start-stealler.ps1), and [stop-stealler.ps1](../stop-stealler.ps1).

---

## 3. Verified Runtime Configuration

| Variable / Setting | Verified Value | Purpose |
| --- | --- | --- |
| `STEALLER_OLLAMA_MODEL` | `qwen3:8b` | Local Ollama model (must already be pulled) |
| `STEALLER_OLLAMA_URL` | `http://127.0.0.1:11434` | Local Ollama endpoint |
| `STEALLER_OLLAMA_CONTEXT_TOKENS` | `8192` | Verified context window for Chat/Ideas/Refinement prompts |
| `STEALLER_OLLAMA_OUTPUT_TOKENS` | `1800` | Bounded generation token cap |
| `STEALLER_OLLAMA_TIMEOUT` | `180` | Seconds before Ollama HTTP timeout |
| `STEALLER_ALLOW_MODEL_DOWNLOAD` | `false` | Forces `HF_HUB_OFFLINE=1` and `local_files_only=True` |
| `STEALLER_RETRIEVAL_MODE` | `hybrid` | `semantic`, `keyword`, or `hybrid` (RRF default weights `1.0/1.0`, `k=60`) |
| `STEALLER_API_PORT` | `8000` | Loopback FastAPI port (`127.0.0.1:8000`) |
| `STEALLER_API_BASE_URL` | `http://127.0.0.1:8000` | Vite proxy backend target (`127.0.0.1:5173` / preview `4173`) |
| `STEALLER_DB_PATH` | `data/stealler.db` | SQLite database path |
| `STEALLER_INDEX_PATH` | `data/stealler.semantic.npz` | Derived FAISS vector + manifest cache |
| `STEALLER_MODEL_CACHE` | `data/models` | Local HuggingFace / Sentence-Transformers model cache |

### Machine-Specific vs. Portable Notes
- **Portable:** All repository paths inside `start-stealler.ps1`, `stop-stealler.ps1`, and application defaults resolve relative to the repository root; tests run against isolated fixtures and disposable databases.
- **Current Windows dev workspace (`E:\Stealler`):**
  - Virtualenv Python: `E:\Stealler\.venv\Scripts\python.exe` (CPython `3.12.14`)
  - Runtime logs & launcher PID state: `E:\Stealler\logs\` (outside `C:` as required)
  - Pre-populated DB/index/cache: `E:\Stealler\data\stealler.db`, `E:\Stealler\data\stealler.semantic.npz`, `E:\Stealler\data\models`
  - Playwright browser channel: `msedge` (`PLAYWRIGHT_CHANNEL`)

---

## 4. Verified Baseline & Health Checks

| Check | Command | Result |
| --- | --- | --- |
| **Prior full backend baseline** *(checkpoint `ea78f2a`)* | `.\.venv\Scripts\python.exe -m pytest backend/tests --basetemp="E:\Stealler\.pytest-tmp" -ra` | **534 passed, 0 failed, 0 skipped** (273.67s) |
| **Targeted backend suite** *(Task 18 affected modules)* | `.\.venv\Scripts\python.exe -m pytest backend/tests/test_idea_*.py backend/tests/test_saved_ideas.py backend/tests/test_grounded_answers.py backend/tests/test_followup_understanding.py backend/tests/test_conversations.py backend/tests/test_runtime_conversations.py backend/tests/test_api.py backend/tests/test_source_scoped_retrieval.py backend/tests/test_intelligence_integration.py --basetemp="E:\Stealler\.pytest-tmp" -ra` | **148 passed, 0 failed, 0 skipped** (129.26s) |
| **Frontend contract check** | `.\.venv\Scripts\python.exe frontend\tests\check_contracts.py` | **Passed** (`AnswerResult`, `IdeaRankingResult`, `IndexedIngestionResult`) |
| **Non-live frontend suite** | `Set-Location frontend; node .\scripts\run-playwright.js` | **74 passed, 0 failed, 0 skipped** (1.3m, mocked `/api/v1/**`) |
| **Frontend production build** | `Set-Location frontend; node .\node_modules\vite\bin\vite.js build` | **Passed** in `514ms` (`15 modules`) |
| **SQLite integrity & schema** | `PRAGMA integrity_check; PRAGMA foreign_key_check; PRAGMA user_version;` | `[('ok',)]`, `[]` (no violations), version **`5`** |
| **Semantic index consistency** | Vector/manifest audit vs `documents (is_active=1)` | `734` vectors (`384`-d) matching `734` manifest chunks, `0` missing, `0` stale |
| **Live Task 18 presentation check** | `http://127.0.0.1:5173/` against FastAPI (`8000`) + Ollama (`qwen3:8b`) | Travel vlog Idea Studio (`3` ranked ideas, `59.53s`), Bali Top 5 tips (`5` `<ol>` tips / `2` sources, `19.75s`), music offer-to-share clarification (`0` retrieved/cited, `5.57s`), Bali opening hooks (`3` prose hooks / `2` sources, `18.10s`) |

> **Note on live specs:** Updated selectors in `frontend/tests/workspace.live.spec.js` and `frontend/tests/ingestion.live.spec.js` were aligned with modern UI copy, while full public-web `playwright.live.config.js` specs remain an optional manual step (targeted live Saved Ideas, Task 17B/17C Conversation Management, and Task 18 presentation verifications passed cleanly alongside the 74-test mocked suite).

---

## 5. Key Architectural Decisions for Maintainers

1. **Scoped operation & conversation activity locks (`_operation_lock`, `_activity_lock`):** `IntelligenceRuntime` serializes heavy index/retrieval/generation/refinement/Vault/bookmark mutations under `_operation_lock`, failing fast with HTTP `503` (`runtime_busy`) rather than queuing conflicting work. Independent read-only SQLite queries (`list_conversations`, `get_conversation`, `list_saved_ideas`), safe conversation metadata operations (`create_conversation`, `update_conversation`, `delete_conversation`), and `/cancel` bypass `_operation_lock` using isolated sessions so conversation browsing, searching, switching, and renaming stay responsive while Ollama runs. Active generation/refinement tracking (`_activity_lock` + `_active_conversations`) and pending-message checks ensure deleting an actively running conversation returns HTTP `409` (`conversation_busy`).
2. **Pre-ranking `source_ids` filtering:** Never apply `source_ids` post-`top_k`. Semantic search filters `allowed_indices` before FAISS search; FTS5 joins `chunk_sources(rowid, source_id)` before `ORDER BY ... LIMIT`. Empty explicit selection (`[]`) fails closed immediately.
3. **PowerShell 5.1 launcher subtleties (`start-stealler.ps1` / `stop-stealler.ps1`):**
   - `CreationTicks` is stored as a numeric digit **string** so Windows PowerShell 5.1 `ConvertFrom-Json` neither converts ISO timestamps into `[DateTime]` nor loses precision above 53 bits via float parsing.
   - `ConvertFrom-Json -InputObject $raw` checks `-is [System.Array]` to avoid PowerShell 5.1 pipeline array-wrapping quirks.
   - Child/descendant PIDs (`.venv\Scripts\python.exe` venv trampoline -> `uvicorn` child) are terminated cleanly on rollback and shutdown.
4. **Bookmark survival:** `saved_ideas` stores an authoritative `idea_json` snapshot with `ON DELETE SET NULL` FKs so deleting originating conversations preserves bookmarks and marks `conversation_available = false`, while live feedback edits sync `feedback_snapshot`.
5. **Windows pytest workaround:** Always supply `--basetemp` outside `C:` (e.g., `E:\Stealler\.pytest-tmp`) to avoid Windows `%TEMP%` permission errors. Always invoke Vite/Playwright directly via `node` if `npm.ps1` execution policy restricts scripts.

---

## 6. Remaining Limitations & Next Steps for Future Work

- **Not production/multi-user ready:** Loopback-only binding, no auth, no TLS server termination, single synchronous generation lane.
- **Missing source adapters:** Local PDF extraction UI, file uploads, and approved local folder watchers are not yet implemented.
- **Unrun live Playwright integration:** Re-run `node .\scripts\run-playwright.js --config playwright.live.config.js` against live Ollama/network whenever validating full live E2E browser behavior.
- **Working tree state:** Feature implementations, launcher scripts, test fixes, and documentation updates remain uncommitted in the local Git working tree (pre-existing untracked helper folders like `.pytest-tmp-hybrid/` and `logs/` also exist on disk).
