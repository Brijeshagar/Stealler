"""Strict YouTube identity parsing; no redirects, DNS, or network access."""

import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

from app.core.normalization import canonicalize_url

VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
YOUTUBE_HOSTS = frozenset({"youtube.com", "www.youtube.com", "m.youtube.com"})


@dataclass(frozen=True)
class YouTubeVideo:
    video_id: str
    canonical_url: str


def parse_youtube_url(url: str) -> YouTubeVideo:
    """Accept watch, youtu.be, and Shorts URLs and collapse aliases to one identity."""
    if len(url) > 8192:
        raise ValueError("YouTube URL exceeds the length limit.")
    parts = urlsplit(canonicalize_url(url))
    if parts.port is not None:
        raise ValueError("Only standard HTTP/HTTPS YouTube ports are supported.")
    query = parse_qs(parts.query, keep_blank_values=True, max_num_fields=50)
    if parts.hostname in YOUTUBE_HOSTS and parts.path == "/watch":
        ids = query.get("v", [])
        if len(ids) != 1:
            raise ValueError("A watch URL must contain exactly one video ID.")
        video_id = ids[0]
    elif parts.hostname == "youtu.be":
        video_id = parts.path.removeprefix("/").removesuffix("/")
        if "v" in query:
            raise ValueError("A short link must not contain a second video identity.")
    elif parts.hostname in YOUTUBE_HOSTS and parts.path.startswith("/shorts/"):
        video_id = parts.path.removeprefix("/shorts/").removesuffix("/")
        if "v" in query:
            raise ValueError("A Shorts URL must not contain a second video identity.")
    else:
        raise ValueError("Use a YouTube watch URL, youtu.be link, or supported Shorts URL.")
    if VIDEO_ID.fullmatch(video_id) is None:
        raise ValueError("A YouTube video ID must contain exactly 11 letters, digits, underscores, or hyphens.")
    return YouTubeVideo(video_id, f"https://www.youtube.com/watch?v={video_id}")
