import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import sharp from 'sharp';
import { detectCalibration } from '../soren91/calibration.mjs';
import { analyzeScreenshot } from '../soren91/screenshot_analyzer.mjs';
import { detectCurrentPiece } from '../soren91/sprite_perception.mjs';

async function fixture(name) {
  const bytes = readFileSync(new URL(`./fixtures/soren91-sprites/${name}.jpg`, import.meta.url));
  const { data, info } = await sharp(bytes).ensureAlpha().raw().toBuffer({ resolveWithObject: true });
  return { data, width: info.width, height: info.height,
    cal: detectCalibration(data, info.width, info.height) };
}

const png = frame => sharp(frame.data, {
  raw: { width: frame.width, height: frame.height, channels: 4 },
}).png().toBuffer();

test('an ambiguous current keeps its located component for exclusion', async () => {
  const frame = await fixture('game_0010_turn_2');
  const detection = detectCurrentPiece(frame.data, frame.width, frame.height, frame.cal);
  assert.equal(detection.reason, 'ambiguous-flag');
  assert.equal(detection.piece, null);
  assert.ok(detection.component?.pixels?.length > 100, JSON.stringify(detection.component?.bounds));
  assert.ok(detection.component.bounds.top < frame.cal.board.top);
});

test('ambiguous cursor fragments never become board pieces above the deadline', async () => {
  // 2026-12-02 game 10 turn 2: the untyped cursor (133x79) was split into four
  // colour fragments at y≈4.3-4.6, so every candidate looked fatal (risk=2).
  const frame = await fixture('game_0010_turn_2');
  const state = await analyzeScreenshot(await png(frame), frame.cal);
  assert.equal(state.currentDetection, 'ambiguous-flag');
  assert.equal(state.pieces.length, 1, JSON.stringify(state.pieces));
  assert.ok(state.pieces.every(piece => piece.y + piece.r <= 3.32), JSON.stringify(state.pieces));
  assert.ok(state.pieces.every(piece => piece.y < 0), JSON.stringify(state.pieces));
});

test('detected currents keep their own pixels out of the board as before', async () => {
  const frame = await fixture('game_0011_turn_11');
  const state = await analyzeScreenshot(await png(frame), frame.cal);
  assert.equal(state.currentDetection, 'detected-current');
  assert.ok(state.pieces.every(piece => piece.y + piece.r <= 3.32), JSON.stringify(state.pieces));
});
