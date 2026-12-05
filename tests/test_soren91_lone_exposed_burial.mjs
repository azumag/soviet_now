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

// Distilled from the real game_0022 turn 10 board (2026-12-04
// production history): the recorded/replayed decision drops next type 3 at x=2.75, which
// merges once (type 3 + type 3 -> type 4) and the merged piece comes to rest
// on an exposed lone type-1 piece. loneExposedBurialCount() exempts any move
// with merges > 0 because an immediate merge is guaranteed progress, not a
// burial placement, while burial_evidence countLoneExposedBurials() keeps its
// raw geometric meaning and still counts 1 here. This pins the merge
// exemption so a future change cannot silently demote merge moves as burials.
const GAME_0022_TURN10_PIECES = [
  { type: 6, x: 1.57, y: -0.18, r: 0.47, confidence: 0.45 },
  { type: 6, x: -2.81, y: -0.32, r: 0.47, confidence: 0.45 },
  { type: 7, x: 1.78, y: -0.67, r: 0.559, confidence: 0.8208186936764982 },
  { type: 5, x: 0.63, y: 0.08, r: 0.414, confidence: 0.8007424073157494 },
  { type: 6, x: -0.03, y: -0.37, r: 0.47, confidence: 0.45 },
  { type: 3, x: 3.16, y: -0.58, r: 0.316, confidence: 0.8150407496444022 },
  { type: 2, x: 0.97, y: -0.75, r: 0.259, confidence: 0.8095129344035762 },
  { type: 2, x: -0.14, y: -0.9, r: 0.259, confidence: 0.45 },
  { type: 1, x: 2.62, y: -0.81, r: 0.207, confidence: 0.8045489545478401 },
  { type: 1, x: -0.85, y: -0.21, r: 0.207, confidence: 0.7588188298000014 },
  { type: 1, x: -0.95, y: 0.27, r: 0.207, confidence: 0.45 },
  { type: 1, x: -2.01, y: -0.63, r: 0.207, confidence: 0.45 },
  { type: 3, x: -2, y: -0.95, r: 0.316, confidence: 0.45 },
];
// The recorded garbage mask is a uniform 28-column wall at top=-1.1956.
const GAME_0022_TURN10_COLUMNS = Array.from({ length: 28 }, (_, i) => {
  const left = -3.5 + i * 0.25;
  return { left, right: left + 0.25, top: -1.1955555555555555 };
});
const game0022Turn10Board = () => {
  const next = { type: 3, r: TYPE_RADII[3], confidence: 0.82 };
  const following = { type: 6, r: TYPE_RADII[6], confidence: 0.84 };
  return board(GAME_0022_TURN10_PIECES.map(p => ({ ...p })), next, {
    nextPieces: [next, following],
    garbage: { ratio: 0.3223577235772358, height: -1.1955555555555555, gauge: 0, columns: GAME_0022_TURN10_COLUMNS },
  });
};

test('merge-exempt collateral burial: an immediate merge is not demoted even when raw geometry counts a burial (game_0022 turn 10)', () => {
  const pieces = GAME_0022_TURN10_PIECES.map(p => ({ ...p }));
  const next = { type: 3, r: TYPE_RADII[3], confidence: 0.82 };
  const decision = decide(game0022Turn10Board());
  assert.ok(decision.diagnostics.merges > 0,
    `expected the recorded merge move to be taken, got x=${decision.x} merges=${decision.diagnostics.merges}`);
  assert.equal(decision.diagnostics.loneExposedBurials, 0,
    'merge moves are exempt from lone-exposed burial ranking');
  const raw = countLoneExposedBurials(
    simulateDrop(pieces, next, decision.x, GAME_0022_TURN10_COLUMNS),
    pieces,
    exposedPairLanes(pieces),
  );
  assert.ok(raw >= 1,
    'raw geometric baseline must still count the collateral burial (evidence meaning unchanged)');
});

test('a low-confidence lone piece does not trigger lone-exposed burial avoidance', () => {
  const lone = confidence => [piece(9, 0, FLOOR + TYPE_RADII[9], { confidence })];
  const next = piece(5);
  const confident = decide(board(lone(0.9), next));
  assert.equal(confident.diagnostics.loneExposedBurialAvoided, true);
  const uncertain = decide(board(lone(0.5), next));
  assert.equal(uncertain.diagnostics.loneExposedBurials, 0);
  assert.equal(uncertain.diagnostics.loneExposedBurialAvoided, false,
    'certainty < 0.6 pieces are not exposed, so no burial candidate exists to avoid');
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
