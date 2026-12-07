import { defineConfig } from '@playwright/test';

const port = Number(process.env.STEALLER_TEST_PORT || 5173);
if (!Number.isInteger(port) || port < 1024 || port > 65535) throw new Error('Invalid STEALLER_TEST_PORT.');
const baseURL = `http://127.0.0.1:${port}`;

// Explicitly invoked only: no route mocks, real existing FastAPI/Ollama required.
export default defineConfig({
  testDir: './tests', testMatch: '**/*.live.spec.js', workers: 1,
  timeout: 1_200_000, expect: { timeout: 10000 },
  reporter: [['list'], ['json', { outputFile: 'test-results/live/report.json' }]],
  outputDir: 'test-results/live',
  use: {
    baseURL,
    channel: process.env.PLAYWRIGHT_CHANNEL || (process.platform === 'win32' ? 'msedge' : 'chromium'),
    viewport: { width: 1440, height: 1000 },
    // Live traces contain private evidence. Save only the requested screenshots.
    trace: 'off', screenshot: 'only-on-failure',
  },
});
