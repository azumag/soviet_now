import test from 'node:test';
import assert from 'node:assert/strict';
import sharp from 'sharp';
import { detectCalibration } from '../soren91/calibration.mjs';
import { analyzeScreenshot, detectOjamaGauge } from '../soren91/screenshot_analyzer.mjs';
import { decide, TYPE_RADII } from '../soren91/strategy.mjs';

async function fixture(name) {
  const path = new URL(`fixtures/soren91-sprites/${name}`, import.meta.url).pathname;
  const { data, info } = await sharp(path).toColourspace('srgb').ensureAlpha().raw()
    .toBuffer({ resolveWithObject: true });
  const calibration = detectCalibration(data, info.width, info.height);
  return { path, data, width: info.width, height: info.height, calibration };
}

for (const [name, min, max] of [
  ['game_0044_turn_2.jpg', 0.04, 0.11],
  ['game_0008_turn_2_20261015.jpg', 0.80, 0.90],
  ['game_0011_turn_7.jpg', 0.12, 0.21],
  ['game_0011_turn_11.jpg', 0.72, 0.83],
  ['game_0013_turn_1.jpg', 0.41, 0.52],
]) {
  test(`detects the descending warning badge in ${name}`, async () => {
    const frame = await fixture(name);
    const gauge = detectOjamaGauge(frame.data, frame.width, frame.height, frame.calibration);
    assert.ok(gauge.level >= min && gauge.level <= max, `${name}: ${gauge.level}`);
  });
}

for (const name of ['game_0010_turn_2.jpg', 'game_0011_turn_14.jpg', 'ready_20261015.jpg']) {
  test(`no warning badge stays zero in ${name}`, async () => {
    const frame = await fixture(name);
    assert.equal(detectOjamaGauge(frame.data, frame.width, frame.height, frame.calibration).level, 0);
  });
}

test('incomplete calibration fails closed', () => {
  const data = Buffer.alloc(10 * 10 * 4);
  assert.equal(detectOjamaGauge(data, 10, 10, {}).level, 0);
});

test('analyzeScreenshot publishes the measured warning level', async () => {
  const frame = await fixture('game_0008_turn_2_20261015.jpg');
  const observation = await analyzeScreenshot(frame.path, JSON.parse(JSON.stringify(frame.calibration)));
  assert.equal(observation.garbage.gauge, 0.85);
});

function calibration720() {
  return {
    board: { left: 442, right: 836, top: 223, bottom: 691, width: 394, height: 468 },
    arena: { left: 442, right: 836, top: 135, bottom: 691, width: 394, height: 556 },
    walls: { leftOuter: 425, leftInner: 442, rightInner: 836, rightOuter: 836 },
  };
}

function paintBadge(data, width, left, top) {
  for (let y = top; y < top + 34; y++) {
    for (let x = left; x < left + 38; x++) {
      const stripe = (y - top) % 8;
      const blueCanton = x - left < 15 && y - top < 14;
      const colour = blueCanton ? [40, 55, 125] : stripe < 4 ? [160, 15, 35] : [51, 51, 51];
      data.set([...colour, 255], (y * width + x) * 4);
    }
  }
}

test('the furthest descended badge wins when several warnings are visible', () => {
  const width = 1280, height = 720;
  const data = Buffer.alloc(width * height * 4);
  for (let i = 0; i < data.length; i += 4) data.set([51, 51, 51, 255], i);
  paintBadge(data, width, 386, 286);
  paintBadge(data, width, 386, 526);
  const gauge = detectOjamaGauge(data, width, height, calibration720());
  assert.ok(gauge.level >= 0.62 && gauge.level <= 0.74, `level=${gauge.level}`);
});

const replayPiece = (type, x, y, r, confidence, typeConfidence) => ({
  type, x, y, r, confidence, measuredRadius: r,
  typeEvidence: type ? 'radius-only' : 'untyped-silhouette', typeConfidence,
});
const replayPreview = type => ({
  type, r: { 1: 0.207, 7: 0.559, 8: 0.66, 11: 0.982 }[type],
  confidence: 0.82, typeConfidence: 0.82,
});

function game24Turn16(gauge) {
  const columns = Array.from({ length: 28 }, (_, i) => ({
    left: -3.5 + i * 0.25,
    right: -3.25 + i * 0.25,
    top: -1.942222222222222,
  }));
  return {
    state: 'MOVE',
    pieces: [
      replayPiece(9, 0.52, -0.6, 0.746, 0.825, 0.817),
      replayPiece(8, -0.86, -1.37, 0.66, 0.82, 0.804),
      replayPiece(3, 1.73, 1.15, 0.316, 0.791, 0.663),
      replayPiece(1, 2.22, 1.41, 0.207, 0.844, 0.822),
      replayPiece(0, 2.25, -0.29, 1.3227, 0.45, 0),
      replayPiece(0, -1.89, 0.35, 1.4311, 0.45, 0),
      replayPiece(0, 0.2, 1.29, 0.9424, 0.45, 0),
      replayPiece(0, -2.48, -1.26, 0.7815, 0.45, 0),
    ],
    next: replayPreview(1),
    nextPieces: [replayPreview(1), replayPreview(7), replayPreview(11)],
    hold: replayPreview(8),
    holdKnownEmpty: false,
    canHold: true,
    garbage: { ratio: 0.266, height: -1.942, gauge, columns },
  };
}

test('an imminent warning makes the measured replay take its reachable defensive merge', () => {
  const unpressured = decide(game24Turn16(0));
  assert.equal(unpressured.x, 3);
  assert.equal(unpressured.diagnostics.merges, 0);

  const pressured = decide(game24Turn16(0.86));
  assert.ok(Math.abs(pressured.x - 2.106) < 0.001, JSON.stringify(pressured));
  assert.equal(pressured.diagnostics.merges, 1);
  assert.equal(pressured.diagnostics.risk, unpressured.diagnostics.risk);
  assert.equal(pressured.hold, false);
});

function game24Turn16WithTargetConfidence(gauge, typeConfidence) {
  const state = game24Turn16(gauge);
  state.pieces = state.pieces.map(p => (
    p.type === 1 ? { ...p, typeConfidence } : p
  ));
  return state;
}

test('pressure does not turn low-confidence radius evidence into a merge', () => {
  const pressured = decide(game24Turn16WithTargetConfidence(0.86, 0.59));
  assert.equal(pressured.x, 3);
  assert.equal(pressured.diagnostics.merges, 0);
});

const currentPiece = type => ({
  type,
  r: TYPE_RADII[type],
  confidence: 0.9,
  typeConfidence: 0.9,
});

function v221PressureBoard(gauge, ratio) {
  const next = currentPiece(1);
  return {
    state: 'MOVE',
    pieces: [{ ...currentPiece(1), x: 0, y: 2.7 }],
    next,
    nextPieces: [next],
    garbage: { ratio, height: -5, gauge, columns: [] },
  };
}

test('pressure does not promote a merge that remains at the fatal margin', () => {
  const unpressured = decide(v221PressureBoard(0, 0));
  assert.ok(Math.abs(unpressured.x) > 0.414, JSON.stringify(unpressured));
  assert.equal(unpressured.diagnostics.merges, 0);

  const pressured = decide(v221PressureBoard(1, 1));
  assert.equal(pressured.x, unpressured.x, JSON.stringify(pressured));
  assert.equal(pressured.diagnostics.merges, 0);
  assert.ok(pressured.diagnostics.clearance > 0.4, JSON.stringify(pressured));
  assert.ok(pressured.diagnostics.risk < 2, JSON.stringify(pressured));
});
