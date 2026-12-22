// lib/pip_control.mjs — ADR 0009 (docich) 段階 3: 既存 kiosk Chromium ウィンドウの
// 右下 PiP / park-under-presenter 制御経路。
//
// 確定シーケンス（owner 指示 2026-12-20、隔離 Xvfb + xfwm4 で実測確認済み）:
//
//   PiP 移行（pip_mode=show, 例: 256x144 @ (992,560)。実矩形は呼び出し側が決める）:
//     1. wmctrl -i -r <win> -b remove,above,below（z-order 中立化）
//     2. wmctrl -i -r <win> -b remove,fullscreen
//     3. kiosk ウィンドウの WM_NORMAL_HINTS 最小幅 500px を緩和（app-mode では no-op）
//     4. xdotool windowsize <win> <w> <h> windowmove <win> <x> <y>
//        （app-mode は指定寸法どおり。kiosk 由来の既存窓も最小幅を緩和して同じ寸法）
//     5. CDP Emulation.setDeviceMetricsOverride({width,height,deviceScaleFactor:1,mobile:false})
//     6. yield 用 PiP CSS 適用（既定 100% 全体表示。SOREN_PIP_SCALE で上書き可）
//     7. wmctrl -i -r <win> -b add,above
//        （1 が失敗したときは above/below 併存を避けるため実行しない）
//
//   フル画面復帰（yield 終了・異常終了・再起動時を含む fail-closed ペア管理）:
//     1. yield CSS 解除 + CDP device metrics override 解除（必須ペア。
//        別セッションの残留 override も含めて解除する）
//     2. wmctrl -i -r <win> -b remove,above,below（z-order 中立化）
//     3. wmctrl -i -r <win> -b remove,maximized_vert,maximized_horz
//     4. xdotool windowmove <win> 0 0 windowsize <win> 1280 720（move→size の順）
//     5. xdotool windowmap <win>（minimized/unmapped からも復帰。map 済みでは no-op）
//     6. wmctrl -i -r <win> -b add,fullscreen
//        （2 が失敗したときは below 残留の最前面化を避けるため実行しない）
//
//   pip_mode=hidden（裏進行のみ）: park-under-presenter。
//     z-order 中立化後、below を map 前へ best-effort 適用し、fullscreen/maximized
//     を外して安全小窓 500x180@(100,150) へ移動、windowmap 後に below を確定する。
//     fullscreen は戻さない（fullscreen は WM に最前面化され得るため、yield 中に
//     配信面を奪わないよう通常ウィンドウのまま背面に置く）。復帰は上記の
//     フル画面復帰手順。
//
// 設計不変条件:
//   - 既定 OFF: yield 非活性なら収束先は常にフル画面で、中途半端なサイズや
//     CDP override の残留を禁止する（CSS 解除と clearDeviceMetricsOverride は
//     必須ペア）。
//   - CSS は <style id="soren-pip-override"> の注入だけで行い、要素の inline
//     style には一切触れない。復帰は style 要素の除去だけで完全復元する。
//   - viewport 単位で組み立てるため pip_rect の大きさが変わっても CSS の再注入は
//     要らない（viewport 追従）。既定は 100% 全体表示（上下左右の見切れなし）。

import { execFileSync } from 'node:child_process';

export const PIP_STYLE_ID = 'soren-pip-override';
// 既定は 1.0（100% 全体表示）。sorengame は縦方向ほぼ 0..100% を使うため、
// 1.5（150%）では上端の赤線と下端の底が見切れる（2026-12-20 本番実測）。
export const PIP_SCALE = 1.0;

// 環境変数 SOREN_PIP_SCALE を検証して倍率を返す（既定 1.0、許容範囲 1.0〜2.0）。
// 不正値は fail-closed で PIP_SCALE（1.0）へ戻す。
export function resolvePipScale(env = process.env) {
  const raw = env?.SOREN_PIP_SCALE;
  if (typeof raw !== 'string' && typeof raw !== 'number') return PIP_SCALE;
  const s = String(raw).trim();
  if (!/^\d+(?:\.\d+)?$/.test(s)) return PIP_SCALE;
  const n = Number(s);
  if (!Number.isFinite(n) || n < 1.0 || n > 2.0) return PIP_SCALE;
  return n;
}

// 復帰先の既定フルサイズ矩形（owner 指示の 1280x720 @ (0,0)）。
export const DEFAULT_RESTORE_RECT = Object.freeze({ w: 1280, h: 720, x: 0, y: 0 });

// 互換用途の PiP 矩形定数。現在の制御経路は状態ファイルまたは CLI 引数の
// 具体矩形だけを使い、この定数から暗黙の既定値を導かない。
export const DEFAULT_PIP_RECT = Object.freeze({ w: 256, h: 144, x: 992, y: 560 });

// hidden 配置の安全な小窓矩形。presenter 矩形 (0,90,960,540) の内側に留め、
// map 直後に共通 overlay やレールを覆わないようにする。
export const HIDDEN_PARK_RECT = Object.freeze({ w: 500, h: 180, x: 100, y: 150 });

// 盤面だけを残して隠す要素の既定セレクタ群。Unity 標準テンプレートの footer /
// loading bar / warning に加え、soviet_local.mjs が起動時に差し込む配信 stage
// （右レール・上下レールのパネル）と direct overlay の surface を畳む。
export const PIP_HIDE_SELECTORS = Object.freeze([
  '#unity-footer',
  '#unity-loading-bar',
  '#unity-warning',
  '.unity-footer',
  '#unity-build-title',
  '#soren-direct-stream-stage',
  'iframe[id^="soren-direct-stream-overlay-"]',
]);

// PiP 用 CSS。既定は 100% 全体表示（left:0vw top:0vh width:100vw height:100vh）で、
// 16:9 の盤面全体を歪み・見切れなく収める。viewport 単位なので任意の pip_rect に追従する。
// `#unity-container.unity-desktop` 込みのセレクタで Unity テンプレート既定の
// left:50%/top:50%/translate(-50%,-50%) 中央寄せを transform: none まで
// 確実にリセットする（!important は inline style にも勝つ）。
export function buildPipCss({ scale = PIP_SCALE, hideSelectors = PIP_HIDE_SELECTORS } = {}) {
  const overscan = (scale - 1) / 2; // 100% → 0 → 0vw/0vh, 150% → 0.25 → -25vw/-25vh
  const pct = scale * 100;
  const off = overscan * 100;
  const leftCss = off === 0 ? '0vw' : `-${off}vw`;
  const topCss = off === 0 ? '0vh' : `-${off}vh`;
  const hidden = hideSelectors.map((s) => `${s} { display: none !important; }`).join('\n');
  return `/* ${PIP_STYLE_ID}: ADR 0009 stage-3 yield PiP (${pct}% view) */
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
  left: ${leftCss} !important;
  top: ${topCss} !important;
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

// PiP 表示の幾何を数値で返す（検証・文書用の純粋関数）。
// 既定 1.0 の 320x180 なら canvas 320x180 が (0,0) に置かれ、全体が収まる。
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

// "256x144@992,560" / "256x144 @ (992,560)" を受理し {w,h,x,y} に正規化する。
// 不正なら null（fail-closed: 呼び出し側は PiP しない）。
//
// 画面内の汎用矩形だけを検証する。docich 側の右レール割付や帯制約はここへ
// 持ち込まず、1280x720 の配信画面に完全に収まる安全な矩形を受理する。
// kiosk 由来の既存ウィンドウは pipEnter が最小幅ヒントを緩和してから resize
// する（app-mode は元から小さい寸法を許容）。
const PIP_RECT_RE = /^\s*(\d+)\s*x\s*(\d+)\s*@\s*\(?\s*(-?\d+)\s*,\s*(-?\d+)\s*\)?\s*$/;
const SCREEN_W = 1280;
const SCREEN_H = 720;
const PIP_MIN_W = 64;
const PIP_MIN_H = 36;
const RESTORE_MIN_W = 16;
const RESTORE_MIN_H = 16;

function parseRectParts(raw) {
  if (typeof raw !== 'string') return null;
  const m = PIP_RECT_RE.exec(raw);
  if (!m) return null;
  const rect = {
    w: parseInt(m[1], 10),
    h: parseInt(m[2], 10),
    x: parseInt(m[3], 10),
    y: parseInt(m[4], 10),
  };
  if (!Object.values(rect).every(Number.isFinite)) return null;
  return rect;
}

export function parsePipRect(raw) {
  const rect = parseRectParts(raw);
  if (!rect) return null;
  if (rect.w < PIP_MIN_W || rect.h < PIP_MIN_H) return null;
  if (rect.x < 0 || rect.y < 0) return null;
  if (rect.x + rect.w > SCREEN_W) return null;
  if (rect.y + rect.h > SCREEN_H) return null;
  return rect;
}

// フル画面復帰先の矩形を検証する。復帰は常に原点 (0,0) へ行う必要があり、
// 画面内であっても非原点の矩形は PiP 矩形と混同しないよう拒否する。
export function parseRestoreRect(raw) {
  const rect = parseRectParts(raw);
  if (!rect) return null;
  if (rect.w < RESTORE_MIN_W || rect.h < RESTORE_MIN_H) return null;
  if (rect.x !== 0 || rect.y !== 0) return null;
  if (rect.x + rect.w > SCREEN_W) return null;
  if (rect.y + rect.h > SCREEN_H) return null;
  return rect;
}

// --- コマンド組み立て（純粋関数。実行は薄いラッパー） ---

// PiP ウィンドウ手順（確定シーケンスの X11 部分）:
//   1. above/below を両方外して z-order を中立化する
//   2. fullscreen を外す（kiosk/fullscreen のままでは resize/move が効かない）
//   3. WM_NORMAL_HINTS の最小寸法ヒントを緩和してから windowsize + windowmove を
//      1回の xdotool 呼び出しで連鎖する（実測確認済みの順序: size → move）
//   4. 最後に above を立て、コーナー presenter の下に潜らないようにする
export function buildPipEnterCommands(winId, rect) {
  return [
    { cmd: 'wmctrl', args: ['-i', '-r', String(winId), '-b', 'remove,above,below'] },
    { cmd: 'wmctrl', args: ['-i', '-r', String(winId), '-b', 'remove,fullscreen'] },
    buildRelaxMinSizeCommand(winId),
    {
      cmd: 'xdotool',
      args: [
        'windowsize', String(winId), String(rect.w), String(rect.h),
        'windowmove', String(winId), String(rect.x), String(rect.y),
      ],
    },
    { cmd: 'wmctrl', args: ['-i', '-r', String(winId), '-b', 'add,above'] },
  ];
}

// kiosk モードで起動した既存ウィンドウは WM_NORMAL_HINTS に最小幅 500px を
// 持つため、そのままでは 256x144 へ縮小できない（X11 が 500 幅へクランプし
// 余白部分を不透明なウィンドウが覆う）。最小寸法だけを 1x1 へ緩和する。
// 装飾除去と同じく Xlib を直接呼び、他のヒント（位置・重力など）は保つ。
export function buildRelaxMinSizeCommand(winId) {
  const script = String.raw`
import ctypes
import os
import sys


def fail():
    sys.exit(1)


if not os.environ.get('DISPLAY'):
    fail()
try:
    x11 = ctypes.CDLL('libX11.so.6')
except OSError:
    fail()


class SizeHints(ctypes.Structure):
    _fields_ = [
        ('flags', ctypes.c_long),
        ('x', ctypes.c_int),
        ('y', ctypes.c_int),
        ('width', ctypes.c_int),
        ('height', ctypes.c_int),
        ('min_width', ctypes.c_int),
        ('min_height', ctypes.c_int),
        ('max_width', ctypes.c_int),
        ('max_height', ctypes.c_int),
        ('width_inc', ctypes.c_int),
        ('height_inc', ctypes.c_int),
        ('min_aspect', ctypes.c_int * 2),
        ('max_aspect', ctypes.c_int * 2),
        ('base_width', ctypes.c_int),
        ('base_height', ctypes.c_int),
        ('win_gravity', ctypes.c_int),
    ]


x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
x11.XOpenDisplay.restype = ctypes.c_void_p
x11.XGetWMNormalHints.argtypes = [
    ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(SizeHints), ctypes.POINTER(ctypes.c_long),
]
x11.XSetWMNormalHints.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(SizeHints)]
x11.XFlush.argtypes = [ctypes.c_void_p]
x11.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
x11.XCloseDisplay.argtypes = [ctypes.c_void_p]

if len(sys.argv) < 2:
    fail()
try:
    win = int(sys.argv[1], 0)
except ValueError:
    fail()

dpy = x11.XOpenDisplay(None)
if not dpy:
    fail()
try:
    hints = SizeHints()
    supplied = ctypes.c_long()
    x11.XGetWMNormalHints(dpy, ctypes.c_ulong(win), ctypes.byref(hints), ctypes.byref(supplied))
    hints.flags |= 0x10  # PMinSize
    hints.min_width = 1
    hints.min_height = 1
    x11.XSetWMNormalHints(dpy, ctypes.c_ulong(win), ctypes.byref(hints))
    x11.XFlush(dpy)
    x11.XSync(dpy, 0)
finally:
    x11.XCloseDisplay(dpy)
`;
  return { cmd: 'python3', args: ['-c', script, String(winId)] };
}

// フル画面復帰の X11 部分（確定シーケンス）:
//   1. above/below を両方外して z-order を中立化する
//   2. maximized を外し、windowmove → windowsize の順で1回に連鎖する
//      （move→size。enter と順序が違う）
//   3. unmapped 窓を map し直し、fullscreen を戻す（kiosk 通常運用の状態）
// 呼び出し側の状態に関わらず常に同じフルサイズへ収束させる。
// yield 時の `--app=<gameOrigin>` 起動でも Chrome UI バーは 0px のままなので、
// 最後の `add,fullscreen` で本配信の 1280x720 へ戻る。DOM 側では pipExit が
// yield CSS を除去するだけで inline style を壊さないため、起動時に適用した
// dashboard stage/canvas レイアウトもそのまま復元される。
export function buildPipExitCommands(winId, restore = DEFAULT_RESTORE_RECT) {
  return [
    { cmd: 'wmctrl', args: ['-i', '-r', String(winId), '-b', 'remove,above,below'] },
    // 非 kiosk/minimized 起動からの復帰では maximized が残っていると
    // move/size を WM が無視し得る。fullscreen 再付与の前に必ず外す。
    { cmd: 'wmctrl', args: ['-i', '-r', String(winId), '-b', 'remove,maximized_vert,maximized_horz'] },
    {
      cmd: 'xdotool',
      args: [
        'windowmove', String(winId), String(restore.x), String(restore.y),
        'windowsize', String(winId), String(restore.w), String(restore.h),
      ],
    },
    // minimized/unmapped のまま解除された場合でも復帰を完了する。既に map 済みなら no-op。
    { cmd: 'xdotool', args: ['windowmap', String(winId)] },
    { cmd: 'wmctrl', args: ['-i', '-r', String(winId), '-b', 'add,fullscreen'] },
  ];
}

// pip_mode=hidden の park-under-presenter（確定シーケンス）:
//   まず above/below を両方外して z-order を中立化し、安全な小窓矩形へ移してから
//   map し、最後に below を確定する。below は map 前にも best-effort で立てるが、
//   WM が unmapped 窓への指定を落としても map 後の再適用で収束する。
// fullscreen は戻さない: fullscreen ウィンドウは WM に最前面化され得るため、
// yield 中の配信面を奪わないよう通常ウィンドウのまま背面に置く。
export function buildPipParkCommands(winId, rect = HIDDEN_PARK_RECT) {
  return [
    { cmd: 'wmctrl', args: ['-i', '-r', String(winId), '-b', 'remove,above,below'] },
    { cmd: 'wmctrl', args: ['-i', '-r', String(winId), '-b', 'add,below'] },
    { cmd: 'wmctrl', args: ['-i', '-r', String(winId), '-b', 'remove,fullscreen'] },
    { cmd: 'wmctrl', args: ['-i', '-r', String(winId), '-b', 'remove,maximized_vert,maximized_horz'] },
    {
      cmd: 'xdotool',
      args: [
        'windowsize', String(winId), String(rect.w), String(rect.h),
        'windowmove', String(winId), String(rect.x), String(rect.y),
      ],
    },
    { cmd: 'xdotool', args: ['windowmap', String(winId)] },
    { cmd: 'wmctrl', args: ['-i', '-r', String(winId), '-b', 'add,below'] },
  ];
}

// CDP メトリクス override のパラメータ。enter 時に window resize/move と
// ペアで適用し、exit 時は CSS 解除とともに clear する（必須ペア）。
export function pipMetricsOverride(rect) {
  return {
    width: rect.w,
    height: rect.h,
    deviceScaleFactor: 1,
    mobile: false,
  };
}

// CDP page に PiP CSS を注入する。style 要素の追加だけで inline style には
// 触れないため、除去すれば元レイアウトへ完全復元する。冪等（再注入は置き換え）。
export async function applyPipDom(page, { css, scale } = {}) {
  const cssText = css ?? buildPipCss({ scale: scale ?? resolvePipScale() });
  return page.evaluate(({ id, cssText }) => {
    document.getElementById(id)?.remove();
    const el = document.createElement('style');
    el.id = id;
    el.textContent = cssText;
    document.head.appendChild(el);
    return { applied: true, canvasPresent: Boolean(document.getElementById('unity-canvas')) };
  }, { id: PIP_STYLE_ID, cssText });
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

// 通常ステージ表示では #unity-container が固定の 960x540 を持ち、
// その内側の #unity-canvas も同じ寸法で表示する契約。ただし Unity 標準
// テンプレートの resize ハンドラはウィンドウ寸法で canvas の inline
// width/height を上書きするため、PiP 解除で viewport が 1280x720 に戻ると
// canvas だけが 1280x720 になり、960x540 の container 内で左上寄りに
// 切り取られてズレる（2026-12-22 本番再現）。container の固定寸法を
// 正本として canvas を戻し、テンプレートの resize ハンドラより後に登録した
// guard で以後の resize でもステージ寸法を維持する。
export async function restoreStageCanvasBox(page) {
  if (!page) return { applied: false, reason: 'no-page' };
  return page.evaluate(() => {
    const readStage = () => {
      const container = document.getElementById('unity-container');
      const canvas = document.getElementById('unity-canvas');
      if (!container || !canvas) return null;
      const width = container.style.width;
      const height = container.style.height;
      if (!/^\d+(?:\.\d+)?px$/.test(width) || !/^\d+(?:\.\d+)?px$/.test(height)) {
        return null;
      }
      return { canvas, width, height };
    };
    const apply = () => {
      const stage = readStage();
      if (!stage) return false;
      stage.canvas.style.width = stage.width;
      stage.canvas.style.height = stage.height;
      return true;
    };
    const applied = apply();
    if (applied && !window.__sorenStageCanvasBoxGuard) {
      window.__sorenStageCanvasBoxGuard = () => apply();
      window.addEventListener('resize', window.__sorenStageCanvasBoxGuard);
    }
    if (!applied) return { applied: false, reason: 'not-staged' };
    const canvas = document.getElementById('unity-canvas');
    return { applied: true, width: canvas.style.width, height: canvas.style.height };
  });
}

// CDP メトリクス override の set/clear。client は playwright の CDPSession
// 互換（send(method, params)）で、テストでは fake を差し込む。
export async function setMetricsOverride(client, rect) {
  await client.send('Emulation.setDeviceMetricsOverride', pipMetricsOverride(rect));
  return { applied: true };
}

// CDP の Emulation override は、設定した CDP セッションが detach / 切断された
// 後もページへ残る（別セッションからの clearDeviceMetricsOverride は効かない）。
// PiP は enter と exit が別プロセス・別セッションになるため、そのまま clear すると
// PiP 終了後もページの viewport が PiP 寸法のまま固定され、メイン画面のゲームが
// ズレる。復帰先の寸法でこのセッションにも override を一旦張り直してから同じ
// セッションで clear することで、残留 override を確実に解除し、実ウィンドウへの
// 追従へ戻す。rect は復帰先（fullscreen なら restore 矩形、park なら park 矩形）。
export async function clearMetricsOverride(client, rect = DEFAULT_RESTORE_RECT) {
  if (rect && Number.isFinite(rect.w) && Number.isFinite(rect.h) && rect.w > 0 && rect.h > 0) {
    await client.send('Emulation.setDeviceMetricsOverride', pipMetricsOverride(rect));
  }
  await client.send('Emulation.clearDeviceMetricsOverride');
  return { cleared: true };
}

// --- yield 中の動的 FPS 制限（段階 3 追加要件） ---
// yield 移行時（show / hidden 共通）に render fps を落として裏進行の CPU を
// 削り、フル画面復帰・異常終了時は必ず起動時 FPS へ戻すペア管理。
// browser_frame_limiter が未導入（renderFps<=0）なら切替口自体が存在せず
// no-op になる＝無制限の現行挙動と同じで退行しない。

export const DEFAULT_YIELD_RENDER_FPS = 3;

// 環境変数 SOREN_YIELD_RENDER_FPS で変更可能。不正値は既定 3 へ倒す。
export function yieldRenderFps(env = process.env) {
  const n = Number(env.SOREN_YIELD_RENDER_FPS);
  return Number.isFinite(n) && n > 0 ? n : DEFAULT_YIELD_RENDER_FPS;
}

// page 内の切替口を叩く薄いラッパー。fps=0 で起動時 FPS へ復元。
// limiter 未導入では applied:false（エラーではない）。
export async function setRenderFps(page, fps) {
  return page.evaluate((target) => {
    if (typeof window.__sorenSetRenderFps !== 'function') {
      return { applied: false, reason: 'limiter-absent' };
    }
    return { applied: true, fps: window.__sorenSetRenderFps(target) };
  }, fps);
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

function parseValidPort(raw) {
  if (typeof raw === 'number') {
    return Number.isInteger(raw) && raw >= 1 && raw <= 65535 ? raw : null;
  }
  if (typeof raw === 'string' && /^\d+$/.test(raw.trim())) {
    const n = Number(raw.trim());
    return Number.isInteger(n) && n >= 1 && n <= 65535 ? n : null;
  }
  return null;
}

// tmp/cdp_endpoint.json の内容と環境変数から CDP 接続先 URL とポートを一体で解決する。
// connectOverCDP と findGameWindowId が別ポートを参照する事故（例: 本番 9322 に対し
// findGameWindowId だけ既定 9222 を探して winId=null になる）を防ぐ。
export function resolveCdpEndpoint(endpointData, env = process.env) {
  const fallbackPort = parseValidPort(env?.SOREN_CDP_PORT) ?? 9222;
  let data = null;
  if (typeof endpointData === 'string') {
    try {
      const parsed = JSON.parse(endpointData);
      if (parsed && typeof parsed === 'object') data = parsed;
    } catch { /* fall through */ }
  } else if (endpointData && typeof endpointData === 'object') {
    data = endpointData;
  }
  if (!data) {
    return { url: `http://localhost:${fallbackPort}`, port: fallbackPort };
  }

  const rawUrl = typeof data.url === 'string' ? data.url.trim() : '';
  let url = '';
  let urlPort = null;
  if (rawUrl) {
    try {
      const parsedUrl = new URL(rawUrl);
      if (parsedUrl.protocol === 'http:' || parsedUrl.protocol === 'https:' || parsedUrl.protocol === 'ws:' || parsedUrl.protocol === 'wss:') {
        url = rawUrl;
        urlPort = parseValidPort(parsedUrl.port);
      }
    } catch { /* ignore invalid url */ }
  }
  const explicitPort = parseValidPort(data.port);
  const port = urlPort ?? explicitPort ?? fallbackPort;
  return { url: url || `http://localhost:${port}`, port };
}

// ゲームの Chromium ウィンドウ ID を探す。CDP ポートの cmdline を持つ
// プロセスの PID から辿る。class 名での fallback 検索は意図的に持たない:
// 配信 VM にはゲーム以外の Chromium（共有 overlay 等）も動いており、
// 最大面積で選ぶと別の配信面を縮小してしまう。見つからなければ null。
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

async function cdpClient(page) {
  if (!page) return null;
  const ctx = page.context();
  return ctx.newCDPSession(page);
}

// PiP 移行の確定シーケンス全体（X11 + CDP + CSS を1つの順序で実行）:
//   remove,above,below → remove,fullscreen → windowsize+windowmove →
//   CDP override → CSS → FPS → add,above
// 各部分は best-effort で失敗を戻り値へ記録する。ただし z-order 中立化に
// 失敗したときだけ、above/below 併存を避けるため終端の add,above を止める。
export async function pipEnter({ page, winId, rect, display, xsh, css } = {}) {
  const out = { steps: [] };
  const run = xsh || defaultXsh(display || process.env.DISPLAY || ':0');
  const push = (step, ok, extra = {}) => out.steps.push({ step, ok, ...extra });

  // 1-4. above/below の中立化 → fullscreen 解除 → 最小寸法ヒント緩和 →
  //      windowsize+windowmove（連鎖）
  // 中立化に失敗したまま add,above すると below 残留と併存し得るため、
  // 最後の above 付与だけ fail-closed で止める。他の teardown は best-effort で継続する。
  let zorderResetFailed = false;
  if (winId) {
    const [zorderReset, unfullscreen, relaxMinSize, sizeMove] = buildPipEnterCommands(winId, rect).slice(0, 4);
    try {
      run(zorderReset.cmd, zorderReset.args);
      push('remove,above,below', true);
    } catch (err) {
      zorderResetFailed = true;
      push('remove,above,below', false, { error: err.message });
    }
    try {
      run(unfullscreen.cmd, unfullscreen.args);
      push('remove,fullscreen', true);
    } catch (err) {
      push('remove,fullscreen', false, { error: err.message });
    }
    try {
      run(relaxMinSize.cmd, relaxMinSize.args);
      push('relax-min-size', true);
    } catch (err) {
      push('relax-min-size', false, { error: err.message });
    }
    try {
      run(sizeMove.cmd, sizeMove.args);
      push('windowsize+windowmove', true);
    } catch (err) {
      push('windowsize+windowmove', false, { error: err.message });
    }
  }

  // 4. CDP Emulation.setDeviceMetricsOverride
  let client = null;
  if (page) {
    try {
      client = await cdpClient(page);
      await setMetricsOverride(client, rect);
      push('cdp.setDeviceMetricsOverride', true);
    } catch (err) {
      push('cdp.setDeviceMetricsOverride', false, { error: err.message });
    }
  }

  // 5. yield 用 PiP CSS（既定 100% 全体表示。SOREN_PIP_SCALE で上書き可）
  if (page) {
    try {
      await applyPipDom(page, { css });
      push('css.apply', true);
    } catch (err) {
      push('css.apply', false, { error: err.message });
    }

    // 5b. yield 中の動的 FPS 制限（pipExit の fps.restore と必須ペア）
    try {
      await setRenderFps(page, yieldRenderFps());
      push('fps.set', true);
    } catch (err) {
      push('fps.set', false, { error: err.message });
    }
  }

  // 6. above。z-order 中立化に失敗しているときは above/below 併存を防ぐため付与しない。
  if (winId) {
    if (zorderResetFailed) {
      push('add,above', false, { error: 'zorder-reset-failed' });
    } else {
      const above = buildPipEnterCommands(winId, rect).at(-1);
      try {
        run(above.cmd, above.args);
        push('add,above', true);
      } catch (err) {
        push('add,above', false, { error: err.message });
      }
    }
  }
  if (client) await client.detach().catch(() => {});
  return out;
}

// フル画面復帰の確定シーケンス全体:
//   CSS 解除 + CDP clear（必須ペア）→ remove,above,below → maximized 解除 →
//   windowmove+windowsize → windowmap → add,fullscreen。yield 非活性・異常終了からの
//   収束でも同じ経路を通り、例外を投げず必ずフル画面を試みる。z-order 中立化に
//   失敗したときだけ、below 残留の最前面化を避けて終端の add,fullscreen を止める。
export async function pipExit({ page, winId, display, xsh, restore = DEFAULT_RESTORE_RECT } = {}) {
  const out = { steps: [] };
  const run = xsh || defaultXsh(display || process.env.DISPLAY || ':0');
  const push = (step, ok, extra = {}) => out.steps.push({ step, ok, ...extra });

  // 1. CSS 解除 + CDP clear（必須ペア: 片方だけ残さない）
  let client = null;
  if (page) {
    try {
      await removePipDom(page);
      push('css.remove', true);
    } catch (err) {
      push('css.remove', false, { error: err.message });
    }
    try {
      client = await cdpClient(page);
      await clearMetricsOverride(client, restore);
      push('cdp.clearDeviceMetricsOverride', true);
    } catch (err) {
      push('cdp.clearDeviceMetricsOverride', false, { error: err.message });
    }
    // yield FPS 制限の復元（enter/park の fps.set と必須ペア。fps=0 は
    // 起動時 FPS への復元を意味する）
    try {
      await setRenderFps(page, 0);
      push('fps.restore', true);
    } catch (err) {
      push('fps.restore', false, { error: err.message });
    }
  }

  // 2-6. above/below の中立化 → maximized 解除 → windowmove+windowsize →
  // windowmap → add,fullscreen。中立化失敗時は below 残留のまま fullscreen を
  // 最前面化しないよう、最後の add,fullscreen だけ fail-closed で止める。
  if (winId) {
    let zorderResetFailed = false;
    for (const { cmd, args } of buildPipExitCommands(winId, restore)) {
      const label = args.join(' ').replace(String(winId), '<win>');
      if (args.includes('add,fullscreen') && zorderResetFailed) {
        push(label, false, { error: 'zorder-reset-failed' });
        continue;
      }
      try {
        run(cmd, args);
        push(label, true);
      } catch (err) {
        if (args.includes('remove,above,below')) zorderResetFailed = true;
        push(label, false, { error: err.message });
      }
    }
  }
  // 6. ステージ表示の canvas を container の固定寸法へ戻す。Unity テンプレートの
  // resize ハンドラが viewport 復帰時に canvas を 1280x720 へ上書きするため、
  // CSS/CDP と X11 復帰の後に再確定する。
  if (page) {
    try {
      const restored = await restoreStageCanvasBox(page);
      push('stage.restore', true,
           restored && restored.applied === false
             ? { skipped: restored.reason || 'not-staged' } : {});
    } catch (err) {
      push('stage.restore', false, { error: err.message });
    }
  }
  if (client) await client.detach().catch(() => {});
  return out;
}

// pip_mode=hidden の park-under-presenter。DOM は pip と同じクロップ CSS を
// 適用したまま CDP override を外し、ウィンドウは安全な小窓へ移して below で
// 背面に隠す。fullscreen は戻さない。winId が無い場合は DOM 側だけ収束する。
export async function pipPark({ page, winId, display, xsh, rect, restore, fps = yieldRenderFps() } = {}) {
  const out = { steps: [] };
  const run = xsh || defaultXsh(display || process.env.DISPLAY || ':0');
  const push = (step, ok, extra = {}) => out.steps.push({ step, ok, ...extra });
  const parkRect = rect || restore || HIDDEN_PARK_RECT;

  // hidden でもクロップ CSS を張り、show/hidden 間の遷移でレイアウト差を残さない。
  // CDP override だけは hidden では使わないため必ず clear する。
  let client = null;
  if (page) {
    try {
      await applyPipDom(page);
      push('css.apply', true);
    } catch (err) {
      push('css.apply', false, { error: err.message });
    }
    try {
      client = await cdpClient(page);
      await clearMetricsOverride(client, parkRect);
      push('cdp.clearDeviceMetricsOverride', true);
    } catch (err) {
      push('cdp.clearDeviceMetricsOverride', false, { error: err.message });
    }
    // park も yield 状態なので FPS 制限は維持する（復元は pipExit だけ）。
    // pip から park への遷移でも同じ値で冪等。
    try {
      await setRenderFps(page, fps);
      push('fps.set', true);
    } catch (err) {
      push('fps.set', false, { error: err.message });
    }
  }

  if (winId) {
    let zorderResetFailed = false;
    for (const { cmd, args } of buildPipParkCommands(winId, parkRect)) {
      const label = args.join(' ').replace(String(winId), '<win>');
      if (args.includes('add,below') && zorderResetFailed) {
        push(label, false, { error: 'zorder-reset-failed' });
        continue;
      }
      try {
        run(cmd, args);
        push(label, true);
      } catch (err) {
        if (args.includes('remove,above,below')) zorderResetFailed = true;
        push(label, false, { error: err.message });
      }
    }
  }
  if (client) await client.detach().catch(() => {});
  return out;
}

// yield 状態からあるべき姿を決定する純粋関数:
//   非活性 → fullscreen（通常の配信面へ完全復帰）
//   活性 + pip_mode=show + 正当な pip_rect → pip
//   活性 + それ以外（hidden 既定・壊れた rect）→ hidden（park-under-presenter）
// fail-closed: 判断できないものは hidden/fullscreen の安全側に倒す。
export function decidePipTarget(yieldState) {
  if (!yieldState || yieldState.active !== true) return { mode: 'fullscreen' };
  if (yieldState.pip_mode === 'show') {
    const rect = parsePipRect(yieldState.pip_rect || '');
    if (rect) return { mode: 'pip', rect };
  }
  return { mode: 'hidden' };
}
