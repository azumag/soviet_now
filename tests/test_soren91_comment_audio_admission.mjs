import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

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
