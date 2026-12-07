import {
  createConversation, deleteConversation, getConversation, listConversations, updateConversation,
} from './api.js';
import { escape } from './render.js';

export function createConversationHistory(root, { onResume, onNew }) {
  const state = { open: false, page: 1, result: null, loading: false, error: '' };

  root.addEventListener('click', async (event) => {
    const button = event.target.closest('button[data-history-action]');
    if (!button) return;
    const action = button.dataset.historyAction;
    if (action === 'close') { state.open = false; render(); }
    if (action === 'new') {
      try { const conversation = await createConversation(button.dataset.mode || 'chat'); state.open = false; render(); onNew(conversation); }
      catch (error) { state.error = error.message; render(); }
    }
    if (action === 'open') {
      state.loading = true; state.error = ''; render();
      try {
        const detail = await getConversation(button.dataset.id);
        const conversation = state.result?.items.find((item) => item.id === button.dataset.id);
        if (conversation) onResume(conversation, detail);
        state.open = false;
      } catch (error) { state.error = error.message; }
      finally { state.loading = false; render(); }
    }
    if (action === 'rename') {
      const item = state.result?.items.find((entry) => entry.id === button.dataset.id);
      const title = window.prompt('Rename conversation', item?.title || '');
      if (title == null) return;
      try { await updateConversation(button.dataset.id, { title }); await load(); }
      catch (error) { state.error = error.message; render(); }
    }
    if (action === 'delete') {
      const item = state.result?.items.find((entry) => entry.id === button.dataset.id);
      if (!window.confirm(`Delete “${item?.title || 'this conversation'}”? Stored sources and documents will remain in My Library.`)) return;
      try { await deleteConversation(button.dataset.id); await load(); }
      catch (error) { state.error = error.message; render(); }
    }
    if (action === 'previous' || action === 'next') {
      state.page += action === 'next' ? 1 : -1;
      await load();
    }
  });

  async function load() {
    state.loading = true; state.error = ''; render();
    try { state.result = await listConversations({ page: state.page, pageSize: 20 }); }
    catch (error) { state.result = null; state.error = error.message; }
    finally { state.loading = false; render(); }
  }

  function open() { state.open = true; render(); load(); }
  function close() { state.open = false; render(); }

  function render() {
    root.hidden = !state.open;
    if (!state.open) return;
    const items = state.result?.items || [];
    root.innerHTML = `<button class="history-backdrop" aria-label="Close conversation history" data-history-action="close"></button><section class="history-drawer" role="dialog" aria-modal="true" aria-labelledby="history-title">
      <header><div><span class="eyebrow">YOUR SAVED WORK</span><h2 id="history-title">Conversation History</h2></div><button aria-label="Close conversation history" data-history-action="close">×</button></header>
      <div class="history-new-actions"><button data-history-action="new" data-mode="chat">＋ New Chat</button><button data-history-action="new" data-mode="ideas">＋ New Idea Studio</button></div>
      ${state.error ? `<p class="history-error" role="alert">${escape(state.error)}</p>` : ''}
      ${state.loading ? '<p class="history-state" role="status">Loading saved conversations…</p>' : !state.result ? '' : !items.length ? '<div class="history-state"><h3>No saved conversations yet</h3><p>Your chats and Idea Studio sessions will appear here.</p></div>' : `<ul class="history-list">${items.map((item) => `<li><div class="history-entry"><button class="history-open" data-history-action="open" data-id="${escape(item.id)}"><strong>${escape(item.title)}</strong><small>${escape(item.mode === 'ideas' ? 'Idea Studio' : 'Chat')} · ${item.message_count} messages · ${escape(new Date(item.updated_at).toLocaleDateString())}</small></button><div><button aria-label="Rename ${escape(item.title)}" data-history-action="rename" data-id="${escape(item.id)}">Rename</button><button aria-label="Delete ${escape(item.title)}" data-history-action="delete" data-id="${escape(item.id)}">Delete</button></div></div></li>`).join('')}</ul>
      <footer class="history-pagination"><span>${state.result.total} saved</span><div><button data-history-action="previous" ${state.page <= 1 ? 'disabled' : ''}>Previous</button><span>Page ${state.page}</span><button data-history-action="next" ${!state.result.has_next ? 'disabled' : ''}>Next</button></div></footer>`}
    </section>`;
  }

  render();
  return { open, close, refresh: load };
}
