import assert from 'node:assert/strict';
import test from 'node:test';

import {
  applyPipDom,
  removePipDom,
  restoreStageCanvasBox,
  buildPipCss,
  buildPipEnterCommands,
  buildPipExitCommands,
  buildPipParkCommands,
  clearMetricsOverride,
  decidePipTarget,
  parsePipRect,
  parseRestoreRect,
  pipCropGeometry,
  pipEnter,
  pipExit,
  pipPark,
  pipMetricsOverride,
  resolveCdpEndpoint,
  resolvePipScale,
  PIP_HIDE_SELECTORS,
  PIP_SCALE,
  PIP_STYLE_ID,
  DEFAULT_PIP_RECT,
  DEFAULT_RESTORE_RECT,
  HIDDEN_PARK_RECT,
} from '../lib/pip_control.mjs';
import { loadDirectOverlayConfig } from '../lib/direct_overlay.mjs';

// ---------- parsePipRect / parseRestoreRect（汎用画面内矩形） ----------

test('parsePipRect accepts concrete rects anywhere inside the 1280x720 screen', () => {
  assert.deepEqual(parsePipRect('256x144@992,560'), { w: 256, h: 144, x: 992, y: 560 });
  assert.deepEqual(parsePipRect('256x144 @ (992,560)'), { w: 256, h: 144, x: 992, y: 560 });
  assert.deepEqual(parsePipRect('320x180@960,540'), { w: 320, h: 180, x: 960, y: 540 });
  // docich の右レール外でも、画面内に収まる安全な矩形なら受理する。
  assert.deepEqual(parsePipRect('144x81@(808,635)'), { w: 144, h: 81, x: 808, y: 635 });
  assert.deepEqual(parsePipRect('64x36@(0,0)'), { w: 64, h: 36, x: 0, y: 0 });
  assert.deepEqual(parsePipRect('1280x720@(0,0)'), { w: 1280, h: 720, x: 0, y: 0 });
  assert.deepEqual(parsePipRect('568x320@(400,400)'), { w: 568, h: 320, x: 400, y: 400 },
    'width is no longer capped to the docich right rail');
});

test('parsePipRect rejects broken, tiny, negative, or out-of-screen input fail-closed', () => {
  for (const bad of ['', 'abc', '320x180', '320x180@', 'x180@960,540', '320x180@960',
    '0x180@960,540', '8x8@960,540', '63x36@960,540', '64x35@960,540',
    '256x144@-1,560', '256x144@992,-5', '256x144@992,577',
    '64x36@1217,0', '64x36@0,685', null, undefined, 42]) {
    assert.equal(parsePipRect(bad), null, `must reject: ${String(bad)}`);
  }
});

test('parseRestoreRect accepts only origin-anchored restore rectangles inside the screen', () => {
  assert.deepEqual(parseRestoreRect('1280x720@(0,0)'), { w: 1280, h: 720, x: 0, y: 0 });
  assert.deepEqual(parseRestoreRect('1280x720@0,0'), { w: 1280, h: 720, x: 0, y: 0 });
  assert.deepEqual(parseRestoreRect('640x360@(0,0)'), { w: 640, h: 360, x: 0, y: 0 });
  assert.deepEqual(parseRestoreRect('16x16@(0,0)'), { w: 16, h: 16, x: 0, y: 0 });
});

test('parseRestoreRect rejects non-origin, tiny, broken, or out-of-screen input fail-closed', () => {
  for (const bad of ['', 'abc', '1280x720@(1,0)', '1280x720@(0,1)',
    '640x360@(100,100)', '15x16@(0,0)', '16x15@(0,0)', '1281x720@(0,0)',
    '1280x721@(0,0)', '144x81@(808,635)', null, undefined, 42]) {
    assert.equal(parseRestoreRect(bad), null, `must reject restore rect: ${String(bad)}`);
  }
});

// ---------- pipCropGeometry ----------

test('pipCropGeometry defaults to full 100% frame and supports explicit zoom scale', () => {
  assert.equal(PIP_SCALE, 1.0);
  const full = pipCropGeometry(320, 180);
  assert.equal(full.canvasW, 320);
  assert.equal(full.canvasH, 180);
  assert.equal(full.offsetX, 0);
  assert.equal(full.offsetY, 0);
  assert.equal(full.canvasCenter.x + full.offsetX, full.viewportCenter.x);
  assert.equal(full.canvasCenter.y + full.offsetY, full.viewportCenter.y);

  const zoomed = pipCropGeometry(320, 180, 1.5);
  assert.equal(zoomed.canvasW, 480);
  assert.equal(zoomed.canvasH, 270);
  assert.equal(zoomed.offsetX, -80);
  assert.equal(zoomed.offsetY, -45);
});

test('resolvePipScale defaults to 1.0 and validates SOREN_PIP_SCALE fail-closed', () => {
  assert.equal(resolvePipScale({}), 1.0);
  assert.equal(resolvePipScale({ SOREN_PIP_SCALE: '1' }), 1.0);
  assert.equal(resolvePipScale({ SOREN_PIP_SCALE: '1.25' }), 1.25);
  assert.equal(resolvePipScale({ SOREN_PIP_SCALE: '1.5' }), 1.5);
  assert.equal(resolvePipScale({ SOREN_PIP_SCALE: '2.0' }), 2.0);
  assert.equal(resolvePipScale({ SOREN_PIP_SCALE: '0.5' }), 1.0);
  assert.equal(resolvePipScale({ SOREN_PIP_SCALE: '2.5' }), 1.0);
  assert.equal(resolvePipScale({ SOREN_PIP_SCALE: 'abc' }), 1.0);
  assert.equal(resolvePipScale({ SOREN_PIP_SCALE: '' }), 1.0);
  assert.equal(resolvePipScale({ SOREN_PIP_SCALE: '1.5px' }), 1.0);
});

// ---------- buildPipCss ----------

test('buildPipCss resets the unity-desktop centering with transform none', () => {
  const css = buildPipCss();
  assert.match(css, /#unity-container\.unity-desktop\s*\{/);
  assert.match(css, /transform:\s*none\s*!important/);
  assert.match(css, /position:\s*fixed\s*!important/);
});

test('buildPipCss defaults to 100% full frame and supports explicit center crop scale', () => {
  const full = buildPipCss();
  assert.match(full, /width:\s*100vw\s*!important/);
  assert.match(full, /height:\s*100vh\s*!important/);
  assert.match(full, /left:\s*0vw\s*!important/);
  assert.match(full, /top:\s*0vh\s*!important/);
  assert.equal(full.includes('-0vw'), false);
  assert.equal(full.includes('-0vh'), false);

  const zoomed = buildPipCss({ scale: 1.5 });
  assert.match(zoomed, /width:\s*150vw\s*!important/);
  assert.match(zoomed, /height:\s*150vh\s*!important/);
  assert.match(zoomed, /left:\s*-25vw\s*!important/);
  assert.match(zoomed, /top:\s*-25vh\s*!important/);
});

test('buildPipCss hides rails, footer, loading bar, overlay iframes and scrollbars', () => {
  const css = buildPipCss();
  assert.match(css, /::-webkit-scrollbar\s*\{\s*display:\s*none\s*!important/);
  for (const selector of ['#unity-footer', '#unity-loading-bar', '#soren-direct-stream-stage', 'iframe[id^="soren-direct-stream-overlay-"]']) {
    assert.ok(css.includes(`${selector} { display: none !important; }`), `must hide ${selector} with display:none !important`);
    assert.ok(PIP_HIDE_SELECTORS.includes(selector));
  }
  assert.equal(PIP_HIDE_SELECTORS.includes('.soren-direct-overlay-surface'), false);
  assert.equal(css.includes('.soren-direct-overlay-surface'), false);
  assert.match(css, /overflow:\s*hidden\s*!important/);
});

test('loadDirectOverlayConfig surface iframe ids all match the overlay hide selector', () => {
  const overlaySelector = 'iframe[id^="soren-direct-stream-overlay-"]';
  assert.ok(PIP_HIDE_SELECTORS.includes(overlaySelector));
  const expectedKeys = {
    dashboard: ['broadcastSidebar', 'broadcastTop', 'broadcastGameGap', 'broadcastBottom', 'twica', 'wildcard', 'avsync'],
    fullscreen: ['event', 'stats', 'ops', 'improve', 'twica', 'wildcard', 'avsync'],
  };
  for (const layout of ['dashboard', 'fullscreen']) {
    const config = loadDirectOverlayConfig({
      SOREN_STREAM_BACKEND: 'ffmpeg',
      SOREN_DIRECT_STAGE_LAYOUT: layout,
    }, 'linux');
    assert.deepEqual(
      config.surfaces.map((surface) => surface.key).sort(),
      [...expectedKeys[layout]].sort(),
      `${layout} surface keys must stay covered`,
    );
    for (const surface of config.surfaces) {
      assert.ok(surface.elementId.startsWith('soren-direct-stream-overlay-'), `${layout}/${surface.key} elementId`);
      assert.ok(`${surface.elementId}-buffer`.startsWith('soren-direct-stream-overlay-'), `${layout}/${surface.key} buffer id`);
    }
    const twica = config.surfaces.find((surface) => surface.key === 'twica');
    assert.equal(twica?.elementId, 'soren-direct-stream-overlay-twica', `${layout} TwiCa elementId`);
  }
});

// ---------- command assembly（確定シーケンス） ----------

test('buildPipEnterCommands resets z-order, chains size+move, then adds above', () => {
  const cmds = buildPipEnterCommands('12345', { w: 320, h: 180, x: 960, y: 540 });
  assert.equal(cmds.length, 5);
  assert.deepEqual(cmds[0], { cmd: 'wmctrl', args: ['-i', '-r', '12345', '-b', 'remove,above,below'] });
  assert.deepEqual(cmds[1], { cmd: 'wmctrl', args: ['-i', '-r', '12345', '-b', 'remove,fullscreen'] });
  assert.equal(cmds[2].cmd, 'python3');
  assert.equal(cmds[2].args.at(-1), '12345');
  assert.match(cmds[2].args.at(-2), /XSetWMNormalHints/);
  // 確定シーケンス: windowsize → windowmove を1回の xdotool で連鎖する
  assert.deepEqual(cmds[3], {
    cmd: 'xdotool',
    args: ['windowsize', '12345', '320', '180', 'windowmove', '12345', '960', '540'],
  });
  assert.deepEqual(cmds[4], { cmd: 'wmctrl', args: ['-i', '-r', '12345', '-b', 'add,above'] });
});

test('buildPipExitCommands resets z-order, converges move→size, then re-adds fullscreen', () => {
  const cmds = buildPipExitCommands('12345');
  assert.equal(cmds.length, 5);
  assert.deepEqual(cmds[0], { cmd: 'wmctrl', args: ['-i', '-r', '12345', '-b', 'remove,above,below'] });
  assert.deepEqual(cmds[1], { cmd: 'wmctrl', args: ['-i', '-r', '12345', '-b', 'remove,maximized_vert,maximized_horz'] });
  // 確定シーケンス: windowmove → windowsize の順（enter と逆）で1回に連鎖
  assert.deepEqual(cmds[2], {
    cmd: 'xdotool',
    args: ['windowmove', '12345', '0', '0', 'windowsize', '12345', '1280', '720'],
  });
  // kiosk 通常運用へ戻すため fullscreen を再付与する
  assert.deepEqual(cmds[3], { cmd: 'xdotool', args: ['windowmap', '12345'] });
  assert.deepEqual(cmds[4], { cmd: 'wmctrl', args: ['-i', '-r', '12345', '-b', 'add,fullscreen'] });
  const custom = buildPipExitCommands('12345', { w: 1920, h: 1080, x: 0, y: 0 });
  assert.ok(custom[2].args.includes('1920'));
  assert.equal(DEFAULT_RESTORE_RECT.w, 1280);
  assert.equal(DEFAULT_RESTORE_RECT.h, 720);
});

test('buildPipParkCommands uses the safe small window and confirms below around map', () => {
  const cmds = buildPipParkCommands('12345');
  assert.equal(cmds.length, 7);
  assert.deepEqual(cmds[0], { cmd: 'wmctrl', args: ['-i', '-r', '12345', '-b', 'remove,above,below'] });
  assert.deepEqual(cmds[1], { cmd: 'wmctrl', args: ['-i', '-r', '12345', '-b', 'add,below'] });
  assert.deepEqual(cmds[2], { cmd: 'wmctrl', args: ['-i', '-r', '12345', '-b', 'remove,fullscreen'] });
  assert.deepEqual(cmds[3], { cmd: 'wmctrl', args: ['-i', '-r', '12345', '-b', 'remove,maximized_vert,maximized_horz'] });
  assert.deepEqual(cmds[4], {
    cmd: 'xdotool',
    args: ['windowsize', '12345', '500', '180', 'windowmove', '12345', '100', '150'],
  });
  assert.deepEqual(cmds[5], { cmd: 'xdotool', args: ['windowmap', '12345'] });
  assert.deepEqual(cmds[6], { cmd: 'wmctrl', args: ['-i', '-r', '12345', '-b', 'add,below'] });
  assert.deepEqual({ ...HIDDEN_PARK_RECT }, { w: 500, h: 180, x: 100, y: 150 });
  // park は配信面を奪わないことが本質なので fullscreen/above を戻してはいけない
  assert.equal(cmds.some((c) => c.args.includes('add,fullscreen')), false);
  assert.equal(cmds.some((c) => c.args.includes('add,above')), false);
});

test('all command builders reset z-order first and never mix add,above with add,below', () => {
  const builders = [
    buildPipEnterCommands('12345', { w: 320, h: 180, x: 960, y: 540 }),
    buildPipExitCommands('12345'),
    buildPipParkCommands('12345'),
  ];
  for (const cmds of builders) {
    assert.deepEqual(cmds[0].args, ['-i', '-r', '12345', '-b', 'remove,above,below']);
    assert.equal(
      cmds.some((c) => c.args.includes('add,above')) && cmds.some((c) => c.args.includes('add,below')),
      false,
    );
  }
});

// ---------- pipMetricsOverride ----------

test('pipMetricsOverride matches the confirmed CDP parameters', () => {
  assert.deepEqual(pipMetricsOverride({ w: 320, h: 180 }), {
    width: 320, height: 180, deviceScaleFactor: 1, mobile: false,
  });
});

// ---------- decidePipTarget（3 モード） ----------

test('decidePipTarget is fullscreen only when yield is inactive', () => {
  assert.deepEqual(decidePipTarget(null), { mode: 'fullscreen' });
  assert.deepEqual(decidePipTarget({ active: false }), { mode: 'fullscreen' });
});

test('decidePipTarget is hidden for active yield without valid show rect', () => {
  assert.deepEqual(decidePipTarget({ active: true }), { mode: 'hidden' }, 'pip_mode 既定は hidden');
  assert.deepEqual(decidePipTarget({ active: true, pip_mode: 'hidden', pip_rect: '320x180@960,540' }), { mode: 'hidden' });
  assert.deepEqual(decidePipTarget({ active: true, pip_mode: 'show' }), { mode: 'hidden' }, 'rect 欠落は fail-closed');
  assert.deepEqual(decidePipTarget({ active: true, pip_mode: 'show', pip_rect: 'garbage' }), { mode: 'hidden' });
  // 画面外・最小寸法未満の矩形は hidden に倒す。
  assert.deepEqual(decidePipTarget({ active: true, pip_mode: 'show', pip_rect: '320x180@961,540' }), { mode: 'hidden' });
  assert.deepEqual(decidePipTarget({ active: true, pip_mode: 'show', pip_rect: '63x180@960,540' }), { mode: 'hidden' });
});

test('decidePipTarget is pip for active yield with show and any valid on-screen rect', () => {
  assert.deepEqual(decidePipTarget({ active: true, pip_mode: 'show', pip_rect: '320x180@960,540' }),
    { mode: 'pip', rect: { w: 320, h: 180, x: 960, y: 540 } });
  assert.deepEqual(decidePipTarget({ active: true, pip_mode: 'show', pip_rect: '320x180@(960,0)' }),
    { mode: 'pip', rect: { w: 320, h: 180, x: 960, y: 0 } });
  assert.deepEqual(decidePipTarget({ active: true, pip_mode: 'show', pip_rect: '144x81@(808,635)' }),
    { mode: 'pip', rect: { w: 144, h: 81, x: 808, y: 635 } });
});

// ---------- pipEnter / pipExit / pipPark with injected fakes ----------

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
      evalCalls.push({ fn: fn.toString().slice(0, 60), arg });
      return { ok: true };
    },
    context: () => ({ newCDPSession: async () => client }),
  };
}

test('pipEnter follows the confirmed sequence order', async () => {
  const page = fakePage();
  const ran = [];
  const xsh = (cmd, args) => { ran.push({ cmd, args: args.join(' ') }); return ''; };
  const rect = { w: 320, h: 180, x: 960, y: 540 };
  const out = await pipEnter({ page, winId: '99', rect, xsh });

  // X11 側: remove,above,below → remove,fullscreen → 連鎖 size+move → add,above
  assert.deepEqual(ran[0], { cmd: 'wmctrl', args: '-i -r 99 -b remove,above,below' });
  assert.deepEqual(ran[1], { cmd: 'wmctrl', args: '-i -r 99 -b remove,fullscreen' });
  assert.equal(ran[2].cmd, 'python3');
  assert.deepEqual(ran[3], { cmd: 'xdotool', args: 'windowsize 99 320 180 windowmove 99 960 540' });
  assert.deepEqual(ran[4], { cmd: 'wmctrl', args: '-i -r 99 -b add,above' });

  // CDP override は CSS 注入より先（確定シーケンス 3→4）
  const cdpIdx = out.steps.findIndex((s) => s.step === 'cdp.setDeviceMetricsOverride');
  const cssIdx = out.steps.findIndex((s) => s.step === 'css.apply');
  assert.ok(cdpIdx >= 0 && cssIdx >= 0 && cdpIdx < cssIdx, 'CDP override before CSS');
  assert.deepEqual(page.cdpCalls[0], {
    method: 'Emulation.setDeviceMetricsOverride',
    params: { width: 320, height: 180, deviceScaleFactor: 1, mobile: false },
  });
  // 全体順序: window ops → cdp → css → fps.set → above
  const order = out.steps.map((s) => s.step);
  assert.deepEqual(order, [
    'remove,above,below', 'remove,fullscreen', 'relax-min-size', 'windowsize+windowmove',
    'cdp.setDeviceMetricsOverride', 'css.apply', 'fps.set', 'add,above',
  ]);
  assert.ok(out.steps.every((s) => s.ok));
});

test('pipEnter continues remaining steps when one fails', async () => {
  const page = { evaluate: async () => { throw new Error('cdp gone'); }, context: () => ({ newCDPSession: async () => { throw new Error('no cdp'); } }) };
  const ran = [];
  const xsh = (cmd, args) => { ran.push({ cmd }); return ''; };
  const out = await pipEnter({ page, winId: '99', rect: { w: 320, h: 180, x: 960, y: 540 }, xsh });
  assert.equal(out.steps.find((s) => s.step === 'css.apply').ok, false);
  assert.equal(ran.length, 5, 'all five window ops must still run when CDP/CSS fail');
});

test('pipExit pairs CSS removal with CDP clear before window restore', async () => {
  const page = fakePage();
  const ran = [];
  const xsh = (cmd, args) => { ran.push({ cmd, args: args.join(' ') }); return ''; };
  const out = await pipExit({ page, winId: '99', xsh });
  const order = out.steps.map((s) => s.step);
  // 必須ペア: css.remove と cdp.clearDeviceMetricsOverride が先頭ペアで揃い、
  // yield FPS 制限の復元（fps.restore）が teardown 内で続く
  assert.deepEqual(order.slice(0, 3), ['css.remove', 'cdp.clearDeviceMetricsOverride', 'fps.restore']);
  // 別セッションの残留 override を消すため、復帰寸法を同じセッションへ
  // 張り直してから clear する。
  assert.deepEqual(page.cdpCalls[0], {
    method: 'Emulation.setDeviceMetricsOverride',
    params: { width: 1280, height: 720, deviceScaleFactor: 1, mobile: false },
  });
  assert.deepEqual(page.cdpCalls[1], { method: 'Emulation.clearDeviceMetricsOverride', params: undefined });
  // その後 remove,above,below → move+size → add,fullscreen
  assert.deepEqual(ran[0], { cmd: 'wmctrl', args: '-i -r 99 -b remove,above,below' });
  assert.deepEqual(ran[1], { cmd: 'wmctrl', args: '-i -r 99 -b remove,maximized_vert,maximized_horz' });
  assert.deepEqual(ran[2], { cmd: 'xdotool', args: 'windowmove 99 0 0 windowsize 99 1280 720' });
  assert.deepEqual(ran[3], { cmd: 'xdotool', args: 'windowmap 99' });
  assert.deepEqual(ran[4], { cmd: 'wmctrl', args: '-i -r 99 -b add,fullscreen' });
  assert.equal(order.at(-1), 'stage.restore');
});

test('pipExit clears a stale cross-session override using the restore rect on the same session', async () => {
  const page = fakePage();
  const out = await pipExit({
    page,
    winId: null,
    restore: { w: 640, h: 360, x: 0, y: 0 },
    xsh: () => '',
  });
  assert.deepEqual(page.cdpCalls, [
    {
      method: 'Emulation.setDeviceMetricsOverride',
      params: { width: 640, height: 360, deviceScaleFactor: 1, mobile: false },
    },
    { method: 'Emulation.clearDeviceMetricsOverride', params: undefined },
  ]);
  assert.ok(out.steps.some((s) => s.step === 'cdp.clearDeviceMetricsOverride' && s.ok));
});

test('clearMetricsOverride re-asserts the target viewport on the same client before clearing', async () => {
  const calls = [];
  const client = {
    send: async (method, params) => { calls.push({ method, params }); },
  };
  const out = await clearMetricsOverride(client, { w: 144, h: 81 });
  assert.deepEqual(out, { cleared: true });
  assert.deepEqual(calls, [
    {
      method: 'Emulation.setDeviceMetricsOverride',
      params: { width: 144, height: 81, deviceScaleFactor: 1, mobile: false },
    },
    { method: 'Emulation.clearDeviceMetricsOverride', params: undefined },
  ]);
});

test('pipPark applies DOM convergence, parks the safe small window below, and never re-adds fullscreen', async () => {
  const page = fakePage();
  const ran = [];
  const xsh = (cmd, args) => { ran.push({ cmd, args: args.join(' ') }); return ''; };
  const out = await pipPark({ page, winId: '99', xsh });
  const order = out.steps.map((s) => s.step);
  assert.deepEqual(order.slice(0, 3), ['css.apply', 'cdp.clearDeviceMetricsOverride', 'fps.set']);
  assert.deepEqual(page.cdpCalls[0], {
    method: 'Emulation.setDeviceMetricsOverride',
    params: { width: 500, height: 180, deviceScaleFactor: 1, mobile: false },
  });
  assert.deepEqual(page.cdpCalls[1], { method: 'Emulation.clearDeviceMetricsOverride', params: undefined });
  assert.equal(ran.some((r) => r.args.includes('add,fullscreen')), false, 'park must not re-add fullscreen');
  assert.equal(ran.some((r) => r.args.includes('add,above')), false, 'park must not add above');
  assert.deepEqual(ran[0], { cmd: 'wmctrl', args: '-i -r 99 -b remove,above,below' });
  assert.deepEqual(ran[1], { cmd: 'wmctrl', args: '-i -r 99 -b add,below' });
  assert.equal(ran.filter((r) => r.args.includes('add,below')).length, 2, 'below is applied before and after map');
  assert.equal(ran.some((r) => r.args === 'windowmap 99'), true);
  const sizeMove = ran.find((r) => r.args.startsWith('windowsize '));
  assert.deepEqual(sizeMove.args, 'windowsize 99 500 180 windowmove 99 100 150');
  assert.equal(ran.some((r) => r.args.includes('1280') || r.args.includes('720')), false);
});

test('pipPark keeps the legacy restore argument as an explicit park rect override', async () => {
  const ran = [];
  const xsh = (cmd, args) => { ran.push(args.join(' ')); return ''; };
  await pipPark({
    page: fakePage(),
    winId: '99',
    restore: { w: 640, h: 360, x: 20, y: 30 },
    xsh,
  });
  assert.equal(ran.some((args) => args.includes('windowsize 99 640 360 windowmove 99 20 30')), true);
});

test('pipPark without winId applies only the three DOM steps and does not throw', async () => {
  const page = fakePage();
  const ran = [];
  const out = await pipPark({ page, winId: null, xsh: (cmd, args) => { ran.push({ cmd, args }); return ''; } });
  assert.equal(ran.length, 0, 'no X11 calls without winId');
  assert.deepEqual(out.steps.map((s) => s.step), ['css.apply', 'cdp.clearDeviceMetricsOverride', 'fps.set']);
  assert.ok(out.steps.every((s) => s.ok));
});

test('z-order reset failure is fail-closed for terminal above/below/fullscreen transitions', async () => {
  const rect = { w: 320, h: 180, x: 960, y: 540 };
  const failingXsh = (ran) => (cmd, args) => {
    const joined = args.join(' ');
    ran.push(joined);
    if (joined.includes('remove,above,below')) throw new Error('wmctrl unavailable');
    return '';
  };

  const enterRan = [];
  const enterOut = await pipEnter({
    page: fakePage(), winId: '99', rect, xsh: failingXsh(enterRan),
  });
  assert.equal(enterRan.some((args) => args.includes('add,above')), false, 'pipEnter must not execute add,above');
  assert.equal(enterRan.some((args) => args.includes('remove,fullscreen')), true, 'pipEnter still performs best-effort teardown');
  assert.equal(enterRan.some((args) => args.includes('windowsize 99 320 180')), true);
  assert.deepEqual(
    enterOut.steps.find((s) => s.step === 'add,above'),
    { step: 'add,above', ok: false, error: 'zorder-reset-failed' },
  );

  const exitRan = [];
  const exitOut = await pipExit({ page: fakePage(), winId: '99', xsh: failingXsh(exitRan) });
  assert.equal(exitRan.some((args) => args.includes('add,fullscreen')), false, 'pipExit must not execute add,fullscreen');
  assert.deepEqual(
    exitOut.steps.find((s) => s.step === '-i -r <win> -b add,fullscreen'),
    { step: '-i -r <win> -b add,fullscreen', ok: false, error: 'zorder-reset-failed' },
  );

  const parkRan = [];
  const parkOut = await pipPark({ page: fakePage(), winId: '99', xsh: failingXsh(parkRan) });
  assert.equal(parkRan.some((args) => args.includes('add,below')), false, 'pipPark must not execute add,below');
  assert.equal(parkRan.some((args) => args.includes('remove,fullscreen')), true, 'pipPark still performs best-effort teardown');
  assert.equal(parkRan.some((args) => args.includes('windowmap 99')), true);
  assert.equal(
    parkOut.steps.filter((s) => s.step === '-i -r <win> -b add,below'
      && s.ok === false && s.error === 'zorder-reset-failed').length,
    2,
    'both pre-map and post-map add,below transitions are recorded as skipped',
  );
});

// ---------- zero-residue DOM contract ----------

test('apply/remove roundtrip leaves zero residue in a fake DOM', async () => {
  const elements = new Map();
  const headChildren = [];
  const fakeDocument = {
    getElementById: (id) => elements.get(id) || null,
    createElement: (tag) => {
      const el = {
        tag,
        id: '',
        textContent: '',
        remove() {
          elements.delete(el.id);
          const idx = headChildren.indexOf(el);
          if (idx >= 0) headChildren.splice(idx, 1);
        },
      };
      return el;
    },
    head: {
      appendChild: (el) => {
        headChildren.push(el);
        if (el.id) elements.set(el.id, el);
      },
    },
  };
  const originalDocument = globalThis.document;
  globalThis.document = fakeDocument;
  try {
    const page = { evaluate: async (fn, arg) => fn(arg) };
    const applied = await applyPipDom(page);
    assert.equal(applied.applied, true);
    assert.ok(fakeDocument.getElementById(PIP_STYLE_ID), 'style element injected');
    const removed = await removePipDom(page);
    assert.equal(removed.removed, true);
    assert.equal(fakeDocument.getElementById(PIP_STYLE_ID), null);
    assert.equal(headChildren.length, 0, 'no residual elements in head');
    const again = await removePipDom(page);
    assert.equal(again.removed, false);
  } finally {
    if (originalDocument === undefined) delete globalThis.document;
    else globalThis.document = originalDocument;
  }
});

test('apply/remove PipDom never writes inline styles (residue-free by construction)', () => {
  const src = applyPipDom.toString() + '\n' + removePipDom.toString() + '\n' + buildPipCss.toString();
  assert.equal(src.includes('.style.'), false, 'must not touch element inline styles');
});

// ---------- default rect constant ----------

test('DEFAULT_PIP_RECT is a valid generic screen-bounded rect', () => {
  assert.deepEqual({ ...DEFAULT_PIP_RECT }, { w: 256, h: 144, x: 992, y: 560 });
  assert.deepEqual(parsePipRect(`${DEFAULT_PIP_RECT.w}x${DEFAULT_PIP_RECT.h}@${DEFAULT_PIP_RECT.x},${DEFAULT_PIP_RECT.y}`), { ...DEFAULT_PIP_RECT });
});

test('browser roundtrip: crop applies over production-like inline layout and restores exactly', async (t) => {
  let chromium;
  try {
    ({ chromium } = await import('playwright'));
  } catch {
    t.skip('playwright unavailable');
    return;
  }
  let browser;
  try {
    browser = await chromium.launch({ headless: true });
  } catch {
    t.skip('chromium binary unavailable');
    return;
  }
  try {
    const page = await browser.newPage({ viewport: { width: 320, height: 180 } });
    await page.setContent(`<!DOCTYPE html><html><head><style>
      #unity-container.unity-desktop { position: absolute; left: 50%; top: 50%; transform: translate(-50%, -50%); width: 960px; height: 540px; }
    </style></head><body>
      <div id="unity-container" class="unity-desktop">
        <canvas id="unity-canvas" width="576" height="324"></canvas>
        <div id="unity-loading-bar">loading</div>
        <div id="unity-footer">footer</div>
      </div>
      <div id="soren-direct-stream-stage">stage rails</div>
      <iframe id="soren-direct-stream-overlay-event" style="position: fixed; inset: 0px; width: 100vw; height: 100vh;"></iframe>
      <iframe id="soren-direct-stream-overlay-event-buffer" style="position: fixed; left: 0px; top: 0px;"></iframe>
      <iframe id="soren-direct-stream-overlay-twica" style="position: fixed; inset: 0px; width: 100vw; height: 100vh; transform: translateX(10px);"></iframe>
    </body></html>`);
    await page.evaluate(() => {
      const c = document.getElementById('unity-container');
      c.style.position = 'fixed';
      c.style.left = '0';
      c.style.top = '0';
      c.style.width = '960px';
      c.style.height = '540px';
      c.style.transform = 'none';
    });
    const before = await page.evaluate(() => {
      const c = document.getElementById('unity-container');
      const canvas = document.getElementById('unity-canvas');
      return {
        containerRect: JSON.parse(JSON.stringify(c.getBoundingClientRect())),
        containerInline: c.getAttribute('style'),
        canvasInline: canvas.getAttribute('style'),
        overlayInline: Object.fromEntries([
          'soren-direct-stream-overlay-event',
          'soren-direct-stream-overlay-event-buffer',
          'soren-direct-stream-overlay-twica',
        ].map((id) => [id, document.getElementById(id).getAttribute('style')])),
      };
    });

    await applyPipDom(page);

    const during = await page.evaluate(() => {
      const c = document.getElementById('unity-container');
      const canvas = document.getElementById('unity-canvas');
      const cs = getComputedStyle(c);
      const canvasRect = canvas.getBoundingClientRect();
      return {
        position: cs.position,
        transform: cs.transform,
        canvasRect: { x: canvasRect.x, y: canvasRect.y, w: canvasRect.width, h: canvasRect.height },
        footerVisible: getComputedStyle(document.getElementById('unity-footer')).display !== 'none',
        loadingVisible: getComputedStyle(document.getElementById('unity-loading-bar')).display !== 'none',
        stageVisible: getComputedStyle(document.getElementById('soren-direct-stream-stage')).display !== 'none',
        overlayVisible: Object.fromEntries([
          'soren-direct-stream-overlay-event',
          'soren-direct-stream-overlay-event-buffer',
          'soren-direct-stream-overlay-twica',
        ].map((id) => [id, getComputedStyle(document.getElementById(id)).display !== 'none'])),
      };
    });
    assert.equal(during.position, 'fixed');
    assert.equal(during.transform, 'none');
    assert.ok(Math.abs(during.canvasRect.w - 320) < 1.5, `canvas width ~320, got ${during.canvasRect.w}`);
    assert.ok(Math.abs(during.canvasRect.h - 180) < 1.5, `canvas height ~180, got ${during.canvasRect.h}`);
    assert.ok(Math.abs(during.canvasRect.x - 0) < 1.5, `offset x ~0, got ${during.canvasRect.x}`);
    assert.ok(Math.abs(during.canvasRect.y - 0) < 1.5, `offset y ~0, got ${during.canvasRect.y}`);
    assert.equal(during.footerVisible, false);
    assert.equal(during.loadingVisible, false);
    assert.equal(during.stageVisible, false);
    assert.deepEqual(during.overlayVisible, {
      'soren-direct-stream-overlay-event': false,
      'soren-direct-stream-overlay-event-buffer': false,
      'soren-direct-stream-overlay-twica': false,
    });

    // TwiCa の legacy owner が iframe を再生成しても、id 接頭辞セレクタなら
    // 再生成後の新要素へそのまま効く。inline style は再生成要素側のものを壊さない。
    const regeneratedTwica = await page.evaluate((inlineStyle) => {
      document.getElementById('soren-direct-stream-overlay-twica')?.remove();
      const frame = document.createElement('iframe');
      frame.id = 'soren-direct-stream-overlay-twica';
      frame.setAttribute('style', inlineStyle);
      document.body.appendChild(frame);
      return {
        display: getComputedStyle(frame).display,
        inline: frame.getAttribute('style'),
      };
    }, before.overlayInline['soren-direct-stream-overlay-twica']);
    assert.equal(regeneratedTwica.display, 'none', 'regenerated TwiCa iframe stays hidden');
    assert.equal(regeneratedTwica.inline, before.overlayInline['soren-direct-stream-overlay-twica']);

    const removed = await removePipDom(page);
    assert.equal(removed.removed, true);
    const after = await page.evaluate(() => {
      const c = document.getElementById('unity-container');
      const canvas = document.getElementById('unity-canvas');
      return {
        containerRect: JSON.parse(JSON.stringify(c.getBoundingClientRect())),
        containerInline: c.getAttribute('style'),
        canvasInline: canvas.getAttribute('style'),
        pipStylePresent: Boolean(document.getElementById('soren-pip-override')),
        footerVisible: getComputedStyle(document.getElementById('unity-footer')).display !== 'none',
        overlayVisible: Object.fromEntries([
          'soren-direct-stream-overlay-event',
          'soren-direct-stream-overlay-event-buffer',
          'soren-direct-stream-overlay-twica',
        ].map((id) => [id, getComputedStyle(document.getElementById(id)).display !== 'none'])),
        overlayInline: Object.fromEntries([
          'soren-direct-stream-overlay-event',
          'soren-direct-stream-overlay-event-buffer',
          'soren-direct-stream-overlay-twica',
        ].map((id) => [id, document.getElementById(id).getAttribute('style')])),
      };
    });
    assert.equal(after.pipStylePresent, false);
    assert.equal(after.containerInline, before.containerInline, 'container inline style untouched');
    assert.equal(after.canvasInline ?? null, before.canvasInline ?? null, 'canvas inline style untouched');
    assert.equal(after.containerRect.width, before.containerRect.width);
    assert.equal(after.containerRect.height, before.containerRect.height);
    assert.equal(after.footerVisible, true, 'footer visible again after restore');
    assert.deepEqual(after.overlayVisible, {
      'soren-direct-stream-overlay-event': true,
      'soren-direct-stream-overlay-event-buffer': true,
      'soren-direct-stream-overlay-twica': true,
    }, 'overlay iframes become visible again after restore');
    assert.deepEqual(after.overlayInline, before.overlayInline, 'overlay iframe inline styles untouched');
  } finally {
    await browser.close().catch(() => {});
  }
});

test('browser roundtrip: pipExit restores staged canvas box after template resize overwrites it', async (t) => {
  let chromium;
  try {
    ({ chromium } = await import('playwright'));
  } catch {
    t.skip('playwright unavailable');
    return;
  }
  let browser;
  try {
    browser = await chromium.launch({ headless: true, args: ['--window-size=1280,720'] });
  } catch {
    t.skip('chromium binary unavailable');
    return;
  }
  try {
    const context = await browser.newContext({ viewport: null });
    const page = await context.newPage();
    await page.setContent(`<!DOCTYPE html><html><body>
      <div id="unity-container" class="unity-desktop">
        <canvas id="unity-canvas" width="576" height="324"></canvas>
      </div>
      <script>
        function fitCanvas() {
          const c = document.getElementById('unity-canvas');
          c.style.width = window.innerWidth + 'px';
          c.style.height = window.innerHeight + 'px';
        }
        fitCanvas();
        window.addEventListener('resize', fitCanvas);
      </script>
    </body></html>`);
    await page.evaluate(() => {
      const container = document.getElementById('unity-container');
      container.style.position = 'fixed';
      container.style.left = '0';
      container.style.top = '90px';
      container.style.width = '960px';
      container.style.height = '540px';
      container.style.overflow = 'hidden';
      const canvas = document.getElementById('unity-canvas');
      canvas.style.width = '960px';
      canvas.style.height = '540px';
      // PiP 解除直後にテンプレートの resize が canvas を全画面寸法へ上書きした状態。
      canvas.style.width = '1280px';
      canvas.style.height = '720px';
    });

    const out = await pipExit({ page, winId: null, xsh: () => '' });
    assert.ok(out.steps.some((s) => s.step === 'stage.restore' && s.ok));
    const restored = await page.evaluate(() => {
      const canvas = document.getElementById('unity-canvas');
      return { width: canvas.style.width, height: canvas.style.height };
    });
    assert.deepEqual(restored, { width: '960px', height: '540px' });

    // 以後の resize でも、先に走るテンプレートの fitCanvas の後で guard が戻す。
    await page.evaluate(() => window.dispatchEvent(new Event('resize')));
    const afterResize = await page.evaluate(() => {
      const canvas = document.getElementById('unity-canvas');
      return { width: canvas.style.width, height: canvas.style.height };
    });
    assert.deepEqual(afterResize, { width: '960px', height: '540px' });

    const direct = await restoreStageCanvasBox(page);
    assert.equal(direct.applied, true);
    assert.equal(direct.width, '960px');
    assert.equal(direct.height, '540px');
  } finally {
    await browser.close().catch(() => {});
  }
});

test('browser roundtrip: cross-session metrics override is cleared on PiP exit', async (t) => {
  let chromium;
  try {
    ({ chromium } = await import('playwright'));
  } catch {
    t.skip('playwright unavailable');
    return;
  }
  let browser;
  try {
    browser = await chromium.launch({ headless: true, args: ['--window-size=1280,720'] });
  } catch {
    t.skip('chromium binary unavailable');
    return;
  }
  try {
    const context = await browser.newContext({ viewport: null });
    const page = await context.newPage();
    await page.setContent('<!doctype html><html><body>viewport</body></html>');
    const initial = await page.evaluate(() => [innerWidth, innerHeight]);

    // PiP enter: separate CDP session, then detach (the CLI is its own process).
    const enter = await context.newCDPSession(page);
    await enter.send('Emulation.setDeviceMetricsOverride', {
      width: 144, height: 81, deviceScaleFactor: 1, mobile: false,
    });
    await enter.detach();
    assert.deepEqual(await page.evaluate(() => [innerWidth, innerHeight]), [144, 81]);

    // PiP exit: a fresh session's clear alone cannot remove the stale override.
    const exit = await context.newCDPSession(page);
    await clearMetricsOverride(exit, { w: 1280, h: 720 });
    await exit.detach();
    assert.deepEqual(
      await page.evaluate(() => [innerWidth, innerHeight]),
      initial,
      'viewport must follow the real window again after PiP exit',
    );
  } finally {
    await browser.close().catch(() => {});
  }
});

// ---------- yield FPS 制限のペア管理（段階 3 追加要件） ----------

test('yieldRenderFps defaults to 3 and honors env override with fallback', async () => {
  const { yieldRenderFps, DEFAULT_YIELD_RENDER_FPS } = await import('../lib/pip_control.mjs');
  assert.equal(DEFAULT_YIELD_RENDER_FPS, 3);
  assert.equal(yieldRenderFps({}), 3);
  assert.equal(yieldRenderFps({ SOREN_YIELD_RENDER_FPS: '7' }), 7);
  assert.equal(yieldRenderFps({ SOREN_YIELD_RENDER_FPS: '0' }), 3);
  assert.equal(yieldRenderFps({ SOREN_YIELD_RENDER_FPS: 'abc' }), 3);
  assert.equal(yieldRenderFps({ SOREN_YIELD_RENDER_FPS: '-2' }), 3);
});

test('fps pairing: enter sets low fps, park keeps it, exit restores startup fps', async () => {
  // page 内の切替口（browser_frame_limiter 注入版）を模した fake。
  // 起動時 fps は 20 とし、set(0) でそれへ戻る契約を固定する。
  const fpsLog = [];
  const page = {
    evaluate: async (fn, arg) => {
      const src = fn.toString();
      if (src.includes('__sorenSetRenderFps')) {
        fpsLog.push(arg);
        return { applied: true, fps: arg > 0 ? arg : 20 };
      }
      return { ok: true };
    },
    context: () => ({ newCDPSession: async () => ({ send: async () => {}, detach: async () => {} }) }),
  };
  const xsh = () => '';
  const rect = { w: 320, h: 180, x: 960, y: 540 };

  await pipEnter({ page, winId: '99', rect, xsh });
  assert.deepEqual(fpsLog, [3], 'enter は既定 3fps へ落とす');

  await pipPark({ page, winId: '99', xsh });
  assert.deepEqual(fpsLog, [3, 3], 'park でも yield fps を維持（復元しない）');

  await pipExit({ page, winId: '99', xsh });
  assert.deepEqual(fpsLog, [3, 3, 0], 'exit は 0=起動時 FPS 復元で必ずペアを閉じる');
});

test('fps restore happens even when window id is missing (fail-closed pair)', async () => {
  const fpsLog = [];
  const page = {
    evaluate: async (fn, arg) => {
      if (fn.toString().includes('__sorenSetRenderFps')) {
        fpsLog.push(arg);
        return { applied: true, fps: 20 };
      }
      return { ok: true };
    },
    context: () => ({ newCDPSession: async () => ({ send: async () => {}, detach: async () => {} }) }),
  };
  // winId なし（異常終了でウィンドウ消失）でも fps.restore は試みる
  const out = await pipExit({ page, winId: null, xsh: () => '' });
  assert.deepEqual(fpsLog, [0]);
  assert.ok(out.steps.some((s) => s.step === 'fps.restore' && s.ok));
});

test('fps control is a no-op when the frame limiter is absent (no regression)', async () => {
  // limiter 未導入ページ: __sorenSetRenderFps が無くても例外なく進む
  const page = {
    evaluate: async () => ({ applied: false, reason: 'limiter-absent' }),
    context: () => ({ newCDPSession: async () => ({ send: async () => {}, detach: async () => {} }) }),
  };
  const out = await pipEnter({ page, winId: '99', rect: { w: 320, h: 180, x: 960, y: 540 }, xsh: () => '' });
  assert.ok(out.steps.every((s) => s.ok), 'limiter 不在でも全ステップ成功扱い');
});

// ---------- CDP endpoint / port 解決（9322 vs 9222 不一致の回帰防止） ----------

test('resolveCdpEndpoint keeps url and port consistent from endpoint file', () => {
  assert.deepEqual(
    resolveCdpEndpoint(JSON.stringify({ url: 'http://localhost:9322', port: 9322 }), {}),
    { url: 'http://localhost:9322', port: 9322 },
  );
  assert.deepEqual(
    resolveCdpEndpoint({ url: 'http://127.0.0.1:9444' }, { SOREN_CDP_PORT: '9222' }),
    { url: 'http://127.0.0.1:9444', port: 9444 },
  );
  assert.deepEqual(
    resolveCdpEndpoint({ port: 9555 }, { SOREN_CDP_PORT: '9222' }),
    { url: 'http://localhost:9555', port: 9555 },
  );
  assert.deepEqual(
    resolveCdpEndpoint({ url: 'http://localhost:9322', port: 9999 }, {}),
    { url: 'http://localhost:9322', port: 9322 },
  );
});

test('resolveCdpEndpoint falls back cleanly on missing or invalid data', () => {
  assert.deepEqual(resolveCdpEndpoint(null, {}), { url: 'http://localhost:9222', port: 9222 });
  assert.deepEqual(resolveCdpEndpoint('{broken', { SOREN_CDP_PORT: '9322' }), { url: 'http://localhost:9322', port: 9322 });
  assert.deepEqual(resolveCdpEndpoint(null, { SOREN_CDP_PORT: '9322abc' }), { url: 'http://localhost:9222', port: 9222 });
  assert.deepEqual(resolveCdpEndpoint({ url: 'not-a-url', port: 70000 }, {}), { url: 'http://localhost:9222', port: 9222 });
  assert.deepEqual(resolveCdpEndpoint({ url: 'ftp://localhost:9322', port: 9322 }, {}), { url: 'http://localhost:9322', port: 9322 });
});

test('tools/pip_control.mjs wires resolved cdpUrl and cdpPort to all commands', async () => {
  const fs = await import('node:fs');
  const src = fs.readFileSync(new URL('../tools/pip_control.mjs', import.meta.url), 'utf8');
  assert.ok(src.includes('resolveCdpEndpoint'), 'must reuse shared resolveCdpEndpoint helper');
  assert.equal((src.match(/findGameWindowId\(\{ display: DISPLAY, cdpPort \}\)/g) || []).length, 3);
  assert.equal((src.match(/await connectGamePage\(cdpUrl\)/g) || []).length, 3);
  assert.equal(src.includes('cdpPort: CDP_PORT'), false, 'must not pass static env port separately');
  assert.ok(src.includes('parsePipRect(rawArg)'), 'enter must accept only a concrete rect argument');
  assert.equal(src.includes('resolvePipSize'), false, 'preset resolution must not live in the CLI');
  assert.ok(src.includes("parseRestoreRect(process.env.SOREN_PIP_RESTORE_RECT || '')"),
    'restore override must use the stricter restore parser');
});
