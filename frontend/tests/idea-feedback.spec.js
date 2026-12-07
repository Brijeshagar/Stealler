import { test, expect } from '@playwright/test';
import { ranked } from './fixtures.js';

function rankedWithIds({ messageId = 'msg-1' } = {}) {
  const clone = structuredClone(ranked);
  clone.message_id = messageId;
  clone.ranked_ideas = clone.ranked_ideas.map((item, idx) => ({
    ...item,
    idea_id: idx === 0 ? 'idea-uuid-1' : `legacy-${String(idx).padStart(29, '0')}`,
  }));
  return clone;
}

test('Idea Studio supports saving, editing, comment-only, and clearing feedback separate from AI scores', async ({ page }) => {
  const feedbackStore = new Map();
  const calls = [];
  const rankedPayload = rankedWithIds();

  await page.route('**/*', (route) => {
    if (new URL(route.request().url()).hostname !== '127.0.0.1') throw new Error('No external network.');
    return route.continue();
  });
  await page.route('**/api/v1/health', (route) => route.fulfill({ json: { status: 'ok' } }));
  await page.route(/\/api\/v1\/conversations(?:\/|\?|$)/, (route) => {
    const url = new URL(route.request().url());
    const method = route.request().method();
    if (url.pathname === '/api/v1/conversations' && method === 'POST') {
      return route.fulfill({ status: 201, json: {
        id: 'conv-ideas-1', title: 'Idea session', mode: 'ideas',
        created_at: '2026-12-07T00:00:00Z', updated_at: '2026-12-07T00:00:00Z', message_count: 0,
      } });
    }
    if (url.pathname === '/api/v1/conversations' && method === 'GET') {
      return route.fulfill({ json: { items: [], page: 1, page_size: 20, total: 0, has_next: false } });
    }
    const fbMatch = /^\/api\/v1\/conversations\/conv-ideas-1\/messages\/msg-1\/ideas\/([^/]+)\/feedback$/.exec(url.pathname);
    if (fbMatch) {
      const ideaId = fbMatch[1];
      if (method === 'PUT') {
        const body = route.request().postDataJSON();
        calls.push({ method, ideaId, body });
        const record = {
          id: `fb-${ideaId}`,
          conversation_id: 'conv-ideas-1',
          message_id: 'msg-1',
          idea_id: ideaId,
          rating: body.rating ?? null,
          tags: body.tags || [],
          comment: body.comment ?? null,
          created_at: '2026-12-07T00:01:00Z',
          updated_at: '2026-12-07T00:01:00Z',
        };
        feedbackStore.set(ideaId, record);
        return route.fulfill({ json: record });
      }
      if (method === 'DELETE') {
        calls.push({ method, ideaId });
        feedbackStore.delete(ideaId);
        return route.fulfill({ status: 204, body: '' });
      }
    }
    throw new Error(`Unexpected request: ${method} ${url.pathname}`);
  });
  await page.route('**/api/v1/ideas/rank', (route) => route.fulfill({ json: rankedPayload }));

  await page.goto('/');
  await page.getByRole('button', { name: 'Idea Studio', exact: true }).click();
  await page.getByRole('textbox', { name: 'Your question' }).fill('Generate Python ideas');
  await page.getByRole('button', { name: 'Send question' }).click();
  await expect(page.getByTestId('idea-card')).toHaveCount(3);

  const firstCard = page.locator('[data-idea-id="idea-uuid-1"]');
  const secondCard = page.locator(`[data-idea-id="${rankedPayload.ranked_ideas[1].idea_id}"]`);

  await expect(firstCard.locator('.feedback-separation')).toHaveText('Separate from AI scores');
  await expect(firstCard.locator('[data-feedback-action="save"]')).toBeDisabled();

  // Save 4 stars + 2 quick tags + comment on first idea.
  await firstCard.getByRole('button', { name: 'Rate 4 out of 5 stars' }).click();
  await firstCard.getByRole('button', { name: 'Too complex' }).click();
  await firstCard.getByRole('button', { name: 'Good potential' }).click();
  await firstCard.locator('[data-feedback-comment]').fill('Promising prototype idea.');
  await firstCard.locator('[data-feedback-action="save"]').click();

  await expect(firstCard.locator('.feedback-saved-pill')).toHaveText('Saved');
  await expect(firstCard.locator('.feedback-stars-display')).toContainText('4 / 5');
  await expect(firstCard.locator('.feedback-comment-text')).toHaveText('Promising prototype idea.');
  // AI scores remain untouched.
  await expect(firstCard.locator('.aggregate strong')).toHaveText('4.33');
  expect(calls[0]).toEqual({
    method: 'PUT',
    ideaId: 'idea-uuid-1',
    body: { rating: 4, tags: ['Too complex', 'Good potential'], comment: 'Promising prototype idea.' },
  });

  // Comment-only feedback (optional rating) on second idea.
  await secondCard.locator('[data-feedback-comment]').fill('Needs more classroom examples.');
  await secondCard.locator('[data-feedback-action="save"]').click();
  await expect(secondCard.locator('.feedback-stars-display')).toHaveCount(0);
  await expect(secondCard.locator('.feedback-comment-text')).toHaveText('Needs more classroom examples.');

  // Edit first idea feedback -> update star rating and clear tag, then clear completely.
  await firstCard.locator('[data-feedback-action="edit"]').click();
  await firstCard.getByRole('button', { name: 'Rate 5 out of 5 stars' }).click();
  await firstCard.getByRole('button', { name: 'Too complex' }).click();
  await firstCard.locator('[data-feedback-comment]').fill('Top choice after refinement.');
  await firstCard.locator('[data-feedback-action="save"]').click();
  await expect(firstCard.locator('.feedback-stars-display')).toContainText('5 / 5');
  await expect(firstCard.locator('.feedback-comment-text')).toHaveText('Top choice after refinement.');

  await firstCard.locator('[data-feedback-action="clear"]').click();
  await expect(firstCard.locator('[data-feedback-action="save"]')).toBeVisible();
  expect(calls.at(-1)).toEqual({ method: 'DELETE', ideaId: 'idea-uuid-1' });
});

test('resuming Idea Studio conversation restores persisted ratings, tags, and comments', async ({ page }) => {
  const rankedPayload = rankedWithIds();
  delete rankedPayload.message_id;
  const savedSummary = {
    id: 'conv-saved-ideas', title: 'Saved ideas', mode: 'ideas',
    created_at: '2026-12-07T00:00:00Z', updated_at: '2026-12-07T00:05:00Z', message_count: 2,
  };

  await page.route('**/*', (route) => {
    if (new URL(route.request().url()).hostname !== '127.0.0.1') throw new Error('No external network.');
    return route.continue();
  });
  await page.route('**/api/v1/health', (route) => route.fulfill({ json: { status: 'ok' } }));
  await page.route(/\/api\/v1\/conversations(\?|$)/, (route) => route.fulfill({
    json: { items: [savedSummary], page: 1, page_size: 20, total: 1, has_next: false },
  }));
  await page.route('**/api/v1/conversations/conv-saved-ideas?*', (route) => route.fulfill({
    json: {
      ...savedSummary,
      messages: [
        { id: 'u1', conversation_id: 'conv-saved-ideas', role: 'user', content: 'Generate ideas', created_at: '2026-12-07T00:00:00Z', completion_status: 'completed', result: null, source_refs: null },
        { id: 'msg-1', conversation_id: 'conv-saved-ideas', role: 'assistant', content: '3 ideas', created_at: '2026-12-07T00:05:00Z', completion_status: 'completed', result: rankedPayload, source_refs: rankedPayload.sources },
      ],
      idea_feedback: [{
        id: 'fb-restored',
        conversation_id: 'conv-saved-ideas',
        message_id: 'msg-1',
        idea_id: 'idea-uuid-1',
        rating: 5,
        tags: ['Good potential', 'Needs detail'],
        comment: 'Restored note from database.',
        created_at: '2026-12-07T00:06:00Z',
        updated_at: '2026-12-07T00:06:00Z',
      }],
      message_page: 1,
      message_page_size: 100,
      total_messages: 2,
      has_older_messages: false,
    },
  }));

  await page.goto('/');
  await page.getByRole('button', { name: 'Conversation History' }).click();
  await page.locator('.history-open', { hasText: 'Saved ideas' }).click();

  const card = page.locator('[data-idea-id="idea-uuid-1"]');
  await expect(card.locator('.feedback-stars-display')).toContainText('5 / 5');
  await expect(card.locator('.feedback-tag.is-active')).toHaveText(['Good potential', 'Needs detail']);
  await expect(card.locator('.feedback-comment-text')).toHaveText('Restored note from database.');
  await expect(card.locator('.aggregate strong')).toHaveText('4.33');
});
