#!/usr/bin/env node
// tests/test_kick_chat_daemon.mjs - Soviet-side delegation shim contract.
// The behavioral daemon tests moved with the implementation to docich.

import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { spawnSync } from 'node:child_process';

const REPO_ROOT = path.resolve(import.meta.dirname, '..');
const SHIM = path.join(REPO_ROOT, 'kick_chat_daemon.mjs');

function makeDirs(label) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), `kick-delegation-${label}-`));
  const local = path.join(root, 'local');
  const docich = path.join(root, 'docich');
  fs.mkdirSync(local, { recursive: true });
  fs.mkdirSync(docich, { recursive: true });
  const localShim = path.join(local, 'kick_chat_daemon.mjs');
  fs.copyFileSync(SHIM, localShim);
  return { root, local, docich, localShim };
}

function writeCanonical(docich, body) {
  const target = path.join(docich, 'kick_chat_daemon.mjs');
  fs.writeFileSync(target, body);
  return target;
}

function runShim(localShim, docich, args = []) {
  return spawnSync(process.execPath, [localShim, ...args], {
    env: { ...process.env, DOCICH_ROOT: docich },
    encoding: 'utf8',
    timeout: 10000,
  });
}

function testDelegation() {
  const { root, local, docich, localShim } = makeDirs('ok');
  try {
    writeCanonical(docich, `export const DELEGATION_CONTRACT = 'same-process-realpath-v1';\nimport fs from 'node:fs';\nimport { fileURLToPath } from 'node:url';\nconst self = fs.realpathSync(fileURLToPath(import.meta.url));\nconsole.log('delegated=' + (process.env.KICK_CHAT_DAEMON_DELEGATED === self) + ' argv=' + process.argv.slice(2).join(','));\n`);
    const result = runShim(localShim, docich, ['some-slug']);
    assert.equal(result.status, 0, result.stderr);
    assert.match(result.stdout, /delegated=true argv=some-slug/);
    assert.equal(result.stderr, '');
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
}

function testMissingTargetFailsClosed() {
  const { root, docich, localShim } = makeDirs('missing');
  try {
    const result = runShim(localShim, docich);
    assert.equal(result.status, 78);
    assert.match(result.stderr, /local implementation removed/);
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
}

function testSymlinkEscapeFailsClosed() {
  const { root, docich, localShim } = makeDirs('escape');
  try {
    const outside = path.join(root, 'outside.mjs');
    fs.writeFileSync(outside, 'console.log("escape");\n');
    fs.symlinkSync(outside, path.join(docich, 'kick_chat_daemon.mjs'));
    const result = runShim(localShim, docich);
    assert.equal(result.status, 78);
    assert.match(result.stderr, /local implementation removed/);
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
}

function testSameFileFailsClosed() {
  const { root, docich, localShim } = makeDirs('same');
  try {
    fs.linkSync(localShim, path.join(docich, 'kick_chat_daemon.mjs'));
    const result = runShim(localShim, docich);
    assert.equal(result.status, 78);
    assert.match(result.stderr, /local implementation removed/);
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
}

function testStaleCanonicalWithoutContractFailsClosed() {
  const { root, docich, localShim } = makeDirs('stale');
  try {
    writeCanonical(docich, 'console.log("stale");\n');
    const result = runShim(localShim, docich);
    assert.equal(result.status, 78);
    assert.match(result.stderr, /local implementation removed/);
    assert.equal(result.stdout, '');
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
}

testDelegation();
testMissingTargetFailsClosed();
testSymlinkEscapeFailsClosed();
testSameFileFailsClosed();
testStaleCanonicalWithoutContractFailsClosed();
console.log('kick_chat_daemon delegation: all checks passed');
