#!/usr/bin/env node
// tools/pip_control.mjs — ADR 0009 段階 3: yield PiP の制御 CLI。
//
//   node tools/pip_control.mjs enter "320x180 @ (960,540)"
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
  pipEnter,
  pipExit,
  pipPark,
  PIP_STYLE_ID,
  DEFAULT_RESTORE_RECT,
  DEFAULT_PIP_RECT,
} from '../lib/pip_control.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.join(HERE, '..');

const CMD = process.argv[2] || 'status';
const DISPLAY = process.env.DISPLAY || ':0';
const CDP_PORT = parseInt(process.env.SOREN_CDP_PORT || '9222', 10);

function cdpEndpoint() {
  try {
    const j = JSON.parse(fs.readFileSync(path.join(ROOT, 'tmp', 'cdp_endpoint.json'), 'utf-8'));
    if (j.url) return j.url;
  } catch { /* fall through */ }
  return `http://localhost:${CDP_PORT}`;
}

function yieldStateFile() {
  return process.env.BROADCAST_YIELD_STATE_FILE || path.join(ROOT, 'tmp', 'state', 'broadcast_yield.json');
}

function readYieldState() {
  try {
    const state = JSON.parse(fs.readFileSync(yieldStateFile(), 'utf-8'));
    if (!state || state.active !== true) return null;
    if (typeof state.expires_at === 'number' && Date.now() / 1000 > state.expires_at) return null;
    return state;
  } catch {
    return null;
  }
}

function restoreRect() {
  // 復帰先フルサイズは環境で上書き可能にする（本番 1280x720 以外の検証用）。
  const parsed = parsePipRect(process.env.SOREN_PIP_RESTORE_RECT || '');
  return parsed || DEFAULT_RESTORE_RECT;
}

async function connectGamePage() {
  const browser = await chromium.connectOverCDP(cdpEndpoint(), { timeout: 8000 });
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
  if (CMD === 'enter') {
    const rect = parsePipRect(process.argv[3] || '');
    if (!rect) {
      console.error(`pip_control: invalid rect "${process.argv[3] || ''}" (例: "320x180 @ (960,540)")`);
      process.exit(2);
    }
    const winId = findGameWindowId({ display: DISPLAY, cdpPort: CDP_PORT });
    let page = null;
    let browser = null;
    try {
      ({ browser, page } = await connectGamePage());
    } catch (err) {
      console.warn(`pip_control: CDP unavailable (${err.message}); window-only enter`);
    }
    const out = await pipEnter({ page, winId, rect, display: DISPLAY });
    if (browser) await browser.close().catch(() => {});
    console.log(JSON.stringify({ action: 'enter', rect, winId, ...out }));
    return;
  }

  if (CMD === 'exit' || CMD === 'ensure') {
    // ensure: yield 状態があるべき姿を決める。exit は無条件のフルサイズ復帰。
    const target = CMD === 'exit' ? { mode: 'fullscreen' } : decidePipTarget(readYieldState());
    const winId = findGameWindowId({ display: DISPLAY, cdpPort: CDP_PORT });
    let page = null;
    let browser = null;
    try {
      ({ browser, page } = await connectGamePage());
    } catch (err) {
      console.warn(`pip_control: CDP unavailable (${err.message}); window-only ${target.mode}`);
    }
    let out;
    if (target.mode === 'pip') {
      out = await pipEnter({ page, winId, rect: target.rect, display: DISPLAY });
    } else if (target.mode === 'hidden') {
      out = await pipPark({ page, winId, display: DISPLAY, restore: restoreRect() });
    } else {
      out = await pipExit({ page, winId, display: DISPLAY, restore: restoreRect() });
    }
    if (browser) await browser.close().catch(() => {});
    console.log(JSON.stringify({ action: CMD, target: target.mode, winId, ...out }));
    return;
  }

  if (CMD === 'status') {
    const state = readYieldState();
    const winId = findGameWindowId({ display: DISPLAY, cdpPort: CDP_PORT });
    let pipCssApplied = null;
    try {
      const { browser, page } = await connectGamePage();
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

  console.error('Usage: pip_control.mjs enter "<WxH @ (x,y)>" | exit | ensure | status');
  process.exit(2);
}

main().catch((err) => {
  console.error(`pip_control: ${err.message}`);
  process.exit(1);
});
