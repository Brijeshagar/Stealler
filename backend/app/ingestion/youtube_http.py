"""A requests-compatible bridge to the existing bounded, IP-pinned transport.

The transcript library supplies parsing and caption selection, never an independent
network path. Every request and redirect is limited to this video's YouTube API.
"""

import json
import time
from urllib.parse import parse_qs, urlsplit

from requests import PreparedRequest, Response, Session

from app.core.normalization import canonicalize_url
from app.core.youtube_urls import YouTubeVideo, parse_youtube_url
from app.ingestion.errors import IngestionError
from app.ingestion.fetching import SafeHttpFetcher


class YouTubeSession(Session):
    def __init__(self, video: YouTubeVideo, fetcher: SafeHttpFetcher) -> None:
        super().__init__()
        self.trust_env = False  # No environment proxies or local netrc credentials.
        self.video = video
        self.fetcher = fetcher
        self.deadline = time.monotonic() + fetcher.limits.total_timeout_seconds
        self.request_count = 0

    def validate_destination(self, url: str, method: str, endpoint: str) -> None:
        try:
            parts = urlsplit(canonicalize_url(url))
            if (parts.scheme != "https" or parts.hostname not in {"www.youtube.com", "youtube.com"}
                    or parts.port is not None or parts.path != endpoint):
                raise ValueError
            query = parse_qs(parts.query, keep_blank_values=True, max_num_fields=100)
            if endpoint in {"/watch", "/api/timedtext"} and method == "GET":
                if query.get("v") != [self.video.video_id]:
                    raise ValueError
            elif endpoint == "/youtubei/v1/player" and method == "POST":
                pass  # The JSON body's video identity is checked separately.
            elif endpoint == "/oembed" and method == "GET":
                targets = query.get("url", [])
                if len(targets) != 1 or parse_youtube_url(targets[0]) != self.video:
                    raise ValueError
                if query.get("format") != ["json"]:
                    raise ValueError
            else:
                raise ValueError
        except (TypeError, ValueError):
            raise IngestionError(
                "unsafe_youtube_destination", "YouTube requested a destination outside this video's supported endpoints.",
            ) from None

    def send(self, request: PreparedRequest, **kwargs: object) -> Response:
        # Deliberately never call Session.send: it would bypass our SSRF controls.
        url = request.url or ""
        method = request.method or ""
        endpoint = urlsplit(url).path
        self.validate_destination(url, method, endpoint)
        body = request.body
        if isinstance(body, str):
            body = body.encode("utf-8")
        if body is not None and (not isinstance(body, bytes) or len(body) > 64 * 1024):
            raise IngestionError("invalid_request", "Unsupported YouTube request body.")
        if method == "POST":
            try:
                payload = json.loads(body or b"")
                if not isinstance(payload, dict) or payload.get("videoId") != self.video.video_id:
                    raise ValueError
            except (ValueError, UnicodeError):
                raise IngestionError("invalid_request", "YouTube request has an invalid video identity.") from None
        elif body:
            raise IngestionError("invalid_request", "Unexpected body in a YouTube GET request.")
        self.request_count += 1
        if self.request_count > 8:
            raise IngestionError("request_limit", "YouTube exceeded the per-ingestion request limit.")
        media_types = {
            "/watch": frozenset({"text/html", "application/xhtml+xml"}),
            "/youtubei/v1/player": frozenset({"application/json"}),
            "/api/timedtext": frozenset({"text/xml", "application/xml", "text/plain"}),
            "/oembed": frozenset({"application/json"}),
        }
        resource = self.fetcher.request(
            url, allow_network=True, method=method, headers=request.headers, body=body,
            validate_url=lambda candidate: self.validate_destination(candidate, method, endpoint),
            content_types=media_types[endpoint], require_ok=False, deadline=self.deadline,
        )
        response = Response()
        response.status_code = resource.status
        response.url = resource.final_url
        response.request = request
        response.headers["Content-Type"] = resource.content_type
        response.encoding = "utf-8"
        response._content = resource.body
        response._content_consumed = True
        return response
