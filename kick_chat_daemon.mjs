#!/usr/bin/env node
// kick_chat_daemon.mjs - docich canonical Kick chat daemon delegation shim.
//
// 実装の正本は docich の kick_chat_daemon.mjs（ADR 0006）。Node には同一
// プロセスの exec(2) 相当がないため、子プロセスを増やさず canonical module
// を import する。canonical 側は正確な realpath が
// KICK_CHAT_DAEMON_DELEGATED に設定されたときだけ実行を開始する。

import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';

const FAIL_MESSAGE = 'kick_chat_daemon.mjs: docich delegation target unavailable or failed validation; local implementation removed (ADR 0006)';

function realpath(value) {
  try {
    return fs.realpathSync(value);
  } catch {
    return null;
  }
}

function identity(file) {
  try {
    const stat = fs.statSync(file);
    return `${stat.dev}:${stat.ino}`;
  } catch {
    return null;
  }
}

function fail() {
  process.stderr.write(`${FAIL_MESSAGE}\n`);
  process.exit(78);
}

const localFile = realpath(process.argv[1] || '');
if (!localFile) fail();
const localRoot = path.dirname(localFile);
const root = realpath(process.env.DOCICH_ROOT || '/home/ubuntu/docich');
if (!root) fail();
const candidate = path.join(root, 'kick_chat_daemon.mjs');
const resolved = realpath(candidate);
if (!resolved || !resolved.startsWith(`${root}${path.sep}`)) fail();
if (resolved === localFile || identity(resolved) === identity(localFile)) fail();
let source;
try {
  if (!fs.statSync(resolved).isFile()) fail();
  source = fs.readFileSync(resolved, 'utf8');
} catch {
  fail();
}
// docich#8811 より前の同名ファイルや部分的に古い checkout を import すると、
// delegated gate が無く daemon が無言で即終了する。実行前に固定契約を確認し、
// 古い正本では無害な停止へ倒す。
if (!source.includes("DELEGATION_CONTRACT = 'same-process-realpath-v1'")) fail();

process.env.KICK_CHAT_DAEMON_DELEGATED = resolved;
try {
  await import(pathToFileURL(resolved).href);
} catch {
  fail();
}
