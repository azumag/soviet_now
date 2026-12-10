import test from 'node:test';
import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import {
  buildCanvasFfmpegArgs,
  buildCanvasVideoFilter,
  buildChromeArgs,
  canvasSamplesMatch,
  childExitOutcome,
  computeDriverDeadline,
  computeSessionDeadline,
  evaluateGeometryDrift,
  FFMPEG_EXIT_WAIT_MS,
  findGameTarget,
  isAllowedCdpPeer,
  isExactGameTargetUrl,
  main,
  normalizeRemoteAddress,
  OFFSCREEN_WATCH_MAX_OBSERVE_FAILURES,
  OFFSCREEN_WATCH_MAX_REASSERTS,
  parseCanvasGeometry,
  PROFILE_DIR_PREFIX,
  reapStaleProfileDirs,
  resolveCanvasCropFrame,
  runGeometryWatchTick,
  signalExitCode,
  STALE_PROFILE_DIR_MS,
  startAudioTapWithRetry,
  validateOptions,
  waitForPageTitle,
  waitForStableCanvasGeometry,
} from '../tools/soren91_macos_cdp_host.mjs';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');

function validOptions(overrides = {}) {
  return {
    execute: true,
    cdpPort: 9322,
    proxyPort: 19093,
    bindIp: '100.70.0.2',
    width: 960,
    height: 540,
    videoMbps: 2,
    srtUrl: 'srt://100.70.0.3:9000?mode=caller',
    audioTap: true,
    ...overrides,
  };
}

test('game target matching accepts unityroom game origins only', () => {
  assert.equal(isExactGameTargetUrl('https://play.unityroom.com/games/foo'), true);
  assert.equal(isExactGameTargetUrl('https://74337.play.unityroom.com/games/foo?abc=1'), true);
  assert.equal(isExactGameTargetUrl('https://a.b.play.unityroom.com/'), true);
  assert.equal(isExactGameTargetUrl('http://play.unityroom.com/games/foo'), false);
  assert.equal(isExactGameTargetUrl('http://74337.play.unityroom.com/games/foo'), false);
  assert.equal(isExactGameTargetUrl('https://play.unityroom.com.evil.example/games/foo'), false);
  assert.equal(isExactGameTargetUrl('https://play.unityroom.com.evil.com/'), false);
  assert.equal(isExactGameTargetUrl('https://notplay.unityroom.com/'), false);
  assert.equal(isExactGameTargetUrl('https://evilplay.unityroom.com/'), false);
  assert.equal(isExactGameTargetUrl('https://evil.example/?next=play.unityroom.com'), false);
  assert.equal(isExactGameTargetUrl('not-a-url play.unityroom.com'), false);

  const good = { type: 'page', url: 'https://74337.play.unityroom.com/games/foo' };
  const targets = [
    { type: 'page', url: 'https://play.unityroom.com.evil.example/' },
    { type: 'page', url: 'https://notplay.unityroom.com/' },
    { type: 'page', url: 'https://evil.example/?q=play.unityroom.com' },
    good,
  ];
  assert.equal(findGameTarget(targets), good);
});

test('CDP peer matching accepts only the reviewed OCI Tailscale IPv4', () => {
  assert.equal(normalizeRemoteAddress('::ffff:100.70.0.3'), '100.70.0.3');
  assert.equal(isAllowedCdpPeer('100.70.0.3', '100.70.0.3'), true);
  assert.equal(isAllowedCdpPeer('::ffff:100.70.0.3', '100.70.0.3'), true);
  assert.equal(isAllowedCdpPeer('100.70.0.4', '100.70.0.3'), false);
  assert.equal(isAllowedCdpPeer('127.0.0.1', '100.70.0.3'), false);
  assert.equal(isAllowedCdpPeer('100.70.0.3', '192.168.1.5'), false);
});

test('SRT validation rejects credentials and preserves caller/Tailscale contract', () => {
  assert.doesNotThrow(() => validateOptions(validOptions(), 'darwin'));
  assert.throws(
    () => validateOptions(validOptions({ srtUrl: 'srt://user:secret@100.70.0.3:9000?mode=caller' }), 'darwin'),
    /userinfo credentials/,
  );
  assert.throws(
    () => validateOptions(validOptions({ srtUrl: 'srt://100.70.0.3:9000?mode=caller&passphrase=secret' }), 'darwin'),
    /passphrase credentials/,
  );
  assert.throws(
    () => validateOptions(validOptions({ srtUrl: 'srt://100.70.0.3:9000?mode=caller&%70assphrase=secret' }), 'darwin'),
    /passphrase credentials/,
  );
  assert.throws(
    () => validateOptions(validOptions({ srtUrl: 'srt://100.70.0.3:9000?mode=listener' }), 'darwin'),
    /mode=caller/,
  );
  assert.throws(
    () => validateOptions(validOptions({ srtUrl: 'srt://203.0.113.10:9000?mode=caller' }), 'darwin'),
    /Tailscale IPv4/,
  );
});

test('cdp-host driver wait has an independent bounded deadline', () => {
  const validated = validateOptions(validOptions({ driverWaitSec: 45 }), 'darwin');
  assert.equal(validated.driverWaitSec, 45);
  assert.throws(() => validateOptions(validOptions({ driverWaitSec: 4 }), 'darwin'), /5..120/);
  assert.throws(() => validateOptions(validOptions({ driverWaitSec: 121 }), 'darwin'), /5..120/);
  assert.throws(() => validateOptions(validOptions({ driverWaitSec: 10.5 }), 'darwin'), /5..120/);
  const startedAt = 100_000;
  const waitStartedAt = 130_000;
  assert.equal(computeDriverDeadline(startedAt, waitStartedAt, 1500, 45), 175_000);
  assert.equal(computeDriverDeadline(startedAt, waitStartedAt, 60, 45), 160_000);
});

test('cdp-host session deadline stays the full session, not the driver wait', () => {
  const startedAt = 100_000;
  const waitStartedAt = 130_000;
  // 1500s session: the 45s driver window bounds only the wait for the driver;
  // once the driver is present the host must still stream for the session.
  assert.equal(computeSessionDeadline(startedAt, 1500), 1_600_000);
  assert.equal(computeSessionDeadline(startedAt, 60), 160_000);
  // driverWaitSec never shortens (or lengthens) the session deadline.
  assert.ok(computeDriverDeadline(startedAt, waitStartedAt, 1500, 45)
    < computeSessionDeadline(startedAt, 1500));
  assert.equal(computeDriverDeadline(startedAt, 100_000, 10, 120), 110_000);
  assert.equal(computeSessionDeadline(startedAt, 10), 110_000);
});

test('Chrome is physically muted whenever audio tap is disabled', () => {
  const placement = { left: 100, top: 200 };
  const muted = buildChromeArgs(validOptions({ audioTap: false }), placement, '/tmp/profile');
  const tapped = buildChromeArgs(validOptions({ audioTap: true }), placement, '/tmp/profile');
  assert.equal(muted.includes('--mute-audio'), true);
  assert.equal(tapped.includes('--mute-audio'), false);
  assert.equal(muted.includes('--remote-allow-origins=*'), true);
});

test('signal shutdown uses conventional exit codes', () => {
  assert.equal(signalExitCode('SIGTERM'), 143);
  assert.equal(signalExitCode('SIGINT'), 130);
  assert.equal(signalExitCode('other'), 143);
});

test('an already-exited capture/ffmpeg child is never missed by the session race', async () => {
  // A child that died before the race was armed must resolve immediately:
  // otherwise a dead capture helper would leave the host waiting for the
  // session deadline with the broadcast stream frozen (Issue #486).
  assert.deepEqual(
    await childExitOutcome({ exitCode: 0, signalCode: null }, 'capture-exit'),
    { kind: 'capture-exit', value: { code: 0, signal: null } },
  );
  assert.deepEqual(
    await childExitOutcome({ exitCode: null, signalCode: 'SIGKILL' }, 'capture-exit'),
    { kind: 'capture-exit', value: { code: null, signal: 'SIGKILL' } },
  );
});

test('session racers resolve on the requested event (ffmpeg waits for close)', async () => {
  const child = new EventEmitter();
  child.exitCode = null;
  child.signalCode = null;
  const pending = childExitOutcome(child, 'ffmpeg-exit', 'close');
  // 'exit' fires before the stderr pipe is flushed; the racer must not
  // settle on it (the tail must be complete when classification runs).
  child.emit('exit', 1, null);
  let settled = false;
  pending.then(() => { settled = true; });
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(settled, false);
  child.emit('close', 1, null);
  assert.deepEqual(await pending, { kind: 'ffmpeg-exit', value: { code: 1, signal: null } });
});

test('cdp-host fails the session closed when the capture pipeline dies (Issue #486)', () => {
  const source = fs.readFileSync(path.join(root, 'tools/soren91_macos_cdp_host.mjs'), 'utf8');
  // The session end must be classified by the reviewed legacy-session
  // contract (only an explicit receiver-close signature is a normal end).
  assert.match(source, /resolveSessionEnd\(/);
  assert.match(source, /childExitOutcome\(ffmpeg, 'ffmpeg-exit', 'close'\)/);
  assert.match(source, /childExitOutcome\(capture, 'capture-exit'\)/);
  assert.match(source, /SOREN91_CDP_HOST_END=\$\{verdict\}/);
  assert.match(source, /getFfmpegExit: \(\) => ffmpegExit/);
  // The pre-#486 behavior (log the exit, then keep the host up until the
  // deadline) must not come back: a dead pipeline has to end the session.
  assert.doesNotMatch(source, /host continues until deadline\/SIGTERM/);
  assert.doesNotMatch(source, /await sleep\(Math\.max\(0, sessionDeadline - Date\.now\(\)\)\)/);
  assert.ok(FFMPEG_EXIT_WAIT_MS > 0);
});

test('cdp-host output is fixed at 960x540 (full-page 1280x720 is rejected)', () => {
  assert.doesNotThrow(() => validateOptions(validOptions(), 'darwin'));
  assert.throws(
    () => validateOptions(validOptions({ width: 1280, height: 720 }), 'darwin'),
    /960x540/,
  );
  assert.throws(
    () => validateOptions(validOptions({ width: 640, height: 360 }), 'darwin'),
    /960x540/,
  );
});

test('canvas geometry is validated fail-closed', () => {
  const good = { x: 80, y: 60, width: 800, height: 450, iw: 960, ih: 540, dpr: 1 };
  assert.deepEqual(parseCanvasGeometry(good), good);
  assert.throws(() => parseCanvasGeometry(null), /fail-closed/);
  assert.throws(() => parseCanvasGeometry({ ...good, width: 0 }), /fail-closed/);
  assert.throws(() => parseCanvasGeometry({ ...good, width: 32, height: 32 }), /too small/);
  assert.throws(() => parseCanvasGeometry({ ...good, dpr: 0 }), /devicePixelRatio/);
  assert.throws(() => parseCanvasGeometry({ ...good, dpr: 8 }), /devicePixelRatio/);
  // Canvas larger than the measured viewport (zoomed/unexpected layout).
  assert.throws(() => parseCanvasGeometry({ ...good, width: 2000, height: 450 }), /outside content/);
  assert.throws(() => parseCanvasGeometry({ ...good, x: -50 }), /outside content/);
});

test('canvas crop adds the chrome offset and stays even-sized inside the capture output frame', () => {
  // Content 960x540, chrome band 87px top: canvas at content (80,60) 800x450.
  const base = {
    outerWidth: 960, outerHeight: 627, chromeLeft: 0, chromeTop: 87,
    canvas: { x: 80, y: 60, width: 800, height: 450, iw: 960, ih: 540, dpr: 1 },
  };
  const crop = resolveCanvasCropFrame(base);
  assert.deepEqual(crop, { x: 80, y: 146, w: 800, h: 450 });
  // Odd canvas origin/size rounds down to even (yuv420p-safe).
  const odd = resolveCanvasCropFrame({
    outerWidth: 960, outerHeight: 627, chromeLeft: 0, chromeTop: 87,
    canvas: { x: 81, y: 61, width: 801, height: 451, iw: 960, ih: 540, dpr: 1 },
  });
  assert.equal(odd.x % 2, 0);
  assert.equal(odd.y % 2, 0);
  assert.equal(odd.w % 2, 0);
  assert.equal(odd.h % 2, 0);
  // ScreenCaptureKit scales the desktop-independent window into the explicitly
  // requested outerWidth x outerHeight raw frame. DPR therefore changes the
  // backing scale but must NOT double-scale CSS/DIP crop coordinates.
  const retina2 = resolveCanvasCropFrame({
    ...base,
    canvas: { ...base.canvas, dpr: 2 },
  });
  const retina15 = resolveCanvasCropFrame({
    ...base,
    canvas: { ...base.canvas, dpr: 1.5 },
  });
  assert.deepEqual(retina2, crop);
  assert.deepEqual(retina15, crop);
  // Fail-closed: genuinely out-of-frame geometry, no canvas, no dims.
  assert.throws(() => resolveCanvasCropFrame({
    outerWidth: 960, outerHeight: 627, chromeLeft: 0, chromeTop: 87,
    canvas: { x: 900, y: 60, width: 100, height: 450, iw: 1000, ih: 540, dpr: 2 },
  }), /outside capture frame/);
  assert.throws(() => resolveCanvasCropFrame({
    outerWidth: 960, outerHeight: 627, chromeLeft: 0, chromeTop: 87, canvas: null,
  }), /fail-closed/);
  assert.throws(() => resolveCanvasCropFrame({
    outerHeight: 627, chromeLeft: 0, chromeTop: 87,
    canvas: { x: 80, y: 60, width: 800, height: 450, iw: 960, ih: 540, dpr: 1 },
  }), /outerWidth/);
});

test('canvas video filter crops then scales/pads to exactly 960x540', () => {
  const filter = buildCanvasVideoFilter({ x: 80, y: 146, w: 800, h: 450 });
  assert.ok(filter.startsWith('crop=800:450:80:146'), filter);
  assert.ok(filter.includes('scale=960:540:force_original_aspect_ratio=decrease'), filter);
  assert.ok(filter.includes('pad=960:540:(ow-iw)/2:(oh-ih)/2'), filter);
  assert.ok(filter.endsWith('setsar=1'), filter);
  assert.throws(() => buildCanvasVideoFilter({ x: 80, y: 146, w: 800, h: 450 }, { outWidth: 1280, outHeight: 720 }), /960x540/);
});

test('canvas ffmpeg args carry the 960x540 crop/scale filter on the window-sized input', () => {
  const capture = {
    bundleId: 'com.google.Chrome', windowTitle: 'game',
    outerWidth: 960, outerHeight: 627, chromeTop: 87, chromeLeft: 0,
  };
  const crop = { x: 80, y: 146, w: 800, h: 450 };
  const args = buildCanvasFfmpegArgs({ ...validOptions(), audioTap: false }, capture, crop).join(' ');
  assert.ok(args.includes('-video_size 960x627'), args);
  assert.ok(args.includes('-vf crop=800:450:80:146,scale=960:540:'), args);
  assert.ok(args.includes('h264_videotoolbox'), args);
  assert.ok(args.includes(' -an '), args);
  const tapped = buildCanvasFfmpegArgs(validOptions(), capture, crop).join(' ');
  assert.ok(tapped.includes('-map 0:v -map 1:a'), tapped);
  assert.throws(() => buildCanvasFfmpegArgs({ ...validOptions(), audioTap: false }, null, crop), /outerWidth/);
  assert.throws(() => buildCanvasFfmpegArgs({ ...validOptions(), audioTap: false }, capture, null), /crop/);
});

test('measured 1280x720 content crops from live geometry to a 960x540 output', () => {
  // Regression for the Phase 3 timed FAIL: real window content is 1280x720
  // (calibration does not stick) and must NOT fail the run. The crop is
  // computed from measured geometry; the fixed output stays 960x540.
  const canvas = { x: 0, y: 0, width: 1280, height: 720, iw: 1280, ih: 720, dpr: 1 };
  assert.deepEqual(parseCanvasGeometry(canvas), canvas);
  const crop = resolveCanvasCropFrame({
    outerWidth: 1280, outerHeight: 807, chromeLeft: 0, chromeTop: 87,
    canvas,
  });
  assert.deepEqual(crop, { x: 0, y: 86, w: 1280, h: 720 });
  const filter = buildCanvasVideoFilter(crop);
  assert.ok(filter.startsWith('crop=1280:720:0:86'), filter);
  assert.ok(filter.includes('scale=960:540:force_original_aspect_ratio=decrease'), filter);
  assert.ok(filter.includes('pad=960:540:'), filter);
  // A letterboxed canvas inside 1280x720 content works the same way.
  const boxed = resolveCanvasCropFrame({
    outerWidth: 1280, outerHeight: 807, chromeLeft: 0, chromeTop: 87,
    canvas: { x: 160, y: 90, width: 960, height: 540, iw: 1280, ih: 720, dpr: 1 },
  });
  assert.deepEqual(boxed, { x: 160, y: 176, w: 960, h: 540 });
});

test('canvas sample matching ignores subpixel jitter but not dpr flips', () => {
  const base = { x: 80, y: 60, width: 800, height: 450, iw: 960, ih: 540, dpr: 1 };
  assert.equal(canvasSamplesMatch(base, { ...base }), true);
  assert.equal(canvasSamplesMatch(base, { ...base, x: 80.5 }), true);
  assert.equal(canvasSamplesMatch(base, { ...base, width: 802 }), false);
  assert.equal(canvasSamplesMatch(base, { ...base, dpr: 2 }), false);
  assert.equal(canvasSamplesMatch(base, null), false);
  assert.equal(canvasSamplesMatch(null, base), false);
});

test('stable geometry wait returns once the rect sits still', async () => {
  const rect = { x: 0, y: 0, width: 1280, height: 720, iw: 1280, ih: 720, dpr: 1 };
  let calls = 0;
  const sample = async () => {
    calls += 1;
    // Unity-load resize: first samples move, then the rect sits still.
    if (calls < 3) return { canvas: { ...rect, width: 640 + calls * 100 }, outerWidth: 1280, outerHeight: 807, chromeLeft: 0, chromeTop: 87 };
    return { canvas: { ...rect }, outerWidth: 1280, outerHeight: 807, chromeLeft: 0, chromeTop: 87 };
  };
  const stable = await waitForStableCanvasGeometry(sample, { pollMs: 5, stableMs: 20, timeoutMs: 2000 });
  assert.deepEqual(stable.canvas, rect);
  assert.equal(calls >= 3, true);
});

test('stable geometry wait fails closed when no canvas ever appears', async () => {
  await assert.rejects(
    () => waitForStableCanvasGeometry(async () => null, { pollMs: 5, stableMs: 10, timeoutMs: 30 }),
    /game canvas not found \(fail-closed/,
  );
});

test('stable geometry wait fails closed when the rect never settles', async () => {
  let n = 0;
  await assert.rejects(
    () => waitForStableCanvasGeometry(
      async () => ({ canvas: { x: n += 10, y: 0, width: 800, height: 450, iw: 960, ih: 540, dpr: 1 } }),
      { pollMs: 5, stableMs: 60, timeoutMs: 50 },
    ),
    /never stabilized \(fail-closed/,
  );
});

test('stable-but-invalid rect still fails closed at crop time', async () => {
  // A rect permanently outside the measured content stabilizes, then
  // parse/resolve rejects it — never silently streamed.
  const bad = { canvas: { x: -50, y: 0, width: 800, height: 450, iw: 960, ih: 540, dpr: 1 } };
  const stable = await waitForStableCanvasGeometry(async () => bad, { pollMs: 5, stableMs: 10, timeoutMs: 1000 });
  assert.throws(() => resolveCanvasCropFrame({
    outerWidth: 960, outerHeight: 627, chromeLeft: 0, chromeTop: 87, canvas: stable.canvas,
  }), /fail-closed/);
});

// Issue #303: the AudioService process may not exist yet at first attempt.
// The tap must retry (re-resolving PIDs) instead of aborting the stream.
const TAP_PS = [
  '  100  1 /Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  '  101 100 /Applications/Google Chrome.app/Contents/Frameworks/Google Chrome Helper',
].join('\n');

test('audio tap attach retries until an audio process appears', async () => {
  let attempts = 0;
  let nowMs = 0;
  const result = await startAudioTapWithRetry({
    audioTapBin: 'helper',
    rootPid: 100,
    budgetMs: 10_000,
    psImpl: () => ({ stdout: TAP_PS }),
    startTapImpl: async () => {
      attempts += 1;
      if (attempts < 3) {
        throw new Error('no given PID has an audio process object (fail-closed): missing=[]');
      }
      return { child: { pid: 999 }, status: { ok: true } };
    },
    sleepImpl: async (ms) => { nowMs += ms; },
    now: () => nowMs,
  });
  assert.equal(result.status.ok, true);
  assert.equal(attempts, 3);
});

test('audio tap attach fails closed after the retry budget', async () => {
  let nowMs = 0;
  await assert.rejects(
    () => startAudioTapWithRetry({
      audioTapBin: 'helper',
      rootPid: 100,
      budgetMs: 3000,
      psImpl: () => ({ stdout: TAP_PS }),
      startTapImpl: async () => { throw new Error('no given PID has an audio process object'); },
      sleepImpl: async (ms) => { nowMs += ms; },
      now: () => nowMs,
    }),
    /audio tap attach failed after 3000ms \(fail-closed\)/,
  );
});

test('audio tap attach does not retry non-audio helper errors', async () => {
  let attempts = 0;
  await assert.rejects(
    () => startAudioTapWithRetry({
      audioTapBin: 'helper',
      rootPid: 100,
      budgetMs: 10_000,
      psImpl: () => ({ stdout: TAP_PS }),
      startTapImpl: async () => { attempts += 1; throw new Error('helper crashed'); },
      sleepImpl: async () => {},
      now: () => 0,
    }),
    /helper crashed/,
  );
  assert.equal(attempts, 1);
});

// --- Runtime offscreen watchdog (Mission Control / Space-switch hardening) ---

const WATCH_DISPLAYS = [
  { id: 1, bounds: { x: -2000, y: 0, width: 1280, height: 720 } }, // virtual (excluded)
  { id: 2, bounds: { x: 0, y: 0, width: 1920, height: 1080 } }, // physical
];
const WATCH_VIRTUAL_ID = 1;
const WATCH_CALIBRATED_RECT = { x: -2000, y: 0, width: 1280, height: 807 };
const WATCH_CONTENT = { iw: 1280, ih: 720 };

function drift(overrides = {}) {
  return evaluateGeometryDrift({
    windowRect: WATCH_CALIBRATED_RECT,
    displays: WATCH_DISPLAYS,
    virtualDisplayId: WATCH_VIRTUAL_ID,
    calibratedRect: WATCH_CALIBRATED_RECT,
    content: WATCH_CONTENT,
    calibratedContent: WATCH_CONTENT,
    ...overrides,
  });
}

test('geometry watchdog stays quiet while the window is offscreen and unchanged', () => {
  assert.deepEqual(drift(), { action: 'ok', reason: null });
});

test('geometry watchdog re-asserts when Mission Control moves the window onto a physical display', () => {
  const decision = drift({ windowRect: { x: 100, y: 100, width: 1280, height: 807 } });
  assert.deepEqual(decision, { action: 'reassert', reason: 'window-on-physical-display' });
});

test('geometry watchdog re-asserts when the offscreen window bounds drift', () => {
  const decision = drift({ windowRect: { x: -1800, y: 0, width: 1280, height: 807 } });
  assert.deepEqual(decision, { action: 'reassert', reason: 'window-bounds-drift' });
});

test('geometry watchdog fails closed when the content size changes (crop would misframe)', () => {
  assert.deepEqual(drift({ content: { iw: 1000, ih: 600 } }), {
    action: 'fail',
    reason: 'content-size-drift',
  });
});

test('geometry watchdog fails closed when a geometry input is missing', () => {
  assert.throws(() => drift({ content: null }), /fail-closed/);
});

test('geometry watchdog fails closed when the virtual display is absent from the list', () => {
  assert.throws(
    () => drift({ displays: [{ id: 2, bounds: { x: 0, y: 0, width: 1920, height: 1080 } }] }),
    /fail-closed/,
  );
});

// --- Runtime geometry watchdog failure paths are all fail-closed (Issue #319) ---

function watchTick(overrides = {}) {
  const failures = [];
  const logs = [];
  const state = { reasserts: 0, observeFailures: 0 };
  const tick = {
    getWindowBounds: async () => ({ ...WATCH_CALIBRATED_RECT }),
    getContentGeometry: async () => ({ ...WATCH_CONTENT }),
    listDisplays: () => WATCH_DISPLAYS.map((d) => ({ id: d.id, bounds: { ...d.bounds } })),
    setWindowBounds: async () => {},
    calibratedRect: { ...WATCH_CALIBRATED_RECT },
    calibratedContent: { ...WATCH_CONTENT },
    virtualDisplayId: WATCH_VIRTUAL_ID,
    state,
    failClosed: (reason) => { failures.push(reason); },
    log: (message) => { logs.push(message); },
    ...overrides,
  };
  return { tick, failures, logs, state };
}

test('geometry watchdog stops the stream when re-asserting the window fails (Issue #319)', async () => {
  // The window is confirmed on a physical display and the repair move
  // itself rejects: streaming on would risk an on-screen frame, so the
  // host must stop instead of logging best-effort and continuing.
  const { tick, failures } = watchTick({
    getWindowBounds: async () => ({ x: 100, y: 100, width: 1280, height: 807 }),
    setWindowBounds: async () => { throw new Error('Protocol error: Target closed'); },
  });
  assert.equal(await runGeometryWatchTick(tick), 'fail-closed');
  assert.equal(failures.length, 1);
  assert.match(failures[0], /re-assert failed \(fail-closed\)/);
});

test('geometry watchdog fails closed when window bounds cannot be observed (Issue #319)', async () => {
  const { tick, failures, state } = watchTick({
    getWindowBounds: async () => { throw new Error('Protocol error: Not connected'); },
  });
  assert.ok(OFFSCREEN_WATCH_MAX_OBSERVE_FAILURES >= 2, 'retry budget must allow a transient failure');
  // Transient single failures only retry — the stream keeps running.
  assert.equal(await runGeometryWatchTick(tick), 'retrying');
  assert.equal(failures.length, 0);
  assert.equal(state.observeFailures, 1);
  // ... until the bounded budget is reached, then the stream stops: a
  // blind watchdog can no longer prove the window is still offscreen.
  for (let n = 2; n < OFFSCREEN_WATCH_MAX_OBSERVE_FAILURES; n += 1) {
    assert.equal(await runGeometryWatchTick(tick), 'retrying');
  }
  assert.equal(await runGeometryWatchTick(tick), 'fail-closed');
  assert.equal(failures.length, 1);
  assert.match(failures[0], /observation failed \(fail-closed\): window-bounds/);
});

test('geometry watchdog fails closed when page geometry cannot be observed (Issue #319)', async () => {
  const { tick, failures } = watchTick({
    getContentGeometry: async () => { throw new Error('page.evaluate failed: Execution context destroyed'); },
  });
  let result = null;
  for (let n = 0; n < OFFSCREEN_WATCH_MAX_OBSERVE_FAILURES; n += 1) {
    result = await runGeometryWatchTick(tick);
  }
  assert.equal(result, 'fail-closed');
  assert.equal(failures.length, 1);
  assert.match(failures[0], /observation failed \(fail-closed\): content-geometry/);
});

test('geometry watchdog fails closed when the display list cannot be fetched or parsed (Issue #319)', async () => {
  // Fetch failure (the runtime closure throws spawnSync's error).
  {
    const { tick, failures } = watchTick({
      listDisplays: () => { throw new Error('spawnSync soren91_virtual_display ENOENT'); },
    });
    let result = null;
    for (let n = 0; n < OFFSCREEN_WATCH_MAX_OBSERVE_FAILURES; n += 1) {
      result = await runGeometryWatchTick(tick);
    }
    assert.equal(result, 'fail-closed');
    assert.equal(failures.length, 1);
    assert.match(failures[0], /observation failed \(fail-closed\): display-list/);
  }
  // Parse failure (the runtime closure throws out of parseVDisplayList on
  // garbage output) takes the same fail-closed path.
  {
    const { tick, failures } = watchTick({
      listDisplays: () => { throw new Error('virtual display --list emitted non-JSON: <garbage>'); },
    });
    let result = null;
    for (let n = 0; n < OFFSCREEN_WATCH_MAX_OBSERVE_FAILURES; n += 1) {
      result = await runGeometryWatchTick(tick);
    }
    assert.equal(result, 'fail-closed');
    assert.equal(failures.length, 1);
    assert.match(failures[0], /observation failed \(fail-closed\): display-list/);
  }
  // A list that parses but excludes the virtual display is not transient:
  // the drift decision itself throws, so the stream stops immediately.
  {
    const { tick, failures } = watchTick({
      listDisplays: () => [{ id: 2, bounds: { x: 0, y: 0, width: 1920, height: 1080 } }],
    });
    assert.equal(await runGeometryWatchTick(tick), 'fail-closed');
    assert.equal(failures.length, 1);
    assert.match(failures[0], /drift check failed \(fail-closed\)/);
  }
});

test('geometry watchdog stops after the bounded re-assert budget (Issue #319)', async () => {
  const { tick, failures, state } = watchTick({
    getWindowBounds: async () => ({ x: 100, y: 100, width: 1280, height: 807 }),
  });
  assert.ok(OFFSCREEN_WATCH_MAX_REASSERTS >= 2, 're-assert budget must allow a transient drift');
  for (let n = 1; n < OFFSCREEN_WATCH_MAX_REASSERTS; n += 1) {
    assert.equal(await runGeometryWatchTick(tick), 'reasserted');
    assert.equal(failures.length, 0);
  }
  assert.equal(await runGeometryWatchTick(tick), 'fail-closed');
  assert.equal(failures.length, 1);
  assert.match(failures[0], /offscreen window kept drifting/);
  assert.equal(state.reasserts, OFFSCREEN_WATCH_MAX_REASSERTS);
});

test('geometry watchdog resets its budgets once geometry is healthy again', async () => {
  let drifted = true;
  const { tick, failures, state } = watchTick({
    getWindowBounds: async () => (drifted
      ? { x: -1800, y: 0, width: 1280, height: 807 }
      : { ...WATCH_CALIBRATED_RECT }),
  });
  assert.equal(await runGeometryWatchTick(tick), 'reasserted');
  assert.equal(state.reasserts, 1);
  drifted = false;
  assert.equal(await runGeometryWatchTick(tick), 'ok');
  assert.equal(state.reasserts, 0);
  assert.equal(state.observeFailures, 0);
  assert.equal(failures.length, 0);
});

test('geometry watchdog fail-closed reasons never carry titles, URLs, or secrets (Issue #319)', async () => {
  const SECRET_TITLE = 'Secret Game Title 9f8e7d6c';
  const SECRET_URL = 'https://play.unityroom.com/games/secret-9f8e7d6c';
  const SECRET = 'srt://user:secret-pass@100.70.0.3:9000?mode=caller';
  const scenarios = [
    { getWindowBounds: async () => { throw new Error(`bounds failed for ${SECRET_TITLE} ${SECRET_URL}`); } },
    { getContentGeometry: async () => { throw new Error(`evaluate failed at ${SECRET_URL}: ${SECRET}`); } },
    { listDisplays: () => { throw new Error(`list failed: ${SECRET}`); } },
    {
      getWindowBounds: async () => ({ x: 100, y: 100, width: 1280, height: 807 }),
      setWindowBounds: async () => { throw new Error(`move failed for ${SECRET_TITLE}: ${SECRET}`); },
    },
  ];
  const reasons = [];
  for (const overrides of scenarios) {
    const { tick, failures } = watchTick(overrides);
    for (let n = 0; n < OFFSCREEN_WATCH_MAX_OBSERVE_FAILURES; n += 1) {
      await runGeometryWatchTick(tick);
    }
    assert.ok(failures.length >= 1, 'each failure path must reach failClosed');
    reasons.push(...failures);
  }
  // Content-size drift also fails closed; its reason is a fixed token.
  {
    const { tick, failures } = watchTick({
      getContentGeometry: async () => ({ iw: 1000, ih: 600 }),
    });
    assert.equal(await runGeometryWatchTick(tick), 'fail-closed');
    reasons.push(...failures);
  }
  assert.ok(reasons.length >= scenarios.length + 1);
  for (const reason of reasons) {
    assert.ok(!reason.includes(SECRET_TITLE), `reason leaks window title: ${reason}`);
    assert.ok(!reason.includes(SECRET_URL), `reason leaks URL: ${reason}`);
    assert.ok(!reason.includes(SECRET), `reason leaks secret: ${reason}`);
    assert.ok(!reason.includes('secret-pass'), `reason leaks credential: ${reason}`);
  }
});

test('runtime geometry watchdog has no best-effort escape hatch (Issue #319)', () => {
  const source = fs.readFileSync(path.join(root, 'tools/soren91_macos_cdp_host.mjs'), 'utf8');
  // The pre-#319 catch-all (log + keep streaming while blind) must not
  // come back in the watchdog: every failure path reaches failClosed().
  assert.doesNotMatch(source, /geometry watchdog error \(best-effort\)/);
  assert.match(source, /await runGeometryWatchTick\(\{/);
  assert.match(source, /geometry watchdog unexpected error \(fail-closed\)/);
});

test('audio gain adds a volume filter only when it differs from 1', () => {
  const capture = { outerWidth: 1280, outerHeight: 807, chromeTop: 87, chromeLeft: 0 };
  const crop = { x: 0, y: 87, w: 1280, h: 720 };
  const base = {
    width: 960, height: 540, videoMbps: 2, audioTap: true,
    srtUrl: 'srt://100.70.0.3:9000?mode=caller',
  };
  const plain = buildCanvasFfmpegArgs({ ...base, audioGain: 1 }, capture, crop);
  assert.ok(!plain.includes('-af'), 'gain 1 must not add a volume filter');
  const boosted = buildCanvasFfmpegArgs({ ...base, audioGain: 2.5 }, capture, crop);
  const idx = boosted.indexOf('-af');
  assert.notEqual(idx, -1);
  assert.equal(boosted[idx + 1], 'volume=2.5');
});

test('audio filter overrides the gain', () => {
  const capture = { outerWidth: 1280, outerHeight: 807, chromeTop: 87, chromeLeft: 0 };
  const crop = { x: 0, y: 87, w: 1280, h: 720 };
  const base = {
    width: 960, height: 540, videoMbps: 2, audioTap: true,
    srtUrl: 'srt://100.70.0.3:9000?mode=caller',
  };
  const out = buildCanvasFfmpegArgs(
    { ...base, audioGain: 2.5, audioFilter: 'loudnorm=I=-16:TP=-1.5:LRA=11' },
    capture, crop,
  );
  const idx = out.indexOf('-af');
  assert.notEqual(idx, -1);
  assert.equal(out[idx + 1], 'loudnorm=I=-16:TP=-1.5:LRA=11');
});

test('reapStaleProfileDirs removes only orphaned, stale, unused profile dirs', () => {
  const now = 10_000_000;
  const removed = [];
  const entries = [
    `${PROFILE_DIR_PREFIX}${now - STALE_PROFILE_DIR_MS - 1}`, // stale, idle -> reap
    `${PROFILE_DIR_PREFIX}${now - STALE_PROFILE_DIR_MS + 1}`, // not stale yet -> keep
    `${PROFILE_DIR_PREFIX}${now - STALE_PROFILE_DIR_MS - 1}-in-use-marker`, // stale but "in use" -> keep
    'some-unrelated-tmp-dir', // not ours -> ignored
    `${PROFILE_DIR_PREFIX}not-a-number`, // malformed name -> ignored
  ];
  const inUseDir = entries[2];
  reapStaleProfileDirs({
    tmpDir: '/tmp',
    now: () => now,
    listImpl: () => entries,
    isInUse: (dir) => dir.endsWith(inUseDir),
    rmImpl: (dir) => removed.push(dir),
  });
  assert.deepEqual(removed, [`/tmp/${entries[0]}`]);
});

test('reapStaleProfileDirs never throws when listing or removing fails', () => {
  assert.doesNotThrow(() => reapStaleProfileDirs({
    listImpl: () => { throw new Error('no such dir'); },
  }));
  assert.doesNotThrow(() => reapStaleProfileDirs({
    listImpl: () => [`${PROFILE_DIR_PREFIX}0`],
    now: () => STALE_PROFILE_DIR_MS + 1,
    isInUse: () => false,
    rmImpl: () => { throw new Error('permission denied'); },
  }));
});

// --- main() smoke test (Issue #358) -------------------------------------
// Runs driver ready -> streaming/watch setup -> full-session wait with every
// process/CDP/hardware touchpoint stubbed: no Chrome, ScreenCaptureKit,
// ffmpeg, SRT, Tailscale, or secrets. A #357-class wiring bug (e.g. an
// undefined `deadline` reference on the ready path) throws out of main()
// here instead of passing silently.

const SMOKE_GAME_URL = 'https://74337.play.unityroom.com/games/smoke';
const SMOKE_VDISPLAY_STATUS = { displayID: 7, bounds: { x: -3000, y: 0, width: 1600, height: 900 } };
const SMOKE_LIST_LINE = JSON.stringify({
  ok: true,
  displays: [
    { id: 7, bounds: { x: -3000, y: 0, width: 1600, height: 900 } },
    { id: 1, bounds: { x: 0, y: 0, width: 1920, height: 1080 } },
  ],
});
const SMOKE_WINDOW_BOUNDS = { left: -2980, top: 20, width: 1280, height: 807 };
const SMOKE_STABLE_GEOMETRY = {
  canvas: { x: 0, y: 0, width: 1280, height: 720, iw: 1280, ih: 720, dpr: 1 },
  outerWidth: 1280, outerHeight: 807, chromeLeft: 0, chromeTop: 87,
};

class SmokeChild extends EventEmitter {
  constructor() {
    super();
    this.pid = 20000 + Math.floor(Math.random() * 10000);
    this.exitCode = null;
    this.signalCode = null;
    this.killed = false;
    this.stdout = new EventEmitter();
    this.stdout.pipe = () => {};
    this.stdout.destroy = () => {};
    this.stderr = new EventEmitter();
    this.stdin = { destroy: () => {}, on: () => {}, write: () => true };
    this.stdio = [null, this.stdout, this.stderr, new EventEmitter()];
  }

  kill() {
    if (this.killed || this.exitCode != null) return false;
    this.killed = true;
    this.exitCode = 0;
    setImmediate(() => this.emit('exit', 0, null));
    return true;
  }
}

function buildSmokeStubs(overrides = {}) {
  const calls = {
    spawn: 0, spawnSync: 0, fetchJsonList: 0, waitForStableCanvasGeometry: 0,
    startCdpProxy: 0, connectOverCDP: 0, browserClose: 0,
  };
  const vdisplay = new SmokeChild();
  const capture = new SmokeChild();
  const deps = {
    startVirtualDisplay: async () => ({ child: vdisplay, status: SMOKE_VDISPLAY_STATUS }),
    reapStaleProfileDirs: () => {},
    spawn: () => {
      calls.spawn += 1;
      return new SmokeChild();
    },
    spawnSync: (bin, args) => {
      calls.spawnSync += 1;
      if (args?.[0] === '--list') return { error: undefined, stdout: '', stderr: `${SMOKE_LIST_LINE}\n` };
      return { status: 1 };
    },
    fetch: async () => ({ ok: true }),
    fetchJsonList: async () => {
      calls.fetchJsonList += 1;
      return [{ type: 'page', url: SMOKE_GAME_URL }];
    },
    startCdpProxy: async () => {
      calls.startCdpProxy += 1;
      return { close: (cb) => { cb?.(); } };
    },
    connectOverCDP: async () => {
      calls.connectOverCDP += 1;
      const cdp = {
        send: async (method) => {
          if (method === 'Browser.getWindowForTarget') return { windowId: 1 };
          if (method === 'Browser.getWindowBounds') return { bounds: { ...SMOKE_WINDOW_BOUNDS } };
          return {};
        },
      };
      const page = {
        url: () => SMOKE_GAME_URL,
        title: async () => {
          if (overrides.pageTitleError) throw overrides.pageTitleError;
          if (overrides.pageTitles?.length) return overrides.pageTitles.shift();
          return 'smoke game';
        },
        evaluate: async () => ({ iw: 1280, ih: 720 }),
      };
      return {
        close: async () => { calls.browserClose += 1; },
        contexts: () => [{ pages: () => [page], newCDPSession: async () => cdp }],
      };
    },
    waitForStableCanvasGeometry: async () => {
      calls.waitForStableCanvasGeometry += 1;
      return { ...SMOKE_STABLE_GEOMETRY };
    },
    startCaptureHelper: async () => ({ child: capture, status: { ok: true } }),
    startAudioTapWithRetry: async () => { throw new Error('audio tap must be disabled in the smoke test'); },
    ...overrides.deps,
  };
  return { calls, deps };
}

async function withSmokeEnv(vars, fn) {
  const prev = new Map();
  for (const [key, value] of Object.entries(vars)) {
    prev.set(key, process.env[key]);
    if (value === undefined) delete process.env[key];
    else process.env[key] = value;
  }
  try {
    return await fn();
  } finally {
    for (const [key, value] of prev) {
      if (value === undefined) delete process.env[key];
      else process.env[key] = value;
    }
  }
}

function smokeEnv(resultPath, { sessionSec, driverWaitSec }) {
  return {
    SOREN91_LOCAL_SRT_URL: 'srt://100.70.0.3:9000?mode=caller',
    SOREN91_CDP_BIND_IP: '100.70.0.2',
    SOREN91_CDP_HOST_SESSION_SEC: String(sessionSec),
    SOREN91_CDP_HOST_DRIVER_WAIT_SEC: String(driverWaitSec),
    SOREN91_LOCAL_AUDIO_TAP: '0',
    SOREN91_CDP_HOST_RESULT_PATH: resultPath,
  };
}

test('cdp-host main() runs driver-ready to full-session deadline with stubs only (Issue #358)', async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'cdp-host-smoke-'));
  const resultPath = path.join(dir, 'result.json');
  const { calls, deps } = buildSmokeStubs();
  const outcome = await withSmokeEnv(smokeEnv(resultPath, { sessionSec: 1, driverWaitSec: 5 }), () =>
    main(['--execute'], { platform: 'darwin', deps }));
  assert.deepEqual(outcome, { ok: true });
  const result = JSON.parse(fs.readFileSync(resultPath, 'utf8'));
  assert.equal(result.ok, true);
  assert.equal(result.windowTitle, 'smoke game');
  assert.deepEqual(result.canvasCrop, { x: 0, y: 86, w: 1280, h: 720 });
  // The driver was observed, the watch-setup geometry ran, and exactly the
  // chrome + ffmpeg children were spawned (nothing real).
  assert.ok(calls.fetchJsonList >= 1);
  assert.equal(calls.startCdpProxy, 1);
  assert.equal(calls.connectOverCDP, 1);
  assert.equal(calls.waitForStableCanvasGeometry, 1);
  assert.equal(calls.spawn, 2);
  assert.equal(calls.browserClose, 1);
  fs.rmSync(dir, { recursive: true, force: true });
});

test('cdp-host main() keeps the full-session deadline when the driver wait is short (Issue #358)', async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'cdp-host-smoke-'));
  const resultPath = path.join(dir, 'result.json');
  let requestedMs = null;
  const { deps } = buildSmokeStubs({
    deps: {
      createSessionDeadline: (ms) => {
        requestedMs = ms;
        return { promise: Promise.resolve({ kind: 'deadline' }), cancel() {} };
      },
    },
  });
  const outcome = await withSmokeEnv(smokeEnv(resultPath, { sessionSec: 1500, driverWaitSec: 5 }), () =>
    main(['--execute'], { platform: 'darwin', deps }));
  assert.deepEqual(outcome, { ok: true });
  // The 5s driver window must not shorten the 1500s full session in main()'s
  // wiring (the session race waits on computeSessionDeadline, not the
  // driver deadline).
  assert.ok(requestedMs > 5 * 1000, `session wait must exceed the driver window (got ${requestedMs}ms)`);
  assert.ok(
    Math.abs(requestedMs - 1500 * 1000) < 60_000,
    `session wait must be the full session (got ${requestedMs}ms)`,
  );
  fs.rmSync(dir, { recursive: true, force: true });
});

test('cdp-host main() surfaces runtime-only exceptions instead of passing silently (Issue #358)', async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'cdp-host-smoke-'));
  const resultPath = path.join(dir, 'result.json');
  // A #357-class ReferenceError thrown anywhere on the ready path must fail
  // the smoke run instead of being swallowed.
  const { deps } = buildSmokeStubs({ pageTitleError: new ReferenceError('deadline is not defined') });
  await assert.rejects(
    () => withSmokeEnv(smokeEnv(resultPath, { sessionSec: 1, driverWaitSec: 5 }), () =>
      main(['--execute'], { platform: 'darwin', deps })),
    /deadline is not defined/,
  );
  fs.rmSync(dir, { recursive: true, force: true });
});

test('cdp-host main() waits for a title that is not parsed yet when the game URL appears', async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'cdp-host-smoke-'));
  const resultPath = path.join(dir, 'result.json');
  // unityroom puts a blocking <script> ahead of <title> (2026-12-10).
  const { deps } = buildSmokeStubs({ pageTitles: ['', ''] });
  const outcome = await withSmokeEnv(smokeEnv(resultPath, { sessionSec: 1, driverWaitSec: 5 }), () =>
    main(['--execute'], { platform: 'darwin', deps }));
  assert.deepEqual(outcome, { ok: true });
  assert.equal(JSON.parse(fs.readFileSync(resultPath, 'utf8')).windowTitle, 'smoke game');
  fs.rmSync(dir, { recursive: true, force: true });
});

test('waitForPageTitle retries a navigation-torn read and surfaces any other error', async () => {
  let reads = 0;
  const navigating = {
    title: async () => {
      reads += 1;
      if (reads === 1) throw new Error('page.title: Execution context was destroyed, most likely because of a navigation');
      return 'smoke game';
    },
  };
  assert.equal(await waitForPageTitle(navigating, { sleepFn: async () => {} }), 'smoke game');
  await assert.rejects(
    () => waitForPageTitle({ title: async () => { throw new Error('Target page, context or browser has been closed'); } }),
    /has been closed/,
  );
});

test('waitForPageTitle stops at its deadline so the caller can fail closed', async () => {
  let clock = 0;
  const title = await waitForPageTitle({ title: async () => '' }, {
    timeoutMs: 1000,
    pollMs: 250,
    now: () => clock,
    sleepFn: async (ms) => { clock += ms; },
  });
  assert.equal(title, '');
  assert.equal(clock, 1000);
});
