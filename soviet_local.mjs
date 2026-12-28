import { chromium } from 'playwright';
import fs from 'fs';
import http from 'http';
import path from 'path';
import crypto from 'crypto';
import { fileURLToPath } from 'url';
import { execFile, spawn } from 'child_process';
import { ExternalGameAudio, loadExternalGameAudioConfig } from './external_game_audio.mjs';
import { installAnimationFrameLimit } from './browser_frame_limiter.mjs';
import { parseUnityCanvasSize, rewriteUnityCanvasSize } from './lib/unity_canvas_size.mjs';
import { loadBroadcastStateBuilder } from './lib/docich_broadcast_state_loader.mjs';
import {
  GAME_LIFECYCLE_DIR,
  lifecycleAckMatches,
  lifecycleControlMatches,
  lifecycleRecordMatches,
  readGameLifecycleAck,
  readGameLifecycleControl,
  readGameLifecycleRequest,
  readGameLifecycleResource,
  writeGameLifecycleResource,
} from './lib/game_lifecycle.mjs';
import {
  DIRECT_OVERLAY_IMPLEMENTATION_SOURCE,
  directOverlayIdleHtml,
  directOverlaySurfaceVisible,
  installDirectOverlay,
  loadDirectOverlayConfig,
} from './lib/direct_overlay.mjs';
import { recordDirectOverlayRuntimeEvidence } from './lib/direct_overlay_runtime_evidence.mjs';
import { startTwicaOverlayProxy } from './lib/twica_overlay_proxy.mjs';
import {
  createStaticFileServer,
  resolveStaticBindAddress,
} from './lib/static_file_server.mjs';
import { JevDropGuard } from './lib/jev_guarded_drop.mjs';
import { browserIdFromWebSocketUrl, decideMuteAction } from './lib/mute_flag_reader.mjs';
import { nextGameInstanceId } from './lib/jev_game_nonce.mjs';
import { resolveDropPieceId } from './lib/jev_drop_piece.mjs';
import { GameObservationWriter } from './lib/game_observation.mjs';
import { readBroadcastYieldState } from './lib/broadcast_yield.mjs';
import { shouldPauseMainRender, wildcardOwnsScreen } from './lib/wildcard_screen.mjs';
import {
  parseUnityVolume,
  unityRestoreVolumes,
  unityYieldTargets,
} from './lib/unity_audio_yield.mjs';
import { decidePipTarget, findGameWindowId, pipExit } from './lib/pip_control.mjs';
import {
  convergeYieldStartup,
  decideChromeLaunchMode,
  decideGameStageLayout,
  decidePostGotoPageAction,
  decideStartupPageAction,
  decideYieldStartupLaunch,
  isBlankStartupUrl,
  parseViewportSpec,
  resolveYieldStateFile,
} from './lib/yield_startup.mjs';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
// Shared broadcast-state rendering is owned by docich. Loading it at boot is
// intentional: this bridge fails closed if the canonical contract is absent.
const buildDirectBroadcastOverlayState = await loadBroadcastStateBuilder();

function loadDotEnv() {
  const envPath = path.join(__dirname, '.env');
  if (!fs.existsSync(envPath)) return;
  for (const line of fs.readFileSync(envPath, 'utf-8').split(/\n/)) {
    const match = line.match(/^([A-Z0-9_]+)=(.*)$/);
    if (!match) continue;
    let value = match[2].trim();
    if ((value.startsWith('"') && value.endsWith('"')) || (value.startsWith("'") && value.endsWith("'"))) {
      value = value.slice(1, -1);
    }
    if (Object.prototype.hasOwnProperty.call(process.env, match[1])) continue;
    process.env[match[1]] = value;
  }
}

loadDotEnv();

function bridgeLogExit(reason) {
  const line = `[${new Date().toISOString()}] [BRIDGE-EXIT] ${reason}`;
  try { console.error(line); } catch {}
  try { fs.appendFileSync('tmp/soviet_local.exit.log', `${line}\n`); } catch {}
}

process.on('beforeExit', (code) => bridgeLogExit(`beforeExit code=${code}`));
process.on('exit', (code) => bridgeLogExit(`exit code=${code}`));
for (const signal of ['SIGTERM', 'SIGHUP']) {
  process.on(signal, () => {
    bridgeLogExit(`signal ${signal}`);
    removePlayerCapability();
    process.exit(signal === 'SIGTERM' ? 143 : 129);
  });
}

const BUILD_DIR = 'sorengame/build';
const COMMAND_FILE = 'commands.txt';
const GAME_STATE_PATH = 'game_state.json';
const gameObservation = new GameObservationWriter('tmp/state/game_observation.json');
const JEV_ACK_ROOT = path.join('tmp', 'state', 'jev_player', 'acks');
const PLAYER_STATE_PATH = path.join(GAME_LIFECYCLE_DIR, 'player_state.json');
const PLAYER_CAPABILITY_PATH = path.join(GAME_LIFECYCLE_DIR, 'player_capabilities.json');
const MUTE_FLAG_FILE = 'tmp/mute_local_bgm';
// The flag is an ownership record managed by lib/mute_flag.py (see that module
// for the fail-closed release contract).  The reader shells out to it, so the
// re-evaluation is throttled; the cheap fs.existsSync stays per-iteration.
const MUTE_FLAG_HELPER = path.join(__dirname, 'lib', 'mute_flag.py');
const MUTE_FLAG_RECHECK_MS = 2000;
// Stray-tab guard cadence. soren91 runs as a GUEST tab in this same Chrome
// (SOREN91_SHARED_BROWSER) and can orphan an about:blank tab over the local
// game, turning the OBS window-capture white. While the local game is active
// (!isMuted) we reap such blanks and re-foreground the game tab.
const STRAY_TAB_GUARD_INTERVAL_MS = 2000;
const STRAY_BLANK_REAP_AFTER_MS = 4000;
const AUDIO_HEALTH_FILE = 'tmp/state/local_audio_health.json';
const GAME_RENDER_HEALTH_FILE = 'tmp/state/game_render_health.json';
// Persisted BlackHole (CHROME_AUDIO_OUTPUT_LABEL) audiooutput deviceId. Chrome's
// mediaDevices deviceId is stable per (origin, persistent profile), so caching the
// last-resolved id lets us seed __sorenSinkId BEFORE Unity creates its AudioContext.
// This wins the resolve-vs-create race deterministically: without it, when Unity's
// context is constructed before the async enumerateDevices resolve completes, it
// binds to the default macOS output (sinkId='') and — since live setSinkId crashes
// Unity (#90) — stays off BlackHole for the whole bridge run, so OBS captures
// silence ("ゲーム音でてない"). A stale id just throws at construction and falls
// back to default (no crash), and the async resolve refreshes it next launch.
const AUDIO_SINK_CACHE_FILE = 'tmp/state/chrome_audio_sink_id.txt';
// Linux の音声欠落 WebGL build向け外部BGM/SE。通常BGM→ソ連成立BGMの
// 切替と4種類のSEタイミングは external_game_audio.mjs に集約する。
const EXTERNAL_GAME_AUDIO_CONFIG = loadExternalGameAudioConfig();
const SERVE_PORT = parseInt(process.env.SOREN_SERVE_PORT || '8080', 10);
// Loopback by default: this server has no auth/TLS of its own, so it must not be
// reachable off-host. A reverse proxy in front of it (out of scope here) is the
// only supported way to expose the game beyond this machine.
const STATIC_BIND_ADDRESS = resolveStaticBindAddress(process.env);
const CDP_PORT = parseInt(process.env.SOREN_CDP_PORT || '9222', 10);
const CDP_ENDPOINT_FILE = path.join(__dirname, 'tmp', 'cdp_endpoint.json');
const USER_DATA_DIR = process.env.SOREN_LOCAL_USER_DATA_DIR || path.join(__dirname, 'tmp', 'soviet_local_chromium_profile');
const CHROME_HEADLESS = ['1', 'true', 'yes', 'on'].includes(String(process.env.SOREN_CHROME_HEADLESS || '').toLowerCase());
const CHROME_APP_MODE = ['1', 'true', 'yes', 'on'].includes(String(process.env.SOREN_CHROME_APP_MODE || '').toLowerCase());
const CHROME_IGNORE_YIELD_STARTUP = ['1', 'true', 'yes', 'on'].includes(String(process.env.SOREN_CHROME_IGNORE_YIELD_STARTUP || '').toLowerCase());
const CHROME_LINUX_HEADED = process.platform === 'linux' && !CHROME_HEADLESS;
const CHROME_APP_MODE_ACTIVE = CHROME_LINUX_HEADED && CHROME_APP_MODE;
// ゲームウィンドウのサイズ (WxH)。Xvfb を 1920x1080 で運用する Linux 配信では
// SOREN_CHROME_WINDOW_SIZE=1920,1080 を .env で指定する。macOS 既定は従来どおり。
const CHROME_WINDOW_SIZE = process.env.SOREN_CHROME_WINDOW_SIZE || '1300,800';
const CHROME_WINDOW_POSITION = (() => {
  const match = String(process.env.SOREN_CHROME_WINDOW_POSITION || '').trim().match(/^(-?\d+),(-?\d+)$/);
  return match ? `${Number(match[1])},${Number(match[2])}` : '';
})();
// Headless / non-kiosk の Playwright viewport。WILDCARD 候補などが小さな viewport を
// env で指定できるようにする。未指定・不正値は従来の 1280x720 へ fail-closed で戻す。
// ゲームの内部解像度 (SOREN_GAME_INTERNAL_SIZE) には影響しない。
const CHROME_VIEWPORT_SIZE = parseViewportSpec(process.env.SOREN_CHROME_VIEWPORT_SIZE);
// Unity buildのcanvas描画バッファ。CSS表示サイズとは独立しており、元HTMLの
// 320x180を1280x720へ引き伸ばすだけでは配信が粗くなる。Linux A1では
// 576x324が画質とCPUの中間点。未指定ならbuildの元設定をそのまま使う。
const GAME_INTERNAL_SIZE = parseUnityCanvasSize(process.env.SOREN_GAME_INTERNAL_SIZE);
// Linux の headed 運用では XSHM が画面全体をキャプチャするため、ブラウザの
// タブバー/アドレスバー/自動テスト帯が配信に映り込む。--kiosk で Chrome UI を
// 消してゲームキャンバスだけを画面いっぱいに表示する。macOS の OBS window
// capture はウィンドウ内だけを撮るので kiosk は使わない (従来動作を維持)。
// SOREN_CHROME_KIOSK=0 で無効化できる。
//
// ADR 0009 Blocker 2: broadcast yield が活性なら、新規起動/クラッシュ再起動でも
// 最初は --kiosk で fullscreen map しない。activate/deactivate 時だけでなく、この
// 起動経路自身がブラウザ起動直前に状態ファイルを読み、レールに触れない小窓で
// 起動してから yield 形状へ収束する。非活性・壊れたファイル・期限切れでは従来どおり kiosk。
const STARTUP_YIELD_STATE_FILE = resolveYieldStateFile(__dirname, process.env);
const STARTUP_YIELD_WINDOWED = process.platform === 'linux' && !CHROME_HEADLESS && !CHROME_IGNORE_YIELD_STARTUP;
const CHROME_KIOSK_NORMAL = CHROME_LINUX_HEADED
  && String(process.env.SOREN_CHROME_KIOSK || '1') !== '0';
// OBS出力は30fpsなので、A1 LinuxではUnity描画も30fpsに上限を揃える。
// --disable-frame-rate-limit はXvfbで1fps化する不具合を避けるため維持しつつ、
// WebGLの重い描画だけを30fpsへ整流し、OBS encoderとPulseAudioへCPUを残す。
// 0で無効化。macOSは従来挙動を保つため既定0。
const GAME_RENDER_FPS_LIMIT = (() => {
  const fallback = process.platform === 'linux' ? 30 : 0;
  const parsed = Number(process.env.SOREN_GAME_RENDER_FPS ?? fallback);
  if (!Number.isFinite(parsed) || parsed <= 0) return 0;
  return Math.min(60, Math.max(5, Math.round(parsed)));
})();
const GAME_RENDER_HEALTH_INTERVAL_MS = 10000;
// Unity WebGL can crash Chrome when AudioContext.setSinkId() is applied to its
// context on some macOS audio graphs. Keep per-context routing opt-in; OBS
// application-audio capture is safer for the live game.
const CHROME_AUDIO_OUTPUT_LABEL = process.env.SOREN_CHROME_AUDIO_OUTPUT_LABEL || '';
// 起動時に音量スライダーを必要な範囲だけ下げる。
// AudioManager: 実音量 = defaultVolume * 0.125 * value (slider int 0..10, 既定3)。
// SE は既定 1.5 (=既定3の半分)。BGM は通常本線では触らず、並列評価などが env で指定する。
const SE_VOLUME_RAW = process.env.SOREN_SE_VOLUME ?? '1.5';
const BGM_VOLUME_RAW = process.env.SOREN_BGM_VOLUME ?? 'off';
const SE_VOLUME = parseUnityVolume(SE_VOLUME_RAW);
const BGM_VOLUME = parseUnityVolume(BGM_VOLUME_RAW);
const UNITY_RESTORE_VOLUMES = unityRestoreVolumes({ bgm: BGM_VOLUME, se: SE_VOLUME });
const UNITY_VOLUME_REAPPLY_MS = parseInt(process.env.SOREN_UNITY_VOLUME_REAPPLY_MS || '5000', 10);
const UNITY_AUDIO_WATCHDOG_MS = parseInt(process.env.SOREN_UNITY_AUDIO_WATCHDOG_MS || '10000', 10);
const UNITY_AUDIO_RECOVER_COOLDOWN_MS = parseInt(process.env.SOREN_UNITY_AUDIO_RECOVER_COOLDOWN_MS || '30000', 10);
const YIELD_UNITY_AUDIO_RECHECK_MS = Math.max(
  100,
  parseInt(process.env.SOREN_YIELD_AUDIO_RECHECK_MS || '1000', 10) || 1000,
);
const DIRECT_OVERLAY_CONFIG = loadDirectOverlayConfig();

function writeJsonAtomic(filePath, data) {
  const tmpPath = `${filePath}.tmp`;
  fs.writeFileSync(tmpPath, JSON.stringify(data));
  fs.renameSync(tmpPath, filePath);
}

const JEV_UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
function failClosedPlayerState() {
  process.env.SOREN_PLAYER_POLICY = 'existing';
  delete process.env.SOREN_JEV_PLAYER_GENERATION;
  delete process.env.SOREN_JEV_GAME_GENERATION;
  delete process.env.SOREN_JEV_RUN_ID;
}

function loadCommittedPlayerState() {
  try {
    const value = JSON.parse(fs.readFileSync(PLAYER_STATE_PATH, 'utf8'));
    if (!value || value.schema !== 1 || value.game !== 'sorengame') {
      failClosedPlayerState();
      return;
    }
    if (!['existing', 'jev'].includes(value.policy)) {
      failClosedPlayerState();
      return;
    }
    if (!Number.isInteger(value.player_generation) || value.player_generation < 0) {
      failClosedPlayerState();
      return;
    }
    if (value.policy === 'jev' && !JEV_UUID_RE.test(String(value.run_id || ''))) {
      failClosedPlayerState();
      return;
    }
    process.env.SOREN_PLAYER_POLICY = value.policy;
    process.env.SOREN_JEV_PLAYER_GENERATION = String(value.player_generation);
    if (Number.isInteger(value.game_generation) && value.game_generation >= 1) {
      process.env.SOREN_JEV_GAME_GENERATION = String(value.game_generation);
    }
    if (value.policy === 'jev') {
      process.env.SOREN_JEV_RUN_ID = value.run_id;
    } else {
      delete process.env.SOREN_JEV_RUN_ID;
      delete process.env.SOREN_JEV_GAME_GENERATION;
    }
  } catch (error) {
    // A missing snapshot is also a fail-closed existing policy. This matters
    // when an operator finishes a JEV corner while this long-lived bridge is
    // still running: stale JEV environment must never survive a state-file
    // replacement or removal.
    failClosedPlayerState();
  }
}

function removePlayerCapability() {
  try { fs.unlinkSync(PLAYER_CAPABILITY_PATH); } catch {}
}

function advertisePlayerCapability() {
  try {
    fs.mkdirSync(path.dirname(PLAYER_CAPABILITY_PATH), { recursive: true, mode: 0o700 });
    writeJsonAtomic(PLAYER_CAPABILITY_PATH, {
      schema: 1,
      game: 'sorengame',
      pid: process.pid,
      capabilities: ['player_policy_v1'],
      policies: ['existing', 'jev'],
      active_policy: process.env.SOREN_PLAYER_POLICY || 'existing',
      player_generation: Number.parseInt(process.env.SOREN_JEV_PLAYER_GENERATION || '0', 10) || 0,
      game_generation: Number.parseInt(process.env.SOREN_JEV_GAME_GENERATION || '', 10) || null,
      started_at: new Date().toISOString(),
    });
    try { fs.chmodSync(PLAYER_CAPABILITY_PATH, 0o600); } catch {}
  } catch (error) {
    console.warn(`[GAME-LIFECYCLE] player capability write failed: ${error.message}`);
  }
}

loadCommittedPlayerState();
function playerPolicyFingerprint() {
  return JSON.stringify([
    process.env.SOREN_PLAYER_POLICY || 'existing',
    process.env.SOREN_JEV_RUN_ID || '',
    process.env.SOREN_JEV_PLAYER_GENERATION || '',
    process.env.SOREN_JEV_GAME_GENERATION || '',
  ]);
}
let lastAdvertisedPlayerFingerprint = playerPolicyFingerprint();
function refreshCommittedPlayerState() {
  const before = playerPolicyFingerprint();
  loadCommittedPlayerState();
  const after = playerPolicyFingerprint();
  if (after !== before) {
    jevFrameSeq = 0;
    jevOpportunitySeq = 0;
    jevLastGameInstanceId = '';
    jevLastDropPieceId = null;
    jevGameInstanceId = null;
    jevLastPhase = null;
  }
  if (after !== lastAdvertisedPlayerFingerprint) {
    advertisePlayerCapability();
    lastAdvertisedPlayerFingerprint = after;
  }
}
let jevFrameSeq = 0;
let jevOpportunitySeq = 0;
let jevLastGameInstanceId = '';
let jevLastDropPieceId = null;
// Per-game identity nonce owned by this bridge (Issue #771 section 5.1). The
// sorengame build does not push one, so it starts fresh per bridge process and
// rotates on the observed terminal -> MOVE transition, never on score alone.
let jevGameInstanceId = null;
let jevLastPhase = null;

function jevIntegerEnv(name) {
  const value = Number.parseInt(process.env[name] || '', 10);
  return Number.isInteger(value) && value >= 0 ? value : null;
}

function annotateJevState(state) {
  if (!state || process.env.SOREN_PLAYER_POLICY !== 'jev') return state;
  const existing = state.jev_identity && typeof state.jev_identity === 'object'
    ? state.jev_identity
    : {};
  const next = state.next && typeof state.next === 'object' ? state.next : {};
  const runId = existing.run_id || process.env.SOREN_JEV_RUN_ID || null;
  const currentPhase = typeof state.state === 'string' ? state.state : null;
  const resolvedNonce = nextGameInstanceId({
    providedId: existing.game_instance_id || process.env.SOREN_JEV_GAME_INSTANCE_ID || null,
    previousPhase: jevLastPhase,
    currentPhase,
    currentId: jevGameInstanceId,
    generate: () => crypto.randomUUID(),
  });
  jevGameInstanceId = resolvedNonce.gameInstanceId;
  jevLastPhase = resolvedNonce.phase;
  const gameInstanceId = resolvedNonce.gameInstanceId;
  const gameGeneration = existing.game_generation ?? jevIntegerEnv('SOREN_JEV_GAME_GENERATION');
  const playerGeneration = existing.player_generation ?? jevIntegerEnv('SOREN_JEV_PLAYER_GENERATION');
  const dropPieceId = resolveDropPieceId({
    providedId: existing.drop_piece_id,
    nextId: next.id,
    pieces: state.pieces,
  });
  if (gameInstanceId !== jevLastGameInstanceId) {
    jevLastGameInstanceId = gameInstanceId;
    jevOpportunitySeq = 0;
    jevLastDropPieceId = null;
  }
  // A new bridge-provided current-piece id is an actual drop opportunity;
  // polling the same frame never increments it.  If the bridge cannot expose
  // the id, leave the opportunity absent and let the JEV runner fail closed.
  if (state.state === 'MOVE' && Number.isInteger(dropPieceId) && dropPieceId !== jevLastDropPieceId) {
    jevLastDropPieceId = dropPieceId;
    jevOpportunitySeq += 1;
  }
  const opportunitySeq = existing.opportunity_seq
    ?? state.opportunity_seq
    ?? state.opportunitySeq
    ?? (jevOpportunitySeq > 0 ? jevOpportunitySeq : null);
  jevFrameSeq += 1;
  return {
    ...state,
    jev_identity: {
      ...existing,
      ...(runId ? { run_id: runId } : {}),
      ...(gameInstanceId ? { game_instance_id: gameInstanceId } : {}),
      ...(gameGeneration != null ? { game_generation: gameGeneration } : {}),
      ...(playerGeneration != null ? { player_generation: playerGeneration } : {}),
      ...(opportunitySeq != null ? { opportunity_seq: opportunitySeq } : {}),
      ...(dropPieceId != null ? { drop_piece_id: dropPieceId } : {}),
      frame_seq: jevFrameSeq,
      observed_at: new Date().toISOString(),
      board_bounds: state.board_bounds || existing.board_bounds || { drop_x_min: -3, drop_x_max: 3 },
    },
  };
}

// page.evaluate has no built-in timeout.  When the renderer main thread
// wedges during the game-over sequence (docich#3154) the call stays pending
// forever while node timers keep running, so a Promise.race deadline still
// fires in exactly that failure mode: the bridge emits the existing
// [BRIDGE-FATAL] signature, which lib/bridge_recovery.sh's _br_fatal_in_log
// already turns into an automatic relaunch — no new monitoring is needed.
const EVALUATE_DEADLINE_MS = Number(process.env.SOREN_EVALUATE_DEADLINE_MS) || 30000;

// Set for the duration of a JEV drop dispatch so the deadline path can leave
// an outcome_unknown ack instead of silently losing the command outcome.
let activeJevDropCommand = null;

function bridgeFatalExit(reason) {
  try { console.error('[BRIDGE-FATAL] ' + reason); } catch {}
  const _f = setTimeout(() => process.exit(1), 3000);
  if (_f.unref) _f.unref();
  process.exit(1);
}

async function evaluateWithDeadline(page, fn, arg, label) {
  let timer;
  const deadline = new Promise((_, reject) => {
    timer = setTimeout(() => reject(new Error('EVALUATE_DEADLINE:' + label)), EVALUATE_DEADLINE_MS);
  });
  try {
    const call = arg === undefined ? page.evaluate(fn) : page.evaluate(fn, arg);
    return await Promise.race([call, deadline]);
  } catch (e) {
    if (e && e.message === 'EVALUATE_DEADLINE:' + label) {
      if (activeJevDropCommand) {
        try { writeJevAck(activeJevDropCommand, 'outcome_unknown', 'evaluate_deadline'); } catch {}
      }
      bridgeFatalExit('page.evaluate deadline exceeded (' + label + ')');
    }
    throw e;
  } finally {
    clearTimeout(timer);
  }
}

// Test hook: drives the JEV-outcome side of evaluateWithDeadline without a
// real drop dispatch.
function setActiveJevDropCommandForTest(command) {
  activeJevDropCommand = command;
}

function writeJevAck(command, status, reason = '') {
  if (!command || typeof command.run_id !== 'string' || !JEV_UUID_RE.test(command.run_id)) return;
  if (typeof command.game_instance_id !== 'string' || !JEV_UUID_RE.test(command.game_instance_id)) return;
  if (!Number.isInteger(command.opportunity_seq) || command.opportunity_seq < 1) return;
  // opportunity_seq restarts per game, so scope the ack by game instance too;
  // keying only on run_id made a second game in the same run collide with the
  // first game's ack (the runner then refused the command as a replay).
  const directory = path.join(JEV_ACK_ROOT, command.run_id, command.game_instance_id);
  const target = path.join(directory, `opportunity_${String(command.opportunity_seq).padStart(8, '0')}.json`);
  try {
    fs.mkdirSync(directory, { recursive: true, mode: 0o700 });
    let previous = null;
    try { previous = JSON.parse(fs.readFileSync(target, 'utf8')); } catch {}
    if (previous && ['accepted', 'outcome_unknown'].includes(previous.status) && previous.status !== status) return;
    if (previous?.status === 'accepted' && status === 'accepted') return;
    const payload = {
      schema_version: 1,
      status,
      ...(reason ? { reason } : {}),
      run_id: command.run_id,
      game_instance_id: command.game_instance_id,
      game_generation: command.game_generation,
      player_generation: command.player_generation,
      opportunity_seq: command.opportunity_seq,
      frame_seq: command.frame_seq,
      candidate_id: command.candidate_id,
      command_id: command.command_id,
      updated_at: new Date().toISOString(),
    };
    const temporary = `${target}.tmp`;
    fs.writeFileSync(temporary, JSON.stringify(payload), { mode: 0o600 });
    fs.chmodSync(temporary, 0o600);
    fs.renameSync(temporary, target);
    fs.chmodSync(target, 0o600);
  } catch (error) {
    console.warn(`[JEV] ack write failed: ${error.message}`);
  }
}

// canvas の CSS 表示領域の中央をクリックする。Unity キャンバスがウィンドウ/画面
// サイズに追従して拡大縮小しても、クリック位置がゲーム中央に一致するようにする
// (1280x720 固定の頃はハードコード (640,360) だった)。
async function clickGameCenter(page) {
  const rect = await page.evaluate(() => {
    const c = document.querySelector('canvas');
    if (!c) return null;
    const r = c.getBoundingClientRect();
    return { x: r.x, y: r.y, w: r.width, h: r.height };
  });
  const cx = rect && rect.w > 0 ? rect.x + rect.w / 2 : 960;
  const cy = rect && rect.h > 0 ? rect.y + rect.h / 2 : 540;
  await page.mouse.click(cx, cy);
}

function seedChromeTranslatePreferences(userDataDir) {
  const defaultDir = path.join(userDataDir, 'Default');
  const prefPath = path.join(defaultDir, 'Preferences');
  let prefs = {};
  try {
    if (fs.existsSync(prefPath)) {
      prefs = JSON.parse(fs.readFileSync(prefPath, 'utf-8'));
    }
  } catch {
    prefs = {};
  }

  prefs.profile = { ...(prefs.profile || {}), exit_type: 'Normal', exited_clean: true };
  prefs.translate = { ...(prefs.translate || {}), enabled: false };
  prefs.translate_blocked_languages = ['en', 'ja'];
  prefs.translate_site_blacklist = Array.from(new Set([
    ...(
      Array.isArray(prefs.translate_site_blacklist)
        ? prefs.translate_site_blacklist
        : []
    ),
    'localhost',
    '127.0.0.1',
  ]));
  prefs.intl = { ...(prefs.intl || {}), accept_languages: 'ja-JP,ja,en-US,en' };

  fs.mkdirSync(defaultDir, { recursive: true });
  writeJsonAtomic(prefPath, prefs);
}

function chromeAppPathFromExecutable(executablePath) {
  if (process.env.SOREN_CHROME_APP_PATH) return process.env.SOREN_CHROME_APP_PATH;
  const marker = '.app/Contents/MacOS/';
  const idx = executablePath.indexOf(marker);
  if (idx === -1) return '';
  return executablePath.slice(0, idx + '.app'.length);
}

function chromeExecutablePathFromAppPath(appPath) {
  if (!appPath) return '';
  const macosDir = path.join(appPath, 'Contents', 'MacOS');
  for (const name of ['Google Chrome', 'Google Chrome for Testing', 'Chromium']) {
    const candidate = path.join(macosDir, name);
    if (executableExists(candidate)) return candidate;
  }
  return '';
}

function chromeExecutablePath() {
  return process.env.SOREN_CHROME_EXECUTABLE_PATH || chromium.executablePath();
}

function executableExists(executablePath) {
  try {
    fs.accessSync(executablePath, fs.constants.X_OK);
    return true;
  } catch {
    return false;
  }
}

function systemChromeExecutablePath() {
  if (process.platform !== 'darwin') return '';
  const executablePath = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';
  return executableExists(executablePath) ? executablePath : '';
}

function systemChromeAppPath() {
  if (process.platform !== 'darwin') return '';
  const appPath = '/Applications/Google Chrome.app';
  return executableExists(chromeExecutablePathFromAppPath(appPath)) ? appPath : '';
}

function chromeFallbackAppPaths(primaryAppPath) {
  const raw = Object.prototype.hasOwnProperty.call(process.env, 'SOREN_CHROME_OPEN_FALLBACK_APP_PATHS')
    ? process.env.SOREN_CHROME_OPEN_FALLBACK_APP_PATHS
    : '';
  if (isDisabledEnvValue(raw)) return [];
  const candidates = String(raw || '').split(',').map(v => v.trim()).filter(Boolean);
  const systemApp = systemChromeAppPath();
  if (systemApp) candidates.push(systemApp);
  const primaryResolved = primaryAppPath ? path.resolve(primaryAppPath) : '';
  const seen = new Set();
  const result = [];
  for (const candidate of candidates) {
    const resolved = path.resolve(candidate);
    if (resolved === primaryResolved || seen.has(resolved)) continue;
    if (!executableExists(chromeExecutablePathFromAppPath(candidate))) continue;
    seen.add(resolved);
    result.push(candidate);
  }
  return result;
}

function chromeFallbackExecutablePaths(primaryExecutablePath) {
  const raw = Object.prototype.hasOwnProperty.call(process.env, 'SOREN_CHROME_FALLBACK_EXECUTABLE_PATHS')
    ? process.env.SOREN_CHROME_FALLBACK_EXECUTABLE_PATHS
    : '';
  if (isDisabledEnvValue(raw)) return [];
  const candidates = String(raw || '').split(',').map(v => v.trim()).filter(Boolean);
  const systemChrome = systemChromeExecutablePath();
  if (systemChrome) candidates.push(systemChrome);
  const primaryResolved = primaryExecutablePath ? path.resolve(primaryExecutablePath) : '';
  const seen = new Set();
  const result = [];
  for (const candidate of candidates) {
    const resolved = path.resolve(candidate);
    if (resolved === primaryResolved || seen.has(resolved)) continue;
    if (!executableExists(candidate)) continue;
    seen.add(resolved);
    result.push(candidate);
  }
  return result;
}

function playwrightHeadlessShellExecutablePath() {
  if (process.platform !== 'darwin') return '';
  const candidates = [];
  const primary = chromeExecutablePath();
  const match = primary.match(/^(.*\/ms-playwright\/)chromium-(\d+)\//);
  if (match) {
    candidates.push(path.join(
      match[1],
      `chromium_headless_shell-${match[2]}`,
      'chrome-headless-shell-mac-arm64',
      'chrome-headless-shell',
    ));
  }
  const root = process.env.PLAYWRIGHT_BROWSERS_PATH ||
    (process.env.HOME ? path.join(process.env.HOME, 'Library', 'Caches', 'ms-playwright') : '');
  try {
    for (const dirent of fs.readdirSync(root, { withFileTypes: true }).sort((a, b) => b.name.localeCompare(a.name))) {
      if (!dirent.isDirectory() || !dirent.name.startsWith('chromium_headless_shell-')) continue;
      candidates.push(path.join(root, dirent.name, 'chrome-headless-shell-mac-arm64', 'chrome-headless-shell'));
    }
  } catch {}
  for (const candidate of candidates) {
    if (executableExists(candidate)) return candidate;
  }
  return '';
}

function headlessCrashpadFallbackExecutablePaths(primaryExecutablePath) {
  const candidates = [
    playwrightHeadlessShellExecutablePath(),
    primaryExecutablePath,
    ...chromeFallbackExecutablePaths(primaryExecutablePath),
  ].filter(Boolean);
  const seen = new Set();
  const result = [];
  for (const candidate of candidates) {
    const resolved = path.resolve(candidate);
    if (seen.has(resolved) || !executableExists(candidate)) continue;
    seen.add(resolved);
    result.push(candidate);
  }
  return result;
}

function isPlaywrightHeadlessShellExecutable(executablePath) {
  return path.basename(String(executablePath || '')) === 'chrome-headless-shell';
}

function headlessCrashpadFallbackArgs(executablePath, launchArgs) {
  if (!isPlaywrightHeadlessShellExecutable(executablePath)) return launchArgs;
  return [
    ...launchArgs,
    '--single-process',
    '--no-zygote',
    '--disable-gpu',
  ];
}

function isRegularMacChrome(executablePath, appPath = '') {
  if (process.platform !== 'darwin') return false;
  return String(appPath || '').endsWith('/Google Chrome.app') ||
    String(executablePath || '').includes('/Google Chrome.app/Contents/MacOS/Google Chrome');
}

async function waitForCdpBrowser(port, timeoutMs = parseInt(process.env.SOREN_CDP_ATTACH_TIMEOUT_MS || '30000', 10)) {
  const startedAt = Date.now();
  await waitForCdpHttp(port, timeoutMs);
  const deadline = Date.now() + Math.max(1000, timeoutMs - (Date.now() - startedAt));
  let lastError = null;
  while (Date.now() < deadline) {
    try {
      return await chromium.connectOverCDP(`http://127.0.0.1:${port}`);
    } catch (err) {
      lastError = err;
      await new Promise(resolve => setTimeout(resolve, 250));
    }
  }
  throw lastError || new Error(`CDP did not become ready on port ${port}`);
}

async function waitForCdpHttp(port, timeoutMs = 10000) {
  const deadline = Date.now() + timeoutMs;
  let lastError = null;
  while (Date.now() < deadline) {
    try {
      const res = await fetch(`http://127.0.0.1:${port}/json/version`);
      if (res.ok) return true;
      lastError = new Error(`CDP HTTP ${res.status}`);
    } catch (err) {
      lastError = err;
    }
    await new Promise(resolve => setTimeout(resolve, 250));
  }
  throw lastError || new Error(`CDP HTTP did not become ready on port ${port}`);
}

function isCrashpadPermissionLaunchFailure(error) {
  const text = String((error && (error.stack || error.message)) || error || '');
  return /crashpad|Crashpad|settings\.dat|SIGABRT|Permission denied/.test(text);
}

function isMacOpenExecutableMissingFailure(error) {
  const text = String((error && (error.stack || error.message)) || error || '');
  return /kLSNoExecutableErr|executable is missing|NSOSStatusErrorDomain Code=-10827/.test(text);
}

function launchChromiumExecutableDetached(executablePath, userDataDir, args, launchEnv) {
  const stderrPath = path.join(userDataDir, 'soren_chrome_detached.stderr.log');
  fs.mkdirSync(userDataDir, { recursive: true });
  let stderrFd = 'ignore';
  try {
    stderrFd = fs.openSync(stderrPath, 'a');
  } catch {
    stderrFd = 'ignore';
  }
  const child = spawn(executablePath, [`--user-data-dir=${userDataDir}`, ...args], {
    detached: true,
    env: launchEnv,
    stdio: ['ignore', 'ignore', stderrFd],
  });
  child.unref();
  return child;
}

function isDisabledEnvValue(value) {
  return ['0', 'false', 'no', 'off'].includes(String(value || '').toLowerCase());
}

function macOpenFallbackAppNames() {
  const raw = Object.prototype.hasOwnProperty.call(process.env, 'SOREN_CHROME_OPEN_FALLBACK_APP_NAME')
    ? process.env.SOREN_CHROME_OPEN_FALLBACK_APP_NAME
    : 'Google Chrome';
  if (!raw || isDisabledEnvValue(raw)) return [];
  return String(raw).split(',').map(v => v.trim()).filter(Boolean);
}

function macOpenFallbackBundleIds() {
  const raw = Object.prototype.hasOwnProperty.call(process.env, 'SOREN_CHROME_OPEN_FALLBACK_BUNDLE_ID')
    ? process.env.SOREN_CHROME_OPEN_FALLBACK_BUNDLE_ID
    : 'com.google.chrome.for.testing,com.google.Chrome';
  if (!raw || isDisabledEnvValue(raw)) return [];
  return String(raw).split(',').map(v => v.trim()).filter(Boolean);
}

function shellQuote(value) {
  return `'${String(value).replace(/'/g, `'\\''`)}'`;
}

// Cross-process mutex for Chrome-for-Testing LAUNCHES (see lib/chrome_launch_lock.mjs):
// serialize the macOS app-registration window so this bridge's launch never races a
// wildcard candidate / sibling launch into a _RegisterApplication SIGABRT (crash
// 2026-06-02 16:23). Dynamic + best-effort; candidate copies of this file run
// ATTACH_ONLY and never reach a launch, so they never import it.
let _chromeLaunchLockMod = null;
async function chromeLaunchLock() {
  if (_chromeLaunchLockMod) return _chromeLaunchLockMod;
  try {
    _chromeLaunchLockMod = await import('./lib/chrome_launch_lock.mjs');
  } catch {
    _chromeLaunchLockMod = { acquireChromeLaunchLock: async () => false, releaseChromeLaunchLock: async () => {} };
  }
  return _chromeLaunchLockMod;
}

async function macOpenChromium(openArgs, launchEnv) {
  const lock = await chromeLaunchLock();
  const held = await lock.acquireChromeLaunchLock();
  try {
    const shellCommand = `exec /usr/bin/open ${openArgs.map(shellQuote).join(' ')}`;
    const openTimeoutSec = Math.max(
      3,
      Math.min(60, Number(process.env.SOREN_CHROME_OPEN_TIMEOUT_SEC || '20') || 20),
    );
    const openTimeoutMs = Math.round(openTimeoutSec * 1000);
    await new Promise((resolve, reject) => {
      execFile('/bin/zsh', ['-lc', shellCommand], { env: launchEnv, timeout: openTimeoutMs }, (err) => {
        if (err) reject(err);
        else resolve();
      });
    });
  } finally {
    // Hold a settle (in release) so the next launcher waits out this Chrome's
    // NSApplication-init registration before starting its own.
    await lock.releaseChromeLaunchLock(held);
  }
}

async function launchPersistentContextWithoutFocus(userDataDir, args, opts = {}) {
  const force = Boolean(opts.force);
  if (process.platform !== 'darwin' || (!force && process.env.SOREN_CHROME_NO_FOCUS_LAUNCH === '0')) {
    return null;
  }
  if (process.env.SOREN_CHROME_ATTACH_ONLY === '1') {
    const browser = await waitForCdpBrowser(CDP_PORT);
    const context = browser.contexts()[0];
    if (!context) {
      await browser.close().catch(() => {});
      throw new Error('attached Chromium has no default context');
    }
    console.log('[NO-FOCUS] attached to prelaunched Chromium via CDP');
    return { browser, context };
  }
  if (!force && process.env.SOREN_CHROME_FORCE_PLAYWRIGHT_LAUNCH === '1') {
    return null;
  }

  const executablePath = chromeExecutablePath();
  const appPath = chromeAppPathFromExecutable(executablePath);

  fs.mkdirSync(userDataDir, { recursive: true });
  const openArgs = [
    '-g',
    '-n',
    appPath,
    '--args',
    `--user-data-dir=${userDataDir}`,
    ...args,
  ];

  const launchEnv = browserLaunchEnv(userDataDir, executablePath, { launchServices: true });
  let launched = false;
  if (appPath) {
    await macOpenChromium(openArgs, launchEnv).then(() => {
      launched = true;
    }).catch(async err => {
      if (!isMacOpenExecutableMissingFailure(err)) throw err;
      console.error(`[NO-FOCUS] macOS open app-path failed (${appPath}): ${err.message}`);
      const allowDetachedOpenMissingFallback = !isDisabledEnvValue(
        process.env.SOREN_CHROME_DETACHED_FALLBACK_ON_OPEN_MISSING || '1',
      );
      if (allowDetachedOpenMissingFallback) {
        try {
          console.error('[NO-FOCUS] macOS open app-path missing executable; trying detached Chrome executable fallback');
          await launchDetachedChromeFallback(userDataDir, args, executablePath);
          launched = true;
          return;
        } catch (detachedErr) {
          console.error(`[NO-FOCUS] detached Chrome executable fallback failed: ${detachedErr.message}`);
        }
      }
      const fallbackNames = macOpenFallbackAppNames();
      let lastFallbackErr = err;
      for (const fallbackAppPath of chromeFallbackAppPaths(appPath)) {
        const fallbackOpenArgs = [
          '-g',
          '-n',
          fallbackAppPath,
          '--args',
          `--user-data-dir=${userDataDir}`,
          ...args,
        ];
        const fallbackExecutablePath = chromeExecutablePathFromAppPath(fallbackAppPath) || executablePath;
        try {
          await macOpenChromium(fallbackOpenArgs, browserLaunchEnv(userDataDir, fallbackExecutablePath, { launchServices: true }));
          console.error(`[NO-FOCUS] macOS open app-path fallback launched: ${fallbackAppPath}`);
          launched = true;
          return;
        } catch (fallbackErr) {
          lastFallbackErr = fallbackErr;
          console.error(`[NO-FOCUS] macOS open app-path fallback failed (${fallbackAppPath}): ${fallbackErr.message}`);
        }
      }
      for (const appName of fallbackNames) {
        const fallbackOpenArgs = [
          '-g',
          '-n',
          '-a',
          appName,
          '--args',
          `--user-data-dir=${userDataDir}`,
          ...args,
        ];
        try {
          await macOpenChromium(fallbackOpenArgs, launchEnv);
          console.error(`[NO-FOCUS] macOS open app-name fallback launched: ${appName}`);
          launched = true;
          return;
        } catch (fallbackErr) {
          lastFallbackErr = fallbackErr;
          console.error(`[NO-FOCUS] macOS open app-name fallback failed (${appName}): ${fallbackErr.message}`);
        }
      }
      for (const bundleId of macOpenFallbackBundleIds()) {
        const fallbackOpenArgs = [
          '-g',
          '-n',
          '-b',
          bundleId,
          '--args',
          `--user-data-dir=${userDataDir}`,
          ...args,
        ];
        try {
          await macOpenChromium(fallbackOpenArgs, launchEnv);
          console.error(`[NO-FOCUS] macOS open bundle-id fallback launched: ${bundleId}`);
          launched = true;
          return;
        } catch (fallbackErr) {
          lastFallbackErr = fallbackErr;
          console.error(`[NO-FOCUS] macOS open bundle-id fallback failed (${bundleId}): ${fallbackErr.message}`);
        }
      }
      if (!force) throw lastFallbackErr;
    });
  } else if (!force) {
    return null;
  }

  if (launched) {
    try {
      await waitForCdpHttp(CDP_PORT);
    } catch (err) {
      if (!force) throw err;
      console.error(`[CRASHPAD] macOS open launch did not expose CDP; retrying detached Chrome fallback: ${err.message}`);
      launched = false;
    }
  }
  if (!launched && force) {
    await launchDetachedChromeFallback(userDataDir, args, executablePath);
  }

  const browser = await waitForCdpBrowser(CDP_PORT);
  const context = browser.contexts()[0];
  if (!context) {
    await browser.close().catch(() => {});
    throw new Error('background-launched Chromium has no default context');
  }
  console.log('[NO-FOCUS] Chromium launched in background via macOS open -g');
  return { browser, context };
}

async function launchDetachedChromeFallback(userDataDir, args, primaryExecutablePath) {
  const candidates = [
    primaryExecutablePath,
    ...chromeFallbackExecutablePaths(primaryExecutablePath),
  ].filter(Boolean);
  let lastErr = null;
  for (const candidatePath of candidates) {
    const launchEnv = browserLaunchEnv(userDataDir, candidatePath, { launchServices: false });
    let child = null;
    try {
      console.error(`[CRASHPAD] retrying detached Chrome executable: ${candidatePath}`);
      const lock = await chromeLaunchLock();
      const held = await lock.acquireChromeLaunchLock();
      try {
        child = launchChromiumExecutableDetached(candidatePath, userDataDir, args, launchEnv);
      } finally {
        await lock.releaseChromeLaunchLock(held); // settle covers the registration window
      }
      await waitForCdpHttp(CDP_PORT);
      if (candidatePath !== primaryExecutablePath) {
        console.error(`[CRASHPAD] detached Chrome fallback launched: ${candidatePath}`);
      }
      return;
    } catch (err) {
      lastErr = err;
      console.error(`[CRASHPAD] detached Chrome executable failed (${candidatePath}): ${err.message}`);
      if (child) {
        try { child.kill('SIGTERM'); } catch {}
      }
    }
  }
  throw lastErr || new Error('detached Chrome fallback failed');
}

function browserLaunchEnv(userDataDir, executablePathOverride = null, opts = {}) {
  const env = { ...process.env };
  // Keep Chrome's macOS config/Crashpad writes inside the per-slot profile.
  // Sharing the real ~/Library/Application Support/Google Crashpad database
  // across parallel slots can make all of them SIGABRT on macOS.
  const chromeHomeDir = env.SOREN_CHROME_HOME || path.join(userDataDir, 'chrome_home');
  const useRealMacHome = ['1', 'true', 'yes', 'on'].includes(String(env.SOREN_CHROME_USE_REAL_HOME || '').toLowerCase());
  const cffixedHomeSetting = String(env.SOREN_CHROME_SET_CFFIXED_HOME || '').toLowerCase();
  const setCffixedHome = cffixedHomeSetting
    ? ['1', 'true', 'yes', 'on'].includes(cffixedHomeSetting)
    : !useRealMacHome;
  const homeDir = useRealMacHome
    ? (env.SOREN_LAUNCHSERVICES_HOME || env.HOME || chromeHomeDir)
    : chromeHomeDir;
  const configHome = useRealMacHome ? '' : (env.XDG_CONFIG_HOME || path.join(homeDir, '.config'));
  const cacheHome = useRealMacHome ? '' : (env.XDG_CACHE_HOME || path.join(homeDir, '.cache'));
  const tmpDir = env.TMPDIR || (useRealMacHome ? '' : path.join(userDataDir, 'tmp'));
  for (const dir of [chromeHomeDir, homeDir, configHome, cacheHome, tmpDir]) {
    if (dir) fs.mkdirSync(dir, { recursive: true });
  }
  if (homeDir) env.HOME = homeDir;
  if (useRealMacHome) {
    delete env.CFFIXED_USER_HOME;
    delete env.XDG_CONFIG_HOME;
    delete env.XDG_CACHE_HOME;
  } else if (setCffixedHome) {
    env.CFFIXED_USER_HOME = chromeHomeDir;
  } else {
    delete env.CFFIXED_USER_HOME;
  }
  if (configHome) env.XDG_CONFIG_HOME = configHome;
  if (cacheHome) env.XDG_CACHE_HOME = cacheHome;
  if (tmpDir) env.TMPDIR = tmpDir;
  return env;
}

async function withBrowserLaunchEnv(userDataDir, fn, executablePathOverride = null, opts = {}) {
  const launchEnv = browserLaunchEnv(userDataDir, executablePathOverride, opts);
  const keys = ['HOME', 'CFFIXED_USER_HOME', 'XDG_CONFIG_HOME', 'XDG_CACHE_HOME', 'TMPDIR'];
  const saved = {};
  for (const key of keys) {
    saved[key] = process.env[key];
    if (launchEnv[key]) process.env[key] = launchEnv[key];
    else delete process.env[key];
  }
  try {
    return await fn(launchEnv);
  } finally {
    for (const key of keys) {
      if (typeof saved[key] === 'undefined') delete process.env[key];
      else process.env[key] = saved[key];
    }
  }
}

async function applyUnityVolume(page, label, objectName, methodName, volume, attempts = 10) {
  if (volume == null || !Number.isFinite(volume)) return { configured: false, applied: false };

  let applied = false;
  for (let i = 0; i < attempts; i++) {
    try {
      const ok = await page.evaluate(({ objectName: targetObject, methodName: targetMethod, value }) => {
        if (!window.unityInstance || typeof window.unityInstance.SendMessage !== 'function') return false;
        window.unityInstance.SendMessage(targetObject, targetMethod, value);
        return true;
      }, { objectName, methodName, value: volume });
      if (ok) { applied = true; break; }
    } catch {}
    await page.waitForTimeout(1000);
  }
  console.log(applied
    ? `${label} volume set to ${volume}`
    : `WARNING: failed to set ${label} volume (unityInstance/AudioManager unavailable)`);
  return { configured: true, applied };
}

async function setUnityYieldAudioMuted(page, active, audioDiagLog = () => {}) {
  try {
    const result = await withTimeout(page.evaluate(({ active: muted, restoreBgm, restoreSe }) => {
      window.__sorenYieldAudioMuted = Boolean(muted);
      if (!window.unityInstance || typeof window.unityInstance.SendMessage !== 'function') {
        return { applied: false, muted: Boolean(muted) };
      }
      if (muted) {
        window.unityInstance.SendMessage('Audio Manager', 'SetBGMVolume', 0);
        window.unityInstance.SendMessage('Audio Manager', 'SetSEVolume', 0);
        window.__sorenYieldAudioMutedApplied = true;
        return { applied: true, muted: true };
      }
      if (window.__sorenYieldAudioMutedApplied) {
        window.unityInstance.SendMessage('Audio Manager', 'SetBGMVolume', restoreBgm);
        window.unityInstance.SendMessage('Audio Manager', 'SetSEVolume', restoreSe);
        window.__sorenYieldAudioMutedApplied = false;
        return { applied: true, muted: false, restored: true };
      }
      return { applied: true, muted: false, restored: false };
    }, {
      active: Boolean(active),
      restoreBgm: UNITY_RESTORE_VOLUMES.bgm,
      restoreSe: UNITY_RESTORE_VOLUMES.se,
    }), 3000, 'yield unity audio');
    audioDiagLog(`[YIELD-AUDIO] muted=${Boolean(active)} ${JSON.stringify(result)}`);
    return result;
  } catch (e) {
    audioDiagLog(`[YIELD-AUDIO-ERROR] muted=${Boolean(active)} ${(e && e.message) || String(e)}`);
    return null;
  }
}

async function installUnityVolumeReapply(page, { yieldMuted = false } = {}) {
  const bgmVolume = (BGM_VOLUME != null && Number.isFinite(BGM_VOLUME)) ? BGM_VOLUME : null;
  const seVolume = (SE_VOLUME != null && Number.isFinite(SE_VOLUME)) ? SE_VOLUME : null;

  await page.evaluate(({
    bgmVolume: nextBgm,
    seVolume: nextSe,
    intervalMs,
    yieldMuted: initialYieldMuted,
    restoreBgm,
    restoreSe,
  }) => {
    window.__sorenYieldAudioMuted = Boolean(initialYieldMuted);
    const apply = () => {
      try {
        if (window.__sorenGameLifecycleStopped) return;
        if (!window.unityInstance || typeof window.unityInstance.SendMessage !== 'function') return;
        if (window.__sorenYieldAudioMuted) {
          window.unityInstance.SendMessage('Audio Manager', 'SetBGMVolume', 0);
          window.unityInstance.SendMessage('Audio Manager', 'SetSEVolume', 0);
          window.__sorenYieldAudioMutedApplied = true;
          return;
        }
        if (nextBgm != null) {
          window.unityInstance.SendMessage('Audio Manager', 'SetBGMVolume', nextBgm);
        } else if (window.__sorenYieldAudioMutedApplied) {
          window.unityInstance.SendMessage('Audio Manager', 'SetBGMVolume', restoreBgm);
        }
        if (nextSe != null) {
          window.unityInstance.SendMessage('Audio Manager', 'SetSEVolume', nextSe);
        } else if (window.__sorenYieldAudioMutedApplied) {
          window.unityInstance.SendMessage('Audio Manager', 'SetSEVolume', restoreSe);
        }
        if (window.__sorenYieldAudioMutedApplied) window.__sorenYieldAudioMutedApplied = false;
      } catch (_) {
        // Unity may not be ready during scene loads; the next tick will retry.
      }
    };
    apply();
    if (Number.isFinite(intervalMs) && intervalMs > 0 && !window.__sorenUnityVolumeReapplyTimer) {
      window.__sorenUnityVolumeReapplyTimer = setInterval(apply, intervalMs);
    }
  }, {
    bgmVolume,
    seVolume,
    intervalMs: UNITY_VOLUME_REAPPLY_MS,
    yieldMuted,
    restoreBgm: UNITY_RESTORE_VOLUMES.bgm,
    restoreSe: UNITY_RESTORE_VOLUMES.se,
  });
}

// Hardened static file server (docich issue #36): binds to loopback only by
// default, enforces GET/HEAD + an extension allowlist, and resolves every
// request path through a canonical-path containment check (lib/static_file_server.mjs)
// before touching the filesystem. This function only wires that generic
// server to soviet_local's own overlay routes and the Unity canvas-size
// rewrite; it does not itself decide what is safe to serve.
function startServer() {
  const { listen } = createStaticFileServer({
    buildDir: BUILD_DIR,
    bindAddress: STATIC_BIND_ADDRESS,
    beforeStatic(req, res, requestPath) {
      if (DIRECT_OVERLAY_CONFIG.enabled
        && DIRECT_OVERLAY_CONFIG.broadcast?.stateRoute === requestPath) {
        const noCache = {
          'Cache-Control': 'no-store, no-cache, must-revalidate',
          'Pragma': 'no-cache',
          'Expires': '0',
        };
        try {
          const payload = buildDirectBroadcastOverlayState(DIRECT_OVERLAY_CONFIG.broadcast);
          res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8', ...noCache });
          res.end(JSON.stringify(payload));
        } catch {
          res.writeHead(503, { 'Content-Type': 'application/json; charset=utf-8', ...noCache });
          res.end(JSON.stringify({ version: 1, error: 'broadcast overlay state unavailable' }));
        }
        return true;
      }
      const directOverlaySurface = DIRECT_OVERLAY_CONFIG.enabled
        ? DIRECT_OVERLAY_CONFIG.surfaces.find((item) => item.route === requestPath)
        : null;
      if (directOverlaySurface) {
        const noCache = {
          'Cache-Control': 'no-store, no-cache, must-revalidate',
          'Pragma': 'no-cache',
          'Expires': '0',
        };
        res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8', ...noCache });
        if (directOverlaySurfaceVisible(directOverlaySurface)
          && fs.existsSync(directOverlaySurface.htmlFile)) {
          fs.createReadStream(directOverlaySurface.htmlFile).pipe(res);
        } else {
          res.end(directOverlayIdleHtml());
        }
        return true;
      }
      return false;
    },
    rewriteFile(filePath) {
      if (GAME_INTERNAL_SIZE && path.basename(filePath) === 'index.html') {
        const html = fs.readFileSync(filePath, 'utf8');
        return rewriteUnityCanvasSize(html, GAME_INTERNAL_SIZE);
      }
      return null;
    },
    onStartupInfo(info) {
      console.log(`Static server bound to ${info.boundAddress}:${info.boundPort} (family=${info.boundFamily}, document root hash=${info.documentRootHash})`);
    },
  });
  return listen(SERVE_PORT);
}

// Read commands from commands.txt (same format as soviet_game.mjs)
function readCommands() {
  try {
    if (!fs.existsSync(COMMAND_FILE)) return [];
    const content = fs.readFileSync(COMMAND_FILE, 'utf-8').trim();
    if (!content) return [];

    const lines = content.split('\n').filter(l => l.trim());
    const commands = [];

    for (const line of lines) {
      const trimmed = line.trim();
      if (trimmed.toLowerCase() === 'retry') {
        commands.push({ action: 'retry' });
      } else if (trimmed.startsWith('[')) {
        try {
          commands.push(...JSON.parse(trimmed));
        } catch (e) {
          console.log('Failed to parse JSON:', trimmed);
        }
      } else if (trimmed.toLowerCase() === 'mute') {
        commands.push({ action: 'mute' });
      } else if (trimmed.toLowerCase() === 'unmute') {
        commands.push({ action: 'unmute' });
      } else {
        // x,y format (canvas coords) — convert to game X coord
        const parts = trimmed.split(',').map(s => parseInt(s.trim()));
        if (parts.length === 2 && !isNaN(parts[0]) && !isNaN(parts[1])) {
          // Convert canvas X (410-830 range) to game X (-3 to +3 range)
          const boardL = 410, boardR = 830;
          const gameX = ((parts[0] - boardL) / (boardR - boardL)) * 6 - 3;
          const clampedX = Math.max(-3.0, Math.min(3.0, gameX));
          commands.push({ action: 'drop', x: clampedX });
        }
      }
    }
    return commands;
  } catch (e) {
    console.error('Error reading commands:', e);
    return [];
  }
}

function clearCommands() {
  try { fs.writeFileSync(COMMAND_FILE, ''); } catch (e) {}
}

// Get game state from JS Bridge
async function getGameState(page) {
  try {
    // Player changes are committed at a GAMEOVER boundary without restarting
    // this bridge. Refresh the durable snapshot before every observation so
    // the next JEV game gets its identity and the finish path clears it from
    // the same long-lived process.
    refreshCommittedPlayerState();
    const state = await evaluateWithDeadline(page, () => window.__sorenGameState, undefined, 'getGameState');
    const annotated = annotateJevState(state || null);
    gameObservation.observe(annotated);
    return annotated;
  } catch (e) {
    gameObservation.observe(null);
    console.error('Error getting game state:', e.message);
    return null;
  }
}

// Write game state to JSON file for AI loop
function writeGameState(state) {
  if (!state) return;
  const persisted = state.jev_identity ? state : annotateJevState(state);
  fs.writeFileSync(GAME_STATE_PATH, JSON.stringify(persisted, null, 2));
}

function writeAudioHealth(health) {
  try {
    fs.mkdirSync(path.dirname(AUDIO_HEALTH_FILE), { recursive: true });
    fs.writeFileSync(AUDIO_HEALTH_FILE, JSON.stringify({
      updatedAt: new Date().toISOString(),
      ...health,
    }, null, 2));
  } catch {}
}

function readCachedSinkId() {
  try {
    const v = fs.readFileSync(AUDIO_SINK_CACHE_FILE, 'utf8').trim();
    return /^[0-9a-f]{16,}$/i.test(v) ? v : '';
  } catch {
    return '';
  }
}

function writeCachedSinkId(deviceId) {
  if (!deviceId || !/^[0-9a-f]{16,}$/i.test(deviceId)) return;
  if (writeCachedSinkId._last === deviceId) return;
  try {
    fs.mkdirSync(path.dirname(AUDIO_SINK_CACHE_FILE), { recursive: true });
    fs.writeFileSync(AUDIO_SINK_CACHE_FILE, `${deviceId}\n`);
    writeCachedSinkId._last = deviceId;
  } catch {}
}

function withTimeout(promise, ms, label) {
  let timer;
  return Promise.race([
    Promise.resolve(promise).finally(() => clearTimeout(timer)),
    new Promise((_, reject) => {
      timer = setTimeout(() => reject(new Error(`${label} timed out after ${ms}ms`)), ms);
    }),
  ]);
}

function lifecycleRequestIsCurrent(control) {
  const request = readGameLifecycleRequest(GAME_LIFECYCLE_DIR);
  return lifecycleControlMatches(control, request);
}

function lifecycleDeadlineActive(record) {
  const deadline = Number(record?.deadline_epoch);
  return Number.isFinite(deadline) && deadline > Date.now() / 1000;
}

function lifecycleAckAllows(control, actions) {
  const request = readGameLifecycleRequest(GAME_LIFECYCLE_DIR);
  if (!lifecycleControlMatches(control, request)) return false;
  const ack = readGameLifecycleAck(GAME_LIFECYCLE_DIR);
  return lifecycleAckMatches(control, ack, actions);
}

function lifecycleStopControlStillCurrent(control) {
  return lifecycleStopRequestStillCurrent(control);
}

function lifecycleStopRequestStillCurrent(control) {
  const request = readGameLifecycleRequest(GAME_LIFECYCLE_DIR);
  const current = readGameLifecycleControl(GAME_LIFECYCLE_DIR);
  const ack = readGameLifecycleAck(GAME_LIFECYCLE_DIR);
  return lifecycleControlMatches(control, request, 'stop')
    && lifecycleControlMatches(current, request, 'stop')
    && lifecycleRecordMatches(current, control)
    && lifecycleAckMatches(current, ack, ['stop_requested'])
    && lifecycleDeadlineActive(request);
}

// Once the broker has atomically changed the acknowledgement to `stopping`,
// the bridge has crossed the no-restore fence.  A deadline expiring while
// Unity/audio/browser teardown is in flight must not make us claim that the
// already-Quit'ed page was restored, so this check intentionally omits the
// deadline test while retaining the complete request identity.
function lifecycleStopFenceStillCurrent(control) {
  const request = readGameLifecycleRequest(GAME_LIFECYCLE_DIR);
  const current = readGameLifecycleControl(GAME_LIFECYCLE_DIR);
  const ack = readGameLifecycleAck(GAME_LIFECYCLE_DIR);
  return lifecycleControlMatches(control, request, 'stop')
    && lifecycleControlMatches(current, request, 'stop')
    && lifecycleRecordMatches(current, control)
    && lifecycleAckMatches(current, ack, ['stopping']);
}

// Currency gate for every stop-path game_resource.json write (unsupported,
// failed, stopped).  The bridge has no lock: without this re-check a stale
// bridge overwrites a newer request's resource (last-writer-wins) after the
// <=2s health fetch or the 2-3.5s audio wait.  Verifies the full identity
// (request_id/game/generation/deadline_epoch/deadline_at, schema==1 via
// lifecycle*Matches) still matches the control being processed AND the ack is
// still stop_requested/stopping.  Intentionally omits the deadline-active
// test: after the claim fence a deadline expiring mid-teardown must not cause
// a stale overwrite or a false restore claim.
function lifecycleStopWriteStillCurrent(control) {
  const request = readGameLifecycleRequest(GAME_LIFECYCLE_DIR);
  const current = readGameLifecycleControl(GAME_LIFECYCLE_DIR);
  const ack = readGameLifecycleAck(GAME_LIFECYCLE_DIR);
  return lifecycleControlMatches(control, request, 'stop')
    && lifecycleControlMatches(current, request, 'stop')
    && lifecycleRecordMatches(current, control)
    && lifecycleAckMatches(current, ack, ['stop_requested', 'stopping']);
}

// Bridge-vs-improve safety probe.  The bridge never touches improve/AI (no
// PID kills here by design; the shell pauses improvements before broker
// stop).  A direct control.json stop without the shell pause would leak
// improve jobs, so when this returns active the caller logs loudly and tags
// resource evidence with {improve_still_active:true} but still proceeds.
function lifecycleImproveStillActive() {
  try {
    const markerPath = path.join(__dirname, 'tmp', 'state', 'main_strategy_runner_active.json');
    if (fs.existsSync(markerPath)) {
      try {
        const marker = JSON.parse(fs.readFileSync(markerPath, 'utf8'));
        const pid = Number(marker?.pid);
        if (Number.isInteger(pid) && pid > 0) {
          try {
            process.kill(pid, 0);
            return { active: true, source: 'main_strategy_runner_active.json', pid };
          } catch {}
        }
      } catch {}
    }
  } catch {}
  try {
    const pidPath = path.join(__dirname, 'tmp', 'state', 'improve_daemon.pid');
    if (fs.existsSync(pidPath)) {
      const pid = Number(String(fs.readFileSync(pidPath, 'utf8')).trim());
      if (Number.isInteger(pid) && pid > 0) {
        try {
          process.kill(pid, 0);
          return { active: true, source: 'improve_daemon.pid', pid };
        } catch {}
      }
    }
  } catch {}
  return { active: false };
}

function lifecycleControlStillCurrent(control, action, statuses) {
  const request = readGameLifecycleRequest(GAME_LIFECYCLE_DIR);
  const current = readGameLifecycleControl(GAME_LIFECYCLE_DIR);
  const ack = readGameLifecycleAck(GAME_LIFECYCLE_DIR);
  return lifecycleControlMatches(control, request, action)
    && lifecycleControlMatches(current, request, action)
    && lifecycleRecordMatches(current, control)
    && lifecycleAckMatches(current, ack, statuses)
    && lifecycleDeadlineActive(request);
}

function lifecycleResourceMatches(control, resource) {
  const request = readGameLifecycleRequest(GAME_LIFECYCLE_DIR);
  return lifecycleRecordMatches(resource, request)
    && lifecycleRecordMatches(resource, control);
}

async function restoreGameOnlyRuntime(page, runtime = {}) {
  if (runtime.isLifecycleIrreversible?.() === true || runtime.lifecycleIrreversible === true) {
    return {
      ok: false,
      irreversible: true,
      page_restored: false,
      audio_restored: false,
      reason: 'game-only runtime crossed the irreversible stop fence',
    };
  }
  let pageRestored = false;
  try {
    await withTimeout(page.evaluate(() => {
      window.__sorenGameLifecycleStopping = false;
      window.__sorenGameLifecycleStopped = false;
      return true;
    }), 2000, 'restore game lifecycle flags');
    pageRestored = true;
  } catch (error) {
    console.error(`[GAME-LIFECYCLE] game page restore failed: ${error.message}`);
  }

  let runtimeAlive = true;
  if (runtime.browser && typeof runtime.browser.isConnected === 'function') {
    runtimeAlive = runtime.browser.isConnected();
  }
  if (runtimeAlive && runtime.context && typeof runtime.context.pages === 'function') {
    try { runtimeAlive = runtime.context.pages().length > 0; } catch { runtimeAlive = false; }
  }
  let audioRestored = true;
  if (runtimeAlive && runtime.externalGameAudio && typeof runtime.externalGameAudio.start === 'function') {
    try {
      runtime.externalGameAudio.start(runtime.lastState || null);
    } catch (error) {
      audioRestored = false;
      console.error(`[GAME-LIFECYCLE] game audio restore failed: ${error.message}`);
    }
  }
  return { ok: pageRestored && audioRestored, page_restored: pageRestored, audio_restored: audioRestored };
}

function sharedOverlayLifecycleEnabled() {
  const raw = process.env.SOREN_SHARED_OVERLAY_ENABLED || process.env.SOREN_GAME_LIFECYCLE_SHARED_OVERLAY || '';
  return ['1', 'true', 'yes', 'on'].includes(String(raw).trim().toLowerCase());
}

async function sharedOverlayReady() {
  if (!sharedOverlayLifecycleEnabled()) {
    return { ready: false, reason: 'shared overlay mode is not enabled' };
  }
  const healthUrl = process.env.SOREN_SHARED_OVERLAY_HEALTH_URL || 'http://127.0.0.1:8092/healthz';
  return await new Promise((resolve) => {
    let settled = false;
    const finish = (value) => {
      if (settled) return;
      settled = true;
      resolve(value);
    };
    let request;
    try {
      request = http.get(healthUrl, { headers: { Accept: 'application/json' } }, (response) => {
        let body = '';
        response.setEncoding('utf8');
        response.on('data', (chunk) => { body += chunk; });
        response.on('end', () => {
          try {
            const value = JSON.parse(body);
            const ready = response.statusCode === 200
              && value?.ok === true
              && value?.ready === true
              && value?.browserReady === true
              && value?.layoutReady === true
              && value?.overlayReady === true;
            finish({ ready, reason: ready ? '' : 'shared overlay health is not ready', health: value });
          } catch {
            finish({ ready: false, reason: 'shared overlay health response is invalid' });
          }
        });
      });
      request.on('error', (error) => finish({ ready: false, reason: `shared overlay health failed: ${error.message}` }));
      request.setTimeout(2000, () => {
        request.destroy();
        finish({ ready: false, reason: 'shared overlay health timed out' });
      });
    } catch (error) {
      finish({ ready: false, reason: `shared overlay health request failed: ${error.message}` });
    }
  });
}

async function closeGameOnlyRuntime(runtime = {}) {
  runtime.beginIntentionalClose?.();
  let closeError = '';
  try {
    if (typeof runtime.closeBrowser === 'function') await runtime.closeBrowser();
  } catch (error) {
    closeError = `browser close failed: ${error.message}`;
  }
  // Game-only close scope: runtime.server serves sorengame/build to this game
  // page (SERVE_PORT) and runtime.twicaProxyServer is the game-page iframe
  // proxy started from DIRECT_OVERLAY_CONFIG's twica surface (srcUrl rewrite
  // for X-Frame-Options bypass, installed via installDirectOverlay into this
  // game page only).  Neither serves the common path: the shared overlay owns
  // a SEPARATE proxy instance on the same configured port inside the
  // docich-shared-overlay service (:8092 health gate), plus independent common
  // audio/encoder workers.  Closing these two owned server objects therefore
  // never closes the common overlay/audio/encoder.  Common-proxy/server close
  // scope is unchanged: only the exact objects in `runtime` are closed, never
  // discovered by port/PID/name.
  for (const ownedServer of [runtime.twicaProxyServer, runtime.server]) {
    if (!ownedServer) continue;
    try { ownedServer.closeAllConnections?.(); } catch {}
    try {
      if (ownedServer.listening) {
        await new Promise((resolve) => ownedServer.close((error) => {
          if (error) closeError ||= `server close failed: ${error.message}`;
          resolve();
        }));
      }
    } catch (error) {
      closeError ||= `server close failed: ${error.message}`;
    }
  }
  // Closing the exact objects owned by this bridge is the completion proof;
  // never discover or signal a browser process by name/PID here.
  const browserClosed = runtime.browser == null
    || typeof runtime.browser.isConnected !== 'function'
    || runtime.browser.isConnected() === false;
  let contextClosed = runtime.context == null;
  if (runtime.context && typeof runtime.context.pages === 'function') {
    try { contextClosed = runtime.context.pages().length === 0; } catch { contextClosed = true; }
  }
  const serverClosed = !runtime.server || runtime.server.listening === false;
  const twicaProxyClosed = !runtime.twicaProxyServer || runtime.twicaProxyServer.listening === false;
  let browserConnectedAfter = null;
  try {
    browserConnectedAfter = typeof runtime.browser?.isConnected === 'function'
      ? runtime.browser.isConnected()
      : null;
  } catch { browserConnectedAfter = null; }
  const evidence = {
    ok: !closeError && browserClosed && contextClosed && serverClosed,
    close_error: closeError,
    browser_closed: browserClosed,
    context_closed: contextClosed,
    browser_connected_after: browserConnectedAfter,
    server_closed: serverClosed,
    twica_proxy_closed: twicaProxyClosed,
  };
  evidence.ok = evidence.ok && twicaProxyClosed;
  if (!evidence.ok) runtime.endIntentionalClose?.();
  return evidence;
}

async function acknowledgeLifecycleResume(requestId) {
  const script = path.join(__dirname, 'lib', 'game_lifecycle.py');
  return await new Promise((resolve) => {
    execFile('python3', [script, '--root', __dirname, 'resume-complete', '--request-id', requestId], {
      cwd: __dirname,
      timeout: 3000,
      maxBuffer: 256 * 1024,
    }, (error, stdout, stderr) => {
      let payload = null;
      try { payload = JSON.parse(String(stdout || '').trim().split(/\n/).pop() || 'null'); } catch {}
      resolve({ ok: !error, payload, error: error?.message || String(stderr || '').trim() });
    });
  });
}

async function claimLifecycleStop(requestId) {
  const script = path.join(__dirname, 'lib', 'game_lifecycle.py');
  return await new Promise((resolve) => {
    execFile('python3', [script, '--root', __dirname, 'claim-stop', '--request-id', requestId], {
      cwd: __dirname,
      timeout: 3000,
      maxBuffer: 256 * 1024,
    }, (error, stdout, stderr) => {
      let payload = null;
      try { payload = JSON.parse(String(stdout || '').trim().split(/\n/).pop() || 'null'); } catch {}
      resolve({ ok: !error, payload, error: error?.message || String(stderr || '').trim() });
    });
  });
}

// Handle only a broker control whose request, game, generation, and ack still
// match.  This identity check is what prevents a delayed stop response from
// affecting a later game after the original request expired or was replaced.
async function processGameLifecycleControl(page, runtime = {}) {
  const control = readGameLifecycleControl(GAME_LIFECYCLE_DIR);
  if (!control || !control.request_id || !lifecycleRequestIsCurrent(control)) {
    return { handled: false, status: 'none' };
  }

  if (control.action === 'cancel') {
    if (!lifecycleAckAllows(control, ['cancelled'])) return { handled: false, status: 'stale' };
    if (runtime.isLifecycleIrreversible?.() === true || runtime.lifecycleIrreversible === true) {
      try {
        writeGameLifecycleResource(control, 'failed', {
          action: 'cancel',
          resource_changed: false,
          irreversible: true,
          quit_called: true,
          reason: 'cancel arrived after the irreversible game stop fence',
        }, GAME_LIFECYCLE_DIR);
      } catch {}
      return { handled: true, terminal: true, status: 'failed', requestId: control.request_id };
    }
    const existing = readGameLifecycleResource(GAME_LIFECYCLE_DIR);
    if (existing && !lifecycleResourceMatches(control, existing)) {
      if (existing.status === 'stopped') return { handled: false, status: 'stale' };
    }
    if (lifecycleResourceMatches(control, existing) && existing.status === 'stopped') {
      return { handled: true, terminal: true, status: 'stopped', requestId: control.request_id };
    }
    // Idempotent short-circuit: the page/audio restore for THIS exact request
    // already completed and was recorded.  control.json outlives the terminal
    // cancelled acknowledgement (only finish deletes it), so without this
    // guard the bridge re-ran restoreGameOnlyRuntime on every poll iteration,
    // reloading the live game page forever (E2E: page reset loop, phantom
    // matches, bridge restart cascade).
    if (lifecycleResourceMatches(control, existing) && existing.status === 'cancelled'
        && existing.page_restored === true) {
      return { handled: true, terminal: true, status: 'cancelled', requestId: control.request_id };
    }
    const restore = await restoreGameOnlyRuntime(page, runtime);
    if (!lifecycleControlStillCurrent(control, 'cancel', ['cancelled'])) {
      return { handled: false, status: 'stale' };
    }
    try {
      writeGameLifecycleResource(control, 'cancelled', {
        action: 'cancel',
        resource_changed: false,
        ...restore,
      }, GAME_LIFECYCLE_DIR);
    } catch (error) {
      console.error(`[GAME-LIFECYCLE] cancel acknowledgement failed: ${error.message}`);
      return { handled: true, terminal: true, status: 'failed', requestId: control.request_id };
    }
    if (!restore.ok) {
      return { handled: true, terminal: true, status: 'failed', requestId: control.request_id };
    }
    return { handled: true, terminal: true, status: 'cancelled', requestId: control.request_id };
  }

  if (control.action === 'resume') {
    if (!lifecycleAckAllows(control, ['resume_requested'])) return { handled: false, status: 'stale' };
    const existing = readGameLifecycleResource(GAME_LIFECYCLE_DIR);
    if (existing && !lifecycleResourceMatches(control, existing)) {
      if (existing.status === 'stopped') return { handled: false, status: 'stale' };
    }
    if (lifecycleResourceMatches(control, existing) && existing.status === 'stopped') {
      return { handled: true, terminal: true, status: 'failed', requestId: control.request_id };
    }
    if (runtime.isLifecycleIrreversible?.() === true || runtime.lifecycleIrreversible === true
        || (lifecycleResourceMatches(control, existing)
          && (existing.irreversible === true || existing.quit_called === true))) {
      return { handled: true, terminal: true, status: 'failed', requestId: control.request_id };
    }

    // Idempotent resume: if THIS exact request already recorded a successful
    // page restore (resume-complete may still be pending or may have failed
    // transiently), do not reload the page again on later poll iterations.
    let restore = { ok: false, page_restored: false, audio_restored: false };
    if (lifecycleResourceMatches(control, existing) && existing.status === 'resumed'
        && existing.page_restored === true) {
      restore = {
        ok: true,
        page_restored: true,
        audio_restored: existing.audio_restored === true,
        idempotent_resume: true,
      };
    } else {
      restore = await restoreGameOnlyRuntime(page, runtime);
    }
    if (!lifecycleControlStillCurrent(control, 'resume', ['resume_requested'])) {
      return { handled: false, status: 'stale' };
    }
    if (!restore.ok) {
      try {
        writeGameLifecycleResource(control, 'failed', {
          action: 'resume',
          resource_changed: false,
          reason: 'game page or audio could not be restored',
          ...restore,
        }, GAME_LIFECYCLE_DIR);
      } catch {}
      return { handled: true, terminal: true, status: 'failed', requestId: control.request_id };
    }
    try {
      const resumed = writeGameLifecycleResource(control, 'resumed', {
        action: 'resume',
        resource_changed: false,
        ...restore,
      }, GAME_LIFECYCLE_DIR);
      const completed = await (runtime.acknowledgeResume
        ? runtime.acknowledgeResume(control.request_id)
        : acknowledgeLifecycleResume(control.request_id));
      if (!completed?.ok) {
        console.error(`[GAME-LIFECYCLE] resume broker completion is pending: ${completed?.error || 'unknown error'}`);
        return { handled: true, terminal: true, status: 'failed', requestId: control.request_id };
      }
      return { handled: true, terminal: true, status: 'resumed', requestId: control.request_id, resource: resumed };
    } catch (error) {
      console.error(`[GAME-LIFECYCLE] resume acknowledgement failed: ${error.message}`);
      return { handled: true, terminal: true, status: 'failed', requestId: control.request_id };
    }
  }

  if (control.action !== 'stop' || !lifecycleAckAllows(control, ['stop_requested', 'stopping'])) {
    return { handled: false, status: 'stale' };
  }

  const existing = readGameLifecycleResource(GAME_LIFECYCLE_DIR);
  if (lifecycleResourceMatches(control, existing) && existing.status === 'stopped') {
    return { handled: true, terminal: true, status: 'stopped', requestId: control.request_id };
  }
  if (lifecycleResourceMatches(control, existing) && existing.status === 'failed') {
    return { handled: true, terminal: true, status: 'failed', requestId: control.request_id };
  }

  // Bridge-vs-improve probe (no kills here by design): the shell pauses
  // improvements before broker stop, but a direct control.json stop could
  // arrive with improve jobs still live.  Tag every stop resource write below
  // instead of stopping AI from the bridge.
  const improveProbe = lifecycleImproveStillActive();
  if (improveProbe.active) {
    console.error(`[GAME-LIFECYCLE] improve still active during stop claim (source=${improveProbe.source} pid=${improveProbe.pid}); shell is responsible, bridge proceeds with game stop only`);
  }
  const improveEvidence = improveProbe.active
    ? { improve_still_active: true, improve_source: improveProbe.source, improve_pid: improveProbe.pid }
    : {};

  const overlay = await sharedOverlayReady();
  if (!overlay.ready) {
    // Health fetch took <=2s with no lock: re-verify currency before writing
    // so a stale bridge never overwrites a newer request's game_resource.json.
    if (!lifecycleStopWriteStillCurrent(control)) {
      console.error('[GAME-LIFECYCLE] stop request superseded during overlay health check; skipping unsupported write');
      return { handled: false, status: 'stale' };
    }
    try {
      writeGameLifecycleResource(control, 'unsupported', {
        action: 'stop',
        resource_changed: false,
        reason: overlay.reason,
        shared_overlay_required: true,
        ...improveEvidence,
      }, GAME_LIFECYCLE_DIR);
    } catch (error) {
      console.error(`[GAME-LIFECYCLE] unsupported acknowledgement failed: ${error.message}`);
    }
    console.error(`[GAME-LIFECYCLE] shared overlay is not ready; refusing legacy game stop (${overlay.reason})`);
    // This is before the irreversible claim.  Leave the bridge live so a
    // coordinator can cancel the request and safely restore the old game.
    return { handled: true, terminal: false, status: 'unsupported', requestId: control.request_id };
  }

  // The health request is intentionally asynchronous.  Re-read all durable
  // records after it returns so a cancelled, replaced, or expired request can
  // never reach the stop claim or Unity.Quit.
  if (readGameLifecycleAck(GAME_LIFECYCLE_DIR)?.status === 'stop_requested') {
    if (!lifecycleStopRequestStillCurrent(control)) {
      return { handled: false, status: 'stale' };
    }
    if (readGameLifecycleAck(GAME_LIFECYCLE_DIR)?.boundary_snapshot?.stale_founding_stop) {
      // Re-observe the actual bridge after overlay readiness, before claiming.
      // A resumed MOVE revokes the exceptional boundary without any input.
      await getGameState(page);
      // The broker revokes the ACK/control if this observation changed or failed.
    }
    // This is the atomic no-restore fence.  Cancellation remains possible up
    // to this point; after it succeeds, the bridge must finish or fail closed.
    const claim = await claimLifecycleStop(control.request_id);
    if (!claim.ok) return { handled: false, status: 'stale', claim };
  }

  if (!lifecycleStopFenceStillCurrent(control)) {
    return { handled: false, status: 'stale' };
  }

  const boundarySnapshot = readGameLifecycleAck(GAME_LIFECYCLE_DIR)?.boundary_snapshot;
  const foundingGate = {
    required: boundarySnapshot?.stale_founding_stop === true,
    board: boundarySnapshot?.founding_boundary_board ?? null,
  };
  let evidence;
  let quitInvocationUncertain = false;
  runtime.markLifecycleIrreversible?.();
  try {
    evidence = await withTimeout(page.evaluate((foundingGate) => {
      const canvas = document.querySelector('canvas');
      const unity = window.unityInstance;
      if (!unity || typeof unity.Quit !== 'function') {
        return {
          quit_supported: false,
          canvas_present: Boolean(canvas),
        };
      }
      // Claim IPC and page.evaluate both yield. Check the claimed STOP inside
      // the same browser task as Quit(), with no await or input in between.
      if (foundingGate.required) {
        const state = window.__sorenGameState;
        const board = state && Object.fromEntries(
          ['state', 'score', 'makeSorenCount', 'pieces'].map(key => [key, state[key] ?? null]),
        );
        const canonical = value => JSON.stringify(value, (_key, item) => {
          if (typeof item === 'number' && !Number.isFinite(item)) throw new Error('invalid board');
          return item && typeof item === 'object' && !Array.isArray(item)
            ? Object.fromEntries(Object.keys(item).sort().map(key => [key, item[key]])) : item;
        });
        let same = false;
        try {
          same = board?.state === 'STOP' && Number.isSafeInteger(board.makeSorenCount)
            && board.makeSorenCount > 0 && foundingGate.board !== null
            && canonical(board) === canonical(foundingGate.board);
        } catch {}
        if (!same) return {
          quit_supported: true, quit_called: false, boundary_gate_rejected: true,
          canvas_present: Boolean(canvas),
        };
      }
      window.__sorenGameLifecycleStopping = true;
      try {
        // Do not await Quit(): some Unity builds return a never-settling Promise
        // even though the resource teardown has already been accepted.
        const returned = unity.Quit();
        return {
          quit_supported: true,
          quit_called: true,
          quit_return_type: returned == null ? 'null' : typeof returned,
          canvas_present: Boolean(canvas),
        };
      } catch (error) {
        return {
          quit_supported: true,
          quit_called: false,
          quit_error: String(error && error.message || error).slice(0, 240),
          canvas_present: Boolean(canvas),
        };
      }
    }, foundingGate), 3000, 'game-only Unity Quit');
  } catch (error) {
    // A context/page error can happen after the browser accepted Quit but
    // before Playwright returned.  Keep the fence in that ambiguous case.
    quitInvocationUncertain = true;
    evidence = {
      quit_supported: false,
      quit_called: false,
      quit_error: String(error && error.message || error).slice(0, 240),
    };
  }

  if (!evidence?.quit_supported || !evidence?.quit_called) {
    if (!quitInvocationUncertain) runtime.clearLifecycleIrreversible?.();
    // A denied gate has not changed resources. Restoring would reload the
    // resumed game, so keep the existing fenced failure without recovery input.
    if (!quitInvocationUncertain && !evidence?.boundary_gate_rejected) {
      await restoreGameOnlyRuntime(page, runtime);
    }
    // Quit evaluation is async: re-verify currency before writing failed so a
    // superseded request never overwrites the newer resource.
    if (!lifecycleStopWriteStillCurrent(control)) {
      console.error('[GAME-LIFECYCLE] stop request superseded during Unity Quit; skipping failed write');
      return { handled: false, status: 'stale' };
    }
    try {
      writeGameLifecycleResource(control, 'failed', {
        action: 'stop',
        resource_changed: false,
        irreversible: quitInvocationUncertain,
        quit_called: quitInvocationUncertain,
        ...evidence,
        ...improveEvidence,
      }, GAME_LIFECYCLE_DIR);
    } catch {}
    return { handled: true, terminal: true, status: 'failed', requestId: control.request_id };
  }

  if (!lifecycleStopFenceStillCurrent(control)) {
    return { handled: false, status: 'stale' };
  }

  let audioEvidence = { ok: true, child_count: 0, remaining: 0, skipped: true };
  if (runtime.externalGameAudio && typeof runtime.externalGameAudio.shutdownAndWait === 'function') {
    try {
      audioEvidence = await withTimeout(
        runtime.externalGameAudio.shutdownAndWait(2000, 500),
        3500,
        'game-only audio shutdown',
      );
    } catch (error) {
      audioEvidence = { ok: false, child_count: null, remaining: null, error: error.message };
    }
  }
  if (!audioEvidence?.ok) {
    // Audio shutdown waited 2-3.5s with no lock: re-verify currency before
    // writing failed so a stale bridge never overwrites a newer request.
    if (!lifecycleStopWriteStillCurrent(control)) {
      console.error('[GAME-LIFECYCLE] stop request superseded during audio shutdown; skipping failed write');
      return { handled: false, status: 'stale' };
    }
    try {
      writeGameLifecycleResource(control, 'failed', {
        action: 'stop',
        resource_changed: false,
        irreversible: true,
        quit_called: true,
        ...evidence,
        audio_shutdown: audioEvidence,
        ...improveEvidence,
      }, GAME_LIFECYCLE_DIR);
    } catch {}
    return { handled: true, terminal: true, status: 'failed', requestId: control.request_id };
  }

  if (!lifecycleStopFenceStillCurrent(control)) {
    return { handled: false, status: 'stale' };
  }

  const closeEvidence = await closeGameOnlyRuntime(runtime);
  // Post-Quit overlay re-check: the overlay can die between the pre-claim
  // gate-pass and this irreversible Quit.  Re-probe the same shared health
  // gate before writing stopped; if common is down, fail closed so the broker
  // finish does not declare a clean handover.  Never restart overlay here.
  let overlayDiedMidStop = false;
  try {
    const overlayAfter = await sharedOverlayReady();
    overlayDiedMidStop = !overlayAfter?.ready;
    if (overlayDiedMidStop) {
      console.error(`[GAME-LIFECYCLE] shared overlay died mid-stop (${overlayAfter?.reason || 'not ready'}); failing closed, common restart is out of bridge scope`);
    }
  } catch (error) {
    overlayDiedMidStop = true;
    console.error(`[GAME-LIFECYCLE] shared overlay mid-stop re-probe failed (${error.message}); failing closed`);
  }
  // Teardown (Quit + audio + browser close) plus the re-probe took seconds
  // with no lock: re-verify currency before the terminal write.
  if (!lifecycleStopWriteStillCurrent(control)) {
    console.error('[GAME-LIFECYCLE] stop request superseded during teardown; skipping terminal resource write');
    return { handled: false, status: 'stale' };
  }
  const stopped = Boolean(audioEvidence?.ok && closeEvidence?.ok && !overlayDiedMidStop);
  const terminalStatus = stopped ? 'stopped' : 'failed';
  try {
    writeGameLifecycleResource(control, terminalStatus, {
      action: 'stop',
      resource_changed: stopped,
      irreversible: true,
      quit_called: true,
      ...evidence,
      audio_shutdown: audioEvidence,
      ...(closeEvidence || {}),
      ...improveEvidence,
      ...(overlayDiedMidStop ? { overlay_died_mid_stop: true } : {}),
    }, GAME_LIFECYCLE_DIR);
  } catch (error) {
    console.error(`[GAME-LIFECYCLE] resource acknowledgement failed: ${error.message}`);
    return { handled: true, terminal: true, status: 'failed', requestId: control.request_id };
  }
  if (!stopped) {
    console.error('[GAME-LIFECYCLE] game-only resource close was not confirmed; common browser/overlay remains untouched');
  }
  return {
    handled: true,
    terminal: true,
    status: terminalStatus,
    requestId: control.request_id,
  };
}

async function inspectUnityAudio(page) {
  try {
    return await withTimeout(page.evaluate(() => {
      const unity = (typeof Module !== 'undefined' && Module.WebAudio && Module.WebAudio.audioContext)
        ? Module.WebAudio.audioContext : null;
      const tracked = (window.__sorenAudioContexts || []).map((ctx) => ({
        state: ctx ? ctx.state : null,
        sinkId: (ctx && typeof ctx.sinkId !== 'undefined') ? String(ctx.sinkId) : 'n/a',
      }));
      return {
        unityPresent: Boolean(unity),
        unityState: unity ? unity.state : null,
        tracked,
        muted: Boolean(window.__sorenMuted),
        routeError: window.__sorenAudioOutputError || '',
        routedDeviceId: window.__sorenAudioOutputDeviceId || '',
        visibility: document.visibilityState,
        hidden: document.hidden,
      };
    }), 3000, 'inspectUnityAudio');
  } catch (e) {
    return { error: (e && e.message) || String(e) };
  }
}

function unityAudioNeedsRecovery(health) {
  if (!health || health.error || health.muted) return false;
  const states = [];
  if (health.unityState) states.push(health.unityState);
  for (const item of health.tracked || []) {
    if (item && item.state) states.push(item.state);
  }
  return states.some((state) => state === 'suspended' || state === 'interrupted');
}

async function recoverUnityAudio(page, audioDiagLog, reason) {
  try {
    await clickGameCenter(page);
  } catch (e) {
    audioDiagLog(`[AUDIO-WATCHDOG-CLICK-ERROR] ${(e && e.message) || String(e)}`);
  }
  try {
    const result = await withTimeout(page.evaluate(async () => {
      window.__sorenMuted = false;
      const list = [...(window.__sorenAudioContexts || [])];
      const unity = (typeof Module !== 'undefined' && Module.WebAudio && Module.WebAudio.audioContext)
        ? Module.WebAudio.audioContext : null;
      if (unity && !list.includes(unity)) list.push(unity);
      for (let attempt = 0; attempt < 5; attempt++) {
        for (const ctx of list) {
          try {
            const resume = ctx.resume();
            if (resume && typeof resume.catch === 'function') resume.catch(() => {});
          } catch {}
        }
        await new Promise(r => setTimeout(r, 500));
      }
      return {
        unityState: unity ? unity.state : null,
        tracked: list.map((ctx) => ({ state: ctx ? ctx.state : null })),
      };
    }), 8000, 'recoverUnityAudio');
    audioDiagLog(`[AUDIO-WATCHDOG-RECOVER] reason=${reason} ${JSON.stringify(result)}`);
    return result;
  } catch (e) {
    audioDiagLog(`[AUDIO-WATCHDOG-RECOVER-ERROR] reason=${reason} ${(e && e.message) || String(e)}`);
    return null;
  }
}

// Check if state has changed (compare relevant fields)
function stateChanged(prev, curr) {
  if (!prev || !curr) return true;
  return prev.state !== curr.state ||
         prev.score !== curr.score ||
         prev.makeSorenCount !== curr.makeSorenCount ||
         JSON.stringify(prev.pieces) !== JSON.stringify(curr.pieces);
}

// Execute a command via JS Bridge
async function executeCommand(page, command, externalGameAudio = null, jevDropGuard = null) {
  if (command.action === 'retry') {
    gameObservation.reset();
    console.log('Executing: RETRY');
    externalGameAudio?.resetForNewGame();
    await page.evaluate(() => { window.__sorenCommand = 'RETRY'; });
    await page.waitForTimeout(2000);
    // Re-inject best score after scene reload
    try {
      const bestScore = parseInt(fs.readFileSync('best_score.txt', 'utf-8').trim(), 10);
      if (bestScore > 0) {
        await page.evaluate((s) => { window.__sorenCommand = 'SET_RECORD:' + s; }, bestScore);
        console.log(`Re-injected best score record: ${bestScore}`);
        await page.waitForTimeout(500);
      }
    } catch (e) { /* ignore */ }
  } else if (command.action === 'cmd') {
    console.log(`Executing: ${command.value}`);
    await page.evaluate((v) => { window.__sorenCommand = v; }, command.value);
    await page.waitForTimeout(1000);
  } else if (command.action === 'drop') {
    let jevValidation = null;
    let currentState = null;
    if (command.player_policy === 'jev') {
      currentState = await getGameState(page);
      jevValidation = jevDropGuard?.dispatch(command, {
        state: currentState,
        identity: currentState?.jev_identity,
      }) || { ok: false, status: 'rejected', reason: 'guard_unavailable' };
      if (!jevValidation.ok) {
        writeJevAck(command, jevValidation.status, jevValidation.reason);
        console.warn(`[JEV] guarded drop rejected: ${jevValidation.reason}`);
        return currentState;
      }
      writeJevAck(command, 'dispatched');
    }
    console.log(`Executing: DROP at x=${command.x.toFixed(3)}`);
    externalGameAudio?.playDrop();
    if (command.player_policy === 'jev') {
      activeJevDropCommand = command;
    }
    try {
      await evaluateWithDeadline(page, (x) => { window.__sorenCommand = 'DROP:' + x; }, command.x, 'drop_dispatch');
      await page.waitForTimeout(500);
      if (command.player_policy === 'jev') {
        const afterState = await getGameState(page);
        const beforeId = currentState?.jev_identity?.drop_piece_id;
        const afterId = afterState?.jev_identity?.drop_piece_id;
        const phaseChanged = afterState?.state !== 'MOVE' && afterState?.phase !== 'MOVE';
        const pieceAdvanced = Number.isInteger(afterId) && afterId !== beforeId;
        if (!phaseChanged && !pieceAdvanced) {
          writeJevAck(command, 'outcome_unknown', 'drop_transition_not_observed');
          console.warn('[JEV] drop outcome unknown: no post-drop state transition observed');
        } else {
          writeJevAck(command, 'accepted');
        }
        return afterState || currentState;
      }
    } finally {
      activeJevDropCommand = null;
    }
  } else if (command.action === 'mute') {
    console.log('Executing: MUTE');
    await page.evaluate(() => {
      if (typeof Module !== 'undefined' && Module.WebAudio && Module.WebAudio.audioContext) {
        try { Module.WebAudio.audioContext.suspend(); } catch {}
      }
    });
  } else if (command.action === 'unmute') {
    console.log('Executing: UNMUTE');
    await page.evaluate(() => {
      if (typeof Module !== 'undefined' && Module.WebAudio && Module.WebAudio.audioContext) {
        try { Module.WebAudio.audioContext.resume(); } catch {}
      }
    });
  }

  // Update state after command
  const state = await getGameState(page);
  writeGameState(state);
  externalGameAudio?.observeState(state);
  return state;
}

// --- Mute-flag ownership reader (see lib/mute_flag.py) ----------------------
// The local game is muted while tmp/mute_local_bgm holds an ownership record
// written by soren91_control.sh.  The record is released by the owner itself
// (leave) or, when the session died with the flag still set, by THIS reader: a
// reap is allowed only if the record in front of us is provably the stale one
// (its exact token/revision/browser_id, every owner dead, and no CDP page other
// than the local game) — the compare-and-swap itself lives in mute_flag.py.
function muteFlagCli(args, timeoutMs = 5000) {
  return new Promise((resolve) => {
    execFile('python3', [MUTE_FLAG_HELPER, ...args], { timeout: timeoutMs, maxBuffer: 1 << 20 },
      (error, stdout) => {
        if (error) {
          resolve({ ok: false, reason: 'cli-error', error: String((error && error.message) || error) });
          return;
        }
        try {
          resolve(JSON.parse(String(stdout)));
        } catch (e) {
          resolve({ ok: false, reason: 'unparsable', error: String((e && e.message) || e) });
        }
      });
  });
}

// Same endpoint resolution as soren91_control.sh:_soren91_cdp_base_url so both
// sides hash the same browser instance.
function cdpBaseUrl() {
  try {
    const parsed = JSON.parse(fs.readFileSync(CDP_ENDPOINT_FILE, 'utf-8'));
    const url = parsed && parsed.url;
    if (url) return String(url).replace('localhost', '127.0.0.1').replace(/\/+$/, '');
  } catch (e) { /* fall back to the listener port */ }
  return `http://127.0.0.1:${CDP_PORT}`;
}

async function currentBrowserId() {
  try {
    const response = await withTimeout(fetch(`${cdpBaseUrl()}/json/version`), 3000, 'mute flag cdp version');
    if (!response.ok) return '';
    const payload = await response.json();
    return browserIdFromWebSocketUrl(payload && payload.webSocketDebuggerUrl);
  } catch (e) {
    return '';
  }
}

// CDP Target.getTargets: how many targets of type "page" exist besides our own
// local game page.  Returns -1 when unavailable so the decision stays muted.
async function countForeignPages(context, page) {
  let session = null;
  try {
    session = await withTimeout(context.newCDPSession(page), 3000, 'mute flag CDP session');
    const own = await withTimeout(session.send('Target.getTargetInfo'), 3000, 'Target.getTargetInfo');
    const ownId = own && own.targetInfo ? own.targetInfo.targetId : '';
    if (!ownId) return -1;
    const targets = await withTimeout(session.send('Target.getTargets'), 3000, 'Target.getTargets');
    const infos = (targets && targets.targetInfos) || [];
    return infos.filter((info) => info.type === 'page' && info.targetId !== ownId).length;
  } catch (e) {
    return -1;
  } finally {
    try { if (session) await session.detach(); } catch (e) { /* session may be gone */ }
  }
}

async function evaluateMuteFlag({ page, context, log, previousReason = '' }) {
  // Cheap path first: with no flag file at all nothing else can be needed.
  if (!fs.existsSync(MUTE_FLAG_FILE)) {
    return { muted: false, reason: 'absent' };
  }
  const status = await muteFlagCli(['status', '--flag', MUTE_FLAG_FILE]);
  const shouldCountPages = Boolean(status && status.ok === true && status.state === 'owned'
    && status.armed && status.all_owners_dead);
  const foreignPages = shouldCountPages ? await countForeignPages(context, page) : -1;
  const ownBrowserId = shouldCountPages ? await currentBrowserId() : '';
  const decision = decideMuteAction({ status, ownBrowserId, foreignPages });
  if (!decision.reap) {
    // One line per reason change only: a kept flag would otherwise append to the
    // diagnostic log on every tick for the whole soren91 session.
    if (decision.reason !== previousReason) log(`MUTE flag kept (${decision.reason})`);
    return { muted: true, reason: decision.reason };
  }
  const result = await muteFlagCli([
    'reap', '--flag', MUTE_FLAG_FILE,
    '--token', String(decision.reap.token),
    '--revision', String(decision.reap.revision),
    '--browser-id', String(decision.reap.browserId),
    '--foreign-pages', '0',
  ]);
  if (result && result.ok === true) {
    log(`MUTE flag reaped (all owners dead, no foreign page; rev=${decision.reap.revision})`);
    return { muted: false, reaped: true, reason: 'reaped' };
  }
  log(`MUTE flag reap refused (${(result && result.reason) || 'unknown'})`);
  return { muted: true, reason: 'reap-refused' };
}

// soren91 freezes the local game page for its whole session
// (soren91/main.mjs setNormalGameLifecycle: Page.setWebLifecycleState=frozen,
// CPU throttle, canvas hidden, __sorenRenderPaused).  After a reap that session
// is gone, so undo the freeze or the broadcast keeps the dead, blank canvas.
async function restoreLocalPageLifecycleAfterReap(page, context) {
  let session = null;
  try {
    session = await withTimeout(context.newCDPSession(page), 3000, 'mute flag restore session');
    await withTimeout(session.send('Page.setWebLifecycleState', { state: 'active' }), 3000, 'Page.setWebLifecycleState');
    await withTimeout(session.send('Emulation.setCPUThrottlingRate', { rate: 1 }), 3000, 'Emulation.setCPUThrottlingRate');
    await withTimeout(page.evaluate(() => {
      const canvas = document.querySelector('canvas');
      const saved = globalThis.__soren91NormalCanvasStyle;
      if (canvas && saved) {
        canvas.style.visibility = saved.visibility;
        canvas.style.pointerEvents = saved.pointerEvents;
      }
      globalThis.__sorenRenderPaused = false;
      delete globalThis.__soren91NormalCanvasStyle;
    }), 3000, 'mute flag restore evaluate');
    console.log('[MUTE-FLAG] restored local game page lifecycle after reap');
  } catch (e) {
    console.warn(`[MUTE-FLAG] lifecycle restore failed: ${(e && e.message) || e}`);
  } finally {
    try { if (session) await session.detach(); } catch (e) { /* session may be gone */ }
  }
}


function startupPageUrls(pages) {
  return pages.map((p) => {
    try { return p.url(); } catch { return ''; }
  });
}

async function closeStartupBlankPages(pages, indexes, { exceptPage = null } = {}) {
  await Promise.all((indexes || []).map(async (index) => {
    const blankPage = pages[index];
    if (!blankPage || blankPage === exceptPage) return;
    try {
      if (typeof blankPage.isClosed === 'function' && blankPage.isClosed()) return;
      // スナップショット後に blank から別ページへ遷移したタブを誤って閉じない。
      if (!isBlankStartupUrl(blankPage.url())) return;
      await blankPage.close({ runBeforeUnload: false });
    } catch (err) {
      console.warn(`[STARTUP-PAGE] failed to close blank page: ${(err && err.message) || err}`);
    }
  }));
}

// `--app=<gameOrigin>` startup can transiently expose both the app page and a
// blank browser-startup page. Choose the single game-origin page once it appears,
// close only blank siblings, and fail closed for duplicate game/unknown pages.
// A lone blank page after the timeout is still usable because page.goto(gameOrigin)
// below navigates it explicitly; what we must never do is silently fall back to kiosk.
async function resolveStartupPage(context, gameOrigin, { timeoutMs = 4000, intervalMs = 200 } = {}) {
  const deadline = Date.now() + timeoutMs;
  while (true) {
    const pages = context.pages();
    const timedOut = Date.now() >= deadline;
    const decision = decideStartupPageAction(startupPageUrls(pages), gameOrigin, { timedOut });
    if (decision.action === 'select') {
      const selected = pages[decision.index];
      await closeStartupBlankPages(pages, decision.closeBlankIndexes, { exceptPage: selected });
      return selected;
    }
    if (decision.action === 'fail') {
      throw new Error(decision.reason);
    }
    await new Promise((resolve) => setTimeout(resolve, intervalMs));
  }
}

// page.goto 後にも startup page 集合を確定する。追加の game page・未知オリジン・
// 選択済み page の非 game 化は fail-closed、blank page は残留として閉じる。
async function reconcileStartupPagesAfterGoto(context, page, gameOrigin) {
  const pages = context.pages();
  const selectedIndex = pages.indexOf(page);
  const decision = decidePostGotoPageAction(startupPageUrls(pages), gameOrigin, selectedIndex);
  if (decision.action === 'fail') {
    throw new Error(decision.reason);
  }
  await closeStartupBlankPages(pages, decision.closeBlankIndexes, { exceptPage: page });
}

// Linux FFmpeg dashboard では Unity の内部描画 buffer を変えず、CSS 表示だけを
// 960x540 へ縮める。layout.staged / layout.canvasSizing は decideGameStageLayout
// が browser 外で決めた値で、ページ内では kiosk 状態を再計算しない。
async function applyGameStageLayout(page, layout) {
  return page.evaluate((layout) => {
    const staged = Boolean(layout.staged);
    // Hide footer
    const footer = document.getElementById('unity-footer');
    if (footer) footer.style.display = 'none';
    // Hide loading bar
    const loadingBar = document.getElementById('unity-loading-bar');
    if (loadingBar) loadingBar.style.display = 'none';
    // Reset body
    document.body.style.margin = '0';
    document.body.style.padding = '0';
    document.body.style.overflow = 'hidden';
    document.body.style.background = staged ? '#050914' : '';
    document.documentElement.style.background = staged ? '#050914' : '';

    const oldStage = document.getElementById(layout?.elementId || 'soren-direct-stream-stage');
    if (oldStage) oldStage.remove();
    if (staged) {
      const stageElement = document.createElement('div');
      stageElement.id = layout.elementId;
      stageElement.setAttribute('aria-hidden', 'true');
      Object.assign(stageElement.style, {
        position: 'fixed',
        inset: '0',
        width: `${layout.outputWidth}px`,
        height: `${layout.outputHeight}px`,
        overflow: 'hidden',
        pointerEvents: 'none',
        zIndex: '0',
        background: '#050914',
      });
      const panel = (style) => {
        const element = document.createElement('div');
        Object.assign(element.style, { position: 'absolute', boxSizing: 'border-box', ...style });
        stageElement.appendChild(element);
      };
      panel({
        left: `${layout.sidebarLeft}px`, top: '0', width: `${layout.sidebarWidth}px`,
        height: `${layout.outputHeight}px`,
        background: 'linear-gradient(180deg, #07111f 0%, #030914 100%)',
        borderLeft: '1px solid rgba(56,189,248,.28)',
      });
      panel({
        left: '0', top: '0', width: `${layout.gameWidth}px`, height: `${layout.topRailHeight}px`,
        background: 'linear-gradient(180deg, #07111f 0%, #050b15 100%)',
        borderBottom: '1px solid rgba(56,189,248,.22)',
      });
      panel({
        left: '0', top: `${layout.bottomRailTop}px`, width: `${layout.gameWidth}px`,
        height: `${layout.bottomRailHeight}px`,
        background: 'linear-gradient(180deg, #050b15 0%, #07111f 100%)',
        borderTop: '1px solid rgba(56,189,248,.22)',
      });
      document.body.appendChild(stageElement);
    }

    // Override container — remove centering transform and place it in the stage.
    const container = document.getElementById('unity-container');
    if (container) {
      container.style.position = staged ? 'fixed' : 'absolute';
      container.style.left = staged ? `${layout.gameLeft}px` : '0';
      container.style.top = staged ? `${layout.gameTop}px` : '0';
      container.style.width = staged ? `${layout.gameWidth}px` : '';
      container.style.height = staged ? `${layout.gameHeight}px` : '';
      container.style.transform = 'none';
      container.style.overflow = 'hidden';
      container.style.zIndex = staged ? '1' : '';
      container.style.boxShadow = staged ? '0 0 0 1px rgba(148, 205, 255, .28)' : '';
    }
    // Keep the Unity drawing buffer unchanged; only its CSS display box changes.
    const canvas = document.getElementById('unity-canvas');
    if (canvas) {
      if (layout.canvasSizing === 'stage') {
        canvas.style.width = `${layout.gameWidth}px`;
        canvas.style.height = `${layout.gameHeight}px`;
      } else if (layout.canvasSizing === 'window') {
        // ピクセル固定だと PiP 中の reload で小窓寸法が inline に焼き付くため、
        // viewport 単位で追従させる（PiP 中は yield CSS の !important が勝つ）。
        canvas.style.width = '100vw';
        canvas.style.height = '100vh';
      } else {
        canvas.style.width = '1280px';
        canvas.style.height = '720px';
      }
      canvas.style.display = 'block';
      canvas.style.imageRendering = staged ? 'pixelated' : '';
    }
    // Unity テンプレートの resize ハンドラは canvas の inline width/height を
    // ウィンドウ寸法へ上書きする。ステージ表示中は container の固定寸法が
    // 正本なので、テンプレートより後に登録した resize guard で同じ寸法へ
    // 戻し、PiP 解除後やウィンドウ resize 後も画像がズレないようにする。
    if (staged) {
      window.__sorenStageLayout = layout;
      if (!window.__sorenStageCanvasResizeGuard) {
        window.__sorenStageCanvasResizeGuard = () => {
          const current = window.__sorenStageLayout;
          if (!current || !current.staged) return;
          const target = document.getElementById('unity-canvas');
          if (!target) return;
          if (current.canvasSizing === 'stage') {
            target.style.width = `${current.gameWidth}px`;
            target.style.height = `${current.gameHeight}px`;
          } else if (current.canvasSizing === 'window') {
            target.style.width = '100vw';
            target.style.height = '100vh';
          }
        };
        window.addEventListener('resize', window.__sorenStageCanvasResizeGuard);
      }
    }
    return {
      canvasWidth: canvas?.width,
      canvasHeight: canvas?.height,
      cssWidth: canvas?.style.width,
      cssHeight: canvas?.style.height,
      innerWidth: window.innerWidth,
      innerHeight: window.innerHeight,
      stageMode: staged ? layout.mode : 'fullscreen',
      stageSidebarWidth: staged ? layout.sidebarWidth : 0,
    };
  }, layout);
}

async function runLocalController() {
  // Check build directory exists
  if (!fs.existsSync(BUILD_DIR)) {
    console.error(`Build directory not found: ${BUILD_DIR}`);
    console.error('Please build the Unity WebGL project first (File → Build Settings → Build)');
    process.exit(1);
  }

  // Start local server
  console.log(`Starting local server for ${BUILD_DIR} on port ${SERVE_PORT}...`);
  let server;
  try {
    server = await startServer();
    console.log(`Server started on port ${SERVE_PORT}`);
    advertisePlayerCapability();
  } catch (e) {
    console.error('Failed to start server:', e.message);
    process.exit(1);
  }

  // TwiCa 外部オーバーレイ用ローカルプロキシ（X-Frame-Options 回避・WebSocket 中継）。
  // 有効時のみ起動する。.env の SOREN_DIRECT_TWICA_OVERLAY_URL が無ければ起動しない。
  let twicaProxyServer = null;
  const twicaSurface = DIRECT_OVERLAY_CONFIG.enabled
    ? DIRECT_OVERLAY_CONFIG.surfaces.find((item) => item.key === 'twica')
    : null;
  if (twicaSurface?.srcUrl && twicaSurface.upstreamUrl) {
    const twicaProxyPort = parseInt(process.env.SOREN_DIRECT_TWICA_PROXY_PORT || '18080', 10);
    try {
      twicaProxyServer = await startTwicaOverlayProxy({
        port: twicaProxyPort,
        upstream: twicaSurface.upstreamUrl,
      });
    } catch (e) {
      console.error(`Failed to start TwiCa overlay proxy: ${e.message}`);
    }
  }

  // Cleanup on exit
  function removeCdpEndpoint() {
    try { fs.unlinkSync(CDP_ENDPOINT_FILE); } catch {}
  }
  process.on('SIGINT', () => {
    console.log('\nShutting down...');
    removePlayerCapability();
    removeCdpEndpoint();
    server.close();
    if (twicaProxyServer) twicaProxyServer.close();
    process.exit(0);
  });
  process.on('exit', () => {
    removePlayerCapability();
    removeCdpEndpoint();
  });

  let browser;
  let context;
  // Retained only as launch-path bookkeeping (background open -g vs Playwright
  // persistent context).  It no longer gates closeBrowser(): game-only stop
  // always attempts both context.close() and browser.close() so the default
  // path cannot leak the browser object.
  let closeBrowserAfterContext = false;
  const externalGameAudio = new ExternalGameAudio(EXTERNAL_GAME_AUDIO_CONFIG);
  async function closeBrowser() {
    // Game-only stop must never leak the game Chrome: always attempt BOTH
    // context.close() and browser.close() regardless of launch path.  The
    // default persistent-context path previously returned after context.close()
    // (closeBrowserAfterContext=false) and never closed the browser object.
    // Only the exact objects owned by this bridge are closed here; never
    // signal by PID/name so the common overlay browser is untouched.
    let contextError = null;
    let browserError = null;
    if (context) {
      try {
        await context.close();
      } catch (err) {
        contextError = err;
      }
    }
    if (browser) {
      try {
        const stillConnected = typeof browser.isConnected === 'function'
          ? browser.isConnected()
          : true;
        if (stillConnected) await browser.close();
      } catch (err) {
        browserError = err;
      }
    }
    const fatal = browserError || contextError;
    if (fatal) throw fatal;
  }

  externalGameAudio.start();
  process.on('exit', () => externalGameAudio.shutdown());

  // Keep the literal 'localhost' host here (not '127.0.0.1'/STATIC_BIND_ADDRESS):
  // chrome_audio_player.mjs, main_audio_route_watchdog.mjs, screenshot_bridge.mjs
  // and tools/soren91_iso_probe.mjs all locate this page by matching
  // `page.url().startsWith('http://localhost:8080')`. Chromium's own
  // happy-eyeballs handling of 'localhost' resolving to both loopback
  // addresses is what makes navigation still reach STATIC_BIND_ADDRESS.
  const gameOrigin = `http://localhost:${SERVE_PORT}`;

  // ブラウザ起動直前に読む。activate とクラッシュ再起動が接近しても、プロセス
  // 起動時の古いスナップショットで kiosk 判定しないための境界。
  // kiosk/app-mode では Playwright の viewport エミュレーションを無効化し、
  // ページビューポートを実ウィンドウへ追従させる。yield app-mode はタブバー等の
  // Chrome UI を出さず、起動引数の小矩形から yield 形状へ収束する。
  const startupYieldState = STARTUP_YIELD_WINDOWED
    ? readBroadcastYieldState(STARTUP_YIELD_STATE_FILE)
    : null;
  const startupYieldLaunch = decideYieldStartupLaunch(startupYieldState);
  const launchMode = decideChromeLaunchMode({
    platform: process.platform,
    headless: CHROME_HEADLESS,
    kioskRequested: String(process.env.SOREN_CHROME_KIOSK || '1') !== '0',
    appModeRequested: CHROME_APP_MODE,
    yieldActive: startupYieldLaunch.active,
    gameOrigin,
    viewportSize: CHROME_VIEWPORT_SIZE,
  });
  let yieldModeSeen = startupYieldLaunch.active;
  const stageLayout = {
    ...(DIRECT_OVERLAY_CONFIG.stage || {}),
    ...decideGameStageLayout({
      stageEnabled: DIRECT_OVERLAY_CONFIG.stage?.enabled,
      stageLayoutKiosk: launchMode.stageLayoutKiosk,
      fullscreenCanvasKiosk: launchMode.fullscreenCanvasKiosk,
      appMode: CHROME_APP_MODE_ACTIVE,
    }),
  };

  try {
    fs.mkdirSync(path.dirname(USER_DATA_DIR), { recursive: true });
    seedChromeTranslatePreferences(USER_DATA_DIR);
    const launchArgs = [
      ...(startupYieldLaunch.active
        ? startupYieldLaunch.launchArgs
        : [
          `--window-size=${CHROME_WINDOW_SIZE}`,
          ...(!CHROME_HEADLESS && CHROME_WINDOW_POSITION ? [`--window-position=${CHROME_WINDOW_POSITION}`] : []),
        ]),
      `--remote-debugging-port=${CDP_PORT}`,
      // 復旧時の kill -9 でプロファイルが unclean になり「正しく終了しませんでした」
      // 復元バブルが配信画面隅に出続けるのを抑止
      '--hide-crash-restore-bubble',
      '--disable-session-crashed-bubble',
      '--disable-crash-reporter',
      '--disable-crashpad',
      `--crash-dumps-dir=${path.join(USER_DATA_DIR, 'Crashpad')}`,
      '--no-first-run',
      '--no-default-browser-check',
      // Chrome for Testing が出す「自動テスト専用です…標準版 Chrome を…」帯
      // (infobar) を抑止。これが無いと配信/param tuning 窓の表示領域が削られる。
      // 実測 (CfT v145): --disable-infobars で消える / --test-type は無効。
      // no-focus `open -g` 経路はこの launchArgs だけを渡すため、ここに置く。
      '--disable-infobars',
      '--password-store=basic',
      '--use-mock-keychain',
      // Chrome の翻訳バー(英語→日本語 このページを翻訳しますか)を配信画面に出さない。
      // Playwright 既定の --disable-features に既に Translate が含まれるため、
      // ここで別の --disable-features を渡すと後勝ちで Playwright の hardening を
      // 上書きしてしまう。別スイッチの --disable-translate のみ追加し、確実な
      // 抑止は profile Preferences (_br_clean_profile_exit) 側で行う。
      '--disable-translate',
      // 自動操作ブラウザはユーザー操作が無く、autoplay ポリシーで AudioContext が
      // suspended のまま resume できず無音化する。bridge 再起動毎の無音を防ぐ。
      '--autoplay-policy=no-user-gesture-required',
      // Linux kiosk 配信で「Chrome は自動テスト ソフトウェアによって制御されています」
      // の帯(高さ約52px)が画面最上部に映り込む。--disable-infobars は Playwright が
      // 追加する --enable-automation に打ち消されるため、--test-type で抑止する。
      // 通常の kiosk 配信 (macOS window capture / Linux XSHM 全画面) には影響しない。
      '--test-type',
    ];
    if (launchMode.appArg) {
      launchArgs.push(launchMode.appArg);
    }
    if (launchMode.kiosk) {
      launchArgs.push('--kiosk');
    }
    if (CHROME_KIOSK_NORMAL || CHROME_APP_MODE_ACTIVE) {
      // llvmpipe (ソフトウェア GL) 上で Unity WebGL の描画が vsync/フレームレート
      // 制限で 1fps 級に落ちるため、制限を解除して描画ループを最大限回す。
      // Xvfb には実 vsync が無いので実害はない。yield 起動では --kiosk だけを
      // 外すが、裏進行の描画自体は続くためこの描画制限解除は維持する。
      launchArgs.push('--disable-frame-rate-limit', '--disable-gpu-vsync');
    }
    const backgroundLaunch = CHROME_HEADLESS ? null : await launchPersistentContextWithoutFocus(USER_DATA_DIR, launchArgs).catch(err => {
      console.error(`[NO-FOCUS] background launch failed, falling back to Playwright launch: ${err.message}`);
      return null;
    });
    if (backgroundLaunch) {
      browser = backgroundLaunch.browser;
      context = backgroundLaunch.context;
      closeBrowserAfterContext = true;
    } else {
      try {
        context = await withBrowserLaunchEnv(USER_DATA_DIR, launchEnv => chromium.launchPersistentContext(USER_DATA_DIR, {
          executablePath: process.env.SOREN_CHROME_EXECUTABLE_PATH || undefined,
          headless: CHROME_HEADLESS,
          viewport: launchMode.viewport,
          // viewport: null (kiosk/app-mode) のとき deviceScaleFactor は指定できない
          deviceScaleFactor: launchMode.deviceScaleFactor,
          // kiosk 配信では Playwright が自動追加する --enable-automation を外して
          // 「自動テスト ソフトウェアによって制御されています」帯(約52px)を消す。
          // ゲーム操作 (evaluate/mouse) は CDP 経由なので自動化フラグは不要。
          ignoreDefaultArgs: CHROME_KIOSK_NORMAL ? ['--enable-automation'] : undefined,
          env: launchEnv,
          args: launchArgs,
        }));
        browser = context.browser();
      } catch (launchErr) {
        const allowOpenFallback = !['0', 'false', 'no', 'off'].includes(String(process.env.SOREN_CHROME_OPEN_FALLBACK_ON_CRASHPAD_FAIL || '1').toLowerCase());
        const allowHeadlessFallback = !['0', 'false', 'no', 'off'].includes(String(
          process.env.SOREN_CHROME_HEADLESS_FALLBACK_ON_CRASHPAD_FAIL ||
          process.env.SOREN_CHROME_HEADLESS_FALLBACK_ON_PRELAUNCH_FAIL ||
          '0'
        ).toLowerCase());
        if (!CHROME_HEADLESS && isCrashpadPermissionLaunchFailure(launchErr)) {
          console.error('[CRASHPAD] Playwright launch hit Chrome for Testing crashpad permission failure; retrying via macOS open -g fallback');
          let fallbackLaunch = null;
          let openFallbackErr = null;
          if (allowOpenFallback) {
            try {
              fallbackLaunch = await launchPersistentContextWithoutFocus(USER_DATA_DIR, launchArgs, { force: true });
            } catch (err) {
              openFallbackErr = err;
              console.error(`[CRASHPAD] macOS open fallback failed: ${err.message}`);
            }
          }
          if (fallbackLaunch) {
            browser = fallbackLaunch.browser;
            context = fallbackLaunch.context;
            closeBrowserAfterContext = true;
          } else if (allowHeadlessFallback) {
            console.error('[CRASHPAD] macOS open fallback unavailable; retrying headless Playwright launch');
            const headlessFallbackExecutablePath = headlessCrashpadFallbackExecutablePaths(chromeExecutablePath())[0] || process.env.SOREN_CHROME_EXECUTABLE_PATH || undefined;
            if (headlessFallbackExecutablePath) {
              console.error(`[CRASHPAD] headless Playwright fallback executable: ${headlessFallbackExecutablePath}`);
            }
            context = await withBrowserLaunchEnv(USER_DATA_DIR, launchEnv => chromium.launchPersistentContext(USER_DATA_DIR, {
              executablePath: headlessFallbackExecutablePath,
              headless: true,
              viewport: { width: 1280, height: 720 },
              deviceScaleFactor: 1,
              env: launchEnv,
              args: headlessCrashpadFallbackArgs(headlessFallbackExecutablePath, launchArgs),
            }), headlessFallbackExecutablePath || null, { launchServices: false });
            browser = context.browser();
          } else {
            throw openFallbackErr || launchErr;
          }
        } else {
          throw launchErr;
        }
      }
    }
  } catch (e) {
    console.error(`Failed to launch browser: ${e.message}`);
    removeCdpEndpoint();
    server.close();
    process.exit(1);
  }

  // Write CDP endpoint file for soren91 shared browser mode only after the
  // advertised endpoint is actually reachable.
  try {
    await waitForCdpHttp(CDP_PORT);
    fs.writeFileSync(CDP_ENDPOINT_FILE, JSON.stringify({
      url: `http://localhost:${CDP_PORT}`,
      port: CDP_PORT,
      pid: process.pid,
      userDataDir: USER_DATA_DIR,
      startedAt: new Date().toISOString(),
    }));
    console.log(`CDP endpoint written: ${CDP_ENDPOINT_FILE} (port=${CDP_PORT})`);
  } catch (e) {
    console.warn(`Failed to write CDP endpoint file: ${e.message}`);
  }

  let page;
  try {
    page = launchMode.appMode
      ? await resolveStartupPage(context, gameOrigin)
      : (context.pages()[0] || await context.newPage());
  } catch (err) {
    console.error(`Failed to resolve startup page fail-closed: ${err.message}`);
    try { await closeBrowser(); } catch {}
    try { server.close(); } catch {}
    throw err;
  }

  // --- ブラウザ死亡時の確実・即時クリーンexit (ハング/ゾンビ根絶) ---
  // 復旧は soren_loop の inline _ensure_bridge_alive に委ねる2層設計。
  // ここはハングさせず port を解放して即終了することに専念する。
  let _brExiting = false;
  let intentionalGameClose = false;
  const beginIntentionalGameClose = () => { intentionalGameClose = true; };
  const endIntentionalGameClose = () => { intentionalGameClose = false; };
  function fatalExit(reason, code = 1) {
    if (_brExiting) return;
    _brExiting = true;
    // cleanup がハングしても必ず終了する強制タイマを最初に張る (port解放保証)
    const _forced = setTimeout(() => process.exit(code), 3000);
    if (_forced.unref) _forced.unref();
    try { console.error('[BRIDGE-FATAL] ' + reason); } catch {}
    (async () => {
      const withTimeout = (p) =>
        Promise.race([Promise.resolve(p).catch(() => {}), new Promise((r) => setTimeout(r, 1500))]);
      try { removeCdpEndpoint(); } catch {}
      try { await withTimeout(context && context.close && context.close()); } catch {}
      try { await withTimeout(browser && browser.close && browser.close()); } catch {}
      try { server && server.close && server.close(); } catch {}
      process.exit(code);
    })();
  }
  try {
    context.on('close', () => {
      if (intentionalGameClose) return;
      fatalExit('context closed');
    });
    const _b = (context.browser && context.browser()) || browser;
    if (_b && _b.on) _b.on('disconnected', () => {
      if (intentionalGameClose) return;
      fatalExit('browser disconnected');
    });
    page.on('crash', () => {
      if (intentionalGameClose) return;
      fatalExit('page crashed');
    });
  } catch (e) { console.warn(`Failed to attach death handlers: ${e && e.message}`); }
  // 分類による分岐はしない (Protocol error 等の誤判定回避)。常に fatalExit。
  process.on('unhandledRejection', (e) => {
    if (intentionalGameClose) return;
    try { console.error((e && e.stack) || e); } catch {}
    fatalExit('unhandledRejection: ' + ((e && e.message) || e));
  });
  process.on('uncaughtException', (e) => {
    if (intentionalGameClose) return;
    try { console.error((e && e.stack) || e); } catch {}
    fatalExit('uncaughtException: ' + ((e && e.message) || e));
  });

  console.log('=== Soren Local Game Controller ===');

  let speakerPermissionSession = null;
  const grantAudioPermissions = async () => {
    try {
      if (!speakerPermissionSession) {
        speakerPermissionSession = await withTimeout(context.newCDPSession(page), 3000, 'new speaker CDP session');
      }
      await withTimeout(speakerPermissionSession.send('Browser.grantPermissions', {
        origin: gameOrigin,
        permissions: ['speakerSelection', 'audioCapture'],
      }), 3000, 'grant speakerSelection');
      return true;
    } catch (e) {
      console.warn(`Failed to grant speakerSelection: ${e.message}`);
      speakerPermissionSession = null;
      return false;
    }
  };
  try {
    if (await grantAudioPermissions()) console.log(`Granted speakerSelection for ${gameOrigin}`);
  } catch {}

  await page.addInitScript(installAnimationFrameLimit, { renderFps: GAME_RENDER_FPS_LIMIT });

  // Hook AudioContext to track all instances for mute/unmute control and route
  // browser game audio to BlackHole without changing the macOS default output.
  await page.addInitScript((cfg) => {
    const audioOutputLabel = cfg.label;
    window.__sorenAudioContexts = [];
    window.__sorenMuted = false;
    window.__sorenAudioOutputLabel = audioOutputLabel;
    window.__sorenAudioOutputDeviceId = cfg.cachedSinkId || '';
    window.__sorenAudioOutputError = '';
    // #90 安定化: ライブ setSinkId(稼働中コンテキストの出力デバイス切替) は macOS
    // CoreAudio + Unity WASM グラフでクラッシュ要因 → 廃止。代わりに deviceId を
    // 事前解決し、AudioContext を生成時に {sinkId} で目的デバイスに固定する
    // (生成時バインド=デバイス切替イベント無し=クラッシュしない)。
    // システム既定出力デバイスは変更しない (ハウリング回避・恒久制約)。
    // 前回起動で解決済の deviceId をキャッシュから種付けし、Unity の
    // AudioContext 生成より前に __sorenSinkId を確定させる (競合を決定的に勝つ)。
    // deviceId は (origin, 永続プロファイル) で安定。stale なら生成時 throw →
    // 既定デバイスにフォールバック (crash せず) し、下の resolve ループが更新する。
    window.__sorenSinkId = cfg.cachedSinkId || '';
    // label から audiooutput deviceId を解決し __sorenSinkId に保存 (setSinkId は呼ばない)
    window.__sorenResolveSink = async (label = window.__sorenAudioOutputLabel) => {
      if (!label || !navigator.mediaDevices?.enumerateDevices) return false;
      try {
        const devices = await navigator.mediaDevices.enumerateDevices();
        const target = devices.find(d =>
          d.kind === 'audiooutput' && d.label &&
          d.label.toLowerCase().includes(String(label).toLowerCase()));
        if (target && target.deviceId) {
          window.__sorenSinkId = target.deviceId;
          window.__sorenAudioOutputDeviceId = target.deviceId;
          window.__sorenAudioOutputError = '';
          return true;
        }
        window.__sorenAudioOutputError = `audio output not found: ${label}`;
        return false;
      } catch (e) {
        window.__sorenAudioOutputError = e && e.message ? e.message : String(e);
        return false;
      }
    };
    // 後方互換: 旧名 __sorenRouteAudioOutput は deviceId 再解決のみ (setSinkId しない)
    window.__sorenRouteAudioOutput = (label) => window.__sorenResolveSink(label);
    // 事前解決を即開始 (Unity WebGL は wasm/asset DL で数秒かかるため、通常
    // この解決が Unity の AudioContext 生成より先に完了する)
    (async () => {
      for (let i = 0; i < 40 && !window.__sorenSinkId; i++) {
        if (await window.__sorenResolveSink()) break;
        await new Promise(r => setTimeout(r, 500));
      }
    })();

    const OrigAudioContext = window.AudioContext || window.webkitAudioContext;
    if (OrigAudioContext) {
      const Wrapped = function(...args) {
        // 呼び出し側が sinkId 未指定 かつ deviceId 解決済なら生成時に注入。
        // ライブ setSinkId は一切しない (#90 crash 回避)。未解決(レース)なら
        // 通常生成 (既定デバイス) し setSinkId しない=その1起動は OBS に乗らない
        // が crash 回避優先・稀。次 bridge 起動で解決済になり復旧。
        let ctx;
        try {
          const sid = window.__sorenSinkId;
          const opt0 = (args[0] && typeof args[0] === 'object') ? args[0] : null;
          if (sid && (!opt0 || !('sinkId' in opt0))) {
            const merged = Object.assign({}, opt0 || {}, { sinkId: sid });
            ctx = new OrigAudioContext(merged);
          } else {
            ctx = new OrigAudioContext(...args);
          }
        } catch (e) {
          // {sinkId} オプション非対応/無効デバイス時は素の生成にフォールバック
          try { ctx = new OrigAudioContext(...args); }
          catch (e2) { ctx = new OrigAudioContext(); }
          window.__sorenAudioOutputError = e && e.message ? e.message : String(e);
        }
        window.__sorenAudioContexts.push(ctx);
        if (window.__sorenMuted) {
          try { ctx.suspend(); } catch {}
        }
        return ctx;
      };
      Wrapped.prototype = OrigAudioContext.prototype;
      window.AudioContext = Wrapped;
      if (window.webkitAudioContext) window.webkitAudioContext = Wrapped;
    }

    // Fix1 (#90): 稼働中 AudioContext 自己治癒ウォッチドッグ。
    // BlackHole/WebAudio device error で稼働中に suspended 化し自動 resume
    // されない慢性障害を、bridge 再起動なしでページ内で回復する。
    // - 5s 毎。resume() は fire-and-forget (await すると無限ハングし得る)
    // - 毎周期 Module.WebAudio.audioContext も対象に含める (構築時 wrap 分以外)
    // - 再入防止フラグ。route 再適用は時間予算付き (watchdog 自体を wedge しない)
    // - 意図的 mute (__sorenMuted) 中は resume しない (radio/TTS 優先仕様維持)
    window.__sorenAudioHealBusy = false;
    window.__sorenAudioLastRoute = 0;
    setInterval(() => {
      if (window.__sorenGameLifecycleStopped || window.__sorenAudioHealBusy || window.__sorenMuted) return;
      window.__sorenAudioHealBusy = true;
      try {
        const list = [...(window.__sorenAudioContexts || [])];
        try {
          const um = (typeof Module !== 'undefined' && Module.WebAudio
            && Module.WebAudio.audioContext) ? Module.WebAudio.audioContext : null;
          if (um && list.indexOf(um) === -1) list.push(um);
        } catch {}
        let anySuspended = false;
        for (const ctx of list) {
          try {
            if (ctx && ctx.state === 'suspended') {
              anySuspended = true;
              ctx.resume().catch(() => {}); // fire-and-forget
            }
          } catch {}
        }
        // 持続 suspend or route error 時、最大 30s に1回だけ再ルート
        const now = Date.now();
        if ((anySuspended || window.__sorenAudioOutputError)
            && now - (window.__sorenAudioLastRoute || 0) > 30000) {
          window.__sorenAudioLastRoute = now;
          try {
            window.__sorenRouteAudioOutput?.().catch(() => {});
          } catch {}
        }
      } finally {
        window.__sorenAudioHealBusy = false;
      }
    }, 5000);
  }, {
    label: CHROME_AUDIO_OUTPUT_LABEL,
    cachedSinkId: readCachedSinkId(),
  });

  console.log(`Navigating to http://localhost:${SERVE_PORT}...`);

  try {
    await page.goto(gameOrigin, { waitUntil: 'domcontentloaded', timeout: 60000 });
    if (launchMode.appMode) {
      await reconcileStartupPagesAfterGoto(context, page, gameOrigin);
    }
  } catch (err) {
    // app-mode/kiosk のどちらへも黙ってフォールバックしない。browser/server を
    // 確実に閉じて supervisor 側の次回正常起動へ委ねる。
    try { await closeBrowser(); } catch {}
    try { server.close(); } catch {}
    throw err;
  }

  // ADR 0009 Blocker 2: yield 活性中に小窓起動した場合は、ページへ CSS/FPS を
  // 適用できる最初の地点で startup convergence を行う。起動時点とここの間に
  // yield が解除された場合は、逆に pipExit の冪等復帰で fullscreen へ戻す。
  // これにより activate/deactivate 時の pip_control.ensure が新規ウィンドウを
  // まだ掴めていなくても、起動経路だけで最終形状へ収束できる。
  if (startupYieldLaunch.active) {
    let winId = null;
    for (let i = 0; i < 20 && !winId; i++) {
      winId = findGameWindowId({ display: process.env.DISPLAY || ':0', cdpPort: CDP_PORT });
      if (!winId) await page.waitForTimeout(250);
    }
    const currentYieldState = readBroadcastYieldState(STARTUP_YIELD_STATE_FILE);
    const target = decidePipTarget(currentYieldState);
    if (target.mode === 'fullscreen' && !winId) {
      // fullscreen 復帰先のウィンドウを特定できないまま pipExit の X11 部分だけを
      // 省略すると、通常 kiosk 配信へ戻らない。誤った別 Chromium を掴むより、
      // この起動を閉じて supervisor の次回通常 kiosk 起動で自己復旧させる。
      console.error('[YIELD-STARTUP] fatal: fullscreen restore target window unresolved');
      try { await closeBrowser(); } catch {}
      try { server.close(); } catch {}
      throw new Error('yield startup fullscreen restore window unresolved');
    }
    try {
      const convergence = target.mode === 'fullscreen'
        ? await pipExit({ page, winId, display: process.env.DISPLAY || ':0' })
        : await convergeYieldStartup({ page, winId, target, display: process.env.DISPLAY || ':0' });
      console.log(`[YIELD-STARTUP] converged target=${target.mode} win=${winId || 'unresolved'} steps=${convergence.steps.map((s) => `${s.step}:${s.ok ? 'ok' : 'fail'}`).join(',')}`);
      if (target.mode === 'fullscreen' && convergence.steps.every((s) => s.ok)) {
        yieldModeSeen = false;
      }
      if (convergence.degraded) {
        console.warn(`[YIELD-STARTUP] degraded=hidden reason=${convergence.degraded}`);
      }
    } catch (err) {
      console.warn(`[YIELD-STARTUP] convergence failed: ${err.message}`);
    }
  }

  // Wait for Unity canvas to initialize
  let canvasReady = false;
  for (let i = 0; i < 60; i++) {
    canvasReady = await page.evaluate(() => {
      const canvas = document.getElementById('unity-canvas') || document.querySelector('canvas');
      return canvas && canvas.width > 300;
    });
    if (canvasReady) break;
    console.log(`Waiting for Unity canvas init... (${i + 1}/60)`);
    await page.waitForTimeout(1000);
  }

  if (!canvasReady) {
    console.error('Unity canvas failed to initialize!');
    await closeBrowser();
    server.close();
    return;
  }

  console.log('Unity canvas ready');

  // AudioManager の音量スライダー onValueChanged と同一実体を SendMessage で操作する。
  // AudioManager は Awake で初期化されるため初回はリトライし、その後も
  // 並列評価窓の BGM が画面遷移などで戻らないよう短い間隔で再適用する。
  // yield 活性中の起動ではゲーム本体の Unity 音声も最初から無音にする。
  let yieldAudioMuted = readBroadcastYieldState(STARTUP_YIELD_STATE_FILE) !== null;
  const initialUnityTargets = unityYieldTargets({ bgm: BGM_VOLUME, se: SE_VOLUME }, yieldAudioMuted);
  await applyUnityVolume(page, 'BGM', 'Audio Manager', 'SetBGMVolume', initialUnityTargets.bgm);
  await applyUnityVolume(page, 'SE', 'Audio Manager', 'SetSEVolume', initialUnityTargets.se);
  await installUnityVolumeReapply(page, { yieldMuted: yieldAudioMuted });

  try {
  } catch (e) {
    console.warn(`Failed to update OBS game source: ${e.message}`);
  }

  try {
    const audioRoute = await page.evaluate(async (label) => {
      if (!label) return { routed: false, label, deviceId: '', error: 'per-context audio routing disabled', contexts: 0 };
      const routed = await window.__sorenRouteAudioOutput?.(label);
      return {
        routed: Boolean(routed),
        label,
        deviceId: window.__sorenAudioOutputDeviceId || '',
        error: window.__sorenAudioOutputError || '',
        contexts: Array.isArray(window.__sorenAudioContexts) ? window.__sorenAudioContexts.length : 0,
      };
    }, CHROME_AUDIO_OUTPUT_LABEL);
    console.log('Chrome audio route:', JSON.stringify(audioRoute));
    writeCachedSinkId(audioRoute.deviceId);
  } catch (e) {
    console.warn(`Failed to route Chrome audio: ${e.message}`);
  }

  // Linux FFmpeg dashboard でも yield app-mode でも、stage/canvas 形状は
  // decideGameStageLayout が決めた layout に従う。browser 内で kiosk 状態を
  // 再計算すると app-mode を非 kiosk と誤認して fullscreen canvas へ戻る。
  const canvasInfo = await applyGameStageLayout(page, stageLayout);
  console.log('Canvas layout:', JSON.stringify(canvasInfo));

  try {
    if (await installDirectOverlay(page, DIRECT_OVERLAY_CONFIG)) {
      recordDirectOverlayRuntimeEvidence(DIRECT_OVERLAY_IMPLEMENTATION_SOURCE);
      console.log(`Direct stream overlays installed: ${DIRECT_OVERLAY_CONFIG.surfaces.map((item) => item.key).join(',')}`);
    }
  } catch (e) {
    console.warn(`Failed to install direct stream event overlay: ${e.message}`);
  }

  // Capture browser console for debugging
  page.on('console', msg => {
    if (msg.type() === 'error' || msg.type() === 'warning' || msg.text().includes('FIXUI')) {
      console.log(`[BROWSER ${msg.type().toUpperCase()}] ${msg.text()}`);
    }
  });

  // Wait for JS Bridge to be active
  let bridgeReady = false;
  for (let i = 0; i < 30; i++) {
    const state = await getGameState(page);
    if (state && state.state) {
      bridgeReady = true;
      console.log(`JS Bridge active, game state: ${state.state}`);
      break;
    }
    console.log(`Waiting for JS Bridge... (${i + 1}/30)`);
    await page.waitForTimeout(1000);
  }

  if (!bridgeReady) {
    console.error('JS Bridge not responding. Is SorenBridge component attached in the scene?');
    await closeBrowser();
    server.close();
    return;
  }

  // Inject best score record from best_score.txt
  try {
    const bestScore = parseInt(fs.readFileSync('best_score.txt', 'utf-8').trim(), 10);
    if (bestScore > 0) {
      await page.evaluate((s) => { window.__sorenCommand = 'SET_RECORD:' + s; }, bestScore);
      console.log(`Injected best score record: ${bestScore}`);
      await page.waitForTimeout(500);
    }
  } catch (e) {
    console.log('No best_score.txt found, skipping record injection');
  }

  // Click to start the game
  await clickGameCenter(page);
  await page.waitForTimeout(2000);

  // Initial state
  const initialState = await getGameState(page);
  writeGameState(initialState);
  externalGameAudio.observeState(initialState);
  console.log('Initial game state saved');
  console.log(`Watching for commands in: ${COMMAND_FILE}`);

  // Main loop: poll commands and game state
  let processedCount = 0;
  let lastState = null;
  const NULL_STATE_WARN_THRESHOLD = 10;
  const NULL_STATE_RELOAD_THRESHOLD = 30;

  let checkCount = 0;
  let nullStateCount = 0;
  let isMuted = false;
  // Mute-flag ownership state.  Seeded fail-closed from the flag file so the
  // very first iteration cannot drive the game while a record exists, then
  // refreshed (throttled) by evaluateMuteFlag().
  let muteFlagMuted = fs.existsSync(MUTE_FLAG_FILE);
  let muteFlagReason = '';
  let lastMuteFlagCheckAt = 0;
  let lastYieldAudioCheckAt = 0;
  let yieldAudioSyncPending = false;
  let wildcardRenderPaused = false;
  let lastWildcardScreenCheckAt = 0;
  let lastCommandAt = 0;
  const setWildcardRenderPaused = async (paused) => {
    try {
      await withTimeout(page.evaluate((value) => {
        window.__sorenRenderPaused = value;
      }, paused), 3000, 'wildcard render pause');
      if (paused !== wildcardRenderPaused) {
        console.log(`[WILDCARD-SCREEN] main render ${paused ? 'paused' : 'resumed'}`);
      }
      wildcardRenderPaused = paused;
    } catch (e) {
      console.warn(`[WILDCARD-SCREEN] ${(e && e.message) || e}`);
    }
  };
  let lastAudioRouteHealAt = 0;
  let lastAudioWatchdogAt = 0;
  let lastUnityAudioRecoverAt = 0;
  let lastStrayTabGuardAt = 0;
  let lastGameRenderHealthAt = 0;
  const jevDropGuard = new JevDropGuard();
  let gameLifecycleStopped = false;
  let gameLifecycleBlocked = false;
  let gameLifecycleRequestId = '';
  // This state deliberately outlives one processGameLifecycleControl call.
  // Unity.Quit is irreversible even if the broker deadline later expires.
  let lifecycleIrreversible = false;
  const markLifecycleIrreversible = () => { lifecycleIrreversible = true; };
  const clearLifecycleIrreversible = () => { lifecycleIrreversible = false; };
  const isLifecycleIrreversible = () => lifecycleIrreversible;
  const strayBlankFirstSeen = new Map(); // Page -> ms first observed as about:blank
  while (true) {
    // The lifecycle broker is checked before mute/audio/command handling.  A
    // stopped game must not receive a retry, input, reload, audio watchdog, or
    // stray-tab mutation; those are game-side actions, while the common
    // overlay/audio/stream processes continue independently.
    if (!gameLifecycleStopped) {
      const lifecycle = await processGameLifecycleControl(page, {
        context,
        browser,
        server,
        twicaProxyServer,
        closeBrowser,
        externalGameAudio,
        lastState,
        beginIntentionalClose: beginIntentionalGameClose,
        endIntentionalClose: endIntentionalGameClose,
        acknowledgeResume: acknowledgeLifecycleResume,
        markLifecycleIrreversible,
        clearLifecycleIrreversible,
        isLifecycleIrreversible,
      });
      if (lifecycle.terminal && lifecycle.requestId) {
        gameLifecycleRequestId = lifecycle.requestId;
        if (lifecycle.status === 'stopped') {
          gameLifecycleStopped = true;
          console.log(`[GAME-LIFECYCLE] game resource stopped (request=${gameLifecycleRequestId})`);
          // external game audio was synchronously drained and awaited by the
          // lifecycle handler before it wrote the stopped resource record.
          return;
        } else if (lifecycle.status === 'failed') {
          gameLifecycleBlocked = true;
          console.error(`[GAME-LIFECYCLE] game resource stop failed (request=${gameLifecycleRequestId}); waiting for explicit recovery`);
        }
        if (lifecycle.status === 'cancelled') {
          gameLifecycleBlocked = false;
          console.log(`[GAME-LIFECYCLE] lifecycle request cancelled (request=${gameLifecycleRequestId})`);
        } else if (lifecycle.status === 'resumed') {
          gameLifecycleBlocked = false;
          gameLifecycleStopped = false;
          console.log(`[GAME-LIFECYCLE] lifecycle request resumed (request=${gameLifecycleRequestId})`);
        }
      }
    }
    if (gameLifecycleStopped || gameLifecycleBlocked) {
      // Resume is an explicit future operation.  Until the broker and common
      // overlay service have both acknowledged it, keep the old page quiescent
      // instead of guessing that a reload is safe.
      // A failed stop may have closed the browser before entering this state
      // (E2E: overlay died mid-stop).  page.waitForTimeout on the closed page
      // throws and crashes the parked bridge with BRIDGE-FATAL, so the
      // quiescent wait uses a plain timer that never touches the page.
      await new Promise((resolve) => setTimeout(resolve, 250));
      continue;
    }

    // Mute gate: the ownership record (lib/mute_flag.py, independent of
    // commands.txt to avoid a race condition) decides.  A record that is
    // provably stale — matching token/revision/browser_id, every owner dead, no
    // CDP page other than the local game — is reaped with the compare-and-swap
    // inside mute_flag.py, and only then do we drive the game again.  Anything
    // unprovable (legacy/corrupt/unarmed/unknown owner/other browser) keeps the
    // mute.  The check shells out to python3, so it is throttled.
    const audioDiagLog = (msg) => {
      const line = `[${new Date().toISOString()}] ${msg}`;
      console.log(line);
      try { fs.appendFileSync('tmp/audio_diag.log', line + '\n'); } catch (e) {}
    };
    // The presence check stays cheap and immediate: a record that appears (a
    // soren91 session starting) or disappears must gate the very next iteration,
    // exactly like the old `fs.existsSync` did.  Only the *contents* of an
    // existing record are re-read on the throttle.
    const muteFlagPresent = fs.existsSync(MUTE_FLAG_FILE);
    if (muteFlagPresent !== muteFlagMuted
      || Date.now() - lastMuteFlagCheckAt >= MUTE_FLAG_RECHECK_MS) {
      lastMuteFlagCheckAt = Date.now();
      const evaluated = await evaluateMuteFlag({
        page, context, log: audioDiagLog, previousReason: muteFlagReason,
      });
      muteFlagMuted = evaluated.muted;
      muteFlagReason = evaluated.reason;
    }
    const shouldMute = muteFlagMuted;
    if (shouldMute && !isMuted) {
      audioDiagLog('MUTE flag detected, muting audio');
      externalGameAudio.setMuted(true);
      await page.evaluate(() => {
        window.__sorenMuted = true;
        // Suspend all known AudioContexts
        if (typeof Module !== 'undefined' && Module.WebAudio && Module.WebAudio.audioContext) {
          try { Module.WebAudio.audioContext.suspend(); } catch {}
        }
        // Also suspend any contexts we've tracked
        (window.__sorenAudioContexts || []).forEach(ctx => {
          try { ctx.suspend(); } catch {}
        });
      });
      isMuted = true;
    } else if (!shouldMute && isMuted) {
      audioDiagLog('MUTE flag released, resuming audio');
      externalGameAudio.setMuted(false);
      // The record is gone (the owner released it, or we reaped it): no soren91
      // session owns the local game any more, so undo the lifecycle freeze it
      // applied.  Idempotent when soren91 restored the page on its own exit.
      await restoreLocalPageLifecycleAfterReap(page, context);
      // Diagnosis (from [AUDIO-UNMUTE] logs): the tracked AudioContext stays
      // "suspended" after resume() even though the tab is visible. The local
      // game is driven via the window.__sorenCommand JS bridge, so after the
      // initial startup click NO trusted input event ever reaches the page —
      // Unity WebGL resumes its AudioContext only from a real focus/input
      // event, and Chrome gates resume() the same way. Deliver one real
      // trusted gesture (Space keypress, ignored by this mouse-only game)
      // before resuming so Unity's handler fires and resume() is honored.
      try {
        await page.keyboard.press('Space');
      } catch (e) {
        console.warn(`unmute activation keypress failed: ${e.message}`);
      }
      // resume() fired WITHOUT await (an awaited resume() can hang in Chrome
      // and wedge this loop) and retried a few times after the gesture. The
      // whole evaluate is bounded by a timeout and wrapped so we learn whether
      // it throws, times out, or what context state results.
      try {
        const evalPromise = page.evaluate(async () => {
          const snap = () => {
            const unity = (typeof Module !== 'undefined' && Module.WebAudio && Module.WebAudio.audioContext)
              ? Module.WebAudio.audioContext : null;
            return {
              unityPresent: Boolean(unity),
              unityState: unity ? unity.state : null,
              tracked: (window.__sorenAudioContexts || []).map(c => ({
                state: c.state,
                sinkId: (typeof c.sinkId !== 'undefined') ? String(c.sinkId) : 'n/a',
              })),
              routeError: window.__sorenAudioOutputError || '',
              routedDeviceId: window.__sorenAudioOutputDeviceId || '',
              visibility: document.visibilityState,
              hidden: document.hidden,
            };
          };
          const before = snap();
          window.__sorenMuted = false;
          const ctxs = () => {
            const list = [...(window.__sorenAudioContexts || [])];
            const unity = (typeof Module !== 'undefined' && Module.WebAudio && Module.WebAudio.audioContext)
              ? Module.WebAudio.audioContext : null;
            if (unity && !list.includes(unity)) list.push(unity);
            return list;
          };
          // Retry resume() a few times: the trusted gesture grants activation
          // but Unity/Chrome may need a beat before honoring it.
          for (let attempt = 0; attempt < 5; attempt++) {
            const all = ctxs();
            if (all.length && all.every(c => c.state === 'running')) break;
            for (const c of all) { try { c.resume(); } catch (e) {} }
            await new Promise(r => setTimeout(r, 500));
          }
          return { before, after: snap() };
        });
        const timeoutMarker = Symbol('timeout');
        const result = await Promise.race([
          evalPromise.catch(e => ({ __err: (e && e.message) || String(e) })),
          new Promise(r => setTimeout(() => r(timeoutMarker), 8000)),
        ]);
        if (result === timeoutMarker) {
          audioDiagLog('[AUDIO-UNMUTE-TIMEOUT] page.evaluate did not return within 8s (resume likely hung / page detached)');
        } else if (result && result.__err) {
          audioDiagLog(`[AUDIO-UNMUTE-ERROR] ${result.__err}`);
        } else {
          audioDiagLog(`[AUDIO-UNMUTE] ${JSON.stringify(result)}`);
        }
      } catch (e) {
        audioDiagLog(`[AUDIO-UNMUTE-ERROR] outer: ${(e && e.message) || String(e)}`);
      }
      // Always clear muted state so the loop never gets stuck re-entering this
      // branch (a stuck branch would also block game resumption).
      isMuted = false;
      lastYieldAudioCheckAt = 0;
      yieldAudioSyncPending = true;
    }

    // WILDCARD 候補が画面を占有する間は、隠れている本線の描画を休ませる。
    // soren91 も同じフラグを使うため、代打中 (mute) は触らず、自分で止めたときだけ解除する。
    // 代打の開始前に止めていた分は、mute が明けた後の判定で解除する。
    if (!shouldMute && !isMuted && Date.now() - lastWildcardScreenCheckAt >= 1000) {
      lastWildcardScreenCheckAt = Date.now();
      const pauseRender = shouldPauseMainRender({
        ownsScreen: wildcardOwnsScreen(),
        yieldActive: readBroadcastYieldState(STARTUP_YIELD_STATE_FILE) !== null,
        state: lastState?.state,
        lastCommandAt,
      });
      if (pauseRender || wildcardRenderPaused) await setWildcardRenderPaused(pauseRender);
    }

    // ADR 0009: yield 中（PiP/裏進行）はゲーム本体の Unity BGM/SE も抑止する。
    // 状態ファイルが無い・壊れている・期限切れは非活性で従来どおり。
    if (Date.now() - lastYieldAudioCheckAt >= YIELD_UNITY_AUDIO_RECHECK_MS) {
      lastYieldAudioCheckAt = Date.now();
      const nextYieldAudioMuted = readBroadcastYieldState(STARTUP_YIELD_STATE_FILE) !== null;
      if (nextYieldAudioMuted !== yieldAudioMuted) {
        yieldAudioMuted = nextYieldAudioMuted;
        yieldAudioSyncPending = true;
      }
      if (yieldAudioSyncPending && !shouldMute && !isMuted) {
        const synced = await setUnityYieldAudioMuted(page, yieldAudioMuted, audioDiagLog);
        if (synced != null) yieldAudioSyncPending = false;
      }
    }

    if (!shouldMute && !isMuted && Date.now() - lastAudioRouteHealAt > 10000) {
      lastAudioRouteHealAt = Date.now();
      await grantAudioPermissions();
      try {
        await withTimeout(page.evaluate((label) => {
          window.__sorenRouteAudioOutput?.(label).catch(() => {});
        }, CHROME_AUDIO_OUTPUT_LABEL), 3000, 'audio route heal evaluate');
      } catch (e) {
        audioDiagLog(`[AUDIO-ROUTE-HEAL-ERROR] ${(e && e.message) || String(e)}`);
      }
    }

    if (!shouldMute && !isMuted && Date.now() - lastAudioWatchdogAt > UNITY_AUDIO_WATCHDOG_MS) {
      lastAudioWatchdogAt = Date.now();
      const health = await inspectUnityAudio(page);
      writeAudioHealth({
        ...health,
        lastRecoverAt: lastUnityAudioRecoverAt ? new Date(lastUnityAudioRecoverAt).toISOString() : null,
      });
      writeCachedSinkId(health && health.routedDeviceId);
      if (unityAudioNeedsRecovery(health) && Date.now() - lastUnityAudioRecoverAt > UNITY_AUDIO_RECOVER_COOLDOWN_MS) {
        lastUnityAudioRecoverAt = Date.now();
        const recovered = await recoverUnityAudio(page, audioDiagLog, health.unityState || 'tracked_suspended');
        writeAudioHealth({
          before: health,
          after: recovered,
          lastRecoverAt: new Date(lastUnityAudioRecoverAt).toISOString(),
        });
      }
    }

    if (!shouldMute && !isMuted && Date.now() - lastGameRenderHealthAt > GAME_RENDER_HEALTH_INTERVAL_MS) {
      lastGameRenderHealthAt = Date.now();
      try {
        const renderHealth = await withTimeout(page.evaluate(() => {
          const canvas = document.querySelector('canvas');
          const rect = canvas?.getBoundingClientRect();
          return {
            ...(window.__sorenRenderStats || {}),
            visibility: document.visibilityState,
            canvasWidth: canvas?.width || 0,
            canvasHeight: canvas?.height || 0,
            canvasCssWidth: rect ? Math.round(rect.width) : 0,
            canvasCssHeight: rect ? Math.round(rect.height) : 0,
            canvasLeft: rect ? Math.round(rect.left) : 0,
            canvasTop: rect ? Math.round(rect.top) : 0,
            stageMode: document.getElementById('soren-direct-stream-stage')
              ? 'dashboard'
              : 'fullscreen',
          };
        }), 2000, 'render health evaluate');
        writeJsonAtomic(GAME_RENDER_HEALTH_FILE, {
          ...renderHealth,
          observedAt: new Date().toISOString(),
        });
      } catch (e) {
        console.warn(`[RENDER-HEALTH] ${(e && e.message) || String(e)}`);
      }
    }

    // --- Stray-tab guard: keep the OBS-captured window showing the local game ---
    // soren91 runs as a GUEST tab in this same Chrome (SOREN91_SHARED_BROWSER) and
    // opens its tab via window.open('about:blank') → navigate. If soren91 is
    // hard-killed (or dies before navigating) that blank tab is orphaned and sits
    // foreground over the local game, so the OBS window-capture shows a white
    // screen. While the local game is active (!isMuted = not the meriken/soren91
    // turn — soren91 mutes for its whole session incl. startup) any about:blank /
    // extra tab is stray: reap blanks (after a short grace so we never race a tab
    // mid-navigation) and re-assert the local game as the visible (foreground) tab.
    if (!shouldMute && !isMuted && Date.now() - lastStrayTabGuardAt > STRAY_TAB_GUARD_INTERVAL_MS) {
      lastStrayTabGuardAt = Date.now();
      try {
        const allPages = context.pages();
        if (allPages.length > 1) {
          const now = Date.now();
          const liveBlank = new Set();
          for (const p of allPages) {
            if (p === page) continue; // never touch the local game tab itself
            let url = '';
            try { url = p.url(); } catch {}
            const isBlank = url === 'about:blank' || url === '' || url.startsWith('chrome://new');
            if (!isBlank) { strayBlankFirstSeen.delete(p); continue; }
            liveBlank.add(p);
            if (!strayBlankFirstSeen.has(p)) strayBlankFirstSeen.set(p, now);
            if (now - strayBlankFirstSeen.get(p) >= STRAY_BLANK_REAP_AFTER_MS) {
              try {
                await p.close({ runBeforeUnload: false });
                strayBlankFirstSeen.delete(p);
                console.log(`[TAB-GUARD] closed stray ${url || '(empty)'} tab over local game`);
              } catch (e) { /* page may already be gone */ }
            }
          }
          // Forget pages that are no longer blank / already closed.
          for (const p of [...strayBlankFirstSeen.keys()]) {
            if (!liveBlank.has(p)) strayBlankFirstSeen.delete(p);
          }
          // NOTE: deliberately do NOT raise/activate the game tab here. On macOS a
          // Playwright tab-activation (Target.activateTarget) raises the Chrome
          // window / steals OS focus, violating the no-focus launch convention
          // (launchPersistentContextWithoutFocus, `open -g`) — and it would fire
          // every guard tick. OBS window-capture does not need focus. Closing the
          // stray blank tab(s) above already leaves the local game as the active
          // tab in the captured window, clearing the white screen without focus.
        } else {
          strayBlankFirstSeen.clear();
        }
      } catch (e) {
        console.warn(`[TAB-GUARD] sweep failed: ${(e && e.message) || e}`);
      }
    }

    // Muted = meriken mode active, skip all page interactions to avoid stealing tab focus
    if (isMuted) {
      await page.waitForTimeout(1000);
      continue;
    }

    const commands = readCommands();

    if (commands.length > processedCount) {
      if (wildcardRenderPaused) await setWildcardRenderPaused(false);
      for (let i = processedCount; i < commands.length; i++) {
        const state = await executeCommand(page, commands[i], externalGameAudio, jevDropGuard);
        lastCommandAt = Date.now();
        lastState = state;
        if (state) nullStateCount = 0;
        processedCount++;

        if (i === commands.length - 1) {
          clearCommands();
          processedCount = 0;
        }
      }
    } else {
      checkCount++;
      const state = await getGameState(page);

      if (!state) {
        nullStateCount++;
        if (nullStateCount === NULL_STATE_WARN_THRESHOLD) {
          console.warn(`[BRIDGE] game state null ${nullStateCount} times in a row — JS Bridge may be broken`);
        }
        if (nullStateCount >= NULL_STATE_RELOAD_THRESHOLD) {
          console.warn(`[BRIDGE] game state null ${nullStateCount} times — reloading page to recover`);
          try {
            // A page reload discards the running match and starts a new one:
            // rotate the match identity before the reloaded game is observed
            // (soviet_now#714 — a kept id would bind an old founding marker to
            // the new match and mask its real GAME OVER).
            gameObservation.reset();
            await page.reload({ waitUntil: 'domcontentloaded', timeout: 30000 });
            // Reload resets the DOM, so restore the stage/canvas layout before the
            // bridge resumes observation. If yield is active (or was active before
            // reload and just ended), reconcile CSS/CDP/FPS/window state too.
            try {
              await applyGameStageLayout(page, stageLayout);
              const reloadYieldState = readBroadcastYieldState(STARTUP_YIELD_STATE_FILE);
              const reloadYieldTarget = decidePipTarget(reloadYieldState);
              if (reloadYieldTarget.mode === 'pip' || reloadYieldTarget.mode === 'hidden') {
                yieldModeSeen = true;
                let reloadWinId = null;
                for (let i = 0; i < 8 && !reloadWinId; i++) {
                  reloadWinId = findGameWindowId({ display: process.env.DISPLAY || ':0', cdpPort: CDP_PORT });
                  if (!reloadWinId) await page.waitForTimeout(250);
                }
                const reconvergence = await convergeYieldStartup({
                  page,
                  winId: reloadWinId,
                  target: reloadYieldTarget,
                  display: process.env.DISPLAY || ':0',
                });
                console.log(`[YIELD-STARTUP] reload reconverged target=${reloadYieldTarget.mode} win=${reloadWinId || 'unresolved'} steps=${reconvergence.steps.map((s) => `${s.step}:${s.ok ? 'ok' : 'fail'}`).join(',')}`);
                if (reconvergence.degraded) {
                  console.warn(`[YIELD-STARTUP] degraded=hidden reason=${reconvergence.degraded}`);
                }
              } else if (yieldModeSeen) {
                let reloadWinId = null;
                for (let i = 0; i < 8 && !reloadWinId; i++) {
                  reloadWinId = findGameWindowId({ display: process.env.DISPLAY || ':0', cdpPort: CDP_PORT });
                  if (!reloadWinId) await page.waitForTimeout(250);
                }
                const restore = await pipExit({
                  page,
                  winId: reloadWinId,
                  display: process.env.DISPLAY || ':0',
                });
                console.log(`[YIELD-STARTUP] reload restored target=fullscreen win=${reloadWinId || 'unresolved'} steps=${restore.steps.map((s) => `${s.step}:${s.ok ? 'ok' : 'fail'}`).join(',')}`);
                if (reloadWinId && restore.steps.every((s) => s.ok)) yieldModeSeen = false;
              }
            } catch (yieldErr) {
              console.warn(`[YIELD-STARTUP] reload reconvergence failed: ${(yieldErr && yieldErr.message) || yieldErr}`);
            }
            // Wait for Unity canvas + Bridge to re-init
            for (let i = 0; i < 60; i++) {
              const s = await getGameState(page);
              if (s && s.state) {
                console.log(`[BRIDGE] Recovered after reload, state: ${s.state}`);
                externalGameAudio.observeState(s);
                // reload で page 内の音量再適用タイマーと yield フラグが消える
                // ため、現在の yield 状態で再設置する。
                yieldAudioMuted = readBroadcastYieldState(STARTUP_YIELD_STATE_FILE) !== null;
                await installUnityVolumeReapply(page, { yieldMuted: yieldAudioMuted });
                lastYieldAudioCheckAt = Date.now();
                yieldAudioSyncPending = false;
                // Re-inject best score
                try {
                  const bestScore = parseInt(fs.readFileSync('best_score.txt', 'utf-8').trim(), 10);
                  if (bestScore > 0) {
                    await page.evaluate((sc) => { window.__sorenCommand = 'SET_RECORD:' + sc; }, bestScore);
                    console.log(`[BRIDGE] Re-injected best score: ${bestScore}`);
                    await page.waitForTimeout(500);
                  }
                } catch (e2) { /* ignore */ }
                // Click to start game
                await clickGameCenter(page);
                await page.waitForTimeout(2000);
                lastState = s;
                writeGameState(s);
                break;
              }
              await page.waitForTimeout(1000);
            }
          } catch (e) {
            console.error(`[BRIDGE] Reload failed: ${e.message}`);
          }
          nullStateCount = 0;
        }
      } else {
        if (nullStateCount >= NULL_STATE_WARN_THRESHOLD) {
          console.log(`[BRIDGE] game state recovered after ${nullStateCount} null reads`);
        }
        nullStateCount = 0;

        externalGameAudio.observeState(state);
        if (stateChanged(lastState, state)) {
          writeGameState(state);
          console.log(`State: ${state.state}, score=${state.score}, pieces=${state.pieces?.length || 0}`);
        }
        lastState = state;
      }
    }

    await page.waitForTimeout(100);
  }
}

export {
  evaluateWithDeadline,
  setActiveJevDropCommandForTest,
  closeGameOnlyRuntime,
  lifecycleControlStillCurrent,
  lifecycleImproveStillActive,
  lifecycleStopControlStillCurrent,
  lifecycleStopWriteStillCurrent,
  processGameLifecycleControl,
  restoreGameOnlyRuntime,
  // Mute-flag ownership reader (see lib/mute_flag.py).  Exported so the real
  // decision/restore path can be driven against a live CDP browser by
  // tests/e2e_stale_mute.mjs.
  evaluateMuteFlag,
  restoreLocalPageLifecycleAfterReap,
};

if (process.env.SOREN_LOCAL_CONTROLLER_IMPORT_ONLY !== '1') {
  runLocalController().catch((e) => {
    try { console.error('[BRIDGE-FATAL] runLocalController rejected: ' + ((e && (e.stack || e.message)) || e)); } catch {}
    const _f = setTimeout(() => process.exit(1), 3000);
    if (_f.unref) _f.unref();
    process.exit(1);
  });
}
