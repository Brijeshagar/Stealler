# Source ingestion from the local workspace

The composer accepts explicit HTTP(S) webpage URLs and supported YouTube watch,
youtu.be, and Shorts URLs. Submitting a URL authorizes fetching and saving that
public source. No extraction, storage, model, or evidence logic runs in JavaScript.

## HTTP contracts

- `POST /api/v1/sources/webpage` → existing `WebpageIngestionService`.
- `POST /api/v1/sources/youtube` → existing `YouTubeIngestionService` (English captions by default).

Both accept only `{"url":"https://..."}` (nonblank, at most 8192 characters).
The existing adapters remain responsible for URL validation, public-IP checks,
redirect restrictions, deadlines, size limits, and extraction. No CORS was added.
The launcher and Vite proxy remain loopback-only; the proxy enforces a strict
allowlist covering only documented `/api/v1` endpoints and methods (see
[Local FastAPI Reference](local_api.md) and [Vite proxy rules](frontend.md#local-proxy-boundary-frontendviteconfigjs)).

Responses extend the existing `IngestionResult` as `IndexedIngestionResult`:

- `success`, `status`, `source_id`, `document_id`, and `version` describe ingestion/persistence.
- `reused_source`, `reused_document`, and `duplicate_source_ids` preserve existing identity, deduplication, and version semantics.
- `original_url` preserves the first registered URL; `canonical_url` is the source identity.
- `title` and `metadata` come from the stored document. A webpage's declared canonical URL, final URL, redirects, description, and publication date remain in metadata when available. A declared canonical link does not replace source identity.
- SHA-256, compression algorithm/byte lengths, and `integrity_verified` retain the existing ingestion contract. Raw HTML, transcripts, or decompressed document text are not returned by these endpoints.
- `ready_for_questions` confirms index preparation, and `chunk_count` counts that document's references in the existing index. It does **not** promise that a particular question is supported.
- `error` describes ingestion failure. `index_error` describes a failure after storage succeeded.

HTTP 200 requires both `success` and `ready_for_questions`. Invalid/blocked URLs
return 400; unsupported content/captions return 422; fetch/extraction failures
return 502; storage/busy/index-preparation failures return 503. Invalid request
shapes return FastAPI's usual 422 `detail` response instead of an ingestion result.
Busy shared-runtime requests return a safe `code: runtime_busy` response.

If indexing fails after storage committed, the response deliberately retains
`success: true`, `status: completed`, and the saved identifiers, but sets
`ready_for_questions: false` and `index_error`, with HTTP 503. The frontend stops
without asking the model. Retrying ingestion uses existing version/reuse rules
and retries index preparation; persisted content is not rolled back or discarded.

## Runtime and frontend behavior

The existing lifespan creates one runtime. Its ingestion adapters share the
retriever's `SourceService` and database; its coordinator calls existing `ingest`
and `self.retriever.prepare()` (refreshing both semantic and FTS5 keyword indexes). There are no new databases, repositories,
compression algorithms, chunkers, embedding implementations, or LLM providers.

An in-process nonblocking operation lock prevents index mutation while an answer
or ranking request uses it. A second operation gets HTTP 503 instead of silently
queuing. Health remains responsive. This is a single-process, single-user API;
external CLI writes can still invalidate its index and require refresh/restart.

The composer separates source URLs from the question, routes recognized YouTube
hosts to their adapter, ingests each distinct submitted URL sequentially, and
only then sends the remaining question to the selected Chat/Ideas endpoint.
The original message remains visible. A URL-only message confirms readiness
without calling an answer/ranking endpoint. Multiple URLs should be separated
by whitespace; repeated identical URL strings are submitted once. Backend
canonicalization still owns alias detection and content versioning.

Failures stop subsequent URLs and the question request. Earlier successful
ingestions remain saved and visible; multi-source submission is not an atomic
batch. Cancelling/timeout stops the browser's wait, not synchronous backend work.
The existing citation renderer is unchanged: only backend-stored retrieved
evidence is shown. Insufficient-evidence responses remain insufficient evidence.

## Test and run — Windows Git Bash

```bash
cd /e/Stealler
./.venv/Scripts/python.exe -m pip install -e '.[test,intelligence,api]'
./.venv/Scripts/python.exe -m pytest -q
./.venv/Scripts/python.exe frontend/tests/check_contracts.py
cd frontend
npm ci
STEALLER_TEST_PORT=5174 npm test -- --workers=1
npm run build
```

Tests inject fake runtimes/transport/AI providers. The backend network guard is
unchanged. Browser API calls are mocked; unexpected API or external requests fail.
`STEALLER_TEST_PORT` avoids interrupting a running frontend (default 5173).
Running browser tests with one worker, after pytest finishes, lowers peak memory
usage without changing assertions or network guards.

Restart your existing backend and Vite server after updating; their running
processes may otherwise still have the old routes/proxy allowlist. To demonstrate
against separate local data, start this backend in terminal 1:

```bash
cd /e/Stealler
STEALLER_DB_PATH=data/url-demo.db STEALLER_INDEX_PATH=data/url-demo.semantic.npz \
  STEALLER_API_PORT=8100 STEALLER_OLLAMA_MODEL=qwen3:8b \
  STEALLER_ALLOW_MODEL_DOWNLOAD=false STEALLER_OLLAMA_TIMEOUT=180 \
  ./.venv/Scripts/stealler-api.exe
```

Ollama must already be running with that model installed, and the embedding model
must be cached. In terminal 2:

```bash
cd /e/Stealler/frontend
STEALLER_API_BASE_URL=http://127.0.0.1:8100 npm run dev -- --port 5174
```

Open `http://127.0.0.1:5174` and submit:

```text
https://www.iana.org/help/example-domains
```

After readiness, submit:

```text
Why are example.com and example.org reserved, and can I register them? https://www.iana.org/help/example-domains
```

Inspect the returned evidence. To run the automated real-browser check instead
of a manually started frontend (leave terminal 1 running):

```bash
cd /e/Stealler/frontend
STEALLER_API_BASE_URL=http://127.0.0.1:8100 STEALLER_TEST_PORT=5175 \
  npm run test:live -- ingestion.live.spec.js
```

This intentionally makes public-webpage requests and real local-model calls.
It verifies URL-only readiness, reuse, question preservation, and cited answers.
Live screenshots/report are under ignored `frontend/test-results/live/` and can
contain source content. The full `npm run test:live` additionally checks ranking.

Direct endpoint examples (Git Bash):

```bash
curl --fail-with-body --max-time 600 http://127.0.0.1:8100/api/v1/sources/webpage \
  -H 'Content-Type: application/json' -d '{"url":"https://www.iana.org/help/example-domains"}'
curl --fail-with-body --max-time 600 http://127.0.0.1:8100/api/v1/sources/youtube \
  -H 'Content-Type: application/json' -d '{"url":"https://www.youtube.com/watch?v=rfscVS0vtbw"}'
```

## Limits

- URLs need an explicit scheme; bare domain mentions remain question text. Use percent-encoding for literal whitespace or ambiguous terminal punctuation in URLs.
- Retrieval still searches the whole stored corpus, not only the most recently submitted sources. Include the topic/title in follow-up questions; conversational memory and source filtering were not added.
- Existing English-caption selection and upstream YouTube availability restrictions remain. No audio transcription, login, paywall bypass, PDF ingestion, or browser execution was added.
- Index refresh uses existing corpus preparation/cache behavior, so changed corpora may require re-embedding existing chunks. Larger corpora take longer and retain existing index limits.
- Saved content and readiness are separate outcomes. An index failure can leave valid stored content awaiting a successful refresh.
- The UI is unchanged apart from ingestion states, source readiness, and composer guidance. No new dependency or database migration is required.

## Verification — 6 October 2026

- Complete backend suite: **473 passed**, including 42 focused API/runtime-ingestion tests. The full suite passed twice.
- Complete deterministic Edge browser suite: **48 passed** with one worker. An earlier 46-test run passed with two workers; a later concurrent pytest/browser run encountered Node allocation failures and `ERR_INSUFFICIENT_RESOURCES`. Serial execution passed without weakening assertions or guards.
- Browser response fixtures match `AnswerResult`, `IdeaRankingResult`, and `IndexedIngestionResult`.
- Production frontend build passed; `pip check` found no broken requirements.
- Real browser → Vite → FastAPI webpage ingestion returned HTTP 200, persisted the IANA page, prepared two searchable passages with the cached Sentence Transformers model, and returned HTTP 200 again with the same document reused. No source existed in that disposable database before the run.
- Independent SQLite readback verified all **870 uncompressed bytes → 463 compressed bytes**, exact zlib decompression, and matching SHA-256. Source lifecycle was `completed`.
- The subsequent real answer request preserved the question without its pasted URL and retrieved the two stored passages, but Ollama returned HTTP 500. The API correctly returned HTTP 503 / `llm_unavailable`. Ollama's own logs showed CUDA/PTX compilation and GPU-memory allocation failures. A tiny standalone diagnostic generation later succeeded, but a focused browser retry then failed before execution when its worker exited with `0xC0000409`. **A complete successful live ingestion-to-Ollama answer was not verified in this run.** No validator, driver, model configuration, or fallback was changed.
- The real YouTube endpoint was also exercised with the previously verified Python-course URL. Upstream fetching timed out and returned HTTP 502 with `error.code: timeout`; the source was durably `failed`, with no document or partial transcript stored. Successful YouTube retrieval remains covered by deterministic fake-transport tests, not a successful live fetch in this run.
- The existing user database/index and running frontend/backend were not changed by live verification. Only isolated test-owned API processes were stopped, and the two disposable databases/indexes were removed after readback.

## Files changed for this milestone

Backend:

- `backend/app/api/main.py`
- `backend/app/api/routes.py`
- `backend/app/ingestion/contracts.py` (new)
- `backend/app/retrieval/runtime.py`
- `backend/tests/test_api.py`
- `backend/tests/test_runtime_ingestion.py` (new)

Frontend and browser verification:

- `frontend/src/api.js`
- `frontend/src/main.js`
- `frontend/src/sources.js` (new)
- `frontend/src/style.css`
- `frontend/vite.config.js`
- `frontend/playwright.config.js`
- `frontend/playwright.live.config.js`
- `frontend/tests/fixtures.js`
- `frontend/tests/check_contracts.py`
- `frontend/tests/workspace.spec.js`
- `frontend/tests/workspace.live.spec.js`
- `frontend/tests/ingestion.live.spec.js` (new)

Documentation:

- `README.md`
- `docs/architecture.md`
- `docs/local_api.md`
- `docs/frontend.md`
- `docs/source_ingestion_api.md` (new)

Pre-existing uncommitted frontend/docs work was preserved. No dependency files,
database schema, ingestion/extraction implementation, evidence renderer, or
network-guard fixture was changed for this milestone.
