/**
 * Soren91: bounded survival-first beam search.
 *
 * The model is deliberately self-contained because per-round snapshots are
 * imported through data: URLs. It uses measured circle geometry as a safe
 * approximation, then scores board structure separately from the physics
 * simulation. No external model or automatic-improvement behavior lives here.
 */
export const TYPE_RADII = Object.freeze({
  1: 0.207, 2: 0.259, 3: 0.316, 4: 0.380, 5: 0.414,
  6: 0.470, 7: 0.559, 8: 0.660, 9: 0.746, 10: 0.846,
  11: 0.982, 12: 1.068, 13: 1.207, 14: 1.385, 15: 1.600,
});

const FLOOR = -5;
const DEADLINE = 3.32;
const WALL = 3.5;
const FATAL_MARGIN = 0.08;
const WARNING_MARGIN = 0.62;
const ROOT_BEAM = 12;
const FUTURE_BEAM = 10;
const PER_NODE_BRANCH = 7;
const MAX_CANDIDATES = 49;
const LOOKAHEAD_DISCOUNT = [1, 0.46, 0.23];
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const certainty = p => p?.fallback ? 0 : Number.isFinite(p?.confidence) ? clamp(p.confidence, 0, 1) : 1;
const typeCertainty = p => p?.fallback ? 0 : Number.isFinite(p?.typeConfidence) ? clamp(p.typeConfidence, 0, 1) : certainty(p);

function normalizePiece(p, positioned = false) {
  if (!p || !Number.isInteger(p.type) || !TYPE_RADII[p.type]) {
    if (positioned && p && Number.isFinite(p.x) && Number.isFinite(p.y)
        && Number.isFinite(p.r) && p.r > 0 && p.r <= WALL) {
      return { x: p.x, y: p.y, r: p.r, type: 0, confidence: 0 };
    }
    throw new TypeError('Unusable Soren91 piece observation');
  }
  const r = positioned && Number.isFinite(p.r) && p.r > 0 && p.r <= WALL
    ? p.r : TYPE_RADII[p.type];
  if (positioned && (!Number.isFinite(p.x) || !Number.isFinite(p.y))) {
    throw new TypeError('Unusable Soren91 piece position');
  }
  return { ...p, r, confidence: certainty(p) };
}

function limitFor(piece) {
  return Math.min(3, WALL - piece.r - 0.02);
}

/** First vertical circle contact. Independent of detector enumeration order. */
export function landingAt(pieces, piece, x, columns = []) {
  let y = FLOOR + piece.r;
  for (const p of pieces) {
    const rr = piece.r + p.r;
    const dx = x - p.x;
    if (Math.abs(dx) <= rr) {
      y = Math.max(y, p.y + Math.sqrt(Math.max(0, rr * rr - dx * dx)));
    }
  }
  for (const c of columns) {
    if (![c?.left, c?.right, c?.top].every(Number.isFinite) || c.left > c.right) continue;
    const dx = Math.max(c.left - x, x - c.right, 0);
    if (dx <= piece.r) {
      y = Math.max(y, c.top + Math.sqrt(Math.max(0, piece.r * piece.r - dx * dx)));
    }
  }
  return y;
}

function candidates(pieces, piece, columns = []) {
  const limit = limitFor(piece);
  const values = [];
  const seen = new Set();
  const add = raw => {
    const x = Math.round(clamp(raw, -limit, limit) * 1000) / 1000;
    const key = x.toFixed(3);
    if (!seen.has(key)) { seen.add(key); values.push(x); }
  };

  add(0); add(-limit); add(limit);
  for (let x = -3; x <= 3.001; x += 0.25) add(x);

  // Exact contacts are more useful than arbitrarily dense uniform sampling.
  const targets = [...pieces].sort((a, b) =>
    Number(b.type === piece.type) - Number(a.type === piece.type)
    || b.type - a.type || b.y - a.y || Math.abs(a.x) - Math.abs(b.x));
  for (const p of targets) {
    for (const x of [p.x, p.x - piece.r * 0.55, p.x + piece.r * 0.55]) {
      if (values.length >= MAX_CANDIDATES) break;
      add(x);
    }
    if (values.length >= MAX_CANDIDATES) break;
  }

  // Add centers of locally clear garbage spans/edges so a coarse 0.25 grid
  // does not miss an escape lane beside a measured obstacle.
  for (const c of columns) {
    if (values.length >= MAX_CANDIDATES) break;
    if (![c?.left, c?.right].every(Number.isFinite)) continue;
    add(c.left - piece.r - 0.03);
    add(c.right + piece.r + 0.03);
  }
  return values.slice(0, MAX_CANDIDATES).sort((a, b) => a - b);
}

/**
 * Conservative immediate merge simulation. Only first reachable equal-type
 * contacts merge. Other circles are not magically re-simulated by Unity-like
 * rolling, so uncertain futures remain penalized rather than rewarded.
 */
export function simulateDrop(pieces, piece, x, columns = []) {
  const board = pieces.map(p => ({ ...p }));
  let placed = { ...piece, x, y: landingAt(board, piece, x, columns) };
  const landingY = placed.y;
  let peak = placed.y + placed.r;
  let merges = 0;
  let mergeValue = 0;

  for (let step = 0; step < 14 && placed.type > 0 && placed.type < 15; step++) {
    if (typeCertainty(placed) < 0.6) break;
    const touching = board.map((p, i) => ({
      p, i,
      gap: Math.hypot(p.x - placed.x, p.y - placed.y) - p.r - placed.r,
    })).filter(t => Math.abs(t.gap) <= 0.035);

    if (touching.some(t => t.p.type !== placed.type || typeCertainty(t.p) < 0.6)) break;
    const target = touching.filter(t => t.p.type === placed.type)
      .sort((a, b) => a.gap - b.gap || a.p.x - b.p.x)[0];
    if (!target) break;

    const type = placed.type + 1;
    const r = TYPE_RADII[type];
    const mergedX = clamp((placed.x + target.p.x) / 2, -WALL + r, WALL - r);
    board.splice(target.i, 1);
    placed = {
      type, r, x: mergedX,
      y: landingAt(board, { r }, mergedX, columns),
      confidence: Math.min(certainty(placed), certainty(target.p)),
      typeConfidence: Math.min(typeCertainty(placed), typeCertainty(target.p)),
    };
    peak = Math.max(peak, placed.y + r);
    merges++;
    mergeValue += type * type;
  }
  board.push(placed);
  return { pieces: board, placed, landingY, peak, merges, mergeValue };
}

function exposedPieces(pieces) {
  return pieces.filter((p, index) => {
    if (p.type <= 0 || certainty(p) < 0.6) return false;
    for (let i = 0; i < pieces.length; i++) {
      if (i === index) continue;
      const q = pieces[i];
      if (q.y <= p.y + 0.05) continue;
      if (Math.abs(q.x - p.x) < p.r + q.r * 0.7) return false;
    }
    return true;
  });
}

function boardStructure(pieces, columns) {
  const heights = [];
  for (let x = -3; x <= 3.001; x += 0.4) {
    heights.push(landingAt(pieces, { r: 0.08 }, x, columns));
  }
  const relative = heights.map(y => y - FLOOR);
  const meanHeight = relative.reduce((a, b) => a + b, 0) / relative.length;
  let roughness = 0;
  let pocketPenalty = 0;
  for (let i = 1; i < relative.length; i++) roughness += Math.abs(relative[i] - relative[i - 1]);
  for (let i = 1; i + 1 < relative.length; i++) {
    const rim = Math.min(relative[i - 1], relative[i + 1]);
    const depth = rim - relative[i];
    if (depth > 0.55) pocketPenalty += (depth - 0.55) ** 2;
  }

  const tops = pieces.map(p => p.y + p.r);
  const maxTop = Math.max(FLOOR, ...tops);
  const highMass = pieces.reduce((sum, p) => sum + Math.max(0, p.y + p.r - 0.4) ** 2, 0);
  const uncertain = pieces.filter(p => certainty(p) < 0.6).length;

  // Reward exposed same-type material that can still be brought together.
  // Penalize exposed duplicates that are split across the board with no short
  // path to reunion. This is a structural signal, not a fake future merge.
  const exposed = exposedPieces(pieces).filter(p => typeCertainty(p) >= 0.6);
  const byType = new Map();
  for (const p of exposed) {
    if (p.type >= 15) continue;
    if (!byType.has(p.type)) byType.set(p.type, []);
    byType.get(p.type).push(p);
  }
  let pairPotential = 0;
  let splitPenalty = 0;
  for (const [type, group] of byType) {
    if (group.length < 2) continue;
    let nearest = Infinity;
    for (let i = 0; i < group.length; i++) {
      for (let j = i + 1; j < group.length; j++) {
        const d = Math.hypot(group[i].x - group[j].x, group[i].y - group[j].y);
        nearest = Math.min(nearest, d);
      }
    }
    const reach = TYPE_RADII[type] * 2 + 1.0;
    if (nearest <= reach) pairPotential += (reach - nearest + 0.2) * (2 + type * 0.9);
    else splitPenalty += Math.min(3, nearest - reach) * (1 + type * 0.35);
  }

  return { meanHeight, roughness, pocketPenalty, maxTop, highMass, uncertain, pairPotential, splitPenalty };
}

// #605: an exposed same-type pair that a future same-type piece can still reach
// is a merge lane. Wedging a *different* type over the gap entry leaves both
// pieces on the board while closing that lane, so such a move must lose to an
// equal-risk move that keeps the entry open.
function exposedPairLanes(pieces) {
  const exposed = exposedPieces(pieces).filter(p => typeCertainty(p) >= 0.6);
  const byType = new Map();
  for (const p of exposed) {
    if (p.type >= 15) continue;
    if (!byType.has(p.type)) byType.set(p.type, []);
    byType.get(p.type).push(p);
  }
  const lanes = [];
  for (const [type, group] of byType) {
    if (group.length < 2) continue;
    const reach = TYPE_RADII[type] * 2 + 1.0;
    for (let i = 0; i < group.length; i++) {
      for (let j = i + 1; j < group.length; j++) {
        const a = group[i];
        const b = group[j];
        const lo = Math.min(a.x, b.x);
        const hi = Math.max(a.x, b.x);
        if (hi - lo <= 0 || hi - lo > reach) continue;
        const top = Math.min(a.y + a.r, b.y + b.r);
        const bottom = Math.max(a.y - a.r, b.y - b.r);
        if (bottom >= top) continue;
        lanes.push({ type, lo, hi, top, bottom });
      }
    }
  }
  return lanes;
}

// A move buries a lane when the piece lands inside the gap and its top reaches
// the pair's top: the entry is covered from above instead of left open. A piece
// of the lane's own type is never a burial — that is the merge the lane waits
// for, so those lanes are skipped.
function laneBurialCount(move, lanes) {
  if (lanes.length === 0) return 0;
  const type = move.placed?.type;
  let buried = 0;
  for (const lane of lanes) {
    if (lane.type === type) continue;
    if (!(lane.lo + 0.25 < move.x && move.x < lane.hi - 0.25)) continue;
    if (move.peak < lane.top - 0.25) continue;
    buried++;
  }
  return buried;
}

// Residual pattern measured by burial_evidence.mjs countLoneExposedBurials():
// a different-type piece resting directly on top of an exposed piece that has
// no reachable same-type partner lane at all. Covering that piece from above
// leaves future same-type material unable to contact it, so the pile keeps
// accumulating mixed small pieces. Same-type contact is the merge itself and
// lane-type pieces are the pair-lane rule's business, so both are exempt. A
// move that already merges is guaranteed progress, not a burial placement,
// so merge moves are exempt as well (burial_evidence keeps its raw geometric
// count; the recorded baseline meaning is unchanged).
const TOUCH_GAP = 0.035;
function loneExposedBurialCount(move, pieces, lanes) {
  const placed = move.placed;
  if (!placed || move.merges > 0) return 0;
  const laneTypes = new Set(lanes.map(l => l.type));
  let buried = 0;
  for (const a of exposedPieces(pieces)) {
    if (a.type >= 15 || laneTypes.has(a.type)) continue;
    if (a.type === placed.type) continue;
    const gap = Math.hypot(placed.x - a.x, placed.y - a.y) - placed.r - a.r;
    if (Math.abs(gap) <= TOUCH_GAP && placed.y > a.y) buried++;
  }
  return buried;
}

function evaluate(pieces, piece, x, garbage) {
  const sim = simulateDrop(pieces, piece, x, garbage.columns);
  const structure = boardStructure(sim.pieces, garbage.columns);
  const clearance = DEADLINE - Math.max(sim.peak, structure.maxTop);
  const pressure = clamp(garbage.gauge, 0, 1) + clamp(garbage.ratio, 0, 1);
  const risk = clearance <= FATAL_MARGIN ? 2 : clearance < WARNING_MARGIN ? 1 : 0;
  const localUncertain = pieces.filter(p => certainty(p) < 0.6 && Math.abs(p.x - x) < p.r + piece.r).length;

  const mergeClearanceSafety = clamp((clearance - FATAL_MARGIN) / (WARNING_MARGIN - FATAL_MARGIN), 0, 1);
  const defensivePressure = pressure * mergeClearanceSafety;
  const mergeReward = sim.mergeValue * (9 + defensivePressure * 4.5) + sim.merges * (11 + defensivePressure * 20);
  const shapeValue = structure.pairPotential * 1.8
    - structure.splitPenalty * 2.4
    - structure.meanHeight * 8.0
    - structure.roughness * 2.4
    - structure.pocketPenalty * 11
    - structure.highMass * 3.5
    - Math.max(0, structure.maxTop + 0.8) ** 2 * 28
    - Math.max(0, sim.peak + 0.8) ** 2 * 32
    - structure.uncertain * 2.5
    - localUncertain * 7
    - Math.abs(x) * 0.08;

  return { ...sim, x, risk, clearance, value: mergeReward + shapeValue, structure };
}

function compareMove(a, b) {
  return a.risk - b.risk
    || (a.risk === 2 ? b.clearance - a.clearance : 0)
    || b.value - a.value
    || b.clearance - a.clearance
    || Math.abs(a.x) - Math.abs(b.x)
    || a.x - b.x;
}

function knownQueue(queue, start) {
  const out = [];
  const values = Array.isArray(queue) ? queue : [];
  for (const p of values.slice(start, start + 2)) {
    if (!p || !TYPE_RADII[p.type] || typeCertainty(p) < 0.6) break;
    out.push(normalizePiece(p));
  }
  return out;
}


// A reservation is only created for an exposed, high-confidence target that
// the known two-step future piece can actually merge with without entering the
// fatal deadline tier. Candidate x values are tried nearest the exposed target
// first so this check remains bounded enough for the live drop loop.
function bestKnownFutureMerge(pieces, piece, columns = []) {
  const targets = exposedPieces(pieces).filter(p => p.type === piece.type && typeCertainty(p) >= 0.6);
  if (targets.length === 0) return null;
  const targetDistance = x => Math.min(...targets.map(p => Math.abs(p.x - x)));
  const xs = candidates(pieces, piece, columns)
    .sort((a, b) => targetDistance(a) - targetDistance(b) || Math.abs(a) - Math.abs(b));
  for (const x of xs) {
    const sim = simulateDrop(pieces, piece, x, columns);
    if (sim.merges === 0) continue;
    const maxTop = Math.max(FLOOR, ...sim.pieces.map(p => p.y + p.r));
    const clearance = DEADLINE - Math.max(sim.peak, maxTop);
    if (clearance <= FATAL_MARGIN) continue;
    return { x, mergeValue: (piece.type + 1) ** 2, merges: 1, clearance };
  }
  return null;
}

function knownFutureMergeReservation(board, queue, columns = []) {
  if (queue.length < 2) return null;
  const piece = queue[1];
  const access = bestKnownFutureMerge(board, piece, columns);
  if (!access) return null;
  return { depth: 2, piece, type: piece.type, ...access };
}

function annotateReservation(move, reservation, columns = []) {
  if (!reservation) {
    return { ...move, reservationStatus: 'none', reservationRank: 0 };
  }
  const guaranteedProgress = move.merges > 0 && move.mergeValue >= reservation.mergeValue;
  if (guaranteedProgress) {
    return {
      ...move,
      reservationStatus: 'consumed', reservationRank: 0,
      reservationDepth: reservation.depth, reservationType: reservation.type,
      reservationBeforeMergeValue: reservation.mergeValue,
      reservationAfterMergeValue: move.mergeValue,
    };
  }
  const after = bestKnownFutureMerge(move.pieces, reservation.piece, columns);
  let status = 'destroyed';
  let rank = 2;
  if (after) {
    if (after.mergeValue < reservation.mergeValue) { status = 'degraded'; rank = 1; }
    else if (after.mergeValue > reservation.mergeValue
        || after.clearance > reservation.clearance + 0.18) { status = 'improved'; rank = 0; }
    else { status = 'preserved'; rank = 0; }
  }
  return {
    ...move,
    reservationStatus: status, reservationRank: rank,
    reservationDepth: reservation.depth, reservationType: reservation.type,
    reservationBeforeMergeValue: reservation.mergeValue,
    reservationAfterMergeValue: after?.mergeValue ?? 0,
  };
}

// Reservation rank is intentionally below hard risk (and fatal clearance) but
// above soft shape score. Equal-or-better immediate merges are marked consumed
// and keep rank 0, preserving guaranteed current progress.
function compareRootAdmission(a, b) {
  return a.risk - b.risk
    || (a.risk === 2 ? b.clearance - a.clearance : 0)
    || a.reservationRank - b.reservationRank
    || a.pairLaneBurialRank - b.pairLaneBurialRank
    || a.loneExposedBurialRank - b.loneExposedBurialRank
    || compareMove(a, b);
}

function comparePath(a, b) {
  return a.pathRisk - b.pathRisk
    || (a.pathRisk === 2 ? b.minClearance - a.minClearance : 0)
    || a.pairLaneBurialRank - b.pairLaneBurialRank
    || a.loneExposedBurialRank - b.loneExposedBurialRank
    || b.totalValue - a.totalValue
    || b.minClearance - a.minClearance
    || compareMove(a.root, b.root);
}

// Before the reserved future piece arrives, keep at least the preservation
// signal ahead of generic discounted shape score. Once the target depth is
// reached the normal path comparator takes over and the real merge score is
// used, avoiding a second synthetic reward.
function compareReservedPath(a, b) {
  return a.pathRisk - b.pathRisk
    || (a.pathRisk === 2 ? b.minClearance - a.minClearance : 0)
    || a.reservationRank - b.reservationRank
    || a.pairLaneBurialRank - b.pairLaneBurialRank
    || a.loneExposedBurialRank - b.loneExposedBurialRank
    || b.totalValue - a.totalValue
    || b.minClearance - a.minClearance
    || compareMove(a.root, b.root);
}

function search(board, piece, queue, garbage) {
  const reservation = knownFutureMergeReservation(board, queue, garbage.columns);
  const lanes = exposedPairLanes(board);
  const roots = candidates(board, piece, garbage.columns)
    .map(x => {
      const move = evaluate(board, piece, x, garbage);
      const buried = laneBurialCount(move, lanes);
      const loneBuried = loneExposedBurialCount(move, board, lanes);
      return {
        ...annotateReservation(move, reservation, garbage.columns),
        pairLaneBurials: buried,
        pairLaneBurialRank: buried > 0 ? 1 : 0,
        loneExposedBurials: loneBuried,
        loneExposedBurialRank: loneBuried > 0 ? 1 : 0,
      };
    })
    .sort(compareRootAdmission);
  const bestRootRisk = roots[0].risk;
  let beam = roots.filter(r => r.risk === bestRootRisk).slice(0, ROOT_BEAM).map(root => ({
    root,
    board: root.pieces,
    totalValue: root.value,
    pathRisk: root.risk,
    minClearance: root.clearance,
    reservationRank: root.reservationRank,
    reservationStatus: root.reservationStatus,
    reservationFulfilled: root.reservationStatus === 'consumed',
    pairLaneBurialRank: root.pairLaneBurialRank,
    loneExposedBurialRank: root.loneExposedBurialRank,
    nodes: 1,
  }));
  let expanded = beam.length;

  for (let depth = 0; depth < queue.length; depth++) {
    const next = queue[depth];
    const beforeTarget = reservation && depth < reservation.depth - 1;
    const atTarget = reservation && depth === reservation.depth - 1;
    const nextBeam = [];
    for (const state of beam) {
      const options = candidates(state.board, next, garbage.columns)
        .map(x => evaluate(state.board, next, x, garbage))
        .sort((a, b) => {
          const riskOrder = a.risk - b.risk
            || (a.risk === 2 ? b.clearance - a.clearance : 0);
          if (riskOrder) return riskOrder;
          if (atTarget && !state.reservationFulfilled && state.reservationRank < 2 && Boolean(a.merges) !== Boolean(b.merges)) {
            return Number(!a.merges) - Number(!b.merges);
          }
          return compareMove(a, b);
        });
      const bestRisk = options[0].risk;
      for (const rawMove of options.filter(o => o.risk === bestRisk).slice(0, PER_NODE_BRANCH)) {
        const move = beforeTarget && !state.reservationFulfilled
          ? annotateReservation(rawMove, reservation, garbage.columns)
          : rawMove;
        const fulfilled = state.reservationFulfilled
          || Boolean(atTarget && !state.reservationFulfilled && state.reservationRank < 2 && move.merges > 0);
        nextBeam.push({
          root: state.root,
          board: move.pieces,
          totalValue: state.totalValue + LOOKAHEAD_DISCOUNT[depth + 1] * (move.value - move.risk * 420),
          pathRisk: Math.max(state.pathRisk, move.risk),
          minClearance: Math.min(state.minClearance, move.clearance),
          reservationRank: beforeTarget && !state.reservationFulfilled ? move.reservationRank : state.reservationRank,
          reservationStatus: beforeTarget && !state.reservationFulfilled ? move.reservationStatus : state.reservationStatus,
          reservationFulfilled: fulfilled,
          pairLaneBurialRank: state.pairLaneBurialRank,
          loneExposedBurialRank: state.loneExposedBurialRank,
          nodes: state.nodes + 1,
        });
      }
      expanded += Math.min(PER_NODE_BRANCH, options.length);
    }
    beam = nextBeam.sort(beforeTarget ? compareReservedPath : comparePath).slice(0, FUTURE_BEAM);
    if (beam.length === 0) break;
  }

  const winner = beam.sort(comparePath)[0];
  return {
    ...winner.root,
    value: winner.totalValue,
    pathRisk: winner.pathRisk,
    minClearance: winner.minClearance,
    expandedNodes: expanded,
    depth: queue.length,
    reservationActive: Boolean(reservation),
    reservationStatus: reservation
      ? (winner.root.reservationStatus === 'consumed' ? 'consumed' : winner.reservationFulfilled ? 'fulfilled' : winner.reservationStatus)
      : 'none',
    reservationFulfilled: winner.reservationFulfilled,
    reservationDepth: reservation?.depth ?? 0,
    reservationType: reservation?.type ?? null,
    reservationBeforeMergeValue: reservation?.mergeValue ?? 0,
    pairLaneBurials: winner.root.pairLaneBurials,
    pairLaneBurialAvoided: winner.root.pairLaneBurials === 0
      && roots.some(r => r.pairLaneBurials > 0),
    loneExposedBurials: winner.root.loneExposedBurials,
    loneExposedBurialAvoided: winner.root.loneExposedBurials === 0
      && roots.some(r => r.loneExposedBurials > 0),
  };
}

const UNSUPPORTED_HIGH_MIN_TOP = DEADLINE - WARNING_MARGIN * 2;
const SUPPORT_GAP = TYPE_RADII[1] + 0.015;
const IMPOSSIBLE_HIGH_OVERLAP_MARGIN = 0.04;

/**
 * Ignore a low-certainty member of a detached high pair only when it contains
 * positive evidence that it cannot be a settled board state. In particular,
 * a same-type pair that penetrates substantially while one member is below
 * the normal certainty threshold is consistent with a duplicated cursor/
 * transient detector observation. Mere lack of an observed support chain is
 * not enough: a single isolated high piece stays risk-bearing. Impossible
 * overlap proves that the pair is inconsistent, not that both pieces are
 * ghosts, so the certain member must remain in geometry and risk evaluation.
 *
 * A fully detached low-certainty circle above the deadline is separate
 * positive evidence: a settled piece always touches the floor, garbage, or
 * another piece, and the 2026-11-27 battle logs show such detached circles
 * (type 13 at y=4.11, type 2 at y=4.59). Keeping one as board geometry made
 * every candidate look fatal and flipped one drop from a clear lane to a
 * self-declared fatal one. Contact is required to disqualify the exception, so
 * a real high stack piece (for example a built USSR resting on the pile) stays
 * risk-bearing.
 */
function filterUnsupportedHighObservations(pieces, columns = []) {
  const supported = new Set();
  const supportedBySurface = p => {
    const bottom = p.y - p.r;
    if (bottom <= FLOOR + SUPPORT_GAP) return true;
    for (const c of columns) {
      if (![c?.left, c?.right, c?.top].every(Number.isFinite) || c.left > c.right) continue;
      if (p.x + p.r < c.left - SUPPORT_GAP || p.x - p.r > c.right + SUPPORT_GAP) continue;
      if (Math.abs(bottom - c.top) <= SUPPORT_GAP) return true;
    }
    return false;
  };

  for (let i = 0; i < pieces.length; i++) {
    if (supportedBySurface(pieces[i])) supported.add(i);
  }
  let changed = true;
  while (changed) {
    changed = false;
    for (let i = 0; i < pieces.length; i++) {
      if (supported.has(i)) continue;
      const p = pieces[i];
      for (const j of supported) {
        const q = pieces[j];
        if (q.y > p.y + SUPPORT_GAP) continue;
        if (Math.hypot(p.x - q.x, p.y - q.y) <= p.r + q.r + SUPPORT_GAP) {
          supported.add(i);
          changed = true;
          break;
        }
      }
    }
  }

  const ignored = new Set();
  const touchesAnything = index => {
    const p = pieces[index];
    for (let j = 0; j < pieces.length; j++) {
      if (j === index) continue;
      const q = pieces[j];
      if (Math.hypot(p.x - q.x, p.y - q.y) <= p.r + q.r + SUPPORT_GAP) return true;
    }
    return false;
  };
  for (let i = 0; i < pieces.length; i++) {
    const p = pieces[i];
    if (certainty(p) >= 0.6 || p.y <= DEADLINE) continue;
    if (touchesAnything(i)) continue;
    ignored.add(i);
  }

  const unsupportedHigh = [];
  for (let i = 0; i < pieces.length; i++) {
    if (ignored.has(i)) continue;
    if (pieces[i].y + pieces[i].r >= UNSUPPORTED_HIGH_MIN_TOP && !supported.has(i)) {
      unsupportedHigh.push(i);
    }
  }
  if (supported.size === 0 || unsupportedHigh.length < 2 || unsupportedHigh.length > 3) {
    return ignored.size === 0 ? pieces : pieces.filter((_p, i) => !ignored.has(i));
  }

  for (let a = 0; a < unsupportedHigh.length; a++) {
    const i = unsupportedHigh[a];
    const p = pieces[i];
    for (let b = a + 1; b < unsupportedHigh.length; b++) {
      const j = unsupportedHigh[b];
      const q = pieces[j];
      if (p.type <= 0 || p.type !== q.type) continue;
      const penetration = p.r + q.r - Math.hypot(p.x - q.x, p.y - q.y);
      if (penetration < IMPOSSIBLE_HIGH_OVERLAP_MARGIN) continue;
      const lowConfidence = Math.min(certainty(p), certainty(q));
      const highConfidence = Math.max(certainty(p), certainty(q));
      if (!(lowConfidence < 0.6 && highConfidence >= 0.6)) continue;
      ignored.add(certainty(p) < 0.6 ? i : j);
    }
  }
  if (ignored.size === 0) return pieces;
  return pieces.filter((_p, i) => !ignored.has(i));
}

function reserveValue(piece, board) {
  if (!piece || piece.type <= 0 || piece.type >= 15) return 0;
  const exposed = exposedPieces(board).filter(p => p.type === piece.type && typeCertainty(p) >= 0.6);
  if (exposed.length === 0) return piece.type * 0.4;
  const best = Math.min(...exposed.map(p => Math.abs(p.x)));
  return 8 + piece.type * 1.7 - best * 0.4;
}

export function decide(boardState) {
  if (!boardState || !Array.isArray(boardState.pieces) || boardState.pieces.length > 256) {
    throw new TypeError('Unusable Soren91 board observation');
  }
  const observedPieces = boardState.pieces.map(p => normalizePiece(p, true));
  const current = normalizePiece(boardState.next);
  if (certainty(current) < 0.5) throw new TypeError('Uncertain Soren91 current piece');

  const garbage = {
    ratio: Number.isFinite(boardState.garbage?.ratio) ? boardState.garbage.ratio : 0,
    gauge: Number.isFinite(boardState.garbage?.gauge) ? boardState.garbage.gauge : 0,
    columns: Array.isArray(boardState.garbage?.columns) ? boardState.garbage.columns.slice(0, 64) : [],
  };
  const pieces = filterUnsupportedHighObservations(observedPieces, garbage.columns);
  const ignoredUnsupportedHigh = observedPieces.length - pieces.length;

  const normal = search(pieces, current, knownQueue(boardState.nextPieces, 1), garbage);
  let chosen = normal;
  let hold = false;

  if (boardState.canHold) {
    const emptyHold = boardState.hold == null && boardState.holdKnownEmpty === true;
    const alternative = boardState.hold || (emptyHold ? boardState.nextPieces?.[1] : null);
    if (alternative && TYPE_RADII[alternative.type] && certainty(alternative) >= 0.6) {
      const held = normalizePiece(alternative);
      const result = search(
        pieces,
        held,
        knownQueue(boardState.nextPieces, boardState.hold ? 1 : 2),
        garbage,
      );
      // HOLD changes ordering, and the current piece becomes useful reserve
      // material. Keep a meaningful hysteresis so tiny heuristic noise does not
      // burn HOLD, while allowing it to escape a worse future risk tier.
      const holdValue = result.value + reserveValue(current, pieces);
      // An occupied HOLD slot is reserve material on both sides of the swap:
      // keeping it in place must count the same as replacing it with current.
      const normalValue = normal.value + (boardState.hold ? reserveValue(held, pieces) : 0);
      const betterRisk = result.pathRisk < normal.pathRisk
        || (normal.pathRisk > 0 && result.pathRisk === normal.pathRisk
          && result.minClearance > normal.minClearance + 0.18);
      const betterPlan = result.pathRisk === normal.pathRisk && holdValue > normalValue + 14
        && (result.pathRisk !== 2 || result.minClearance >= normal.minClearance);
      if (held.type !== current.type && (betterRisk || betterPlan)) {
        chosen = { ...result, value: holdValue };
        hold = true;
      }
    }
  }

  return {
    x: chosen.x,
    hold,
    reason: `${hold ? 'HOLD: ' : ''}${chosen.merges ? 'reachable-merge' : 'structured-stack'}; risk=${chosen.risk}; pathRisk=${chosen.pathRisk}; clearance=${chosen.clearance.toFixed(2)}; depth=${chosen.depth}`,
    diagnostics: {
      version: 'beam-v2',
      risk: chosen.risk,
      pathRisk: chosen.pathRisk,
      clearance: chosen.clearance,
      minFutureClearance: chosen.minClearance,
      landingY: chosen.landingY,
      merges: chosen.merges,
      heuristicValue: chosen.value,
      searchDepth: chosen.depth,
      expandedNodes: chosen.expandedNodes,
      pairPotential: chosen.structure.pairPotential,
      roughness: chosen.structure.roughness,
      pocketPenalty: chosen.structure.pocketPenalty,
      knownMergeReservations: chosen.reservationActive ? 1 : 0,
      preservedReservations: chosen.reservationActive && chosen.reservationFulfilled ? 1 : 0,
      lostReservations: chosen.reservationActive && !chosen.reservationFulfilled ? 1 : 0,
      reservationStatus: chosen.reservationStatus,
      reservationDepth: chosen.reservationDepth ?? 0,
      reservationType: chosen.reservationType ?? null,
      reservationBeforeMergeValue: chosen.reservationBeforeMergeValue ?? 0,
      pairLaneBurials: chosen.pairLaneBurials ?? 0,
      pairLaneBurialAvoided: Boolean(chosen.pairLaneBurialAvoided),
      loneExposedBurials: chosen.loneExposedBurials ?? 0,
      loneExposedBurialAvoided: Boolean(chosen.loneExposedBurialAvoided),
      ignoredUnsupportedHigh,
    },
  };
}
