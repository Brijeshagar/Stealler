import { test, expect } from '@playwright/test';
import { answer, ranked, passage, ingestion } from './fixtures.js';

test.beforeEach(async ({ page }) => {
  await page.route('**/*', (route) => {
    if (new URL(route.request().url()).hostname !== '127.0.0.1') throw new Error('Browser tests must not contact external services.');
    return route.continue();
  });
  await page.route('**/api/v1/**', () => { throw new Error('API calls must have an explicit fake.'); });
  await page.route('**/api/v1/health', (route) => route.fulfill({ json: { status: 'ok' } }));
  await page.route('**/api/v1/answer', (route) => route.fulfill({ json: structuredClone(answer) }));
  await page.route('**/api/v1/ideas/rank', (route) => route.fulfill({ json: structuredClone(ranked) }));
  let conversationNumber = 0;
  await page.route('**/api/v1/conversations*', (route) => {
    const url = new URL(route.request().url());
    if (url.pathname === '/api/v1/conversations' && route.request().method() === 'POST') {
      const body = route.request().postDataJSON();
      return route.fulfill({ status: 201, json: {
        id: `conversation-${++conversationNumber}`, title: body.title || 'New conversation', mode: body.mode,
        created_at: '2026-11-20T10:00:00Z', updated_at: '2026-11-20T10:00:00Z', message_count: 0,
      } });
    }
    if (url.pathname === '/api/v1/conversations' && route.request().method() === 'GET') {
      return route.fulfill({ json: { items: [], page: 1, page_size: 20, total: 0, has_next: false } });
    }
    if (/\/api\/v1\/conversations\/[^/]+\/cancel$/.test(url.pathname) && route.request().method() === 'POST') {
      return route.fulfill({ json: { cancelled: true } });
    }
    throw new Error('Conversation calls must match a known local fake.');
  });
  await page.route('**/api/v1/conversations/*/cancel', (route) => {
    if (route.request().method() !== 'POST') throw new Error('Conversation cancellation must use POST.');
    return route.fulfill({ json: { cancelled: true } });
  });
});

async function ask(page, text = 'Can I register these domains?') {
  await page.getByRole('textbox', { name: 'Your question' }).fill(text);
  await page.getByRole('button', { name: 'Send question' }).click();
}

async function ideas(page) {
  await page.getByRole('button', { name: 'Idea Studio', exact: true }).click();
  await ask(page, 'Generate distinct example-domain ideas.');
  await expect(page.getByTestId('idea-card')).toHaveCount(3);
}

const vaultSource = { id: 'source-1', source_type: 'website', title: 'IANA Example Domains', original_url: 'https://www.iana.org/help/example-domains', status: 'completed', created_at: '2026-11-20T10:00:00Z', latest_version: 2, indexed_chunk_count: 3, last_error_code: null };
const vaultDetails = { ...vaultSource, canonical_url: 'https://www.iana.org/help/example-domains', updated_at: '2026-11-21T10:00:00Z', extracted_at: '2026-11-21T09:00:00Z', metadata: { language: 'en' }, document_count: 2 };
const vaultDocuments = { items: [
  { id: 'doc-2', version: 2, title: 'Example Domains', language: 'en', mime_type: 'text/html', extracted_at: '2026-11-21T09:00:00Z', created_at: '2026-11-21T09:00:00Z', is_active: true, metadata: {} },
  { id: 'doc-1', version: 1, title: 'Example Domains', language: 'en', mime_type: 'text/html', extracted_at: '2026-11-20T10:00:00Z', created_at: '2026-11-20T10:00:00Z', is_active: false, metadata: {} },
], page: 1, page_size: 20, total: 2, has_next: false };
const vaultChunkPage = { items: [{ chunk_id: 'chunk-1', source_id: 'source-1', document_id: 'doc-2', version: 2, start_offset: 0, end_offset: 42, text: 'Example domains are reserved for documentation.', locations: [{ start_offset: 0, end_offset: 42 }], timestamp_url: null }], page: 1, page_size: 10, total: 1, has_next: false };

async function setupVaultDetail(page) {
  await page.route('**/api/v1/sources?*', (route) => route.fulfill({ json: { items: [vaultSource], page: 1, page_size: 10, total: 1, has_next: false } }));
  await page.route('**/api/v1/sources/source-1/chunks?*', (route) => route.fulfill({ json: vaultChunkPage }));
  await page.route('**/api/v1/sources/source-1/documents/doc-2/preview?*', (route) => route.fulfill({ json: { source_id: 'source-1', document_id: 'doc-2', version: 2, offset: 0, total_characters: 78, text: 'Example domains are reserved for documentation.', has_more: true } }));
  await page.route('**/api/v1/sources/source-1/documents?*', (route) => route.fulfill({ json: vaultDocuments }));
  await page.route('**/api/v1/sources/source-1', (route) => route.fulfill({ json: vaultDetails }));
}

test('My Library navigation lists sources only when opened and Add Source ingests without asking AI', async ({ page }) => {
  let listCalls = 0;
  let aiCalls = 0;
  const items = [vaultSource];
  page.on('request', (request) => { if (/\/(answer|rank)$/.test(request.url())) aiCalls++; });
  await page.route('**/api/v1/sources?*', (route) => { listCalls++; return route.fulfill({ json: { items, page: 1, page_size: 10, total: items.length, has_next: false } }); });
  await page.route('**/api/v1/sources/webpage', (route) => {
    items.unshift({ ...vaultSource, id: 'source-new', title: 'Added Source', original_url: 'https://example.org/new' });
    return route.fulfill({ json: { ...ingestion, source_id: 'source-new', title: 'Added Source', canonical_url: 'https://example.org/new' } });
  });
  await page.goto('/');
  expect(listCalls).toBe(0);
  await page.getByRole('button', { name: 'My Library' }).click();
  await expect(page.getByRole('heading', { name: 'My Library.' })).toBeVisible();
  await expect(page.getByText('IANA Example Domains', { exact: true })).toBeVisible();
  await expect(page.getByText('https://www.iana.org/help/example-domains')).toBeVisible();
  expect(listCalls).toBe(1);

  await page.getByRole('button', { name: '+ Add Source' }).click();
  await page.locator('#vault-add-url').fill('https://example.org/new');
  await page.getByRole('button', { name: 'Save to Library' }).click();
  await expect(page.locator('.vault-notice')).toContainText('Added to My Library: Added Source');
  await expect(page.getByText('Added Source', { exact: true })).toBeVisible();
  expect(aiCalls).toBe(0);
});

test('Vault search, type and status filters, sorting, and pagination use API query parameters', async ({ page }) => {
  const requests = [];
  await page.route('**/api/v1/sources?*', (route) => {
    requests.push(new URL(route.request().url()));
    const url = new URL(route.request().url());
    const pageNumber = Number(url.searchParams.get('page'));
    return route.fulfill({ json: { items: [vaultSource], page: pageNumber, page_size: 10, total: 11, has_next: pageNumber === 1 } });
  });
  await page.goto('/');
  await page.getByRole('button', { name: 'My Library' }).click();
  await page.getByRole('searchbox', { name: 'Search sources' }).fill('IANA');
  await page.getByRole('button', { name: 'Search', exact: true }).click();
  await page.locator('#vault-type').selectOption('website');
  await page.locator('#vault-status').selectOption('completed');
  await page.locator('#vault-sort').selectOption('title:asc');
  await page.getByRole('button', { name: 'Next' }).click();
  expect(requests.at(-1).searchParams.get('search')).toBe('IANA');
  expect(requests.at(-1).searchParams.get('source_type')).toBe('website');
  expect(requests.at(-1).searchParams.get('status')).toBe('completed');
  expect(requests.at(-1).searchParams.get('sort_by')).toBe('title');
  expect(requests.at(-1).searchParams.get('page')).toBe('2');
});

test('Vault detail loads bounded content, versions, chunks, and exact provenance on demand', async ({ page }) => {
  await setupVaultDetail(page);
  let contentCalls = 0;
  page.on('request', (request) => { if (/\/preview\?|\/chunks\?/.test(request.url())) contentCalls++; });
  await page.goto('/');
  expect(contentCalls).toBe(0);
  await page.getByRole('button', { name: 'My Library' }).click();
  await page.getByRole('button', { name: 'Inspect' }).click();
  await expect(page.getByRole('heading', { name: 'IANA Example Domains' })).toBeVisible();
  await expect(page.locator('.vault-preview')).toContainText('Example domains are reserved');
  await expect(page.locator('.vault-chunk')).toContainText('Example domains are reserved for documentation.');
  await expect(page.locator('.vault-versions')).toContainText('Version 1');
  await expect(page.getByRole('link', { name: vaultSource.original_url })).toHaveAttribute('rel', 'noopener noreferrer');
  expect(contentCalls).toBe(2);
});

test('Vault deletion requires confirmation and reports a completed deletion', async ({ page }) => {
  await setupVaultDetail(page);
  let deleted = false;
  await page.route('**/api/v1/sources/source-1', (route) => {
    if (route.request().method() === 'DELETE') { deleted = true; return route.fulfill({ json: { source_id: 'source-1', deleted: true, index_ready: true, index_error: null } }); }
    return route.fulfill({ json: vaultDetails });
  });
  await page.route('**/api/v1/sources?*', (route) => route.fulfill({ json: { items: deleted ? [] : [vaultSource], page: 1, page_size: 10, total: deleted ? 0 : 1, has_next: false } }));
  await page.goto('/');
  await page.getByRole('button', { name: 'My Library' }).click();
  await page.getByRole('button', { name: 'Inspect' }).click();
  let confirmed = false;
  page.once('dialog', async (dialog) => { expect(dialog.message()).toContain('Delete'); confirmed = true; await dialog.accept(); });
  await page.getByRole('button', { name: 'Delete source' }).click();
  await expect(page.getByRole('heading', { name: 'Your library is ready for sources' })).toBeVisible();
  expect(confirmed).toBe(true);
  expect(deleted).toBe(true);
});

test('Vault shows empty and safe error states', async ({ page }) => {
  await page.route('**/api/v1/sources?*', (route) => route.fulfill({ json: { items: [], page: 1, page_size: 10, total: 0, has_next: false } }));
  await page.goto('/');
  await page.getByRole('button', { name: 'My Library' }).click();
  await expect(page.getByRole('heading', { name: 'Your library is ready for sources' })).toBeVisible();
  await page.route('**/api/v1/sources?*', (route) => route.fulfill({ status: 503, json: { detail: 'private traceback should not appear' } }));
  await page.getByRole('button', { name: 'Search', exact: true }).click();
  await expect(page.getByRole('alert')).toContainText('Vault request could not be completed');
  await expect(page.locator('body')).not.toContainText('private traceback');
});

test('Vault loads source details, versions, preview, and chunks sequentially on a single-operation backend', async ({ page }) => {
  let inFlight = 0;
  let maxConcurrent = 0;
  const order = [];
  const serialize = async (label, route, payload) => {
    inFlight += 1;
    maxConcurrent = Math.max(maxConcurrent, inFlight);
    if (inFlight > 1) {
      inFlight -= 1;
      return route.fulfill({ status: 503, json: { code: 'runtime_busy', message: 'Busy' } });
    }
    order.push(label);
    await new Promise((resolve) => setTimeout(resolve, 15));
    inFlight -= 1;
    return route.fulfill({ json: payload });
  };
  await page.route('**/api/v1/sources?*', (route) => serialize('list', route, { items: [vaultSource], page: 1, page_size: 10, total: 1, has_next: false }));
  await page.route('**/api/v1/sources/source-1', (route) => serialize('source', route, vaultDetails));
  await page.route('**/api/v1/sources/source-1/documents?*', (route) => serialize('documents', route, vaultDocuments));
  await page.route('**/api/v1/sources/source-1/documents/*/preview?*', (route) => {
    const docId = route.request().url().split('/documents/')[1].split('/')[0];
    return serialize(`preview:${docId}`, route, { source_id: 'source-1', document_id: docId, version: docId === 'doc-2' ? 2 : 1, offset: 0, total_characters: 47, text: `Text for ${docId}`, has_more: false });
  });
  await page.route('**/api/v1/sources/source-1/chunks?*', (route) => {
    const docId = new URL(route.request().url()).searchParams.get('document_id');
    return serialize(`chunks:${docId}`, route, vaultChunkPage);
  });

  await page.goto('/');
  await page.getByRole('button', { name: 'My Library' }).click();
  await page.getByRole('button', { name: 'Inspect' }).click();
  await expect(page.locator('.vault-preview')).toHaveText('Text for doc-2');
  await expect(page.locator('.vault-chunk')).toHaveCount(1);
  expect(maxConcurrent).toBe(1);
  expect(order).toEqual(['list', 'source', 'documents', 'preview:doc-2', 'chunks:doc-2']);

  await page.locator('#vault-version').selectOption('doc-1');
  await expect(page.locator('.vault-preview')).toHaveText('Text for doc-1');
  expect(maxConcurrent).toBe(1);
  expect(order).toEqual(['list', 'source', 'documents', 'preview:doc-2', 'chunks:doc-2', 'preview:doc-1', 'chunks:doc-1']);
});

test('Rapid Vault source switching ignores stale responses and preserves selected source', async ({ page }) => {
  const source2 = { ...vaultSource, id: 'source-2', title: 'Second Source', original_url: 'https://example.org/second' };
  const details2 = { ...vaultDetails, ...source2, document_count: 1 };
  const docs2 = { items: [{ ...vaultDocuments.items[0], id: 'doc-s2', title: 'Second Source' }], page: 1, page_size: 20, total: 1, has_next: false };
  const chunks2 = { items: [{ ...vaultChunkPage.items[0], chunk_id: 'chunk-s2', source_id: 'source-2', document_id: 'doc-s2', text: 'Second chunk text' }], page: 1, page_size: 10, total: 1, has_next: false };

  let releaseSource1;
  let source1Followups = 0;
  await page.route('**/api/v1/sources?*', (route) => route.fulfill({ json: { items: [vaultSource, source2], page: 1, page_size: 10, total: 2, has_next: false } }));
  await page.route('**/api/v1/sources/source-1', (route) => new Promise((resolve) => {
    releaseSource1 = () => resolve(route.fulfill({ json: vaultDetails }));
  }));
  await page.route('**/api/v1/sources/source-1/**', (route) => { source1Followups++; return route.fulfill({ json: {} }); });
  await page.route('**/api/v1/sources/source-2', (route) => route.fulfill({ json: details2 }));
  await page.route('**/api/v1/sources/source-2/documents?*', (route) => route.fulfill({ json: docs2 }));
  await page.route('**/api/v1/sources/source-2/documents/doc-s2/preview?*', (route) => route.fulfill({ json: { source_id: 'source-2', document_id: 'doc-s2', version: 2, offset: 0, total_characters: 19, text: 'Second preview text', has_more: false } }));
  await page.route('**/api/v1/sources/source-2/chunks?*', (route) => route.fulfill({ json: chunks2 }));

  await page.goto('/');
  await page.getByRole('button', { name: 'My Library' }).click();
  await page.locator('button.source-open[data-source-id="source-1"]').click();
  await page.locator('button[data-vault-action="back"]').click();
  await page.locator('button.source-open[data-source-id="source-2"]').click();
  await expect(page.locator('.vault-detail h2')).toHaveText('Second Source');
  await expect(page.locator('.vault-preview')).toHaveText('Second preview text');
  await expect(page.locator('.vault-chunk')).toContainText('Second chunk text');

  releaseSource1();
  await page.waitForTimeout(50);
  await expect(page.locator('.vault-detail h2')).toHaveText('Second Source');
  await expect(page.locator('.vault-preview')).toHaveText('Second preview text');
  expect(source1Followups).toBe(0);
});

test('Conversation History has a truthful empty state and a safe loading failure state', async ({ page }) => {
  await page.goto('/');
  await page.getByRole('button', { name: 'Conversation History' }).click();
  await expect(page.getByRole('heading', { name: 'No saved conversations yet' })).toBeVisible();
  await page.locator('.history-drawer > header button').click();
  await page.route('**/api/v1/conversations?page=*', (route) => route.fulfill({ status: 503, json: { detail: 'private traceback' } }));
  await page.getByRole('button', { name: 'Conversation History' }).click();
  await expect(page.getByRole('alert')).toContainText('The conversation request could not be completed');
  await expect(page.locator('body')).not.toContainText('private traceback');
});

test('Conversation History creates separate Ideas sessions, renames, and safely deletes', async ({ page }) => {
  const item = { id: 'conversation-1', title: 'Old title', mode: 'chat', created_at: '2026-11-20T10:00:00Z', updated_at: '2026-11-20T10:00:00Z', message_count: 2 };
  let deleted = false;
  await page.route('**/api/v1/conversations?page=*', (route) => route.fulfill({ json: {
    items: deleted ? [] : [{ ...item, title: renamed ? 'New title' : item.title }], page: 1, page_size: 20,
    total: deleted ? 0 : 1, has_next: false,
  } }));
  let renamed = false;
  let patchBody;
  await page.route('**/api/v1/conversations/conversation-1', (route) => {
    if (route.request().method() === 'PATCH') { renamed = true; patchBody = route.request().postDataJSON(); return route.fulfill({ json: { ...item, title: patchBody.title } }); }
    if (route.request().method() === 'DELETE') { deleted = true; return route.fulfill({ status: 204, body: '' }); }
    throw new Error('Unexpected conversation request.');
  });
  await page.goto('/');
  await page.getByRole('button', { name: 'Conversation History' }).click();
  await page.locator('.history-drawer [data-history-menu="conversation-1"]').click();
  await page.locator('.history-drawer [data-history-action="rename"][data-id="conversation-1"]').click();
  const renameInput = page.locator('.history-drawer .inline-rename-input');
  await renameInput.fill('New title');
  await renameInput.press('Enter');
  await expect(page.locator('.history-drawer .history-open strong')).toHaveText('New title');
  expect(patchBody).toEqual({ title: 'New title' });

  await page.locator('.history-drawer [data-history-menu="conversation-1"]').click();
  await page.locator('.history-drawer [data-history-action="delete"][data-id="conversation-1"]').click();
  await expect(page.locator('.confirm-dialog')).toBeVisible();
  await page.locator('[data-confirm-action="confirm"]').click();
  await expect(page.getByRole('heading', { name: 'No saved conversations yet' })).toBeVisible();
  expect(deleted).toBe(true);
});

test('New Idea Studio conversation starts in a distinct mode', async ({ page }) => {
  await page.goto('/');
  await page.getByRole('button', { name: 'Conversation History' }).click();
  await page.getByRole('button', { name: 'New Idea Studio' }).click();
  await expect(page.getByRole('button', { name: 'Idea Studio', exact: true })).toHaveAttribute('aria-pressed', 'true');
  await expect(page.locator('#mode-label')).toHaveText('IDEA STUDIO');
  await expect(page.locator('.turn')).toHaveCount(0);
});

test('workspace loads with truthful panels, collapsible sidebar, hidden ranking in Chat, and readiness', async ({ page }) => {
  await page.goto('/');
  await expect(page).toHaveTitle('STEALLER · Personal AI Workspace');
  await expect(page.getByText('Personal AI Workspace', { exact: true })).toBeVisible();
  await expect(page.getByText('Ready to use', { exact: true })).toBeVisible();
  await expect(page.locator('#ranking-section')).toBeHidden();
  await expect(page.locator('#sources-panel')).toBeHidden();
  await page.locator('#toggle-sources').click();
  await expect(page.getByRole('heading', { name: 'Sources used' })).toBeVisible();
  await expect(page.getByText('Your sources, in focus.')).toBeVisible();
  await page.locator('#sidebar-toggle').click();
  await expect(page.locator('.app-shell')).toHaveAttribute('data-sidebar-collapsed', 'true');
  await page.getByRole('button', { name: 'Idea Studio', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Idea ranking' })).toBeVisible();
  await expect(page.getByTestId('idea-card')).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Send question' })).toBeDisabled();
  await page.screenshot({ path: 'test-results/workspace-empty.png', fullPage: true });
});

test('Enter sends the actual answer request contract and renders formatted answer', async ({ page }) => {
  await page.goto('/');
  await page.getByRole('textbox').fill('Can I register these domains?');
  const request = page.waitForRequest('**/api/v1/answer');
  await page.getByRole('textbox').press('Enter');
  expect((await request).postDataJSON()).toMatchObject({ text: 'Can I register these domains?', conversation_id: 'conversation-1', original_message: 'Can I register these domains?' });
  await expect(page.locator('.message-copy strong')).toHaveText('reserved for documentation');
  await expect(page.locator('.message-copy li')).toHaveText(['Not for registration', 'Not for transfer']);
  await expect(page.getByRole('textbox')).toHaveValue('');
  await expect(page.getByText('factual claims stay grounded in stored sources.', { exact: false })).toBeVisible();
});

test('Shift+Enter adds a newline without submitting', async ({ page }) => {
  let requests = 0;
  page.on('request', (request) => { if (request.url().endsWith('/answer')) requests++; });
  await page.goto('/');
  const input = page.getByRole('textbox');
  await input.fill('First line');
  await input.press('Shift+Enter');
  await input.pressSequentially('Second line');
  await expect(input).toHaveValue('First line\nSecond line');
  expect(requests).toBe(0);
});

test('empty input is handled without an API request', async ({ page }) => {
  let requests = 0;
  page.on('request', (request) => { if (request.method() === 'POST') requests++; });
  await page.goto('/');
  await page.getByRole('textbox').fill('   ');
  await expect(page.getByRole('button', { name: 'Send question' })).toBeDisabled();
  await page.getByRole('textbox').press('Enter');
  await expect(page.getByRole('alert')).toContainText('Write a question');
  expect(requests).toBe(0);
});

test('IME confirmation does not submit a partial question', async ({ page }) => {
  await page.goto('/');
  await page.getByRole('textbox').fill('日本語');
  await page.getByRole('textbox').dispatchEvent('keydown', { key: 'Enter', isComposing: true });
  await expect(page.getByRole('textbox')).toHaveValue('日本語');
  await expect(page.locator('.turn')).toHaveCount(0);
});

test('citations open exact evidence, timestamps, and provenance', async ({ page }) => {
  await page.goto('/');
  await ask(page);
  await page.getByRole('button', { name: 'Inspect evidence E1' }).click();
  const source = page.locator('[data-evidence="E1"]');
  await expect(source.locator('blockquote')).toHaveText(answer.sources[0].quote);
  await source.getByText('Provenance & locations').click();
  await expect(source.getByRole('link', { name: 'Watch at 1:02' })).toHaveAttribute('href', /&t=62s$/);
  await expect(source.getByText('Time: 62.5–70.25 s')).toBeVisible();
  await expect(source.locator('code').filter({ hasText: 'document-1' })).toBeVisible();
  await expect(source.getByRole('link').first()).toHaveAttribute('rel', 'noopener noreferrer');
});

test('retrieved text remains exact including whitespace and headings', async ({ page }) => {
  await page.goto('/');
  await ask(page);
  await page.locator('#toggle-sources').click();
  const source = page.locator('[data-section="retrieved"] .source-card');
  await source.locator('summary').first().click();
  expect(await source.locator('blockquote').textContent()).toBe(passage);
});

test('multiple inline citations render individually clickable and auto-open Sources used', async ({ page }) => {
  const multi = structuredClone(answer);
  multi.answer = 'Both documentation and reservation rules apply. [E1, E2]';
  multi.sources = [
    answer.sources[0],
    { ...answer.sources[0], evidence_id: 'E2', quote: 'They are not available for registration or transfer.' },
  ];
  await page.route('**/api/v1/answer', (route) => route.fulfill({ json: multi }));
  await page.goto('/');
  await ask(page);
  await expect(page.locator('#sources-panel')).toBeHidden();
  await expect(page.getByRole('button', { name: 'Inspect evidence E1' })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Inspect evidence E2' })).toBeVisible();
  await page.getByRole('button', { name: 'Inspect evidence E2' }).click();
  await expect(page.locator('#sources-panel')).toBeVisible();
  await expect(page.locator('[data-evidence="E2"] blockquote')).toHaveText('They are not available for registration or transfer.');
});

test('inspecting a citation preserves open answer details and moves focus to evidence', async ({ page }) => {
  await page.goto('/');
  await ask(page);
  await page.getByText('Limits & uncertainty', { exact: true }).click();
  await page.getByRole('button', { name: 'Inspect evidence E1' }).click();
  await expect(page.locator('.uncertainty')).toHaveAttribute('open', '');
  await expect(page.locator('[data-evidence="E1"] > summary')).toBeFocused();
  await expect(page.locator('.message-copy')).toBeVisible();
});

test('Ideas calls ranking and displays multiple cards and backend scores, preserving ties', async ({ page }) => {
  await page.goto('/');
  const request = page.waitForRequest('**/api/v1/ideas/rank');
  await ideas(page);
  expect((await request).postDataJSON()).toMatchObject({ text: 'Generate distinct example-domain ideas.', conversation_id: 'conversation-1', original_message: 'Generate distinct example-domain ideas.' });
  await expect(page.locator('.rank-badge')).toHaveText(['#1', '#2', '#2']);
  await expect(page.locator('.aggregate strong')).toHaveText(['4.33', '4.00', '4.00']);
  const card = page.getByTestId('idea-card').first();
  await expect(card.getByRole('meter', { name: /Originality/ })).toHaveAttribute('value', '4');
  await expect(card.getByRole('meter', { name: /Ease of implementation/ })).toHaveAttribute('value', '5');
  await expect(card.getByRole('meter', { name: /Potential impact/ })).toHaveAttribute('value', '4');
  await card.getByText('Ranking calculation', { exact: true }).click();
  await expect(card.getByText('Returned aggregate: 4.333333333333 / 5')).toBeVisible();
  await expect(card.getByText('Originality: 4 × 0.3333333333333333', { exact: false })).toBeVisible();
});

test('does not sort or recalculate backend-supplied rank and aggregate', async ({ page }) => {
  const data = structuredClone(ranked);
  data.ranked_ideas[0].aggregate_score = 3.17;
  data.ranked_ideas[0].rank = 4;
  await page.route('**/api/v1/ideas/rank', (route) => route.fulfill({ json: data }));
  await page.goto('/');
  await ideas(page);
  await expect(page.locator('.aggregate strong').first()).toHaveText('3.17');
  await expect(page.locator('.rank-badge').first()).toHaveText('#4');
  await expect(page.getByTestId('idea-card').first().getByRole('heading')).toHaveText('Documentation linter');
});

test('evaluation explanations, rationale, and backend trade-offs render', async ({ page }) => {
  await page.goto('/');
  await ideas(page);
  await page.locator('#toggle-sources').click();
  await page.locator('[data-section="why"] > summary').click();
  await expect(page.locator('[data-section="why"]')).toContainText(ranked.ranked_ideas[0].idea.rationale);
  await page.locator('[data-section="evaluation"] > summary').click();
  await expect(page.locator('[data-section="evaluation"]')).toContainText(ranked.ranked_ideas[0].novelty.explanation);
  await page.locator('[data-section="tradeoffs"] > summary').click();
  await expect(page.locator('[data-section="tradeoffs"]')).toContainText(ranked.tradeoffs[0].explanation);
  await page.getByTestId('idea-card').first().getByText('Rationale & evaluation', { exact: true }).click();
  await expect(page.getByTestId('idea-card').first()).toContainText(ranked.ranked_ideas[0].feasibility.explanation);
  await page.screenshot({ path: 'test-results/workspace-ranked.png', fullPage: true });
});

test('empty trade-offs uses the requested honest fallback', async ({ page }) => {
  await page.route('**/api/v1/ideas/rank', (route) => route.fulfill({ json: { ...ranked, tradeoffs: [] } }));
  await page.goto('/');
  await ideas(page);
  await page.locator('#toggle-sources').click();
  await page.locator('[data-section="tradeoffs"] > summary').click();
  await expect(page.getByText('No significant score-based trade-off identified.')).toBeVisible();
});

test('loading is honest, prevents duplicate sends, and can stop waiting', async ({ page }) => {
  let requests = 0;
  await page.route('**/api/v1/answer', () => { requests++; });
  await page.goto('/');
  await ask(page);
  await expect(page.getByText('Preparing your grounded answer…')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Send question' })).toBeDisabled();
  await page.getByRole('textbox').fill('Another request');
  await page.getByRole('textbox').press('Enter');
  expect(requests).toBe(1);
  await page.getByRole('button', { name: 'Stop waiting' }).click();
  await expect(page.getByRole('alert')).toContainText('Stopped waiting');
  await expect(page.getByRole('button', { name: 'Send question' })).toBeEnabled();
});

test('switching mode while waiting cannot relabel the submitted response', async ({ page }) => {
  let finish;
  const gate = new Promise((resolve) => { finish = resolve; });
  await page.route('**/api/v1/answer', async (route) => { await gate; await route.fulfill({ json: answer }); });
  await page.goto('/');
  await ask(page);
  await page.getByRole('button', { name: 'Idea Studio', exact: true }).click();
  finish();
  await expect(page.locator('.message-copy')).toContainText('reserved for documentation');
  await expect(page.getByTestId('idea-card')).toHaveCount(0);
});

test('same-mode messages retain their context while mode changes start a separate conversation', async ({ page }) => {
  await page.goto('/');
  await ask(page, 'First question');
  await expect(page.locator('.message-copy')).toBeVisible();
  await ask(page, 'A follow-up question');
  await page.getByRole('button', { name: /Inspect sources/ }).first().click();
  await expect(page.locator('#selected-label')).toHaveText('For: First question');
  await expect(page.locator('.turn')).toHaveCount(2);
  await page.getByRole('button', { name: 'Idea Studio', exact: true }).click();
  await ask(page, 'Generate separate ideas');
  await expect(page.getByTestId('idea-card')).toHaveCount(3);
  await expect(page.locator('.turn')).toHaveCount(1);
});

for (const mode of ['chat', 'ideas']) {
  test(`${mode} insufficient evidence is explicit, with no fabricated result`, async ({ page }) => {
    const result = mode === 'chat' ? { ...answer, answer: 'No relevant stored evidence was retrieved.' } : { ...ranked, ranked_ideas: [], tradeoffs: [], limitation: 'No relevant stored evidence was retrieved.' };
    Object.assign(result, { status: 'insufficient_evidence', sources: [], retrieved_context: [] });
    await page.route(mode === 'chat' ? '**/api/v1/answer' : '**/api/v1/ideas/rank', (route) => route.fulfill({ json: result }));
    await page.goto('/');
    if (mode === 'ideas') await page.getByRole('button', { name: 'Idea Studio', exact: true }).click();
    await ask(page);
    await expect(page.locator('.notice-label')).toHaveText('Insufficient evidence');
    await expect(page.getByTestId('idea-card')).toHaveCount(0);
    await page.locator('#toggle-sources').click();
    await expect(page.locator('[data-section="retrieved"]')).toContainText('No relevant sections');
  });
}

for (const status of [422, 500, 503]) {
  test(`HTTP ${status} is readable and never exposes raw error details`, async ({ page }) => {
    await page.route('**/api/v1/answer', (route) => route.fulfill({ status, json: { detail: 'Traceback: private database path secret.db' } }));
    await page.goto('/');
    await ask(page);
    await expect(page.locator('.error-message')).toBeVisible();
    await expect(page.locator('body')).not.toContainText('Traceback');
    await expect(page.locator('body')).not.toContainText('secret.db');
    await page.getByRole('button', { name: 'Edit & try again' }).click();
    await expect(page.getByRole('textbox')).toHaveValue('Can I register these domains?');
  });
}

test('provider failure retains returned context and a safe explanation', async ({ page }) => {
  await page.route('**/api/v1/answer', (route) => route.fulfill({ status: 503, json: { ...answer, success: false, status: 'failed', error_code: 'llm_unavailable' } }));
  await page.goto('/');
  await ask(page);
  await expect(page.locator('.error-message')).toContainText('Check that Ollama is running');
  await expect(page.locator('[data-section="retrieved"] .source-card')).toHaveCount(1);
});

test('malformed ranking response is contained: {}', async ({ page }) => {
  await page.route('**/api/v1/ideas/rank', (route) => route.fulfill({ json: {} }));
  await page.goto('/');
  await page.getByRole('button', { name: 'Idea Studio', exact: true }).click();
  await ask(page);
  await expect(page.locator('.error-message')).toContainText('unexpected response format');
  await expect(page.getByTestId('idea-card')).toHaveCount(0);
});

for (const data of [{ ...ranked, ranked_ideas: [{ rank: 1 }] }, { ...ranked, sources: null }]) {
  test(`malformed ranking response is contained: ${JSON.stringify(data).slice(0, 65)}`, async ({ page }) => {
    await page.route('**/api/v1/ideas/rank', (route) => route.fulfill({ json: data }));
    await page.goto('/');
    await page.getByRole('button', { name: 'Idea Studio', exact: true }).click();
    await ask(page);
    await expect(page.locator('.error-message')).toContainText('unexpected response format');
    await expect(page.getByTestId('idea-card')).toHaveCount(0);
  });
}

test('non-JSON success is reported as unreadable', async ({ page }) => {
  await page.route('**/api/v1/answer', (route) => route.fulfill({ contentType: 'text/html', body: '<h1>Proxy error</h1>' }));
  await page.goto('/');
  await ask(page);
  await expect(page.locator('.error-message')).toContainText('unreadable response');
});

test('backend unavailable and connection failure recover after retry', async ({ page }) => {
  await page.route('**/api/v1/health', (route) => route.abort('connectionrefused'));
  await page.route('**/api/v1/answer', (route) => route.abort('connectionrefused'));
  await page.goto('/');
  await expect(page.getByText('Backend unavailable', { exact: true })).toBeVisible();
  await ask(page);
  await expect(page.locator('.error-message')).toContainText('Cannot reach the local backend');
  await expect(page.getByRole('button', { name: 'Check backend availability' })).toBeEnabled();
  await page.route('**/api/v1/health', (route) => route.fulfill({ json: { status: 'ok' } }));
  await page.getByRole('button', { name: 'Check backend availability' }).click();
  await expect(page.getByText('Ready to use', { exact: true })).toBeVisible();
});

test('request timeout is a readable error', async ({ page }) => {
  await page.clock.install();
  await page.route('**/api/v1/answer', () => {});
  await page.goto('/');
  await ask(page);
  await expect(page.getByText('Preparing your grounded answer…')).toBeVisible();
  await page.clock.fastForward(600001);
  await expect(page.locator('.error-message')).toContainText('timed out');
});

test('untrusted HTML and unsafe URLs never become executable DOM', async ({ page }) => {
  const malicious = structuredClone(answer);
  malicious.answer = '<img src=x onerror="window.pwned=true"> **Safe text** [E1]';
  malicious.sources[0].original_url = 'javascript:window.pwned=true';
  malicious.sources[0].timestamp_url = 'data:text/html,<script>window.pwned=true</script>';
  malicious.sources[0].quote = '<script>window.pwned=true</script>';
  await page.route('**/api/v1/answer', (route) => route.fulfill({ json: malicious }));
  await page.goto('/');
  await ask(page);
  await page.getByRole('button', { name: 'Inspect evidence E1' }).click();
  await expect(page.locator('.message-copy')).toContainText('<img src=x');
  await expect(page.locator('.message-copy img')).toHaveCount(0);
  await expect(page.locator('a[href^="javascript:"], a[href^="data:"]')).toHaveCount(0);
  expect(await page.evaluate(() => window.pwned)).toBeUndefined();
});

test('new session clears the view and a persisted conversation can be resumed after refresh', async ({ page }) => {
  await page.goto('/');
  await ask(page);
  await expect(page.locator('.message-copy')).toBeVisible();
  page.once('dialog', (dialog) => dialog.accept());
  await page.getByRole('button', { name: 'New session' }).click();
  await expect(page.locator('.turn')).toHaveCount(0);
  await page.locator('#toggle-sources').click();
  await expect(page.getByText('Your sources, in focus.')).toBeVisible();
  await page.locator('#toggle-sources').click();
  expect(await page.evaluate(() => localStorage.length)).toBe(0);
  await ask(page);
  await expect(page.locator('.turn')).toHaveCount(1);
  await page.reload();
  await expect(page.locator('.turn')).toHaveCount(0);
  const saved = { id: 'conversation-2', title: 'Can I register these domains?', mode: 'chat', created_at: '2026-11-20T10:00:00Z', updated_at: '2026-11-20T10:00:00Z', message_count: 2 };
  await page.route('**/api/v1/conversations?page=*', (route) => route.fulfill({ json: { items: [saved], page: 1, page_size: 20, total: 1, has_next: false } }));
  await page.route('**/api/v1/conversations/conversation-2?*', (route) => route.fulfill({ json: {
    ...saved, messages: [
      { id: 'message-1', conversation_id: saved.id, role: 'user', content: 'Can I register these domains?', created_at: saved.created_at, completion_status: 'completed', result: null, source_refs: null },
      { id: 'message-2', conversation_id: saved.id, role: 'assistant', content: answer.answer, created_at: saved.updated_at, completion_status: 'completed', result: structuredClone(answer), source_refs: structuredClone(answer.sources) },
    ], message_page: 1, message_page_size: 100, total_messages: 2, has_older_messages: false,
  } }));
  await page.getByRole('button', { name: 'Conversation History' }).click();
  await page.locator('.history-open').click();
  await expect(page.locator('.message-copy')).toBeVisible();
  await expect(page.locator('#selected-label')).toHaveText('For: Can I register these domains?');
  await page.getByRole('button', { name: 'Inspect evidence E1' }).click();
  await expect(page.locator('[data-evidence="E1"] blockquote')).toHaveText(answer.sources[0].quote);
});

test('resuming a saved Idea Studio conversation auto-selects the latest ranked result', async ({ page }) => {
  const saved = { id: 'conversation-ideas', title: 'Ranked ideas', mode: 'ideas', created_at: '2026-11-20T10:00:00Z', updated_at: '2026-11-20T10:00:00Z', message_count: 2 };
  await page.route('**/api/v1/conversations?page=*', (route) => route.fulfill({ json: { items: [saved], page: 1, page_size: 20, total: 1, has_next: false } }));
  await page.route('**/api/v1/conversations/conversation-ideas?*', (route) => route.fulfill({ json: {
    ...saved, messages: [
      { id: 'm1', conversation_id: saved.id, role: 'user', content: 'Generate ideas', created_at: saved.created_at, completion_status: 'completed', result: null, source_refs: null },
      { id: 'm2', conversation_id: saved.id, role: 'assistant', content: '3 ideas', created_at: saved.updated_at, completion_status: 'completed', result: structuredClone(ranked), source_refs: structuredClone(ranked.sources) },
    ], message_page: 1, message_page_size: 100, total_messages: 2, has_older_messages: false,
  } }));
  await page.goto('/');
  await page.getByRole('button', { name: 'Conversation History' }).click();
  await page.locator('.history-open').click();
  await expect(page.getByTestId('idea-card')).toHaveCount(3);
  await expect(page.locator('#selected-label')).toHaveText('For: Generate ideas');
});

test('phone viewport stacks panels and toggles mobile navigation without horizontal overflow', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/');
  await page.locator('#mobile-menu').click();
  await ideas(page);
  await page.locator('#toggle-sources').click();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  const chat = await page.locator('.chat-panel').boundingBox();
  const context = await page.locator('.context-panel').boundingBox();
  expect(context.y).toBeGreaterThan(chat.y + chat.height);
  await page.screenshot({ path: 'test-results/workspace-mobile.png', fullPage: true });
});

test('local proxy rejects foreign origins, hosts, and non-API destinations', async ({ request }) => {
  expect((await request.get('/', { headers: { Host: 'evil.example' } })).status()).toBe(403);
  expect((await request.post('/api/v1/answer', { headers: { Origin: 'https://evil.example' }, data: { text: 'test' } })).status()).toBe(403);
  expect((await request.get('/api/v1/sources', { headers: { Origin: 'https://evil.example' } })).status()).toBe(403);
  expect((await request.get('/api/v1/conversations', { headers: { Origin: 'https://evil.example' } })).status()).toBe(403);
  expect((await request.get('/api/chat')).status()).toBe(404);
  expect((await request.get('/api/v1/answer')).status()).toBe(404);
  expect((await request.get('/api/v1/sources/webpage')).status()).toBe(404);
  expect((await request.get('/api/v1/sources/youtube')).status()).toBe(404);
  expect((await request.get('/api/v1/sources/webpage/documents')).status()).toBe(404);
  expect((await request.get('/api/v1/sources/youtube/chunks?page=1')).status()).toBe(404);
  expect((await request.post('/api/v1/sources')).status()).toBe(404);
  expect((await request.get('/api/v1/conversations/conversation-1/cancel')).status()).toBe(404);
  expect((await request.post('/api/v1/sources/youtube', { headers: { Origin: 'https://evil.example' }, data: { url: 'https://youtu.be/abcdefghijk' } })).status()).toBe(403);
});

for (const [label, url, kind] of [
  ['webpage', 'https://example.com/article', 'webpage'],
  ['YouTube watch', 'https://www.youtube.com/watch?v=abcdefghijk', 'youtube'],
  ['YouTube short link', 'https://youtu.be/abcdefghijk?t=45', 'youtube'],
  ['YouTube Shorts', 'https://www.youtube.com/shorts/abcdefghijk', 'youtube'],
]) {
  test(`${label} + question ingests first and keeps the question without raw URLs`, async ({ page }) => {
    const requests = [];
    let finishIngestion;
    await page.route(`**/api/v1/sources/${kind}`, async (route) => {
      requests.push(['ingest', route.request().postDataJSON()]);
      await new Promise((resolve) => { finishIngestion = resolve; });
      await route.fulfill({ json: { ...ingestion, original_url: url } });
    });
    await page.route('**/api/v1/answer', (route) => {
      requests.push(['answer', route.request().postDataJSON()]);
      return route.fulfill({ json: answer });
    });
    await page.goto('/');
    const question = 'Summarize this and tell me its three main arguments:';
    await ask(page, `${question} ${url}`);
    await expect(page.getByText('Ingesting source 1 of 1…')).toBeVisible();
    await expect.poll(() => requests.length).toBe(1);
    expect(requests[0]).toEqual(['ingest', { url }]);
    await expect(page.getByRole('button', { name: 'Send question' })).toBeDisabled();
    finishIngestion();
    await expect(page.locator('.message-copy')).toBeVisible();
    expect(requests[0]).toEqual(['ingest', { url }]);
    expect(requests[1][0]).toBe('answer');
    expect(requests[1][1]).toMatchObject({ text: question, conversation_id: 'conversation-1', original_message: `${question} ${url}` });
    await expect(page.locator('.user-message')).toContainText(url);
    await page.getByRole('button', { name: 'Inspect evidence E1' }).click();
    expect(await page.locator('[data-evidence] blockquote').first().textContent()).toBe(answer.sources[0].quote);
  });
}

test('URL-only message stores knowledge and does not ask or generate', async ({ page }) => {
  const modelRequests = [];
  page.on('request', (request) => { if (/\/(answer|rank)$/.test(request.url())) modelRequests.push(request.url()); });
  await page.route('**/api/v1/sources/webpage', (route) => route.fulfill({ json: ingestion }));
  await page.goto('/');
  await ask(page, ingestion.original_url);
  await expect(page.getByText('Your source is ready.', { exact: false })).toBeVisible();
  await expect(page.locator('.ingested-sources')).toContainText('Example Domains');
  await expect(page.locator('.ingested-sources')).toContainText('2 saved section(s)');
  await expect(page.getByRole('button', { name: /Inspect sources/ })).toHaveCount(0);
  expect(modelRequests).toEqual([]);
  await expect(page.locator('[data-section="retrieved"] .source-card')).toHaveCount(0);
});

test('multiple sources are sequential, repeated URLs fetched once, then original question is asked', async ({ page }) => {
  const requests = [];
  for (const kind of ['webpage', 'youtube']) await page.route(`**/api/v1/sources/${kind}`, (route) => {
    requests.push([kind, route.request().postDataJSON()]);
    return route.fulfill({ json: ingestion });
  });
  await page.route('**/api/v1/answer', (route) => {
    requests.push(['answer', route.request().postDataJSON()]);
    return route.fulfill({ json: answer });
  });
  await page.goto('/');
  await ask(page, 'Compare these sources: https://example.com/article https://youtu.be/abcdefghijk https://example.com/article');
  await expect(page.locator('.message-copy')).toBeVisible();
  expect(requests.slice(0, 2)).toEqual([
    ['webpage', { url: 'https://example.com/article' }], ['youtube', { url: 'https://youtu.be/abcdefghijk' }],
  ]);
  expect(requests[2][0]).toBe('answer');
  expect(requests[2][1]).toMatchObject({ text: 'Compare these sources:', conversation_id: 'conversation-1',
    original_message: 'Compare these sources: https://example.com/article https://youtu.be/abcdefghijk https://example.com/article' });
  await expect(page.locator('.ingested-sources')).toContainText('2 source(s) ready');
});

for (const [label, status, result, message] of [
  ['extraction', 502, { ...ingestion, success: false, ready_for_questions: false, error: { code: 'network_error', message: 'Could not fetch the public source.' } }, 'Could not fetch'],
  ['captions', 422, { ...ingestion, success: false, ready_for_questions: false, error: { code: 'transcripts_disabled', message: 'Captions are unavailable for this video.' } }, 'Captions are unavailable'],
  ['index', 503, { ...ingestion, ready_for_questions: false, index_error: { code: 'embedding_unavailable', message: 'Source saved, but search preparation failed.' } }, 'Source saved, but search preparation failed'],
  ['malformed response', 200, { success: true, ready_for_questions: true }, 'unexpected response format'],
]) {
  test(`${label} failure stops before the answer request`, async ({ page }) => {
    let answers = 0;
    page.on('request', (request) => { if (request.url().endsWith('/answer')) answers++; });
    await page.route('**/api/v1/sources/webpage', (route) => route.fulfill({ status, json: result }));
    await page.goto('/');
    await ask(page, 'Explain this: https://example.com/article');
    await expect(page.locator('.error-message')).toContainText(message);
    expect(answers).toBe(0);
    await expect(page.locator('.message-copy')).toHaveCount(0);
    await expect(page.getByRole('button', { name: 'Send question' })).toBeDisabled();
    await page.getByRole('button', { name: 'Edit & try again' }).click();
    await expect(page.getByRole('textbox')).toHaveValue('Explain this: https://example.com/article');
  });
}

test('partial multi-source failure keeps earlier success and never answers', async ({ page }) => {
  const requests = [];
  page.on('request', (request) => { if (request.method() === 'POST' && request.url().includes('/api/v1/')) requests.push(request.url()); });
  await page.route('**/api/v1/sources/webpage', (route) => route.fulfill({ json: ingestion }));
  await page.route('**/api/v1/sources/youtube', (route) => route.fulfill({ status: 502, json: { ...ingestion,
    success: false, ready_for_questions: false, error: { code: 'network_error', message: 'Video unavailable.' } } }));
  await page.goto('/');
  await ask(page, 'Compare: https://example.com https://youtu.be/abcdefghijk https://second.example.com');
  await expect(page.locator('.error-message')).toContainText('Video unavailable');
  await expect(page.locator('.ingested-sources')).toContainText('1 source(s) ready');
  expect(requests.map((url) => new URL(url).pathname)).toEqual([
    '/api/v1/conversations', '/api/v1/sources/webpage', '/api/v1/sources/youtube',
  ]);
});

test('ingestion preserves insufficient-evidence result and does not invent excerpts', async ({ page }) => {
  await page.route('**/api/v1/sources/webpage', (route) => route.fulfill({ json: ingestion }));
  await page.route('**/api/v1/answer', (route) => route.fulfill({ json: { ...answer, status: 'insufficient_evidence',
    answer: 'No stored evidence supports that claim.', sources: [], retrieved_context: [] } }));
  await page.goto('/');
  await ask(page, 'What is the moon made of? https://example.com/article');
  await expect(page.locator('.notice-label')).toHaveText('Insufficient evidence');
  await expect(page.locator('.message-copy')).toContainText('No stored evidence');
  await expect(page.locator('[data-evidence]')).toHaveCount(0);
});

test('cancel during ingestion does not continue to the model', async ({ page }) => {
  let answers = 0;
  page.on('request', (request) => { if (request.url().endsWith('/answer')) answers++; });
  await page.route('**/api/v1/sources/webpage', () => {});
  await page.goto('/');
  await ask(page, 'Explain: https://example.com');
  await expect(page.getByText('Ingesting source 1 of 1…')).toBeVisible();
  await page.getByRole('button', { name: 'Stop waiting' }).click();
  await expect(page.locator('.error-message')).toContainText('Stopped waiting');
  expect(answers).toBe(0);
});

test('Ideas mode also ingests before ranking and escapes source metadata', async ({ page }) => {
  const calls = [];
  await page.route('**/api/v1/sources/webpage', (route) => {
    calls.push('ingest');
    return route.fulfill({ json: { ...ingestion, title: '<img src=x onerror="window.pwned=true">' } });
  });
  await page.route('**/api/v1/ideas/rank', (route) => {
    calls.push(route.request().postDataJSON());
    return route.fulfill({ json: ranked });
  });
  await page.goto('/');
  await page.getByRole('button', { name: 'Idea Studio', exact: true }).click();
  await ask(page, 'Generate distinct applications: https://example.com/article');
  await expect(page.getByTestId('idea-card')).toHaveCount(3);
  expect(calls[0]).toBe('ingest');
  expect(calls[1]).toMatchObject({ text: 'Generate distinct applications:', conversation_id: 'conversation-1',
    original_message: 'Generate distinct applications: https://example.com/article' });
  await expect(page.locator('.ingested-sources img')).toHaveCount(0);
  expect(await page.evaluate(() => window.pwned)).toBeUndefined();
});

test('URL routing strips prose punctuation, preserves balanced URL parentheses and rejects unsupported schemes through backend', async () => {
  const { splitSourceMessage } = await import('../src/sources.js');
  expect(splitSourceMessage('Can I register example.com?')).toEqual({ question: 'Can I register example.com?', sources: [] });
  expect(splitSourceMessage('https://example.com/page.')).toEqual({ question: '', sources: [{ url: 'https://example.com/page', kind: 'webpage' }] });
  expect(splitSourceMessage('Read [this](https://example.com/Foo_(bar))').question).toBe('Read this');
  expect(splitSourceMessage('Read (https://example.com/Foo_(bar)).').sources[0].url).toBe('https://example.com/Foo_(bar)');
  expect(splitSourceMessage('Read ftp://example.com/file').sources[0]).toEqual({ url: 'ftp://example.com/file', kind: 'webpage' });
  expect(splitSourceMessage('Read https://youtube.com.evil.example/watch?v=abcdefghijk').sources[0].kind).toBe('webpage');
});

test('long source metadata remains readable without phone overflow', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.route('**/api/v1/sources/webpage', (route) => route.fulfill({ json: { ...ingestion, title: 'UnbrokenTitle'.repeat(60) } }));
  await page.goto('/');
  await ask(page, 'https://example.com/article');
  await expect(page.getByText('Your source is ready.', { exact: false })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.screenshot({ path: 'test-results/workspace-ingestion-mobile.png', fullPage: true });
});

test('ingestion connection failure never calls the answer endpoint', async ({ page }) => {
  let answers = 0;
  page.on('request', (request) => { if (request.url().endsWith('/answer')) answers++; });
  await page.route('**/api/v1/sources/webpage', (route) => route.abort('connectionrefused'));
  await page.goto('/');
  await ask(page, 'Explain: https://example.com');
  await expect(page.locator('.error-message')).toContainText('Cannot reach the local backend');
  expect(answers).toBe(0);
});
