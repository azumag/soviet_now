import path from 'path';
import { fileURLToPath, pathToFileURL } from 'url';
import * as fallback from './direct_overlay_fallback.mjs';

const REPO_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');

// #3553: production must execute the docich-owned direct-overlay implementation.
// Soviet still carries the previous implementation as a standalone fail-open
// copy because public game launches must not fail when a checkout is used
// outside the docich deployment.  The canonical module is accepted only as a
// complete versioned surface; a partial or incompatible copy never replaces
// individual functions piecemeal.
const REQUIRED_FUNCTIONS = [
  'directOverlayIdleHtml',
  'stripOverlaySelfRefresh',
  'loadDirectStageConfig',
  'loadDirectOverlayConfig',
  'installDirectGameStage',
  'revealStagePanels',
  'installInlineDirectBroadcastOverlay',
  'directOverlaySurfaceVisible',
  'installDirectOverlay',
];

function validDocichImplementation(module) {
  if (!module || module.DIRECT_OVERLAY_IMPLEMENTATION_CONTRACT_VERSION !== 1) return false;
  if (module.DIRECT_OVERLAY_ROUTE !== fallback.DIRECT_OVERLAY_ROUTE) return false;
  if (module.DIRECT_OVERLAY_ELEMENT_ID !== fallback.DIRECT_OVERLAY_ELEMENT_ID) return false;
  if (module.DIRECT_STAGE_ELEMENT_ID !== fallback.DIRECT_STAGE_ELEMENT_ID) return false;
  const routes = module.DIRECT_OVERLAY_ROUTES;
  const fallbackRoutes = fallback.DIRECT_OVERLAY_ROUTES;
  if (!routes || typeof routes !== 'object') return false;
  const routeKeys = Object.keys(fallbackRoutes);
  if (Object.keys(routes).length !== routeKeys.length) return false;
  if (!routeKeys.every((key) => routes[key] === fallbackRoutes[key])) return false;
  if (!REQUIRED_FUNCTIONS.every((key) => typeof module[key] === 'function')) return false;
  return typeof module.DIRECT_GAME_STAGE_DOM_SOURCE === 'string'
    && typeof module.DIRECT_OVERLAY_BROWSER_INSTALLER_SOURCE === 'string';
}

async function loadDocichImplementation() {
  const moduleFile = path.resolve(
    String(process.env.DOCICH_ROOT || '/home/ubuntu/docich'),
    'overlays/direct_overlay.mjs',
  );
  try {
    const module = await import(pathToFileURL(moduleFile).href);
    return validDocichImplementation(module) ? module : null;
  } catch {
    return null;
  }
}

const docichImplementation = await loadDocichImplementation();
const implementation = docichImplementation || fallback;

export const DIRECT_OVERLAY_IMPLEMENTATION_SOURCE = docichImplementation ? 'docich' : 'soren-fallback';
export const DIRECT_OVERLAY_ROUTE = implementation.DIRECT_OVERLAY_ROUTE;
export const DIRECT_OVERLAY_ELEMENT_ID = implementation.DIRECT_OVERLAY_ELEMENT_ID;
export const DIRECT_STAGE_ELEMENT_ID = implementation.DIRECT_STAGE_ELEMENT_ID;
export const DIRECT_OVERLAY_ROUTES = implementation.DIRECT_OVERLAY_ROUTES;
export const DIRECT_GAME_STAGE_DOM_SOURCE = implementation.DIRECT_GAME_STAGE_DOM_SOURCE;
export const DIRECT_OVERLAY_BROWSER_INSTALLER_SOURCE = implementation.DIRECT_OVERLAY_BROWSER_INSTALLER_SOURCE;

export function directOverlayIdleHtml() {
  return implementation.directOverlayIdleHtml();
}

export function stripOverlaySelfRefresh(html) {
  return implementation.stripOverlaySelfRefresh(html);
}

export function loadDirectStageConfig(env = process.env, platform = process.platform) {
  return implementation.loadDirectStageConfig(env, platform);
}

function envWithRuntimeRoot(env) {
  const source = env && typeof env === 'object' ? env : process.env;
  if (source.SOREN_RUNTIME_REPO || source.DOCICH_RUNTIME_REPO) return source;
  // The standalone fallback historically resolves tmp/state relative to this
  // repository.  Preserve the process-level override first, then use this
  // repository when the docich implementation is delegated a sparse adapter/test
  // env instead of the production process env.
  const inherited = process.env.SOREN_RUNTIME_REPO || process.env.DOCICH_RUNTIME_REPO;
  return { ...source, SOREN_RUNTIME_REPO: inherited || REPO_ROOT };
}

export function loadDirectOverlayConfig(env = process.env, platform = process.platform) {
  return implementation.loadDirectOverlayConfig(envWithRuntimeRoot(env), platform);
}

export async function installDirectGameStage(page, config, options = {}) {
  return implementation.installDirectGameStage(page, config, options);
}

export async function revealStagePanels(page, config) {
  return implementation.revealStagePanels(page, config);
}

export async function installInlineDirectBroadcastOverlay(page, config, options = {}) {
  return implementation.installInlineDirectBroadcastOverlay(page, config, options);
}

export function directOverlaySurfaceVisible(item) {
  return implementation.directOverlaySurfaceVisible(item);
}

export async function installDirectOverlay(page, config) {
  return implementation.installDirectOverlay(page, config);
}
