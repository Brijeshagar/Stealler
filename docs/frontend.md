# STEALLER Frontend Workspace

The STEALLER frontend (`frontend/`) is a single-page modular workspace built with **Vite 8**, **native ES-module JavaScript**, and **vanilla CSS** (with zero runtime npm UI frameworks, no external CDNs/fonts, and Playwright for automated verification).

## Navigation & Views

1. **Chat (`mode = "chat"`):**
   - Primary focus is the multi-turn grounded conversation stream.
   - Users submit questions via Enter (Shift+Enter inserts a newline; IME composition does not prematurely submit).
   - Answers render via a strict escaped Markdown subset (`paragraphs`, `headings`, `lists`, `bold`, `inline/fenced code`) with individually clickable `[E#]` inline citation buttons.
   - Clicking any `[E#]` button opens the **Sources used** drawer automatically and scrolls/focuses that exact evidence quote, including character/page/timestamp metadata and YouTube timestamp deep links (`Watch at M:SS`).
   - Elapsed-time counter updates honestly while waiting; **Stop waiting** cancels pending UI wait via `POST /api/v1/conversations/{id}/cancel` (blocking local Ollama calls cannot be halted mid-generation, but late results are prevented from saving).

2. **Idea Studio (`mode = "ideas"`):**
   - Primary focus is ranked speculative idea cards returned verbatim from `POST /api/v1/ideas/rank` (`#1`, `#2`, `#2` ties preserved, backend `aggregate_score` shown to two decimals, never recalculated or re-sorted in JS).
   - Displays 1–5 meters for **Originality** (`novelty`), **Ease of implementation** (`feasibility`), and **Potential impact** (`value_impact`), plus collapsible **Rationale & evaluation**, **Evidence**, **Ranking calculation**, and score-supported trade-offs.

3. **Source Picker & Drag-and-Drop (`frontend/src/source-picker.js`):**
   - Compact collapsible control above the composer defaulting to **Use entire library** (`source_ids: null`).
   - Selecting **Choose sources** switches to explicit scope: searchable source checkboxes, removable chips, live selected-count display, and submit blocking if explicit selection is empty (`[]` never silently reverts to entire library).
   - Resuming conversations restores `source_ids` and clearly flags deleted/unavailable IDs without silently dropping to full library search.
   - **Drag-and-drop & non-drag alternatives:** Library cards in **My Library** can be dragged directly into the composer source-selection area, or activated with the keyboard/click-accessible **Use in Idea Studio** / **Select source** controls on desktop and mobile.

4. **Idea Ratings & Feedback (`frontend/src/feedback.js`):**
   - Each ranked card exposes interactive 1–5 star ratings, 6 quick toggle tags (`Too expensive`, `Too complex`, `Needs originality`, `Needs detail`, `Not relevant`, `Good potential`), and a 2,000-character comment box (`PUT`/`DELETE .../feedback`).
   - Explicitly labeled **Separate from AI scores** so user ratings never mutate original AI evaluation scores.

5. **Idea Refinement & Comparison (`frontend/src/refinement.js`):**
   - **Improve idea** opens an inline refinement form on any original idea or previous revision with optional instructions and inherited/explicit source scope selection (`POST .../refine`).
   - Displays revision tabs (`v1`, `v2`, ...) preserving all prior versions, feedback snapshots applied, score delta vs parent, and side-by-side **Original vs Revision** comparison plus nested per-revision feedback and bookmarks.

6. **Saved Ideas Collection (`frontend/src/saved-ideas.js`):**
   - Accessible from the primary sidebar navigation (**Saved Ideas**).
   - Original idea cards show `Save idea` / `Saved ✓`; refined revision cards show `Save revision` / `Saved revision ✓`.
   - Dedicated grid/list view shows badge (`Original` vs `Revision N`), title, summary, originating conversation context, AI score, user star rating/tags/comment, saved date, collapsible rationale/evidence, search input, sort selector (`Newest saved`, `Oldest saved`, `Highest AI score`, `Lowest AI score`, `Highest rating`, `Lowest rating`), and pagination.
   - Bookmarks from deleted conversations display **`Original chat deleted`** while keeping full saved scores/feedback/evidence snapshots intact (`Open conversation & revisions` hidden when orphaned). Removing a bookmark (`DELETE /api/v1/saved-ideas/{id}`) never deletes originating ideas or revisions.

7. **My Library (`frontend/src/vault.js`) & Conversation Management (`frontend/src/history.js`, `frontend/src/conversation-ui.js`):**
   - **My Library:** Prominent **＋ Add Source** control (ingests webpage/YouTube URL without calling Ollama), search, type/status filter, sorting, pagination, bounded document preview/versions/indexed chunk inspector, title/metadata editing, and confirmed source deletion.
   - **Conversation Management & History:** Sidebar **Recent chats** with **Show older** pagination (`15` per page), active conversation highlight (including pinned indicator when inspecting an older chat), surfaced sidebar/API errors instead of silent failures, searchable/paginated **All history** drawer (`Active` badge), consistent three-dot (`⋮`) menus (sidebar, History, and conversation header) for inline **Rename** (`Enter` save / `Escape` cancel synced across all views) and **Delete** via an accessible in-app confirmation dialog, concise automatic 3–7 word titles for new Chat & Idea Studio conversations, and isolated view switching during background generation with active-chat delete protection.

8. **Responsive Layout & Safety:**
   - Dedicated desktop, tablet, and mobile (`390px` viewport verified without horizontal overflow) layouts with collapsible desktop sidebar and slide-over mobile navigation drawer.
   - Escapes all HTML; allows only credential-free `http:`/`https:` links with `rel="noopener noreferrer"`; renders no remote images or embeds.

---

## Local Proxy Boundary (`frontend/vite.config.js`)

Vite binds strictly to `127.0.0.1` (`5173` dev, `4173` preview, `strictPort: true`, `cors: false`). Browser requests use same-origin `/api/v1/...` paths (`STEALLER_API_BASE_URL` must match `http://127.0.0.1:<port>`, default `http://127.0.0.1:8000`; `VITE_REQUEST_TIMEOUT_MS` defaults to `600000`).

`localBoundary()` enforces:
1. Valid local `Host` (`127.0.0.1:<port>` or `localhost:<port>`) and local `Origin` header (`403 Local workspace only.` otherwise).
2. Exact method + path allowlist across all 16 `API_ROUTE_RULES` (`404 Unknown workspace endpoint.` otherwise):
   - `GET /api/v1/health`
   - `POST /api/v1/answer`
   - `POST /api/v1/ideas/rank`
   - `POST /api/v1/sources/webpage`, `POST /api/v1/sources/youtube`
   - `GET /api/v1/sources`
   - `GET|PATCH|DELETE /api/v1/sources/{id}` (excluding `webpage` and `youtube`)
   - `GET /api/v1/sources/{id}/documents`, `.../documents/{docId}/preview`, `.../chunks`
   - `GET|POST /api/v1/conversations`
   - `GET|PATCH|DELETE /api/v1/conversations/{id}`, `POST /api/v1/conversations/{id}/cancel`
   - `PUT|DELETE /api/v1/conversations/{cid}/messages/{mid}/ideas/{iid}/feedback`
   - `POST /api/v1/conversations/{cid}/messages/{mid}/ideas/{iid}/refine`
   - `GET|POST /api/v1/saved-ideas`, `DELETE /api/v1/saved-ideas/{id}`

---

## Verification & Testing

### Verified non-live test & build suite

All non-live browser tests intercept `/api/v1/**` with fixture mocks validated against Python Pydantic contracts (`frontend/tests/check_contracts.py`) and reject any external hostname request.

Run from the repository root in PowerShell (invoking Node directly avoids blocked `npm.ps1` execution policies):

```powershell
# 1. Validate browser fixtures against Python contracts
.\.venv\Scripts\python.exe frontend\tests\check_contracts.py

# 2. Run all 74 non-live Playwright specs (uses Microsoft Edge on Windows via playwright.config.js)
Set-Location frontend
node .\scripts\run-playwright.js

# 3. Build production static bundle
node .\node_modules\vite\bin\vite.js build
```

Verified baseline results:
- `check_contracts.py`: **Passed** (`AnswerResult`, `IdeaRankingResult`, `IndexedIngestionResult`).
- `run-playwright.js`: **74 passed, 0 failed, 0 skipped** across `workspace.spec.js`, `conversation-management.spec.js`, `proxy.spec.js`, `source-selection.spec.js`, `idea-feedback.spec.js`, `idea-refinement.spec.js`, and `saved-ideas.spec.js`.
- `vite build`: **Passed** (`514ms`, `15 modules transformed`, clean bundle in `frontend/dist/`).

If port `5173` is already busy, set `$env:STEALLER_TEST_PORT = "5174"` before running Playwright (for non-live specs; note `proxy.spec.js` spawns its own dev/preview subprocesses on free dynamic ports). On non-Windows hosts or if Microsoft Edge is absent, install Chromium (`npx playwright install chromium`) and clear/override `PLAYWRIGHT_CHANNEL`.

### Live browser integration specs (`playwright.live.config.js`)

[workspace.live.spec.js](../frontend/tests/workspace.live.spec.js) and [ingestion.live.spec.js](../frontend/tests/ingestion.live.spec.js) have **no mocks** and exercise live FastAPI + FAISS/FTS5 + Ollama `qwen3:8b` + public web fetching:

```powershell
# Requires running backend + Ollama + non-conflicting port 5173 (or STEALLER_LIVE_PORT)
Set-Location frontend
node .\scripts\run-playwright.js --config playwright.live.config.js
```

> **Verification status:** Outdated UI selectors in `workspace.live.spec.js` and `ingestion.live.spec.js` were updated to match modern terminology (`"Ready to use"`, `"Idea Studio"`, `"Your question"`, `#toggle-sources`, `"Originality"`/`"Ease of implementation"`/`"Potential impact"`), **but these live specs were not rerun** as part of final regression (only the 74-test non-live suite ran alongside targeted live browser verifications for Saved Ideas (`live_verify_13.mjs`, 0 AI calls), Task 17B/17C conversation management, and Task 18 presentation scenarios against Ollama `qwen3:8b`).

## Frontend file inventory

- `frontend/index.html`, `frontend/public/spark.svg`, `frontend/vite.config.js`
- `frontend/src/main.js`, `frontend/src/api.js`, `frontend/src/render.js`, `frontend/src/sources.js`
- `frontend/src/source-picker.js`, `frontend/src/vault.js`, `frontend/src/history.js`, `frontend/src/conversation-ui.js`
- `frontend/src/feedback.js`, `frontend/src/refinement.js`, `frontend/src/saved-ideas.js`
- `frontend/src/style.css`, `frontend/src/tokens.css`
- `frontend/playwright.config.js`, `frontend/playwright.live.config.js`, `frontend/scripts/run-playwright.js`
- `frontend/tests/fixtures.js`, `frontend/tests/check_contracts.py`
- `frontend/tests/*.spec.js` (`workspace`, `conversation-management`, `proxy`, `source-selection`, `idea-feedback`, `idea-refinement`, `saved-ideas`, `workspace.live`, `ingestion.live`)
