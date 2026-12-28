import assert from 'node:assert/strict';
import test from 'node:test';
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const FALLBACK_FILE = path.join(ROOT, 'lib', 'direct_overlay_fallback.mjs');

function probe(docichRoot, overlayEnv = {}) {
  const script = [
    "import {DIRECT_OVERLAY_IMPLEMENTATION_SOURCE,directOverlayIdleHtml,loadDirectOverlayConfig} from './lib/direct_overlay.mjs';",
    `const config=loadDirectOverlayConfig(${JSON.stringify(overlayEnv)});`,
    "process.stdout.write(JSON.stringify({source:DIRECT_OVERLAY_IMPLEMENTATION_SOURCE,idle:directOverlayIdleHtml(),runtimeRepo:config.runtimeRepo}));",
  ].join('');
  const childEnv = { ...process.env, DOCICH_ROOT: docichRoot };
  delete childEnv.SOREN_RUNTIME_REPO;
  delete childEnv.DOCICH_RUNTIME_REPO;
  const result = spawnSync(process.execPath, ['--input-type=module', '-e', script], {
    cwd: ROOT,
    env: childEnv,
    encoding: 'utf8',
    timeout: 12000,
  });
  assert.equal(result.status, 0, result.stderr);
  return JSON.parse(result.stdout);
}

function canonicalModuleSource({ version = 1 } = {}) {
  const fallbackUrl = pathToFileURL(FALLBACK_FILE).href;
  return `export * from ${JSON.stringify(fallbackUrl)};
export const DIRECT_OVERLAY_IMPLEMENTATION_CONTRACT_VERSION = ${version};
export function directOverlayIdleHtml() { return 'canonical-idle'; }
export function loadDirectOverlayConfig(env = {}) { return { runtimeRepo: env.SOREN_RUNTIME_REPO || '' }; }
`;
}

function canonicalModuleMissingIdle() {
  const fallbackUrl = pathToFileURL(FALLBACK_FILE).href;
  return `export {
  DIRECT_OVERLAY_ROUTE,
  DIRECT_OVERLAY_ELEMENT_ID,
  DIRECT_STAGE_ELEMENT_ID,
  DIRECT_OVERLAY_ROUTES,
  stripOverlaySelfRefresh,
  loadDirectStageConfig,
  loadDirectOverlayConfig,
  installDirectGameStage,
  revealStagePanels,
  installInlineDirectBroadcastOverlay,
  directOverlaySurfaceVisible,
  installDirectOverlay
} from ${JSON.stringify(fallbackUrl)};
export const DIRECT_OVERLAY_IMPLEMENTATION_CONTRACT_VERSION = 1;
export const DIRECT_GAME_STAGE_DOM_SOURCE = 'soren-fallback';
export const DIRECT_OVERLAY_BROWSER_INSTALLER_SOURCE = 'soren-fallback';
`;
}

function writeCanonical(root, source) {
  const overlays = path.join(root, 'overlays');
  fs.mkdirSync(overlays, { recursive: true });
  fs.writeFileSync(path.join(overlays, 'direct_overlay.mjs'), source);
}

test('docich direct overlay implementation wins only as a complete versioned surface', () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'docich-direct-owner-'));
  try {
    assert.deepEqual(probe(root), {
      source: 'soren-fallback',
      idle: '<!doctype html><meta charset="utf-8"><style>html,body{margin:0;background:transparent}</style>',
    });

    writeCanonical(root, canonicalModuleSource());
    assert.deepEqual(probe(root), { source: 'docich', idle: 'canonical-idle', runtimeRepo: ROOT });
    assert.equal(probe(root, { SOREN_RUNTIME_REPO: '/explicit-runtime' }).runtimeRepo, '/explicit-runtime');

    writeCanonical(root, canonicalModuleSource({ version: 2 }));
    assert.equal(probe(root).source, 'soren-fallback');

    writeCanonical(root, canonicalModuleMissingIdle());
    assert.equal(probe(root).source, 'soren-fallback');

    writeCanonical(root, 'export const DIRECT_OVERLAY_IMPLEMENTATION_CONTRACT_VERSION = 1;\n');
    assert.equal(probe(root).source, 'soren-fallback');

    writeCanonical(root, 'not valid javascript!');
    assert.equal(probe(root).source, 'soren-fallback');

    writeCanonical(root, 'throw new Error("direct overlay startup failed");');
    assert.equal(probe(root).source, 'soren-fallback');
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});
