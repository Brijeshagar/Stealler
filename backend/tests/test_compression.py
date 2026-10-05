from dataclasses import replace
from unittest.mock import patch

import pytest
from sqlalchemy import func, inspect, select, text

from app.core.compression import CompressedContent, compress_text, decompress_text
from app.core.errors import ContentIntegrityError
from app.core.types import SourceStatus, SourceType
from app.db.database import Database
from app.db.models import StoredContent
from app.db.repositories import SourceRepository
from app.domain.schemas import NormalizedDocument, SourceCreate
from app.domain.sources import SourceService


@pytest.mark.parametrize("original", [
    "", "a", "plain text", "é Ελληνικά 日本語 😀", "line\r\nline\r", "Cafe\u0301",
    "# Heading\n\nParagraph.\n\n```python\ndef f():\n    return 1\n```\n",
    "\x00\t spaces    and trailing whitespace  \n",
])
def test_exact_compression_round_trip(original: str) -> None:
    compressed = compress_text(original)
    assert compressed.algorithm == "zlib"
    assert compressed.uncompressed_bytes == len(original.encode("utf-8"))
    assert decompress_text(compressed) == original


@pytest.mark.parametrize("corruption", ["payload", "truncated", "trailing", "hash", "length", "algorithm"])
def test_corruption_is_rejected(corruption: str) -> None:
    compressed = compress_text("Preserve every word. " * 100)
    values = {
        "payload": {"payload": b"not-zlib"},
        "truncated": {"payload": compressed.payload[:-2]},
        "trailing": {"payload": compressed.payload + b"junk"},
        "hash": {"content_hash": "0" * 64},
        "length": {"uncompressed_bytes": compressed.uncompressed_bytes - 1},
        "algorithm": {"algorithm": "unknown"},
    }
    with pytest.raises(ContentIntegrityError):
        decompress_text(replace(compressed, **values[corruption]))


def test_compression_storage_demonstration() -> None:
    original = (
        "# Evidence\n\nEvery original paragraph, heading, and code block survives compression.\n"
        "```python\ndef preserve(text):\n    return text\n```\n\n"
    ) * 100
    stored = compress_text(original)
    assert decompress_text(stored) == original
    assert len(stored.payload) < stored.uncompressed_bytes
    print(f"UTF-8 text: {stored.uncompressed_bytes} bytes; zlib payload: {len(stored.payload)} bytes; exact round trip verified")


def _save(service: SourceService, identity: str, content: str):
    source = service.create_source(SourceCreate(source_type=SourceType.TXT, file_identity=identity))
    service.transition_source(source.id, SourceStatus.PROCESSING)
    return service.complete_source(source.id, NormalizedDocument(content=content))


def test_shared_content_and_reference_safe_deletion(database: Database, service: SourceService) -> None:
    first = _save(service, "one", "Original shared evidence. " * 30)
    second = _save(service, "two", first.document.content)
    assert first.document.id != second.document.id
    with database.transaction() as session:
        assert session.scalar(select(func.count()).select_from(StoredContent)) == 1
        assert "content" not in {column["name"] for column in inspect(session.connection()).get_columns("documents")}
    service.delete_source(first.source.id)
    assert service.get_document(second.document.id).content == first.document.content
    with database.transaction() as session:
        assert session.scalar(select(func.count()).select_from(StoredContent)) == 1
    service.delete_source(second.source.id)
    with database.transaction() as session:
        assert session.scalar(select(func.count()).select_from(StoredContent)) == 0


def test_new_version_and_blob_rollback_together(database: Database, service: SourceService) -> None:
    first = _save(service, "notes", "Original evidence")
    service.transition_source(first.source.id, SourceStatus.PENDING)
    service.transition_source(first.source.id, SourceStatus.PROCESSING)
    with patch.object(SourceRepository, "update", side_effect=RuntimeError("interrupt completion")):
        with pytest.raises(RuntimeError):
            service.complete_source(first.source.id, NormalizedDocument(content="Changed evidence"))
    with database.transaction() as session:
        assert session.scalar(select(func.count()).select_from(StoredContent)) == 1
    assert service.get_active_document(first.source.id) == first.document
    changed = service.complete_source(first.source.id, NormalizedDocument(content="Changed evidence"))
    assert changed.document.version == 2
    with database.transaction() as session:
        assert session.scalar(select(func.count()).select_from(StoredContent)) == 2


def test_corrupt_stored_content_cannot_be_read_or_reused(database: Database, service: SourceService) -> None:
    first = _save(service, "notes", "Original evidence")
    with database.transaction(write=True) as session:
        session.execute(text("UPDATE document_contents SET compressed_content = :bad"), {"bad": b"invalid stream"})
    with pytest.raises(ContentIntegrityError):
        service.get_document(first.document.id)
    source = service.create_source(SourceCreate(source_type=SourceType.TXT, file_identity="another"))
    service.transition_source(source.id, SourceStatus.PROCESSING)
    with pytest.raises(ContentIntegrityError):
        service.complete_source(source.id, NormalizedDocument(content="Original evidence"))
    assert service.get_source(source.id).status == SourceStatus.PROCESSING
    assert service.list_documents(source.id) == []
