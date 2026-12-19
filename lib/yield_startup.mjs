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
  decidePipTarget,
  setMetricsOverride,
  setRenderFps,
  yieldRenderFps,
} from './pip_control.mjs';
import { broadcastYieldStateFile } from './broadcast_yield.mjs';

// presenter 矩形 (0,90,960,540) の内側。右レール x>=960、下レール y>=630、
// 左端・上端の共通表示域にも触れないよう四方向へ余裕を残す。
export const YIELD_SAFE_LAUNCH_RECT = Object.freeze({ w: 500, h: 180, x: 100, y: 150 });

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

// xfwm4 で装飾を外す Motif hints。flags=0x2 (decorations 指定) + decorations=0。
// kiosk でない起動窓はタイトルバー分だけ外にはみ出し得るため、pip/park へ移す前に
// 必ず外す。失敗しても後続を止めない（best-effort は convergeYieldStartup が記録する）。
export function buildRemoveDecorationsCommand(winId) {
  return {
    cmd: 'xprop',
    args: [
      '-id', String(winId),
      '-f', '_MOTIF_WM_HINTS', '32c',
      '-set', '_MOTIF_WM_HINTS',
      '0x2, 0x0, 0x0, 0x0, 0x0',
    ],
  };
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

// yield 起動直後の hidden 配置。既存 pipPark は fullscreen 矩形へ戻すため、
// 起動後に overlay より新しく map されたウィンドウでは z-order 次第でレールを
// 覆い得る。ここでは起動時と同じ presenter 内側の小矩形へ明示的に留める。
export function buildHiddenStartupParkCommands(winId, rect = YIELD_SAFE_LAUNCH_RECT) {
  return [
    { cmd: 'wmctrl', args: ['-i', '-r', String(winId), '-b', 'remove,above'] },
    ...windowGeometryCommands(winId, rect),
  ];
}

// show の起動時配置。既存 pipEnter と最終矩形/above は同じだが、minimized 起動を
// 最終矩形へ動かしてから可視化し、最大化残留も外す点が異なる。
export function buildShowStartupEnterCommands(winId, rect) {
  return [
    ...windowGeometryCommands(winId, rect),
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
//   2. show のときだけ CDP 320x180 override
//   3. 150% センタークロップ CSS（hidden でも注入し、後続 show への遷移を無痕跡にする）
//   4. yield FPS 制限
//   5. hidden は presenter 内側の小窓に留め、show はこの収束後にだけ pip_rect+above
// DOM 側を先に収束させてから最終位置へ動かすため、show の可視 PiP には未収束 frame が出ない。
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
  if (page && target?.mode === 'pip') {
    try {
      client = await page.context().newCDPSession(page);
      await setMetricsOverride(client, target.rect);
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
    const commands = target?.mode === 'pip'
      ? buildShowStartupEnterCommands(winId, target.rect)
      : buildHiddenStartupParkCommands(winId);
    for (const { cmd, args } of commands) {
      const label = target?.mode === 'pip'
        ? (args.includes('add,above') ? 'pip.add,above'
          : args.includes('remove,fullscreen') ? 'pip.remove,fullscreen' : 'pip.window')
        : (args.includes('remove,above') ? 'park.remove,above'
          : args.includes('remove,fullscreen') ? 'park.remove,fullscreen' : 'park.window');
      try {
        run(cmd, args);
        pushStep(out, label, true);
      } catch (err) {
        pushStep(out, label, false, { error: err.message });
      }
    }
  }

  if (client) await client.detach().catch(() => {});
  return out;
}
