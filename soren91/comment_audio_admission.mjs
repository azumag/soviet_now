/**
 * Shared comment-audio admission for soren91's Node producer.
 *
 * The shell producers in lib/outbound_queue.sh use .enqueue.lock in the shared
 * comment queue and count comment_*.txt/comment_*.playing before publishing.
 * Keep this implementation semantically aligned with that filesystem
 * protocol so a stopped audio worker cannot lead to an unbounded cross-language
 * backlog.
 */

import {
  existsSync,
  lstatSync,
  mkdirSync,
  readdirSync,
  rmdirSync,
  rmSync,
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

export function acquireCommentAudioLock(queueDir, waitMs = LOCK_WAIT_MS) {
  const lockPath = join(queueDir, '.enqueue.lock');
  const deadline = Date.now() + waitMs;
  mkdirSync(queueDir, { recursive: true });
  for (;;) {
    try {
      mkdirSync(lockPath);
      return lockPath;
    } catch (err) {
      if (err?.code !== 'EEXIST') return null;
    }

    let stale = false;
    try {
      const stat = lstatSync(lockPath);
      stale = Date.now() - stat.mtimeMs > LOCK_STALE_MS;
    } catch {
      continue;
    }
    if (stale) {
      try { rmdirSync(lockPath); } catch {}
      continue;
    }
    if (Date.now() >= deadline) return null;
    sleepSync(LOCK_RETRY_MS);
  }
}

export function releaseCommentAudioLock(lockPath) {
  if (!lockPath) return;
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
