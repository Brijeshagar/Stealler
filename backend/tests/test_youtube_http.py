import socket
import time
from unittest.mock import patch

import pytest
import requests

from app.core.youtube_urls import parse_youtube_url
from app.domain.sources import SourceService
from app.ingestion.errors import IngestionError
from app.ingestion.fetching import FetchLimits, SafeHttpFetcher
from app.ingestion.youtube_http import YouTubeSession
from tests.web_fakes import FakeResponse, FakeTransport
from tests.youtube_fakes import URL, VIDEO_ID, ingestor, player_response, track, watch_response


@pytest.mark.parametrize("caption_url", [
    "http://127.0.0.1/secret", "https://evil.example/api/timedtext?v=" + VIDEO_ID,
    "file:///C:/secret", "https://www.youtube.com.evil.example/api/timedtext?v=" + VIDEO_ID,
    "https://www.youtube.com/api/timedtext?v=ZbCdEfGh_12", "https://www.youtube.com/api/timedtext",
    "http://www.youtube.com/api/timedtext?v=" + VIDEO_ID,
    "https://www.youtube.com:444/api/timedtext?v=" + VIDEO_ID,
    "https://www.youtube.com/redirect?url=http://localhost", "https://googlevideo.com/videoplayback",
    "https://www.youtube.com/api/timedtext?v=" + VIDEO_ID + "&v=" + VIDEO_ID,
])
def test_untrusted_caption_destinations_blocked_before_dns(service: SourceService, public_dns: list[str], caption_url: str) -> None:
    transport = FakeTransport(watch_response(), player_response([track(url=caption_url)]))
    result = ingestor(service, transport).ingest(URL, allow_network=True)
    assert result.error.code == "unsafe_youtube_destination"
    assert public_dns == ["www.youtube.com", "www.youtube.com"] and len(transport.destinations) == 2
    assert service.list_documents(result.source_id) == []


@pytest.mark.parametrize("location", [
    "https://evil.example/watch?v=" + VIDEO_ID, "http://www.youtube.com/watch?v=" + VIDEO_ID,
    "https://www.youtube.com/watch?v=ZbCdEfGh_12", "https://www.youtube.com/oembed",
    "https://consent.youtube.com/", "https://127.0.0.1/watch?v=" + VIDEO_ID,
])
def test_redirect_cannot_escape_host_endpoint_or_video(public_dns: list[str], location: str) -> None:
    transport = FakeTransport(FakeResponse(status=302, headers={"Location": location}))
    with YouTubeSession(parse_youtube_url(URL), SafeHttpFetcher(transport=transport)) as session:
        with pytest.raises(IngestionError) as error:
            session.get(URL)
    assert error.value.code == "unsafe_youtube_destination"
    assert len(transport.destinations) == 1 and public_dns == ["www.youtube.com"]


def test_valid_redirect_revalidated_and_dns_rebinding_blocked(monkeypatch: pytest.MonkeyPatch) -> None:
    answers = iter(["93.184.216.34", "127.0.0.1"])
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args: [(socket.AF_INET, 1, 6, "", (next(answers), 443))])
    transport = FakeTransport(FakeResponse(status=302, headers={"Location": URL + "&redirected=1"}))
    with YouTubeSession(parse_youtube_url(URL), SafeHttpFetcher(transport=transport)) as session:
        with pytest.raises(IngestionError) as error:
            session.get(URL)
    assert error.value.code == "blocked_destination" and len(transport.destinations) == 1


def test_safe_redirect_and_environment_credentials_never_used(public_dns: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    transport = FakeTransport(FakeResponse(status=302, headers={"Location": URL + "&safe=1"}), watch_response())
    with patch("requests.sessions.get_netrc_auth", side_effect=AssertionError("must not read credentials")), \
         patch("requests.sessions.Session.send", side_effect=AssertionError("must not bypass safe transport")):
        with YouTubeSession(parse_youtube_url(URL), SafeHttpFetcher(transport=transport)) as session:
            assert session.trust_env is False
            response = session.get(URL)
    assert response.status_code == 200 and response.url == URL + "&safe=1"
    assert public_dns == ["www.youtube.com", "www.youtube.com"]


@pytest.mark.parametrize("payload", [{"videoId": "ZbCdEfGh_12"}, {}, [], "not-json"])
def test_player_post_identity_is_enforced(payload) -> None:
    with YouTubeSession(parse_youtube_url(URL), SafeHttpFetcher(transport=FakeTransport())) as session:
        with pytest.raises(IngestionError) as error:
            session.post("https://www.youtube.com/youtubei/v1/player", json=payload)
    assert error.value.code == "invalid_request"


@pytest.mark.parametrize("status", [301, 302, 303])
def test_post_redirect_cannot_change_method(public_dns: list[str], status: int) -> None:
    transport = FakeTransport(FakeResponse(status=status, headers={"Location": "/youtubei/v1/player?next=1"}))
    with YouTubeSession(parse_youtube_url(URL), SafeHttpFetcher(transport=transport)) as session:
        with pytest.raises(IngestionError) as error:
            session.post("https://www.youtube.com/youtubei/v1/player", json={"videoId": VIDEO_ID})
    assert error.value.code == "invalid_redirect" and len(transport.destinations) == 1


def test_post_307_preserves_body_and_identity(public_dns: list[str]) -> None:
    transport = FakeTransport(FakeResponse(status=307, headers={"Location": "/youtubei/v1/player?next=1"}), player_response())
    with YouTubeSession(parse_youtube_url(URL), SafeHttpFetcher(transport=transport)) as session:
        assert session.post("https://www.youtube.com/youtubei/v1/player", json={"videoId": VIDEO_ID}).status_code == 200
    assert transport.requests[0]["body"] == transport.requests[1]["body"]
    assert all(item["method"] == "POST" for item in transport.requests)


@pytest.mark.parametrize("path,method", [("/watch", "DELETE"), ("/api/timedtext", "POST"), ("/youtubei/v1/player", "GET")])
def test_methods_are_limited(path: str, method: str) -> None:
    with YouTubeSession(parse_youtube_url(URL), SafeHttpFetcher()) as session:
        with pytest.raises(IngestionError) as error:
            session.request(method, "https://www.youtube.com" + path + "?v=" + VIDEO_ID)
    assert error.value.code == "unsafe_youtube_destination"


def test_body_size_and_response_size_bounded(public_dns: list[str]) -> None:
    transport = FakeTransport(watch_response())
    with YouTubeSession(parse_youtube_url(URL), SafeHttpFetcher(FetchLimits(max_response_bytes=10), transport)) as session:
        with pytest.raises(IngestionError) as error:
            session.post("https://www.youtube.com/youtubei/v1/player", json={"videoId": VIDEO_ID, "other": "x" * 65536})
        assert error.value.code == "invalid_request" and transport.destinations == []
        with pytest.raises(IngestionError) as error:
            session.get(URL)
        assert error.value.code == "response_too_large"


def test_one_deadline_and_request_count_cover_whole_library_call(public_dns: list[str]) -> None:
    transport = FakeTransport(*(watch_response() for _ in range(8)))
    with YouTubeSession(parse_youtube_url(URL), SafeHttpFetcher(transport=transport)) as session:
        for _ in range(8):
            session.get(URL)
        with pytest.raises(IngestionError) as error:
            session.get(URL)
        assert error.value.code == "request_limit"
    with YouTubeSession(parse_youtube_url(URL), SafeHttpFetcher(transport=transport)) as session:
        session.deadline = time.monotonic() - 1
        with pytest.raises(IngestionError) as error:
            session.get(URL)
        assert error.value.code == "timeout"
    assert len(transport.destinations) == 8


def test_non_success_status_is_classified_without_reading_error_body(public_dns: list[str]) -> None:
    response = FakeResponse(b"private and oversized error body", status=429)
    with YouTubeSession(parse_youtube_url(URL), SafeHttpFetcher(transport=FakeTransport(response))) as session:
        fetched = session.get(URL)
    assert fetched.status_code == 429 and fetched.content == b"" and response.reads == 0
    with pytest.raises(requests.HTTPError):
        fetched.raise_for_status()
