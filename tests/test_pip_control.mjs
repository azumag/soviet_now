import assert from 'node:assert/strict';
import test from 'node:test';

import {
  applyPipDom,
  removePipDom,
  buildPipCss,
  buildPipEnterCommands,
  buildPipExitCommands,
  buildPipParkCommands,
  decidePipTarget,
  parsePipRect,
  pipCropGeometry,
  pipEnter,
  pipExit,
  pipPark,
  pipMetricsOverride,
  PIP_HIDE_SELECTORS,
  PIP_STYLE_ID,
  DEFAULT_PIP_RECT,
  DEFAULT_RESTORE_RECT,
} from '../lib/pip_control.mjs';

// ---------- parsePipRect（右端寄せ制約つき） ----------

test('parsePipRect accepts the confirmed bottom-right rect forms', () => {
  assert.deepEqual(parsePipRect('320x180@960,540'), { w: 320, h: 180, x: 960, y: 540 });
  assert.deepEqual(parsePipRect('320x180 @ (960,540)'), { w: 320, h: 180, x: 960, y: 540 });
  assert.deepEqual(parsePipRect('320x180@(960,540)'), { w: 320, h: 180, x: 960, y: 540 });
  assert.deepEqual(parsePipRect('320x180 @ (960,0)'), { w: 320, h: 180, x: 960, y: 0 });
});

test('parsePipRect enforces the right-edge constraint (x + width == 1280)', () => {
  // kiosk 最小幅 500px クランプで余り幅が画面右外へ逃げるのは右端一致のときだけ。
  for (const bad of ['320x180@959,540', '300x180@960,540', '320x180@0,540',
    '240x135@968,38', '320x180@961,540']) {
    assert.equal(parsePipRect(bad), null, `must reject non-right-edge: ${bad}`);
  }
  // 右端一致で幅が違っても受理する（320 以外の幅も契約上は許容）
  assert.deepEqual(parsePipRect('400x180@880,540'), { w: 400, h: 180, x: 880, y: 540 });
});

test('parsePipRect rejects broken/out-of-screen input fail-closed', () => {
  for (const bad of ['', 'abc', '320x180', '320x180@', 'x180@960,540', '320x180@960',
    '0x180@960,540', '8x8@960,540', '320x180@-1,540', '320x180@960,-5',
    '320x180@960,541', '320x200@960,540', null, undefined, 42]) {
    assert.equal(parsePipRect(bad), null, `must reject: ${String(bad)}`);
  }
});

// ---------- pipCropGeometry ----------

test('pipCropGeometry implements the 150% center crop example', () => {
  const geo = pipCropGeometry(320, 180);
  assert.equal(geo.canvasW, 480);
  assert.equal(geo.canvasH, 270);
  assert.equal(geo.offsetX, -80);
  assert.equal(geo.offsetY, -45);
  assert.equal(geo.canvasCenter.x + geo.offsetX, geo.viewportCenter.x);
  assert.equal(geo.canvasCenter.y + geo.offsetY, geo.viewportCenter.y);
});

// ---------- buildPipCss ----------

test('buildPipCss resets the unity-desktop centering with transform none', () => {
  const css = buildPipCss();
  assert.match(css, /#unity-container\.unity-desktop\s*\{/);
  assert.match(css, /transform:\s*none\s*!important/);
  assert.match(css, /position:\s*fixed\s*!important/);
});

test('buildPipCss implements the 150% crop in viewport units', () => {
  const css = buildPipCss();
  assert.match(css, /width:\s*150vw\s*!important/);
  assert.match(css, /height:\s*150vh\s*!important/);
  assert.match(css, /left:\s*-25vw\s*!important/);
  assert.match(css, /top:\s*-25vh\s*!important/);
});

test('buildPipCss hides rails, footer, loading bar, overlay surfaces and scrollbars', () => {
  const css = buildPipCss();
  assert.match(css, /::-webkit-scrollbar\s*\{\s*display:\s*none\s*!important/);
  for (const selector of ['#unity-footer', '#unity-loading-bar', '#soren-direct-stream-stage', '.soren-direct-overlay-surface']) {
    assert.ok(css.includes(`${selector} { display: none !important; }`), `must hide ${selector} with display:none !important`);
    assert.ok(PIP_HIDE_SELECTORS.includes(selector));
  }
  assert.match(css, /overflow:\s*hidden\s*!important/);
});

// ---------- command assembly（確定シーケンス） ----------

test('buildPipEnterCommands chains size+move in one xdotool call, then above', () => {
  const cmds = buildPipEnterCommands('12345', { w: 320, h: 180, x: 960, y: 540 });
  assert.equal(cmds.length, 4);
  assert.deepEqual(cmds[0], { cmd: 'wmctrl', args: ['-i', '-r', '12345', '-b', 'remove,fullscreen'] });
  // 確定シーケンス: windowsize → windowmove を1回の xdotool で連鎖する
  assert.deepEqual(cmds[1], {
    cmd: 'xdotool',
    args: ['windowsize', '12345', '320', '180', 'windowmove', '12345', '960', '540'],
  });
  // hidden park の below と競合しないよう、above を立てる前に剥がす（ペア管理）
  assert.deepEqual(cmds[2], { cmd: 'wmctrl', args: ['-i', '-r', '12345', '-b', 'remove,below'] });
  assert.deepEqual(cmds[3], { cmd: 'wmctrl', args: ['-i', '-r', '12345', '-b', 'add,above'] });
});

test('buildPipExitCommands converges move→size then re-adds fullscreen', () => {
  const cmds = buildPipExitCommands('12345');
  assert.equal(cmds.length, 6);
  assert.deepEqual(cmds[0], { cmd: 'wmctrl', args: ['-i', '-r', '12345', '-b', 'remove,above'] });
  // hidden park の below を残したまま fullscreen 復帰すると配信面の背面に埋もれる
  assert.deepEqual(cmds[1], { cmd: 'wmctrl', args: ['-i', '-r', '12345', '-b', 'remove,below'] });
  assert.deepEqual(cmds[2], { cmd: 'wmctrl', args: ['-i', '-r', '12345', '-b', 'remove,maximized_vert,maximized_horz'] });
  // 確定シーケンス: windowmove → windowsize の順（enter と逆）で1回に連鎖
  assert.deepEqual(cmds[3], {
    cmd: 'xdotool',
    args: ['windowmove', '12345', '0', '0', 'windowsize', '12345', '1280', '720'],
  });
  // kiosk 通常運用へ戻すため fullscreen を再付与する
  assert.deepEqual(cmds[4], { cmd: 'xdotool', args: ['windowmap', '12345'] });
  assert.deepEqual(cmds[5], { cmd: 'wmctrl', args: ['-i', '-r', '12345', '-b', 'add,fullscreen'] });
  const custom = buildPipExitCommands('12345', { w: 1920, h: 1080, x: 0, y: 0 });
  assert.ok(custom[3].args.includes('1920'));
  assert.equal(DEFAULT_RESTORE_RECT.w, 1280);
  assert.equal(DEFAULT_RESTORE_RECT.h, 720);
});

test('buildPipParkCommands removes above, never re-adds fullscreen', () => {
  const cmds = buildPipParkCommands('12345');
  // park は配信面を奪わないことが本質なので fullscreen を戻してはいけない
  assert.equal(cmds.some((c) => c.args.includes('add,fullscreen')), false);
  assert.equal(cmds.some((c) => c.args.includes('remove,above')), true);
  // presenter 矩形内 (0,0) へ通常サイズで移動する
  const move = cmds.find((c) => c.cmd === 'xdotool');
  assert.deepEqual(move.args, ['windowmove', '12345', '0', '0', 'windowsize', '12345', '1280', '720']);
  // Shared overlay は非 ABOVE なので、z-order で背面へ落とす below が必須
  // （Step 3 本番検証で左余白カードを覆った実測）。末尾で付与される。
  assert.deepEqual(cmds[cmds.length - 1], { cmd: 'wmctrl', args: ['-i', '-r', '12345', '-b', 'add,below'] });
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
  // 右端非一致の矩形も hidden に倒す（クランプ残りでコーナー映像を覆わない）
  assert.deepEqual(decidePipTarget({ active: true, pip_mode: 'show', pip_rect: '320x180@959,540' }), { mode: 'hidden' });
});

test('decidePipTarget is pip for active yield with show and valid right-edge rect', () => {
  assert.deepEqual(decidePipTarget({ active: true, pip_mode: 'show', pip_rect: '320x180@960,540' }),
    { mode: 'pip', rect: { w: 320, h: 180, x: 960, y: 540 } });
  assert.deepEqual(decidePipTarget({ active: true, pip_mode: 'show', pip_rect: '320x180@(960,0)' }),
    { mode: 'pip', rect: { w: 320, h: 180, x: 960, y: 0 } });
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

  // X11 側: remove,fullscreen → 連鎖 size+move → remove,below → add,above
  assert.deepEqual(ran[0], { cmd: 'wmctrl', args: '-i -r 99 -b remove,fullscreen' });
  assert.deepEqual(ran[1], { cmd: 'xdotool', args: 'windowsize 99 320 180 windowmove 99 960 540' });
  assert.deepEqual(ran[2], { cmd: 'wmctrl', args: '-i -r 99 -b remove,below' });
  assert.deepEqual(ran[3], { cmd: 'wmctrl', args: '-i -r 99 -b add,above' });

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
    'remove,fullscreen', 'windowsize+windowmove', 'remove,below',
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
  assert.equal(ran.length, 4, 'window ops must still run');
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
  assert.deepEqual(page.cdpCalls[0], { method: 'Emulation.clearDeviceMetricsOverride', params: undefined });
  // その後 remove,above → remove,below → remove,maximized → move+size → windowmap → add,fullscreen
  assert.deepEqual(ran[0], { cmd: 'wmctrl', args: '-i -r 99 -b remove,above' });
  assert.deepEqual(ran[1], { cmd: 'wmctrl', args: '-i -r 99 -b remove,below' });
  assert.deepEqual(ran[2], { cmd: 'wmctrl', args: '-i -r 99 -b remove,maximized_vert,maximized_horz' });
  assert.deepEqual(ran[3], { cmd: 'xdotool', args: 'windowmove 99 0 0 windowsize 99 1280 720' });
  assert.deepEqual(ran[4], { cmd: 'xdotool', args: 'windowmap 99' });
  assert.deepEqual(ran[5], { cmd: 'wmctrl', args: '-i -r 99 -b add,fullscreen' });
});

test('pipPark never re-adds fullscreen and restores presenter-rect geometry', async () => {
  const page = fakePage();
  const ran = [];
  const xsh = (cmd, args) => { ran.push({ cmd, args: args.join(' ') }); return ''; };
  const out = await pipPark({ page, winId: '99', xsh });
  // pip 残留のペア剥がしは exit と同じく行う
  const order = out.steps.map((s) => s.step);
  // park も yield 状態: 剥がしペアのあと FPS 制限は低いまま維持（復元しない）
  assert.deepEqual(order.slice(0, 3), ['css.remove', 'cdp.clearDeviceMetricsOverride', 'fps.set']);
  assert.equal(ran.some((r) => r.args.includes('add,fullscreen')), false, 'park must not re-add fullscreen');
  assert.equal(ran.some((r) => r.args.includes('remove,above')), true);
  const move = ran.find((r) => r.cmd === 'xdotool');
  assert.deepEqual(move.args, 'windowmove 99 0 0 windowsize 99 1280 720');
  // z-order でも背面へ落とす: 非 ABOVE の Shared overlay の前面に出ないよう below を立てる
  assert.equal(ran.some((r) => r.args.includes('add,below')), true, 'park must drop z-order below the overlay');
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

test('DEFAULT_PIP_RECT is the confirmed bottom-right rect', () => {
  assert.deepEqual({ ...DEFAULT_PIP_RECT }, { w: 320, h: 180, x: 960, y: 540 });
  // 右端寄せ制約を既定自身が満たすこと
  assert.equal(DEFAULT_PIP_RECT.x + DEFAULT_PIP_RECT.w, 1280);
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
      };
    });
    assert.equal(during.position, 'fixed');
    assert.equal(during.transform, 'none');
    assert.ok(Math.abs(during.canvasRect.w - 480) < 1.5, `canvas width ~480, got ${during.canvasRect.w}`);
    assert.ok(Math.abs(during.canvasRect.h - 270) < 1.5, `canvas height ~270, got ${during.canvasRect.h}`);
    assert.ok(Math.abs(during.canvasRect.x - -80) < 1.5, `crop offset x ~-80, got ${during.canvasRect.x}`);
    assert.ok(Math.abs(during.canvasRect.y - -45) < 1.5, `crop offset y ~-45, got ${during.canvasRect.y}`);
    assert.equal(during.footerVisible, false);
    assert.equal(during.loadingVisible, false);
    assert.equal(during.stageVisible, false);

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
      };
    });
    assert.equal(after.pipStylePresent, false);
    assert.equal(after.containerInline, before.containerInline, 'container inline style untouched');
    assert.equal(after.canvasInline ?? null, before.canvasInline ?? null, 'canvas inline style untouched');
    assert.equal(after.containerRect.width, before.containerRect.width);
    assert.equal(after.containerRect.height, before.containerRect.height);
    assert.equal(after.footerVisible, true, 'footer visible again after restore');
  } finally {
    await browser.close().catch(() => {});
  }
});

// ---------- yield FPS 制限のペア管理（段階 3 追加要件） ----------

test('yieldRenderFps defaults to 5 and honors env override with fallback', async () => {
  const { yieldRenderFps, DEFAULT_YIELD_RENDER_FPS } = await import('../lib/pip_control.mjs');
  assert.equal(DEFAULT_YIELD_RENDER_FPS, 5);
  assert.equal(yieldRenderFps({}), 5);
  assert.equal(yieldRenderFps({ SOREN_YIELD_RENDER_FPS: '3' }), 3);
  assert.equal(yieldRenderFps({ SOREN_YIELD_RENDER_FPS: '0' }), 5);
  assert.equal(yieldRenderFps({ SOREN_YIELD_RENDER_FPS: 'abc' }), 5);
  assert.equal(yieldRenderFps({ SOREN_YIELD_RENDER_FPS: '-2' }), 5);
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
  assert.deepEqual(fpsLog, [5], 'enter は既定 5fps へ落とす');

  await pipPark({ page, winId: '99', xsh });
  assert.deepEqual(fpsLog, [5, 5], 'park でも yield fps を維持（復元しない）');

  await pipExit({ page, winId: '99', xsh });
  assert.deepEqual(fpsLog, [5, 5, 0], 'exit は 0=起動時 FPS 復元で必ずペアを閉じる');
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

// ---------- overlay surface の PiP hide クラス（2026-12-20 Step 3 本番バグの退行防止） ----------

// 本番で PiP 小窓の中身がミニ overlay 画面になっていた原因は、overlay iframe に
// PIP_HIDE_SELECTORS の `.soren-direct-overlay-surface` が一度も付与されていなかった
// ことにある。インストーラが生成する全 iframe にクラスが乗ることを行動レベルで固定する。
test('overlay installers tag created iframes with the PiP hide surface class', async () => {
  const fs = await import('node:fs');
  const path = await import('node:path');
  const source = fs.readFileSync(path.resolve(import.meta.dirname, '../lib/direct_overlay.mjs'), 'utf8');

  // 最小 DOM シム: id/className/style/dataset/setAttribute を持つ iframe もどき。
  const makeDocumentShim = () => {
    const created = [];
    const body = { appendChild: (el) => created.push(el) };
    return {
      created,
      shim: {
        body,
        getElementById: () => null,
        createElement: () => ({
          id: '', className: '', title: '', style: {}, dataset: {},
          attrs: {},
          setAttribute(name, value) { this.attrs[name] = value; },
          addEventListener() {},
        }),
      },
    };
  };

  // swap インストーラ（addInitScript 経路。外部URL 1面で同期に作られる）。
  const swapStart = source.indexOf('function overlayInstaller(surfaces) {');
  const swapEnd = source.indexOf('\n\n// #3553:', swapStart);
  assert.ok(swapStart > 0 && swapEnd > swapStart, 'overlayInstaller source extractable');
  const swapSource = source.slice(swapStart, swapEnd);
  {
    const { created, shim } = makeDocumentShim();
    const windowShim = {};
    windowShim.top = windowShim; // window.top === window
    const fn = new Function('document', 'window', 'fetch', 'console',
      `${swapSource}; return overlayInstaller;`);
    const installer = fn(shim, windowShim, async () => ({ ok: false }), { warn() {} });
    installer([{ key: 'twica', elementId: 'ovl-twica', route: '/twica', srcUrl: 'https://example.invalid/', region: 'sidebar' }]);
    assert.equal(created.length, 1, 'external surface creates one frame');
    assert.equal(created[0].className, 'soren-direct-overlay-surface',
      'swap installer frame must carry the PiP hide class');
  }

  // inline broadcast インストーラ（page.evaluate 経路）。
  {
    const inlineMatch = source.match(/frame\.id = item\.elementId;\n(?:.*\n){0,3}\s*frame\.className = 'soren-direct-overlay-surface';/);
    assert.ok(inlineMatch, 'inline broadcast installer must assign the PiP hide class right after the id');
  }

  // legacy TwiCa 経路（reconcileLegacyFrame）も同じクラスを付ける。
  {
    const legacy = fs.readFileSync(path.resolve(import.meta.dirname, '../lib/twica_legacy_owner.mjs'), 'utf8');
    const m = legacy.match(/frame\.id = id;\n(?:.*\n){0,3}\s*frame\.className = 'soren-direct-overlay-surface';/);
    assert.ok(m, 'legacy TwiCa frame must carry the PiP hide class');
  }

  // PIP_HIDE_SELECTORS 側に収束クラスがあること（既存契約の再確認）。
  assert.ok(PIP_HIDE_SELECTORS.includes('.soren-direct-overlay-surface'));
});
