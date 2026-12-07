import { test, expect } from '@playwright/test';

test('real URL-only ingestion, reuse, then stored evidence through FastAPI and Ollama', async ({ page, baseURL }) => {
  const browserErrors = [];
  const requests = [];
  page.on('pageerror', (error) => browserErrors.push(error.message));
  page.on('request', (request) => requests.push(request.url()));
  const url = 'https://www.iana.org/help/example-domains';
  await page.goto('/');
  await expect(page.getByText('Ready to use', { exact: true })).toBeVisible({ timeout: 180000 });
  const ingestionResponse = page.waitForResponse('**/api/v1/sources/webpage', { timeout: 610000 });
  await page.getByRole('textbox', { name: 'Your question' }).fill(url);
  await page.getByRole('button', { name: 'Send question' }).click();
  const response = await ingestionResponse;
  const stored = await response.json();
  expect(response.status(), JSON.stringify(stored)).toBe(200);
  expect(stored.ready_for_questions).toBe(true);
  expect(stored.integrity_verified).toBe(true);
  expect(stored.compression_algorithm).toBe('zlib');
  expect(stored.chunk_count).toBeGreaterThan(0);
  await expect(page.getByText('Your source is ready.', { exact: false })).toBeVisible();
  expect(requests.filter((request) => request.endsWith('/answer'))).toEqual([]);

  const reuseResponse = page.waitForResponse('**/api/v1/sources/webpage', { timeout: 610000 });
  const answerResponse = page.waitForResponse('**/api/v1/answer', { timeout: 610000 });
  const question = 'Why are example.com and example.org reserved, and can I register them?';
  await page.getByRole('textbox', { name: 'Your question' }).fill(`${question} ${url}`);
  await page.getByRole('button', { name: 'Send question' }).click();
  const reused = await (await reuseResponse).json();
  expect(reused.document_id).toBe(stored.document_id);
  expect(reused.reused_document).toBe(true);
  const answerHttp = await answerResponse;
  expect(answerHttp.request().postDataJSON()).toMatchObject({ text: question, original_message: question });
  const answer = await answerHttp.json();
  expect(answerHttp.status(), JSON.stringify(answer)).toBe(200);
  expect(answer.status).toBe('answered');
  expect(answer.diagnostics.llm.provider).toBe('ollama');
  expect(answer.diagnostics.embedding.provider).toBe('sentence-transformers');
  expect(answer.sources.some((source) => source.document_id === stored.document_id)).toBe(true);
  await page.getByRole('button', { name: `Inspect evidence ${answer.sources[0].evidence_id}` }).first().click();
  expect(await page.locator('[data-evidence] blockquote').first().textContent()).toBe(answer.sources[0].quote);
  await page.screenshot({ path: 'test-results/live/ingested-source-answer.png', fullPage: true });
  expect(requests.every((request) => new URL(request).origin === baseURL)).toBe(true);
  expect(browserErrors).toEqual([]);
  console.log(JSON.stringify({ source: stored.source_id, document: stored.document_id,
    newlyCreated: !stored.reused_source, chunks: stored.chunk_count, beforeBytes: stored.uncompressed_bytes,
    compressedBytes: stored.compressed_bytes, reused: reused.reused_document, answer: answer.status,
    model: answer.diagnostics.llm.model, citations: answer.sources.length, browserErrors: browserErrors.length }));
});
