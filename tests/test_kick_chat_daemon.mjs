#!/usr/bin/env node
// tests/test_kick_chat_daemon.mjs - kick_chat_daemon.mjs の受信処理を、偽の realtime
// サーバに繋いで検証する。外部ネットワークには出ない。

import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import crypto from 'node:crypto';
import { once } from 'node:events';

const REPO_ROOT = path.resolve(import.meta.dirname, '..');
const DAEMON = path.join(REPO_ROOT, 'kick_chat_daemon.mjs');

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const waitFor = async (predicate, timeoutMs = 8000) => {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (predicate()) return true;
    await sleep(50);
  }
  return false;
};

function acceptKey(key) {
  return crypto
    .createHash('sha1')
    .update(key + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11')
    .digest('base64');
}

function encodeTextFrame(text) {
  return encodeFrame(Buffer.from(text, 'utf8'), 1);
}

function encodeFrame(payload, opcode = 1) {
  const len = payload.length;
  let header;
  if (len < 126) {
    header = Buffer.from([0x80 | opcode, len]);
  } else if (len < 65536) {
    header = Buffer.alloc(4);
    header[0] = 0x80 | opcode;
    header[1] = 126;
    header.writeUInt16BE(len, 2);
  } else {
    header = Buffer.alloc(10);
    header[0] = 0x80 | opcode;
    header[1] = 127;
    header.writeBigUInt64BE(BigInt(len), 2);
  }
  return Buffer.concat([header, payload]);
}

function attachClientFrameParser(sock, onText, onClose) {
  let buffer = Buffer.alloc(0);
  let fragments = [];
  let fragmentOpcode = 0;
  sock.on('data', (chunk) => {
    buffer = Buffer.concat([buffer, chunk]);
    for (;;) {
      if (buffer.length < 2) return;
      const b0 = buffer[0];
      const b1 = buffer[1];
      const fin = (b0 & 0x80) !== 0;
      const opcode = b0 & 0x0f;
      const masked = (b1 & 0x80) !== 0;
      let length = b1 & 0x7f;
      let offset = 2;
      if (length === 126) {
        if (buffer.length < offset + 2) return;
        length = buffer.readUInt16BE(offset);
        offset += 2;
      } else if (length === 127) {
        if (buffer.length < offset + 8) return;
        length = Number(buffer.readBigUInt64BE(offset));
        offset += 8;
      }
      const maskLength = masked ? 4 : 0;
      if (buffer.length < offset + maskLength + length) return;
      let payload = buffer.subarray(offset + maskLength, offset + maskLength + length);
      if (masked) {
        const mask = buffer.subarray(offset, offset + 4);
        const unmasked = Buffer.alloc(length);
        for (let i = 0; i < length; i += 1) unmasked[i] = payload[i] ^ mask[i % 4];
        payload = unmasked;
      }
      buffer = buffer.subarray(offset + maskLength + length);

      if (opcode === 8) {
        onClose?.();
        continue;
      }
      if (opcode === 9) {
        sock.write(encodeFrame(payload, 10));
        continue;
      }
      if (opcode === 10) continue;
      if (opcode === 1 || opcode === 2) {
        if (fin) {
          if (opcode === 1) onText(payload.toString('utf8'));
        } else {
          fragmentOpcode = opcode;
          fragments = [payload];
        }
        continue;
      }
      if (opcode === 0) {
        fragments.push(payload);
        if (fin && fragmentOpcode === 1) onText(Buffer.concat(fragments).toString('utf8'));
        if (fin) {
          fragments = [];
          fragmentOpcode = 0;
        }
      }
    }
  });
}

function createRealtimeMock({ onHttp, onWebSocket, onWebSocketMessage }) {
  const server = http.createServer((req, res) => {
    let body = '';
    req.setEncoding('utf8');
    req.on('data', (chunk) => {
      body += chunk;
    });
    req.on('end', () => {
      try {
        onHttp?.(req, res, body);
      } catch (err) {
        res.writeHead(500, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ error: String(err?.message || err) }));
      }
    });
  });
  const sockets = new Set();
  const websockets = [];
  server.on('upgrade', (req, sock) => {
    sockets.add(sock);
    sock.on('close', () => sockets.delete(sock));
    sock.write(
      'HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n' +
        `Sec-WebSocket-Accept: ${acceptKey(req.headers['sec-websocket-key'])}\r\n\r\n`,
    );
    const ws = {
      req,
      socket: sock,
      messages: [],
      send(obj) {
        sock.write(encodeTextFrame(typeof obj === 'string' ? obj : JSON.stringify(obj)));
      },
      close() {
        try {
          sock.write(encodeFrame(Buffer.alloc(0), 8));
          sock.end();
        } catch {
          /* already closed */
        }
      },
    };
    websockets.push(ws);
    attachClientFrameParser(
      sock,
      (text) => {
        ws.messages.push(text);
        onWebSocketMessage?.(ws, text);
      },
      () => {},
    );
    onWebSocket?.(ws);
  });
  return {
    server,
    sockets,
    websockets,
    async listen() {
      await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
      return server.address().port;
    },
    async close() {
      for (const sock of sockets) {
        try {
          sock.destroy();
        } catch {
          /* already closed */
        }
      }
      await new Promise((resolve) => server.close(() => resolve()));
    },
  };
}

function makeWorkDir(label) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), `kick_daemon_test_${label}-`));
  const chatDir = path.join(dir, '.kick_chat');
  fs.mkdirSync(chatDir, { recursive: true });
  return { dir, chatDir, rawLog: path.join(chatDir, 'raw.log') };
}

function startDaemon(chatDir, extraEnv = {}) {
  const child = spawn('node', [DAEMON, 'testslug'], {
    cwd: REPO_ROOT,
    env: {
      ...process.env,
      KICK_CHAT_DIR: chatDir,
      CHAT_INGEST_OVERLAY_NOTIFY: '0',
      KICK_RECONNECT_INITIAL_SEC: '0.2',
      KICK_RECONNECT_MAX_SEC: '1',
      ...extraEnv,
    },
    stdio: ['ignore', 'ignore', 'pipe'],
  });
  child.stderrText = '';
  child.stderr.on('data', (chunk) => {
    child.stderrText += chunk.toString();
  });
  return child;
}

async function stopDaemon(child) {
  if (!child || child.exitCode !== null) return;
  child.kill('SIGTERM');
  const exited = await Promise.race([
    once(child, 'exit').then(() => true),
    sleep(2000).then(() => false),
  ]);
  if (!exited && child.exitCode === null) {
    child.kill('SIGKILL');
    await Promise.race([once(child, 'exit'), sleep(1000)]);
  }
}

function rawLines(rawLog) {
  try {
    return fs.readFileSync(rawLog, 'utf8').split('\n').filter(Boolean);
  } catch {
    return [];
  }
}

function readState(chatDir) {
  return JSON.parse(fs.readFileSync(path.join(chatDir, 'daemon_state.json'), 'utf8'));
}

function pusherChat(id, username, slug, content, channel = 'chatrooms.999.v2') {
  return {
    event: 'App\\Events\\ChatMessageEvent',
    channel,
    data: JSON.stringify({ id, content, sender: { id: `uid-${slug}`, username, slug } }),
  };
}

function centrifugoChat(id, username, slug, content, chatroomId = 999) {
  const event = 'App\\Events\\ChatMessageEvent';
  return {
    push: {
      channel: `chatrooms.${chatroomId}.v2`,
      pub: {
        data: {
          event,
          data: JSON.stringify({ id, content, sender: { id: `uid-${slug}`, username, slug } }),
        },
        tags: { event },
      },
    },
  };
}

async function testPusherOverrideCompatibility() {
  const work = makeWorkDir('pusher_override');
  let mock;
  let child;
  const subscribed = [];
  try {
    mock = createRealtimeMock({
      onWebSocket(ws) {
        ws.send({ event: 'pusher:connection_established', data: JSON.stringify({ socket_id: '1.1', activity_timeout: 120 }) });
      },
      onWebSocketMessage(ws, text) {
        let frame;
        try {
          frame = JSON.parse(text);
        } catch {
          return;
        }
        if (frame.event === 'pusher:subscribe') subscribed.push(frame.data?.channel);
      },
    });
    const port = await mock.listen();
    child = startDaemon(work.chatDir, {
      KICK_CHATROOM_ID: '999',
      KICK_PUSHER_URL_OVERRIDE: `ws://127.0.0.1:${port}/`,
    });

    assert.ok(await waitFor(() => mock.websockets.length > 0), 'daemon should connect to the pusher endpoint');
    assert.ok(await waitFor(() => subscribed.includes('chatrooms.999.v2')), 'daemon should subscribe to the chatroom');
    const socket = mock.websockets[0];
    await sleep(100);

    socket.send(pusherChat('m1', 'viewer1', 'viewer1', 'hello [emote:37226:KEKW] world'));
    // Nothing is sent to Kick, so the channel's own account is the broadcaster
    // commenting, not an echo. Dropping it lost real comments on 2026-08-26.
    socket.send(pusherChat('m2', 'DoCiAI', 'dociai', 'broadcaster comment'));
    socket.send(pusherChat('m1', 'viewer1', 'viewer1', 'hello [emote:37226:KEKW] world'));
    socket.send(pusherChat('m4', 'viewer2', 'viewer2', 'back`tick $(x) ;rm  spaced'));
    // 2026-09-17 に実測した広告スパム。受信段階で落ること。
    socket.send(pusherChat('m5', 'spam1', 'spam1', 'Kick viewbot, follower bot chat bot and more. Save 99% vs typical panels!'));
    socket.send(pusherChat('m6', 'spam2', 'spam2', 'Ad d me on d1s cord'));
    // #425: raw `di$c0rd` sanitizes to `dic0rd`; the filter sees the sanitized
    // form, so this lure must still be dropped and never persisted.
    socket.send(pusherChat('m12', 'spam4', 'spam4', 'Ad d me on di$c0rd'));
    // 2026-09-18 03:16 に実測した同系列の別文面 (末尾が宣伝違いでも先頭一致で落とす)。
    socket.send(pusherChat('m11', 'spam3', 'spam3', 'Kick viewbot, follower bot chat bot and more. Fair pricing, instant!'));
    // 難読化なしの普通の英文や URL はスパム判定しない。
    socket.send(pusherChat('m7', 'viewer3', 'viewer3', 'nice stream, check https://example.com/video'));
    socket.send(pusherChat('m8', 'viewer4', 'viewer4', 'Does this stream have a Discord server?'));
    socket.send(pusherChat('m9', 'viewer5', 'viewer5', 'Discordでゲームの攻略を話しています'));
    socket.send(pusherChat('m10', 'viewer6', 'viewer6', 'These viewbot ads are annoying, please block them.'));

    assert.ok(await waitFor(() => rawLines(work.rawLog).some((line) => line.startsWith('id=m10\t'))), 'normal discussion of Discord and spam should be received');
    await sleep(300);
    const lines = rawLines(work.rawLog);

    assert.equal(lines.length, 7, `expected exactly 7 kept lines, got ${lines.length}: ${JSON.stringify(lines)}`);
    assert.equal(
      lines[0],
      'id=m1\tuser-id=uid-viewer1\tlogin=viewer1\tdisplay=viewer1\tflags=\tviewer1: hello KEKW world',
      'emote markup becomes its bare name and stable identity stays on the same row',
    );
    assert.equal(
      lines[1],
      'id=m2\tuser-id=uid-dociai\tlogin=dociai\tdisplay=DoCiAI\tflags=\tDoCiAI: broadcaster comment',
      "the channel's own account is kept by default",
    );
    assert.equal(
      lines[2],
      'id=m4\tuser-id=uid-viewer2\tlogin=viewer2\tdisplay=viewer2\tflags=\tviewer2: backtick (x) rm spaced',
      'shell metacharacters are stripped and whitespace collapsed',
    );
    assert.equal(lines[3].split('\t').pop(), 'viewer3: nice stream, check https://example.com/video');
    assert.ok(lines.some((l) => l.endsWith('viewer4: Does this stream have a Discord server?')), 'plain Discord question is kept');
    assert.ok(lines.some((l) => l.endsWith('viewer5: Discordでゲームの攻略を話しています')), 'Japanese Discord mention is kept');
    assert.ok(lines.some((l) => l.endsWith('viewer6: These viewbot ads are annoying, please block them.')), 'complaining about viewbot ads is kept');

    // スパム4件は raw.log に現れず、daemon 自身の判断ログに記録される。
    const daemonLog = fs.readFileSync(path.join(work.chatDir, 'daemon.log'), 'utf8');
    assert.ok(/spam dropped \(author=spam1, reason=known-ad-template\)/.test(daemonLog), 'viewbot ad is dropped at ingest with a reason log');
    assert.ok(/spam dropped \(author=spam2, reason=known-ad-template\)/.test(daemonLog), 'obfuscated discord lure is dropped at ingest');
    assert.ok(/spam dropped \(author=spam3, reason=known-ad-template\)/.test(daemonLog), 'viewbot ad variant is dropped too');
    assert.ok(/spam dropped \(author=spam4, reason=known-ad-template\)/.test(daemonLog), 'sanitized di$c0rd lure is dropped at ingest');
    assert.equal(daemonLog.match(/spam dropped/g)?.length ?? 0, 4, 'exactly the four known ad templates are dropped');

    const state = readState(work.chatDir);
    assert.equal(state.provider, 'pusher');
    assert.equal(state.state, 'connected');
    assert.equal(state.chatroom_id, 999);
    assert.ok(state.last_connected_at, 'last_connected_at is recorded');
    assert.ok(state.last_subscribed_at, 'last_subscribed_at is recorded');
    assert.ok(state.last_message_at, 'last_message_at is recorded');
    assert.equal(state.consecutive_connect_failures, 0);
    assert.equal(state.last_error_code, null);
    console.log('  ok - Pusher override compatibility');
  } finally {
    await stopDaemon(child);
    await mock?.close();
    fs.rmSync(work.dir, { recursive: true, force: true });
  }
}

async function testCentrifugoEndToEnd() {
  const work = makeWorkDir('centrifugo');
  let mock;
  let child;
  const apiCalls = { negotiation: [], auth: [] };
  const seen = { origin: null, connectToken: null, subscribeChannel: null, subscribeCount: 0, pong: false, refreshToken: null };
  try {
    mock = createRealtimeMock({
      onHttp(req, res, bodyText) {
        const url = new URL(req.url, 'http://localhost');
        if (req.method === 'GET' && url.pathname === '/api/v2/channels/testslug') {
          res.writeHead(200, { 'Content-Type': 'application/json' });
          res.end(JSON.stringify({ chatroom: { id: 999, chatable_id: 12345 } }));
          return;
        }
        if (req.method === 'POST' && url.pathname === '/api/v1/realtime/channels/12345/chat/connection') {
          const body = JSON.parse(bodyText);
          apiCalls.negotiation.push(body);
          res.writeHead(200, { 'Content-Type': 'application/json' });
          res.end(
            JSON.stringify({
              data: {
                connections: [
                  {
                    provider: 'centrifugo',
                    credentials: { url: `ws://127.0.0.1:${mock.server.address().port}/centrifugo` },
                  },
                ],
                mode: 'websocket',
              },
              message: 'success',
            }),
          );
          return;
        }
        if (req.method === 'POST' && url.pathname === '/api/v1/realtime/auth/connection') {
          apiCalls.auth.push(JSON.parse(bodyText));
          res.writeHead(200, { 'Content-Type': 'application/json' });
          res.end(JSON.stringify({ data: { token: `synthetic-guest-token-${apiCalls.auth.length}` } }));
          return;
        }
        res.writeHead(404, { 'Content-Type': 'application/json' });
        res.end('{}');
      },
      onWebSocketMessage(ws, text) {
        for (const line of text.split('\n')) {
          if (!line) continue;
          if (line === '{}') {
            seen.pong = true;
            continue;
          }
          let command;
          try {
            command = JSON.parse(line);
          } catch {
            continue;
          }
          if (command.connect) {
            seen.connectToken = command.connect.token;
            ws.send({
              id: command.id,
              connect: { client: 'test-client', version: 'test', expires: true, ttl: 2, ping: 25, pong: true },
            });
          } else if (command.subscribe) {
            seen.subscribeChannel = command.subscribe.channel;
            seen.subscribeCount += 1;
            const messageId = `c${seen.subscribeCount}`;
            ws.send({ id: command.id, subscribe: {} });
            setTimeout(() => {
              ws.send('{}');
              ws.send(centrifugoChat(messageId, 'viewerC', 'viewerc', 'hello over centrifugo'));
            }, 60);
          } else if (command.refresh) {
            if (seen.refreshToken === null) seen.refreshToken = command.refresh.token;
            ws.send({ id: command.id, refresh: { expires: true, ttl: 30 } });
          }
        }
      },
    });
    const port = await mock.listen();
    void port;

    child = startDaemon(work.chatDir, {
      KICK_CHANNEL_API_BASE_OVERRIDE: `http://127.0.0.1:${mock.server.address().port}/api/v2/channels`,
      KICK_WEB_API_BASE_OVERRIDE: `http://127.0.0.1:${mock.server.address().port}/api/v1`,
    });

    assert.ok(await waitFor(() => mock.websockets.length > 0), 'daemon should connect to the centrifugo endpoint');
    seen.origin = mock.websockets[0].req.headers.origin;
    assert.ok(
      await waitFor(() => rawLines(work.rawLog).some((line) => line.includes('viewerC: hello over centrifugo'))),
      `Centrifugo publication should reach raw.log; stderr=${child.stderrText}`,
    );
    assert.ok(await waitFor(() => seen.pong), 'client should answer the server ping with {}');
    assert.ok(await waitFor(() => seen.refreshToken !== null, 4000), 'client should refresh the Centrifugo token before TTL expiry');

    assert.equal(apiCalls.negotiation.length, 1);
    assert.deepEqual(apiCalls.negotiation[0].capabilities.accepted_providers, [{ provider: 'centrifugo' }]);
    assert.ok(apiCalls.auth.length >= 2, 'initial auth and refresh auth both call the token endpoint');
    assert.ok(apiCalls.auth.every((call) => call.client_id === apiCalls.negotiation[0].client.id), 'token refresh keeps the same client_id');
    assert.equal(seen.origin, 'https://kick.com');
    assert.equal(seen.connectToken, 'synthetic-guest-token-1');
    assert.equal(seen.refreshToken, 'synthetic-guest-token-2');
    assert.equal(seen.subscribeChannel, 'chatrooms.999.v2');

    mock.websockets[0].send({ push: { channel: 'chatrooms.999.v2', unsub: { code: 2500, reason: 'synthetic resubscribe request' } } });
    assert.ok(await waitFor(() => seen.subscribeCount >= 2, 3000), 'server unsub code 2500 should trigger one resubscribe');
    assert.ok(
      await waitFor(() => rawLines(work.rawLog).filter((line) => line.includes('viewerC: hello over centrifugo')).length >= 2, 3000),
      'chat should resume after the resubscribe',
    );

    const state = readState(work.chatDir);
    assert.equal(state.provider, 'centrifugo');
    assert.equal(state.state, 'connected');
    assert.equal(state.channel_id, 12345);
    assert.equal(state.chatroom_id, 999);
    assert.ok(state.last_connected_at, 'last_connected_at is recorded');
    assert.ok(state.last_subscribed_at, 'last_subscribed_at is recorded');
    assert.ok(state.last_message_at, 'last_message_at is recorded');
    assert.equal(state.consecutive_connect_failures, 0);
    assert.equal(state.last_error_code, null);

    const daemonLog = fs.readFileSync(path.join(work.chatDir, 'daemon.log'), 'utf8');
    assert.equal(daemonLog.includes('synthetic-guest-token'), false, 'guest token must not be logged');
    console.log('  ok - Centrifugo negotiation/auth/connect/subscribe/ping/refresh/resubscribe/message');
  } finally {
    await stopDaemon(child);
    await mock?.close();
    fs.rmSync(work.dir, { recursive: true, force: true });
  }
}

async function testCentrifugoFailureFallsBackToDynamicPusher(failureMode = 'auth') {
  const work = makeWorkDir('dynamic_pusher');
  let mock;
  let child;
  const negotiationProviders = [];
  const authStatuses = [];
  const pusherSubscriptions = [];
  try {
    mock = createRealtimeMock({
      onWebSocket(ws) {
        if (ws.req.url.startsWith('/pusher/')) {
          ws.send({ event: 'pusher:connection_established', data: JSON.stringify({ socket_id: '9.9', activity_timeout: 120 }) });
        }
      },
      onHttp(req, res, bodyText) {
        const url = new URL(req.url, 'http://localhost');
        if (req.method === 'GET' && url.pathname === '/api/v2/channels/testslug') {
          res.writeHead(200, { 'Content-Type': 'application/json' });
          res.end(JSON.stringify({ chatroom: { id: 999, chatable_id: 12345 } }));
          return;
        }
        if (req.method === 'POST' && url.pathname === '/api/v1/realtime/channels/12345/chat/connection') {
          const body = JSON.parse(bodyText);
          const providers = body.capabilities.accepted_providers.map((item) => item.provider);
          negotiationProviders.push(providers);
          res.writeHead(200, { 'Content-Type': 'application/json' });
          if (providers[0] === 'centrifugo') {
            res.end(
              JSON.stringify({
                data: {
                  connections: [
                    { provider: 'centrifugo', credentials: { url: `ws://127.0.0.1:${mock.server.address().port}/centrifugo` } },
                  ],
                },
              }),
            );
          } else {
            res.end(
              JSON.stringify({
                data: {
                  connections: [{ provider: 'pusher', credentials: { app_key: 'synthetic-app-key', cluster: 'local' } }],
                },
              }),
            );
          }
          return;
        }
        if (req.method === 'POST' && url.pathname === '/api/v1/realtime/auth/connection') {
          if (failureMode === 'auth') {
            authStatuses.push(500);
            res.writeHead(500, { 'Content-Type': 'application/json' });
            res.end(JSON.stringify({ error: 'synthetic auth failure' }));
          } else {
            authStatuses.push(200);
            res.writeHead(200, { 'Content-Type': 'application/json' });
            res.end(JSON.stringify({ data: { token: 'synthetic-centrifugo-token' } }));
          }
          return;
        }
        res.writeHead(404, { 'Content-Type': 'application/json' });
        res.end('{}');
      },
      onWebSocketMessage(ws, text) {
        let frame;
        try {
          frame = JSON.parse(text);
        } catch {
          return;
        }
        if (frame.connect && failureMode === 'subscribe') {
          ws.send({ id: frame.id, connect: { client: 'test-client', expires: false, ping: 25, pong: true } });
          return;
        }
        if (frame.subscribe && failureMode === 'subscribe') {
          ws.send({ id: frame.id, error: { code: 109, message: 'synthetic subscribe token expiry', temporary: true } });
          return;
        }
        if (frame.event === 'pusher:subscribe') {
          pusherSubscriptions.push({ channel: frame.data?.channel, path: ws.req.url });
          ws.send(pusherChat('p1', 'viewerP', 'viewerp', 'dynamic pusher fallback works'));
        }
      },
    });
    const port = await mock.listen();

    child = startDaemon(work.chatDir, {
      KICK_CHANNEL_API_BASE_OVERRIDE: `http://127.0.0.1:${port}/api/v2/channels`,
      KICK_WEB_API_BASE_OVERRIDE: `http://127.0.0.1:${port}/api/v1`,
      KICK_PUSHER_WS_URL_TEMPLATE: `ws://127.0.0.1:${port}/pusher/{cluster}/{app_key}`,
    });

    assert.ok(
      await waitFor(() => rawLines(work.rawLog).some((line) => line.includes('viewerP: dynamic pusher fallback works'))),
      `dynamic Pusher fallback should receive chat; stderr=${child.stderrText}`,
    );

    assert.deepEqual(negotiationProviders.slice(0, 2), [['centrifugo'], ['pusher']]);
    assert.equal(authStatuses.length, 1);
    assert.equal(authStatuses[0], failureMode === 'auth' ? 500 : 200);
    assert.equal(pusherSubscriptions.length, 1);
    assert.equal(pusherSubscriptions[0].channel, 'chatrooms.999.v2');
    assert.ok(pusherSubscriptions[0].path.includes('/pusher/local/synthetic-app-key'), 'dynamic app_key/cluster are used in the websocket URL');

    const state = readState(work.chatDir);
    assert.equal(state.provider, 'pusher');
    assert.equal(state.state, 'connected');
    assert.ok(state.last_connected_at);
    assert.ok(state.last_subscribed_at);
    assert.ok(state.last_message_at);
    assert.equal(state.consecutive_connect_failures, 0);
    assert.equal(state.last_error_code, null);
    const daemonLog = fs.readFileSync(path.join(work.chatDir, 'daemon.log'), 'utf8');
    assert.ok(daemonLog.includes('Pusher dynamic fallback'), 'fallback is explicitly logged');
    console.log(`  ok - Centrifugo ${failureMode} failure falls back to dynamic Pusher`);
  } finally {
    await stopDaemon(child);
    await mock?.close();
    fs.rmSync(work.dir, { recursive: true, force: true });
  }
}

async function testPusherAuthErrorClassification() {
  const work = makeWorkDir('pusher_auth_error');
  let mock;
  let child;
  try {
    mock = createRealtimeMock({
      onWebSocket(ws) {
        ws.send({ event: 'pusher:connection_established', data: JSON.stringify({ socket_id: '4.4', activity_timeout: 120 }) });
      },
      onWebSocketMessage(ws, text) {
        let frame;
        try {
          frame = JSON.parse(text);
        } catch {
          return;
        }
        if (frame.event === 'pusher:subscribe' && !ws.errorSent) {
          ws.errorSent = true;
          setTimeout(() => {
            ws.send({ event: 'pusher:error', data: JSON.stringify({ code: 4001, message: 'synthetic app key rejected' }) });
          }, 30);
        }
      },
    });
    const port = await mock.listen();
    child = startDaemon(work.chatDir, {
      KICK_CHATROOM_ID: '999',
      KICK_PUSHER_URL_OVERRIDE: `ws://127.0.0.1:${port}/`,
    });

    const degradedState = () => {
      try {
        const state = readState(work.chatDir);
        return state.state === 'reconnecting' && state.last_error_code === 4001;
      } catch {
        return false;
      }
    };
    assert.ok(await waitFor(degradedState), `4001 should be recorded in daemon_state; stderr=${child.stderrText}`);
    const state = readState(work.chatDir);
    assert.equal(state.provider, 'pusher');
    assert.ok(state.consecutive_connect_failures >= 1, 'auth failure increments consecutive_connect_failures');
    const daemonLog = fs.readFileSync(path.join(work.chatDir, 'daemon.log'), 'utf8');
    assert.ok(
      /upstream\/auth error \(provider=pusher, code=4001\)/.test(daemonLog),
      '4001 is explicitly classified as upstream/auth',
    );
    console.log('  ok - Pusher 4001 upstream/auth classification');
  } finally {
    await stopDaemon(child);
    await mock?.close();
    fs.rmSync(work.dir, { recursive: true, force: true });
  }
}

function writeMonitorState(chatDir, stateSinceIso) {
  fs.writeFileSync(path.join(chatDir, 'daemon.pid'), `${process.pid}\n`);
  fs.writeFileSync(path.join(chatDir, 'raw.log'), '');
  fs.writeFileSync(path.join(chatDir, 'last_offset'), '0\n');
  fs.writeFileSync(
    path.join(chatDir, 'daemon_state.json'),
    JSON.stringify(
      {
        slug: 'testslug',
        pid: process.pid,
        state: 'reconnecting',
        state_since: stateSinceIso,
        updated_at: stateSinceIso,
        provider: 'centrifugo',
        chatroom_id: 999,
        channel_id: 12345,
        last_connected_at: null,
        last_subscribed_at: null,
        last_message_at: null,
        consecutive_connect_failures: 4,
        last_error_code: 4001,
      },
      null,
      1,
    ) + '\n',
  );
}

function testDegradedMonitoring() {
  const work = makeWorkDir('monitoring');
  try {
    const old = new Date(Date.now() - 10 * 60 * 1000).toISOString();
    writeMonitorState(work.chatDir, old);
    const env = {
      ...process.env,
      KICK_CHAT_DIR: work.chatDir,
      KICK_CHAT_DEGRADED_AFTER_SEC: '180',
      KICK_CHAT_ENABLED: '1',
    };
    const status = spawnSync('bash', ['./kick_chat.sh', 'status'], {
      cwd: REPO_ROOT,
      env,
      encoding: 'utf8',
      timeout: 10000,
    });
    assert.equal(status.status, 0, status.stderr);
    assert.ok(status.stdout.includes('health=DEGRADED'), `kick_chat.sh status should report DEGRADED: ${status.stdout}`);
    assert.ok(status.stdout.includes('state=reconnecting'), 'status includes daemon_state state');
    assert.ok(status.stdout.includes('provider=centrifugo'), 'status includes provider');

    const zshProbe = spawnSync('zsh', ['-c', 'print ok'], { encoding: 'utf8' });
    if (zshProbe.status === 0) {
      const show = spawnSync('zsh', ['./show_status.sh', '--once'], {
        cwd: REPO_ROOT,
        env,
        encoding: 'utf8',
        timeout: 10000,
      });
      assert.equal(show.status, 0, show.stderr);
      const kickSection = show.stdout.split('KICK')[1]?.split('ROLLBACKS')[0] || '';
      assert.ok(kickSection.includes('DEGRADED'), `show_status Kick section should report DEGRADED: ${kickSection}`);
      assert.ok(kickSection.includes('err=4001'), `show_status Kick section should include the last upstream error: ${kickSection}`);
    } else {
      console.log('  note - zsh unavailable; show_status.sh execution check skipped');
    }

    const recent = new Date(Date.now() - 10 * 1000).toISOString();
    writeMonitorState(work.chatDir, recent);
    const fresh = spawnSync('bash', ['./kick_chat.sh', 'status'], {
      cwd: REPO_ROOT,
      env,
      encoding: 'utf8',
      timeout: 10000,
    });
    assert.equal(fresh.status, 0, fresh.stderr);
    assert.ok(!fresh.stdout.includes('health=DEGRADED'), 'short reconnecting state is not yet DEGRADED');
    assert.ok(fresh.stdout.includes('health=CONNECTING'), 'short reconnecting state remains CONNECTING');
    console.log('  ok - daemon_state DEGRADED monitoring in kick_chat.sh/show_status.sh');
  } finally {
    fs.rmSync(work.dir, { recursive: true, force: true });
  }
}

async function main() {
  await testPusherOverrideCompatibility();
  await testCentrifugoEndToEnd();
  await testCentrifugoFailureFallsBackToDynamicPusher('auth');
  await testCentrifugoFailureFallsBackToDynamicPusher('subscribe');
  await testPusherAuthErrorClassification();
  testDegradedMonitoring();
  console.log('kick_chat_daemon: all checks passed (6 scenarios)');
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
