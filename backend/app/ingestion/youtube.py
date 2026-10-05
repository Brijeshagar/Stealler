"""YouTube captions, preserved as ordered, timestamped, untrusted text."""

import logging
import math
import re
from dataclasses import dataclass
from importlib.metadata import version

import requests
from youtube_transcript_api import (
    AgeRestricted, CouldNotRetrieveTranscript, FetchedTranscript, InvalidVideoId,
    NoTranscriptFound, RequestBlocked, TranscriptsDisabled, VideoUnavailable,
    VideoUnplayable, YouTubeTranscriptApi,
)

from app.core.normalization import normalize_content
from app.core.types import SourceType
from app.core.youtube_urls import YouTubeVideo, parse_youtube_url
from app.domain.schemas import DocumentLocation, NormalizedDocument, SourceRecord
from app.ingestion.errors import IngestionError
from app.ingestion.fetching import SafeHttpFetcher
from app.ingestion.youtube_http import YouTubeSession

logger = logging.getLogger(__name__)


def validate_youtube_url(url: str) -> YouTubeVideo:
    try:
        return parse_youtube_url(url)
    except (TypeError, ValueError):
        raise IngestionError("invalid_youtube_url", "Use a valid YouTube watch, youtu.be, or Shorts video URL.") from None


@dataclass(frozen=True)
class TranscriptLimits:
    max_segments: int = 20_000
    max_text_bytes: int = 2 * 1024 * 1024

    def __post_init__(self) -> None:
        if not 1 <= self.max_segments <= 100_000 or not 1 <= self.max_text_bytes <= 16 * 1024 * 1024:
            raise ValueError("Transcript limits must be positive and within the supported bounds.")


class YouTubeAdapter:
    def __init__(
        self, *, languages: tuple[str, ...] = ("en",), fetcher: SafeHttpFetcher | None = None,
        limits: TranscriptLimits | None = None,
    ) -> None:
        if (not languages or len(languages) > 10 or any(
            not isinstance(code, str) or len(code) > 35
            or re.fullmatch(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*", code) is None
            for code in languages
        )):
            raise ValueError("Provide 1–10 language codes, for example en or en-US.")
        self.languages = tuple(languages)
        self.fetcher = fetcher or SafeHttpFetcher()
        self.limits = limits or TranscriptLimits()

    def can_handle(self, source: SourceRecord) -> bool:
        return source.source_type == SourceType.YOUTUBE and source.original_url is not None

    def extract(self, source: SourceRecord, *, allow_network: bool = False) -> NormalizedDocument:
        if not allow_network:
            raise IngestionError("network_consent_required", "Explicit network permission is required.")
        if not self.can_handle(source):
            raise IngestionError("unsupported_source", "This adapter requires a YouTube URL.", unsupported=True)
        video = validate_youtube_url(source.original_url)
        try:
            with YouTubeSession(video, self.fetcher) as session:
                transcript = YouTubeTranscriptApi(http_client=session).fetch(
                    video.video_id, languages=self.languages, preserve_formatting=True,
                )
                content, locations = self._normalize(transcript, video.video_id)
                metadata = self._metadata(session, video)
            return NormalizedDocument(
                content=content, title=metadata.get("title"), language=transcript.language_code,
                extractor_name="youtube-transcript-api", extractor_version=version("youtube-transcript-api"),
                locations=locations, metadata={
                    **metadata, "original_url": source.original_url, "canonical_url": video.canonical_url,
                    "video_id": video.video_id, "language_name": transcript.language,
                    "is_generated": transcript.is_generated, "segment_count": len(locations),
                    "requested_languages": list(self.languages), "untrusted_source_content": True,
                    "text_format": "timestamped-transcript-v1",
                },
            )
        except IngestionError:
            raise
        except TranscriptsDisabled:
            raise IngestionError("transcripts_disabled", "Captions are disabled or unavailable for this video.", unsupported=True) from None
        except NoTranscriptFound:
            raise IngestionError("transcript_language_unavailable", "No captions match the requested languages.", unsupported=True) from None
        except RequestBlocked:
            raise IngestionError("youtube_access_blocked", "YouTube blocked this request or IP address; no bypass was attempted.") from None
        except (AgeRestricted, VideoUnavailable, VideoUnplayable, InvalidVideoId):
            raise IngestionError("video_unavailable", "The video is unavailable, restricted, or cannot be played anonymously.") from None
        except requests.RequestException:
            raise IngestionError("youtube_network_error", "The YouTube caption request failed.") from None
        except CouldNotRetrieveTranscript as error:
            logger.warning("Caption retrieval failed (%s)", type(error).__name__)
            raise IngestionError("youtube_api_error", "YouTube could not provide captions through the supported API.") from None
        except Exception as error:
            # Library/parser contracts can change independently of this application.
            # Never include upstream bodies, caption text, or signed URLs in errors.
            logger.warning("Unexpected YouTube response (%s)", type(error).__name__)
            raise IngestionError("youtube_api_changed", "The caption library returned an unsupported response format.") from None

    def _normalize(self, transcript: FetchedTranscript, video_id: str) -> tuple[str, list[DocumentLocation]]:
        if (not isinstance(transcript, FetchedTranscript) or transcript.video_id != video_id
                or transcript.language_code not in self.languages or not isinstance(transcript.language, str)
                or len(transcript.language) > 200 or not isinstance(transcript.is_generated, bool)):
            raise IngestionError("invalid_transcript", "YouTube returned inconsistent transcript metadata.")
        if len(transcript.snippets) > self.limits.max_segments:
            raise IngestionError("transcript_too_large", "Transcript exceeds the segment limit; nothing was truncated.")
        blocks: list[str] = []
        locations: list[DocumentLocation] = []
        offset = byte_count = 0
        meaningful = False
        for snippet in transcript.snippets:
            if (not isinstance(snippet.text, str) or any(
                isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value) or value < 0
                for value in (snippet.start, snippet.duration)
            ) or not math.isfinite(snippet.start + snippet.duration)):
                raise IngestionError("invalid_transcript", "Transcript contains invalid text or timestamps.")
            text = normalize_content(snippet.text)
            meaningful = meaningful or bool(text.strip())
            # Timings are content too: retiming alone must create a new version.
            # repr(float) retains round-trip precision; no rounding or sorting.
            block = f"[start={float(snippet.start)!r}s duration={float(snippet.duration)!r}s]\n{text}"
            byte_count += len(block.encode("utf-8")) + (2 if blocks else 0)
            if byte_count > self.limits.max_text_bytes:
                raise IngestionError("transcript_too_large", "Transcript exceeds the text limit; nothing was truncated.")
            if blocks:
                offset += 2
            locations.append(DocumentLocation(
                start_offset=offset, end_offset=offset + len(block),
                start_seconds=snippet.start, end_seconds=snippet.start + snippet.duration,
            ))
            offset += len(block)
            blocks.append(block)
        if not meaningful:
            raise IngestionError("empty_transcript", "The available captions contain no readable text.")
        return "\n\n".join(blocks), locations

    @staticmethod
    def _metadata(session: YouTubeSession, video: YouTubeVideo) -> dict[str, str]:
        # oEmbed is optional. Failure must not discard a successfully fetched transcript.
        try:
            response = session.get("https://www.youtube.com/oembed", params={"url": video.canonical_url, "format": "json"})
            response.raise_for_status()
            payload = response.json()
            result = {"metadata_status": "available"}
            for name, limit in (("title", 1000), ("author_name", 1000), ("author_url", 8192)):
                value = payload.get(name)
                if isinstance(value, str) and value.strip() and len(value) <= limit:
                    result[name] = normalize_content(value)
            return result
        except Exception as error:
            logger.info("Optional YouTube metadata unavailable (%s)", type(error).__name__)
            return {"metadata_status": "unavailable"}
