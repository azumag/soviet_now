import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const REPO_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const RUNTIME_EVIDENCE_NAME = 'direct_overlay_runtime_implementation_source.json';
const VALID_SOURCES = new Set(['docich', 'soren-fallback', 'unknown']);

export function directOverlayRuntimeEvidenceFile(env = process.env) {
  const runtimeRoot = env.SOREN_RUNTIME_REPO || env.DOCICH_RUNTIME_REPO || REPO_ROOT;
  return path.join(runtimeRoot, 'tmp', 'state', RUNTIME_EVIDENCE_NAME);
}

// Runtime-start evidence for the migration owner probe. Unlike the deploy
// helper probe, this file is written by the game process that actually loaded
// the owner adapter. It carries only a fixed source enum and timestamp.
export function recordDirectOverlayRuntimeEvidence(source, env = process.env) {
  try {
    const record = directOverlayRuntimeEvidenceFile(env);
    fs.mkdirSync(path.dirname(record), { recursive: true });
    const normalized = VALID_SOURCES.has(source) ? source : 'unknown';
    const temporary = `${record}.tmp.${process.pid}`;
    fs.writeFileSync(temporary, `${JSON.stringify({
      schema_version: 1,
      source: normalized,
      recorded_at: Math.floor(Date.now() / 1000),
    })}\n`);
    fs.renameSync(temporary, record);
    return true;
  } catch {
    return false;
  }
}
