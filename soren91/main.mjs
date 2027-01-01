#!/usr/bin/env node
/**
 * main.mjs - 同志AI エントリポイント
 *
 * Playwright でブラウザを起動し、unityroom のゲームを自動プレイする。
 * スクリーンショットベースの盤面解析 + 戦略モジュールでドロップ位置を決定。
 */

import 'dotenv/config';
import { performance } from 'node:perf_hooks';
import { statSync } from 'node:fs';
import {
  createCanvasIO,
  boundedMs,
  probeBudget,
  postDropProbeEnabled,
  captureTimeoutMs,
  captureErrorBackoffMs,
  captureErrorLimit,
  captureImageFormat,
  captureJpegQuality,
} from './realtime_io.mjs';
import { LoopMetrics, writeMetricsAtomically } from './loop_metrics.mjs';
import { holdClickBoardX } from './hold_input.mjs';
import { createBoardMovingEscapePolicy, createHoldEscapePolicy, createConnectionErrorProbe, holdEscapeObservationReason,
  markDropSent as markObservationDropSent, markHoldSent as markObservationHoldSent, unknownFrameLimit,
  usableCalibration } from './observation_guard.mjs';
import { rejectedFrameReason, saveRejectedFrame } from './rejected_frame_diagnostics.mjs';
import { midgameCommentStatus } from './commentary_schedule.mjs';
import { waitForInlineRails } from './presentation_ready.mjs';
import { chromium } from 'playwright';
import { writeFileSync, appendFileSync, mkdirSync, existsSync, renameSync, readdirSync, readFileSync, unlinkSync, copyFileSync, rmdirSync, rmSync } from 'fs';
import { join, dirname } from 'path';
import { fileURLToPath } from 'url';
import { execSync, execFile, execFileSync, spawn } from 'child_process';
import {
  computeStrategyHashFromFile,
  recordCompletedGame,
  snapshotCurrentStrategyForGame,
} from './lineage.mjs';
import { archiveLatestHistory } from './archive_partial_history.mjs';
import { archiveCriticalTurnScreenshots } from './critical_turn_screenshots.mjs';
import {
  DIRECT_OVERLAY_IMPLEMENTATION_SOURCE,
  installDirectGameStage,
  installInlineDirectBroadcastOverlay,
  loadDirectOverlayConfig,
  revealStagePanels,
} from '../lib/direct_overlay.mjs';
import { recordDirectOverlayRuntimeEvidence } from '../lib/direct_overlay_runtime_evidence.mjs';
import { installAnimationFrameLimit } from '../browser_frame_limiter.mjs';
import { loadBroadcastStateBuilder } from '../lib/docich_broadcast_state_loader.mjs';
// calibration.mjs, screenshot_analyzer.mjs は動的ロード (ホットリロード対応)
async function loadModule(name) {
  const url = new URL(name, `file://${process.cwd()}/`).href;
  const st = statSync(fileURLToPath(url));
  return await import(`${url}?v=${st.mtimeMs}-${st.ctimeMs}-${st.size}-${st.ino}`);
}
// comment.mjs は実行中に変化しないので、ビート判定用に一度だけ読み込んで使い回す
// 内容が変わるモジュールだけ更新時に再importする。
let commentModulePromise = null;
let sharpModulePromise = null;
function loadCommentModule() {
  if (!commentModulePromise) {
    const url = new URL('./comment.mjs', `file://${process.cwd()}/`).href;
    commentModulePromise = import(url).catch(err => { commentModulePromise = null; throw err; });
  }
  return commentModulePromise;
}

async function copyScreenshotAsPng(sourcePath, destinationPath) {
  if (!sharpModulePromise) {
    sharpModulePromise = import('sharp').then(mod => mod.default || mod)
      .catch(err => { sharpModulePromise = null; throw err; });
  }
  const sharp = await sharpModulePromise;
  await sharp(sourcePath).png().toFile(destinationPath);
}

// ラウンド固定の戦略スナップショットは不変。同一URLの再評価・蓄積を避ける。
async function loadStrategy(strategyPath = './strategy.mjs') {
  const url = new URL(strategyPath, `file://${process.cwd()}/`).href;
  return await import(url);
}

// --- シグナルハンドラ ---
['SIGINT', 'SIGTERM'].forEach(sig => {
  process.on(sig, () => {
    console.log(`[main] Received ${sig}, setting stop flag for graceful exit...`);
    try {
      writeFileSync('tmp/stop', '');
    } catch (e) {
      console.error(`[main] Failed to write tmp/stop upon ${sig}:`, e);
    }

    if (shutdownTimer) {
      console.log(`[main] Received ${sig} again, forcing immediate cleanup`);
      void cleanupRuntime(`signal:${sig}`).finally(() => process.exit(0));
      return;
    }

    shutdownTimer = setTimeout(() => {
      console.log(`[main] Graceful stop timed out after ${sig}, forcing cleanup`);
      void cleanupRuntime(`signal-timeout:${sig}`).finally(() => process.exit(0));
    }, 5000);
    shutdownTimer.unref?.();
  });
});

// --- 停止フラグの所有権レコード (lib/mute_flag.py) ---
// runner (run_player_loop.sh) が開始した世代に、このプロセスの pid を owner として
// join する。main が強制終了 (SIGKILL) された場合でも、bridge (soviet_local.mjs) が
// 「全 owner 死亡」を実証できなければレコードは解除されない (fail-closed)。
// leave は正常終了時のみ: 解除は owner の leave か bridge の実証済み reap だけ。
const MUTE_FLAG_TOKEN = process.env.SOREN91_MUTE_TOKEN || '';
const MUTE_FLAG_PATH = process.env.SOREN91_MUTE_FLAG || '';
const MUTE_FLAG_HELPER = process.env.SOREN91_MUTE_HELPER
  || join(dirname(fileURLToPath(import.meta.url)), '..', 'lib', 'mute_flag.py');
let muteFlagOwnerLeft = false;

function muteFlagOwnerCommand(args) {
  if (!MUTE_FLAG_TOKEN || !MUTE_FLAG_PATH) return '';
  try {
    return execFileSync('python3', [MUTE_FLAG_HELPER, ...args, '--flag', MUTE_FLAG_PATH],
      { encoding: 'utf-8', timeout: 5000 }).trim();
  } catch (err) {
    return '';
  }
}

function muteFlagOwnerJoin() {
  if (!MUTE_FLAG_TOKEN || !MUTE_FLAG_PATH) return;
  const out = muteFlagOwnerCommand(['join', '--token', MUTE_FLAG_TOKEN, '--role', 'main',
    '--pid', String(process.pid)]);
  if (out && out.includes('"ok": true')) {
    console.log('[main] mute ownership record: joined as main owner');
  } else {
    console.log(`[main] mute ownership record: join failed (${out || 'no output'})`);
  }
}

function muteFlagOwnerLeave() {
  if (muteFlagOwnerLeft || !MUTE_FLAG_TOKEN || !MUTE_FLAG_PATH) return;
  muteFlagOwnerLeft = true;
  muteFlagOwnerCommand(['leave', '--token', MUTE_FLAG_TOKEN, '--role', 'main',
    '--pid', String(process.pid)]);
}

// 異常終了でも owner を残さない (残っても dead owner として reap 対象になるだけ)。
process.on('exit', () => muteFlagOwnerLeave());

// --- 定数 ---
const GAME_URL = 'https://unityroom.com/games/sorengame91';
const PLAYER_NAME = 'DoCiAI:US';
const SCREENSHOT_DIR = 'tmp/screenshots';
const HISTORY_DIR = 'game_history';
const DROP_COOLDOWN_MS = 1200; // ドロップ間の最低待機時間 (ゲーム側クールダウン≈1秒)
const DROP_OBSERVATION_DELAY_MS = 800; // Observe near the end of the existing spawn animation, retaining two-frame confirmation.
const POLL_INTERVAL_MS = 200;  // 状態チェック間隔
// Centre of the calibrated drop area (game x is -3..3). Used only by the
// bounded recognition-hold escape, never instead of a strategy decision.
const HOLD_ESCAPE_X = 0;
const MOVE_TIMEOUT_MS = 30000; // MOVE待ちタイムアウト
const MIN_RANKING_DETECTION_TURNS = 10;
const MIN_RANKING_FALLBACK_COMMENT_TURNS = 20;
const DEFAULT_AUDIO_GAIN_MULTIPLIER = 0.70;
const DEFAULT_SHARED_CDP_PORT = 9222;
const DEFAULT_STANDALONE_CDP_PORT = 9223;
const DEFAULT_CHROME_AUDIO_OUTPUT_LABEL = 'BlackHole 2ch';
const DEFAULT_VIEWPORT_WIDTH = 1280;
const DEFAULT_VIEWPORT_HEIGHT = 720;
// Match the normal game's Linux rendering policy when soren91 shares the same
// browser process. Unity's WebGL loop otherwise renders the unityroom tab at
// the native Xvfb cadence even while the tab is backgrounded. Zero disables
// the limiter (the macOS default); the accepted range mirrors soviet_local.
const GAME_RENDER_FPS_LIMIT = (() => {
  const fallback = process.platform === 'linux' ? 30 : 0;
  const parsed = Number(process.env.SOREN_GAME_RENDER_FPS ?? fallback);
  if (!Number.isFinite(parsed) || parsed <= 0) return 0;
  return Math.min(60, Math.max(15, Math.round(parsed)));
})();
const SOREN91_DIR = dirname(fileURLToPath(import.meta.url));
const SOREN91_MODE_FLAG_FILE = join(SOREN91_DIR, '..', 'tmp', '.soren91_mode_active');
const SOREN91_MAIN_PID_FILE = 'tmp/main.pid';
const SOREN91_READY_FILE = 'tmp/ready';
const COMMENT_QUEUE_DIR = join('..', 'tmp', '.comment_queue');
const SOREN91_LAST_COMMENTED_GAME_FILE = join(COMMENT_QUEUE_DIR, 'soren91_last_commented_game');
let activeBrowser = null;
let activeContext = null;
let activeGamePage = null;
let activeIsSharedMode = false;
let activeOwnsContext = false;
let shutdownTimer = null;
let cleanupPromise = null;
let broadcastStateTimer = null;
const rankingCommentQueuedGames = new Set();
const rankingCommentInFlightGames = new Set();

function positiveIntEnv(name, fallback) {
  const value = Number.parseInt(process.env[name] || '', 10);
  return Number.isFinite(value) && value > 0 ? value : fallback;
}

const VIEWPORT_WIDTH = positiveIntEnv('SOREN91_VIEWPORT_WIDTH', DEFAULT_VIEWPORT_WIDTH);
const VIEWPORT_HEIGHT = positiveIntEnv('SOREN91_VIEWPORT_HEIGHT', DEFAULT_VIEWPORT_HEIGHT);
// Remote-Mac capture (SOREN91_REMOTE_CDP_URL) feeds ONLY the game screen to
// the VM, which draws the notification/status rails itself. If the dashboard
// stage (rails) or the live broadcast overlay were installed into the remote
// page, they would be baked into the SRT capture and then shown again by the
// VM overlay — the doubled-rail artifact (Issue #303). Force the game-only
// (fullscreen) layout in that mode; the local direct-stream path is unchanged.
const DIRECT_OVERLAY_CONFIG = loadDirectOverlayConfig(
  remoteBrowserOwnsViewport()
    ? {
        ...process.env,
        SOREN_DIRECT_STAGE_LAYOUT: 'fullscreen',
        SOREN_DIRECT_BROADCAST_OVERLAY_ENABLED: '0',
        SOREN_DIRECT_TWICA_OVERLAY_ENABLED: '0',
      }
    : process.env,
  process.platform,
);
const OUTPUT_WIDTH = DIRECT_OVERLAY_CONFIG.stage?.outputWidth || DEFAULT_VIEWPORT_WIDTH;
const OUTPUT_HEIGHT = DIRECT_OVERLAY_CONFIG.stage?.outputHeight || DEFAULT_VIEWPORT_HEIGHT;
const CAPTURE_IMAGE_FORMAT = captureImageFormat();
const CAPTURE_JPEG_QUALITY = captureJpegQuality();
const SCREENSHOT_EXTENSION = CAPTURE_IMAGE_FORMAT === 'jpeg' ? 'jpg' : 'png';
const REJECTED_FRAME_DIAGNOSTICS_ENABLED = process.env.SOREN91_REJECT_FRAME_DIAGNOSTICS === '1';

const canvasIO = createCanvasIO();

async function captureGameScreenshot(page, path, options = {}) {
  const timeoutMs = Math.min(
    captureTimeoutMs(),
    options.timeoutMs ?? Infinity,
  );
  if (!(timeoutMs > 0)) throw new Error('capture-budget-exhausted');
  // The path is part of the evidence contract: never write JPEG bytes under a
  // .png name. Hot gameplay frames use SCREENSHOT_EXTENSION (.jpg remotely),
  // while title/ranking artifacts that are explicitly .png remain PNG.
  const lowerPath = String(path).toLowerCase();
  const imageFormat = /\.jpe?g$/.test(lowerPath) ? 'jpeg'
    : /\.png$/.test(lowerPath) ? 'png'
    : CAPTURE_IMAGE_FORMAT;
  const captureOptions = { timeoutMs, type: imageFormat };
  if (imageFormat === 'jpeg') captureOptions.quality = CAPTURE_JPEG_QUALITY;
  if (process.env.SOREN91_CAPTURE_MODE !== 'locator') {
    const frame = await canvasIO.capture(page, captureOptions);
    // Only a completed, geometry-checked canvas frame reaches disk/the analyzer.
    writeFileSync(path, frame.buffer);
    return frame;
  }
  const canvas = page.locator('canvas').first();
  const locatorOptions = { path, timeout: timeoutMs, type: imageFormat };
  if (imageFormat === 'jpeg') locatorOptions.quality = CAPTURE_JPEG_QUALITY;
  await canvas.screenshot(locatorOptions);
  return null;
}

async function inputCanvasBox(page, calibration, frame) {
  if (frame) {
    // Leave maxAgeMs unset by default so realtime_io can scale the freshness
    // budget from this frame's measured remote-capture cost. A fixed 4s budget
    // made captures slower than ~4s fail immediately before input, which then
    // triggered the exponential error backoff and stretched drop cadence into
    // tens of seconds. Operators can still force a bounded override explicitly.
    const configuredMaxAgeMs = process.env.SOREN91_INPUT_MAX_FRAME_AGE_MS;
    const options = configuredMaxAgeMs != null && String(configuredMaxAgeMs).trim() !== ''
      ? { maxAgeMs: boundedMs(configuredMaxAgeMs, 4000, 500, 10000) }
      : {};
    return canvasIO.validateInput(page, frame, calibration, options);
  }
  const canvas = await page.$('canvas');
  if (!canvas) throw new Error('Canvas not found');
  const box = await canvas.boundingBox();
  if (!box) throw new Error('Canvas bounding box not available');
  return box;
}

async function setNormalGameLifecycle(browser, state) {
  for (const context of browser.contexts()) {
    for (const page of context.pages()) {
      if (!/^https?:\/\/(localhost|127\.0\.0\.1):8080\b/.test(page.url())) continue;
      const session = await context.newCDPSession(page);
      try {
        if (state === 'frozen') {
          await page.evaluate(() => {
            const canvas = document.querySelector('canvas');
            globalThis.__sorenRenderPaused = true;
            if (canvas && !globalThis.__soren91NormalCanvasStyle) {
              globalThis.__soren91NormalCanvasStyle = {
                visibility: canvas.style.visibility,
                pointerEvents: canvas.style.pointerEvents,
              };
            }
            if (canvas) {
              canvas.style.visibility = 'hidden';
              canvas.style.pointerEvents = 'none';
            }
          });
          const rate = Math.max(1, positiveIntEnv('SOREN91_NORMAL_GAME_CPU_THROTTLE', 8));
          await session.send('Emulation.setCPUThrottlingRate', { rate });
          await session.send('Page.setWebLifecycleState', { state: 'frozen' });
          console.log(`[main] Normal sorengame lifecycle=frozen canvas=hidden cpuThrottle=${rate}x`);
        } else {
          await session.send('Page.setWebLifecycleState', { state: 'active' });
          await session.send('Emulation.setCPUThrottlingRate', { rate: 1 });
          await page.evaluate(() => {
            const canvas = document.querySelector('canvas');
            const saved = globalThis.__soren91NormalCanvasStyle;
            if (canvas && saved) {
              canvas.style.visibility = saved.visibility;
              canvas.style.pointerEvents = saved.pointerEvents;
            }
            globalThis.__sorenRenderPaused = false;
            delete globalThis.__soren91NormalCanvasStyle;
          });
          console.log('[main] Normal sorengame lifecycle=active canvas=restored cpuThrottle=1x');
        }
      } finally {
        await session.detach().catch(() => {});
      }
    }
  }
}

async function startInlineBroadcastState(page) {
  if (!DIRECT_OVERLAY_CONFIG.broadcast) return;
  const buildDirectBroadcastOverlayState = await loadBroadcastStateBuilder();
  const publish = async () => {
    const state = buildDirectBroadcastOverlayState(DIRECT_OVERLAY_CONFIG.broadcast);
    await page.evaluate((nextState) => { globalThis.__sorenBroadcastState = nextState; }, state);
  };
  await publish();
  broadcastStateTimer = setInterval(() => {
    if (!page.isClosed()) publish().catch(() => {});
  }, 1000);
  broadcastStateTimer.unref?.();
}

async function fullscreenBrowserWindow(page) {
  if (process.env.SOREN91_FULLSCREEN_WINDOW !== '1') return;
  // Issue #303: when the bot drives a remote (Mac) browser, that host owns
  // the window geometry — fullscreening it here breaks the remote capture
  // calibration (observed misaligned/oversized crops). Skip all window
  // geometry changes on the remote path.
  if (remoteBrowserOwnsViewport()) return;
  const session = await page.context().newCDPSession(page);
  try {
    const { windowId } = await session.send('Browser.getWindowForTarget');
    await session.send('Browser.setWindowBounds', {
      windowId,
      bounds: { windowState: 'fullscreen' },
    });
    console.log(`[main] Soren91 browser window fullscreen (${VIEWPORT_WIDTH}x${VIEWPORT_HEIGHT} render viewport)`);
  } finally {
    await session.detach().catch(() => {});
  }
}

// ディレクトリ確保
[SCREENSHOT_DIR, HISTORY_DIR, 'tmp/summaries', 'strategy_versions', 'tmp/strategy_snapshots', 'tmp/state', 'tmp/game_screenshots', COMMENT_QUEUE_DIR].forEach(dir => {
  mkdirSync(dir, { recursive: true });
});

function chromeAppPathFromExecutable(executablePath) {
  const marker = '.app/Contents/MacOS/';
  const idx = executablePath.indexOf(marker);
  if (idx === -1) return '';
  return executablePath.slice(0, idx + '.app'.length);
}

async function waitForCdpBrowser(port, timeoutMs = 10000) {
  const deadline = Date.now() + timeoutMs;
  let lastError = null;
  while (Date.now() < deadline) {
    try {
      return await chromium.connectOverCDP(`http://127.0.0.1:${port}`);
    } catch (err) {
      lastError = err;
      await sleep(250);
    }
  }
  throw lastError || new Error(`CDP did not become ready on port ${port}`);
}

async function launchStandaloneBrowserWithoutFocus(_args) {
  // ATTACH-ONLY. The soren_loop daemon is session-less (parented to launchd, no Aqua/GUI
  // session), and from that bootstrap namespace a freshly SPAWNED 2nd Chrome-for-Testing
  // always aborts on crashpad bootstrap (signal 6 / "bootstrap_check_in ... Permission
  // denied (1100)") — verified across every launch method: /usr/bin/open (never spawns),
  // open -g, launchctl asuser open, and Playwright chromium.launch with BOTH real and
  // isolated HOME (+ --crash-dumps-dir). The china bridge (soviet_local.mjs) only works
  // because it launches Chrome ONCE and keeps it alive for the whole session (its Chrome
  // has been up 4.7h); it never relaunches per game. soren91's runner is per-game, so it
  // cannot spawn its own Chrome here. Spawning anyway just churns SIGABRTs (an OBS-crash
  // risk), so we do NOT spawn. Instead ATTACH to a standalone Chrome that was prelaunched
  // in a real GUI session (e.g. a LaunchAgent / interactive shell) on the standalone CDP
  // port. If none is up, return null and the caller skips cleanly this cycle.
  if (process.platform !== 'darwin') return null;
  const port = Number.parseInt(process.env.SOREN91_STANDALONE_CDP_PORT || '', 10) || DEFAULT_STANDALONE_CDP_PORT;
  try {
    const browser = await chromium.connectOverCDP(`http://127.0.0.1:${port}`, { timeout: 4000 });
    console.log(`[main] attached to prelaunched standalone Chrome via CDP :${port}`);
    return browser;
  } catch {
    console.warn(`[main] no prelaunched standalone Chrome on CDP :${port}; skipping standalone this cycle (daemon cannot spawn a 2nd Chrome)`);
    return null;
  }
}

function clearSoren91ModeFlag() {
  try {
    unlinkSync(SOREN91_MODE_FLAG_FILE);
  } catch {}
}

function standaloneBrowserLaunchArgs(windowPosition) {
  return [
    `--window-size=${OUTPUT_WIDTH},${OUTPUT_HEIGHT}`,
    `--window-position=${windowPosition}`,
    '--hide-crash-restore-bubble',
    '--disable-session-crashed-bubble',
    '--disable-crash-reporter',
    '--disable-crashpad',
    '--no-first-run',
    '--no-default-browser-check',
    // Chrome for Testing が出す「自動テスト専用です…」帯 (infobar) を抑止。
    // 専用ウィンドウ運用ではこれが無いと配信画面の表示領域が削られる。
    // 本線 soviet_local.mjs と同じ (実測 CfT v145: --disable-infobars で消える /
    // --test-type は無効)。
    '--disable-infobars',
    '--password-store=basic',
    '--use-mock-keychain',
    '--disable-translate',
    '--autoplay-policy=no-user-gesture-required',
    'about:blank',
  ];
}

function isSoren91GameUrl(url) {
  return typeof url === 'string' && (
    url.includes('sorengame91') ||
    url.includes('play.unityroom.com')
  );
}

async function closeSharedSoren91Pages(browser, preferredPage = null) {
  const pagesToClose = [];
  const seen = new Set();

  if (preferredPage) {
    pagesToClose.push(preferredPage);
    seen.add(preferredPage);
  }

  for (const ctx of browser.contexts()) {
    for (const page of ctx.pages()) {
      if (seen.has(page)) continue;
      let url = '';
      try {
        url = page.url();
      } catch {}
      if (!isSoren91GameUrl(url)) continue;
      pagesToClose.push(page);
      seen.add(page);
    }
  }

  for (const page of pagesToClose) {
    try {
      if (!page.isClosed()) {
        await page.close({ runBeforeUnload: false });
      }
    } catch (err) {
      console.log(`[main] Failed to close soren91 shared tab: ${err.message}`);
    }
  }
}

async function cleanupRuntime(reason = 'normal') {
  if (cleanupPromise) {
    return cleanupPromise;
  }

  cleanupPromise = (async () => {
    if (shutdownTimer) {
      clearTimeout(shutdownTimer);
      shutdownTimer = null;
    }
    if (broadcastStateTimer) {
      clearInterval(broadcastStateTimer);
      broadcastStateTimer = null;
    }

    const browser = activeBrowser;
    const context = activeContext;
    const gamePage = activeGamePage;
    if (gamePage) canvasIO.close(gamePage);
    const isSharedMode = activeIsSharedMode;
    const ownsContext = activeOwnsContext;

    activeBrowser = null;
    activeContext = null;
    activeGamePage = null;
    activeIsSharedMode = false;
    activeOwnsContext = false;

    try { unlinkSync('tmp/in_game'); } catch {}
    try { unlinkSync(SOREN91_MAIN_PID_FILE); } catch {}
    try { unlinkSync(SOREN91_READY_FILE); } catch {}
    clearSoren91ModeFlag();

    // 停止フラグの所有権レコードから抜ける (未接続で終了する経路も含む)。
    muteFlagOwnerLeave();

    if (!browser) return;

    try {
      if (isSharedMode) {
        await setNormalGameLifecycle(browser, 'active').catch((err) => {
          console.log(`[main] Normal sorengame resume failed during ${reason}: ${err.message}`);
        });
        if (!ownsContext && gamePage && !gamePage.isClosed()) {
          try {
            await gamePage.close();
          } catch (err) {
            console.log(`[main] Preferred game tab close failed during ${reason}: ${err.message}`);
          }
        }
        if (ownsContext && context) {
          try {
            await context.close();
          } catch (err) {
            console.log(`[main] Shared context close failed during ${reason}: ${err.message}`);
          }
        } else {
          await closeSharedSoren91Pages(browser, gamePage);
        }
        // soren91 is a GUEST on soviet_local's shared Chrome (connected via
        // connectOverCDP). browser.close() on a CDP-connected browser closes
        // the whole Chrome — which kills soviet_local's page, leaving the local
        // game muted (its resume page.evaluate throws) and the bridge wedged.
        // Do NOT close the shared browser; just drop our CDP connection.
        console.log(`[main] Shared browser left running for owner (${reason}); soren91 detached.`);
      } else {
        await browser.close();
        console.log(`[main] Browser closed (${reason}).`);
      }
    } catch (err) {
      console.log(`[main] Browser cleanup failed during ${reason}: ${err.message}`);
    }
  })();

  return cleanupPromise;
}

// --- ゲーム番号管理 ---
function getNextGameNumber() {
  const files = existsSync(HISTORY_DIR) ? readdirSync(HISTORY_DIR) : [];
  const nums = files
    .filter(f => f.startsWith('game_') && f.endsWith('.jsonl'))
    .map(f => parseInt(f.match(/game_(\d+)/)?.[1] || '0', 10));
  return nums.length > 0 ? Math.max(...nums) + 1 : 1;
}

function parsePositiveInt(value) {
  const num = Number.parseInt(String(value), 10);
  return Number.isInteger(num) && num > 0 ? num : null;
}

function rankingCommentClaimPath(gameNumber) {
  return join(COMMENT_QUEUE_DIR, `soren91_ranking_comment_game_${String(gameNumber).padStart(4, '0')}.claim`);
}

function cleanupCompletedRankingCommentClaims() {
  const lastCommentedGame = readLastCommentedGameNumber();
  if (lastCommentedGame == null || !existsSync(COMMENT_QUEUE_DIR)) return;

  const keepRecent = Math.max(0, parsePositiveInt(process.env.SOREN91_RANKING_CLAIM_KEEP_RECENT) ?? 4);
  const cutoffGame = Math.max(0, lastCommentedGame - keepRecent);
  let removed = 0;
  for (const filename of readdirSync(COMMENT_QUEUE_DIR)) {
    const match = filename.match(/^soren91_ranking_comment_game_(\d+)\.claim$/u);
    if (!match) continue;
    const claimedGame = parsePositiveInt(match[1]);
    if (!claimedGame || claimedGame > cutoffGame) continue;
    try {
      unlinkSync(join(COMMENT_QUEUE_DIR, filename));
      removed += 1;
    } catch {}
  }
  if (removed > 0) {
    console.log(`[game] Cleaned ${removed} completed ranking comment claims (last=${lastCommentedGame}, keepRecent=${keepRecent})`);
  }
}

function readLastCommentedGameNumber() {
  if (!existsSync(SOREN91_LAST_COMMENTED_GAME_FILE)) return null;
  try {
    return parsePositiveInt(readFileSync(SOREN91_LAST_COMMENTED_GAME_FILE, 'utf-8').trim());
  } catch {
    return null;
  }
}

function claimRankingCommentGame(gameNumber, reason) {
  const n = parsePositiveInt(gameNumber);
  if (!n) {
    console.log(`[game] Ranking comment skipped: invalid game number (${gameNumber})`);
    return false;
  }

  if (rankingCommentQueuedGames.has(n) || rankingCommentInFlightGames.has(n)) {
    console.log(`[game] Ranking comment already queued/in-flight for game #${n} (${reason})`);
    return false;
  }

  const lastCommentedGame = readLastCommentedGameNumber();
  if (lastCommentedGame != null && lastCommentedGame >= n) {
    console.log(`[game] Ranking comment already completed for game #${n} (last=${lastCommentedGame}, ${reason})`);
    rankingCommentQueuedGames.add(n);
    return false;
  }

  const claimPath = rankingCommentClaimPath(n);
  try {
    writeFileSync(claimPath, JSON.stringify({
      gameNumber: n,
      reason,
      claimedAt: new Date().toISOString(),
      pid: process.pid,
    }, null, 2) + '\n', { flag: 'wx' });
    return true;
  } catch (err) {
    if (err?.code === 'EEXIST') {
      console.log(`[game] Ranking comment already claimed for game #${n} (${reason})`);
      rankingCommentQueuedGames.add(n);
      return false;
    }
    console.log(`[game] Ranking comment claim failed for game #${n} (${reason}): ${err.message}`);
    return false;
  }
}

function markRankingCommentGameCompleted(gameNumber) {
  const n = parsePositiveInt(gameNumber);
  if (!n) return;
  try {
    writeFileSync(SOREN91_LAST_COMMENTED_GAME_FILE, `${n}\n`);
  } catch (err) {
    console.log(`[game] Ranking comment completion marker failed for game #${n}: ${err.message}`);
  }
  releaseRankingCommentGameClaim(n);
  cleanupCompletedRankingCommentClaims();
}

function releaseRankingCommentGameClaim(gameNumber) {
  const n = parsePositiveInt(gameNumber);
  if (!n) return;
  try {
    unlinkSync(rankingCommentClaimPath(n));
  } catch {}
}

async function queueRankingCommentOnce(gameNumber, detectedRank, reason = 'post-game', allowFallback = false) {
  const n = parsePositiveInt(gameNumber);
  if (!n) {
    console.log(`[game] Ranking comment skipped: invalid game number (${gameNumber})`);
    return false;
  }

  const rankingImagePath = join('tmp/summaries', `ranking_${String(n).padStart(4, '0')}.png`);
  // allowFallback=true (実ラウンド終了の最終手段) のときは、順位/画像が無くても
  // generateRankingComment の設計済みフォールバック文 (「順位を確認できませんでした…」)
  // を生成・読み上げる。検出全滅でも決算コメントが無言にならないようにする。
  if (detectedRank == null && !existsSync(rankingImagePath) && !allowFallback) {
    console.log(`[game] Ranking comment deferred for game #${n}: no context yet (${reason})`);
    return false;
  }

  if (!claimRankingCommentGame(n, reason)) {
    return false;
  }

  rankingCommentInFlightGames.add(n);
  try {
    const { generateRankingComment } = await loadModule('./comment.mjs');
    const imagePath = existsSync(rankingImagePath) ? rankingImagePath : null;
    const comment = await generateRankingComment(imagePath, n, detectedRank);
    if (comment) {
      rankingCommentQueuedGames.add(n);
      markRankingCommentGameCompleted(n);
      return true;
    }
    releaseRankingCommentGameClaim(n);
  } catch (err) {
    releaseRankingCommentGameClaim(n);
    console.log(`[game] Ranking comment error for game #${n} (${reason}): ${err.message}`);
  } finally {
    rankingCommentInFlightGames.delete(n);
  }
  return false;
}

async function captureRankingTransitionBurst(page, gameNumber) {
  if (process.env.SOREN91_RANK_BURST === '0') return { detectedRank: null, rankingImagePath: null };

  const intervalMs = Math.max(50, Number(process.env.SOREN91_RANK_BURST_INTERVAL_MS || 150));
  const durationMs = Math.max(intervalMs, Number(process.env.SOREN91_RANK_BURST_DURATION_MS || 4500));
  const budget = probeBudget(durationMs, intervalMs);
  const frames = budget.frames;
  const prefix = `_rankburst_g${String(gameNumber).padStart(4, '0')}`;
  const rankingImagePath = join('tmp/summaries', `ranking_${String(gameNumber).padStart(4, '0')}.png`);
  const { detectRankingScreen } = await loadModule('./screenshot_analyzer.mjs');

  let bestIncompletePath = null;
  console.log(`[game] Ranking transition burst start: game #${gameNumber}, frames=${frames}, interval=${intervalMs}ms`);
  for (let i = 0; i < frames && budget.remaining() > 0; i++) {
    const framePath = join('tmp/summaries', `${prefix}_f${String(i + 1).padStart(2, '0')}.png`);
    try {
      await captureGameScreenshot(page, framePath, { timeoutMs: budget.remaining() });
      const rankResult = await detectRankingScreen(framePath);
      const taggedPath = join('tmp/summaries', `${prefix}_f${String(i + 1).padStart(2, '0')}_r${rankResult ?? 'null'}.png`);
      try { renameSync(framePath, taggedPath); } catch {}
      if (rankResult != null) {
        if (rankResult > 0) {
          try { copyFileSync(taggedPath, rankingImagePath); } catch {}
          console.log(`[game] Ranking transition burst detected: game #${gameNumber} rank=${rankResult} frame=${i + 1}`);
          return { detectedRank: rankResult, rankingImagePath };
        }
        bestIncompletePath = bestIncompletePath || taggedPath;
      }
    } catch (err) {
      console.log(`[game] Ranking transition burst frame error: ${err.message}`);
    }
    if (i + 1 < frames && budget.remaining() > 0) await sleep(budget.sleepMs());
  }

  if (bestIncompletePath && !existsSync(rankingImagePath)) {
    try { copyFileSync(bestIncompletePath, rankingImagePath); } catch {}
    console.log(`[game] Ranking transition burst found incomplete ranking candidate: game #${gameNumber}`);
    return { detectedRank: null, rankingImagePath };
  }

  console.log(`[game] Ranking transition burst ended without ranking screen: game #${gameNumber}`);
  return { detectedRank: null, rankingImagePath: null };
}

async function probeRankingImmediatelyAfterDrop(page, gameNumber, turn) {
  // Evaluate after dotenv even for direct node/main entry (not just the shell runner).
  if (!postDropProbeEnabled()) return { detectedRank: null, rankingImagePath: null };

  const intervalMs = Math.max(40, Number(process.env.SOREN91_RANK_POSTDROP_INTERVAL_MS || 75));
  const durationMs = Math.max(intervalMs, Number(process.env.SOREN91_RANK_POSTDROP_DURATION_MS || 1200));
  const budget = probeBudget(durationMs, intervalMs);
  const frames = budget.frames;
  const prefix = `_rankpostdrop_g${String(gameNumber).padStart(4, '0')}_t${String(turn).padStart(4, '0')}`;
  const rankingImagePath = join('tmp/summaries', `ranking_${String(gameNumber).padStart(4, '0')}.png`);
  const { detectRankingScreen } = await loadModule('./screenshot_analyzer.mjs');

  for (let i = 0; i < frames && budget.remaining() > 0; i++) {
    const framePath = join('tmp/summaries', `${prefix}_f${String(i + 1).padStart(2, '0')}.png`);
    try {
      await captureGameScreenshot(page, framePath, { timeoutMs: budget.remaining() });
      const rankResult = await detectRankingScreen(framePath);
      if (rankResult != null && rankResult > 0) {
        const taggedPath = join('tmp/summaries', `${prefix}_f${String(i + 1).padStart(2, '0')}_r${rankResult}.png`);
        try { renameSync(framePath, taggedPath); } catch {}
        try { copyFileSync(taggedPath, rankingImagePath); } catch {}
        console.log(`[game] Post-drop ranking detected: game #${gameNumber} turn=${turn} rank=${rankResult} frame=${i + 1}`);
        return { detectedRank: rankResult, rankingImagePath };
      } else {
        try { unlinkSync(framePath); } catch {}
      }
    } catch (err) {
      try { unlinkSync(framePath); } catch {}
      console.log(`[game] Post-drop ranking probe frame error: ${err.message}`);
    }
    if (i + 1 < frames && budget.remaining() > 0) await sleep(budget.sleepMs());
  }

  return { detectedRank: null, rankingImagePath: null };
}

function loadAudioGainMultiplier() {
  const raw = process.env.SOREN91_AUDIO_GAIN_MULTIPLIER;
  if (raw == null || raw === '') {
    return DEFAULT_AUDIO_GAIN_MULTIPLIER;
  }

  const value = Number.parseFloat(String(raw));
  if (Number.isFinite(value) && value >= 0) {
    return value;
  }

  console.log(`[config] Ignoring invalid SOREN91_AUDIO_GAIN_MULTIPLIER=${raw}`);
  return DEFAULT_AUDIO_GAIN_MULTIPLIER;
}

function loadChromeAudioOutputLabel() {
  return process.env.SOREN_CHROME_AUDIO_OUTPUT_LABEL || DEFAULT_CHROME_AUDIO_OUTPUT_LABEL;
}

async function grantSpeakerSelection(page, gameUrl) {
  try {
    const origin = new URL(gameUrl).origin;
    const cdpSession = await page.context().newCDPSession(page);
    await cdpSession.send('Browser.grantPermissions', {
      origin,
      permissions: ['speakerSelection', 'audioCapture'],
    });
    console.log(`[main] Granted speakerSelection for ${origin}`);
  } catch (err) {
    console.log(`[main] Failed to grant speakerSelection: ${err.message}`);
  }
}

async function installAudioOutputRouter(page, audioOutputLabel) {
  if (!audioOutputLabel) return;

  await page.addInitScript((label) => {
    globalThis.__soren91AudioOutputLabel = label;
    globalThis.__soren91AudioOutputDeviceId = '';
    globalThis.__soren91AudioOutputError = '';
    globalThis.__soren91AudioContexts = [];
    globalThis.__soren91SinkId = '';

    globalThis.__soren91ResolveSink = async (nextLabel = globalThis.__soren91AudioOutputLabel) => {
      if (!nextLabel || !navigator.mediaDevices?.enumerateDevices) return false;

      const devices = await navigator.mediaDevices.enumerateDevices();
      const target = devices.find(device =>
        device.kind === 'audiooutput' &&
        device.label &&
        device.label.toLowerCase().includes(String(nextLabel).toLowerCase())
      );
      if (!target) {
        globalThis.__soren91AudioOutputError = `audio output not found: ${nextLabel}`;
        return false;
      }

      globalThis.__soren91SinkId = target.deviceId;
      globalThis.__soren91AudioOutputDeviceId = target.deviceId;
      globalThis.__soren91AudioOutputError = '';
      return true;
    };
    globalThis.__soren91RouteAudioOutput = globalThis.__soren91ResolveSink;

    (async () => {
      for (let i = 0; i < 40 && !globalThis.__soren91SinkId; i += 1) {
        if (await globalThis.__soren91ResolveSink()) break;
        await new Promise(resolve => setTimeout(resolve, 500));
      }
    })();

    const OriginalAudioContext = globalThis.AudioContext || globalThis.webkitAudioContext;
    if (OriginalAudioContext && !globalThis.__soren91AudioOutputPatched) {
      const WrappedAudioContext = function(...args) {
        let ctx;
        try {
          const sinkId = globalThis.__soren91SinkId;
          const options = args[0] && typeof args[0] === 'object' ? args[0] : null;
          if (sinkId && (!options || !('sinkId' in options))) {
            ctx = new OriginalAudioContext(Object.assign({}, options || {}, { sinkId }));
          } else {
            ctx = new OriginalAudioContext(...args);
          }
        } catch (err) {
          try { ctx = new OriginalAudioContext(...args); }
          catch { ctx = new OriginalAudioContext(); }
          globalThis.__soren91AudioOutputError = err && err.message ? err.message : String(err);
        }
        globalThis.__soren91AudioContexts.push(ctx);
        return ctx;
      };
      WrappedAudioContext.prototype = OriginalAudioContext.prototype;
      globalThis.AudioContext = WrappedAudioContext;
      if (globalThis.webkitAudioContext) globalThis.webkitAudioContext = WrappedAudioContext;
      Object.defineProperty(globalThis, '__soren91AudioOutputPatched', {
        value: true,
        configurable: true,
      });
    }

    if (!globalThis.__soren91AudioOutputWatchdogInstalled) {
      globalThis.__soren91AudioOutputWatchdogInstalled = true;
      setInterval(() => {
        globalThis.__soren91ResolveSink?.().catch(err => {
          globalThis.__soren91AudioOutputError = err && err.message ? err.message : String(err);
        });
      }, 5000);
    }
  }, audioOutputLabel);
}

async function reportAudioOutputRoute(page, audioOutputLabel) {
  if (!audioOutputLabel) return;
  try {
    const audioRoute = await page.evaluate(async (label) => {
      const routed = await globalThis.__soren91RouteAudioOutput?.(label);
      return {
        routed: Boolean(routed),
        label,
        deviceId: globalThis.__soren91AudioOutputDeviceId || '',
        error: globalThis.__soren91AudioOutputError || '',
        contexts: Array.isArray(globalThis.__soren91AudioContexts) ? globalThis.__soren91AudioContexts.length : 0,
      };
    }, audioOutputLabel);
    console.log('[main] Chrome audio route:', JSON.stringify(audioRoute));
  } catch (err) {
    console.log(`[main] Failed to route Chrome audio: ${err.message}`);
  }
}

async function installRenderFrameLimiter(page) {
  if (GAME_RENDER_FPS_LIMIT <= 0) return;
  await page.addInitScript(installAnimationFrameLimit, { renderFps: GAME_RENDER_FPS_LIMIT });
}

async function installAudioGainLimiter(page, multiplier) {
  if (!Number.isFinite(multiplier) || multiplier < 0) {
    return;
  }

  await page.addInitScript(({ multiplierValue }) => {
    const gainMultiplier = Number(multiplierValue);
    if (!Number.isFinite(gainMultiplier) || gainMultiplier < 0) {
      return;
    }

    const AudioNodeCtor = globalThis.AudioNode;
    if (AudioNodeCtor?.prototype && typeof AudioNodeCtor.prototype.connect === 'function') {
      const originalConnect = AudioNodeCtor.prototype.connect;

      const ensureMasterGain = (ctx) => {
        if (!ctx.__soren91MasterGain) {
          const masterGain = ctx.createGain();
          masterGain.gain.value = gainMultiplier;
          originalConnect.call(masterGain, ctx.destination);
          Object.defineProperty(ctx, '__soren91MasterGain', {
            value: masterGain,
            configurable: true,
          });
        } else if (ctx.__soren91MasterGain?.gain) {
          ctx.__soren91MasterGain.gain.value = gainMultiplier;
        }
        return ctx.__soren91MasterGain;
      };

      if (!globalThis.__soren91AudioGainPatched) {
        AudioNodeCtor.prototype.connect = function patchedConnect(destination, ...args) {
          try {
            if (destination && this?.context && destination === this.context.destination) {
              const masterGain = ensureMasterGain(this.context);
              return originalConnect.call(this, masterGain, ...args);
            }
          } catch (_) {
            // Fall through to the native connect path.
          }
          return originalConnect.call(this, destination, ...args);
        };

        Object.defineProperty(globalThis, '__soren91AudioGainPatched', {
          value: true,
          configurable: true,
        });
      }
    }

    const applyMediaVolume = (elem) => {
      try {
        if (elem && typeof elem.volume === 'number' && elem.volume > gainMultiplier) {
          elem.volume = gainMultiplier;
        }
      } catch (_) {
        // Ignore media volume failures and keep gameplay alive.
      }
    };

    const sweepMedia = () => {
      try {
        document.querySelectorAll('audio,video').forEach(applyMediaVolume);
      } catch (_) {
        // Ignore missing DOM during early boot.
      }
    };

    if (typeof HTMLMediaElement === 'function' && !globalThis.__soren91MediaPlayPatched) {
      const originalPlay = HTMLMediaElement.prototype.play;
      HTMLMediaElement.prototype.play = function patchedPlay(...args) {
        applyMediaVolume(this);
        return originalPlay.apply(this, args);
      };
      Object.defineProperty(globalThis, '__soren91MediaPlayPatched', {
        value: true,
        configurable: true,
      });
    }

    const installObserver = () => {
      if (globalThis.__soren91MediaObserverInstalled || !document.documentElement) {
        return;
      }
      const observer = new MutationObserver(() => sweepMedia());
      observer.observe(document.documentElement, { childList: true, subtree: true });
      Object.defineProperty(globalThis, '__soren91MediaObserverInstalled', {
        value: true,
        configurable: true,
      });
    };

    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', () => {
        sweepMedia();
        installObserver();
      }, { once: true });
    } else {
      sweepMedia();
      installObserver();
    }

    globalThis.addEventListener('load', () => sweepMedia(), { once: true });
    globalThis.__soren91AudioGainMultiplier = gainMultiplier;
  }, { multiplierValue: multiplier });
}

/**
 * 共有ブラウザ接続を試行 (CDP経由)
 * SOREN91_SHARED_BROWSER=1 の場合のみ有効
 * 失敗時は null を返し、呼び出し元で単独起動にフォールバック
 */
async function connectToSharedBrowser() {
  if (process.env.SOREN91_SHARED_BROWSER !== '1') return null;

  // Issue #303 Phase 1: remote CDP (OCI bot -> Tailscale -> macOS Chrome).
  // SOREN91_REMOTE_CDP_URL set => connect there instead of the local shared
  // browser. Unset => existing local path unchanged (backward compatible).
  // The remote host owns the window geometry (content calibrated to the
  // stream output size), so the bot must not resize the viewport there.
  const remoteUrl = (process.env.SOREN91_REMOTE_CDP_URL || '').trim();
  if (remoteUrl) {
    try {
      console.log(`[main] Connecting to remote CDP browser at ${remoteUrl}...`);
      const browser = await chromium.connectOverCDP(remoteUrl);
      console.log('[main] Connected to remote CDP browser');
      return browser;
    } catch (e) {
      console.log(`[main] Remote CDP connection failed at ${remoteUrl}: ${e.message}`);
      return null;
    }
  }

  const __dirname = dirname(fileURLToPath(import.meta.url));
  const cdpEndpointFile = join(__dirname, '..', 'tmp', 'cdp_endpoint.json');
  const cdpPort = Number.parseInt(process.env.SOREN_CDP_PORT || '', 10) || DEFAULT_SHARED_CDP_PORT;
  const fallbackUrl = `http://127.0.0.1:${cdpPort}`;
  const candidateUrls = [];
  let endpointPidAlive = true;

  if (existsSync(cdpEndpointFile)) {
    try {
      const endpoint = JSON.parse(readFileSync(cdpEndpointFile, 'utf-8'));
      if (endpoint?.url) candidateUrls.push(endpoint.url);
      if (endpoint?.pid) {
        try {
          execSync(`kill -0 ${endpoint.pid}`, { stdio: 'ignore' });
        } catch {
          endpointPidAlive = false;
          console.log(`[main] CDP endpoint writer PID ${endpoint.pid} is not alive; trying browser port directly`);
        }
      }
    } catch (e) {
      console.log(`[main] Failed to parse CDP endpoint file: ${e.message}`);
    }
  } else {
    console.log('[main] CDP endpoint file not found; trying shared browser port directly');
  }

  if (!candidateUrls.includes(fallbackUrl)) {
    candidateUrls.push(fallbackUrl);
  }

  for (const url of candidateUrls) {
    try {
      console.log(`[main] Connecting to shared browser at ${url}...`);
      const browser = await chromium.connectOverCDP(url);
      console.log('[main] Connected to shared browser via CDP');
      return browser;
    } catch (e) {
      console.log(`[main] CDP connection failed at ${url}: ${e.message}`);
      if (url !== fallbackUrl && !endpointPidAlive) {
        try { unlinkSync(cdpEndpointFile); } catch {}
      }
    }
  }

  console.log('[main] Shared browser unavailable, falling back to standalone browser');
  return null;
}

// True when the bot drives a remote (Mac host) browser whose window
// geometry is owned by that host: viewport resizes are skipped so the
// host's calibration (content == stream output size) is never undone.
function remoteBrowserOwnsViewport() {
  return (process.env.SOREN91_REMOTE_CDP_URL || '').trim() !== '';
}

function chooseSharedBrowserContext(browser) {
  const contexts = browser.contexts();
  if (contexts.length === 0) return null;

  const withLocalPage = contexts.find(ctx =>
    ctx.pages().some(page => {
      const url = page.url();
      return url.startsWith('http://localhost:') || url.startsWith('http://127.0.0.1:');
    })
  );
  if (withLocalPage) return withLocalPage;

  const withAnyPage = contexts.find(ctx => ctx.pages().length > 0);
  return withAnyPage || contexts[0];
}

function chooseSharedBrowserAnchorPage(context) {
  const pages = context.pages();
  if (pages.length === 0) return null;

  const localPage = pages.find(page => {
    const url = page.url();
    return url.startsWith('http://localhost:') || url.startsWith('http://127.0.0.1:');
  });
  return localPage || pages[0];
}

async function openSharedBrowserTab(context, anchorPage = null) {
  if (anchorPage && !anchorPage.isClosed()) {
    try {
      const popupPromise = context.waitForEvent('page', { timeout: 5000 });
      await anchorPage.evaluate(() => {
        window.open('about:blank', '_blank');
      });
      const page = await popupPromise;
      await page.waitForLoadState('domcontentloaded', { timeout: 5000 }).catch(() => {});
      return page;
    } catch (err) {
      console.log(`[main] Failed to open shared browser tab from anchor page: ${err.message}`);
    }
  }

  return await context.newPage();
}

async function gotoGamePageWithRecovery({ page, context, gameUrl, isSharedMode, ownsContext, audioGainMultiplier, audioOutputLabel, anchorPage = null }) {
  try {
    await page.goto(gameUrl, { waitUntil: 'domcontentloaded', timeout: 30000 });
    return page;
  } catch (err) {
    if (!isSharedMode || ownsContext || !String(err?.message || '').includes('net::ERR_ABORTED')) {
      throw err;
    }

    console.log('[main] Shared tab navigation aborted; retrying with a fresh CDP tab');
    try {
      if (!page.isClosed()) await page.close({ runBeforeUnload: false });
    } catch (closeErr) {
      console.log(`[main] Failed to close aborted shared tab: ${closeErr.message}`);
    }

    const retryAnchorPage = anchorPage && !anchorPage.isClosed()
      ? anchorPage
      : chooseSharedBrowserAnchorPage(context);
    const retryPage = await openSharedBrowserTab(context, retryAnchorPage);
    activeGamePage = retryPage;
    if (!remoteBrowserOwnsViewport()) {
      try {
        await retryPage.setViewportSize({ width: OUTPUT_WIDTH, height: OUTPUT_HEIGHT });
      } catch {}
    }
    await installRenderFrameLimiter(retryPage);
    await installAudioGainLimiter(retryPage, audioGainMultiplier);
    if (audioOutputLabel) await grantSpeakerSelection(retryPage, gameUrl);
    await installAudioOutputRouter(retryPage, audioOutputLabel);
    await retryPage.route('**/*play.unityroom.com/**', async route => {
      if (route.request().resourceType() === 'document') {
        const response = await route.fetch();
        let body = await response.text();
        body = body.replace(
          '.then((unityInstance) => {',
          '.then((unityInstance) => { window.__unityInstance = unityInstance;'
        );
        await route.fulfill({ response, body });
        console.log('[main] HTML intercepted, unityInstance hook injected');
      } else {
        await route.continue();
      }
    });
    await retryPage.goto(gameUrl, { waitUntil: 'domcontentloaded', timeout: 30000 });
    return retryPage;
  }
}

// --- メイン ---
async function main() {
  console.log('[main] 同志AI 起動...');
  const audioGainMultiplier = loadAudioGainMultiplier();
  const audioOutputLabel = process.platform === 'linux' && process.env.SOREN_STREAM_BACKEND === 'ffmpeg'
    ? ''
    : loadChromeAudioOutputLabel();
  console.log(`[main] soren91 audio gain multiplier=${audioGainMultiplier}`);
  console.log(`[main] soren91 Chrome audio output label=${audioOutputLabel}`);
  try {
    writeFileSync(SOREN91_MAIN_PID_FILE, String(process.pid));
  } catch (err) {
    console.log(`[main] Failed to write main pid file: ${err.message}`);
  }

  // soren91 モード開始フラグを立てる
  // say_enqueue.sh はこのフラグがある場合、古い soren91:ranking_comment の再生をスキップする
  try {
    writeFileSync(SOREN91_MODE_FLAG_FILE, String(Date.now()));
    console.log('[main] soren91 mode flag set');
  } catch (err) {
    console.log(`[main] Failed to set soren91 mode flag: ${err.message}`);
  }
  cleanupCompletedRankingCommentClaims();

  // 停止フラグの所有権レコードに owner として参加 (browser 接続前に join する)。
  muteFlagOwnerJoin();

  // Step 1: トップページHTMLからゲームURLを取得
  console.log('[main] Fetching game URL...');
  const gameUrl = await fetchGameUrl();
  console.log('[main] Game URL:', gameUrl);

  // Step 2: 非headless でゲームURLだけを開く (広告なし)
  // 共有ブラウザ接続を試行、失敗なら従来の単独起動
  const sharedBrowser = await connectToSharedBrowser();
  const isSharedMode = sharedBrowser != null;
  const isolateSharedContext = isSharedMode && process.env.SOREN91_SHARED_ISOLATED_CONTEXT === '1';
  const standaloneWindowPosition = process.env.SOREN91_STANDALONE_WINDOW_POSITION || '2400,1200';
  const launchArgs = standaloneBrowserLaunchArgs(standaloneWindowPosition);
  // Standalone (non-shared) = a 2nd Chrome-for-Testing instance. Launch it via
  // macOS `open -g` (LaunchServices) inside launchStandaloneBrowserWithoutFocus so
  // it registers in the GUI session and doesn't SIGABRT from the soren_loop daemon.
  const noFocusStandaloneBrowser = sharedBrowser ? null : await launchStandaloneBrowserWithoutFocus(launchArgs).catch(err => {
    console.log(`[main] standalone open -g launch threw: ${err.message}`);
    return null;
  });
  // Do NOT fall back to chromium.launch() here. From the soren_loop daemon context a
  // direct Playwright Chrome launch SIGABRTs on crashpad bootstrap_check_in (Permission
  // denied 1100) and surfaces later at newContext/newPage — it produced a 184-SIGABRT
  // storm that risks crashing OBS. `open -g` (LaunchServices/GUI session) is the only
  // launch path that works from the daemon, and it is intermittent, so on failure we
  // exit cleanly and let the runner retry open -g rather than crash-looping.
  const browser = sharedBrowser || noFocusStandaloneBrowser;
  if (!browser) {
    throw new Error('standalone Chrome did not come up via open -g (LaunchServices); skipping this attempt, runner will retry');
  }
  let context = null;
  let ownsContext = false;
  if (isSharedMode) {
    context = isolateSharedContext ? null : chooseSharedBrowserContext(browser);
    if (context) {
      console.log('[main] Running in shared browser mode (existing context/new tab)');
    } else {
      console.log('[main] Creating isolated context in shared browser (separate cookies/storage)');
      context = await browser.newContext({
        viewport: { width: OUTPUT_WIDTH, height: OUTPUT_HEIGHT },
        locale: 'ja-JP',
        timezoneId: 'Asia/Tokyo',
      });
      ownsContext = true;
    }
  } else {
    context = await browser.newContext({
      viewport: { width: OUTPUT_WIDTH, height: OUTPUT_HEIGHT },
      locale: 'ja-JP',
      timezoneId: 'Asia/Tokyo',
    });
    ownsContext = true;
  }
  if (isSharedMode) {
    console.log(`[main] Shared browser contexts=${browser.contexts().length}`);
  }

  activeBrowser = browser;
  activeContext = context;
  activeIsSharedMode = isSharedMode;
  activeOwnsContext = ownsContext;

  let gamePage = null;
  try {
    if (isSharedMode && !ownsContext) {
      console.log('[main] Closing stale soren91 shared tabs before launch...');
      await closeSharedSoren91Pages(browser);
    }

    // ゲームURLに直接遷移 + HTML intercept で unityInstance 取得
    const anchorPage = (isSharedMode && !ownsContext)
      ? chooseSharedBrowserAnchorPage(context)
      : null;
    gamePage = (isSharedMode && !ownsContext)
      ? await openSharedBrowserTab(context, anchorPage)
      : await context.newPage();
    if (isSharedMode && !remoteBrowserOwnsViewport()) {
      try {
        await gamePage.setViewportSize({ width: OUTPUT_WIDTH, height: OUTPUT_HEIGHT });
      } catch {}
    }
    activeGamePage = gamePage;
    await installRenderFrameLimiter(gamePage);
    await installAudioGainLimiter(gamePage, audioGainMultiplier);
    if (audioOutputLabel) await grantSpeakerSelection(gamePage, gameUrl);
    await installAudioOutputRouter(gamePage, audioOutputLabel);
    await gamePage.route('**/*play.unityroom.com/**', async route => {
      if (route.request().resourceType() === 'document') {
        const response = await route.fetch();
        let body = await response.text();
        body = body.replace(
          '.then((unityInstance) => {',
          '.then((unityInstance) => { window.__unityInstance = unityInstance;'
        );
        await route.fulfill({ response, body });
        console.log('[main] HTML intercepted, unityInstance hook injected');
      } else {
        await route.continue();
      }
    });
    gamePage = await gotoGamePageWithRecovery({
      page: gamePage,
      context,
      gameUrl,
      isSharedMode,
      ownsContext,
      audioGainMultiplier,
      audioOutputLabel,
      anchorPage,
    });
    // Do not explicitly reveal loading/unstyled pages. Presentation is committed
    // only after the stage and the first inline-rail state have rendered below.

    // Unity canvas ロード待機
    console.log('[main] Waiting for Unity canvas...');
    await gamePage.waitForSelector('canvas', { timeout: 60000 });
    console.log('[main] Canvas found, waiting for Unity to fully load...');
    await reportAudioOutputRoute(gamePage, audioOutputLabel);
    // Unityロード完了をポーリングで待つ (ローディングバーが非表示になるまで)
    for (let i = 0; i < 60; i++) {
      await sleep(1000);
      const loaded = await gamePage.evaluate(() => {
        const bar = document.getElementById('unity-loading-bar');
        return !bar || bar.style.display === 'none';
      });
      if (loaded) {
        console.log(`[main] Unity loaded after ${i + 1}s`);
        break;
      }
    }
    await sleep(3000); // 追加バッファ

    const stageInfo = await installDirectGameStage(gamePage, DIRECT_OVERLAY_CONFIG, {
      drawBufferWidth: VIEWPORT_WIDTH,
      drawBufferHeight: VIEWPORT_HEIGHT,
    });
    if (!remoteBrowserOwnsViewport()) {
      // Remote-Mac capture must stay game-only (see DIRECT_OVERLAY_CONFIG):
      // the VM owns the rails, so never inline the live broadcast overlay
      // into the page the Mac streams.
      // Seed state before iframe scripts run, avoiding their fallback HTTP fetch
      // against the public game origin and a first render with empty/blue rails.
      await startInlineBroadcastState(gamePage);
      await installInlineDirectBroadcastOverlay(gamePage, DIRECT_OVERLAY_CONFIG);
      // Fail-open: a rail render stall must delay the corner, not cancel it.
      try {
        await waitForInlineRails(gamePage, DIRECT_OVERLAY_CONFIG);
        console.log('[main] Inline rails rendered first state (presentation ready)');
      } catch (err) {
        console.log(`[main] Inline rail readiness wait skipped: ${err.message.split('\n')[0]}`);
      }
      await revealStagePanels(gamePage, DIRECT_OVERLAY_CONFIG);
    }
    recordDirectOverlayRuntimeEvidence(DIRECT_OVERLAY_IMPLEMENTATION_SOURCE);
    console.log(`[main] Shared game stage installed: ${JSON.stringify(stageInfo)}`);

    await fullscreenBrowserWindow(gamePage);
    if (process.env.SOREN91_BRING_TO_FRONT === '1') {
      await gamePage.bringToFront();
      console.log('[main] Soren91 prepared page brought to front for VM game switch');
    }

    // タイトル画面: 名前入力 + PLAY
    await handleTitleScreen(gamePage);
    // ready前の通常ゲームはまだ放送中の映像なので、準備中に凍結して
    // 真っ黒/静止画へしない。代替画面の入力完了後にだけ停止する。
    if (isSharedMode) {
      await setNormalGameLifecycle(browser, 'frozen').catch((err) => {
        console.log(`[main] Normal sorengame freeze before ready failed: ${err.message}`);
      });
    }
    writeFileSync(SOREN91_READY_FILE, new Date().toISOString() + '\n');
    console.log('[main] Soren91 ready marker written');

    // 保持ポリシー: コーナー起動時に、直近 N 日 (既定3日) より古い試合ログ/スクショを
    // 掃除する。改善フローの成否に依存せずディスクを有界にするための安全弁。
    try {
      const { cleanupRetention } = await import(new URL('./cleanup_retention.mjs', import.meta.url).href);
      cleanupRetention({
        runtimeDir: process.cwd(),
        days: Number.parseInt(process.env.SOREN91_RETENTION_DAYS || '3', 10),
        log: (msg) => console.log(`[main] ${msg}`),
      });
    } catch (err) {
      console.log(`[main] retention cleanup skipped: ${err.message}`);
    }

    // ゲームボード表示を待ってからキャリブレーション
    // 最初は仮キャリブレーション (全画面) で待機→ボード検出後に再キャリブレーション
    const calMod = await loadModule('./calibration.mjs');
    let calibration = calMod.loadCalibration();
    if (!calibration) {
      // 仮キャリブレーション: 全画面をボードとして扱う
      calibration = {
        screen: { width: VIEWPORT_WIDTH, height: VIEWPORT_HEIGHT },
        board: { left: 0, right: VIEWPORT_WIDTH - 1, top: 0, bottom: VIEWPORT_HEIGHT - 1, width: VIEWPORT_WIDTH - 1, height: VIEWPORT_HEIGHT - 1 },
        dropArea: { pixelLeft: Math.round(VIEWPORT_WIDTH * 91 / 1280), pixelRight: Math.round(VIEWPORT_WIDTH * 1188 / 1280) },
        timestamp: new Date().toISOString(),
        provisional: true,
      };
      console.log('[main] Using provisional calibration (full screen)');
    }

    // ゲームループ開始
    let gameNumber = getNextGameNumber();
    console.log(`[main] Starting game #${gameNumber}`);

    await gameLoop(gamePage, calibration, gameNumber);

  } catch (err) {
    console.error('[main] Fatal error:', err.message);
  } finally {
    await cleanupRuntime('main-finally');
  }
}

/**
 * タイトル画面で名前を入力してPLAYを押す
 * Unity canvas内のUI要素なので、ピクセル座標でクリック+キー入力
 */
async function handleTitleScreen(page) {
  console.log('[main] Handling title screen...');

  const canvas = await page.$('canvas');
  if (!canvas) throw new Error('Canvas not found on title screen');
  const box = await canvas.boundingBox();
  if (!box) throw new Error('Canvas bounding box not available');

  // スクリーンショットで状態確認
  await captureGameScreenshot(page, join(SCREENSHOT_DIR, 'title.png'));

  // 名前入力欄をクリック (canvas座標 x=630, y=560 付近)
  const nameFieldX = box.x + box.width * (630 / 1280);
  const nameFieldY = box.y + box.height * (560 / 720);

  console.log(`[main] Clicking name field at (${nameFieldX.toFixed(0)}, ${nameFieldY.toFixed(0)})`);
  await clickCanvasPoint(page, nameFieldX, nameFieldY, 'name field');
  await sleep(500);

  // 既存テキストを全選択して削除
  await page.keyboard.press('Control+a');
  await sleep(200);
  await page.keyboard.press('Delete');
  await sleep(200);

  // ASCII名を1文字ずつキー入力 (Unity WebGLはkeyboard.pressのみ対応)
  console.log(`[main] Typing player name: ${PLAYER_NAME}`);
  for (const ch of PLAYER_NAME) {
    if (ch === '_') {
      await page.keyboard.press('Shift+Minus');
    } else if (ch === ':') {
      await page.keyboard.press('Shift+Semicolon');
    } else if (/[a-zA-Z0-9]/.test(ch)) {
      await page.keyboard.press(ch);
    } else {
      // その他の記号はdispatchEventで送信
      await page.evaluate((c) => {
        const canvas = document.querySelector('canvas');
        canvas.dispatchEvent(new KeyboardEvent('keypress', { key: c, charCode: c.charCodeAt(0), bubbles: true }));
      }, ch);
    }
    await sleep(60);
  }
  await sleep(500);

  // スクリーンショットで入力確認
  await captureGameScreenshot(page, join(SCREENSHOT_DIR, 'title_named.png'));

  // PLAYボタンをクリック (入力欄の下)
  const playButtonX = box.x + box.width * (630 / 1280);
  const playButtonY = box.y + box.height * (645 / 720);

  console.log(`[main] Clicking PLAY button at (${playButtonX.toFixed(0)}, ${playButtonY.toFixed(0)})`);
  await clickCanvasPoint(page, playButtonX, playButtonY, 'PLAY button');
  await sleep(2000);

  console.log('[main] Title screen done, game should be starting...');
}

async function clickCanvasPoint(page, x, y, label = 'canvas point') {
  const timeoutMs = Number(process.env.SOREN91_CLICK_TIMEOUT_MS || 2500);
  try {
    await Promise.race([
      page.mouse.click(x, y),
      sleep(timeoutMs).then(() => {
        throw new Error(`page.mouse.click timeout after ${timeoutMs}ms`);
      }),
    ]);
    return;
  } catch (err) {
    console.log(`[main] Mouse click fallback for ${label}: ${err.message}`);
  }

  const session = await page.context().newCDPSession(page);
  try {
    await session.send('Input.dispatchMouseEvent', {
      type: 'mousePressed',
      x,
      y,
      button: 'left',
      clickCount: 1,
    });
    await sleep(80);
    await session.send('Input.dispatchMouseEvent', {
      type: 'mouseReleased',
      x,
      y,
      button: 'left',
      clickCount: 1,
    });
  } finally {
    await session.detach().catch(() => {});
  }
}

async function recoverFromConnectionError(page) {
  const canvas = await page.$('canvas');
  if (!canvas) throw new Error('Canvas not found on connection error screen');
  const box = await canvas.boundingBox();
  if (!box) throw new Error('Canvas bounding box not available');

  const okX = box.x + Math.floor(box.width * 0.5);
  const okY = box.y + Math.floor(box.height * 0.515);
  console.log(`[main] Clicking connection error OK at (${okX.toFixed(0)}, ${okY.toFixed(0)})`);
  await page.mouse.click(okX, okY);
  await sleep(1500);

  try {
    await handleTitleScreen(page);
  } catch (err) {
    console.log(`[main] Title re-entry after connection error failed: ${err.message}; reloading`);
    await page.reload({ waitUntil: 'domcontentloaded', timeout: 30000 });
    await page.waitForSelector('canvas', { timeout: 60000 });
    await sleep(3000);
    await handleTitleScreen(page);
  }
}

/**
 * トップページHTMLからゲームURLを取得する。
 * URL抽出だけに headless Chromium を起動すると、macOS の Mach port 権限で落ちることがある。
 */
async function fetchGameUrl() {
  const response = await fetch(GAME_URL, {
    headers: {
      'accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
      'accept-language': 'ja,en-US;q=0.9,en;q=0.8',
      'user-agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36',
    },
  });
  if (!response.ok) {
    throw new Error(`Game URL page fetch failed: HTTP ${response.status}`);
  }

  const html = await response.text();
  const match = html.match(/(?:src|href)=["']([^"']*play\.unityroom\.com[^"']*)["']/i);
  if (!match?.[1]) throw new Error('Game URL not found on page');
  return new URL(match[1].replace(/&amp;/g, '&'), GAME_URL).href;
}

/**
 * メインゲームループ
 */
async function gameLoop(page, calibration, gameNumber) {
  let historyFile = join(HISTORY_DIR, `latest_${String(gameNumber).padStart(4, '0')}.jsonl`);
  // A (re)started process always resets turn/session state to zero, so a
  // pre-existing latest_N left by the previous process is a different logical
  // session. Move it aside as abandoned evidence (never append turn=0 onto
  // it) so the completed game_N history stays a single contiguous session.
  // Direct main.mjs launches bypass the runner-level archival in
  // run_player_loop.sh; gameplay decision logic is untouched.
  try {
    const archived = archiveLatestHistory(HISTORY_DIR, gameNumber);
    if (archived) {
      console.log(`[game] Archived pre-existing partial history before session start: ${archived} (game #${gameNumber} starts fresh)`);
    }
  } catch (err) {
    console.log(`[game] Refusing session start: pre-existing history for game #${gameNumber} is unsafe (${err.message})`);
    throw err;
  }
  let currentStrategySnapshot = snapshotCurrentStrategyForGame(gameNumber);
  let turn = 0;
  let lastDropTime = -Infinity;
  const latency = new LoopMetrics({
    write: value => writeMetricsAtomically('tmp/state/soren91_loop_metrics.json', value),
  });
  // Bounded escape for a persistent recognition hold (docich#414).
  const holdEscape = createHoldEscapePolicy(process.env);
  const boardMovingEscape = createBoardMovingEscapePolicy(process.env);
  const loopCounters = {
    strategyHolds: 0,
    recognitionHoldSwaps: 0,
    recognitionFallbackDrops: 0,
    boardMovingEscapes: 0,
  };
  const resetLoopCounters = () => {
    for (const key of Object.keys(loopCounters)) loopCounters[key] = 0;
  };
  let lossOverlaySkipLogged = false;
  // Bounded recovery probe for a connection-error dialog that the analyzer
  // still reads as a low-confidence DROP (see observation_guard).
  const connectionErrorProbe = createConnectionErrorProbe({
    limit: unknownFrameLimit(process.env),
  });
  let consecutiveErrors = 0;
  let waitingLogged = false;
  let waitingCount = 0;
  let roundEnded = false;
  let holdUsedThisTurn = false;
  let lastKnownRank = null;
  let rankingDetected = false;
  let roundResultConfirmed = false;
  let rankingBurstCaptured = false;
  let pendingGameOver = null;
  let midgameCommentSent = false;
  let roundStartedAt = null;
  let startBeatSent = false;
  let pinchBeatSent = false;
  let awaitingFreshRoundAfterResult = false;
  let interRoundWaitingSeen = false;


  // Shared connection-error recovery: the WAITING/GAMEOVER branch probes every
  // waiting frame, and a persistent unrecognized frame (below) probes too, so
  // both paths must abandon the partial game and re-enter the title identically.
  const recoverAbandonedGame = async (logLine) => {
    console.log(logLine);
    await recoverFromConnectionError(page);
    if (turn > 0 || existsSync(historyFile)) {
      // Abandoned partials stay available as retained evidence under the
      // normal retention window instead of being silently deleted.
      // Turn/gameNumber reset below is unchanged (gameplay untouched).
      try {
        const archived = archiveLatestHistory(HISTORY_DIR, gameNumber);
        if (archived) {
          console.log(`[game] Abandoned partial history preserved: ${archived} (game #${gameNumber})`);
        }
      } catch (err) {
        console.log(`[game] Partial history archival failed for game #${gameNumber}: ${err.message}`);
      }
      gameNumber++;
      historyFile = join(HISTORY_DIR, `latest_${String(gameNumber).padStart(4, '0')}.jsonl`);
      currentStrategySnapshot = snapshotCurrentStrategyForGame(gameNumber);
      holdEscape.reset(); // Bounded per round: a new round starts fresh.
      console.log(`[game] Next round strategy fixed after reconnect: game=#${gameNumber}, hash=${currentStrategySnapshot.strategyHash}`);
    }
    turn = 0;
    lastKnownRank = null;
    rankingDetected = false;
    roundResultConfirmed = false;
    roundEnded = false;
    waitingCount = 0;
    waitingLogged = false;
    holdUsedThisTurn = false;
    midgameCommentSent = false;
    roundStartedAt = null;
    startBeatSent = false;
    pinchBeatSent = false;
    connectionErrorProbe.reset();
    resetLoopCounters();
    await sleep(1000);
  };

  console.log('[game] Game loop started');
  try { writeFileSync('tmp/in_game', String(gameNumber)); } catch {}
  console.log(`[game] Round strategy fixed: game=#${gameNumber}, hash=${currentStrategySnapshot.strategyHash}`);

  // C: ビート実況 (開始/ピンチ) 用に comment.mjs を一度だけ読み込む
  let commentMod = null;
  try { commentMod = await loadCommentModule(); } catch (err) { console.log(`[game] comment module load failed: ${err.message}`); }

  while (true) {
    latency.begin(gameNumber, turn);
    let loopOutcome = 'observe';
    let gameoverDetectedThisTurn = false;
    try {
      const spawnWait = DROP_OBSERVATION_DELAY_MS - (performance.now() - lastDropTime);
      if (spawnWait > 0) await latency.measure('cooldown', () => sleep(spawnWait));
      // One gameplay-loop attempt starts here. The state-check interval below is
      // a cadence FLOOR measured from this point, not a wait added on top of the
      // work: one remote capture already costs seconds, so sleeping the whole
      // POLL_INTERVAL_MS after it only inflates the drop interval.
      const iterationStartedAt = performance.now();
      if (existsSync('tmp/stop')) {
        if (pendingGameOver) await pendingGameOver;
        console.log('[game] Stop requested, exiting main loop');
        return;
      }

      // Observe during cooldown; never carry an early frame across a long sleep to input.
      // スクリーンショット取得
      const screenshotPath = join(SCREENSHOT_DIR, `turn_${String(turn).padStart(4, '0')}.${SCREENSHOT_EXTENSION}`);
      const observation = await latency.measure('capture', () => captureGameScreenshot(page, screenshotPath));

      // 盤面解析
      const boardState = await latency.measure('analyze', async () => {
        const { analyzeScreenshot } = await loadModule('./screenshot_analyzer.mjs');
        return analyzeScreenshot(screenshotPath, calibration);
      });
      latency.observe(boardState);
      connectionErrorProbe.observe(boardState.perception);
      const rejectedReason = rejectedFrameReason(boardState.state, boardState.perception?.reason);
      if (rejectedReason) {
        try {
          saveRejectedFrame({
            enabled: REJECTED_FRAME_DIAGNOSTICS_ENABLED,
            game: gameNumber,
            turn,
            sessionId: latency.profileSession,
            reason: rejectedReason,
            observation,
            boardConfidence: boardState.confidence,
            currentPieceConfidence: boardState.next?.confidence,
          });
        } catch {
          // Best-effort diagnostics must never alter the gameplay observation loop.
        }
      }
      // ランク追跡
      if (boardState.rank != null) lastKnownRank = boardState.rank;
      console.log(`[game] Turn ${turn}: state=${boardState.state}, pieces=${boardState.pieces.length}, rank=${boardState.rank ?? lastKnownRank ?? '?'}, conf=${boardState.confidence.toFixed(2)}, reason=${boardState.perception?.reason ?? '?'}, trans=${boardState.perception?.queueTransition ?? '?'}, gapMs=${Math.round(boardState.perception?.frameGapMs ?? -1)}`);

      // soren91 では GAMEOVER を WAITING と同等に扱いながら、
      // state は GAMEOVER のまま記録する (docich issue #2061 / S1)。
      // lib/game_terminal.is_terminal が state == "GAMEOVER" を既に acceptance するため、
      // ここで代入を WAITING に書き換えてしまうと terminal が indefinitely
      // 止まってしまう。ラウンド終了ロジックだけ WAITING と等価にする。
      if (boardState.state === 'GAMEOVER') {
        console.log(`[game] GAMEOVER detected at turn ${turn}, recording state=GAMEOVER`);
        gameoverDetectedThisTurn = true;
      }

      if (turn >= MIN_RANKING_DETECTION_TURNS && boardState.state === 'MOVE') {
        try {
          const { detectRankingScreen } = await loadModule('./screenshot_analyzer.mjs');
          const activeRankResult = await latency.measure('ranking', () => detectRankingScreen(screenshotPath));
          if (activeRankResult != null && activeRankResult > 0) {
            const rkPath = join('tmp/summaries', `ranking_${String(gameNumber).padStart(4, '0')}.png`);
            try { await copyScreenshotAsPng(screenshotPath, rkPath); } catch {}
            lastKnownRank = activeRankResult;
            boardState.rank = activeRankResult;
            boardState.state = 'WAITING';
            if (!rankingDetected) {
              console.log(`[game] Active ranking screen detected before move: rank=${activeRankResult}`);
            }
            rankingDetected = true;
            roundResultConfirmed = true;
          }
        } catch (e) {
          console.log(`[game] Active ranking detection error: ${e.message}`);
        }
      }

      // 待機画面 (ランキング/接続中/タイトル画面)
      // S1: GAMEOVER も WAITING と等価に回る (state 自体は GAMEOVER のまま保持)。
      if (boardState.state === 'WAITING'
          || boardState.state === 'GAMEOVER'
          || gameoverDetectedThisTurn) {
        holdEscape.observe('non-move', Date.now()); // READY/matchmaking breaks a consecutive recognition hold.
        waitingCount++;
        if (boardState.state === 'WAITING' && waitingCount === 1 && roundStartedAt !== null) {
          console.log(`[game] In-round WAITING: reason=${boardState.perception?.reason ?? '?'} detection=${boardState.currentDetection ?? '?'} garbage=${boardState.garbage?.ratio ?? '?'}`);
        }
  if (awaitingFreshRoundAfterResult) {
          interRoundWaitingSeen = true;
        }

        try {
          const { detectConnectionErrorScreen } = await loadModule('./screenshot_analyzer.mjs');
          if (await detectConnectionErrorScreen(screenshotPath)) {
            await recoverAbandonedGame(`[game] Connection error screen detected; abandoning game #${gameNumber} without ranking comment`);
            continue;
          }
        } catch (e) {
          console.log(`[game] Connection error detection failed: ${e.message}`);
        }

        // WAITING中: 毎フレームでランキング画面を検出し、スクショを上書き保存
        // (最初のフレームは遷移中の場合があるため、最後に検出したフレームが最も正確)
        if (!roundEnded) {
          try {
            const { detectRankingScreen } = await loadModule('./screenshot_analyzer.mjs');
            const rankResult = await latency.measure('ranking', () => detectRankingScreen(screenshotPath));
            // 診断: 実ラウンド後の WAITING フレームを検出成否に関わらず保存
            // (detectRankingScreen 調整用の実ランキング画面サンプル採取)。
            // ゲーム1につき最大6枚、リング上書き。SOREN91_RANKDIAG=0 で無効化。
            if (process.env.SOREN91_RANKDIAG !== '0' && turn > 5 && waitingCount >= 1 && waitingCount <= 6) {
              try {
                await copyScreenshotAsPng(screenshotPath, join('tmp/summaries',
                  `_rankdiag_g${String(gameNumber).padStart(4, '0')}_w${waitingCount}_r${rankResult ?? 'null'}.png`));
              } catch {}
            }
            if (rankResult != null) {
              const rkPath = join('tmp/summaries', `ranking_${String(gameNumber).padStart(4, '0')}.png`);
              // rankResult > 0 なら正確な値で確定、-1 は星なし(late pathで再試行)
              if (rankResult > 0) {
                // 確定順位つきのフレームは最も価値が高いので保存する
                try { await copyScreenshotAsPng(screenshotPath, rkPath); } catch {}
                lastKnownRank = rankResult;
                if (!rankingDetected) {
                  console.log(`[game] RANKING screen detected! rank=${rankResult}`);
                }
                rankingDetected = true;
                // 起動時や前試合の結果画面を、新試合の終了証拠にしない。
                if (turn > 0) roundResultConfirmed = true;
              } else if (!rankingDetected) {
                // 不完全なランキング候補は最初の1枚だけ残す。
                // 後続の白フェード/遷移フレームで有用な画像を上書きしない。
                if (!existsSync(rkPath)) {
                  try { await copyScreenshotAsPng(screenshotPath, rkPath); } catch {}
                }
                console.log(`[game] RANKING screen detected (star not yet visible)`);
              }
            }
          } catch (e) {
            if (!e.message?.includes('is not a function')) {
              console.log(`[game] Ranking detection error: ${e.message}`);
            }
          }

          if (!rankingDetected && !rankingBurstCaptured && turn >= MIN_RANKING_DETECTION_TURNS && waitingCount === 1) {
            rankingBurstCaptured = true;
            try {
              const burstResult = await latency.measure('ranking', () => captureRankingTransitionBurst(page, gameNumber));
              if (burstResult.detectedRank != null) {
                lastKnownRank = burstResult.detectedRank;
                rankingDetected = true;
                roundResultConfirmed = burstResult.detectedRank > 0;
              }
            } catch (e) {
              console.log(`[game] Ranking transition burst error: ${e.message}`);
            }
          }
        }

        // 確定したランキングは10手未満の試合でも終了証拠になる。
        // 順位不明のWAITINGだけの場合は従来の手数条件を維持する。
        const confirmedShortRound = turn > 0 && roundResultConfirmed;
        if ((turn >= MIN_RANKING_DETECTION_TURNS || confirmedShortRound)
            && waitingCount >= 6 && !roundEnded) {
          console.log(`[game] Round ended at turn ${turn}, final rank=${lastKnownRank ?? '?'}`);
          roundEnded = true;
          // 最終順位をboardStateに付与
          if (lastKnownRank) boardState.rank = lastKnownRank;
          // 履歴と結果を保存 (非同期 — ゲームループをブロックしない)
          const finishedSnapshot = currentStrategySnapshot;
          const finishedLoopCounters = { ...loopCounters };
          pendingGameOver = handleGameOver(page, gameNumber, turn, boardState, historyFile, finishedSnapshot, finishedLoopCounters)
            .catch(e => console.error('[game] Post-game error:', e.message))
            .finally(() => { pendingGameOver = null; });
          // 次ラウンド用にリセット
          // historyFileを新ゲーム番号で作成 (handleGameOverと競合しないよう)
          const nextHistoryFile = join(HISTORY_DIR, `latest_${String(gameNumber + 1).padStart(4, '0')}.jsonl`);
          gameNumber++;
          historyFile = nextHistoryFile;
          currentStrategySnapshot = snapshotCurrentStrategyForGame(gameNumber);
          holdEscape.reset(); // Bounded per round: a new round starts fresh.
          resetLoopCounters();
          console.log(`[game] Next round strategy fixed: game=#${gameNumber}, hash=${currentStrategySnapshot.strategyHash}`);
          turn = 0;
          holdUsedThisTurn = false;
          lastKnownRank = null;
          rankingDetected = false;
          roundResultConfirmed = false;
          rankingBurstCaptured = false;
          midgameCommentSent = false;
          roundStartedAt = null;
          startBeatSent = false;
          pinchBeatSent = false;
          awaitingFreshRoundAfterResult = true;
          // 終了を確定した現在のWAITINGも観測済み。次のフレームがMOVEでも
          // 進めるように保持し、古いランキング画面は後段で引き続き除外する。
          interRoundWaitingSeen = true;


          // 定時ラジオチェック (親プロジェクトの時刻ベースコーナーをメリケンAIペルソナで実行)
          try {
            const prevGameNum = gameNumber - 1;
            const radioProc = execFile('/bin/bash', [join(dirname(fileURLToPath(import.meta.url)), 'radio_bridge.sh'), String(prevGameNum), '0'], {
              cwd: dirname(fileURLToPath(import.meta.url)),
            }, (err) => {
              if (err && err.killed) console.log('[radio] bridge killed');
              else if (err) console.log(`[radio] bridge error: ${err.message}`);
            });
            radioProc.unref(); // Node.js の終了を妨げない
          } catch (e) {
            console.log(`[radio] bridge launch error: ${e.message}`);
          }

          // Stop file チェック (外部からの graceful stop 要求)
          if (existsSync('tmp/stop')) {
            console.log(`[game] Stop requested, waiting for pending game data save...`);
            if (pendingGameOver) await pendingGameOver;
            console.log('[game] Exiting gracefully');
            return;
          }
        }

        // ラウンド終了後もランキング画面を検出し続ける。
        // 結果表示がMATCHING画面の後にかなり遅れて出ることがあるため、次ゲーム開始まで広めに見る。
        if (roundEnded && !rankingDetected && waitingCount >= 7 && waitingCount <= 180) {
          try {
            const { detectRankingScreen } = await loadModule('./screenshot_analyzer.mjs');
            const lateRankResult = await latency.measure('ranking', () => detectRankingScreen(screenshotPath));
            if (lateRankResult != null && lateRankResult > 0) {
              rankingDetected = true;
              const prevGameNum = gameNumber - 1;
              // ランキングスクリーンショット保存
              const rkPath = join('tmp/summaries', `ranking_${String(prevGameNum).padStart(4, '0')}.png`);
              try { await copyScreenshotAsPng(screenshotPath, rkPath); } catch {}
              // ゲームサマリーにランクを追記 (星検出はOCRより信頼性が高いため上書き可)
              const summaryPath = join('tmp/summaries', `game_${String(prevGameNum).padStart(4, '0')}.json`);
              if (existsSync(summaryPath)) {
                try {
                  const summary = JSON.parse(readFileSync(summaryPath, 'utf-8'));
                  const prevRank = summary.rank;
                  summary.rank = lateRankResult;
                  writeFileSync(summaryPath, JSON.stringify(summary, null, 2));
                  console.log(`[game] Late ranking detection: game #${prevGameNum} rank=${lateRankResult}${prevRank != null ? ` (was ${prevRank})` : ''}`);
                } catch {}
              }
              void queueRankingCommentOnce(prevGameNum, lateRankResult, 'late-ranking-detection');
            }
          } catch {}
        }

        // Stop file チェック (ラウンド間での安全な停止)
        if (existsSync('tmp/stop')) {
          if (pendingGameOver) await pendingGameOver;
          console.log('[game] Stop requested between rounds, exiting');
          return;
        }

        if (!waitingLogged) {
          console.log('[game] Waiting for next round...');
          waitingLogged = true;
        }
        // 長時間WAITINGが続く場合 → タイトル画面に戻った可能性
        if (waitingCount > 20 && waitingCount % 20 === 0) {
          console.log('[game] Long wait detected, attempting re-entry...');
          try {
            await handleTitleScreen(page);
          } catch (e) {
            console.log('[game] Re-entry attempt failed:', e.message);
          }
        }
        await sleep(1000); // WAITING中は1秒間隔でチェック
        continue;
      }

      // A persistent unrecognized frame is the shape a connection-error dialog
      // leaves when the analyzer still reports a low-confidence DROP, so the
      // WAITING branch above never runs. Probe only after the bounded streak so
      // ordinary animation frames never click the canvas.
      if (connectionErrorProbe.shouldProbe(boardState.state)) {
        try {
          const { detectConnectionErrorScreen } = await loadModule('./screenshot_analyzer.mjs');
          if (await detectConnectionErrorScreen(screenshotPath)) {
            await recoverAbandonedGame(`[game] Connection error screen detected on unrecognized frames (state=${boardState.state}, streak=${connectionErrorProbe.streak}); abandoning game #${gameNumber} without ranking comment`);
            continue;
          }
        } catch (e) {
          console.log(`[game] Connection error detection failed: ${e.message}`);
        }
      }

      if (awaitingFreshRoundAfterResult) {
        try {
          const { detectRankingScreen } = await loadModule('./screenshot_analyzer.mjs');
          const staleRankResult = await latency.measure('ranking', () => detectRankingScreen(screenshotPath));
          if (staleRankResult != null) {
            console.log(`[game] Ignoring stale post-result ranking screen before game #${gameNumber} starts (rank=${staleRankResult})`);
            await sleep(1000);
            continue;
          }
        } catch (e) {
          console.log(`[game] Stale ranking guard detection error: ${e.message}`);
        }

        if (!interRoundWaitingSeen) {
          console.log(`[game] Waiting for inter-round screen before accepting game #${gameNumber} MOVE`);
          await sleep(1000);
          continue;
        }

        awaitingFreshRoundAfterResult = false;
        interRoundWaitingSeen = false;
        console.log(`[game] Fresh round confirmed for game #${gameNumber}`);
      }
      waitingLogged = false;
      waitingCount = 0;
      roundEnded = false;

      // analyzeScreenshot validates the world/HUD anchors before the first
      // input and recalibrates incompatible geometry. A second pieces>=3 path
      // could replace valid anchors while pieces or garbage were moving.
      // MOVE状態でない場合は待機
      if (boardState.state !== 'MOVE') {
        // A persistent recognition hold would otherwise hold every observation
        // forever: no input means the frame never changes (measured 12 frames
        // and 93s until the round ended, docich#414). `unknown-current` is only
        // reported for a healthy calibration and board, the hold must be
        // uninterrupted, and the policy bounds how often this can happen. The
        // click still goes through the normal pre-input geometry validation.
        const holdReason = boardState.perception?.reason;
        const frameWidth = observation?.width;
        const frameHeight = observation?.height;
        const escapeFrameHealthy = Number.isInteger(frameWidth) && Number.isInteger(frameHeight)
          && usableCalibration(calibration, frameWidth, frameHeight);
        // A round that already shows the loss overlay is finished even though
        // the result screen has not arrived. It must not count toward the
        // blind-drop stretch: the click cannot help and would record a
        // phantom turn. The round-end transition itself is unchanged below.
        const lossOverlay = boardState.lossOverlay === true;
        // Feed every rejected observation to the policy. Short-circuiting on
        // unknown-current accumulated non-consecutive holds across settling
        // or invalid geometry, contrary to the bounded escape contract.
        // An empty physical board cannot be a mid-game recognition stall:
        // pieces land and join the board within seconds, so a persistent
        // empty-board hold is the pre-spawn wait at round start (or a rare
        // all-clear), where the blind click only misplaces the spawning
        // piece. Once anything lands the escape can count again.
        const emptyBoard = Array.isArray(boardState.pieces) && boardState.pieces.length === 0;
        const escapeDue = holdEscape.observe(holdEscapeObservationReason(holdReason, {
          frameHealthy: escapeFrameHealthy, lossOverlay, emptyBoard,
        }), Date.now());
        if (lossOverlay && holdReason === 'unknown-current' && !lossOverlaySkipLogged) {
          console.log('[game] Round-over overlay detected; holding the fallback drop until the result screen');
          lossOverlaySkipLogged = true;
        } else if (!lossOverlay) {
          lossOverlaySkipLogged = false;
        }
        const boardEscapeDue = boardMovingEscape.observe(
          holdReason === 'board-moving' && escapeFrameHealthy && !lossOverlay && !!boardState.next
            && boardState.perception?.sameTypeVerticalMotion !== true,
        );
        if (boardEscapeDue) {
          const { decide } = await loadStrategy(`./${currentStrategySnapshot.snapshotPath}`);
          const escapeDecision = decide({ ...boardState, canHold: false });
          const escapeX = Number.isFinite(escapeDecision?.x) ? escapeDecision.x : HOLD_ESCAPE_X;
          console.log(`[game] Board-moving escape: reason=${holdReason} detection=${boardState.currentDetection ?? '?'} garbage=${boardState.garbage?.ratio ?? '?'} -> strategy drop x=${escapeX}`);
          await latency.measure('input', () => executeDrop(page, escapeX, calibration, observation,
            { allowUnstableDropBoundary: true }));
          loopCounters.boardMovingEscapes += 1;
          boardMovingEscape.noteDrop();
          holdEscape.noteDrop();
          holdUsedThisTurn = false;
          lastDropTime = performance.now();
          latency.dropSent();
          loopOutcome = 'drop-sent';
          appendFileSync(historyFile, JSON.stringify({
            turn,
            timestamp: new Date().toISOString(),
            state: boardState,
            decision: { x: escapeX, reason: `board-moving-escape:${escapeDecision?.reason || 'strategy'}`, hold: false },
          }) + '\n');
          turn++;
          try { writeFileSync('tmp/in_game', String(gameNumber)); } catch {}
          consecutiveErrors = 0;
          continue;
        }
        if (holdReason === 'unknown-current' && escapeFrameHealthy && !lossOverlay && escapeDue) {
          if (!holdUsedThisTurn) {
            // HOLD/swap changes the current piece without consuming it. Unlike a
            // blind centre drop, it preserves the unknown piece and gives the
            // recognizer a different current piece. It is not a drop: leave the
            // escape stretch untouched so another full consecutive unknown
            // streak must be observed before the bounded fallback below.
            console.log(`[game] Recognition hold escape: reason=${holdReason} detection=${boardState.currentDetection ?? '?'} garbage=${boardState.garbage?.ratio ?? '?'} -> hold swap`);
            await latency.measure('input', () => executeHold(page, calibration, observation, HOLD_ESCAPE_X));
            loopCounters.recognitionHoldSwaps += 1;
            holdUsedThisTurn = true;
            latency.holdSent();
            loopOutcome = 'hold-sent';
            consecutiveErrors = 0;
            if (existsSync('tmp/stop')) {
              if (pendingGameOver) await pendingGameOver;
              console.log('[game] Stop requested after recognition hold swap, exiting');
              return;
            }
            continue;
          }
          console.log(`[game] Recognition hold escape: reason=${holdReason} detection=${boardState.currentDetection ?? '?'} garbage=${boardState.garbage?.ratio ?? '?'} -> fallback drop x=${HOLD_ESCAPE_X}`);
          await latency.measure('input', () => executeDrop(page, HOLD_ESCAPE_X, calibration, observation,
            { allowUnstableDropBoundary: true }));
          loopCounters.recognitionFallbackDrops += 1;
          holdUsedThisTurn = false;
          lastDropTime = performance.now();
          latency.dropSent();
          loopOutcome = 'drop-sent';
          appendFileSync(historyFile, JSON.stringify({
            turn,
            timestamp: new Date().toISOString(),
            state: boardState,
            decision: { x: HOLD_ESCAPE_X, reason: 'recognition-hold-fallback', hold: false },
          }) + '\n');
          turn++;
          try { writeFileSync('tmp/in_game', String(gameNumber)); } catch {}
          consecutiveErrors = 0;
          if (existsSync('tmp/stop')) {
            if (pendingGameOver) await pendingGameOver;
            console.log('[game] Stop requested after fallback drop, exiting');
            return;
          }
          continue;
        }
        // Sleep only the remainder of this iteration's state-check interval. A
        // remote capture already costs seconds, so adding the full
        // POLL_INTERVAL_MS on top of it is pure added latency (measured poll
        // stage ~0.6s per drop interval across three re-observations). The
        // stability gate and every classification are untouched: this only
        // stops paying the interval twice.
        const pollRemainderMs = Math.max(0, POLL_INTERVAL_MS - (performance.now() - iterationStartedAt));
        await latency.measure('poll', () => sleep(pollRemainderMs));
        continue;
      }

      // Keep the original minimum input spacing, but overlap it with observation.
      const elapsed = performance.now() - lastDropTime;
      if (elapsed < DROP_COOLDOWN_MS) {
        await latency.measure('cooldown', () => sleep(Math.min(POLL_INTERVAL_MS, DROP_COOLDOWN_MS - elapsed)));
        continue; // A fresh screenshot is mandatory after waiting.
      }

      // Matchmaking does not count toward the in-round commentary clock.
      if (roundStartedAt === null) roundStartedAt = performance.now();

      // 戦略決定 (canHoldを付与)
      boardState.canHold = !holdUsedThisTurn;
      const decision = await latency.measure('decide', async () => {
        const { decide } = await loadStrategy(`./${currentStrategySnapshot.snapshotPath}`);
        return decide(boardState);
      });
      console.log(`[game] Decision: x=${decision.x.toFixed(2)}, reason=${decision.reason}${decision.hold ? ' [HOLD]' : ''}`);

      // HOLD操作: 右クリックでswap/save → ドロップせず再解析
      if (decision.hold && !holdUsedThisTurn) {
        await latency.measure('input', () => executeHold(page, calibration, observation, decision.x));
        loopCounters.strategyHolds += 1;
        holdUsedThisTurn = true;
        latency.holdSent();
        loopOutcome = 'hold-sent';
        // HOLD already waits for its animation. It is not a drop and does not restart its 1.2s timer.
        continue; // ピースが変わるので再解析
      }

      // マウスドロップ実行
      await latency.measure('input', () => executeDrop(page, decision.x, calibration, observation));
      holdUsedThisTurn = false; // ドロップ後にhold権をリセット
      lastDropTime = performance.now();
      latency.dropSent();
      loopOutcome = 'drop-sent';
      holdEscape.noteDrop(); // A real decision ends the recognition-hold stretch.

      if (!rankingDetected && turn >= MIN_RANKING_DETECTION_TURNS) {
        try {
          const postDropRank = await latency.measure('ranking', () => probeRankingImmediatelyAfterDrop(page, gameNumber, turn));
          if (postDropRank.detectedRank != null) {
            lastKnownRank = postDropRank.detectedRank;
            boardState.rank = postDropRank.detectedRank;
            rankingDetected = true;
          }
        } catch (e) {
          console.log(`[game] Post-drop ranking probe error: ${e.message}`);
        }
      }

      // ターン記録
      const record = {
        turn,
        timestamp: new Date().toISOString(),
        state: boardState,
        decision,
      };
      appendFileSync(historyFile, JSON.stringify(record) + '\n');

      turn++;
      try { writeFileSync('tmp/in_game', String(gameNumber)); } catch {}
      consecutiveErrors = 0;

      if (existsSync('tmp/stop')) {
        if (pendingGameOver) await pendingGameOver;
        console.log('[game] Stop requested after move, exiting');
        return;
      }

      // 20手、または45秒かつ5手で1回。遅い試合も実況し、生成は投下を待たせない。
      const midgameStatus = midgameCommentStatus({
        sent: midgameCommentSent, turn, pieces: boardState.pieces,
        startedAt: roundStartedAt, now: performance.now(),
      });
      if (!midgameCommentSent) {
        console.log(`[game] Midgame gate: game=${gameNumber} turn=${turn} pieces=${boardState.pieces.length} elapsedMs=${Math.round(midgameStatus.elapsedMs)} reason=${midgameStatus.reason}`);
      }
      if (midgameStatus.due) {
        midgameCommentSent = true;
        // Capture identity before the first await; the game loop can advance rounds meanwhile.
        const commentGameNumber = gameNumber;
        const commentTurn = turn;
        (async () => {
          try {
            const { generateMidgameComment } = await loadModule('./comment.mjs');
            const result = await generateMidgameComment(commentGameNumber, commentTurn, boardState, screenshotPath);
            console.log(`[game] Midgame completed: game=${commentGameNumber} turn=${commentTurn} generated=${Boolean(result)}`);
          } catch (err) {
            console.log(`[game] Midgame comment error: ${err.message}`);
          }
        })();
      }

      // C: 試合開始のひとこと (1試合1回、最初にピースが見えた時点)
      if (commentMod && !startBeatSent && turn >= 1 && boardState.pieces.length >= 1) {
        startBeatSent = true;
        (async () => {
          try {
            await commentMod.generateBeatComment(gameNumber, 'start', `第${gameNumber}試合が始まりました。`);
          } catch (err) {
            console.log(`[game] start beat error: ${err.message}`);
          }
        })();
      }

      // C: ピンチのひとこと (1試合1回、危険域に初到達したら。開始直後は避ける)
      if (commentMod && !pinchBeatSent && startBeatSent && turn >= 5) {
        try {
          const danger = commentMod.computeBoardDanger(boardState);
          if (['危険が迫っている', 'かなり危険', '瀕死'].includes(danger.dangerLevel)) {
            pinchBeatSent = true;
            const dangerLevel = danger.dangerLevel;
            (async () => {
              try {
                await commentMod.generateBeatComment(gameNumber, 'pinch', `ターン${turn}、積み上がりの危険度は「${dangerLevel}」です。`);
              } catch (err) {
                console.log(`[game] pinch beat error: ${err.message}`);
              }
            })();
          }
        } catch (err) {
          console.log(`[game] pinch beat check error: ${err.message}`);
        }
      }

    } catch (err) {
      loopOutcome = 'error';
      consecutiveErrors++;
      console.error(`[game] Error (${consecutiveErrors}):`, err.message);

      if (consecutiveErrors > captureErrorLimit()) {
        console.error('[game] Too many consecutive errors, stopping');
        return;
      }

      // Transient remote-capture slowness must not end the corner: back off
      // (bounded) and keep observing. 2026-09-29: 11 consecutive
      // capture-timeouts stopped the bot for the rest of the run.
      await sleep(captureErrorBackoffMs(consecutiveErrors));
    } finally {
      latency.flush(loopOutcome);
    }
  }
}

/**
 * HOLD操作を実行 (右クリック)
 * 現在のカーソルピースをHOLD領域に保持、既にHOLDがあれば入れ替え
 */
async function executeHold(page, calibration, frame = null, safeGameX = null) {
  const { board } = calibration;
  const box = await inputCanvasBox(page, calibration, frame);
  const sx = frame ? box.width / frame.width : 1;
  const sy = frame ? box.height / frame.height : 1;
  // Prefer the strategy's target column: the centre fallback can put the cursor
  // directly over a tall stack and make the current piece non-isolated.
  const { dropXToPixel } = await loadModule('./calibration.mjs');
  const boardX = holdClickBoardX(safeGameX, calibration, dropXToPixel);
  const clickX = Math.max(box.x + 4, Math.min(box.x + box.width - 4, box.x + boardX * sx));
  const clickY = box.y + (board.top + Math.floor(board.height * 0.3)) * sy;
  await page.mouse.click(clickX, clickY, { button: 'right' });
  markObservationHoldSent(calibration);
  await sleep(300);
}

/**
 * ドロップ操作を実行
 * ゲームX座標をピクセル座標に変換し、キャンバス上でクリック
 */
async function executeDrop(page, gameX, calibration, frame = null, options = {}) {
  const { dropXToPixel } = await loadModule('./calibration.mjs');
  const pixelX = dropXToPixel(gameX, calibration);

  // ドロップ: まずマウスをX位置に移動し、ボード上部寄りでクリック
  const { board } = calibration;
  const pixelY = board.top + Math.floor(board.height * 0.18);

  // The capture already verified its geometry before+after the image transfer.
  // Reuse that geometry for pointer aiming, then perform exactly one fresh
  // remote geometry/freshness validation immediately before the click.
  const box = frame ? canvasIO.frameBox(frame, calibration) : await inputCanvasBox(page, calibration, frame);
  const sx = frame ? box.width / frame.width : 1;
  const sy = frame ? box.height / frame.height : 1;
  const clickX = Math.max(box.x + 4, Math.min(box.x + box.width - 4, box.x + pixelX * sx));
  const clickY = Math.max(box.y + 4, Math.min(box.y + box.height - 4, box.y + pixelY * sy));
  if (process.env.SOREN91_DEBUG_DROP === '1') {
    console.log(`[game] Drop click: gameX=${gameX.toFixed(2)} pixel=(${clickX.toFixed(0)},${clickY.toFixed(0)}) cal=${calibration.method || 'provisional'}${calibration.provisional ? ':provisional' : ''}`);
  }

  // マウスをX位置に移動 (ゲームがマウス位置でドロップ先を決定)
  await page.mouse.move(clickX, clickY);
  await sleep(200);
  // Revalidate after aiming: resize/navigation/old analysis must never trigger a stale click.
  if (frame) await inputCanvasBox(page, calibration, frame);
  // クリックでドロップ実行
  await page.mouse.click(clickX, clickY);
  // Arm exactly one post-drop observation boundary. The guard only uses this
  // after an actual sent click; failed validation/aiming can never create it.
  markObservationDropSent(calibration, Date.now(), {
    allowUnstable: options.allowUnstableDropBoundary === true,
    dropX: gameX,
  });
}

/**
 * ラウンド終了処理: 履歴保存 + AI改善ループ
 * ラウンド制なのでリトライ不要（自動で次ラウンドが始まる）
 */
async function handleGameOver(page, gameNumber, turns, finalState, historyFile, strategySnapshot, loopCounters = {}) {
  // ゲーム別スクリーンショットをアーカイブ (最大3枚)。
  // PR #370 の criticalTurns を実画像に反映し、履歴が欠損/不正な場合だけ
  // 従来の序盤/中盤/終盤サンプルへ安全にフォールバックする。
  // 同期処理 — 次ラウンドのスクリーンショット上書き前に完了する。
  const gameScreenshotDir = join('tmp/game_screenshots', `game_${String(gameNumber).padStart(4, '0')}`);
  try {
    const archived = archiveCriticalTurnScreenshots({
      screenshotDir: SCREENSHOT_DIR,
      outputDir: gameScreenshotDir,
      historyFile,
      maxShots: 3,
    });
    if (archived.archived > 0) {
      console.log(`[game] Archived ${archived.archived} screenshots to ${gameScreenshotDir} (history=${archived.historyStatus}, criticalTurns=${archived.preferredTurns.join(',') || 'none'})`);
    }
  } catch (e) {
    console.log(`[game] Screenshot archive failed: ${e.message}`);
  }

  // 古いゲームスクリーンショット削除 (最新24ゲーム分のみ保持)
  try {
    const gameSSDirs = readdirSync('tmp/game_screenshots').filter(d => d.startsWith('game_')).sort();
    for (const d of gameSSDirs.slice(0, Math.max(0, gameSSDirs.length - 24))) {
      const dirPath = join('tmp/game_screenshots', d);
      readdirSync(dirPath).forEach(f => unlinkSync(join(dirPath, f)));
      rmdirSync(dirPath);
    }
  } catch {}

  // 履歴ファイルをゲーム番号付きから確定版へリネーム保存
  const archivePath = join(HISTORY_DIR, `game_${String(gameNumber).padStart(4, '0')}.jsonl`);
  if (existsSync(historyFile)) {
    try {
      renameSync(historyFile, archivePath);
      console.log(`[game] History saved: ${archivePath}`);
    } catch (e) {
      console.log(`[game] History save failed: ${e.message}`);
    }
  }
  
  // 古い latest_*.jsonl ファイルを削除（ゲーム破損時のリカバリ用）
  try {
    const latestFiles = readdirSync(HISTORY_DIR)
      .filter(f => f.startsWith('latest_') && f.endsWith('.jsonl'))
      .sort();
    for (const f of latestFiles) {
      unlinkSync(join(HISTORY_DIR, f));
    }
  } catch {}

  const strategyHash = strategySnapshot?.strategyHash
    || computeStrategyHashFromFile(strategySnapshot?.snapshotPath || 'strategy.mjs');

  const {
    rankingImagePath,
    resultScreenOcr,
    detectedRank,
  } = await waitForRankingCommentContext(gameNumber, finalState.rank);

  // ゲームサマリー保存
  const counterValue = value => (Number.isSafeInteger(value) && value >= 0 ? value : 0);
  const summary = {
    gameNumber,
    turns,
    rank: detectedRank,
    piecesAtEnd: finalState.pieces.length,
    strategyHash: strategyHash || null,
    holdActions: {
      strategy: counterValue(loopCounters.strategyHolds),
      recognitionHoldSwaps: counterValue(loopCounters.recognitionHoldSwaps),
      recognitionFallbackDrops: counterValue(loopCounters.recognitionFallbackDrops),
      boardMovingEscapes: counterValue(loopCounters.boardMovingEscapes),
    },
    timestamp: new Date().toISOString(),
  };
  if (
    resultScreenOcr
    && (
      resultScreenOcr.rank != null
      || (resultScreenOcr.lines || []).length > 0
      || (resultScreenOcr.playerNames || []).length > 0
    )
  ) {
    summary.resultScreenOcr = {
      imagePath: resultScreenOcr.imagePath || null,
      rank: resultScreenOcr.rank ?? null,
      lines: (resultScreenOcr.lines || []).slice(0, 8),
      playerNames: (resultScreenOcr.playerNames || []).slice(0, 8),
    };
  }
  const summaryPath = join('tmp/summaries', `game_${String(gameNumber).padStart(4, '0')}.json`);
  writeFileSync(summaryPath, JSON.stringify(summary, null, 2));
  console.log(`[game] Summary: turns=${turns}, rank=${summary.rank}, hash=${strategyHash}`);

  // ランキング画面コメント生成 (非同期、ゲームループをブロックしない)
  // 順位またはランキング画面由来の情報がない場合は、接続エラー等の誤検出なので喋らない
  const hasRankingCommentContext = detectedRank != null
    || existsSync(rankingImagePath)
    || Boolean(resultScreenOcr && (
      resultScreenOcr.rank != null
      || (resultScreenOcr.lines || []).length > 0
      || (resultScreenOcr.playerNames || []).length > 0
    ));
  (async () => {
    try {
      if (!hasRankingCommentContext) {
        // ランキング検出が全滅でも、実ラウンド(十分なターン数=接続エラー等の
        // 誤検出でない)なら無言にせず、フォールバック決算コメントを読む。
        // 短い/spurious(接続エラー疑い)は従来どおり沈黙して誤コメントを防ぐ。
        if (typeof turns === 'number' && turns >= MIN_RANKING_FALLBACK_COMMENT_TURNS) {
          console.log(`[game] Ranking context unavailable for game #${gameNumber} but real round (turns=${turns}) → fallback ranking comment`);
          await queueRankingCommentOnce(gameNumber, null, 'post-game-fallback', true);
        } else {
          console.log(`[game] Skipping ranking comment for game #${gameNumber}: ranking context unavailable (turns=${turns ?? '?'} → spurious)`);
        }
        return;
      }
      await queueRankingCommentOnce(gameNumber, detectedRank, 'post-game');
    } catch (err) {
      console.log(`[game] Ranking comment error: ${err.message}`);
    }
  })();

  try {
    const lineageResult = recordCompletedGame({
      strategySnapshotPath: strategySnapshot?.snapshotPath || '',
      strategyHash,
      summary,
      archivePath,
      summaryPath,
    });
    console.log(`[lineage] ${lineageResult.status}: hash=${lineageResult.strategyHash || 'n/a'}`);
  } catch (err) {
    console.log(`[lineage] update failed: ${err.message}`);
  }

}

async function waitForRankingCommentContext(gameNumber, initialRank) {
  const rankingImagePath = join('tmp/summaries', `ranking_${String(gameNumber).padStart(4, '0')}.png`);
  let detectedRank = (initialRank && initialRank > 0) ? initialRank : null;
  let resultScreenOcr = null;

  if (!detectedRank && !existsSync(rankingImagePath)) {
    const timeoutMs = 35000;
    const pollMs = 500;
    const deadline = Date.now() + timeoutMs;
    console.log(`[game] Waiting for ranking context for game #${gameNumber} (up to ${timeoutMs}ms)`);
    while (Date.now() < deadline) {
      if (existsSync(rankingImagePath)) break;
      await sleep(pollMs);
    }
  }

  if (existsSync(rankingImagePath)) {
    try {
      const { analyzeResultScreen } = await loadModule('./result_screen_ocr.mjs');
      resultScreenOcr = await analyzeResultScreen(rankingImagePath);
      if (!detectedRank && resultScreenOcr?.rank && resultScreenOcr.rank > 0) {
        detectedRank = resultScreenOcr.rank;
      }
    } catch (err) {
      console.log(`[game] Result OCR failed: ${err.message}`);
    }
  }

  if (!existsSync(rankingImagePath) && detectedRank == null) {
    console.log(`[game] Ranking context unavailable for game #${gameNumber}`);
  }

  return {
    rankingImagePath,
    resultScreenOcr,
    detectedRank,
  };
}

/**
 * sleep ユーティリティ
 */
function sleep(ms) {
  return new Promise(resolve => setTimeout(resolve, ms));
}

// 実行
main().catch(console.error);
