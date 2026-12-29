/** Temporal state is kept outside the hot-reloaded analyzer, per calibration. */
import { isUsableCalibration } from './calibration_contract.mjs';

const observations = new WeakMap();
const pendingDrops = new WeakMap();
const pendingHolds = new WeakMap();

// Persistent unrecognized frames are the shape the connection-error dialog
// leaves when the analyzer still reports a low-confidence DROP: the WAITING
// branch that owns connection-error recovery never runs, so the bot sits on the
// dialog and sends no input. Probe after a bounded streak (animation frames are
// short) and keep an env kill switch for the next live acceptance.
export const DEFAULT_UNKNOWN_FRAME_LIMIT = 20;
export const MIN_UNKNOWN_FRAME_LIMIT = 5;
export const MAX_UNKNOWN_FRAME_LIMIT = 200;

export function unknownFrameLimit(env = process.env) {
  const raw = Number(env?.SOREN91_CONNECTION_ERROR_UNKNOWN_FRAMES);
  if (!Number.isInteger(raw) || raw < MIN_UNKNOWN_FRAME_LIMIT || raw > MAX_UNKNOWN_FRAME_LIMIT) {
    return DEFAULT_UNKNOWN_FRAME_LIMIT;
  }
  return raw;
}

export function isUnrecognizedObservation(perception) {
  return perception?.ready === false || perception?.reason === 'unknown-current';
}

export function createConnectionErrorProbe({ limit = DEFAULT_UNKNOWN_FRAME_LIMIT } = {}) {
  const threshold = Number.isInteger(limit) && limit >= MIN_UNKNOWN_FRAME_LIMIT
    && limit <= MAX_UNKNOWN_FRAME_LIMIT ? limit : DEFAULT_UNKNOWN_FRAME_LIMIT;
  let streak = 0;
  return {
    observe(perception) {
      streak = isUnrecognizedObservation(perception) ? streak + 1 : 0;
      return streak;
    },
    // WAITING/GAMEOVER already probe connection errors on every frame.
    shouldProbe(state) {
      return streak >= threshold && state !== 'WAITING' && state !== 'GAMEOVER';
    },
    reset() { streak = 0; },
    get streak() { return streak; },
    get threshold() { return threshold; },
  };
}

export const DEFAULT_MAX_STALE_MS = 15_000;
export const DEFAULT_POSTDROP_BOARD_ADVANCE_MS = 3_000;
// Remote (Mac renderer) captures cost ~2.2-2.4s each, so consecutive
// observations sit just BELOW the old 2500ms guard: the slow-cadence fast
// path almost never fired and every turn fell back to the strict two-frame
// stability gate, which re-observed 4-6 times per drop (measured 11-16s
// turns vs 3.7s when the fast path did fire). The observed queue shift supports
// a new controllable piece; 1.2s matches the game-side minimum drop
// spacing (DROP_COOLDOWN_MS) and stays env-overridable. Queue evidence is
// observational support, not authoritative confirmation of game acceptance.
export const DEFAULT_SINGLE_FRAME_ADVANCE_MS = 1_200;

export function maxStaleMs(env = process.env) {
  const raw = Number(env?.SOREN91_OBSERVATION_MAX_STALE_MS);
  return Number.isFinite(raw) && raw > 0 ? raw : DEFAULT_MAX_STALE_MS;
}

export function singleFrameAdvanceMs(env = process.env) {
  const raw = Number(env?.SOREN91_SINGLE_FRAME_ADVANCE_MS);
  return Number.isFinite(raw) && raw >= 1000 ? raw : DEFAULT_SINGLE_FRAME_ADVANCE_MS;
}

// The strict 'advanced' classification needs cross-slot evidence (>=2). On the
// remote cadence that evidence is often unavailable (only queue[0] is freshly
// detected each frame), so turns fell back to the strict two-frame gate and
// re-observed 2-3 times per drop even after the 1.2s time floor was fixed.
// A conflict-free single-evidence advance (queue[0] changed, no contradicting
// slot) is the same post-drop signal the game itself gives; it only widens the
// SLOW-CADENCE readiness fast path (queue data stabilization still uses the
// strict transition), so the temporal-next filling is unchanged. Kill switch:
// SOREN91_ADVANCE_SINGLE_EVIDENCE=0.
export function singleEvidenceAdvanceEnabled(env = process.env) {
  const explicit = String(env?.SOREN91_ADVANCE_SINGLE_EVIDENCE || '').trim().toLowerCase();
  if (['0', 'false', 'no', 'off'].includes(explicit)) return false;
  return true;
}

export function slowCadenceFastPathEnabled(env = process.env) {
  const explicit = String(env?.SOREN91_SINGLE_FRAME_ADVANCE || '').trim().toLowerCase();
  if (['0', 'false', 'no', 'off'].includes(explicit)) return false;
  if (['1', 'true', 'yes', 'on'].includes(explicit)) return true;
  return !!String(env?.SOREN91_REMOTE_CDP_URL || '').trim();
}

// A successfully sent drop creates one narrow turn-boundary opportunity. On
// remote capture, the first post-click frame can arrive several seconds later;
// comparing that frame to the PRE-drop board otherwise mislabels the expected
// new stack/current as board-moving/preview-changed and forces another costly
// screenshot. The boundary is one-shot and remote-only by default.
export function postDropSingleFrameEnabled(env = process.env) {
  const explicit = String(env?.SOREN91_POSTDROP_SINGLE_FRAME || '').trim().toLowerCase();
  if (['0', 'false', 'no', 'off'].includes(explicit)) return false;
  if (['1', 'true', 'yes', 'on'].includes(explicit)) return true;
  return !!String(env?.SOREN91_REMOTE_CDP_URL || '').trim();
}

export function postDropBoardAdvanceMs(env = process.env) {
  const raw = Number(env?.SOREN91_POSTDROP_BOARD_ADVANCE_MS);
  return Number.isFinite(raw) && raw >= DEFAULT_SINGLE_FRAME_ADVANCE_MS
    ? raw
    : DEFAULT_POSTDROP_BOARD_ADVANCE_MS;
}

// How long a sent drop keeps offering its post-click advance path. Three
// remote frames (~1.2s each) fit the default, which covers the frame that
// cannot identify the new piece yet plus the first frame that can.
export const DEFAULT_POSTDROP_WINDOW_MS = 4_000;

export function postDropWindowMs(env = process.env) {
  const raw = Number(env?.SOREN91_POSTDROP_WINDOW_MS);
  return Number.isFinite(raw) && raw >= DEFAULT_SINGLE_FRAME_ADVANCE_MS
    ? raw
    : DEFAULT_POSTDROP_WINDOW_MS;
}

export function postHoldFastPathEnabled(env = process.env) {
  const explicit = String(env?.SOREN91_POSTHOLD_FAST_PATH || '').trim().toLowerCase();
  if (['0', 'false', 'no', 'off'].includes(explicit)) return false;
  if (['1', 'true', 'yes', 'on'].includes(explicit)) return true;
  return postDropSingleFrameEnabled(env);
}

export function postHoldWindowMs(env = process.env) {
  const raw = Number(env?.SOREN91_POSTHOLD_WINDOW_MS);
  return Number.isFinite(raw) && raw >= 0 ? raw : postDropWindowMs(env);
}

// Bounded escape for a persistent recognition hold. Measured 2026-10-15
// (docich#414): a cursor joined to the deadline's antialias fringe and hidden
// behind the HUD repeatedly reports unknown-current without any error.
// A rejected observation means no input, so the same frame can repeat
// indefinitely. Separate stored traces showed 12 consecutive holds and a
// completed round ending 93s after its final drop. After a bounded run of consecutive holds on a healthy frame
// (see the classification order in gateObservation) the loop may send one
// fallback drop at the centre so the game advances. Every other reason resets
// the run, so ordinary waits and settling frames never become blind drops.
// Owner-approved bounded relaxation of the "no blind timeout drop" rule
// (2026-10-15); kill switch: SOREN91_HOLD_ESCAPE_FRAMES=0.
export const DEFAULT_HOLD_ESCAPE_FRAMES = 6;
export const DEFAULT_HOLD_ESCAPE_INTERVAL_MS = 4_000;
export const DEFAULT_HOLD_ESCAPE_LIMIT = 3;
export const DEFAULT_HOLD_ESCAPE_BACKOFF_MS = 15_000;
export const DEFAULT_BOARD_MOVING_ESCAPE_FRAMES = 6;

export function holdEscapeFrames(env = process.env) {
  const raw = Number(env?.SOREN91_HOLD_ESCAPE_FRAMES);
  return Number.isInteger(raw) && raw >= 0 && raw <= 200 ? raw : DEFAULT_HOLD_ESCAPE_FRAMES;
}

export function holdEscapeIntervalMs(env = process.env) {
  const raw = Number(env?.SOREN91_HOLD_ESCAPE_INTERVAL_MS);
  return Number.isFinite(raw) && raw >= 0 && raw <= 60_000 ? raw : DEFAULT_HOLD_ESCAPE_INTERVAL_MS;
}

export function holdEscapeLimit(env = process.env) {
  const raw = Number(env?.SOREN91_HOLD_ESCAPE_LIMIT);
  return Number.isInteger(raw) && raw >= 0 && raw <= 100 ? raw : DEFAULT_HOLD_ESCAPE_LIMIT;
}

export function holdEscapeBackoffMs(env = process.env) {
  const raw = Number(env?.SOREN91_HOLD_ESCAPE_BACKOFF_MS);
  return Number.isFinite(raw) && raw >= 0 && raw <= 300_000 ? raw : DEFAULT_HOLD_ESCAPE_BACKOFF_MS;
}

export function boardMovingEscapeFrames(env = process.env) {
  const raw = Number(env?.SOREN91_BOARD_MOVING_ESCAPE_FRAMES);
  return Number.isInteger(raw) && raw >= 0 && raw <= 200 ? raw : DEFAULT_BOARD_MOVING_ESCAPE_FRAMES;
}

/**
 * Counts consecutive `unknown-current` observations and permits at most
 * `limit` fallback drops per stretch, never closer than `intervalMs`.
 * `noteDrop()` is called after any real (strategy) drop: it ends the stretch.
 */
export function createHoldEscapePolicy(env = process.env) {
  const frames = holdEscapeFrames(env);
  const intervalMs = holdEscapeIntervalMs(env);
  const limit = holdEscapeLimit(env);
  const backoffMs = holdEscapeBackoffMs(env);
  let holds = 0;
  let escapes = 0;
  let lastAt = -Infinity;
  return {
    observe(reason, now = Date.now()) {
      if (frames <= 0 || limit <= 0) return false;
      if (reason !== 'unknown-current') {
        holds = 0;
        return false;
      }
      holds += 1;
      if (holds < frames || now - lastAt < intervalMs) return false;
      if (escapes >= limit) {
        if (now - lastAt < backoffMs) return false;
        holds = 0;
        lastAt = now;
        return true;
      }
      holds = 0;
      escapes += 1;
      lastAt = now;
      return true;
    },
    noteDrop() {
      holds = 0;
      escapes = 0;
      lastAt = -Infinity;
    },
    reset() {
      holds = 0;
      escapes = 0;
      lastAt = -Infinity;
    },
    snapshot() {
      return { holds, escapes };
    },
  };
}

export function createBoardMovingEscapePolicy(env = process.env) {
  const frames = boardMovingEscapeFrames(env);
  let moving = 0;
  return {
    observe(active) {
      if (frames <= 0 || !active) {
        moving = 0;
        return false;
      }
      moving += 1;
      if (moving < frames) return false;
      moving = 0;
      return true;
    },
    noteDrop() { moving = 0; },
    reset() { moving = 0; },
    snapshot() { return { moving }; },
  };
}

/**
 * Reason fed to `createHoldEscapePolicy().observe()` for one rejected frame.
 *
 * Only a healthy frame that does not already show the round-over overlay may
 * advance the bounded blind-drop stretch. The overlay is measured after the
 * round ended (the result screen is still pending); a fallback drop there
 * cannot help and only records a phantom turn (2026-11-27: 5 of 12 escapes
 * landed on such frames). An empty physical board means the first piece has
 * not landed yet: there is nothing to aim at, the click only drops the
 * spawning piece blindly (soviet_now#1068: game_0040 turn 0), and the stall
 * resolves by itself once any piece lands and joins the physical board.
 * Any other input resets the stretch.
 */
export function holdEscapeObservationReason(reason, { frameHealthy = false, lossOverlay = false, emptyBoard = false } = {}) {
  return frameHealthy && !lossOverlay && !emptyBoard ? reason : 'uncalibrated';
}

export function markDropSent(calibration, now = Date.now(), { allowUnstable = false, dropX = null } = {}) {
  if (!calibration || typeof calibration !== 'object') return false;
  const previous = observations.get(calibration);
  // The sent drop consumes the current piece, so its temporal identity must
  // not be carried into the next piece.
  if (previous) delete previous.temporalCurrent;
  const boundaryReady = allowUnstable
    ? previous?.frameValid === true
    : previous?.stableFrames >= 2;
  if (!previous || !boundaryReady
      || !Number.isFinite(now) || now < previous.at) {
    pendingDrops.delete(calibration);
    pendingHolds.delete(calibration);
    return false;
  }
  // The placed piece's type is the baseline for the expected change: after a
  // sent drop the next controllable piece is a different one, so comparing
  // against it proves the queue advanced even when the first post-click frame
  // could not identify anything.
  pendingDrops.set(calibration, { at: now, previousAt: previous.at,
    previousCurrent: previewType(previous.next),
    previousCurrentRadius: Number.isFinite(previous.next?.r) && previous.next.r > 0 ? previous.next.r : null,
    previousStable: previous.stableFrames >= 2,
    previousPiecesLength: previous.pieces.length,
    previousPieces: previous.pieces.map(piece => ({ ...piece })),
    previousQueue: previous.detectedQueue.map(piece => piece ? { ...piece } : null),
    dropX: Number.isFinite(dropX) ? dropX : null });
  pendingHolds.delete(calibration);
  return true;
}

export function markHoldSent(calibration, now = Date.now()) {
  if (!calibration || typeof calibration !== 'object') return false;
  const previous = observations.get(calibration);
  if (!previous || !Number.isFinite(now) || now < previous.at) {
    pendingHolds.delete(calibration);
    return false;
  }
  const copyKnown = piece => knownPreview(piece) ? { ...piece } : null;
  pendingHolds.set(calibration, {
    at: now,
    previousAt: previous.at,
    previousHold: copyKnown(previous.hold),
    previousNext1: copyKnown(previous.detectedQueue?.[1]),
    previousCurrent: copyKnown(previous.detectedQueue?.[0] || previous.next),
    holdKnownEmpty: Boolean(previous.holdKnownEmpty)
      || (!previous.holdEverSeen && (previous.emptyHoldFrames || 0) >= 2),
  });
  return true;
}

export function usableCalibration(cal, width, height) {
  return isUsableCalibration(cal, width, height);
}

function knownPreview(piece) {
  return !!piece && Number.isInteger(piece.type) && piece.type >= 1 && piece.type <= 15
    && !piece.fallback && (piece.confidence ?? 0) >= 0.58;
}

function previewType(piece) {
  return knownPreview(piece) ? piece.type : null;
}

function copyPreview(piece, source) {
  if (!knownPreview(piece)) return null;
  return {
    ...piece,
    confidence: Math.max(0.6, Math.min(Number(piece.confidence ?? 0.6), source === 'detected' ? 1 : 0.72)),
    temporalSource: source,
  };
}

/**
 * A current piece inferred from a proven queue advance (2026-12-02).
 *
 * The confidence stays below a matched silhouette (0.72 fresh, 0.66 carried)
 * but above the merge-simulation certainty gate (0.6): the identity comes from
 * the HUD shift, not from the ambiguous flag pixels.
 */
function temporalCurrentPreview(piece, carried) {
  if (!knownPreview(piece)) return null;
  return { ...piece, confidence: carried ? 0.66 : 0.72, fallback: false, temporalSource: 'shifted' };
}

function rawQueue(state) {
  const queue = Array.isArray(state.nextPieces) ? state.nextPieces.slice(0, 3) : [];
  while (queue.length < 3) queue.push(null);
  if (!queue[0] && knownPreview(state.next)) queue[0] = state.next;
  return queue;
}

/** Conflict-free queue-advance evidence between two observations. */
export function queueAdvanceEvidence(previousQueue, currentQueue) {
  const p = Array.isArray(previousQueue) ? previousQueue : [];
  const c = Array.isArray(currentQueue) ? currentQueue : [];
  let evidence = 0;
  let conflict = 0;
  if (previewType(p[1]) != null && previewType(c[0]) != null) {
    if (previewType(p[1]) === previewType(c[0])) evidence += 2;
    else conflict += 2;
  }
  if (previewType(p[2]) != null && previewType(c[1]) != null) {
    if (previewType(p[2]) === previewType(c[1])) evidence += 2;
    else conflict += 1;
  }
  if (previewType(p[0]) != null && previewType(c[0]) != null && previewType(p[0]) !== previewType(c[0])) {
    evidence += 1;
  }
  // Repeated equal types fit a shifted queue even when nothing moved. Cross-
  // slot matches only prove an advance when a freshly observed slot changed.
  const observedChange = p.some((piece, i) => previewType(piece) != null
    && previewType(c[i]) != null && previewType(piece) !== previewType(c[i]));
  if (!observedChange) evidence = 0;
  return { evidence, conflict };
}

function classifyQueueTransition(previousQueue, currentQueue) {
  if (!previousQueue || previousQueue.length === 0) return 'unknown';
  const p = previousQueue;
  const c = currentQueue;
  const { evidence: advanceEvidence, conflict: advanceConflict } =
    queueAdvanceEvidence(previousQueue, currentQueue);
  if (advanceEvidence >= 2 && advanceConflict === 0) return 'advanced';
  let sameEvidence = 0;
  let sameConflict = 0;
  for (let i = 0; i < 3; i++) {
    const a = previewType(p[i]);
    const b = previewType(c[i]);
    if (a == null || b == null) continue;
    if (a === b) sameEvidence++;
    else sameConflict++;
  }
  if (sameEvidence >= 1 && sameConflict === 0) return 'same';
  return 'unknown';
}

function stabilizeQueue(currentQueue, previous, transition) {
  const out = currentQueue.map(p => copyPreview(p, 'detected'));
  const previousQueue = previous?.nextPieces || [];
  if (transition === 'advanced') {
    if (!out[1] && knownPreview(previousQueue[2])) out[1] = copyPreview(previousQueue[2], 'shifted');
  } else if (transition === 'same') {
    // The current piece must be visible in this frame. Only future previews
    // can be carried across observations; a hidden current may be falling.
    for (let i = 1; i < 3; i++) {
      if (!out[i] && knownPreview(previousQueue[i])) out[i] = copyPreview(previousQueue[i], 'same-turn');
    }
  }
  return out;
}

const TEMPORAL_PIECE_MIN_TYPE = 10;
const TEMPORAL_PIECE_CARRY_CONFIDENCE = 0.66;
const TEMPORAL_CONTINUITY_MAX_AGE_MS = 10_000;

export function temporalPieceTypesEnabled(env = process.env) {
  const explicit = String(env?.SOREN91_TEMPORAL_PIECE_TYPES || '').trim().toLowerCase();
  return !['0', 'false', 'no', 'off'].includes(explicit);
}

function boardTypeConfidence(piece) {
  if (!piece || piece.fallback) return 0;
  if (Number.isFinite(piece.typeConfidence)) return Math.max(0, Math.min(1, piece.typeConfidence));
  return Number.isFinite(piece.confidence) ? Math.max(0, Math.min(1, piece.confidence)) : 0;
}

function measuredBoardRadius(piece) {
  if (Number.isFinite(piece?.measuredRadius) && piece.measuredRadius > 0) return piece.measuredRadius;
  return Number.isFinite(piece?.r) && piece.r > 0 ? piece.r : null;
}

const TEMPORAL_DROPSEED_MIN_RADIUS_RATIO = 0.58;
const TEMPORAL_DROPSEED_MAX_RADIUS_RATIO = 1.35;
const TEMPORAL_DROPSEED_MIN_HORIZONTAL = 1.2;
const TEMPORAL_DROPSEED_HORIZONTAL_FACTOR = 1.8;
const TEMPORAL_DROPSEED_MERGE_MARGIN = 1.0;

function temporalReferenceRadius(piece, fallback = null) {
  if (Number.isFinite(piece?.temporalPieceSeedMeasuredRadius) && piece.temporalPieceSeedMeasuredRadius > 0) {
    return piece.temporalPieceSeedMeasuredRadius;
  }
  if (Number.isFinite(piece?.r) && piece.r > 0) return piece.r;
  return fallback;
}

function temporalSeedMetadata(piece) {
  const metadata = {};
  if (piece?.temporalPieceSeedDropAt !== undefined) metadata.temporalPieceSeedDropAt = piece.temporalPieceSeedDropAt;
  if (piece?.temporalPieceSeedMeasuredRadius !== undefined) {
    metadata.temporalPieceSeedMeasuredRadius = piece.temporalPieceSeedMeasuredRadius;
  }
  return metadata;
}

function dropSeedMatchesPrevious(piece, previous) {
  const radius = measuredBoardRadius(piece);
  const previousMeasured = measuredBoardRadius(previous);
  const previousReference = temporalReferenceRadius(previous, previousMeasured);
  if (!Number.isFinite(piece?.x) || !Number.isFinite(piece?.y)
      || !Number.isFinite(previous?.x) || !Number.isFinite(previous?.y)
      || radius == null || previousMeasured == null || previousReference == null) return false;
  const distance = Math.hypot(piece.x - previous.x, piece.y - previous.y);
  if (distance > 0.28 + previousReference * 0.32) return false;
  return [previousMeasured, previousReference].some(reference => reference > 0
    && radius >= reference * 0.45 && radius <= reference * 1.35);
}

function dropSeedMergeRisk(candidate, pieces, type, radius, skipIndex = -1) {
  if (!Array.isArray(pieces)) return false;
  return pieces.some((piece, index) => {
    if (index === skipIndex || !piece) return false;
    const measured = measuredBoardRadius(piece);
    const reference = temporalReferenceRadius(piece, measured);
    if (measured == null || reference == null
        || !Number.isFinite(piece?.x) || !Number.isFinite(piece?.y)) return false;
    const sameType = piece.type === type;
    const ambiguousSameSize = piece.type === 0
      && measured >= radius * 0.75 && measured <= radius * TEMPORAL_DROPSEED_MAX_RADIUS_RATIO;
    if (!sameType && !ambiguousSameSize) return false;
    return Math.hypot(piece.x - candidate.x, piece.y - candidate.y)
      <= radius + reference + TEMPORAL_DROPSEED_MERGE_MARGIN;
  });
}

function seedDroppedPieceType(statePieces, pendingDrop, continuityPieces = []) {
  if (!Array.isArray(statePieces) || statePieces.length === 0) return { pieces: statePieces, seeded: 0 };
  const type = pendingDrop?.previousCurrent;
  const radius = pendingDrop?.previousCurrentRadius;
  const dropX = pendingDrop?.dropX;
  if (!Number.isInteger(type) || type < TEMPORAL_PIECE_MIN_TYPE || type > 15
      || !Number.isFinite(radius) || radius <= 0 || !Number.isFinite(dropX)
      || pendingDrop?.previousStable !== true) {
    return { pieces: statePieces, seeded: 0 };
  }
  const previousPieces = Array.isArray(pendingDrop?.previousPieces) ? pendingDrop.previousPieces : [];
  const continuityMatches = Array.isArray(continuityPieces) ? continuityPieces : [];
  const candidates = [];
  for (let index = 0; index < statePieces.length; index++) {
    const piece = statePieces[index];
    if (piece?.type !== 0 || piece.fallback) continue;
    const measured = measuredBoardRadius(piece);
    if (!Number.isFinite(piece?.x) || !Number.isFinite(piece?.y) || measured == null) continue;
    if (measured < radius * TEMPORAL_DROPSEED_MIN_RADIUS_RATIO
        || measured > radius * TEMPORAL_DROPSEED_MAX_RADIUS_RATIO) continue;
    if (Math.abs(piece.x - dropX) > Math.max(TEMPORAL_DROPSEED_MIN_HORIZONTAL,
        radius * TEMPORAL_DROPSEED_HORIZONTAL_FACTOR)) continue;
    if (previousPieces.some(previous => dropSeedMatchesPrevious(piece, previous))
        || continuityMatches.some(previous => dropSeedMatchesPrevious(piece, previous))) continue;
    candidates.push({ piece, index });
  }
  if (candidates.length !== 1) return { pieces: statePieces, seeded: 0 };
  const [{ piece: candidate, index: candidateIndex }] = candidates;
  if (dropSeedMergeRisk(candidate, previousPieces, type, radius)
      || dropSeedMergeRisk(candidate, statePieces, type, radius, candidateIndex)) {
    return { pieces: statePieces, seeded: 0 };
  }
  const pieces = statePieces.map((piece, index) => index === candidateIndex ? {
    ...piece,
    type,
    r: radius,
    typeEvidence: 'temporal-piece',
    typeConfidence: TEMPORAL_PIECE_CARRY_CONFIDENCE,
    temporalPiece: true,
    temporalPieceSeedDropAt: pendingDrop.at,
    temporalPieceSeedMeasuredRadius: measuredBoardRadius(candidate),
  } : piece);
  return { pieces, seeded: 1 };
}

// A piece cannot change type unless it is consumed by a merge. For the large,
// sparse high types, a continuous one-to-one track is therefore stronger
// evidence than a one-frame silhouette that lost its coloured flag fragments.
// Radius growth beyond the parent piece is treated as a merge/rebirth rather
// than as exposure recovery, so the old identity is never carried into the
// merged result. Shrinkage is allowed because rotation/occlusion can hide a
// large part of the irregular country silhouette.
function temporalTypeSource(piece) {
  if (!piece || !Number.isInteger(piece.type) || piece.type < TEMPORAL_PIECE_MIN_TYPE
      || piece.type > 15 || piece.fallback) return false;
  const confidence = boardTypeConfidence(piece);
  if (piece.typeEvidence === 'temporal-piece') return confidence >= 0.6;
  if (piece.typeEvidence === 'flag-template') return confidence >= 0.65;
  return confidence >= 0.75;
}

function authoritativeCurrentType(piece) {
  return !!piece && Number.isInteger(piece.type) && piece.type >= 1 && piece.type <= 15
    && piece.typeEvidence === 'flag-template' && boardTypeConfidence(piece) >= 0.65;
}

function temporalPieceAssignments(previousPieces, currentPieces) {
  const candidates = [];
  for (let pi = 0; pi < previousPieces.length; pi++) {
    const q = previousPieces[pi];
    if (!temporalTypeSource(q)) continue;
    const qRadius = measuredBoardRadius(q);
    const referenceRadius = temporalReferenceRadius(q, qRadius);
    if (!Number.isFinite(q?.x) || !Number.isFinite(q?.y) || qRadius == null || referenceRadius == null) continue;
    for (let ci = 0; ci < currentPieces.length; ci++) {
      const p = currentPieces[ci];
      const pRadius = measuredBoardRadius(p);
      if (!Number.isFinite(p?.x) || !Number.isFinite(p?.y) || pRadius == null) continue;
      const distance = Math.hypot(p.x - q.x, p.y - q.y);
      const maxDistance = 0.28 + referenceRadius * 0.32;
      if (distance > maxDistance) continue;
      // A materially larger silhouette can be the product of a merge, not the
      // old piece. Missing type evidence must never resurrect the parent inside
      // that product. The asymmetric lower bound permits occlusion/rotation.
      if (pRadius > referenceRadius + Math.max(0.035, referenceRadius * 0.04)) continue;
      if (pRadius < referenceRadius * 0.58) continue;
      const sizeError = Math.abs(pRadius - referenceRadius) / referenceRadius;
      const score = distance / maxDistance + sizeError
        + (pRadius > referenceRadius ? 0.2 : 0);
      candidates.push({ pi, ci, score });
    }
  }
  const coordinateTie = candidate => {
    const q = previousPieces[candidate.pi];
    const p = currentPieces[candidate.ci];
    return [q.x, q.y, p.x, p.y];
  };
  candidates.sort((a, b) => {
    if (a.score !== b.score) return a.score - b.score;
    const aa = coordinateTie(a);
    const bb = coordinateTie(b);
    for (let i = 0; i < aa.length; i++) if (aa[i] !== bb[i]) return aa[i] - bb[i];
    return a.pi - b.pi || a.ci - b.ci;
  });
  const usedPrevious = new Set();
  const usedCurrent = new Set();
  const byCurrent = new Map();
  for (const candidate of candidates) {
    if (usedPrevious.has(candidate.pi) || usedCurrent.has(candidate.ci)) continue;
    usedPrevious.add(candidate.pi);
    usedCurrent.add(candidate.ci);
    byCurrent.set(candidate.ci, candidate.pi);
  }
  return byCurrent;
}

function temporalMergeVulnerable(previous, previousIndex, continuityPieces, droppedType, droppedAt = null) {
  if (droppedType === previous.type && previous.temporalPieceSeedDropAt !== droppedAt) return true;
  const measured = measuredBoardRadius(previous);
  const referenceRadius = temporalReferenceRadius(previous, measured);
  if (referenceRadius == null) return true;
  return continuityPieces.some((other, index) => {
    if (index === previousIndex) return false;
    const otherRadius = measuredBoardRadius(other);
    if (otherRadius == null || !Number.isFinite(other?.x) || !Number.isFinite(other?.y)) return false;
    // A type0 silhouette cannot prove that it is not the same country. Treat a
    // nearby same-sized silhouette as merge-capable too; losing one continuity
    // frame is safer than resurrecting a consumed parent as the merged piece.
    const sameType = other.type === previous.type;
    const ambiguousSameSize = other.type === 0
      && otherRadius >= referenceRadius * 0.75 && otherRadius <= referenceRadius * 1.33;
    if (!sameType && !ambiguousSameSize) return false;
    const reach = (previous.r || referenceRadius) + (other.r || otherRadius) + 0.35;
    return Math.hypot(other.x - previous.x, other.y - previous.y) <= reach;
  });
}

function carryTemporalPieceTypes(statePieces, continuityPieces, { droppedType = null, droppedAt = null } = {}) {
  if (!Array.isArray(statePieces) || !Array.isArray(continuityPieces)
      || continuityPieces.length === 0 || statePieces.length === 0) {
    return { pieces: statePieces, carried: 0 };
  }
  const assignments = temporalPieceAssignments(continuityPieces, statePieces);
  let carried = 0;
  const pieces = statePieces.map((piece, index) => {
    const previousIndex = assignments.get(index);
    if (previousIndex == null) return piece;
    const previous = continuityPieces[previousIndex];
    if (!temporalTypeSource(previous) || authoritativeCurrentType(piece)) return piece;
    if (temporalMergeVulnerable(previous, previousIndex, continuityPieces, droppedType, droppedAt)) return piece;
    // A larger direct type may be the merged successor rather than a bad
    // reading of the parent. Never demote it back to the parent identity.
    if (piece.type > previous.type && piece.type <= 15) return piece;
    if (piece.type === previous.type && boardTypeConfidence(piece) >= boardTypeConfidence(previous)) return piece;
    carried += 1;
    const sameTypeConfidence = piece.type === previous.type
      ? Math.max(TEMPORAL_PIECE_CARRY_CONFIDENCE, boardTypeConfidence(piece))
      : TEMPORAL_PIECE_CARRY_CONFIDENCE;
    return {
      ...piece,
      type: previous.type,
      r: previous.r,
      typeEvidence: 'temporal-piece',
      typeConfidence: sameTypeConfidence,
      temporalPiece: true,
      ...temporalSeedMetadata(previous),
    };
  });
  return { pieces, carried };
}

function stableBoard(previous, state) {
  if (previous.pieces.length !== state.pieces.length) return false;
  const candidates = state.pieces.map(p => {
    const matches = [];
    for (let i = 0; i < previous.pieces.length; i++) {
      const q = previous.pieces[i];
      const d = Math.hypot(p.x - q.x, p.y - q.y);
      // A sampled flag can cross a type boundary without physically changing.
      // Keep the existing canonical-size match (rotation changes the measured
      // outline), and also accept a matching measured size across a type jump.
      // Neither kind of agreement bypasses position, count or garbage checks.
      const measured = Number.isFinite(p.measuredRadius) && p.measuredRadius > 0
        && Number.isFinite(q.measuredRadius) && q.measuredRadius > 0;
      const sameSize = Math.abs(q.r - p.r) < 0.08
        || (measured && Math.abs(q.measuredRadius - p.measuredRadius) < 0.08);
      if (sameSize && d <= 0.12) matches.push(i);
    }
    return matches;
  });
  // Removing type as a motion signal creates more possible correspondences.
  // Nearest-first can steal the only match of another fragment and make the
  // result depend on detector enumeration. Require a one-to-one assignment;
  // the existing 256-piece validity bound also bounds this search.
  const assigned = new Array(previous.pieces.length).fill(-1);
  function assign(piece, seen) {
    for (const candidate of candidates[piece]) {
      if (seen[candidate]) continue;
      seen[candidate] = 1;
      if (assigned[candidate] === -1 || assign(assigned[candidate], seen)) {
        assigned[candidate] = piece;
        return true;
      }
    }
    return false;
  }
  return candidates.every((_matches, i) => assign(i, new Uint8Array(assigned.length)));
}

function postHoldPieceNoise(piece) {
  return piece?.type === 0 || (Number.isFinite(piece?.confidence) && piece.confidence < 0.6);
}

function postHoldPieceMatches(previousPieces, currentPieces) {
  const candidates = previousPieces.map(p => {
    const matches = [];
    for (let i = 0; i < currentPieces.length; i++) {
      const q = currentPieces[i];
      if (Math.hypot(p.x - q.x, p.y - q.y) <= 0.5
          && Math.abs((p.r || 0) - (q.r || 0)) < 0.2) matches.push(i);
    }
    return matches;
  });
  const currentToPrevious = new Array(currentPieces.length).fill(-1);
  function assign(piece, seen) {
    for (const candidate of candidates[piece]) {
      if (seen[candidate]) continue;
      seen[candidate] = 1;
      if (currentToPrevious[candidate] === -1 || assign(currentToPrevious[candidate], seen)) {
        currentToPrevious[candidate] = piece;
        return true;
      }
    }
    return false;
  }
  for (let i = 0; i < previousPieces.length; i++) assign(i, new Uint8Array(currentPieces.length));
  const matchedPrevious = new Set();
  const matchedCurrent = new Set();
  for (let i = 0; i < currentToPrevious.length; i++) {
    if (currentToPrevious[i] >= 0) {
      matchedCurrent.add(i);
      matchedPrevious.add(currentToPrevious[i]);
    }
  }
  return { matched: matchedCurrent.size, matchedPrevious, matchedCurrent };
}

function postHoldBoardCompatible(previous, state) {
  const previousColumns = previous.garbage?.columns || [];
  const columns = state.garbage?.columns || [];
  if (columns.length !== previousColumns.length) return false;
  if (Math.abs(previous.pieces.length - state.pieces.length) > 1) return false;

  const { matched, matchedPrevious, matchedCurrent } = postHoldPieceMatches(previous.pieces, state.pieces);
  const total = Math.max(previous.pieces.length, state.pieces.length);
  if (total === 0) return true;
  if (matched * 2 < total) return false;
  const unmatched = [
    ...previous.pieces.filter((_piece, i) => !matchedPrevious.has(i)),
    ...state.pieces.filter((_piece, i) => !matchedCurrent.has(i)),
  ];
  return unmatched.length <= 1 && unmatched.every(postHoldPieceNoise);
}

function spawnRestY(calibration) {
  const board = calibration?.board;
  if (!board || ![board.width, board.height, board.top, board.bottom].every(Number.isFinite)) return null;
  const spawnCenterY = board.top - board.width / 7;
  return -5 + (board.bottom - spawnCenterY) / board.height * 8.32;
}

function spawnCurrentAtRest(next, calibration) {
  const expectedY = spawnRestY(calibration);
  return expectedY != null && Number.isFinite(next?.y) && Math.abs(next.y - expectedY) <= 0.18;
}

function postDropQueueTailEvidence(previousQueue, currentQueue) {
  const p = Array.isArray(previousQueue) ? previousQueue : [];
  const c = Array.isArray(currentQueue) ? currentQueue : [];
  const { evidence, conflict } = queueAdvanceEvidence(p, c);
  if (evidence < 1 || conflict !== 0) return false;
  const shiftedTail = previewType(p[2]) != null && previewType(c[1]) != null
    && previewType(p[2]) === previewType(c[1]);
  let changedTailSlots = 0;
  for (const index of [1, 2]) {
    if (previewType(p[index]) != null && previewType(c[index]) != null
        && previewType(p[index]) !== previewType(c[index])) changedTailSlots += 1;
  }
  return shiftedTail || changedTailSlots >= 2;
}

function stableGarbage(previous, state) {
  const previousColumns = previous.garbage?.columns || [];
  const columns = state.garbage?.columns || [];
  if (columns.length === 0 && previousColumns.length === 0) return true;
  if (Math.abs(columns.length - previousColumns.length) > 1) return false;
  const used = new Set();
  let unmatchedCurrent = 0;
  for (const c of columns) {
    const index = previousColumns.findIndex((p, i) => !used.has(i)
      && Math.abs(c.left - p.left) < 0.02
      && Math.abs(c.right - p.right) < 0.02
      && Math.abs(c.top - p.top) <= 0.16 + 1e-9);
    if (index >= 0) used.add(index);
    else unmatchedCurrent += 1;
  }
  const unmatchedPrevious = previousColumns.length - used.size;
  return used.size > 0 && unmatchedCurrent + unmatchedPrevious <= 2;
}

export function gateObservation(state, calibration, now = Date.now()) {
  if (!calibration || typeof calibration !== 'object') throw new TypeError('Calibration object required');
  const previous = observations.get(calibration);
  if (state.state !== 'MOVE') {
    observations.delete(calibration);
    pendingDrops.delete(calibration);
    pendingHolds.delete(calibration);
    return { ...state, holdKnownEmpty: false,
      perception: { ready: false, reason: state.perception?.reason || 'non-move', stableFrames: 0 } };
  }

  const geometry = JSON.stringify({ coordinateSchema: calibration.coordinateSchema,
    board: calibration.board, arena: calibration.arena, hud: calibration.hud });
  const detectedQueue = rawQueue(state);
  const transition = classifyQueueTransition(previous?.detectedQueue, detectedQueue);
  const queue = stabilizeQueue(detectedQueue, previous, transition);
  const pendingHold = pendingHolds.get(calibration);
  const postHoldAgeMs = pendingHold ? now - pendingHold.at : null;
  const postHoldWindow = !!pendingHold && Number.isFinite(postHoldAgeMs)
    && postHoldAgeMs >= 0 && postHoldAgeMs <= postHoldWindowMs();
  const postHoldBoundary = postHoldWindow && !!previous
    && pendingHold.previousAt <= previous.at;
  const postHoldElapsedMs = postHoldBoundary ? postHoldAgeMs : null;
  if (pendingHold && !postHoldWindow) pendingHolds.delete(calibration);
  // 2026-12-02: a visible spawn piece whose flag match is ambiguous stalled the
  // loop into the bounded fallback drop in every escape of the 04:29-04:52 run
  // (6 of 8 games). The queue advance names that piece: the previous NEXT-left
  // becomes the current and its type cannot change until the next drop.
  // Remember the type when the one-step advance is proven by two slot matches
  // with no conflict, and reuse it only while a component is located but
  // ambiguous — never while it is missing or clipped (it may still be falling).
  const inferredCurrent = transition === 'advanced' && knownPreview(previous?.detectedQueue?.[1])
    ? temporalCurrentPreview(previous.detectedQueue[1], false) : null;
  // A detected current is authoritative; a HOLD swap changes the current piece
  // without a drop, so the memory is only carried while the HOLD slot is
  // unchanged. markDropSent() clears it as well.
  const holdKey = knownPreview(state.hold) ? state.hold.type : null;
  const carriedCurrent = previous?.temporalHoldType === holdKey ? previous?.temporalCurrent : null;
  const postHoldReplacement = postHoldBoundary && state.currentDetection === 'ambiguous-flag'
    ? (knownPreview(pendingHold.previousHold)
        ? pendingHold.previousHold
        : (pendingHold.holdKnownEmpty ? pendingHold.previousNext1 : null))
    : null;
  const postHoldCurrent = knownPreview(postHoldReplacement)
    ? temporalCurrentPreview(postHoldReplacement, false) : null;
  const temporalCurrent = knownPreview(detectedQueue[0])
    ? null : (inferredCurrent || postHoldCurrent || carriedCurrent);
  if (temporalCurrent && !knownPreview(queue[0]) && state.currentDetection === 'ambiguous-flag') {
    queue[0] = temporalCurrentPreview(temporalCurrent, !inferredCurrent);
  }
  const next = queue[0] || null;
  const gapMs = previous ? now - previous.at : null;
  const temporalNextUsed = queue.slice(1).some(piece =>
    piece?.temporalSource === 'shifted' || piece?.temporalSource === 'same-turn');
  const temporalCurrentUsed = Boolean(temporalCurrent) && !knownPreview(detectedQueue[0])
    && queue[0]?.temporalSource === 'shifted';

  const pendingDrop = pendingDrops.get(calibration);
  const postDropAgeMs = pendingDrop ? now - pendingDrop.at : null;
  // The post-click boundary stays available for a bounded window instead of a
  // single frame. On the remote cadence the first frame after the click often
  // cannot identify the new controllable piece yet (the previous one is still
  // falling), and a one-shot boundary made the whole post-drop advance path
  // unreachable there: measured 5-6 observations and 9-10s per drop, where the
  // intended fast path is 2 (docich#414 speed work). Bounded by wall time so a
  // click that was never accepted cannot reopen the path much later.
  const postDropWindow = !!pendingDrop && Number.isFinite(postDropAgeMs)
    && postDropAgeMs >= 0 && postDropAgeMs <= postDropWindowMs();
  const postDropBoundary = postDropWindow && !!previous
    && pendingDrop.previousAt <= previous.at;
  const postDropElapsedMs = postDropBoundary ? postDropAgeMs : null;
  if (pendingDrop && !postDropWindow) pendingDrops.delete(calibration);

  const continuitySourceAt = previous?.frameValid ? previous.at : previous?.continuityAt;
  const continuitySourcePieces = previous?.frameValid ? previous.pieces : previous?.continuityPieces;
  const continuityUsable = !!previous && previous.geometry === geometry
    && Array.isArray(continuitySourcePieces)
    && Number.isFinite(continuitySourceAt) && now >= continuitySourceAt
    && now - continuitySourceAt <= TEMPORAL_CONTINUITY_MAX_AGE_MS;
  const seedingFrameValid = state.mergeFlash !== true
    && state.pieces.length <= 256
    && state.pieces.every(piece => [piece.x, piece.y, piece.r].every(Number.isFinite) && piece.r > 0)
    && usableCalibration(calibration, calibration.screen?.width, calibration.screen?.height);
  const dropSeeded = postDropBoundary && seedingFrameValid && temporalPieceTypesEnabled()
    ? seedDroppedPieceType(state.pieces, pendingDrop, continuitySourcePieces)
    : { pieces: state.pieces, seeded: 0 };
  const temporalPieces = continuityUsable && temporalPieceTypesEnabled()
    ? carryTemporalPieceTypes(dropSeeded.pieces, continuitySourcePieces, {
      droppedType: postDropBoundary ? pendingDrop?.previousCurrent : null,
      droppedAt: postDropBoundary ? pendingDrop?.at : null,
    })
    : { pieces: dropSeeded.pieces, carried: 0 };
  const temporalPieceCount = temporalPieces.carried + dropSeeded.seeded;

  const current = {
    ...state,
    next,
    nextPieces: queue,
    detectedQueue: detectedQueue.map(piece => piece ? { ...piece } : null),
    geometry,
    at: now,
    stableFrames: 1,
    temporalCurrent,
    temporalHoldType: holdKey,
    pieces: temporalPieces.pieces.map(piece => ({ ...piece })),
  };

  let reason = null;
  let slowAdvanceUsed = false;
  let postDropAdvanceUsed = false;
  let postHoldAdvanceUsed = false;
  let sameTypeVerticalMotion = false;
  // Geometry failures are classified BEFORE the controllable piece. The order is
  // what makes `unknown-current` a usable precondition for the bounded
  // recognition-hold escape (docich#414): that label now means "the frame's
  // calibration and physical board are sound, only the current piece could not
  // be identified". A blind fallback drop must never be triggered by a broken
  // calibration or a corrupt board reading, which would otherwise hide behind
  // the missing current piece. A merge flash also means the physical board
  // reading is transiently contaminated, so it is classified before the
  // controllable piece and never becomes the escape's healthy-board evidence.
  if (!usableCalibration(calibration, calibration.screen?.width, calibration.screen?.height)) reason = 'uncalibrated';
  else if (state.pieces.length > 256 || state.pieces.some(p => ![p.x, p.y, p.r].every(Number.isFinite) || p.r <= 0)) reason = 'invalid-board';
  else if (state.mergeFlash === true) reason = 'merge-flash';
  else if (!next || next.fallback || !(next.confidence >= 0.58)) reason = 'unknown-current';
  else if (!previous || !(previous.usable || (postDropWindow && previous.frameValid))
      || previous.geometry !== geometry || now < previous.at) reason = 'confirm-frame';
  else {
    sameTypeVerticalMotion = previewType(previous.next) === previewType(next)
      && Number.isFinite(previous.next?.y) && Number.isFinite(next.y)
      && Math.abs(previous.next.y - next.y) > 0.12;
    const boardStable = stableBoard(previous, state);
    const garbageStable = stableGarbage(previous, state);
    const currentChanged = previewType(previous.next) != null
      && previewType(next) != null
      && previewType(previous.next) !== previewType(next);
    // Inside the bounded post-drop window the baseline for "the current piece
    // changed" is the piece that was placed, not the immediately preceding
    // frame: that frame often cannot identify the new piece yet, and comparing
    // against it made the intended fast path unreachable on the live cadence.
    const postDropCurrentChanged = !!pendingDrop && postDropBoundary
      && previewType(next) != null
      && pendingDrop.previousCurrent != null
      && previewType(next) !== pendingDrop.previousCurrent;
    const postDropQueueTailAdvanced = !!pendingDrop && postDropBoundary
      && postDropQueueTailEvidence(pendingDrop.previousQueue, detectedQueue);
    const postDropQueueAdvanced = postDropQueueTailAdvanced
      && previewType(detectedQueue[0]) != null
      && previewType(pendingDrop.previousQueue?.[1]) != null
      && previewType(detectedQueue[0]) === previewType(pendingDrop.previousQueue[1]);
    const sameTypePostDropAccepted = !!pendingDrop && postDropBoundary
      && previewType(next) != null
      && previewType(next) === pendingDrop.previousCurrent
      && spawnCurrentAtRest(next, calibration)
      && (
        (Number.isInteger(pendingDrop.previousPiecesLength)
          && state.pieces.length !== pendingDrop.previousPiecesLength)
        || postDropQueueTailAdvanced
      );

    // Do not mistake the expected PRE-drop -> POST-drop board delta for ongoing
    // motion. This is only available after a click was actually sent, only
    // inside the bounded post-drop window, and only after enough wall time for
    // the game-side drop/settle window. A same-type current visibly moving
    // through the spawn band remains blocked exactly as before.
    postDropAdvanceUsed = postDropBoundary
      && postDropSingleFrameEnabled()
      && !sameTypeVerticalMotion
      && !boardStable
      && (
        ((currentChanged || postDropCurrentChanged || postDropQueueAdvanced || sameTypePostDropAccepted)
          && postDropElapsedMs >= singleFrameAdvanceMs())
        || postDropElapsedMs >= postDropBoardAdvanceMs()
      );

    postHoldAdvanceUsed = postHoldBoundary
      && postHoldFastPathEnabled()
      && !sameTypeVerticalMotion
      && postHoldBoardCompatible(previous, state)
      && knownPreview(next)
      && (
        (knownPreview(pendingHold.previousCurrent)
          && previewType(next) !== previewType(pendingHold.previousCurrent))
        || postHoldElapsedMs >= singleFrameAdvanceMs()
      );

    if (postDropAdvanceUsed || postHoldAdvanceUsed) {
      current.stableFrames = 2;
    } else if (gapMs > maxStaleMs()) {
      reason = 'confirm-frame';
    } else if (sameTypeVerticalMotion) {
      reason = 'board-moving';
    } else {
      const advance = queueAdvanceEvidence(previous?.detectedQueue, detectedQueue);
      slowAdvanceUsed = (transition === 'advanced'
          || (singleEvidenceAdvanceEnabled() && advance.evidence >= 1 && advance.conflict === 0))
        && slowCadenceFastPathEnabled()
        && gapMs >= singleFrameAdvanceMs();
      if (slowAdvanceUsed) {
        current.stableFrames = 2;
      } else if (!temporalCurrentUsed && previewType(previous.next) !== previewType(next)) {
        reason = 'preview-changed';
      } else if (!boardStable || !garbageStable) {
        reason = 'board-moving';
      } else {
        current.stableFrames = Math.min(3, previous.stableFrames + 1);
      }
    }
  }

  current.usable = !['unknown-current', 'uncalibrated', 'invalid-board', 'merge-flash'].includes(reason);
  // A frame whose calibration and board reading are sound stays a valid
  // continuity baseline even when the controllable piece was not identified
  // yet (unknown-current). Physical-piece continuity may use that sound board
  // reading; only the bounded post-drop window may use it as current-piece
  // evidence, so a generic detection miss still requires a fresh confirmation.
  // A merge flash is not a sound board reading and must not seed either path.
  current.frameValid = !['uncalibrated', 'invalid-board', 'merge-flash'].includes(reason);
  if (current.frameValid) {
    current.continuityPieces = current.pieces.map(piece => ({ ...piece }));
    current.continuityAt = now;
  } else {
    current.continuityPieces = continuityUsable ? continuitySourcePieces.map(piece => ({ ...piece })) : [];
    current.continuityAt = continuityUsable ? continuitySourceAt : null;
  }

  const rawHoldPresent = Boolean(state.hold);
  const rawHoldKnown = rawHoldPresent && !state.hold.fallback && state.hold.confidence >= 0.6;
  const holdEverSeen = Boolean(previous?.holdEverSeen || rawHoldKnown);
  let emptyHoldFrames = 0;
  if (rawHoldKnown) emptyHoldFrames = 0;
  else if (!holdEverSeen && !rawHoldPresent && state.holdObservedEmpty !== false && current.usable) {
    emptyHoldFrames = (previous?.emptyHoldFrames || 0) + 1;
  }
  current.holdEverSeen = holdEverSeen;
  current.emptyHoldFrames = emptyHoldFrames;

  const confirmedHold = rawHoldKnown && previous?.usable && previous.hold
    && state.hold.type === previous.hold.type && previous.hold.confidence >= 0.6
    && !previous.hold.fallback;
  const holdKnownEmpty = !holdEverSeen && emptyHoldFrames >= 2;
  current.holdKnownEmpty = holdKnownEmpty;

  let stableReason = (slowAdvanceUsed || postDropAdvanceUsed) ? 'stable-slow-advance' : 'stable';
  if (postHoldAdvanceUsed) stableReason = 'stable-posthold';
  if (postDropAdvanceUsed) stableReason += '-postdrop';
  if (temporalNextUsed) stableReason += '-temporal-next';
  if (temporalCurrentUsed) stableReason += '-temporal-current';
  if (holdKnownEmpty) stableReason += '-hold-empty';

  observations.set(calibration, current);
  // The boundary is not consumed by one frame: markDropSent() overwrites it
  // with the next sent drop, and the wall-clock window above expires it.
  return {
    ...state,
    pieces: temporalPieces.pieces,
    next,
    nextPieces: queue,
    hold: confirmedHold ? state.hold : null,
    holdKnownEmpty,
    state: reason ? 'DROP' : 'MOVE',
    perception: {
      ready: !reason,
      reason: reason || stableReason,
      stableFrames: current.stableFrames,
      queueTransition: transition,
      frameGapMs: gapMs,
      sameTypeVerticalMotion,
      temporalPieceTypes: temporalPieceCount,
    },
  };
}
