// lib/pip_control.mjs — ADR 0009 (docich) 段階 3: 既存 X11 ウィンドウ縮小 PiP の制御経路。
//
// 設計不変条件（owner 指示 2026-12-20）:
//   - 既定 OFF: yield 活性 かつ pip_mode=show のときだけ PiP になる。それ以外
//     （非 yield・pip_mode=hidden・異常終了後）の収束先は常にフルサイズで、
//     中途半端なサイズの残留を禁止する。
//   - CSS は <style id="soren-pip-override"> の注入だけで行い、要素の inline
//     style には一切触れない。復帰は style 要素の除去だけで soviet_local.mjs
//     が起動時に設定した元レイアウト（stage 含む）へ完全復元し、残留ゼロ。
//   - 150% センタークロップ: 例として 320x180 viewport では canvas を 480x270
//     で表示し、canvas 中心 (240,135) が viewport 中心 (160,90) に写る。
//     vw/vh 単位で組み立てるため pip_rect の大きさが変わっても CSS の再注入は
//     要らない（viewport 追従）。
//
// ウィンドウ制御は xdotool / wmctrl のコマンド組み立てを純粋関数で行い、
// 実行だけを薄いラッパーに分ける（テストは組み立てだけを検証できる）。

import { execFileSync } from 'node:child_process';

export const PIP_STYLE_ID = 'soren-pip-override';
export const PIP_SCALE = 1.5;

// 復帰先の既定フルサイズ矩形（owner 指示の 1280x720 @ (0,0)）。
export const DEFAULT_RESTORE_RECT = Object.freeze({ w: 1280, h: 720, x: 0, y: 0 });

// 盤面だけを残して隠す要素の既定セレクタ群。Unity 標準テンプレートの footer /
// loading bar / warning に加え、soviet_local.mjs が起動時に差し込む配信 stage
// （右レール・上下レールのパネル）と direct overlay の surface を畳む。
// build 側の構造変更で増える場合はここにだけ足す（制御経路は不変）。
export const PIP_HIDE_SELECTORS = Object.freeze([
  '#unity-footer',
  '#unity-loading-bar',
  '#unity-warning',
  '.unity-footer',
  '#unity-build-title',
  '#soren-direct-stream-stage',
  '.soren-direct-overlay-surface',
]);

// 150% センタークロップ CSS。viewport 単位なので任意の pip_rect に追従する。
// `#unity-container.unity-desktop` 込みのセレクタは owner 指示どおりで、
// Unity テンプレート既定の left:50%/top:50%/translate(-50%,-50%) 中央寄せを
// transform: none まで確実にリセットする（!important は inline style にも勝つ）。
export function buildPipCss({ scale = PIP_SCALE, hideSelectors = PIP_HIDE_SELECTORS } = {}) {
  const overscan = (scale - 1) / 2; // 150% → 0.25 → -25vw/-25vh
  const pct = scale * 100;
  const off = overscan * 100;
  const hidden = hideSelectors.map((s) => `${s} { display: none !important; }`).join('\n');
  return `/* ${PIP_STYLE_ID}: ADR 0009 stage-3 yield PiP (${pct}% center crop) */
html, body {
  margin: 0 !important;
  padding: 0 !important;
  overflow: hidden !important;
  background: #000 !important;
}
::-webkit-scrollbar { display: none !important; }
${hidden}
#unity-container.unity-desktop {
  position: fixed !important;
  left: -${off}vw !important;
  top: -${off}vh !important;
  width: ${pct}vw !important;
  height: ${pct}vh !important;
  transform: none !important;
  margin: 0 !important;
  z-index: 0 !important;
  box-shadow: none !important;
}
#unity-canvas {
  width: 100% !important;
  height: 100% !important;
  display: block !important;
}`;
}

// センタークロップの幾何を数値で返す（検証・文書用の純粋関数）。
// 320x180 なら canvas 480x270 が (-80,-45) に置かれ、viewport 中心 (160,90) に
// canvas 中心 (240,135) が写る。
export function pipCropGeometry(viewportW, viewportH, scale = PIP_SCALE) {
  const canvasW = viewportW * scale;
  const canvasH = viewportH * scale;
  return {
    canvasW,
    canvasH,
    offsetX: (viewportW - canvasW) / 2,
    offsetY: (viewportH - canvasH) / 2,
    viewportCenter: { x: viewportW / 2, y: viewportH / 2 },
    canvasCenter: { x: canvasW / 2, y: canvasH / 2 },
  };
}

// "320x180@960,0" / "320x180 @ (960,0)" / "320x180@(960,0)" を受理し、
// {w,h,x,y} に正規化する。不正なら null（fail-closed: 呼び出し側は PiP しない）。
const PIP_RECT_RE = /^\s*(\d+)\s*x\s*(\d+)\s*@\s*\(?\s*(-?\d+)\s*,\s*(-?\d+)\s*\)?\s*$/;
export function parsePipRect(raw) {
  if (typeof raw !== 'string') return null;
  const m = PIP_RECT_RE.exec(raw);
  if (!m) return null;
  const rect = {
    w: parseInt(m[1], 10),
    h: parseInt(m[2], 10),
    x: parseInt(m[3], 10),
    y: parseInt(m[4], 10),
  };
  if (!Number.isFinite(rect.w) || !Number.isFinite(rect.h)) return null;
  if (rect.w < 16 || rect.h < 16) return null; // 実用上の下限。0 サイズ移動は事故
  if (!Number.isFinite(rect.x) || !Number.isFinite(rect.y)) return null;
  if (rect.x < 0 || rect.y < 0) return null; // 画面外左上は配置ミスしか生まない
  return rect;
}

// xdotool / wmctrl の引数列を組み立てる。順序は重要:
//   1. fullscreen を外す（kiosk/fullscreen のままでは resize が効かない）
//   2. windowsize → 3. windowmove（xdotool はこの順でないと WM に掴まれて
//      位置だけ反映されないことがある）
//   4. 最後に _NET_WM_STATE_ABOVE を立て、コーナー映像の下に潜らないようにする
export function buildPipEnterCommands(winId, rect) {
  return [
    { cmd: 'wmctrl', args: ['-i', '-r', String(winId), '-b', 'remove,fullscreen'] },
    { cmd: 'xdotool', args: ['windowsize', String(winId), String(rect.w), String(rect.h)] },
    { cmd: 'xdotool', args: ['windowmove', String(winId), String(rect.x), String(rect.y)] },
    { cmd: 'wmctrl', args: ['-i', '-r', String(winId), '-b', 'add,above'] },
  ];
}

// 復帰は above を外してからフルサイズ・原点へ戻す。縮小状態の残留を禁止する
// 契約なので、呼び出し側の状態に関わらず常に同じフルサイズへ収束させる。
export function buildPipExitCommands(winId, restore = DEFAULT_RESTORE_RECT) {
  return [
    { cmd: 'wmctrl', args: ['-i', '-r', String(winId), '-b', 'remove,above'] },
    { cmd: 'xdotool', args: ['windowsize', String(winId), String(restore.w), String(restore.h)] },
    { cmd: 'xdotool', args: ['windowmove', String(winId), String(restore.x), String(restore.y)] },
  ];
}

// CDP page に PiP CSS を注入する。style 要素の追加だけで inline style には
// 触れないため、除去すれば元レイアウトへ完全復元する。冪等（再注入は置き換え）。
export async function applyPipDom(page, { css = buildPipCss() } = {}) {
  return page.evaluate(({ id, cssText }) => {
    document.getElementById(id)?.remove();
    const el = document.createElement('style');
    el.id = id;
    el.textContent = cssText;
    document.head.appendChild(el);
    return { applied: true, canvasPresent: Boolean(document.getElementById('unity-canvas')) };
  }, { id: PIP_STYLE_ID, cssText: css });
}

// PiP CSS を除去する。存在しなければ何もしない（冪等）。inline style を
// 一切触っていないため、これだけで残留ゼロの完全復元になる。
export async function removePipDom(page) {
  return page.evaluate((id) => {
    const el = document.getElementById(id);
    if (!el) return { removed: false };
    el.remove();
    return { removed: true };
  }, PIP_STYLE_ID);
}

// --- 以下は副作用を伴う薄い実行レイヤー（CDP / xdotool / wmctrl） ---

function defaultXsh(display) {
  return (cmd, args) => execFileSync(cmd, args, {
    env: { ...process.env, DISPLAY: display },
    encoding: 'utf8',
    stdio: ['ignore', 'pipe', 'pipe'],
    timeout: 5000,
  }).trim();
}

// ゲームの Chromium ウィンドウ ID を探す。CDP ポートの cmdline を持つ
// プロセスの PID から辿るのが最も確実（overlay の Chromium と混ざらない）。
// 見つからなければ class 検索の最大面積ウィンドウに倒す。
export function findGameWindowId({ display = process.env.DISPLAY || ':0', cdpPort = 9222, xsh } = {}) {
  const run = xsh || defaultXsh(display);
  const largestOf = (ids) => {
    let best = null;
    let bestArea = 0;
    for (const id of ids) {
      try {
        const geo = run('xdotool', ['getwindowgeometry', id]);
        const m = /Geometry:\s*(\d+)x(\d+)/.exec(geo);
        if (!m) continue;
        const area = parseInt(m[1], 10) * parseInt(m[2], 10);
        if (area > bestArea) { bestArea = area; best = id; }
      } catch { /* gone */ }
    }
    return best;
  };
  try {
    // パターンが '-' で始まるため '--' 区切りが必須（無いと pgrep がオプション
    // として解釈して失敗し、誤検出の温床になる）。
    const pids = execFileSync('pgrep', ['-f', '--', `--remote-debugging-port=${cdpPort}`], { encoding: 'utf8' })
      .split('\n').filter(Boolean);
    for (const pid of pids) {
      try {
        const out = run('xdotool', ['search', '--pid', pid]);
        const hit = largestOf(out.split('\n').filter(Boolean));
        if (hit) return hit;
      } catch { /* no window for this pid */ }
    }
  } catch { /* pgrep no match */ }
  // class 名での fallback 検索は意図的に持たない: 配信 VM にはゲーム以外の
  // Chromium（共有 overlay 等）も動いており、最大面積で選ぶと別の配信面を
  // 縮小してしまう。CDP ポートの cmdline を持つプロセスだけがゲーム窓の
  // 確実な証拠なので、見つからなければ null（呼び出し側はウィンドウ操作を
  // スキップする）に倒す。
  return null;
}

function runCommands(run, commands) {
  const results = [];
  for (const { cmd, args } of commands) {
    try {
      run(cmd, args);
      results.push({ cmd, ok: true });
    } catch (err) {
      results.push({ cmd, ok: false, error: err.message });
    }
  }
  return results;
}

// PiP 进入: CSS 注入 → ウィンドウ縮小移動 + above。それぞれ独立に
// best-effort で、どちらかが失敗してももう片方は実行する（片方だけの
// 中途半端より、確実に進められる側を進める。失敗は戻り値で報告する）。
export async function pipEnter({ page, winId, rect, display, xsh, css } = {}) {
  const out = { css: null, window: null };
  if (page) {
    try {
      out.css = await applyPipDom(page, { css });
    } catch (err) {
      out.css = { applied: false, error: err.message };
    }
  }
  if (winId && rect) {
    const run = xsh || defaultXsh(display || process.env.DISPLAY || ':0');
    out.window = runCommands(run, buildPipEnterCommands(winId, rect));
  }
  return out;
}

// PiP 復帰: CSS 除去 → 必ずフルサイズへ戻す。yield 非活性・異常終了からの
// 収束でも同じ経路を通るため、ここは例外を投げず必ずフルサイズを試みる。
export async function pipExit({ page, winId, display, xsh, restore = DEFAULT_RESTORE_RECT } = {}) {
  const out = { css: null, window: null };
  if (page) {
    try {
      out.css = await removePipDom(page);
    } catch (err) {
      out.css = { removed: false, error: err.message };
    }
  }
  if (winId) {
    const run = xsh || defaultXsh(display || process.env.DISPLAY || ':0');
    out.window = runCommands(run, buildPipExitCommands(winId, restore));
  }
  return out;
}

// yield 状態からあるべき姿を決定する純粋関数:
//   active かつ pip_mode=show かつ正当な pip_rect → {mode: 'pip', rect}
//   それ以外（非活性・hidden・壊れた rect）→ {mode: 'fullscreen'}
// fail-closed: 判断できないものはすべて fullscreen に倒す。
export function decidePipTarget(yieldState) {
  if (!yieldState || yieldState.active !== true) return { mode: 'fullscreen' };
  if (yieldState.pip_mode !== 'show') return { mode: 'fullscreen' };
  const rect = parsePipRect(yieldState.pip_rect || '');
  if (!rect) return { mode: 'fullscreen' };
  return { mode: 'pip', rect };
}
