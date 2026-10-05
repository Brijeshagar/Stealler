# Local FastAPI adapter

The API exposes STEALLER's existing synchronous intelligence services. It does not implement retrieval, prompting, evaluation, ranking, or evidence validation itself.

## Local-only operation

The supported launcher binds only to `127.0.0.1`; no authentication or permissive CORS policy is configured. Keep the API on loopback because responses may contain private stored context and provenance. Do not put it behind a public interface or change its bind address without first designing access control.

Install the existing intelligence extras and API adapter, set the local Ollama model, then run:

```powershell
python -m pip install -e ".[intelligence,api]"
$env:STEALLER_OLLAMA_MODEL = "qwen3:8b"
stealler-api
```

The default database, model cache, and Ollama URL are `data/stealler.db`, `data/models`, and `http://127.0.0.1:11434`. Override them with `STEALLER_DB_PATH`, `STEALLER_INDEX_PATH`, `STEALLER_MODEL_CACHE`, `STEALLER_EMBEDDING_MODEL`, `STEALLER_EMBEDDING_REVISION`, `STEALLER_ALLOW_MODEL_DOWNLOAD`, `STEALLER_OLLAMA_URL`, `STEALLER_OLLAMA_TIMEOUT`, `STEALLER_OLLAMA_OUTPUT_TOKENS`, `STEALLER_CONTEXT_CHARACTERS`, and `STEALLER_API_PORT`. Model downloads default to disabled. The port defaults to 8000; the host remains fixed to loopback.

The equivalent ASGI import target is `app.api.main:app`. The application factory delays database, embedding, semantic-index, and Ollama construction until lifespan startup; it reuses those resources between calls and disposes the database on shutdown.

## Endpoints

- `GET /api/v1/health` reports ready after application startup initialized the database and semantic index. It does not probe Ollama.
- `POST /api/v1/answer` accepts the existing `RetrievalQuery` JSON fields (`text`, optional `top_k`, and optional `min_score`) and returns `AnswerResult`.
- `POST /api/v1/ideas/rank` accepts the same query fields and optional normalized `weights` (`novelty`, `feasibility`, `value_impact`). It runs the existing retrieval → idea generation → evaluation → deterministic ranking pipeline and returns `IdeaRankingResult`, including scores, explanations, evidence, sources, context, and trade-offs.

Invalid requests use FastAPI's HTTP 422 validation response. Failed local-provider calls return the corresponding structured result with HTTP 502 or 503; unexpected stack traces are not returned. Sync route functions keep the existing blocking providers out of the async event loop by letting FastAPI execute them in its worker pool.

## Offline tests on Windows

Run from the repository root in Git Bash (the virtual environment must already exist):

```bash
./.venv/Scripts/python.exe -m pip install -e '.[test,intelligence,api]'
./.venv/Scripts/python.exe -m pytest backend/tests/test_api.py -q
./.venv/Scripts/python.exe -m pytest backend/tests/test_youtube_ingestion.py::test_library_extraction_persistence_compression_and_reopen -vv
./.venv/Scripts/python.exe -m pytest -q
```

API tests inject a fake runtime through `create_app(..., runtime_factory=...)`.
Real database/runtime composition, Sentence Transformers, and Ollama constructors
are forbidden in these adapter tests; the successful-request tests use the
existing fake providers with disposable SQLite databases and real retrieval logic.
Invalid-request tests assert HTTP 422 without calling answer or ranking services.

On Windows, asyncio's internal wakeup socket pair uses a loopback connection.
Creating it after the network guard is installed fails before FastAPI lifespan
startup, even with a fake runtime. The API fixture prepares a selector event loop
through `network_guard_setup` before the guard, then supplies it through
TestClient's `loop_factory`. The guard remains active during lifespan, requests,
and shutdown; no destination is allowlisted. A regression test checks loopback,
external connections, and DNS from lifespan and a request handler. Production
event-loop policy and runtime construction are unchanged.

If a Windows temporary-directory permission error recurs, retain the traceback
and isolate the reported test with `-vv --tb=long`. A `tmp_path` setup or pytest
cleanup failure is not by itself evidence of an ingestion bug; do not change
YouTube logic or disable the network guard to work around it.

## Real local smoke check

This is separate from the offline pytest suite and requires a running Ollama with
`qwen3:8b`, the cached embedding model, and an already populated database. In one
Git Bash terminal:

```bash
STEALLER_OLLAMA_MODEL=qwen3:8b STEALLER_ALLOW_MODEL_DOWNLOAD=false STEALLER_OLLAMA_TIMEOUT=180 \
  ./.venv/Scripts/stealler-api.exe
```

In another terminal:

```bash
curl --fail-with-body http://127.0.0.1:8000/api/v1/health
curl --fail-with-body --max-time 300 http://127.0.0.1:8000/api/v1/answer \
  -H 'Content-Type: application/json' \
  -d '{"text":"Why are example.com and example.org reserved, and can I register them?","top_k":3}'
curl --fail-with-body --max-time 600 http://127.0.0.1:8000/api/v1/ideas/rank \
  -H 'Content-Type: application/json' \
  -d '{"text":"Generate and rank three distinct applications of the IANA example-domain guidance: a documentation linter, a classroom exercise, and a production dependency monitor.","top_k":3,"min_score":0.1}'
```

These example questions require the IANA example-domains page in the database;
otherwise choose questions supported by your stored sources. Check for
`success: true`, grounded citations, and (for ranking) 1–5 evaluation scores.
Model responses remain subject to the existing validation and may vary. Stop the
API with Ctrl+C when finished. For an isolated check, set `STEALLER_DB_PATH` and
`STEALLER_INDEX_PATH` to a disposable database copy and its separate index.

Verification on Windows: 11 API tests, 109 YouTube tests, and the complete
442-test suite passed. Real loopback HTTP calls with the production runtime,
cached embeddings, FAISS, and `qwen3:8b` returned health 200, invalid-input 422,
an attributed answer (200), and three evaluated/ranked ideas (200). A broader
initial ranking request returned `duplicate_ideas` (502); the existing validator
was retained and the distinct-use-case request above passed. The prior YouTube
permission error did not recur in isolated tests or complete-suite cleanup, so
its original setup-versus-cleanup stage could not be established without the
original traceback. No YouTube or other production code was changed.
