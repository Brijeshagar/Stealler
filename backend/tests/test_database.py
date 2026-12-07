import logging
import sqlite3
from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection

from app.core.errors import SchemaVersionError, StorageError
from app.core.types import SourceStatus, SourceType, utc_now
from app.db.database import Database
from app.db.models import Base, Document, Source
from app.db.repositories import ContentRepository, DocumentRepository, SourceRepository
from app.domain.schemas import NormalizedDocument, SourceCreate
from app.domain.sources import SourceService


def test_initialization_is_idempotent_and_schema_is_scoped(database: Database) -> None:
    database.initialize()
    with database.transaction() as session:
        assert session.execute(text("PRAGMA user_version")).scalar_one() == 5
        assert set(inspect(session.connection()).get_table_names()) == {
            "sources", "documents", "document_contents", "conversations", "conversation_messages",
            "idea_feedback", "idea_revisions", "saved_ideas",
        }
        indexes = {index["name"] for index in inspect(session.connection()).get_indexes("documents")}
        assert "uq_active_document" in indexes


def test_foreign_keys_enabled_on_every_connection(database: Database) -> None:
    with database.transaction() as first, database.transaction() as second:
        assert first.execute(text("PRAGMA foreign_keys")).scalar_one() == 1
        assert second.execute(text("PRAGMA foreign_keys")).scalar_one() == 1
        assert first.connection() is not second.connection()


def test_initialize_required(tmp_path: Path) -> None:
    database = Database(tmp_path / "not-created.db")
    try:
        with pytest.raises(StorageError, match="initialize"):
            with database.transaction():
                pass
        assert not database.path.exists()
    finally:
        database.dispose()


@pytest.mark.parametrize("version", [0, 3])
def test_unknown_schemas_refused_without_changes(tmp_path: Path, version: int) -> None:
    path = tmp_path / "unknown.db"
    connection = sqlite3.connect(path)
    try:
        connection.execute("CREATE TABLE existing_data (value TEXT)")
        connection.execute("INSERT INTO existing_data VALUES ('preserve')")
        connection.execute(f"PRAGMA user_version = {version}")
        connection.commit()
    finally:
        connection.close()
    database = Database(path)
    try:
        with pytest.raises(SchemaVersionError):
            database.initialize()
        connection = sqlite3.connect(path)
        try:
            assert connection.execute("SELECT value FROM existing_data").fetchone() == ("preserve",)
            assert connection.execute("PRAGMA user_version").fetchone() == (version,)
            assert connection.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall() == [("existing_data",)]
        finally:
            connection.close()
    finally:
        database.dispose()


def test_partial_initialization_ddl_rolls_back(tmp_path: Path) -> None:
    database = Database(tmp_path / "atomic.db")

    def fail_after_create(connection: Connection) -> None:
        connection.exec_driver_sql("CREATE TABLE incomplete (id INTEGER)")
        raise RuntimeError("Interrupted bootstrap")

    try:
        with patch.object(Base.metadata, "create_all", side_effect=fail_after_create):
            with pytest.raises(RuntimeError):
                database.initialize()
        with database.engine.connect() as connection:
            assert inspect(connection).get_table_names() == []
            assert connection.exec_driver_sql("PRAGMA user_version").scalar_one() == 0
        database.initialize()
    finally:
        database.dispose()


def test_repository_flush_does_not_commit_and_exceptions_rollback(database: Database) -> None:
    with pytest.raises(RuntimeError):
        with database.transaction(write=True) as session:
            source = SourceRepository(session).add(Source(source_type=SourceType.TXT, file_identity="rolled-back"))
            assert source.id
            observer = sqlite3.connect(database.path)
            try:
                assert observer.execute("SELECT count(*) FROM sources").fetchone() == (0,)
            finally:
                observer.close()
            raise RuntimeError("Abort unit of work")
    with database.transaction() as session:
        assert SourceRepository(session).list() == []


def test_foreign_key_rejects_orphan_and_does_not_leak_parameters(database: Database, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.ERROR)
    with pytest.raises(StorageError) as failure:
        with database.transaction(write=True) as session:
            shared = ContentRepository(session).get_or_create("PRIVATE_DOCUMENT")
            DocumentRepository(session).add(Document(
                source_id="missing", version=1, content_hash=shared.content_hash,
                mime_type="text/plain", extractor_name="manual", extracted_at=utc_now(),
            ))
    assert "PRIVATE_DOCUMENT" not in str(failure.value)
    assert "PRIVATE_DOCUMENT" not in caplog.text
    assert "rolled back" in caplog.text
    with database.transaction() as session:
        assert session.execute(text("SELECT count(*) FROM documents")).scalar_one() == 0


@pytest.mark.parametrize("assignment", [
    "status = 'invented'", "status = 'completed'", "status = 'failed'", "status = 'unsupported'",
    "source_type = 'invented'", "content_hash = 'short'", "file_identity = NULL",
])
def test_schema_constraints_reject_invalid_source_rows(database: Database, service: SourceService, assignment: str) -> None:
    source = service.create_source(SourceCreate(source_type=SourceType.TXT, file_identity="notes"))
    with pytest.raises(StorageError):
        with database.transaction(write=True) as session:
            # Assignment is a test constant, not user input.
            session.execute(text(f"UPDATE sources SET {assignment} WHERE id = :id"), {"id": source.id})
    assert service.get_source(source.id) == source


def test_unique_identity_enforced_below_service(database: Database, service: SourceService) -> None:
    service.create_source(SourceCreate(source_type=SourceType.TXT, file_identity="notes"))
    with pytest.raises(StorageError):
        with database.transaction(write=True) as session:
            SourceRepository(session).add(Source(source_type=SourceType.TXT, file_identity="notes"))
    assert len(service.list_sources()) == 1


@pytest.mark.parametrize("conflict", ["active", "version", "hash"])
def test_document_constraints_enforced_below_service(database: Database, service: SourceService, conflict: str) -> None:
    source = service.create_source(SourceCreate(source_type=SourceType.TXT, file_identity="notes"))
    service.transition_source(source.id, SourceStatus.PROCESSING)
    result = service.complete_source(source.id, NormalizedDocument(content="Original"))
    with pytest.raises(StorageError):
        with database.transaction(write=True) as session:
            shared = ContentRepository(session).get_or_create("Another")
            DocumentRepository(session).add(Document(
                source_id=source.id, version=1 if conflict == "version" else 2,
                content_hash=result.document.content_hash if conflict == "hash" else shared.content_hash,
                is_active=conflict == "active", mime_type="text/plain", extractor_name="manual", extracted_at=utc_now(),
            ))
    assert service.list_documents(source.id) == [result.document]
