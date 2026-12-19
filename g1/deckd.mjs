#!/usr/bin/env node
/**
 * deckd — the engine.
 *
 * Runs inside Termux on the phone. Holds a persistent shell, executes commands
 * sent over WebSocket, and streams stdout/stderr back line by line so the
 * glasses can render output as it arrives.
 *
 * Start:  node deckd.mjs
 * Config: deckd.config.json (same directory)
 */

import { WebSocketServer } from 'ws';
import { spawn, execFile } from 'node:child_process';
import { readFileSync, existsSync, writeFileSync } from 'node:fs';
import { randomUUID, randomBytes } from 'node:crypto';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const HERE = dirname(fileURLToPath(import.meta.url));
const CONFIG_PATH = join(HERE, 'deckd.config.json');

const DEFAULTS = {
  port: 8788,   // 8787 is the NEXUS bridge
  host: '127.0.0.1',
  token: '',   // made at first start and saved in deckd.config.json
  shell: process.env.SHELL || '/data/data/com.termux/files/usr/bin/bash',
  cwd: process.env.HOME || '/data/data/com.termux/files/home',
  maxOutputLines: 500,
  commandTimeoutMs: 60_000,
  safeMode: true,
  statsIntervalMs: 5_000,
};

const config = existsSync(CONFIG_PATH)
  ? { ...DEFAULTS, ...JSON.parse(readFileSync(CONFIG_PATH, 'utf8')) }
  : DEFAULTS;

// A whole shell sits behind this token, so it must never be guessable. The
// first start (or an old 'change-me') makes a random one and saves it in
// deckd.config.json; copy it from there into the deck's "Engine token".
if (!config.token || config.token === 'change-me') {
  config.token = randomBytes(18).toString('base64url');
  const saved = existsSync(CONFIG_PATH) ? JSON.parse(readFileSync(CONFIG_PATH, 'utf8')) : {};
  writeFileSync(CONFIG_PATH, JSON.stringify({ ...saved, token: config.token }, null, 2) + '\n', { mode: 0o600 });
  console.log(`deckd: made a new random token and saved it in ${CONFIG_PATH}`);
}

/* ------------------------------------------------------------------ *
 * Safe mode
 *
 * This is your own device and full shell access is the entire point of
 * the deck. Safe mode only catches the handful of patterns that are
 * unrecoverable if fired by a misheard voice command — which is a real
 * risk when the input path is a microphone.
 * ------------------------------------------------------------------ */
const DESTRUCTIVE = [
  /\brm\s+(-[a-zA-Z]*\s+)*-[a-zA-Z]*[rf]/i,
  /\bmkfs(\.|\s)/i,
  /\bdd\s+.*of=\/dev\//i,
  /:\(\)\s*\{.*\}\s*;\s*:/,           // fork bomb
  /\bchmod\s+-R\s+000\s+\//i,
  />\s*\/dev\/(sd|mmcblk|block)/i,
];

function blockedReason(cmd) {
  if (!config.safeMode) return null;
  for (const pattern of DESTRUCTIVE) {
    if (pattern.test(cmd)) return 'safe mode: destructive pattern';
  }
  return null;
}

/* ------------------------------------------------------------------ *
 * Device stats via termux-api
 * ------------------------------------------------------------------ */
function termuxApi(binary, args = []) {
  return new Promise((resolve) => {
    execFile(binary, args, { timeout: 4000 }, (err, stdout) => {
      if (err) return resolve(null);
      try {
        resolve(JSON.parse(stdout));
      } catch {
        resolve(null);
      }
    });
  });
}

/**
 * Probes are one-shot termux-api reads the app asks for by name. Keeping them
 * on an allowlist means the app never sends a raw binary name over the wire.
 */
const PROBES = {
  location: () =>
    termuxApi('termux-location', ['-p', 'gps', '-r', 'last']).then(
      (result) => result ?? termuxApi('termux-location', ['-p', 'network', '-r', 'last']),
    ),
  notifications: () => termuxApi('termux-notification-list'),
  sensors: () => termuxApi('termux-sensor', ['-s', 'accelerometer', '-n', '1']),
  volume: () => termuxApi('termux-volume'),
};

function notify(title, body) {
  return new Promise((resolve) => {
    execFile(
      'termux-notification',
      ['--title', String(title).slice(0, 80), '--content', String(body).slice(0, 200), '--priority', 'high'],
      { timeout: 4000 },
      () => resolve(true),
    );
  });
}

async function collectStats() {
  const [battery, wifi] = await Promise.all([
    termuxApi('termux-battery-status'),
    termuxApi('termux-wifi-connectioninfo'),
  ]);

  const mem = await new Promise((resolve) => {
    execFile('cat', ['/proc/meminfo'], { timeout: 2000 }, (err, stdout) => {
      if (err) return resolve(null);
      const read = (key) => {
        const match = stdout.match(new RegExp(`^${key}:\\s+(\\d+) kB`, 'm'));
        return match ? Number(match[1]) : null;
      };
      const total = read('MemTotal');
      const available = read('MemAvailable');
      resolve(total && available ? { total, available } : null);
    });
  });

  return {
    battery: battery
      ? {
          percentage: battery.percentage,
          status: battery.status,
          temperature: battery.temperature ? Math.round(battery.temperature) : null,
        }
      : null,
    network: wifi
      ? {
          ssid: wifi.ssid && wifi.ssid !== '<unknown ssid>' ? wifi.ssid : null,
          ip: wifi.ip ?? null,
          rssi: wifi.rssi ?? null,
          linkSpeed: wifi.link_speed_mbps ?? null,
        }
      : null,
    memory: mem
      ? {
          usedPct: Math.round(((mem.total - mem.available) / mem.total) * 100),
          totalMb: Math.round(mem.total / 1024),
        }
      : null,
    uptime: Math.round(process.uptime()),
    at: Date.now(),
  };
}

/* ------------------------------------------------------------------ *
 * Server
 * ------------------------------------------------------------------ */
const wss = new WebSocketServer({ port: config.port, host: config.host });
const running = new Map(); // jobId -> ChildProcess

function send(socket, message) {
  if (socket.readyState === 1) socket.send(JSON.stringify(message));
}

function runCommand(socket, jobId, command) {
  const blocked = blockedReason(command);
  if (blocked) {
    send(socket, { type: 'stderr', jobId, line: `deckd: ${blocked}` });
    send(socket, { type: 'exit', jobId, code: 126 });
    return;
  }

  const child = spawn(config.shell, ['-lc', command], {
    cwd: config.cwd,
    env: { ...process.env, TERM: 'dumb', COLUMNS: '48' },
  });

  running.set(jobId, child);
  send(socket, { type: 'started', jobId, command });

  const timeout = setTimeout(() => {
    child.kill('SIGKILL');
    send(socket, { type: 'stderr', jobId, line: 'deckd: timeout' });
  }, config.commandTimeoutMs);

  const pump = (stream, channel) => {
    let buffer = '';
    stream.on('data', (chunk) => {
      buffer += chunk.toString('utf8');
      const parts = buffer.split('\n');
      buffer = parts.pop() ?? '';
      for (const raw of parts) {
        // Strip ANSI escapes — the glasses render plain text only.
        const line = raw.replace(/\x1B\[[0-9;?]*[a-zA-Z]/g, '').replace(/\r/g, '');
        send(socket, { type: channel, jobId, line });
      }
    });
    stream.on('end', () => {
      if (buffer.trim()) send(socket, { type: channel, jobId, line: buffer });
    });
  };

  pump(child.stdout, 'stdout');
  pump(child.stderr, 'stderr');

  child.on('close', (code) => {
    clearTimeout(timeout);
    running.delete(jobId);
    send(socket, { type: 'exit', jobId, code });
  });

  child.on('error', (err) => {
    clearTimeout(timeout);
    running.delete(jobId);
    send(socket, { type: 'stderr', jobId, line: `deckd: ${err.message}` });
    send(socket, { type: 'exit', jobId, code: 1 });
  });
}

wss.on('connection', (socket, request) => {
  const url = new URL(request.url ?? '/', 'http://localhost');
  if (url.searchParams.get('token') !== config.token) {
    send(socket, { type: 'stderr', jobId: null, line: 'deckd: bad token' });
    socket.close(4001, 'unauthorized');
    return;
  }

  send(socket, {
    type: 'hello',
    shell: config.shell,
    cwd: config.cwd,
    safeMode: config.safeMode,
    version: '1.0.0',
  });

  let statsTimer = setInterval(async () => {
    send(socket, { type: 'stats', stats: await collectStats() });
  }, config.statsIntervalMs);

  collectStats().then((stats) => send(socket, { type: 'stats', stats }));

  socket.on('message', (raw) => {
    let message;
    try {
      message = JSON.parse(raw.toString());
    } catch {
      return;
    }

    if (message.type === 'run') {
      runCommand(socket, message.jobId ?? randomUUID(), String(message.command ?? ''));
    }

    if (message.type === 'kill') {
      const child = running.get(message.jobId);
      if (child) child.kill('SIGTERM');
    }

    if (message.type === 'probe') {
      const probe = PROBES[message.probe];
      if (!probe) {
        send(socket, { type: 'probe', probe: message.probe, error: 'unknown probe' });
        return;
      }
      probe().then((data) =>
        send(socket, { type: 'probe', probe: message.probe, data, at: Date.now() }),
      );
    }

    if (message.type === 'notify') {
      notify(message.title ?? 'CYBERDECK', message.body ?? '');
    }

    if (message.type === 'ping') {
      send(socket, { type: 'pong', at: Date.now() });
    }
  });

  socket.on('close', () => {
    clearInterval(statsTimer);
    statsTimer = null;
  });
});

console.log(`deckd listening on ws://${config.host}:${config.port}`);
console.log(`shell: ${config.shell}`);
console.log(`safe mode: ${config.safeMode ? 'on' : 'OFF'}`);
