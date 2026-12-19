import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';

import { readBroadcastYieldState } from '../lib/broadcast_yield.mjs';
import { pipExit } from '../lib/pip_control.mjs';
import {
  buildRemoveDecorationsCommand,
  convergeYieldStartup,
  decideYieldStartupLaunch,
  resolveYieldStateFile,
  YIELD_SAFE_LAUNCH_RECT,
} from '../lib/yield_startup.mjs';

function activeState(overrides = {}) {
  return {
    active: true,
    corner: 'test-corner',
    since: 100,
    expires_at: 9999999999,
    ...overrides,
  };
}

function fakePage() {
  const evalCalls = [];
  const cdpCalls = [];
  const client = {
    send: async (method, params) => { cdpCalls.push({ method, params }); },
    detach: async () => {},
  };
  return {
    evalCalls,
    cdpCalls,
    evaluate: async (fn, arg) => {
      evalCalls.push({ fn: fn.toString(), arg });
      return { ok: true };
    },
    context: () => ({ newCDPSession: async () => client }),
  };
}

test('inactive yield keeps the legacy kiosk launch unchanged', () => {
  // decideYieldStartupLaunch は readBroadcastYieldState の結果だけを受け取る。
  // 期限切れ・active=false・壊れたファイルは reader 側で null へ畳まれる。
  for (const state of [null, undefined, { active: false }]) {
    const decision = decideYieldStartupLaunch(state);
    assert.equal(decision.active, false);
    assert.equal(decision.kiosk, true);
    assert.deepEqual(decision.launchArgs, []);
  }
});

test('active hidden yield launches without kiosk inside the presenter safe rectangle', () => {
  const decision = decideYieldStartupLaunch(activeState());
  assert.equal(decision.active, true);
  assert.equal(decision.kiosk, false);
  assert.equal(decision.target.mode, 'hidden');
  assert.deepEqual(decision.launchArgs, [
    '--window-size=500,180',
    '--window-position=100,150',
    '--start-minimized',
  ]);
  assert.ok(YIELD_SAFE_LAUNCH_RECT.x > 0);
  assert.ok(YIELD_SAFE_LAUNCH_RECT.y > 90);
  assert.ok(YIELD_SAFE_LAUNCH_RECT.x + YIELD_SAFE_LAUNCH_RECT.w < 960);
  assert.ok(YIELD_SAFE_LAUNCH_RECT.y + YIELD_SAFE_LAUNCH_RECT.h < 630);
});

test('active show yield uses the same safe launch and keeps the valid pip target', () => {
  const decision = decideYieldStartupLaunch(activeState({
    pip_mode: 'show',
    pip_rect: '320x180@960,540',
  }));
  assert.equal(decision.kiosk, false);
  assert.equal(decision.target.mode, 'pip');
  assert.deepEqual(decision.target.rect, { w: 320, h: 180, x: 960, y: 540 });
  assert.equal(decision.launchArgs.includes('--window-position=100,150'), true);
});

test('broken show rect fails closed to hidden rather than launching toward rails', () => {
  const decision = decideYieldStartupLaunch(activeState({
    pip_mode: 'show',
    pip_rect: '320x180@959,540',
  }));
  assert.equal(decision.target.mode, 'hidden');
});

test('Motif decoration removal command uses decorations=0', () => {
  assert.deepEqual(buildRemoveDecorationsCommand('99'), {
    cmd: 'xprop',
    args: [
      '-id', '99',
      '-f', '_MOTIF_WM_HINTS', '32c',
      '-set', '_MOTIF_WM_HINTS',
      '0x2, 0x0, 0x0, 0x0, 0x0',
    ],
  });
});

test('show startup converges DOM first and only then moves to pip above', async () => {
  const page = fakePage();
  const ran = [];
  const xsh = (cmd, args) => { ran.push({ cmd, args: args.join(' ') }); return ''; };
  const out = await convergeYieldStartup({
    page,
    winId: '99',
    target: { mode: 'pip', rect: { w: 320, h: 180, x: 960, y: 540 } },
    xsh,
  });

  assert.deepEqual(page.cdpCalls[0], {
    method: 'Emulation.setDeviceMetricsOverride',
    params: { width: 320, height: 180, deviceScaleFactor: 1, mobile: false },
  });
  assert.deepEqual(ran[0], {
    cmd: 'xprop',
    args: '-id 99 -f _MOTIF_WM_HINTS 32c -set _MOTIF_WM_HINTS 0x2, 0x0, 0x0, 0x0, 0x0',
  });
  const steps = out.steps.map((s) => s.step);
  assert.deepEqual(steps.slice(0, 4), [
    'decorations.remove',
    'cdp.setDeviceMetricsOverride',
    'css.apply',
    'fps.set',
  ]);
  assert.ok(steps.indexOf('pip.add,above') > steps.indexOf('fps.set'), 'above is after convergence');
  assert.equal(ran.filter((r) => r.cmd === 'xdotool').length, 2, 'size/move and windowmap are separate xdotool invocations');
  assert.equal(ran.at(-2).args, 'windowmap 99');
  assert.equal(ran.at(-1).args, '-i -r 99 -b add,above');
  assert.ok(out.steps.every((s) => s.ok));
});

test('hidden startup skips metrics override, limits fps, then parks under presenter', async () => {
  const page = fakePage();
  const ran = [];
  const xsh = (cmd, args) => { ran.push({ cmd, args: args.join(' ') }); return ''; };
  const out = await convergeYieldStartup({
    page,
    winId: '99',
    target: { mode: 'hidden' },
    xsh,
  });

  assert.equal(page.cdpCalls.length, 0, 'CDP metrics override is show-only');
  const steps = out.steps.map((s) => s.step);
  assert.deepEqual(steps.slice(0, 3), ['decorations.remove', 'css.apply', 'fps.set']);
  assert.equal(ran.some((r) => r.args.includes('add,above')), false);
  assert.equal(ran.some((r) => r.args.includes('add,fullscreen')), false);
  assert.equal(ran.some((r) => r.args.includes('windowsize 99 500 180 windowmove 99 100 150')), true);
  assert.equal(ran.some((r) => r.args.includes('1280') || r.args.includes('720')), false);
  assert.ok(steps.indexOf('park.window') > steps.indexOf('fps.set'), 'park movement is after convergence');
});

test('yield-launched window restore uses the complete pipExit sequence', async () => {
  const page = fakePage();
  const ran = [];
  const xsh = (cmd, args) => { ran.push({ cmd, args: args.join(' ') }); return ''; };
  const out = await pipExit({ page, winId: '99', xsh });
  assert.deepEqual(out.steps.map((s) => s.step).slice(0, 3), [
    'css.remove',
    'cdp.clearDeviceMetricsOverride',
    'fps.restore',
  ]);
  assert.equal(ran.some((r) => r.args.includes('windowmove 99 0 0 windowsize 99 1280 720')), true);
  assert.equal(ran.at(-1).args, '-i -r 99 -b add,fullscreen');
});

test('state reader returns pip fields only for a live active state file', () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'yield-startup-'));
  const file = path.join(dir, 'broadcast_yield.json');
  fs.writeFileSync(file, JSON.stringify(activeState({
    pip_mode: 'show',
    pip_rect: '320x180@960,540',
  })));
  const state = readBroadcastYieldState(file, () => 1000);
  assert.equal(state.pip_mode, 'show');
  assert.equal(state.pip_rect, '320x180@960,540');
  fs.writeFileSync(file, JSON.stringify(activeState({ expires_at: 0 })));
  assert.equal(readBroadcastYieldState(file, () => 100000), null);
});

test('relative state file resolves against the repository root', () => {
  assert.equal(
    resolveYieldStateFile('/repo', { BROADCAST_YIELD_STATE_FILE: 'tmp/state/broadcast_yield.json' }),
    '/repo/tmp/state/broadcast_yield.json',
  );
  assert.equal(
    resolveYieldStateFile('/repo', { BROADCAST_YIELD_STATE_FILE: '/tmp/yield.json' }),
    '/tmp/yield.json',
  );
});

test('soviet_local itself wires launch-time yield reading, convergence, and restore', () => {
  const src = fs.readFileSync(new URL('../soviet_local.mjs', import.meta.url), 'utf8');
  assert.match(src, /readBroadcastYieldState\(STARTUP_YIELD_STATE_FILE\)/);
  assert.match(src, /decideYieldStartupLaunch\(startupYieldState\)/);
  assert.match(src, /STARTUP_YIELD_WINDOWED[\s\S]*readBroadcastYieldState\(STARTUP_YIELD_STATE_FILE\)/);
  assert.match(src, /CHROME_KIOSK_NORMAL && !startupYieldLaunch\.active/);
  assert.match(src, /startupYieldLaunch\.active\s*\?\s*startupYieldLaunch\.launchArgs/);
  assert.match(src, /if \(startupYieldLaunch\.active\) \{/);
  assert.match(src, /convergeYieldStartup\(\{ page, winId, target/);
  assert.match(src, /pipExit\(\{ page, winId/);
  // 非 kiosk 起動でも Linux 配布経路の automation 帯抑制と Xvfb 描画設定は維持する。
  assert.match(src, /ignoreDefaultArgs: CHROME_KIOSK_NORMAL \? \['--enable-automation'\] : undefined/);
  assert.match(src, /if \(CHROME_KIOSK_NORMAL\) \{[\s\S]*--disable-frame-rate-limit/);
});
