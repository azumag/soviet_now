import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const WRAPPER = path.join(ROOT, 'lib', 'broadcast_yield.mjs');
const FIXTURE = path.join(ROOT, 'tests', 'fixtures', 'docich', 'lib', 'broadcast_yield.cjs');

function tmpdir() {
  return fs.mkdtempSync(path.join(os.tmpdir(), 'yield-node-delegation-'));
}

function probe(docichRoot, expression = 'broadcastYieldStateFile') {
  const script = `import { broadcastYieldStateFile, broadcastYieldActive } from './lib/broadcast_yield.mjs';\n`
    + (expression === 'broadcastYieldStateFile'
      ? 'process.stdout.write(String(broadcastYieldStateFile({})));'
      : 'process.stdout.write(String(broadcastYieldActive("missing.json")));');
  return spawnSync(process.execPath, ['--input-type=module', '-e', script], {
    cwd: ROOT,
    env: { ...process.env, DOCICH_ROOT: docichRoot },
    encoding: 'utf8',
    timeout: 12000,
  });
}

function copyFixture(root, suffix = '') {
  const target = path.join(root, 'lib', 'broadcast_yield.cjs');
  fs.mkdirSync(path.dirname(target), { recursive: true });
  fs.copyFileSync(FIXTURE, target);
  if (suffix) fs.appendFileSync(target, suffix);
  return target;
}

test('node yield facade delegates exports to the validated docich target', () => {
  const root = tmpdir();
  try {
    copyFixture(root, '\nmodule.exports.broadcastYieldStateFile = () => "docich-target";\n');
    const result = probe(root);
    assert.equal(result.status, 0, result.stderr);
    assert.equal(result.stdout, 'docich-target');
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test('node yield facade fails closed without a docich target', () => {
  const result = probe('', 'broadcastYieldActive');
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /local implementation removed/);
});

test('node yield facade rejects a symlink escape outside the docich root', () => {
  const root = tmpdir();
  try {
    const outside = path.join(root, 'outside.cjs');
    fs.writeFileSync(outside, 'module.exports = {};\n');
    fs.mkdirSync(path.join(root, 'docich', 'lib'), { recursive: true });
    fs.symlinkSync(outside, path.join(root, 'docich', 'lib', 'broadcast_yield.cjs'));
    const result = probe(path.join(root, 'docich'), 'broadcastYieldActive');
    assert.notEqual(result.status, 0);
    assert.match(result.stderr, /failed validation|local implementation removed/);
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test('behavior implementation stays out of the Soviet facade', () => {
  const text = fs.readFileSync(WRAPPER, 'utf8');
  assert.match(text, /docich delegation target unavailable/);
  assert.equal(text.includes('expires_at <= 0'), false);
  assert.equal(text.includes('slice(-200)'), false);
});
