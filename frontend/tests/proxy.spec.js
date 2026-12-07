import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { test, expect } from '@playwright/test';
import { createServer, preview } from 'vite';

const frontendDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const SOURCE_ID = '25cd15b5-9e2e-4675-bb7c-c78ae84e35c1';
const DOC_ID = 'doc-2';
const CONV_ID = '0964e792-8829-4c0d-8985-b2a030a1b6fa';
const MSG_ID = '7a541b40-4f6a-4f97-b27b-8e55776348b9';
const IDEA_ID = 'legacy-0123456789abcdef0123456789abc';

function rawRequest(port, { method = 'GET', reqPath, headers = {} }) {
  return new Promise((resolve, reject) => {
    const req = http.request({ host: '127.0.0.1', port, method, path: reqPath, headers }, (res) => {
      const chunks = [];
      res.on('data', (chunk) => chunks.push(chunk));
      res.on('end', () => resolve({ status: res.statusCode, body: Buffer.concat(chunks).toString('utf8') }));
    });
    req.on('error', reject);
    req.end();
  });
}

async function withMockProxy(mode, fn) {
  const received = [];
  const upstream = http.createServer((req, res) => {
    received.push({ method: req.method, url: req.url });
    res.writeHead(200, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify({ method: req.method, url: req.url }));
  });
  await new Promise((resolve) => upstream.listen(0, '127.0.0.1', resolve));
  const upstreamPort = upstream.address().port;

  const previousTarget = process.env.STEALLER_API_BASE_URL;
  process.env.STEALLER_API_BASE_URL = `http://127.0.0.1:${upstreamPort}`;
  let viteServer;
  try {
    if (mode === 'dev') {
      viteServer = await createServer({
        root: frontendDir,
        configFile: path.join(frontendDir, 'vite.config.js'),
        server: { port: 0, strictPort: false },
        logLevel: 'silent',
      });
      await viteServer.listen();
      const port = viteServer.httpServer.address().port;
      await fn({ port, received });
    } else {
      viteServer = await preview({
        root: frontendDir,
        configFile: path.join(frontendDir, 'vite.config.js'),
        preview: { port: 0, strictPort: false },
        logLevel: 'silent',
      });
      const port = viteServer.httpServer.address().port;
      await fn({ port, received });
    }
  } finally {
    if (previousTarget === undefined) delete process.env.STEALLER_API_BASE_URL;
    else process.env.STEALLER_API_BASE_URL = previousTarget;
    if (viteServer) {
      if (typeof viteServer.close === 'function') await viteServer.close();
      else await new Promise((resolve) => viteServer.httpServer.close(resolve));
    }
    await new Promise((resolve) => upstream.close(resolve));
  }
}

const ALLOWED_CASES = [
  ['GET', '/api/v1/health'],
  ['POST', '/api/v1/answer'],
  ['POST', '/api/v1/ideas/rank'],
  ['POST', '/api/v1/sources/webpage'],
  ['POST', '/api/v1/sources/youtube'],
  ['GET', '/api/v1/sources?page=1&page_size=10&sort_by=added_at&sort_order=desc'],
  ['GET', `/api/v1/sources/${SOURCE_ID}`],
  ['PATCH', `/api/v1/sources/${SOURCE_ID}`],
  ['DELETE', `/api/v1/sources/${SOURCE_ID}`],
  ['GET', `/api/v1/sources/${SOURCE_ID}/documents?page=1&page_size=20`],
  ['GET', `/api/v1/sources/${SOURCE_ID}/documents/${DOC_ID}/preview?offset=0&limit=2000`],
  ['GET', `/api/v1/sources/${SOURCE_ID}/chunks?page=1&page_size=10&document_id=${DOC_ID}`],
  ['GET', '/api/v1/conversations?page=1&page_size=20&mode=chat'],
  ['POST', '/api/v1/conversations'],
  ['GET', `/api/v1/conversations/${CONV_ID}?message_page=1&page_size=100`],
  ['PATCH', `/api/v1/conversations/${CONV_ID}`],
  ['DELETE', `/api/v1/conversations/${CONV_ID}`],
  ['POST', `/api/v1/conversations/${CONV_ID}/cancel`],
  ['PUT', `/api/v1/conversations/${CONV_ID}/messages/${MSG_ID}/ideas/${IDEA_ID}/feedback`],
  ['DELETE', `/api/v1/conversations/${CONV_ID}/messages/${MSG_ID}/ideas/${IDEA_ID}/feedback`],
  ['POST', `/api/v1/conversations/${CONV_ID}/messages/${MSG_ID}/ideas/${IDEA_ID}/refine`],
  ['GET', '/api/v1/saved-ideas?page=1&sort_by=saved_at&sort_order=desc'],
  ['POST', '/api/v1/saved-ideas'],
  ['DELETE', `/api/v1/saved-ideas/${CONV_ID}`],
  ['GET', '/api/v1/sources/webpage-1'],
];

const REJECTED_CASES = [
  // Unsupported methods on valid paths
  ['POST', '/api/v1/health'],
  ['GET', '/api/v1/answer'],
  ['GET', '/api/v1/ideas/rank'],
  ['POST', '/api/v1/sources'],
  ['POST', `/api/v1/sources/${SOURCE_ID}`],
  ['DELETE', '/api/v1/conversations'],
  ['GET', `/api/v1/conversations/${CONV_ID}/cancel`],
  ['POST', `/api/v1/sources/${SOURCE_ID}/documents`],
  // Reserved ingestion identifiers with unsupported methods, query strings, or nested routes
  ['GET', '/api/v1/sources/webpage'],
  ['GET', '/api/v1/sources/youtube'],
  ['GET', '/api/v1/sources/webpage?page=1'],
  ['GET', '/api/v1/sources/youtube?page=1'],
  ['PATCH', '/api/v1/sources/webpage'],
  ['DELETE', '/api/v1/sources/youtube'],
  ['GET', '/api/v1/sources/webpage/documents'],
  ['GET', '/api/v1/sources/youtube/documents?page=1'],
  ['GET', '/api/v1/sources/webpage/documents/doc-1/preview'],
  ['GET', '/api/v1/sources/youtube/chunks'],
  // Unknown routes and unexpected nested paths
  ['GET', '/api/chat'],
  ['GET', '/api/v1/unknown'],
  ['GET', `/api/v1/sources/${SOURCE_ID}/extra`],
  ['GET', `/api/v1/sources/${SOURCE_ID}/documents/${DOC_ID}`],
  ['GET', `/api/v1/sources/${SOURCE_ID}/documents/${DOC_ID}/preview/extra`],
  ['GET', `/api/v1/conversations/${CONV_ID}/messages`],
  ['GET', `/api/v1/conversations/${CONV_ID}/messages/${MSG_ID}/ideas/${IDEA_ID}/feedback`],
  ['POST', `/api/v1/conversations/${CONV_ID}/messages/${MSG_ID}/ideas/${IDEA_ID}/feedback`],
  ['PUT', `/api/v1/conversations/${CONV_ID}/messages/${MSG_ID}/ideas/${'c'.repeat(65)}/feedback`],
  ['PUT', `/api/v1/conversations/${CONV_ID}/messages/${MSG_ID}/ideas/bad%2Fid/feedback`],
  ['GET', `/api/v1/conversations/${CONV_ID}/messages/${MSG_ID}/ideas/${IDEA_ID}/refine`],
  ['POST', `/api/v1/conversations/${CONV_ID}/messages/${MSG_ID}/ideas/${'c'.repeat(65)}/refine`],
  ['DELETE', '/api/v1/saved-ideas'],
  ['GET', `/api/v1/saved-ideas/${CONV_ID}`],
  ['PUT', `/api/v1/saved-ideas/${CONV_ID}`],
  ['DELETE', `/api/v1/saved-ideas/${'d'.repeat(37)}`],
  // Malformed paths, encoded separators, traversal segments, and oversize IDs (>36 chars)
  ['GET', '/api/v1/sources/..'],
  ['GET', '/api/v1/sources/%2e%2e'],
  ['GET', '/api/v1/sources/abc%2Fdef'],
  ['GET', '/api/v1/sources/abc%5Cdef'],
  ['GET', '/api/v1/sources//123'],
  ['GET', `/api/v1/sources/${SOURCE_ID}/`],
  ['GET', '/api/v1/sources/a\\b'],
  ['GET', '/api/v1/sources?page=1#frag'],
  ['GET', `/api/v1/sources/${'a'.repeat(37)}`],
  ['GET', `/api/v1/conversations/${'b'.repeat(37)}`],
];

for (const mode of ['dev', 'preview']) {
  test(`proxy forwards all 18 routes with query strings and enforces boundary in ${mode} mode`, async () => {
    await withMockProxy(mode, async ({ port, received }) => {
      for (const [method, reqPath] of ALLOWED_CASES) {
        const res = await rawRequest(port, { method, reqPath });
        expect(res.status, `${method} ${reqPath}`).toBe(200);
        expect(JSON.parse(res.body)).toEqual({ method, url: reqPath });
      }
      expect(received.length).toBe(ALLOWED_CASES.length);
      received.length = 0;

      for (const [method, reqPath] of REJECTED_CASES) {
        const res = await rawRequest(port, { method, reqPath });
        const allowedRejection = reqPath.includes('#') || reqPath.includes('\\') ? [400, 404] : [404];
        expect(allowedRejection, `${method} ${reqPath} -> ${res.status}`).toContain(res.status);
      }

      const badHost = await rawRequest(port, {
        method: 'GET', reqPath: '/api/v1/sources', headers: { Host: 'evil.example' },
      });
      expect(badHost.status).toBe(403);

      const badOrigin = await rawRequest(port, {
        method: 'POST', reqPath: '/api/v1/conversations', headers: { Origin: 'https://evil.example' },
      });
      expect(badOrigin.status).toBe(403);

      expect(received).toEqual([]);
    });
  });
}
