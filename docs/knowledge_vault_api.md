# Knowledge Vault API

All routes below are under `/api/v1` and reuse the existing source service and semantic retriever. Responses contain public domain fields only; compressed content, database row internals, and content hashes are not exposed.

## Browse sources

`GET /sources`

Query parameters:

- `page`: one-based page number (default `1`).
- `page_size`: `1`–`100` (default `20`).
- `source_type`: persisted source type, such as `website`, `youtube`, or `pdf`.
- `status`: `pending`, `processing`, `completed`, `failed`, or `unsupported`.
- `search`: optional title/URL substring, up to 200 characters.
- `sort_by`: `added_at`, `title`, `type`, `status`, or `latest_version`.
- `sort_order`: `asc` or `desc` (default `desc`).

Returns `{items, page, page_size, total, has_next}`. Each source summary includes its ID, type, title, original URL, status, created time, latest document version, currently indexed chunk count, and safe ingestion error code when present.

## Inspect a source

- `GET /sources/{source_id}` returns source metadata, provenance URLs, current status, timestamps, latest version, document count, and current indexed chunk count.
- `GET /sources/{source_id}/documents?page=1&page_size=20` returns paginated document-version metadata (up to 50 per page). It does not return document text.
- `GET /sources/{source_id}/documents/{document_id}/preview?offset=0&limit=2000` returns a bounded text slice, total character count, version, and whether more text exists. `limit` is capped at 4,000 characters. The request verifies that the document belongs to the requested source.
- `GET /sources/{source_id}/chunks?document_id={document_id}&page=1&page_size=10` returns at most 20 indexed chunks per page, including exact source offsets, document/version IDs, intersecting provenance locations, and YouTube timestamp links when available. Omit `document_id` to inspect all indexed versions for the source.

Source and version listings use metadata-only repository queries. Preview and chunk text are fetched only for the requested source/document. A document version may have no indexed chunks if it was not the active indexed version or indexing was unavailable.

## Update and delete

- `PATCH /sources/{source_id}` accepts the existing `SourceUpdate` contract: optional `title` and/or `metadata`. Metadata replaces the current metadata object; send `{}` to clear it. The response contains the updated safe source details and `index_ready`.
- `DELETE /sources/{source_id}` deletes the source and its document versions. It returns `{deleted, source_id, index_ready, index_error}`.

Deletion uses `SourceService` reference-aware cleanup: shared document-content rows are removed only when no remaining document references them. The runtime refreshes/rebuilds the derived semantic index under its existing lock. If index refresh fails after deletion, the response reports `deleted: true` and `index_ready: false`; the stale index is not used for queries because the corpus fingerprint check will reject it until refresh succeeds.

## Errors and local operation

Invalid query parameters or update bodies return FastAPI's validation response (HTTP 422). Missing sources/documents return a safe HTTP 404 response. The API does not include SQL, compressed content, filesystem paths, or exception traces in Vault responses. Keep this API bound to loopback as described in [Local FastAPI adapter](local_api.md).
