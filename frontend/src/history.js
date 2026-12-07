import {
  createConversation, deleteConversation, getConversation, listConversations, updateConversation,
} from './api.js';
import { conversationMenuMarkup, inlineRenameMarkup } from './conversation-ui.js';
import { escape } from './render.js';

export function createConversationHistory(
  root,
  { onResume, onNew, onRenamed, onDeleted, confirmDelete, getActiveConversationId, isConversationBusy },
) {
  const state = {
    open: false,
    page: 1,
    search: '',
    result: null,
    loading: false,
    loadSeq: 0,
    error: '',
    menuId: null,
    editingId: null,
    editingValue: '',
    renameError: '',
    renaming: false,
  };

  function closeMenusAndEditors() {
    state.menuId = null;
    state.editingId = null;
    state.editingValue = '';
    state.renameError = '';
  }

  root.addEventListener('submit', async (event) => {
    const searchForm = event.target.closest('#history-search-form');
    if (searchForm) {
      event.preventDefault();
      state.search = root.querySelector('#history-search')?.value || '';
      state.page = 1;
      closeMenusAndEditors();
      await load();
      return;
    }

    const renameForm = event.target.closest('[data-history-rename-form]');
    if (!renameForm || state.renaming) return;
    event.preventDefault();
    const id = renameForm.dataset.historyRenameForm;
    const input = renameForm.querySelector('.inline-rename-input');
    const trimmed = (input?.value || '').trim();
    if (!trimmed) {
      state.renameError = 'Enter a non-blank title.';
      state.editingValue = input?.value || '';
      render();
      root.querySelector('.inline-rename-input')?.focus();
      return;
    }
    state.renaming = true;
    state.renameError = '';
    render();
    try {
      const updated = await updateConversation(id, { title: trimmed });
      closeMenusAndEditors();
      if (state.result?.items) {
        state.result = {
          ...state.result,
          items: state.result.items.map((item) => (item.id === updated.id ? updated : item)),
        };
      }
      onRenamed?.(updated);
      await load();
    } catch (error) {
      state.renameError = error.message;
      render();
      root.querySelector('.inline-rename-input')?.focus();
    } finally {
      state.renaming = false;
    }
  });

  root.addEventListener('keydown', (event) => {
    if (event.key !== 'Escape') return;
    if (state.editingId) {
      event.stopPropagation();
      closeMenusAndEditors();
      render();
    } else if (state.menuId) {
      event.stopPropagation();
      state.menuId = null;
      render();
    } else if (state.open) {
      state.open = false;
      render();
    }
  });

  root.addEventListener('click', async (event) => {
    const menuTrigger = event.target.closest('[data-history-menu]');
    if (menuTrigger) {
      const id = menuTrigger.dataset.historyMenu;
      state.menuId = state.menuId === id ? null : id;
      render();
      return;
    }

    const cancelRename = event.target.closest('[data-history-rename-cancel]');
    if (cancelRename) {
      closeMenusAndEditors();
      render();
      return;
    }

    const button = event.target.closest('button[data-history-action]');
    if (!button) {
      if (state.menuId && !event.target.closest('.conv-menu-wrap')) {
        state.menuId = null;
        render();
      }
      return;
    }

    const action = button.dataset.historyAction;
    if (action === 'close') {
      closeMenusAndEditors();
      state.open = false;
      render();
      return;
    }
    if (action === 'clear-search') {
      state.search = '';
      state.page = 1;
      closeMenusAndEditors();
      await load();
      return;
    }
    if (action === 'new') {
      try {
        const conversation = await createConversation(button.dataset.mode || 'chat');
        closeMenusAndEditors();
        state.open = false;
        render();
        onNew(conversation);
      } catch (error) {
        state.error = error.message;
        render();
      }
      return;
    }
    if (action === 'open') {
      const id = button.dataset.id;
      const conversation = state.result?.items.find((item) => item.id === id);
      state.loading = true;
      state.error = '';
      state.menuId = null;
      render();
      try {
        const detail = await getConversation(id);
        onResume(conversation || detail, detail);
        closeMenusAndEditors();
        state.open = false;
      } catch (error) {
        state.error = error.message;
      } finally {
        state.loading = false;
        render();
      }
      return;
    }
    if (action === 'rename') {
      const item = state.result?.items.find((entry) => entry.id === button.dataset.id);
      if (!item) return;
      state.menuId = null;
      state.editingId = item.id;
      state.editingValue = item.title;
      state.renameError = '';
      render();
      const input = root.querySelector('.inline-rename-input');
      input?.focus();
      input?.select();
      return;
    }
    if (action === 'delete') {
      const item = state.result?.items.find((entry) => entry.id === button.dataset.id);
      if (!item) return;
      state.menuId = null;
      if (isConversationBusy?.(item.id)) {
        state.error = 'Cannot delete a conversation while a request or refinement is still running.';
        render();
        return;
      }
      render();
      const confirmed = await confirmDelete({
        title: `Delete “${item.title}”?`,
        message: 'This deletes the conversation, its messages, feedback, and revisions. Stored sources in My Library and Saved Ideas snapshots remain intact.',
        triggerEl: button,
      });
      if (!confirmed) return;
      try {
        await deleteConversation(item.id);
        onDeleted?.(item.id);
        if (state.result?.items?.length === 1 && state.page > 1) {
          state.page -= 1;
        }
        await load();
      } catch (error) {
        state.error = error.message;
        render();
      }
      return;
    }
    if (action === 'previous' || action === 'next') {
      state.page += action === 'next' ? 1 : -1;
      closeMenusAndEditors();
      await load();
    }
  });

  async function load() {
    const seq = ++state.loadSeq;
    state.loading = true;
    state.error = '';
    render();
    try {
      const result = await listConversations({
        page: state.page,
        pageSize: 20,
        search: state.search,
      });
      if (seq !== state.loadSeq) return;
      state.result = result;
    } catch (error) {
      if (seq !== state.loadSeq) return;
      state.result = null;
      state.error = error.message;
    } finally {
      if (seq === state.loadSeq) {
        state.loading = false;
        render();
      }
    }
  }

  function open() {
    state.open = true;
    state.page = 1;
    state.search = '';
    closeMenusAndEditors();
    render();
    load();
  }

  function close() {
    closeMenusAndEditors();
    state.open = false;
    render();
  }

  function syncUpdated(updated) {
    if (!updated?.id || !state.result?.items) return;
    state.result = {
      ...state.result,
      items: state.result.items.map((item) => (item.id === updated.id ? { ...item, ...updated } : item)),
    };
    if (state.open) render();
  }

  function render() {
    root.hidden = !state.open;
    if (!state.open) return;
    const items = state.result?.items || [];
    const activeId = getActiveConversationId?.() || null;
    const totalPages = state.result ? Math.max(1, Math.ceil(state.result.total / (state.result.page_size || 20))) : 1;

    root.innerHTML = `<button class="history-backdrop" aria-label="Close conversation history" data-history-action="close"></button>
    <section class="history-drawer" role="dialog" aria-modal="true" aria-labelledby="history-title">
      <header>
        <div><span class="eyebrow">YOUR SAVED WORK</span><h2 id="history-title">Conversation History</h2></div>
        <button aria-label="Close conversation history" data-history-action="close">×</button>
      </header>
      <div class="history-new-actions">
        <button data-history-action="new" data-mode="chat">＋ New Chat</button>
        <button data-history-action="new" data-mode="ideas">＋ New Idea Studio</button>
      </div>
      <form id="history-search-form" class="history-search-form">
        <label class="sr-only" for="history-search">Search conversations</label>
        <input id="history-search" type="search" value="${escape(state.search)}" placeholder="Search conversations by title…" maxlength="200" />
        <button type="submit" class="vault-search-button">Search</button>
        ${state.search ? '<button type="button" class="secondary-button" data-history-action="clear-search">Clear</button>' : ''}
      </form>
      ${state.error ? `<p class="history-error" role="alert">${escape(state.error)}</p>` : ''}
      ${state.loading
        ? '<p class="history-state" role="status">Loading saved conversations…</p>'
        : !state.result
          ? ''
          : !items.length
            ? `<div class="history-state"><h3>${state.search ? 'No matching conversations' : 'No saved conversations yet'}</h3><p>${state.search ? 'Try a different keyword or clear the search filter.' : 'Your chats and Idea Studio sessions will appear here.'}</p></div>`
            : `<ul class="history-list">${items.map((item) => {
                const isActive = item.id === activeId;
                const isEditing = state.editingId === item.id;
                const busy = Boolean(isConversationBusy?.(item.id));
                return `<li class="${isActive ? 'is-active' : ''}">
                  <div class="history-entry${isActive ? ' is-active' : ''}">
                    ${isEditing
                      ? inlineRenameMarkup({
                          id: item.id,
                          title: state.editingValue,
                          error: state.renameError,
                          saving: state.renaming,
                          prefix: 'history',
                        })
                      : `<button class="history-open" data-history-action="open" data-id="${escape(item.id)}">
                          <span class="history-item-title"><strong>${escape(item.title)}</strong>${isActive ? '<span class="active-badge">Active</span>' : ''}</span>
                          <small>${escape(item.mode === 'ideas' ? 'Idea Studio' : 'Chat')} · ${item.message_count} messages · ${escape(new Date(item.updated_at).toLocaleDateString())}</small>
                        </button>
                        ${conversationMenuMarkup({
                          id: item.id,
                          title: item.title,
                          isOpen: state.menuId === item.id,
                          busy,
                          prefix: 'history',
                        })}`}
                  </div>
                </li>`;
              }).join('')}</ul>
              <footer class="history-pagination">
                <span>${state.result.total} saved · Page ${state.page} of ${totalPages}</span>
                <div>
                  <button data-history-action="previous" ${state.page <= 1 ? 'disabled' : ''}>Previous</button>
                  <button data-history-action="next" ${!state.result.has_next ? 'disabled' : ''}>Next</button>
                </div>
              </footer>`}
    </section>`;
  }

  render();
  return { open, close, refresh: load, syncUpdated };
}
