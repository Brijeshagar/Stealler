import { deleteSavedIdea, getConversation, listSavedIdeas, saveIdeaBookmark } from './api.js';
import { dimensions, escape, icon, safeUrl } from './render.js';

function formatDate(value) {
  return value ? new Date(value).toLocaleDateString() : '—';
}

function ratingMarkup(feedback) {
  if (!feedback || feedback.rating == null) return '<span class="saved-rating-empty">Unrated</span>';
  const filled = '★'.repeat(feedback.rating);
  const empty = '☆'.repeat(5 - feedback.rating);
  return `<span class="feedback-stars-display" aria-label="${feedback.rating} out of 5 stars">${filled}<span class="stars-dim">${empty}</span> <strong>${feedback.rating} / 5</strong></span>`;
}

export function createSavedIdeas(
  root,
  {
    isExternalBusy = () => false,
    onOpenConversation = () => {},
  } = {},
) {
  const state = {
    page: 1,
    pageSize: 12,
    search: '',
    sortBy: 'saved_at',
    sortOrder: 'desc',
    loading: false,
    error: '',
    notice: '',
    result: null,
    activeRequest: 0,
    busyAction: false,
  };
  const bookmarksByIdeaId = new Map();

  function resetConversationBookmarks() {
    bookmarksByIdeaId.clear();
  }

  function loadConversationBookmarks(items = []) {
    bookmarksByIdeaId.clear();
    for (const item of items) {
      if (item?.idea_id) bookmarksByIdeaId.set(item.idea_id, item);
    }
  }

  function getBookmark(ideaId) {
    return ideaId ? bookmarksByIdeaId.get(ideaId) || null : null;
  }

  async function toggleBookmark({ conversationId, messageId, ideaId }) {
    if (!conversationId || !messageId || !ideaId || isExternalBusy() || state.busyAction) {
      return null;
    }
    const existing = bookmarksByIdeaId.get(ideaId);
    state.busyAction = true;
    try {
      if (existing) {
        await deleteSavedIdea(existing.id);
        bookmarksByIdeaId.delete(ideaId);
        return null;
      }
      const created = await saveIdeaBookmark({ conversationId, messageId, ideaId });
      bookmarksByIdeaId.set(ideaId, created);
      return created;
    } finally {
      state.busyAction = false;
    }
  }

  async function loadList() {
    if (isExternalBusy()) {
      state.error = 'Wait for the active request to finish, then refresh Saved Ideas.';
      render();
      return;
    }
    const token = ++state.activeRequest;
    state.loading = true;
    state.error = '';
    render();
    try {
      const page = await listSavedIdeas({
        page: state.page,
        pageSize: state.pageSize,
        search: state.search,
        sortBy: state.sortBy,
        sortOrder: state.sortOrder,
      });
      if (token !== state.activeRequest) return;
      state.result = page;
    } catch (error) {
      if (token !== state.activeRequest) return;
      state.error = error.message || 'Could not load Saved Ideas.';
      state.result = null;
    } finally {
      if (token === state.activeRequest) {
        state.loading = false;
        render();
      }
    }
  }

  function renderCard(item) {
    const ranked = item.ranked_idea;
    const idea = ranked.idea;
    const label = item.is_revision && item.revision_number ? `Revision ${item.revision_number}` : 'Original';
    const tags = item.feedback?.tags || [];
    const comment = item.feedback?.comment || '';
    return `<article class="panel saved-idea-card" data-saved-card="${escape(item.id)}" data-idea-id="${escape(item.idea_id)}">
      <div class="saved-card-top">
        <div class="saved-card-badges">
          <span class="${item.is_revision ? 'revision-badge' : 'status-pill'}">${escape(label)}</span>
          <span class="eyebrow">${escape(idea.approach.replaceAll('_', ' '))}</span>
          ${!item.conversation_available ? '<span class="saved-orphan-pill">Original chat deleted</span>' : ''}
        </div>
        <span class="saved-date">Saved ${escape(formatDate(item.created_at))}</span>
      </div>

      <h3>${escape(idea.title)}</h3>
      <p class="saved-summary">${escape(idea.description)}</p>
      ${item.conversation_title ? `<p class="saved-origin">From: <span>${escape(item.conversation_title)}</span></p>` : ''}

      <div class="saved-scores-row">
        <div class="saved-metric">
          <span>AI score</span>
          <strong>${ranked.aggregate_score.toFixed(2)}<small> / 5</small></strong>
        </div>
        <div class="saved-metric">
          <span>Your rating</span>
          <div>${ratingMarkup(item.feedback)}</div>
        </div>
      </div>

      ${(tags.length || comment) ? `<div class="saved-feedback-box">
        ${tags.length ? `<div class="feedback-tag-list">${tags.map((tag) => `<span class="feedback-tag is-active">${escape(tag)}</span>`).join('')}</div>` : ''}
        ${comment ? `<p class="feedback-comment-text">${escape(comment)}</p>` : ''}
      </div>` : ''}

      <details class="idea-detail">
        <summary>Rationale, AI scores &amp; evidence ${icon('chevron', 13)}</summary>
        <p>${escape(idea.rationale)}</p>
        ${dimensions.map(([key, dimLabel]) => `<div class="evaluation"><h5>${dimLabel} · ${escape(ranked[key].score)} / 5</h5><p>${escape(ranked[key].explanation)}</p></div>`).join('')}
        ${(item.sources || []).map((src) => {
          const href = safeUrl(src.original_url);
          return `<div class="quote"><div class="quote-label"><span class="tag">${escape(src.evidence_id)}</span>${
            href ? `<a class="source-link" href="${escape(href)}" target="_blank" rel="noopener noreferrer">${escape(src.title || src.original_url)} ${icon('arrow', 12)}</a>`
              : `<span>${escape(src.title || 'Stored source')}</span>`
          }</div><blockquote>${escape(src.quote)}</blockquote></div>`;
        }).join('')}
      </details>

      <div class="saved-card-actions">
        ${item.conversation_available && item.conversation_id
          ? `<button class="secondary-button" type="button" data-saved-action="open" data-saved-id="${escape(item.id)}" ${state.busyAction ? 'disabled' : ''}>Open conversation &amp; revisions</button>`
          : '<span class="muted saved-unavailable-note">Original conversation is no longer available.</span>'}
        <button class="text-button saved-remove-btn" type="button" data-saved-action="remove" data-saved-id="${escape(item.id)}" ${state.busyAction ? 'disabled' : ''}>Remove bookmark</button>
      </div>
    </article>`;
  }

  function render() {
    const result = state.result;
    const items = result?.items || [];
    root.innerHTML = `<div class="vault-heading">
        <div>
          <span class="eyebrow">YOUR COLLECTION</span>
          <h1>Saved Ideas<span>.</span></h1>
          <p>Bookmark strong original ideas and refined versions to revisit scores, notes, and source discussions anytime.</p>
        </div>
        <button class="secondary-button" type="button" data-saved-action="refresh" ${state.loading || state.busyAction ? 'disabled' : ''}>Refresh</button>
      </div>
      ${state.notice ? `<p class="vault-notice" role="status">${escape(state.notice)}</p>` : ''}
      ${state.error ? `<p class="vault-error" role="alert">${escape(state.error)}</p>` : ''}
      <section class="panel vault-panel" aria-label="Saved Ideas collection">
        <form id="saved-ideas-filter" class="vault-toolbar">
          <label class="sr-only" for="saved-ideas-search">Search saved ideas</label>
          <input id="saved-ideas-search" type="search" value="${escape(state.search)}" placeholder="Search titles, feedback, or conversations…" />
          <label><span class="sr-only">Sort saved ideas</span>
            <select id="saved-ideas-sort">
              <option value="saved_at:desc" ${state.sortBy === 'saved_at' && state.sortOrder === 'desc' ? 'selected' : ''}>Newest saved</option>
              <option value="saved_at:asc" ${state.sortBy === 'saved_at' && state.sortOrder === 'asc' ? 'selected' : ''}>Oldest saved</option>
              <option value="score:desc" ${state.sortBy === 'score' && state.sortOrder === 'desc' ? 'selected' : ''}>Highest AI score</option>
              <option value="score:asc" ${state.sortBy === 'score' && state.sortOrder === 'asc' ? 'selected' : ''}>Lowest AI score</option>
              <option value="rating:desc" ${state.sortBy === 'rating' && state.sortOrder === 'desc' ? 'selected' : ''}>Highest user rating</option>
              <option value="rating:asc" ${state.sortBy === 'rating' && state.sortOrder === 'asc' ? 'selected' : ''}>Lowest user rating</option>
            </select>
          </label>
          <button class="vault-search-button" type="submit">Search</button>
        </form>
        ${state.loading ? '<div class="vault-state" role="status">Loading saved ideas…</div>'
          : !result ? ''
          : !items.length ? '<div class="vault-state" role="status"><h2>No saved ideas yet</h2><p>Use Save idea or Save revision in Idea Studio to keep promising ideas here.</p></div>'
          : `<div class="saved-ideas-grid">${items.map(renderCard).join('')}</div>
            <div class="vault-pagination"><span>${result.total} saved idea${result.total === 1 ? '' : 's'} · Page ${result.page}</span><div><button type="button" data-saved-action="previous" ${result.page <= 1 ? 'disabled' : ''}>Previous</button><button type="button" data-saved-action="next" ${!result.has_next ? 'disabled' : ''}>Next</button></div></div>`}
      </section>`;
  }

  root.addEventListener('submit', async (event) => {
    if (event.target.id !== 'saved-ideas-filter') return;
    event.preventDefault();
    state.search = root.querySelector('#saved-ideas-search')?.value.trim() || '';
    state.page = 1;
    await loadList();
  });

  root.addEventListener('change', async (event) => {
    if (event.target.id !== 'saved-ideas-sort') return;
    [state.sortBy, state.sortOrder] = event.target.value.split(':');
    state.page = 1;
    await loadList();
  });

  root.addEventListener('click', async (event) => {
    const btn = event.target.closest('button[data-saved-action]');
    if (!btn) return;
    const action = btn.dataset.savedAction;
    if (action === 'refresh') {
      state.notice = '';
      await loadList();
      return;
    }
    if (action === 'previous' || action === 'next') {
      state.page += action === 'next' ? 1 : -1;
      await loadList();
      return;
    }

    const savedId = btn.dataset.savedId;
    const item = state.result?.items?.find((entry) => entry.id === savedId);
    if (!item || state.busyAction || isExternalBusy()) return;

    if (action === 'remove') {
      state.busyAction = true;
      state.error = '';
      state.notice = '';
      render();
      try {
        await deleteSavedIdea(savedId);
        bookmarksByIdeaId.delete(item.idea_id);
        state.notice = `Removed bookmark for “${item.ranked_idea.idea.title}”. The original idea remains in Idea Studio.`;
        state.busyAction = false;
        await loadList();
      } catch (error) {
        state.busyAction = false;
        state.error = error.message || 'Could not remove bookmark.';
        render();
      }
      return;
    }

    if (action === 'open' && item.conversation_id) {
      state.busyAction = true;
      state.error = '';
      render();
      try {
        const detail = await getConversation(item.conversation_id);
        state.busyAction = false;
        onOpenConversation(detail, detail, {
          focusMessageId: item.message_id,
          focusIdeaId: item.idea_id,
          focusRootId: item.root_idea_id || item.idea_id,
          focusRevisionId: item.revision_id || null,
        });
      } catch (error) {
        state.busyAction = false;
        state.error = error.message || 'Could not open originating conversation.';
        render();
      }
    }
  });

  render();

  return {
    open: () => {
      state.notice = '';
      if (!state.loading) void loadList();
    },
    isBusy: () => state.loading || state.busyAction,
    resetConversationBookmarks,
    loadConversationBookmarks,
    getBookmark,
    toggleBookmark,
  };
}
