import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { createRequire } from 'node:module';

const root = fileURLToPath(new URL('..', import.meta.url));
const facade = path.join(root, 'browser_frame_limiter.mjs');
const fixtureCanonical = path.join(root, 'tests/fixtures/docich/lib/browser_frame_limiter.cjs');

function makeDocichRoot() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'docich-frame-limiter-'));
  fs.mkdirSync(path.join(dir, 'lib'), { recursive: true });
  fs.copyFileSync(fixtureCanonical, path.join(dir, 'lib', 'browser_frame_limiter.cjs'));
  return dir;
}

function runProbe(env) {
  const source = `
    import { installAnimationFrameLimit } from ${JSON.stringify(facade)};
    globalThis.window = {
      requestAnimationFrame() { return 1; },
      cancelAnimationFrame() {},
      setTimeout() { return 1; },
      clearTimeout() {},
      performance: { now: () => 0 },
    };
    installAnimationFrameLimit({ renderFps: 30 });
    console.log(window.__sorenRenderStats.limitedToFps);
  `;
  return spawnSync(process.execPath, ['--input-type=module', '--eval', source], {
    env: { ...process.env, ...env },
    encoding: 'utf8',
  });
}

test('browser frame limiter delegates to the docich canonical implementation', () => {
  const docichRoot = makeDocichRoot();
  const result = runProbe({ DOCICH_ROOT: docichRoot });
  assert.equal(result.status, 0, result.stderr);
  assert.equal(result.stdout.trim(), '30');
});

test('browser frame limiter fails closed when the canonical target is missing', () => {
  const docichRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'docich-frame-limiter-empty-'));
  const result = runProbe({ DOCICH_ROOT: docichRoot });
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /docich delegation target unavailable or failed validation/);
});

test('browser frame limiter rejects symlink escapes outside DOCICH_ROOT', () => {
  const docichRoot = makeDocichRoot();
  const outside = fs.mkdtempSync(path.join(os.tmpdir(), 'docich-frame-limiter-outside-'));
  const outsideTarget = path.join(outside, 'browser_frame_limiter.cjs');
  fs.copyFileSync(fixtureCanonical, outsideTarget);
  fs.rmSync(path.join(docichRoot, 'lib', 'browser_frame_limiter.cjs'));
  fs.symlinkSync(outsideTarget, path.join(docichRoot, 'lib', 'browser_frame_limiter.cjs'));
  const result = runProbe({ DOCICH_ROOT: docichRoot });
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /docich delegation target unavailable or failed validation/);
});

test('facade does not retain the browser-limiter implementation body', () => {
  const source = fs.readFileSync(facade, 'utf8');
  assert.equal(source.includes('__sorenRenderStats'), false);
  assert.equal(source.includes('PAUSE_POLL_MS'), false);
});


test('facade serialization preserves the canonical self-contained browser function', async () => {
  process.env.DOCICH_ROOT = fileURLToPath(new URL('./fixtures/docich', import.meta.url));
  const { installAnimationFrameLimit } = await import('../browser_frame_limiter.mjs');
  const require = createRequire(import.meta.url);
  const canonical = require(fixtureCanonical);
  assert.equal(String(installAnimationFrameLimit), String(canonical.installAnimationFrameLimit));
  assert.match(String(installAnimationFrameLimit), /__sorenRenderStats/);
  assert.doesNotMatch(String(installAnimationFrameLimit), /loadBrowserFrameLimiterDelegate/);
});
