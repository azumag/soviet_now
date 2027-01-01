#!/usr/bin/env node
/**
 * summarize_game_history.mjs — read-only summary of recorded Soren91 games.
 *
 * The daily improvement loop needs the same numbers every time (turns, ranks,
 * fallback drops, detector reasons). This tool prints them from the JSONL
 * history and the per-game summaries without touching the runtime.
 *
 * Usage:
 *   node summarize_game_history.mjs [--dir game_history] [--summaries tmp/summaries] [--json]
 *
 * Every field is derived from recorded rows only. Missing observations are
 * reported as null/0, never inferred.
 */
import { existsSync, readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

const integer = value => Number.isSafeInteger(value) && value >= 0;
const round = value => Math.round(value * 1000) / 1000;
const HOLD_ACTION_KEYS = ['strategy', 'recognitionHoldSwaps', 'recognitionFallbackDrops', 'boardMovingEscapes'];

function zeroHoldActions() {
  return Object.fromEntries(HOLD_ACTION_KEYS.map(key => [key, 0]));
}

function normalizeHoldActions(value) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null;
  const normalized = zeroHoldActions();
  for (const key of HOLD_ACTION_KEYS) {
    if (integer(value[key])) normalized[key] = value[key];
  }
  return normalized;
}

function reasonCategory(decision) {
  const reason = String(decision?.reason ?? '');
  if (!reason) return 'unknown';
  const head = reason.split(';')[0].replace(/^HOLD:\s*/, '').trim();
  return head || 'unknown';
}

function escapeKind(category) {
  if (category === 'recognition-hold-fallback') return 'recognition';
  if (category === 'board-moving-escape' || category.startsWith('board-moving-escape:')) return 'board-moving';
  return null;
}

function percentile(sorted, value) {
  if (!sorted.length) return null;
  return sorted[Math.ceil(sorted.length * value) - 1];
}

function pearson(a, b) {
  if (a.length !== b.length || a.length < 3) return null;
  const meanA = a.reduce((sum, value) => sum + value, 0) / a.length;
  const meanB = b.reduce((sum, value) => sum + value, 0) / b.length;
  let cov = 0;
  let spreadA = 0;
  let spreadB = 0;
  for (let i = 0; i < a.length; i++) {
    cov += (a[i] - meanA) * (b[i] - meanB);
    spreadA += (a[i] - meanA) ** 2;
    spreadB += (b[i] - meanB) ** 2;
  }
  return spreadA > 0 && spreadB > 0 ? round(cov / Math.sqrt(spreadA * spreadB)) : null;
}

/** Drop-to-drop cadence from recorded timestamps (ms). */
function cadence(rows) {
  const times = rows
    .map(row => Date.parse(row?.timestamp))
    .filter(value => Number.isFinite(value));
  const gaps = [];
  for (let i = 1; i < times.length; i++) {
    const gap = times[i] - times[i - 1];
    if (Number.isFinite(gap) && gap >= 0) gaps.push(gap);
  }
  const sorted = [...gaps].sort((a, b) => a - b);
  return {
    medianMs: sorted.length ? round(percentile(sorted, 0.5)) : null,
    p95Ms: sorted.length ? round(percentile(sorted, 0.95)) : null,
    maxMs: sorted.length ? round(sorted.at(-1)) : null,
  };
}

/** Recorded timestamp range from history rows. Missing/invalid values stay absent. */
function timestampRange(rows) {
  let firstMs = null;
  let lastMs = null;
  for (const row of rows) {
    const ms = Date.parse(row?.timestamp);
    if (!Number.isFinite(ms)) continue;
    if (firstMs === null || ms < firstMs) firstMs = ms;
    if (lastMs === null || ms > lastMs) lastMs = ms;
  }
  return {
    firstTimestamp: firstMs === null ? null : new Date(firstMs).toISOString(),
    lastTimestamp: lastMs === null ? null : new Date(lastMs).toISOString(),
  };
}

/** Summarize one game's parsed JSONL rows plus its optional summary record. */
export function summarizeGame(rows, summary = null) {
  const reasons = {};
  const detections = {};
  const detectionStats = {};
  const typeEvidence = {};
  const typeEvidenceStats = {};
  const states = {};
  let moves = 0;
  let escapes = 0;
  let recognitionEscapes = 0;
  let boardMovingEscapes = 0;
  let terminalEscapes = 0;
  let risk2 = 0;
  let holds = 0;
  let canHoldFalseRows = 0;
  let lossOverlayFrames = 0;
  let maxType = 0;
  let finalTop = -5;
  for (const row of rows) {
    const state = row?.state ?? {};
    const decision = row?.decision ?? {};
    const name = state.state ?? 'unknown';
    states[name] = (states[name] ?? 0) + 1;
    if (state.lossOverlay === true) lossOverlayFrames += 1;
    // HOLD itself returns to observation before history write; the following
    // canHold=false drop row is the persisted proxy for one completed HOLD use.
    if (state.canHold === false) canHoldFalseRows += 1;
    let detection = null;
    if (typeof state.currentDetection === 'string') {
      detections[state.currentDetection] = (detections[state.currentDetection] ?? 0) + 1;
      detection = detectionStats[state.currentDetection] ??= {
        rows: 0, moves: 0, escapes: 0, terminalEscapes: 0, risk2: 0, holds: 0,
      };
      detection.rows += 1;
    }
    for (const piece of Array.isArray(state.pieces) ? state.pieces : []) {
      if (Number.isInteger(piece?.type) && piece.type > maxType) maxType = piece.type;
      const top = Number(piece?.y) + Number(piece?.r);
      if (Number.isFinite(top) && top > finalTop) finalTop = top;
      const evidence = typeof piece?.typeEvidence === 'string' ? piece.typeEvidence : 'missing';
      typeEvidence[evidence] = (typeEvidence[evidence] ?? 0) + 1;
      const evidenceStats = typeEvidenceStats[evidence] ??= {
        pieces: 0, lowTypeConfidence: 0, missingTypeConfidence: 0,
      };
      evidenceStats.pieces += 1;
      if (Number.isFinite(piece?.typeConfidence)) {
        if (piece.typeConfidence < 0.6) evidenceStats.lowTypeConfidence += 1;
      } else {
        evidenceStats.missingTypeConfidence += 1;
      }
    }
    const category = reasonCategory(decision);
    reasons[category] = (reasons[category] ?? 0) + 1;
    const escapeType = escapeKind(category);
    const escape = escapeType !== null;
    const move = !escape && Number.isFinite(decision.x);
    if (escape) {
      escapes += 1;
      if (escapeType === 'recognition') recognitionEscapes += 1;
      if (escapeType === 'board-moving') boardMovingEscapes += 1;
      if (state.lossOverlay === true) terminalEscapes += 1;
    } else if (move) {
      moves += 1;
    }
    const risky = decision.diagnostics?.risk === 2;
    const held = decision.hold === true;
    if (risky) risk2 += 1;
    if (held) holds += 1;
    if (detection) {
      if (escape) {
        detection.escapes += 1;
        if (state.lossOverlay === true) detection.terminalEscapes += 1;
      } else if (move) {
        detection.moves += 1;
      }
      if (risky) detection.risk2 += 1;
      if (held) detection.holds += 1;
    }
  }
  const holdActions = normalizeHoldActions(summary?.holdActions);
  return {
    game: Number.isSafeInteger(summary?.gameNumber) ? summary.gameNumber : null,
    turns: rows.length,
    moves,
    escapes,
    recognitionEscapes,
    boardMovingEscapes,
    terminalEscapes,
    risk2,
    holds,
    holdActions,
    canHoldFalseRows,
    holdProxyRate: rows.length > 0 ? round(canHoldFalseRows / rows.length) : 0,
    lossOverlayFrames,
    maxType,
    finalTop: round(finalTop),
    states,
    reasons,
    detections,
    detectionStats,
    typeEvidence,
    typeEvidenceStats,
    rank: Number.isSafeInteger(summary?.rank) ? summary.rank : null,
    summaryTurns: Number.isSafeInteger(summary?.turns) ? summary.turns : null,
    ...cadence(rows),
    ...timestampRange(rows),
  };
}

function mergeTypeEvidenceStats(target, source) {
  for (const [name, stats] of Object.entries(source ?? {})) {
    const bucket = target[name] ??= {
      pieces: 0, lowTypeConfidence: 0, missingTypeConfidence: 0,
    };
    for (const key of ['pieces', 'lowTypeConfidence', 'missingTypeConfidence']) {
      bucket[key] += integer(stats?.[key]) ? stats[key] : 0;
    }
  }
  return target;
}

function mergeDetectionStats(target, source) {
  for (const [name, stats] of Object.entries(source ?? {})) {
    const bucket = target[name] ??= {
      rows: 0, moves: 0, escapes: 0, terminalEscapes: 0, risk2: 0, holds: 0,
    };
    for (const key of ['rows', 'moves', 'escapes', 'terminalEscapes', 'risk2', 'holds']) {
      bucket[key] += integer(stats?.[key]) ? stats[key] : 0;
    }
  }
  return target;
}

function emptyCoverage() {
  return { games: 0, timestampedGames: 0, firstTimestamp: null, lastTimestamp: null };
}

/** Aggregate recorded timestamp coverage without filling gaps from file metadata. */
function coverageFor(games) {
  const coverage = emptyCoverage();
  coverage.games = games.length;
  let firstMs = null;
  let lastMs = null;
  for (const game of games) {
    const first = Date.parse(game?.firstTimestamp);
    const last = Date.parse(game?.lastTimestamp);
    let timestamped = false;
    if (Number.isFinite(first)) {
      if (firstMs === null || first < firstMs) firstMs = first;
      timestamped = true;
    }
    if (Number.isFinite(last)) {
      if (lastMs === null || last > lastMs) lastMs = last;
      timestamped = true;
    }
    if (timestamped) coverage.timestampedGames += 1;
  }
  coverage.firstTimestamp = firstMs === null ? null : new Date(firstMs).toISOString();
  coverage.lastTimestamp = lastMs === null ? null : new Date(lastMs).toISOString();
  return coverage;
}

/** Aggregate per-game summaries. Ranks come only from recorded summaries. */
export function summarizeGames(games) {
  const ranks = games.map(game => game.rank).filter(Number.isSafeInteger).sort((a, b) => a - b);
  const totals = games.reduce((acc, game) => {
    for (const key of ['turns', 'moves', 'escapes', 'recognitionEscapes', 'boardMovingEscapes', 'terminalEscapes', 'risk2', 'holds', 'canHoldFalseRows', 'lossOverlayFrames']) {
      acc[key] += game[key];
    }
    return acc;
  }, { turns: 0, moves: 0, escapes: 0, recognitionEscapes: 0, boardMovingEscapes: 0, terminalEscapes: 0, risk2: 0, holds: 0, canHoldFalseRows: 0, lossOverlayFrames: 0 });
  const holdActions = games.reduce((acc, game) => {
    for (const key of HOLD_ACTION_KEYS) {
      const value = game.holdActions?.[key];
      acc[key] += integer(value) ? value : 0;
    }
    return acc;
  }, zeroHoldActions());
  const detectionStats = games.reduce((acc, game) => mergeDetectionStats(acc, game.detectionStats), {});
  const typeEvidenceStats = games.reduce((acc, game) => mergeTypeEvidenceStats(acc, game.typeEvidenceStats), {});
  const typeEvidence = games.reduce((acc, game) => {
    for (const [name, count] of Object.entries(game.typeEvidence ?? {})) {
      if (integer(count)) acc[name] = (acc[name] ?? 0) + count;
    }
    return acc;
  }, {});
  const decisionReasons = games.reduce((acc, game) => {
    for (const [name, count] of Object.entries(game.reasons ?? {})) {
      if (integer(count)) acc[name] = (acc[name] ?? 0) + count;
    }
    return acc;
  }, {});
  const detections = games.reduce((acc, game) => {
    for (const [name, count] of Object.entries(game.detections ?? {})) {
      if (integer(count)) acc[name] = (acc[name] ?? 0) + count;
    }
    return acc;
  }, {});
  const decisions = totals.moves + totals.escapes;
  const mergeDecisions = decisionReasons['reachable-merge'] ?? 0;
  const ranked = games.filter(game => Number.isSafeInteger(game.rank));
  return {
    games: games.length,
    ranks,
    rankP50: percentile(ranks, 0.5),
    historyCoverage: {
      completed: coverageFor(games),
      abandoned: emptyCoverage(),
    },
    totals,
    holdActions,
    detections,
    detectionStats,
    typeEvidence,
    typeEvidenceStats,
    decisionReasons,
    mergeDecisions,
    mergeRate: decisions > 0 ? round(mergeDecisions / decisions) : 0,
    escapeRate: decisions > 0 ? round(totals.escapes / decisions) : 0,
    holdProxyRate: totals.turns > 0 ? round(totals.canHoldFalseRows / totals.turns) : 0,
    // Negative means more drops produced a better (lower) rank. Recorded as a
    // signal only: the sample is small and opponents differ per round.
    turnsRankCorrelation: pearson(ranked.map(game => game.turns), ranked.map(game => game.rank)),
    medianDropIntervalMs: (() => {
      const intervals = games.map(game => game.medianMs).filter(Number.isFinite).sort((a, b) => a - b);
      return intervals.length ? round(percentile(intervals, 0.5)) : null;
    })(),
    perGame: games,
  };
}

function readJsonLines(path) {
  const rows = [];
  for (const line of readFileSync(path, 'utf8').split('\n')) {
    if (!line.trim()) continue;
    try {
      rows.push(JSON.parse(line));
    } catch {
      // A truncated tail (process exit mid-write) must not hide the rest.
    }
  }
  return rows;
}

function readSummary(directory, gameNumber) {
  if (!directory) return null;
  const path = join(directory, `game_${String(gameNumber).padStart(4, '0')}.json`);
  if (!existsSync(path)) return null;
  try {
    return JSON.parse(readFileSync(path, 'utf8'));
  } catch {
    return null;
  }
}

/** Read every `game_*.jsonl` in a directory and summarize it. */
export function summarizeDirectory(directory, { summariesDirectory = null } = {}) {
  const names = readdirSync(directory).sort();
  const files = names.filter(name => /^game_\d{4}\.jsonl$/.test(name));
  const games = files.map(name => {
    const number = Number(name.match(/(\d{4})\.jsonl$/)[1]);
    const summary = readSummary(summariesDirectory, number);
    // The file name is the authoritative game number; the summary only adds
    // rank/turn metadata (and may be absent).
    return summarizeGame(readJsonLines(join(directory, name)),
      summary ? { ...summary, gameNumber: number } : { gameNumber: number });
  });
  const abandonedGames = names
    .filter(name => /^abandoned_.*\.jsonl$/.test(name))
    .map(name => ({
      ...summarizeGame(readJsonLines(join(directory, name))),
      game: null,
      rank: null,
      abandoned: true,
      file: name,
    }));
  const aggregate = summarizeGames(games);
  return {
    ...aggregate,
    historyCoverage: {
      ...aggregate.historyCoverage,
      abandoned: coverageFor(abandonedGames),
    },
    abandonedGames,
  };
}

function sortedEntries(object) {
  return Object.entries(object ?? {}).sort(([left], [right]) => left.localeCompare(right));
}

function formatCountMap(object) {
  const entries = sortedEntries(object);
  return entries.length ? entries.map(([name, count]) => `${name}:${count}`).join(',') : 'none';
}

function formatCoverage(coverage) {
  const games = integer(coverage?.games) ? coverage.games : 0;
  const timestampedGames = integer(coverage?.timestampedGames) ? coverage.timestampedGames : 0;
  if (!coverage?.firstTimestamp || !coverage?.lastTimestamp) {
    return `none games=${games} timestamped=${timestampedGames}`;
  }
  return `${coverage.firstTimestamp}..${coverage.lastTimestamp} games=${games} timestamped=${timestampedGames}`;
}

function formatTable(result) {
  const lines = [];
  const header = ['game', 'rank', 'turns', 'moves', 'escapes', 'terminal', 'risk2', 'holds', 'canHoldFalse', 'maxType', 'cadenceMs'];
  lines.push(header.join('\t'));
  for (const game of result.perGame) {
    lines.push([
      game.game ?? '?', game.rank ?? '?', game.turns, game.moves, game.escapes,
      game.terminalEscapes, game.risk2, game.holds, game.canHoldFalseRows, game.maxType, game.medianMs ?? '?',
    ].join('\t'));
  }
  if (result.abandonedGames.length) {
    lines.push('abandoned:');
    for (const game of result.abandonedGames) {
      lines.push(`  ${game.file} turns=${game.turns} escapes=${game.escapes}`);
    }
  }
  const t = result.totals;
  lines.push('');
  lines.push(`coverage_completed=${formatCoverage(result.historyCoverage?.completed)}`);
  lines.push(`coverage_abandoned=${formatCoverage(result.historyCoverage?.abandoned)}`);
  lines.push(`games=${result.games} abandoned=${result.abandonedGames.length} rank_p50=${result.rankP50 ?? 'n/a'} turns=${t.turns} `
    + `moves=${t.moves} escapes=${t.escapes} terminal=${t.terminalEscapes} `
    + `recognition_escapes=${t.recognitionEscapes} board_moving_escapes=${t.boardMovingEscapes} `
    + `escape_rate=${result.escapeRate} risk2=${t.risk2} holds=${t.holds} `
    + `strategy_holds=${result.holdActions.strategy} hold_swaps=${result.holdActions.recognitionHoldSwaps} hold_fallback=${result.holdActions.recognitionFallbackDrops} `
    + `can_hold_false_rows=${t.canHoldFalseRows} hold_proxy_rate=${result.holdProxyRate} `
    + `median_interval_ms=${result.medianDropIntervalMs ?? 'n/a'} `
    + `turns_rank_corr=${result.turnsRankCorrelation ?? 'n/a'} `
    + `merge_decisions=${result.mergeDecisions} merge_rate=${result.mergeRate}`);
  lines.push(`detections=${formatCountMap(result.detections)}`);
  lines.push(`type_evidence=${formatCountMap(result.typeEvidence)}`);
  const evidenceEntries = sortedEntries(result.typeEvidenceStats);
  if (!evidenceEntries.length) {
    lines.push('type_evidence_breakdown=none');
  } else {
    lines.push('type_evidence_breakdown:');
    for (const [name, stats] of evidenceEntries) {
      lines.push(`  ${name} pieces=${stats.pieces} low_type_confidence=${stats.lowTypeConfidence} `
        + `missing_type_confidence=${stats.missingTypeConfidence}`);
    }
  }
  const detectionEntries = sortedEntries(result.detectionStats);
  if (!detectionEntries.length) {
    lines.push('detection_breakdown=none');
  } else {
    lines.push('detection_breakdown:');
    for (const [name, stats] of detectionEntries) {
      lines.push(`  ${name} rows=${stats.rows} moves=${stats.moves} escapes=${stats.escapes} `
        + `terminal=${stats.terminalEscapes} risk2=${stats.risk2} holds=${stats.holds}`);
    }
  }
  return lines.join('\n');
}

function main(argv) {
  const options = { dir: 'game_history', summaries: 'tmp/summaries', json: false };
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (arg === '--json') options.json = true;
    else if (arg === '--dir') options.dir = argv[++i];
    else if (arg === '--summaries') options.summaries = argv[++i];
    else if (arg === '--help' || arg === '-h') {
      console.log('usage: node summarize_game_history.mjs [--dir DIR] [--summaries DIR] [--json]');
      return 0;
    } else {
      console.error(`unknown argument: ${arg}`);
      return 2;
    }
  }
  if (!existsSync(options.dir)) {
    console.error(`history directory not found: ${options.dir}`);
    return 2;
  }
  const result = summarizeDirectory(options.dir, { summariesDirectory: options.summaries });
  console.log(options.json ? JSON.stringify(result, null, 2) : formatTable(result));
  return 0;
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  process.exitCode = main(process.argv.slice(2));
}
