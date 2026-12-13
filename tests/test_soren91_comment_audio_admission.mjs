import test from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, mkdirSync, mkdtempSync, readdirSync, rmdirSync, rmSync, unlinkSync, utimesSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { Worker } from 'node:worker_threads';

import {
  acquireCommentAudioLock,
  commentAudioCapacityAdmit,
  releaseCommentAudioLock,
  withCommentAudioAdmission,
} from '../soren91/comment_audio_admission.mjs';

function tempQueue() {
  const dir = mkdtempSync(join(tmpdir(), 'soren91-audio-admission-'));
  const queue = join(dir, 'comment_queue');
  mkdirSync(queue, { recursive: true });
  return { dir, queue };
}

function cleanup(dir) {
  rmSync(dir, { recursive: true, force: true });
}

test('capacity admission defers a count overflow before publish', () => {
  const { dir, queue } = tempQueue();
  try {
    writeFileSync(join(queue, 'comment_existing.txt'), 'x\n');
    const env = {
      COMMENT_AUDIO_MAX_COUNT: '1',
      COMMENT_AUDIO_HIGH_WATERMARK_PCT: '100',
      COMMENT_AUDIO_LOW_WATERMARK_PCT: '0',
    };
    assert.equal(commentAudioCapacityAdmit(queue, 2, env), false);

    process.env.COMMENT_AUDIO_MAX_COUNT = '1';
    process.env.COMMENT_AUDIO_HIGH_WATERMARK_PCT = '100';
    process.env.COMMENT_AUDIO_LOW_WATERMARK_PCT = '0';
    let published = false;
    const result = withCommentAudioAdmission(queue, 2, () => { published = true; }, 30);
    assert.equal(result, 'deferred');
    assert.equal(published, false);
    assert.equal(readdirSync(queue).filter(name => name.startsWith('comment_')).length, 1);
  } finally {
    delete process.env.COMMENT_AUDIO_MAX_COUNT;
    delete process.env.COMMENT_AUDIO_HIGH_WATERMARK_PCT;
    delete process.env.COMMENT_AUDIO_LOW_WATERMARK_PCT;
    cleanup(dir);
  }
});

test('capacity admission uses payload bytes and publishes inside the shared lock', () => {
  const { dir, queue } = tempQueue();
  try {
    writeFileSync(join(queue, 'comment_existing.txt'), '12\n');
    const env = {
      COMMENT_AUDIO_MAX_BYTES: '4',
      COMMENT_AUDIO_HIGH_WATERMARK_PCT: '100',
      COMMENT_AUDIO_LOW_WATERMARK_PCT: '0',
    };
    assert.equal(commentAudioCapacityAdmit(queue, 2, env), false);
    assert.equal(commentAudioCapacityAdmit(queue, 0, env), true);

    process.env.COMMENT_AUDIO_MAX_COUNT = '10';
    process.env.COMMENT_AUDIO_MAX_BYTES = '100';
    process.env.COMMENT_AUDIO_HIGH_WATERMARK_PCT = '100';
    process.env.COMMENT_AUDIO_LOW_WATERMARK_PCT = '0';
    const result = withCommentAudioAdmission(queue, 2, () => {
      writeFileSync(join(queue, 'comment_new.txt'), 'n\n');
    });
    assert.equal(result, 'accepted');
    assert.equal(readdirSync(queue).includes('comment_new.txt'), true);
    assert.equal(readdirSync(queue).includes('.enqueue.lock'), false);
  } finally {
    delete process.env.COMMENT_AUDIO_MAX_COUNT;
    delete process.env.COMMENT_AUDIO_MAX_BYTES;
    delete process.env.COMMENT_AUDIO_HIGH_WATERMARK_PCT;
    delete process.env.COMMENT_AUDIO_LOW_WATERMARK_PCT;
    cleanup(dir);
  }
});

test('an existing shell-compatible .enqueue.lock defers publication', () => {
  const { dir, queue } = tempQueue();
  try {
    const lock = acquireCommentAudioLock(queue, 50);
    assert.ok(lock);
    let published = false;
    const result = withCommentAudioAdmission(queue, 2, () => { published = true; }, 30);
    assert.equal(result, 'deferred');
    assert.equal(published, false);
    releaseCommentAudioLock(lock);

    const accepted = withCommentAudioAdmission(queue, 2, () => { published = true; });
    assert.equal(accepted, 'accepted');
    assert.equal(published, true);
  } finally {
    cleanup(dir);
  }
});


test('release after owner-token loss does not remove a recreated lock', () => {
  const { dir, queue } = tempQueue();
  try {
    const handle = acquireCommentAudioLock(queue, 50);
    assert.ok(handle);
    unlinkSync(join(handle.path, handle.token));
    rmdirSync(handle.path);
    mkdirSync(handle.path);
    releaseCommentAudioLock(handle);
    assert.equal(existsSync(handle.path), true);
    rmdirSync(handle.path);
  } finally {
    cleanup(dir);
  }
});

test('a fresh tokenless lock is not treated as stale', () => {
  const { dir, queue } = tempQueue();
  try {
    const lockPath = join(queue, '.enqueue.lock');
    mkdirSync(lockPath);
    assert.equal(acquireCommentAudioLock(queue, 30), null);
    assert.equal(existsSync(lockPath), true);
  } finally {
    cleanup(dir);
  }
});

test('stale tokenized lock recovery permits a new owner', () => {
  const { dir, queue } = tempQueue();
  try {
    const lockPath = join(queue, '.enqueue.lock');
    mkdirSync(lockPath);
    writeFileSync(join(lockPath, '.owner.stale'), 'stale\n');
    const old = new Date(Date.now() - 60000);
    utimesSync(join(lockPath, '.owner.stale'), old, old);
    utimesSync(lockPath, old, old);
    const handle = acquireCommentAudioLock(queue, 500);
    assert.ok(handle);
    assert.notEqual(handle.token, '.owner.stale');
    releaseCommentAudioLock(handle);
    assert.equal(existsSync(lockPath), false);
  } finally {
    cleanup(dir);
  }
});

function workerResult(worker) {
  return new Promise((resolve, reject) => {
    worker.once('message', resolve);
    worker.once('error', reject);
    worker.once('exit', (code) => {
      if (code !== 0) reject(new Error(`worker exited with ${code}`));
    });
  });
}

test('stale lock recovery never overlaps Node critical sections', async () => {
  const { dir, queue } = tempQueue();
  try {
    const lockPath = join(queue, '.enqueue.lock');
    mkdirSync(lockPath);
    const old = new Date(Date.now() - 60000);
    utimesSync(lockPath, old, old);
    const shared = new SharedArrayBuffer(4);
    const moduleUrl = new URL('../soren91/comment_audio_admission.mjs', import.meta.url).href;
    const workerPath = join(dir, 'lock-worker.mjs');
    writeFileSync(workerPath, `
import { parentPort, workerData } from 'node:worker_threads';
const admission = await import(workerData.moduleUrl);
const active = new Int32Array(workerData.shared);
function sleepSync(ms) {
  const buffer = new SharedArrayBuffer(4);
  const view = new Int32Array(buffer);
  Atomics.wait(view, 0, 0, ms);
}
while (Date.now() < workerData.startAt) {}
let maxActive = 0;
let acquired = 0;
for (let round = 0; round < workerData.rounds; round += 1) {
  const handle = admission.acquireCommentAudioLock(workerData.queueDir, 5000);
  if (!handle) continue;
  acquired += 1;
  const current = Atomics.add(active, 0, 1) + 1;
  maxActive = Math.max(maxActive, current);
  sleepSync(30);
  Atomics.sub(active, 0, 1);
  admission.releaseCommentAudioLock(handle);
}
parentPort.postMessage({ maxActive, acquired });
`);
    const startAt = Date.now() + 100;
    const workers = Array.from({ length: 6 }, () => new Worker(workerPath, {
      workerData: {
        queueDir: queue,
        shared,
        startAt,
        rounds: 2,
        moduleUrl,
      },
    }));
    const results = await Promise.all(workers.map(workerResult));
    assert.equal(results.reduce((total, result) => total + result.acquired, 0), 12);
    assert.deepEqual(results.map((result) => result.maxActive), [1, 1, 1, 1, 1, 1]);
  } finally {
    cleanup(dir);
  }
});
