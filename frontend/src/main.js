import './style.css';
import {
  ApiError, cancelConversationRequest, checkHealth, createConversation, failureMessage,
  getConversation, ingestSource, isResult, listConversations, requestResult,
} from './api.js';
import { splitSourceMessage } from './sources.js';
import { contextPanel, escape, icon, markdown, rankingPanel } from './render.js';
import { createVault } from './vault.js';
import { createConversationHistory } from './history.js';
import { createSourcePicker, clearSourceDrag, readDraggedSource } from './source-picker.js';
import { createIdeaFeedbackController } from './feedback.js';
import { createIdeaRefinementController } from './refinement.js';
import { createSavedIdeas } from './saved-ideas.js';

const state = {
  mode: 'chat',
  view: 'workspace',
  turns: [],
  selected: null,
  pending: null,
  healthPending: false,
  sidebarCollapsed: false,
  mobileSidebarOpen: false,
  sourcesOpen: false,
  recentConversations: [],
  recentPending: false,
  conversationId: null,
  conversationMode: null,
  conversationTitle: 'New conversation',
};

const ideaExample = 'Generate and rank three distinct applications of the IANA example-domain guidance: a documentation linter, a classroom exercise, and a production dependency monitor.';

document.querySelector('#app').innerHTML = `
  <div class="app-shell" data-sidebar-collapsed="false">
    <div id="sidebar-backdrop" class="sidebar-backdrop" hidden></div>
    <aside id="sidebar" class="sidebar" aria-label="Workspace navigation">
      <div class="sidebar-top">
        <a class="brand" href="/" aria-label="STEALLER workspace">
          <span class="brand-mark">${icon('spark', 26)}</span>
          <span class="brand-text"><strong>STEALLER<span class="wordmark-dot">.</span></strong><small>Personal AI Workspace</small></span>
        </a>
        <button id="sidebar-toggle" class="icon-button" type="button" aria-label="Toggle sidebar" aria-expanded="true" title="Collapse or expand sidebar">${icon('chevron', 16)}</button>
      </div>
      <nav class="sidebar-nav" aria-label="Primary sections">
        <button data-mode="chat" aria-pressed="true" aria-label="Chat" title="Chat">${icon('chat', 16)}<span>Chat</span></button>
        <button data-mode="ideas" aria-pressed="false" aria-label="Idea Studio" title="Idea Studio">${icon('spark', 16)}<span>Idea Studio</span></button>
        <button data-view="saved-ideas" aria-pressed="false" aria-label="Saved Ideas" title="Saved Ideas">${icon('book', 16)}<span>Saved Ideas</span></button>
        <button data-view="vault" aria-pressed="false" aria-label="My Library" title="My Library">${icon('layers', 16)}<span>My Library</span></button>
      </nav>
      <div class="sidebar-actions">
        <button id="new-session" class="new-chat-button" type="button" aria-label="New session" title="Start a new saved conversation">${icon('plus', 15)}<span>New conversation</span></button>
      </div>
      <section class="sidebar-recent" aria-label="Recent chats">
        <div class="sidebar-section-head">
          <span class="eyebrow">RECENT CHATS</span>
          <button class="link-button" type="button" data-view="history" aria-label="Conversation History">All history</button>
        </div>
        <ul id="recent-list" class="recent-list"></ul>
      </section>
      <div class="sidebar-footer">
        <button id="health" class="health" type="button" aria-label="Check backend availability" aria-describedby="health-label" title="Check availability; this does not probe Ollama">
          <span class="status-dot"></span><span id="health-label" role="status">Checking availability</span>${icon('chevron', 12)}
        </button>
        <span class="local-label">${icon('lock', 12)}<span>Local by design</span></span>
      </div>
    </aside>

    <div class="app-main">
      <header class="mobile-topbar">
        <button id="mobile-menu" class="icon-button" type="button" aria-label="Open navigation" aria-expanded="false">${icon('layers', 18)}</button>
        <a class="brand brand-compact" href="/">
          <span class="brand-mark">${icon('spark', 22)}</span>
          <strong>STEALLER<span class="wordmark-dot">.</span></strong>
        </a>
        <span id="mobile-status" class="mobile-status">Checking</span>
      </header>

      <main class="workspace" data-mode="chat">
        <div class="workspace-topbar">
          <div class="workspace-title-group">
            <h1 id="conversation-title">New conversation</h1>
            <span class="quiet-label" id="mode-label">CHAT</span>
          </div>
          <button id="toggle-sources" class="sources-toggle" type="button" aria-expanded="false" aria-controls="sources-panel">
            ${icon('layers', 15)}<span>Sources used</span><span id="context-count" class="count">0</span>
          </button>
        </div>

        <div class="workspace-grid">
          <section class="panel chat-panel" aria-labelledby="conversation-title">
            <div id="conversation" class="conversation" role="log" aria-label="Conversation" aria-live="polite" aria-relevant="additions"></div>
            <div class="composer-wrap">
              <div class="composer-extensions" data-slot="composer-sources" hidden></div>
              <form id="composer">
                <label class="sr-only" for="question">Your question</label>
                <textarea id="question" placeholder="Ask a question, or paste a webpage / YouTube URL…" rows="2" maxlength="6000" aria-describedby="input-help input-error"></textarea>
                <div class="composer-bottom">
                  <span id="composer-mode">${icon('book', 13)} Grounded in your knowledge</span>
                  <button id="send" type="submit" aria-label="Send question" disabled>${icon('arrow', 18)}</button>
                </div>
              </form>
              <p id="input-error" class="input-error" role="alert"></p>
              <div class="composer-hint" id="input-help">
                <span>Enter to send <span class="hint-dot">·</span> Shift + Enter for a new line</span>
                <span id="character-count">0 / 6,000</span>
              </div>
              <p class="privacy-note">Sending a URL fetches and saves that public source. Each question uses stored knowledge, not previous messages.</p>
            </div>
          </section>

          <section id="ranking-section" class="panel ranking-panel" aria-labelledby="ranking-title" hidden>
            <div class="panel-heading">
              <div class="panel-label">${icon('spark')}<h2 id="ranking-title">Idea ranking</h2></div>
              <span class="quiet-label">DECISION SUPPORT</span>
            </div>
            <div id="ranking-content"></div>
          </section>

          <aside id="sources-panel" class="panel context-panel" aria-labelledby="context-title" hidden>
            <div class="panel-heading">
              <div class="panel-label">${icon('layers')}<h2 id="context-title">Sources used</h2></div>
              <button class="icon-button" type="button" data-close-sources aria-label="Collapse Sources used">×</button>
            </div>
            <p id="selected-label" class="selected-label">A clear view of what informs your response.</p>
            <div id="context-content"></div>
          </aside>
        </div>

        <footer class="workspace-footer">
          <span>${icon('lock', 12)} Your knowledge. Your perspective.</span>
          <span>Grounded answers. Considered ideas.</span>
        </footer>
      </main>

      <main id="vault-view" class="vault-workspace" aria-label="My Library" hidden></main>
      <main id="saved-ideas-view" class="vault-workspace" aria-label="Saved Ideas" hidden></main>
    </div>
    <aside id="history-view" class="history-overlay" aria-label="Conversation History" hidden></aside>
  </div>`;

const $ = (selector) => document.querySelector(selector);
$('#context-title').tabIndex = -1;

const vaultRoot = $('#vault-view');
const savedIdeasRoot = $('#saved-ideas-view');
let vault;
let savedIdeas;
let refinementController;
const sourcePicker = createSourcePicker($('[data-slot="composer-sources"]'), {
  isBusy: () => !!state.pending || Boolean(vault?.isBusy()) || Boolean(refinementController?.isBusy()) || Boolean(savedIdeas?.isBusy()),
  onChange: () => {
    $('#input-error').textContent = '';
    updateInput();
    const selectedTurn = state.turns.find((turn) => turn.id === state.selected);
    if (selectedTurn?.mode === 'ideas') refinementController?.hydrateCards(selectedTurn);
  },
});

function applyLibrarySource(source, targetMode) {
  if (!source?.id || state.pending) return;
  const switchingModeConversation = Boolean(state.conversationId && state.conversationMode !== targetMode);
  setMode(targetMode);
  setView('workspace');
  if (switchingModeConversation) {
    sourcePicker.observeSources([source]);
    sourcePicker.setSelection([source.id], { open: false });
  } else {
    sourcePicker.addSources(source);
  }
  updateInput();
  $('#question').focus();
}

vault = createVault(vaultRoot, {
  onUseSource: applyLibrarySource,
  onSourcesLoaded: (items) => sourcePicker.observeSources(items),
  onSourceDeleted: (id) => sourcePicker.markSourceDeleted(id),
});
const historyRoot = $('#history-view');
const feedbackController = createIdeaFeedbackController($('#ranking-content'), {
  getConversationId: () => state.conversationId,
  onFeedbackChange: (_messageId, ideaId) => {
    const selectedTurn = state.turns.find((turn) => turn.id === state.selected);
    const host = $('#ranking-content')?.querySelector(`[data-refinement-host]`)
      ? [...$('#ranking-content').querySelectorAll('[data-refinement-host]')].find((el) =>
          el.dataset.refinementHost === ideaId || el.querySelector(`[data-revision-id="${CSS.escape(ideaId)}"]`),
        )
      : null;
    if (selectedTurn && host) refinementController.refreshHost(host);
  },
});
refinementController = createIdeaRefinementController($('#ranking-content'), {
  getConversationId: () => state.conversationId,
  getCurrentSourceIds: () => sourcePicker.getSourceIds(),
  getFeedback: (messageId, ideaId) => feedbackController.getFeedback(messageId, ideaId),
  getBookmark: (ideaId) => savedIdeas.getBookmark(ideaId),
  onToggleBookmark: async (messageId, ideaId) => {
    if (!state.conversationId) return;
    await savedIdeas.toggleBookmark({ conversationId: state.conversationId, messageId, ideaId });
  },
  hydrateFeedbackHost: (hostEl, messageId, ideaId) => feedbackController.hydrateHost(hostEl, messageId, ideaId),
  isBusy: () => !!state.pending || Boolean(vault?.isBusy()) || Boolean(savedIdeas?.isBusy()),
  onBusyChange: () => updateInput(),
});

function resumeConversation(conversation, detail, focus = null) {
  state.conversationId = conversation.id;
  state.conversationMode = conversation.mode;
  state.conversationTitle = conversation.title;
  state.mode = conversation.mode;
  state.turns = messagesToTurns(detail.messages, conversation.mode);
  const matchingTurn = focus?.focusMessageId
    ? state.turns.find((turn) => turn.assistantMessageId === focus.focusMessageId && turn.result)
    : null;
  const fallbackTurn = [...state.turns].reverse().find((turn) => turn.result) ?? null;
  const targetTurn = matchingTurn || fallbackTurn;
  const latestResult = targetTurn?.result ?? null;
  state.selected = targetTurn?.id ?? null;
  feedbackController.loadConversationFeedback(detail.idea_feedback || []);
  refinementController.loadConversationRevisions(detail.idea_revisions || []);
  savedIdeas.loadConversationBookmarks(detail.saved_ideas || []);
  if (focus?.focusRevisionId && targetTurn?.assistantMessageId && focus?.focusRootId) {
    refinementController.selectRevision(targetTurn.assistantMessageId, focus.focusRootId, focus.focusRevisionId);
  }
  sourcePicker.observeConversationMessages(detail.messages);
  const restoredIds = latestResult && Object.hasOwn(latestResult, 'source_ids') ? latestResult.source_ids : null;
  sourcePicker.setSelection(restoredIds ?? null, { open: false });
  setView('workspace');
  setMode(conversation.mode);
  renderConversation();
  renderInsights();
  updateInput();
  renderRecentChats();
  if (focus?.focusRootId) {
    document.querySelector(`[data-idea-id="${CSS.escape(focus.focusRootId)}"]`)?.scrollIntoView({ behavior: 'auto', block: 'nearest' });
  }
}

savedIdeas = createSavedIdeas(savedIdeasRoot, {
  isExternalBusy: () => !!state.pending || Boolean(vault?.isBusy()) || Boolean(refinementController?.isBusy()),
  onOpenConversation: resumeConversation,
});

const history = createConversationHistory(historyRoot, {
  onResume: resumeConversation,
  onNew: (conversation) => {
    state.conversationId = conversation.id;
    state.conversationMode = conversation.mode;
    state.conversationTitle = conversation.title;
    state.mode = conversation.mode;
    state.turns = [];
    state.selected = null;
    feedbackController.reset();
    refinementController.reset();
    savedIdeas.resetConversationBookmarks();
    sourcePicker.setSelection(null, { open: false });
    setView('workspace');
    setMode(conversation.mode);
    renderConversation();
    renderInsights();
    updateInput();
    $('#question').focus();
    renderRecentChats();
  },
});

function setView(view) {
  state.view = view;
  const isWorkspace = view === 'workspace';
  const isVault = view === 'vault';
  const isSaved = view === 'saved-ideas';
  $('.workspace').hidden = !isWorkspace;
  vaultRoot.hidden = !isVault;
  savedIdeasRoot.hidden = !isSaved;
  document.querySelector('[data-view="vault"]').setAttribute('aria-pressed', String(isVault));
  document.querySelector('[data-view="saved-ideas"]').setAttribute('aria-pressed', String(isSaved));
  document.querySelector('[data-mode="chat"]').setAttribute('aria-pressed', String(isWorkspace && state.mode === 'chat'));
  document.querySelector('[data-mode="ideas"]').setAttribute('aria-pressed', String(isWorkspace && state.mode === 'ideas'));
  closeMobileSidebar();
}

function setSourcesOpen(open) {
  state.sourcesOpen = open;
  $('#sources-panel').hidden = !open;
  $('#toggle-sources').setAttribute('aria-expanded', String(open));
  $('.workspace-grid').dataset.sourcesOpen = String(open);
}

function setSidebarCollapsed(collapsed) {
  state.sidebarCollapsed = collapsed;
  $('.app-shell').dataset.sidebarCollapsed = String(collapsed);
  $('#sidebar-toggle').setAttribute('aria-expanded', String(!collapsed));
}

function openMobileSidebar() {
  state.mobileSidebarOpen = true;
  $('.app-shell').dataset.mobileOpen = 'true';
  $('#sidebar-backdrop').hidden = false;
  $('#mobile-menu').setAttribute('aria-expanded', 'true');
}

function closeMobileSidebar() {
  state.mobileSidebarOpen = false;
  $('.app-shell').dataset.mobileOpen = 'false';
  $('#sidebar-backdrop').hidden = true;
  $('#mobile-menu').setAttribute('aria-expanded', 'false');
}

function welcome() {
  return `<div class="welcome">
    <div class="orbit" aria-hidden="true"><i></i><i></i><span>${icon('spark', 32)}</span><b></b></div>
    <span class="eyebrow">A SPACE TO THINK FURTHER</span>
    <h2>A little context.<br>A bigger <em>possibility.</em></h2>
    <p>Ask a question. Explore an idea.<br>Build on what you know—with evidence in view.</p>
    <div class="suggestions">
      <button data-example="chat"><span>${icon('book', 18)} Explore your knowledge</span><small>Ask a grounded question ${icon('arrow', 13)}</small></button>
      <button data-example="ideas"><span>${icon('spark', 18)} Find a new direction</span><small>Generate & compare ideas ${icon('arrow', 13)}</small></button>
    </div>
    <p class="welcome-footnote">Start with sources already in your local library.</p>
  </div>`;
}

function inspectionLabel(turn) {
  const active = state.selected === turn.id && state.sourcesOpen;
  return `${icon('layers', 14)} ${active ? 'Viewing sources' : 'Inspect sources'} <span>${turn.result.sources.length} citations</span>${icon('chevron', 13)}`;
}

function assistantBody(turn) {
  const saved = turn.ingestions?.length ? `<div class="ingested-sources"><p class="muted">${turn.ingestions.length} source(s) ready for questions:</p><ul>${turn.ingestions.map((item) => `<li>${escape(item.title || item.canonical_url)} — ${item.reused_document ? 'existing document reused' : 'document saved'}, version ${item.version}, ${item.chunk_count} saved section(s).</li>`).join('')}</ul></div>` : '';
  return saved + responseBody(turn);
}

function elapsedLabel(turn) {
  const seconds = turn.startedAt ? Math.max(0, Math.floor((Date.now() - turn.startedAt) / 1000)) : 0;
  return `Elapsed: ${seconds}s — local model is processing`;
}

function responseBody(turn) {
  if (turn.pending && turn.stage === 'ingestion') {
    return `<div class="waiting" role="status"><span class="loading-dots" aria-hidden="true"><i></i><i></i><i></i></span><span>Ingesting source ${turn.sourceIndex + 1} of ${turn.sourceCount}…</span></div><p class="muted">Fetching the source and preparing saved sections for search. No question has been sent to the model.</p><button class="text-button" data-cancel>Stop waiting</button>`;
  }
  if (turn.pending) {
    return `<div class="waiting" role="status"><span class="loading-dots" aria-hidden="true"><i></i><i></i><i></i></span><span>${turn.mode === 'ideas' ? 'Preparing your grounded ideas…' : 'Preparing your grounded answer…'}</span></div><p class="muted" id="waiting-elapsed">${elapsedLabel(turn)}</p><button class="text-button" data-cancel>Stop waiting</button>`;
  }
  if (turn.error) {
    return `<div class="error-message" role="alert"><strong>We couldn’t complete that request.</strong><p>${escape(turn.error)}</p></div><button class="text-button" data-reuse="${turn.id}">Edit & try again ${icon('arrow', 13)}</button>${turn.result ? `<button class="inspect-button" data-inspect="${turn.id}">Inspect returned sources ${icon('chevron', 13)}</button>` : ''}`;
  }
  if (!turn.result) return '<p>Your source is ready. Ask a question about it, including its topic or title. Answers still require relevant stored evidence.</p>';
  const result = turn.result;
  const insufficient = result.status === 'insufficient_evidence';
  const content = turn.mode === 'chat' ? markdown(result.answer, result.sources) :
    (insufficient ? `<p>Not enough relevant knowledge was found to generate grounded ideas.</p>${result.limitation ? `<p>${escape(result.limitation)}</p>` : ''}` : `<p class="idea-response-title">${result.ranked_ideas.length} ideas. A clearer perspective.</p><p>Your ideas have been evaluated for originality, ease of implementation, and potential impact. Explore the ranking alongside this conversation.</p><ol class="idea-preview">${result.ranked_ideas.map((item) => `<li value="${escape(item.rank)}"><span>${escape(item.idea.title)}</span><strong>${item.aggregate_score.toFixed(2)}<small> / 5</small></strong></li>`).join('')}</ol>`);
  return `${insufficient ? '<span class="notice-label">Insufficient evidence</span>' : ''}<div class="message-copy">${content}</div>
    ${turn.mode === 'chat' ? `<details class="uncertainty"><summary>Limits & uncertainty</summary><p>${escape(result.uncertainty)}</p></details>` : ''}
    ${result.warnings.map((warning) => `<p class="warning">${escape(warning)}</p>`).join('')}
    <button class="inspect-button" data-inspect="${turn.id}" aria-pressed="${state.selected === turn.id && state.sourcesOpen}">${inspectionLabel(turn)}</button>`;
}

function renderConversation() {
  $('#conversation-title').textContent = state.conversationTitle || 'New conversation';
  $('#conversation').innerHTML = state.turns.length ? state.turns.map((turn) => `<article class="turn" data-turn="${turn.id}"><div class="user-message"><span class="message-role">YOU <span>${turn.mode === 'ideas' ? 'IDEA STUDIO' : 'CHAT'}</span></span><p>${escape(turn.text)}</p></div><div class="assistant-message"><span class="assistant-avatar">${icon('spark', 16)}</span><div class="assistant-content"><span class="message-role">STEALLER <span>${turn.pending ? 'WORKING LOCALLY' : turn.error ? 'REQUEST INCOMPLETE' : 'RESPONSE'}</span></span>${assistantBody(turn)}</div></div></article>`).join('') : welcome();
}

function messagesToTurns(messages, mode) {
  const turns = [];
  for (let index = 0; index < messages.length; index++) {
    const message = messages[index];
    if (message.role === 'assistant') continue;
    const assistant = messages[index + 1]?.role === 'assistant' ? messages[++index] : null;
    const result = assistant?.result && isResult(assistant.result, mode) ? assistant.result : null;
    let error = null;
    if (assistant?.completion_status === 'failed') error = failureMessage(result?.error_code);
    else if (!assistant && ['incomplete', 'cancelled', 'pending', 'failed'].includes(message.completion_status)) {
      error = message.completion_status === 'cancelled' ? 'You stopped waiting for this request.' :
        message.completion_status === 'pending' ? 'This request is still running. Refresh history when it finishes.' :
          'This request was interrupted before it finished.';
    }
    turns.push({
      id: turns.length + 1,
      mode,
      text: message.content,
      pending: false,
      result,
      assistantMessageId: assistant?.id ?? null,
      error,
      ingestions: [],
    });
  }
  return turns;
}

function renderInsights() {
  const selected = state.turns.find((turn) => turn.id === state.selected);
  $('#context-content').innerHTML = contextPanel(selected?.result, selected?.mode);
  $('#ranking-content').innerHTML = rankingPanel(selected?.result, selected?.mode);
  feedbackController.hydrateCards(selected);
  refinementController.hydrateCards(selected);
  $('#context-count').textContent = selected?.result?.retrieved_context.length ?? 0;
  $('#selected-label').textContent = selected ? `For: ${selected.text}` : 'A clear view of what informs your response.';
  $('#selected-label').title = selected?.text || '';
}

function renderRecentChats() {
  const list = $('#recent-list');
  if (!list) return;
  if (!state.recentConversations.length) {
    list.innerHTML = '<li class="recent-empty">No recent chats yet</li>';
    return;
  }
  list.innerHTML = state.recentConversations.map((item) => `<li><button class="recent-item${item.id === state.conversationId ? ' is-active' : ''}" type="button" data-recent-id="${escape(item.id)}" title="${escape(item.title)}"><span class="recent-title">${escape(item.title)}</span><small>${item.mode === 'ideas' ? 'Idea Studio' : 'Chat'}</small></button></li>`).join('');
}

async function refreshRecentConversations() {
  if (state.recentPending || state.pending || vault.isBusy() || refinementController.isBusy() || savedIdeas.isBusy()) return;
  state.recentPending = true;
  try {
    const page = await listConversations({ page: 1, pageSize: 8 });
    state.recentConversations = page.items || [];
    renderRecentChats();
  } catch {
    // Keep existing sidebar items if backend is busy or offline.
  } finally {
    state.recentPending = false;
  }
}

function updateInput() {
  $('#send').disabled = !!state.pending || refinementController.isBusy() || savedIdeas.isBusy() || !$('#question').value.trim() || sourcePicker.isEmptyExplicit();
  $('#character-count').textContent = `${$('#question').value.length.toLocaleString()} / 6,000`;
  $('#question').style.height = 'auto';
  $('#question').style.height = `${Math.min($('#question').scrollHeight, 160)}px`;
}

function setMode(mode) {
  if (mode !== state.mode && state.conversationId && state.conversationMode !== mode && !state.pending) {
    state.conversationId = null;
    state.conversationMode = mode;
    state.conversationTitle = 'New conversation';
    state.turns = [];
    state.selected = null;
    feedbackController.reset();
    refinementController.reset();
    savedIdeas.resetConversationBookmarks();
    renderConversation();
    renderInsights();
  }
  state.mode = mode;
  $('.workspace').dataset.mode = mode;
  $('#ranking-section').hidden = mode !== 'ideas';
  document.querySelectorAll('[data-mode]').forEach((button) => button.setAttribute('aria-pressed', String(button.dataset.mode === mode)));
  $('#mode-label').textContent = mode === 'ideas' ? 'IDEA STUDIO' : 'CHAT';
  $('#composer-mode').innerHTML = `${icon(mode === 'ideas' ? 'spark' : 'book', 13)} ${mode === 'ideas' ? 'Generate · evaluate · compare' : 'Grounded in your knowledge'}`;
}

async function ensureConversation(originalText) {
  if (state.conversationId && state.conversationMode === state.mode) return;
  if (state.conversationId && state.conversationMode !== state.mode) {
    state.turns = []; state.selected = null;
  }
  const firstLine = originalText.split(/\r?\n/, 1)[0].trim().slice(0, 197);
  const conversation = await createConversation(state.mode, firstLine || null);
  state.conversationId = conversation.id;
  state.conversationMode = conversation.mode;
  state.conversationTitle = conversation.title;
  renderConversation();
}

async function refreshHealth() {
  if (state.healthPending) return false;
  state.healthPending = true;
  $('#health').disabled = true;
  const healthy = await checkHealth();
  $('#health').dataset.status = healthy ? 'ready' : 'offline';
  $('#health-label').textContent = healthy ? 'Ready to use' : 'Backend unavailable';
  $('#mobile-status').textContent = healthy ? 'Ready' : 'Offline';
  $('#mobile-status').dataset.status = healthy ? 'ready' : 'offline';
  $('#health').title = healthy ? 'Database and search index ready. Model availability is checked on requests. Click to refresh.' : 'Start the local FastAPI service, then click to check again.';
  $('#health').disabled = false;
  state.healthPending = false;
  return healthy;
}

async function submit(event) {
  event.preventDefault();
  if (state.pending) return;
  if (sourcePicker.isEmptyExplicit()) {
    $('#input-error').textContent = 'Select at least one source or choose Use entire library before sending.';
    updateInput();
    return;
  }
  const text = $('#question').value.trim();
  if (!text) { $('#input-error').textContent = 'Write a question to get started.'; return; }
  const controller = new AbortController();
  const { question, sources } = splitSourceMessage(text);
  const turn = {
    id: state.turns.length + 1, mode: state.mode, text, pending: true, result: null, error: null,
    ingestions: [], stage: sources.length ? 'ingestion' : 'answer', sourceIndex: 0, sourceCount: sources.length,
    startedAt: Date.now(),
  };
  state.turns.push(turn);
  state.pending = controller;
  state.selected = null;
  $('#question').value = '';
  $('#input-error').textContent = '';
  $('#new-session').disabled = true;
  renderConversation();
  renderInsights();
  updateInput();
  $('#conversation').scrollTop = $('#conversation').scrollHeight;

  const ticker = setInterval(() => {
    const el = $('#waiting-elapsed');
    if (el && turn.pending && turn.stage === 'answer') el.textContent = elapsedLabel(turn);
  }, 1000);

  try {
    await ensureConversation(text);
    for (const [index, source] of sources.entries()) {
      turn.sourceIndex = index;
      renderConversation();
      const saved = await ingestSource(source.kind, source.url, { signal: controller.signal });
      turn.ingestions.push(saved);
      sourcePicker.observeSavedSource(saved);
      if (controller.signal.aborted) throw new ApiError('Stopped waiting. No question was sent to the model.');
    }
    if (question) {
      turn.stage = 'answer';
      renderConversation();
      turn.result = await requestResult(turn.mode, question, {
        signal: controller.signal,
        conversationId: state.conversationId,
        originalMessage: text,
        sourceIds: sourcePicker.getSourceIds(),
      });
      turn.assistantMessageId = turn.result?.message_id ?? null;
    }
  } catch (error) {
    turn.error = error instanceof ApiError ? error.message : 'Something unexpected happened. Please try again.';
    turn.result = error instanceof ApiError ? error.result : null;
  } finally {
    clearInterval(ticker);
    turn.pending = false;
    state.pending = null;
    state.selected = turn.id;
    $('#new-session').disabled = false;
    renderConversation();
    renderInsights();
    updateInput();
    $('#conversation').scrollTop = $('#conversation').scrollHeight;
    const healthy = await refreshHealth();
    if (healthy && !vault.isBusy()) await refreshRecentConversations();
  }
}

$('#composer').addEventListener('submit', submit);
$('#question').addEventListener('input', () => { $('#input-error').textContent = ''; updateInput(); });
$('#question').addEventListener('keydown', (event) => {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
    event.preventDefault();
    $('#composer').requestSubmit();
  }
});
$('#health').addEventListener('click', async () => {
  const healthy = await refreshHealth();
  if (healthy && !state.pending && !vault.isBusy()) await refreshRecentConversations();
});
$('#sidebar-toggle').addEventListener('click', () => setSidebarCollapsed(!state.sidebarCollapsed));
$('#mobile-menu').addEventListener('click', () => (state.mobileSidebarOpen ? closeMobileSidebar() : openMobileSidebar()));
$('#sidebar-backdrop').addEventListener('click', closeMobileSidebar);
$('#toggle-sources').addEventListener('click', () => setSourcesOpen(!state.sourcesOpen));
$('#new-session').addEventListener('click', () => {
  if (state.pending || (state.turns.length && !window.confirm('Clear this tab’s conversation? Your stored knowledge will not be changed.'))) return;
  state.turns = [];
  state.selected = null;
  state.conversationId = null;
  state.conversationMode = state.mode;
  state.conversationTitle = 'New conversation';
  feedbackController.reset();
  refinementController.reset();
  savedIdeas.resetConversationBookmarks();
  sourcePicker.setSelection(null, { open: false });
  setView('workspace');
  $('#question').value = '';
  $('#input-error').textContent = '';
  renderConversation();
  renderInsights();
  renderRecentChats();
  updateInput();
  $('#question').focus();
});

document.addEventListener('click', async (event) => {
  const button = event.target.closest('button');
  if (!button) return;
  if (button.hasAttribute('data-close-sources')) {
    setSourcesOpen(false);
    return;
  }
  if (button.dataset.recentId) {
    if (state.pending || vault.isBusy()) return;
    try {
      const detail = await getConversation(button.dataset.recentId);
      const summary = state.recentConversations.find((item) => item.id === button.dataset.recentId) || detail;
      resumeConversation(summary, detail);
    } catch {
      // Ignore transient selection failure; full history drawer reports detailed errors.
    }
    return;
  }
  if (button.dataset.mode) setMode(button.dataset.mode);
  if (button.dataset.mode) setView('workspace');
  if (button.dataset.view === 'vault') { setView('vault'); vault.open(); }
  if (button.dataset.view === 'saved-ideas') { setView('saved-ideas'); savedIdeas.open(); }
  if (button.dataset.view === 'history') { closeMobileSidebar(); history.open(); }
  if (button.dataset.example) {
    setMode(button.dataset.example);
    setView('workspace');
    $('#question').value = state.mode === 'ideas' ? ideaExample : 'Why are example.com and example.org reserved, and can I register them?';
    updateInput();
    $('#question').focus();
  }
  if (button.hasAttribute('data-cancel')) {
    state.pending?.abort();
    if (state.conversationId) cancelConversationRequest(state.conversationId).catch(() => {});
  }
  if (button.dataset.reuse) {
    const turn = state.turns.find((item) => item.id === Number(button.dataset.reuse));
    setMode(turn.mode);
    $('#question').value = turn.text;
    updateInput();
    $('#question').focus();
  }
  if (button.dataset.inspect || button.dataset.citation) {
    state.selected = Number(button.dataset.inspect || button.closest('[data-turn]').dataset.turn);
    setSourcesOpen(true);
    document.querySelectorAll('[data-inspect]').forEach((inspectButton) => {
      const turn = state.turns.find((item) => item.id === Number(inspectButton.dataset.inspect));
      inspectButton.setAttribute('aria-pressed', String(state.selected === turn.id && state.sourcesOpen));
      inspectButton.innerHTML = inspectionLabel(turn);
    });
    renderInsights();
    if (button.dataset.citation) {
      const section = $('[data-section="evidence"]');
      section.open = true;
      const evidence = section.querySelector(`[data-evidence="${button.dataset.citation}"]`);
      if (evidence) { evidence.open = true; evidence.querySelector('summary').focus(); }
    } else $('#context-title').focus({ preventScroll: true });
    $('#context-title').scrollIntoView({ behavior: 'auto', block: 'nearest' });
  }
});

document.addEventListener('keydown', (event) => {
  if (event.key === 'Escape' && state.mobileSidebarOpen) closeMobileSidebar();
});

document.querySelectorAll('.sidebar-nav button[data-mode]').forEach((navButton) => {
  navButton.addEventListener('dragenter', (event) => {
    event.preventDefault();
    navButton.classList.add('is-drop-target');
  });
  navButton.addEventListener('dragover', (event) => {
    event.preventDefault();
    if (event.dataTransfer) event.dataTransfer.dropEffect = 'copy';
    navButton.classList.add('is-drop-target');
  });
  navButton.addEventListener('dragleave', (event) => {
    if (event.relatedTarget && navButton.contains(event.relatedTarget)) return;
    navButton.classList.remove('is-drop-target');
  });
  navButton.addEventListener('drop', (event) => {
    event.preventDefault();
    navButton.classList.remove('is-drop-target');
    if (state.pending || vault.isBusy()) return;
    const source = readDraggedSource(event, sourcePicker.getCatalog());
    clearSourceDrag();
    if (source?.id) applyLibrarySource(source, navButton.dataset.mode);
  });
});

renderConversation();
renderInsights();
renderRecentChats();
updateInput();
setMode('chat');
setSourcesOpen(false);
refreshHealth().then((healthy) => {
  if (healthy && !state.pending && !vault.isBusy() && state.view === 'workspace') {
    refreshRecentConversations();
  }
});
setInterval(() => { if (!document.hidden && !state.pending) refreshHealth(); }, 30000);
