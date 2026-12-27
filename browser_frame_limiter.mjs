// browser_frame_limiter.mjs - browser frame limiter の docich 委譲 facade。
//
// 実装の正本は docich の lib/browser_frame_limiter.cjs（ADR 0006/0009）。
// 既存 consumer は同期 ESM import なので、dynamic import へ変えず createRequire で
// 正本を同期に読む。委譲先を検証できない場合は暗黙 fallback せず fail-closed にする。

import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);

let cachedRoot = null;
let cachedDelegate = null;
let cachedError = null;

function delegationFailure() {
  return new Error('browser_frame_limiter.mjs: docich delegation target unavailable or failed validation; local implementation removed (ADR 0006)');
}

function loadBrowserFrameLimiterDelegate() {
  const rootRaw = process.env.DOCICH_ROOT ?? '/home/ubuntu/docich';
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
    const candidate = path.join(root, 'lib', 'browser_frame_limiter.cjs');
    if (!fs.statSync(candidate).isFile()) throw cachedError;
    const resolved = fs.realpathSync(candidate);
    const rootPrefix = root.endsWith(path.sep) ? root : `${root}${path.sep}`;
    if (!resolved.startsWith(rootPrefix)) throw cachedError;
    const delegate = require(resolved);
    if (!delegate || typeof delegate.installAnimationFrameLimit !== 'function') {
      throw cachedError;
    }
    cachedDelegate = delegate;
    cachedError = null;
    return cachedDelegate;
  } catch {
    throw cachedError;
  }
}

export function installAnimationFrameLimit(cfg) {
  return loadBrowserFrameLimiterDelegate().installAnimationFrameLimit(cfg);
}

// Playwright addInitScript serializes the function object itself into the
// browser.  A plain facade would serialize this wrapper and then fail in the
// page because loadBrowserFrameLimiterDelegate does not exist there.  Keep the
// wrapper callable in Node, but make string serialization resolve to the
// canonical self-contained browser function.
Object.defineProperty(installAnimationFrameLimit, 'toString', {
  value() {
    return loadBrowserFrameLimiterDelegate().installAnimationFrameLimit.toString();
  },
  writable: true,
  configurable: true,
});
