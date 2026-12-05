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
        self.assertTrue(os.path.islink(real))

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
        self.assertEqual(lines[1], f"todo: if they are yours, stop them yourself: kill {pid}")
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
        watchers = [d for d in os.listdir("/proc") if d.isdigit() and str(record) in " ".join(Hp.cmdline(int(d)))]
        self.assertEqual(watchers, [])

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


if __name__ == "__main__":
    unittest.main()
