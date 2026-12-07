import {
  deleteVaultSource, getVaultPreview, getVaultSource, ingestSource,
  listVaultChunks, listVaultDocuments, listVaultSources, updateVaultSource,
} from './api.js';
import { escape } from './render.js';
import { clearSourceDrag, startSourceDrag } from './source-picker.js';
import { splitSourceMessage } from './sources.js';

const state = { page: 1, pageSize: 10, search: '', sourceType: '', status: '', sortBy: 'added_at', sortOrder: 'desc',
  loading: false, error: '', result: null, source: null, documents: null, preview: null, chunks: null, detailLoading: false,
  addOpen: false, addPending: false, addUrl: '', addError: '', addNotice: '' };
let activeListRequest = 0;
let activeDetailRequest = 0;
let hooks = { onUseSource: () => {}, onSourcesLoaded: () => {}, onSourceDeleted: () => {} };
const $ = (_root, selector) => document.querySelector(selector || _root);
const date = (value) => value ? new Date(value).toLocaleDateString() : '—';
const formatTimestamp = (value) => {
  const seconds = Number(value);
  const minutes = Math.floor(seconds / 60);
  const remainder = (seconds % 60).toFixed(2).replace(/0+$/, '').replace(/\.$/, '').padStart(2, '0');
  return `${minutes}:${remainder}`;
};
const locationLabel = (location) => location.start_seconds != null
  ? `Time ${formatTimestamp(location.start_seconds)}${location.end_seconds != null ? `–${formatTimestamp(location.end_seconds)}` : ''}`
  : location.page_number != null ? `Page ${location.page_number}` : `Offset ${location.start_offset}–${location.end_offset}`;
const sourceTypeLabel = (type) => type === 'website' ? 'Webpage' : type === 'youtube' ? 'YouTube' : type;
const safeLink = (value) => {
  try { const url = new URL(value); return ['http:', 'https:'].includes(url.protocol) && !url.username && !url.password ? url.href : null; }
  catch { return null; }
};

export function createVault(root, { onUseSource = () => {}, onSourcesLoaded = () => {}, onSourceDeleted = () => {} } = {}) {
  hooks = { onUseSource, onSourcesLoaded, onSourceDeleted };
  root.addEventListener('submit', async (event) => {
    if (event.target.id === 'vault-search') {
      event.preventDefault();
      state.search = $('#vault', '#vault-search-text').value.trim();
      state.page = 1;
      await loadList();
    }
    if (event.target.id === 'vault-metadata') {
      event.preventDefault();
      await saveMetadata();
    }
    if (event.target.id === 'vault-add-form') {
      event.preventDefault();
      await addSource();
    }
  });
  root.addEventListener('change', async (event) => {
    if (['vault-type', 'vault-status', 'vault-sort'].includes(event.target.id)) {
      if (event.target.id === 'vault-type') state.sourceType = event.target.value;
      if (event.target.id === 'vault-status') state.status = event.target.value;
      if (event.target.id === 'vault-sort') [state.sortBy, state.sortOrder] = event.target.value.split(':');
      state.page = 1;
      await loadList();
    }
    if (event.target.id === 'vault-version') await loadDocument(event.target.value);
  });
  root.addEventListener('click', async (event) => {
    const button = event.target.closest('button[data-vault-action]');
    if (!button) return;
    const action = button.dataset.vaultAction;
    if (action === 'toggle-add') {
      state.addOpen = !state.addOpen;
      state.addError = '';
      if (!state.addOpen) state.addUrl = '';
      render();
      if (state.addOpen) $('#vault', '#vault-add-url')?.focus();
    }
    if (action === 'open') await openSource(button.dataset.sourceId);
    if (action === 'use-chat' || action === 'use-ideas') {
      if (state.loading || state.detailLoading || state.addPending) return;
      const sourceId = button.dataset.sourceId;
      const source = (state.source?.id === sourceId ? state.source : null) ||
        state.result?.items?.find((item) => item.id === sourceId) || { id: sourceId };
      onUseSource(source, action === 'use-ideas' ? 'ideas' : 'chat');
    }
    if (action === 'back') {
      ++activeDetailRequest;
      state.source = null; state.documents = null; state.preview = null; state.chunks = null;
      state.detailLoading = false; state.error = ''; render();
    }
    if (action === 'previous' || action === 'next') { state.page += action === 'next' ? 1 : -1; await loadList(); }
    if (action === 'delete') await removeSource();
    if (action === 'preview-more' && state.preview?.has_more) {
      const token = ++activeDetailRequest;
      try {
        const preview = await getVaultPreview(state.source.id, state.preview.document_id, state.preview.offset + state.preview.text.length, 2000);
        if (token !== activeDetailRequest) return;
        state.preview = preview; render();
      } catch (error) {
        if (token !== activeDetailRequest) return;
        state.error = error.message; render();
      }
    }
    if (action === 'chunks-next' || action === 'chunks-previous') {
      const page = Math.max(1, (state.chunks?.page || 1) + (action === 'chunks-next' ? 1 : -1));
      await loadChunks(page);
    }
    if (action === 'versions-next' || action === 'versions-previous') {
      const page = Math.max(1, (state.documents?.page || 1) + (action === 'versions-next' ? 1 : -1));
      await loadVersions(page);
    }
  });
  root.addEventListener('dragstart', (event) => {
    const draggable = event.target.closest('[data-drag-source-id]');
    if (!draggable) return;
    const sourceId = draggable.dataset.dragSourceId;
    const source = (state.source?.id === sourceId ? state.source : null) ||
      state.result?.items?.find((item) => item.id === sourceId) || { id: sourceId };
    startSourceDrag(event, source);
  });
  root.addEventListener('dragend', clearSourceDrag);
  render();
  return {
    open: () => { if (!state.source && !state.loading) loadList(); },
    isBusy: () => state.loading || state.detailLoading || state.addPending,
    onSourcesLoaded,
    onSourceDeleted,
  };
}

async function addSource() {
  if (state.addPending) return;
  const raw = ($('#vault', '#vault-add-url')?.value || '').trim();
  state.addUrl = raw;
  state.addError = '';
  state.addNotice = '';
  const parsed = splitSourceMessage(raw);
  if (!raw || parsed.sources.length !== 1 || parsed.question) {
    state.addError = 'Enter one public webpage or YouTube URL (starting with http:// or https://).';
    render();
    return;
  }
  const [source] = parsed.sources;
  state.addPending = true;
  render();
  try {
    const saved = await ingestSource(source.kind, source.url);
    state.addNotice = saved.reused_document
      ? `Already in library: ${saved.title || saved.canonical_url} (version ${saved.version}, ${saved.chunk_count} saved sections).`
      : `Added to My Library: ${saved.title || saved.canonical_url} (version ${saved.version}, ${saved.chunk_count} saved sections).`;
    state.addUrl = '';
    state.addOpen = false;
    state.addPending = false;
    state.page = 1;
    await loadList();
  } catch (error) {
    state.addPending = false;
    state.addError = error.message;
    render();
  }
}

async function loadList() {
  const token = ++activeListRequest;
  state.loading = true; state.error = ''; render();
  try {
    const result = await listVaultSources({ page: state.page, pageSize: state.pageSize, search: state.search,
      sourceType: state.sourceType, status: state.status, sortBy: state.sortBy, sortOrder: state.sortOrder });
    if (token !== activeListRequest) return;
    state.result = result;
    hooks.onSourcesLoaded(result.items || []);
  } catch (error) {
    if (token !== activeListRequest) return;
    state.error = error.message; state.result = null;
  } finally {
    if (token === activeListRequest) {
      state.loading = false; render();
    }
  }
}

async function openSource(id) {
  const token = ++activeDetailRequest;
  state.detailLoading = true; state.error = ''; state.source = { id }; state.documents = null; state.preview = null; state.chunks = null; render();
  try {
    const source = await getVaultSource(id);
    if (token !== activeDetailRequest) return;
    const docs = await listVaultDocuments(id);
    if (token !== activeDetailRequest) return;
    state.source = source; state.documents = docs;
    hooks.onSourcesLoaded([source]);
    if (docs.items.length) await loadDocument(String(docs.items[0].id), false, token);
  } catch (error) {
    if (token !== activeDetailRequest) return;
    state.error = error.message;
  } finally {
    if (token === activeDetailRequest) {
      state.detailLoading = false;
      render();
    }
  }
}

async function loadDocument(documentId, redraw = true, expectedToken = null) {
  if (!documentId || !state.source?.id) return;
  const sourceId = state.source.id;
  const token = expectedToken ?? ++activeDetailRequest;
  state.preview = null; state.chunks = null;
  try {
    const preview = await getVaultPreview(sourceId, documentId, 0, 2000);
    if (token !== activeDetailRequest) return;
    const chunks = await listVaultChunks(sourceId, documentId, 1);
    if (token !== activeDetailRequest) return;
    state.preview = preview; state.chunks = chunks;
  } catch (error) {
    if (token !== activeDetailRequest) return;
    state.error = error.message;
  }
  if (redraw && token === activeDetailRequest) render();
}

async function loadChunks(page) {
  const token = ++activeDetailRequest;
  try {
    const chunks = await listVaultChunks(state.source.id, state.preview?.document_id, page);
    if (token !== activeDetailRequest) return;
    state.chunks = chunks; state.error = '';
  } catch (error) {
    if (token !== activeDetailRequest) return;
    state.error = error.message;
  }
  if (token === activeDetailRequest) render();
}

async function loadVersions(page) {
  const token = ++activeDetailRequest;
  try {
    const docs = await listVaultDocuments(state.source.id, page);
    if (token !== activeDetailRequest) return;
    state.documents = docs;
    const first = state.documents.items[0];
    if (first) await loadDocument(String(first.id), false, token);
    else { state.preview = null; state.chunks = null; }
    if (token !== activeDetailRequest) return;
    state.error = '';
  } catch (error) {
    if (token !== activeDetailRequest) return;
    state.error = error.message;
  }
  if (token === activeDetailRequest) render();
}

async function saveMetadata() {
  const title = $('#vault', '#vault-title').value.trim() || null;
  let metadata;
  try { metadata = JSON.parse($('#vault', '#vault-metadata-json').value || '{}'); }
  catch { state.error = 'Metadata must be valid JSON.'; render(); return; }
  try {
    const result = await updateVaultSource(state.source.id, { title, metadata });
    state.source = result.source;
    hooks.onSourcesLoaded([result.source]);
    const warning = result.index_ready ? '' : result.index_error;
    await loadList();
    if (warning && !state.error) { state.error = warning; render(); }
  } catch (error) { state.error = error.message; }
  render();
}

async function removeSource() {
  if (!window.confirm(`Delete “${state.source.title || state.source.original_url || 'this source'}” and its document versions from your library?`)) return;
  try {
    const deletedId = state.source.id;
    const result = await deleteVaultSource(deletedId);
    state.source = null; state.documents = null; state.preview = null; state.chunks = null;
    hooks.onSourceDeleted(deletedId);
    const warning = result.index_ready ? '' : result.index_error || 'Source deleted; the search index needs a refresh.';
    await loadList();
    if (warning && !state.error) { state.error = warning; render(); }
  } catch (error) { state.error = error.message; render(); }
}

function render() {
  const view = $('#vault-view');
  if (!view) return;
  view.innerHTML = `<div class="vault-heading"><div><span class="eyebrow">YOUR PERSONAL LIBRARY</span><h1>My Library<span>.</span></h1><p>Browse the sources and saved sections that inform your workspace.</p></div>${state.source ? '<span class="local-label">LOCAL LIBRARY</span>' : `<button class="primary-button" type="button" data-vault-action="toggle-add" aria-expanded="${state.addOpen}">${state.addOpen ? 'Close' : '+ Add Source'}</button>`}</div>
    ${!state.source && state.addOpen ? `<section class="panel vault-add-panel" aria-label="Add source to My Library"><form id="vault-add-form" class="vault-add-form"><label for="vault-add-url">Webpage or YouTube URL</label><div class="vault-add-row"><input id="vault-add-url" type="url" value="${escape(state.addUrl)}" placeholder="https://example.com/article or https://youtu.be/..." ${state.addPending ? 'disabled' : ''} required /><button class="primary-button" type="submit" ${state.addPending ? 'disabled' : ''}>${state.addPending ? 'Saving source…' : 'Save to Library'}</button><button class="secondary-button" type="button" data-vault-action="toggle-add" ${state.addPending ? 'disabled' : ''}>Cancel</button></div><p class="muted">Fetches and indexes the public source without sending an AI question.</p>${state.addError ? `<p id="vault-add-error" class="vault-error" role="alert">${escape(state.addError)}</p>` : ''}</form><div class="library-extensions" data-slot="library-dropzone" hidden></div></section>` : ''}
    ${!state.source && state.addNotice ? `<p class="vault-notice" role="status">${escape(state.addNotice)}</p>` : ''}
    ${state.error ? `<p class="vault-error" role="alert">${escape(state.error)}</p>` : ''}
    ${state.source ? renderDetail() : renderList()}`;
}

function renderList() {
  const result = state.result;
  const items = result?.items || [];
  return `<section class="panel vault-panel" aria-label="My Library sources">
    <form id="vault-search" class="vault-toolbar"><label class="sr-only" for="vault-search-text">Search sources</label><input id="vault-search-text" type="search" value="${escape(state.search)}" placeholder="Search titles and URLs…" />
      <label><span class="sr-only">Type filter</span><select id="vault-type"><option value="">All types</option><option value="website" ${state.sourceType === 'website' ? 'selected' : ''}>Webpages</option><option value="youtube" ${state.sourceType === 'youtube' ? 'selected' : ''}>YouTube</option></select></label>
      <label><span class="sr-only">Status filter</span><select id="vault-status"><option value="">All statuses</option><option value="completed" ${state.status === 'completed' ? 'selected' : ''}>Completed</option><option value="failed" ${state.status === 'failed' ? 'selected' : ''}>Failed</option><option value="processing" ${state.status === 'processing' ? 'selected' : ''}>Processing</option><option value="pending" ${state.status === 'pending' ? 'selected' : ''}>Pending</option><option value="unsupported" ${state.status === 'unsupported' ? 'selected' : ''}>Unsupported</option></select></label>
      <label><span class="sr-only">Sort sources</span><select id="vault-sort"><option value="added_at:desc" ${state.sortBy === 'added_at' && state.sortOrder === 'desc' ? 'selected' : ''}>Newest</option><option value="added_at:asc" ${state.sortBy === 'added_at' && state.sortOrder === 'asc' ? 'selected' : ''}>Oldest</option><option value="title:asc" ${state.sortBy === 'title' ? 'selected' : ''}>Title</option><option value="latest_version:desc" ${state.sortBy === 'latest_version' ? 'selected' : ''}>Latest version</option></select></label>
      <button class="vault-search-button" type="submit">Search</button></form>
    ${state.loading ? '<div class="vault-state" role="status">Loading your library…</div>' : !result ? '' : !items.length ? '<div class="vault-state" role="status"><h2>Your library is ready for sources</h2><p>Use Add Source above or paste a webpage or YouTube URL in Chat.</p></div>' : `<div class="source-table-wrap"><table class="source-table"><thead><tr><th>Source</th><th>Type</th><th>Added</th><th>Version</th><th>Saved sections</th><th>Status</th><th></th></tr></thead><tbody>${items.map(sourceRow).join('')}</tbody></table></div>
    <div class="vault-pagination"><span>${result.total} source${result.total === 1 ? '' : 's'} · Page ${result.page}</span><div><button data-vault-action="previous" ${result.page <= 1 ? 'disabled' : ''}>Previous</button><button data-vault-action="next" ${!result.has_next ? 'disabled' : ''}>Next</button></div></div>`}`;
}

function sourceRow(source) {
  const url = safeLink(source.original_url);
  return `<tr class="vault-source-row" draggable="true" data-drag-source-id="${escape(source.id)}"><td><div class="vault-source-cell"><span class="drag-handle" aria-hidden="true" title="Drag to Chat or Idea Studio">⋮⋮</span><button class="source-open" data-vault-action="open" data-source-id="${escape(source.id)}"><strong>${escape(source.title || source.original_url || 'Untitled source')}</strong><small>${url ? escape(source.original_url) : 'No original URL'}</small></button></div></td><td>${escape(sourceTypeLabel(source.source_type))}</td><td>${escape(date(source.created_at))}</td><td>${source.latest_version ?? '—'}</td><td>${source.indexed_chunk_count}</td><td><span class="status-pill status-${escape(source.status)}">${escape(source.status)}</span></td><td><div class="vault-row-actions"><button class="text-button" data-vault-action="open" data-source-id="${escape(source.id)}">Inspect</button><button class="text-button" data-vault-action="use-chat" data-source-id="${escape(source.id)}">Use in Chat</button><button class="text-button vault-use-ideas" data-vault-action="use-ideas" data-source-id="${escape(source.id)}">Use in Idea Studio</button></div></td></tr>`;
}

function renderDetail() {
  if (state.detailLoading && !state.documents) {
    return '<section class="vault-detail"><button class="text-button" data-vault-action="back">← Back to library</button><div class="vault-state" role="status">Opening source details…</div></section>';
  }
  const source = state.source;
  const url = safeLink(source.original_url);
  const selected = state.preview?.document_id || state.documents?.items?.[0]?.id || '';
  const chunks = state.chunks?.items || [];
  return `<section class="vault-detail"><button class="text-button" data-vault-action="back">← Back to library</button>
    <div class="vault-detail-head" draggable="true" data-drag-source-id="${escape(source.id)}"><div><span class="eyebrow">${escape(sourceTypeLabel(source.source_type))} · ${escape(source.status)}</span><h2>${escape(source.title || 'Untitled source')}</h2>${url ? `<a class="vault-url" href="${escape(url)}" target="_blank" rel="noopener noreferrer">${escape(source.original_url)}</a>` : ''}</div><div class="vault-detail-actions"><button class="secondary-button" type="button" data-vault-action="use-chat" data-source-id="${escape(source.id)}">Use in Chat</button><button class="primary-button" type="button" data-vault-action="use-ideas" data-source-id="${escape(source.id)}">Use in Idea Studio</button><button class="danger-button" data-vault-action="delete">Delete source</button></div></div>
    <div class="vault-facts"><span>Added <strong>${escape(date(source.created_at))}</strong></span><span>Latest version <strong>${source.latest_version ?? '—'}</strong></span><span>Saved sections <strong>${source.indexed_chunk_count}</strong></span><span>Documents <strong>${source.document_count}</strong></span></div>
    <form id="vault-metadata" class="panel vault-metadata"><h3>Source metadata</h3><label>Title<input id="vault-title" maxlength="500" value="${escape(source.title || '')}"></label><label>Metadata (JSON)<textarea id="vault-metadata-json" rows="3">${escape(JSON.stringify(source.metadata || {}, null, 2))}</textarea></label><button class="vault-search-button" type="submit">Save metadata</button></form>
    <div class="vault-detail-grid"><section class="panel vault-section"><div class="vault-section-head"><h3>Extracted content</h3><label>Version<select id="vault-version">${(state.documents?.items || []).map((doc) => `<option value="${escape(doc.id)}" ${String(doc.id) === String(selected) ? 'selected' : ''}>Version ${doc.version}${doc.is_active ? ' · active' : ''}</option>`).join('')}</select></label></div>
      ${state.preview ? `<pre class="vault-preview">${escape(state.preview.text || '(This document has no extracted text.)')}</pre><p class="muted">Showing ${state.preview.offset + state.preview.text.length} of ${state.preview.total_characters} characters.</p>${state.preview.has_more ? '<button class="text-button" data-vault-action="preview-more">Load next 2,000 characters</button>' : ''}` : '<p class="muted">No document content is available for preview.</p>'}</section>
      <section class="panel vault-section"><div class="vault-section-head"><h3>Saved sections</h3><span>${state.chunks?.total ?? 0}</span></div>${chunks.length ? chunks.map((chunk) => `<article class="vault-chunk"><p>${escape(chunk.text)}</p><small>${escape(chunk.start_offset)}–${escape(chunk.end_offset)} · Document v${chunk.version}</small>${chunk.locations.map((location) => `<small> · ${escape(locationLabel(location))}</small>`).join('')}${chunk.timestamp_url && safeLink(chunk.timestamp_url) ? `<a class="vault-url" href="${escape(chunk.timestamp_url)}" target="_blank" rel="noopener noreferrer">Open YouTube segment</a>` : ''}</article>`).join('') : '<p class="muted">No saved sections for this version.</p>'}${state.chunks?.total > state.chunks?.page_size ? `<div class="vault-pagination"><button data-vault-action="chunks-previous" ${state.chunks.page <= 1 ? 'disabled' : ''}>Previous</button><span>Page ${state.chunks.page}</span><button data-vault-action="chunks-next" ${!state.chunks.has_next ? 'disabled' : ''}>Next</button></div>` : ''}</section></div>
    <section class="panel vault-section"><h3>Document versions & provenance</h3>${state.documents?.items?.length ? `<ul class="vault-versions">${state.documents.items.map((doc) => `<li><strong>Version ${doc.version}</strong> ${doc.is_active ? '<span class="status-pill status-ready">active</span>' : ''}<span>${escape(doc.title || source.title || 'Untitled')} · ${escape(doc.mime_type)} · ${escape(date(doc.extracted_at))}</span><small>Document ${escape(doc.id)} · ${escape(doc.language || 'language unknown')}</small></li>`).join('')}</ul>${state.documents.total > state.documents.page_size ? `<div class="vault-pagination"><button data-vault-action="versions-previous" ${state.documents.page <= 1 ? 'disabled' : ''}>Previous versions</button><span>Page ${state.documents.page}</span><button data-vault-action="versions-next" ${!state.documents.has_next ? 'disabled' : ''}>More versions</button></div>` : ''}` : '<p class="muted">No stored document versions.</p>'}</section></section>`;
}
