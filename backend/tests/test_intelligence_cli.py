import json
import sys
from unittest.mock import patch

import pytest

from app.retrieval.cli import main
from tests.intelligence_fakes import FakeEmbedding, FakeLLM, INTERPRETATION, add_document, answer_from_evidence


def test_cli_index_search_and_answer(service, database, monkeypatch, capsys):
    completed = add_document(service)
    with patch("app.retrieval.embeddings.SentenceTransformerEmbeddings", side_effect=lambda *a, **kw: FakeEmbedding()):
        monkeypatch.setattr(sys, "argv", ["stealler-ask", "index", "--path", str(database.path)])
        assert main() == 0
        assert json.loads(capsys.readouterr().out)["chunks"] == 1
        monkeypatch.setattr(sys, "argv", ["stealler-ask", "search", "Python", "--path", str(database.path)])
        assert main() == 0
        assert json.loads(capsys.readouterr().out)["chunks"][0]["document_id"] == completed.document.id
        monkeypatch.setattr(sys, "argv", ["stealler-ask", "ask", "Python", "--ollama-model", "test", "--path", str(database.path)])
        with patch("app.llm.providers.OllamaProvider", return_value=FakeLLM(INTERPRETATION, answer_from_evidence)):
            assert main() == 0
        result = json.loads(capsys.readouterr().out)
        assert result["status"] == "answered" and result["sources"][0]["document_id"] == completed.document.id


@pytest.mark.parametrize("arguments", [["ask", "Question"], ["ask", "--ollama-model", "test"], ["search"]])
def test_cli_requires_question_and_explicit_local_model(monkeypatch, arguments):
    monkeypatch.delenv("STEALLER_OLLAMA_MODEL", raising=False)
    monkeypatch.setattr(sys, "argv", ["stealler-ask", *arguments])
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2


def test_cli_optional_run_record_never_overwrites(service, database, tmp_path, monkeypatch, capsys):
    add_document(service)
    path = tmp_path / "run.json"
    monkeypatch.setattr(sys, "argv", ["stealler-ask", "search", "Python", "--path", str(database.path), "--output", str(path)])
    with patch("app.retrieval.embeddings.SentenceTransformerEmbeddings", return_value=FakeEmbedding()):
        assert main() == 0
        original = path.read_bytes()
        assert main() == 1 and path.read_bytes() == original


def test_cli_embedding_missing_safe_error(service, database, monkeypatch, capsys):
    add_document(service)
    from app.retrieval.contracts import IntelligenceError
    monkeypatch.setattr(sys, "argv", ["stealler-ask", "index", "--path", str(database.path)])
    with patch("app.retrieval.embeddings.SentenceTransformerEmbeddings", side_effect=IntelligenceError("embedding_unavailable", "Model unavailable")):
        assert main() == 1
    assert json.loads(capsys.readouterr().out)["error_code"] == "embedding_unavailable"
