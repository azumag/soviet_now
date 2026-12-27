// lib/twica_overlay_proxy.mjs — ADR 0006 delegation facade.
// Canonical implementation: docich lib/twica_overlay_proxy.cjs.
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);

let cachedRoot = null;
let cachedDelegate = null;
let cachedError = null;

function delegationFailure() {
  return new Error('twica_overlay_proxy.mjs: docich delegation target unavailable or failed validation; local implementation removed (ADR 0006)');
}

function loadTwicaOverlayProxyDelegate(rootOverride) {
  const rootRaw = rootOverride ?? process.env.DOCICH_ROOT ?? '/home/ubuntu/docich';
  if (cachedRoot === rootRaw) {
    if (cachedDelegate) return cachedDelegate;
    throw cachedError;
  }
  cachedRoot = rootRaw;
  cachedDelegate = null;
  cachedError = delegationFailure();
  try {
    if (!rootRaw) throw cachedError;
    const root = fs.realpathSync(rootRaw);
    const candidate = path.join(root, 'lib', 'twica_overlay_proxy.cjs');
    if (!fs.statSync(candidate).isFile()) throw cachedError;
    const resolved = fs.realpathSync(candidate);
    const rootPrefix = root.endsWith(path.sep) ? root : `${root}${path.sep}`;
    if (!resolved.startsWith(rootPrefix)) throw cachedError;
    const delegate = require(resolved);
    if (!delegate
        || typeof delegate.rewriteTwicaOverlayUrl !== 'function'
        || typeof delegate.startTwicaOverlayProxy !== 'function') {
      throw cachedError;
    }
    cachedDelegate = delegate;
    cachedError = null;
    return cachedDelegate;
  } catch {
    throw cachedError;
  }
}

export function rewriteTwicaOverlayUrl(publicUrl, proxyPort, docichRoot) {
  return loadTwicaOverlayProxyDelegate(docichRoot).rewriteTwicaOverlayUrl(publicUrl, proxyPort);
}

export async function startTwicaOverlayProxy(options) {
  return loadTwicaOverlayProxyDelegate(options?.docichRoot).startTwicaOverlayProxy(options);
}
