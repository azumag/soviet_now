import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';
import { LoopMetrics } from '../soren91/loop_metrics.mjs';
import { midgameCommentStatus } from '../soren91/commentary_schedule.mjs';
import { rejectedFrameReason, saveRejectedFrame } from '../soren91/rejected_frame_diagnostics.mjs';
import { createConnectionErrorProbe, createBoardMovingEscapePolicy, createHoldEscapePolicy, holdEscapeObservationReason,
  gateObservation, markDropSent, unknownFrameLimit, usableCalibration } from '../soren91/observation_guard.mjs';

// Exercise the production loop without a browser, disk writes, or network I/O.
const mainSource = readFileSync(new URL('../soren91/main.mjs', import.meta.url), 'utf8');
const start = mainSource.indexOf('async function gameLoop(');
const end = mainSource.indexOf('/**\n * HOLD', start);
assert.ok(start >= 0 && end > start);
const loopSource = mainSource.slice(start, end)
  .replaceAll('import.meta.url', '"file:///soren91/main.mjs"');
const move = (ranking = null) => ({ state: 'MOVE', ranking });
const waiting = (ranking = null) => ({ state: 'WAITING', ranking });
const repeat = (count, frame) => Array.from({ length: count }, () => ({ ...frame }));

const guardCalibration = () => ({
  coordinateSchema: 2,
  screen: { width: 1280, height: 720 },
  confidence: 0.82,
  method: 'deadline-floor',
  board: { left: 450, right: 800, top: 220, bottom: 636, width: 350, height: 416 },
  arena: { left: 450, right: 800, top: 130, bottom: 636, width: 350, height: 506 },
  hud: { top: 0, bottom: 130 },
});

async function replay(frames, {
  diagnosticSave = saveRejectedFrame, diagnosticsEnabled = false, captureMs = 1300,
  useObservationGuard = false,
} = {}) {
  let now = 0, shots = 0, drops = 0, holds = 0, reentries = 0;
  let current;
  const calibration = guardCalibration();
  const ended = [], history = [], logs = [], decisions = [];
  const context = {
    join, dirname, fileURLToPath,
    HISTORY_DIR: 'history', SCREENSHOT_DIR: 'screens', SCREENSHOT_EXTENSION: 'png',
    DROP_COOLDOWN_MS: 1200, DROP_OBSERVATION_DELAY_MS: 800, POLL_INTERVAL_MS: 200, HOLD_ESCAPE_X: 0,
    createHoldEscapePolicy, createBoardMovingEscapePolicy, createConnectionErrorProbe, holdEscapeObservationReason,
    unknownFrameLimit, usableCalibration,
    CALIBRATION_MIN_PIECES: 999, CALIBRATION_MIN_CONFIDENCE: 0.55,
    MIN_RANKING_DETECTION_TURNS: 10,
    performance: { now: () => now },
    LoopMetrics: class extends LoopMetrics {
      constructor(options) { super({ ...options, now: () => now }); }
    },
    writeMetricsAtomically() {},
    REJECTED_FRAME_DIAGNOSTICS_ENABLED: diagnosticsEnabled,
    rejectedFrameReason,
    saveRejectedFrame: diagnosticSave,
    console: { log: message => logs.push(message), error: message => logs.push(message) },
    process: { env: { SOREN91_RANKDIAG: '0' } },
    snapshotCurrentStrategyForGame: game => ({ strategyHash: 'fixed', snapshotPath: `${game}.mjs` }),
    archiveLatestHistory: () => null,
    existsSync: path => path === 'tmp/stop' && shots >= frames.length,
    writeFileSync() {}, copyFileSync() {},
    copyScreenshotAsPng: async () => {},
    appendFileSync: (path, row) => history.push({ path, ...JSON.parse(row) }),
    loadCommentModule: async () => null,
    midgameCommentStatus,
    captureGameScreenshot: async () => { current = frames[shots++]; now += captureMs; return null; },
    loadModule: async () => ({
      analyzeScreenshot: async () => {
        if (useObservationGuard) return gateObservation(current, calibration, now);
        return {
          state: current.state, pieces: current.state === 'MOVE' ? [{}] : [],
          confidence: 1, rank: current.liveRank ?? null,
          perception: { reason: current.state === 'MOVE' ? 'stable' : 'non-move' },
        };
      },
      detectRankingScreen: async () => current.ranking,
      detectConnectionErrorScreen: async () => false,
    }),
    loadStrategy: async () => ({ decide: state => {
      decisions.push({ shot: shots, canHold: state.canHold });
      return { x: 0, reason: 'test', hold: Boolean(current.requestHold && state.canHold) };
    } }),
    executeHold: async () => { holds++; now += 300; },
    executeDrop: async () => {
      drops++;
      now += 200;
      if (useObservationGuard) markDropSent(calibration, now);
    },
    handleGameOver: async (_page, game, turns, state, historyFile) => {
      ended.push({ game, turns, rank: state.rank, historyFile });
    },
    captureRankingTransitionBurst: async () => ({ detectedRank: null }),
    probeRankingImmediatelyAfterDrop: async () => ({ detectedRank: null }),
    queueRankingCommentOnce: async () => {},
    handleTitleScreen: async () => { reentries++; },
    recoverFromConnectionError: async () => { reentries++; },
    execFile: () => ({ unref() {} }),
    sleep: async ms => { now += ms; },
  };
  const loop = vm.runInNewContext(`(${loopSource})`, context);
  await loop({}, useObservationGuard ? calibration : {}, 1);
  return { shots, drops, holds, ended, history, reentries, logs, decisions, elapsedMs: () => now };
}

const guardPreview = type => ({ type, r: 0.207, confidence: 0.9, y: 4.32 });
const guardPiece = (type, x, y) => ({ type, x, y, r: 0.207, confidence: 0.9 });
const guardFrame = (types, pieces) => {
  const nextPieces = types.map(type => guardPreview(type));
  return {
    state: 'MOVE',
    pieces,
    next: nextPieces[0],
    nextPieces,
    hold: null,
    holdObservedEmpty: false,
    garbage: { columns: [] },
    confidence: 0.9,
    currentDetection: 'detected-current',
  };
};

async function withRemoteGuardEnv(fn) {
  const values = {
    SOREN91_REMOTE_CDP_URL: 'http://remote-cdp.invalid:9222',
    SOREN91_SINGLE_FRAME_ADVANCE_MS: '1200',
    SOREN91_OBSERVATION_MAX_STALE_MS: '15000',
  };
  const saved = Object.fromEntries(Object.keys(values).map(key => [key, process.env[key]]));
  Object.assign(process.env, values);
  try { return await fn(); }
  finally {
    for (const [key, value] of Object.entries(saved)) {
      if (value === undefined) delete process.env[key];
      else process.env[key] = value;
    }
  }
}

test('the production loop reuses a same-type post-drop spawn without another capture', async () => {
  const before = () => guardFrame([1, 1, 1], [guardPiece(2, 0, -4)]);
  const after = () => guardFrame([1, 1, 1], [guardPiece(2, 0, -4), guardPiece(1, 1, -4)]);
  const result = await withRemoteGuardEnv(() => replay(
    [before(), before(), after()],
    { useObservationGuard: true, captureMs: 1300 },
  ));
  assert.equal(result.shots, 3);
  assert.equal(result.drops, 2);
  assert.equal(result.logs.filter(message => message.includes('reason=stable-slow-advance-postdrop')).length, 1);
});

test('a diagnostic save exception cannot stop the next game observation', async () => {
  let attempts = 0;
  const result = await replay([waiting(), move()], {
    diagnosticsEnabled: true,
    diagnosticSave: () => { attempts++; throw new Error('injected diagnostic close failure'); },
  });
  assert.equal(attempts, 1);
  assert.equal(result.shots, 2);
  assert.equal(result.drops, 1);
});

test('a confirmed short-round ranking archives that round and the next MOVE can play', async () => {
  const result = await replay([move(), ...repeat(6, waiting(8)), move(), move()]);
  assert.deepEqual(result.ended, [{ game: 1, turns: 1, rank: 8, historyFile: 'history/latest_0001.jsonl' }]);
  assert.deepEqual(result.history.map(({ path, turn }) => [path, turn]), [
    ['history/latest_0001.jsonl', 0],
    ['history/latest_0002.jsonl', 0],
    ['history/latest_0002.jsonl', 1],
  ]);
  assert.equal(result.reentries, 0);
});

test('the final WAITING observation counts when the next round immediately becomes MOVE', async () => {
  const result = await replay([...repeat(10, move()), ...repeat(6, waiting()), move(), move()]);
  assert.equal(result.ended.length, 1);
  assert.equal(result.ended[0].turns, 10);
  assert.equal(result.drops, 12);
  assert.equal(result.history.at(-1).path, 'history/latest_0002.jsonl');
  assert.equal(result.history.at(-1).turn, 1);
  assert.ok(!result.logs.some(message => message.includes('Waiting for inter-round screen')));
});

test('ranking or matchmaking screens before any drop do not create a completed round', async () => {
  const result = await replay([...repeat(6, waiting(8)), move()]);
  assert.equal(result.ended.length, 0);
  assert.equal(result.drops, 1);
  assert.equal(result.history[0].turn, 0);
});

test('HOLD without a subsequent drop does not consume the next round\'s first HOLD', async () => {
  const result = await replay([
    move(), { ...move(), requestHold: true },
    ...repeat(6, waiting(8)),
    { ...move(), requestHold: true }, move(),
  ]);
  assert.deepEqual(result.ended, [{ game: 1, turns: 1, rank: 8, historyFile: 'history/latest_0001.jsonl' }]);
  assert.equal(result.decisions.find(({ shot }) => shot === 9).canHold, true);
  assert.equal(result.holds, 2);
  assert.equal(result.drops, 2);
  assert.deepEqual(result.history.map(({ path, turn }) => [path, turn]), [
    ['history/latest_0001.jsonl', 0],
    ['history/latest_0002.jsonl', 0],
  ]);
});

test('HOLD remains unavailable within the same turn until a drop is sent', async () => {
  const result = await replay([
    { ...move(), requestHold: true },
    { ...move(), requestHold: true },
    { ...move(), requestHold: true }, move(),
  ]);
  assert.deepEqual(result.decisions.map(({ canHold }) => canHold), [true, false, true, false]);
  assert.equal(result.holds, 2);
  assert.equal(result.drops, 2);
  assert.equal(result.ended.length, 0);
});

test('a ranking seen before the first drop cannot confirm the following short round', async () => {
  const result = await replay([
    ...repeat(6, waiting(8)), move(), ...repeat(6, waiting()), move(),
  ]);
  assert.equal(result.ended.length, 0);
  assert.equal(result.drops, 2);
  assert.equal(result.history.at(-1).path, 'history/latest_0001.jsonl');
});

for (const ranking of [null, -1]) {
  test(`a short round with unconfirmed ranking ${ranking} is not finalized from waiting alone`, async () => {
    const result = await replay([move(), ...repeat(6, { ...waiting(ranking), liveRank: 8 }), move()]);
    assert.equal(result.ended.length, 0);
    assert.equal(result.drops, 2);
    assert.equal(result.history.at(-1).path, 'history/latest_0001.jsonl');
  });
}

for (const ranking of [8, -1]) {
  test(`a lingering result screen (${ranking}) cannot receive next-round input or finish twice`, async () => {
    const result = await replay([
      ...repeat(10, move()), ...repeat(6, waiting(8)),
      ...repeat(2, move(ranking)), waiting(8), move(), move(),
    ]);
    assert.equal(result.ended.length, 1);
    assert.equal(result.drops, 12);
    assert.equal(result.logs.filter(message => message.includes('Ignoring stale post-result ranking')).length, 2);
  });
}

// #452: a re-observation whose own capture already outran POLL_INTERVAL_MS must
// not also pay the full state-check interval. The interval is a cadence floor
// measured from the start of the iteration, so only the remainder is slept.
// Gate classification, stability and drop behaviour are unchanged. A gated
// non-MOVE frame (state DROP) is the re-observation path; WAITING takes its own
// 1s between-round branch and never reaches this sleep.
const stalled = () => ({ state: 'DROP' });

test('a slow re-observation sleeps only the remainder of the state-check interval', async () => {
  // capture 1300ms, POLL_INTERVAL_MS 200ms -> remainder 0 for every re-observation.
  const result = await replay([...repeat(4, stalled()), move()], { captureMs: 1300 });
  assert.equal(result.shots, 5);
  assert.equal(result.drops, 1);
  assert.equal(result.elapsedMs(), 4 * 1300 + (1300 + 200));
});

test('a fast re-observation still honours the state-check interval as a floor', async () => {
  // capture 50ms, POLL_INTERVAL_MS 200ms -> each re-observation sleeps the
  // remaining 150ms, so cadence never tightens below the configured floor.
  const result = await replay([...repeat(4, stalled()), move()], { captureMs: 50 });
  assert.equal(result.shots, 5);
  assert.equal(result.drops, 1);
  assert.equal(result.elapsedMs(), 4 * 200 + (50 + 200));
});
