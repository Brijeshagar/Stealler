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
