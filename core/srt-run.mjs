// srt-run: what core/scripts/lane-srt execs (SRT-3, lc-a0jb.11). The pinned srt's own library runs one command under
// the policy, as srt's CLI does (dist/cli.js, the Linux and macOS path), and also appends each violation srt sees
// (network denies from its proxy, write denies from its Linux observer or the macOS log) to a log outside every
// sandbox: srt's CLI keeps them in memory only, and `lane-control sandbox blocked` reads this log.
//
//   node srt-run.mjs <srt package dir> <settings.json> <violations.jsonl> <agent> -- <command> [args...]
//
// Exit: the command's status; 2 when srt refuses (bad settings, missing bwrap): the command never runs unsandboxed.
//
// LANE_SRT_HELPERS (TCM7, core/srthelpers.py): where to record the helpers srt started for this run (its socat
// bridges: the children this process gained while srt initialized, never one it had before, such as a job a wrapper
// started before it exec'd lane-srt), so that a watcher and the next lane-srt start stop them if this process is
// killed before it can. Taken out of the environment before the command starts.
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { spawn } from 'node:child_process';
import { pathToFileURL } from 'node:url';

const [pkgDir, settingsPath, logPath, agent, sep, ...cmd] = process.argv.slice(2);
const helpersPath = process.env.LANE_SRT_HELPERS;
delete process.env.LANE_SRT_HELPERS;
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

// Linux /proc/<pid>/stat: state, parent, start time (clock ticks since boot) and name; null when gone.
function procStat(pid) {
  let s;
  try {
    s = fs.readFileSync(`/proc/${pid}/stat`, 'latin1');
  } catch {
    return null;
  }
  const rp = s.lastIndexOf(')');
  const f = s.slice(rp + 2).split(' ');
  return { state: f[0], ppid: Number(f[1]), start: Number(f[19]), comm: s.slice(s.indexOf('(') + 1, rp) };
}

// This process's running children now, each as `<pid>:<start time>` (a pid alone may have been reused since).
function children() {
  const out = new Map();
  if (process.platform !== 'linux') return out;
  try {
    for (const d of fs.readdirSync('/proc')) {
      if (!/^[0-9]+$/.test(d)) continue;
      const st = procStat(d);
      if (st && st.ppid === process.pid && st.state !== 'Z') out.set(`${d}:${st.start}`, st);
    }
  } catch {
    // no /proc: nothing recorded
  }
  return out;
}

// The helpers srt has started for this run: the children this process gained while srt initialized (its bridges),
// never one it had before (r1 M1: a child it inherited is no helper of srt's and is never recorded, so never stopped),
// with what identifies each (pid and start time; core/srthelpers.py stops a process only when both still match),
// written new and moved into place in lane-srt's state folder, where no sandbox writes. Best effort: a run without a
// record still runs, and srt stops its bridges itself whenever this process exits rather than being killed.
function recordHelpers(before) {
  if (!helpersPath || process.platform !== 'linux') return;
  try {
    const me = procStat(process.pid);
    const helpers = [];
    const sockets = [];
    for (const [key, st] of children()) {
      if (before.has(key)) continue;
      const d = key.split(':')[0];
      let argv = [];
      try {
        argv = fs.readFileSync(`/proc/${d}/cmdline`, 'utf8').split('\0').slice(0, -1);
      } catch {
        // gone already: still recorded by its pid and start time
      }
      for (const a of argv) {
        const m = /^UNIX-LISTEN:([^,]+)/.exec(a);
        if (m) sockets.push(m[1]);
      }
      helpers.push({ pid: Number(d), start: st.start, comm: st.comm, argv });
    }
    const rec = {
      v: 1,
      owner: { pid: process.pid, start: me.start },
      boot: fs.readFileSync('/proc/sys/kernel/random/boot_id', 'utf8').trim(),
      uid: process.getuid(),
      agent,
      made: new Date().toISOString(),
      helpers,
      sockets,
    };
    const tmp = `${helpersPath}.${process.pid}.tmp`;
    fs.writeFileSync(tmp, JSON.stringify(rec) + '\n', { flag: 'wx', mode: 0o600 });
    fs.renameSync(tmp, helpersPath);
  } catch {
    // no record: the watcher and the next start find nothing to stop for this run
  }
}

let child;
const stopEarly = (sig) => process.exit(sig === 'SIGINT' ? 130 : 143);
process.once('SIGINT', stopEarly);
process.once('SIGTERM', stopEarly);
const inherited = children(); // TCM7 r1 M1: what this process had before srt started anything
try {
  await SandboxManager.initialize(loaded.config, undefined, true);
} catch (e) {
  refuse(e instanceof Error ? e.message : String(e));
}
recordHelpers(inherited);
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
