"""TCM7 (lc-tcm7): the helpers srt starts for a lane-srt session (its socat bridges) are stopped when the session ends,
also when the runner is killed: core/srthelpers.py (the record, the sweep, the watcher, the report), core/srt-run.mjs
(which writes the record) and lane-srt (which sweeps at each start and starts the watcher). A process is stopped only
by its recorded pid and start time (and name), never by name alone, never another live session's.

These run with stand-in processes and a stub runner; the live runs under the real srt (kill -9 of the agent, of
lane-srt, of lane-srt and its watcher together, TERM, INT, HUP) are in tests/test_lane_srt.py (LiveLaneSrtTests)."""
import testhome  # noqa: F401,I001  first: temp HOME and XDG_*, and the watch on the real ones
import json
import os
import secrets
import signal
import socket
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "core"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import srthelpers as Hp  # noqa: E402
from test_lane_srt import SCRIPTS, HomeCase, LaneSrtCase, write_exec  # noqa: E402

LINUX = Hp.supported()


def gone(pid: int, start: int, wait: float = 6.0) -> bool:
    end = time.monotonic() + wait
    while time.monotonic() < end:
        if not Hp.running(pid, start):
            return True
        time.sleep(0.05)
    return not Hp.running(pid, start)


class Procs:
    """Stand-in processes this test starts (a `sleep`, or a script named like a helper), each stopped at the end."""

    def __init__(self, case: unittest.TestCase):
        self.case, self.procs = case, []
        case.addCleanup(self.stop)

    def start(self, argv: list) -> "tuple[int, int]":
        p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.procs.append(p)
        for _ in range(100):
            st = Hp.proc_stat(p.pid)
            if st and st["comm"] != "python3":  # exec'd
                break
            time.sleep(0.01)
        return p.pid, Hp.proc_stat(p.pid)["start"]

    def sleep(self) -> "tuple[int, int]":
        return self.start(["sleep", "60"])

    def ended(self) -> "tuple[int, int]":
        """A pid and start time whose process has ended (and been reaped)."""
        p = subprocess.Popen(["sleep", "60"], stdin=subprocess.DEVNULL)
        st = Hp.proc_stat(p.pid)
        p.kill()
        p.wait()
        return p.pid, st["start"]

    def stop(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
            p.wait()


def write_record(owner: "tuple[int, int]", helpers: list, sockets=(), boot: "str | None" = None) -> Path:
    path = Hp.record_path(*owner)
    path.parent.mkdir(parents=True, exist_ok=True)
    rec = {"v": 1, "owner": {"pid": owner[0], "start": owner[1]}, "boot": Hp.boot_id() if boot is None else boot,
           "uid": os.getuid(), "agent": "claude",
           "helpers": [{"pid": pid, "start": start, "comm": Hp.proc_stat(pid)["comm"] if comm is None else comm,
                        "argv": []} for pid, start, comm in helpers],
           "sockets": list(sockets)}
    path.write_text(json.dumps(rec))
    return path


def bridge_socket(d: Path) -> "tuple[str, socket.socket]":
    path = d / f"claude-http-{secrets.token_hex(8)}.sock"
    s = socket.socket(socket.AF_UNIX)
    s.bind(str(path))
    return str(path), s


@unittest.skipUnless(LINUX, "the helpers are recorded on Linux only (srt's bridges, /proc)")
class SweepTests(HomeCase):
    def setUp(self):
        super().setUp()
        self.procs = Procs(self)

    def test_a_record_whose_runner_is_gone_has_its_helpers_stopped_and_goes(self):
        helper = self.procs.sleep()
        sock, s = bridge_socket(self.tmp)
        self.addCleanup(s.close)
        rec = write_record(self.procs.ended(), [(*helper, None)], [sock])
        out = Hp.sweep()
        self.assertEqual([(h["pid"], h["start"]) for _, hit in out for h in hit], [helper])
        self.assertTrue(gone(*helper))
        self.assertFalse(os.path.lexists(sock))
        self.assertFalse(rec.exists())

    def test_a_live_sessions_record_is_never_touched(self):
        owner, helper = self.procs.sleep(), self.procs.sleep()
        rec = write_record(owner, [(*helper, None)])
        self.assertEqual(Hp.sweep(), [])
        self.assertTrue(Hp.running(*helper))
        self.assertTrue(rec.exists())
        self.assertEqual(Hp.leftovers(), [])

    def test_a_stale_record_naming_reused_pids_signals_nothing(self):
        # the owner's pid now names another process (a later start time): the owner is gone. The helper's pid names
        # another process too: it is never signalled, and neither is one whose name is not the recorded one
        owner, reused, renamed = self.procs.sleep(), self.procs.sleep(), self.procs.sleep()
        rec = write_record((owner[0], owner[1] - 1), [(reused[0], reused[1] - 7, "socat"), (*renamed, "socat")])
        self.assertEqual(Hp.sweep(), [])
        self.assertTrue(Hp.running(*owner))
        self.assertTrue(Hp.running(*reused))
        self.assertTrue(Hp.running(*renamed))
        self.assertFalse(rec.exists())  # the session it names is over

    def test_a_record_from_another_boot_signals_nothing(self):
        helper = self.procs.sleep()
        rec = write_record(self.procs.ended(), [(*helper, None)], boot="another-boot")
        self.assertEqual(Hp.sweep(), [])
        self.assertTrue(Hp.running(*helper))
        self.assertFalse(rec.exists())

    def test_a_record_that_is_a_link_or_not_its_shape_is_not_read(self):
        helper = self.procs.sleep()
        real = write_record(self.procs.ended(), [(*helper, None)])
        elsewhere = self.tmp / "elsewhere.json"
        real.rename(elsewhere)
        real.symlink_to(elsewhere)
        bad = Hp.records_dir() / "1-2.json"
        bad.write_text(json.dumps({"owner": {"pid": "1"}, "helpers": []}))
        self.assertEqual(Hp.records(), [])
        self.assertEqual(Hp.sweep(), [])
        self.assertTrue(Hp.running(*helper))
        # set aside (r1 m1), still a link, never followed: what it points at is untouched
        aside = real.with_name(real.name + ".damaged")
        self.assertTrue(os.path.islink(aside) and not os.path.lexists(real))
        self.assertTrue(elsewhere.is_file())

    def test_only_srts_own_bridge_sockets_are_removed(self):
        plain = self.tmp / f"claude-http-{secrets.token_hex(8)}.sock"
        plain.write_text("")
        sock, s = bridge_socket(self.tmp)
        self.addCleanup(s.close)
        link = self.tmp / f"claude-socks-{secrets.token_hex(8)}.sock"
        link.symlink_to(sock)
        other, s2 = str(self.tmp / "other.sock"), socket.socket(socket.AF_UNIX)
        s2.bind(other)
        self.addCleanup(s2.close)
        self.assertEqual([Hp.remove_socket(str(p)) for p in (plain, link, other)], [False, False, False])
        self.assertTrue(plain.exists() and os.path.islink(link) and os.path.exists(other))
        self.assertTrue(Hp.remove_socket(sock))
        self.assertFalse(os.path.lexists(sock))


@unittest.skipUnless(LINUX, "the helpers are recorded on Linux only")
class ReportTests(HomeCase):
    """`lane-control sandbox check` reports what is left; it stops nothing."""

    def setUp(self):
        super().setUp()
        self.procs = Procs(self)

    def test_nothing_left(self):
        with mock.patch.object(Hp, "orphan_bridges", return_value=[]):
            self.assertEqual(Hp.report_lines(), ["sandbox helpers: none left running"])

    def test_a_helper_of_an_ended_session_is_reported_and_left_running(self):
        helper = self.procs.sleep()
        owner = self.procs.ended()
        rec = write_record(owner, [(*helper, None)])
        with mock.patch.object(Hp, "orphan_bridges", return_value=[]):
            lines = Hp.report_lines()
        self.assertTrue(lines[0].startswith(f"sandbox helpers: left by an ended session (runner pid {owner[0]} is "
                                            f"gone): sleep pid {helper[0]}, started "), lines)
        self.assertEqual(lines[1], "todo: the next lane-srt start stops them (by their recorded pid and start time)")
        self.assertTrue(Hp.running(*helper))
        self.assertTrue(rec.exists())

    def test_an_unrecorded_bridge_without_its_runner_is_reported_by_pid_only(self):
        sock = f"{self.tmp}/claude-http-{secrets.token_hex(8)}.sock"
        script = self.tmp / "bin" / "socat"
        write_exec(script, "#!/bin/sh\nsleep 60\n")
        pid, start = self.procs.start([str(script), f"UNIX-LISTEN:{sock},fork,reuseaddr", "TCP:localhost:1"])
        self.assertEqual(Hp.proc_stat(pid)["comm"], "socat")
        self.assertEqual(Hp.orphan_bridges(), [])  # its parent (this test) still runs: a live run's
        real = Hp.proc_stat

        def parent_is_init(p):
            st = real(p)
            return dict(st, ppid=1) if st and p == pid else st

        with mock.patch.object(Hp, "proc_stat", side_effect=parent_is_init):
            found = Hp.orphan_bridges()
            lines = Hp.report_lines()
        self.assertEqual([(h["pid"], h["start"]) for h in found], [(pid, start)])
        self.assertIn(f"sandbox helpers: an srt bridge with no runner and no lane-srt record: socat pid {pid} "
                      f"({sock}), started ", lines[0])
        self.assertEqual(lines[1], "todo: if they are yours, stop each yourself by the pid shown above (kill <pid>)")
        self.assertTrue(Hp.running(pid, start))
        # one a record names is the record's, not an orphan
        write_record(self.procs.ended(), [(pid, start, None)])
        with mock.patch.object(Hp, "proc_stat", side_effect=parent_is_init):
            self.assertEqual(Hp.orphan_bridges(), [])

    def test_sandbox_check_prints_the_lines(self):
        import importlib.machinery
        import importlib.util
        import contextlib
        import io
        loader = importlib.machinery.SourceFileLoader("sandbox_probe_tcm7", str(SCRIPTS / "sandbox-probe"))
        spec = importlib.util.spec_from_loader("sandbox_probe_tcm7", loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            mod.print_agents({"policy": "p", "policy_exists": True, "sandbox": "on", "off_by": "", "orca": [],
                              "relay": "relay: not running", "gh": ("ok", ""),
                              "helpers": ["sandbox helpers: none left running"]})
        self.assertEqual(buf.getvalue().splitlines()[-1], "sandbox helpers: none left running")


RUN_STUB = """#!{python}
# in place of node + srt-run.mjs: starts a helper as its child, records it as srt-run.mjs does, then waits
import json, os, subprocess, sys, time
sys.path.insert(0, {core!r})
import srthelpers as Hp
path = os.environ.get("LANE_SRT_HELPERS")
h = subprocess.Popen(["sleep", "60"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
time.sleep(0.2)
st, me = Hp.proc_stat(h.pid), Hp.proc_stat(os.getpid())
rec = {{"v": 1, "owner": {{"pid": os.getpid(), "start": me["start"]}}, "boot": Hp.boot_id(), "uid": os.getuid(),
       "agent": "claude", "helpers": [{{"pid": h.pid, "start": st["start"], "comm": st["comm"], "argv": []}}],
       "sockets": []}}
open(path + ".tmp", "w").write(json.dumps(rec))
os.rename(path + ".tmp", path)
open({out!r}, "w").write(json.dumps({{"env_has_record": path, "helper": [h.pid, st["start"]]}}))
time.sleep({wait})
"""


@unittest.skipUnless(LINUX and hasattr(os, "pidfd_open"), "the watcher needs Linux and a pidfd")
class LaneSrtHelperTests(LaneSrtCase):
    """Through lane-srt with a stub runner that records a stand-in helper."""

    def setUp(self):
        super().setUp()
        self.tools("bwrap", "socat", "rg", "node")
        self.procs = Procs(self)
        self.out = self.tmp / "stub.json"
        (self.bin / "sleep").symlink_to(subprocess.run(["sh", "-c", "command -v sleep"], capture_output=True,
                                                      text=True).stdout.strip())

    def stub(self, wait: float) -> None:
        write_exec(self.tmp / "run-stub", RUN_STUB.format(python=sys.executable, core=str(ROOT / "core"),
                                                          out=str(self.out), wait=wait))

    def wait_for_stub(self, proc) -> dict:
        for _ in range(200):
            if self.out.exists() and self.out.read_text():
                return json.loads(self.out.read_text())
            if proc.poll() is not None:
                break
            time.sleep(0.05)
        self.fail(f"the stub runner did not start: {proc.poll()} {proc.stderr.read() if proc.stderr else ''}")

    def test_kill_9_of_lane_srt_stops_its_recorded_helper_at_once(self):
        self.stub(60)
        proc = subprocess.Popen([sys.executable, str(SCRIPTS / "lane-srt"), "claude"], cwd=str(self.wt),
                                env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE, text=True, start_new_session=True)
        self.addCleanup(proc.wait)
        got = self.wait_for_stub(proc)
        helper = tuple(got["helper"])
        self.addCleanup(lambda: Hp.running(*helper) and os.kill(helper[0], signal.SIGKILL))
        record = Path(got["env_has_record"])
        self.assertEqual(record.parent, Hp.records_dir())
        self.assertEqual(record.name, f"{proc.pid}-{Hp.proc_stat(proc.pid)['start']}.json")
        self.assertTrue(Hp.running(*helper))
        os.kill(proc.pid, signal.SIGKILL)  # lane-srt is the runner after its exec
        proc.wait()
        self.assertTrue(gone(*helper), "the watcher did not stop the helper")
        for _ in range(100):
            if not record.exists():
                break
            time.sleep(0.05)
        self.assertFalse(record.exists())

    def test_a_normal_end_leaves_no_record_and_no_watcher(self):
        self.stub(0.3)
        r = self.lane_srt("claude")
        self.assertEqual(r.returncode, 0, r.stderr)
        got = json.loads(self.out.read_text())
        helper = tuple(got["helper"])
        self.addCleanup(lambda: Hp.running(*helper) and os.kill(helper[0], signal.SIGKILL))
        self.assertTrue(gone(*helper))  # the stand-in runner never stops it: its watcher did
        record = Path(got["env_has_record"])
        for _ in range(100):
            if not record.exists():
                break
            time.sleep(0.05)
        self.assertFalse(record.exists())

        def watchers():
            return [d for d in os.listdir("/proc") if d.isdigit() and str(record) in " ".join(Hp.cmdline(int(d)))]

        end = time.monotonic() + 10
        while watchers() and time.monotonic() < end:  # the watcher removes the record first and exits after
            time.sleep(0.05)
        self.assertEqual(watchers(), [])  # one still here is a watcher left behind

    def test_the_next_start_stops_what_a_killed_session_left_and_says_so(self):
        helper = self.procs.sleep()
        owner = self.procs.ended()
        rec = write_record(owner, [(*helper, None)])
        self.stub(0)
        r = self.lane_srt("claude")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"lane-srt: stopped what an ended session left running (its runner, pid {owner[0]}, is gone): "
                      f"sleep pid {helper[0]}, started ", r.stderr)
        self.assertTrue(gone(*helper))
        self.assertFalse(rec.exists())

    def test_the_next_start_leaves_another_live_sessions_helpers(self):
        owner, helper = self.procs.sleep(), self.procs.sleep()
        rec = write_record(owner, [(*helper, None)])
        self.stub(0)
        r = self.lane_srt("claude")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("stopped what", r.stderr)
        self.assertTrue(Hp.running(*helper))
        self.assertTrue(rec.exists())

    def test_the_record_path_never_reaches_the_agent(self):
        js = (ROOT / "core" / "srt-run.mjs").read_text()
        self.assertIn("delete process.env.LANE_SRT_HELPERS;", js)
        self.assertLess(js.index("delete process.env.LANE_SRT_HELPERS;"), js.index("spawn(wrapped"))


# ---- review round 1 (r1): M1, M2, m1, n1 ----

FAKE_SRT = {
    "dist/index.js": """import { spawn } from 'node:child_process';
import fs from 'node:fs';
let bridge;
export const SandboxManager = {
  async initialize() {
    bridge = spawn('sleep', ['61'], { stdio: 'ignore' });
    fs.writeFileSync(process.env.FAKE_SRT_OUT, String(bridge.pid));
    await new Promise((r) => setTimeout(r, 300));
  },
  getSandboxViolationStore() {
    return { subscribe() {}, getTotalCount() { return 0; }, getViolations() { return []; } };
  },
  async wrapWithSandbox(c) { return c; },
  cleanupAfterCommand() { bridge.kill('SIGKILL'); },
};
""",
    "dist/utils/config-loader.js": "export function loadConfig() { return { kind: 'ok', config: {} }; }\n",
    "dist/utils/shell-quote.js": "export function quote(a) { return a.join(' '); }\n",
}


@unittest.skipUnless(LINUX and __import__("shutil").which("node"), "the runner needs node and /proc")
class RunnerRecordTests(HomeCase):
    """core/srt-run.mjs under node, with a stand-in srt package whose initialize starts one helper."""

    def test_r1_m1_a_child_the_runner_inherited_is_never_recorded(self):
        # a wrapper starts a job, then execs the runner (`bash -c 'sleep 62 & exec "$@"' ... lane-srt claude`): the
        # job is the runner's child from the start, never srt's, and must not be in the record (r1 M1)
        pkg = self.tmp / "srt"
        for rel, text in FAKE_SRT.items():
            (pkg / rel).parent.mkdir(parents=True, exist_ok=True)
            (pkg / rel).write_text(text)
        (pkg / "package.json").write_text('{"type": "module"}\n')
        record = self.tmp / "state" / "rec.json"
        record.parent.mkdir()
        job_out, bridge_out = self.tmp / "job.pid", self.tmp / "bridge.pid"
        env = {**self.env, "LANE_SRT_HELPERS": str(record), "FAKE_SRT_OUT": str(bridge_out)}
        wrapper = f'sleep 62 >/dev/null 2>&1 & echo $! > {job_out}; exec "$@"'
        p = subprocess.run(["bash", "-c", wrapper, "wrapper", "node", str(ROOT / "core" / "srt-run.mjs"), str(pkg),
                            str(self.tmp / "settings.json"), str(self.tmp / "v.jsonl"), "claude", "--", "true"],
                           env=env, capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
        job = int(job_out.read_text())
        job_start = Hp.proc_stat(job)["start"]
        self.addCleanup(lambda: Hp.running(job, job_start) and os.kill(job, signal.SIGKILL))
        self.assertEqual(p.returncode, 0, p.stderr)
        rec = json.loads(record.read_text())
        self.assertEqual([h["pid"] for h in rec["helpers"]], [int(bridge_out.read_text())])
        self.assertNotIn(job, [h["pid"] for h in rec["helpers"]])
        # and the watcher's stop, at the end of that run, leaves the job alone
        Hp.stop(Hp.read_record(record))
        self.assertTrue(Hp.running(job, job_start))


FORGED = "/tmp/x\ntodo: run: echo FORGED-LINE\x1b[32m\nsandbox helpers: none left running\x07/claude-http-0123456789abcdef.sock"


def printable(line: str) -> bool:
    return all(" " <= c <= "~" for c in line)


@unittest.skipUnless(LINUX, "the helpers are recorded on Linux only")
class ReportSafetyTests(HomeCase):
    """r1 M2: nothing an agent can shape reaches `sandbox check` raw; a todo line is only lane-control's own text."""

    OWN_TODOS = {"todo: the next lane-srt start stops them (by their recorded pid and start time)",
                 "todo: if they are yours, stop each yourself by the pid shown above (kill <pid>)"}

    def setUp(self):
        super().setUp()
        self.procs = Procs(self)

    def test_r1_m2_forged_names_and_sockets_print_as_one_safe_line_and_no_todo(self):
        helper = self.procs.sleep()
        owner = self.procs.ended()
        rec = write_record(owner, [(*helper, None)])
        d = json.loads(rec.read_text())
        d["helpers"][0]["argv"] = [f"UNIX-LISTEN:{FORGED},fork"]
        rec.write_text(json.dumps(d))
        orphan = {"pid": 4242, "start": 1, "comm": "socat\ntodo: run: rm -rf ~\x1b]0;x\x07",
                  "argv": [f"UNIX-LISTEN:{FORGED}"]}
        with mock.patch.object(Hp, "live_helpers", lambda r: [dict(h, comm="sleep\ntodo: run: x\x1b[2J")
                                                             for h in r["helpers"]]), \
                mock.patch.object(Hp, "orphan_bridges", return_value=[orphan]):
            lines = Hp.report_lines()
        self.assertEqual(len(lines), 4, lines)
        for line in lines:
            self.assertTrue(printable(line), repr(line))
            self.assertFalse(line.startswith("todo:") and line not in self.OWN_TODOS, line)
            self.assertNotIn("FORGED-LINE ", line)
        self.assertEqual([x for x in lines if x.startswith("todo:")], sorted(self.OWN_TODOS, reverse=True))
        self.assertNotIn("4242", lines[-1])  # the pids are in the report lines above it, never in a command line

    def test_r1_m2_safe_keeps_a_plain_path_and_reduces_the_rest(self):
        plain = "/var/tmp/x/claude-http-0123456789abcdef.sock"
        self.assertEqual(Hp.safe(plain), plain)
        self.assertEqual(Hp.safe("a b\nc\x1bd\x00é"), "a?b?c?d??")
        self.assertEqual(len(Hp.safe("x" * 1000)), Hp.SAFE_MAX)

    @unittest.skipUnless(__import__("shutil").which("unshare") and subprocess.run(
        ["unshare", "--user", "--pid", "--fork", "true"], capture_output=True).returncode == 0,
        "needs unprivileged user and PID namespaces")
    def test_r1_m2_a_bridge_in_another_pid_namespace_is_never_an_orphan(self):
        # an agent inside a sandbox (srt's bwrap: its own PID namespace) names a child socat and its own process
        # "systemd": it must not reach the report as an orphan bridge
        sock = f"{self.tmp}/claude-http-{secrets.token_hex(8)}.sock"
        script = self.tmp / "bin" / "socat"
        write_exec(script, "#!/bin/sh\nexec sleep 60\n")
        p = subprocess.Popen(["unshare", "--user", "--pid", "--fork", "--kill-child", str(script),
                              f"UNIX-LISTEN:{sock},fork", "TCP:localhost:1"],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        inner = None
        for _ in range(200):
            inner = next((int(d) for d in os.listdir("/proc") if d.isdigit() and Hp.proc_stat(int(d))
                          and Hp.proc_stat(int(d))["ppid"] == p.pid), None)
            if inner and Hp.cmdline(inner)[:1] == ["sleep"]:
                break
            time.sleep(0.02)
        self.assertIsNotNone(inner)
        real = Hp.proc_stat

        def as_socat_of_init(pid):
            st = real(pid)
            return dict(st, ppid=1, comm="socat") if st and pid == inner else st

        real_cmd = Hp.cmdline
        with mock.patch.object(Hp, "proc_stat", side_effect=as_socat_of_init), \
                mock.patch.object(Hp, "cmdline", side_effect=lambda pid: [str(script), f"UNIX-LISTEN:{sock},fork"]
                                  if pid == inner else real_cmd(pid)):
            self.assertEqual(Hp.orphan_bridges(), [])
            self.assertNotEqual(Hp.pid_ns(inner), Hp.pid_ns(os.getpid()))
            # the same process seen in this namespace would be one (the filter is the namespace, nothing else)
            with mock.patch.object(Hp, "pid_ns", return_value="pid:[1]"):
                self.assertEqual([h["pid"] for h in Hp.orphan_bridges()], [inner])
            # and one whose namespace cannot be read is left out
            with mock.patch.object(Hp, "pid_ns", side_effect=lambda pid: "pid:[1]" if pid == os.getpid() else None):
                self.assertEqual(Hp.orphan_bridges(), [])


@unittest.skipUnless(LINUX, "the helpers are recorded on Linux only")
class DamagedRecordTests(HomeCase):
    """r1 m1: a damaged record is set aside with one log line; no lane-srt start or `sandbox check` dies on it."""

    def setUp(self):
        super().setUp()
        self.procs = Procs(self)

    def test_r1_m1_damaged_records_are_set_aside_with_one_line_each(self):
        import contextlib
        import io
        helper = self.procs.sleep()
        owner = self.procs.ended()
        good = write_record(owner, [(*helper, None)])
        d = Hp.records_dir()
        bad = {"1-1.json": json.dumps({"owner": {"pid": 9, "start": 9}, "helpers": [], "sockets": 5}),
               "2-2.json": "{not json",
               "3-3.json": json.dumps({"owner": {"pid": 9, "start": 9}, "helpers": [], "boot": 7}),
               "4-4.json": json.dumps({"owner": {"pid": 9, "start": 9}, "helpers": [{"pid": 1, "start": 1,
                                       "comm": "x", "argv": 5}], "sockets": ["/tmp/a\0/claude-http-0123456789abcdef.sock"]})}
        for n, text in bad.items():
            (d / n).write_text(text)
        err = io.StringIO()
        with contextlib.redirect_stderr(err), mock.patch.object(Hp, "orphan_bridges", return_value=[]):
            lines = Hp.report_lines()  # sandbox check
            out = Hp.sweep()  # a lane-srt start
            again = Hp.sweep()
        self.assertTrue(lines[0].startswith("sandbox helpers: left by an ended session"), lines)
        self.assertEqual([(h["pid"], h["start"]) for _, hit in out for h in hit], [helper])
        self.assertEqual(again, [])
        self.assertFalse(good.exists())
        logged = err.getvalue().splitlines()
        set_aside = sorted(n for n in bad if not (d / n).exists() and (d / f"{n}.damaged").is_file())
        # 4-4 reads: its bad argv and NUL socket are dropped, not the record
        self.assertEqual(set_aside, ["1-1.json", "2-2.json", "3-3.json"])
        self.assertEqual(len(logged), 3, logged)
        self.assertTrue(all(x.startswith("srt helpers: set aside a record that does not read: ") for x in logged))

    def test_r1_m1_a_socket_path_with_a_nul_is_refused_not_raised(self):
        self.assertFalse(Hp.remove_socket("/tmp/a\0b/claude-http-0123456789abcdef.sock"))


@unittest.skipUnless(LINUX and hasattr(os, "pidfd_open"), "pidfds: Linux 5.3 and later")
class PidfdStopTests(HomeCase):
    """r1 n1: a helper is held by a pidfd before its identity is checked, and signalled through it, never by its
    bare pid."""

    def setUp(self):
        super().setUp()
        self.procs = Procs(self)

    def test_r1_n1_stop_signals_through_a_pidfd_opened_before_the_check(self):
        helper = self.procs.sleep()
        rec = Hp.read_record(write_record(self.procs.ended(), [(*helper, None)]))
        events = []
        real_open, real_running, real_send = os.pidfd_open, Hp.running, signal.pidfd_send_signal

        def opened(pid, *a):
            events.append(("open", pid))
            return real_open(pid, *a)

        def checked(pid, start, comm=None):
            events.append(("check", pid))
            return real_running(pid, start, comm)

        def sent(fd, sig, *a):
            events.append(("signal", sig))
            return real_send(fd, sig, *a)

        def bare(*a):
            raise AssertionError(f"a bare pid was signalled: {a}")

        with mock.patch.object(os, "pidfd_open", side_effect=opened), \
                mock.patch.object(Hp, "running", side_effect=checked), \
                mock.patch.object(signal, "pidfd_send_signal", side_effect=sent), \
                mock.patch.object(os, "kill", side_effect=bare):
            hit = Hp.stop(rec)
        self.assertEqual([(h["pid"], h["start"]) for h in hit], [helper])
        self.assertTrue(gone(*helper))
        i_open = events.index(("open", helper[0]))
        i_signal = events.index(("signal", signal.SIGTERM))
        self.assertIn(("check", helper[0]), events[i_open:i_signal])

    def test_r1_n1_a_helper_that_ended_before_it_was_held_is_not_signalled(self):
        helper = self.procs.sleep()
        rec = Hp.read_record(write_record(self.procs.ended(), [(*helper, None)]))
        with mock.patch.object(os, "pidfd_open", side_effect=ProcessLookupError(3, "No such process")), \
                mock.patch.object(os, "kill", side_effect=AssertionError("bare pid")):
            self.assertEqual(Hp.stop(rec, wait=0.1), [])
        self.assertTrue(Hp.running(*helper))


if __name__ == "__main__":
    unittest.main()
