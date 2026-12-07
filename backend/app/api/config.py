"""Environment-backed settings for the loopback-only API process."""

import os
from dataclasses import dataclass
from pathlib import Path

from app.retrieval.runtime import IntelligenceRuntimeConfig


@dataclass(frozen=True)
class ApiSettings:
    runtime: IntelligenceRuntimeConfig
    port: int = 8000

    @classmethod
    def from_environment(cls) -> "ApiSettings":
        port = int(os.environ.get("STEALLER_API_PORT", "8000"))
        if not 1 <= port <= 65535:
            raise ValueError("STEALLER_API_PORT must be between 1 and 65535.")
        allow_download = os.environ.get("STEALLER_ALLOW_MODEL_DOWNLOAD", "false").strip().lower() in {"1", "true", "yes"}
        return cls(
            runtime=IntelligenceRuntimeConfig(
                database_path=Path(os.environ.get("STEALLER_DB_PATH", "data/stealler.db")),
                index_path=Path(os.environ["STEALLER_INDEX_PATH"]) if os.environ.get("STEALLER_INDEX_PATH") else None,
                embedding_model=os.environ.get("STEALLER_EMBEDDING_MODEL", "sentence-transformers/all-MiniLM-L6-v2"),
                embedding_revision=os.environ.get("STEALLER_EMBEDDING_REVISION"),
                model_cache=Path(os.environ.get("STEALLER_MODEL_CACHE", "data/models")),
                allow_model_download=allow_download,
                ollama_model=os.environ.get("STEALLER_OLLAMA_MODEL"),
                ollama_url=os.environ.get("STEALLER_OLLAMA_URL", "http://127.0.0.1:11434"),
                timeout_seconds=float(os.environ.get("STEALLER_OLLAMA_TIMEOUT", "120")),
                output_tokens=int(os.environ.get("STEALLER_OLLAMA_OUTPUT_TOKENS", "3000")),
                context_characters=int(os.environ.get("STEALLER_CONTEXT_CHARACTERS", "8000")),
                context_tokens=int(os.environ.get("STEALLER_OLLAMA_CONTEXT_TOKENS", "8192")),
                retrieval_mode=os.environ.get("STEALLER_RETRIEVAL_MODE", "hybrid"),
                rrf_semantic_weight=float(os.environ.get("STEALLER_RRF_SEMANTIC_WEIGHT", "1")),
                rrf_keyword_weight=float(os.environ.get("STEALLER_RRF_KEYWORD_WEIGHT", "1")),
                rrf_constant=int(os.environ.get("STEALLER_RRF_CONSTANT", "60")),
            ),
            port=port,
        )
