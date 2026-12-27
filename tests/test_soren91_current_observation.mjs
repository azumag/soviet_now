import test from 'node:test';
import assert from 'node:assert/strict';
import { holdClickBoardX } from '../soren91/hold_input.mjs';
import { createHoldEscapePolicy, gateObservation, holdEscapeFrames, holdEscapeIntervalMs,
  holdEscapeLimit, markDropSent, queueAdvanceEvidence } from '../soren91/observation_guard.mjs';
import { TYPE_RADII } from '../soren91/strategy.mjs';

const calibration = () => ({
  coordinateSchema: 2,
  screen: { width: 1280, height: 720 },
  confidence: 0.82,
  method: 'deadline-floor',
  board: { left: 450, right: 800, top: 220, bottom: 636, width: 350, height: 416 },
  arena: { left: 450, right: 800, top: 130, bottom: 636, width: 350, height: 506 },
  hud: { top: 0, bottom: 130 },
});
const preview = (type, extra = {}) => ({ type, r: 0.207, confidence: 0.9, ...extra });
const queue = types => types.map(type => type == null ? null : preview(type));
const observation = (types = [1, 1, 1], x = 0, extra = {}) => {
  const nextPieces = queue(types);
  return {
    state: 'MOVE',
    pieces: [{ type: 1, x, y: -4, r: 0.207, confidence: 0.9 }],
    next: nextPieces[0],
    nextPieces,
    hold: null,
    holdObservedEmpty: false,
    garbage: { columns: [] },
    ...extra,
  };
};

// Make every motion case eligible for the remote fast path. A false advance
// must not hide behind a disabled path, a short gap, or an unchanged board.
function withRemoteCadence(fn) {
  const values = {
    SOREN91_REMOTE_CDP_URL: 'http://remote-cdp.invalid:9222',
    SOREN91_SINGLE_FRAME_ADVANCE: '1',
    SOREN91_SINGLE_FRAME_ADVANCE_MS: '1200',
    SOREN91_ADVANCE_SINGLE_EVIDENCE: '1',
    SOREN91_OBSERVATION_MAX_STALE_MS: '15000',
  };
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

function assertBlocked(result, reason) {
  assert.equal(result.state, 'DROP');
  assert.equal(result.perception.ready, false);
  assert.equal(result.perception.reason, reason);
}

for (const [label, types] of [
  ['unchanged future previews', [null, 2, 3]],
  ['advanced future previews', [null, 3, 4]],
]) {
  test(`a missing current piece stays unknown with ${label}`, () => withRemoteCadence(() => {
    const cal = calibration();
    gateObservation(observation([1, 2, 3]), cal, 1000);
    const missing = gateObservation(observation(types, 1), cal, 4000);
    assertBlocked(missing, 'unknown-current');
    assert.equal(missing.next, null);
    assert.equal(missing.nextPieces[0], null);
  }));
}

test('unchanged observed slots provide no queue-advance evidence', () => {
  for (const types of [[1, 1, 1], [1, 1, 2], [1, 2, 3], [1, null, null]]) {
    assert.equal(queueAdvanceEvidence(queue(types), queue(types)).evidence, 0, JSON.stringify(types));
  }
});

test('repeated identical previews cannot bypass motion, then a still board becomes ready', () => withRemoteCadence(() => {
  const cal = calibration();
  assertBlocked(gateObservation(observation([1, 1, 1], 0), cal, 1000), 'confirm-frame');
  const moving = gateObservation(observation([1, 1, 1], 1), cal, 4000);
  assertBlocked(moving, 'board-moving');
  assert.equal(moving.perception.queueTransition, 'same');
  const settled = gateObservation(observation([1, 1, 1], 1), cal, 7000);
  assert.equal(settled.state, 'MOVE');
  assert.equal(settled.perception.reason, 'stable');
}));

test('a sent drop can use a settled first post-drop board delta instead of a second remote capture', () => withRemoteCadence(() => {
  const cal = calibration();
  assertBlocked(gateObservation(observation([1, 1, 1], 0), cal, 1000), 'confirm-frame');
  assert.equal(markDropSent(cal, 1500), false);
  assert.equal(gateObservation(observation([1, 1, 1], 0), cal, 2200).state, 'MOVE');
  assert.equal(markDropSent(cal, 2500), true);
  const advanced = gateObservation(observation([1, 1, 1], 1), cal, 6000);
  assert.equal(advanced.state, 'MOVE');
  assert.equal(advanced.perception.reason, 'stable-slow-advance-postdrop');
}));

test('markDropSent arms an unstable frame-valid boundary only when explicitly allowed', () => {
  const unstable = () => observation([null, 2, 3], 0);

  const allowed = calibration();
  assert.equal(gateObservation(unstable(), allowed, 1000).perception.stableFrames, 1);
  assert.equal(markDropSent(allowed, 1500, { allowUnstable: true }), true);

  const defaulted = calibration();
  assert.equal(gateObservation(unstable(), defaulted, 1000).perception.stableFrames, 1);
  assert.equal(markDropSent(defaulted, 1500), false);

  const invalid = calibration();
  gateObservation(observation([null, 2, 3], 0, { mergeFlash: true }), invalid, 1000);
  assert.equal(markDropSent(invalid, 1500, { allowUnstable: true }), false);
});

test('a merge-flash frame cannot use the bounded post-drop fast path', () => withRemoteCadence(() => {
  const cal = calibration();
  assertBlocked(gateObservation(observation([1, 1, 1], 0), cal, 1000), 'confirm-frame');
  assert.equal(gateObservation(observation([1, 1, 1], 0), cal, 2200).state, 'MOVE');
  assert.equal(markDropSent(cal, 2500), true);
  assertBlocked(gateObservation(observation([1, 1, 1], 1, { mergeFlash: true }), cal, 6000), 'merge-flash');
}));

test('a merge-flash frame is classified before current identity and cannot seed continuity', () => withRemoteCadence(() => {
  const cal = calibration();
  assertBlocked(gateObservation(observation([null, 2, 3], 0, { mergeFlash: true }), cal, 1000), 'merge-flash');
  assertBlocked(gateObservation(observation([1, 1, 1], 0), cal, 4000), 'confirm-frame');
  assert.equal(gateObservation(observation([1, 1, 1], 0), cal, 7000).state, 'MOVE');
}));

const board = entries => entries.map(([type, x, y]) =>
  ({ type, x, y, r: 0.207, confidence: 0.9 }));

test('an unrecognised first post-drop frame still reaches the advance path on the next frame', () => withRemoteCadence(() => {
  const cal = calibration();
  gateObservation(observation([1, 2, 3], 0, { pieces: board([[1, 0, -4]]) }), cal, 1000);
  assert.equal(gateObservation(observation([1, 2, 3], 0, { pieces: board([[1, 0, -4]]) }), cal, 2200).state, 'MOVE');
  assert.equal(markDropSent(cal, 2500), true);
  // Measured live sequence: the placed piece is still falling and the new
  // controllable piece is not identified yet, so the first post-click frame
  // cannot act. It must still leave a valid continuity baseline.
  const missed = gateObservation(observation([null, 3, 4], 1,
    { pieces: board([[1, 1, -3.4], [2, 0, -4]]) }), cal, 3700);
  assertBlocked(missed, 'unknown-current');
  // The next frame identifies the new piece while the board is still settling:
  // the bounded post-drop window accepts it instead of spending two more frames
  // on settle + confirmation (which cost ~2.4s per drop on the remote cadence).
  const advanced = gateObservation(observation([4, 5, 6], 1,
    { pieces: board([[1, 1, -3.0], [2, 0, -4]]) }), cal, 4900);
  assert.equal(advanced.state, 'MOVE');
  assert.equal(advanced.perception.reason, 'stable-slow-advance-postdrop');
}));

test('an escape-armed unstable boundary reaches the bounded post-drop advance path', () => withRemoteCadence(() => {
  const cal = calibration();
  gateObservation(observation([null, 2, 3], 0, { pieces: board([[2, 0, -4]]) }), cal, 1000);
  assert.equal(markDropSent(cal, 1500, { allowUnstable: true }), true);
  const missed = gateObservation(observation([null, 3, 4], 1,
    { pieces: board([[2, 0, -4], [1, 1, -3.4]]) }), cal, 2700);
  assertBlocked(missed, 'unknown-current');
  const advanced = gateObservation(observation([4, 5, 6], 1,
    { pieces: board([[2, 0, -4], [1, 1, -3.0]]) }), cal, 4600);
  assert.equal(advanced.state, 'MOVE');
  assert.equal(advanced.perception.reason, 'stable-slow-advance-postdrop');
}));

test('an escape-armed boundary uses queue advance evidence at the fast floor', () => withRemoteCadence(() => {
  const cal = calibration();
  gateObservation(observation([null, 2, 3], 0, { pieces: board([[2, 0, -4]]) }), cal, 1000);
  assert.equal(markDropSent(cal, 1500, { allowUnstable: true }), true);
  const missed = gateObservation(observation([null, 3, 4], 1,
    { pieces: board([[2, 0, -4], [1, 1, -3.4]]) }), cal, 2700);
  assertBlocked(missed, 'unknown-current');
  const advanced = gateObservation(observation([2, 3, 4], 1,
    { pieces: board([[2, 0, -4], [1, 1, -3.0]]) }), cal, 3900);
  assert.equal(advanced.state, 'MOVE');
  assert.equal(advanced.perception.reason, 'stable-slow-advance-postdrop');
}));

test('an escape-armed boundary still waits when queue evidence conflicts at the fast floor', () => withRemoteCadence(() => {
  const cal = calibration();
  gateObservation(observation([null, 2, 3], 0, { pieces: board([[2, 0, -4]]) }), cal, 1000);
  assert.equal(markDropSent(cal, 1500, { allowUnstable: true }), true);
  const missed = gateObservation(observation([null, 3, 4], 1,
    { pieces: board([[2, 0, -4], [1, 1, -3.4]]) }), cal, 2700);
  assertBlocked(missed, 'unknown-current');
  const conflicting = gateObservation(observation([4, 5, 6], 1,
    { pieces: board([[2, 0, -4], [1, 1, -3.0]]) }), cal, 3900);
  assert.equal(conflicting.state, 'DROP');
  assert.equal(conflicting.perception.ready, false);
  assert.notEqual(conflicting.perception.reason, 'stable-slow-advance-postdrop');
}));

test('the post-drop window is bounded so an expired boundary cannot reopen the path', () => withRemoteCadence(() => {
  const saved = process.env.SOREN91_POSTDROP_WINDOW_MS;
  process.env.SOREN91_POSTDROP_WINDOW_MS = '1500';
  try {
    const cal = calibration();
    gateObservation(observation([1, 2, 3], 0), cal, 1000);
    assert.equal(gateObservation(observation([1, 2, 3], 0), cal, 2200).state, 'MOVE');
    assert.equal(markDropSent(cal, 2500), true);
    assertBlocked(gateObservation(observation([4, 5, 6], 1), cal, 4200), 'preview-changed');
  } finally {
    if (saved === undefined) delete process.env.SOREN91_POSTDROP_WINDOW_MS;
    else process.env.SOREN91_POSTDROP_WINDOW_MS = saved;
  }
}));

test('post-drop board delta still waits when the first frame arrives before the conservative settle floor', () => withRemoteCadence(() => {
  const cal = calibration();
  gateObservation(observation([1, 1, 1], 0), cal, 1000);
  assert.equal(gateObservation(observation([1, 1, 1], 0), cal, 2200).state, 'MOVE');
  assert.equal(markDropSent(cal, 2500), true);
  assertBlocked(gateObservation(observation([1, 1, 1], 1), cal, 4500), 'board-moving');
  const settled = gateObservation(observation([1, 1, 1], 1), cal, 6000);
  assert.equal(settled.state, 'MOVE');
  assert.equal(settled.perception.reason, 'stable');
}));

test('a sent drop can accept a changed current after the normal time floor even when noisy future slots conflict', () => withRemoteCadence(() => {
  const cal = calibration();
  gateObservation(observation([1, 2, 3], 0), cal, 1000);
  assert.equal(gateObservation(observation([1, 2, 3], 0), cal, 2200).state, 'MOVE');
  assert.equal(markDropSent(cal, 2500), true);
  const advanced = gateObservation(observation([4, 9, 8], 1), cal, 4000);
  assert.equal(advanced.state, 'MOVE');
  assert.equal(advanced.perception.reason, 'stable-slow-advance-postdrop');
  assert.notEqual(advanced.perception.queueTransition, 'advanced');
}));

test('a changed current without a physical board delta is still treated as unconfirmed', () => withRemoteCadence(() => {
  const cal = calibration();
  gateObservation(observation([1, 2, 3], 0), cal, 1000);
  assert.equal(gateObservation(observation([1, 2, 3], 0), cal, 2200).state, 'MOVE');
  assert.equal(markDropSent(cal, 2500), true);
  assertBlocked(gateObservation(observation([4, 9, 8], 0), cal, 6000), 'preview-changed');
}));

test('post-drop fast path is one-shot and never bypasses same-type vertical motion', () => withRemoteCadence(() => {
  const cal = calibration();
  const positioned = (types, y, x = 0) => {
    const state = observation(types, x);
    state.next.y = y;
    return state;
  };
  gateObservation(positioned([1, 1, 2], 4.32), cal, 1000);
  assert.equal(gateObservation(positioned([1, 1, 2], 4.32), cal, 2200).state, 'MOVE');
  assert.equal(markDropSent(cal, 2500), true);
  assertBlocked(gateObservation(positioned([1, 2, 3], 4.02, 1), cal, 6000), 'board-moving');
  const settled = gateObservation(positioned([1, 2, 3], 4.02, 1), cal, 9000);
  assert.equal(settled.state, 'MOVE');
  assert.equal(settled.perception.reason, 'stable');
}));

test('a stationary same-type spawn can use post-drop board count evidence at the fast time floor', () => withRemoteCadence(() => {
  const cal = calibration();
  const positioned = (types, pieces) => {
    const state = observation(types, 0, { pieces });
    state.next.y = 4.32;
    return state;
  };
  const beforePieces = board([[2, 0, -4]]);
  gateObservation(positioned([1, 1, 1], beforePieces), cal, 1000);
  assert.equal(gateObservation(positioned([1, 1, 1], beforePieces), cal, 2200).state, 'MOVE');
  assert.equal(markDropSent(cal, 2500), true);
  const afterPieces = board([[2, 0, -4], [1, 1, -4]]);
  const advanced = gateObservation(positioned([1, 1, 1], afterPieces), cal, 3700);
  assert.equal(advanced.state, 'MOVE');
  assert.equal(advanced.perception.reason, 'stable-slow-advance-postdrop');
}));

test('a stationary same-type spawn can use post-drop queue-tail evidence without a count change', () => withRemoteCadence(() => {
  const cal = calibration();
  const positioned = (types, x) => {
    const state = observation(types, x, { pieces: board([[2, x, -4]]) });
    state.next.y = 4.32;
    return state;
  };
  gateObservation(positioned([1, 1, 2], 0), cal, 1000);
  assert.equal(gateObservation(positioned([1, 1, 2], 0), cal, 2200).state, 'MOVE');
  assert.equal(markDropSent(cal, 2500), true);
  // The merge can leave the piece count unchanged. The shifted future slots
  // (1,2 -> 2,3) are independent evidence that the same-type spawn is new.
  const advanced = gateObservation(positioned([1, 2, 3], 0.3), cal, 3700);
  assert.equal(advanced.state, 'MOVE');
  assert.equal(advanced.perception.reason, 'stable-slow-advance-postdrop');
}));

test('a stationary same-type spawn without acceptance evidence still waits', () => withRemoteCadence(() => {
  const cal = calibration();
  const positioned = (types, x) => {
    const state = observation(types, x, { pieces: board([[2, x, -4]]) });
    state.next.y = 4.32;
    return state;
  };
  gateObservation(positioned([1, 1, 1], 0), cal, 1000);
  assert.equal(gateObservation(positioned([1, 1, 1], 0), cal, 2200).state, 'MOVE');
  assert.equal(markDropSent(cal, 2500), true);
  assertBlocked(gateObservation(positioned([1, 1, 1], 0.3), cal, 3700), 'board-moving');
}));

test('post-drop single-frame optimization has an explicit kill switch', () => withRemoteCadence(() => {
  const saved = process.env.SOREN91_POSTDROP_SINGLE_FRAME;
  process.env.SOREN91_POSTDROP_SINGLE_FRAME = '0';
  try {
    const cal = calibration();
    gateObservation(observation([1, 1, 1], 0), cal, 1000);
    assert.equal(gateObservation(observation([1, 1, 1], 0), cal, 2200).state, 'MOVE');
    assert.equal(markDropSent(cal, 2500), true);
    assertBlocked(gateObservation(observation([1, 1, 1], 1), cal, 6000), 'board-moving');
  } finally {
    if (saved === undefined) delete process.env.SOREN91_POSTDROP_SINGLE_FRAME;
    else process.env.SOREN91_POSTDROP_SINGLE_FRAME = saved;
  }
}));

test('fresh future-slot changes can prove an advance even when the current type repeats', () => withRemoteCadence(() => {
  const cal = calibration();
  gateObservation(observation([1, 1, 2], 0), cal, 1000);
  const advanced = gateObservation(observation([1, 2, 3], 1), cal, 4000);
  assert.equal(advanced.state, 'MOVE');
  assert.equal(advanced.perception.queueTransition, 'advanced');
  assert.equal(advanced.perception.reason, 'stable-slow-advance');
}));

test('temporally filled future slots cannot become raw advance evidence on the next frame', () => withRemoteCadence(() => {
  const cal = calibration();
  gateObservation(observation([1, 1, 2], 0), cal, 1000);
  const filled = gateObservation(observation([1, null, null], 0), cal, 4000);
  assert.equal(filled.state, 'MOVE');
  assert.deepEqual(filled.nextPieces.map(piece => piece?.type ?? null), [1, 1, 2]);
  assert.deepEqual(filled.nextPieces.slice(1).map(piece => piece.temporalSource), ['same-turn', 'same-turn']);

  const changed = gateObservation(observation([1, 2, 3], 1), cal, 7000);
  assertBlocked(changed, 'board-moving');
  assert.notEqual(changed.perception.queueTransition, 'advanced');
  const settled = gateObservation(observation([1, 2, 3], 1), cal, 10000);
  assert.equal(settled.state, 'MOVE');
  assert.equal(settled.perception.reason, 'stable');
}));

test('a current piece returning after a miss needs a fresh confirmation before MOVE', () => withRemoteCadence(() => {
  const cal = calibration();
  gateObservation(observation([1, 2, 3]), cal, 1000);
  assertBlocked(gateObservation(observation([null, 2, 3]), cal, 4000), 'unknown-current');
  assertBlocked(gateObservation(observation([2, 3, 4], 1), cal, 7000), 'confirm-frame');
  const confirmed = gateObservation(observation([2, 3, 4], 1), cal, 10000);
  assert.equal(confirmed.state, 'MOVE');
  assert.equal(confirmed.perception.reason, 'stable');
}));

for (const [label, invalid] of [
  ['type zero', preview(0)],
  ['type above the terminal type', preview(16)],
  ['fractional type', preview(1.5)],
  ['string type', preview('1')],
  ['low confidence', preview(1, { confidence: 0.57 })],
  ['fallback recognition', preview(1, { fallback: true })],
]) {
  test(`an invalid current (${label}) is never restored from a previous observation`, () => withRemoteCadence(() => {
    const cal = calibration();
    gateObservation(observation([1, 1, 1]), cal, 1000);
    const result = gateObservation(observation([1, 1, 1], 1, {
      next: invalid, nextPieces: [invalid, preview(1), preview(1)],
    }), cal, 4000);
    assertBlocked(result, 'unknown-current');
    assert.equal(result.next, null);
    assert.equal(result.nextPieces[0], null);
  }));
}

for (const target of ['input queue', 'returned stabilized queue']) {
  test(`mutating the ${target} cannot rewrite the prior raw observation`, () => withRemoteCadence(() => {
    const cal = calibration();
    const input = observation([1, 1, 2], 0);
    const first = gateObservation(input, cal, 1000);
    const mutated = target === 'input queue' ? input.nextPieces : first.nextPieces;
    mutated[1].type = 2;
    mutated[2].type = 3;

    const advanced = gateObservation(observation([1, 2, 3], 1), cal, 4000);
    assert.equal(advanced.state, 'MOVE');
    assert.equal(advanced.perception.queueTransition, 'advanced');
    assert.equal(advanced.perception.reason, 'stable-slow-advance');
  }));
}

const typedBoardPiece = (type, x, y, r, extra = {}) => ({
  type, x, y, r, measuredRadius: r, confidence: 0.82,
  typeEvidence: 'radius-only', typeConfidence: 0.82, ...extra,
});
const untypedBoardPiece = (x, y, r, extra = {}) => ({
  type: 0, x, y, r, measuredRadius: r, confidence: 0.45,
  typeEvidence: 'untyped-silhouette', typeConfidence: 0, ...extra,
});
const highTypeObservation = (types, pieces = [], extra = {}) => {
  const nextPieces = types.map(type => type == null ? null : ({
    type, r: TYPE_RADII[type], confidence: 0.9,
  }));
  return {
    state: 'MOVE',
    pieces,
    next: nextPieces[0],
    nextPieces,
    hold: null,
    holdObservedEmpty: false,
    garbage: { columns: [] },
    ...extra,
  };
};

test('a uniquely identified high-type drop seeds its known type onto an untyped landing silhouette', () => withRemoteCadence(() => {
  const cal = calibration();
  gateObservation(highTypeObservation([11, 2, 3], []), cal, 1000);
  assert.equal(gateObservation(highTypeObservation([11, 2, 3], []), cal, 2200).state, 'MOVE');
  assert.equal(markDropSent(cal, 2500, { dropX: -0.41 }), true);
  const result = gateObservation(highTypeObservation([2, 3, 4], [
    untypedBoardPiece(-1.02, -3.41, 1.06),
  ]), cal, 6000);
  assert.equal(result.pieces[0].type, 11);
  assert.equal(result.pieces[0].r, TYPE_RADII[11]);
  assert.equal(result.pieces[0].typeEvidence, 'temporal-piece');
  assert.equal(result.pieces[0].typeConfidence, 0.66);
  assert.equal(result.perception.temporalPieceTypes, 1);

  const carried = gateObservation(highTypeObservation([2, 3, 4], [
    untypedBoardPiece(-1.0, -3.4, 1.04),
  ]), cal, 8200);
  assert.equal(carried.pieces[0].type, 11);
  assert.equal(carried.pieces[0].typeEvidence, 'temporal-piece');
}));

test('drop seeding uses drop x to reject shifted untyped distractors', () => withRemoteCadence(() => {
  const cal = calibration();
  const before = [
    untypedBoardPiece(-3.06, -3.53, 0.511),
    untypedBoardPiece(-2.05, -3.03, 0.491),
    untypedBoardPiece(2.73, -4.07, 0.31),
  ];
  gateObservation(highTypeObservation([11, 4, 6], before), cal, 1000);
  assert.equal(gateObservation(highTypeObservation([11, 4, 6], before), cal, 2200).state, 'MOVE');
  assert.equal(markDropSent(cal, 2500, { dropX: -0.41 }), true);
  const result = gateObservation(highTypeObservation([4, 6, 7], [
    untypedBoardPiece(-1.02, -3.41, 1.038),
    untypedBoardPiece(-2.61, -4.33, 0.577),
    untypedBoardPiece(2.75, -4.77, 0.304),
  ]), cal, 6000);
  assert.equal(result.pieces[0].type, 11);
  assert.equal(result.pieces[0].typeEvidence, 'temporal-piece');
  assert.equal(result.pieces[1].type, 0);
}));

test('a seeded identity does not cross merge-like radius growth', () => withRemoteCadence(() => {
  const cal = calibration();
  gateObservation(highTypeObservation([11, 2, 3], []), cal, 1000);
  assert.equal(gateObservation(highTypeObservation([11, 2, 3], []), cal, 2200).state, 'MOVE');
  assert.equal(markDropSent(cal, 2500, { dropX: -0.41 }), true);
  const seeded = gateObservation(highTypeObservation([2, 3, 4], [
    untypedBoardPiece(-1.0, -3.4, 1.0),
  ]), cal, 6000);
  assert.equal(seeded.pieces[0].type, 11);
  const result = gateObservation(highTypeObservation([2, 3, 4], [
    untypedBoardPiece(-1.0, -3.4, 1.1),
  ]), cal, 6200);
  assert.equal(result.pieces[0].type, 0);
  assert.equal(result.perception.temporalPieceTypes, 0);
}));

test('drop seeding requires the recorded drop x', () => withRemoteCadence(() => {
  const cal = calibration();
  gateObservation(highTypeObservation([11, 2, 3], []), cal, 1000);
  assert.equal(gateObservation(highTypeObservation([11, 2, 3], []), cal, 2200).state, 'MOVE');
  assert.equal(markDropSent(cal, 2500), true);
  const result = gateObservation(highTypeObservation([2, 3, 4], [
    untypedBoardPiece(-1.02, -3.41, 1.06),
  ]), cal, 6000);
  assert.equal(result.pieces[0].type, 0);
  assert.equal(result.perception.temporalPieceTypes, 0);
}));

test('drop seeding does not claim a tracked untyped piece that drifts into the drop lane', () => withRemoteCadence(() => {
  const cal = calibration();
  gateObservation(highTypeObservation([11, 2, 3], []), cal, 1000);
  assert.equal(gateObservation(highTypeObservation([11, 2, 3], []), cal, 2200).state, 'MOVE');
  assert.equal(markDropSent(cal, 2500, { dropX: 0 }), true);
  const first = gateObservation(highTypeObservation([2, 3, 4], [
    untypedBoardPiece(1.9, -3.2, 1.0),
  ]), cal, 5000);
  assert.equal(first.pieces[0].type, 0);
  const result = gateObservation(highTypeObservation([2, 3, 4], [
    untypedBoardPiece(1.7, -3.2, 1.0),
  ]), cal, 6200);
  assert.equal(result.pieces[0].type, 0);
  assert.equal(result.perception.temporalPieceTypes, 0);
}));

test('drop seeding rejects multiple untyped landing candidates', () => withRemoteCadence(() => {
  const cal = calibration();
  gateObservation(highTypeObservation([11, 2, 3], []), cal, 1000);
  assert.equal(gateObservation(highTypeObservation([11, 2, 3], []), cal, 2200).state, 'MOVE');
  assert.equal(markDropSent(cal, 2500, { dropX: -0.41 }), true);
  const result = gateObservation(highTypeObservation([2, 3, 4], [
    untypedBoardPiece(-1.02, -3.41, 1.06),
    untypedBoardPiece(0.7, -3.3, 1.0),
  ]), cal, 6000);
  assert.deepEqual(result.pieces.map(piece => piece.type), [0, 0]);
  assert.equal(result.perception.temporalPieceTypes, 0);
}));

test('drop seeding rejects a silhouette near a same-type merge partner', () => withRemoteCadence(() => {
  const cal = calibration();
  const partner = typedBoardPiece(11, 1.95, -3.2, 0.96, { r: TYPE_RADII[11] });
  gateObservation(highTypeObservation([11, 2, 3], [partner]), cal, 1000);
  assert.equal(gateObservation(highTypeObservation([11, 2, 3], [partner]), cal, 2200).state, 'MOVE');
  assert.equal(markDropSent(cal, 2500, { dropX: -0.41 }), true);
  const result = gateObservation(highTypeObservation([2, 3, 4], [
    untypedBoardPiece(-0.5, -3.15, 1.04),
  ]), cal, 6000);
  assert.equal(result.pieces[0].type, 0);
  assert.equal(result.perception.temporalPieceTypes, 0);
}));

test('an unstable escape boundary cannot seed a dropped high-type piece', () => withRemoteCadence(() => {
  const cal = calibration();
  assert.equal(gateObservation(highTypeObservation([11, 2, 3], []), cal, 1000).perception.stableFrames, 1);
  assert.equal(markDropSent(cal, 1500, { allowUnstable: true, dropX: -0.41 }), true);
  const result = gateObservation(highTypeObservation([2, 3, 4], [
    untypedBoardPiece(-1.02, -3.41, 1.06),
  ]), cal, 4500);
  assert.equal(result.pieces[0].type, 0);
  assert.equal(result.perception.temporalPieceTypes, 0);
}));

test('a merge flash cannot seed a dropped high-type piece', () => withRemoteCadence(() => {
  const cal = calibration();
  gateObservation(highTypeObservation([11, 2, 3], []), cal, 1000);
  assert.equal(gateObservation(highTypeObservation([11, 2, 3], []), cal, 2200).state, 'MOVE');
  assert.equal(markDropSent(cal, 2500, { dropX: -0.41 }), true);
  const result = gateObservation(highTypeObservation([2, 3, 4], [
    untypedBoardPiece(-1.02, -3.41, 1.06),
  ], { mergeFlash: true }), cal, 6000);
  assert.equal(result.pieces[0].type, 0);
  assert.equal(result.perception.temporalPieceTypes, 0);
}));

test('a high-type piece identity survives a temporary untyped silhouette', () => withRemoteCadence(() => {
  const cal = calibration();
  const typed = typedBoardPiece(12, 0, -3, 1.04);
  gateObservation(observation([1, 1, 1], 0, { pieces: [typed] }), cal, 1000);
  const result = gateObservation(observation([1, 1, 1], 0, {
    pieces: [untypedBoardPiece(0.04, -3.01, 1.02)],
  }), cal, 4000);
  assert.equal(result.pieces[0].type, 12);
  assert.equal(result.pieces[0].typeEvidence, 'temporal-piece');
  assert.equal(result.pieces[0].typeConfidence, 0.66);
  assert.equal(result.perception.temporalPieceTypes, 1);
}));

test('temporal high-type identity overrides a shrinking radius-only downgrade', () => withRemoteCadence(() => {
  const cal = calibration();
  // Distilled from retained game 51 turns 13-14: the same large Russia-shaped
  // piece was measured at type15 and then reclassified as type13 while its
  // irregular silhouette rotated/shrank. The type itself cannot decrease.
  const typed = typedBoardPiece(15, -2.26, -2.6, 1.517, { r: 1.6, typeConfidence: 0.75 });
  gateObservation(observation([1, 1, 1], 0, { pieces: [typed] }), cal, 1000);
  const downgraded = typedBoardPiece(13, -2.63, -2.41, 1.161, {
    r: 1.207, typeConfidence: 0.77,
  });
  const result = gateObservation(observation([1, 1, 1], 0, { pieces: [downgraded] }), cal, 4000);
  assert.equal(result.pieces[0].type, 15);
  assert.equal(result.pieces[0].typeEvidence, 'temporal-piece');
}));

test('a larger radius-only type may be a merge successor and is not demoted', () => withRemoteCadence(() => {
  const cal = calibration();
  const typed = typedBoardPiece(11, 0, -3, 0.96, { r: 0.982 });
  gateObservation(observation([1, 1, 1], 0, { pieces: [typed] }), cal, 1000);
  const successor = typedBoardPiece(12, 0.02, -3, 0.97, {
    r: 1.068, typeConfidence: 0.78,
  });
  const result = gateObservation(observation([1, 1, 1], 0, { pieces: [successor] }), cal, 4000);
  assert.equal(result.pieces[0].type, 12);
  assert.equal(result.pieces[0].typeEvidence, 'radius-only');
  assert.equal(result.perception.temporalPieceTypes, 0);
}));

test('a confident direct flag template is not overwritten by temporal identity', () => withRemoteCadence(() => {
  const cal = calibration();
  const typed = typedBoardPiece(12, 0, -3, 1.04);
  gateObservation(observation([1, 1, 1], 0, { pieces: [typed] }), cal, 1000);
  const direct = typedBoardPiece(11, 0.02, -3, 1.0, {
    r: 0.982, typeEvidence: 'flag-template', typeConfidence: 0.8,
  });
  const result = gateObservation(observation([1, 1, 1], 0, { pieces: [direct] }), cal, 4000);
  assert.equal(result.pieces[0].type, 11);
  assert.equal(result.pieces[0].typeEvidence, 'flag-template');
  assert.equal(result.perception.temporalPieceTypes, 0);
}));

for (const [label, pieces] of [
  ['merge-like radius growth', [untypedBoardPiece(0.02, -3, 1.08)]],
  ['a distant silhouette', [untypedBoardPiece(1.2, -3, 1.0)]],
]) {
  test(`temporal identity does not cross ${label}`, () => withRemoteCadence(() => {
    const cal = calibration();
    const typed = typedBoardPiece(11, 0, -3, 0.96, { r: 0.982 });
    gateObservation(observation([1, 1, 1], 0, { pieces: [typed] }), cal, 1000);
    const result = gateObservation(observation([1, 1, 1], 0, { pieces }), cal, 4000);
    assert.equal(result.pieces[0].type, 0);
    assert.equal(result.pieces[0].typeEvidence, 'untyped-silhouette');
    assert.equal(result.perception.temporalPieceTypes, 0);
  }));
}

test('a nearby same-type partner suppresses temporal identity across a possible merge', () => withRemoteCadence(() => {
  const cal = calibration();
  const typed = typedBoardPiece(12, 0, -3, 1.04);
  const partner = typedBoardPiece(12, 2.35, -3, 1.04);
  gateObservation(observation([1, 1, 1], 0, { pieces: [typed, partner] }), cal, 1000);
  const result = gateObservation(observation([1, 1, 1], 0, {
    pieces: [untypedBoardPiece(0.03, -3, 1.02), partner],
  }), cal, 4000);
  assert.equal(result.pieces[0].type, 0);
  assert.equal(result.perception.temporalPieceTypes, 0);
}));

test('a same-type piece just dropped suppresses parent identity across a possible merge', () => withRemoteCadence(() => {
  const cal = calibration();
  const typed = typedBoardPiece(12, 0, -3, 1.04);
  gateObservation(observation([12, 1, 1], 0, { pieces: [typed] }), cal, 1000);
  assert.equal(gateObservation(observation([12, 1, 1], 0, { pieces: [typed] }), cal, 2200).state, 'MOVE');
  assert.equal(markDropSent(cal, 2500), true);
  const result = gateObservation(observation([1, 1, 1], 0, {
    pieces: [untypedBoardPiece(0.03, -3, 1.02)],
  }), cal, 6000);
  assert.equal(result.pieces[0].type, 0);
  assert.equal(result.perception.temporalPieceTypes, 0);
}));

test('temporal piece identity has an explicit kill switch', () => withRemoteCadence(() => {
  const saved = process.env.SOREN91_TEMPORAL_PIECE_TYPES;
  process.env.SOREN91_TEMPORAL_PIECE_TYPES = '0';
  try {
    const cal = calibration();
    const typed = typedBoardPiece(12, 0, -3, 1.04);
    gateObservation(observation([1, 1, 1], 0, { pieces: [typed] }), cal, 1000);
    const result = gateObservation(observation([1, 1, 1], 0, {
      pieces: [untypedBoardPiece(0.04, -3.01, 1.02)],
    }), cal, 4000);
    assert.equal(result.pieces[0].type, 0);
    assert.equal(result.perception.temporalPieceTypes, 0);
  } finally {
    if (saved === undefined) delete process.env.SOREN91_TEMPORAL_PIECE_TYPES;
    else process.env.SOREN91_TEMPORAL_PIECE_TYPES = saved;
  }
}));

test('low-type pieces stay outside the bounded temporal identity path', () => withRemoteCadence(() => {
  const cal = calibration();
  const typed = typedBoardPiece(9, 0, -3, 0.72, { r: 0.746 });
  gateObservation(observation([1, 1, 1], 0, { pieces: [typed] }), cal, 1000);
  const result = gateObservation(observation([1, 1, 1], 0, {
    pieces: [untypedBoardPiece(0.02, -3, 0.71)],
  }), cal, 4000);
  assert.equal(result.pieces[0].type, 0);
  assert.equal(result.perception.temporalPieceTypes, 0);
}));

test('a merge flash neither seeds nor overwrites high-type continuity', () => withRemoteCadence(() => {
  const cal = calibration();
  const typed = typedBoardPiece(12, 0, -3, 1.04);
  gateObservation(observation([1, 1, 1], 0, { pieces: [typed] }), cal, 1000);
  const contaminated = typedBoardPiece(13, 0.01, -3, 1.15, { r: 1.207 });
  const flash = gateObservation(observation([1, 1, 1], 0, {
    pieces: [contaminated], mergeFlash: true,
  }), cal, 2500);
  assertBlocked(flash, 'merge-flash');
  const result = gateObservation(observation([1, 1, 1], 0, {
    pieces: [untypedBoardPiece(0.03, -3, 1.01)],
  }), cal, 5000);
  assert.equal(result.pieces[0].type, 12);
  assert.equal(result.pieces[0].typeEvidence, 'temporal-piece');
}));

test('mutating a caller-owned board piece cannot hide later motion', () => withRemoteCadence(() => {
  const cal = calibration();
  const input = observation([1, 1, 1], 0);
  gateObservation(input, cal, 1000);
  input.pieces[0].x = 1;
  assertBlocked(gateObservation(observation([1, 1, 1], 1), cal, 4000), 'board-moving');
}));

for (const [label, change] of [
  ['arena and matching HUD boundary', cal => {
    cal.arena.top = 140;
    cal.arena.height = 496;
    cal.hud.bottom = 140;
  }],
  ['HUD top alone', cal => { cal.hud.top = 10; }],
]) {
  test(`changing the ${label} requires fresh geometry confirmation`, () => withRemoteCadence(() => {
    const cal = calibration();
    gateObservation(observation([1, 1, 2], 0), cal, 1000);
    change(cal);
    // A genuine raw advance must not bypass a changed coordinate contract.
    assertBlocked(gateObservation(observation([1, 2, 3], 1), cal, 4000), 'confirm-frame');
    assert.equal(gateObservation(observation([1, 2, 3], 1), cal, 7000).state, 'MOVE');
  }));
}

test('unobserved HOLD never becomes known-empty across otherwise stable frames', () => withRemoteCadence(() => {
  const cal = calibration();
  for (const now of [1000, 4000, 7000]) {
    const result = gateObservation(observation([1, 1, 1], 0, { holdObservedEmpty: false }), cal, now);
    assert.equal(result.holdKnownEmpty, false);
    assert.equal(result.hold, null);
  }
}));

test('two explicit empty HOLD observations preserve the existing known-empty behavior', () => withRemoteCadence(() => {
  const cal = calibration();
  const first = gateObservation(observation([1, 1, 1], 0, { holdObservedEmpty: true }), cal, 1000);
  assert.equal(first.holdKnownEmpty, false);
  const second = gateObservation(observation([1, 1, 1], 0, { holdObservedEmpty: true }), cal, 4000);
  assert.equal(second.state, 'MOVE');
  assert.equal(second.holdKnownEmpty, true);
  assert.equal(second.perception.reason, 'stable-hold-empty');
}));

test('an unknown HOLD observation interrupts consecutive empty evidence', () => withRemoteCadence(() => {
  const cal = calibration();
  gateObservation(observation([1, 1, 1], 0, { holdObservedEmpty: true }), cal, 1000);
  assert.equal(gateObservation(observation(), cal, 4000).holdKnownEmpty, false);
  assert.equal(gateObservation(observation([1, 1, 1], 0, { holdObservedEmpty: true }), cal, 7000).holdKnownEmpty, false);
  assert.equal(gateObservation(observation([1, 1, 1], 0, { holdObservedEmpty: true }), cal, 10000).holdKnownEmpty, true);
}));

test('a same-type candidate falling through the spawn band cannot bypass vertical-motion confirmation', () => withRemoteCadence(() => {
  const cal = calibration();
  const positioned = (types, y) => {
    const state = observation(types);
    state.next.y = y;
    return state;
  };
  gateObservation(positioned([1, 1, 2], 4.32), cal, 1000);
  // Future slots shifted, but the same-type candidate moved vertically. Its
  // position cannot be discarded merely because the physical stack is still.
  assertBlocked(gateObservation(positioned([1, 2, 3], 4.02), cal, 4000), 'board-moving');
  assert.equal(gateObservation(positioned([1, 2, 3], 4.02), cal, 7000).state, 'MOVE');
}));

test('the recognition-hold escape counts uninterrupted holds and stays bounded', () => {
  const policy = createHoldEscapePolicy({ SOREN91_HOLD_ESCAPE_FRAMES: '3',
    SOREN91_HOLD_ESCAPE_INTERVAL_MS: '1000', SOREN91_HOLD_ESCAPE_LIMIT: '2' });
  assert.equal(policy.observe('unknown-current', 0), false);
  assert.equal(policy.observe('unknown-current', 100), false);
  assert.equal(policy.observe('board-moving', 200), false); // any other reason resets the run
  assert.equal(policy.observe('unknown-current', 300), false);
  assert.equal(policy.observe('unknown-current', 400), false);
  assert.equal(policy.observe('unknown-current', 500), true);
  assert.equal(policy.observe('unknown-current', 600), false); // interval has not elapsed
  assert.equal(policy.observe('unknown-current', 700), false);
  assert.equal(policy.observe('unknown-current', 1600), true);
  assert.deepEqual(policy.snapshot(), { holds: 0, escapes: 2 });
  for (const now of [9000, 10000, 11000]) {
    assert.equal(policy.observe('unknown-current', now), false); // stretch limit reached
  }
  policy.noteDrop(); // a real decision ends the stretch
  assert.equal(policy.observe('unknown-current', 20000), false);
  assert.equal(policy.observe('unknown-current', 20100), false);
  assert.equal(policy.observe('unknown-current', 20200), true);
  policy.reset(); // a new round starts fresh
  assert.equal(policy.snapshot().escapes, 0);
  assert.equal(policy.observe('unknown-current', 999999), false);
});

test('the recognition-hold escape is kill-switchable and bounded by configuration', () => {
  for (const env of [{ SOREN91_HOLD_ESCAPE_FRAMES: '0' }, { SOREN91_HOLD_ESCAPE_LIMIT: '0' }]) {
    const policy = createHoldEscapePolicy(env);
    for (let i = 0; i < 50; i++) {
      assert.equal(policy.observe('unknown-current', i * 5000), false, JSON.stringify(env));
    }
  }
  assert.equal(holdEscapeFrames({}), 6);
  assert.equal(holdEscapeFrames({ SOREN91_HOLD_ESCAPE_FRAMES: 'lots' }), 6);
  assert.equal(holdEscapeFrames({ SOREN91_HOLD_ESCAPE_FRAMES: '-1' }), 6);
  assert.equal(holdEscapeIntervalMs({}), 4000);
  assert.equal(holdEscapeIntervalMs({ SOREN91_HOLD_ESCAPE_INTERVAL_MS: '0' }), 0);
  assert.equal(holdEscapeLimit({}), 3);
  assert.equal(holdEscapeLimit({ SOREN91_HOLD_ESCAPE_LIMIT: '2.5' }), 3);
});

test('only a healthy frame may report unknown-current, so the escape cannot fire blind', () => {
  // The bounded fallback drop keys off `unknown-current` alone. That label must
  // therefore never hide a broken calibration or a corrupt board reading.
  const corruptBoard = calibration();
  const corrupted = observation([null, 2, 3], 0, {
    pieces: [{ type: 1, x: NaN, y: -4, r: 0.207, confidence: 0.9 }],
  });
  assertBlocked(gateObservation(corrupted, corruptBoard, 1000), 'invalid-board');

  const unusable = calibration();
  unusable.confidence = 0.4;
  assertBlocked(gateObservation(observation([null, 2, 3]), unusable, 1000), 'uncalibrated');
});


test('executeHold aiming uses the safe game X coordinate and keeps centre fallback', () => {
  const cal = calibration();
  const dropper = (x, c) => c.board.left + x * 10;
  assert.equal(holdClickBoardX(4, cal, dropper), cal.board.left + 40);
  assert.equal(holdClickBoardX(null, cal, dropper), cal.board.left + Math.floor(cal.board.width / 2));
});

test('same-type vertical current motion is exposed for escape suppression', () => withRemoteCadence(() => {
  const cal = calibration();
  const make = y => {
    const nextPieces = [preview(1, { y }), preview(1), preview(1)];
    return observation([1, 1, 1], 0, { next: nextPieces[0], nextPieces });
  };
  gateObservation(make(0), cal, 1000);
  const moving = gateObservation(make(1), cal, 4000);
  assertBlocked(moving, 'board-moving');
  assert.equal(moving.perception.sameTypeVerticalMotion, true);
}));
