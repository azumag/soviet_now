import assert from 'node:assert/strict';
import test from 'node:test';
import { spawnSync } from 'node:child_process';
import net from 'node:net';

import {
  DIRECT_OVERLAY_ELEMENT_ID,
  DIRECT_OVERLAY_ROUTE,
  DIRECT_STAGE_ELEMENT_ID,
  directOverlayIdleHtml,
  directOverlaySurfaceVisible,
  installDirectOverlay,
  loadDirectOverlayConfig,
  loadDirectStageConfig,
  stripOverlaySelfRefresh,
} from '../lib/direct_overlay.mjs';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';


const TEST_DIR = path.dirname(fileURLToPath(import.meta.url));
const FIXTURE_DOCICH_ROOT = path.join(TEST_DIR, 'fixtures', 'docich');


test('direct overlay is enabled only for explicit Linux FFmpeg backend', () => {
  const base = {
    SOREN_DIRECT_OVERLAY_HTML_FILE: 'tmp/state/event_overlay.html',
  };
  assert.equal(loadDirectOverlayConfig({ ...base, SOREN_STREAM_BACKEND: 'obs' }, 'linux').enabled, false);
  assert.equal(loadDirectOverlayConfig({ ...base, SOREN_STREAM_BACKEND: 'ffmpeg' }, 'darwin').enabled, false);
  assert.equal(loadDirectOverlayConfig({
    ...base,
    SOREN_STREAM_BACKEND: 'ffmpeg',
    SOREN_DIRECT_OVERLAY_ENABLED: '0',
  }, 'linux').enabled, false);
  const enabled = loadDirectOverlayConfig({ ...base, SOREN_STREAM_BACKEND: 'ffmpeg', DOCICH_ROOT: FIXTURE_DOCICH_ROOT }, 'linux');
  assert.equal(enabled.enabled, true);
  assert.equal(enabled.route, DIRECT_OVERLAY_ROUTE);
  assert.equal(enabled.elementId, DIRECT_OVERLAY_ELEMENT_ID);
  assert.match(enabled.htmlFile, /tmp\/state\/event_overlay[.]html$/);
  assert.deepEqual(enabled.surfaces.map((item) => item.key), [
    'broadcastSidebar', 'broadcastTop', 'broadcastGameGap', 'broadcastBottom', 'twica', 'wildcard', 'avsync',
  ]);
  assert.equal(enabled.broadcast.stateRoute, '/__soren_overlay/broadcast/state');
  assert.match(enabled.broadcast.sources.eventHtmlFile, /event_overlay[.]html$/);
  assert.match(enabled.broadcast.sources.statsHtmlFile, /status_overlay[.]html$/);
  assert.match(enabled.broadcast.sources.opsHtmlFile, /show_status_overlay[.]html$/);
  assert.match(enabled.broadcast.sources.directStreamStatusFile, /direct_stream\/status[.]json$/);
  assert.match(enabled.broadcast.sources.improveStateFile, /improve_state[.]json$/);
  assert.match(enabled.broadcast.sources.improveLogFile, /improve_ai[.]log$/);
  assert.match(enabled.broadcast.sources.wildcardStateFile, /wildcard_parallel_status[.]json$/);
  assert.equal(
    enabled.broadcast.sources.nethackLogFile,
    path.join(FIXTURE_DOCICH_ROOT, 'run-soren-live', 'nethack', 'action_log.txt'),
  );
  assert.equal(
    enabled.broadcast.sources.currentGameFile,
    path.join(FIXTURE_DOCICH_ROOT, 'run-soren-live', 'current_game'),
  );
});



test('multigame broadcast HTML resolves from docich first and standalone falls back to legacy surfaces', () => {
  const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'docich-owned-broadcast-'));
  const template = path.join(temp, 'overlays', 'direct_broadcast_overlay.html');
  const surfaceFor = (env) => loadDirectOverlayConfig({
    SOREN_STREAM_BACKEND: 'ffmpeg',
    ...env,
  }, 'linux').surfaces.find((surface) => surface.key === 'broadcastSidebar');
  try {
    fs.mkdirSync(path.dirname(template), { recursive: true });
    fs.writeFileSync(template, '<!doctype html><title>docich-owned</title>');
    const env = { DOCICH_ROOT: temp };
    for (const region of ['broadcastSidebar', 'broadcastTop', 'broadcastGameGap', 'broadcastBottom']) {
      const surface = loadDirectOverlayConfig({ SOREN_STREAM_BACKEND: 'ffmpeg', ...env }, 'linux')
        .surfaces.find((item) => item.key === region);
      assert.equal(surface.htmlFile, template, region);
    }

    const override = path.join(temp, 'override.html');
    assert.equal(surfaceFor({
      ...env,
      SOREN_DIRECT_BROADCAST_OVERLAY_HTML_FILE: override,
    }).htmlFile, override, 'the operator override must take precedence');
    for (const legacyOverride of [
      'overlays/direct_broadcast_overlay.html',
      path.join(path.resolve(TEST_DIR, '..'), 'overlays/direct_broadcast_overlay.html'),
      `${path.resolve(TEST_DIR, '..')}//overlays/direct_broadcast_overlay.html`,
    ]) {
      assert.equal(surfaceFor({
        ...env,
        SOREN_DIRECT_BROADCAST_OVERLAY_HTML_FILE: legacyOverride,
      }).htmlFile, template,
        'the historical repository-template override follows the docich template after migration');
    }

    fs.unlinkSync(template);
    const legacyOverrideStandalone = loadDirectOverlayConfig({
      SOREN_STREAM_BACKEND: 'ffmpeg',
      ...env,
      SOREN_DIRECT_BROADCAST_OVERLAY_HTML_FILE: 'overlays/direct_broadcast_overlay.html',
    }, 'linux');
    assert.equal(legacyOverrideStandalone.surfaces.some((item) => item.key === 'broadcastSidebar'), false,
      'standalone Soviet must not reference the missing historical template override');
    assert.equal(legacyOverrideStandalone.stage.enabled, false,
      'standalone Soviet with the historical override keeps the fullscreen fallback');
    const standalone = loadDirectOverlayConfig({ SOREN_STREAM_BACKEND: 'ffmpeg', ...env }, 'linux');
    assert.equal(standalone.surfaces.some((item) => item.key === 'broadcastSidebar'), false,
      'standalone Soviet must not reference a missing broadcast template');
    assert.deepEqual(standalone.surfaces.map((item) => item.key), [
      'event', 'stats', 'ops', 'improve', 'wildcard', 'avsync', 'twica',
    ], 'standalone Soviet keeps the legacy dashboard surfaces');
    assert.equal(standalone.stage.enabled, false,
      'standalone Soviet must not shrink the game into empty broadcast rails');
    assert.equal(standalone.stage.outputWidth, 1280,
      'fullscreen fallback keeps the configured browser output width');
    assert.equal(standalone.stage.outputHeight, 720,
      'fullscreen fallback keeps the configured browser output height');
    const customStandalone = loadDirectOverlayConfig({
      SOREN_STREAM_BACKEND: 'ffmpeg',
      ...env,
      SOREN_DIRECT_STREAM_SIZE: '1920x1080',
      SOREN_DIRECT_GAME_DISPLAY_SIZE: '1600x900',
    }, 'linux');
    assert.equal(customStandalone.stage.enabled, false);
    assert.equal(customStandalone.stage.outputWidth, 1920);
    assert.equal(customStandalone.stage.outputHeight, 1080);
    assert.equal(standalone.broadcast, null);
  } finally {
    fs.rmSync(temp, { recursive: true, force: true });
  }
});


test('overlay installer persists across reload and installs current page', async () => {
  const calls = [];
  const page = {
    async addInitScript(callback, payload) {
      calls.push(['init', callback, payload]);
    },
    async evaluate(callback, payload) {
      calls.push(['evaluate', callback, payload]);
    },
  };
  const config = loadDirectOverlayConfig({ SOREN_STREAM_BACKEND: 'ffmpeg', DOCICH_ROOT: FIXTURE_DOCICH_ROOT }, 'linux');
  assert.equal(await installDirectOverlay(page, config), true);
  assert.deepEqual(calls.map(([kind]) => kind), ['init', 'evaluate']);
  assert.equal(calls[0][2].length, 7);
  assert.match(String(calls[0][1]), /window[.]top !== window/);
  assert.equal(calls[0][2][0].route, '/__soren_overlay/broadcast/sidebar');
  assert.equal(calls[0][2][0].elementId, 'soren-direct-stream-overlay-broadcastSidebar');
  assert.equal(calls[0][2][0].key, 'broadcastSidebar');
  assert.equal(calls[0][2][0].region, 'sidebar');
  assert.equal(calls[0][2][0].pollMs, 60000);
  assert.equal(calls[0][2].find((item) => item.route.endsWith('/av-sync')).pollMs, 250);
  assert.match(String(calls[0][1]), /elementId}-buffer/);
  assert.match(String(calls[0][1]), /incoming[.]addEventListener\('load'/);
  assert.match(String(calls[0][1]), /outgoing[.]style[.]visibility = 'hidden'/);
});


test('TwiCa external overlay rewrites to local proxy, keeps upstream, skips polling', () => {
  const config = loadDirectOverlayConfig({
    SOREN_STREAM_BACKEND: 'ffmpeg',
    DOCICH_ROOT: FIXTURE_DOCICH_ROOT,
    SOREN_DIRECT_TWICA_OVERLAY_ENABLED: '1',
    SOREN_DIRECT_TWICA_OVERLAY_URL: 'https://twica.bluemoon.works/overlay/demo?pName=true',
  }, 'linux');
  const twica = config.surfaces.find((item) => item.key === 'twica');
  assert.ok(twica);
  // X-Frame-Options: SAMEORIGIN を回避する同一オリジンプロキシ経由に書き換わる
  assert.equal(twica.srcUrl, 'http://127.0.0.1:18080/overlay/demo?pName=true');
  assert.equal(twica.upstreamUrl, 'https://twica.bluemoon.works/overlay/demo?pName=true');
  assert.equal(config.docichRoot, FIXTURE_DOCICH_ROOT);
  assert.equal(twica.route, '/__soren_overlay/twica');
  assert.equal(twica.style.zIndex, '2147483645');
  assert.equal(twica.style.inset, '0');
  assert.equal(twica.style.width, '100vw');
  assert.equal(twica.style.height, '100vh');

  // プロキシポート変更も env で追随できる
  const custom = loadDirectOverlayConfig({
    SOREN_STREAM_BACKEND: 'ffmpeg',
    DOCICH_ROOT: FIXTURE_DOCICH_ROOT,
    SOREN_DIRECT_TWICA_OVERLAY_ENABLED: '1',
    SOREN_DIRECT_TWICA_OVERLAY_URL: 'https://twica.bluemoon.works/overlay/demo?pName=true',
    SOREN_DIRECT_TWICA_PROXY_PORT: '19091',
  }, 'linux');
  assert.equal(custom.surfaces.find((item) => item.key === 'twica').srcUrl,
    'http://127.0.0.1:19091/overlay/demo?pName=true');
});


test('default FFmpeg stage keeps a 960x540 game and a 320px dashboard', () => {
  const stage = loadDirectStageConfig({ SOREN_STREAM_BACKEND: 'ffmpeg' }, 'linux');
  assert.deepEqual(stage, {
    enabled: true,
    mode: 'dashboard',
    elementId: DIRECT_STAGE_ELEMENT_ID,
    outputWidth: 1280,
    outputHeight: 720,
    gameLeft: 0,
    gameTop: 90,
    gameWidth: 960,
    gameHeight: 540,
    sidebarLeft: 960,
    sidebarWidth: 320,
    topRailHeight: 90,
    bottomRailTop: 630,
    bottomRailHeight: 90,
  });

  const config = loadDirectOverlayConfig({ SOREN_STREAM_BACKEND: 'ffmpeg', DOCICH_ROOT: FIXTURE_DOCICH_ROOT }, 'linux');
  const byKey = Object.fromEntries(config.surfaces.map((item) => [item.key, item]));
  assert.equal(config.stage.gameWidth, 960);
  assert.deepEqual(
    ['broadcastSidebar', 'broadcastTop', 'broadcastGameGap', 'broadcastBottom'].map((key) => byKey[key].region),
    ['sidebar', 'top', 'game-gap', 'bottom'],
  );
  assert.deepEqual(byKey.broadcastSidebar.style, {
    left: '960px', top: '0', width: '320px', height: '720px', zIndex: '2147483630',
  });
  assert.deepEqual(byKey.broadcastTop.style, {
    left: '0', top: '0', width: '960px', height: '90px', zIndex: '2147483630',
  });
  assert.deepEqual(byKey.broadcastBottom.style, {
    left: '0', top: '630px', width: '960px', height: '90px', zIndex: '2147483630',
  });
  for (const key of ['broadcastSidebar', 'broadcastTop', 'broadcastGameGap', 'broadcastBottom']) {
    assert.match(byKey[key].htmlFile, /overlays\/direct_broadcast_overlay[.]html$/);
  }
  assert.equal(byKey.event, undefined);
  assert.equal(byKey.stats, undefined);
  assert.equal(byKey.ops, undefined);
});


test('stage validates dashboard room and supports explicit fullscreen compatibility', () => {
  assert.throws(
    () => loadDirectStageConfig({
      SOREN_STREAM_BACKEND: 'ffmpeg',
      SOREN_DIRECT_GAME_DISPLAY_SIZE: '1152x648',
    }, 'linux'),
    /at least 256px/,
  );
  assert.throws(
    () => loadDirectStageConfig({
      SOREN_STREAM_BACKEND: 'ffmpeg',
      SOREN_DIRECT_GAME_DISPLAY_SIZE: '900x540',
    }, 'linux'),
    /16:9/,
  );
  const fullscreen = loadDirectOverlayConfig({
    SOREN_STREAM_BACKEND: 'ffmpeg',
    SOREN_DIRECT_STAGE_LAYOUT: 'fullscreen',
  }, 'linux');
  assert.equal(fullscreen.stage.enabled, false);
  assert.equal(fullscreen.surfaces[0].style.width, '100vw');
  assert.deepEqual(fullscreen.surfaces.map((item) => item.key), [
    'event', 'stats', 'ops', 'improve', 'wildcard', 'avsync', 'twica',
  ]);
  assert.equal(fullscreen.broadcast, null);
});


test('stage changes only canvas CSS size, never the Unity drawing buffer', () => {
  const source = fs.readFileSync(path.join(TEST_DIR, '..', 'soviet_local.mjs'), 'utf8');
  const start = source.indexOf('async function applyGameStageLayout(');
  const end = source.indexOf('\n}\n\nasync function runLocalController', start);
  assert.ok(start >= 0 && end > start, 'applyGameStageLayout definition must exist');
  const layout = source.slice(start, end);
  assert.match(layout, /layout[.]gameWidth/);
  assert.match(layout, /layout[.]gameHeight/);
  assert.match(layout, /imageRendering = staged \? 'pixelated'/);
  assert.match(layout, /addEventListener\('resize'/);
  assert.doesNotMatch(layout, /canvas[.]width\s*=/);
  assert.doesNotMatch(layout, /canvas[.]height\s*=/);
  assert.match(source, /canvasCssWidth: rect \? Math[.]round\(rect[.]width\) : 0/);
  assert.match(source, /stageMode: document[.]getElementById\('soren-direct-stream-stage'\)/);
});


test('alternate game stage stays above the public page while rails stay above its canvas', () => {
  const source = fs.readFileSync(path.join(TEST_DIR, '..', 'lib', 'direct_overlay_fallback.mjs'), 'utf8');
  const start = source.indexOf('export async function installDirectGameStage');
  const end = source.indexOf('// Public game pages must not fetch', start);
  const installer = source.slice(start, end);
  assert.match(installer, /zIndex: '2147483620'/);
  assert.match(installer, /zIndex: '2147483621'/);
  const config = loadDirectOverlayConfig({ SOREN_STREAM_BACKEND: 'ffmpeg', DOCICH_ROOT: FIXTURE_DOCICH_ROOT }, 'linux');
  for (const key of ['broadcastSidebar', 'broadcastTop', 'broadcastGameGap', 'broadcastBottom']) {
    const rail = config.surfaces.find((item) => item.key === key);
    assert.ok(Number(rail.style.zIndex) > 2147483621);
  }
});


test('state-driven surfaces match normal, improvement, and wildcard layouts', () => {
  const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'soren-direct-overlay-'));
  const wildcardState = path.join(temp, 'wildcard.json');
  const improveState = path.join(temp, 'improve.json');
  // dashboard broadcast 構成では改善状態をサイドバーフィードへ統合するため、
  // 全画面 improve surface 自体を持たない。
  const config = loadDirectOverlayConfig({
    SOREN_STREAM_BACKEND: 'ffmpeg',
    DOCICH_ROOT: FIXTURE_DOCICH_ROOT,
    WILDCARD_PARALLEL_STATUS_FILE: wildcardState,
    IMPROVE_STATE_FILE: improveState,
  }, 'linux');
  const byKey = Object.fromEntries(config.surfaces.map((item) => [item.key, item]));

  fs.writeFileSync(wildcardState, JSON.stringify({ phase: 'idle' }));
  fs.writeFileSync(improveState, JSON.stringify({ status: 'running' }));
  assert.equal(byKey.improve, undefined, 'dashboard broadcast must not install a full-screen improve surface');
  assert.equal(directOverlaySurfaceVisible(byKey.broadcastSidebar), true);
  assert.equal(directOverlaySurfaceVisible(byKey.broadcastTop), true);
  assert.equal(directOverlaySurfaceVisible(byKey.broadcastBottom), true);
  assert.equal(directOverlaySurfaceVisible(byKey.wildcard), false);

  fs.writeFileSync(wildcardState, JSON.stringify({ phase: 'running' }));
  assert.equal(directOverlaySurfaceVisible(byKey.broadcastSidebar), true);
  assert.equal(directOverlaySurfaceVisible(byKey.wildcard), true);

  // fullscreen 互換構成では従来どおり improve 全画面 surface が有効。
  const fullscreen = loadDirectOverlayConfig({
    SOREN_STREAM_BACKEND: 'ffmpeg',
    SOREN_DIRECT_STAGE_LAYOUT: 'fullscreen',
    WILDCARD_PARALLEL_STATUS_FILE: wildcardState,
    IMPROVE_STATE_FILE: improveState,
  }, 'linux');
  const fsByKey = Object.fromEntries(fullscreen.surfaces.map((item) => [item.key, item]));
  fs.writeFileSync(wildcardState, JSON.stringify({ phase: 'idle' }));
  assert.equal(directOverlaySurfaceVisible(fsByKey.improve), true);
  fs.writeFileSync(wildcardState, JSON.stringify({ phase: 'running' }));
  assert.equal(directOverlaySurfaceVisible(fsByKey.improve), false);
  fs.rmSync(temp, { recursive: true, force: true });
});


test('broadcast opt-out falls back to legacy dashboard surfaces without changing their flags', () => {
  const config = loadDirectOverlayConfig({
    SOREN_STREAM_BACKEND: 'ffmpeg',
    SOREN_DIRECT_BROADCAST_OVERLAY_ENABLED: '0',
  }, 'linux');
  assert.deepEqual(config.surfaces.map((item) => item.key), [
    'event', 'stats', 'ops', 'improve', 'wildcard', 'avsync', 'twica',
  ]);
  assert.equal(config.broadcast, null);

  const fullscreen = loadDirectOverlayConfig({
    SOREN_STREAM_BACKEND: 'ffmpeg',
    SOREN_DIRECT_STAGE_LAYOUT: 'fullscreen',
    SOREN_DIRECT_OPS_OVERLAY_ENABLED: '0',
  }, 'linux');
  assert.deepEqual(fullscreen.surfaces.map((item) => item.key), [
    'event', 'stats', 'improve', 'wildcard', 'avsync', 'twica',
  ]);
});


test('A/V sync surface is transparent unless its generated probe file exists', () => {
  const config = loadDirectOverlayConfig({ SOREN_STREAM_BACKEND: 'ffmpeg', DOCICH_ROOT: FIXTURE_DOCICH_ROOT }, 'linux');
  const probe = config.surfaces.find((item) => item.key === 'avsync');
  assert.ok(probe);
  assert.equal(probe.route, '/__soren_overlay/av-sync');
  assert.equal(probe.style.width, '128px');
  assert.equal(probe.pollMs, 250);
  assert.equal(directOverlaySurfaceVisible(probe), true);
  assert.match(probe.htmlFile, /tmp\/state\/direct_av_sync_probe[.]html$/);
  assert.equal(probe.key, 'avsync');
});


test('idle overlay stays transparent without a self-refresh navigation', () => {
  const html = directOverlayIdleHtml();
  assert.match(html, /background:transparent/);
  assert.doesNotMatch(html, /http-equiv=["']?refresh/i);
  assert.doesNotMatch(html, /location[.]reload/);
});


test('direct overlay polling strips generated self-refresh navigation', () => {
  const html = '<!doctype html><meta http-equiv="refresh" content="2"><main>stable</main>'
    + '<script>setTimeout(()=>location.reload(),1000)</script>';
  const cleaned = stripOverlaySelfRefresh(html);
  assert.equal(cleaned, '<!doctype html><main>stable</main>');
});


test('Soren91 inline broadcast templates watch the deployed HTML for changes', () => {
  const source = fs.readFileSync(path.join(TEST_DIR, '..', 'lib', 'direct_overlay_fallback.mjs'), 'utf8');
  assert.match(source, /INLINE_BROADCAST_REFRESH_MS = 5000/);
  assert.match(source, /inlineBroadcastSignature/);
  assert.match(source, /fs[.]statSync\(item[.]htmlFile\)/);
  assert.match(source, /installInlineDirectBroadcastOverlay\(page, config, \{ watch: false \}\)/);
  assert.match(source, /page[.]once\('close', stop\)/);
});


test('one-shot inline refresh attaches without navigating or restarting the game', () => {
  const source = fs.readFileSync(path.join(TEST_DIR, '..', 'tools', 'refresh_inline_broadcast_overlay.mjs'), 'utf8');
  assert.match(source, /chromium[.]connectOverCDP/);
  assert.match(source, /soren-direct-stream-overlay-broadcastSidebar/);
  assert.match(source, /installInlineDirectBroadcastOverlay\(page, config, \{ watch: false \}\)/);
  assert.match(source, /broadcastOverlayVersion === '4'/);
  assert.match(source, /must be loopback for inline rail refresh/);
  assert.doesNotMatch(source, /page[.]goto\(/);
  assert.doesNotMatch(source, /kill\(|SIGTERM|SIGKILL|spawn\(/);
});


test('one-shot inline refresh skips when the CDP browser is unavailable', async () => {
  const server = net.createServer();
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  const port = server.address().port;
  await new Promise((resolve) => server.close(resolve));
  const tool = path.join(TEST_DIR, '..', 'tools', 'refresh_inline_broadcast_overlay.mjs');
  const result = spawnSync(process.execPath, [tool], {
    env: {
      ...process.env,
      DOCICH_ROOT: FIXTURE_DOCICH_ROOT,
      SOREN_CDP_URL: `http://127.0.0.1:${port}`,
      SOREN_DIRECT_BROADCAST_OVERLAY_HTML_FILE: path.join(
        FIXTURE_DOCICH_ROOT, 'overlays', 'direct_broadcast_overlay.html'),
    },
    encoding: 'utf8',
    timeout: 10000,
  });
  assert.equal(result.status, 0, result.stderr);
  assert.deepEqual(JSON.parse(result.stdout), { status: 'skipped', reason: 'cdp_unavailable' });
  assert.equal(result.stderr, '');
});


test('disabled overlay performs no page mutation', async () => {
  const page = {
    addInitScript() { throw new Error('must not run'); },
    evaluate() { throw new Error('must not run'); },
  };
  const config = loadDirectOverlayConfig({ SOREN_STREAM_BACKEND: 'obs' }, 'linux');
  assert.equal(await installDirectOverlay(page, config), false);
});
