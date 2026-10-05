"""Sentence Transformers is an adapter, not a dependency of business contracts."""

from collections.abc import Sequence
from contextlib import contextmanager
from importlib.metadata import version
import os
from pathlib import Path
from threading import RLock
from typing import Protocol

import numpy as np

from app.retrieval.contracts import IntelligenceError

_MODEL_LOAD_LOCK = RLock()


@contextmanager
def _model_network_policy(allow_download: bool):
    """Also suppress ancillary Hub requests when a model is loaded offline.

    Model loading is synchronous and serialized because the Hub's offline switch
    is process-wide. Restore the caller's setting after the model is loaded.
    """
    with _MODEL_LOAD_LOCK:
        previous_env = os.environ.get("HF_HUB_OFFLINE")
        os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
        os.environ.setdefault("HF_HUB_DISABLE_IMPLICIT_TOKEN", "1")
        if not allow_download:
            os.environ["HF_HUB_OFFLINE"] = "1"
        try:
            from huggingface_hub import constants

            previous_flag = constants.HF_HUB_OFFLINE
            if not allow_download:
                constants.HF_HUB_OFFLINE = True
            try:
                yield
            finally:
                constants.HF_HUB_OFFLINE = previous_flag
        finally:
            if previous_env is None:
                os.environ.pop("HF_HUB_OFFLINE", None)
            else:
                os.environ["HF_HUB_OFFLINE"] = previous_env


class EmbeddingProvider(Protocol):
    @property
    def identity(self) -> dict[str, str | int]: ...
    def fits(self, text: str, *, query: bool = False) -> bool: ...
    def embed_documents(self, texts: Sequence[str]) -> np.ndarray: ...
    def embed_query(self, text: str) -> np.ndarray: ...


def unit_vectors(values: np.ndarray, *, rows: int | None = None) -> np.ndarray:
    matrix = np.asarray(values, dtype=np.float32)
    if (matrix.ndim != 2 or matrix.shape[1] < 1 or matrix.shape[1] > 16384
            or rows is not None and matrix.shape[0] != rows or not np.isfinite(matrix).all()):
        raise IntelligenceError("invalid_embeddings", "Embedding provider returned invalid vectors.")
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    if not np.isfinite(norms).all() or (norms == 0).any():
        raise IntelligenceError("invalid_embeddings", "Embedding provider returned nonfinite or zero vectors.")
    return np.ascontiguousarray(matrix / norms, dtype=np.float32)


class SentenceTransformerEmbeddings:
    def __init__(
        self, model: str = "sentence-transformers/all-MiniLM-L6-v2", *, revision: str | None = None,
        allow_download: bool = False, cache_folder: str = "data/models", device: str = "cpu",
    ) -> None:
        if not model.strip():
            raise ValueError("An embedding model is required.")
        self.model_name, self.revision = model, revision
        self.allow_download, self.cache_folder, self.device = allow_download, cache_folder, device
        self._model = None
        self._resolved_revision = "local/unresolved"

    def _load(self):
        if self._model is None:
            try:
                with _model_network_policy(self.allow_download):
                    from sentence_transformers import SentenceTransformer
                    from huggingface_hub import try_to_load_from_cache

                    self._model = SentenceTransformer(
                        self.model_name, revision=self.revision, cache_folder=self.cache_folder, device=self.device,
                        local_files_only=not self.allow_download, trust_remote_code=False,
                        model_kwargs={"use_safetensors": True}, token=False,
                    )
                    try:
                        cached_config = try_to_load_from_cache(self.model_name, "config.json", cache_dir=self.cache_folder, revision=self.revision or "main")
                        if isinstance(cached_config, str):
                            parts = Path(cached_config).parts
                            self._resolved_revision = parts[parts.index("snapshots") + 1]
                    except (ValueError, IndexError):
                        pass  # Explicit local model paths have no immutable Hub revision.
            except Exception:
                raise IntelligenceError(
                    "embedding_unavailable", "Cannot load embedding model; install the intelligence extra and explicitly download/cache the model.",
                ) from None
        return self._model

    @property
    def identity(self) -> dict[str, str | int]:
        model = self._load()
        config = getattr(getattr(model[0], "auto_model", None), "config", None)
        dimension = getattr(model, "get_embedding_dimension", None) or model.get_sentence_embedding_dimension
        return {
            "provider": "sentence-transformers", "library_version": version("sentence-transformers"),
            "model": self.model_name, "revision": self.revision or "default",
            "resolved_revision": getattr(config, "_commit_hash", None) or self._resolved_revision,
            "dimension": int(dimension()), "max_tokens": int(model.max_seq_length),
            "encoding": "encode-no-prompt-normalized-v1",
        }

    def fits(self, text: str, *, query: bool = False) -> bool:
        model = self._load()
        try:
            ids = model.tokenizer(text, add_special_tokens=True, truncation=False)["input_ids"]
            return len(ids) <= model.max_seq_length
        except Exception:
            raise IntelligenceError("embedding_failed", "The configured model does not provide compatible text tokenization.") from None

    def embed_documents(self, texts: Sequence[str]) -> np.ndarray:
        if not texts or any(not self.fits(text) for text in texts):
            raise IntelligenceError("embedding_input_limit", "Embedding input exceeds the model token limit; no silent truncation is allowed.")
        try:
            values = self._load().encode(
                list(texts), batch_size=32, show_progress_bar=False, convert_to_numpy=True,
                normalize_embeddings=True, prompt="",
            )
            return unit_vectors(values, rows=len(texts))
        except IntelligenceError:
            raise
        except Exception:
            raise IntelligenceError("embedding_failed", "Local embedding generation failed.") from None

    def embed_query(self, text: str) -> np.ndarray:
        return self.embed_documents([text])
