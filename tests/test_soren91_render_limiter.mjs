import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const source = readFileSync(new URL('../soren91/main.mjs', import.meta.url), 'utf8');

test('soren91 installs the shared animation-frame limiter before game navigation', () => {
  assert.match(source, /import \{ installAnimationFrameLimit \} from '\.\.\/browser_frame_limiter\.mjs';/);
  assert.match(source, /const GAME_RENDER_FPS_LIMIT = \(\(\) => \{/);
  assert.match(source, /process\.env\.SOREN_GAME_RENDER_FPS \?\? fallback/);
  assert.match(source, /Math\.min\(60, Math\.max\(15, Math\.round\(parsed\)\)\)/);
  assert.match(source, /await page\.addInitScript\(installAnimationFrameLimit, \{ renderFps: GAME_RENDER_FPS_LIMIT \}\)/);

  const initialInstall = source.indexOf('await installRenderFrameLimiter(gamePage);');
  const initialRoute = source.indexOf("await gamePage.route('**/*play.unityroom.com/**'", initialInstall);
  assert.ok(initialInstall > 0 && initialRoute > initialInstall);

  const retryInstall = source.indexOf('await installRenderFrameLimiter(retryPage);');
  const retryRoute = source.indexOf("await retryPage.route('**/*play.unityroom.com/**'", retryInstall);
  const retryGoto = source.indexOf('await retryPage.goto(gameUrl', retryRoute);
  assert.ok(retryInstall > 0 && retryRoute > retryInstall && retryGoto > retryRoute);
});

test('soren91 render limiter keeps linux enabled and macos compatibility defaults', () => {
  const constantStart = source.indexOf('const GAME_RENDER_FPS_LIMIT = (() => {');
  const constantEnd = source.indexOf('})();', constantStart);
  assert.ok(constantStart > 0 && constantEnd > constantStart);
  const constant = source.slice(constantStart, constantEnd);
  assert.match(constant, /process\.platform === 'linux' \? 30 : 0/);
  assert.match(constant, /if \(!Number\.isFinite\(parsed\) \|\| parsed <= 0\) return 0;/);
  const helperStart = source.indexOf('async function installRenderFrameLimiter(page) {');
  const helperEnd = source.indexOf('\n}\n', helperStart);
  const helper = source.slice(helperStart, helperEnd);
  assert.match(helper, /if \(GAME_RENDER_FPS_LIMIT <= 0\) return;/);
});
