import { test, expect } from '@playwright/test';
import { answer, ranked } from './fixtures.js';

const sourceOne = {
  id: 'source-1',
  source_type: 'website',
  title: 'IANA Example Domains',
  original_url: 'https://www.iana.org/help/example-domains',
  status: 'completed',
  created_at: '2026-11-20T10:00:00Z',
  latest_version: 1,
  indexed_chunk_count: 3,
  last_error_code: null,
};

const sourceTwo = {
  id: 'source-2',
  source_type: 'youtube',
  title: 'Learn Python - Full Course for Beginners',
  original_url: 'https://www.youtube.com/watch?v=rfscVS0vtbw',
  status: 'completed',
  created_at: '2026-11-21T10:00:00Z',
  latest_version: 1,
  indexed_chunk_count: 18,
  last_error_code: null,
};

function setupRoutes(page, { sources = [sourceOne, sourceTwo], onAnswer = null, onRank = null, conversations = [] } = {}) {
  let listCalls = 0;
  let conversationNumber = 0;
  return (async () => {
    await page.route('**/*', (route) => {
      if (new URL(route.request().url()).hostname !== '127.0.0.1') {
        throw new Error('Browser tests must not contact external services.');
      }
      return route.continue();
    });
    await page.route('**/api/v1/**', () => {
      throw new Error('Unhandled API call in source-selection test.');
    });
    await page.route('**/api/v1/health', (route) => route.fulfill({ json: { status: 'ok' } }));
    await page.route('**/api/v1/sources?*', (route) => {
      listCalls++;
      const url = new URL(route.request().url());
      const search = (url.searchParams.get('search') || '').trim().toLowerCase();
      const filtered = search
        ? sources.filter((item) => `${item.title} ${item.original_url}`.toLowerCase().includes(search))
        : sources;
      return route.fulfill({
        json: { items: filtered, page: 1, page_size: 100, total: filtered.length, has_next: false },
      });
    });
    await page.route('**/api/v1/answer', async (route) => {
      const body = route.request().postDataJSON();
      onAnswer?.(body);
      return route.fulfill({ json: { ...structuredClone(answer), source_ids: body.source_ids ?? null } });
    });
    await page.route('**/api/v1/ideas/rank', async (route) => {
      const body = route.request().postDataJSON();
      onRank?.(body);
      return route.fulfill({ json: { ...structuredClone(ranked), source_ids: body.source_ids ?? null } });
    });
    await page.route(/\/api\/v1\/conversations(?:\/|\?|$)/, (route) => {
      const url = new URL(route.request().url());
      const method = route.request().method();
      if (url.pathname === '/api/v1/conversations' && method === 'POST') {
        const body = route.request().postDataJSON();
        return route.fulfill({
          status: 201,
          json: {
            id: `conversation-${++conversationNumber}`,
            title: body.title || 'New conversation',
            mode: body.mode,
            created_at: '2026-11-22T10:00:00Z',
            updated_at: '2026-11-22T10:00:00Z',
            message_count: 0,
          },
        });
      }
      if (url.pathname === '/api/v1/conversations' && method === 'GET') {
        const summaries = conversations.map(({ messages, ...summary }) => summary);
        return route.fulfill({
          json: { items: summaries, page: 1, page_size: 20, total: summaries.length, has_next: false },
        });
      }
      const match = /^\/api\/v1\/conversations\/([^/]+)$/.exec(url.pathname);
      if (match && method === 'GET') {
        const found = conversations.find((item) => item.id === match[1]);
        if (found) {
          return route.fulfill({
            json: {
              ...found,
              message_page: 1,
              message_page_size: 100,
              total_messages: found.messages.length,
              has_older_messages: false,
            },
          });
        }
      }
      throw new Error(`Unexpected conversation request: ${method} ${url.pathname}`);
    });
    return { getListCalls: () => listCalls };
  })();
}

test('source picker defaults to entire library, filters checkboxes, manages chips, and blocks empty explicit submission', async ({ page }) => {
  const answerBodies = [];
  const state = await setupRoutes(page, { onAnswer: (body) => answerBodies.push(body) });

  await page.goto('/');
  expect(state.getListCalls()).toBe(0);

  const toggle = page.locator('#source-picker-toggle');
  await expect(toggle).toContainText('Use entire library');
  await expect(toggle).toContainText('All');

  // Default request sends source_ids: null.
  await page.getByRole('textbox', { name: 'Your question' }).fill('What are example domains?');
  await page.getByRole('button', { name: 'Send question' }).click();
  await expect(page.locator('.message-copy')).toBeVisible();
  expect(answerBodies[0].source_ids).toBeNull();

  // Open picker lazily, search, and select Python source via checkbox.
  await toggle.click();
  await expect(page.locator('#source-picker-panel')).toBeVisible();
  expect(state.getListCalls()).toBe(1);

  await page.locator('#source-picker-search').fill('Python');
  await expect(page.locator('#source-picker-options .source-option')).toHaveCount(1);
  await page.locator('input[data-source-checkbox="source-2"]').check();

  await expect(toggle).toContainText('1 source selected');
  await expect(toggle).toContainText('1');
  await expect(page.locator('[data-source-chip="source-2"]')).toContainText('Learn Python');

  // Close with Escape (keyboard accessibility).
  await page.locator('#source-picker-search').press('Escape');
  await expect(page.locator('#source-picker-panel')).toBeHidden();
  await expect(toggle).toBeFocused();

  // Submit scoped question and verify payload carries ['source-2'].
  await page.getByRole('textbox', { name: 'Your question' }).fill('What does the Python course cover?');
  await page.getByRole('button', { name: 'Send question' }).click();
  await expect(page.locator('.turn')).toHaveCount(2);
  expect(answerBodies[1].source_ids).toEqual(['source-2']);

  // Remove the only chip -> explicit empty selection [] disables sending and blocks Enter.
  await page.locator('button[data-remove-source="source-2"]').click();
  await expect(toggle).toContainText('No sources selected');
  await expect(toggle).toContainText('0');
  await expect(page.locator('.source-picker-warning')).toContainText('No sources selected');

  await page.getByRole('textbox', { name: 'Your question' }).fill('Blocked question');
  await expect(page.getByRole('button', { name: 'Send question' })).toBeDisabled();
  await page.getByRole('textbox', { name: 'Your question' }).press('Enter');
  expect(answerBodies).toHaveLength(2);
  await expect(page.locator('#input-error')).toContainText('Select at least one source');

  // Switching back to Use entire library re-enables submission and restores source_ids: null.
  await page.locator('[data-source-action="use-all"]').click();
  await expect(toggle).toContainText('Use entire library');
  await expect(page.getByRole('button', { name: 'Send question' })).toBeEnabled();
  await page.getByRole('button', { name: 'Send question' }).click();
  await expect(page.locator('.turn')).toHaveCount(3);
  expect(answerBodies[2].source_ids).toBeNull();
});

test('Ideas mode sends source_ids and Use in Idea Studio + drag-and-drop populate selection', async ({ page }) => {
  const rankBodies = [];
  await setupRoutes(page, { onRank: (body) => rankBodies.push(body) });

  await page.goto('/');

  // Drag source-2 inside the open picker directly onto the composer dropzone.
  await page.locator('#source-picker-toggle').click();
  await expect(page.locator('[data-drag-source-id="source-2"]')).toBeVisible();
  await page.locator('[data-source-option][data-drag-source-id="source-2"]').dragTo(page.locator('[data-source-dropzone]'));
  await expect(page.locator('[data-source-chip="source-2"]')).toBeVisible();
  await page.locator('#source-picker-toggle').click();

  // Switch to Idea Studio and submit: source_ids=['source-2'] reaches /api/v1/ideas/rank.
  await page.getByRole('button', { name: 'Idea Studio', exact: true }).click();
  await page.getByRole('textbox', { name: 'Your question' }).fill('Generate Python project ideas');
  await page.getByRole('button', { name: 'Send question' }).click();
  await expect(page.getByTestId('idea-card')).toHaveCount(3);
  expect(rankBodies[0].source_ids).toEqual(['source-2']);

  // Go to My Library and use click alternative "Use in Idea Studio" on source-1.
  await page.getByRole('button', { name: 'My Library' }).click();
  await expect(page.locator('.vault-source-row')).toHaveCount(2);
  await page.locator('.vault-source-row[data-drag-source-id="source-1"] [data-vault-action="use-ideas"]').click();

  await expect(page.locator('.workspace')).toHaveAttribute('data-mode', 'ideas');
  await expect(page.locator('[data-source-chip="source-1"]')).toBeVisible();
  await page.getByRole('textbox', { name: 'Your question' }).fill('Combine sources for study tools');
  await page.getByRole('button', { name: 'Send question' }).click();
  await expect(page.locator('.turn')).toHaveCount(2);
  expect(rankBodies[1].source_ids).toEqual(['source-2', 'source-1']);

  // Drag row from My Library onto Chat nav button in sidebar.
  await page.getByRole('button', { name: 'My Library' }).click();
  await page.locator('.vault-source-row[data-drag-source-id="source-1"]').dragTo(page.locator('.sidebar-nav button[data-mode="chat"]'));
  await expect(page.locator('.workspace')).toHaveAttribute('data-mode', 'chat');
  await expect(page.locator('[data-source-chip="source-1"]')).toBeVisible();
});

test('resuming conversation restores source_ids and unavailable or deleted sources do not revert to entire library', async ({ page }) => {
  const answerBodies = [];
  const conversations = [
    {
      id: 'conv-scoped',
      title: 'Python course chat',
      mode: 'chat',
      created_at: '2026-11-22T09:00:00Z',
      updated_at: '2026-11-22T09:05:00Z',
      message_count: 2,
      messages: [
        { id: 'm1', conversation_id: 'conv-scoped', role: 'user', content: 'What does Python cover?', created_at: '2026-11-22T09:00:00Z', completion_status: 'completed', result: null, source_refs: null },
        {
          id: 'm2',
          conversation_id: 'conv-scoped',
          role: 'assistant',
          content: answer.answer,
          created_at: '2026-11-22T09:05:00Z',
          completion_status: 'completed',
          result: { ...structuredClone(answer), source_ids: ['source-deleted', 'source-2'] },
          source_refs: structuredClone(answer.sources),
        },
      ],
    },
    {
      id: 'conv-empty',
      title: 'Empty selection turn',
      mode: 'chat',
      created_at: '2026-11-22T08:00:00Z',
      updated_at: '2026-11-22T08:05:00Z',
      message_count: 2,
      messages: [
        { id: 'm3', conversation_id: 'conv-empty', role: 'user', content: 'Question with none', created_at: '2026-11-22T08:00:00Z', completion_status: 'completed', result: null, source_refs: null },
        {
          id: 'm4',
          conversation_id: 'conv-empty',
          role: 'assistant',
          content: 'Insufficient evidence',
          created_at: '2026-11-22T08:05:00Z',
          completion_status: 'completed',
          result: { ...structuredClone(answer), status: 'insufficient_evidence', sources: [], retrieved_context: [], source_ids: [] },
          source_refs: [],
        },
      ],
    },
  ];
  await setupRoutes(page, { sources: [sourceOne, sourceTwo], conversations, onAnswer: (body) => answerBodies.push(body) });

  await page.goto('/');
  await page.getByRole('button', { name: 'Conversation History' }).click();
  await page.locator('.history-open', { hasText: 'Python course chat' }).click();

  // Restored 2 IDs, not entire library.
  await expect(page.locator('#source-picker-toggle')).toContainText('2 sources selected');
  await expect(page.locator('[data-source-chip="source-deleted"]')).toBeVisible();
  await expect(page.locator('[data-source-chip="source-2"]')).toBeVisible();

  // Opening the picker checks catalog and flags source-deleted as unavailable without reverting to Use entire library.
  await page.locator('#source-picker-toggle').click();
  await expect(page.locator('[data-source-chip="source-deleted"]')).toHaveClass(/is-unavailable/);
  await expect(page.locator('[data-source-chip="source-deleted"]')).toContainText('unavailable');
  await expect(page.locator('.source-picker-warning')).toContainText('unavailable or deleted');
  await expect(page.locator('#source-picker-toggle')).not.toContainText('Use entire library');

  // Remove the unavailable chip, leaving ['source-2'] active.
  await page.locator('button[data-remove-source="source-deleted"]').click();
  await expect(page.locator('#source-picker-toggle')).toContainText('1 source selected');
  await page.getByRole('textbox', { name: 'Your question' }).fill('Follow-up question');
  await page.getByRole('button', { name: 'Send question' }).click();
  expect(answerBodies[0].source_ids).toEqual(['source-2']);

  // Resume the explicit-empty conversation -> restores [] (0 selected, send disabled).
  await page.getByRole('button', { name: 'Conversation History' }).click();
  await page.locator('.history-open', { hasText: 'Empty selection turn' }).click();
  await expect(page.locator('#source-picker-toggle')).toContainText('No sources selected');
  await page.getByRole('textbox', { name: 'Your question' }).fill('Still empty');
  await expect(page.getByRole('button', { name: 'Send question' })).toBeDisabled();
});

test('mobile viewport supports click-based source selection without horizontal overflow', async ({ page }) => {
  const rankBodies = [];
  await page.setViewportSize({ width: 390, height: 844 });
  await setupRoutes(page, { onRank: (body) => rankBodies.push(body) });

  await page.goto('/');
  await page.locator('#mobile-menu').click();
  await page.getByRole('button', { name: 'My Library' }).click();
  await page.locator('.vault-source-row[data-drag-source-id="source-2"] [data-vault-action="use-ideas"]').click();

  await expect(page.locator('.workspace')).toHaveAttribute('data-mode', 'ideas');
  await expect(page.locator('#source-picker-toggle')).toContainText('1 source selected');
  await expect(page.locator('[data-source-chip="source-2"]')).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);

  await page.locator('#source-picker-toggle').click();
  await expect(page.locator('#source-picker-panel')).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);

  await page.getByRole('textbox', { name: 'Your question' }).fill('Mobile Python ideas');
  await page.getByRole('button', { name: 'Send question' }).click();
  await expect(page.getByTestId('idea-card')).toHaveCount(3);
  expect(rankBodies[0].source_ids).toEqual(['source-2']);
});
