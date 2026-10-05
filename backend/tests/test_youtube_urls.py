import pytest

from app.core.errors import DuplicateSourceError
from app.core.types import SourceType
from app.core.youtube_urls import parse_youtube_url
from app.domain.schemas import SourceCreate
from app.domain.sources import SourceService
from app.ingestion.service import YouTubeIngestionService
from tests.youtube_fakes import VIDEO_ID, URL


@pytest.mark.parametrize("url", [
    URL, f"https://youtu.be/{VIDEO_ID}?t=12", f"http://youtube.com/watch?v={VIDEO_ID}&list=example",
    f"https://www.youtube.com/shorts/{VIDEO_ID}", f"https://m.youtube.com/shorts/{VIDEO_ID}/?feature=share",
    f"HTTPS://WWW.YOUTUBE.COM:443/watch?feature=share&v={VIDEO_ID}#t=3",
])
def test_accepted_forms_share_identity(url: str) -> None:
    assert parse_youtube_url(url).video_id == VIDEO_ID
    assert parse_youtube_url(url).canonical_url == URL


@pytest.mark.parametrize("url", [
    "", "youtube.com/watch?v=AbCdEfGh_12", "file:///C:/secret", "ftp://youtube.com/watch?v=AbCdEfGh_12",
    "http://localhost/watch?v=AbCdEfGh_12", "http://127.0.0.1/watch?v=AbCdEfGh_12",
    "https://youtube.com.evil.test/watch?v=AbCdEfGh_12", "https://evil.test/?url=" + URL,
    "https://user:password@youtube.com/watch?v=AbCdEfGh_12", "https://youtube.com:444/watch?v=AbCdEfGh_12",
    "https://youtube.com/watch", "https://youtube.com/watch?v=", "https://youtube.com/watch?v=short",
    "https://youtube.com/watch?v=AbCdEfGh_123", "https://youtube.com/watch?v=AbCdEfGh.12",
    "https://youtube.com/watch?v=AbCdEfGh_12&v=AbCdEfGh_12", "https://youtu.be/AbCdEfGh_12/extra",
    "https://youtu.be/AbCdEfGh_12?v=AbCdEfGh_12", "https://youtube.com/embed/AbCdEfGh_12",
    "https://youtube.com/shorts/AbCdEfGh_12?v=AbCdEfGh_12", "https://youtube.com/shorts/AbCdEfGh_1%32",
    "https://youtube.com/playlist?list=AbCdEfGh_12", "https://youtube.com/watch?v=日本語_____123",
    "https://youtube.com\\@evil.test/watch?v=AbCdEfGh_12", URL + "\n", URL + "&q=" + "x" * 8192,
])
def test_invalid_urls_do_not_create_sources(service: SourceService, url: str) -> None:
    with pytest.raises(ValueError):
        parse_youtube_url(url)
    result = YouTubeIngestionService(service).ingest(url, allow_network=True)
    assert result.error.code == "invalid_youtube_url" and result.source_id is None
    assert service.list_sources() == []


def test_source_registration_uses_video_identity_and_keeps_original(service: SourceService) -> None:
    original = f"https://youtu.be/{VIDEO_ID}?t=50"
    source = service.create_source(SourceCreate(source_type=SourceType.YOUTUBE, original_url=original))
    with pytest.raises(DuplicateSourceError) as duplicate:
        service.create_source(SourceCreate(source_type=SourceType.YOUTUBE, original_url=URL))
    assert duplicate.value.existing_source_id == source.id
    assert source.original_url == original and source.canonical_url == URL
