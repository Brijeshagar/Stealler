import { IDEA_FEEDBACK_TAGS, deleteIdeaFeedback, saveIdeaFeedback } from './api.js';
import { escape } from './render.js';

function feedbackKey(messageId, ideaId) {
  return `${messageId}:${ideaId}`;
}

function emptyDraft(record = null) {
  return {
    rating: record?.rating ?? null,
    tags: [...(record?.tags || [])],
    comment: record?.comment || '',
    editing: !record,
    saving: false,
    status: record ? 'saved' : 'idle',
    error: '',
  };
}

function hasMeaningfulInput(draft) {
  return draft.rating != null || draft.tags.length > 0 || Boolean(draft.comment.trim());
}

export function createIdeaFeedbackController(container, { getConversationId = () => null, onFeedbackChange = () => {} } = {}) {
  const records = new Map();
  const drafts = new Map();
  let activeMessageId = null;

  function reset() {
    records.clear();
    drafts.clear();
    activeMessageId = null;
  }

  function getFeedback(messageId, ideaId) {
    if (!messageId || !ideaId) return null;
    return records.get(feedbackKey(messageId, ideaId)) || null;
  }

  function loadConversationFeedback(items = []) {
    records.clear();
    drafts.clear();
    for (const item of items) {
      records.set(feedbackKey(item.message_id, item.idea_id), item);
    }
  }

  function getDraft(messageId, ideaId) {
    const key = feedbackKey(messageId, ideaId);
    if (!drafts.has(key)) {
      drafts.set(key, emptyDraft(records.get(key) || null));
    }
    return drafts.get(key);
  }

  function starsSummary(rating) {
    if (rating == null) return '<span class="feedback-muted">No star rating</span>';
    const filled = '★'.repeat(rating);
    const empty = '☆'.repeat(5 - rating);
    return `<span class="feedback-stars-display" aria-label="${rating} out of 5 stars">${filled}<span class="stars-dim">${empty}</span> <strong>${rating} / 5</strong></span>`;
  }

  function renderSlot(slot, messageId, ideaId) {
    const key = feedbackKey(messageId, ideaId);
    const saved = records.get(key) || null;
    const draft = getDraft(messageId, ideaId);
    slot.hidden = false;

    if (saved && !draft.editing) {
      slot.innerHTML = `<section class="idea-feedback" data-feedback-idea="${escape(ideaId)}" aria-label="Your feedback">
        <div class="feedback-head">
          <div class="feedback-title-group">
            <span class="eyebrow">YOUR FEEDBACK</span>
            <span class="feedback-separation">Separate from AI scores</span>
          </div>
          ${draft.status === 'saved' ? '<span class="feedback-saved-pill" role="status">Saved</span>' : ''}
        </div>
        <div class="feedback-summary">
          ${starsSummary(saved.rating)}
          ${saved.tags.length ? `<div class="feedback-tag-list">${saved.tags.map((tag) => `<span class="feedback-tag is-active">${escape(tag)}</span>`).join('')}</div>` : ''}
          ${saved.comment ? `<p class="feedback-comment-text">${escape(saved.comment)}</p>` : ''}
        </div>
        ${draft.error ? `<p class="feedback-error" role="alert">${escape(draft.error)}</p>` : ''}
        <div class="feedback-actions">
          <button class="secondary-button feedback-btn" type="button" data-feedback-action="edit" ${draft.saving ? 'disabled' : ''}>Edit feedback</button>
          <button class="text-button feedback-clear" type="button" data-feedback-action="clear" ${draft.saving ? 'disabled' : ''}>${draft.saving ? 'Clearing…' : 'Clear'}</button>
        </div>
      </section>`;
      return;
    }

    const canSave = hasMeaningfulInput(draft) && !draft.saving;
    slot.innerHTML = `<section class="idea-feedback is-editing" data-feedback-idea="${escape(ideaId)}" aria-label="Your feedback">
      <div class="feedback-head">
        <div class="feedback-title-group">
          <span class="eyebrow">YOUR FEEDBACK</span>
          <span class="feedback-separation">Separate from AI scores</span>
        </div>
      </div>
      <div class="feedback-stars" role="group" aria-label="Rate this idea from 1 to 5 stars">
        ${[1, 2, 3, 4, 5].map((value) => {
          const active = draft.rating != null && value <= draft.rating;
          return `<button type="button" class="star-button${active ? ' is-active' : ''}" data-feedback-star="${value}" aria-pressed="${draft.rating === value}" aria-label="Rate ${value} out of 5 stars" ${draft.saving ? 'disabled' : ''}>★</button>`;
        }).join('')}
        <span class="feedback-rating-label">${draft.rating != null ? `${draft.rating} / 5` : 'Optional rating'}</span>
      </div>
      <div class="feedback-tags" role="group" aria-label="Quick feedback tags">
        ${IDEA_FEEDBACK_TAGS.map((tag) => {
          const pressed = draft.tags.includes(tag);
          return `<button type="button" class="feedback-tag-button${pressed ? ' is-active' : ''}" data-feedback-tag="${escape(tag)}" aria-pressed="${pressed}" ${draft.saving ? 'disabled' : ''}>${escape(tag)}</button>`;
        }).join('')}
      </div>
      <label class="feedback-comment-label">
        <span class="sr-only">Written feedback</span>
        <textarea class="feedback-textarea" data-feedback-comment maxlength="2000" rows="2" placeholder="Optional written feedback…" ${draft.saving ? 'disabled' : ''}>${escape(draft.comment)}</textarea>
      </label>
      ${draft.error ? `<p class="feedback-error" role="alert">${escape(draft.error)}</p>` : ''}
      <div class="feedback-actions">
        <button class="primary-button feedback-save" type="button" data-feedback-action="save" ${canSave ? '' : 'disabled'}>${draft.saving ? 'Saving…' : 'Save feedback'}</button>
        ${saved ? `<button class="secondary-button feedback-btn" type="button" data-feedback-action="cancel" ${draft.saving ? 'disabled' : ''}>Cancel</button>
          <button class="text-button feedback-clear" type="button" data-feedback-action="clear" ${draft.saving ? 'disabled' : ''}>Clear</button>` : ''}
      </div>
    </section>`;
  }

  function findSlotForElement(el) {
    const host = el.closest('[data-feedback-host]');
    if (host && activeMessageId) {
      const ideaId = host.dataset.feedbackHost;
      if (ideaId) return { slot: host, messageId: activeMessageId, ideaId };
    }
    const card = el.closest('.idea-card');
    if (!card || !activeMessageId) return null;
    const ideaId = card.dataset.ideaId;
    const slot = card.querySelector('[data-slot="idea-actions"]');
    if (!ideaId || !slot) return null;
    return { slot, messageId: activeMessageId, ideaId };
  }

  function hydrateHost(hostEl, messageId, ideaId) {
    if (!hostEl || !messageId || !ideaId || !getConversationId()) return;
    hostEl.dataset.feedbackHost = ideaId;
    renderSlot(hostEl, messageId, ideaId);
  }

  function hydrateCards(turn) {
    activeMessageId = turn?.mode === 'ideas' && turn?.result?.status === 'ranked' ? (turn.assistantMessageId || null) : null;
    const cards = container.querySelectorAll('.idea-card');
    cards.forEach((card, index) => {
      const slot = card.querySelector('[data-slot="idea-actions"]');
      if (!slot) return;
      const ideaId = card.dataset.ideaId || turn?.result?.ranked_ideas?.[index]?.idea_id || '';
      if (!activeMessageId || !ideaId || !getConversationId()) {
        slot.hidden = true;
        slot.innerHTML = '';
        return;
      }
      card.dataset.ideaId = ideaId;
      slot.hidden = false;
      slot.innerHTML = `<div data-feedback-host="${escape(ideaId)}"></div><div data-refinement-host="${escape(ideaId)}"></div>`;
      renderSlot(slot.querySelector('[data-feedback-host]'), activeMessageId, ideaId);
    });
  }

  container.addEventListener('click', async (event) => {
    const starBtn = event.target.closest('button[data-feedback-star]');
    if (starBtn) {
      const ctx = findSlotForElement(starBtn);
      if (!ctx) return;
      const value = Number(starBtn.dataset.feedbackStar);
      const draft = getDraft(ctx.messageId, ctx.ideaId);
      draft.rating = draft.rating === value ? null : value;
      draft.error = '';
      renderSlot(ctx.slot, ctx.messageId, ctx.ideaId);
      return;
    }

    const tagBtn = event.target.closest('button[data-feedback-tag]');
    if (tagBtn) {
      const ctx = findSlotForElement(tagBtn);
      if (!ctx) return;
      const tag = tagBtn.dataset.feedbackTag;
      const draft = getDraft(ctx.messageId, ctx.ideaId);
      draft.tags = draft.tags.includes(tag) ? draft.tags.filter((t) => t !== tag) : [...draft.tags, tag];
      draft.error = '';
      renderSlot(ctx.slot, ctx.messageId, ctx.ideaId);
      return;
    }

    const actionBtn = event.target.closest('button[data-feedback-action]');
    if (!actionBtn) return;
    const ctx = findSlotForElement(actionBtn);
    if (!ctx) return;
    const key = feedbackKey(ctx.messageId, ctx.ideaId);
    const saved = records.get(key) || null;
    const draft = getDraft(ctx.messageId, ctx.ideaId);
    const action = actionBtn.dataset.feedbackAction;

    if (action === 'edit') {
      drafts.set(key, { ...emptyDraft(saved), editing: true, status: 'idle' });
      renderSlot(ctx.slot, ctx.messageId, ctx.ideaId);
      ctx.slot.querySelector('[data-feedback-comment]')?.focus();
      return;
    }

    if (action === 'cancel') {
      drafts.set(key, emptyDraft(saved));
      renderSlot(ctx.slot, ctx.messageId, ctx.ideaId);
      return;
    }

    const conversationId = getConversationId();
    if (!conversationId) return;

    if (action === 'save') {
      if (!hasMeaningfulInput(draft) || draft.saving) return;
      draft.saving = true;
      draft.error = '';
      renderSlot(ctx.slot, ctx.messageId, ctx.ideaId);
      try {
        const stored = await saveIdeaFeedback(conversationId, ctx.messageId, ctx.ideaId, {
          rating: draft.rating,
          tags: draft.tags,
          comment: draft.comment.trim() || null,
        });
        records.set(key, stored);
        drafts.set(key, { ...emptyDraft(stored), editing: false, status: 'saved' });
        onFeedbackChange(ctx.messageId, ctx.ideaId, stored);
      } catch (error) {
        draft.saving = false;
        draft.error = error.message || 'Could not save feedback. Please try again.';
      }
      renderSlot(ctx.slot, ctx.messageId, ctx.ideaId);
      return;
    }

    if (action === 'clear') {
      if (draft.saving) return;
      if (!saved) {
        drafts.set(key, emptyDraft(null));
        renderSlot(ctx.slot, ctx.messageId, ctx.ideaId);
        return;
      }
      draft.saving = true;
      draft.error = '';
      renderSlot(ctx.slot, ctx.messageId, ctx.ideaId);
      try {
        await deleteIdeaFeedback(conversationId, ctx.messageId, ctx.ideaId);
        records.delete(key);
        drafts.set(key, emptyDraft(null));
        onFeedbackChange(ctx.messageId, ctx.ideaId, null);
      } catch (error) {
        draft.saving = false;
        draft.error = error.message || 'Could not clear feedback. Please try again.';
      }
      renderSlot(ctx.slot, ctx.messageId, ctx.ideaId);
    }
  });

  container.addEventListener('input', (event) => {
    if (!event.target.matches('[data-feedback-comment]')) return;
    const ctx = findSlotForElement(event.target);
    if (!ctx) return;
    const draft = getDraft(ctx.messageId, ctx.ideaId);
    draft.comment = event.target.value;
    draft.error = '';
    const saveBtn = ctx.slot.querySelector('[data-feedback-action="save"]');
    if (saveBtn) saveBtn.disabled = !hasMeaningfulInput(draft) || draft.saving;
  });

  return {
    reset,
    loadConversationFeedback,
    getFeedback,
    hydrateHost,
    hydrateCards,
  };
}
