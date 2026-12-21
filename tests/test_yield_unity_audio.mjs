import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

import {
  UNITY_DEFAULT_VOLUME,
  parseUnityVolume,
  unityForegroundVolumes,
  unityRestoreVolumes,
  unityYieldTargets,
} from '../lib/unity_audio_yield.mjs';

const REPO = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const LOCAL = fs.readFileSync(path.join(REPO, 'soviet_local.mjs'), 'utf8');

test('parseUnityVolume keeps off/empty as unset and parses finite numbers', () => {
  assert.equal(parseUnityVolume('off'), null);
  assert.equal(parseUnityVolume(''), null);
  assert.equal(parseUnityVolume(undefined), null);
  assert.equal(parseUnityVolume('0'), 0);
  assert.equal(parseUnityVolume('1.5'), 1.5);
  assert.equal(parseUnityVolume('nope', 2), 2);
});

test('foreground defaults keep SE half volume and leave BGM untouched', () => {
  assert.deepEqual(unityForegroundVolumes({}), { bgm: null, se: 1.5 });
  assert.deepEqual(unityForegroundVolumes({ SOREN_BGM_VOLUME: '0', SOREN_SE_VOLUME: '1.5' }), { bgm: 0, se: 1.5 });
  assert.deepEqual(unityForegroundVolumes({ SOREN_BGM_VOLUME: 'off', SOREN_SE_VOLUME: 'off' }), { bgm: null, se: null });
});

test('yield mutes both Unity BGM and SE to zero and restores foreground values', () => {
  const foreground = unityForegroundVolumes({});
  assert.deepEqual(unityYieldTargets(foreground, true), { bgm: 0, se: 0, muted: true });
  assert.deepEqual(unityYieldTargets(foreground, false), { bgm: null, se: 1.5, muted: false });
  assert.deepEqual(unityRestoreVolumes(foreground), { bgm: UNITY_DEFAULT_VOLUME, se: 1.5 });
  assert.deepEqual(unityRestoreVolumes({ bgm: 0, se: 0 }), { bgm: 0, se: 0 });
});

test('soviet_local mutes Unity audio while yield is active and restores after reload', () => {
  assert.match(LOCAL, /import \{[\s\S]*unityYieldTargets[\s\S]*\} from '\.\/lib\/unity_audio_yield\.mjs'/);
  assert.match(LOCAL, /window\.__sorenYieldAudioMuted/);
  assert.match(LOCAL, /window\.__sorenYieldAudioMutedApplied/);
  assert.match(LOCAL, /function setUnityYieldAudioMuted\(/);
  assert.match(LOCAL, /readBroadcastYieldState\(STARTUP_YIELD_STATE_FILE\) !== null/);
  assert.match(LOCAL, /'SetBGMVolume', 0/);
  assert.match(LOCAL, /'SetSEVolume', 0/);
  assert.match(LOCAL, /installUnityVolumeReapply\(page, \{ yieldMuted: yieldAudioMuted \}\)/);
  assert.match(LOCAL, /YIELD_UNITY_AUDIO_RECHECK_MS/);
  assert.match(LOCAL, /yieldAudioSyncPending/);
});
