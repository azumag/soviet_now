/**
 * Lone-exposed burial avoidance on the Soren91 runtime path.
 *
 * burial_evidence.mjs countLoneExposedBurials() measures the residual pattern
 * where a different-type piece lands directly on an exposed piece that has no
 * reachable same-type partner lane. strategy.mjs now ranks such root moves
 * below equal-hard-risk alternatives (after pairLaneBurialRank, before soft
 * value), so survival risk still wins but the burial is avoided whenever an
 * equal-risk landing exists.
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { decide, simulateDrop, TYPE_RADII } from '../soren91/strategy.mjs';
import { exposedPairLanes, countLoneExposedBurials, analyzeRecords } from '../soren91/burial_evidence.mjs';

const FLOOR = -5;
const piece = (type, x = 0, y = FLOOR + TYPE_RADII[type], extra = {}) => ({
  type, r: TYPE_RADII[type], x, y, confidence: 0.9, ...extra,
});
const board = (pieces = [], next = piece(1), extra = {}) => ({
  state: 'MOVE', pieces, next, nextPieces: [next], hold: null, canHold: false,
  garbage: { ratio: 0, height: FLOOR, gauge: 0, columns: [] }, ...extra,
});
const loneBurials = (pieces, next, x, columns = []) =>
  countLoneExposedBurials(simulateDrop(pieces, next, x, columns), pieces, exposedPairLanes(pieces));

test('a different-type piece does not bury a lone exposed piece when an equal-risk landing exists', () => {
  const pieces = [piece(9, 0)];
  const next = piece(5);
  const decision = decide(board(pieces, next));
  assert.equal(loneBurials(pieces, next, decision.x), 0, `buried lone piece at x=${decision.x}`);
  assert.equal(decision.diagnostics.loneExposedBurials, 0);
  assert.equal(decision.diagnostics.loneExposedBurialAvoided, true);
});

test('a same-type drop onto the lone piece merges and is not a burial', () => {
  const pieces = [piece(9, 0)];
  const next = piece(9);
  const decision = decide(board(pieces, next));
  assert.ok(decision.diagnostics.merges > 0, 'expected the same-type merge to be taken');
  assert.equal(decision.diagnostics.loneExposedBurials, 0);
  assert.equal(loneBurials(pieces, next, decision.x), 0);
});

test('survival risk still beats burial avoidance when every alternative is fatal-tier', () => {
  // Two high garbage columns leave only the slot above the lone type-14 piece
  // below the fatal clearance line; every other landing is risk=2, so the
  // strategy must keep the risk-0 burial rather than die avoiding it.
  const pieces = [piece(14, 0)];
  const next = piece(1);
  const columns = [
    { left: -3.2, right: -0.5, top: 2.9 },
    { left: 0.5, right: 3.2, top: 2.9 },
  ];
  const decision = decide(board(pieces, next, {
    garbage: { ratio: 0, height: FLOOR, gauge: 0, columns },
  }));
  assert.equal(decision.diagnostics.risk, 0, 'expected the surviving burial to win over fatal alternatives');
  assert.ok(decision.diagnostics.loneExposedBurials > 0, 'expected the surviving move to still bury');
  assert.equal(decision.diagnostics.loneExposedBurialAvoided, false);
  assert.equal(loneBurials(pieces, next, decision.x, columns), decision.diagnostics.loneExposedBurials);
});

test('diagnostics expose lone-exposed burial fields additively', () => {
  // Both floor pieces are exposed with no same-type partner, so burying
  // candidates exist and the winner's avoidance flag is observable here too.
  const quiet = decide(board([piece(1, -1), piece(3, 1)], piece(2)));
  assert.equal(quiet.diagnostics.loneExposedBurials, 0);
  assert.equal(quiet.diagnostics.loneExposedBurialAvoided, true);
  assert.equal(typeof quiet.diagnostics.pairLaneBurials, 'number', 'existing fields unchanged');
});

test('burial_evidence replay counts lone-exposed burial on every move turn, not only lane turns', () => {
  const loneState = pieces => ({
    state: 'MOVE', pieces, next: piece(5), nextPieces: [piece(5)], hold: null, canHold: false,
    garbage: { ratio: 0, height: FLOOR, gauge: 0, columns: [] },
  });
  const s = analyzeRecords([{
    turn: 0, file: 'g.jsonl',
    state: loneState([piece(9, 0)]),
    decision: { x: 2.5, hold: false },
  }], { replayDecide: () => ({ x: 0, hold: false }) });
  assert.equal(s.laneOpportunityTurns, 0);
  assert.equal(s.replay.attempted, 0, 'lane replay stays gated on lane opportunities');
  assert.equal(s.replay.loneExposed.attempted, 1);
  assert.equal(s.replay.loneExposed.burialTurns, 1);
  assert.equal(s.replay.loneExposed.changedX, 1);
  assert.equal(s.recorded.loneExposedBurialTurns, 0);
});

test('burial_evidence replay lone-exposed reports avoidance of a recorded burial', () => {
  const loneState = pieces => ({
    state: 'MOVE', pieces, next: piece(5), nextPieces: [piece(5)], hold: null, canHold: false,
    garbage: { ratio: 0, height: FLOOR, gauge: 0, columns: [] },
  });
  const s = analyzeRecords([{
    turn: 0, file: 'g.jsonl',
    state: loneState([piece(9, 0)]),
    decision: { x: 0, hold: false },
  }], { replayDecide: () => ({ x: 2.5, hold: false }) });
  assert.equal(s.recorded.loneExposedBurialTurns, 1);
  assert.equal(s.replay.loneExposed.burialTurns, 0);
  assert.equal(s.replay.loneExposed.avoidedRecordedBurials, 1);
});
