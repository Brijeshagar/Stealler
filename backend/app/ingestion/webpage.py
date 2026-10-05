"""Trafilatura adapter: in-memory extraction with no library-managed network access."""

import logging
from urllib.parse import urljoin

import trafilatura

from app.core.types import SourceType
from app.domain.schemas import NormalizedDocument, SourceRecord
from app.ingestion.adapters import SourceAdapter  # Re-export the original import path for compatibility.
from app.ingestion.errors import IngestionError
from app.ingestion.fetching import FetchedPage, SafeWebFetcher, validate_web_url

logger = logging.getLogger(__name__)


class WebpageAdapter:
    def __init__(self, fetcher: SafeWebFetcher | None = None) -> None:
        self.fetcher = fetcher or SafeWebFetcher()

    def can_handle(self, source: SourceRecord) -> bool:
        return source.source_type == SourceType.WEBSITE and source.original_url is not None

    def extract(self, source: SourceRecord, *, allow_network: bool = False) -> NormalizedDocument:
        if not self.can_handle(source):
            raise IngestionError("unsupported_source", "This adapter accepts webpage sources only.", unsupported=True)
        page = self.fetcher.fetch(source.original_url, allow_network=allow_network)
        return self.extract_page(page, original_url=source.original_url)

    def extract_page(self, page: FetchedPage, *, original_url: str) -> NormalizedDocument:
        """No raw HTML, scripts, network responses, or summaries are persisted."""
        try:
            tree = trafilatura.load_html(page.body)
            if tree is None:
                raise IngestionError("unreadable_page", "The webpage contained no readable article text.")
            metadata = trafilatura.extract_metadata(tree, default_url=page.final_url, extensive=False)
            declared = next((
                element.get("href") for element in tree.iter("link")
                if "canonical" in (element.get("rel") or "").lower().split() and element.get("href")
            ), None)
            canonical = None
            if declared:
                try:
                    canonical = validate_web_url(urljoin(page.final_url, declared))
                except IngestionError:
                    pass  # Retain the declared value as untrusted metadata, never follow it.
            published_raw = next((
                element.get("content") for element in tree.iter("meta")
                if (element.get("property") or element.get("name") or "").lower()
                in {"article:published_time", "datepublished", "date"}
            ), None)
            language = tree.get("lang") or metadata.language
            extracted = trafilatura.extract(
                tree, url=page.final_url, output_format="markdown", favor_recall=True,
                include_formatting=True, include_tables=True, include_links=True,
                include_comments=False, deduplicate=False,
            )
            if not extracted or not extracted.strip():
                raise IngestionError("unreadable_page", "The webpage contained no readable article text.")
            return NormalizedDocument(
                content=extracted, title=metadata.title, language=language,
                mime_type=page.content_type, extractor_name="trafilatura",
                extractor_version=trafilatura.__version__,
                metadata={
                    "original_url": original_url, "final_url": page.final_url,
                    "redirect_chain": list(page.redirect_chain),
                    "canonical_url": canonical, "declared_canonical_url": declared,
                    "description": metadata.description, "publication_date": metadata.date,
                    "publication_date_raw": published_raw, "author": metadata.author,
                    "publication_date_is_inferred": bool(metadata.date and not published_raw),
                    "text_format": "markdown", "untrusted_source_content": True,
                },
            )
        except IngestionError:
            raise
        except Exception as error:
            # Third-party parser failures must not expose fetched content in logs or results.
            logger.warning("Webpage extraction failed (%s)", type(error).__name__)
            raise IngestionError("extraction_error", "The webpage could not be extracted safely.") from None
