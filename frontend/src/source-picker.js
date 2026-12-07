import { listVaultSources } from './api.js';
import { escape, icon } from './render.js';

let activeDraggedSource = null;

export function startSourceDrag(event, source) {
  if (!source?.id) return;
  const payload = {
    id: String(source.id),
    title: source.title || null,
    source_type: source.source_type || 'website',
    original_url: source.original_url || '',
    status: source.status || 'completed',
    indexed_chunk_count: Number.isInteger(source.indexed_chunk_count) ? source.indexed_chunk_count : null,
  };
  activeDraggedSource = payload;
  if (event?.dataTransfer) {
    event.dataTransfer.effectAllowed = 'copy';
    event.dataTransfer.setData('application/x-stealler-source', JSON.stringify(payload));
    event.dataTransfer.setData('text/plain', payload.id);
  }
}

export function clearSourceDrag() {
  activeDraggedSource = null;
}

export function readDraggedSource(event, catalog) {
  const dt = event?.dataTransfer;
  if (dt) {
    const rawJson = dt.getData('application/x-stealler-source');
    if (rawJson) {
      try {
        const parsed = JSON.parse(rawJson);
        if (parsed && typeof parsed.id === 'string' && parsed.id.trim()) return parsed;
      } catch {
        // Fall through to plain text / module fallback.
      }
    }
    const text = (dt.getData('text/plain') || '').trim();
    if (text && (catalog?.has(text) || /^[A-Za-z0-9_-]{3,64}$/.test(text))) {
      return catalog?.get(text) || { id: text };
    }
  }
  return activeDraggedSource;
}

function sourceDisplayTitle(source, id) {
  if (source?.title && source.title.trim()) return source.title.trim();
  if (source?.original_url) return source.original_url;
  const text = String(id || '');
  return text.length > 14 ? `Source ${text.slice(0, 8)}…` : `Source ${text}`;
}

function normalizeIds(ids) {
  const seen = new Set();
  const ordered = [];
  for (const raw of ids) {
    const id = String(raw || '').trim();
    if (!id || seen.has(id)) continue;
    seen.add(id);
    ordered.push(id);
  }
  return ordered;
}

export function createSourcePicker(root, { isBusy = () => false, onChange = () => {} } = {}) {
  const state = {
    sourceIds: null, // null = entire library, [] = explicit empty, string[] = selected IDs
    open: false,
    search: '',
    loading: false,
    loaded: false,
    hasMore: false,
    error: '',
    catalog: new Map(),
  };
  let activeCatalogRequest = 0;

  function notify() {
    onChange(getSourceIds());
  }

  function getSourceIds() {
    return state.sourceIds === null ? null : [...state.sourceIds];
  }

  function isEmptyExplicit() {
    return Array.isArray(state.sourceIds) && state.sourceIds.length === 0;
  }

  function mergeCatalogItem(item) {
    if (!item?.id) return;
    const id = String(item.id);
    const prev = state.catalog.get(id) || {};
    state.catalog.set(id, {
      id,
      title: item.title ?? prev.title ?? null,
      source_type: item.source_type ?? prev.source_type ?? 'website',
      original_url: item.original_url ?? prev.original_url ?? '',
      status: item.status ?? prev.status ?? 'completed',
      indexed_chunk_count: item.indexed_chunk_count ?? prev.indexed_chunk_count ?? null,
    });
  }

  function observeSources(items = []) {
    if (!Array.isArray(items) || !items.length) return;
    for (const item of items) mergeCatalogItem(item);
    render();
  }

  function observeSavedSource(saved) {
    if (!saved?.source_id) return;
    mergeCatalogItem({
      id: saved.source_id,
      title: saved.title,
      source_type: saved.canonical_url && /youtube\.com|youtu\.be/i.test(saved.canonical_url) ? 'youtube' : 'website',
      original_url: saved.canonical_url || saved.original_url || '',
      status: saved.status || 'completed',
      indexed_chunk_count: saved.chunk_count,
    });
    if (Array.isArray(state.sourceIds)) {
      state.sourceIds = normalizeIds([...state.sourceIds, saved.source_id]);
      notify();
    }
    render();
  }

  function observeConversationMessages(messages = []) {
    const items = [];
    for (const message of messages) {
      const refs = Array.isArray(message.source_refs) ? message.source_refs : [];
      const resSources = Array.isArray(message.result?.sources) ? message.result.sources : [];
      const resContext = Array.isArray(message.result?.retrieved_context) ? message.result.retrieved_context : [];
      for (const entry of [...refs, ...resSources, ...resContext]) {
        if (entry?.source_id) {
          items.push({
            id: entry.source_id,
            title: entry.title ?? null,
            source_type: entry.source_type || 'website',
            original_url: entry.original_url || '',
            status: 'completed',
          });
        }
      }
    }
    observeSources(items);
  }

  function markSourceDeleted(sourceId) {
    const id = String(sourceId || '');
    if (!id) return;
    state.catalog.delete(id);
    state.loaded = true;
    render();
  }

  function setSelection(sourceIds, { open } = {}) {
    state.sourceIds = sourceIds == null ? null : normalizeIds(sourceIds);
    if (open !== undefined) state.open = Boolean(open);
    render();
    notify();
  }

  function addSources(items, { open } = {}) {
    const list = Array.isArray(items) ? items : [items];
    const incoming = [];
    for (const item of list) {
      if (typeof item === 'string') incoming.push(item);
      else if (item?.id) {
        mergeCatalogItem(item);
        incoming.push(item.id);
      }
    }
    const base = Array.isArray(state.sourceIds) ? state.sourceIds : [];
    state.sourceIds = normalizeIds([...base, ...incoming]);
    if (open !== undefined) state.open = Boolean(open);
    render();
    notify();
    if (state.open && !state.loaded) void loadCatalog();
  }

  function removeSource(id) {
    if (!Array.isArray(state.sourceIds)) return;
    state.sourceIds = state.sourceIds.filter((item) => item !== id);
    render();
    notify();
  }

  async function loadCatalog({ force = false, search = '' } = {}) {
    if (state.loading && !force) return;
    if (isBusy()) {
      if (!state.loaded) {
        state.error = 'Wait for the current operation to finish before refreshing sources.';
        render();
      }
      return;
    }
    const token = ++activeCatalogRequest;
    state.loading = true;
    state.error = '';
    render();
    try {
      const filters = { page: 1, pageSize: 100, sortBy: 'added_at', sortOrder: 'desc' };
      if (search.trim()) filters.search = search.trim();
      const page = await listVaultSources(filters);
      if (token !== activeCatalogRequest) return;
      if (!search.trim()) state.catalog.clear();
      for (const item of page.items || []) mergeCatalogItem(item);
      state.loaded = true;
      state.hasMore = Boolean(page.has_next);
    } catch (error) {
      if (token !== activeCatalogRequest) return;
      state.error = error.message || 'Could not load library sources.';
    } finally {
      if (token === activeCatalogRequest) {
        state.loading = false;
        render();
      }
    }
  }

  function filteredCatalog() {
    const term = state.search.trim().toLowerCase();
    const items = [...state.catalog.values()];
    if (!term) return items;
    return items.filter((item) => {
      const hay = `${item.title || ''} ${item.original_url || ''} ${item.id}`.toLowerCase();
      return hay.includes(term);
    });
  }

  function unavailableSelectedIds() {
    if (!state.loaded || !Array.isArray(state.sourceIds)) return [];
    return state.sourceIds.filter((id) => {
      const entry = state.catalog.get(id);
      return !entry || entry.status !== 'completed';
    });
  }

  function toggleCheckbox(id, checked) {
    const base = Array.isArray(state.sourceIds) ? state.sourceIds : [];
    state.sourceIds = checked ? normalizeIds([...base, id]) : base.filter((item) => item !== id);
    renderOptions();
    renderSummaryAndChips();
    notify();
  }

  function optionsMarkup() {
    if (state.loading && !state.catalog.size) {
      return '<p class="source-picker-empty" role="status">Loading library sources…</p>';
    }
    const items = filteredCatalog();
    if (!items.length) {
      return `<p class="source-picker-empty">${state.search.trim() ? 'No matching sources in loaded library.' : 'No saved sources found in My Library yet.'}</p>`;
    }
    const selectedSet = Array.isArray(state.sourceIds) ? new Set(state.sourceIds) : null;
    return items.map((item) => {
      const title = sourceDisplayTitle(item, item.id);
      const checked = selectedSet ? selectedSet.has(item.id) : false;
      const unavailable = item.status !== 'completed';
      return `<label class="source-option${checked ? ' is-selected' : ''}${unavailable ? ' is-unavailable' : ''}" data-source-option draggable="true" data-drag-source-id="${escape(item.id)}">
        <input type="checkbox" data-source-checkbox="${escape(item.id)}" ${checked ? 'checked' : ''} />
        <span class="source-option-text">
          <strong>${escape(title)}</strong>
          <small>${escape(item.source_type === 'youtube' ? 'YouTube' : 'Webpage')} · ${item.indexed_chunk_count ?? 0} saved sections${unavailable ? ` · ${escape(item.status)}` : ''}</small>
        </span>
      </label>`;
    }).join('');
  }

  function chipsMarkup() {
    if (!Array.isArray(state.sourceIds) || !state.sourceIds.length) return '';
    return `<div class="source-chips" role="list" aria-label="Selected sources">${state.sourceIds.map((id) => {
      const entry = state.catalog.get(id);
      const unavailable = state.loaded && (!entry || entry.status !== 'completed');
      const title = sourceDisplayTitle(entry, id);
      const badge = unavailable ? (entry ? ` (${entry.status})` : ' (unavailable)') : '';
      return `<span class="source-chip${unavailable ? ' is-unavailable' : ''}" role="listitem" data-source-chip="${escape(id)}">
        <span class="source-chip-label" title="${escape(entry?.original_url || id)}">${escape(title)}${unavailable ? `<em>${escape(badge)}</em>` : ''}</span>
        <button type="button" data-remove-source="${escape(id)}" aria-label="Remove ${escape(title)}">×</button>
      </span>`;
    }).join('')}</div>`;
  }

  function statusNoticeMarkup() {
    if (isEmptyExplicit()) {
      return '<p class="source-picker-warning" role="status">No sources selected. Select at least one source or choose Use entire library before sending.</p>';
    }
    if (unavailableSelectedIds().length) {
      return '<p class="source-picker-warning" role="status">One or more selected sources are unavailable or deleted. Remove them or switch to Use entire library.</p>';
    }
    return '';
  }

  function summaryText() {
    if (state.sourceIds === null) return { label: 'Use entire library', badge: 'All' };
    const n = state.sourceIds.length;
    return { label: n === 0 ? 'No sources selected' : `${n} source${n === 1 ? '' : 's'} selected`, badge: String(n) };
  }

  function renderSummaryAndChips() {
    const droparea = root.querySelector('[data-source-dropzone]');
    if (!droparea) {
      render();
      return;
    }
    const { label, badge } = summaryText();
    const toggle = droparea.querySelector('#source-picker-toggle');
    if (toggle) {
      toggle.setAttribute('aria-expanded', String(state.open));
      const labelEl = toggle.querySelector('[data-picker-label]');
      const badgeEl = toggle.querySelector('[data-picker-count]');
      if (labelEl) labelEl.textContent = label;
      if (badgeEl) badgeEl.textContent = badge;
    }
    droparea.dataset.selectionState = state.sourceIds === null ? 'all' : state.sourceIds.length ? 'scoped' : 'empty';
    const quickAll = droparea.querySelector('[data-source-action="use-all"]');
    if (quickAll) quickAll.hidden = state.sourceIds === null;
    const chipsSlot = root.querySelector('[data-chips-slot]');
    if (chipsSlot) chipsSlot.innerHTML = chipsMarkup();
    const noticeSlot = root.querySelector('[data-notice-slot]');
    if (noticeSlot) noticeSlot.innerHTML = statusNoticeMarkup();
    const useAllInput = root.querySelector('#use-entire-library');
    if (useAllInput) useAllInput.checked = state.sourceIds === null;
  }

  function renderOptions() {
    const list = root.querySelector('#source-picker-options');
    if (list) list.innerHTML = state.open ? optionsMarkup() : '';
  }

  function render() {
    root.hidden = false;
    const { label, badge } = summaryText();
    const selectionState = state.sourceIds === null ? 'all' : state.sourceIds.length ? 'scoped' : 'empty';
    root.innerHTML = `<div class="source-picker">
      <div class="source-picker-droparea" data-source-dropzone data-selection-state="${selectionState}">
        <div class="source-picker-bar">
          <button id="source-picker-toggle" class="source-picker-toggle" type="button" aria-expanded="${state.open}" aria-controls="source-picker-panel">
            ${icon('layers', 14)}
            <span data-picker-label>${escape(label)}</span>
            <span class="count" data-picker-count>${escape(badge)}</span>
            ${icon('chevron', 13)}
          </button>
          <div class="source-picker-quick">
            <button class="text-button source-picker-use-all" type="button" data-source-action="use-all" ${state.sourceIds === null ? 'hidden' : ''}>Use entire library</button>
            <span class="dropzone-hint">Drop sources here</span>
          </div>
        </div>
        <div data-chips-slot>${chipsMarkup()}</div>
        <div data-notice-slot>${statusNoticeMarkup()}</div>
      </div>
      <div id="source-picker-panel" class="source-picker-panel" ${state.open ? '' : 'hidden'}>
        <div class="source-picker-panel-head">
          <label class="source-entire-option">
            <input id="use-entire-library" type="checkbox" ${state.sourceIds === null ? 'checked' : ''} />
            <span>Use entire library</span>
          </label>
          <div class="source-picker-panel-actions">
            <button class="text-button" type="button" data-source-action="clear-all">Clear selection</button>
            <button class="text-button" type="button" data-source-action="refresh">Refresh</button>
            <button class="text-button" type="button" data-source-action="close">Done</button>
          </div>
        </div>
        <div class="source-picker-search-row">
          <label class="sr-only" for="source-picker-search">Filter library sources</label>
          <input id="source-picker-search" type="search" value="${escape(state.search)}" placeholder="Search sources by title or URL…" />
        </div>
        ${state.error ? `<p class="source-picker-error" role="alert">${escape(state.error)}</p>` : ''}
        <div id="source-picker-options" class="source-picker-options" role="group" aria-label="Library sources">${state.open ? optionsMarkup() : ''}</div>
      </div>
    </div>`;
  }

  root.addEventListener('click', (event) => {
    const toggle = event.target.closest('#source-picker-toggle');
    if (toggle) {
      state.open = !state.open;
      render();
      if (state.open) {
        if (!state.loaded) void loadCatalog();
        root.querySelector('#source-picker-search')?.focus();
      }
      return;
    }
    const removeBtn = event.target.closest('button[data-remove-source]');
    if (removeBtn) {
      removeSource(removeBtn.dataset.removeSource);
      return;
    }
    const actionBtn = event.target.closest('button[data-source-action]');
    if (!actionBtn) return;
    const action = actionBtn.dataset.sourceAction;
    if (action === 'use-all') setSelection(null);
    else if (action === 'clear-all') setSelection([]);
    else if (action === 'refresh') void loadCatalog({ force: true, search: state.search });
    else if (action === 'close') {
      state.open = false;
      render();
      root.querySelector('#source-picker-toggle')?.focus();
    }
  });

  root.addEventListener('change', (event) => {
    if (event.target.id === 'use-entire-library') {
      setSelection(event.target.checked ? null : []);
      return;
    }
    const checkbox = event.target.closest('input[data-source-checkbox]');
    if (checkbox) toggleCheckbox(checkbox.dataset.sourceCheckbox, checkbox.checked);
  });

  root.addEventListener('input', (event) => {
    if (event.target.id !== 'source-picker-search') return;
    state.search = event.target.value;
    renderOptions();
    if (state.hasMore && state.search.trim().length >= 2 && !isBusy() && !state.loading) {
      void loadCatalog({ search: state.search });
    }
  });

  root.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && state.open) {
      event.stopPropagation();
      state.open = false;
      render();
      root.querySelector('#source-picker-toggle')?.focus();
    }
  });

  root.addEventListener('dragstart', (event) => {
    const row = event.target.closest('[data-drag-source-id]');
    if (!row) return;
    const entry = state.catalog.get(row.dataset.dragSourceId) || { id: row.dataset.dragSourceId };
    startSourceDrag(event, entry);
  });

  root.addEventListener('dragend', clearSourceDrag);

  root.addEventListener('dragenter', (event) => {
    const dropzone = event.target.closest('[data-source-dropzone]');
    if (!dropzone) return;
    event.preventDefault();
    dropzone.classList.add('is-drag-over');
  });

  root.addEventListener('dragover', (event) => {
    const dropzone = event.target.closest('[data-source-dropzone]');
    if (!dropzone) return;
    event.preventDefault();
    if (event.dataTransfer) event.dataTransfer.dropEffect = 'copy';
    dropzone.classList.add('is-drag-over');
  });

  root.addEventListener('dragleave', (event) => {
    const dropzone = event.target.closest('[data-source-dropzone]');
    if (!dropzone) return;
    if (event.relatedTarget && dropzone.contains(event.relatedTarget)) return;
    dropzone.classList.remove('is-drag-over');
  });

  root.addEventListener('drop', (event) => {
    const dropzone = event.target.closest('[data-source-dropzone]');
    if (!dropzone) return;
    event.preventDefault();
    dropzone.classList.remove('is-drag-over');
    const source = readDraggedSource(event, state.catalog);
    clearSourceDrag();
    if (source?.id) addSources(source);
  });

  render();

  return {
    getSourceIds,
    isEmptyExplicit,
    isOpen: () => state.open,
    getCatalog: () => state.catalog,
    setSelection,
    addSources,
    removeSource,
    observeSources,
    observeSavedSource,
    observeConversationMessages,
    markSourceDeleted,
    loadCatalog,
  };
}
