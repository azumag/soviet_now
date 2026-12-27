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
const fixtureCanonical = path.join(fixtureRoot, 'lib', 'twica_legacy_owner.cjs');
const facadePath = fileURLToPath(new URL('../lib/twica_legacy_owner.mjs', import.meta.url));

process.env.DOCICH_ROOT = fixtureRoot;

function runNode(source, env = {}) {
  return spawnSync(process.execPath, ['--input-type=module', '-e', source], {
    encoding: 'utf8',
    env: { ...process.env, ...env },
  });
}

beforeEach(() => {
  assert.ok(fs.statSync(fixtureCanonical).isFile());
});

test('facade delegates policy reading and owner installation to the canonical implementation', async () => {
  const {
    DEFAULT_TWICA_STATE_DIR,
    readLegacyPolicy,
    installTwicaLegacyOwner,
  } = await import('../lib/twica_legacy_owner.mjs');
  const canonical = require(fixtureCanonical);
  assert.equal(DEFAULT_TWICA_STATE_DIR, canonical.DEFAULT_TWICA_STATE_DIR);
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'twica-owner-delegate-'));
  try {
    assert.deepEqual(
      readLegacyPolicy(dir),
      canonical.readLegacyPolicy(dir),
    );
    assert.equal(typeof installTwicaLegacyOwner, 'function');
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test('browser serialization resolves to the self-contained canonical frame function', async () => {
  const { reconcileLegacyFrame } = await import('../lib/twica_legacy_owner.mjs');
  const source = String(reconcileLegacyFrame);
  assert.match(source, /document\.getElementById/);
  assert.doesNotMatch(source, /loadTwicaLegacyOwnerDelegate/);
});

test('missing canonical target fails closed', () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'twica-owner-missing-'));
  try {
    const result = runNode(`
      import { readLegacyPolicy } from ${JSON.stringify(facadePath)};
      try {
        readLegacyPolicy('/tmp');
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
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'twica-owner-root-'));
  const outside = fs.mkdtempSync(path.join(os.tmpdir(), 'twica-owner-outside-'));
  try {
    fs.mkdirSync(path.join(root, 'lib'), { recursive: true });
    const target = path.join(outside, 'twica_legacy_owner.cjs');
    fs.copyFileSync(fixtureCanonical, target);
    fs.symlinkSync(target, path.join(root, 'lib', 'twica_legacy_owner.cjs'));
    const result = runNode(`
      import { readLegacyPolicy } from ${JSON.stringify(facadePath)};
      try {
        readLegacyPolicy('/tmp');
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

test('facade does not retain the local owner implementation', () => {
  const source = fs.readFileSync(facadePath, 'utf8');
  assert.doesNotMatch(source, /writeHeartbeat/);
  assert.doesNotMatch(source, /directorySafe/);
  assert.match(source, /twica_legacy_owner\.cjs/);
});
