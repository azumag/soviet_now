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

function reasonCategory(decision) {
  const reason = String(decision?.reason ?? '');
  if (!reason) return 'unknown';
  const head = reason.split(';')[0].replace(/^HOLD:\s*/, '').trim();
  return head || 'unknown';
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

/** Summarize one game's parsed JSONL rows plus its optional summary record. */
export function summarizeGame(rows, summary = null) {
  const reasons = {};
  const detections = {};
  const states = {};
  let moves = 0;
  let escapes = 0;
  let terminalEscapes = 0;
  let risk2 = 0;
  let holds = 0;
  let lossOverlayFrames = 0;
  let maxType = 0;
  let finalTop = -5;
  for (const row of rows) {
    const state = row?.state ?? {};
    const decision = row?.decision ?? {};
    const name = state.state ?? 'unknown';
    states[name] = (states[name] ?? 0) + 1;
    if (state.lossOverlay === true) lossOverlayFrames += 1;
    if (typeof state.currentDetection === 'string') {
      detections[state.currentDetection] = (detections[state.currentDetection] ?? 0) + 1;
    }
    for (const piece of Array.isArray(state.pieces) ? state.pieces : []) {
      if (Number.isInteger(piece?.type) && piece.type > maxType) maxType = piece.type;
      const top = Number(piece?.y) + Number(piece?.r);
      if (Number.isFinite(top) && top > finalTop) finalTop = top;
    }
    const category = reasonCategory(decision);
    reasons[category] = (reasons[category] ?? 0) + 1;
    if (category === 'recognition-hold-fallback') {
      escapes += 1;
      if (state.lossOverlay === true) terminalEscapes += 1;
    } else if (Number.isFinite(decision.x)) {
      moves += 1;
    }
    if (decision.diagnostics?.risk === 2) risk2 += 1;
    if (decision.hold === true) holds += 1;
  }
  return {
    game: Number.isSafeInteger(summary?.gameNumber) ? summary.gameNumber : null,
    turns: rows.length,
    moves,
    escapes,
    terminalEscapes,
    risk2,
    holds,
    lossOverlayFrames,
    maxType,
    finalTop: round(finalTop),
    states,
    reasons,
    detections,
    rank: Number.isSafeInteger(summary?.rank) ? summary.rank : null,
    summaryTurns: Number.isSafeInteger(summary?.turns) ? summary.turns : null,
    ...cadence(rows),
  };
}

/** Aggregate per-game summaries. Ranks come only from recorded summaries. */
export function summarizeGames(games) {
  const ranks = games.map(game => game.rank).filter(Number.isSafeInteger).sort((a, b) => a - b);
  const totals = games.reduce((acc, game) => {
    for (const key of ['turns', 'moves', 'escapes', 'terminalEscapes', 'risk2', 'holds', 'lossOverlayFrames']) {
      acc[key] += game[key];
    }
    return acc;
  }, { turns: 0, moves: 0, escapes: 0, terminalEscapes: 0, risk2: 0, holds: 0, lossOverlayFrames: 0 });
  const decisions = totals.moves + totals.escapes;
  const ranked = games.filter(game => Number.isSafeInteger(game.rank));
  return {
    games: games.length,
    ranks,
    rankP50: percentile(ranks, 0.5),
    totals,
    escapeRate: decisions > 0 ? round(totals.escapes / decisions) : 0,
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
  const files = readdirSync(directory)
    .filter(name => /^game_\d{4}\.jsonl$/.test(name))
    .sort();
  const games = files.map(name => {
    const number = Number(name.match(/(\d{4})\.jsonl$/)[1]);
    const summary = readSummary(summariesDirectory, number);
    // The file name is the authoritative game number; the summary only adds
    // rank/turn metadata (and may be absent).
    return summarizeGame(readJsonLines(join(directory, name)),
      summary ? { ...summary, gameNumber: number } : { gameNumber: number });
  });
  return summarizeGames(games);
}

function formatTable(result) {
  const lines = [];
  const header = ['game', 'rank', 'turns', 'moves', 'escapes', 'terminal', 'risk2', 'holds', 'maxType', 'cadenceMs'];
  lines.push(header.join('\t'));
  for (const game of result.perGame) {
    lines.push([
      game.game ?? '?', game.rank ?? '?', game.turns, game.moves, game.escapes,
      game.terminalEscapes, game.risk2, game.holds, game.maxType, game.medianMs ?? '?',
    ].join('\t'));
  }
  const t = result.totals;
  lines.push('');
  lines.push(`games=${result.games} rank_p50=${result.rankP50 ?? 'n/a'} turns=${t.turns} `
    + `moves=${t.moves} escapes=${t.escapes} terminal=${t.terminalEscapes} `
    + `escape_rate=${result.escapeRate} risk2=${t.risk2} holds=${t.holds} `
    + `median_interval_ms=${result.medianDropIntervalMs ?? 'n/a'} `
    + `turns_rank_corr=${result.turnsRankCorrelation ?? 'n/a'}`);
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
