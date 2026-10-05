from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy import MetaData, Table, inspect, select

from app.core.errors import ContentIntegrityError
from app.core.normalization import content_hash
from app.core.types import SourceStatus, SourceType, utc_now
from app.db.database import Database
from app.db.models import Document, Source
from app.domain.sources import SourceService


def make_v1_database(path: Path, *, corrupt: bool = False) -> Database:
    database = Database(path)
    original = "# Original\n\nA café article.\n```python\ndef f():\n    return 1\n```\n"
    now = utc_now()
    with database.engine.begin() as connection:
        Source.__table__.create(connection)
        connection.exec_driver_sql("""
            CREATE TABLE documents (
                id VARCHAR(36) PRIMARY KEY, source_id VARCHAR(36) NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
                version INTEGER NOT NULL, content TEXT NOT NULL, content_hash VARCHAR(64) NOT NULL,
                title TEXT, language VARCHAR(35), mime_type VARCHAR(255) NOT NULL,
                extractor_name VARCHAR(100) NOT NULL, extractor_version VARCHAR(100),
                metadata JSON NOT NULL, locations JSON NOT NULL, is_active BOOLEAN NOT NULL,
                extracted_at DATETIME NOT NULL, created_at DATETIME NOT NULL,
                UNIQUE(source_id, version), UNIQUE(source_id, content_hash)
            )
        """)
        connection.exec_driver_sql("CREATE UNIQUE INDEX uq_active_document ON documents(source_id) WHERE is_active = 1")
        legacy = Table("documents", MetaData(), autoload_with=connection)
        for number in (1, 2):
            digest = content_hash(original)
            connection.execute(Source.__table__.insert().values(
                id=f"source-{number}", source_type=SourceType.TXT, file_identity=f"upload:{number}",
                status=SourceStatus.COMPLETED, content_hash=digest, extracted_at=now,
                metadata={"owner": number}, created_at=now, updated_at=now,
            ))
            connection.execute(legacy.insert().values(
                id=f"document-{number}", source_id=f"source-{number}", version=1, content=original,
                content_hash="a" * 64 if corrupt else digest, title=f"Title {number}", language="en",
                mime_type="text/plain", extractor_name="manual", extractor_version="1",
                metadata={"origin": number}, locations=[{"start_offset": 0, "end_offset": 10, "page_number": 1}],
                is_active=True, extracted_at=now.replace(tzinfo=None), created_at=now.replace(tzinfo=None),
            ))
        connection.exec_driver_sql("PRAGMA user_version = 1")
    return database


def test_v1_migration_preserves_text_identity_provenance_and_reduces_copies(tmp_path: Path) -> None:
    database = make_v1_database(tmp_path / "legacy.db")
    try:
        database.initialize()
        database.initialize()
        service = SourceService(database)
        one = service.get_document("document-1")
        two = service.get_document("document-2")
        assert one.content == two.content == "# Original\n\nA café article.\n```python\ndef f():\n    return 1\n```\n"
        assert one.metadata == {"origin": 1} and two.metadata == {"origin": 2}
        assert one.source_id == "source-1" and one.version == 1 and one.is_active
        assert one.locations[0].page_number == 1
        assert service.get_source("source-2").metadata == {"owner": 2}
        with database.engine.connect() as connection:
            assert connection.exec_driver_sql("PRAGMA user_version").scalar_one() == 2
            assert connection.exec_driver_sql("SELECT count(*) FROM document_contents").scalar_one() == 1
            assert connection.exec_driver_sql("PRAGMA foreign_key_check").first() is None
            assert "content" not in {column["name"] for column in inspect(connection).get_columns("documents")}
    finally:
        database.dispose()


@pytest.mark.parametrize("reason", ["corrupt_hash", "ddl_failure"])
def test_failed_migration_restores_entire_v1_database(tmp_path: Path, reason: str) -> None:
    database = make_v1_database(tmp_path / "legacy.db", corrupt=reason == "corrupt_hash")
    try:
        if reason == "corrupt_hash":
            with pytest.raises(ContentIntegrityError):
                database.initialize()
        else:
            with patch.object(Document.__table__, "create", side_effect=RuntimeError("Interrupted rebuild")):
                with pytest.raises(RuntimeError):
                    database.initialize()
        with database.engine.connect() as connection:
            assert connection.exec_driver_sql("PRAGMA user_version").scalar_one() == 1
            assert set(inspect(connection).get_table_names()) == {"sources", "documents"}
            assert connection.exec_driver_sql("SELECT count(*) FROM documents").scalar_one() == 2
            assert connection.exec_driver_sql("SELECT content FROM documents LIMIT 1").scalar_one().startswith("# Original")
    finally:
        database.dispose()
