import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

process.env.DOCICH_ROOT = fileURLToPath(new URL('./fixtures/docich', import.meta.url));

import { readBroadcastYieldState } from '../lib/broadcast_yield.mjs';
import { buildPipParkCommands, HIDDEN_PARK_RECT, pipExit } from '../lib/pip_control.mjs';
import {
  buildHiddenStartupParkCommands,
  buildRemoveDecorationsCommand,
  buildShowStartupEnterCommands,
  classifyStartupPages,
  convergeYieldStartup,
  decideChromeLaunchMode,
  decideGameStageLayout,
  decidePostGotoPageAction,
  decideStartupPageAction,
  decideYieldStartupLaunch,
  isBlankStartupUrl,
  parseViewportSpec,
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

function recordingXsh(ran) {
  return (cmd, args) => {
    ran.push({ cmd, args: args.join(' '), argv: [...args] });
    return '';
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

test('broken show rect fails closed to hidden rather than launching with invalid geometry', () => {
  const decision = decideYieldStartupLaunch(activeState({
    pip_mode: 'show',
    pip_rect: '320x180@961,540',
  }));
  assert.equal(decision.target.mode, 'hidden');
});

test('startup command builders share the pip park contract and safe rect constant', () => {
  assert.equal(YIELD_SAFE_LAUNCH_RECT, HIDDEN_PARK_RECT);
  assert.deepEqual(buildHiddenStartupParkCommands('99'), buildPipParkCommands('99'));
  assert.deepEqual(buildHiddenStartupParkCommands('99'), buildPipParkCommands('99', HIDDEN_PARK_RECT));
  const show = buildShowStartupEnterCommands('99', { w: 320, h: 180, x: 960, y: 540 });
  assert.deepEqual(show[0], { cmd: 'wmctrl', args: ['-i', '-r', '99', '-b', 'remove,above,below'] });
  assert.equal(show[3].cmd, 'python3', 'show startup relaxes kiosk minimum size before resize');
  assert.match(show[3].args[1], /XSetWMNormalHints/);
  assert.deepEqual(show[4], {
    cmd: 'xdotool',
    args: ['windowsize', '99', '320', '180', 'windowmove', '99', '960', '540'],
  });
  assert.deepEqual(show.at(-1), { cmd: 'wmctrl', args: ['-i', '-r', '99', '-b', 'add,above'] });
});

// ---------- decideChromeLaunchMode ----------

test('decideChromeLaunchMode covers kiosk, yield app-mode, non-kiosk, macOS, and headless launches', () => {
  const gameOrigin = 'http://localhost:8080';
  const cases = [
    {
      name: 'linux headed normal kiosk',
      input: { platform: 'linux', headless: false, kioskRequested: true, yieldActive: false, gameOrigin },
      expected: { kiosk: true, appMode: false, appArg: null, viewport: null, deviceScaleFactor: undefined, stageLayoutKiosk: true, fullscreenCanvasKiosk: true },
    },
    {
      name: 'linux headed yield app-mode with kiosk requested',
      input: { platform: 'linux', headless: false, kioskRequested: true, yieldActive: true, gameOrigin },
      expected: { kiosk: false, appMode: true, appArg: '--app=http://localhost:8080', viewport: null, deviceScaleFactor: undefined, stageLayoutKiosk: true, fullscreenCanvasKiosk: false },
    },
    {
      name: 'linux headed yield app-mode without kiosk requested',
      input: { platform: 'linux', headless: false, kioskRequested: false, yieldActive: true, gameOrigin },
      expected: { kiosk: false, appMode: true, appArg: '--app=http://localhost:8080', viewport: null, deviceScaleFactor: undefined, stageLayoutKiosk: false, fullscreenCanvasKiosk: false },
    },
    {
      name: 'linux headed non-kiosk normal launch',
      input: { platform: 'linux', headless: false, kioskRequested: false, yieldActive: false, gameOrigin },
      expected: { kiosk: false, appMode: false, appArg: null, viewport: { width: 1280, height: 720 }, deviceScaleFactor: 1, stageLayoutKiosk: false, fullscreenCanvasKiosk: false },
    },
    {
      name: 'macOS headed launch keeps the legacy fixed viewport',
      input: { platform: 'darwin', headless: false, kioskRequested: true, yieldActive: false, gameOrigin },
      expected: { kiosk: false, appMode: false, appArg: null, viewport: { width: 1280, height: 720 }, deviceScaleFactor: 1, stageLayoutKiosk: false, fullscreenCanvasKiosk: false },
    },
    {
      name: 'linux headless launch keeps the fixed viewport',
      input: { platform: 'linux', headless: true, kioskRequested: true, yieldActive: false, gameOrigin },
      expected: { kiosk: false, appMode: false, appArg: null, viewport: { width: 1280, height: 720 }, deviceScaleFactor: 1, stageLayoutKiosk: false, fullscreenCanvasKiosk: false },
    },
  ];
  for (const { name, input, expected } of cases) {
    assert.deepEqual(decideChromeLaunchMode(input), expected, name);
  }
});

test('parseViewportSpec accepts WxH and W,H and fails closed to 1280x720', () => {
  assert.deepEqual(parseViewportSpec('640x360'), { width: 640, height: 360 });
  assert.deepEqual(parseViewportSpec('640,360'), { width: 640, height: 360 });
  assert.deepEqual(parseViewportSpec(' 480X270 '), { width: 480, height: 270 });
  for (const bad of ['', undefined, null, 'abc', '100x100', '9999x9999', '640', '640x']) {
    assert.deepEqual(parseViewportSpec(bad), { width: 1280, height: 720 }, String(bad));
  }
});

test('decideChromeLaunchMode honors a small headless viewport and keeps kiosk null', () => {
  const small = decideChromeLaunchMode({
    platform: 'linux',
    headless: true,
    kioskRequested: true,
    yieldActive: false,
    gameOrigin: 'http://localhost:8080',
    viewportSize: { width: 640, height: 360 },
  });
  assert.deepEqual(small.viewport, { width: 640, height: 360 });
  assert.equal(small.deviceScaleFactor, 1);
  const kiosk = decideChromeLaunchMode({
    platform: 'linux',
    headless: false,
    kioskRequested: true,
    yieldActive: false,
    gameOrigin: 'http://localhost:8080',
    viewportSize: { width: 640, height: 360 },
  });
  assert.equal(kiosk.viewport, null);
  assert.equal(kiosk.deviceScaleFactor, undefined);
  const invalid = decideChromeLaunchMode({
    platform: 'linux',
    headless: true,
    kioskRequested: false,
    yieldActive: false,
    gameOrigin: 'http://localhost:8080',
    viewportSize: '10x10',
  });
  assert.deepEqual(invalid.viewport, { width: 1280, height: 720 });
});

test('decideChromeLaunchMode preserves viewport/scale exclusivity and app-mode invariants', () => {
  for (const platform of ['linux', 'darwin']) {
    for (const headless of [false, true]) {
      for (const kioskRequested of [false, true]) {
        for (const yieldActive of [false, true]) {
          const mode = decideChromeLaunchMode({
            platform,
            headless,
            kioskRequested,
            yieldActive,
            gameOrigin: 'http://localhost:8080',
          });
          assert.equal(mode.viewport === null, mode.deviceScaleFactor === undefined);
          assert.equal(mode.kiosk && mode.appMode, false, 'kiosk and app-mode are mutually exclusive');
          assert.equal(mode.appMode, platform === 'linux' && !headless && yieldActive);
        }
      }
    }
  }
  assert.throws(() => decideChromeLaunchMode({
    platform: 'linux',
    headless: false,
    kioskRequested: true,
    yieldActive: true,
    gameOrigin: '',
  }), /gameOrigin/);
});

// ---------- classifyStartupPages ----------

test('classifyStartupPages matches the game page by exact origin only', () => {
  const out = classifyStartupPages([
    'http://localhost:8080/',
    'http://localhost:8080/index.html?x=1',
    'http://localhost:80800/',
    'http://127.0.0.1:8080/',
  ], 'http://localhost:8080');
  assert.deepEqual(out.game, [0, 1]);
  assert.deepEqual(out.blank, []);
  assert.deepEqual(out.other, [2, 3]);
});

test('classifyStartupPages classifies blank variants, unknown pages, empty input, and invalid URLs', () => {
  assert.deepEqual(classifyStartupPages([
    '',
    'about:blank',
    'chrome://newtab',
    'chrome://newtab/',
    'chrome://new-tab-page',
  ], 'http://localhost:8080').blank, [0, 1, 2, 3, 4]);
  assert.deepEqual(classifyStartupPages(['about:blank'], 'http://localhost:8080'), {
    game: [], blank: [0], other: [],
  });
  assert.deepEqual(classifyStartupPages(['https://example.com/'], 'http://localhost:8080'), {
    game: [], blank: [], other: [0],
  });
  assert.deepEqual(classifyStartupPages([], 'http://localhost:8080'), {
    game: [], blank: [], other: [],
  });
  assert.deepEqual(classifyStartupPages(['not a url'], 'http://localhost:8080'), {
    game: [], blank: [], other: [0],
  });
});

// ---------- decideGameStageLayout ----------

test('decideGameStageLayout keeps the dashboard stage during yield app-mode', () => {
  assert.deepEqual(decideGameStageLayout({
    stageEnabled: true,
    stageLayoutKiosk: true,
    fullscreenCanvasKiosk: false,
  }), { staged: true, canvasSizing: 'stage' });
});

test('decideGameStageLayout uses fixed 1280x720 for yield app-mode without stage', () => {
  assert.deepEqual(decideGameStageLayout({
    stageEnabled: false,
    stageLayoutKiosk: true,
    fullscreenCanvasKiosk: false,
  }), { staged: false, canvasSizing: 'fixed-1280x720' });
});

test('decideGameStageLayout uses window sizing only for an actual fullscreen kiosk without stage', () => {
  assert.deepEqual(decideGameStageLayout({
    stageEnabled: false,
    stageLayoutKiosk: true,
    fullscreenCanvasKiosk: true,
  }), { staged: false, canvasSizing: 'window' });
});

test('decideGameStageLayout uses fixed 1280x720 for kiosk=0, macOS, and headless shapes', () => {
  // これらの起動形状は layout 判定入力上は同じく stageLayoutKiosk=false /
  // fullscreenCanvasKiosk=false へ畳まれる。stage 有効でも無効でも fixed へ倒す。
  for (const stageEnabled of [true, false]) {
    assert.deepEqual(decideGameStageLayout({
      stageEnabled,
      stageLayoutKiosk: false,
      fullscreenCanvasKiosk: false,
    }), {
      staged: false,
      canvasSizing: 'fixed-1280x720',
    });
  }
});

test('decideGameStageLayout uses window sizing for candidate app-mode windows', () => {
  assert.deepEqual(decideGameStageLayout({
    stageEnabled: false,
    stageLayoutKiosk: false,
    fullscreenCanvasKiosk: false,
    appMode: true,
  }), { staged: false, canvasSizing: 'window' });
});

// ---------- Motif decoration removal ----------

test('Motif decoration removal uses python/Xlib with a Motif-typed property', () => {
  const command = buildRemoveDecorationsCommand('99');
  assert.equal(command.cmd, 'python3');
  assert.equal(command.args[0], '-c');
  assert.equal(command.args.at(-1), '99');
  const script = command.args[1];
  assert.equal(script.includes('xprop'), false);
  assert.equal(script.includes('32c'), false);
  assert.match(script, /libX11\.so\.6/);
  assert.match(script, /_MOTIF_WM_HINTS/);
  assert.match(script, /XInternAtom/);
  assert.match(script, /XChangeProperty/);
  assert.match(script, /int\(sys\.argv\[1\], 0\)/);
  assert.match(script, /if not dpy:/);
  assert.match(script, /atom == 0/);
  assert.match(script, /XCloseDisplay/);
  assert.match(script, /x11\.XFlush\(dpy\)/);
  assert.match(script, /x11\.XSync\.argtypes\s*=\s*\[ctypes\.c_void_p,\s*ctypes\.c_int\]/);
  assert.match(script, /x11\.XSync\(dpy,\s*0\)/);
  assert.match(script, /ctypes\.c_ulong \* 5/);
});

// ---------- decideStartupPageAction / decidePostGotoPageAction / isBlankStartupUrl ----------

test('isBlankStartupUrl identifies only known blank startup pages', () => {
  assert.equal(isBlankStartupUrl(''), true);
  assert.equal(isBlankStartupUrl('about:blank'), true);
  assert.equal(isBlankStartupUrl('chrome://newtab/'), true);
  assert.equal(isBlankStartupUrl('chrome://new-tab-page'), true);
  assert.equal(isBlankStartupUrl('http://localhost:8080/'), false);
  assert.equal(isBlankStartupUrl('https://example.com/'), false);
});

test('decideStartupPageAction fails closed on duplicate game, duplicate blank, and mixed unknown origins', () => {
  const origin = 'http://localhost:8080';
  assert.deepEqual(
    decideStartupPageAction([`${origin}/`, 'about:blank'], origin),
    {
      action: 'select',
      index: 0,
      closeBlankIndexes: [1],
      classes: { game: [0], blank: [1], other: [] },
    },
  );
  assert.equal(decideStartupPageAction([`${origin}/`, 'https://evil.example/'], origin).action, 'fail');
  assert.equal(decideStartupPageAction([`${origin}/`, `${origin}/other`], origin).action, 'fail');
  assert.equal(decideStartupPageAction(['about:blank', 'chrome://newtab'], origin).action, 'fail');
  assert.equal(decideStartupPageAction(['about:blank'], origin, { timedOut: false }).action, 'wait');
  assert.deepEqual(
    decideStartupPageAction(['about:blank'], origin, { timedOut: true }),
    {
      action: 'select',
      index: 0,
      closeBlankIndexes: [],
      classes: { game: [], blank: [0], other: [] },
    },
  );
  assert.equal(decideStartupPageAction(['https://evil.example/'], origin, { timedOut: true }).action, 'fail');
  assert.equal(decideStartupPageAction([], origin, { timedOut: true }).action, 'fail');
});

test('decidePostGotoPageAction verifies selected game page and rejects unknown or duplicate origins', () => {
  const origin = 'http://localhost:8080';
  assert.deepEqual(
    decidePostGotoPageAction([`${origin}/`, 'about:blank'], origin, 0),
    { action: 'ok', closeBlankIndexes: [1], classes: { game: [0], blank: [1], other: [] } },
  );
  assert.equal(decidePostGotoPageAction([`${origin}/`, 'https://evil.example/'], origin, 0).action, 'fail');
  assert.equal(decidePostGotoPageAction([`${origin}/`, `${origin}/2`], origin, 0).action, 'fail');
  assert.equal(decidePostGotoPageAction(['about:blank'], origin, 0).action, 'fail');
  assert.equal(decidePostGotoPageAction(['about:blank', `${origin}/`], origin, 0).action, 'fail');
});

// ---------- startup convergence ----------

test('show startup converges DOM first and only then moves to pip above', async () => {
  const page = fakePage();
  const ran = [];
  const out = await convergeYieldStartup({
    page,
    winId: '99',
    target: { mode: 'pip', rect: { w: 320, h: 180, x: 960, y: 540 } },
    xsh: recordingXsh(ran),
  });

  assert.deepEqual(page.cdpCalls[0], {
    method: 'Emulation.setDeviceMetricsOverride',
    params: { width: 320, height: 180, deviceScaleFactor: 1, mobile: false },
  });
  assert.equal(ran[0].cmd, 'python3');
  assert.deepEqual(ran[0].argv.slice(0, 1), ['-c']);
  assert.equal(ran[0].argv.at(-1), '99');
  assert.equal(ran[1].args, '-i -r 99 -b remove,above,below', 'show convergence resets z-order before geometry');
  const steps = out.steps.map((s) => s.step);
  assert.deepEqual(steps.slice(0, 4), [
    'decorations.remove',
    'cdp.setDeviceMetricsOverride',
    'css.apply',
    'fps.set',
  ]);
  assert.deepEqual(steps.slice(4), [
    'pip.remove,above,below',
    'pip.remove,fullscreen',
    'pip.remove,maximized',
    'pip.relax-min-size',
    'pip.window',
    'pip.windowmap',
    'pip.add,above',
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
  const out = await convergeYieldStartup({
    page,
    winId: '99',
    target: { mode: 'hidden' },
    xsh: recordingXsh(ran),
  });

  assert.equal(page.cdpCalls.length, 0, 'CDP metrics override is show-only');
  const steps = out.steps.map((s) => s.step);
  assert.deepEqual(steps.slice(0, 3), ['decorations.remove', 'css.apply', 'fps.set']);
  assert.deepEqual(steps.slice(3), [
    'park.remove,above,below',
    'park.add,below',
    'park.remove,fullscreen',
    'park.remove,maximized',
    'park.window',
    'park.windowmap',
    'park.add,below',
  ]);
  assert.equal(steps.filter((step) => step === 'park.add,below').length, 2, 'below is applied before and after windowmap');
  assert.equal(ran.some((r) => r.args.includes('add,above')), false);
  assert.equal(ran.some((r) => r.args.includes('add,fullscreen')), false);
  assert.equal(ran.some((r) => r.args.includes('windowsize 99 500 180 windowmove 99 100 150')), true);
  assert.equal(ran.some((r) => r.args.includes('1280') || r.args.includes('720')), false);
  assert.ok(steps.indexOf('park.window') > steps.indexOf('fps.set'), 'park movement is after convergence');
});

test('show startup without winId degrades to hidden and skips CDP/X11 convergence', async () => {
  const page = fakePage();
  const ran = [];
  const out = await convergeYieldStartup({
    page,
    winId: null,
    target: { mode: 'pip', rect: { w: 320, h: 180, x: 960, y: 540 } },
    xsh: recordingXsh(ran),
  });

  assert.equal(out.degraded, 'win-id-unresolved');
  assert.deepEqual(out.steps[0], { step: 'winId.resolve', ok: false, reason: 'unresolved' });
  assert.equal(page.cdpCalls.length, 0, 'degraded show must not send Emulation.setDeviceMetricsOverride');
  assert.equal(ran.length, 0, 'degraded show must not run X11 commands');
  assert.deepEqual(out.steps.map((s) => s.step).slice(1), ['css.apply', 'fps.set']);
});

test('hidden startup without winId applies only DOM CSS/FPS and is not marked degraded', async () => {
  const page = fakePage();
  const ran = [];
  const out = await convergeYieldStartup({
    page,
    winId: '',
    target: { mode: 'hidden' },
    xsh: recordingXsh(ran),
  });

  assert.equal(out.degraded, undefined);
  assert.equal(page.cdpCalls.length, 0);
  assert.equal(ran.length, 0);
  assert.deepEqual(out.steps.map((s) => s.step), ['css.apply', 'fps.set']);
});

test('convergeYieldStartup is fail-closed when z-order reset fails in show and hidden modes', async () => {
  for (const mode of ['pip', 'hidden']) {
    const ran = [];
    const xsh = (cmd, args) => {
      const joined = args.join(' ');
      ran.push({ cmd, args: joined });
      if (joined.includes('remove,above,below')) throw new Error('wmctrl unavailable');
      return '';
    };
    const out = await convergeYieldStartup({
      page: fakePage(),
      winId: '99',
      target: mode === 'pip'
        ? { mode, rect: { w: 320, h: 180, x: 960, y: 540 } }
        : { mode },
      xsh,
    });
    const prefix = mode === 'pip' ? 'pip' : 'park';
    const terminal = mode === 'pip' ? 'add,above' : 'add,below';
    assert.equal(ran.some((r) => r.args.includes(terminal)), false, `${mode} must not execute terminal ${terminal}`);
    const skipped = out.steps.filter((s) => s.step === `${prefix}.${terminal}`
      && s.ok === false && s.error === 'zorder-reset-failed');
    assert.equal(skipped.length, mode === 'pip' ? 1 : 2, `${mode} records every skipped terminal z-order transition`);
    assert.equal(ran.some((r) => r.args.includes('remove,fullscreen')), true, `${mode} still performs best-effort geometry teardown`);
  }
});

test('yield-launched window restore uses the complete pipExit sequence', async () => {
  const page = fakePage();
  const ran = [];
  const out = await pipExit({ page, winId: '99', xsh: recordingXsh(ran) });
  assert.deepEqual(out.steps.map((s) => s.step).slice(0, 3), [
    'css.remove',
    'cdp.clearDeviceMetricsOverride',
    'fps.restore',
  ]);
  assert.equal(ran[0].cmd, 'wmctrl');
  assert.equal(ran[0].args, '-i -r 99 -b remove,above,below');
  assert.equal(ran.some((r) => r.args.includes('windowmove 99 0 0 windowsize 99 1280 720')), true);
  assert.equal(ran.at(-1).args, '-i -r 99 -b add,fullscreen');
});

test('state reader returns pip fields only for a live active state file', (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'yield-startup-'));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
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

test('soviet_local wires launch mode, fail-closed startup pages, stage layout, convergence, and restore', () => {
  const src = fs.readFileSync(new URL('../soviet_local.mjs', import.meta.url), 'utf8');
  assert.match(src, /readBroadcastYieldState\(STARTUP_YIELD_STATE_FILE\)/);
  assert.match(src, /decideYieldStartupLaunch\(startupYieldState\)/);
  assert.match(src, /STARTUP_YIELD_WINDOWED[\s\S]*readBroadcastYieldState\(STARTUP_YIELD_STATE_FILE\)/);
  assert.match(src, /decideChromeLaunchMode\(\{/);
  assert.match(src, /yieldActive:\s*startupYieldLaunch\.active/);
  assert.equal(src.includes('const chromeKiosk ='), false, 'unused chromeKiosk variable must stay removed');
  assert.match(src, /startupYieldLaunch\.active\s*\?\s*startupYieldLaunch\.launchArgs/);
  assert.match(src, /if \(launchMode\.appArg\)/);
  assert.match(src, /if \(launchMode\.kiosk\)/);
  assert.match(src, /viewport:\s*launchMode\.viewport/);
  assert.match(src, /deviceScaleFactor:\s*launchMode\.deviceScaleFactor/);
  assert.match(src, /launchMode\.appMode\s*\?\s*await resolveStartupPage\(context, gameOrigin\)/);
  assert.match(src, /decideStartupPageAction\(/);
  assert.match(src, /decidePostGotoPageAction\(/);
  assert.match(src, /if \(!isBlankStartupUrl\(blankPage\.url\(\)\)\) return;/);
  assert.match(src, /close\(\{ runBeforeUnload: false \}\)/);
  assert.match(src, /reconcileStartupPagesAfterGoto\(context, page, gameOrigin\)/);
  assert.match(src, /decideGameStageLayout\(\{/);
  assert.match(src, /const canvasInfo = await applyGameStageLayout\(page, stageLayout\)/);
  assert.match(src, /canvas\.style\.width = '100vw'/);
  assert.match(src, /canvas\.style\.height = '100vh'/);
  assert.equal(src.includes('{ kiosk: chromeKiosk, stage:'), false, 'browser-side canvas layout must not recalculate kiosk');
  assert.match(src, /if \(startupYieldLaunch\.active\) \{/);
  assert.match(src, /convergeYieldStartup\(\{\s*page,\s*winId,\s*target/);
  assert.match(src, /target\.mode === 'fullscreen' && !winId/);
  assert.match(src, /degraded=hidden reason=\$\{convergence\.degraded\}/);
  assert.match(src, /pipExit\(\{ page, winId/);
  assert.match(src, /else if \(yieldModeSeen\) \{/);
  assert.match(src, /await page\.reload\([\s\S]*?await applyGameStageLayout\(page, stageLayout\)[\s\S]*?readBroadcastYieldState\(STARTUP_YIELD_STATE_FILE\)[\s\S]*?convergeYieldStartup\(\{[\s\S]*?pipExit\(\{/);
  // 非 kiosk 起動でも Linux 配布経路の automation 帯抑制と Xvfb 描画設定は維持する。
  assert.match(src, /ignoreDefaultArgs: CHROME_KIOSK_NORMAL \? \['--enable-automation'\] : undefined/);
  assert.match(src, /if \(CHROME_KIOSK_NORMAL \|\| CHROME_APP_MODE_ACTIVE\) \{[\s\S]*--disable-frame-rate-limit/);
});
