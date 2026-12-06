import test from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, mkdirSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { summarizeDirectory, summarizeGame, summarizeGames } from '../soren91/summarize_game_history.mjs';

const summarizerPath = fileURLToPath(new URL('../soren91/summarize_game_history.mjs', import.meta.url));

const row = (turn, state, decision) => JSON.stringify({ turn, state, decision });

function withHistory(fn) {
  const root = mkdtempSync(join(tmpdir(), 'soren91-history-report-'));
  const history = join(root, 'history');
  const summaries = join(root, 'summaries');
  mkdirSync(history);
  mkdirSync(summaries);
  try {
    return fn({ root, history, summaries });
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
}

test('a game summary separates moves, fallback drops and terminal drops', () => {
  const rows = [
    { turn: 0, state: { state: 'MOVE', currentDetection: 'detected-current', pieces: [{ type: 3, y: -2, r: 0.3 }] },
      decision: { x: -1, reason: 'reachable-merge; risk=0; depth=2', diagnostics: { risk: 0 } } },
    { turn: 1, state: { state: 'MOVE', currentDetection: 'detected-current', pieces: [{ type: 4, y: -1, r: 0.4 }] },
      decision: { x: 2, hold: true, reason: 'HOLD: structured-stack; risk=1; depth=1', diagnostics: { risk: 1 } } },
    { turn: 2, state: { state: 'DROP', lossOverlay: true, currentDetection: 'clipped-current', pieces: [] },
      decision: { x: 0, reason: 'recognition-hold-fallback', hold: false } },
  ];
  const game = summarizeGame(rows, { gameNumber: 1, rank: 42, turns: 3 });
  assert.equal(game.game, 1);
  assert.equal(game.rank, 42);
  assert.equal(game.turns, 3);
  assert.equal(game.moves, 2);
  assert.equal(game.escapes, 1);
  assert.equal(game.terminalEscapes, 1);
  assert.equal(game.holds, 1);
  assert.equal(game.risk2, 0);
  assert.equal(game.lossOverlayFrames, 1);
  assert.equal(game.maxType, 4);
  assert.equal(game.finalTop, -0.6);
  assert.deepEqual(game.reasons, {
    'reachable-merge': 1, 'structured-stack': 1, 'recognition-hold-fallback': 1,
  });
  assert.deepEqual(game.detections, { 'detected-current': 2, 'clipped-current': 1 });
  assert.deepEqual(game.detectionStats, {
    'detected-current': { rows: 2, moves: 2, escapes: 0, terminalEscapes: 0, risk2: 0, holds: 1 },
    'clipped-current': { rows: 1, moves: 0, escapes: 1, terminalEscapes: 1, risk2: 0, holds: 0 },
  });
  assert.deepEqual(game.states, { MOVE: 2, DROP: 1 });
});

test('a missing or malformed summary never invents a rank', () => {
  const rows = [{ turn: 0, state: { state: 'MOVE', pieces: [] }, decision: { x: 0, reason: 'structured-stack; risk=0' } }];
  assert.equal(summarizeGame(rows).rank, null);
  assert.equal(summarizeGame(rows, { rank: 'x' }).rank, null);
  assert.equal(summarizeGame([]).turns, 0);
  assert.equal(summarizeGame([]).finalTop, -5);
});

test('directory aggregation joins summaries by game number and ignores truncated tails', () => withHistory(({ history, summaries }) => {
  writeFileSync(join(history, 'game_0001.jsonl'), [
    row(0, { state: 'MOVE', currentDetection: 'detected-current', pieces: [] },
      { x: 0, reason: 'structured-stack; risk=0', diagnostics: { risk: 0 } }),
    row(1, { state: 'MOVE', pieces: [] },
      { x: 1, reason: 'structured-stack; risk=2', diagnostics: { risk: 2 } }),
    row(2, { state: 'DROP', lossOverlay: true, pieces: [] },
      { x: 0, reason: 'recognition-hold-fallback' }),
    '{"turn":3,"state":{"state":"MOV',
  ].join('\n'));
  writeFileSync(join(history, 'game_0002.jsonl'), [
    row(0, { state: 'MOVE', pieces: [] }, { x: 0, reason: 'structured-stack; risk=0', diagnostics: { risk: 0 } }),
  ].join('\n'));
  writeFileSync(join(history, 'notes.txt'), 'ignored');
  writeFileSync(join(summaries, 'game_0001.json'), JSON.stringify({ gameNumber: 1, rank: 7, turns: 3 }));

  const result = summarizeDirectory(history, { summariesDirectory: summaries });
  assert.equal(result.games, 2);
  assert.deepEqual(result.ranks, [7]);
  assert.equal(result.rankP50, 7);
  assert.deepEqual(result.perGame.map(game => game.game), [1, 2]);
  assert.equal(result.perGame[0].turns, 3);
  assert.equal(result.perGame[0].moves, 2);
  assert.equal(result.perGame[0].escapes, 1);
  assert.equal(result.perGame[0].terminalEscapes, 1);
  assert.equal(result.perGame[0].risk2, 1);
  assert.equal(result.perGame[1].rank, null);
  assert.deepEqual(result.totals, {
    turns: 4, moves: 3, escapes: 1, terminalEscapes: 1, risk2: 1, holds: 0, lossOverlayFrames: 1,
  });
  assert.equal(result.escapeRate, 0.25);
  assert.deepEqual(result.detections, { 'detected-current': 1 });
  assert.deepEqual(result.detectionStats, {
    'detected-current': { rows: 1, moves: 1, escapes: 0, terminalEscapes: 0, risk2: 0, holds: 0 },
  });
}));

test('table output includes detection totals and their decision breakdown', () => withHistory(({ history, summaries }) => {
  writeFileSync(join(history, 'game_0001.jsonl'), [
    row(0, { state: 'MOVE', currentDetection: 'detected-current', pieces: [] },
      { x: 0, reason: 'structured-stack; risk=0', diagnostics: { risk: 0 } }),
    row(1, { state: 'MOVE', currentDetection: 'ambiguous-flag', pieces: [] },
      { x: 1, reason: 'structured-stack; risk=2', diagnostics: { risk: 2 } }),
    row(2, { state: 'DROP', currentDetection: 'ambiguous-flag', pieces: [] },
      { x: 0, reason: 'recognition-hold-fallback' }),
    row(3, { state: 'MOVE', pieces: [] },
      { x: 0, reason: 'structured-stack; risk=2', diagnostics: { risk: 2 } }),
  ].join('\n'));

  const output = execFileSync(process.execPath, [summarizerPath, '--dir', history, '--summaries', summaries], { encoding: 'utf8' });
  assert.ok(output.includes('detections=ambiguous-flag:2,detected-current:1'), output);
  assert.ok(output.includes('  ambiguous-flag rows=2 moves=1 escapes=1 terminal=0 risk2=1 holds=0'), output);
  assert.ok(output.includes('  detected-current rows=1 moves=1 escapes=0 terminal=0 risk2=0 holds=0'), output);
}));

test('drop cadence is measured from timestamps and missing times stay null', () => {
  const at = (seconds) => new Date(Date.UTC(2026, 11, 3, 5, 0, seconds)).toISOString();
  const rows = [
    { turn: 0, timestamp: at(0), state: { state: 'MOVE' }, decision: { x: 0, reason: 'structured-stack; risk=0' } },
    { turn: 1, timestamp: at(3), state: { state: 'MOVE' }, decision: { x: 0, reason: 'structured-stack; risk=0' } },
    { turn: 2, timestamp: at(11), state: { state: 'MOVE' }, decision: { x: 0, reason: 'structured-stack; risk=0' } },
  ];
  const game = summarizeGame(rows, { gameNumber: 3, rank: 30, turns: 3 });
  assert.equal(game.medianMs, 3000);
  assert.equal(game.p95Ms, 8000);
  assert.equal(game.maxMs, 8000);
  assert.equal(summarizeGame([{ turn: 0, state: {} }]).medianMs, null);
});

test('turns and rank correlation is reported only for a real sample', () => {
  const game = (turns, rank) => ({ turns, rank, moves: turns, escapes: 0, terminalEscapes: 0,
    risk2: 0, holds: 0, lossOverlayFrames: 0, medianMs: 3000 });
  const result = summarizeGames([game(4, 88), game(10, 40), game(16, 10)]);
  assert.ok(result.turnsRankCorrelation < -0.98, String(result.turnsRankCorrelation));
  assert.equal(result.medianDropIntervalMs, 3000);
  const small = summarizeGames([game(4, 88), game(10, 40)]);
  assert.equal(small.turnsRankCorrelation, null);
});

test('aggregation of zero games reports null rank and zero totals', () => {
  const result = summarizeGames([]);
  assert.equal(result.games, 0);
  assert.equal(result.rankP50, null);
  assert.equal(result.escapeRate, 0);
  assert.deepEqual(result.totals, {
    turns: 0, moves: 0, escapes: 0, terminalEscapes: 0, risk2: 0, holds: 0, lossOverlayFrames: 0,
  });
  assert.deepEqual(result.detections, {});
  assert.deepEqual(result.detectionStats, {});
});
