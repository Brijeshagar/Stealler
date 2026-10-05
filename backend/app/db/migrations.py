"""The single supported migration: inline Phase 1 text to shared compressed storage."""

from datetime import timezone

from sqlalchemy import MetaData, Table, inspect, select
from sqlalchemy.engine import Connection

from app.core.compression import CompressedContent, compress_text, decompress_text
from app.core.errors import ContentIntegrityError, SchemaVersionError
from app.db.models import Document, StoredContent


def migrate_v1_to_v2(connection: Connection) -> None:
    """Run inside the caller's BEGIN IMMEDIATE; any failure restores the v1 schema."""
    legacy = Table("documents", MetaData(), autoload_with=connection)
    expected_columns = {column.name for column in Document.__table__.columns} | {"content"}
    if set(legacy.columns.keys()) != expected_columns:
        raise SchemaVersionError("Version 1 document columns are unrecognized; migration stopped.")
    StoredContent.__table__.create(connection)
    # Only metadata is kept in this list; old text is processed one document at a time.
    metadata_rows = []
    for row in connection.execute(select(legacy)).mappings():
        compressed = compress_text(row["content"])
        if compressed.content_hash != row["content_hash"]:
            raise ContentIntegrityError("Legacy content hash mismatch; migration rolled back.")
        existing = connection.execute(select(StoredContent.__table__).where(
            StoredContent.content_hash == compressed.content_hash,
        )).mappings().first()
        if existing is None:
            connection.execute(StoredContent.__table__.insert().values(
                content_hash=compressed.content_hash, compressed_content=compressed.payload,
                compression_algorithm=compressed.algorithm, uncompressed_bytes=compressed.uncompressed_bytes,
                created_at=row["created_at"].replace(tzinfo=timezone.utc),
            ))
        elif decompress_text(CompressedContent(
            existing["compressed_content"], existing["compression_algorithm"],
            existing["uncompressed_bytes"], existing["content_hash"],
        )) != row["content"]:
            raise ContentIntegrityError("Legacy content collision; migration rolled back.")
        metadata_rows.append({key: value for key, value in row.items() if key != "content"})
    # No tables reference documents in the supported two-table v1 schema.
    legacy.drop(connection)
    Document.__table__.create(connection)
    for row in metadata_rows:
        # Reflection reads SQLite datetimes without timezone; v2 requires aware UTC.
        for field in ("created_at", "extracted_at"):
            row[field] = row[field].replace(tzinfo=timezone.utc)
        connection.execute(Document.__table__.insert().values(**row))
    if connection.exec_driver_sql("PRAGMA foreign_key_check").first() is not None:
        raise ContentIntegrityError("Migration foreign-key verification failed.")
    if set(inspect(connection).get_table_names()) != {"sources", "documents", "document_contents"}:
        raise SchemaVersionError("Migration produced an unexpected schema.")
