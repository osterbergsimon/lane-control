// srt-run: what core/scripts/lane-srt execs (SRT-3, lc-a0jb.11). The pinned srt's own library runs one command under
// the policy, as srt's CLI does (dist/cli.js, the Linux and macOS path), and also appends each violation srt sees
// (network denies from its proxy, write denies from its Linux observer or the macOS log) to a log outside every
// sandbox: srt's CLI keeps them in memory only, and `lane-control sandbox blocked` reads this log.
//
//   node srt-run.mjs <srt package dir> <settings.json> <violations.jsonl> <agent> -- <command> [args...]
//
// Exit: the command's status; 2 when srt refuses (bad settings, missing bwrap): the command never runs unsandboxed.
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { spawn } from 'node:child_process';
import { pathToFileURL } from 'node:url';

const [pkgDir, settingsPath, logPath, agent, sep, ...cmd] = process.argv.slice(2);
if (sep !== '--' || cmd.length === 0) {
  console.error('usage: srt-run.mjs <srt package dir> <settings.json> <violations.jsonl> <agent> -- <command> [args...]');
  process.exit(2);
}
const refuse = (why) => {
  console.error(`lane-srt: refused: ${why} (the agent did not start)`);
  process.exit(2);
};
const lib = (rel) => import(pathToFileURL(path.join(pkgDir, 'dist', rel)).href);

let SandboxManager, loadConfig, quote;
try {
  ({ SandboxManager } = await lib('index.js'));
  ({ loadConfig } = await lib('utils/config-loader.js'));
  ({ quote } = await lib('utils/shell-quote.js'));
} catch (e) {
  refuse(`cannot load srt from ${pkgDir}: ${e.message}`);
}
const loaded = loadConfig(settingsPath);
if (loaded.kind !== 'ok') refuse(`${settingsPath}: ${loaded.reason ?? loaded.kind}`);

fs.mkdirSync(path.dirname(logPath), { recursive: true, mode: 0o700 });
const log = fs.openSync(logPath, 'a', 0o600);
let written = 0;
function record(store) {
  const total = store.getTotalCount();
  const all = store.getViolations();
  const fresh = Math.min(total - written, all.length);
  written = total;
  for (const v of all.slice(all.length - fresh)) {
    const time = v.timestamp instanceof Date ? v.timestamp.toISOString() : new Date().toISOString();
    try {
      fs.writeSync(log, JSON.stringify({ time, agent, line: v.line }) + '\n');
    } catch {
      // a full disk loses a log line, never the agent
    }
  }
}

let child;
const stopEarly = (sig) => process.exit(sig === 'SIGINT' ? 130 : 143);
process.once('SIGINT', stopEarly);
process.once('SIGTERM', stopEarly);
try {
  await SandboxManager.initialize(loaded.config, undefined, true);
} catch (e) {
  refuse(e instanceof Error ? e.message : String(e));
}
const store = SandboxManager.getSandboxViolationStore();
store.subscribe(() => record(store));
let wrapped;
try {
  wrapped = await SandboxManager.wrapWithSandbox(quote(cmd));
} catch (e) {
  refuse(e instanceof Error ? e.message : String(e));
}
process.off('SIGINT', stopEarly);
process.off('SIGTERM', stopEarly);
child = spawn(wrapped, { shell: true, stdio: 'inherit' });
for (const sig of ['SIGINT', 'SIGTERM', 'SIGHUP']) {
  process.on(sig, () => child?.kill(sig));
}
child.on('error', (e) => refuse(`cannot start the sandbox: ${e.message}`));
child.on('exit', (code, signal) => {
  try {
    record(store);
    SandboxManager.cleanupAfterCommand();
  } catch {
    // cleanup is best effort; the status is what matters
  }
  if (signal) process.exit(128 + (os.constants.signals[signal] ?? 1));
  process.exit(code ?? 0);
});
