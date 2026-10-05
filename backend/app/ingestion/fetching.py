"""Bounded HTTP fetching with DNS validation and sockets pinned to public addresses."""

import http.client
import ipaddress
import re
import socket
import ssl
import time
import zlib
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from threading import Timer
from typing import Protocol
from urllib.parse import quote, urljoin, urlsplit

from app.core.normalization import canonicalize_url
from app.ingestion.errors import IngestionError

# A fixed bound avoids creating unlimited resolver threads when OS DNS stalls.
_DNS_EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix="stealler-dns")


@dataclass(frozen=True)
class FetchLimits:
    timeout_seconds: float = 10.0
    total_timeout_seconds: float = 45.0
    max_response_bytes: int = 5 * 1024 * 1024
    max_redirects: int = 5

    def __post_init__(self) -> None:
        if not 0 < self.timeout_seconds <= self.total_timeout_seconds <= 300:
            raise ValueError("Timeouts must be positive and total timeout at most 300 seconds.")
        if not 1 <= self.max_response_bytes <= 64 * 1024 * 1024 or not 0 <= self.max_redirects <= 10:
            raise ValueError("Invalid byte or redirect limit.")


@dataclass(frozen=True)
class Destination:
    url: str
    hostname: str
    port: int
    addresses: tuple[str, ...]


@dataclass(frozen=True)
class FetchedPage:
    body: bytes
    final_url: str
    redirect_chain: tuple[str, ...]
    content_type: str


@dataclass(frozen=True)
class FetchedResource(FetchedPage):
    status: int


def _public_address(value: str) -> str:
    address = ipaddress.ip_address(value)
    if (
        not address.is_global or address.is_multicast or address.is_reserved
        or address.is_loopback or address.is_link_local or address.is_unspecified
        or isinstance(address, ipaddress.IPv6Address)
        and (address.ipv4_mapped is not None or address.sixtofour is not None or address.teredo is not None)
    ):
        raise IngestionError("blocked_destination", "Only public Internet destinations are allowed.")
    return str(address)


def validate_web_url(url: str) -> str:
    """Validate syntax and obvious local destinations without performing DNS or a request."""
    try:
        if len(url) > 8192:
            raise ValueError("URL too long")
        canonical = canonicalize_url(url)
        parts = urlsplit(canonical)
        hostname = (parts.hostname or "").rstrip(".")
        if parts.port == 0 or "%" in hostname:
            raise ValueError("Invalid host or port")
        if hostname == "localhost" or hostname.endswith((".localhost", ".local", ".localdomain", ".internal", ".home.arpa")):
            raise IngestionError("blocked_destination", "Local hostnames are not allowed.")
        try:
            ipaddress.ip_address(hostname)
        except ValueError:
            if "." not in hostname or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in hostname.split(".")):
                raise IngestionError("blocked_destination", "A public hostname is required.")
        else:
            _public_address(hostname)
        return canonical
    except (ValueError, UnicodeError):
        raise IngestionError("invalid_url", "Provide a valid HTTP(S) URL without embedded credentials.") from None


def resolve_destination(url: str, timeout: float) -> Destination:
    canonical = validate_web_url(url)
    parts = urlsplit(canonical)
    hostname = parts.hostname or ""
    port = parts.port or (443 if parts.scheme == "https" else 80)
    try:
        address = ipaddress.ip_address(hostname.rstrip("."))
    except ValueError:
        future = _DNS_EXECUTOR.submit(socket.getaddrinfo, hostname, port, socket.AF_UNSPEC, socket.SOCK_STREAM)
        try:
            answers = future.result(timeout=timeout)
        except FutureTimeout:
            future.cancel()
            raise IngestionError("timeout", "DNS lookup exceeded the request time limit.") from None
        except OSError:
            raise IngestionError("network_error", "The HTTP hostname could not be resolved.") from None
        addresses = tuple(sorted({_public_address(answer[4][0]) for answer in answers}, key=lambda value: ipaddress.ip_address(value).version))
        if not addresses:
            raise IngestionError("network_error", "DNS returned no usable destination.")
    else:
        addresses = (_public_address(str(address)),)
    # Reject the entire DNS answer if ANY address is non-public (above), not just the chosen one.
    return Destination(canonical, hostname, port, addresses)


class Response(Protocol):
    status: int

    def getheader(self, name: str, default: str | None = None) -> str | None: ...
    def read1(self, size: int) -> bytes: ...


class Transport(Protocol):
    def open(
        self, destination: Destination, timeout: float, deadline: float, *, method: str = "GET",
        headers: Mapping[str, str] | None = None, body: bytes | None = None,
    ) -> AbstractContextManager[Response]: ...


def _remaining(deadline: float, timeout: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise IngestionError("timeout", "HTTP request exceeded its total time limit.")
    return min(remaining, timeout)


class PinnedConnection(http.client.HTTPConnection):
    def __init__(self, destination: Destination, address: str, timeout: float, deadline: float | None = None) -> None:
        super().__init__(destination.hostname, destination.port, timeout=timeout)
        self.destination = destination
        self.address = address
        self.deadline = deadline if deadline is not None else time.monotonic() + timeout
        self.active_socket: socket.socket | None = None

    def connect(self) -> None:
        # No getaddrinfo/create_connection here: connect to the already-validated numeric IP.
        family = socket.AF_INET6 if ":" in self.address else socket.AF_INET
        raw = socket.socket(family, socket.SOCK_STREAM)
        self.sock = raw
        self.active_socket = raw
        try:
            raw.settimeout(_remaining(self.deadline, self.timeout))
            raw.connect((self.address, self.destination.port))
            if ipaddress.ip_address(raw.getpeername()[0]) != ipaddress.ip_address(self.address):
                raise IngestionError("blocked_destination", "Connection destination did not match validated DNS.")
            if urlsplit(self.destination.url).scheme == "https":
                self.sock = ssl.create_default_context().wrap_socket(
                    raw, server_hostname=self.destination.hostname, do_handshake_on_connect=False,
                )
                self.active_socket = self.sock
                self.sock.settimeout(_remaining(self.deadline, self.timeout))
                self.sock.do_handshake()
        except BaseException:
            if self.active_socket is not None:
                self.active_socket.close()
            raw.close()
            self.sock = None
            raise

    def abort(self) -> None:
        if self.active_socket is not None:
            _interrupt_socket(self.active_socket)


def _interrupt_socket(active_socket: socket.socket) -> None:
    try:
        active_socket.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


class PinnedTransport:
    @contextmanager
    def open(
        self, destination: Destination, timeout: float, deadline: float, *, method: str = "GET",
        headers: Mapping[str, str] | None = None, body: bytes | None = None,
    ) -> Iterator[Response]:
        connection = None
        for address in destination.addresses:
            candidate = PinnedConnection(destination, address, _remaining(deadline, timeout), deadline)
            # Include TCP connect and TLS handshake in the same total deadline.
            timer = Timer(_remaining(deadline, 300), candidate.abort)
            timer.daemon = True
            timer.start()
            try:
                candidate.connect()
            except BaseException as error:
                timer.cancel()
                candidate.close()
                if not isinstance(error, OSError) or address == destination.addresses[-1]:
                    raise
            else:
                connection = candidate
                break
        if connection is None or connection.sock is None:
            raise IngestionError("network_error", "Could not connect to the public HTTP destination.")
        # This also bounds slowly trickled headers/body that evade per-read socket timeouts.
        response = None
        try:
            parts = urlsplit(destination.url)
            path = quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
            if parts.query:
                path += "?" + quote(parts.query, safe="/%?:@!$&'()*+,;=-._~")
            connection.request(method, path, body=body, headers={
                "User-Agent": "STEALLER/0.3 (explicit user-requested ingestion)",
                "Accept": "text/html, application/xhtml+xml",
                **(headers or {}),
                "Host": parts.netloc,
                "Accept-Encoding": "identity", "Connection": "close",
            })
            response = connection.getresponse()
            yield response
            _remaining(deadline, timeout)
        finally:
            timer.cancel()
            if response is not None:
                response.close()
            connection.close()


class SafeHttpFetcher:
    def __init__(self, limits: FetchLimits | None = None, transport: Transport | None = None) -> None:
        self.limits = limits or FetchLimits()
        self.transport = transport or PinnedTransport()

    def request(
        self, url: str, *, allow_network: bool = False, method: str = "GET",
        headers: Mapping[str, str] | None = None, body: bytes | None = None,
        validate_url: Callable[[str], object] = validate_web_url,
        content_types: frozenset[str] | None = None, require_ok: bool = True,
        deadline: float | None = None,
    ) -> FetchedResource:
        if not allow_network:
            raise IngestionError("network_consent_required", "Explicit network permission is required.")
        if method not in {"GET", "POST"} or (body is not None and len(body) > 64 * 1024):
            raise IngestionError("invalid_request", "Unsupported HTTP method or oversized request body.")
        own_deadline = time.monotonic() + self.limits.total_timeout_seconds
        deadline = min(deadline, own_deadline) if deadline is not None else own_deadline
        current = url
        visited: list[str] = []
        try:
            for _ in range(self.limits.max_redirects + 1):
                # Caller policies (e.g. YouTube host/path allowlists) apply BEFORE DNS to every hop.
                validate_url(current)
                destination = resolve_destination(current, _remaining(deadline, self.limits.timeout_seconds))
                if destination.url in visited:
                    raise IngestionError("redirect_loop", "The HTTP request redirected in a loop.")
                visited.append(destination.url)
                request_options = {} if method == "GET" and headers is None and body is None else {
                    "method": method, "headers": headers, "body": body,
                }
                with self.transport.open(destination, self.limits.timeout_seconds, deadline, **request_options) as response:
                    if response.status in {301, 302, 303, 307, 308}:
                        location = response.getheader("Location")
                        if not location:
                            raise IngestionError("invalid_redirect", "Redirect response did not include a destination.")
                        current = urljoin(destination.url, location)
                        if method == "POST" and response.status not in {307, 308}:
                            raise IngestionError("invalid_redirect", "A POST request cannot change method through a redirect.")
                        continue
                    if response.status != 200:
                        if require_ok:
                            raise IngestionError("http_error", f"Server returned HTTP {response.status}.")
                        # Let the upstream library classify errors without retaining large error bodies.
                        return FetchedResource(b"", destination.url, tuple(visited), "", response.status)
                    media_type = (response.getheader("Content-Type") or "").split(";", 1)[0].strip().lower()
                    if content_types is not None and media_type not in content_types:
                        raise IngestionError("unsupported_content_type", "The URL returned an unsupported content type.", unsupported=True)
                    body = self._read_body(response, deadline)
                    return FetchedResource(body, destination.url, tuple(visited), media_type, response.status)
            raise IngestionError("too_many_redirects", "HTTP request exceeded the redirect limit.")
        except (TimeoutError, socket.timeout):
            raise IngestionError("timeout", "HTTP request timed out.") from None
        except (OSError, http.client.HTTPException):
            if time.monotonic() >= deadline:
                raise IngestionError("timeout", "HTTP request exceeded its total time limit.") from None
            raise IngestionError("network_error", "HTTP request failed; check network access and HTTPS certificates.") from None

    def _read_body(self, response: Response, deadline: float) -> bytes:
        maximum = self.limits.max_response_bytes
        declared_length = response.getheader("Content-Length")
        if declared_length is not None:
            try:
                if int(declared_length) < 0:
                    raise ValueError
                if int(declared_length) > maximum:
                    raise IngestionError("response_too_large", "HTTP response exceeds the size limit.")
            except ValueError:
                raise IngestionError("invalid_response", "HTTP response supplied an invalid content length.") from None
        encoding = (response.getheader("Content-Encoding") or "identity").strip().lower()
        if encoding not in {"identity", "gzip"}:
            raise IngestionError("unsupported_encoding", "Unsupported HTTP content encoding.", unsupported=True)
        decoder = zlib.decompressobj(16 + zlib.MAX_WBITS) if encoding == "gzip" else None
        result = bytearray()
        wire_bytes = 0
        while True:
            _remaining(deadline, self.limits.timeout_seconds)
            chunk = response.read1(min(65536, maximum - wire_bytes + 1))
            if not chunk:
                break
            wire_bytes += len(chunk)
            if wire_bytes > maximum:
                raise IngestionError("response_too_large", "HTTP response exceeds the size limit.")
            try:
                result.extend(decoder.decompress(chunk, maximum - len(result) + 1) if decoder else chunk)
            except zlib.error:
                raise IngestionError("invalid_response", "HTTP gzip stream is invalid.") from None
            if len(result) > maximum:
                raise IngestionError("response_too_large", "Decoded HTTP response exceeds the size limit.")
        if decoder and (not decoder.eof or decoder.unused_data or decoder.unconsumed_tail):
            raise IngestionError("invalid_response", "HTTP gzip stream is incomplete or ambiguous.")
        if declared_length is not None and int(declared_length) != wire_bytes:
            raise IngestionError("invalid_response", "HTTP response ended before its declared content length.")
        _remaining(deadline, self.limits.timeout_seconds)
        return bytes(result)


class SafeWebFetcher(SafeHttpFetcher):
    """The original HTML-only interface, using the shared validated HTTP transport."""

    def fetch(self, url: str, *, allow_network: bool = False) -> FetchedPage:
        resource = self.request(
            url, allow_network=allow_network,
            content_types=frozenset({"text/html", "application/xhtml+xml"}),
        )
        return FetchedPage(resource.body, resource.final_url, resource.redirect_chain, resource.content_type)
