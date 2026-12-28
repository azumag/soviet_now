import assert from 'node:assert/strict';
import test from 'node:test';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import {
  directOverlayRuntimeEvidenceFile,
  recordDirectOverlayRuntimeEvidence,
} from '../lib/direct_overlay_runtime_evidence.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');

test('runtime evidence writes only the fixed source enum and timestamp', () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'direct-runtime-evidence-'));
  try {
    const env = { SOREN_RUNTIME_REPO: root };
    assert.equal(recordDirectOverlayRuntimeEvidence('docich', env), true);
    const recordFile = directOverlayRuntimeEvidenceFile(env);
    const record = JSON.parse(fs.readFileSync(recordFile, 'utf8'));
    assert.equal(record.schema_version, 1);
    assert.equal(record.source, 'docich');
    assert.equal(Number.isInteger(record.recorded_at), true);
    assert.deepEqual(Object.keys(record).sort(), ['recorded_at', 'schema_version', 'source']);

    assert.equal(recordDirectOverlayRuntimeEvidence('unexpected-free-text', env), true);
    assert.equal(JSON.parse(fs.readFileSync(recordFile, 'utf8')).source, 'unknown');
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test('actual game entrypoints record the selected implementation source', () => {
  const local = fs.readFileSync(path.join(ROOT, 'soviet_local.mjs'), 'utf8');
  const soren91 = fs.readFileSync(path.join(ROOT, 'soren91', 'main.mjs'), 'utf8');
  assert.match(local, /DIRECT_OVERLAY_IMPLEMENTATION_SOURCE/);
  assert.match(soren91, /DIRECT_OVERLAY_IMPLEMENTATION_SOURCE/);
  assert.match(local, /recordDirectOverlayRuntimeEvidence\(DIRECT_OVERLAY_IMPLEMENTATION_SOURCE\)/);
  assert.match(soren91, /recordDirectOverlayRuntimeEvidence\(DIRECT_OVERLAY_IMPLEMENTATION_SOURCE\)/);
});
