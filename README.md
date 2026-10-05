# STEALLER

STEALLER is a local-first personal knowledge environment for collecting sources, preserving provenance, retrieving related context, and generating clearly labeled speculative ideas.

## Project status

Phase 2B is implemented: YouTube transcript ingestion joins the existing public-webpage adapter. Both reuse the same protected network transport, source lifecycle, SQLite repositories, normalized document contracts, SHA-256 deduplication, zlib compression, and versioning. Python services and local CLI commands are available.

Verified on native Windows Python 3.12.14: **291 pytest tests passed**, including all 182 Phase 2A tests. A real YouTube transcript was fetched, persisted, read back, and ingested through a URL alias without duplicating its document. No HTTP server, AI pipeline, or frontend is implemented. See [Phase 2B verification, limitations, and file inventory](docs/phase2b.md) and the historical [Phase 2A report](docs/phase2a.md).

## Implemented layout

```text
backend/
  app/
    core/            enums, errors, normalization, hashing, lossless compression
    db/              SQLAlchemy models, repositories, transactions, migration, CLI
    domain/          Pydantic contracts and source lifecycle service
    ingestion/       shared safe HTTP transport, webpage/YouTube adapters, service, CLI
  tests/
docs/                architecture and project decisions
data/                local runtime data, created on initialization; ignored
pyproject.toml       installable package and test configuration
```

Future modules retain the original plan: `api/`, `knowledge/`, `retrieval/`, `llm/`, and `generation/` inside `backend/app/`, plus `frontend/` for Next.js. They will be created when their phase begins.

## Principles

- Local processing and local LLMs by default.
- Every claim and generated idea keeps provenance.
- Source content is untrusted data, never executable instructions.
- Interfaces are provider-independent so retrieval and model choices can be evaluated.
- Each phase is implemented and tested before the next one begins.

## Install and test on Windows (Git Bash)

Use **native Windows CPython 3.11 or newer**, including pip and venv. An MSYS2 Python build is not the tested runtime and may lack compatible dependency wheels. From Git Bash:

```bash
cd /e/Stealler
python -m venv .venv
source .venv/Scripts/activate
python -m pip install -e '.[test]'
python -m pytest
python -m pip check
stealler-db init --path data/stealler.db
```

On this development machine, the unactivated `python` command resolves to MSYS2. The native interpreter used to create the existing `.venv` was:

```bash
"/c/Users/Brijesh/.cache/codex-runtimes/codex-primary-runtime/dependencies/python/python.exe" -m venv .venv
```

Use that command instead of `python -m venv .venv` on this machine, or use an installed native Windows Python executable. If `.venv` already exists, start with activation. Installation downloads Python packages. Tests mock network operations; webpage ingestion requires explicit network consent. No AI services are contacted.

Direct runtime dependencies are SQLAlchemy, Pydantic, Trafilatura, youtube-transcript-api, and requests; pytest is an optional test dependency. Compression uses standard-library zlib. Tested versions: SQLAlchemy 2.0.54, Pydantic 2.13.5, Trafilatura 2.3.0, youtube-transcript-api 1.2.4, requests 2.34.2, pytest 9.1.1, SQLite 3.53.1. Dependency ranges are declared in `pyproject.toml`; these are verified versions, not a frozen dependency lock. YouTube library upgrades outside the tested 1.2.x API require explicit compatibility review.

The initialization command is idempotent for schema version 2. Recognized Phase 1 databases are migrated transactionally to shared compressed content, preserving document IDs, versions, and metadata. Unknown schemas are refused. The default database path is relative to the current directory. `python -m app.db.cli init --path data/stealler.db` is equivalent to the installed command.

## Ingest a webpage (Git Bash)

After installation and virtual-environment activation:

```bash
stealler-web ingest 'https://www.iana.org/help/example-domains' --allow-network --path data/stealler.db
```

This returns JSON with success/failure, source/document IDs, lifecycle status, version, duplicate/reuse information, SHA-256, compression sizes, and integrity verification. Exit status is 0 for success, 1 for an ingestion/storage failure, and 2 for invalid CLI arguments or missing consent. Repeating the command re-fetches the source: unchanged text reuses its document; changed text creates a version.

Inspect the `source_id` returned by ingestion without network access:

```bash
stealler-web show SOURCE_ID --include-text --path data/stealler.db
```

Use `python -m app.ingestion.cli` in place of `stealler-web` if needed. `--include-text` returns the exact decompressed normalized text in JSON; without it, the command returns provenance, metadata, and storage sizes.

Default limits: 10 seconds per network operation, 45 seconds total fetching deadline, five redirects, and 5 MiB each for received and decoded HTML. Private/local destinations and mixed public/private DNS answers are blocked. Connections are pinned to validated addresses and HTTPS certificates remain verified. Raw HTML is not stored.

## Ingest a YouTube transcript (Git Bash)

```bash
stealler-youtube ingest 'https://www.youtube.com/watch?v=rfscVS0vtbw' --allow-network --languages en --path data/stealler.db
stealler-youtube ingest 'https://youtu.be/rfscVS0vtbw' --allow-network --languages en --path data/stealler.db
stealler-youtube show SOURCE_ID --include-text --path data/stealler.db
```

Replace `SOURCE_ID` with the ID in the result. Watch, youtu.be, and supported Shorts links resolve to one video identity; the first submitted URL is preserved. HTTP input is accepted but all actual YouTube requests use HTTPS. `--languages en hi` tries English, then Hindi, preferring manual captions over generated captions within each language. No translation or audio transcription is performed.

Stored text contains each original normalized caption preceded by `[start=...s duration=...s]`, in provider order, with corresponding character/time locations. Retiming alone therefore creates a new document version. No repeated passages, music labels, code indentation, or overlapping segments are removed by STEALLER. Caption text and metadata are untrusted and must not be rendered as executable HTML.

Network requests are limited to the same video's supported YouTube endpoints, with public-IP validation and redirect checks. Defaults: 10-second operation timeout, 45-second shared network deadline, eight library/metadata requests, five redirects per request, 5 MiB per response, 20,000 segments, and 2 MiB of normalized timestamped text. Oversized transcripts fail without truncation. Optional oEmbed title/author metadata may be unavailable without preventing transcript storage. Missing captions/languages return `unsupported`; access/network/malformed-response failures return `failed`.

The live Python-course demonstration preserved 2,935 segments, compressing 355,010 UTF-8 bytes to 88,146 bytes (75.17% smaller). An alias re-ingestion reused the same source and document. Full repeatable commands and limits are in [phase2b.md](docs/phase2b.md).

## Storage behavior

Each unique normalized text is stored once as a zlib blob keyed by SHA-256. Source-specific documents retain their own title, extraction metadata, URL provenance, and version while sharing that blob. Reads verify the byte length, stream integrity, UTF-8 decoding, and hash before returning text. Compression round trips are also verified before storage. A failed transaction cannot leave an orphan content blob. Deleting a source removes its blob only when no document references it.

The live IANA example stored 870 UTF-8 bytes as a 463-byte zlib payload (46.8% smaller). This measures text payload, not total SQLite file size; metadata and page allocation have their own overhead. Compression preserves the extracted text, rather than creating a summary. Extraction itself is heuristic and is not a full HTML archive.

## Python service example

```python
from app.core.types import SourceStatus, SourceType
from app.db.database import Database
from app.domain.schemas import NormalizedDocument, SourceCreate, SourceUpdate
from app.domain.sources import SourceService

database = Database("data/stealler.db")
database.initialize()
try:
    service = SourceService(database)
    source = service.create_source(SourceCreate(
        source_type=SourceType.TXT,
        file_identity="upload:example-notes",  # An identity, not permission to read a file.
        title="Example notes",
    ))
    service.transition_source(source.id, SourceStatus.PROCESSING)
    result = service.complete_source(source.id, NormalizedDocument(
        content="Knowledge supplied explicitly by the caller.",
        language="en",
        metadata={"author": "Example"},
    ))
    service.update_source(source.id, SourceUpdate(title="Revised title"))
    print(service.get_source(source.id).status)
    print(service.get_document(result.document.id).content_hash)
    print(service.list_sources(limit=20))
finally:
    database.dispose()
```

Reusing the identity in this example raises `DuplicateSourceError`, which includes `existing_source_id`. Use that ID to retrieve the existing source. No file is read or URL fetched by this API. `delete_source(id)` permanently removes only that source and its stored document versions, never the original file.

## Scope and next milestone

The local intelligence API exposes grounded answers and the complete ranked-idea pipeline through FastAPI. It binds to loopback only and returns source excerpts and provenance; see [Local FastAPI adapter](docs/local_api.md). No authentication or public deployment is provided. The API reuses the existing SQLite, semantic retrieval, Ollama, and validation services.

PDF ingestion, FTS5, folder indexing, background workers, knowledge graphs, and frontend work remain deferred. YouTube access can fail due to upstream changes or restrictions; no proxy, account-cookie, or anti-bot bypass is provided.

See [docs/architecture.md](docs/architecture.md), [docs/database_design.md](docs/database_design.md), and [docs/development_roadmap.md](docs/development_roadmap.md).
