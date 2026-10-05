import sys
import os
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from app.retrieval.contracts import IntelligenceError
from app.retrieval.embeddings import SentenceTransformerEmbeddings


def stub_model(monkeypatch):
    model = MagicMock()
    model.max_seq_length = 30
    model.tokenizer.side_effect = lambda text, **options: {"input_ids": list(range(len(text) + 2))}
    model.get_sentence_embedding_dimension.return_value = 2
    model.get_embedding_dimension.return_value = 2
    model.__getitem__.return_value.auto_model.config._commit_hash = "resolved-model-commit"
    model.encode.side_effect = lambda texts, **kwargs: np.array([[3., 4.] for _ in texts], dtype=np.float32)
    constructor = MagicMock(return_value=model)
    monkeypatch.setitem(sys.modules, "sentence_transformers", SimpleNamespace(SentenceTransformer=constructor))
    monkeypatch.setitem(sys.modules, "huggingface_hub", SimpleNamespace(
        constants=SimpleNamespace(HF_HUB_OFFLINE=False), try_to_load_from_cache=lambda *args, **kwargs: None,
    ))
    monkeypatch.setattr("app.retrieval.embeddings.version", lambda _: "test-version")
    return model, constructor


def test_embedding_generation_and_safe_offline_defaults(monkeypatch):
    model, constructor = stub_model(monkeypatch)
    provider = SentenceTransformerEmbeddings("test-model", revision="fixed-commit")
    matrix = provider.embed_documents(["Python", "Education"])
    assert matrix.shape == (2, 2) and np.allclose(np.linalg.norm(matrix, axis=1), 1)
    assert provider.embed_query("Question").shape == (1, 2)
    kwargs = constructor.call_args.kwargs
    assert kwargs["local_files_only"] is True and kwargs["trust_remote_code"] is False and kwargs["token"] is False
    assert kwargs["model_kwargs"]["use_safetensors"] is True and kwargs["revision"] == "fixed-commit"
    assert model.encode.call_args.kwargs["prompt"] == "" and model.encode.call_args.kwargs["normalize_embeddings"] is True
    assert provider.identity["resolved_revision"] == "resolved-model-commit"


def test_model_download_is_explicit(monkeypatch):
    _, constructor = stub_model(monkeypatch)
    SentenceTransformerEmbeddings(allow_download=True).embed_query("Question")
    assert constructor.call_args.kwargs["local_files_only"] is False


def test_long_input_never_silently_truncated(monkeypatch):
    model, _ = stub_model(monkeypatch)
    provider = SentenceTransformerEmbeddings()
    with pytest.raises(IntelligenceError, match="truncation"):
        provider.embed_documents(["x" * 31])
    model.encode.assert_not_called()
    assert model.tokenizer.call_args.kwargs["truncation"] is False


def test_model_unavailable_has_clear_safe_error(monkeypatch):
    _, constructor = stub_model(monkeypatch)
    constructor.side_effect = OSError("private local cache path")
    with pytest.raises(IntelligenceError) as error:
        SentenceTransformerEmbeddings().embed_query("Question")
    assert error.value.code == "embedding_unavailable" and "private" not in str(error.value)


@pytest.mark.parametrize("bad", [np.array([[1., float("nan")]]), np.array([[1., 1.], [1., 1.]]), np.array([[0., 0.]])])
def test_bad_model_vectors_rejected(monkeypatch, bad):
    model, _ = stub_model(monkeypatch)
    model.encode.side_effect = None
    model.encode.return_value = bad
    with pytest.raises(IntelligenceError):
        SentenceTransformerEmbeddings().embed_query("Question")


def test_offline_loading_blocks_ancillary_hub_calls_and_restores_policy(monkeypatch):
    model, constructor = stub_model(monkeypatch)
    monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)
    constants = sys.modules["huggingface_hub"].constants

    def construct(*args, **kwargs):
        assert constants.HF_HUB_OFFLINE is True and os.environ["HF_HUB_OFFLINE"] == "1"
        return model

    constructor.side_effect = construct
    SentenceTransformerEmbeddings().embed_query("Question")
    assert constants.HF_HUB_OFFLINE is False and "HF_HUB_OFFLINE" not in os.environ


def test_failed_offline_load_restores_policy(monkeypatch):
    _, constructor = stub_model(monkeypatch)
    monkeypatch.setenv("HF_HUB_OFFLINE", "0")
    constants = sys.modules["huggingface_hub"].constants
    constructor.side_effect = OSError
    with pytest.raises(IntelligenceError):
        SentenceTransformerEmbeddings().embed_query("Question")
    assert constants.HF_HUB_OFFLINE is False and os.environ["HF_HUB_OFFLINE"] == "0"
