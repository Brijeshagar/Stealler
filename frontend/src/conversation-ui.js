import { escape } from './render.js';

export function dotsIcon(size = 15) {
  return `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><circle cx="12" cy="5" r="2"/><circle cx="12" cy="12" r="2"/><circle cx="12" cy="19" r="2"/></svg>`;
}

export function conversationMenuMarkup({ id, title, isOpen, busy = false, prefix = 'conv' }) {
  return `<div class="conv-menu-wrap" data-menu-scope="${escape(prefix)}">
    <button
      class="icon-button conv-menu-trigger"
      type="button"
      data-${escape(prefix)}-menu="${escape(id)}"
      aria-haspopup="menu"
      aria-expanded="${isOpen ? 'true' : 'false'}"
      aria-label="Conversation actions for ${escape(title)}"
      title="Rename or delete"
    >${dotsIcon(14)}</button>
    ${isOpen ? `<div class="conv-menu" role="menu" aria-label="Actions for ${escape(title)}">
      <button type="button" role="menuitem" data-${escape(prefix)}-action="rename" data-id="${escape(id)}">Rename</button>
      <button type="button" role="menuitem" class="conv-menu-danger" data-${escape(prefix)}-action="delete" data-id="${escape(id)}" ${busy ? 'aria-disabled="true"' : ''}>Delete</button>
    </div>` : ''}
  </div>`;
}

export function inlineRenameMarkup({ id, title, error = '', saving = false, prefix = 'conv' }) {
  return `<form class="inline-rename-form" data-${escape(prefix)}-rename-form="${escape(id)}">
    <input
      type="text"
      class="inline-rename-input"
      value="${escape(title)}"
      maxlength="200"
      aria-label="Rename conversation title"
      ${saving ? 'disabled' : ''}
    />
    <div class="inline-rename-actions">
      <button type="submit" class="inline-rename-save" ${saving ? 'disabled' : ''}>${saving ? 'Saving…' : 'Save'}</button>
      <button type="button" class="inline-rename-cancel" data-${escape(prefix)}-rename-cancel="${escape(id)}" ${saving ? 'disabled' : ''}>Cancel</button>
    </div>
    ${error ? `<p class="inline-rename-error" role="alert">${escape(error)}</p>` : ''}
  </form>`;
}

export function createConfirmDialog(root) {
  let resolver = null;
  let lastTrigger = null;

  function settle(confirmed) {
    const resolve = resolver;
    resolver = null;
    root.hidden = true;
    root.innerHTML = '';
    if (lastTrigger && typeof lastTrigger.focus === 'function' && lastTrigger.isConnected) {
      lastTrigger.focus();
    }
    lastTrigger = null;
    if (resolve) resolve(confirmed);
  }

  root.addEventListener('click', (event) => {
    const actionBtn = event.target.closest('[data-confirm-action]');
    if (!actionBtn) return;
    settle(actionBtn.dataset.confirmAction === 'confirm');
  });

  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && resolver) {
      event.preventDefault();
      settle(false);
    }
  });

  function confirm({
    title,
    message,
    confirmLabel = 'Delete conversation',
    cancelLabel = 'Cancel',
    triggerEl = null,
  }) {
    if (resolver) settle(false);
    lastTrigger = triggerEl || document.activeElement;
    root.hidden = false;
    root.innerHTML = `<button type="button" class="confirm-backdrop" aria-label="Close confirmation dialog" data-confirm-action="cancel"></button>
      <section class="confirm-dialog" role="dialog" aria-modal="true" aria-labelledby="confirm-dialog-title" aria-describedby="confirm-dialog-message">
        <span class="eyebrow">CONFIRM DELETION</span>
        <h2 id="confirm-dialog-title">${escape(title)}</h2>
        <p id="confirm-dialog-message">${escape(message)}</p>
        <div class="confirm-dialog-actions">
          <button type="button" class="secondary-button" data-confirm-action="cancel">${escape(cancelLabel)}</button>
          <button type="button" class="danger-button" data-confirm-action="confirm">${escape(confirmLabel)}</button>
        </div>
      </section>`;
    root.querySelector('[data-confirm-action="cancel"]')?.focus();
    return new Promise((resolve) => {
      resolver = resolve;
    });
  }

  return { confirm, isOpen: () => Boolean(resolver) };
}
