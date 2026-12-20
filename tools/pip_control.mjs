#!/usr/bin/env node
// tools/pip_control.mjs — ADR 0009 段階 3: yield PiP の制御 CLI。
//
//   node tools/pip_control.mjs enter "256x144 @ (992,560)"
//   node tools/pip_control.mjs enter default|small|320p
//   node tools/pip_control.mjs exit
//   node tools/pip_control.mjs ensure     # yield 状態ファイルからあるべき姿へ収束
//   node tools/pip_control.mjs status
//
// broadcast_yield_control.sh から ensure/exit が呼ばれるほか、単体でも検証できる。
// 稼働中のゲーム Chromium に CDP 接続し（screenshot_bridge.mjs と同じ経路）、
// X11 ウィンドウは xdotool/wmctrl で制御する。どちらも掴めない場合は状態だけ
// 報告して非ゼロ終了にはしない（制御経路の失敗で配信本体を止めない）。
//
// 不変条件:
//   - ensure/exit は yield が非活性なら必ずフルサイズへ収束させる。
//   - CDP・ウィンドウの片方だけ掴めた場合も、掴めた側は必ず処理する。

import { chromium } from 'playwright';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import {
  decidePipTarget,
  findGameWindowId,
  parsePipRect,
  resolvePipSizeEnv,
  resolvePipSizeOption,
  pipEnter,
  pipExit,
  pipPark,
  resolveCdpEndpoint,
  PIP_STYLE_ID,
  DEFAULT_RESTORE_RECT,
  DEFAULT_PIP_RECT,
} from '../lib/pip_control.mjs';
import { readBroadcastYieldState } from '../lib/broadcast_yield.mjs';
import { resolveYieldStateFile } from '../lib/yield_startup.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.join(HERE, '..');

const CMD = process.argv[2] || 'status';
const DISPLAY = process.env.DISPLAY || ':0';
const CDP_ENDPOINT_FILE = path.join(ROOT, 'tmp', 'cdp_endpoint.json');

function readCdpEndpoint() {
  let raw = null;
  try {
    raw = fs.readFileSync(CDP_ENDPOINT_FILE, 'utf-8');
  } catch { /* fall through to env/default */ }
  return resolveCdpEndpoint(raw, process.env);
}

function yieldStateFile() {
  return resolveYieldStateFile(ROOT, process.env);
}

function readYieldState() {
  return readBroadcastYieldState(yieldStateFile());
}

function restoreRect() {
  // 復帰先フルサイズは環境で上書き可能にする（本番 1280x720 以外の検証用）。
  const parsed = parsePipRect(process.env.SOREN_PIP_RESTORE_RECT || '');
  return parsed || DEFAULT_RESTORE_RECT;
}

async function connectGamePage(cdpUrl) {
  const browser = await chromium.connectOverCDP(cdpUrl, { timeout: 8000 });
  try {
    const ctx = browser.contexts()[0];
    if (!ctx) throw new Error('no context');
    const pages = ctx.pages();
    const page = pages.find((p) => /localhost:8080/.test(p.url())) || pages[0];
    if (!page) throw new Error('no page');
    return { browser, page };
  } catch (err) {
    await browser.close().catch(() => {});
    throw err;
  }
}

async function main() {
  const { url: cdpUrl, port: cdpPort } = readCdpEndpoint();
  if (CMD === 'enter') {
    // 明示引数はプリセット名（default/small/320p）または WxH@(X,Y) を受理し、
    // 不正・スロット非対応は fail-closed で終了する。無引数は SOREN_PIP_SIZE
    // を解決し、未指定・不正値は default にフォールバックする。
    const rawArg = process.argv[3];
    const resolved = rawArg === undefined || rawArg === ''
      ? resolvePipSizeEnv(process.env)
      : resolvePipSizeOption(rawArg);
    const rect = resolved?.rect || null;
    if (!rect) {
      console.error(`pip_control: invalid rect "${rawArg || ''}" (例: "256x144 @ (992,560)" / small / 320p)`);
      process.exit(2);
    }
    const winId = findGameWindowId({ display: DISPLAY, cdpPort });
    let page = null;
    let browser = null;
    try {
      ({ browser, page } = await connectGamePage(cdpUrl));
    } catch (err) {
      console.warn(`pip_control: CDP unavailable (${err.message}); window-only enter`);
    }
    const out = await pipEnter({ page, winId, rect, display: DISPLAY });
    if (browser) await browser.close().catch(() => {});
    console.log(JSON.stringify({ action: 'enter', rect, preset: resolved.name, winId, ...out }));
    return;
  }

  if (CMD === 'exit' || CMD === 'ensure') {
    // ensure: yield 状態があるべき姿を決める。exit は無条件のフルサイズ復帰。
    const target = CMD === 'exit' ? { mode: 'fullscreen' } : decidePipTarget(readYieldState());
    const winId = findGameWindowId({ display: DISPLAY, cdpPort });
    let page = null;
    let browser = null;
    try {
      ({ browser, page } = await connectGamePage(cdpUrl));
    } catch (err) {
      console.warn(`pip_control: CDP unavailable (${err.message}); window-only ${target.mode}`);
    }
    let out;
    if (target.mode === 'pip') {
      out = await pipEnter({ page, winId, rect: target.rect, display: DISPLAY });
    } else if (target.mode === 'hidden') {
      out = await pipPark({ page, winId, display: DISPLAY });
    } else {
      out = await pipExit({ page, winId, display: DISPLAY, restore: restoreRect() });
    }
    if (browser) await browser.close().catch(() => {});
    console.log(JSON.stringify({ action: CMD, target: target.mode, winId, ...out }));
    return;
  }

  if (CMD === 'status') {
    const state = readYieldState();
    const winId = findGameWindowId({ display: DISPLAY, cdpPort });
    let pipCssApplied = null;
    try {
      const { browser, page } = await connectGamePage(cdpUrl);
      pipCssApplied = await page.evaluate((id) => Boolean(document.getElementById(id)), PIP_STYLE_ID);
      await browser.close().catch(() => {});
    } catch { /* CDP down */ }
    console.log(JSON.stringify({
      yieldActive: Boolean(state),
      pipMode: state?.pip_mode || null,
      pipRect: state?.pip_rect || null,
      target: decidePipTarget(state).mode,
      winId,
      pipCssApplied,
    }));
    return;
  }

  console.error('Usage: pip_control.mjs enter "<WxH @ (x,y)>"|default|small|320p | exit | ensure | status');
  process.exit(2);
}

main().catch((err) => {
  console.error(`pip_control: ${err.message}`);
  process.exit(1);
});
