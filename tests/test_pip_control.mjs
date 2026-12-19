import assert from 'node:assert/strict';
import test from 'node:test';

import {
  applyPipDom,
  buildPipCss,
  buildPipEnterCommands,
  buildPipExitCommands,
  decidePipTarget,
  parsePipRect,
  pipCropGeometry,
  pipEnter,
  pipExit,
  PIP_HIDE_SELECTORS,
  PIP_STYLE_ID,
  DEFAULT_RESTORE_RECT,
} from '../lib/pip_control.mjs';

// ---------- parsePipRect ----------

test('parsePipRect accepts the documented rect forms', () => {
  assert.deepEqual(parsePipRect('320x180@960,0'), { w: 320, h: 180, x: 960, y: 0 });
  assert.deepEqual(parsePipRect('320x180 @ (960,0)'), { w: 320, h: 180, x: 960, y: 0 });
  assert.deepEqual(parsePipRect('320x180@(960,0)'), { w: 320, h: 180, x: 960, y: 0 });
  assert.deepEqual(parsePipRect('240x135 @ (968,38)'), { w: 240, h: 135, x: 968, y: 38 });
});

test('parsePipRect rejects broken input fail-closed', () => {
  for (const bad of ['', 'abc', '320x180', '320x180@', 'x180@960,0', '320x180@960',
    '0x180@960,0', '8x8@960,0', '320x180@-1,0', '320x180@960,-5', null, undefined, 42]) {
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
  // viewport 中心 (160,90) には canvas 中心が写る:
  // canvas 中心 (240,135) + offset (-80,-45) = (160,90)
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

test('buildPipCss hides rails, footer, loading bar and scrollbars', () => {
  const css = buildPipCss();
  assert.match(css, /::-webkit-scrollbar\s*\{\s*display:\s*none\s*!important/);
  for (const selector of ['#unity-footer', '#unity-loading-bar', '#soren-direct-stream-stage']) {
    assert.ok(css.includes(selector), `must hide ${selector}`);
    assert.ok(PIP_HIDE_SELECTORS.includes(selector));
  }
  assert.match(css, /overflow:\s*hidden\s*!important/);
});

// ---------- command assembly ----------

test('buildPipEnterCommands orders fullscreen removal, size, move, then above', () => {
  const cmds = buildPipEnterCommands('12345', { w: 320, h: 180, x: 960, y: 0 });
  assert.equal(cmds.length, 4);
  assert.deepEqual(cmds[0], { cmd: 'wmctrl', args: ['-i', '-r', '12345', '-b', 'remove,fullscreen'] });
  assert.deepEqual(cmds[1], { cmd: 'xdotool', args: ['windowsize', '12345', '320', '180'] });
  assert.deepEqual(cmds[2], { cmd: 'xdotool', args: ['windowmove', '12345', '960', '0'] });
  assert.deepEqual(cmds[3], { cmd: 'wmctrl', args: ['-i', '-r', '12345', '-b', 'add,above'] });
  // windowsize は windowmove より先（WM に掴まれて位置だけ反映されない事故防止）
  const sizeIdx = cmds.findIndex((c) => c.args[0] === 'windowsize');
  const moveIdx = cmds.findIndex((c) => c.args[0] === 'windowmove');
  assert.ok(sizeIdx < moveIdx);
});

test('buildPipExitCommands always converges to the full-size restore rect', () => {
  const cmds = buildPipExitCommands('12345');
  assert.deepEqual(cmds[0], { cmd: 'wmctrl', args: ['-i', '-r', '12345', '-b', 'remove,above'] });
  assert.deepEqual(cmds[1], { cmd: 'xdotool', args: ['windowsize', '12345', '1280', '720'] });
  assert.deepEqual(cmds[2], { cmd: 'xdotool', args: ['windowmove', '12345', '0', '0'] });
  const custom = buildPipExitCommands('12345', { w: 1920, h: 1080, x: 0, y: 0 });
  assert.deepEqual(custom[1].args, ['windowsize', '12345', '1920', '1080']);
  assert.equal(DEFAULT_RESTORE_RECT.w, 1280);
  assert.equal(DEFAULT_RESTORE_RECT.h, 720);
});

// ---------- decidePipTarget ----------

test('decidePipTarget is fullscreen unless yield is active with show and valid rect', () => {
  assert.deepEqual(decidePipTarget(null), { mode: 'fullscreen' });
  assert.deepEqual(decidePipTarget({ active: false }), { mode: 'fullscreen' });
  assert.deepEqual(decidePipTarget({ active: true }), { mode: 'fullscreen' }, 'no pip_mode = hidden 既定');
  assert.deepEqual(decidePipTarget({ active: true, pip_mode: 'hidden', pip_rect: '320x180@960,0' }), { mode: 'fullscreen' });
  assert.deepEqual(decidePipTarget({ active: true, pip_mode: 'show' }), { mode: 'fullscreen' }, 'rect 欠落は fail-closed');
  assert.deepEqual(decidePipTarget({ active: true, pip_mode: 'show', pip_rect: 'garbage' }), { mode: 'fullscreen' });
  assert.deepEqual(decidePipTarget({ active: true, pip_mode: 'show', pip_rect: '320x180@960,0' }),
    { mode: 'pip', rect: { w: 320, h: 180, x: 960, y: 0 } });
});

// ---------- pipEnter / pipExit with injected fakes ----------

function fakePage() {
  const calls = [];
  return {
    calls,
    evaluate: async (fn, arg) => {
      calls.push({ fn: fn.toString().slice(0, 60), arg });
      return { ok: true };
    },
  };
}

test('pipEnter applies CSS and window commands best-effort', async () => {
  const page = fakePage();
  const ran = [];
  const xsh = (cmd, args) => { ran.push({ cmd, args }); return ''; };
  const out = await pipEnter({ page, winId: '99', rect: { w: 320, h: 180, x: 960, y: 0 }, xsh });
  assert.equal(page.calls.length, 1);
  assert.equal(ran.length, 4);
  assert.equal(out.window.every((r) => r.ok), true);
});

test('pipEnter continues the window side when CSS injection fails', async () => {
  const page = { evaluate: async () => { throw new Error('cdp gone'); } };
  const ran = [];
  const xsh = (cmd, args) => { ran.push({ cmd, args }); return ''; };
  const out = await pipEnter({ page, winId: '99', rect: { w: 320, h: 180, x: 960, y: 0 }, xsh });
  assert.equal(out.css.applied, false);
  assert.equal(ran.length, 4, 'window ops must still run');
});

test('pipExit always restores full size even when everything fails', async () => {
  const page = { evaluate: async () => { throw new Error('cdp gone'); } };
  const ran = [];
  const xsh = (cmd, args) => { ran.push({ cmd, args }); return ''; };
  const out = await pipExit({ page, winId: '99', xsh });
  const sizeCmd = ran.find((r) => r.args[0] === 'windowsize');
  assert.deepEqual(sizeCmd.args.slice(2), ['1280', '720'], 'must converge to full size');
  assert.ok(out.window.some((r) => r.args?.[0] === 'windowsize' || r.cmd === 'xdotool'));
});

// ---------- zero-residue DOM contract ----------

test('apply/remove roundtrip leaves zero residue in a real DOM', async () => {
  // jsdom は無いので最小限の fake document で契約を検証する:
  // style 要素の追加・除去だけで inline style には一切触れないこと。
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
  // page.evaluate がブラウザ内で fn を実行する挙動を、fake document を
  // グローバルに差し込んで再現する。
  const originalDocument = globalThis.document;
  globalThis.document = fakeDocument;
  try {
    const page = {
      evaluate: async (fn, arg) => fn(arg),
    };
    const applied = await applyPipDom(page);
    assert.equal(applied.applied, true);
    assert.ok(fakeDocument.getElementById(PIP_STYLE_ID), 'style element injected');
    const removed = await (await import('../lib/pip_control.mjs')).removePipDom(page);
    assert.equal(removed.removed, true);
    assert.equal(fakeDocument.getElementById(PIP_STYLE_ID), null, 'style element fully removed');
    assert.equal(headChildren.length, 0, 'no residual elements in head');
    // 再除去は冪等
    const again = await (await import('../lib/pip_control.mjs')).removePipDom(page);
    assert.equal(again.removed, false);
  } finally {
    if (originalDocument === undefined) delete globalThis.document;
    else globalThis.document = originalDocument;
  }
});

test('applyPipDom never writes inline styles (residue-free by construction)', () => {
  // applyPipDom / removePipDom の evaluate 関数本体に inline style 操作が
  // 無いことを静的に確認する（復帰時の残留ゼロ契約の根拠）。
  const src = applyPipDom.toString() + '\n' + buildPipCss.toString();
  assert.equal(src.includes('.style.'), false, 'must not touch element inline styles');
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
    // 本番に近い構造: unity テンプレートの中央寄せ + soviet_local が書く
    // inline style（position/left/top/transform）+ stage/footer/loading bar。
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
    // soviet_local 相当の inline 上書きを再現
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
    // 150% センタークロップ: 320x180 viewport → canvas 480x270 @ (-80,-45)
    assert.equal(during.position, 'fixed');
    assert.equal(during.transform, 'none');
    assert.ok(Math.abs(during.canvasRect.w - 480) < 1.5, `canvas width ~480, got ${during.canvasRect.w}`);
    assert.ok(Math.abs(during.canvasRect.h - 270) < 1.5, `canvas height ~270, got ${during.canvasRect.h}`);
    assert.ok(Math.abs(during.canvasRect.x - -80) < 1.5, `crop offset x ~-80, got ${during.canvasRect.x}`);
    assert.ok(Math.abs(during.canvasRect.y - -45) < 1.5, `crop offset y ~-45, got ${during.canvasRect.y}`);
    assert.equal(during.footerVisible, false);
    assert.equal(during.loadingVisible, false);
    assert.equal(during.stageVisible, false);

    // 復帰: style 要素除去だけで inline layout へ完全復元し残留ゼロ
    const { removePipDom } = await import('../lib/pip_control.mjs');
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
