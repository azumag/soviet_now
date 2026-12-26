import test from 'node:test';
import assert from 'node:assert/strict';
import { performance } from 'node:perf_hooks';
import { readFileSync, mkdtempSync, mkdirSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { execFileSync } from 'node:child_process';
import { createRequire } from 'node:module';
import { decide, landingAt, simulateDrop, TYPE_RADII } from '../soren91/strategy.mjs';
import { TYPE_RADII as IMAGE_RADII, detectPieces, detectNextPieces, measureGarbage, analyzeScreenshot, detectGameState, detectMergeFlash } from '../soren91/screenshot_analyzer.mjs';
import { detectCalibration } from '../soren91/calibration.mjs';
import { DEFAULT_MAX_STALE_MS, gateObservation, maxStaleMs, usableCalibration } from '../soren91/observation_guard.mjs';
const sharp = createRequire(new URL('../soren91/package.json', import.meta.url))('sharp');
const piece = (type, x = 0, y = -5 + TYPE_RADII[type], extra = {}) => ({ type, r: TYPE_RADII[type], x, y, confidence: 0.9, ...extra });
const board = (pieces = [], next = piece(1), extra = {}) => ({ state: 'MOVE', pieces, next, nextPieces: [next], garbage: { ratio: 0, height: -5, gauge: 0 }, ...extra });
const cal = () => ({ screen: { width: 1280, height: 720 }, confidence: 0.82, method: 'deadline-floor', coordinateSchema: 2, arena: { left: 450, right: 800, top: 130, bottom: 636, width: 350, height: 506 }, hud: { top: 0, bottom: 130 }, board: { left: 450, right: 800, top: 220, bottom: 636, width: 350, height: 416 } });
function image(w = 1280, h = 720) {
  const data = Buffer.alloc(w * h * 4);
  for (let i = 0; i < data.length; i += 4) { data[i] = data[i + 1] = data[i + 2] = 50; data[i + 3] = 255; }
  return { data, w, h };
}
function disc(im, x, y, r, rgb = [200, 50, 50]) {
  for (let py = Math.max(0, Math.ceil(y - r)); py < Math.min(im.h, y + r); py++) {
    for (let px = Math.max(0, Math.ceil(x - r)); px < Math.min(im.w, x + r); px++) {
      if ((px - x) ** 2 + (py - y) ** 2 > r * r) continue;
      const color = typeof rgb === 'function' ? rgb(px, py) : rgb;
      const i = (py * im.w + px) * 4;
      im.data[i] = color[0]; im.data[i + 1] = color[1]; im.data[i + 2] = color[2];
    }
  }
}
function ellipse(im, cx, cy, rx, ry, rgb) {
  for (let y = cy - ry; y <= cy + ry; y++) {
    for (let x = cx - rx; x <= cx + rx; x++) {
      if (((x - cx) / rx) ** 2 + ((y - cy) / ry) ** 2 > 1) continue;
      const color = typeof rgb === 'function' ? rgb(x, y) : rgb;
      const i = (y * im.w + x) * 4;
      im.data[i] = color[0]; im.data[i + 1] = color[1]; im.data[i + 2] = color[2];
    }
  }
}
function lightMulticolourSilhouette(im) {
  ellipse(im, 610, 550, 45, 35, [216, 216, 216]);
  disc(im, 600, 545, 7, [220, 40, 40]);
  disc(im, 622, 558, 6, [40, 90, 220]);
}
const approx = (a, b, tolerance = 1e-9) => assert.ok(Math.abs(a - b) <= tolerance, `${a} != ${b}`);

test('canonical radii agree with image recognition for all 15 types', () => assert.deepEqual(TYPE_RADII, IMAGE_RADII));
test('empty landing has no fabricated settling buffer', () => approx(landingAt([], piece(1), 0), -4.793));
test('circle-edge contact is lower than rectangular top stacking', () => approx(landingAt([piece(6, 0)], piece(1), 0.6), -5 + 0.47 + Math.sqrt(0.677 ** 2 - 0.6 ** 2)));
test('landing is enumeration-order invariant', () => {
  const ps = [piece(2, 0, -4), piece(3, 0.2, -2), piece(4, 0.1, -3)];
  assert.equal(landingAt(ps, piece(1), 0), landingAt([...ps].reverse(), piece(1), 0));
});
test('first-contact merge consumes both and promotes once', () => {
  const r = simulateDrop([piece(1)], piece(1), 0);
  assert.equal(r.merges, 1); assert.equal(r.pieces.length, 1); assert.equal(r.placed.type, 2);
});
test('cannot merge with a same type hidden below a different blocker', () => {
  const r = simulateDrop([piece(1), piece(5, 0, -3)], piece(1), 0);
  assert.equal(r.merges, 0); assert.equal(r.pieces.length, 3);
});
test('unknown or uncertain targets are obstacles, never merge rewards', () => {
  assert.equal(simulateDrop([piece(1, 0, -4.793, { confidence: 0.3 })], piece(1), 0).merges, 0);
  assert.ok(landingAt([{ type: 0, x: 0, y: 1, r: 0.5 }], piece(1), 0) > 1);
});
test('radius-only type uncertainty blocks merge prediction but preserves geometry', () => {
  const uncertain = piece(1, 0, -4.793, { typeEvidence: 'radius-only', typeConfidence: 0.45 });
  const uncertainDrop = simulateDrop([uncertain], piece(1), 0);
  assert.equal(uncertainDrop.merges, 0);
  assert.equal(uncertainDrop.pieces.length, 2);
  assert.ok(uncertainDrop.landingY > -5, 'the uncertain piece still occupies space');
  const certainRadiusEstimate = piece(1, 0, -4.793, { typeEvidence: 'radius-only', typeConfidence: 0.9 });
  assert.equal(simulateDrop([certainRadiusEstimate], piece(1), 0).merges, 1);
});
test('promoted pieces retain type evidence through a chain merge', () => {
  const typed = (type, x = 0, y = -5 + TYPE_RADII[type]) => piece(type, x, y, {
    confidence: 0.45, typeConfidence: 0.8, typeEvidence: 'radius-only',
  });
  const r = simulateDrop([typed(1), typed(2, TYPE_RADII[2] * 2)], typed(1), 0);
  assert.equal(r.merges, 2);
  assert.equal(r.placed.type, 3);
  assert.equal(r.placed.typeConfidence, 0.8);
});

test('terminal type 15 never creates type 16 or disappears', () => {
  const r = simulateDrop([piece(15)], piece(15), 0); assert.equal(r.merges, 0); assert.equal(r.pieces.length, 2);
});
test('v221 fatal sign regression: choose low lane instead of a near-deadline merge', () => {
  const b = board([piece(1, 0, 2.7)]);
  const d = decide(b); assert.ok(Math.abs(d.x) > 0.414, JSON.stringify(d)); assert.ok(d.diagnostics.risk < 2); approx(d.diagnostics.landingY, -4.793);
});
test('retained replay: unsupported high cursor observations do not fabricate deadline risk', () => {
  // Distilled from retained game 8 turn 7. The screenshot shows the settled
  // board on the garbage surface while two cursor-like detections float near
  // the deadline. Only the uncertain duplicate may be removed; the retained
  // certain observation is below the warning threshold in this fixture.
  const columns = [{ left: -3.5, right: 3.5, top: -2.512 }];
  const ps = [
    piece(7, 2.37, -1.86, { confidence: 0.79 }),
    piece(7, -2.83, -1.82, { confidence: 0.82 }),
    piece(6, 2.99, -1.46, { confidence: 0.81 }),
    piece(3, 2.86, -1.00, { confidence: 0.45 }),
    piece(3, 1.19, -1.94, { confidence: 0.45 }),
    piece(4, -0.43, -2.22, { confidence: 0.82 }),
    piece(2, 1.01, -2.30, { confidence: 0.85 }),
    piece(2, -1.00, -2.20, { confidence: 0.83 }),
    piece(1, -1.84, -1.80, { confidence: 0.84 }),
    piece(1, -1.97, -2.29, { confidence: 0.80 }),
    piece(1, -2.37, -2.30, { confidence: 0.69 }),
    piece(1, 0.05, 2.38, { confidence: 0.84 }),
    piece(1, -0.07, 2.68, { confidence: 0.45 }),
  ];
  const current = piece(4);
  const d = decide(board(ps, current, {
    nextPieces: [current, piece(1), null],
    hold: piece(5),
    canHold: true,
    garbage: { ratio: 0.265, height: -2.512, gauge: 0, columns },
  }));
  assert.equal(d.diagnostics.ignoredUnsupportedHigh, 1, JSON.stringify(d));
  assert.equal(d.diagnostics.risk, 0, JSON.stringify(d));
  assert.ok(d.diagnostics.merges >= 1, JSON.stringify(d));
});

test('retained replay: chain-aware merged futures keep type evidence', () => {
  const recordedPiece = (type, x, y, r, confidence, typeConfidence) => ({
    type, x, y, r, confidence, measuredRadius: r,
    typeEvidence: type ? 'radius-only' : 'untyped-silhouette', typeConfidence,
  });
  const previewPiece = (type, confidence) => ({
    type, r: { 5: 0.414, 6: 0.47, 7: 0.559, 8: 0.66 }[type],
    confidence, fallback: false, recognitionSource: 'flag-template',
  });
  const columns = Array.from({ length: 28 }, (_, i) => ({
    left: -3.5 + i * 0.25,
    right: -3.25 + i * 0.25,
    top: -3.968888888888889,
  }));
  const ps = [
    recordedPiece(13, -0.1, -2.01, 1.207, 0.7302176545014881, 0.7507602771346215),
    recordedPiece(8, 3.03, -2.79, 0.66, 0.83696761981184, 0.8302539694118788),
    recordedPiece(7, -0.18, -0.34, 0.559, 0.45, 0.7336038019229313),
    recordedPiece(4, -2.91, -1.16, 0.38, 0.8377049810600639, 0.8176446870001681),
    recordedPiece(3, 0.72, -0.76, 0.316, 0.7932308492164997, 0.6703507886598091),
    recordedPiece(2, -0.81, -0.52, 0.259, 0.45, 0.6301243678358727),
    recordedPiece(2, -1.9, -1.97, 0.259, 0.45, 0.6301243678358727),
    recordedPiece(1, -2.47, -1.31, 0.207, 0.8379958163551432, 0.7920087746625276),
    recordedPiece(1, 1.31, -1.1, 0.207, 0.8220420369940992, 0.7149373767830879),
    recordedPiece(0, -1.54, -3.24, 1.1500682910662055, 0.45, 0),
    recordedPiece(0, 2.04, -2.65, 1.1669765054034837, 0.45, 0),
  ];
  const current = previewPiece(5, 0.8);
  const d = decide(board(ps, current, {
    nextPieces: [current, previewPiece(7, 0.78), previewPiece(8, 0.79)],
    hold: previewPiece(6, 0.83),
    holdKnownEmpty: false,
    canHold: true,
    garbage: { ratio: 0.07737127371273712, height: -3.968888888888889, gauge: 0, columns },
  }));
  assert.equal(d.x, 3, JSON.stringify(d));
  assert.equal(d.hold, false);
  assert.equal(d.diagnostics.risk, 0, JSON.stringify(d));
});

test('physically supported high stack remains deadline-dangerous', () => {
  const r = TYPE_RADII[10];
  const ps = Array.from({ length: 5 }, (_, i) =>
    piece(10, 0, -5 + r + i * 2 * r));
  const d = decide(board(ps));
  assert.equal(d.diagnostics.ignoredUnsupportedHigh, 0, JSON.stringify(d));
  assert.equal(d.diagnostics.risk, 2, JSON.stringify(d));
});

test('crowding is a cost, not a positive reward', () => {
  const d = decide(board([piece(7, -1, -1), piece(8, -1.5, -2), piece(6, 0, -2)]));
  approx(d.diagnostics.landingY, -4.793);
});
test('prefers reachable merge over a merely nearby buried match', () => {
  const d = decide(board([piece(1, -1), piece(1, 1), piece(7, 1, -3.8)]));
  assert.ok(d.x < 0, JSON.stringify(d)); assert.ok(d.diagnostics.merges >= 1);
});
test('localized garbage is not a global imaginary floor', () => {
  const cols = [{ left: -3.5, right: -0.5, top: 2.7 }];
  approx(landingAt([], piece(1), 2, cols), -4.793);
  const d = decide(board([], piece(1), { garbage: { ratio: 0.5, gauge: 0.9, columns: cols } }));
  assert.ok(d.x - TYPE_RADII[1] > -0.5, JSON.stringify(d));
});
test('all bad boards still return finite bounded least-risk decisions', () => {
  const ps = [-3, -2, -1, 0, 1, 2, 3].map(x => piece(10, x, 2.7));
  const d = decide(board(ps)); assert.ok(Number.isFinite(d.x)); assert.equal(d.diagnostics.risk, 2);
  assert.ok(Number.isFinite(d.diagnostics.heuristicValue));
});
test('queue holes do not promote slot 3 into slot 2', () => {
  const ps = [piece(3, -1), piece(5, 1)];
  const a = decide(board(ps, piece(1), { nextPieces: [piece(1), null, piece(5)] }));
  const b = decide(board(ps)); assert.deepEqual(a, b);
});
test('low type-confidence NEXT stops lookahead instead of compacting later slots', () => {
  const queuePiece = (type, extra = {}) => ({ type, r: TYPE_RADII[type], confidence: 0.9, ...extra });
  const current = queuePiece(5);
  const uncertainNext = queuePiece(4, { typeEvidence: 'radius-only', typeConfidence: 0.45 });
  const laterMerge = queuePiece(2);
  const target = piece(2, -1.499);
  const input = extra => board([target], current, { nextPieces: [current, extra, laterMerge] });

  assert.deepEqual(decide(input(uncertainNext)), decide(input(null)));
});
test('lookahead carries negative values instead of zero-clipping', () => {
  const ps = [-2, 0, 2].map(x => piece(10, x, 1.7));
  const now = decide(board(ps));
  const later = decide(board(ps, piece(1), { nextPieces: [piece(1), piece(5)] }));
  assert.ok(later.diagnostics.heuristicValue < now.diagnostics.heuristicValue);
});
test('HOLD swaps only for a meaningful improvement and respects canHold', () => {
  const b = board([piece(5, 1)], piece(1), { hold: piece(5), canHold: true });
  assert.equal(decide(b).hold, true); assert.equal(decide({ ...b, canHold: false }).hold, false);
});
test('empty HOLD needs explicit evidence, not missing image detection', () => {
  const b = board([piece(5, 1)], piece(1), { hold: null, nextPieces: [piece(1), piece(5)], canHold: true });
  assert.equal(decide(b).hold, false); assert.equal(decide({ ...b, holdKnownEmpty: true }).hold, true);
});
test('safe clearance alone does not trigger HOLD for a merely smaller piece', () => {
  const current = piece(4);
  const b = board([], current, {
    hold: piece(2), canHold: true, nextPieces: [current, piece(1)],
  });
  const d = decide(b);
  assert.equal(d.diagnostics.pathRisk, 0, JSON.stringify(d));
  assert.equal(d.hold, false, JSON.stringify(d));
});
test('danger-zone clearance improvement still permits HOLD', () => {
  const pieces = [
    [7, 2.4493, -4.441], [8, -1.439, -4.34], [5, -1.9176, -3.3785],
    [9, 0.3519, -4.254], [2, 1.9758, -3.774], [2, 0.2511, -3.2541],
    [1, 0.2352, -2.7883], [7, -1.6739, -2.4365], [10, -0.315, -1.8905],
    [9, 0.7386, -0.697], [8, 1.0584, 0.6722], [9, 1.5631, 1.9845],
  ].map(([type, x, y]) => piece(type, x, y));
  const current = piece(9);
  const b = board(pieces, current, {
    hold: piece(5), canHold: true, nextPieces: [current, piece(2), piece(3)],
  });
  const normal = decide({ ...b, canHold: false });
  const held = decide(b);
  assert.equal(normal.diagnostics.pathRisk, 1, JSON.stringify(normal));
  assert.equal(held.diagnostics.pathRisk, 1, JSON.stringify(held));
  assert.ok(held.diagnostics.minFutureClearance > normal.diagnostics.minFutureClearance + 0.18,
    JSON.stringify({ normal: normal.diagnostics, held: held.diagnostics }));
  assert.equal(held.hold, true, JSON.stringify(held));
});
test('swap comparison preserves the reserve value of the already-held piece', () => {
  const pieces = [
    [6, 0.4567, -4.53], [6, -1.2956, -4.53],
    [4, -2.1324, -4.3809], [8, -0.9596, -3.4511],
  ].map(([type, x, y]) => piece(type, x, y));
  const current = piece(10);
  const b = board(pieces, current, {
    hold: piece(5), canHold: true, nextPieces: [current, piece(3), piece(7)],
  });
  // The raw plan improvement is only 14.22, just over the old one-sided +14
  // hysteresis. Counting the type-5 piece already in HOLD (reserve value 2)
  // on the no-swap side makes this marginal size/shape trade insufficient.
  assert.equal(decide(b).hold, false, JSON.stringify(decide(b)));
});
test('same-type HOLD is not spent on a tie', () => assert.equal(decide(board([], piece(1), { canHold: true, hold: piece(1) })).hold, false));
test('reject missing/current fallback instead of blind center click', () => {
  assert.throws(() => decide(board([], null)));
  assert.throws(() => decide(board([], piece(1, 0, 0, { fallback: true }))));
});
test('does not mutate caller state', () => {
  const b = board([piece(1), piece(4, 1)], piece(2), { nextPieces: [piece(2), piece(3), piece(4)], canHold: true, hold: piece(1) });
  const before = structuredClone(b); decide(b); assert.deepEqual(b, before);
});
test('data-URL strategy snapshot remains importable without relative imports', async () => {
  const source = readFileSync(new URL('../soren91/strategy.mjs', import.meta.url), 'utf8');
  const mod = await import(`data:text/javascript;base64,${Buffer.from(source).toString('base64')}`);
  assert.ok(Number.isFinite(mod.decide(board()).x));
});
test('seeded noisy boards: finite decisions, legal walls and deterministic results', () => {
  let seed = 0x91;
  const random = () => ((seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0) / 2 ** 32);
  for (let trial = 0; trial < 80; trial++) {
    const ps = Array.from({ length: Math.floor(random() * 25) }, () => {
      const t = 1 + Math.floor(random() * 12), r = TYPE_RADII[t];
      return piece(t, (random() * 2 - 1) * (3.5 - r), -5 + r + random() * 6.5);
    });
    const t = 1 + Math.floor(random() * 15), b = board(ps, piece(t));
    const a = decide(b); assert.deepEqual(a, decide(b)); assert.ok(Math.abs(a.x) <= Math.min(3, 3.5 - TYPE_RADII[t]));
  }
});

test('image: detects a small circle without systematic radius shrink', () => {
  const im = image(), c = cal(); disc(im, 625, 550, TYPE_RADII[3] * 50);
  const ps = detectPieces(im.data, im.w, im.h, c); assert.equal(ps.length, 1); assert.equal(ps[0].type, 3, JSON.stringify(ps));
});
test('image: uncalibrated red hue cannot turn size-3 circle into type 2', () => {
  const im = image(), c = cal(); disc(im, 625, 550, TYPE_RADII[3] * 50, [220, 100, 50]);
  const ps = detectPieces(im.data, im.w, im.h, c); assert.equal(ps[0].type, 3, JSON.stringify(ps));
});
test('image: two nearby complete circles remain two pieces', () => {
  const im = image(), c = cal(); disc(im, 610, 550, 10.35); disc(im, 634, 550, 10.35);
  assert.equal(detectPieces(im.data, im.w, im.h, c).length, 2);
});
test('image: touching radius-only circles keep usable type evidence when their radii fit', () => {
  const im = image(), c = cal(); disc(im, 610, 550, 10.35); disc(im, 634, 550, 10.35);
  const ps = detectPieces(im.data, im.w, im.h, c);
  assert.equal(ps.length, 2);
  assert.ok(ps.every(p => p.confidence > 0.6), JSON.stringify(ps));
  assert.ok(ps.every(p => p.typeEvidence === 'radius-only' && p.typeConfidence > 0.6), JSON.stringify(ps));
});
test('image: an undersized radius-only fragment does not become merge type evidence', () => {
  const im = image(), c = cal(); disc(im, 625, 550, TYPE_RADII[1] * 50 * 0.6);
  const ps = detectPieces(im.data, im.w, im.h, c);
  assert.equal(ps.length, 1, JSON.stringify(ps));
  assert.equal(ps[0].typeEvidence, 'radius-only');
  assert.ok(ps[0].confidence > 0.6, JSON.stringify(ps));
  assert.ok(ps[0].typeConfidence < 0.6, JSON.stringify(ps));
});
test('image: an isolated radius-only circle keeps size type evidence', () => {
  const im = image(), c = cal(); disc(im, 625, 550, TYPE_RADII[3] * 50);
  const ps = detectPieces(im.data, im.w, im.h, c);
  assert.equal(ps.length, 1);
  assert.equal(ps[0].typeEvidence, 'radius-only');
  assert.ok(ps[0].typeConfidence > 0.6, JSON.stringify(ps));
});

test('image: a dark silhouette with colour fragments remains one untyped obstacle', () => {
  const im = image(), c = cal();
  const cx = 625, cy = 550, rx = 55, ry = 40;
  for (let y = cy - ry; y <= cy + ry; y++) {
    for (let x = cx - rx; x <= cx + rx; x++) {
      if (((x - cx) / rx) ** 2 + ((y - cy) / ry) ** 2 > 1) continue;
      const i = (y * im.w + x) * 4;
      im.data[i] = im.data[i + 1] = im.data[i + 2] = 0;
    }
  }
  disc(im, cx + 12, cy - 4, 8, [230, 190, 30]);
  const ps = detectPieces(im.data, im.w, im.h, c);
  assert.equal(ps.length, 1, JSON.stringify(ps));
  assert.equal(ps[0].type, 0, JSON.stringify(ps));
  assert.equal(ps[0].typeEvidence, 'untyped-silhouette');
  assert.equal(ps[0].typeConfidence, 0);
  assert.ok(ps[0].confidence <= 0.45, JSON.stringify(ps));
  assert.ok(ps[0].measuredRadius > 0.5, JSON.stringify(ps));
});
test('image: a non-dark multicolour silhouette with interior fragments remains an untyped obstacle', () => {
  const im = image(), c = cal();
  lightMulticolourSilhouette(im);
  const ps = detectPieces(im.data, im.w, im.h, c);
  assert.equal(ps.length, 1, JSON.stringify(ps));
  assert.equal(ps[0].type, 0, JSON.stringify(ps));
  assert.equal(ps[0].typeEvidence, 'untyped-silhouette');
  assert.equal(ps[0].typeConfidence, 0);
  assert.ok(ps[0].confidence <= 0.45, JSON.stringify(ps));
  assert.ok(ps[0].measuredRadius > 0.5, JSON.stringify(ps));
});
test('image: bounding-box contact without pixel overlap does not discard an ambiguous silhouette', () => {
  const im = image(), c = cal();
  lightMulticolourSilhouette(im);
  disc(im, 664, 520, 10, [220, 160, 30]);
  const ps = detectPieces(im.data, im.w, im.h, c);
  assert.equal(ps.length, 2, JSON.stringify(ps));
  const obstacle = ps.find(p => p.typeEvidence === 'untyped-silhouette');
  assert.ok(obstacle, JSON.stringify(ps));
  assert.equal(obstacle.type, 0, JSON.stringify(ps));
  assert.equal(obstacle.typeConfidence, 0);
  assert.ok(obstacle.confidence <= 0.45, JSON.stringify(ps));
  assert.ok(obstacle.measuredRadius > 0.5, JSON.stringify(ps));
  const typed = ps.filter(p => p.typeEvidence !== 'untyped-silhouette');
  assert.equal(typed.length, 1, JSON.stringify(ps));
  assert.equal(typed[0].type, 1, JSON.stringify(ps));
  assert.ok(Math.hypot(typed[0].x - 0.77, typed[0].y - -2.68) < 0.08, JSON.stringify(ps));
});
test('image: contacting ambiguous silhouettes remain untyped obstacles', async () => {
  const frame = readFileSync(new URL('./fixtures/soren91-sprites/game_0044_turn_2.jpg', import.meta.url));
  const calibration = {
    coordinateSchema: 2,
    screen: { width: 1280, height: 720 },
    board: { left: 442, right: 836, top: 223, bottom: 691, width: 394, height: 468 },
    arena: { left: 442, right: 836, top: 135, bottom: 691, width: 394, height: 556 },
    hud: { top: 0, bottom: 135 },
    confidence: 0.82,
  };
  await analyzeScreenshot(frame, calibration);
  const state = await analyzeScreenshot(frame, calibration);
  assert.equal(state.pieces.length, 2, JSON.stringify(state.pieces));
  assert.ok(state.pieces.every(p => p.type === 0
    && p.typeEvidence === 'untyped-silhouette'
    && p.typeConfidence === 0
    && p.confidence <= 0.45), JSON.stringify(state.pieces));
  assert.ok(state.pieces.some(p => Math.hypot(p.x - -1.96, p.y - -3.66) < 0.08 && p.measuredRadius > 0.9), JSON.stringify(state.pieces));
  assert.ok(state.pieces.some(p => Math.hypot(p.x - 0.63, p.y - -3.79) < 0.08 && p.measuredRadius > 0.7), JSON.stringify(state.pieces));
});
test('image: multicolour flag fragments form one circle', () => {
  const im = image(), c = cal(); disc(im, 625, 550, 19, (_x, y) => y < 550 ? [210, 50, 50] : [50, 100, 210]);
  const ps = detectPieces(im.data, im.w, im.h, c); assert.equal(ps.length, 1, JSON.stringify(ps));
  assert.ok(ps[0].type >= 3 && ps[0].type <= 5, JSON.stringify(ps));
});
test('image: real piece at former magic ghost coordinate is retained', () => {
  const im = image(), c = cal(); disc(im, 450 + (-1.64 + 3.5) * 50, 636 - (1.91 + 5) * 50, 10.35);
  assert.equal(detectPieces(im.data, im.w, im.h, c).length, 1);
});
test('image: disconnected flag colours are not counted again as whole-colour obstacles', () => {
  const c = cal();
  const detect = blueLeft => {
    const im = image();
    for (let y = 480; y < 504; y++) for (let x = 580; x < 605; x++) {
      const rgb = x < 592 ? [220, 50, 50] : x >= blueLeft && x < blueLeft + 12 ? [50, 100, 220] : null;
      if (rgb) { const i = (y * im.w + x) * 4; im.data.set(rgb, i); }
    }
    return detectPieces(im.data, im.w, im.h, c);
  };
  const apart = detect(593), touching = detect(592);
  assert.equal(apart.length, 1, JSON.stringify(apart));
  assert.equal(touching.length, 1, JSON.stringify(touching));
  gateObservation(board(apart), c, 1000);
  assert.equal(gateObservation(board(touching), c, 4000).state, 'MOVE');
});
test('image: blank NEXT has three null slots, never fabricated type 1', () => {
  const im = image(); assert.deepEqual(detectNextPieces(im.data, im.w, im.h, cal()), [null, null, null]);
});
test('image: a coloured fragment in the former vertical NEXT ROI is not a country', () => {
  const im = image(); disc(im, 730, 155, 14, [220, 100, 50]);
  assert.deepEqual(detectNextPieces(im.data, im.w, im.h, cal()), [null, null, null]);
});
test('image: proportional resolution and fractional ROI are bounded', () => {
  const im = image(640, 360), c = cal();
  c.board = Object.fromEntries(Object.entries(c.board).map(([k, v]) => [k, v / 2 + (k === 'left' ? 0.1 : 0)]));
  c.arena = Object.fromEntries(Object.entries(c.arena).map(([k, v]) => [k, v / 2]));
  c.hud = { top: 0, bottom: c.arena.top };
  c.screen = { width: 640, height: 360 };
  disc(im, 312.5, 275, TYPE_RADII[3] * 25);
  assert.ok(detectPieces(im.data, im.w, im.h, c).length > 0);
  assert.equal(detectNextPieces(im.data, im.w, im.h, c).length, 3);
});
test('image: garbage occupancy counts background and reports local surfaces', () => {
  const im = image(), c = cal();
  for (let y = 560; y < 630; y++) for (let x = 460; x < 550; x++) {
    const i = (y * im.w + x) * 4; im.data[i] = im.data[i + 1] = im.data[i + 2] = 150;
  }
  const g = measureGarbage(im.data, im.w, im.h, c);
  assert.ok(g.ratio > 0.02 && g.ratio < 0.1, JSON.stringify(g));
  assert.ok(g.columns.length > 0 && g.columns.every(c => c.right < 0));
});
test('image: gray UI hairline does not make a high garbage wall', () => {
  const im = image(), c = cal();
  for (let x = 460; x < 790; x++) { const i = (238 * im.w + x) * 4; im.data[i] = im.data[i + 1] = im.data[i + 2] = 150; }
  assert.equal(measureGarbage(im.data, im.w, im.h, c).columns.length, 0);
});
test('image: luminous merge flash is separated from matte flag yellow and white light', () => {
  const c = cal();
  const flashImage = image();
  disc(flashImage, 620, 500, 10, [255, 235, 120]);
  const flash = detectMergeFlash(flashImage.data, flashImage.w, flashImage.h, c);
  assert.equal(flash.active, true, JSON.stringify(flash));
  assert.ok(flash.ratio >= 0.0015, JSON.stringify(flash));

  const matteImage = image();
  disc(matteImage, 620, 500, 30, [235, 190, 20]);
  assert.equal(detectMergeFlash(matteImage.data, matteImage.w, matteImage.h, c).active, false);

  const whiteImage = image();
  disc(whiteImage, 620, 500, 30, [250, 250, 240]);
  assert.equal(detectMergeFlash(whiteImage.data, whiteImage.w, whiteImage.h, c).active, false);
});
test('gate: first frame waits, second stable frame permits MOVE', () => {
  const c = cal(), b = board([piece(1)]);
  assert.equal(gateObservation(b, c, 1000).state, 'DROP');
  assert.equal(gateObservation(b, c, 1300).state, 'MOVE');
});
test('gate: missing preview never becomes a WAITING/round-end event', () => {
  const c = cal(); const o = gateObservation(board([], null), c, 1000);
  assert.equal(o.state, 'DROP'); assert.equal(o.perception.reason, 'unknown-current');
});
test('gate: moving board waits then recovers without carrying stale pieces', () => {
  const c = cal(); gateObservation(board([piece(1, 0, 1)]), c, 1000);
  const b = board([piece(1, 0, -3)]);
  const first = gateObservation(b, c, 1300); assert.equal(first.state, 'DROP'); assert.equal(first.pieces[0].y, -3);
  assert.equal(gateObservation(b, c, 1600).state, 'MOVE');
});
test('gate: real WAITING clears history; new round reconfirms', () => {
  const c = cal(), b = board(); gateObservation(b, c, 1000); gateObservation(b, c, 1300);
  assert.equal(gateObservation({ ...b, state: 'WAITING' }, c, 1500).state, 'WAITING');
  assert.equal(gateObservation(b, c, 1800).state, 'DROP');
});
test('gate: cached geometry for a different resolution is unusable', () => assert.equal(usableCalibration(cal(), 640, 360), false));
test('gate: a slow remote-CDP loop period still confirms MOVE', () => {
  // 2026-09-16: the cdp-host (SOREN91_SHARED_BROWSER) loop measured ~5-6s per
  // iteration, so the old hard-coded 5s freshness window rejected every frame
  // and the bot never left DROP (no drops, no play, no comments).
  const c = cal(), b = board([piece(1)]);
  assert.equal(gateObservation(b, c, 1000).state, 'DROP');
  assert.equal(gateObservation(b, c, 7000).state, 'MOVE');
  assert.equal(gateObservation(b, c, 13000).state, 'MOVE');
});
test('gate: stale window is bounded and configurable', () => {
  assert.equal(DEFAULT_MAX_STALE_MS, 15_000);
  assert.equal(maxStaleMs({}), 15_000);
  assert.equal(maxStaleMs({ SOREN91_OBSERVATION_MAX_STALE_MS: '30000' }), 30_000);
  assert.equal(maxStaleMs({ SOREN91_OBSERVATION_MAX_STALE_MS: '0' }), 15_000);
  assert.equal(maxStaleMs({ SOREN91_OBSERVATION_MAX_STALE_MS: 'nope' }), 15_000);
  const c = cal(), b = board([piece(1)]);
  assert.equal(gateObservation(b, c, 1000).state, 'DROP');
  // Older than the window -> one more confirmation frame, never a stale MOVE.
  assert.equal(gateObservation(b, c, 1000 + DEFAULT_MAX_STALE_MS + 1).state, 'DROP');
  assert.equal(gateObservation(b, c, 1000 + DEFAULT_MAX_STALE_MS + 2).state, 'MOVE');
});
async function realFrame() {
  const png = readFileSync(new URL('./fixtures/soren91-sprites/game_0013_turn_1.jpg', import.meta.url));
  const { data, info } = await sharp(png).ensureAlpha().raw().toBuffer({ resolveWithObject: true });
  return { png, data, w: info.width, h: info.height, c: detectCalibration(data, info.width, info.height) };
}
test('Sharp decode → current/HUD/physical board → guard → real strategy contract', async () => {
  const { png, c } = await realFrame();
  assert.equal((await analyzeScreenshot(png, c)).state, 'DROP');
  const state = await analyzeScreenshot(png, c); assert.equal(state.state, 'MOVE', JSON.stringify(state));
  assert.equal(state.next.type, 7, 'the visible Azerbaijan is current');
  assert.deepEqual(state.nextPieces.map(p => p?.type ?? null), [7, 5, 3]);
  assert.ok(state.pieces.some(p => p.y < 0), 'the dropped Belarus remains a physical obstacle');
  assert.ok(state.pieces.every(p => p.y < 3.32), 'the controllable current is not physical occupancy');
  assert.ok(Number.isFinite(decide(state).x));
});

test('Sharp decode → luminous merge flash rejects the first frame before stability', async () => {
  const { data, w, h, c } = await realFrame();
  assert.equal(detectMergeFlash(data, w, h, c).active, false);
  const flashedData = Buffer.from(data);
  const flashed = { data: flashedData, w, h };
  disc(flashed, (c.board.left + c.board.right) / 2, (c.board.top + c.board.bottom) / 2,
    12, [255, 235, 120]);
  const encoded = await sharp(flashedData, { raw: { width: w, height: h, channels: 4 } }).png().toBuffer();
  const state = await analyzeScreenshot(encoded, c);
  assert.equal(state.mergeFlash, true, JSON.stringify(state.perception));
  assert.equal(state.state, 'DROP');
  assert.equal(state.perception.reason, 'merge-flash');
});

test('image: half-filled neutral gray garbage still counts as a MOVE board', () => {
  const w = 960, h = 540;
  const make = (fill) => {
    const data = Buffer.alloc(w * h * 4);
    for (let i = 0; i < data.length; i += 4) {
      data[i] = data[i + 1] = data[i + 2] = 50; data[i + 3] = 255;
    }
    for (let y = Math.floor(h * 0.45); y < h; y++) {
      for (let x = Math.floor(w * 0.36); x < Math.floor(w * 0.64); x++) {
        const i = (y * w + x) * 4;
        const [r, g, b] = fill(x, y);
        data[i] = r; data[i + 1] = g; data[i + 2] = b;
      }
    }
    return data;
  };
  const solid = rgb => {
    const data = Buffer.alloc(w * h * 4);
    for (let i = 0; i < data.length; i += 4) {
      data[i] = rgb[0]; data[i + 1] = rgb[1]; data[i + 2] = rgb[2]; data[i + 3] = 255;
    }
    return data;
  };
  assert.equal(detectGameState(make(() => [150, 150, 150]), w, h, null), 'MOVE');
  const extreme = make((x, y) => y >= Math.floor(h * 0.18) ? [150, 150, 150] : [50, 50, 50]);
  assert.equal(detectGameState(extreme, w, h, null), 'MOVE');
  assert.equal(detectGameState(solid([210, 70, 70]), w, h, null), 'WAITING');
  assert.equal(detectGameState(solid([210, 150, 20]), w, h, null), 'WAITING');
});

test('image: dark warm result/ranking panel is WAITING, never a moving board', async () => {
  // 2026-09-20 production: the "RANKING / WAITING FOR THE NEXT GAME" panel is a
  // dark *brown* list. Reading it as the neutral-dark play area produced ~30
  // phantom pieces and left the bot in board-moving (capture/input errors x11)
  // until it exited early in the Soren91 corner.
  const im = image(), c = cal();
  for (let y = 220; y < 636; y++) for (let x = 450; x < 800; x++) {
    const i = (y * im.w + x) * 4; im.data[i] = 80; im.data[i + 1] = 40; im.data[i + 2] = 20;
  }
  const png = await sharp(im.data, { raw: { width: im.w, height: im.h, channels: 4 } }).png().toBuffer();
  const state = await analyzeScreenshot(png, c);
  assert.equal(state.state, 'WAITING', JSON.stringify(state));
  assert.equal(state.pieces.length, 0);
});
test('image: a mostly neutral board with a warm strip still reads as a board', async () => {
  const im = image(), c = cal();
  for (let y = 220; y < 636; y++) for (let x = 450; x < 540; x++) {
    const i = (y * im.w + x) * 4; im.data[i] = 80; im.data[i + 1] = 40; im.data[i + 2] = 20;
  }
  disc(im, 730, 50, 14);
  const png = await sharp(im.data, { raw: { width: im.w, height: im.h, channels: 4 } }).png().toBuffer();
  assert.notEqual((await analyzeScreenshot(png, c)).state, 'WAITING');
});
test('bounded search benchmark on 80-piece noisy board (reported, not win rate)', () => {
  const ps = Array.from({ length: 80 }, (_, i) => piece(1 + i % 10, -2.7 + i % 9 * 0.65, -4.5 + Math.floor(i / 9) * 0.7));
  const b = board(ps, piece(3), { nextPieces: [piece(3), piece(2), piece(5)], hold: piece(4), canHold: true });
  const start = performance.now(); const result = decide(b); const elapsed = performance.now() - start;
  console.log(`# Soren91 80-piece/3-preview/HOLD: ${elapsed.toFixed(1)}ms`);
  assert.ok(Number.isFinite(result.x)); assert.ok(elapsed < 5000, 'search must be bounded even on a slow CI runner');
});

test('generated-strategy behavior contract accepts the replacement', async () => {
  const { validateStrategyBehavior } = await import('../soren91/strategy_contract.mjs');
  assert.deepEqual(validateStrategyBehavior(decide), { valid: true, error: null });
});
test('generated-strategy gate rejects NaN, blind center and mutation', async () => {
  const { validateStrategyBehavior } = await import('../soren91/strategy_contract.mjs');
  for (const f of [() => ({ x: NaN, reason: 'nan' }), () => ({ x: 0, reason: 'blind' }),
    s => { s.pieces.push(piece(1)); return { x: 0, reason: 'mutated' }; }]) {
    assert.equal(validateStrategyBehavior(f).valid, false);
  }
});
test('gate: low-confidence frame is not the first of two trusted frames', () => {
  const c = cal();
  gateObservation(board([], piece(1, 0, 0, { confidence: 0.2 })), c, 1000);
  assert.equal(gateObservation(board(), c, 1300).state, 'DROP');
  assert.equal(gateObservation(board(), c, 1600).state, 'MOVE');
});
test('gate history survives analyzer cache-busting imports', async () => {
  const { png, c } = await realFrame();
  const first = await import('../soren91/screenshot_analyzer.mjs?round-a');
  const second = await import('../soren91/screenshot_analyzer.mjs?round-b');
  assert.equal((await first.analyzeScreenshot(png, c)).state, 'DROP');
  assert.equal((await second.analyzeScreenshot(png, c)).state, 'MOVE');
});

test('preview radii use canonical physics, not scaled UI radii', () => {
  const normal = decide(board([], piece(3)));
  const largeIcon = decide(board([], piece(3, 0, 0, { r: 3.5 })));
  assert.deepEqual(largeIcon, normal);
});

test('gate: one-column garbage edge noise does not count as board motion', () => {
  const c = cal();
  const cols = tops => ({
    columns: tops.map((top, i) => ({ left: i - 14, right: i - 13, top })),
  });
  gateObservation(board([], piece(1), { garbage: cols([-3, -3, -3]) }), c, 1000);
  const noisy = board([], piece(1), { garbage: cols([-3, -3, -3.14]) });
  assert.equal(gateObservation(noisy, c, 1400).state, 'MOVE');
});

test('gate: broad incoming garbage motion still counts as board motion', () => {
  const c = cal();
  const cols = top => ({ columns: [0, 1, 2].map(i => ({ left: i - 14, right: i - 13, top })) });
  gateObservation(board([], piece(1), { garbage: cols(-4) }), c, 1000);
  const moving = board([], piece(1), { garbage: cols(-2) });
  assert.equal(gateObservation(moving, c, 1400).state, 'DROP');
});

test('gate: incoming garbage motion must also settle', () => {
  const c = cal();
  const b = y => board([], piece(1), { garbage: { columns: [{ left: -3, right: -2, top: y }] } });
  gateObservation(b(-4), c, 1000);
  assert.equal(gateObservation(b(-2), c, 1300).state, 'DROP');
  assert.equal(gateObservation(b(-2), c, 1600).state, 'MOVE');
});
test('gate temporal identity exposes a high-type merge to the strategy', () => {
  const c = cal();
  const target = piece(14, 0, -5 + TYPE_RADII[14], { measuredRadius: 1.34 });
  gateObservation(board([target], piece(14)), c, 1000);
  const silhouette = {
    type: 0, x: 0.02, y: -5 + TYPE_RADII[14], r: 1.32, measuredRadius: 1.32,
    confidence: 0.45, typeEvidence: 'untyped-silhouette', typeConfidence: 0,
  };
  const state = gateObservation(board([silhouette], piece(14), { canHold: false }), c, 4000);
  assert.equal(state.pieces[0].typeEvidence, 'temporal-piece');
  assert.equal(decide({ ...state, canHold: false }).diagnostics.merges, 1);
});

test('gate: HOLD must be confirmed without blocking a known current drop', () => {
  const c = cal(); gateObservation(board(), c, 1000);
  const b = board([], piece(1), { hold: piece(3) });
  const first = gateObservation(b, c, 1300);
  assert.equal(first.state, 'MOVE'); assert.equal(first.hold, null);
  assert.equal(gateObservation(b, c, 1600).hold.type, 3);
});

async function bootstrapFixture(withWalls) {
  let im = image();
  if (withWalls) {
    // Keep the photographed HUD, walls, deadline and floor, but clear physical
    // occupancy. An empty first board must calibrate before any input.
    const source = readFileSync(new URL('./fixtures/soren91-sprites/game_0013_turn_1.jpg', import.meta.url));
    const { data, info } = await sharp(source).resize(1280, 720).ensureAlpha().raw().toBuffer({ resolveWithObject: true });
    im = { data, w: info.width, h: info.height };
    const c = detectCalibration(data, im.w, im.h);
    for (let y = Math.ceil(c.board.top) + 3; y < c.board.bottom; y++) {
      for (let x = Math.ceil(c.board.left); x < c.board.right; x++) {
        const i = (y * im.w + x) * 4; data[i] = data[i + 1] = data[i + 2] = 50;
      }
    }
  }
  const png = await sharp(im.data, { raw: { width: im.w, height: im.h, channels: 4 } }).png().toBuffer();
  const dir = mkdtempSync(join(tmpdir(), 'soren91-bootstrap-'));
  try {
    mkdirSync(join(dir, 'tmp')); writeFileSync(join(dir, 'frame.png'), png);
    const moduleUrl = new URL('../soren91/screenshot_analyzer.mjs', import.meta.url).href;
    const script = `
      import { analyzeScreenshot } from ${JSON.stringify(moduleUrl)};
      const c = { screen: { width: 1280, height: 720 }, provisional: true,
        board: { left: 0, right: 1279, top: 0, bottom: 719, width: 1279, height: 719 } };
      const first = await analyzeScreenshot('frame.png', c);
      const second = await analyzeScreenshot('frame.png', c);
      console.log(JSON.stringify({ first: first.state, second: second.state,
        reason: second.perception.reason, count: second.pieces.length,
        provisional: c.provisional, method: c.method, dropArea: c.dropArea, board: c.board }));
    `;
    const output = execFileSync(process.execPath, ['--input-type=module', '-e', script], {
      cwd: dir, encoding: 'utf8', timeout: 15000,
    });
    return JSON.parse(output.trim().split('\n').at(-1));
  } finally { rmSync(dir, { recursive: true, force: true }); }
}
test('real calibration bootstraps an empty board before the first drop', async () => {
  const result = await bootstrapFixture(true);
  assert.equal(result.provisional, false); assert.equal(result.method, 'profile');
  assert.equal(result.count, 0); assert.equal(result.first, 'DROP'); assert.equal(result.second, 'MOVE');
  assert.ok(result.dropArea.pixelLeft > result.board.left && result.dropArea.pixelRight < result.board.right);
});
test('failed real calibration remains no-input, not false round-end', async () => {
  const result = await bootstrapFixture(false);
  assert.equal(result.provisional, true); assert.equal(result.first, 'DROP');
  assert.equal(result.second, 'DROP'); assert.equal(result.reason, 'uncalibrated');
});
