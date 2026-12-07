# STEALLER

STEALLER is a local-first personal knowledge and idea-development workspace. It collects webpages and YouTube transcripts with verifiable provenance, stores deduplicated lossless text in SQLite, searches knowledge with hybrid retrieval (FAISS semantic vectors + contentless SQLite FTS5 + Reciprocal Rank Fusion), answers questions strictly from retrieved evidence using local Ollama (`qwen3:8b`), and lets users generate, rate, refine, compare, and bookmark speculative ideas.

> **Scope note:** STEALLER is an active single-user local research/development workspace bound strictly to loopback (`127.0.0.1`). It does **not** provide authentication, multi-user isolation, or production public deployment.

## Current features

- **Local Knowledge Ingestion:** Safe public HTTP(S) webpage ingestion (`Trafilatura`) and YouTube caption ingestion (`watch`, `youtu.be`, `Shorts` via `youtube-transcript-api` + optional oEmbed), with SSRF DNS/IP pinning, size/timeout limits, SHA-256 content deduplication, and `zlib` lossless compression.
- **Hybrid & Source-Scoped Retrieval:** Combines `FAISS` dense vector search (`sentence-transformers/all-MiniLM-L6-v2`) with contentless SQLite `FTS5` BM25 search via Reciprocal Rank Fusion (`hybrid-rrf`), supporting `entire library` (`null`), `no sources` (`[]`), or selected source IDs before top-K selection and fusion.
- **Grounded Chat & Citation Inspection:** Streams grounded answers bound strictly to retrieved passages (`[E1]`, `[E2]`), individually clickable inline citation chips, auto-opening **Sources used** evidence drawer, and YouTube timestamp deep links.
- **Idea Studio (Generate, Evaluate, Rank):** Separates idea generation, 1–5 scoring (`Originality`, `Ease of implementation`, `Potential impact`), deterministic weighted ranking, and score-supported trade-offs; never invents hidden reasoning or confidence estimates.
- **Human Feedback & Iterative Idea Refinement:** Persistent 1–5 star ratings, bounded quick tags, and comments separate from AI scores; individual idea refinement (`Improve idea`) preserving parent/root revision lineage, feedback snapshots, citation validation, and side-by-side comparison.
- **Saved Ideas Collection:** Dedicated **Saved Ideas** view supporting bookmarks for both original and refined ideas, search, sorting (`saved_at`, `score`, `rating`), jumping back to the originating conversation/revision, and snapshot preservation (`Original chat deleted`) when parent conversations are deleted.
- **My Library (Knowledge Vault) & Conversation Management:** Browsable/filterable source table, version history, bounded text preview, indexed chunk inspection, drag-and-drop / click-based source picker, persistent SQLite conversation history (schema v5), concise automatic 3–7 word conversation naming (reusing query understanding + deterministic fallback without overwriting manual renames), inline renaming & confirmed deletion via three-dot menus, sidebar **Show older** pagination, searchable History, and non-blocking conversation browsing during active AI generation.
- **One-Command Windows Startup:** `Start STEALLER.cmd`, `start-stealler.ps1`, and `stop-stealler.ps1` manage Ollama checks, backend/frontend readiness, port conflict detection, and owned-process shutdown with logs outside `C:`.

## Technology stack

| Layer | Technology |
| --- | --- |
| **Backend API** | Python (`>=3.11`, verified on CPython `3.12.14`), FastAPI, Uvicorn, Pydantic v2 |
| **Persistence** | SQLite (schema version `5`, `PRAGMA foreign_keys = ON`, `BEGIN IMMEDIATE`), SQLAlchemy 2 |
| **Retrieval & NLP** | `faiss-cpu`, `sentence-transformers` (`all-MiniLM-L6-v2`), SQLite `FTS5` (contentless), `numpy` |
| **Local LLM** | Ollama (`http://127.0.0.1:11434`, configured default `qwen3:8b`, offline `STEALLER_ALLOW_MODEL_DOWNLOAD=false`) |
| **Ingestion** | `trafilatura`, `youtube-transcript-api` (`>=1.2.4,<1.3`), `requests` (`>=2.32.4`) |
| **Frontend Workspace** | Vite 8, native ES modules JavaScript, vanilla CSS (no runtime UI framework or CDN dependencies) |
| **Testing** | `pytest`, Playwright (`@playwright/test` via Microsoft Edge / Chromium), Python contract fixture checks |

## Prerequisites

- **Python:** Native Windows CPython `3.11+` (verified `3.12.14`). Avoid MSYS2 Python builds on Windows.
- **Node.js:** `22.12.0+` (verified on Node `24.19.0`) with npm.
- **Ollama:** Installed locally with `qwen3:8b` already pulled (`ollama pull qwen3:8b`). STEALLER refuses to auto-download models at runtime when `STEALLER_ALLOW_MODEL_DOWNLOAD=false`.
- **Cached Embedding Model:** `sentence-transformers/all-MiniLM-L6-v2` cached under the configured model cache directory (`data/models` by default) for offline startup.
- **Windows Browser (for Playwright tests):** Microsoft Edge (`PLAYWRIGHT_CHANNEL=msedge`) or Playwright Chromium (`npx playwright install chromium`).

## Installation

Portable setup from any cloned repository directory (no dependencies are reinstalled when using an already-populated workspace like `E:\Stealler`):

```powershell
# 1. Create and activate virtual environment (Windows PowerShell)
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. Install package with test, intelligence, and API extras
.\.venv\Scripts\python.exe -m pip install -e ".[test,intelligence,api]"

# 3. Initialize SQLite database (idempotent for schema v5; migrates v1..v4)
.\.venv\Scripts\stealler-db.exe init --path data\stealler.db

# 4. Install frontend dev tools (Vite & Playwright)
Set-Location frontend
npm ci
Set-Location ..
```

> **Environment note (`E:\Stealler`):** On the verified Windows workspace at `E:\Stealler`, `.venv` and `frontend/node_modules` are already installed, and `E:\Stealler\data\stealler.db`, `E:\Stealler\data\stealler.semantic.npz`, and `E:\Stealler\data\models` hold existing populated data. Do not overwrite or delete `data/` when running against the existing workspace.

## Startup & shutdown

### One-command Windows startup (recommended)

No permanent PowerShell execution-policy change is required when launching via `Start STEALLER.cmd`:

```cmd
"Start STEALLER.cmd"
```

Or directly via PowerShell:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\start-stealler.ps1
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\stop-stealler.ps1
```

Options on `start-stealler.ps1` (and forwarded by `Start STEALLER.cmd`):
- `-NoBrowser`: Start/verify services without opening `http://127.0.0.1:5173/` automatically.
- `-TimeoutSeconds <int>`: Health-check wait timeout (default `90` seconds).

What the launcher does:
1. Resolves repository, database (`data\stealler.db`), semantic index (`data\stealler.semantic.npz`), model cache (`data\models`), and non-`C:` runtime logs (`logs\` when the repository is on a non-`C:` drive, or a non-`C:` `Stealler\logs` fallback).
2. Verifies Ollama on `http://127.0.0.1:11434` (starting `ollama serve` only if not already running) and confirms `qwen3:8b` is installed without downloading.
3. Reuses healthy STEALLER services on `127.0.0.1:8000` and `127.0.0.1:5173`, or fails safely on port conflicts without killing unrelated processes.
4. Starts FastAPI (`127.0.0.1:8000`) with explicit verified configuration (`8192` context tokens, `1800` output tokens, `180`s timeout, `hybrid` retrieval, `STEALLER_ALLOW_MODEL_DOWNLOAD=false`) and Vite (`127.0.0.1:5173`).
5. Tracks launcher-owned PIDs + exact process creation ticks in `logs\stealler-processes.json`; `stop-stealler.ps1` terminates only launcher-owned processes.

### Manual startup fallback

Terminal 1 (backend from repository root):

```powershell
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

Terminal 2 (frontend from `frontend/`):

```powershell
$env:STEALLER_API_BASE_URL = "http://127.0.0.1:8000"
node .\node_modules\vite\bin\vite.js --host 127.0.0.1 --port 5173 --strictPort
```

Open **http://127.0.0.1:5173/** after `http://127.0.0.1:8000/api/v1/health` returns `{"status":"ok"}`.

## Testing commands & verified baseline

| Check | Exact command | Verified baseline |
| --- | --- | --- |
| **Backend full regression baseline** *(prior checkpoint `ea78f2a`)* | `.\.venv\Scripts\python.exe -m pytest backend/tests --basetemp="E:\Stealler\.pytest-tmp" -ra` | **534 passed, 0 failed, 0 skipped** *(prior complete suite)* |
| **Targeted backend suite** *(Task 18 affected modules)* | `.\.venv\Scripts\python.exe -m pytest backend/tests/test_idea_*.py backend/tests/test_saved_ideas.py backend/tests/test_grounded_answers.py backend/tests/test_followup_understanding.py backend/tests/test_conversations.py backend/tests/test_runtime_conversations.py backend/tests/test_api.py backend/tests/test_source_scoped_retrieval.py backend/tests/test_intelligence_integration.py --basetemp="E:\Stealler\.pytest-tmp" -ra` | **148 passed, 0 failed, 0 skipped** |
| **Contract fixture sync** | `.\.venv\Scripts\python.exe frontend\tests\check_contracts.py` | **Passed** (`AnswerResult`, `IdeaRankingResult`, `IndexedIngestionResult`) |
| **Non-live Playwright suite** | `Set-Location frontend; node .\scripts\run-playwright.js` | **74 passed, 0 failed, 0 skipped** (mocked API routes) |
| **Production frontend build** | `Set-Location frontend; node .\node_modules\vite\bin\vite.js build` | **Passed** (`dist/` built cleanly) |
| **Live Playwright suite** *(optional, not in final regression)* | `Set-Location frontend; node .\scripts\run-playwright.js --config playwright.live.config.js` | Selectors updated; requires running backend/Ollama + live web fetch and was **not rerun** as part of final regression |

> **Windows `--basetemp` note:** Default pytest temporary directories under `%TEMP%` on Windows can trigger `PermissionError` during fixture directory creation or cleanup. Always pass a dedicated `--basetemp` directory outside `C:` (such as `--basetemp="E:\Stealler\.pytest-tmp"`). Also ensure PowerShell execution policy does not block `npm.ps1` by invoking `node .\scripts\run-playwright.js` and `node .\node_modules\vite\bin\vite.js build` directly in PowerShell.

## Repository structure

```text
E:\Stealler/
  start-stealler.ps1         Windows one-command launcher (checks Ollama, starts API + Vite, tracks PIDs)
  stop-stealler.ps1          Cleanly stops only launcher-owned processes
  Start STEALLER.cmd         Double-click / Cmd wrapper running start-stealler.ps1 with ExecutionPolicy Bypass
  pyproject.toml             Package metadata, dependencies, CLI entry points, pytest configuration
  backend/
    app/
      api/                   Loopback-only FastAPI factory, settings, and HTTP routes
      core/                  Enums, error classes, URL/text normalization, hashing, zlib compression
      db/                    SQLAlchemy schema v5 models, migrations (v1->v5), repositories, transactions, CLI
      domain/                Pydantic contracts, SourceService, ConversationService, conversation naming, feedback/revisions/bookmarks
      ingestion/             SSRF-hardened HTTP transport, Trafilatura webpage adapter, YouTube caption adapter
      llm/                   Ollama provider, prompt builders, answer/idea/refinement selection parsers
      retrieval/             Chunking, FAISS semantic index, SQLite FTS5 keyword index, RRF hybrid fusion, evaluation, ranking, refinement, conversational intent, scoped runtime lock
      vault/                 Paginated source inspection, bounded preview, chunk listing, update/delete orchestration
    scripts/                 Live smoke and conversation verification utilities
    tests/                   Automated unit, contract, migration, API, retrieval, and lifecycle tests (534 in prior complete baseline; 148 targeted in Task 18)
  frontend/
    index.html               Single-page shell
    vite.config.js           Local-origin boundary middleware and allowlisted /api/v1 proxy
    playwright.config.js     Non-live mocked Playwright config (74 specs)
    playwright.live.config.js Live browser config (not included in non-live regression)
    scripts/run-playwright.js Playwright runner
    src/                     Modular vanilla JS UI (Chat, Idea Studio, My Library, Saved Ideas, Source Picker, Feedback, Refinement, History)
    tests/                   Contract checker, proxy tests, mocked UI suites, and live specs
  docs/                      Architecture, API, database, frontend, roadmap, user guide, handover status, and historical milestone docs
  data/                      Runtime SQLite DB, FAISS semantic index cache, and local HuggingFace/Sentence-Transformers cache (ignored by Git)
  logs/                      Runtime stdout/stderr logs and stealler-processes.json (outside C:; ignored when configured)
```

## CLI utilities

- `stealler-db init --path data/stealler.db` — Idempotently initializes schema v5 or upgrades v1–v4 databases.
- `stealler-web ingest <url> --allow-network --path data/stealler.db` / `stealler-web show <source_id> --include-text`
- `stealler-youtube ingest <url> --allow-network --languages en --path data/stealler.db` / `stealler-youtube show <source_id> --include-text`
- `stealler-ask` — CLI retrieval/answering utility.
- `stealler-api` — Runs `app.api.main:run` on `127.0.0.1` (`STEALLER_API_PORT`, default `8000`).

*(Restart the API if modifying `data/stealler.db` via external CLI commands while the API server is running so the in-memory index refreshes.)*

## Documentation index

- [User Guide](docs/user_guide.md) — Simple step-by-step guide for end users.
- [Architecture](docs/architecture.md) — System components, data flows, Mermaid diagrams, and security boundaries.
- [Local API Reference](docs/local_api.md) — All HTTP endpoints, `source_ids` semantics, schemas, errors, and smoke checks.
- [Frontend Workspace](docs/frontend.md) — UI modules, strict Vite proxy rules, responsive layout, and Playwright tests.
- [Database Design](docs/database_design.md) — Schema v5 tables, constraints, v1–v5 migrations, backup/recovery, and index rebuilds.
- [Knowledge Vault API](docs/knowledge_vault_api.md) — Vault source browsing, previews, chunks, metadata updates, and deletion.
- [Source Ingestion API](docs/source_ingestion_api.md) — Webpage/YouTube HTTP ingestion contracts and index-refresh behavior.
- [Development Roadmap](docs/development_roadmap.md) — Completed phases, remaining limitations, and future work.
- [Project Status & Handover](docs/project_status.md) — Verified configuration, regression baseline, architectural decisions, and handover guide.
- Historical reports: [Phase 2A](docs/phase2a.md), [Phase 2B](docs/phase2b.md), [Requirements](docs/requirements.md), [Experiment Plan](docs/experiment_plan.md).

## Known limitations

- **Single-user loopback only:** No user accounts, login, TLS server termination, or multi-tenant isolation; not ready for public hosting.
- **Synchronous local LLM operations:** Heavy Ollama generation, refinement, retrieval, and index/Vault mutations execute under an in-process lock (`runtime_busy` HTTP `503` on concurrent heavy work), while isolated conversation/saved-idea reads and safe conversation renames remain responsive concurrently (deleting an actively generating conversation is blocked with HTTP `409` `conversation_busy`). Browser/API cancellation prevents saving a late response but cannot preempt an already running Ollama HTTP call mid-generation.
- **Supported sources:** Only HTTP(S) webpages and YouTube transcripts (`watch`, `youtu.be`, `Shorts` with available captions) have ingestion adapters in the workspace. Local PDF parsing and approved local folder indexing remain deferred.
- **No quality/factuality guarantees:** Retrieved quotes are verified verbatim against stored documents, while LLM claims, evaluation scores, and refined versions remain speculative decision support that users must review.
- **Live browser specs:** Updated live Playwright files (`workspace.live.spec.js`, `ingestion.live.spec.js`) were aligned to current UI terminology but were not rerun against live Ollama/network during final regression.
