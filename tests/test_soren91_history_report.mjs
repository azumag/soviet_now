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
const rowAt = (turn, timestamp, state, decision) => JSON.stringify({ turn, timestamp, state, decision });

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
    { turn: 0, state: { state: 'MOVE', currentDetection: 'detected-current', pieces: [{ type: 3, y: -2, r: 0.3, typeEvidence: 'radius-only', typeConfidence: 0.45 }] },
      decision: { x: -1, reason: 'reachable-merge; risk=0; depth=2', diagnostics: { risk: 0 } } },
    { turn: 1, state: { state: 'MOVE', currentDetection: 'detected-current', pieces: [{ type: 4, y: -1, r: 0.4, typeEvidence: 'flag-template', typeConfidence: 0.82 }] },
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
  assert.deepEqual(game.typeEvidence, { 'radius-only': 1, 'flag-template': 1 });
  assert.deepEqual(game.typeEvidenceStats, {
    'radius-only': { pieces: 1, lowTypeConfidence: 1, missingTypeConfidence: 0 },
    'flag-template': { pieces: 1, lowTypeConfidence: 0, missingTypeConfidence: 0 },
  });
  assert.deepEqual(game.detectionStats, {
    'detected-current': { rows: 2, moves: 2, escapes: 0, terminalEscapes: 0, risk2: 0, holds: 1 },
    'clipped-current': { rows: 1, moves: 0, escapes: 1, terminalEscapes: 1, risk2: 0, holds: 0 },
  });
  assert.deepEqual(game.states, { MOVE: 2, DROP: 1 });
});

test('board-moving escape drops are separated from moves and recognition fallbacks', () => withHistory(({ history, summaries }) => {
  writeFileSync(join(history, 'game_0001.jsonl'), [
    row(0, { state: 'MOVE', currentDetection: 'detected-current', pieces: [] },
      { x: 0, reason: 'structured-stack; risk=0', diagnostics: { risk: 0 } }),
    row(1, { state: 'DROP', currentDetection: 'missing-current', pieces: [] },
      { x: 0, reason: 'recognition-hold-fallback', hold: false }),
    row(2, { state: 'DROP', currentDetection: 'detected-current', pieces: [] },
      { x: -1, reason: 'board-moving-escape:structured-stack; risk=0', hold: false }),
  ].join('\n'));

  const result = summarizeDirectory(history, { summariesDirectory: summaries });
  const [game] = result.perGame;
  assert.equal(game.moves, 1);
  assert.equal(game.escapes, 2);
  assert.equal(game.recognitionEscapes, 1);
  assert.equal(game.boardMovingEscapes, 1);
  assert.equal(result.totals.moves, 1);
  assert.equal(result.totals.escapes, 2);
  assert.equal(result.totals.recognitionEscapes, 1);
  assert.equal(result.totals.boardMovingEscapes, 1);
  assert.equal(result.escapeRate, 0.667);
  assert.deepEqual(result.detectionStats, {
    'detected-current': { rows: 2, moves: 1, escapes: 1, terminalEscapes: 0, risk2: 0, holds: 0 },
    'missing-current': { rows: 1, moves: 0, escapes: 1, terminalEscapes: 0, risk2: 0, holds: 0 },
  });

  const output = execFileSync(process.execPath, [summarizerPath, '--dir', history, '--summaries', summaries], { encoding: 'utf8' });
  assert.ok(output.includes('moves=1 escapes=2 terminal=0 recognition_escapes=1 board_moving_escapes=1 escape_rate=0.667'), output);
}));

test('canHold=false rows are reported as a HOLD frequency reference', () => {
  const move = { x: 0, reason: 'structured-stack; risk=0', diagnostics: { risk: 0 } };
  const rows = [
    { turn: 0, state: { state: 'MOVE', pieces: [], canHold: true }, decision: move },
    { turn: 1, state: { state: 'MOVE', pieces: [], canHold: false }, decision: move },
    { turn: 2, state: { state: 'MOVE', pieces: [], canHold: true }, decision: move },
    { turn: 3, state: { state: 'MOVE', pieces: [], canHold: false }, decision: move },
  ];
  const game = summarizeGame(rows, { gameNumber: 1, turns: 4 });
  assert.equal(game.canHoldFalseRows, 2);
  assert.equal(game.holdProxyRate, 0.5);
  const aggregate = summarizeGames([game]);
  assert.equal(aggregate.totals.canHoldFalseRows, 2);
  assert.equal(aggregate.holdProxyRate, 0.5);
});

test('a missing or malformed summary never invents a rank', () => {
  const rows = [{ turn: 0, state: { state: 'MOVE', pieces: [] }, decision: { x: 0, reason: 'structured-stack; risk=0' } }];
  assert.equal(summarizeGame(rows).rank, null);
  assert.equal(summarizeGame(rows, { rank: 'x' }).rank, null);
  assert.equal(summarizeGame([]).turns, 0);
  assert.equal(summarizeGame([]).finalTop, -5);
});

test('summary holdActions are exposed per game and aggregated', () => withHistory(({ history, summaries }) => {
  const moveRow = row(0, { state: 'MOVE', pieces: [] },
    { x: 0, reason: 'structured-stack; risk=0', diagnostics: { risk: 0 } });
  writeFileSync(join(history, 'game_0001.jsonl'), moveRow);
  writeFileSync(join(history, 'game_0002.jsonl'), moveRow);
  writeFileSync(join(summaries, 'game_0001.json'), JSON.stringify({
    gameNumber: 1,
    rank: 10,
    turns: 1,
    holdActions: { strategy: 2, recognitionHoldSwaps: 1, recognitionFallbackDrops: 3, boardMovingEscapes: 4 },
  }));
  writeFileSync(join(summaries, 'game_0002.json'), JSON.stringify({
    gameNumber: 2,
    rank: 20,
    turns: 1,
    holdActions: { strategy: 1, recognitionHoldSwaps: 2, recognitionFallbackDrops: 1, boardMovingEscapes: 1 },
  }));

  const result = summarizeDirectory(history, { summariesDirectory: summaries });
  assert.deepEqual(result.perGame[0].holdActions, {
    strategy: 2, recognitionHoldSwaps: 1, recognitionFallbackDrops: 3, boardMovingEscapes: 4,
  });
  assert.deepEqual(result.perGame[1].holdActions, {
    strategy: 1, recognitionHoldSwaps: 2, recognitionFallbackDrops: 1, boardMovingEscapes: 1,
  });
  assert.deepEqual(result.holdActions, {
    strategy: 3, recognitionHoldSwaps: 3, recognitionFallbackDrops: 4, boardMovingEscapes: 5,
  });

  const output = execFileSync(process.execPath, [summarizerPath, '--dir', history, '--summaries', summaries], { encoding: 'utf8' });
  assert.ok(output.includes('strategy_holds=3 hold_swaps=3 hold_fallback=4'), output);

  const json = JSON.parse(execFileSync(process.execPath, [summarizerPath, '--dir', history, '--summaries', summaries, '--json'], { encoding: 'utf8' }));
  assert.deepEqual(json.holdActions, result.holdActions);
  assert.deepEqual(json.perGame[0].holdActions, result.perGame[0].holdActions);
}));

test('old summaries without holdActions stay null per game and zero in aggregate', () => withHistory(({ history, summaries }) => {
  writeFileSync(join(history, 'game_0001.jsonl'), row(0, { state: 'MOVE', pieces: [] },
    { x: 0, reason: 'structured-stack; risk=0', diagnostics: { risk: 0 } }));
  writeFileSync(join(summaries, 'game_0001.json'), JSON.stringify({ gameNumber: 1, rank: 7, turns: 1 }));

  const result = summarizeDirectory(history, { summariesDirectory: summaries });
  assert.equal(result.perGame[0].holdActions, null);
  assert.deepEqual(result.holdActions, {
    strategy: 0, recognitionHoldSwaps: 0, recognitionFallbackDrops: 0, boardMovingEscapes: 0,
  });

  const output = execFileSync(process.execPath, [summarizerPath, '--dir', history, '--summaries', summaries], { encoding: 'utf8' });
  assert.ok(output.includes('strategy_holds=0 hold_swaps=0 hold_fallback=0'), output);

  const json = JSON.parse(execFileSync(process.execPath, [summarizerPath, '--dir', history, '--summaries', summaries, '--json'], { encoding: 'utf8' }));
  assert.equal(json.perGame[0].holdActions, null);
  assert.deepEqual(json.holdActions, result.holdActions);
}));

test('partial or malformed holdActions never invent counts', () => {
  assert.deepEqual(summarizeGame([], {
    gameNumber: 1,
    holdActions: { strategy: 2, recognitionHoldSwaps: 'bad', recognitionFallbackDrops: -1, boardMovingEscapes: 1.5 },
  }).holdActions, {
    strategy: 2, recognitionHoldSwaps: 0, recognitionFallbackDrops: 0, boardMovingEscapes: 0,
  });
  assert.equal(summarizeGame([], { gameNumber: 2 }).holdActions, null);
  assert.equal(summarizeGame([], { gameNumber: 3, holdActions: 'bad' }).holdActions, null);
  assert.deepEqual(summarizeGame([], { gameNumber: 4, holdActions: {} }).holdActions, {
    strategy: 0, recognitionHoldSwaps: 0, recognitionFallbackDrops: 0, boardMovingEscapes: 0,
  });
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
    turns: 4, moves: 3, escapes: 1, recognitionEscapes: 1, boardMovingEscapes: 0,
    terminalEscapes: 1, risk2: 1, holds: 0, canHoldFalseRows: 0, lossOverlayFrames: 1,
  });
  assert.equal(result.escapeRate, 0.25);
  assert.deepEqual(result.detections, { 'detected-current': 1 });
  assert.deepEqual(result.typeEvidence, {});
  assert.deepEqual(result.typeEvidenceStats, {});
  assert.equal(result.mergeDecisions, 0);
  assert.equal(result.mergeRate, 0);
  assert.deepEqual(result.detectionStats, {
    'detected-current': { rows: 1, moves: 1, escapes: 0, terminalEscapes: 0, risk2: 0, holds: 0 },
  });
}));

test('abandoned histories are reported separately without changing completed-game aggregates', () => withHistory(({ history, summaries }) => {
  writeFileSync(join(history, 'game_0001.jsonl'), [
    row(0, { state: 'MOVE', pieces: [] },
      { x: 0, reason: 'structured-stack; risk=0', diagnostics: { risk: 0 } }),
    row(1, { state: 'MOVE', pieces: [] },
      { x: 1, reason: 'structured-stack; risk=0', diagnostics: { risk: 0 } }),
  ].join('\n'));
  writeFileSync(join(history, 'abandoned_0007_123_0.jsonl'), [
    row(0, { state: 'MOVE', pieces: [] },
      { x: 0, reason: 'structured-stack; risk=0', diagnostics: { risk: 0 } }),
    row(1, { state: 'DROP', pieces: [] },
      { x: 0, reason: 'recognition-hold-fallback' }),
  ].join('\n'));

  const result = summarizeDirectory(history, { summariesDirectory: summaries });
  assert.equal(result.games, 1);
  assert.equal(result.perGame.length, 1);
  assert.equal(result.totals.turns, 2);
  assert.equal(result.totals.escapes, 0);
  assert.equal(result.escapeRate, 0);
  assert.equal(result.abandonedGames.length, 1);
  const [abandoned] = result.abandonedGames;
  assert.equal(abandoned.file, 'abandoned_0007_123_0.jsonl');
  assert.equal(abandoned.abandoned, true);
  assert.equal(abandoned.game, null);
  assert.equal(abandoned.rank, null);
  assert.equal(abandoned.turns, 2);
  assert.equal(abandoned.escapes, 1);
}));

test('a directory without abandoned histories reports an empty abandonedGames list', () => withHistory(({ history, summaries }) => {
  writeFileSync(join(history, 'game_0001.jsonl'), [
    row(0, { state: 'MOVE', pieces: [] },
      { x: 0, reason: 'structured-stack; risk=0', diagnostics: { risk: 0 } }),
  ].join('\n'));

  const result = summarizeDirectory(history, { summariesDirectory: summaries });
  assert.equal(result.games, 1);
  assert.deepEqual(result.abandonedGames, []);

  const output = execFileSync(process.execPath, [summarizerPath, '--dir', history, '--summaries', summaries], { encoding: 'utf8' });
  assert.ok(output.includes('games=1 abandoned=0 '), output);
  assert.ok(!output.includes('abandoned:'), output);
}));

test('abandoned histories skip malformed lines like completed histories', () => withHistory(({ history, summaries }) => {
  writeFileSync(join(history, 'abandoned_0007_123_0.jsonl'), [
    row(0, { state: 'MOVE', pieces: [] },
      { x: 0, reason: 'structured-stack; risk=0', diagnostics: { risk: 0 } }),
    '{"turn":1,"state":{"state":"MOV',
  ].join('\n'));

  const result = summarizeDirectory(history, { summariesDirectory: summaries });
  assert.equal(result.games, 0);
  assert.equal(result.totals.turns, 0);
  assert.equal(result.abandonedGames.length, 1);
  assert.equal(result.abandonedGames[0].turns, 1);
}));

test('abandoned histories are sorted by file name', () => withHistory(({ history, summaries }) => {
  const line = row(0, { state: 'MOVE', pieces: [] },
    { x: 0, reason: 'structured-stack; risk=0', diagnostics: { risk: 0 } });
  writeFileSync(join(history, 'abandoned_0009_123_0.jsonl'), line);
  writeFileSync(join(history, 'abandoned_0007_123_0.jsonl'), line);

  const result = summarizeDirectory(history, { summariesDirectory: summaries });
  assert.deepEqual(result.abandonedGames.map(game => game.file), [
    'abandoned_0007_123_0.jsonl',
    'abandoned_0009_123_0.jsonl',
  ]);
}));

test('CLI output lists abandoned rounds and JSON includes them separately', () => withHistory(({ history, summaries }) => {
  writeFileSync(join(history, 'game_0001.jsonl'), [
    row(0, { state: 'MOVE', pieces: [] },
      { x: 0, reason: 'structured-stack; risk=0', diagnostics: { risk: 0 } }),
  ].join('\n'));
  writeFileSync(join(history, 'abandoned_0007_123_0.jsonl'), [
    row(0, { state: 'MOVE', pieces: [] },
      { x: 0, reason: 'structured-stack; risk=0', diagnostics: { risk: 0 } }),
    row(1, { state: 'DROP', pieces: [] },
      { x: 0, reason: 'recognition-hold-fallback' }),
  ].join('\n'));

  const output = execFileSync(process.execPath, [summarizerPath, '--dir', history, '--summaries', summaries], { encoding: 'utf8' });
  assert.ok(output.includes('games=1 abandoned=1 '), output);
  assert.ok(output.includes('abandoned:\n  abandoned_0007_123_0.jsonl turns=2 escapes=1'), output);

  const json = JSON.parse(execFileSync(process.execPath, [summarizerPath, '--dir', history, '--summaries', summaries, '--json'], { encoding: 'utf8' }));
  assert.equal(json.perGame.length, 1);
  assert.equal(json.totals.turns, 1);
  assert.equal(json.abandonedGames.length, 1);
  assert.equal(json.abandonedGames[0].file, 'abandoned_0007_123_0.jsonl');
  assert.equal(json.abandonedGames[0].abandoned, true);
  assert.equal(json.abandonedGames[0].turns, 2);
  assert.equal(json.abandonedGames[0].escapes, 1);
}));

test('table output includes detection totals and their decision breakdown', () => withHistory(({ history, summaries }) => {
  writeFileSync(join(history, 'game_0001.jsonl'), [
    row(0, { state: 'MOVE', currentDetection: 'detected-current', pieces: [] },
      { x: 0, reason: 'structured-stack; risk=0', diagnostics: { risk: 0 } }),
    row(1, { state: 'MOVE', currentDetection: 'ambiguous-flag', pieces: [], canHold: false },
      { x: 1, reason: 'structured-stack; risk=2', diagnostics: { risk: 2 } }),
    row(2, { state: 'DROP', currentDetection: 'ambiguous-flag', pieces: [] },
      { x: 0, reason: 'recognition-hold-fallback' }),
    row(3, { state: 'MOVE', pieces: [] },
      { x: 0, reason: 'structured-stack; risk=2', diagnostics: { risk: 2 } }),
  ].join('\n'));

  const output = execFileSync(process.execPath, [summarizerPath, '--dir', history, '--summaries', summaries], { encoding: 'utf8' });
  assert.ok(output.includes('merge_decisions=0 merge_rate=0'), output);
  assert.ok(output.includes('can_hold_false_rows=1 hold_proxy_rate=0.25'), output);
  assert.ok(output.includes('detections=ambiguous-flag:2,detected-current:1'), output);
  assert.ok(output.includes('type_evidence=none'), output);
  assert.ok(output.includes('type_evidence_breakdown=none'), output);
  assert.ok(output.includes('  ambiguous-flag rows=2 moves=1 escapes=1 terminal=0 risk2=1 holds=0'), output);
  assert.ok(output.includes('  detected-current rows=1 moves=1 escapes=0 terminal=0 risk2=0 holds=0'), output);
}));

test('type evidence and reachable-merge totals are aggregated without inferring missing fields', () => withHistory(({ history, summaries }) => {
  writeFileSync(join(history, 'game_0001.jsonl'), [
    row(0, { state: 'MOVE', pieces: [
      { type: 1, y: -4, r: 0.2, typeEvidence: 'radius-only', typeConfidence: 0.45 },
      { type: 2, y: -4, r: 0.25, typeEvidence: 'radius-only', typeConfidence: 0.82 },
      { type: 3, y: -4, r: 0.3, typeEvidence: 'flag-template', typeConfidence: 0.8 },
    ] }, { x: 0, reason: 'reachable-merge; risk=0', diagnostics: { risk: 0 } }),
    row(1, { state: 'MOVE', pieces: [
      { type: 1, y: -4, r: 0.2 },
    ] }, { x: 0, reason: 'HOLD: reachable-merge; risk=0', diagnostics: { risk: 0 }, hold: true }),
  ].join('\n'));

  const result = summarizeDirectory(history, { summariesDirectory: summaries });
  assert.deepEqual(result.typeEvidence, { 'radius-only': 2, 'flag-template': 1, missing: 1 });
  assert.deepEqual(result.typeEvidenceStats, {
    'radius-only': { pieces: 2, lowTypeConfidence: 1, missingTypeConfidence: 0 },
    'flag-template': { pieces: 1, lowTypeConfidence: 0, missingTypeConfidence: 0 },
    missing: { pieces: 1, lowTypeConfidence: 0, missingTypeConfidence: 1 },
  });
  assert.deepEqual(result.decisionReasons, { 'reachable-merge': 2 });
  assert.equal(result.mergeDecisions, 2);
  assert.equal(result.mergeRate, 1);

  const output = execFileSync(process.execPath, [summarizerPath, '--dir', history, '--summaries', summaries], { encoding: 'utf8' });
  assert.ok(output.includes('merge_decisions=2 merge_rate=1'), output);
  assert.ok(output.includes('type_evidence=flag-template:1,missing:1,radius-only:2'), output);
  assert.ok(output.includes('  radius-only pieces=2 low_type_confidence=1 missing_type_confidence=0'), output);
  assert.ok(output.includes('  missing pieces=1 low_type_confidence=0 missing_type_confidence=1'), output);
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

test('history coverage reports the recorded timestamp range for completed games', () => withHistory(({ history, summaries }) => {
  writeFileSync(join(history, 'game_0001.jsonl'), [
    rowAt(0, '2026-12-09T17:00:00.000Z', { state: 'MOVE', pieces: [] },
      { x: 0, reason: 'structured-stack; risk=0', diagnostics: { risk: 0 } }),
    rowAt(1, '2026-12-09T17:00:05.000Z', { state: 'MOVE', pieces: [] },
      { x: 1, reason: 'structured-stack; risk=0', diagnostics: { risk: 0 } }),
  ].join('\n'));
  writeFileSync(join(history, 'game_0002.jsonl'), [
    rowAt(0, '2026-12-09T17:10:00.000Z', { state: 'MOVE', pieces: [] },
      { x: 0, reason: 'structured-stack; risk=0', diagnostics: { risk: 0 } }),
  ].join('\n'));
  writeFileSync(join(history, 'game_0003.jsonl'), [
    row(0, { state: 'MOVE', pieces: [] },
      { x: 0, reason: 'structured-stack; risk=0', diagnostics: { risk: 0 } }),
  ].join('\n'));

  const result = summarizeDirectory(history, { summariesDirectory: summaries });
  assert.deepEqual(result.historyCoverage.completed, {
    games: 3,
    timestampedGames: 2,
    firstTimestamp: '2026-12-09T17:00:00.000Z',
    lastTimestamp: '2026-12-09T17:10:00.000Z',
  });

  const output = execFileSync(process.execPath, [summarizerPath, '--dir', history, '--summaries', summaries], { encoding: 'utf8' });
  assert.ok(output.includes('coverage_completed=2026-12-09T17:00:00.000Z..2026-12-09T17:10:00.000Z games=3 timestamped=2'), output);
  assert.ok(output.includes('games=3 abandoned=0 '), output);
  assert.ok(output.includes('median_interval_ms='), output);
  assert.ok(output.includes('turns_rank_corr='), output);

  const json = JSON.parse(execFileSync(process.execPath, [summarizerPath, '--dir', history, '--summaries', summaries, '--json'], { encoding: 'utf8' }));
  assert.deepEqual(json.historyCoverage.completed, result.historyCoverage.completed);
}));

test('abandoned history coverage stays separate from completed-game coverage', () => withHistory(({ history, summaries }) => {
  writeFileSync(join(history, 'game_0001.jsonl'), [
    rowAt(0, '2026-12-09T17:00:00.000Z', { state: 'MOVE', pieces: [] },
      { x: 0, reason: 'structured-stack; risk=0', diagnostics: { risk: 0 } }),
  ].join('\n'));
  writeFileSync(join(history, 'abandoned_0007_123_0.jsonl'), [
    rowAt(0, '2026-12-08T12:00:00.000Z', { state: 'MOVE', pieces: [] },
      { x: 0, reason: 'structured-stack; risk=0', diagnostics: { risk: 0 } }),
    rowAt(1, '2026-12-08T12:00:08.000Z', { state: 'MOVE', pieces: [] },
      { x: 1, reason: 'structured-stack; risk=0', diagnostics: { risk: 0 } }),
  ].join('\n'));

  const result = summarizeDirectory(history, { summariesDirectory: summaries });
  assert.deepEqual(result.historyCoverage.completed, {
    games: 1,
    timestampedGames: 1,
    firstTimestamp: '2026-12-09T17:00:00.000Z',
    lastTimestamp: '2026-12-09T17:00:00.000Z',
  });
  assert.deepEqual(result.historyCoverage.abandoned, {
    games: 1,
    timestampedGames: 1,
    firstTimestamp: '2026-12-08T12:00:00.000Z',
    lastTimestamp: '2026-12-08T12:00:08.000Z',
  });

  const output = execFileSync(process.execPath, [summarizerPath, '--dir', history, '--summaries', summaries], { encoding: 'utf8' });
  assert.ok(output.includes('coverage_completed=2026-12-09T17:00:00.000Z..2026-12-09T17:00:00.000Z games=1 timestamped=1'), output);
  assert.ok(output.includes('coverage_abandoned=2026-12-08T12:00:00.000Z..2026-12-08T12:00:08.000Z games=1 timestamped=1'), output);
}));

test('missing or malformed timestamps are excluded instead of inventing coverage', () => withHistory(({ history, summaries }) => {
  writeFileSync(join(history, 'game_0001.jsonl'), [
    JSON.stringify({ turn: 0, timestamp: 'not-a-date', state: { state: 'MOVE', pieces: [] },
      decision: { x: 0, reason: 'structured-stack; risk=0', diagnostics: { risk: 0 } } }),
    row(1, { state: 'MOVE', pieces: [] },
      { x: 0, reason: 'structured-stack; risk=0', diagnostics: { risk: 0 } }),
  ].join('\n'));
  writeFileSync(join(history, 'abandoned_0007_123_0.jsonl'), [
    row(0, { state: 'MOVE', pieces: [] },
      { x: 0, reason: 'structured-stack; risk=0', diagnostics: { risk: 0 } }),
  ].join('\n'));

  const result = summarizeDirectory(history, { summariesDirectory: summaries });
  assert.deepEqual(result.historyCoverage.completed, {
    games: 1,
    timestampedGames: 0,
    firstTimestamp: null,
    lastTimestamp: null,
  });
  assert.deepEqual(result.historyCoverage.abandoned, {
    games: 1,
    timestampedGames: 0,
    firstTimestamp: null,
    lastTimestamp: null,
  });

  const output = execFileSync(process.execPath, [summarizerPath, '--dir', history, '--summaries', summaries], { encoding: 'utf8' });
  assert.ok(output.includes('coverage_completed=none games=1 timestamped=0'), output);
  assert.ok(output.includes('coverage_abandoned=none games=1 timestamped=0'), output);
}));

test('aggregation of zero games reports null rank and zero totals', () => {
  const result = summarizeGames([]);
  assert.equal(result.games, 0);
  assert.equal(result.rankP50, null);
  assert.equal(result.escapeRate, 0);
  assert.deepEqual(result.totals, {
    turns: 0, moves: 0, escapes: 0, recognitionEscapes: 0, boardMovingEscapes: 0,
    terminalEscapes: 0, risk2: 0, holds: 0, canHoldFalseRows: 0, lossOverlayFrames: 0,
  });
  assert.deepEqual(result.detections, {});
  assert.deepEqual(result.detectionStats, {});
});
