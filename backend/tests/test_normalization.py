import hashlib
from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from app.core.normalization import canonicalize_url, content_hash
from app.core.types import SourceType
from app.domain.schemas import DocumentLocation, NormalizedDocument, SourceCreate, SourceUpdate


def test_hash_is_stable_and_normalizes_only_unicode_and_line_endings() -> None:
    assert content_hash("Cafe\u0301\r\nline\r") == content_hash("Café\nline\n")
    assert content_hash("abc") == hashlib.sha256(b"abc").hexdigest()
    assert content_hash("a b") != content_hash("a  b")
    assert content_hash("line") != content_hash("line\n")
    assert content_hash("Alpha") != content_hash("alpha")


@pytest.mark.parametrize(("url", "expected"), [
    ("HTTPS://Example.COM:443#section", "https://example.com/"),
    ("http://Example.com:80/a", "http://example.com/a"),
    ("https://example.com:8443/A/?b=2&a=1#part", "https://example.com:8443/A/?b=2&a=1"),
    ("https://例え.テスト", "https://xn--r8jz45g.xn--zckzah/"),
    ("http://[2001:0db8::1]:80/a", "http://[2001:db8::1]/a"),
])
def test_canonical_url(url: str, expected: str) -> None:
    assert canonicalize_url(url) == expected


@pytest.mark.parametrize("url", [
    "file:///private.txt", "ftp://example.com/a", "example.com", "https://",
    "https://user:password@example.com", "https://example.com:99999/",
    "https://example.com/\nsecret", " https://example.com", "https://example.com\\other",
])
def test_invalid_url_is_rejected(url: str) -> None:
    with pytest.raises(ValueError):
        canonicalize_url(url)


def test_query_order_and_trailing_slash_are_not_collapsed() -> None:
    assert canonicalize_url("https://example.com/a") != canonicalize_url("https://example.com/a/")
    assert canonicalize_url("https://example.com?a=1&b=2") != canonicalize_url("https://example.com?b=2&a=1")


@pytest.mark.parametrize("identity", [
    {}, {"original_url": "https://example.com", "file_identity": "upload:123"},
    {"file_identity": "  "}, {"file_identity": "bad\x00path"},
])
def test_exactly_one_valid_identity_is_required(identity: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        SourceCreate(source_type=SourceType.TXT, **identity)


def test_website_requires_url() -> None:
    with pytest.raises(ValidationError):
        SourceCreate(source_type=SourceType.WEBSITE, file_identity="site.html")


def test_normalized_content_locations_and_utc_metadata() -> None:
    moment = datetime(2026, 1, 1, 12, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    document = NormalizedDocument(
        content="a\r\nb", extracted_at=moment,
        locations=[DocumentLocation(start_offset=0, end_offset=3, page_number=1)],
        metadata={"author": "Example", "tags": ["science"]},
    )
    assert document.content == "a\nb"
    assert document.extracted_at.hour == 6
    assert document.extracted_at.minute == 30
    assert document.extracted_at.tzinfo == timezone.utc


@pytest.mark.parametrize("values", [
    {"content": " \r\n"},
    {"content": "ok", "extracted_at": datetime(2026, 1, 1)},
    {"content": "ok", "locations": [{"start_offset": 0, "end_offset": 3}]},
    {"content": "ok", "locations": [{"start_offset": 1, "end_offset": 1}]},
    {"content": "ok", "locations": [{"start_offset": 0, "end_offset": 1, "page_number": 0}]},
    {"content": "ok", "locations": [{"start_offset": 0, "end_offset": 1, "start_seconds": 1}]},
    {"content": "ok", "locations": [{"start_offset": 0, "end_offset": 1, "start_seconds": 2, "end_seconds": 1}]},
    {"content": "ok", "metadata": {"score": float("nan")}},
])
def test_invalid_document_contract(values: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        NormalizedDocument(**values)


def test_metadata_updates_reject_null_and_non_json() -> None:
    with pytest.raises(ValidationError):
        SourceUpdate(metadata=None)
    with pytest.raises(ValidationError):
        SourceUpdate(metadata={"value": object()})
    with pytest.raises(ValidationError):
        SourceUpdate(status="completed")
