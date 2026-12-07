import { test, expect } from '@playwright/test';
import { answer, ranked } from './fixtures.js';

function makeConversations(count) {
  return Array.from({ length: count }, (_, idx) => {
    const num = idx + 1;
    const mode = num % 2 === 0 ? 'ideas' : 'chat';
    return {
      id: `conv-${num}`,
      title: num === 18 ? 'Legacy Archived Domain Study' : `Topic Thread ${num}`,
      mode,
      created_at: `2026-11-${String(28 - (idx % 20)).padStart(2, '0')}T10:00:00Z`,
      updated_at: `2026-11-${String(28 - (idx % 20)).padStart(2, '0')}T10:00:00Z`,
      message_count: 2,
    };
  });
}

function makeDetail(conv) {
  const userText = conv.mode === 'ideas' ? `Ideas for ${conv.title}` : `Question about ${conv.title}`;
  const result = conv.mode === 'ideas'
    ? { ...structuredClone(ranked), question: userText, message_id: `msg-${conv.id}` }
    : { ...structuredClone(answer), question: userText, answer: `Answer for ${conv.title}. [E1]` };
  return {
    ...conv,
    messages: [
      { id: `u-${conv.id}`, conversation_id: conv.id, role: 'user', content: userText, created_at: conv.created_at, completion_status: 'completed', result: null, source_refs: null },
      { id: `msg-${conv.id}`, conversation_id: conv.id, role: 'assistant', content: 'Response', created_at: conv.updated_at, completion_status: 'completed', result, source_refs: [] },
    ],
    idea_feedback: [],
    idea_revisions: [],
    saved_ideas: [],
    message_page: 1,
    message_page_size: 100,
    total_messages: 2,
    has_older_messages: false,
  };
}

test('opens older conversations via Show older and searchable History, highlights active item, and syncs inline renames across views', async ({ page }) => {
  let items = makeConversations(18);
  await page.route('**/*', (route) => {
    if (new URL(route.request().url()).hostname !== '127.0.0.1') throw new Error('No external traffic allowed.');
    return route.continue();
  });
  await page.route('**/api/v1/health', (route) => route.fulfill({ json: { status: 'ok' } }));
  await page.route('**/api/v1/conversations?*', (route) => {
    const url = new URL(route.request().url());
    const pageNum = Number(url.searchParams.get('page') || 1);
    const pageSize = Number(url.searchParams.get('page_size') || 20);
    const search = (url.searchParams.get('search') || '').trim().toLowerCase();
    const filtered = search ? items.filter((item) => item.title.toLowerCase().includes(search)) : items;
    const start = (pageNum - 1) * pageSize;
    const slice = filtered.slice(start, start + pageSize);
    return route.fulfill({
      json: { items: slice, page: pageNum, page_size: pageSize, total: filtered.length, has_next: start + pageSize < filtered.length },
    });
  });
  await page.route('**/api/v1/conversations/*', (route) => {
    const url = new URL(route.request().url());
    const id = url.pathname.split('/').pop();
    const item = items.find((entry) => entry.id === id);
    if (!item) return route.fulfill({ status: 404, json: { code: 'not_found' } });
    if (route.request().method() === 'GET') {
      return route.fulfill({ json: makeDetail(item) });
    }
    if (route.request().method() === 'PATCH') {
      const body = route.request().postDataJSON();
      item.title = body.title;
      return route.fulfill({ json: item });
    }
    if (route.request().method() === 'DELETE') {
      items = items.filter((entry) => entry.id !== id);
      return route.fulfill({ status: 204, body: '' });
    }
    return route.continue();
  });

  await page.goto('/');
  // Initial sidebar shows 15 items + Show older button.
  await expect(page.locator('#recent-list .recent-row')).toHaveCount(15);
  await expect(page.locator('#recent-show-older')).toBeVisible();
  await page.locator('#recent-show-older').click();
  await expect(page.locator('#recent-list .recent-row')).toHaveCount(18);
  await expect(page.locator('#recent-show-older')).toBeHidden();

  // Open conversation #18 (older Idea Studio conversation) directly from sidebar and verify active highlight + ranked cards.
  await page.locator('#recent-list [data-recent-id="conv-18"]').click();
  await expect(page.locator('#conversation-title')).toHaveText('Legacy Archived Domain Study');
  await expect(page.locator('#mode-label')).toHaveText('IDEA STUDIO');
  await expect(page.getByTestId('idea-card')).toHaveCount(3);
  await expect(page.locator('#recent-list .recent-row.is-active [data-recent-id="conv-18"]')).toBeVisible();

  // Escape cancels inline rename without changing title; Enter saves inline rename from workspace header.
  await page.locator('#header-conv-actions [data-header-menu="conv-18"]').click();
  await page.locator('#header-conv-actions [data-header-action="rename"]').click();
  const headerInput = page.locator('#header-inline-rename .inline-rename-input');
  await headerInput.fill('Aborted Change');
  await headerInput.press('Escape');
  await expect(page.locator('#conversation-title')).toHaveText('Legacy Archived Domain Study');

  await page.locator('#header-conv-actions [data-header-menu="conv-18"]').click();
  await page.locator('#header-conv-actions [data-header-action="rename"]').click();
  await page.locator('#header-inline-rename .inline-rename-input').fill('Renamed Domain Study');
  await page.locator('#header-inline-rename .inline-rename-input').press('Enter');
  await expect(page.locator('#conversation-title')).toHaveText('Renamed Domain Study');
  await expect(page.locator('#recent-list .recent-row.is-active .recent-title')).toHaveText('Renamed Domain Study');

  // Open History drawer -> search matches renamed title -> shows Active badge -> delete can be cancelled and confirmed.
  await page.getByRole('button', { name: 'Conversation History' }).click();
  await page.locator('#history-search').fill('Renamed Domain');
  await page.locator('#history-search-form button[type="submit"]').click();
  await expect(page.locator('.history-list .history-entry')).toHaveCount(1);
  await expect(page.locator('.history-list .history-entry.is-active .active-badge')).toHaveText('Active');

  // Cancel deletion keeps conversation intact.
  await page.locator('.history-drawer [data-history-menu="conv-18"]').click();
  await page.locator('.history-drawer [data-history-action="delete"][data-id="conv-18"]').click();
  await expect(page.locator('.confirm-dialog')).toBeVisible();
  await page.locator('.confirm-dialog [data-confirm-action="cancel"]').click();
  await expect(page.locator('.confirm-dialog')).toBeHidden();
  await expect(page.locator('.history-list .history-entry')).toHaveCount(1);

  // Confirm deletion removes conversation and resets active workspace cleanly.
  await page.locator('.history-drawer [data-history-menu="conv-18"]').click();
  await page.locator('.history-drawer [data-history-action="delete"][data-id="conv-18"]').click();
  await page.locator('[data-confirm-action="confirm"]').click();
  await expect(page.getByRole('heading', { name: 'No matching conversations' })).toBeVisible();
  await page.locator('.history-drawer > header button').click();
  await expect(page.locator('#conversation-title')).toHaveText('New conversation');
});

test('auto-names new chat cleanly, permits browsing during active generation, protects active chat deletion, and isolates switched views', async ({ page }) => {
  const existingOlder = {
    id: 'conv-older', title: 'Existing Older Chat', mode: 'chat',
    created_at: '2026-11-18T10:00:00Z', updated_at: '2026-11-18T10:00:00Z', message_count: 2,
  };
  let releaseAnswer;
  const answerGate = new Promise((resolve) => { releaseAnswer = resolve; });
  let createBody = null;
  let answerCallConvId = null;

  await page.route('**/*', (route) => {
    if (new URL(route.request().url()).hostname !== '127.0.0.1') throw new Error('No external traffic allowed.');
    return route.continue();
  });
  await page.route('**/api/v1/health', (route) => route.fulfill({ json: { status: 'ok' } }));
  await page.route('**/api/v1/conversations?*', (route) => route.fulfill({
    json: { items: [existingOlder], page: 1, page_size: 15, total: 1, has_next: false },
  }));
  await page.route('**/api/v1/conversations', (route) => {
    if (route.request().method() === 'POST') {
      createBody = route.request().postDataJSON();
      return route.fulfill({
        status: 201,
        json: { id: 'conv-new', title: 'New conversation', mode: createBody.mode, created_at: '2026-11-25T10:00:00Z', updated_at: '2026-11-25T10:00:00Z', message_count: 0 },
      });
    }
    return route.continue();
  });
  await page.route('**/api/v1/conversations/conv-older*', (route) => route.fulfill({ json: makeDetail(existingOlder) }));
  await page.route('**/api/v1/conversations/conv-new', (route) => {
    if (route.request().method() === 'DELETE') {
      return route.fulfill({ status: 409, json: { code: 'conversation_busy', message: 'Active' } });
    }
    return route.continue();
  });
  await page.route('**/api/v1/answer', async (route) => {
    answerCallConvId = route.request().postDataJSON().conversation_id;
    await answerGate;
    return route.fulfill({
      json: { ...structuredClone(answer), conversation_title: 'IANA Example Domain Rules' },
    });
  });

  await page.goto('/');
  await page.getByRole('textbox', { name: 'Your question' }).fill('Why are example.com and example.org reserved in documentation?');
  await page.getByRole('button', { name: 'Send question' }).click();

  // Frontend must create conversation with title=null (never 197-char raw prompt).
  await expect.poll(() => createBody).not.toBeNull();
  expect(createBody.title).toBeNull();
  await expect.poll(() => answerCallConvId).toBe('conv-new');

  // Cannot delete active generating conversation (menu marks Delete aria-disabled and blocks deletion).
  await page.locator('#header-conv-actions [data-header-menu="conv-new"]').click();
  const activeDeleteBtn = page.locator('#header-conv-actions [data-header-action="delete"]');
  await expect(activeDeleteBtn).toHaveAttribute('aria-disabled', 'true');
  await activeDeleteBtn.click({ force: true });
  await expect(page.locator('#input-error')).toContainText('Cannot delete a conversation while a request or refinement is still running.');

  // User can freely open an existing older conversation while generation runs in background.
  await page.locator('#recent-list [data-recent-id="conv-older"]').click();
  await expect(page.locator('#conversation-title')).toHaveText('Existing Older Chat');
  await expect(page.locator('.message-copy')).toContainText('Answer for Existing Older Chat.');

  // When background answer finishes, Existing Older Chat MUST NOT be overwritten by Conv New's response or title.
  releaseAnswer();
  await page.waitForTimeout(100);
  await expect(page.locator('#conversation-title')).toHaveText('Existing Older Chat');
  await expect(page.locator('.message-copy')).toContainText('Answer for Existing Older Chat.');
  await expect(page.locator('.message-copy')).not.toContainText('reserved for documentation');
});

test('surfaces sidebar click error cleanly instead of failing silently', async ({ page }) => {
  const broken = {
    id: 'conv-err', title: 'Broken Entry', mode: 'chat',
    created_at: '2026-11-20T10:00:00Z', updated_at: '2026-11-20T10:00:00Z', message_count: 2,
  };
  await page.route('**/*', (route) => {
    if (new URL(route.request().url()).hostname !== '127.0.0.1') throw new Error('No external traffic allowed.');
    return route.continue();
  });
  await page.route('**/api/v1/health', (route) => route.fulfill({ json: { status: 'ok' } }));
  await page.route('**/api/v1/conversations?*', (route) => route.fulfill({
    json: { items: [broken], page: 1, page_size: 15, total: 1, has_next: false },
  }));
  await page.route('**/api/v1/conversations/conv-err*', (route) => route.fulfill({ status: 404, json: { code: 'not_found' } }));

  await page.goto('/');
  await page.locator('#recent-list [data-recent-id="conv-err"]').click();
  await expect(page.locator('#recent-error')).toBeVisible();
  await expect(page.locator('#recent-error')).toContainText('no longer available');
});

test('renders numbered recommendations as ordered list and supports single-idea ranking, feedback, and saving', async ({ page }) => {
  const firstIdea = { ...structuredClone(ranked.ranked_ideas[0]), idea_id: 'idea-single-1' };
  const singleRanked = {
    ...structuredClone(ranked),
    ranked_ideas: [firstIdea],
    tradeoffs: [],
    warnings: ['Only 1 distinct grounded idea could be retained from the available sources.'],
  };
  let feedbackBody = null;
  let saveBody = null;

  await page.route('**/*', (route) => {
    if (new URL(route.request().url()).hostname !== '127.0.0.1') throw new Error('No external traffic allowed.');
    return route.continue();
  });
  await page.route('**/api/v1/health', (route) => route.fulfill({ json: { status: 'ok' } }));
  await page.route('**/api/v1/conversations?*', (route) => route.fulfill({
    json: { items: [], page: 1, page_size: 15, total: 0, has_next: false },
  }));
  await page.route('**/api/v1/conversations', (route) => {
    if (route.request().method() === 'POST') {
      const mode = route.request().postDataJSON().mode || 'chat';
      return route.fulfill({
        status: 201,
        json: { id: `conv-${mode}`, title: 'New conversation', mode, created_at: '2026-12-07T09:00:00Z', updated_at: '2026-12-07T09:00:00Z', message_count: 0 },
      });
    }
    return route.continue();
  });
  await page.route('**/api/v1/answer', (route) => route.fulfill({
    json: {
      ...structuredClone(answer),
      answer: '1. **Lead with contrast**: Frame Bali streets early. [E1]\n\n2. **Keep cuts tight**: Match pacing to scenes. [E1]',
      conversation_title: 'Bali Video Pacing Tips',
    },
  }));
  await page.route('**/api/v1/ideas/rank', (route) => route.fulfill({
    json: { ...singleRanked, message_id: 'msg-single', conversation_title: 'Single Travel Concept' },
  }));
  await page.route('**/api/v1/conversations/conv-ideas/messages/msg-single/ideas/*/feedback', (route) => {
    feedbackBody = route.request().postDataJSON();
    return route.fulfill({
      json: {
        id: 'fb-1', conversation_id: 'conv-ideas', message_id: 'msg-single',
        idea_id: singleRanked.ranked_ideas[0].idea_id || 'idea-1',
        rating: feedbackBody.rating, tags: feedbackBody.tags || [], comment: feedbackBody.comment || '',
        created_at: '2026-12-07T09:01:00Z', updated_at: '2026-12-07T09:01:00Z',
      },
    });
  });
  await page.route('**/api/v1/saved-ideas', (route) => {
    if (route.request().method() === 'POST') {
      saveBody = route.request().postDataJSON();
      return route.fulfill({
        status: 201,
        json: {
          id: 'saved-single-1', conversation_id: 'conv-ideas', message_id: 'msg-single',
          revision_id: null, idea_id: saveBody.idea_id, conversation_title: 'Single Travel Concept',
          conversation_available: true, is_revision: false, revision_number: null,
          root_idea_id: saveBody.idea_id, parent_idea_id: null,
          ranked_idea: singleRanked.ranked_ideas[0], feedback: feedbackBody,
          sources: singleRanked.sources, created_at: '2026-12-07T09:02:00Z',
        },
      });
    }
    return route.fulfill({ json: { items: [], page: 1, page_size: 20, total: 0, has_next: false } });
  });

  await page.goto('/');
  await page.getByRole('textbox', { name: 'Your question' }).fill('Top 2 tips for my Bali video');
  await page.getByRole('button', { name: 'Send question' }).click();
  await expect(page.locator('.message-copy ol li')).toHaveCount(2);
  await expect(page.locator('.message-copy ol li').first()).toContainText('Lead with contrast');

  await page.getByRole('button', { name: 'Idea Studio', exact: true }).click();
  await page.getByRole('textbox', { name: 'Your question' }).fill('Generate travel vlog ideas');
  await page.getByRole('button', { name: 'Send question' }).click();
  await expect(page.locator('.idea-response-title')).toHaveText('1 grounded idea. A clearer perspective.');
  await expect(page.locator('.warning')).toContainText('Only 1 distinct grounded idea');
  await expect(page.getByTestId('idea-card')).toHaveCount(1);

  await page.locator('.idea-card').getByRole('button', { name: 'Rate 5 out of 5 stars' }).click();
  await page.locator('.idea-card [data-feedback-action="save"]').click();
  await expect.poll(() => feedbackBody?.rating).toBe(5);

  await page.locator('.idea-card [data-bookmark-idea="idea-single-1"]').click();
  await expect.poll(() => saveBody?.message_id).toBe('msg-single');
  await expect(page.locator('.idea-card [data-bookmark-idea="idea-single-1"]')).toHaveText('Saved ✓');
});
