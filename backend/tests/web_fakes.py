"""Mock HTTP responses; URL validation and extraction remain real in integration tests."""

import io
from collections.abc import Iterator
from contextlib import contextmanager

from app.ingestion.fetching import Destination


class FakeResponse:
    def __init__(self, body: bytes = b"", *, status: int = 200, headers: dict[str, str] | None = None) -> None:
        self.status = status
        self.headers = {key.lower(): value for key, value in (headers or {"Content-Type": "text/html"}).items()}
        self.body = io.BytesIO(body)
        self.reads = 0

    def getheader(self, name: str, default: str | None = None) -> str | None:
        return self.headers.get(name.lower(), default)

    def read1(self, size: int) -> bytes:
        self.reads += 1
        return self.body.read(size)


class FakeTransport:
    def __init__(self, *responses: FakeResponse | Exception) -> None:
        self.responses = list(responses)
        self.destinations: list[Destination] = []
        self.requests: list[dict[str, object]] = []

    @contextmanager
    def open(self, destination: Destination, timeout: float, deadline: float, **kwargs: object) -> Iterator[FakeResponse]:
        self.destinations.append(destination)
        self.requests.append(kwargs)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        yield response
