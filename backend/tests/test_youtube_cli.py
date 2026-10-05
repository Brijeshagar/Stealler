import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from app.db.database import Database
from app.domain.sources import SourceService
from app.ingestion.cli import youtube_main
from tests.web_fakes import FakeTransport
from tests.youtube_fakes import URL, ingestor, responses


@pytest.mark.parametrize("options", [[], ["--allow-network", "--languages", "invalid-language-code"]])
def test_cli_rejects_missing_consent_and_bad_language_before_db(tmp_path: Path, options: list[str]) -> None:
    path = tmp_path / "absent.db"
    result = subprocess.run([sys.executable, "-c", "from app.ingestion.cli import youtube_main; raise SystemExit(youtube_main())",
                             "ingest", URL, "--path", str(path), *options], capture_output=True, text=True, timeout=20)
    assert result.returncode == 2 and not path.exists()
    assert "Traceback" not in result.stderr


def test_cli_ingest_and_offline_readback(service: SourceService, database: Database, public_dns: list[str], capsys, monkeypatch) -> None:
    pipeline = ingestor(service, FakeTransport(*responses()))
    monkeypatch.setattr(sys, "argv", ["stealler-youtube", "ingest", URL, "--allow-network", "--path", str(database.path)])
    with patch("app.ingestion.cli.YouTubeIngestionService", return_value=pipeline):
        assert youtube_main() == 0
    result = json.loads(capsys.readouterr().out)
    monkeypatch.setattr(sys, "argv", ["stealler-youtube", "show", result["source_id"], "--include-text", "--path", str(database.path)])
    assert youtube_main() == 0
    stored = json.loads(capsys.readouterr().out)
    assert stored["source"]["original_url"] == URL
    assert stored["document"]["content"] == service.get_document(result["document_id"]).content
    assert stored["document"]["locations"][0]["start_seconds"] == 0.0
