// lib/yield_startup.mjs — ADR 0009 Blocker 2: yield 活性中の新規起動を
// 「最初からレールに触れない小窓」で行い、読み込み後に yield 形状へ収束させる。
//
// 既存 pip_control.ensure は activate/deactivate 時にだけ呼ばれるため、yield 活性中に
// soviet_local がクラッシュ再起動すると、新規 kiosk Chromium が数秒間だけ共通 overlay の
// 右・下部レールを覆った。起動経路自身が状態ファイルを読み、kiosk map を避けることが
// 構造的な防衛になる。初期矩形は presenter 内側 (0,90,960,540) へ十分な余裕を持って
// 収まる 500x180@(100,150) に固定し、装飾込みでもレールへ 1px も出ないようにする。

import { execFileSync } from 'node:child_process';

import {
  applyPipDom,
  buildPipParkCommands,
  buildRelaxMinSizeCommand,
  decidePipTarget,
  HIDDEN_PARK_RECT,
  setMetricsOverride,
  setRenderFps,
  yieldRenderFps,
} from './pip_control.mjs';
import { broadcastYieldStateFile } from './broadcast_yield.mjs';

// presenter 矩形 (0,90,960,540) の内側。右レール x>=960、下レール y>=630、
// 左端・上端の共通表示域にも触れないよう四方向へ余裕を残す。
export const YIELD_SAFE_LAUNCH_RECT = HIDDEN_PARK_RECT;

export function resolveYieldStateFile(rootDir, env = process.env) {
  const configured = broadcastYieldStateFile(env);
  if (configured.startsWith('/')) return configured;
  return `${rootDir.replace(/\/$/, '')}/${configured}`;
}

// launch 時に必要な判断だけを行う純粋関数。state は readBroadcastYieldState() が
// 返す活性状態（非活性なら null）。壊れた pip_rect は decidePipTarget と同じく
// hidden へ倒し、show のつもりでレールへ出る事故を防ぐ。
export function decideYieldStartupLaunch(state) {
  const target = decidePipTarget(state);
  if (target.mode === 'fullscreen') {
    return { active: false, kiosk: true, target, launchArgs: [] };
  }
  return {
    active: true,
    kiosk: false,
    target,
    launchArgs: [
      `--window-size=${YIELD_SAFE_LAUNCH_RECT.w},${YIELD_SAFE_LAUNCH_RECT.h}`,
      `--window-position=${YIELD_SAFE_LAUNCH_RECT.x},${YIELD_SAFE_LAUNCH_RECT.y}`,
      // プロファイルへ残った maximized/fullscreen 配置が size/position 指定を
      // 打ち消しても、最初の map でレールを覆わないようにする保険。収束時に
      // 最終矩形を設定してから windowmap で可視化する。
      '--start-minimized',
    ],
  };
}

export const DEFAULT_GAME_VIEWPORT = Object.freeze({ width: 1280, height: 720 });

// `WxH` / `W,H` 形式の viewport 指定を fail-closed で解釈する純粋関数。
// 未指定・壊れた値・範囲外は既定 1280x720 へ倒し、本線の挙動を変えない。
// 内部解像度 (Unity canvas) はこの値に影響されない。
export function parseViewportSpec(raw, fallback = DEFAULT_GAME_VIEWPORT) {
  const fallbackRect = {
    width: Number(fallback?.width) || DEFAULT_GAME_VIEWPORT.width,
    height: Number(fallback?.height) || DEFAULT_GAME_VIEWPORT.height,
  };
  const text = String(raw ?? '').trim();
  const match = text.match(/^(\d{2,5})\s*[xX,]\s*(\d{2,5})$/);
  if (!match) return fallbackRect;
  const width = Number(match[1]);
  const height = Number(match[2]);
  if (!Number.isFinite(width) || !Number.isFinite(height)) return fallbackRect;
  if (width < 320 || width > 3840 || height < 180 || height > 2160) return fallbackRect;
  return { width: Math.round(width), height: Math.round(height) };
}

// Chromium 起動モードの純粋判定。yield 活性時の Linux headed 起動は kiosk ではなく
// `--app=<gameOrigin>` を使う。app モードはタブバー/アドレスバーを出さず、
// Playwright viewport エミュレーション（null）と組み合わせるとウィンドウを
// 起動引数の小矩形へ留められる。kiosk と appMode は排他で、viewport:null と
// deviceScaleFactor:undefined も必ずペアにする。
export function decideChromeLaunchMode({
  platform,
  headless,
  kioskRequested,
  appModeRequested,
  yieldActive,
  gameOrigin,
  viewportSize,
} = {}) {
  const linuxHeaded = platform === 'linux' && !headless;
  const kiosk = linuxHeaded && Boolean(kioskRequested) && !yieldActive;
  const appMode = linuxHeaded && (Boolean(yieldActive) || Boolean(appModeRequested));
  if (appMode && !gameOrigin) {
    throw new Error('yield app-mode launch requires gameOrigin');
  }
  const appArg = appMode ? `--app=${gameOrigin}` : null;
  const parsedViewport = parseViewportSpec(
    viewportSize && typeof viewportSize === 'object'
      ? `${viewportSize.width},${viewportSize.height}`
      : viewportSize,
  );
  const viewport = (kiosk || appMode) ? null : parsedViewport;
  const deviceScaleFactor = viewport === null ? undefined : 1;
  // yield app-mode でも Linux 配信の dashboard stage は必要。stage だけは
  // 「要求された kiosk 配信か」で決め、実際に --kiosk を付けたかでは決めない。
  const stageLayoutKiosk = linuxHeaded && Boolean(kioskRequested);
  const fullscreenCanvasKiosk = kiosk;
  return { kiosk, appMode, appArg, viewport, deviceScaleFactor, stageLayoutKiosk, fullscreenCanvasKiosk };
}

export function isBlankStartupUrl(raw) {
  const url = String(raw ?? '').replace(/\/$/, '');
  return url === ''
    || url === 'about:blank'
    || url === 'chrome://newtab'
    || url === 'chrome://new-tab-page';
}

// 起動直後の Chromium page を URL だけで分類する純粋関数。app-mode では
// `--app=<gameOrigin>` の page と残存 blank page が一時的に混在し得るため、
// URL 文字列表現ではなく origin 一致だけを game とみなす。パース不能な URL は
// game/blank に寄せず other へ倒す（fail-closed）。
export function classifyStartupPages(urls, gameOrigin) {
  const out = { game: [], blank: [], other: [] };
  let expectedOrigin = null;
  try {
    expectedOrigin = new URL(gameOrigin).origin;
  } catch {
    expectedOrigin = null;
  }
  for (const [index, raw] of (urls || []).entries()) {
    const url = String(raw ?? '');
    if (isBlankStartupUrl(url)) {
      out.blank.push(index);
      continue;
    }
    try {
      if (expectedOrigin && new URL(url).origin === expectedOrigin) out.game.push(index);
      else out.other.push(index);
    } catch {
      out.other.push(index);
    }
  }
  return out;
}

// resolveStartupPage の判定本体（純関数）。
// game 確定時は未知オリジン（other）の混在も fail-closed で拒否する。
export function decideStartupPageAction(urls, gameOrigin, { timedOut = false } = {}) {
  const classes = classifyStartupPages(urls, gameOrigin);
  if (classes.game.length > 1) {
    return { action: 'fail', reason: `ambiguous startup pages: ${classes.game.length} game-origin pages`, classes };
  }
  if (classes.game.length === 1) {
    if (classes.other.length > 0) {
      return { action: 'fail', reason: `unexpected startup page URL count=${classes.other.length}`, classes };
    }
    return { action: 'select', index: classes.game[0], closeBlankIndexes: classes.blank, classes };
  }
  if (classes.blank.length > 1) {
    return { action: 'fail', reason: `ambiguous startup pages: ${classes.blank.length} blank pages`, classes };
  }
  if (!timedOut) {
    return { action: 'wait', classes };
  }
  if (classes.other.length > 0) {
    return { action: 'fail', reason: `unexpected startup page URL count=${classes.other.length}`, classes };
  }
  if (classes.blank.length === 1) {
    return { action: 'select', index: classes.blank[0], closeBlankIndexes: [], classes };
  }
  return { action: 'fail', reason: 'startup game page did not appear', classes };
}

// page.goto 後の確定判定（純関数）。選択済み page が唯一の game origin であり、
// 未知オリジンが混在していない場合のみ成功とする（fail-closed）。
export function decidePostGotoPageAction(urls, gameOrigin, selectedIndex) {
  const classes = classifyStartupPages(urls, gameOrigin);
  if (classes.game.length > 1) {
    return { action: 'fail', reason: `ambiguous startup pages after navigation: ${classes.game.length} game-origin pages`, classes };
  }
  if (classes.other.length > 0) {
    return { action: 'fail', reason: `unexpected startup page URL count after navigation=${classes.other.length}`, classes };
  }
  if (classes.game.length !== 1 || classes.game[0] !== selectedIndex) {
    return { action: 'fail', reason: 'selected startup page did not resolve to game origin after navigation', classes };
  }
  return { action: 'ok', closeBlankIndexes: classes.blank, classes };
}

// canvas/stage レイアウトの純粋判定。dashboard stage は Linux headed で
// kiosk 配信が要求されている限り yield app-mode でも維持する。一方、実際に
// kiosk fullscreen で起動したときだけ canvas は window サイズ追従にし、
// それ以外（macOS・headless・kiosk=0・yield app-mode の非 stage）では
// 従来の 1280x720 固定へ倒す。
export function decideGameStageLayout({ stageEnabled, stageLayoutKiosk, fullscreenCanvasKiosk, appMode } = {}) {
  const staged = Boolean(stageLayoutKiosk && stageEnabled);
  const canvasSizing = staged ? 'stage' : ((fullscreenCanvasKiosk || appMode) ? 'window' : 'fixed-1280x720');
  return { staged, canvasSizing };
}

// xfwm4 で装飾を外す Motif hints。flags=0x2 (decorations 指定) + decorations=0。
// xprop の `-f _MOTIF_WM_HINTS 32c` はプロパティ型が CARDINAL になり xfwm4 に
// 無視されるため、Xlib へ ctypes で直接入り、型 atom も _MOTIF_WM_HINTS に揃えて
// 5 個の 32bit/ulong (flags, functions, decorations, input_mode, status) を書く。
// XChangeProperty(format=32) の data は Xlib 規約どおり long 配列を使う。
export function buildRemoveDecorationsCommand(winId) {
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

x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
x11.XOpenDisplay.restype = ctypes.c_void_p
x11.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
x11.XInternAtom.restype = ctypes.c_ulong
x11.XChangeProperty.argtypes = [
    ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong,
    ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_int,
]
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
    atom = x11.XInternAtom(dpy, b'_MOTIF_WM_HINTS', 0)
    if atom == 0:
        fail()
    values = (ctypes.c_ulong * 5)(2, 0, 0, 0, 0)
    x11.XChangeProperty(
        dpy,
        ctypes.c_ulong(win),
        ctypes.c_ulong(atom),
        ctypes.c_ulong(atom),
        32,
        0,
        ctypes.cast(values, ctypes.c_void_p),
        5,
    )
    x11.XFlush(dpy)
    x11.XSync(dpy, 0)
finally:
    x11.XCloseDisplay(dpy)
`;
  return { cmd: 'python3', args: ['-c', script, String(winId)] };
}

function windowGeometryCommands(winId, rect) {
  return [
    // 最大化が残っていると windowsize/windowmove を WM が無視し得るため、
    // fullscreen だけでなく maximized 状態も先に外す。
    { cmd: 'wmctrl', args: ['-i', '-r', String(winId), '-b', 'remove,fullscreen'] },
    { cmd: 'wmctrl', args: ['-i', '-r', String(winId), '-b', 'remove,maximized_vert,maximized_horz'] },
    {
      cmd: 'xdotool',
      args: [
        'windowsize', String(winId), String(rect.w), String(rect.h),
        'windowmove', String(winId), String(rect.x), String(rect.y),
      ],
    },
    // --start-minimized で unmapped のまま収束した窓を、最終矩形へ移した後にだけ可視化する。
    // 既に map 済みなら XMapWindow は no-op 相当なので、flag 非対応環境でも退行しない。
    { cmd: 'xdotool', args: ['windowmap', String(winId)] },
  ];
}

// yield 起動直後の hidden 配置。pipPark と同じ列へ揃え、起動後に overlay より
// 新しく map されたウィンドウでも below へ確定させてレールを覆わないようにする。
export function buildHiddenStartupParkCommands(winId, rect = YIELD_SAFE_LAUNCH_RECT) {
  return buildPipParkCommands(winId, rect);
}

// show の起動時配置。既存 pipEnter と最終矩形/above は同じだが、minimized 起動を
// 最終矩形へ動かしてから可視化し、最大化残留も外す点が異なる。above/below は
// 先に中立化し、終端の above と below の併存を防ぐ。
export function buildShowStartupEnterCommands(winId, rect) {
  const [removeFullscreen, removeMaximized, sizeMove, windowMap] = windowGeometryCommands(winId, rect);
  return [
    { cmd: 'wmctrl', args: ['-i', '-r', String(winId), '-b', 'remove,above,below'] },
    removeFullscreen,
    removeMaximized,
    // kiosk 由来の起動では最小幅 500px が残り、144x81 等の小矩形へ
    // 縮められない。pipEnter と同じく size/move の前に緩和する。
    buildRelaxMinSizeCommand(winId),
    sizeMove,
    windowMap,
    { cmd: 'wmctrl', args: ['-i', '-r', String(winId), '-b', 'add,above'] },
  ];
}

function defaultXsh(display) {
  return (cmd, args) => execFileSync(cmd, args, {
    env: { ...process.env, DISPLAY: display },
    encoding: 'utf8',
    stdio: ['ignore', 'pipe', 'pipe'],
    timeout: 5000,
  }).trim();
}

function pushStep(out, step, ok, extra = {}) {
  out.steps.push({ step, ok, ...extra });
}

// yield 起動の startup convergence。起動直後の小窓はレールに触れないため、
// ここでは急いで fullscreen を剥がす必要がない。順序は owner 要件どおり:
//   1. 装飾除去
//   2. show のときだけ target.rect への CDP pip_rect override
//   3. yield 用 PiP CSS（既定 100% 全体表示。hidden でも注入し、後続 show への遷移を無痕跡にする）
//   4. yield FPS 制限
//   5. hidden は presenter 内側の小窓に留め、show はこの収束後にだけ pip_rect+above
// DOM 側を先に収束させてから最終位置へ動かすため、show の可視 PiP には未収束 frame が出ない。
// winId を解決できない show は X11 で誤ったウィンドウへ送らないよう hidden へ降格し、
// CDP override は送らず CSS/FPS だけを適用する（degraded を返す）。
export async function convergeYieldStartup({
  page,
  winId,
  target,
  display,
  xsh,
  css,
  fps = yieldRenderFps(),
} = {}) {
  const out = { steps: [] };
  const run = xsh || defaultXsh(display || process.env.DISPLAY || ':0');
  let effectiveTarget = target;
  if (!winId && target?.mode === 'pip') {
    effectiveTarget = { mode: 'hidden' };
    pushStep(out, 'winId.resolve', false, { reason: 'unresolved' });
    out.degraded = 'win-id-unresolved';
  }

  if (winId) {
    const decoration = buildRemoveDecorationsCommand(winId);
    try {
      run(decoration.cmd, decoration.args);
      pushStep(out, 'decorations.remove', true);
    } catch (err) {
      pushStep(out, 'decorations.remove', false, { error: err.message });
    }
  }

  let client = null;
  if (page && effectiveTarget?.mode === 'pip') {
    try {
      client = await page.context().newCDPSession(page);
      await setMetricsOverride(client, effectiveTarget.rect);
      pushStep(out, 'cdp.setDeviceMetricsOverride', true);
    } catch (err) {
      pushStep(out, 'cdp.setDeviceMetricsOverride', false, { error: err.message });
    }
  }

  if (page) {
    try {
      await applyPipDom(page, { css });
      pushStep(out, 'css.apply', true);
    } catch (err) {
      pushStep(out, 'css.apply', false, { error: err.message });
    }
    try {
      await setRenderFps(page, fps);
      pushStep(out, 'fps.set', true);
    } catch (err) {
      pushStep(out, 'fps.set', false, { error: err.message });
    }
  }

  if (winId) {
    const isPip = effectiveTarget?.mode === 'pip';
    const commands = isPip
      ? buildShowStartupEnterCommands(winId, effectiveTarget.rect)
      : buildHiddenStartupParkCommands(winId);
    let zorderResetFailed = false;
    for (const { cmd, args } of commands) {
      const prefix = isPip ? 'pip' : 'park';
      // z-order 中立化と各状態遷移を明示ラベルへ対応付ける。
      const label = args.includes('remove,above,below') ? `${prefix}.remove,above,below`
        : args.includes('add,above') ? `${prefix}.add,above`
          : args.includes('add,below') ? `${prefix}.add,below`
            : args.includes('remove,fullscreen') ? `${prefix}.remove,fullscreen`
              : args.includes('remove,maximized_vert,maximized_horz') ? `${prefix}.remove,maximized`
                : args.includes('windowmap') ? `${prefix}.windowmap`
                  : (cmd === 'python3' && args.some((a) => String(a).includes('XSetWMNormalHints'))) ? `${prefix}.relax-min-size`
                    : `${prefix}.window`;
      if ((args.includes('add,above') || args.includes('add,below')) && zorderResetFailed) {
        pushStep(out, label, false, { error: 'zorder-reset-failed' });
        continue;
      }
      try {
        run(cmd, args);
        pushStep(out, label, true);
      } catch (err) {
        if (args.includes('remove,above,below')) zorderResetFailed = true;
        pushStep(out, label, false, { error: err.message });
      }
    }
  }

  if (client) await client.detach().catch(() => {});
  return out;
}
