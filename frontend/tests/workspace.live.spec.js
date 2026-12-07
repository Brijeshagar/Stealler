import { test, expect } from '@playwright/test';

test('real browser → FastAPI → retrieval → Ollama → answer and ranked ideas', async ({ page, baseURL }) => {
  const errors = [];
  const browserRequests = [];
  page.on('pageerror', (error) => errors.push(error.message));
  page.on('request', (request) => browserRequests.push(request.url()));
  await page.goto('/');
  await expect(page.getByText('Ready to use', { exact: true })).toBeVisible({ timeout: 180000 });
  await page.screenshot({ path: 'test-results/live/workspace-empty.png', fullPage: true });

  const answerResponse = page.waitForResponse('**/api/v1/answer', { timeout: 610000 });
  const input = page.getByRole('textbox', { name: 'Your question' });
  await input.fill(process.env.STEALLER_LIVE_QUESTION || 'Why are example.com and example.org reserved, and can I register them?');
  await input.press('Enter');
  await expect(page.getByText('Preparing your grounded answer…')).toBeVisible();
  const response = await answerResponse;
  const answer = await response.json();
  expect(response.status(), JSON.stringify(answer)).toBe(200);
  expect(answer.success).toBe(true);
  expect(answer.status).toBe('answered');
  expect(answer.diagnostics.llm.provider).toBe('ollama');
  expect(answer.diagnostics.embedding.provider).toBe('sentence-transformers');
  expect(answer.sources.length).toBeGreaterThan(0);
  await expect(page.locator('.message-copy')).toContainText(answer.answer.split(' [E')[0]);
  await page.locator('#toggle-sources').click();
  await expect(page.locator('[data-section="retrieved"] .source-card')).toHaveCount(answer.retrieved_context.length);
  await page.getByRole('button', { name: `Inspect evidence ${answer.sources[0].evidence_id}` }).first().click();
  expect(await page.locator('[data-evidence] blockquote').first().textContent()).toBe(answer.sources[0].quote);
  await page.screenshot({ path: 'test-results/live/workspace-answer.png', fullPage: true });

  await page.getByRole('button', { name: 'Idea Studio', exact: true }).click();
  const rankingResponse = page.waitForResponse('**/api/v1/ideas/rank', { timeout: 610000 });
  await page.getByRole('textbox', { name: 'Your question' }).fill(process.env.STEALLER_LIVE_IDEA_QUESTION || 'Generate and rank three distinct applications of the IANA example-domain guidance: a documentation linter, a classroom exercise, and a production dependency monitor.');
  await page.getByRole('button', { name: 'Send question' }).click();
  const rankedResponse = await rankingResponse;
  const result = await rankedResponse.json();
  expect(rankedResponse.status(), JSON.stringify(result)).toBe(200);
  expect(result.success).toBe(true);
  expect(result.status).toBe('ranked');
  expect(result.diagnostics.llm.provider).toBe('ollama');
  expect(result.ranked_ideas.length).toBeGreaterThanOrEqual(2);
  await expect(page.getByTestId('idea-card')).toHaveCount(result.ranked_ideas.length);
  for (const [index, idea] of result.ranked_ideas.entries()) {
    const card = page.getByTestId('idea-card').nth(index);
    await expect(card.locator('.aggregate strong')).toHaveText(idea.aggregate_score.toFixed(2));
    await expect(card.locator('.rank-badge')).toHaveText(`#${idea.rank}`);
    for (const [key, label] of [['novelty', 'Originality'], ['feasibility', 'Ease of implementation'], ['value_impact', 'Potential impact']]) {
      await expect(card.getByRole('meter', { name: `${label} for ${idea.idea.title}` })).toHaveAttribute('value', String(idea[key].score));
    }
  }
  await page.locator('#toggle-sources').click();
  await page.locator('[data-section="tradeoffs"] > summary').click();
  await expect(page.locator('[data-section="tradeoffs"]')).toContainText(result.tradeoffs.length ? result.tradeoffs[0].explanation : 'No significant score-based trade-off identified.');
  await page.getByTestId('idea-card').first().getByText('Rationale & evaluation', { exact: true }).click();
  await expect(page.getByTestId('idea-card').first()).toContainText(result.ranked_ideas[0].novelty.explanation);
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.screenshot({ path: 'test-results/live/workspace-ranked.png', fullPage: true });
  await page.screenshot({ path: 'test-results/live/workspace-desktop.png' });
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.screenshot({ path: 'test-results/live/workspace-mobile.png', fullPage: true });
  expect(errors).toEqual([]);
  expect(browserRequests.every((url) => new URL(url).origin === baseURL)).toBe(true);
  console.log(JSON.stringify({ answer: answer.status, ideas: result.ranked_ideas.length, ranking: result.status,
    model: result.diagnostics.llm.model, scores: result.ranked_ideas.map((item) => item.aggregate_score),
    evidence: result.sources.length, tradeoffs: result.tradeoffs.length, browserErrors: errors.length }));
});
