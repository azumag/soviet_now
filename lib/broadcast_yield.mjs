// lib/broadcast_yield.mjs - node 側 yield 抑制ゲートの docich 委譲 facade。
//
// 実装の正本は docich の lib/broadcast_yield.cjs（ADR 0006/0009）。
// 既存 consumer は同期 ESM import なので、dynamic import へ変えず createRequire で
// 正本を同期に読む。委譲先を検証できない場合は暗黙 fallback せず fail-closed にする。

import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const DELEGATE_EXPORTS = [
  'broadcastYieldStateFile',
  'broadcastYieldAuditFile',
  'readBroadcastYieldState',
  'broadcastYieldActive',
  'broadcastYieldAudit',
];

let cachedRoot = null;
let cachedDelegate = null;
let cachedError = null;

function delegationFailure() {
  return new Error('lib/broadcast_yield.mjs: docich delegation target unavailable or failed validation; local implementation removed (ADR 0006)');
}

function loadBroadcastYieldDelegate() {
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
    const candidate = path.join(root, 'lib', 'broadcast_yield.cjs');
    if (!fs.statSync(candidate).isFile()) throw cachedError;
    const resolved = fs.realpathSync(candidate);
    const rootPrefix = root.endsWith(path.sep) ? root : `${root}${path.sep}`;
    if (!resolved.startsWith(rootPrefix)) throw cachedError;
    const delegate = require(resolved);
    if (!delegate || DELEGATE_EXPORTS.some((name) => typeof delegate[name] !== 'function')) {
      throw cachedError;
    }
    cachedDelegate = delegate;
    cachedError = null;
    return cachedDelegate;
  } catch {
    throw cachedError;
  }
}

export function broadcastYieldStateFile(env = process.env) {
  return loadBroadcastYieldDelegate().broadcastYieldStateFile(env);
}

export function broadcastYieldAuditFile(env = process.env) {
  return loadBroadcastYieldDelegate().broadcastYieldAuditFile(env);
}

export function readBroadcastYieldState(stateFile = broadcastYieldStateFile(), nowFn = Date.now) {
  return loadBroadcastYieldDelegate().readBroadcastYieldState(stateFile, nowFn);
}

export function broadcastYieldActive(stateFile = broadcastYieldStateFile(), nowFn = Date.now) {
  return loadBroadcastYieldDelegate().broadcastYieldActive(stateFile, nowFn);
}

export function broadcastYieldAudit(component, action, detail = '', auditFile = broadcastYieldAuditFile()) {
  return loadBroadcastYieldDelegate().broadcastYieldAudit(component, action, detail, auditFile);
}
