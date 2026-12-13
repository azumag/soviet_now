/**
 * Shared comment-audio admission for soren91's Node producer.
 *
 * The shell producers in lib/outbound_queue.sh use .enqueue.lock in the shared
 * comment queue and count comment_*.txt/comment_*.playing before publishing.
 * Keep this implementation semantically aligned with that filesystem
 * protocol so a stopped audio worker cannot lead to an unbounded cross-language
 * backlog.
 */

import { randomBytes } from 'crypto';
import {
  existsSync,
  lstatSync,
  mkdirSync,
  readdirSync,
  renameSync,
  rmdirSync,
  rmSync,
  statSync,
  unlinkSync,
  writeFileSync,
} from 'fs';
import { join } from 'path';

const LOCK_WAIT_MS = 5000;
const LOCK_STALE_MS = 30000;
const LOCK_RETRY_MS = 20;

function integerEnv(env, name, fallback) {
  const raw = env[name];
  // Match the shell parser exactly: only an unsigned decimal integer is a
  // valid override; negative or partially numeric values fall back.
  if (raw == null || raw === '' || !/^[0-9]+$/u.test(String(raw))) return fallback;
  return Number.parseInt(raw, 10);
}

function sleepSync(ms) {
  const buffer = new SharedArrayBuffer(4);
  const view = new Int32Array(buffer);
  Atomics.wait(view, 0, 0, ms);
}

export function commentAudioActiveStats(queueDir) {
  let count = 0;
  let bytes = 0;
  let entries = [];
  try {
    entries = readdirSync(queueDir);
  } catch {
    return { count, bytes };
  }
  for (const entry of entries) {
    if (!entry.startsWith('comment_')) continue;
    if (!entry.endsWith('.txt') && !entry.endsWith('.playing')) continue;
    try {
      const stat = lstatSync(join(queueDir, entry));
      if (!stat.isFile()) continue;
      count += 1;
      bytes += stat.size;
    } catch {
      // A concurrently consumed item is no longer part of the active backlog.
    }
  }
  return { count, bytes };
}

export function commentAudioCapacityAdmit(queueDir, messageBytes, env = process.env) {
  const maxCount = integerEnv(env, 'COMMENT_AUDIO_MAX_COUNT', 100);
  const maxBytes = integerEnv(env, 'COMMENT_AUDIO_MAX_BYTES', 262144);
  const high = integerEnv(env, 'COMMENT_AUDIO_HIGH_WATERMARK_PCT', 90);
  const low = Math.min(integerEnv(env, 'COMMENT_AUDIO_LOW_WATERMARK_PCT', 70), high);
  const incomingBytes = Number.isFinite(messageBytes) && messageBytes > 0 ? Math.floor(messageBytes) : 0;
  const { count, bytes } = commentAudioActiveStats(queueDir);

  let countUtil = 0;
  let bytesUtil = 0;
  if (maxCount > 0) {
    if (count + 1 > maxCount) return false;
    countUtil = Math.floor((count * 100) / maxCount);
  }
  if (maxBytes > 0) {
    if (bytes + incomingBytes > maxBytes) return false;
    bytesUtil = Math.floor((bytes * 100) / maxBytes);
  }
  const util = Math.max(countUtil, bytesUtil);
  const marker = join(queueDir, '.capacity_pressure');
  if (existsSync(marker)) {
    if (util <= low) {
      try { rmSync(marker, { force: true }); } catch {}
    } else {
      return false;
    }
  }
  if (util >= high) {
    try { writeFileSync(marker, `${Math.floor(Date.now() / 1000)}\n`); } catch {}
    return false;
  }
  return true;
}

const LOCK_OWNER_PREFIX = '.owner.';
const LOCK_RECOVERY_DIR = '.enqueue.lock.recovering';

function pathIdentity(path) {
  try {
    const stat = statSync(path);
    return `${stat.dev}:${stat.ino}`;
  } catch {
    return null;
  }
}

function newLockOwnerToken() {
  return `${LOCK_OWNER_PREFIX}${process.pid}.${process.hrtime.bigint()}.${randomBytes(6).toString('hex')}`;
}

function recoveryMarkerActive(markerPath) {
  try {
    return Date.now() - statSync(markerPath).mtimeMs <= LOCK_STALE_MS;
  } catch {
    return false;
  }
}

function claimLockRecovery(queueDir) {
  const markerPath = join(queueDir, LOCK_RECOVERY_DIR);
  for (let attempt = 0; attempt < 2; attempt += 1) {
    try {
      mkdirSync(markerPath);
      return markerPath;
    } catch (err) {
      if (err?.code !== 'EEXIST') return null;
    }
    try {
      if (Date.now() - statSync(markerPath).mtimeMs <= LOCK_STALE_MS) return null;
      rmdirSync(markerPath);
    } catch {
      return null;
    }
  }
  return null;
}

function ownerTokens(lockPath) {
  let entries = [];
  try {
    entries = readdirSync(lockPath);
  } catch {
    return [];
  }
  return entries.filter((entry) => {
    if (!entry.startsWith(LOCK_OWNER_PREFIX)) return false;
    try {
      return statSync(join(lockPath, entry)).isFile();
    } catch {
      return false;
    }
  }).sort();
}

function recoverStaleCommentAudioLock(queueDir, lockPath) {
  const markerPath = claimLockRecovery(queueDir);
  if (!markerPath) return;
  let detachedToken = null;
  try {
    try {
      if (Date.now() - statSync(lockPath).mtimeMs <= LOCK_STALE_MS) return;
    } catch {
      return;
    }
    const tokens = ownerTokens(lockPath);
    for (const token of tokens) {
      try {
        if (Date.now() - statSync(join(lockPath, token)).mtimeMs <= LOCK_STALE_MS) return;
      } catch {
        return;
      }
    }
    if (tokens.length > 0) {
      detachedToken = join(queueDir, `.enqueue.owner.${process.pid}.${process.hrtime.bigint()}`);
      try {
        renameSync(join(lockPath, tokens[0]), detachedToken);
      } catch {
        return;
      }
    }
    const quarantine = join(queueDir, `.enqueue.lock.recovered.${process.pid}.${process.hrtime.bigint()}`);
    try {
      renameSync(lockPath, quarantine);
    } catch {
      return;
    }
    rmSync(quarantine, { recursive: true, force: true });
  } finally {
    if (detachedToken) {
      try { unlinkSync(detachedToken); } catch {}
    }
    try { rmdirSync(markerPath); } catch {}
  }
}

function writeLockOwnerToken(lockPath, token) {
  try {
    writeFileSync(join(lockPath, token), `${token}
`, { flag: 'wx', mode: 0o600 });
    return true;
  } catch {
    return false;
  }
}

function discardUnvalidatedLock(lockPath, token, identity) {
  if (pathIdentity(lockPath) !== identity) return;
  try { unlinkSync(join(lockPath, token)); } catch {}
  try { rmdirSync(lockPath); } catch {}
}

function validateNewCommentAudioLock(queueDir, lockPath, token, identity) {
  if (!identity || pathIdentity(lockPath) !== identity) return false;
  let entries = [];
  try {
    entries = readdirSync(lockPath);
  } catch {
    return false;
  }
  if (entries.length !== 1 || entries[0] !== token) return false;
  return !recoveryMarkerActive(join(queueDir, LOCK_RECOVERY_DIR));
}

export function acquireCommentAudioLock(queueDir, waitMs = LOCK_WAIT_MS) {
  const lockPath = join(queueDir, '.enqueue.lock');
  const deadline = Date.now() + waitMs;
  mkdirSync(queueDir, { recursive: true });
  for (;;) {
    let created = false;
    try {
      mkdirSync(lockPath);
      created = true;
    } catch (err) {
      if (err?.code !== 'EEXIST') return null;
    }

    if (created) {
      const identity = pathIdentity(lockPath);
      const token = newLockOwnerToken();
      if (writeLockOwnerToken(lockPath, token) && validateNewCommentAudioLock(queueDir, lockPath, token, identity)) {
        return { path: lockPath, token, identity };
      }
      discardUnvalidatedLock(lockPath, token, identity);
      if (Date.now() >= deadline) return null;
      sleepSync(LOCK_RETRY_MS);
      continue;
    }

    let stale = false;
    try {
      const stat = lstatSync(lockPath);
      stale = Date.now() - stat.mtimeMs > LOCK_STALE_MS;
    } catch {
      continue;
    }
    if (stale) {
      recoverStaleCommentAudioLock(queueDir, lockPath);
      continue;
    }
    if (Date.now() >= deadline) return null;
    sleepSync(LOCK_RETRY_MS);
  }
}

export function releaseCommentAudioLock(lockHandle) {
  if (!lockHandle) return;
  const { path: lockPath, token, identity } = lockHandle;
  if (!lockPath || !token || !identity) return;
  if (pathIdentity(lockPath) !== identity) return;
  if (!existsSync(join(lockPath, token))) return;
  try { unlinkSync(join(lockPath, token)); } catch { return; }
  try { rmdirSync(lockPath); } catch {}
}

/**
 * Run publish() while holding the shared admission lock.
 * Returns "accepted" only after publish() completed; capacity/lock failure is
 * reported as "deferred" and publish() is not called.
 */
export function withCommentAudioAdmission(queueDir, messageBytes, publish, waitMs = LOCK_WAIT_MS) {
  const lockPath = acquireCommentAudioLock(queueDir, waitMs);
  if (!lockPath) return 'deferred';
  try {
    if (!commentAudioCapacityAdmit(queueDir, messageBytes)) return 'deferred';
    publish();
    return 'accepted';
  } finally {
    releaseCommentAudioLock(lockPath);
  }
}
