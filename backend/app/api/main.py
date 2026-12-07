"""FastAPI application factory and localhost-only Uvicorn entry point."""

from contextlib import asynccontextmanager
from typing import Callable

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.api.config import ApiSettings
from app.api.routes import router
from app.core.errors import ConflictError, NotFoundError, SchemaVersionError, SteallerError, StorageError
from app.retrieval.runtime import IntelligenceRuntime, IntelligenceRuntimeConfig, create_intelligence_runtime

RuntimeFactory = Callable[[IntelligenceRuntimeConfig], IntelligenceRuntime]


def create_app(
    settings: ApiSettings | None = None,
    *,
    runtime_factory: RuntimeFactory = create_intelligence_runtime,
) -> FastAPI:
    """Create an app; expensive providers and index are initialized only in lifespan."""
    settings = settings or ApiSettings.from_environment()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if not settings.runtime.ollama_model:
            raise RuntimeError("Set STEALLER_OLLAMA_MODEL to an installed local model before starting the API.")
        runtime = runtime_factory(settings.runtime)
        app.state.intelligence = runtime
        try:
            recover = getattr(runtime, "recover_incomplete_conversations", None)
            if recover is not None:
                recover()
            yield
        finally:
            app.state.intelligence = None
            runtime.close()

    app = FastAPI(
        title="STEALLER Local Intelligence API",
        version="1.0.0",
        description="Loopback-only access to grounded local knowledge and idea-ranking services.",
        lifespan=lifespan,
    )
    app.include_router(router)

    @app.exception_handler(SteallerError)
    async def handle_service_error(_: Request, error: SteallerError) -> JSONResponse:
        code = "not_found" if isinstance(error, NotFoundError) else getattr(error, "code", "local_service_error")
        status = 404 if isinstance(error, NotFoundError) else 409 if isinstance(error, ConflictError) else 503 if isinstance(error, (StorageError, SchemaVersionError)) or code in {
            "llm_unavailable", "embedding_unavailable", "llm_model_missing", "embedding_model_missing", "runtime_busy",
        } else 502
        return JSONResponse(
            status_code=status,
            content={"code": code, "message": "The local service could not complete the request."},
        )

    return app


_settings = ApiSettings.from_environment()
app = create_app(_settings)


def run() -> None:
    """Start only on IPv4 loopback; use `uvicorn app.api.main:app` similarly."""
    import uvicorn

    uvicorn.run("app.api.main:app", host="127.0.0.1", port=_settings.port, reload=False)
