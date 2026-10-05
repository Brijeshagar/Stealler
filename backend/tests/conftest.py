"""Tests use disposable databases and mocked network responses; no public requests."""

import socket
from collections.abc import Iterator
from pathlib import Path

import pytest

from app.db.database import Database
from app.domain.sources import SourceService


@pytest.fixture
def network_guard_setup() -> None:
    """Optional test infrastructure setup, before application networking is blocked."""


@pytest.fixture(autouse=True)
def block_network(monkeypatch: pytest.MonkeyPatch, network_guard_setup: object) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("Tests must not access the network.")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "local knowledge" / "stealler.db")
    database.initialize()
    yield database
    database.dispose()


@pytest.fixture
def service(database: Database) -> SourceService:
    return SourceService(database)


@pytest.fixture
def article_html() -> bytes:
    return (Path(__file__).parent / "fixtures" / "article.html").read_bytes()


@pytest.fixture
def public_dns(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    queried: list[str] = []

    def resolve(hostname: str, port: int, *args: object):
        queried.append(hostname)
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", port))]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    return queried
