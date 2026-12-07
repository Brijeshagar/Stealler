"""Database ownership and explicit commit/rollback boundaries."""

import logging
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import create_engine, event, inspect
from sqlalchemy.engine import Connection, URL
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy.pool import ConnectionPoolEntry

from app.core.errors import SchemaVersionError, StorageError
from app.db.models import Base
from app.db.migrations import migrate_v1_to_v2, migrate_v2_to_v3, migrate_v3_to_v4, migrate_v4_to_v5

logger = logging.getLogger(__name__)
SCHEMA_VERSION = 5
SCHEMA_V2_TABLES = {"sources", "documents", "document_contents"}
SCHEMA_V3_TABLES = SCHEMA_V2_TABLES | {"conversations", "conversation_messages"}
SCHEMA_V4_TABLES = SCHEMA_V3_TABLES | {"idea_feedback"}


def _configure_connection(dbapi_connection: sqlite3.Connection, _: ConnectionPoolEntry) -> None:
    # SQLAlchemy owns BEGIN, including SELECT and DDL, on every Python version.
    dbapi_connection.isolation_level = None
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys = ON")
        cursor.execute("PRAGMA busy_timeout = 5000")
        # Scrub deleted plaintext pages during migration and deletion.
        cursor.execute("PRAGMA secure_delete = ON")
    finally:
        cursor.close()


def _begin_transaction(connection: Connection) -> None:
    # Reserve the writer before reading status/version to prevent read-modify-write races.
    statement = "BEGIN IMMEDIATE" if connection.get_execution_options().get("sqlite_write") else "BEGIN"
    connection.exec_driver_sql(statement)


def _log_database_failure(error: SQLAlchemyError) -> None:
    # Never log exception text: it may contain SQL parameter values and private documents.
    logger.error("Database transaction failed (%s); rolled back", type(error).__name__)


class Database:
    """One file-backed database. Call initialize() before using transactions."""

    def __init__(self, path: str | Path = "data/stealler.db") -> None:
        self.path = Path(path).expanduser().resolve()
        self._initialized = False
        self.engine = create_engine(
            URL.create("sqlite+pysqlite", database=str(self.path)),
            connect_args={"timeout": 5},
            hide_parameters=True,
        )
        event.listen(self.engine, "connect", _configure_connection)
        event.listen(self.engine, "begin", _begin_transaction)

    def initialize(self) -> None:
        """Initialize v3, or transactionally migrate recognized earlier schemas."""
        self._initialized = False
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.engine.connect().execution_options(sqlite_write=True) as connection:
                with connection.begin():
                    version = connection.exec_driver_sql("PRAGMA user_version").scalar_one()
                    tables = set(inspect(connection).get_table_names())
                    expected = set(Base.metadata.tables)
                    if version == 0 and not tables:
                        Base.metadata.create_all(connection)
                        connection.exec_driver_sql(f"PRAGMA user_version = {SCHEMA_VERSION}")
                    elif version == 1 and tables == {"sources", "documents"}:
                        migrate_v1_to_v2(connection)
                        connection.exec_driver_sql("PRAGMA user_version = 2")
                        migrate_v2_to_v3(connection)
                        connection.exec_driver_sql("PRAGMA user_version = 3")
                        migrate_v3_to_v4(connection)
                        connection.exec_driver_sql("PRAGMA user_version = 4")
                        migrate_v4_to_v5(connection)
                        connection.exec_driver_sql("PRAGMA user_version = 5")
                        logger.info("Database migrated from schema 1 to 5")
                    elif version == 2 and tables == SCHEMA_V2_TABLES:
                        migrate_v2_to_v3(connection)
                        connection.exec_driver_sql("PRAGMA user_version = 3")
                        migrate_v3_to_v4(connection)
                        connection.exec_driver_sql("PRAGMA user_version = 4")
                        migrate_v4_to_v5(connection)
                        connection.exec_driver_sql("PRAGMA user_version = 5")
                        logger.info("Database migrated from schema 2 to 5")
                    elif version == 3 and tables == SCHEMA_V3_TABLES:
                        migrate_v3_to_v4(connection)
                        connection.exec_driver_sql("PRAGMA user_version = 4")
                        migrate_v4_to_v5(connection)
                        connection.exec_driver_sql("PRAGMA user_version = 5")
                        logger.info("Database migrated from schema 3 to 5")
                    elif version == 4 and tables == SCHEMA_V4_TABLES:
                        migrate_v4_to_v5(connection)
                        connection.exec_driver_sql("PRAGMA user_version = 5")
                        logger.info("Database migrated from schema 4 to 5")
                    elif version != SCHEMA_VERSION or tables != expected:
                        raise SchemaVersionError(
                            "Unrecognized database schema; use a new database or an explicit migration."
                        )
            self._initialized = True
            logger.info("Database initialized (schema version %d)", SCHEMA_VERSION)
        except OSError:
            raise StorageError("Cannot create the database directory; check filesystem permissions.") from None
        except SQLAlchemyError as error:
            _log_database_failure(error)
            raise StorageError("Cannot initialize SQLite; check the database file and permissions.") from None

    @contextmanager
    def transaction(self, *, write: bool = False) -> Iterator[Session]:
        """Commit on success; rollback on any exception. Repositories never commit."""
        if not self._initialized:
            raise StorageError("Call Database.initialize() before opening a transaction.")
        try:
            with self.engine.connect().execution_options(sqlite_write=write) as connection:
                with Session(bind=connection, expire_on_commit=False) as session:
                    with session.begin():
                        yield session
        except SQLAlchemyError as error:
            _log_database_failure(error)
            raise StorageError(
                "Database operation failed and was rolled back; check constraints, permissions, or file locks."
            ) from None

    def dispose(self) -> None:
        """Release pooled connections, including Windows handles to the database file."""
        self.engine.dispose()
        self._initialized = False
