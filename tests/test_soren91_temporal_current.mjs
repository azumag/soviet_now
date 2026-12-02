import test from 'node:test';
import assert from 'node:assert/strict';
import { gateObservation, markDropSent } from '../soren91/observation_guard.mjs';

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
