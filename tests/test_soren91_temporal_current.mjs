import test from 'node:test';
import assert from 'node:assert/strict';
import { gateObservation, markDropSent, markHoldSent } from '../soren91/observation_guard.mjs';

const calibration = () => ({
  coordinateSchema: 2, confidence: 0.82,
  screen: { width: 960, height: 540 },
  board: { left: 332, right: 627, top: 167, bottom: 518, width: 295, height: 351 },
  arena: { left: 332, right: 627, top: 100, bottom: 518, width: 295, height: 418 },
  hud: { top: 0, bottom: 100 },
});

const piece = (type, extra = {}) => ({ type, r: 0.5, x: 0, y: 2, confidence: 0.82, ...extra });

const state = (next, nextPieces, currentDetection) => ({
  state: 'MOVE', pieces: [], next, nextPieces,
  hold: null, garbage: { ratio: 0, height: -5, gauge: 0, columns: [] }, currentDetection,
});

// Frame 1: current 11, NEXT-left 8, NEXT-middle 4.
function prime(c) {
  return gateObservation(state(piece(11), [piece(11), piece(8), piece(4)], 'detected-current'), c, 1000);
}

// Frame 2: the ambiguous piece that just moved from NEXT-left into the current
// slot. The HUD shifted one step (middle 4 -> left 4).
const advanced = () => state(null, [null, piece(4), piece(9)], 'ambiguous-flag');

test('an ambiguous spawn piece takes the type of the proven one-step queue advance', () => {
  const c = calibration();
  prime(c);
  const observation = gateObservation(advanced(), c, 2100);
  assert.equal(observation.state, 'MOVE', JSON.stringify(observation.perception));
  assert.equal(observation.next?.type, 8);
  assert.equal(observation.next?.temporalSource, 'shifted');
  assert.ok(observation.next.confidence >= 0.58 && observation.next.confidence <= 0.72,
    String(observation.next.confidence));
  assert.equal(observation.nextPieces[0]?.type, 8);
  assert.match(observation.perception.reason, /temporal-current/);
});

test('the inferred current survives while the same ambiguous piece is still pending', () => {
  const c = calibration();
  prime(c);
  const advancedFrame = gateObservation(advanced(), c, 2100);
  assert.equal(advancedFrame.state, 'MOVE');
  // Queue unchanged (no drop in between): the piece is still the same one, and
  // the carried confidence is lower than the fresh inference.
  const carried = gateObservation(state(null, [null, piece(4), piece(9)], 'ambiguous-flag'), c, 3300);
  assert.equal(carried.state, 'MOVE', JSON.stringify(carried.perception));
  assert.equal(carried.next?.type, 8);
  assert.equal(carried.next?.temporalSource, 'shifted');
  assert.equal(carried.next.confidence, 0.66);
});

test('a HOLD swap invalidates the temporal current', () => {
  const c = calibration();
  prime(c);
  assert.equal(gateObservation(advanced(), c, 2100).state, 'MOVE');
  // The HOLD slot now carries a piece, so the current piece changed without a
  // drop: the remembered type must not be reused.
  const held = { ...state(null, [null, piece(4), piece(9)], 'ambiguous-flag'), hold: piece(5) };
  const observation = gateObservation(held, c, 3300);
  assert.equal(observation.state, 'DROP');
  assert.equal(observation.next, null);
});

test('a sent drop clears the temporal current', () => {
  const c = calibration();
  prime(c);
  const advancedFrame = gateObservation(advanced(), c, 2100);
  assert.equal(advancedFrame.state, 'MOVE');
  markDropSent(c, 2200);
  const observation = gateObservation(state(null, [null, piece(4), piece(9)], 'ambiguous-flag'), c, 3300);
  assert.equal(observation.state, 'DROP');
  assert.equal(observation.next, null);
  assert.equal(observation.perception.reason, 'unknown-current');
});

test('a conflicting middle slot keeps the ambiguous current unknown', () => {
  const c = calibration();
  prime(c);
  const observation = gateObservation(
    state(null, [null, piece(7), piece(9)], 'ambiguous-flag'), c, 2100);
  assert.equal(observation.state, 'DROP');
  assert.equal(observation.next, null);
  assert.equal(observation.perception.reason, 'unknown-current');
});

test('the temporal current is not filled when the piece is missing or clipped', () => {
  for (const detection of ['missing-current', 'clipped-current', 'current-not-isolated']) {
    const c = calibration();
    prime(c);
    gateObservation(advanced(), c, 2100);
    const observation = gateObservation(
      state(null, [null, piece(4), piece(9)], detection), c, 3300);
    assert.equal(observation.state, 'DROP', detection);
    assert.equal(observation.next, null, detection);
  }
});

test('the temporal current needs a confident previous NEXT-left', () => {
  const c = calibration();
  gateObservation(state(piece(11), [piece(11), piece(8, { confidence: 0.4 }), piece(4)], 'detected-current'), c, 1000);
  const observation = gateObservation(advanced(), c, 2100);
  assert.equal(observation.state, 'DROP');
  assert.equal(observation.next, null);
});

test('a detected current is never replaced by the queue type', () => {
  const c = calibration();
  prime(c);
  // The queue advance would infer type 8, but the silhouette was classified
  // directly: keep the detected type.
  const observation = gateObservation(
    state(piece(10), [piece(10), piece(4), piece(9)], 'detected-current'), c, 2100);
  assert.equal(observation.next?.type, 10);
  assert.notEqual(observation.next?.temporalSource, 'shifted');
});

function withPostHold(fn, extra = {}) {
  const values = { SOREN91_POSTHOLD_FAST_PATH: '1', ...extra };
  const saved = Object.fromEntries(Object.keys(values).map(key => [key, process.env[key]]));
  Object.assign(process.env, values);
  try { return fn(); }
  finally {
    for (const [key, value] of Object.entries(saved)) {
      if (value === undefined) delete process.env[key];
      else process.env[key] = value;
    }
  }
}

const same = (base) => state(base.next && { ...base.next }, base.nextPieces.map(p => p && { ...p }), base.currentDetection);

function stabilized(c, initial) {
  gateObservation(initial, c, 1000);
  const second = same(initial);
  if (initial.hold) second.hold = { ...initial.hold };
  const result = gateObservation(second, c, 2200);
  assert.equal(result.state, 'MOVE', JSON.stringify(result.perception));
}

test('a swap HOLD reaches MOVE on the first stable post-hold frame', () => withPostHold(() => {
  const c = calibration();
  const before = state(piece(1), [piece(1), piece(2), piece(3)], 'detected-current');
  before.hold = piece(5);
  stabilized(c, before);
  assert.equal(markHoldSent(c, 2500), true);
  const after = state(piece(5), [piece(5), piece(2), piece(3)], 'detected-current');
  after.hold = piece(1);
  const observation = gateObservation(after, c, 2600);
  assert.equal(observation.state, 'MOVE', JSON.stringify(observation.perception));
  assert.ok(observation.perception.reason.startsWith('stable-posthold'), observation.perception.reason);
}));

test('a swap HOLD ambiguous current is completed from the previous HOLD piece', () => withPostHold(() => {
  const c = calibration();
  const before = state(piece(1), [piece(1), piece(2), piece(3)], 'detected-current');
  before.hold = piece(5);
  stabilized(c, before);
  markHoldSent(c, 2500);
  const after = state(null, [null, piece(2), piece(3)], 'ambiguous-flag');
  after.hold = piece(1);
  const observation = gateObservation(after, c, 2600);
  assert.equal(observation.state, 'MOVE', JSON.stringify(observation.perception));
  assert.equal(observation.next?.type, 5);
  assert.match(observation.perception.reason, /posthold/);
}));

test('a first HOLD ambiguous current is completed from previous NEXT-left', () => withPostHold(() => {
  const c = calibration();
  stabilized(c, state(piece(1), [piece(1), piece(2), piece(3)], 'detected-current'));
  markHoldSent(c, 2500);
  const observation = gateObservation(state(null, [null, piece(3), piece(4)], 'ambiguous-flag'), c, 2600);
  assert.equal(observation.state, 'MOVE', JSON.stringify(observation.perception));
  assert.equal(observation.next?.type, 2);
}));

test('an expired post-hold window keeps the ordinary preview-changed rejection', () => withPostHold(() => {
  const saved = process.env.SOREN91_POSTHOLD_WINDOW_MS;
  process.env.SOREN91_POSTHOLD_WINDOW_MS = '1500';
  try {
    const c = calibration();
    const before = state(piece(1), [piece(1), piece(2), piece(3)], 'detected-current');
    before.hold = piece(5);
    stabilized(c, before);
    markHoldSent(c, 2500);
    const observation = gateObservation(state(piece(5), [piece(5), piece(2), piece(3)], 'detected-current'), c, 4200);
    assert.equal(observation.state, 'DROP');
    assert.equal(observation.perception.reason, 'preview-changed');
  } finally {
    if (saved === undefined) delete process.env.SOREN91_POSTHOLD_WINDOW_MS;
    else process.env.SOREN91_POSTHOLD_WINDOW_MS = saved;
  }
}));

test('post-hold never bypasses physical board motion', () => withPostHold(() => {
  const c = calibration();
  const initial = state(piece(1), [piece(1), piece(2), piece(3)], 'detected-current');
  initial.pieces = [piece(1, { x: 0, y: -4 })];
  const second = state(piece(1), [piece(1), piece(2), piece(3)], 'detected-current');
  second.pieces = [piece(1, { x: 0, y: -4 })];
  gateObservation(initial, c, 1000);
  assert.equal(gateObservation(second, c, 2200).state, 'MOVE');
  markHoldSent(c, 2500);
  const moved = state(piece(1), [piece(1), piece(2), piece(3)], 'detected-current');
  moved.pieces = [piece(1, { x: 1, y: -4 })];
  const observation = gateObservation(moved, c, 4500);
  assert.equal(observation.state, 'DROP');
  assert.equal(observation.perception.reason, 'board-moving');
}));

test('post-hold accepts bounded micro-motion without a second strict frame', () => withPostHold(() => {
  const c = calibration();
  const initial = state(piece(1), [piece(1), piece(2), piece(3)], 'detected-current');
  initial.pieces = [piece(1, { x: 0, y: -4 })];
  const second = state(piece(1), [piece(1), piece(2), piece(3)], 'detected-current');
  second.pieces = [piece(1, { x: 0, y: -4 })];
  gateObservation(initial, c, 1000);
  assert.equal(gateObservation(second, c, 2200).state, 'MOVE');
  markHoldSent(c, 2500);
  const moved = state(piece(1), [piece(1), piece(2), piece(3)], 'detected-current');
  moved.pieces = [piece(1, { x: 0.2, y: -4.1 })];
  const observation = gateObservation(moved, c, 4500);
  assert.equal(observation.state, 'MOVE', JSON.stringify(observation.perception));
  assert.ok(observation.perception.reason.startsWith('stable-posthold'), observation.perception.reason);
}));

function postHoldObservationWithPieces(c, beforePieces, afterPieces) {
  const initial = state(piece(1), [piece(1), piece(2), piece(3)], 'detected-current');
  initial.pieces = beforePieces;
  const second = state(piece(1), [piece(1), piece(2), piece(3)], 'detected-current');
  second.pieces = beforePieces.map(p => ({ ...p }));
  gateObservation(initial, c, 1000);
  assert.equal(gateObservation(second, c, 2200).state, 'MOVE');
  markHoldSent(c, 2500);
  const after = state(piece(1), [piece(1), piece(2), piece(3)], 'detected-current');
  after.pieces = afterPieces;
  return gateObservation(after, c, 4500);
}

test('post-hold tolerates one added type-zero silhouette fragment', () => withPostHold(() => {
  const c = calibration();
  const settled = [piece(1, { x: 0, y: -4 }), piece(2, { x: 1, y: -4 })];
  const withNoise = [
    ...settled.map(p => ({ ...p })),
    piece(0, { x: -1, y: -4, confidence: 0.9 }),
  ];
  const observation = postHoldObservationWithPieces(c, settled, withNoise);
  assert.equal(observation.state, 'MOVE', JSON.stringify(observation.perception));
  assert.ok(observation.perception.reason.startsWith('stable-posthold'), observation.perception.reason);
}));

test('post-hold tolerates one disappearing low-confidence fragment', () => withPostHold(() => {
  const c = calibration();
  const settled = [piece(1, { x: 0, y: -4 }), piece(2, { x: 1, y: -4 })];
  const before = [
    ...settled.map(p => ({ ...p })),
    piece(3, { x: -1, y: -4, confidence: 0.5 }),
  ];
  const observation = postHoldObservationWithPieces(c, before, settled);
  assert.equal(observation.state, 'MOVE', JSON.stringify(observation.perception));
  assert.ok(observation.perception.reason.startsWith('stable-posthold'), observation.perception.reason);
}));

test('post-hold still rejects an added high-confidence piece', () => withPostHold(() => {
  const c = calibration();
  const settled = [piece(1, { x: 0, y: -4 }), piece(2, { x: 1, y: -4 })];
  const withExtra = [
    ...settled.map(p => ({ ...p })),
    piece(3, { x: -1, y: -4, confidence: 0.9 }),
  ];
  const observation = postHoldObservationWithPieces(c, settled, withExtra);
  assert.equal(observation.state, 'DROP');
  assert.equal(observation.perception.reason, 'board-moving');
}));
