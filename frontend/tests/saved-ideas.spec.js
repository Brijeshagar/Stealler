import { test, expect } from '@playwright/test';
import { ranked } from './fixtures.js';

function makeFixtures() {
  const clone = structuredClone(ranked);
  clone.message_id = 'msg-1';
  clone.ranked_ideas = clone.ranked_ideas.map((item, idx) => ({
    ...item,
    idea_id: idx === 0 ? 'idea-orig-1' : `legacy-${String(idx).padStart(29, '0')}`,
  }));
  const rev = {
    id: 'rev-1',
    conversation_id: 'conv-ideas-saved',
    parent_message_id: 'msg-1',
    parent_idea_id: 'idea-orig-1',
    root_idea_id: 'idea-orig-1',
    revision_number: 1,
    instruction: 'Simplify.',
    source_ids: null,
    feedback_snapshot: { rating: 4, tags: ['Good potential'], comment: 'Needs simplicity' },
    ranked_idea: {
      ...structuredClone(clone.ranked_ideas[0]),
      idea_id: 'rev-1',
      aggregate_score: 4.67,
      idea: { ...structuredClone(clone.ranked_ideas[0].idea), title: 'Minimal Linter Revision' },
    },
    sources: clone.sources,
    retrieved_context: clone.retrieved_context,
    score_scale: clone.score_scale,
    weights: clone.weights,
    decision_support_note: clone.decision_support_note,
    diagnostics: {},
    created_at: '2026-12-07T00:05:00Z',
  };
  return { clone, rev };
}

test('Saved Ideas supports bookmarking original & refined ideas, search/sort, opening conversation, orphan display, and unsaving', async ({ page }) => {
  const { clone, rev } = makeFixtures();
  const orphanBookmark = {
    id: 'saved-orphan',
    conversation_id: null,
    message_id: null,
    revision_id: null,
    idea_id: 'orphan-idea-9',
    is_revision: false,
    revision_number: null,
    root_idea_id: null,
    parent_idea_id: null,
    conversation_title: 'Deleted Workshop Thread',
    conversation_available: false,
    ranked_idea: {
      ...structuredClone(clone.ranked_ideas[1]),
      idea_id: 'orphan-idea-9',
      aggregate_score: 3.33,
      idea: { ...structuredClone(clone.ranked_ideas[1].idea), title: 'Orphaned Bookmark Idea' },
    },
    feedback: { rating: 2, tags: ['Not relevant'], comment: 'Saved before thread deletion.' },
    sources: clone.sources,
    created_at: '2026-12-06T12:00:00Z',
  };
  const bookmarks = [orphanBookmark];
  const feedbacks = [
    {
      id: 'fb-1', conversation_id: 'conv-ideas-saved', message_id: 'msg-1', idea_id: 'idea-orig-1',
      rating: 4, tags: ['Good potential'], comment: 'Solid baseline',
      created_at: '2026-12-07T00:01:00Z', updated_at: '2026-12-07T00:01:00Z',
    },
    {
      id: 'fb-rev', conversation_id: 'conv-ideas-saved', message_id: 'msg-1', idea_id: 'rev-1',
      rating: 5, tags: ['Good potential'], comment: 'Favorite revision',
      created_at: '2026-12-07T00:06:00Z', updated_at: '2026-12-07T00:06:00Z',
    },
  ];
  let bookmarkSeq = 0;

  await page.route('**/*', (route) => {
    if (new URL(route.request().url()).hostname !== '127.0.0.1') throw new Error('No external network.');
    return route.continue();
  });
  await page.route('**/api/v1/health', (route) => route.fulfill({ json: { status: 'ok' } }));
  await page.route(/\/api\/v1\/conversations(?:\/|\?|$)/, (route) => {
    const url = new URL(route.request().url());
    if (url.pathname === '/api/v1/conversations') {
      return route.fulfill({
        json: {
          items: [{ id: 'conv-ideas-saved', title: 'Domain Tooling Ideas', mode: 'ideas', created_at: '2026-12-07T00:00:00Z', updated_at: '2026-12-07T00:06:00Z', message_count: 2 }],
          page: 1, page_size: 20, total: 1, has_next: false,
        },
      });
    }
    if (url.pathname === '/api/v1/conversations/conv-ideas-saved') {
      return route.fulfill({
        json: {
          id: 'conv-ideas-saved', title: 'Domain Tooling Ideas', mode: 'ideas',
          created_at: '2026-12-07T00:00:00Z', updated_at: '2026-12-07T00:06:00Z', message_count: 2,
          messages: [
            { id: 'u1', conversation_id: 'conv-ideas-saved', role: 'user', content: 'Generate tooling ideas', created_at: '2026-12-07T00:00:00Z', completion_status: 'completed', result: null, source_refs: null },
            { id: 'msg-1', conversation_id: 'conv-ideas-saved', role: 'assistant', content: '3 ideas', created_at: '2026-12-07T00:05:00Z', completion_status: 'completed', result: clone, source_refs: clone.sources },
          ],
          idea_feedback: feedbacks,
          idea_revisions: [rev],
          saved_ideas: bookmarks.filter((entry) => entry.conversation_id === 'conv-ideas-saved'),
          message_page: 1, message_page_size: 100, total_messages: 2, has_older_messages: false,
        },
      });
    }
    throw new Error(`Unexpected conversation request: ${url.pathname}`);
  });

  await page.route(/\/api\/v1\/saved-ideas(?:\/|\?|$)/, (route) => {
    const url = new URL(route.request().url());
    const method = route.request().method();
    if (url.pathname === '/api/v1/saved-ideas' && method === 'POST') {
      const body = route.request().postDataJSON();
      if (bookmarks.some((entry) => entry.message_id === body.message_id && entry.idea_id === body.idea_id)) {
        return route.fulfill({ status: 409, json: { code: 'conflict', message: 'Already saved.' } });
      }
      const isRev = body.idea_id === 'rev-1';
      const fb = feedbacks.find((item) => item.idea_id === body.idea_id) || null;
      const entry = {
        id: `saved-${++bookmarkSeq}`,
        conversation_id: body.conversation_id,
        message_id: body.message_id,
        revision_id: isRev ? 'rev-1' : null,
        idea_id: body.idea_id,
        is_revision: isRev,
        revision_number: isRev ? 1 : null,
        root_idea_id: 'idea-orig-1',
        parent_idea_id: isRev ? 'idea-orig-1' : null,
        conversation_title: 'Domain Tooling Ideas',
        conversation_available: true,
        ranked_idea: isRev ? rev.ranked_idea : clone.ranked_ideas[0],
        feedback: fb ? { rating: fb.rating, tags: fb.tags, comment: fb.comment } : null,
        sources: clone.sources,
        created_at: `2026-12-07T01:0${bookmarkSeq}:00Z`,
      };
      bookmarks.push(entry);
      return route.fulfill({ status: 201, json: entry });
    }
    if (url.pathname === '/api/v1/saved-ideas' && method === 'GET') {
      const search = (url.searchParams.get('search') || '').trim().toLowerCase();
      const sortBy = url.searchParams.get('sort_by') || 'saved_at';
      const sortOrder = url.searchParams.get('sort_order') || 'desc';
      let items = [...bookmarks];
      if (search) {
        items = items.filter((entry) =>
          `${entry.ranked_idea.idea.title} ${entry.ranked_idea.idea.description} ${entry.conversation_title || ''} ${entry.feedback?.comment || ''}`
            .toLowerCase().includes(search),
        );
      }
      if (sortBy === 'score') {
        items.sort((a, b) => (sortOrder === 'desc' ? b.ranked_idea.aggregate_score - a.ranked_idea.aggregate_score : a.ranked_idea.aggregate_score - b.ranked_idea.aggregate_score));
      } else if (sortBy === 'rating') {
        items.sort((a, b) => (sortOrder === 'desc' ? (b.feedback?.rating ?? -1) - (a.feedback?.rating ?? -1) : (a.feedback?.rating ?? 99) - (b.feedback?.rating ?? 99)));
      } else {
        items.sort((a, b) => (sortOrder === 'desc' ? b.created_at.localeCompare(a.created_at) : a.created_at.localeCompare(b.created_at)));
      }
      return route.fulfill({ json: { items, page: 1, page_size: 12, total: items.length, has_next: false } });
    }
    const delMatch = /^\/api\/v1\/saved-ideas\/([^/]+)$/.exec(url.pathname);
    if (delMatch && method === 'DELETE') {
      const idx = bookmarks.findIndex((entry) => entry.id === delMatch[1]);
      if (idx === -1) return route.fulfill({ status: 404, json: { code: 'not_found', message: 'Missing' } });
      bookmarks.splice(idx, 1);
      return route.fulfill({ status: 204, body: '' });
    }
    throw new Error(`Unexpected saved-ideas call: ${method} ${url.pathname}`);
  });

  await page.goto('/');
  await page.getByRole('button', { name: 'Conversation History' }).click();
  await page.locator('.history-open', { hasText: 'Domain Tooling Ideas' }).click();

  const card = page.locator('[data-testid="idea-card"][data-idea-id="idea-orig-1"]');
  // Save original idea and refined revision from Idea Studio.
  await card.locator('[data-bookmark-idea="idea-orig-1"]').click();
  await expect(card.locator('[data-bookmark-idea="idea-orig-1"]')).toHaveText('Saved ✓');

  await card.locator('[data-bookmark-idea="rev-1"]').click();
  await expect(card.locator('[data-bookmark-idea="rev-1"]')).toHaveText('Saved revision ✓');

  // Open Saved Ideas view from sidebar navigation.
  await page.getByRole('button', { name: 'Saved Ideas' }).click();
  await expect(page.getByRole('heading', { name: 'Saved Ideas.' })).toBeVisible();
  await expect(page.locator('.saved-idea-card')).toHaveCount(3);

  // Check orphaned bookmark shows "Original chat deleted" and no Open button while preserving score & rating.
  const orphanCard = page.locator('[data-saved-card="saved-orphan"]');
  await expect(orphanCard).toContainText('Original chat deleted');
  await expect(orphanCard).toContainText('3.33');
  await expect(orphanCard).toContainText('2 / 5');
  await expect(orphanCard.locator('[data-saved-action="open"]')).toHaveCount(0);

  // Sort by highest AI score -> Minimal Linter Revision (4.67) appears first.
  await page.locator('#saved-ideas-sort').selectOption('score:desc');
  await expect(page.locator('.saved-idea-card h3').first()).toHaveText('Minimal Linter Revision');

  // Search filters list cleanly.
  await page.locator('#saved-ideas-search').fill('Minimal');
  await page.getByRole('button', { name: 'Search', exact: true }).click();
  await expect(page.locator('.saved-idea-card')).toHaveCount(1);

  // Open originating conversation & revision history directly on the bookmarked revision.
  await page.locator('[data-saved-action="open"]').click();
  await expect(page.locator('.revision-card')).toHaveAttribute('data-revision-id', 'rev-1');
  await expect(page.locator('.revision-card h4')).toHaveText('Minimal Linter Revision');

  // Return to Saved Ideas and remove bookmark without deleting original idea.
  await page.getByRole('button', { name: 'Saved Ideas' }).click();
  await page.locator('#saved-ideas-search').fill('');
  await page.getByRole('button', { name: 'Search', exact: true }).click();
  await expect(page.locator('.saved-idea-card')).toHaveCount(3);

  await page.locator('[data-saved-card="saved-2"] [data-saved-action="remove"]').click();
  await expect(page.locator('.vault-notice')).toContainText('Removed bookmark');
  await expect(page.locator('.saved-idea-card')).toHaveCount(2);

  // Original idea and revision remain untouched inside conversation.
  await page.locator('[data-saved-card="saved-1"] [data-saved-action="open"]').click();
  await expect(card).toBeVisible();
  await expect(card.locator('[data-bookmark-idea="rev-1"]')).toHaveText('Save revision');
});
