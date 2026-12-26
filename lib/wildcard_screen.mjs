// lib/wildcard_screen.mjs - WILDCARD 候補が配信画面を占有しているかの判定。
//
// 候補を画面に出す試行の間、本線は止めて隠す。隠れた本線の描画に CPU を
// 使わないよう、本線の bridge はこの判定で requestAnimationFrame を休ませる。
// 状態ファイルが無い・壊れている・試行プロセスが死んでいるときは非占有とし、
// 本線の描画が止まったまま残らないようにする。候補自身の bridge は隔離 cwd で
// 動きこのファイルを持たないため、常に非占有になる。
import fs from 'node:fs';

export function wildcardStatusFile(env = process.env) {
  return env.WILDCARD_PARALLEL_STATUS_FILE || 'tmp/state/wildcard_parallel_status.json';
}

function pidAlive(pid) {
  try {
    process.kill(pid, 0);
    return true;
  } catch (e) {
    return e?.code === 'EPERM';
  }
}

export function wildcardOwnsScreen(stateFile = wildcardStatusFile(), alive = pidAlive) {
  try {
    const state = JSON.parse(fs.readFileSync(stateFile, 'utf8'));
    return (state?.phase === 'generating' || state?.phase === 'running')
      && state.candidates_on_screen === true
      && Number.isInteger(state.controller_pid) && state.controller_pid > 1
      && alive(state.controller_pid);
  } catch {
    return false;
  }
}
