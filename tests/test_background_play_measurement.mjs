// tests/test_background_play_measurement.mjs — structural checks for the
// stage-1 measurement harness. The harness itself is an integration tool that
// boots Xvfb/chromium; these tests pin its static contract (syntax validity,
// workload page structure, isolation discipline) without launching anything.

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const REPO = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const HARNESS = path.join(REPO, 'tools', 'background_play_measurement.mjs');
const WORKLOAD = path.join(REPO, 'tools', 'bp_workload', 'index.html');

test('harness parses as valid ESM', () => {
  execFileSync(process.execPath, ['--check', HARNESS]);
});

test('workload page exposes the measurement contract', () => {
  const html = fs.readFileSync(WORKLOAD, 'utf8');
  // rAF-driven render stats the harness probes
  assert.match(html, /__workloadStats/);
  // backing store size is parameterized (SOREN_GAME_INTERNAL_SIZE emulation)
  assert.match(html, /params\.get\('w'\)/);
  assert.match(html, /params\.get\('h'\)/);
  // rails exist as hideable non-canvas elements for the PiP probe
  assert.match(html, /id="rail-top"/);
  assert.match(html, /id="rail-side"/);
  // canvas carries the unity-canvas id used by production-style DOM probes
  assert.match(html, /id="unity-canvas"/);
});

test('harness isolates itself from production', () => {
  const src = fs.readFileSync(HARNESS, 'utf8');
  // own Xvfb display, own profile, loopback workload server only
  assert.match(src, /Xvfb/);
  assert.match(src, /bp-measure-profile/);
  // mentions in comments are fine; what must not appear is invocation
  assert.doesNotMatch(src, /execFileSync\('systemctl'|spawn\('systemctl'|writeFileSync\([^)]*\.env/);
  // production game lifecycle/control surfaces must not appear
  assert.doesNotMatch(src, /game_lifecycle_control/);
});

test('harness uses the production frame limiter for fps variants', () => {
  const src = fs.readFileSync(HARNESS, 'utf8');
  assert.match(src, /import \{ installAnimationFrameLimit \} from '\.\.\/browser_frame_limiter\.mjs'/);
});
