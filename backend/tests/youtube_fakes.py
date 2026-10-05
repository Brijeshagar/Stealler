"""Synthetic YouTube HTTP responses exercised by the real transcript library."""

import json
from html import escape

from app.domain.sources import SourceService
from app.ingestion.fetching import SafeHttpFetcher
from app.ingestion.service import YouTubeIngestionService
from app.ingestion.youtube import YouTubeAdapter
from tests.web_fakes import FakeResponse, FakeTransport

VIDEO_ID = "AbCdEfGh_12"
URL = f"https://www.youtube.com/watch?v={VIDEO_ID}"
SEGMENTS = [("Café preserves all words.\n    print('hello')", 0.0, 2.75),
            ("[music] Useful repeated information. " * 12, 2.75, 4.125)]


def json_response(payload: object) -> FakeResponse:
    return FakeResponse(json.dumps(payload).encode(), headers={"Content-Type": "application/json"})


def watch_response() -> FakeResponse:
    return FakeResponse(b'<html><script>var config={"INNERTUBE_API_KEY":"test-key"};</script></html>')


def track(video_id: str = VIDEO_ID, language: str = "en", *, generated: bool = False, url: str | None = None) -> dict:
    return {
        "baseUrl": url or f"https://www.youtube.com/api/timedtext?v={video_id}&lang={language}&signature=not-persisted",
        "languageCode": language, "name": {"runs": [{"text": "English"}]},
        **({"kind": "asr"} if generated else {}),
    }


def player_response(tracks: list[dict] | None = None) -> FakeResponse:
    return json_response({
        "playabilityStatus": {"status": "OK"},
        "captions": {"playerCaptionsTracklistRenderer": {"captionTracks": tracks if tracks is not None else [track()]}},
    })


def caption_response(segments: list[tuple[str, float, float]] | None = None) -> FakeResponse:
    segments = SEGMENTS if segments is None else segments
    xml = "<transcript>" + "".join(
        f'<text start="{start}" dur="{duration}">{escape(escape(text))}</text>' for text, start, duration in segments
    ) + "</transcript>"
    return FakeResponse(xml.encode("utf-8"), headers={"Content-Type": "text/xml"})


def responses(video_id: str = VIDEO_ID, segments: list[tuple[str, float, float]] | None = None) -> list[FakeResponse]:
    return [watch_response(), player_response([track(video_id)]), caption_response(segments),
            json_response({"title": "A useful demonstration", "author_name": "Example author",
                           "author_url": "https://www.youtube.com/@example"})]


def ingestor(service: SourceService, transport: FakeTransport, **options: object) -> YouTubeIngestionService:
    return YouTubeIngestionService(service, YouTubeAdapter(fetcher=SafeHttpFetcher(transport=transport), **options))
