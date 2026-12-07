from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy import MetaData, Table, inspect, select

from app.core.errors import ContentIntegrityError
from app.core.normalization import content_hash
from app.core.types import SourceStatus, SourceType, utc_now
from app.db.database import Database
from app.db.models import Conversation, ConversationMessage, Document, IdeaFeedback, IdeaRevision, Source, StoredContent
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
            assert connection.exec_driver_sql("PRAGMA user_version").scalar_one() == 5
            assert connection.exec_driver_sql("SELECT count(*) FROM document_contents").scalar_one() == 1
            assert connection.exec_driver_sql("PRAGMA foreign_key_check").first() is None
            assert {"conversations", "conversation_messages", "idea_feedback", "idea_revisions", "saved_ideas"} <= set(inspect(connection).get_table_names())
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


def test_v2_migration_adds_conversations_without_changing_sources(tmp_path: Path) -> None:
    database = Database(tmp_path / "v2.db")
    try:
        with database.engine.begin() as connection:
            Source.__table__.create(connection)
            StoredContent.__table__.create(connection)
            Document.__table__.create(connection)
            connection.exec_driver_sql("PRAGMA user_version = 2")
        database.initialize()
        with database.engine.connect() as connection:
            assert connection.exec_driver_sql("PRAGMA user_version").scalar_one() == 5
            assert set(inspect(connection).get_table_names()) == {
                "sources", "documents", "document_contents", "conversations", "conversation_messages",
                "idea_feedback", "idea_revisions", "saved_ideas",
            }
            assert connection.exec_driver_sql("PRAGMA foreign_key_check").first() is None
    finally:
        database.dispose()


def test_failed_v2_conversation_migration_rolls_back(tmp_path: Path) -> None:
    database = Database(tmp_path / "v2.db")
    try:
        with database.engine.begin() as connection:
            Source.__table__.create(connection)
            StoredContent.__table__.create(connection)
            Document.__table__.create(connection)
            connection.exec_driver_sql("PRAGMA user_version = 2")
        with patch.object(ConversationMessage.__table__, "create", side_effect=RuntimeError("migration stopped")):
            with pytest.raises(RuntimeError):
                database.initialize()
        with database.engine.connect() as connection:
            assert connection.exec_driver_sql("PRAGMA user_version").scalar_one() == 2
            assert set(inspect(connection).get_table_names()) == {"sources", "documents", "document_contents"}
    finally:
        database.dispose()


def _make_v3_database(path: Path) -> Database:
    from app.core.types import ConversationMessageRole, ConversationMessageStatus, ConversationMode

    database = Database(path)
    now = utc_now()
    digest = content_hash("Existing v3 knowledge content.")
    with database.engine.begin() as connection:
        Source.__table__.create(connection)
        StoredContent.__table__.create(connection)
        Document.__table__.create(connection)
        Conversation.__table__.create(connection)
        ConversationMessage.__table__.create(connection)
        connection.execute(Source.__table__.insert().values(
            id="src-v3", source_type=SourceType.WEBSITE, original_url="https://example.com/v3",
            canonical_url="https://example.com/v3", title="Existing v3 Source",
            status=SourceStatus.COMPLETED, content_hash=digest, extracted_at=now,
            metadata={}, created_at=now, updated_at=now,
        ))
        connection.execute(Conversation.__table__.insert().values(
            id="conv-v3", title="Existing v3 Ideas", mode=ConversationMode.IDEAS,
            created_at=now, updated_at=now,
        ))
        connection.execute(ConversationMessage.__table__.insert().values(
            id="msg-v3", conversation_id="conv-v3", role=ConversationMessageRole.ASSISTANT,
            content="1. Existing idea", created_at=now,
            completion_status=ConversationMessageStatus.COMPLETED,
            result_json={"status": "ranked", "ranked_ideas": [{"rank": 1, "aggregate_score": 4.0, "idea": {"title": "Existing idea"}}]},
            source_refs=[],
        ))
        connection.exec_driver_sql("PRAGMA user_version = 3")
    return database


def test_v3_migration_adds_idea_feedback_and_preserves_existing_data(tmp_path: Path) -> None:
    database = _make_v3_database(tmp_path / "v3.db")
    try:
        database.initialize()
        database.initialize()
        with database.engine.connect() as connection:
            assert connection.exec_driver_sql("PRAGMA user_version").scalar_one() == 5
            assert set(inspect(connection).get_table_names()) == {
                "sources", "documents", "document_contents", "conversations", "conversation_messages",
                "idea_feedback", "idea_revisions", "saved_ideas",
            }
            assert connection.exec_driver_sql("SELECT title FROM sources WHERE id='src-v3'").scalar_one() == "Existing v3 Source"
            assert connection.exec_driver_sql("SELECT title FROM conversations WHERE id='conv-v3'").scalar_one() == "Existing v3 Ideas"
            assert connection.exec_driver_sql("SELECT content FROM conversation_messages WHERE id='msg-v3'").scalar_one() == "1. Existing idea"
            assert connection.exec_driver_sql("PRAGMA foreign_key_check").first() is None
    finally:
        database.dispose()


def test_failed_v3_idea_feedback_migration_rolls_back(tmp_path: Path) -> None:
    database = _make_v3_database(tmp_path / "v3_fail.db")
    try:
        with patch.object(IdeaFeedback.__table__, "create", side_effect=RuntimeError("feedback DDL stopped")):
            with pytest.raises(RuntimeError):
                database.initialize()
        with database.engine.connect() as connection:
            assert connection.exec_driver_sql("PRAGMA user_version").scalar_one() == 3
            assert set(inspect(connection).get_table_names()) == {
                "sources", "documents", "document_contents", "conversations", "conversation_messages",
            }
            assert connection.exec_driver_sql("SELECT count(*) FROM conversations").scalar_one() == 1
    finally:
        database.dispose()


def _make_v4_database(path: Path) -> Database:
    database = _make_v3_database(path)
    now = utc_now()
    with database.engine.begin() as connection:
        IdeaFeedback.__table__.create(connection)
        connection.execute(IdeaFeedback.__table__.insert().values(
            id="fb-v4", conversation_id="conv-v3", message_id="msg-v3", idea_id="legacy-v4-idea",
            rating=4, tags=["Good potential"], comment="Keep during v5 upgrade.",
            created_at=now, updated_at=now,
        ))
        connection.exec_driver_sql("PRAGMA user_version = 4")
    return database


def test_v4_migration_adds_idea_revisions_and_saved_ideas_preserving_feedback(tmp_path: Path) -> None:
    database = _make_v4_database(tmp_path / "v4.db")
    try:
        database.initialize()
        database.initialize()
        with database.engine.connect() as connection:
            assert connection.exec_driver_sql("PRAGMA user_version").scalar_one() == 5
            assert set(inspect(connection).get_table_names()) == {
                "sources", "documents", "document_contents", "conversations", "conversation_messages",
                "idea_feedback", "idea_revisions", "saved_ideas",
            }
            assert connection.exec_driver_sql("SELECT comment FROM idea_feedback WHERE id='fb-v4'").scalar_one() == "Keep during v5 upgrade."
            assert connection.exec_driver_sql("SELECT title FROM conversations WHERE id='conv-v3'").scalar_one() == "Existing v3 Ideas"
            assert connection.exec_driver_sql("PRAGMA foreign_key_check").first() is None
    finally:
        database.dispose()


def test_failed_v4_refinement_migration_rolls_back(tmp_path: Path) -> None:
    database = _make_v4_database(tmp_path / "v4_fail.db")
    try:
        with patch.object(IdeaRevision.__table__, "create", side_effect=RuntimeError("revision DDL stopped")):
            with pytest.raises(RuntimeError):
                database.initialize()
        with database.engine.connect() as connection:
            assert connection.exec_driver_sql("PRAGMA user_version").scalar_one() == 4
            assert set(inspect(connection).get_table_names()) == {
                "sources", "documents", "document_contents", "conversations", "conversation_messages", "idea_feedback",
            }
            assert connection.exec_driver_sql("SELECT count(*) FROM idea_feedback").scalar_one() == 1
    finally:
        database.dispose()
