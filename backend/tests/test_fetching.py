import gzip
import socket
import ssl
import time
from unittest.mock import MagicMock, patch

import pytest

from app.ingestion.errors import IngestionError
from app.ingestion.fetching import (
    Destination, FetchLimits, PinnedConnection, SafeWebFetcher, resolve_destination, validate_web_url,
)
from tests.web_fakes import FakeResponse, FakeTransport


@pytest.mark.parametrize("url", [
    "ftp://example.com/", "file:///C:/secret.txt", "javascript:alert(1)", "https://", "not a URL",
    "https://user:secret@example.com", "https://example.com:0", "https://example.com:99999",
])
def test_invalid_or_unsupported_urls(url: str) -> None:
    with pytest.raises(IngestionError):
        validate_web_url(url)


@pytest.mark.parametrize("url", [
    "http://localhost/", "http://LOCALHOST./", "http://x.localhost/", "http://router.local/",
    "http://127.0.0.1", "http://10.0.0.1", "http://172.16.0.1", "http://192.168.1.1",
    "http://169.254.169.254/latest", "http://0.0.0.0", "http://100.64.0.1", "http://224.0.0.1",
    "http://[::1]", "http://[fe80::1]", "http://[fc00::1]", "http://[::ffff:127.0.0.1]",
    "http://[2002:7f00:1::]", "http://[ff02::1]", "http://2130706433", "http://internal",
])
def test_nonpublic_destinations_rejected_without_connecting(url: str) -> None:
    transport = FakeTransport()
    with pytest.raises(IngestionError, match="public|Local"):
        SafeWebFetcher(transport=transport).fetch(url, allow_network=True)
    assert transport.destinations == []


@pytest.mark.parametrize("answers", [["10.1.1.1"], ["93.184.216.34", "127.0.0.1"], ["::1"]])
def test_all_dns_answers_must_be_public(monkeypatch: pytest.MonkeyPatch, answers: list[str]) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args: [(socket.AF_INET, 1, 6, "", (address, 80)) for address in answers])
    transport = FakeTransport()
    with pytest.raises(IngestionError) as failure:
        SafeWebFetcher(transport=transport).fetch("http://example.com", allow_network=True)
    assert failure.value.code == "blocked_destination"
    assert transport.destinations == []


def test_network_consent_required_before_dns_or_connect() -> None:
    with pytest.raises(IngestionError) as failure:
        SafeWebFetcher().fetch("https://example.com")
    assert failure.value.code == "network_consent_required"


def test_redirects_are_checked_and_final_url_recorded(public_dns: list[str]) -> None:
    transport = FakeTransport(
        FakeResponse(status=302, headers={"Location": "/next"}),
        FakeResponse(status=307, headers={"Location": "https://other.example.com/final"}),
        FakeResponse(b"<article>A public article</article>"),
    )
    page = SafeWebFetcher(transport=transport).fetch("https://example.com/start", allow_network=True)
    assert page.final_url == "https://other.example.com/final"
    assert page.redirect_chain == ("https://example.com/start", "https://example.com/next", page.final_url)
    assert public_dns == ["example.com", "example.com", "other.example.com"]
    assert all(destination.addresses == ("93.184.216.34",) for destination in transport.destinations)


@pytest.mark.parametrize("location", ["http://127.0.0.1/private", "http://169.254.169.254/", "file:///private", "https://localhost/"])
def test_redirect_to_unsafe_destination_is_never_fetched(public_dns: list[str], location: str) -> None:
    transport = FakeTransport(FakeResponse(status=302, headers={"Location": location}))
    with pytest.raises(IngestionError):
        SafeWebFetcher(transport=transport).fetch("https://example.com", allow_network=True)
    assert len(transport.destinations) == 1


def test_redirect_dns_rebinding_is_blocked(monkeypatch: pytest.MonkeyPatch) -> None:
    answers = iter(["93.184.216.34", "127.0.0.1"])
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args: [(socket.AF_INET, 1, 6, "", (next(answers), 443))])
    transport = FakeTransport(FakeResponse(status=302, headers={"Location": "/second"}))
    with pytest.raises(IngestionError) as failure:
        SafeWebFetcher(transport=transport).fetch("https://example.com/first", allow_network=True)
    assert failure.value.code == "blocked_destination"
    assert len(transport.destinations) == 1


@pytest.mark.parametrize("case", ["loop", "limit", "missing"])
def test_redirect_errors(public_dns: list[str], case: str) -> None:
    response = FakeResponse(status=302, headers={"Location": "/"} if case != "missing" else {"Other": "value"})
    transport = FakeTransport(response)
    limits = FetchLimits(max_redirects=0) if case == "limit" else FetchLimits()
    with pytest.raises(IngestionError) as failure:
        SafeWebFetcher(limits, transport).fetch("https://example.com", allow_network=True)
    assert failure.value.code == {"loop": "redirect_loop", "limit": "too_many_redirects", "missing": "invalid_redirect"}[case]


@pytest.mark.parametrize("headers", [
    {"Content-Type": "application/pdf"}, {"Content-Type": "image/png"}, {"Other": "value"},
])
def test_only_html_responses_are_read(public_dns: list[str], headers: dict[str, str]) -> None:
    response = FakeResponse(b"do not read", headers=headers)
    with pytest.raises(IngestionError) as failure:
        SafeWebFetcher(transport=FakeTransport(response)).fetch("https://example.com", allow_network=True)
    assert failure.value.unsupported and failure.value.code == "unsupported_content_type"
    assert response.reads == 0


@pytest.mark.parametrize("declared", [False, True])
def test_response_size_bound(public_dns: list[str], declared: bool) -> None:
    headers = {"Content-Type": "text/html"}
    if declared:
        headers["Content-Length"] = "100"
    response = FakeResponse(b"a" * 100, headers=headers)
    with pytest.raises(IngestionError) as failure:
        SafeWebFetcher(FetchLimits(max_response_bytes=20), FakeTransport(response)).fetch("https://example.com", allow_network=True)
    assert failure.value.code == "response_too_large"
    if declared:
        assert response.reads == 0


def test_gzip_is_bounded_and_verified(public_dns: list[str]) -> None:
    body = b"<p>Readable article.</p>" * 100
    zipped = gzip.compress(body)
    headers = {"Content-Type": "text/html", "Content-Encoding": "gzip", "Content-Length": str(len(zipped))}
    page = SafeWebFetcher(transport=FakeTransport(FakeResponse(zipped, headers=headers))).fetch("https://example.com", allow_network=True)
    assert page.body == body
    with pytest.raises(IngestionError) as failure:
        SafeWebFetcher(FetchLimits(max_response_bytes=300), FakeTransport(FakeResponse(zipped, headers=headers))).fetch("https://example.com", allow_network=True)
    assert failure.value.code == "response_too_large"


@pytest.mark.parametrize("case", ["truncated", "bad_encoding", "length_mismatch", "bad_length"])
def test_malformed_responses(public_dns: list[str], case: str) -> None:
    body = gzip.compress(b"article")[:-2] if case == "truncated" else b"article"
    headers = {"Content-Type": "text/html"}
    headers.update({
        "truncated": {"Content-Encoding": "gzip"}, "bad_encoding": {"Content-Encoding": "br"},
        "length_mismatch": {"Content-Length": "20"}, "bad_length": {"Content-Length": "-1"},
    }[case])
    with pytest.raises(IngestionError):
        SafeWebFetcher(transport=FakeTransport(FakeResponse(body, headers=headers))).fetch("https://example.com", allow_network=True)


@pytest.mark.parametrize(("error", "code"), [(TimeoutError(), "timeout"), (OSError(), "network_error"), (ssl.SSLCertVerificationError(), "network_error")])
def test_network_errors_are_safe(public_dns: list[str], error: Exception, code: str) -> None:
    with pytest.raises(IngestionError) as failure:
        SafeWebFetcher(transport=FakeTransport(error)).fetch("https://example.com?secret=do-not-log", allow_network=True)
    assert failure.value.code == code
    assert "secret" not in str(failure.value)


def test_http_error(public_dns: list[str]) -> None:
    with pytest.raises(IngestionError) as failure:
        SafeWebFetcher(transport=FakeTransport(FakeResponse(status=403))).fetch("https://example.com", allow_network=True)
    assert failure.value.code == "http_error" and "403" in failure.value.message


def test_dns_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*args):
        raise socket.gaierror("secret-hostname")
    monkeypatch.setattr(socket, "getaddrinfo", fail)
    with pytest.raises(IngestionError) as failure:
        resolve_destination("https://example.com", 1)
    assert failure.value.code == "network_error"
    assert "secret-hostname" not in failure.value.message


def test_dns_timeout_is_bounded() -> None:
    future = MagicMock()
    future.result.side_effect = TimeoutError
    with patch("app.ingestion.fetching._DNS_EXECUTOR.submit", return_value=future):
        with pytest.raises(IngestionError) as failure:
            resolve_destination("https://example.com", 0.01)
    assert failure.value.code == "timeout"
    future.cancel.assert_called_once()


def test_total_deadline_limits_body(public_dns: list[str]) -> None:
    response = FakeResponse(b"article")
    fetcher = SafeWebFetcher(transport=FakeTransport(response))
    with pytest.raises(IngestionError) as failure:
        fetcher._read_body(response, time.monotonic() - 1)
    assert failure.value.code == "timeout"
    assert response.reads == 0


def test_socket_uses_pinned_ip_but_https_verifies_original_hostname(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_socket = MagicMock()
    fake_socket.getpeername.return_value = ("93.184.216.34", 443)
    monkeypatch.setattr(socket, "socket", lambda *args: fake_socket)
    context = MagicMock()
    monkeypatch.setattr(ssl, "create_default_context", lambda: context)
    destination = Destination("https://example.com/a", "example.com", 443, ("93.184.216.34",))
    connection = PinnedConnection(destination, destination.addresses[0], 5)
    try:
        connection.connect()
        fake_socket.connect.assert_called_once_with(("93.184.216.34", 443))
        context.wrap_socket.assert_called_once_with(fake_socket, server_hostname="example.com", do_handshake_on_connect=False)
        context.wrap_socket.return_value.do_handshake.assert_called_once()
    finally:
        connection.close()


def test_socket_rejects_unexpected_peer(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_socket = MagicMock()
    fake_socket.getpeername.return_value = ("127.0.0.1", 80)
    monkeypatch.setattr(socket, "socket", lambda *args: fake_socket)
    destination = Destination("http://example.com", "example.com", 80, ("93.184.216.34",))
    with pytest.raises(IngestionError) as failure:
        PinnedConnection(destination, destination.addresses[0], 5).connect()
    assert failure.value.code == "blocked_destination"
    fake_socket.close.assert_called()


def test_connect_aborts_when_total_deadline_expires(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_socket = MagicMock()
    monkeypatch.setattr(socket, "socket", lambda *args: fake_socket)
    destination = Destination("https://example.com", "example.com", 443, ("93.184.216.34",))
    with pytest.raises(IngestionError) as failure:
        PinnedConnection(destination, destination.addresses[0], 5, time.monotonic() - 1).connect()
    assert failure.value.code == "timeout"
    fake_socket.connect.assert_not_called()
    fake_socket.close.assert_called()
