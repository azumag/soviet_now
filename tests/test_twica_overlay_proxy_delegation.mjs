import { test, beforeEach } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { spawnSync } from 'node:child_process';

const require = createRequire(import.meta.url);
const fixtureRoot = fileURLToPath(new URL('./fixtures/docich', import.meta.url));
const fixtureCanonical = path.join(fixtureRoot, 'lib', 'twica_overlay_proxy.cjs');
const facadePath = fileURLToPath(new URL('../lib/twica_overlay_proxy.mjs', import.meta.url));

function runNode(source, env = {}) {
  return spawnSync(process.execPath, ['--input-type=module', '-e', source], {
    encoding: 'utf8',
    env: { ...process.env, ...env },
  });
}

beforeEach(() => {
  assert.ok(fs.statSync(fixtureCanonical).isFile());
});

test('facade delegates URL rewriting and proxy startup to the canonical implementation', async () => {
  const { rewriteTwicaOverlayUrl, startTwicaOverlayProxy } = await import('../lib/twica_overlay_proxy.mjs');
  const canonical = require(fixtureCanonical);
  assert.equal(
    rewriteTwicaOverlayUrl('https://example.test/overlay/x?a=1', 18080, fixtureRoot),
    canonical.rewriteTwicaOverlayUrl('https://example.test/overlay/x?a=1', 18080),
  );
  assert.equal(typeof startTwicaOverlayProxy, 'function');
});

test('missing canonical target fails closed', () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'twica-delegate-missing-'));
  try {
    const result = runNode(`
      import { rewriteTwicaOverlayUrl } from ${JSON.stringify(facadePath)};
      try {
        rewriteTwicaOverlayUrl('https://example.test/', 1);
        console.log('unexpected-success');
      } catch (error) {
        console.log(error.message);
      }
    `, { DOCICH_ROOT: root });
    assert.equal(result.status, 0, result.stderr);
    assert.match(result.stdout, /delegation target unavailable or failed validation/);
    assert.doesNotMatch(result.stdout, /unexpected-success/);
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test('symlink escape outside DOCICH_ROOT is rejected', () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'twica-delegate-root-'));
  const outside = fs.mkdtempSync(path.join(os.tmpdir(), 'twica-delegate-outside-'));
  try {
    fs.mkdirSync(path.join(root, 'lib'), { recursive: true });
    const target = path.join(outside, 'twica_overlay_proxy.cjs');
    fs.copyFileSync(fixtureCanonical, target);
    fs.symlinkSync(target, path.join(root, 'lib', 'twica_overlay_proxy.cjs'));
    const result = runNode(`
      import { rewriteTwicaOverlayUrl } from ${JSON.stringify(facadePath)};
      try {
        rewriteTwicaOverlayUrl('https://example.test/', 1);
        console.log('unexpected-success');
      } catch (error) {
        console.log(error.message);
      }
    `, { DOCICH_ROOT: root });
    assert.equal(result.status, 0, result.stderr);
    assert.match(result.stdout, /delegation target unavailable or failed validation/);
    assert.doesNotMatch(result.stdout, /unexpected-success/);
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
    fs.rmSync(outside, { recursive: true, force: true });
  }
});

test('facade does not retain the local proxy implementation', () => {
  const source = fs.readFileSync(facadePath, 'utf8');
  assert.doesNotMatch(source, /STRIP_RESPONSE_HEADERS/);
  assert.doesNotMatch(source, /TRANSPARENT_CSS_RULE/);
  assert.match(source, /docich\/lib\/twica_overlay_proxy\.cjs|lib', 'twica_overlay_proxy\.cjs/);
});
