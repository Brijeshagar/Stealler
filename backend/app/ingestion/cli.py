"""Windows/Git Bash entry points for explicit ingestion and offline inspection."""

import argparse
import json
import logging
from pathlib import Path

from app.core.errors import SteallerError
from app.core.types import SourceType
from app.db.database import Database
from app.domain.sources import SourceService
from app.ingestion.service import WebpageIngestionService, YouTubeIngestionService


def main(source_type: SourceType = SourceType.WEBSITE) -> int:
    parser = argparse.ArgumentParser(description=f"Ingest one {source_type.value} source or inspect its stored document.")
    commands = parser.add_subparsers(dest="command", required=True)
    ingest = commands.add_parser("ingest", help="Fetch one source with explicit network consent")
    ingest.add_argument("url")
    ingest.add_argument("--allow-network", action="store_true")
    ingest.add_argument("--path", type=Path, default=Path("data/stealler.db"))
    if source_type == SourceType.YOUTUBE:
        ingest.add_argument("--languages", nargs="+", default=["en"], help="Caption language codes in preference order; no translation")
    show = commands.add_parser("show", help="Read the active document from SQLite without network access")
    show.add_argument("source_id")
    show.add_argument("--include-text", action="store_true")
    show.add_argument("--path", type=Path, default=Path("data/stealler.db"))
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    if args.command == "ingest" and not args.allow_network:
        parser.error("Ingestion requires --allow-network; no source will be fetched without consent.")
    if args.command == "ingest":
        # Validate adapter options before creating or modifying the database.
        from app.ingestion.youtube import YouTubeAdapter

        try:
            adapter = YouTubeAdapter(languages=tuple(args.languages)) if source_type == SourceType.YOUTUBE else None
        except ValueError as error:
            parser.error(str(error))
    database = Database(args.path)
    try:
        database.initialize()
        sources = SourceService(database)
        if args.command == "ingest":
            ingestion = YouTubeIngestionService(sources, adapter) if source_type == SourceType.YOUTUBE else WebpageIngestionService(sources)
            result = ingestion.ingest(args.url, allow_network=args.allow_network)
            print(json.dumps(result.model_dump(mode="json"), ensure_ascii=True, indent=2))
            return 0 if result.success else 1
        source = sources.get_source(args.source_id)
        document = sources.get_active_document(args.source_id)
        data = document.model_dump(mode="json", exclude=set() if args.include_text else {"content"}) if document else None
        print(json.dumps({"source": source.model_dump(mode="json"), "document": data}, ensure_ascii=True, indent=2))
        return 0
    except SteallerError as error:
        print(json.dumps({"success": False, "error": str(error)}, ensure_ascii=True))
        return 1
    finally:
        database.dispose()


def youtube_main() -> int:
    return main(SourceType.YOUTUBE)


if __name__ == "__main__":
    raise SystemExit(main())
