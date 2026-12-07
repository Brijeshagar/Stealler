import { refineIdea } from './api.js';
import { dimensions, escape, icon, safeUrl } from './render.js';

function rootKey(messageId, rootIdeaId) {
  return `${messageId}:${rootIdeaId}`;
}

function sourceSummaryLabel(sourceIds) {
  if (sourceIds == null) return 'Entire library';
  if (!sourceIds.length) return 'No sources selected';
  return `${sourceIds.length} source${sourceIds.length === 1 ? '' : 's'} selected`;
}

function feedbackSummaryHtml(feedback) {
  if (!feedback) {
    return '<p class="refine-feedback-empty">No saved feedback on this version yet. You can add improvement instructions below.</p>';
  }
  const parts = [];
  if (feedback.rating != null) parts.push(`<strong>${feedback.rating} / 5 stars</strong>`);
  if (feedback.tags?.length) parts.push(`<span>${feedback.tags.map((t) => `<em class="refine-tag">${escape(t)}</em>`).join(' ')}</span>`);
  if (feedback.comment) parts.push(`<p class="refine-feedback-comment">“${escape(feedback.comment)}”</p>`);
  return `<div class="refine-feedback-summary">${parts.join(' ')}</div>`;
}

function scoreDeltaText(originalScore, revisedScore) {
  const diff = revisedScore - originalScore;
  if (Math.abs(diff) < 0.005) return 'Same score as original';
  const sign = diff > 0 ? '+' : '';
  return `${sign}${diff.toFixed(2)} vs. original`;
}

function renderEvidenceList(rankedIdea, sources = []) {
  const evidence = rankedIdea.idea?.supporting_evidence || [];
  if (!evidence.length) return '<p class="muted">No supporting evidence citations returned.</p>';
  return evidence.map((quote) => {
    const matched = sources.find((s) => s.evidence_id === quote.evidence_id && s.quote === quote.quote)
      || sources.find((s) => s.evidence_id === quote.evidence_id);
    const href = matched?.original_url ? safeUrl(matched.original_url) : null;
    const label = matched?.title || matched?.original_url || 'Stored source';
    return `<div class="quote"><div class="quote-label"><span class="tag">${escape(quote.evidence_id)}</span>${
      href ? `<a class="source-link" href="${escape(href)}" target="_blank" rel="noopener noreferrer">${escape(label)} ${icon('arrow', 12)}</a>`
        : `<span>${escape(label)}</span>`
    }</div><blockquote>${escape(quote.quote)}</blockquote></div>`;
  }).join('');
}

export function createIdeaRefinementController(
  container,
  {
    getConversationId = () => null,
    getCurrentSourceIds = () => null,
    getFeedback = () => null,
    getBookmark = () => null,
    onToggleBookmark = async () => {},
    hydrateFeedbackHost = () => {},
    isBusy = () => false,
    onBusyChange = () => {},
  } = {},
) {
  const revisionsByRoot = new Map(); // rootKey -> IdeaRevisionRecord[]
  const activeRevIdByRoot = new Map(); // rootKey -> selected revision id
  const compareOpenByRoot = new Map(); // rootKey -> boolean
  const panelByRoot = new Map(); // rootKey -> { open, parentIdeaId, instruction, sourceMode, loading, startedAt, error, insufficient }
  let activeTurn = null;
  let activeRequest = null;

  function reset() {
    revisionsByRoot.clear();
    activeRevIdByRoot.clear();
    compareOpenByRoot.clear();
    panelByRoot.clear();
    activeTurn = null;
    activeRequest?.abort();
    activeRequest = null;
  }

  function loadConversationRevisions(items = []) {
    revisionsByRoot.clear();
    activeRevIdByRoot.clear();
    compareOpenByRoot.clear();
    panelByRoot.clear();
    for (const rev of items) {
      const key = rootKey(rev.parent_message_id, rev.root_idea_id);
      const list = revisionsByRoot.get(key) || [];
      list.push(rev);
      revisionsByRoot.set(key, list);
      activeRevIdByRoot.set(key, rev.id);
    }
  }

  function getPanelState(key, rootIdeaId) {
    if (!panelByRoot.has(key)) {
      panelByRoot.set(key, {
        open: false,
        parentIdeaId: rootIdeaId,
        instruction: '',
        sourceMode: 'parent', // 'parent' | 'picker' | 'all'
        loading: false,
        startedAt: 0,
        error: '',
        insufficient: '',
      });
    }
    return panelByRoot.get(key);
  }

  function findOriginalIdea(rootIdeaId) {
    const items = activeTurn?.result?.ranked_ideas || [];
    return items.find((item) => item.idea_id === rootIdeaId) || null;
  }

  function selectRevision(messageId, rootIdeaId, revisionId) {
    if (!messageId || !rootIdeaId || !revisionId) return;
    activeRevIdByRoot.set(rootKey(messageId, rootIdeaId), revisionId);
  }

  function resolveParentIdea(messageId, rootIdeaId, parentIdeaId) {
    if (parentIdeaId === rootIdeaId) {
      const orig = findOriginalIdea(rootIdeaId);
      return orig ? { title: orig.idea.title, label: 'Original idea', sourceIds: activeTurn?.result?.source_ids ?? null } : null;
    }
    const list = revisionsByRoot.get(rootKey(messageId, rootIdeaId)) || [];
    const rev = list.find((item) => item.id === parentIdeaId);
    return rev ? { title: rev.ranked_idea.idea.title, label: `Revision ${rev.revision_number}`, sourceIds: rev.source_ids ?? null } : null;
  }

  function renderHost(hostEl, messageId, rootIdeaId) {
    if (!hostEl || !messageId || !rootIdeaId || !getConversationId()) return;
    hostEl.dataset.refinementHost = rootIdeaId;
    const key = rootKey(messageId, rootIdeaId);
    const revisions = revisionsByRoot.get(key) || [];
    const selectedRevId = activeRevIdByRoot.get(key) || revisions.at(-1)?.id || null;
    const activeRev = revisions.find((item) => item.id === selectedRevId) || revisions.at(-1) || null;
    const panel = getPanelState(key, rootIdeaId);
    const originalIdea = findOriginalIdea(rootIdeaId);
    const parentInfo = resolveParentIdea(messageId, rootIdeaId, panel.parentIdeaId);
    const parentFeedback = getFeedback(messageId, panel.parentIdeaId);
    const pickerIds = getCurrentSourceIds();
    const pickerEmpty = panel.sourceMode === 'picker' && Array.isArray(pickerIds) && pickerIds.length === 0;
    const compareOpen = compareOpenByRoot.get(key) ?? true;
    const elapsedSec = panel.loading && panel.startedAt ? Math.max(0, Math.floor((Date.now() - panel.startedAt) / 1000)) : 0;
    const origBookmark = getBookmark(rootIdeaId);
    const revBookmark = activeRev ? getBookmark(activeRev.id) : null;

    hostEl.innerHTML = `<div class="idea-refinement-block" data-refinement-root="${escape(rootIdeaId)}">
      <div class="refine-toolbar">
        <button class="secondary-button refine-trigger" type="button" data-refine-open="${escape(rootIdeaId)}" ${panel.loading || isBusy() ? 'disabled' : ''}>
          ${icon('spark', 13)} Improve idea
        </button>
        <button class="secondary-button bookmark-button${origBookmark ? ' is-saved' : ''}" type="button" data-bookmark-idea="${escape(rootIdeaId)}" aria-pressed="${Boolean(origBookmark)}" ${isBusy() ? 'disabled' : ''}>
          ${origBookmark ? 'Saved ✓' : 'Save idea'}
        </button>
      </div>

      ${panel.open ? `<section class="refine-panel" aria-label="Improve idea">
        <div class="refine-panel-head">
          <div>
            <span class="eyebrow">IMPROVE ${escape((parentInfo?.label || 'IDEA').toUpperCase())}</span>
            ${parentInfo ? `<p class="refine-target-title">${escape(parentInfo.title)}</p>` : ''}
          </div>
          <button class="text-button" type="button" data-refine-action="close" ${panel.loading ? 'disabled' : ''}>Close</button>
        </div>

        <div class="refine-context-box">
          <span class="refine-box-label">Saved feedback to apply</span>
          ${feedbackSummaryHtml(parentFeedback)}
        </div>

        <label class="refine-field">
          <span>Additional improvement instructions (optional)</span>
          <textarea data-refine-instruction maxlength="2000" rows="2" placeholder="e.g., simplify for beginners, lower setup cost, focus on offline teams…" ${panel.loading ? 'disabled' : ''}>${escape(panel.instruction)}</textarea>
        </label>

        <label class="refine-field">
          <span>Knowledge sources</span>
          <select data-refine-sources ${panel.loading ? 'disabled' : ''}>
            <option value="parent" ${panel.sourceMode === 'parent' ? 'selected' : ''}>Use parent idea sources (${escape(sourceSummaryLabel(parentInfo?.sourceIds ?? null))})</option>
            <option value="picker" ${panel.sourceMode === 'picker' ? 'selected' : ''}>Use current picker selection (${escape(sourceSummaryLabel(pickerIds))})</option>
            <option value="all" ${panel.sourceMode === 'all' ? 'selected' : ''}>Use entire library</option>
          </select>
        </label>

        ${pickerEmpty ? '<p class="refine-warning" role="alert">Your current source selection is empty. Select at least one source or switch to another option.</p>' : ''}
        ${panel.insufficient ? `<p class="refine-warning" role="status">${escape(panel.insufficient)}</p>` : ''}
        ${panel.error ? `<p class="feedback-error" role="alert">${escape(panel.error)}</p>` : ''}

        ${panel.loading ? `<div class="refine-loading" role="status"><span class="loading-dots" aria-hidden="true"><i></i><i></i><i></i></span><span>Refining &amp; evaluating idea… <em data-refine-elapsed>Elapsed: ${elapsedSec}s</em></span></div>` : ''}

        <div class="refine-actions">
          <button class="primary-button refine-submit" type="button" data-refine-action="submit" ${panel.loading || pickerEmpty ? 'disabled' : ''}>${panel.loading ? 'Improving…' : 'Generate improved version'}</button>
          <button class="secondary-button" type="button" data-refine-action="close" ${panel.loading ? 'disabled' : ''}>Cancel</button>
        </div>
      </section>` : ''}

      ${revisions.length ? `<section class="idea-revisions" aria-label="Improved versions">
        <div class="revisions-head">
          <div class="revisions-title-row">
            <span class="eyebrow">IMPROVED VERSIONS</span>
            <span class="count">${revisions.length}</span>
          </div>
          <div class="revision-tabs" role="tablist" aria-label="Revision history">
            ${revisions.map((rev) => `<button type="button" role="tab" aria-selected="${rev.id === activeRev.id}" class="revision-tab${rev.id === activeRev.id ? ' is-active' : ''}" data-revision-select="${escape(rev.id)}">v${rev.revision_number}</button>`).join('')}
          </div>
          <button class="text-button" type="button" data-refine-action="toggle-compare">${compareOpen ? 'Hide comparison' : 'Compare with original'}</button>
        </div>

        ${activeRev ? `<article class="revision-card" data-revision-id="${escape(activeRev.id)}">
          <div class="revision-topline">
            <span class="revision-badge">Revision ${activeRev.revision_number}</span>
            <span class="eyebrow">${escape(activeRev.ranked_idea.idea.approach.replaceAll('_', ' '))}</span>
            <div class="revision-score">
              <strong>${activeRev.ranked_idea.aggregate_score.toFixed(2)}</strong><span> / 5</span>
              ${originalIdea ? `<small>${escape(scoreDeltaText(originalIdea.aggregate_score, activeRev.ranked_idea.aggregate_score))}</small>` : ''}
            </div>
          </div>

          <h4>${escape(activeRev.ranked_idea.idea.title)}</h4>
          <p class="revision-description">${escape(activeRev.ranked_idea.idea.description)}</p>
          ${activeRev.instruction ? `<p class="revision-meta"><strong>Instruction:</strong> ${escape(activeRev.instruction)}</p>` : ''}
          ${activeRev.feedback_snapshot ? `<div class="revision-meta"><strong>Feedback applied:</strong> ${feedbackSummaryHtml(activeRev.feedback_snapshot)}</div>` : ''}

          ${compareOpen && originalIdea ? `<div class="revision-compare" aria-label="Original versus improved comparison">
            <div class="compare-col">
              <span class="eyebrow">ORIGINAL (${originalIdea.aggregate_score.toFixed(2)} / 5)</span>
              <strong>${escape(originalIdea.idea.title)}</strong>
              <p>${escape(originalIdea.idea.description)}</p>
            </div>
            <div class="compare-col is-improved">
              <span class="eyebrow">REVISION ${activeRev.revision_number} (${activeRev.ranked_idea.aggregate_score.toFixed(2)} / 5)</span>
              <strong>${escape(activeRev.ranked_idea.idea.title)}</strong>
              <p>${escape(activeRev.ranked_idea.idea.description)}</p>
            </div>
          </div>` : ''}

          <div class="score-dimensions">${dimensions.map(([dimKey, label]) => `<div class="score-dimension"><div><span>${label}</span><strong>${escape(activeRev.ranked_idea[dimKey].score)}<small> / 5</small></strong></div><meter min="0" max="5" value="${escape(activeRev.ranked_idea[dimKey].score)}" aria-label="${label} for revision ${activeRev.revision_number}">${escape(activeRev.ranked_idea[dimKey].score)} out of 5</meter></div>`).join('')}</div>

          <details class="idea-detail"><summary>Rationale &amp; evaluation ${icon('chevron', 13)}</summary><p>${escape(activeRev.ranked_idea.idea.rationale)}</p>${dimensions.map(([dimKey, label]) => `<div class="evaluation"><h5>${label} · ${escape(activeRev.ranked_idea[dimKey].score)} / 5</h5><p>${escape(activeRev.ranked_idea[dimKey].explanation)}</p></div>`).join('')}</details>
          <details class="idea-detail"><summary>Evidence ${icon('chevron', 13)}</summary>${renderEvidenceList(activeRev.ranked_idea, activeRev.sources)}</details>

          <div class="revision-actions">
            <button class="secondary-button" type="button" data-refine-open="${escape(activeRev.id)}" ${panel.loading || isBusy() ? 'disabled' : ''}>Refine further</button>
            <button class="secondary-button bookmark-button${revBookmark ? ' is-saved' : ''}" type="button" data-bookmark-idea="${escape(activeRev.id)}" aria-pressed="${Boolean(revBookmark)}" ${isBusy() ? 'disabled' : ''}>${revBookmark ? 'Saved revision ✓' : 'Save revision'}</button>
          </div>
          <div data-feedback-host="${escape(activeRev.id)}"></div>
        </article>` : ''}
      </section>` : ''}
    </div>`;

    if (activeRev) {
      const fbHost = hostEl.querySelector(`[data-feedback-host="${CSS.escape(activeRev.id)}"]`)
        || hostEl.querySelector(`.revision-card [data-feedback-host]`);
      if (fbHost) hydrateFeedbackHost(fbHost, messageId, activeRev.id);
    }
  }

  function hydrateCards(turn) {
    activeTurn = turn?.mode === 'ideas' && turn?.result?.status === 'ranked' ? turn : null;
    const messageId = activeTurn?.assistantMessageId || null;
    container.querySelectorAll('.idea-card').forEach((card) => {
      const rootIdeaId = card.dataset.ideaId;
      const host = card.querySelector('[data-refinement-host]');
      if (!host || !messageId || !rootIdeaId || !getConversationId()) return;
      renderHost(host, messageId, rootIdeaId);
    });
  }

  function refreshActiveHost(host) {
    const messageId = activeTurn?.assistantMessageId;
    const rootIdeaId = host?.dataset?.refinementHost;
    if (messageId && rootIdeaId) renderHost(host, messageId, rootIdeaId);
  }

  container.addEventListener('click', async (event) => {
    const bookmarkBtn = event.target.closest('button[data-bookmark-idea]');
    if (bookmarkBtn) {
      const host = bookmarkBtn.closest('[data-refinement-host]');
      const messageId = activeTurn?.assistantMessageId;
      const rootIdeaId = host?.dataset?.refinementHost;
      const targetIdeaId = bookmarkBtn.dataset.bookmarkIdea;
      if (!host || !messageId || !rootIdeaId || !targetIdeaId || isBusy()) return;
      bookmarkBtn.disabled = true;
      try {
        await onToggleBookmark(messageId, targetIdeaId);
      } catch {
        // Handler surfaces errors cleanly.
      }
      renderHost(host, messageId, rootIdeaId);
      return;
    }

    const openBtn = event.target.closest('button[data-refine-open]');
    if (openBtn) {
      const host = openBtn.closest('[data-refinement-host]');
      const messageId = activeTurn?.assistantMessageId;
      const rootIdeaId = host?.dataset?.refinementHost;
      if (!host || !messageId || !rootIdeaId || isBusy()) return;
      const key = rootKey(messageId, rootIdeaId);
      const panel = getPanelState(key, rootIdeaId);
      panel.open = true;
      panel.parentIdeaId = openBtn.dataset.refineOpen;
      panel.error = '';
      panel.insufficient = '';
      renderHost(host, messageId, rootIdeaId);
      host.querySelector('[data-refine-instruction]')?.focus();
      return;
    }

    const revBtn = event.target.closest('button[data-revision-select]');
    if (revBtn) {
      const host = revBtn.closest('[data-refinement-host]');
      const messageId = activeTurn?.assistantMessageId;
      const rootIdeaId = host?.dataset?.refinementHost;
      if (!host || !messageId || !rootIdeaId) return;
      activeRevIdByRoot.set(rootKey(messageId, rootIdeaId), revBtn.dataset.revisionSelect);
      renderHost(host, messageId, rootIdeaId);
      return;
    }

    const actionBtn = event.target.closest('button[data-refine-action]');
    if (!actionBtn) return;
    const host = actionBtn.closest('[data-refinement-host]');
    const messageId = activeTurn?.assistantMessageId;
    const rootIdeaId = host?.dataset?.refinementHost;
    const conversationId = getConversationId();
    if (!host || !messageId || !rootIdeaId || !conversationId) return;

    const key = rootKey(messageId, rootIdeaId);
    const panel = getPanelState(key, rootIdeaId);
    const action = actionBtn.dataset.refineAction;

    if (action === 'close') {
      if (panel.loading) return;
      panel.open = false;
      panel.error = '';
      panel.insufficient = '';
      renderHost(host, messageId, rootIdeaId);
      return;
    }

    if (action === 'toggle-compare') {
      compareOpenByRoot.set(key, !(compareOpenByRoot.get(key) ?? true));
      renderHost(host, messageId, rootIdeaId);
      return;
    }

    if (action === 'submit') {
      if (panel.loading || isBusy()) return;
      const pickerIds = getCurrentSourceIds();
      if (panel.sourceMode === 'picker' && Array.isArray(pickerIds) && pickerIds.length === 0) return;

      const controller = new AbortController();
      activeRequest = controller;
      panel.loading = true;
      panel.startedAt = Date.now();
      panel.error = '';
      panel.insufficient = '';
      onBusyChange(true);
      renderHost(host, messageId, rootIdeaId);

      const ticker = setInterval(() => {
        const el = container.querySelector(`[data-refinement-host="${rootIdeaId}"] [data-refine-elapsed]`);
        if (el && panel.loading) {
          el.textContent = `Elapsed: ${Math.max(0, Math.floor((Date.now() - panel.startedAt) / 1000))}s`;
        }
      }, 1000);

      try {
        const hasExplicitSourceIds = panel.sourceMode !== 'parent';
        const sourceIds = panel.sourceMode === 'picker' ? pickerIds : panel.sourceMode === 'all' ? null : undefined;
        const result = await refineIdea(conversationId, messageId, panel.parentIdeaId, {
          instruction: panel.instruction,
          hasExplicitSourceIds,
          sourceIds,
          signal: controller.signal,
        });
        if (result.status === 'insufficient_evidence') {
          panel.insufficient = result.limitation || 'Not enough relevant evidence in the selected sources to refine this idea.';
        } else if (result.status === 'refined' && result.revision) {
          const list = revisionsByRoot.get(key) || [];
          list.push(result.revision);
          revisionsByRoot.set(key, list);
          activeRevIdByRoot.set(key, result.revision.id);
          compareOpenByRoot.set(key, true);
          panel.open = false;
          panel.instruction = '';
          panel.parentIdeaId = result.revision.id;
        }
      } catch (error) {
        panel.error = error.message || 'Could not refine this idea. Please try again.';
      } finally {
        clearInterval(ticker);
        panel.loading = false;
        activeRequest = null;
        onBusyChange(false);
        hydrateCards(activeTurn);
      }
    }
  });

  container.addEventListener('input', (event) => {
    if (!event.target.matches('[data-refine-instruction]')) return;
    const host = event.target.closest('[data-refinement-host]');
    const messageId = activeTurn?.assistantMessageId;
    const rootIdeaId = host?.dataset?.refinementHost;
    if (!messageId || !rootIdeaId) return;
    const panel = getPanelState(rootKey(messageId, rootIdeaId), rootIdeaId);
    panel.instruction = event.target.value;
    panel.error = '';
    panel.insufficient = '';
  });

  container.addEventListener('change', (event) => {
    if (!event.target.matches('[data-refine-sources]')) return;
    const host = event.target.closest('[data-refinement-host]');
    const messageId = activeTurn?.assistantMessageId;
    const rootIdeaId = host?.dataset?.refinementHost;
    if (!host || !messageId || !rootIdeaId) return;
    const panel = getPanelState(rootKey(messageId, rootIdeaId), rootIdeaId);
    panel.sourceMode = event.target.value;
    panel.error = '';
    panel.insufficient = '';
    renderHost(host, messageId, rootIdeaId);
  });

  return {
    reset,
    loadConversationRevisions,
    selectRevision,
    hydrateCards,
    isBusy: () => Boolean(activeRequest),
    refreshHost: refreshActiveHost,
  };
}
