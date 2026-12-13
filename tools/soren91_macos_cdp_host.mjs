#!/usr/bin/env node
// Soren91 macOS remote-CDP host (Issue #303 Phase 1).
//
// Holds a private CGVirtualDisplay, spawns Google Chrome offscreen with
// --remote-debugging-port on 127.0.0.1, and exposes that port to OCI over a
// TCP proxy bound ONLY to the Mac's Tailscale IPv4. The proxy also accepts
// only the specific OCI Tailscale peer derived from the reviewed SRT target.
//
// The OCI bot navigates the remote Chrome itself (connectOverCDP). This host
// polls the LOCAL CDP /json/list and, once a game page (play.unityroom.com)
// appears, starts the window-targeted capture helper + Chrome-scoped audio
// tap + ffmpeg SRT caller pipeline (same components as
// soren91_macos_session.mjs). Window title is ALWAYS read from the live
// /json/list entry — never assumed.
//
// Usage:
//   SOREN91_LOCAL_SRT_URL='srt://100.71.107.106:9000?mode=caller' \
//     node tools/soren91_macos_cdp_host.mjs --execute
//
// Safety: spawns and owns ONLY its own Chrome/proxy/capture/ffmpeg/tap/
// holder processes; never touches the operator's everyday Chrome. SIGTERM
// stops everything. Capture helper + audio tap binaries must be built
// (tools/macos/bin/). ffmpeg needs libsrt (e.g. ffmpeg-full); pass
// SOREN91_LOCAL_FFMPEG_BIN explicitly when the default ffmpeg lacks SRT.
import fs from 'node:fs';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';
import { spawn, spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright';
import {
  attachPipeGuards,
  buildCaptureArgs,
  createSessionDeadline,
  createStderrTail,
  isTailscaleIpv4Hostname,
  parseCaptureHelperStatus,
  startCaptureHelper,
  startVirtualDisplay,
  stopVirtualDisplay,
} from './soren91_macos_session.mjs';
import {
  buildAudioFfmpegInputArgs,
  buildFfmpegStdio,
  resolveSessionEnd,
  resolveTapPids,
  startAudioTap,
  stopAudioTap,
} from './soren91_macos_audio.mjs';
import {
  computePhysicalOverlap,
  parseVDisplayList,
  placementFor,
} from './soren91_offscreen_verify.mjs';

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const here = path.dirname(fileURLToPath(import.meta.url));

// Bounded wait for ffmpeg's exit after a capture racer wins the session race
// (mirrors the legacy session's default): long enough for the stderr tail to
// flush the receiver-close signature, short enough to stay fail-fast.
export const FFMPEG_EXIT_WAIT_MS = 5000;

// Resolves with {kind, value:{code,signal}} when `child` exits. A child that
// already exited before the session race was armed resolves immediately, so a
// dead capture helper can never be missed and leave the host waiting for the
// session deadline (Issue #486). `event` defaults to 'exit'; ffmpeg's racer
// uses 'close' so its stderr tail is complete before classification.
export function childExitOutcome(child, kind, event = 'exit') {
  if (child.exitCode != null || child.signalCode != null) {
    return Promise.resolve({ kind, value: { code: child.exitCode, signal: child.signalCode } });
  }
  return new Promise((resolve) => {
    child.once(event, (code, signal) => resolve({ kind, value: { code, signal } }));
  });
}

function envFlag(env, name, defaultValue) {
  const raw = env?.[name];
  if (raw == null || raw === '') return defaultValue;
  return !/^(0|false|no|off)$/i.test(String(raw).trim());
}

export function defaults(env = process.env) {
  return {
    execute: false,
    cdpPort: Number(env.SOREN91_CDP_PORT || 9322),
    proxyPort: Number(env.SOREN91_CDP_PROXY_PORT || 19093),
    bindIp: env.SOREN91_CDP_BIND_IP || detectTailscaleIp(),
    width: Number(env.SOREN91_LOCAL_WIDTH || 960),
    height: Number(env.SOREN91_LOCAL_HEIGHT || 540),
    // The Chrome window content is sized to match the OCI bot's viewport
    // (Playwright applies a 1280x720 device-metrics override over CDP), so the
    // measured inner size and the real window agree and the canvas crop stays
    // valid. The stream output is still width x height (960x540) via crop+scale.
    contentWidth: Number(env.SOREN91_CDP_HOST_CONTENT_WIDTH || 1280),
    contentHeight: Number(env.SOREN91_CDP_HOST_CONTENT_HEIGHT || 720),
    // Fixed macOS Chrome window chrome (tab strip + address bar) measured on
    // the target Mac. The bot's Playwright device-metrics override makes
    // window.innerWidth/Height unreliable, so the window is sized from these
    // fixed offsets instead of outer-inner (which goes negative under the
    // override).
    chromeTop: Number(env.SOREN91_CDP_HOST_CHROME_TOP || 87),
    chromeLeft: Number(env.SOREN91_CDP_HOST_CHROME_LEFT || 0),
    videoMbps: Number(env.SOREN91_LOCAL_VIDEO_MBPS || 2),
    srtUrl: env.SOREN91_LOCAL_SRT_URL || '',
    sessionSec: Number(env.SOREN91_CDP_HOST_SESSION_SEC || 1500),
    // Bound the external-driver handshake separately from the full session.
    // A missing OCI driver must never hold the broadcast readiness path for
    // the entire game session (the 2026-09-15 incident waited 240 seconds).
    driverWaitSec: Number(env.SOREN91_CDP_HOST_DRIVER_WAIT_SEC || 45),
    pollMs: Number(env.SOREN91_CDP_HOST_POLL_MS || 2000),
    audioTap: envFlag(env, 'SOREN91_LOCAL_AUDIO_TAP', true),
    // Issue #303: the AudioService utility process may not exist yet when the
    // game page first loads; retry attaching the tap for this long before
    // failing closed (observed: a single attempt aborted the whole stream and
    // left Chrome audible).
    audioTapWaitSec: Number(env.SOREN91_LOCAL_AUDIO_TAP_WAIT_SEC || 120),
    // Issue #303 follow-up: the tapped Chrome game audio arrives at the game's
    // own (often quiet) level. Boost it before the AAC/SRT hop so the Soren91
    // corner is audible next to the comment voice. 1.0 = unchanged.
    audioGain: Number(env.SOREN91_LOCAL_AUDIO_GAIN || 1.0),
    // ゲーム音は原則そのまま（Mac tap のネイティブ音量）で配信する。
    // 2026-09-15: 以前 loudnorm を既定で掛けていたが、声（SAY_PLAY_VOLUME_LINEAR）
    // とのバランスでゲームが大きすぎたため、既定は無補正に戻した。
    // 必要なら SOREN91_LOCAL_AUDIO_FILTER で明示的に掛ける（例:
    // 'loudnorm=I=-20:TP=-1.5:LRA=11'）か、SOREN91_LOCAL_AUDIO_GAIN を使う。
    audioFilter: String(env.SOREN91_LOCAL_AUDIO_FILTER || '').trim(),
    captureHelperBin: env.SOREN91_LOCAL_CAPTURE_HELPER_BIN
      || path.join(here, 'macos', 'bin', 'soren91_window_capture'),
    audioTapBin: env.SOREN91_LOCAL_AUDIO_TAP_BIN
      || path.join(here, 'macos', 'bin', 'soren91_audio_tap'),
    virtualDisplayBin: env.SOREN91_LOCAL_VIRTUAL_DISPLAY_BIN
      || path.join(here, 'macos', 'bin', 'soren91_virtual_display'),
    chromeBin: env.SOREN91_CDP_CHROME_BIN
      || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
    ffmpegBin: env.SOREN91_LOCAL_FFMPEG_BIN || 'ffmpeg',
    resultPath: env.SOREN91_CDP_HOST_RESULT_PATH
      || path.join(os.tmpdir(), 'soren91-macos-cdp-host-result.json'),
  };
}

export function detectTailscaleIp() {
  const found = [];
  for (const addrs of Object.values(os.networkInterfaces() || {})) {
    for (const addr of addrs || []) {
      if (addr?.family === 'IPv4' && !addr.internal && isTailscaleIpv4Hostname(addr.address)) {
        found.push(addr.address);
      }
    }
  }
  return found[0] || '';
}

export function validateOptions(options, platform = process.platform) {
  if (!Number.isInteger(options.cdpPort) || options.cdpPort < 1024 || options.cdpPort > 65535) {
    throw new Error('cdpPort must be 1024..65535');
  }
  if (!Number.isInteger(options.proxyPort) || options.proxyPort < 1024 || options.proxyPort > 65535) {
    throw new Error('proxyPort must be 1024..65535');
  }
  if (options.proxyPort === options.cdpPort) throw new Error('proxyPort must differ from cdpPort');
  // Fail-closed access control: the CDP proxy may ONLY bind a Tailscale IPv4.
  // The listener additionally rejects every source except the reviewed OCI
  // Tailscale peer derived from the SRT target.
  if (!isTailscaleIpv4Hostname(options.bindIp)) {
    throw new Error(
      `bindIp must be a Tailscale IPv4 in 100.64.0.0/10 (got ${JSON.stringify(options.bindIp)}); `
      + 'the CDP proxy must never bind 0.0.0.0 or a LAN address',
    );
  }
  if (options.width !== 960 || options.height !== 540) {
    throw new Error('macOS cdp-host output must be 960x540 (game-canvas crop; 1280x720 full-page is not used)');
  }
  for (const key of ['contentWidth', 'contentHeight']) {
    if (options[key] == null) options[key] = key === 'contentWidth' ? 1280 : 720;
    const value = options[key];
    if (!Number.isInteger(value) || value < 640 || value > 4096) {
      throw new Error(`${key} must be an integer 640..4096`);
    }
  }
  if (options.chromeTop == null) options.chromeTop = 87;
  if (options.chromeLeft == null) options.chromeLeft = 0;
  for (const key of ['chromeTop', 'chromeLeft']) {
    const value = options[key];
    if (!Number.isInteger(value) || value < 0 || value > 400) {
      throw new Error(`${key} must be an integer 0..400`);
    }
  }
  if (!(options.videoMbps > 0 && options.videoMbps <= 8)) throw new Error('videoMbps must be >0 and <=8');
  if (options.driverWaitSec == null) options.driverWaitSec = 45;
  if (!Number.isInteger(options.driverWaitSec) || options.driverWaitSec < 5 || options.driverWaitSec > 120) {
    throw new Error('driverWaitSec must be an integer 5..120');
  }
  if (options.audioTapWaitSec == null) options.audioTapWaitSec = 120;
  if (!Number.isInteger(options.audioTapWaitSec) || options.audioTapWaitSec < 5 || options.audioTapWaitSec > 600) {
    throw new Error('audioTapWaitSec must be an integer 5..600');
  }
  if (options.audioGain == null) options.audioGain = 1;
  if (!Number.isFinite(options.audioGain) || options.audioGain < 0.1 || options.audioGain > 16) {
    throw new Error('audioGain must be a number 0.1..16');
  }
  if (!options.srtUrl && options.execute) throw new Error('--execute requires SOREN91_LOCAL_SRT_URL');
  if (options.execute && platform !== 'darwin') throw new Error('--execute is macOS-only');
  if (options.srtUrl) {
    let target;
    try { target = new URL(options.srtUrl); } catch { throw new Error('srtUrl must be a valid srt:// URL'); }
    if (target.protocol !== 'srt:') throw new Error('srtUrl must start with srt://');
    if (!target.port) throw new Error('srtUrl must include an explicit destination port');
    if (target.username || target.password) throw new Error('srtUrl must not contain userinfo credentials');
    for (const key of target.searchParams.keys()) {
      if (key.toLowerCase() === 'passphrase') throw new Error('srtUrl must not contain passphrase credentials');
    }
    const modes = target.searchParams.getAll('mode');
    if (modes.length !== 1 || modes[0].toLowerCase() !== 'caller') {
      throw new Error('srtUrl must explicitly use mode=caller for the OCI listener');
    }
    if (!isTailscaleIpv4Hostname(target.hostname)) {
      throw new Error('srtUrl host must be a Tailscale IPv4 address in 100.64.0.0/10');
    }
  }
  return options;
}

export function parseArgs(argv, env = process.env) {
  const options = defaults(env);
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === '--execute') { options.execute = true; continue; }
    if (arg === '--cdp-port') { options.cdpPort = Number(argv[++i]); continue; }
    if (arg === '--proxy-port') { options.proxyPort = Number(argv[++i]); continue; }
    if (arg === '--bind-ip') { options.bindIp = argv[++i]; continue; }
    if (arg === '--srt-url') { options.srtUrl = argv[++i]; continue; }
    if (arg === '--width') { options.width = Number(argv[++i]); continue; }
    if (arg === '--height') { options.height = Number(argv[++i]); continue; }
    throw new Error(`unknown argument: ${arg}`);
  }
  return options;
}

async function fetchJsonList(cdpPort) {
  const res = await fetch(`http://127.0.0.1:${cdpPort}/json/list`);
  if (!res.ok) throw new Error(`/json/list http=${res.status}`);
  return res.json();
}

export function isExactGameTargetUrl(value) {
  try {
    const url = new URL(value);
    if (url.protocol !== 'https:') return false;
    // Real game pages live on numeric subdomains (e.g.
    // https://74337.play.unityroom.com/...), so the bare host and any
    // single/multi-level subdomain of play.unityroom.com are accepted.
    // The leading-dot check rejects lookalikes such as
    // notplay.unityroom.com or play.unityroom.com.evil.com.
    const host = url.hostname.toLowerCase();
    return host === 'play.unityroom.com' || host.endsWith('.play.unityroom.com');
  } catch {
    return false;
  }
}

export function findGameTarget(targets) {
  const list = Array.isArray(targets) ? targets : [];
  return list.find((t) => t?.type === 'page'
    && typeof t?.url === 'string' && isExactGameTargetUrl(t.url)) || null;
}

// The full session deadline is the outer bound on how long the host keeps
// streaming after the driver handshake. It is independent of the short
// `computeDriverDeadline` window that only bounds the *wait for the driver*
// (a missing OCI driver must fail fast instead of holding the broadcast
// readiness path, but a present driver must still get the whole session).
export function computeSessionDeadline(startedAt, sessionSec) {
  return Number(startedAt) + Number(sessionSec) * 1000;
}

export function computeDriverDeadline(startedAt, waitStartedAt, sessionSec, driverWaitSec) {
  return Math.min(
    computeSessionDeadline(startedAt, sessionSec),
    Number(waitStartedAt) + Number(driverWaitSec) * 1000,
  );
}

export function normalizeRemoteAddress(value) {
  const address = String(value || '').trim();
  const mapped = address.match(/^::ffff:(\d+\.\d+\.\d+\.\d+)$/i);
  return mapped ? mapped[1] : address;
}

// Conventional exit codes for signal-initiated shutdown so the OCI stop
// path (and process supervisors) can distinguish a requested stop from a
// crash. The cdp-host MUST exit on SIGTERM/SIGINT: merely cleaning up
// children and returning to the wait loop leaves this process (and the
// agent's running=true) behind, wedging the next run with a stale 409.
export function signalExitCode(signal) {
  return signal === 'SIGINT' ? 130 : 143;
}

export function isAllowedCdpPeer(remoteAddress, allowedPeerIp) {
  const peer = normalizeRemoteAddress(remoteAddress);
  const allowed = normalizeRemoteAddress(allowedPeerIp);
  return isTailscaleIpv4Hostname(allowed) && peer === allowed;
}

// Game-canvas geometry from the page (CSS px, content-origin relative):
// { x, y, width, height, iw, ih, dpr } where (x,y,w,h) is
// `document.querySelector('#unity-canvas') || document.querySelector('canvas')`
// getBoundingClientRect(), (iw,ih) is window.innerWidth/innerHeight and dpr
// is window.devicePixelRatio. Fail-closed: anything missing, non-finite, or
// outside the measured content area throws — callers must never fall back to
// streaming the full page (with margins) at 1280x720.
export function parseCanvasGeometry(value) {
  const g = value && typeof value === 'object' ? value : null;
  for (const key of ['x', 'y', 'width', 'height', 'iw', 'ih', 'dpr']) {
    if (!g || !Number.isFinite(g[key])) {
      throw new Error(`game canvas geometry lacks finite ${key} (fail-closed): ${JSON.stringify(value)?.slice(0, 200)}`);
    }
  }
  if (!(g.width >= 64 && g.height >= 64)) {
    throw new Error(`game canvas too small (fail-closed): ${g.width}x${g.height}`);
  }
  if (!(g.iw > 0 && g.ih > 0)) {
    throw new Error(`game canvas content size invalid (fail-closed): ${g.iw}x${g.ih}`);
  }
  if (!(g.dpr > 0 && g.dpr <= 4)) {
    throw new Error(`game canvas devicePixelRatio out of range (fail-closed): ${g.dpr}`);
  }
  // The rect must sit inside the measured content area (2px tolerance for
  // subpixel rounding); a canvas larger than the viewport means the page
  // is zoomed or laid out unexpectedly — fail closed, never stream that.
  const overflow = Math.max(0, -g.x, -g.y, g.x + g.width - g.iw, g.y + g.height - g.ih);
  if (overflow > 2) {
    throw new Error(`game canvas rect outside content area (fail-closed): ${JSON.stringify(g)}`);
  }
  return { x: g.x, y: g.y, width: g.width, height: g.height, iw: g.iw, ih: g.ih, dpr: g.dpr };
}

// Geometry-stability wait for the game canvas. The real window content is
// whatever Chrome/the driver produces (observed 1280x720 when the 960x540
// calibration does not stick) — content size is NEVER a failure condition.
// Instead the crop is computed from measured geometry, but only once that
// geometry is stable (canvas rect + content size + dpr unchanged for
// `stableMs`), so a Unity-load resize cannot silently misframe the stream.
// Returns the last stable raw sample. Fail-closed: throws on timeout (with
// a distinct message for "no canvas ever seen" vs "never stable").
// `sampleFn` returns a sample object (or null when nothing usable is
// visible yet); stability is judged on the canvas rect within a sample.
export const GEOMETRY_POLL_MS = 250;
export const GEOMETRY_STABLE_MS = 1000;
export const GEOMETRY_TIMEOUT_MS = 180_000;
export const GEOMETRY_EPSILON_PX = 1;

export function canvasSamplesMatch(a, b, epsilon = GEOMETRY_EPSILON_PX) {
  if (!a || !b) return false;
  for (const key of ['x', 'y', 'width', 'height', 'iw', 'ih']) {
    if (!Number.isFinite(a?.[key]) || !Number.isFinite(b?.[key])) return false;
    if (Math.abs(a[key] - b[key]) > epsilon) return false;
  }
  // A dpr change means the page moved between backing scales: never treat it
  // as one stable sample streak even though the capture output remains in the
  // explicitly requested outerWidth/outerHeight coordinate grid.
  return a.dpr === b.dpr && Number.isFinite(a.dpr);
}

export async function waitForStableCanvasGeometry(sampleFn, {
  pollMs = GEOMETRY_POLL_MS,
  stableMs = GEOMETRY_STABLE_MS,
  timeoutMs = GEOMETRY_TIMEOUT_MS,
  epsilon = GEOMETRY_EPSILON_PX,
  sleepFn = sleep,
} = {}) {
  const deadline = Date.now() + timeoutMs;
  let last = null;
  let streakStart = 0;
  let seenAny = false;
  // Samples are { canvas, outerWidth, outerHeight, chromeLeft, chromeTop };
  // stability is judged on the canvas rect (+ content size + dpr) only, so
  // subpixel outer-bound jitter cannot hold the streak open forever.
  const rectOf = (sample) => (sample && typeof sample === 'object' && 'canvas' in sample ? sample.canvas : sample);
  for (;;) {
    let sample = null;
    try { sample = await sampleFn(); } catch { sample = null; }
    const now = Date.now();
    if (sample && last && canvasSamplesMatch(rectOf(sample), rectOf(last), epsilon)) {
      if (now - streakStart >= stableMs) return sample;
    } else if (sample) {
      seenAny = true;
      last = sample;
      streakStart = now;
    } else {
      last = null;
    }
    if (now >= deadline) {
      throw new Error(seenAny
        ? 'game canvas geometry never stabilized (fail-closed: refusing to stream a possibly misframed region)'
        : 'game canvas not found (fail-closed: refusing to stream the full page with margins)');
    }
    await sleepFn(Math.max(0, Math.min(pollMs, deadline - now)));
  }
}
// The game URL shows up in /json/list before the page's <title> is parsed:
// unityroom loads a blocking <script> ahead of it, so a single read came back
// empty and every start failed (2026-12-10). Poll for the title instead. Only
// an empty title, or an evaluation torn down by the navigation itself, is
// retried; other errors surface, and an empty result at the deadline still
// fails closed in the caller.
export const TITLE_POLL_MS = 250;
export const TITLE_TIMEOUT_MS = 30_000;

export async function waitForPageTitle(page, {
  pollMs = TITLE_POLL_MS,
  timeoutMs = TITLE_TIMEOUT_MS,
  sleepFn = sleep,
  now = Date.now,
} = {}) {
  const deadline = now() + timeoutMs;
  for (;;) {
    let title = '';
    try {
      title = await page.title();
    } catch (error) {
      if (!/execution context was destroyed/i.test(String(error?.message))) throw error;
    }
    if (title || now() >= deadline) return title;
    await sleepFn(pollMs);
  }
}

// Crop rectangle in capture-frame pixels. The ScreenCaptureKit helper sets
// SCStreamConfiguration.width/height to outerWidth/outerHeight and
// scalesToFit=true, so every raw BGRA frame is already resampled into the same
// numeric coordinate grid as Browser.getWindowBounds / window.innerWidth.
// The canvas rect and chrome offsets are therefore used directly; multiplying
// them by devicePixelRatio would double-scale Retina coordinates. DPR remains
// part of the stability check above, but it does not scale capture coordinates.
// Even origin/size enforced (chroma-subsampled yuv420p). Fail-closed: a rect
// outside the frame throws instead of misframing.
export function resolveCanvasCropFrame({ outerWidth, outerHeight, chromeLeft, chromeTop, canvas }) {
  for (const [key, val] of [['outerWidth', outerWidth], ['outerHeight', outerHeight], ['chromeLeft', chromeLeft], ['chromeTop', chromeTop]]) {
    if (!Number.isFinite(val)) throw new Error(`capture ${key} is required (fail-closed)`);
  }
  const geom = parseCanvasGeometry(canvas);
  const evenDown = (n) => Math.max(0, Math.floor(n / 2) * 2);
  const x = evenDown(chromeLeft + geom.x);
  const y = evenDown(chromeTop + geom.y);
  let w = evenDown(geom.width);
  let h = evenDown(geom.height);
  if (!(w >= 64 && h >= 64)) {
    throw new Error(`game canvas crop too small after even-rounding (fail-closed): ${w}x${h}`);
  }
  // Clamp at most the 2 CSS/DIP px tolerance carried from
  // parseCanvasGeometry. The capture helper's output uses this same requested
  // outer-size coordinate grid regardless of devicePixelRatio.
  const tol = 2;
  const overW = x + w - outerWidth;
  const overH = y + h - outerHeight;
  if (x < 0 || y < 0 || overW > tol || overH > tol) {
    throw new Error(
      `game canvas crop outside capture frame (fail-closed): crop=${x},${y} ${w}x${h} frame=${outerWidth}x${outerHeight}`,
    );
  }
  if (overW > 0) w = evenDown(outerWidth - x);
  if (overH > 0) h = evenDown(outerHeight - y);
  if (!(x >= 0 && y >= 0 && w >= 64 && h >= 64 && x + w <= outerWidth && y + h <= outerHeight)) {
    throw new Error(
      `game canvas crop outside capture frame (fail-closed): crop=${x},${y} ${w}x${h} frame=${outerWidth}x${outerHeight}`,
    );
  }
  return { x, y, w, h };
}

// Runtime offscreen watchdog cadence / re-assert budget. Mission Control and
// Space switches move the (otherwise offscreen) Chrome window: privacy says we
// must notice and react instead of silently streaming a moved/misframed frame.
export const OFFSCREEN_WATCH_MS = 2000;
export const OFFSCREEN_WATCH_MAX_REASSERTS = 3;

// Bounded consecutive observation failures before the watchdog stops the
// stream (Issue #319). A single transient CDP/spawn hiccup retries; a
// persistently blind watchdog can no longer prove the window is offscreen,
// so reaching this budget fails closed. Kept separate from the re-assert
// budget above: that one counts successful observations of a drifted window,
// this one counts observations that never completed.
export const OFFSCREEN_WATCH_MAX_OBSERVE_FAILURES = 3;

// Decide what to do when the live geometry drifts from the calibrated state.
// Pure (no live WindowServer/CDP) so the Mission Control behaviour is unit
// testable:
//   - window overlaps a physical display  -> reassert the offscreen bounds
//   - window bounds drifted (moved/scaled) -> reassert the offscreen bounds
//   - content size changed (crop invalid)  -> fail closed, never stream it
export function evaluateGeometryDrift({
  windowRect,
  displays,
  virtualDisplayId,
  calibratedRect,
  content,
  calibratedContent,
  epsilon = GEOMETRY_EPSILON_PX,
} = {}) {
  for (const [label, value] of [
    ['windowRect', windowRect], ['calibratedRect', calibratedRect],
    ['content', content], ['calibratedContent', calibratedContent],
  ]) {
    if (!value || typeof value !== 'object') {
      throw new Error(`geometry drift check lacks ${label} (fail-closed)`);
    }
  }
  let overlap = false;
  try {
    ({ overlap } = computePhysicalOverlap(windowRect, Array.isArray(displays) ? displays : [], virtualDisplayId));
  } catch (error) {
    throw new Error(`geometry drift check could not compare displays (fail-closed): ${error?.message || error}`);
  }
  if (overlap) return { action: 'reassert', reason: 'window-on-physical-display' };
  const moved = ['x', 'y', 'width', 'height'].some(
    (key) => Math.abs(Number(windowRect[key]) - Number(calibratedRect[key])) > epsilon,
  );
  if (moved) return { action: 'reassert', reason: 'window-bounds-drift' };
  const contentChanged = Math.abs(Number(content.iw) - Number(calibratedContent.iw)) > epsilon
    || Math.abs(Number(content.ih) - Number(calibratedContent.ih)) > epsilon;
  if (contentChanged) return { action: 'fail', reason: 'content-size-drift' };
  return { action: 'ok', reason: null };
}

// One runtime geometry-watchdog tick with every failure path fail-closed
// (Issue #319). `state` ({ reasserts, observeFailures }) is mutated in place
// so the interval caller keeps the consecutive counters across ticks.
//
// Fail-closed paths (each reaches `failClosed`, never a best-effort continue):
//   - getWindowBounds / getContentGeometry / listDisplays reject: counted as
//     consecutive observation failures. Below
//     OFFSCREEN_WATCH_MAX_OBSERVE_FAILURES the tick only logs and retries;
//     reaching the budget stops the stream — a blind watchdog cannot prove
//     the window is still offscreen. Values that resolve but are unusable
//     (or a display list that parses but excludes the virtual display) throw
//     inside the drift decision below and stop immediately.
//   - the drift decision itself throws (e.g. the virtual display vanished
//     from the list): stops immediately; there is nothing transient here.
//   - setWindowBounds rejects after a reassert decision: stops immediately.
//     The window is known-drifted and the repair failed, so retrying the
//     same move while streaming would risk an on-screen frame.
//   - reasserts reach OFFSCREEN_WATCH_MAX_REASSERTS: stops, as before.
//
// Privacy: failClosed reasons carry only fixed tokens (kind + counters).
// Raw window titles, URLs, other-window info, and secrets are never
// interpolated — observability detail stays on the log line only.
export async function runGeometryWatchTick({
  getWindowBounds,
  getContentGeometry,
  listDisplays,
  setWindowBounds,
  decide = evaluateGeometryDrift,
  calibratedRect,
  calibratedContent,
  virtualDisplayId,
  maxReasserts = OFFSCREEN_WATCH_MAX_REASSERTS,
  maxObserveFailures = OFFSCREEN_WATCH_MAX_OBSERVE_FAILURES,
  state,
  failClosed,
  log = () => {},
} = {}) {
  if (!state || typeof state !== 'object') {
    throw new Error('geometry watchdog tick requires a state object (fail-closed)');
  }
  if (typeof failClosed !== 'function') {
    throw new Error('geometry watchdog tick requires failClosed (fail-closed)');
  }
  const observeFailed = (kind) => {
    state.observeFailures = Number(state.observeFailures || 0) + 1;
    if (state.observeFailures >= maxObserveFailures) {
      failClosed(
        `geometry watchdog observation failed (fail-closed): ${kind} (${state.observeFailures}/${maxObserveFailures})`,
      );
      return 'fail-closed';
    }
    log(`[cdp-host] geometry watchdog observation failed (${kind}); retrying (${state.observeFailures}/${maxObserveFailures})`);
    return 'retrying';
  };
  let liveRect;
  try {
    liveRect = await getWindowBounds();
  } catch {
    return observeFailed('window-bounds');
  }
  let liveContent;
  try {
    liveContent = await getContentGeometry();
  } catch {
    return observeFailed('content-geometry');
  }
  let displays;
  try {
    displays = await listDisplays();
  } catch {
    return observeFailed('display-list');
  }
  state.observeFailures = 0;
  let decision;
  try {
    decision = decide({
      windowRect: liveRect,
      displays,
      virtualDisplayId,
      calibratedRect,
      content: liveContent,
      calibratedContent,
    });
  } catch {
    failClosed('geometry watchdog drift check failed (fail-closed)');
    return 'fail-closed';
  }
  if (decision?.action === 'reassert') {
    state.reasserts = Number(state.reasserts || 0) + 1;
    log(`[cdp-host] geometry watchdog: ${decision.reason}; re-asserting offscreen window bounds (${state.reasserts}/${maxReasserts})`);
    try {
      await setWindowBounds();
    } catch {
      failClosed(`geometry watchdog re-assert failed (fail-closed): ${decision.reason}`);
      return 'fail-closed';
    }
    if (state.reasserts >= maxReasserts) {
      failClosed(`offscreen window kept drifting (${decision.reason})`);
      return 'fail-closed';
    }
    return 'reasserted';
  }
  if (decision?.action === 'fail') {
    failClosed(`geometry watchdog: ${decision.reason}`);
    return 'fail-closed';
  }
  state.reasserts = 0;
  return 'ok';
}

// Canvas crop -> 960x540 output filter: crop the game canvas, scale to fit
// (aspect preserved) and pad to exactly outW x outH. Output resolution is
// fixed 960x540; a freeform full-page scale is never built here.
export function buildCanvasVideoFilter(crop, { outWidth = 960, outHeight = 540 } = {}) {
  if (!crop || !Number.isInteger(crop.x) || !Number.isInteger(crop.y)
    || !Number.isInteger(crop.w) || !Number.isInteger(crop.h)) {
    throw new Error('integer canvas crop {x,y,w,h} is required (fail-closed)');
  }
  if (outWidth !== 960 || outHeight !== 540) {
    throw new Error('canvas-crop output must be 960x540 (fail-closed)');
  }
  return `crop=${crop.w}:${crop.h}:${crop.x}:${crop.y}`
    + `,scale=${outWidth}:${outHeight}:force_original_aspect_ratio=decrease`
    + `,pad=${outWidth}:${outHeight}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1`;
}

// ffmpeg args for the canvas-cropped pipeline. Mirrors
// soren91_macos_session.mjs buildFfmpegArgs (same rawvideo input contract,
// same audio-tap wiring) but the video filter is the canvas crop/scale/pad
// above instead of the full-content chrome-band crop. The session builder is
// intentionally untouched.
export function buildCanvasFfmpegArgs(options, capture, crop) {
  if (!capture || !Number.isFinite(capture.outerWidth) || !Number.isFinite(capture.outerHeight)) {
    throw new Error('capture outerWidth/outerHeight from the renderer result is required');
  }
  const bitrate = `${options.videoMbps}M`;
  if (options.audioTap && options.audioDevice) {
    throw new Error('audioTap and audioDevice are mutually exclusive (fail-closed: ambiguous audio source)');
  }
  const args = [
    '-hide_banner', '-loglevel', 'warning', '-nostdin',
    '-f', 'rawvideo', '-pixel_format', 'bgra',
    '-video_size', `${capture.outerWidth}x${capture.outerHeight}`,
    '-framerate', '30',
    '-i', 'pipe:0',
  ];
  if (options.audioDevice) args.push('-f', 'avfoundation', '-i', `none:${options.audioDevice}`);
  if (options.audioTap) args.push(...buildAudioFfmpegInputArgs());
  args.push(
    '-vf', buildCanvasVideoFilter(crop, { outWidth: options.width, outHeight: options.height }),
    '-c:v', 'h264_videotoolbox', '-b:v', bitrate, '-maxrate', bitrate, '-bufsize', `${options.videoMbps * 2}M`,
    '-g', '60', '-pix_fmt', 'yuv420p',
  );
  if (options.audioDevice || options.audioTap) {
    args.push('-map', '0:v', '-map', '1:a');
    const gain = Number(options.audioGain ?? 1);
    const filter = String(options.audioFilter || '').trim()
      || (Number.isFinite(gain) && gain !== 1 ? `volume=${gain}` : '');
    if (filter) args.push('-af', filter);
    args.push('-c:a', 'aac', '-b:a', '128k');
  } else args.push('-an');
  args.push('-f', 'mpegts', options.srtUrl);
  return args;
}

export function buildChromeArgs(options, placement, profileDir) {
  return [
    `--remote-debugging-port=${options.cdpPort}`,
    '--remote-allow-origins=*',
    `--user-data-dir=${profileDir}`,
    '--no-first-run',
    '--no-default-browser-check',
    '--disable-features=Translate',
    `--window-position=${placement.left},${placement.top}`,
    '--window-size=' + `${options.contentWidth},${options.contentHeight}`,
    '--autoplay-policy=no-user-gesture-required',
    '--disable-background-timer-throttling',
    '--disable-backgrounding-occluded-windows',
    '--disable-renderer-backgrounding',
    ...(options.audioTap ? [] : ['--mute-audio']),
    'about:blank',
  ];
}

// Raw TCP forward BIND_IP:proxyPort -> 127.0.0.1:cdpPort. Byte-pipe (not
// HTTP-aware) so both /json/* polling and WebSocket upgrades pass through.
// Binding to Tailscale alone is not authentication: only the exact OCI peer
// is accepted, so another tailnet node cannot attach to the unauthenticated
// DevTools endpoint even if ACLs are broader than expected.
export function startCdpProxy({ bindIp, proxyPort, cdpPort, allowedPeerIp }) {
  if (!isTailscaleIpv4Hostname(allowedPeerIp)) {
    throw new Error('allowedPeerIp must be a Tailscale IPv4 address');
  }
  const server = net.createServer((client) => {
    if (!isAllowedCdpPeer(client.remoteAddress, allowedPeerIp)) {
      client.destroy();
      return;
    }
    const upstream = net.connect({ host: '127.0.0.1', port: cdpPort }, () => {
      client.pipe(upstream).pipe(client);
    });
    const destroy = () => { try { client.destroy(); } catch {} try { upstream.destroy(); } catch {} };
    client.on('error', destroy);
    upstream.on('error', destroy);
    // An abrupt close (destroy/RST) emits 'close' without 'end', so pipe()
    // never ends the other side; tear both down so no half-open DevTools
    // socket is left behind after the bot disconnects.
    client.on('close', destroy);
    upstream.on('close', destroy);
  });
  return new Promise((resolve, reject) => {
    server.on('error', reject);
    server.listen(proxyPort, bindIp, () => resolve(server));
  });
}

function stopServer(server) {
  return new Promise((resolve) => {
    if (!server) return resolve();
    try { server.close(() => resolve()); } catch { resolve(); }
    setTimeout(resolve, 2000).unref?.();
  });
}

function terminate(child) {
  if (!child || child.exitCode != null || child.killed) return;
  try { child.kill('SIGTERM'); } catch {}
}

async function waitExit(child, timeoutMs = 10_000) {
  if (!child || child.exitCode != null) return;
  await new Promise((resolve) => {
    const timer = setTimeout(resolve, timeoutMs);
    child.once('exit', () => { clearTimeout(timer); resolve(); });
  });
}

export const PROFILE_DIR_PREFIX = 'soren91-cdp-host-';
// Well past sessionSec's default (1500s) and any sane override, so a sweep
// never races a still-running session for the rare case its own cleanup
// didn't reach `profileDir` (see reapStaleProfileDirs below).
export const STALE_PROFILE_DIR_MS = 2 * 60 * 60 * 1000;

// A host that is SIGKILLed (OOM, an external force-kill, or the local
// agent's stopProcessTree() escalation after a 5s SIGTERM grace period)
// cannot run any JS cleanup at all, so its `profileDir` (~100-150MB of
// Chrome profile data per session) is orphaned in os.tmpdir() forever.
// Sweep those orphans on every launch, before creating this run's own
// profileDir, so a killed session doesn't accumulate disk usage
// indefinitely. `isInUse` guards against reaping a directory some other
// still-running instance legitimately owns despite the age check.
export function reapStaleProfileDirs({
  tmpDir = os.tmpdir(),
  prefix = PROFILE_DIR_PREFIX,
  staleMs = STALE_PROFILE_DIR_MS,
  now = () => Date.now(),
  listImpl = () => fs.readdirSync(tmpDir),
  isInUse = (dir) => spawnSync('pgrep', ['-f', dir], { stdio: 'ignore' }).status === 0,
  rmImpl = (dir) => fs.rmSync(dir, { recursive: true, force: true }),
} = {}) {
  let entries;
  try {
    entries = listImpl();
  } catch {
    return;
  }
  for (const name of entries) {
    if (!name.startsWith(prefix)) continue;
    const createdAt = Number(name.slice(prefix.length));
    if (!Number.isFinite(createdAt) || now() - createdAt < staleMs) continue;
    const dir = path.join(tmpDir, name);
    try {
      if (isInUse(dir)) continue;
      rmImpl(dir);
    } catch {}
  }
}

// Issue #303: the tap helper fails closed when none of the given PIDs has an
// audio process object yet (the AudioService utility process appears only
// once the game actually plays audio). Retry, re-resolving the Chrome
// descendant PIDs each attempt, until the tap attaches or the budget ends.
// Only "no audio process object" is retryable; any other helper failure is
// re-thrown immediately so real errors are not masked.
export async function startAudioTapWithRetry({
  audioTapBin,
  rootPid,
  budgetMs,
  attemptTimeoutMs = 15_000,
  pollMs = 1000,
  psImpl = () => spawnSync('ps', ['-ax', '-o', 'pid,ppid,command'], { encoding: 'utf8' }),
  startTapImpl = startAudioTap,
  sleepImpl = sleep,
  now = () => Date.now(),
} = {}) {
  const deadline = now() + budgetMs;
  let lastError = null;
  for (;;) {
    const ps = psImpl();
    if (ps?.error) {
      lastError = ps.error;
    } else {
      let pids = null;
      try {
        pids = resolveTapPids(ps.stdout || '', rootPid);
      } catch (error) {
        lastError = error;
      }
      if (pids) {
        try {
          return await startTapImpl(audioTapBin, pids, { timeoutMs: attemptTimeoutMs });
        } catch (error) {
          lastError = error;
          if (!/audio process object|no given PID has an audio process/i.test(String(error?.message || error))) {
            throw error;
          }
        }
      }
    }
    if (now() >= deadline) break;
    await sleepImpl(pollMs);
  }
  throw new Error(`audio tap attach failed after ${budgetMs}ms (fail-closed): ${lastError?.message || lastError}`);
}

export async function main(argv = process.argv.slice(2), { platform = process.platform, deps = {} } = {}) {
  const options = validateOptions(parseArgs(argv), platform);
  // Dependency seams for the main() smoke test (Issue #358): every
  // process/CDP/hardware touchpoint behind an injectable default so tests
  // can run driver ready -> streaming/watch setup -> full-session wait with
  // stub children and no Chrome/ffmpeg/SRT/Tailscale.
  const {
    startVirtualDisplay: startVirtualDisplayImpl = startVirtualDisplay,
    reapStaleProfileDirs: reapStaleProfileDirsImpl = reapStaleProfileDirs,
    spawn: spawnImpl = spawn,
    spawnSync: spawnSyncImpl = spawnSync,
    fetch: fetchImpl = fetch,
    fetchJsonList: fetchJsonListImpl = fetchJsonList,
    startCdpProxy: startCdpProxyImpl = startCdpProxy,
    connectOverCDP = (url) => chromium.connectOverCDP(url),
    waitForStableCanvasGeometry: waitForStableCanvasGeometryImpl = waitForStableCanvasGeometry,
    startCaptureHelper: startCaptureHelperImpl = startCaptureHelper,
    startAudioTapWithRetry: startAudioTapWithRetryImpl = startAudioTapWithRetry,
    createSessionDeadline: createSessionDeadlineImpl = createSessionDeadline,
  } = deps;
  const allowedPeerIp = options.srtUrl ? new URL(options.srtUrl).hostname : '';
  const plan = {
    backend: 'macos-cdp-host', tier: -1, execute: options.execute,
    cdp: `127.0.0.1:${options.cdpPort}`,
    proxy: `${options.bindIp}:${options.proxyPort} (tailscale peer-locked)`,
    output: [options.width, options.height, 30],
    transport: options.srtUrl ? 'srt-over-tailscale' : 'not-configured',
    display: 'offscreen-virtual',
  };
  console.log(JSON.stringify(plan, null, 2));
  if (!options.execute) return plan;

  let vdisplay = null;
  let chrome = null;
  let proxy = null;
  let browser = null;
  let capture = null;
  let audiotap = null;
  let ffmpeg = null;
  let profileDir = null;
  // Runtime offscreen watchdog timer (Mission Control / Space switching). Kept
  // in the outer scope so `finally` can always clear it.
  let geometryWatch = null;
  const cleanup = () => {
    terminate(ffmpeg); terminate(capture); terminate(audiotap); terminate(chrome);
    // Chrome helper processes outlive the browser's SIGTERM and can be left
    // orphaned (and audible) if this host is SIGKILLed mid-cleanup. Kill
    // every process still bound to OUR temp profile dir so nothing leaks.
    if (profileDir) {
      try { spawnSyncImpl('pkill', ['-f', profileDir], { stdio: 'ignore' }); } catch {}
      // Best-effort, same as the pkill above: Chrome may still hold files in
      // profileDir open for a moment, but unlinking underneath it is safe on
      // POSIX and this is our only chance to reclaim it on a signal-driven
      // shutdown (shutdown() below exits immediately after cleanup()).
      try { fs.rmSync(profileDir, { recursive: true, force: true }); } catch {}
    }
    try { ffmpeg?.stdin?.destroy?.(); } catch {}
    try { capture?.stdout?.destroy?.(); } catch {}
    try { audiotap?.stdout?.destroy?.(); } catch {}
    if (vdisplay) { try { vdisplay.kill('SIGTERM'); } catch {} }
    if (proxy) { try { proxy.close(); } catch {} }
  };
  const shutdown = (signal) => {
    cleanup();
    process.exit(signalExitCode(signal));
  };
  const onSigint = () => shutdown('SIGINT');
  const onSigterm = () => shutdown('SIGTERM');
  process.once('SIGINT', onSigint);
  process.once('SIGTERM', onSigterm);
  const startedAt = Date.now();
  try {
    const held = await startVirtualDisplayImpl(options.virtualDisplayBin, { timeoutMs: 30_000 });
    vdisplay = held.child;
    console.log(`SOREN91_CDP_HOST_VDISPLAY_READY=${JSON.stringify(held.status)}`);
    const { placementFor: place } = { placementFor };
    const placement = place(held.status.bounds);
    reapStaleProfileDirsImpl();
    profileDir = path.join(os.tmpdir(), `${PROFILE_DIR_PREFIX}${Date.now()}`);
    fs.mkdirSync(profileDir, { recursive: true });
    // `--remote-allow-origins=*` is safe only behind the source-locked Tailscale
    // proxy above; Chrome itself remains bound to 127.0.0.1.
    chrome = spawnImpl(options.chromeBin, buildChromeArgs(options, placement, profileDir), {
      stdio: ['ignore', 'ignore', 'inherit'],
    });
    console.log(`SOREN91_CDP_HOST_CHROME_PID=${chrome.pid}`);
    // Wait for the local DevTools HTTP endpoint.
    let ready = false;
    for (let i = 0; i < 60 && !ready; i += 1) {
      if (chrome.exitCode != null) throw new Error(`chrome exited early (code=${chrome.exitCode})`);
      try {
        const res = await fetchImpl(`http://127.0.0.1:${options.cdpPort}/json/version`);
        ready = res.ok;
      } catch {}
      if (!ready) await sleep(500);
    }
    if (!ready) throw new Error('chrome DevTools endpoint did not come up');
    console.log(`SOREN91_CDP_HOST_CDP_READY=http://127.0.0.1:${options.cdpPort}`);
    proxy = await startCdpProxyImpl({
      bindIp: options.bindIp,
      proxyPort: options.proxyPort,
      cdpPort: options.cdpPort,
      allowedPeerIp,
    });
    console.log(`SOREN91_CDP_HOST_PROXY_READY=${options.bindIp}:${options.proxyPort}`);

    // Wait only a short, independent window for the OCI driver. A missing
    // driver now fails fast instead of holding the broadcast readiness path.
    // The full session deadline below is the upper bound once the driver has
    // been observed: it must never be collapsed into the driver wait.
    const sessionDeadline = computeSessionDeadline(startedAt, options.sessionSec);
    const waitStartedAt = Date.now();
    const driverDeadline = computeDriverDeadline(
      startedAt, waitStartedAt, options.sessionSec, options.driverWaitSec,
    );
    console.log('SOREN91_CDP_HOST_DRIVER_WAITING=1');
    let game = null;
    while (Date.now() < driverDeadline) {
      if (chrome.exitCode != null) throw new Error(`chrome exited while waiting (code=${chrome.exitCode})`);
      let targets = [];
      try { targets = await fetchJsonListImpl(options.cdpPort); } catch (e) {
        console.error(`[cdp-host] /json/list poll failed: ${e?.message || e}`);
      }
      const pageCount = targets.filter((t) => t?.type === 'page').length;
      console.error(`[cdp-host] page_count=${pageCount}`);
      game = findGameTarget(targets);
      if (game) break;
      await sleep(options.pollMs);
    }
    if (!game) {
      throw new Error('cdp-host driver did not reach the reviewed game origin before driver wait deadline');
    }
    console.log('SOREN91_CDP_HOST_GAME_FOUND=1');

    // Local calibration via CDP (best-effort only): try to size the real
    // window so content == width x height, then read the exact title. The
    // real content size is whatever Chrome/the driver produces (observed
    // 1280x720 when the 960x540 calibration does not stick) and is NEVER a
    // failure condition: the crop below is computed from measured geometry
    // and scaled/padded to the fixed 960x540 output.
    browser = await connectOverCDP(`http://127.0.0.1:${options.cdpPort}`);
    const context = browser.contexts()[0];
    if (!context) throw new Error('remote chrome has no browser context');
    const page = context.pages().find((p) => isExactGameTargetUrl(p.url() || ''));
    if (!page) throw new Error('remote chrome has no exact play.unityroom.com page');
    const cdp = await context.newCDPSession(page);
    // The OCI bot (Playwright) applies a device-metrics override to the game
    // page so window.innerWidth/Height report the bot's viewport (1280x720)
    // instead of the real window content; that makes outer-inner negative and
    // breaks the crop. Clear it so the measured geometry is the real one.
    try { await cdp.send('Emulation.clearDeviceMetricsOverride'); } catch {}
    await sleep(150);
    const { windowId } = await cdp.send('Browser.getWindowForTarget');
    let bounds = null;
    let inner = null;
    // Size the window from the fixed chrome offsets. outer-inner is unusable
    // here because the bot's device-metrics override makes innerWidth/Height
    // report the bot viewport (1280x720) regardless of the real window.
    try {
      await cdp.send('Browser.setWindowBounds', {
        windowId,
        bounds: {
          left: placement.left, top: placement.top,
          width: options.contentWidth + options.chromeLeft,
          height: options.contentHeight + options.chromeTop,
        },
      });
      await sleep(300);
      bounds = await cdp.send('Browser.getWindowBounds', { windowId });
      inner = await page.evaluate(() => ({ iw: window.innerWidth, ih: window.innerHeight }));
    } catch (error) {
      console.error(`[cdp-host] calibration failed (best-effort, continuing): ${error?.message || error}`);
      try {
        bounds = await cdp.send('Browser.getWindowBounds', { windowId });
        inner = await page.evaluate(() => ({ iw: window.innerWidth, ih: window.innerHeight }));
      } catch {}
    }
    console.error(`[cdp-host] content after calibration (best-effort): ${JSON.stringify(inner)} (content target ${options.contentWidth}x${options.contentHeight}, chromeTop=${options.chromeTop})`);
    const windowTitle = await waitForPageTitle(page);
    if (!windowTitle) throw new Error('page title is empty; cannot build a fail-closed window match');
    console.log(`SOREN91_CDP_HOST_WINDOW_TITLE=${JSON.stringify(windowTitle)}`);
    // Fail-closed offscreen proof (measured rect vs physical displays).
    const windowRect = {
      x: bounds.bounds.left, y: bounds.bounds.top,
      width: bounds.bounds.width, height: bounds.bounds.height,
    };
    const listResult = spawnSyncImpl(options.virtualDisplayBin, ['--list'], { encoding: 'utf8', timeout: 20_000 });
    if (listResult.error) throw listResult.error;
    const line = String(listResult.stderr || '').trim().split('\n').pop()
      || String(listResult.stdout || '').trim().split('\n').pop();
    const listed = parseVDisplayList(line);
    const { overlap, area, displayIds } = computePhysicalOverlap(windowRect, listed, held.status.displayID);
    if (overlap) {
      throw new Error(`offscreen violation: ${JSON.stringify(windowRect)} intersects ${JSON.stringify(displayIds)} by ${area}px`);
    }
    console.log(`SOREN91_CDP_HOST_OFFSCREEN_OK=${JSON.stringify(windowRect)}`);
    // Mission Control / Space switches can move the otherwise-offscreen window
    // after calibration. Remember the calibrated geometry and arm a privacy
    // fail-closed exit so the runtime watchdog below can restore or stop.
    const calibratedRect = { ...windowRect };
    const calibratedBounds = {
      left: placement.left, top: placement.top,
      width: options.contentWidth + options.chromeLeft,
      height: options.contentHeight + options.chromeTop,
    };
    const failClosed = (reason) => {
      console.error(`[cdp-host] FAIL-CLOSED ${reason}`);
      cleanup();
      process.exit(2);
    };
    // Game-canvas crop (Issue #303 feedback): streaming the full page with
    // margins at 1280x720 made the game tiny. Crop ONLY the Unity canvas
    // and scale/pad it to the fixed 960x540 output. The crop is computed
    // from MEASURED geometry at whatever content size Chrome really uses —
    // content == 960x540 is never required. Fail-closed only when no canvas
    // appears, its rect is invalid, or it lies outside the measured content.
    // Each sample re-reads the outer bounds next to the canvas rect and is
    // discarded when the two disagree (resize mid-sample); the crop is
    // fixed only after the geometry sits still for ~1s, so a Unity-load
    // resize cannot silently misframe the stream.
    const sampleGeometry = async () => {
      let geom = null;
      try {
        geom = await page.evaluate(() => {
          const el = document.querySelector('#unity-canvas') || document.querySelector('canvas');
          if (!el) return null;
          const r = el.getBoundingClientRect();
          return {
            x: r.x, y: r.y, width: r.width, height: r.height,
            iw: window.innerWidth, ih: window.innerHeight,
            dpr: window.devicePixelRatio || 1,
          };
        });
      } catch { return null; }
      if (!geom || !(geom.width > 0 && geom.height > 0)) return null;
      let frame;
      let freshInner;
      try {
        frame = await cdp.send('Browser.getWindowBounds', { windowId });
        freshInner = await page.evaluate(() => ({ iw: window.innerWidth, ih: window.innerHeight }));
      } catch { return null; }
      // Canvas measured against a different content size than the frame we
      // would crop from: the window moved mid-sample — discard, keep waiting.
      if (Math.abs(geom.iw - freshInner.iw) > 2 || Math.abs(geom.ih - freshInner.ih) > 2) return null;
      return {
        canvas: geom,
        outerWidth: frame.bounds.width,
        outerHeight: frame.bounds.height,
        // Fixed chrome offsets: outer-inner is unreliable under the bot's
        // device-metrics override (it can go negative).
        chromeLeft: options.chromeLeft,
        chromeTop: options.chromeTop,
      };
    };
    const stable = await waitForStableCanvasGeometryImpl(sampleGeometry);
    const canvasGeom = stable.canvas;
    const captureInfo = {
      bundleId: 'com.google.Chrome',
      windowTitle,
      outerWidth: stable.outerWidth,
      outerHeight: stable.outerHeight,
      chromeTop: stable.chromeTop,
      chromeLeft: stable.chromeLeft,
      contentWidth: canvasGeom.iw,
      contentHeight: canvasGeom.ih,
    };
    const canvasCrop = resolveCanvasCropFrame({
      outerWidth: captureInfo.outerWidth,
      outerHeight: captureInfo.outerHeight,
      chromeLeft: captureInfo.chromeLeft,
      chromeTop: captureInfo.chromeTop,
      canvas: canvasGeom,
    });
    console.log(`SOREN91_CDP_HOST_CANVAS_CROP=${JSON.stringify(canvasCrop)}`);
    console.error(`[cdp-host] measured content: ${canvasGeom.iw}x${canvasGeom.ih} dpr=${canvasGeom.dpr} (output ${options.width}x${options.height})`);
    // Pre-warm Chrome audio so the tap poll finds a tappable process.
    try {
      await page.evaluate(() => {
        try {
          const Ctx = window.AudioContext || window.webkitAudioContext;
          if (!Ctx) return;
          const ctx = new Ctx();
          const osc = ctx.createOscillator();
          const gain = ctx.createGain();
          gain.gain.value = 0;
          osc.connect(gain); gain.connect(ctx.destination);
          osc.start();
          try { osc.stop(ctx.currentTime + 0.5); } catch {}
        } catch {}
      });
    } catch {}

    const captureArgs = buildCaptureArgs({ captureHelperBin: options.captureHelperBin }, captureInfo);
    const started = await startCaptureHelperImpl(options.captureHelperBin, captureArgs, 30_000);
    capture = started.child;
    console.log(`SOREN91_CDP_HOST_CAPTURE_READY=${JSON.stringify(started.status)}`);

    if (options.audioTap) {
      // Retry until the AudioService process exists (see helper above).
      const tapStarted = await startAudioTapWithRetryImpl({
        audioTapBin: options.audioTapBin,
        rootPid: chrome.pid,
        budgetMs: options.audioTapWaitSec * 1000,
      });
      audiotap = tapStarted.child;
      console.log(`SOREN91_CDP_HOST_AUDIO_TAP_READY=${JSON.stringify(tapStarted.status)}`);
    }

    const ffmpegOpts = {
      width: options.width, height: options.height, videoMbps: options.videoMbps,
      audioTap: options.audioTap, audioDevice: '', srtUrl: options.srtUrl,
      // Wire the configured gain through to the ffmpeg audio chain (the
      // option was parsed/validated but not plumbed here, so it never applied).
      audioGain: options.audioGain,
      audioFilter: options.audioFilter,
    };
    const ffmpegStdio = buildFfmpegStdio(options.audioTap);
    ffmpegStdio[2] = 'pipe';
    ffmpeg = spawnImpl(options.ffmpegBin, buildCanvasFfmpegArgs(ffmpegOpts, captureInfo, canvasCrop), { stdio: ffmpegStdio });
    // Bounded ffmpeg stderr tail: the session-end classifier needs the
    // receiver-close signature; the live stream still goes to process.stderr.
    const ffmpegStderr = createStderrTail();
    ffmpeg.stderr?.on('data', (chunk) => {
      try { process.stderr.write(chunk); } catch {}
      ffmpegStderr.push(chunk);
    });
    // Pipe guards (Issue #303): when the OCI listener goes away, ffmpeg
    // exits and in-flight frame/PCM writes fail with EPIPE. Without guards
    // the unhandled 'error' event crashes this host (observed 2026-09-13:
    // listener pkill -> ffmpeg SRT I/O error -> EPIPE throw -> orphaned
    // Chrome/proxy/capture/tap/holder). Guarded errors are benign; the
    // session race below decides whether the end was a normal consumer close
    // or a failure to fail closed on.
    const pipeTracker = attachPipeGuards({ capture, audiotap, ffmpeg });
    // Latest observed ffmpeg close state for the session-end classifier.
    // 'close' (not 'exit') fires after the stderr pipe is flushed, so the
    // marker tail is complete when it is classified (Issue #486).
    let ffmpegExit = null;
    ffmpeg.on('close', (code, signal) => {
      ffmpegExit = { code, signal };
      console.error(`[cdp-host] ffmpeg closed code=${code} signal=${signal}`);
    });
    capture.stdout.pipe(ffmpeg.stdin);
    if (audiotap) {
      audiotap.stdout.pipe(ffmpeg.stdio[3]);
      try { audiotap.stdout.resume?.(); } catch {}
    }
    console.log(`SOREN91_CDP_HOST_STREAMING=${options.srtUrl.replace(/\/\/.*@/, '//***@')}`);
    fs.writeFileSync(options.resultPath, JSON.stringify({
      ok: true, proxy: `${options.bindIp}:${options.proxyPort}`,
      windowTitle, capture: captureInfo, canvasCrop, srt: 'caller-started',
    }, null, 2));
    // Runtime offscreen watchdog (Mission Control / Space-switch hardening):
    // poll the live window bounds + content size every OFFSCREEN_WATCH_MS,
    // re-assert the calibrated offscreen position when the window drifts, and
    // fail closed (stop streaming) if it lands on a physical display or the
    // content size changes (the fixed crop would then misframe the stream).
    // Every observation/re-assert failure path is fail-closed (Issue #319):
    // runGeometryWatchTick owns the bounded-retry budgets and reaches
    // failClosed() instead of logging best-effort and streaming on blind.
    let watchBusy = false;
    const watchState = { reasserts: 0, observeFailures: 0 };
    geometryWatch = setInterval(async () => {
      if (watchBusy) return;
      watchBusy = true;
      try {
        await runGeometryWatchTick({
          getWindowBounds: async () => {
            const live = await cdp.send('Browser.getWindowBounds', { windowId });
            return {
              x: live.bounds.left, y: live.bounds.top,
              width: live.bounds.width, height: live.bounds.height,
            };
          },
          getContentGeometry: () => page.evaluate(() => ({ iw: window.innerWidth, ih: window.innerHeight })),
          listDisplays: () => {
            const listResult = spawnSyncImpl(options.virtualDisplayBin, ['--list'], { encoding: 'utf8', timeout: 20_000 });
            if (listResult.error) throw listResult.error;
            const listLine = String(listResult.stderr || '').trim().split('\n').pop()
              || String(listResult.stdout || '').trim().split('\n').pop();
            return parseVDisplayList(listLine);
          },
          setWindowBounds: () => cdp.send('Browser.setWindowBounds', { windowId, bounds: calibratedBounds }),
          calibratedRect,
          calibratedContent: { iw: captureInfo.contentWidth, ih: captureInfo.contentHeight },
          virtualDisplayId: held.status.displayID,
          state: watchState,
          failClosed,
          log: (message) => console.error(message),
        });
      } catch (error) {
        // Defensive: runGeometryWatchTick converts every expected failure
        // into failClosed/log above. Anything escaping here is a bug, and a
        // possibly-moved window must never keep streaming because of it.
        failClosed(`geometry watchdog unexpected error (fail-closed): ${error?.message || error}`);
      } finally {
        watchBusy = false;
      }
    }, OFFSCREEN_WATCH_MS);
    geometryWatch.unref?.();
    // Session end is a race between the deadline, ffmpeg's close, and the
    // capture helper's exit (Issue #486). A capture-side failure (e.g. the
    // ScreenCaptureKit window disappearing with SCStreamErrorDomain -3815)
    // must fail the session closed instead of leaving the broadcast stream
    // frozen on the last frame until the session deadline: ending the session
    // lets the corner restore the previous game instead of lingering.
    // Classification reuses the reviewed legacy-session contract
    // (resolveSessionEnd): only an explicit receiver-close signature in
    // ffmpeg stderr counts as a normal consumer close; an unexplained or
    // unobserved exit fails closed.
    const deadline = createSessionDeadlineImpl(Math.max(0, sessionDeadline - Date.now()));
    const outcome = await Promise.race([
      deadline.promise,
      childExitOutcome(ffmpeg, 'ffmpeg-exit', 'close'),
      childExitOutcome(capture, 'capture-exit'),
    ]);
    try {
      const verdict = await resolveSessionEnd({
        kind: outcome.kind,
        value: outcome.value,
        getStderr: () => ffmpegStderr.text(),
        getSinkClosed: () => pipeTracker.sinkClosed,
        getFfmpegExit: () => ffmpegExit,
        ffmpegWaitMs: FFMPEG_EXIT_WAIT_MS,
      });
      if (verdict === 'deadline' || verdict === 'consumer-closed') {
        console.log(`SOREN91_CDP_HOST_END=${verdict}`);
        return { ok: true };
      }
      throw new Error(
        `session ended without a consumer close (fail-closed): ${outcome.kind}=${JSON.stringify(outcome.value)}`
        + (ffmpegExit && outcome.kind !== 'ffmpeg-exit' ? ` ffmpeg-exit=${JSON.stringify(ffmpegExit)}` : ''),
      );
    } finally {
      // Never leave the deadline timer pending: it would hold the event loop
      // open for the rest of the session after a fail-closed exit (the
      // Issue #303 hang class the legacy session fixed the same way).
      deadline.cancel();
    }
  } finally {
    if (geometryWatch) { clearInterval(geometryWatch); geometryWatch = null; }
    cleanup();
    process.removeListener('SIGINT', onSigint);
    process.removeListener('SIGTERM', onSigterm);
    if (audiotap) await stopAudioTap(audiotap).catch(() => {});
    if (vdisplay) await stopVirtualDisplay(vdisplay).catch(() => {});
    if (browser) await browser.close().catch(() => {});
    if (ffmpeg) await waitExit(ffmpeg, 5000);
    if (capture) await waitExit(capture, 5000);
    if (chrome) {
      await waitExit(chrome, 5000);
      if (chrome.exitCode == null) { try { chrome.kill('SIGKILL'); } catch {} }
    }
    if (proxy) await stopServer(proxy);
  }
}

if (process.argv[1] && fileURLToPath(import.meta.url) === path.resolve(process.argv[1])) {
  main().catch((error) => {
    console.error(error?.stack || error);
    process.exitCode = 1;
  });
}
