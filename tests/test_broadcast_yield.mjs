import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

process.env.DOCICH_ROOT = fileURLToPath(new URL('./fixtures/docich', import.meta.url));

import { broadcastYieldActive, broadcastYieldAudit } from '../lib/broadcast_yield.mjs';
import { ExternalGameAudio } from '../external_game_audio.mjs';

function tmpdir() {
  return fs.mkdtempSync(path.join(os.tmpdir(), 'broadcast-yield-test-'));
}

function writeState(dir, state) {
  const file = path.join(dir, 'broadcast_yield.json');
  fs.writeFileSync(file, JSON.stringify(state));
  return file;
}

test('broadcastYieldActive is false with no state file (既定 OFF)', () => {
  assert.equal(broadcastYieldActive(path.join(tmpdir(), 'missing.json')), false);
});

test('broadcastYieldActive is true only for active unexpired state', () => {
  const dir = tmpdir();
  const file = writeState(dir, { active: true, corner: 'weather', since: 1, expires_at: Math.floor(Date.now() / 1000) + 3600 });
  assert.equal(broadcastYieldActive(file), true);
  fs.writeFileSync(file, JSON.stringify({ active: false }));
  assert.equal(broadcastYieldActive(file), false);
  fs.writeFileSync(file, JSON.stringify({ active: true, expires_at: 1 }));
  assert.equal(broadcastYieldActive(file), false, 'expired state must not suppress');
  fs.writeFileSync(file, 'not json');
  assert.equal(broadcastYieldActive(file), false, 'broken file must not suppress');
});

test('broadcastYieldActive is false for missing or invalid expires_at (docich#7599 fail-closed)', () => {
  const dir = tmpdir();
  for (const broken of [
    { active: true, corner: 'weather' },
    { active: true, corner: 'weather', expires_at: 'soon' },
    { active: true, corner: 'weather', expires_at: null },
    { active: true, corner: 'weather', expires_at: -1 },
    { active: true, corner: 'weather', expires_at: 0 },
  ]) {
    const file = writeState(dir, broken);
    assert.equal(broadcastYieldActive(file), false, JSON.stringify(broken));
  }
  // Infinity は JSON で表現できないため素朴な巨大値と NaN 相当は parse 後に現れないが、
  // 非有限・非数値を reject する契約は上記で網羅される。
});

test('broadcastYieldAudit appends jsonl without throwing', () => {
  const dir = tmpdir();
  const audit = path.join(dir, 'audit.jsonl');
  broadcastYieldAudit('test-component', 'test-action', 'detail', audit);
  const rows = fs.readFileSync(audit, 'utf8').trim().split('\n').map((l) => JSON.parse(l));
  assert.equal(rows.length, 1);
  assert.equal(rows[0].component, 'test-component');
  assert.equal(rows[0].action, 'test-action');
});

class FakeChild extends EventEmitter {
  constructor() {
    super();
    this.kills = [];
  }
  kill(signal) {
    this.kills.push(signal);
    return true;
  }
}

function audioHarness(stateFile) {
  const spawns = [];
  const logs = [];
  let now = 0;
  const tasks = new Map();
  let seq = 0;
  const clock = {
    nowFn: () => now,
    setTimeoutFn(action, delay) {
      const timer = { id: ++seq, due: now + delay };
      tasks.set(timer, action);
      return timer;
    },
    clearTimeoutFn(timer) { tasks.delete(timer); },
    setIntervalFn(action, delay) {
      const timer = { id: ++seq, due: now + delay, interval: delay };
      tasks.set(timer, action);
      return timer;
    },
    clearIntervalFn(timer) { tasks.delete(timer); },
    advance(ms) {
      const target = now + ms;
      for (;;) {
        const next = [...tasks.keys()].filter((t) => t.due <= target)
          .sort((a, b) => a.due - b.due || a.id - b.id)[0];
        if (!next) break;
        now = next.due;
        const action = tasks.get(next);
        if (next.interval) {
          next.due += next.interval;
          tasks.set(next, action);
        } else {
          tasks.delete(next);
        }
        action();
      }
      now = target;
    },
  };
  const config = {
    enabled: true,
    initialBgmFile: '/audio/International.ogg',
    sovietBgmFile: '/audio/SovietAnthem.ogg',
    dropSeFile: '/audio/drop.wav',
    mergeSeFile: '/audio/merge.wav',
    russiaSeFile: '/audio/russia.wav',
    hammerSickleSeFile: '/audio/hammer.wav',
    bgmVolumePct: 60,
    seVolumePct: 70,
    pulseLatencyMs: 100,
    hammerSickleDelayMs: 1000,
    sovietBgmDelayMs: 5250,
    bgmRestartDelayMs: 2000,
    bgmHealthIntervalMs: 30000,
  };
  const prevEnv = process.env.BROADCAST_YIELD_STATE_FILE;
  process.env.BROADCAST_YIELD_STATE_FILE = stateFile;
  const audio = new ExternalGameAudio(config, {
    ...clock,
    fileExists: () => true,
    pactlFn: () => ({ ok: true, stdout: '' }),
    spawnFn(command, args) {
      const child = new FakeChild();
      child.pid = 5000 + spawns.length;
      spawns.push({ command, args, child });
      return child;
    },
    logger: {
      log(m) { logs.push(String(m)); },
      warn(m) { logs.push(`WARN:${m}`); },
    },
  });
  return {
    audio, spawns, logs, clock,
    cleanup() {
      if (prevEnv === undefined) delete process.env.BROADCAST_YIELD_STATE_FILE;
      else process.env.BROADCAST_YIELD_STATE_FILE = prevEnv;
    },
  };
}

test('yield OFF: BGM and SE spawn exactly as before (既定 OFF で現行挙動不変)', () => {
  const dir = tmpdir();
  const h = audioHarness(path.join(dir, 'missing.json'));
  try {
    h.audio.start();
    assert.equal(h.spawns.length, 1, 'BGM ffplay must spawn when yield is off');
    h.audio.playDrop();
    assert.equal(h.spawns.length, 2, 'SE must spawn when yield is off');
  } finally {
    h.audio.stop?.();
    h.cleanup();
  }
});

test('yield ON: start/playDrop/ensureBgm spawn nothing and audit is written', () => {
  const dir = tmpdir();
  const stateFile = writeState(dir, { active: true, corner: 'weather', expires_at: Math.floor(Date.now() / 1000) + 3600 });
  const auditFile = path.join(dir, 'audit.jsonl');
  const prevAudit = process.env.BROADCAST_YIELD_AUDIT_FILE;
  process.env.BROADCAST_YIELD_AUDIT_FILE = auditFile;
  const h = audioHarness(stateFile);
  try {
    h.audio.start();
    assert.equal(h.spawns.length, 0, 'no BGM spawn under yield');
    h.audio.playDrop();
    assert.equal(h.spawns.length, 0, 'no SE spawn under yield');
    h.audio.observeState({ makeSorenCount: 1, mergeScore: 10 });
    h.clock.advance(6000);
    assert.equal(h.spawns.length, 0, 'no delayed spawns under yield');
    const rows = fs.readFileSync(auditFile, 'utf8').trim().split('\n').map((l) => JSON.parse(l));
    const actions = rows.map((r) => r.action);
    assert.ok(actions.includes('bgm_suppressed'), `audit missing bgm_suppressed: ${actions}`);
    assert.ok(actions.includes('se_suppressed'), `audit missing se_suppressed: ${actions}`);
    assert.ok(rows.every((r) => r.component === 'external_game_audio'));
  } finally {
    h.audio.stop?.();
    h.cleanup();
    if (prevAudit === undefined) delete process.env.BROADCAST_YIELD_AUDIT_FILE;
    else process.env.BROADCAST_YIELD_AUDIT_FILE = prevAudit;
  }
});

test('yield activation mid-play stops playing audio; clearing resumes via health check', () => {
  const dir = tmpdir();
  const stateFile = path.join(dir, 'broadcast_yield.json');
  const h = audioHarness(stateFile);
  try {
    h.audio.start();
    assert.equal(h.spawns.length, 1);
    // activate yield mid-play: enforcement via observeState must kill the child
    writeState(dir, { active: true, corner: 'weather', expires_at: Math.floor(Date.now() / 1000) + 3600 });
    h.audio.observeState({ makeSorenCount: 0 });
    const bgmChild = h.spawns[0].child;
    assert.ok(bgmChild.kills.length > 0, 'playing BGM child must be killed on yield activation');
    // clear yield: next health tick re-ensures BGM
    fs.rmSync(stateFile);
    h.audio.observeState({ makeSorenCount: 0 });
    h.clock.advance(31000);
    assert.equal(h.spawns.length, 2, 'BGM must restart after yield clears');
  } finally {
    h.audio.stop?.();
    h.cleanup();
  }
});
