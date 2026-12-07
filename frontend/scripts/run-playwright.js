import { spawn } from 'node:child_process';
import { once } from 'node:events';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { setTimeout as delay } from 'node:timers/promises';

const frontendDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const port = Number(process.env.STEALLER_TEST_PORT || 5173);
if (!Number.isInteger(port) || port < 1024 || port > 65535) {
  throw new Error('Invalid STEALLER_TEST_PORT.');
}

const baseURL = `http://127.0.0.1:${port}`;
// Own Vite directly: Playwright's Windows webServer teardown uses taskkill,
// which can be denied in restricted local environments and leave Vite orphaned.
const vite = spawn(process.execPath, [
  path.join(frontendDir, 'node_modules', 'vite', 'bin', 'vite.js'), '--port', String(port),
], { cwd: frontendDir, stdio: 'inherit', windowsHide: true });

let viteExited = false;
let viteStartError;
vite.once('error', (error) => { viteStartError = error; viteExited = true; });
vite.once('exit', () => { viteExited = true; });

async function waitForVite() {
  const deadline = Date.now() + 60_000;
  while (Date.now() < deadline) {
    if (viteStartError) throw viteStartError;
    if (viteExited) throw new Error('Vite exited before becoming ready.');
    try {
      const response = await fetch(baseURL);
      if (response.ok) return;
    } catch {
      // Vite is still starting; retry within the existing 60-second startup budget.
    }
    await delay(100);
  }
  throw new Error('Vite did not become ready within 60 seconds.');
}

async function stopVite() {
  if (vite.exitCode !== null || vite.signalCode !== null) return;
  const closed = once(vite, 'close');
  vite.kill();
  await closed;
}

let testProcess;
let interrupted = false;
const interrupt = () => {
  interrupted = true;
  if (testProcess && testProcess.exitCode === null && testProcess.signalCode === null) {
    testProcess.kill();
  }
};

process.on('SIGINT', interrupt);
process.on('SIGTERM', interrupt);

let exitCode = 1;
try {
  await waitForVite();
  testProcess = spawn(process.execPath, [
    path.join(frontendDir, 'node_modules', 'playwright', 'cli.js'), 'test', ...process.argv.slice(2),
  ], { cwd: frontendDir, stdio: 'inherit', windowsHide: true });

  exitCode = await new Promise((resolve) => {
    testProcess.once('error', (error) => {
      console.error(`Could not start Playwright: ${error.message}`);
      resolve(1);
    });
    testProcess.once('close', (code, signal) => resolve(code ?? (signal ? 1 : 0)));
  });
} catch (error) {
  console.error(error.message);
} finally {
  await stopVite();
  process.off('SIGINT', interrupt);
  process.off('SIGTERM', interrupt);
}

process.exitCode = interrupted ? 130 : exitCode;
