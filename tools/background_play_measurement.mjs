#!/usr/bin/env node
// tools/background_play_measurement.mjs — ADR 0009 (docich) stage-1 measurement harness.
//
// Measures, on an ISOLATED Xvfb display, the Chromium/X11 behaviors that the
// sorengame background-play design depends on:
//
//   1. occlusion: does rAF/WebGL keep progressing when the game window is fully
//      covered by another window and unfocused (pip_mode=hidden viability)
//   2. PiP resize: after resizing the game window to 240x135 / 300x169, does the
//      canvas-rect-relative center click still land inside the scaled canvas,
//      and can the page's own rails be hidden with CSS leaving only the board
//   3. CPU/RAM: 1280x720 vs 576x324 backing store, and frame-limiter on/off
//   4. fallback path: cost of 1fps CDP captureScreenshot and whether frames stay
//      fresh while the window is occluded
//
// The harness NEVER touches production: it boots its own Xvfb (:77 default),
// its own static server, and its own Chromium profile. The target URL is
// configurable: pass --url to point at a real self-hosted game (when a build
// is present) or omit it to use the bundled synthetic WebGL workload
// (tools/bp_workload/index.html). Which target was measured is recorded in the
// report so results are never mixed up.
//
// Usage:
//   node tools/background_play_measurement.mjs [--url http://localhost:8080] \
//        [--out /tmp/bp-report.json] [--display :77] [--measure-secs 8]
//
// Requires: Xvfb, xdotool, xmessage (occluder), playwright chromium.

import { chromium } from 'playwright';
import { installAnimationFrameLimit } from '../browser_frame_limiter.mjs';
import { spawn, execFileSync } from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));

function arg(name, fallback) {
  const i = process.argv.indexOf(`--${name}`);
  return i >= 0 && process.argv[i + 1] ? process.argv[i + 1] : fallback;
}

const DISPLAY = arg('display', ':77');
const OUT = arg('out', '/tmp/bp-report.json');
const MEASURE_SECS = parseInt(arg('measure-secs', '8'), 10);
const FIXED_URL = arg('url', '');

// ---------- X helpers ----------

function xsh(cmd, args, opts = {}) {
  return execFileSync(cmd, args, {
    env: { ...process.env, DISPLAY },
    encoding: 'utf8',
    stdio: ['ignore', 'pipe', 'pipe'],
    ...opts,
  }).trim();
}

function startXvfb() {
  const proc = spawn('Xvfb', [DISPLAY, '-screen', '0', '1280x720x24', '-nolisten', 'tcp'], {
    stdio: 'ignore',
  });
  const deadline = Date.now() + 8000;
  while (Date.now() < deadline) {
    try {
      xsh('xprop', ['-root', '_NET_WM_NAME']);
      return proc;
    } catch {
      // not up yet
      const waitUntil = Date.now() + 200;
      while (Date.now() < waitUntil) {}
    }
  }
  throw new Error('Xvfb did not become ready');
}

function findGameWindow(pid) {
  // xdotool search --pid walks all windows of the process tree's clients.
  try {
    const out = xsh('xdotool', ['search', '--pid', String(pid)]);
    const ids = out.split('\n').filter(Boolean);
    // pick the largest (top-level) window: measure geometry of each
    let best = null;
    let bestArea = 0;
    for (const id of ids) {
      try {
        const geo = xsh('xdotool', ['getwindowgeometry', id]);
        const m = geo.match(/Geometry:\s*(\d+)x(\d+)/);
        if (!m) continue;
        const area = parseInt(m[1], 10) * parseInt(m[2], 10);
        if (area > bestArea) {
          bestArea = area;
          best = id;
        }
      } catch { /* window gone */ }
    }
    return best;
  } catch {
    return null;
  }
}

// ---------- CPU/RAM sampling ----------

function chromiumPids() {
  // Only the browser main process carries --user-data-dir=...bp-measure-profile;
  // renderer/gpu/zygote children do not. Walk the process tree so CPU/RSS of
  // the actual raster work (GPU + renderer processes) is captured.
  let roots = [];
  try {
    const out = execFileSync('pgrep', ['-f', 'user-data-dir=/tmp/bp-measure-profile'], { encoding: 'utf8' });
    roots = out.split('\n').filter(Boolean).map(Number);
  } catch {
    return [];
  }
  const all = new Set(roots);
  const queue = [...roots];
  while (queue.length) {
    const pid = queue.pop();
    let children = [];
    try {
      const out = execFileSync('ps', ['-o', 'pid=', '--ppid', String(pid)], { encoding: 'utf8' });
      children = out.split('\n').map((x) => parseInt(x.trim(), 10)).filter(Boolean);
    } catch { /* no children */ }
    for (const child of children) {
      if (!all.has(child)) {
        all.add(child);
        queue.push(child);
      }
    }
  }
  return [...all];
}

function sampleProc() {
  let jiffies = 0;
  let rssBytes = 0;
  for (const pid of chromiumPids()) {
    try {
      const stat = fs.readFileSync(`/proc/${pid}/stat`, 'utf8');
      const closeParen = stat.lastIndexOf(')');
      const fields = stat.slice(closeParen + 2).split(' ');
      // fields[11]=utime, [12]=stime relative to comm-end offset (field 14/15 overall)
      jiffies += parseInt(fields[11], 10) + parseInt(fields[12], 10);
      const status = fs.readFileSync(`/proc/${pid}/status`, 'utf8');
      const m = status.match(/VmRSS:\s*(\d+)\s*kB/);
      if (m) rssBytes += parseInt(m[1], 10) * 1024;
    } catch { /* exited */ }
  }
  return { jiffies, rssBytes, at: Date.now() };
}

function cpuPercentBetween(a, b, hz = 100) {
  const wallSecs = (b.at - a.at) / 1000;
  if (wallSecs <= 0) return 0;
  return ((b.jiffies - a.jiffies) / hz / wallSecs) * 100;
}

// ---------- static server for the synthetic workload ----------

function serveWorkload() {
  const root = path.join(HERE, 'bp_workload');
  const server = http.createServer((req, res) => {
    const urlPath = (req.url || '/').split('?')[0];
    const file = path.join(root, urlPath === '/' ? 'index.html' : urlPath);
    if (!file.startsWith(root) || !fs.existsSync(file)) {
      res.writeHead(404);
      res.end('nf');
      return;
    }
    res.writeHead(200, { 'content-type': 'text/html' });
    res.end(fs.readFileSync(file));
  });
  return new Promise((resolve) => {
    server.listen(18099, '127.0.0.1', () => resolve(server));
  });
}

// ---------- probe injection ----------

const PROBE_INIT = () => {
  const probe = {
    rafCount: 0,
    rafStartedAt: performance.now(),
    clicks: [],
  };
  window.__bpProbe = probe;
  const tick = () => {
    probe.rafCount += 1;
    probe.rafLastAt = performance.now();
    window.requestAnimationFrame(tick);
  };
  window.requestAnimationFrame(tick);
  window.addEventListener('click', (ev) => {
    const c = document.querySelector('canvas');
    const r = c ? c.getBoundingClientRect() : null;
    probe.clicks.push({
      x: ev.clientX,
      y: ev.clientY,
      canvasRect: r ? { x: r.x, y: r.y, w: r.width, h: r.height } : null,
      insideCanvas: !!(r && ev.clientX >= r.x && ev.clientX <= r.x + r.width
        && ev.clientY >= r.y && ev.clientY <= r.y + r.height),
    });
  }, true);
};

// ---------- measurement phases ----------

async function probeStats(page) {
  return page.evaluate(() => ({
    rafCount: window.__bpProbe?.rafCount ?? 0,
    rafAt: performance.now(),
    clicks: window.__bpProbe?.clicks ?? [],
    workloadFrames: window.__workloadStats?.frames ?? null,
  }));
}

async function measureWindow(page, seconds, label) {
  const before = sampleProc();
  const p0 = await probeStats(page);
  await new Promise((r) => setTimeout(r, seconds * 1000));
  const after = sampleProc();
  const p1 = await probeStats(page);
  const wallSecs = (p1.rafAt - p0.rafAt) / 1000;
  return {
    label,
    wallSecs: Number(wallSecs.toFixed(2)),
    rafPerSec: wallSecs > 0 ? Number(((p1.rafCount - p0.rafCount) / wallSecs).toFixed(1)) : 0,
    workloadFramesPerSec: (p0.workloadFrames != null && p1.workloadFrames != null && wallSecs > 0)
      ? Number(((p1.workloadFrames - p0.workloadFrames) / wallSecs).toFixed(1)) : null,
    cpuPercent: Number(cpuPercentBetween(before, after).toFixed(1)),
    rssMB: Number((after.rssBytes / 1048576).toFixed(0)),
  };
}

async function screenshotCost(page, count) {
  const session = await page.context().newCDPSession(page);
  const times = [];
  const shots = [];
  for (let i = 0; i < count; i += 1) {
    const t0 = performance.now();
    const shot = await session.send('Page.captureScreenshot', { format: 'jpeg', quality: 60 });
    times.push(performance.now() - t0);
    shots.push(Buffer.from(shot.data, 'base64'));
    if (i + 1 < count) await new Promise((r) => setTimeout(r, 1000));
  }
  // freshness: consecutive screenshots of an animating page must differ
  const diffs = [];
  for (let i = 1; i < shots.length; i += 1) {
    diffs.push(!shots[i].equals(shots[i - 1]));
  }
  return {
    count,
    meanMs: Number((times.reduce((a, b) => a + b, 0) / times.length).toFixed(1)),
    maxMs: Number(Math.max(...times).toFixed(1)),
    allFresh: diffs.every(Boolean),
    freshFraction: diffs.length ? diffs.filter(Boolean).length / diffs.length : 1,
  };
}

async function main() {
  fs.rmSync('/tmp/bp-measure-profile', { recursive: true, force: true });
  const xvfb = startXvfb();
  const server = FIXED_URL ? null : await serveWorkload();
  const baseUrl = FIXED_URL || 'http://127.0.0.1:18099/';
  const report = {
    target: FIXED_URL ? 'real-game-url' : 'synthetic-workload',
    url: FIXED_URL ? '(redacted custom url)' : baseUrl,
    display: DISPLAY,
    measureSecs: MEASURE_SECS,
    startedAt: new Date().toISOString(),
    phases: {},
  };

  const launch = async (extraArgs = []) => chromium.launchPersistentContext('/tmp/bp-measure-profile', {
    headless: false,
    viewport: null,
    executablePath: process.env.SOREN_CHROME_EXECUTABLE_PATH || undefined,
    env: { ...process.env, DISPLAY },
    args: [
      '--window-size=1280,720',
      '--window-position=0,0',
      '--no-first-run',
      '--disable-translate',
      '--autoplay-policy=no-user-gesture-required',
      '--test-type',
      // production kiosk parity: the live deployment disables the frame-rate
      // limit on llvmpipe; measure in the same regime.
      '--disable-frame-rate-limit',
      '--disable-gpu-vsync',
      ...extraArgs,
    ],
  });

  const openTarget = async (context, url) => {
    const page = context.pages()[0] || await context.newPage();
    await context.addInitScript(PROBE_INIT);
    await page.goto(url, { waitUntil: 'load', timeout: 30000 });
    await page.waitForTimeout(2500);
    if (!report.webgl) {
      report.webgl = await page.evaluate(() => {
        const c = document.createElement('canvas');
        const gl = c.getContext('webgl');
        if (!gl) return { available: false };
        const dbg = gl.getExtension('WEBGL_debug_renderer_info');
        return {
          available: true,
          renderer: dbg ? gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL) : 'unknown',
        };
      });
    }
    return page;
  };

  const occluder = spawn('xmessage', ['-geometry', '1280x720+0+0', 'occluder'], {
    env: { ...process.env, DISPLAY },
    stdio: 'ignore',
  });
  // keep occluder mapped but below until needed
  await new Promise((r) => setTimeout(r, 800));

  const raiseWindow = (id) => {
    try { xsh('xdotool', ['windowraise', id]); return true; } catch { return false; }
  };
  const occluderId = () => {
    try {
      return xsh('xdotool', ['search', '--name', '^occluder$']).split('\n')[0];
    } catch { return null; }
  };

  try {
    // ---- Phase A/B: occlusion throttling at default backing store ----
    {
      const context = await launch();
      const page = await openTarget(context, `${baseUrl}?w=1280&h=720`);
      // persistent contexts don't expose browser.process(); with only one
      // harness chromium alive at a time, resolve the window by class.
      const winId = (() => {
        for (const cls of ['chromium', 'Chromium', 'chrome', 'chrome-headless-shell']) {
          try {
            const out = xsh('xdotool', ['search', '--class', cls]);
            const ids = out.split('\n').filter(Boolean);
            if (ids.length) {
              let best = null; let bestArea = 0;
              for (const id of ids) {
                try {
                  const geo = xsh('xdotool', ['getwindowgeometry', id]);
                  const m = geo.match(/Geometry:\s*(\d+)x(\d+)/);
                  if (!m) continue;
                  const area = parseInt(m[1], 10) * parseInt(m[2], 10);
                  if (area > bestArea) { bestArea = area; best = id; }
                } catch { /* gone */ }
              }
              if (best) return best;
            }
          } catch { /* no match */ }
        }
        return null;
      })();
      report.phases.visible_1280 = await measureWindow(page, MEASURE_SECS, 'visible-1280x720');

      // occlude: raise xmessage above the game window
      const ocId = occluderId();
      let occluded = false;
      if (ocId) {
        xsh('xdotool', ['windowmove', ocId, '0', '0']);
        xsh('xdotool', ['windowsize', ocId, '1280', '720']);
        raiseWindow(ocId);
        occluded = true;
        // also move focus away
        try { xsh('xdotool', ['windowactivate', ocId]); } catch { /* focus optional */ }
      }
      await page.waitForTimeout(500);
      report.phases.occluded_1280 = await measureWindow(page, MEASURE_SECS, 'occluded-1280x720');
      report.phases.occluded_1280.occluderRaised = occluded;
      report.phases.screenshot_occluded = await screenshotCost(page, 4);

      // restore visibility for the remaining phases
      if (winId) raiseWindow(winId);
      try { xsh('xdotool', ['windowminimize', ocId || '0']); } catch { /* ok */ }

      report.phases.screenshot_visible = await screenshotCost(page, 4);

      // ---- Phase D: PiP resize + click + rail-hide probe ----
      const pipResults = {};
      // yield mode would hide the page rails; do it before resizing so the
      // click/rect measurements exercise the intended pip layout.
      await page.evaluate(() => {
        for (const el of document.body.children) {
          if (!['CANVAS', 'SCRIPT'].includes(el.tagName)) el.style.display = 'none';
        }
        const c = document.querySelector('canvas');
        if (c) {
          c.style.position = 'absolute';
          c.style.left = '0';
          c.style.top = '0';
          c.style.width = '100vw';
          c.style.height = '100vh';
        }
      });
      for (const [w, h] of [[300, 169], [240, 135]]) {
        if (winId) {
          xsh('xdotool', ['windowsize', winId, String(w), String(h)]);
          xsh('xdotool', ['windowmove', winId, '968', '38']);
          await page.waitForTimeout(1200);
        }
        const key = `pip_${w}x${h}`;
        pipResults[key] = await measureWindow(page, 4, key);
        // canvas rect after resize
        pipResults[key].canvasRect = await page.evaluate(() => {
          const c = document.querySelector('canvas');
          if (!c) return null;
          const r = c.getBoundingClientRect();
          return { x: r.x, y: r.y, w: r.width, h: r.height };
        });
        // center click exactly like clickGameCenter in soviet_local.mjs
        const rect = pipResults[key].canvasRect;
        if (rect && rect.w > 0) {
          const cx = rect.x + rect.w / 2;
          const cy = rect.y + rect.h / 2;
          await page.mouse.click(cx, cy);
          await page.waitForTimeout(300);
        }
        const probe = await probeStats(page);
        pipResults[key].clickInsideCanvas = probe.clicks.length
          ? probe.clicks[probe.clicks.length - 1].insideCanvas : null;
        pipResults[key].clickPoint = probe.clicks.length
          ? { x: probe.clicks[probe.clicks.length - 1].x, y: probe.clicks[probe.clicks.length - 1].y } : null;
        // rail-hide feasibility: enumerate non-canvas layout elements and test hiding
        pipResults[key].railProbe = await page.evaluate(() => {
          const c = document.querySelector('canvas');
          if (!c) return { canvasPresent: false };
          const layoutEls = Array.from(document.body.children)
            .filter((el) => el.tagName !== 'CANVAS' && el.tagName !== 'SCRIPT')
            .map((el) => ({
              id: el.id || null,
              tag: el.tagName,
              rect: (() => { const r = el.getBoundingClientRect(); return { x: r.x, y: r.y, w: r.width, h: r.height }; })(),
            }));
          // test: hide them all, does the canvas remain fully visible and undistorted?
          const hidden = [];
          for (const el of document.body.children) {
            if (el.tagName !== 'CANVAS' && el.tagName !== 'SCRIPT' && el.style.display !== 'none') {
              el.style.display = 'none';
              hidden.push(el.id || el.tagName);
            }
          }
          const r = c.getBoundingClientRect();
          const result = {
            canvasPresent: true,
            nonCanvasElements: layoutEls,
            hiddenCount: hidden.length,
            canvasRectAfterHide: { x: r.x, y: r.y, w: r.width, h: r.height },
          };
          // restore (measurement must not mutate the target permanently)
          for (const el of document.body.children) {
            if (el.style.display === 'none' && el.tagName !== 'SCRIPT') el.style.display = '';
          }
          return result;
        });
        // restore window size for next step
        if (winId) {
          xsh('xdotool', ['windowsize', winId, '1280', '720']);
          xsh('xdotool', ['windowmove', winId, '0', '0']);
          await page.waitForTimeout(800);
        }
      }
      report.phases.pip = pipResults;
      await context.close().catch(() => {});
    }

    // ---- Phase E/F: backing store + frame limiter CPU/RAM comparison ----
    // Each variant runs in a fresh browser so RSS/CPU are comparable.
    for (const variant of [
      { key: 'cpu_1280x720', query: '?w=1280&h=720', fps: 0 },
      { key: 'cpu_576x324', query: '?w=576&h=324', fps: 0 },
      { key: 'cpu_1280x720_fps30', query: '?w=1280&h=720', fps: 30 },
      { key: 'cpu_1280x720_fps10', query: '?w=1280&h=720', fps: 10 },
    ]) {
      if (FIXED_URL && variant.key !== 'cpu_1280x720') continue; // synthetic-only variants
      fs.rmSync('/tmp/bp-measure-profile', { recursive: true, force: true });
      const context = await launch();
      if (variant.fps > 0) {
        // the production limiter itself (browser_frame_limiter.mjs), not a copy
        await context.addInitScript(installAnimationFrameLimit, { renderFps: variant.fps });
      }
      const page = await openTarget(context, FIXED_URL ? FIXED_URL : `${baseUrl}${variant.query}`);
      report.phases[variant.key] = await measureWindow(page, MEASURE_SECS, variant.key);
      await context.close().catch(() => {});
      fs.rmSync('/tmp/bp-measure-profile', { recursive: true, force: true });
    }
  } finally {
    try { occluder.kill(); } catch { /* ok */ }
    try { xvfb.kill(); } catch { /* ok */ }
    if (server) server.close();
  }

  report.finishedAt = new Date().toISOString();
  fs.writeFileSync(OUT, JSON.stringify(report, null, 2));
  console.log(`report written: ${OUT}`);
  console.log(JSON.stringify(report.phases, null, 2).slice(0, 3000));
}

main().catch((err) => {
  console.error('measurement failed:', err.message);
  process.exit(1);
});
