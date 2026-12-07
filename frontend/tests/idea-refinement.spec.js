import { test, expect } from '@playwright/test';
import { ranked } from './fixtures.js';

function baseRanked() {
  const clone = structuredClone(ranked);
  clone.message_id = 'msg-1';
  clone.source_ids = ['source-1'];
  clone.ranked_ideas = clone.ranked_ideas.map((item, idx) => ({
    ...item,
    idea_id: idx === 0 ? 'idea-orig-1' : `legacy-${String(idx).padStart(29, '0')}`,
  }));
  return clone;
}

test('Improve idea uses saved feedback, compares original vs revision, supports repeated refinement and revision feedback', async ({ page }) => {
  const refineRequests = [];
  const revisions = [];
  const feedbackMap = new Map();
  const initialRanked = baseRanked();

  const savedFeedback = {
    id: 'fb-orig-1', conversation_id: 'conv-ref-1', message_id: 'msg-1', idea_id: 'idea-orig-1',
    rating: 4, tags: ['Too complex'], comment: 'Make setup faster.',
    created_at: '2026-12-07T00:01:00Z', updated_at: '2026-12-07T00:01:00Z',
  };
  feedbackMap.set('idea-orig-1', savedFeedback);

  await page.route('**/*', (route) => {
    if (new URL(route.request().url()).hostname !== '127.0.0.1') throw new Error('No external network.');
    return route.continue();
  });
  await page.route('**/api/v1/health', (route) => route.fulfill({ json: { status: 'ok' } }));
  await page.route('**/api/v1/sources?*', (route) => route.fulfill({
    json: {
      items: [{ id: 'source-1', source_type: 'youtube', title: 'Example Domains', original_url: 'https://www.youtube.com/watch?v=AbCdEfGh_12', status: 'completed', created_at: '2026-11-20T10:00:00Z', latest_version: 1, indexed_chunk_count: 3, last_error_code: null }],
      page: 1, page_size: 100, total: 1, has_next: false,
    },
  }));

  await page.route(/\/api\/v1\/conversations(?:\/|\?|$)/, (route) => {
    const url = new URL(route.request().url());
    const method = route.request().method();
    if (url.pathname === '/api/v1/conversations' && method === 'GET') {
      return route.fulfill({
        json: {
          items: [{ id: 'conv-ref-1', title: 'Refinement session', mode: 'ideas', created_at: '2026-12-07T00:00:00Z', updated_at: '2026-12-07T00:05:00Z', message_count: 2 }],
          page: 1, page_size: 20, total: 1, has_next: false,
        },
      });
    }
    if (url.pathname === '/api/v1/conversations/conv-ref-1' && method === 'GET') {
      return route.fulfill({
        json: {
          id: 'conv-ref-1', title: 'Refinement session', mode: 'ideas',
          created_at: '2026-12-07T00:00:00Z', updated_at: '2026-12-07T00:05:00Z', message_count: 2,
          messages: [
            { id: 'u1', conversation_id: 'conv-ref-1', role: 'user', content: 'Generate ideas', created_at: '2026-12-07T00:00:00Z', completion_status: 'completed', result: null, source_refs: null },
            { id: 'msg-1', conversation_id: 'conv-ref-1', role: 'assistant', content: '3 ideas', created_at: '2026-12-07T00:05:00Z', completion_status: 'completed', result: initialRanked, source_refs: initialRanked.sources },
          ],
          idea_feedback: [...feedbackMap.values()],
          idea_revisions: revisions,
          message_page: 1, message_page_size: 100, total_messages: 2, has_older_messages: false,
        },
      });
    }
    const refineMatch = /^\/api\/v1\/conversations\/conv-ref-1\/messages\/msg-1\/ideas\/([^/]+)\/refine$/.exec(url.pathname);
    if (refineMatch && method === 'POST') {
      const parentIdeaId = refineMatch[1];
      const body = route.request().postDataJSON();
      refineRequests.push({ parentIdeaId, body });
      const revNumber = revisions.length + 1;
      const revId = `rev-${revNumber}`;
      const baseItem = structuredClone(initialRanked.ranked_ideas[0]);
      // Honest score: rev1 drops slightly to 4.00, rev2 evaluates to 4.67.
      baseItem.idea_id = revId;
      baseItem.aggregate_score = revNumber === 1 ? 4.0 : 4.67;
      baseItem.idea.title = revNumber === 1 ? 'Single-command linter script' : 'Zero-config domain CLI linter';
      baseItem.idea.description = `Improved description v${revNumber}.`;
      const rev = {
        id: revId,
        conversation_id: 'conv-ref-1',
        parent_message_id: 'msg-1',
        parent_idea_id: parentIdeaId,
        root_idea_id: 'idea-orig-1',
        revision_number: revNumber,
        instruction: body.instruction,
        source_ids: Object.hasOwn(body, 'source_ids') ? body.source_ids : ['source-1'],
        feedback_snapshot: feedbackMap.has(parentIdeaId) ? {
          rating: feedbackMap.get(parentIdeaId).rating,
          tags: feedbackMap.get(parentIdeaId).tags,
          comment: feedbackMap.get(parentIdeaId).comment,
        } : null,
        ranked_idea: baseItem,
        sources: initialRanked.sources,
        retrieved_context: initialRanked.retrieved_context,
        score_scale: initialRanked.score_scale,
        weights: initialRanked.weights,
        decision_support_note: initialRanked.decision_support_note,
        diagnostics: {},
        created_at: '2026-12-07T00:06:00Z',
      };
      revisions.push(rev);
      return route.fulfill({ json: { success: true, status: 'refined', revision: rev, source_ids: rev.source_ids, limitation: null, warnings: [], error_code: null, diagnostics: {} } });
    }
    const fbMatch = /^\/api\/v1\/conversations\/conv-ref-1\/messages\/msg-1\/ideas\/([^/]+)\/feedback$/.exec(url.pathname);
    if (fbMatch && method === 'PUT') {
      const ideaId = fbMatch[1];
      const body = route.request().postDataJSON();
      const record = {
        id: `fb-${ideaId}`, conversation_id: 'conv-ref-1', message_id: 'msg-1', idea_id: ideaId,
        rating: body.rating ?? null, tags: body.tags || [], comment: body.comment ?? null,
        created_at: '2026-12-07T00:07:00Z', updated_at: '2026-12-07T00:07:00Z',
      };
      feedbackMap.set(ideaId, record);
      return route.fulfill({ json: record });
    }
    throw new Error(`Unexpected request: ${method} ${url.pathname}`);
  });

  await page.goto('/');
  await page.getByRole('button', { name: 'Conversation History' }).click();
  await page.locator('.history-open', { hasText: 'Refinement session' }).click();

  const card = page.locator('[data-idea-id="idea-orig-1"]');
  await expect(card.locator('.aggregate strong')).toHaveText('4.33');

  // Open Improve idea panel on original card -> saved feedback summary is displayed.
  await card.locator('[data-refine-open="idea-orig-1"]').click();
  await expect(card.locator('.refine-panel .refine-feedback-summary')).toContainText('4 / 5 stars');
  await expect(card.locator('.refine-panel .refine-feedback-summary')).toContainText('Make setup faster.');

  // Source selection override: selecting empty picker selection blocks refinement cleanly.
  await page.locator('#source-picker-toggle').click();
  await page.locator('[data-source-action="clear-all"]').click();
  await card.locator('[data-refine-sources]').selectOption('picker');
  await expect(card.locator('[data-refine-action="submit"]')).toBeDisabled();
  await card.locator('[data-refine-sources]').selectOption('parent');

  // Generate Revision 1 inheriting parent source_ids (omitted in POST body).
  await card.locator('[data-refine-instruction]').fill('Use one zero-dependency script.');
  await card.locator('[data-refine-action="submit"]').click();

  await expect(card.locator('.revision-card')).toHaveAttribute('data-revision-id', 'rev-1');
  await expect(card.locator('.revision-card h4')).toHaveText('Single-command linter script');
  // Original AI score stays 4.33 while Revision 1 shows honest 4.00 and -0.33 delta.
  await expect(card.locator('.aggregate strong')).toHaveText('4.33');
  await expect(card.locator('.revision-score strong')).toHaveText('4.00');
  await expect(card.locator('.revision-score small')).toContainText('-0.33 vs. original');
  await expect(card.locator('.revision-compare')).toContainText('Documentation linter');
  await expect(card.locator('.revision-compare')).toContainText('Single-command linter script');
  expect(refineRequests[0].parentIdeaId).toBe('idea-orig-1');
  expect(Object.hasOwn(refineRequests[0].body, 'source_ids')).toBe(false);

  // Rate Revision 1 itself.
  const revFbHost = card.locator('.revision-card [data-feedback-host="rev-1"]');
  await revFbHost.getByRole('button', { name: 'Rate 5 out of 5 stars' }).click();
  await revFbHost.getByRole('button', { name: 'Good potential' }).click();
  await revFbHost.locator('[data-feedback-action="save"]').click();
  await expect(revFbHost.locator('.feedback-saved-pill')).toHaveText('Saved');

  // Repeated refinement ("Refine further") targeting rev-1 with explicit "Use entire library" (source_ids: null).
  await card.locator('[data-refine-open="rev-1"]').click();
  await expect(card.locator('.refine-panel .refine-feedback-summary')).toContainText('5 / 5 stars');
  await card.locator('[data-refine-sources]').selectOption('all');
  await card.locator('[data-refine-instruction]').fill('Package as CLI.');
  await card.locator('[data-refine-action="submit"]').click();

  await expect(card.locator('.revision-card')).toHaveAttribute('data-revision-id', 'rev-2');
  await expect(card.locator('.revision-card h4')).toHaveText('Zero-config domain CLI linter');
  expect(refineRequests[1]).toEqual({
    parentIdeaId: 'rev-1',
    body: { instruction: 'Package as CLI.', source_ids: null },
  });

  // Switch revision tab back to v1 and confirm original + revisions + feedback survive page reload & resume.
  await card.locator('[data-revision-select="rev-1"]').click();
  await expect(card.locator('.revision-card')).toHaveAttribute('data-revision-id', 'rev-1');

  await page.reload();
  await page.getByRole('button', { name: 'Conversation History' }).click();
  await page.locator('.history-open', { hasText: 'Refinement session' }).click();
  const resumedCard = page.locator('[data-idea-id="idea-orig-1"]');
  await expect(resumedCard.locator('.revision-tab')).toHaveCount(2);
  await expect(resumedCard.locator('.revision-card')).toHaveAttribute('data-revision-id', 'rev-2');
  await resumedCard.locator('[data-revision-select="rev-1"]').click();
  await expect(resumedCard.locator('.revision-card [data-feedback-host="rev-1"] .feedback-stars-display')).toContainText('5 / 5');
});
