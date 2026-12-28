import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { loadBroadcastStateBuilder } from '../lib/docich_broadcast_state_loader.mjs';

const makeRoot = () => fs.mkdtempSync(path.join(os.tmpdir(), 'soren-docich-state-'));
const writeDocich = (root, source) => {
  const file = path.join(root, 'overlays', 'direct_broadcast_overlay_state.mjs');
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, source);
};

test('state builder uses the docich contract when installed', async () => {
  const root = makeRoot();
  try {
    writeDocich(root, `
      export const DIRECT_BROADCAST_STATE_ROUTE = '/__soren_overlay/broadcast/state';
      export const DIRECT_BROADCAST_VERSION = 1;
      export function buildDirectBroadcastOverlayState() { return { owner: 'docich' }; }
    `);
    const build = await loadBroadcastStateBuilder({ DOCICH_ROOT: root });
    assert.deepEqual(build(), { owner: 'docich' });
  } finally { fs.rmSync(root, { recursive: true, force: true }); }
});

test('missing, invalid and malformed docich modules fail closed', async () => {
  const root = makeRoot();
  try {
    await assert.rejects(loadBroadcastStateBuilder({ DOCICH_ROOT: root }), /unavailable/);
    writeDocich(root, 'export const DIRECT_BROADCAST_VERSION = 99;');
    await assert.rejects(loadBroadcastStateBuilder({ DOCICH_ROOT: root }), /contract mismatch/);
    const broken = makeRoot();
    try {
      writeDocich(broken, 'export const BROKEN = ;');
      await assert.rejects(loadBroadcastStateBuilder({ DOCICH_ROOT: broken }), /unavailable/);
    } finally { fs.rmSync(broken, { recursive: true, force: true }); }
  } finally { fs.rmSync(root, { recursive: true, force: true }); }
});

test('production consumers do not import the legacy state builder directly', () => {
  const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
  for (const file of ['soviet_local.mjs', 'soren91/main.mjs', 'lib/direct_overlay.mjs']) {
    const source = fs.readFileSync(path.join(root, file), 'utf8');
    assert.doesNotMatch(source, /from ['"][^'"]*direct_broadcast_overlay\.mjs['"]/);
  }
});
