import { defineConfig, loadEnv } from 'vite';

const ID_PATTERN = '[A-Za-z0-9][A-Za-z0-9_-]{0,35}';
const IDEA_ID_PATTERN = '[A-Za-z0-9][A-Za-z0-9_-]{0,63}';
const SOURCE_ID_PATTERN = `(?!webpage(?![A-Za-z0-9_-])|youtube(?![A-Za-z0-9_-]))${ID_PATTERN}`;

export const API_ROUTE_RULES = [
  { methods: ['GET'], path: '/api/v1/health' },
  { methods: ['POST'], path: '/api/v1/answer' },
  { methods: ['POST'], path: '/api/v1/ideas/rank' },
  { methods: ['POST'], path: '/api/v1/sources/(?:webpage|youtube)' },
  { methods: ['GET'], path: '/api/v1/sources' },
  { methods: ['GET', 'PATCH', 'DELETE'], path: `/api/v1/sources/${SOURCE_ID_PATTERN}` },
  { methods: ['GET'], path: `/api/v1/sources/${SOURCE_ID_PATTERN}/documents` },
  { methods: ['GET'], path: `/api/v1/sources/${SOURCE_ID_PATTERN}/documents/${ID_PATTERN}/preview` },
  { methods: ['GET'], path: `/api/v1/sources/${SOURCE_ID_PATTERN}/chunks` },
  { methods: ['GET', 'POST'], path: '/api/v1/conversations' },
  { methods: ['GET', 'PATCH', 'DELETE'], path: `/api/v1/conversations/${ID_PATTERN}` },
  { methods: ['POST'], path: `/api/v1/conversations/${ID_PATTERN}/cancel` },
  { methods: ['PUT', 'DELETE'], path: `/api/v1/conversations/${ID_PATTERN}/messages/${ID_PATTERN}/ideas/${IDEA_ID_PATTERN}/feedback` },
  { methods: ['POST'], path: `/api/v1/conversations/${ID_PATTERN}/messages/${ID_PATTERN}/ideas/${IDEA_ID_PATTERN}/refine` },
  { methods: ['GET', 'POST'], path: '/api/v1/saved-ideas' },
  { methods: ['DELETE'], path: `/api/v1/saved-ideas/${ID_PATTERN}` },
].map((rule) => ({ ...rule, pattern: new RegExp(`^${rule.path}$`) }));

const PROXY_PATTERN = `^(?:${API_ROUTE_RULES.map((rule) => rule.path).join('|')})(?:\\?[^#]*)?$`;

export function isAllowedApiRequest(rawUrl, method) {
  if (typeof rawUrl !== 'string' || !rawUrl.startsWith('/') || rawUrl.includes('#') || rawUrl.includes('\\')) {
    return false;
  }
  const queryIndex = rawUrl.indexOf('?');
  const pathname = queryIndex === -1 ? rawUrl : rawUrl.slice(0, queryIndex);
  return API_ROUTE_RULES.some((rule) => rule.methods.includes(method) && rule.pattern.test(pathname));
}

export function apiTarget(value) {
  const url = new URL(value);
  if (url.protocol !== 'http:' || url.hostname !== '127.0.0.1' ||
      url.username || url.password || url.pathname !== '/' || url.search || url.hash) {
    throw new Error('STEALLER_API_BASE_URL must be an http://127.0.0.1:<port> origin.');
  }
  return url.origin;
}

// Keep the local demo proxy from becoming a general-purpose API/file proxy.
function localBoundary() {
  const attach = (server) => { server.middlewares.use((req, res, next) => {
    const port = req.socket.localPort;
    const hosts = [`127.0.0.1:${port}`, `localhost:${port}`];
    const origin = req.headers.origin;
    if (!hosts.includes(req.headers.host) ||
        (origin && !hosts.some((host) => origin === `http://${host}`))) {
      res.writeHead(403).end('Local workspace only.');
      return;
    }
    if (req.url.startsWith('/api')) {
      if (!isAllowedApiRequest(req.url, req.method)) {
        res.writeHead(404).end('Unknown workspace endpoint.');
        return;
      }
    }
    next();
  }); };
  return { name: 'local-workspace-boundary', configureServer: attach, configurePreviewServer: attach };
}

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '');
  const target = apiTarget(env.STEALLER_API_BASE_URL || 'http://127.0.0.1:8000');
  const proxy = { [PROXY_PATTERN]: {
    target, changeOrigin: true, proxyTimeout: 1_800_000, timeout: 1_800_000,
  } };
  return {
    plugins: [localBoundary()],
    server: { host: '127.0.0.1', port: 5173, strictPort: true, cors: false, proxy },
    preview: { host: '127.0.0.1', port: 4173, strictPort: true, cors: false, proxy },
  };
});
