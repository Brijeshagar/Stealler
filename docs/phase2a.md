# Phase 2A: Webpage Ingestion

## Delivered

An explicitly authorized webpage request follows the existing pending/processing/completed lifecycle, with failed/unsupported outcomes recorded when appropriate. The fetcher validates public DNS/IP destinations at every redirect, connects to a pinned IP, verifies HTTPS certificates against the original hostname, and enforces limits. Trafilatura extracts normalized Markdown and metadata. The existing source service commits a document version and shared compressed text together.

Original source URLs and IDs remain stable. A page-declared canonical URL is untrusted metadata, not a new source identity or an instruction to make another request. Multiple origins can reference the same stored text without losing their own provenance. Changed text creates a version; unchanged text retains the original document and its first-capture metadata, matching Phase 1 behavior.

## Exact Git Bash commands

The native Windows `.venv` already exists in this workspace. From Git Bash:

```bash
cd /e/Stealler
source .venv/Scripts/activate
python -m pip install -e '.[test]'
python -m pytest
python -m pip check
stealler-db init --path data/stealler.db
stealler-web ingest 'https://www.iana.org/help/example-domains' --allow-network --path data/stealler.db
```

Inspect the real example already stored in this workspace:

```bash
stealler-web show 0964e792-8829-4c0d-8985-b2a030a1b6fa --include-text --path data/stealler.db
```

On a fresh database, substitute the `source_id` returned by ingestion. Both commands print JSON; inspection performs no network requests. Without `--include-text`, inspection prints only metadata and storage statistics. `python -m app.ingestion.cli` is equivalent to `stealler-web`.

For a fresh virtual environment, use the native Windows interpreter instructions in [README](../README.md); this machine's unactivated `python` is an MSYS2 build.

Display the deterministic compression test's measured sizes:

```bash
python -m pytest backend/tests/test_compression.py::test_compression_storage_demonstration -s -q
```

## Executed verification (2026-10-04, Asia/Calcutta)

- Full suite: **182 passed**, native Windows Python 3.12.14, pytest 9.1.1. Original lifecycle and document tests remain; storage/schema assertions were adapted to schema 2.
- `python -m pip check`: no broken requirements.
- Trafilatura 2.3.0, SQLAlchemy 2.0.54, Pydantic 2.13.5, SQLite 3.53.1.
- Tests mock DNS/HTTP, keep real extraction, and block unintended network connections.
- Migration tests verify exact legacy text, IDs, versions, provenance, shared-content deduplication, and rollback after corrupt data or an interrupted table rebuild.
- Windows/Git Bash CLI activation and stored-document inspection were executed successfully.

### Real end-to-end example

Fetched [IANA: Example Domains](https://www.iana.org/help/example-domains) using STEALLER's actual HTTPS fetcher, then read it from SQLite and re-ingested it. The first sandboxed attempt failed with a recorded network error; the approved live request succeeded. The earlier error remains historical diagnostics, consistent with Phase 1's failure-retention policy.

| Field | Verified result |
| --- | --- |
| Source ID | `0964e792-8829-4c0d-8985-b2a030a1b6fa` |
| Document ID | `22e2130e-fe53-4aad-beab-db762aac6578` |
| Status/version | completed / 1 |
| SHA-256 | `e47b5c4cfcfa954c50371c1e2f49aa570ddc597d99e9bead8cb8126c21b445e6` |
| Original UTF-8 text | 870 bytes |
| zlib payload | 463 bytes |
| Payload saving | 407 bytes / 46.8% |
| Exact integrity verification | true |
| Second successful ingestion | same source and document; reused_document=true |

The synthetic compression test reports 13,500 bytes before and 188 bytes after; its repeated text compresses unusually well and is not a general expected ratio. The real webpage measurement above is more representative of that specific article. Both measurements exclude SQLite page/index/provenance overhead.

## Limits and deliberate exclusions

- Static HTML only. No JavaScript execution, login/session browsing, crawling, YouTube, PDF parsing, or filesystem indexing. Pages requiring those capabilities may fail or yield incomplete content.
- Default fetch limits: 10 seconds per operation, 45 seconds total, five redirects, and 5 MiB each of wire and decoded response bytes. `FetchLimits` is configurable through Python within validated bounds.
- Only `text/html` and `application/xhtml+xml` are accepted. Missing/incorrect content types fail. Identity and gzip HTTP encodings are supported; Brotli/other encodings are rejected. Proxy environment variables are not used. Sites requiring a proxy, authentication, or special bot handling may fail.
- DNS uses a bounded four-thread resolver pool. The caller's lookup wait is bounded; Python cannot cancel an OS DNS lookup already running in a resolver thread. No socket is opened from a late resolver result.
- Trafilatura uses article-extraction heuristics. Recall is favored; headings, paragraphs, code, and tables are retained when extracted, and segment deduplication is disabled. This is not a lossless archive of the entire HTML page. Lossless compression begins at the normalized extracted text and never summarizes or truncates it.
- Metadata is untrusted. Publication dates can be inferred and are marked accordingly for new extractions; absent fields are null. Original and final URLs are always preserved. Metadata-only changes do not create a new document version, matching existing behavior.
- zlib may enlarge tiny text. The 64 MiB storage limit fails explicitly rather than discarding content. Shared blobs reduce repeated text storage, but SQLite metadata/index/page overhead remains. Migration does not automatically shrink the database file with VACUUM.
- Synchronous local CLI/Python services only. No server, queue, worker recovery, embeddings, FAISS, LLM, frontend, or idea generation. A process killed while processing still requires explicit failure/requeue handling.
- Only the known schema-1 to schema-2 migration is supported. Later or manually changed schemas are refused; no general migration framework is installed.

## Files added

```text
backend/app/core/compression.py
backend/app/db/migrations.py
backend/app/ingestion/__init__.py
backend/app/ingestion/errors.py
backend/app/ingestion/fetching.py
backend/app/ingestion/webpage.py
backend/app/ingestion/service.py
backend/app/ingestion/cli.py
backend/tests/__init__.py
backend/tests/web_fakes.py
backend/tests/fixtures/article.html
backend/tests/test_compression.py
backend/tests/test_fetching.py
backend/tests/test_migrations.py
backend/tests/test_webpage_ingestion.py
docs/phase2a.md
```

## Files modified

```text
pyproject.toml
backend/app/core/errors.py
backend/app/db/database.py
backend/app/db/models.py
backend/app/db/repositories.py
backend/app/domain/schemas.py
backend/app/domain/sources.py
backend/tests/conftest.py
backend/tests/test_database.py
README.md
docs/architecture.md
docs/database_design.md
docs/requirements.md
docs/development_roadmap.md
```

Runtime-only changes: the existing ignored `data/stealler.db` was migrated to schema 2 and contains the real IANA example; `.venv` received Trafilatura and its dependencies; generated package/test caches were refreshed. No new database system, compression dependency, or later-phase component was added.

## Implementation references

- [Trafilatura extraction options](https://trafilatura.readthedocs.io/en/latest/corefunctions.html): Markdown output, formatting/tables, favoring recall, and disabling segment deduplication.
- [Python zlib](https://docs.python.org/3/library/zlib.html): standard-library lossless compression and bounded stream decompression.

Phase 2A is the stopping point. No later milestone has been started.
