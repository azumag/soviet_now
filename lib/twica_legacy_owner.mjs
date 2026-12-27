// lib/twica_legacy_owner.mjs — ADR 0006 delegation facade.
// Canonical implementation: docich lib/twica_legacy_owner.cjs.
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);

let cachedRoot = null;
let cachedDelegate = null;
let cachedError = null;

function delegationFailure() {
  return new Error('twica_legacy_owner.mjs: docich delegation target unavailable or failed validation; local implementation removed (ADR 0006)');
}

function loadTwicaLegacyOwnerDelegate(rootOverride) {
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
    const candidate = path.join(root, 'lib', 'twica_legacy_owner.cjs');
    if (!fs.statSync(candidate).isFile()) throw cachedError;
    const resolved = fs.realpathSync(candidate);
    const rootPrefix = root.endsWith(path.sep) ? root : `${root}${path.sep}`;
    if (!resolved.startsWith(rootPrefix)) throw cachedError;
    const delegate = require(resolved);
    if (!delegate
        || delegate.DEFAULT_TWICA_STATE_DIR !== '/home/ubuntu/docich/run/twica-common'
        || typeof delegate.readLegacyPolicy !== 'function'
        || typeof delegate.reconcileLegacyFrame !== 'function'
        || typeof delegate.installTwicaLegacyOwner !== 'function') {
      throw cachedError;
    }
    cachedDelegate = delegate;
    cachedError = null;
    return cachedDelegate;
  } catch {
    throw cachedError;
  }
}

// Deployment-fixed state path. The delegation regression compares it with the
// canonical export so the duplicated public constant cannot drift silently.
export const DEFAULT_TWICA_STATE_DIR = '/home/ubuntu/docich/run/twica-common';

export function readLegacyPolicy(directory, previouslyManaged = false) {
  return loadTwicaLegacyOwnerDelegate().readLegacyPolicy(directory, previouslyManaged);
}

export function reconcileLegacyFrame(payload) {
  return loadTwicaLegacyOwnerDelegate().reconcileLegacyFrame(payload);
}

// installTwicaLegacyOwner delegates the whole owner before page.evaluate is
// reached, but keep direct serialization of this export browser-safe as well:
// Playwright serializes the function object rather than invoking it in Node.
Object.defineProperty(reconcileLegacyFrame, 'toString', {
  value() {
    return loadTwicaLegacyOwnerDelegate().reconcileLegacyFrame.toString();
  },
  writable: true,
  configurable: true,
});

export async function installTwicaLegacyOwner(page, item, options = {}) {
  return loadTwicaLegacyOwnerDelegate(options?.docichRoot).installTwicaLegacyOwner(page, item, options);
}
