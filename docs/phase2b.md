# Phase 2B — YouTube transcript ingestion

Phase 2B only is complete. No PDF ingestion, embeddings, FAISS, RAG, LLM integration, frontend, or idea synthesis was added.

## Verification

Native Windows CPython 3.12.14: **291 tests passed** (all 182 Phase 2A tests plus 109 new cases). `python -m pip check` reports no broken requirements. Verified youtube-transcript-api 1.2.4, requests 2.34.2, and package version 0.3.0. Tests block real sockets/DNS and exercise the real transcript library against synthetic HTTP fixtures; error-contract tests additionally mock library calls.

The unchanged migration, integrity, transaction, webpage, source, and document suites all pass. Phase 2B uses schema version 2 without a new migration. It adds no database or compression dependency. The [upstream public instance API and injected session](https://github.com/jdepoix/youtube-transcript-api) supply caption selection/parsing; all network traffic goes through STEALLER's existing protected transport.

## Install and test in Git Bash

The existing project virtual environment uses native Windows Python. Do not recreate it if it already exists:

```bash
cd /e/Stealler
source .venv/Scripts/activate
python -m pip install -e '.[test]'
python -m pip check
python -m pytest -q
```

For a fresh environment, run this before activation on this machine (unactivated `python` resolves to MSYS2):

```bash
"/c/Users/Brijesh/.cache/codex-runtimes/codex-primary-runtime/dependencies/python/python.exe" -m venv .venv
```

On another Windows machine use `py -3 -m venv .venv` with native CPython 3.11 or newer. Installation needs package-download access. Tests do not access YouTube.

Run just the milestone tests and the deterministic compression-size demonstration:

```bash
python -m pytest -q backend/tests/test_youtube_urls.py backend/tests/test_youtube_http.py backend/tests/test_youtube_ingestion.py backend/tests/test_youtube_cli.py
python -m pytest -q -s backend/tests/test_youtube_ingestion.py::test_library_extraction_persistence_compression_and_reopen
```

The synthetic fixture reports **549 UTF-8 bytes -> 133 zlib bytes**, with exact decompression verified.

## Real demonstration procedure

Run these with Internet access and the environment activated. The example is freeCodeCamp.org's [Learn Python - Full Course for Beginners](https://www.youtube.com/watch?v=rfscVS0vtbw). Captions can change or become unavailable upstream.

```bash
stealler-youtube ingest 'https://www.youtube.com/watch?v=rfscVS0vtbw' --languages en --allow-network --path data/phase2b-demo.db
stealler-youtube ingest 'https://youtu.be/rfscVS0vtbw' --languages en --allow-network --path data/phase2b-demo.db
```

Both commands return JSON. The second should report the same `source_id` and `document_id`, `reused_source: true`, and `reused_document: true` if captions and timings have not changed. A changed transcript produces a new version. The first registered URL is retained, not replaced by the later alias. All source lifecycle transitions and document/blob changes use the existing services and transactions.

Copy the returned `source_id` into this command for offline verified decompression and timestamp inspection:

```bash
stealler-youtube show SOURCE_ID --include-text --path data/phase2b-demo.db
```

`show` without `--include-text` omits text but still returns provenance, location records, and storage sizes. Exit codes are 0 for success, 1 for ingestion/storage failure, and 2 for invalid CLI arguments or omitted network consent. An error includes a stable code and whether its lifecycle failure was recorded.

### Actual live result, 2026-10-04

The initial sandboxed request failed safely with `network_error`. An authorized run outside the network sandbox then completed, and a second request using youtu.be reused the document. No access-control bypass or proxy was used.

- Database: `data/phase2b-demo.db`, separate from the existing `data/stealler.db`.
- Source: `ea1e0436-c134-42a7-8fca-5430c380e541`.
- Document: `bc0eb15c-1f10-4df0-8b0d-f7eb116cc20a`, version 1.
- Captions: English, manually created, **2,935 ordered segments**; first start 0.0 seconds, last end 16012.32 seconds (not a claim about total video duration).
- Metadata: title and author retrieved through oEmbed.
- Normalized timestamped text: **355,010 bytes**; zlib payload: **88,146 bytes**, **75.17% smaller**.
- SHA-256: `a69dc5f756aa1975bb3c54afa1ffd7f3127c6032e7502a98243cd265663ed295`.
- Verified: compression round trip, persisted readback after reopening, matching hash, one document version, and alias deduplication.

These sizes measure the text payload, not the total SQLite file. Per-document provenance/location JSON, indexes, and database page allocation have their own overhead. Historical failure fields retain the initial failed attempt even after current status becomes `completed`, as specified by the existing lifecycle.

## Python entry point

```python
from app.db.database import Database
from app.domain.sources import SourceService
from app.ingestion.service import YouTubeIngestionService

database = Database("data/stealler.db")
database.initialize()
try:
    sources = SourceService(database)
    result = YouTubeIngestionService(sources, languages=("en", "hi")).ingest(
        "https://youtu.be/rfscVS0vtbw", allow_network=True,
    )
    print(result.model_dump_json(indent=2))
finally:
    database.dispose()
```

## Representation and integrity decisions

- Watch URLs on `youtube.com`, `www.youtube.com`, and `m.youtube.com`, short links on `youtu.be`, and Shorts paths on the YouTube hosts are supported. IDs must contain exactly 11 ASCII letters/digits/underscores/hyphens. Playlists, embeds, credentials, nonstandard ports, ambiguous IDs, and other domains are rejected.
- Canonical source identity is the HTTPS watch URL; original submitted URL stays in the source and per-document provenance. Share/playback parameters do not create extra sources.
- Each stored segment is `[start=...s duration=...s]` followed by a newline and the exact NFC/LF-normalized text returned by the caption library. Blocks are separated by two newlines. Full-precision float representations are used; order, overlaps, repetitions, whitespace, and blank segments are not sorted, deduplicated, or trimmed. An entirely blank transcript fails.
- Existing `DocumentLocation` spans the whole segment block, including its prefix. Start/end seconds support later passage lookup. Original durations remain in the text prefix, avoiding subtraction-rounding loss. The text format is labeled `timestamped-transcript-v1`.
- Including timings in text lets existing SHA-256/versioning detect timing-only changes. Same words with different timings intentionally have different hashes. Identical complete timestamped content across videos shares one zlib blob while retaining separate document/source provenance.
- Compression/decompression use the unchanged verified zlib utilities. No raw caption response, watch HTML, player JSON, media, summaries, or duplicate plaintext copy is persisted. Transient responses exist only in memory.
- Metadata-only changes retain the original document metadata when an unchanged hash reuses that document, consistent with existing versioning. Source title/latest extraction time can update. Reverting to old content reactivates the old version.

## Security, bounds, and limitations

The requests-compatible session disables environment proxies/netrc and never calls requests' underlying network sender. Every request/redirect must use an allowlisted HTTPS YouTube host and the expected watch/player/timedtext/oEmbed path for the same video. Player POST bodies are checked against the video ID. Cross-host, cross-video, cross-endpoint, and HTTPS-to-HTTP redirects fail. Existing public-IP DNS validation, connection pinning, TLS verification, gzip bounds, and redirect handling remain in force.

Defaults are 10 seconds per network operation, a shared 45-second network deadline, eight library/metadata requests (each permitting at most five validated redirects), 5 MiB received/decoded per response, a 64 KiB request-body limit, 20,000 transcript segments, and 2 MiB normalized timestamped text. Exceeding a limit fails without saving a truncated successful document. The existing 64 MiB storage safety limit is unchanged. Python callers may supply existing `FetchLimits` and `TranscriptLimits` within their validated bounds.

- Only available public captions are supported. No audio/video downloads, speech recognition, automatic translation, cookies from local files, authentication, anti-bot bypass, or proxy support.
- Default language is `en`. Pass `--languages en hi` or other available language codes explicitly; requested languages are tried in order, manual then generated within each language. Generated captions may contain upstream errors.
- Missing/disabled captions and unavailable requested languages become `unsupported`. Empty/invalid captions, access restrictions, network errors, and API changes become `failed`. Optional oEmbed failure does not discard valid captions.
- Title, author name, and author URL are retained when available; publication date, video description, and total duration are not fabricated. Author links and other transcript links are never followed. All text and metadata remain untrusted.
- Preservation is exact relative to text/timings returned by youtube-transcript-api, with STEALLER's existing NFC/LF normalization. The upstream parser keeps selected formatting with `preserve_formatting=True`; this is not a raw XML archive or independent transcript-verification system.
- YouTube's API, endpoints, caption availability, regional policies, and IP blocking may change. The dependency is constrained to compatible 1.2.x versions and unexpected responses fail safely. New endpoint families require a deliberate security review, not an automatic allowlist expansion.
- Previously registered pre-2B YouTube rows with noncanonical identities are not mass-rewritten or merged. Such manually created legacy rows may require explicit reconciliation; no user records are silently removed.
- No crash-recovery worker or automatic retry queue was added. A failed refresh preserves the last successful document. A process killed while `processing` requires the existing explicit failure/requeue workflow.

## Files created

- `backend/app/core/youtube_urls.py` — strict parsing and shared video identity.
- `backend/app/ingestion/adapters.py` — relocated common adapter protocol.
- `backend/app/ingestion/youtube.py` — captions, normalization, timestamps, metadata, safe errors.
- `backend/app/ingestion/youtube_http.py` — library session bridge and endpoint policy.
- `backend/tests/youtube_fakes.py` — synthetic HTTP/caption fixtures.
- `backend/tests/test_youtube_urls.py` — accepted/invalid URLs and identity.
- `backend/tests/test_youtube_ingestion.py` — extraction, timestamps, persistence, compression, versions, failures.
- `backend/tests/test_youtube_http.py` — endpoint/redirect policy, deadlines, sizes, environment isolation.
- `backend/tests/test_youtube_cli.py` — consent/configuration and CLI readback.
- `docs/phase2b.md` — this verification report, commands, decisions, and inventory.

## Files modified

- `pyproject.toml` — version, transcript/session dependencies, YouTube command.
- `backend/app/domain/sources.py` — source-type-specific YouTube canonical identity.
- `backend/app/ingestion/service.py` — one shared coordinator and thin adapter-specific entry points.
- `backend/app/ingestion/fetching.py` — generalize existing safe HTTP transport for bounded GET/POST; preserve webpage interface.
- `backend/app/ingestion/webpage.py` — reuse relocated protocol without changing extraction.
- `backend/app/ingestion/cli.py` — shared ingestion/inspection CLI with YouTube/language entry point.
- `backend/tests/web_fakes.py` — shared mocked transport supports methods/headers/bodies.
- `README.md` — current milestone, dependencies, usage, and scope.
- `docs/architecture.md` — shared ingestion/network boundaries and YouTube behavior.
- `docs/requirements.md` — Phase 2B acceptance and exclusions.
- `docs/database_design.md` — YouTube identity and timestamp-content decisions; schema unchanged.
- `docs/development_roadmap.md` — Phase 2B completed; later work remains deferred.

Local ignored runtime artifacts also changed: the installed `.venv` dependencies/editable-package metadata, pytest/bytecode caches, and the new `data/phase2b-demo.db`. The existing main database was not modified. No source data was deleted.
