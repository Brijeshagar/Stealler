import subprocess
import sys
from pathlib import Path


def test_cli_initializes_windows_friendly_path_idempotently(tmp_path: Path) -> None:
    path = tmp_path / "knowledge café" / "stealler.db"
    command = [sys.executable, "-m", "app.db.cli", "init", "--path", str(path)]
    for _ in range(2):
        result = subprocess.run(command, capture_output=True, text=True, timeout=20)
        assert result.returncode == 0, result.stderr
        assert "Database ready:" in result.stdout
    assert path.is_file()


def test_cli_reports_invalid_database(tmp_path: Path) -> None:
    path = tmp_path / "invalid.db"
    path.write_text("not a SQLite database", encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-m", "app.db.cli", "init", "--path", str(path)],
        capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 1
    assert "Cannot initialize SQLite" in result.stderr
    assert "Traceback" not in result.stderr
    assert path.read_text(encoding="utf-8") == "not a SQLite database"
