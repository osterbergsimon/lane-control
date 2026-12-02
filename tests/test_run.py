"""tests/run.py (lc-at19): the parallel runner. A copy of it, testhome.py and the guard module sits beside a few small
test files in a temp dir and runs there; the child's HOME is a temp dir standing for the real one."""
import testhome  # noqa: I001  first: temp HOME and XDG_*, and the watch on the real ones

import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import run  # noqa: E402


def away_merge():
    import importlib.machinery
    import importlib.util
    root = TESTS.parent
    sys.path.insert(0, str(root / "core"))
    loader = importlib.machinery.SourceFileLoader("away_merge_for_run_test", str(root / "core" / "scripts" / "away-merge"))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(mod)
    return mod

PASS = """import testhome  # noqa
import unittest


class T(unittest.TestCase):
    def test_a(self):
        pass

    def test_b(self):
        pass
"""
FAIL = """import testhome  # noqa
import unittest


class T(unittest.TestCase):
    def test_ok(self):
        pass

    def test_broken(self):
        for i in range(60):
            print("noise line", i)
        self.assertEqual("left", "right", "the-marker-of-a-failure")
"""
SKIP = """import testhome  # noqa
import unittest


class T(unittest.TestCase):
    @unittest.skip("not here")
    def test_s(self):
        pass

    def test_a(self):
        pass
"""
EMPTY = "import testhome  # noqa\n"
LEAK = """import testhome  # noqa
import os, subprocess, unittest


class T(unittest.TestCase):
    def test_leak(self):
        subprocess.run(["sh", "-c", 'mkdir -p "$REAL/.config/lane-control" && : >"$REAL/.config/lane-control/away"'],
                       check=True, env={"PATH": os.environ["PATH"], "REAL": str(testhome.ORIGINAL_ENV["HOME"])})
"""
SLEEP = """import testhome  # noqa
import time, unittest


class T(unittest.TestCase):
    def test_sleep(self):
        time.sleep(60)
"""
WRITES_HOME = """import testhome  # noqa
import os, unittest
from pathlib import Path


class T(unittest.TestCase):
    def test_home_is_this_files_own(self):
        Path(os.environ["HOME"], "mine").write_text("x")
        self.assertEqual(os.environ["LANE_STATE_DIR"].split("/")[-2], os.environ["HOME"].split("/")[-2])
"""


class Fixture(unittest.TestCase):
    def make(self, **files):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.top = Path(t.name)
        (self.top / "tests").mkdir()
        (self.top / "real").mkdir()
        for name in ("run.py", "testhome.py", "test_zz_real_home.py"):
            shutil.copy(TESTS / name, self.top / "tests" / name)
        for name, body in files.items():
            (self.top / "tests" / f"{name}.py").write_text(body)

    def run_it(self, *args, **extra):
        env = dict(os.environ, HOME=str(self.top / "real"), PYTHONDONTWRITEBYTECODE="1")
        for k in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "CI"):
            env.pop(k, None)
        env["LANE_TEST_WATCH_HOMES"] = str(self.top / "real")  # only the stand-in is watched
        env.update(extra)
        return subprocess.run([sys.executable, str(self.top / "tests" / "run.py"), *args], cwd=self.top, env=env,
                              capture_output=True, text=True, timeout=120)

    def serial(self):
        env = dict(os.environ, HOME=str(self.top / "real"), PYTHONDONTWRITEBYTECODE="1",
                   LANE_TEST_WATCH_HOMES=str(self.top / "real"))
        for k in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "CI"):
            env.pop(k, None)
        return subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests"], cwd=self.top, env=env,
                              capture_output=True, text=True, timeout=120)


# a file that says it started (its own pid in HOME's stand-in, by name) and then waits; NAME is replaced
HOLD = """import testhome  # noqa
import os, time, unittest
from pathlib import Path


class T(unittest.TestCase):
    def test_hold(self):
        Path(testhome.ORIGINAL_ENV["HOME"], "started-NAME").write_text(str(os.getpid()))
        time.sleep(120)
"""
# passes at once, leaving a child that holds the output pipe (stdout inherited) for a long time
LEFTOVER = """import testhome  # noqa
import subprocess, unittest
from pathlib import Path


class T(unittest.TestCase):
    def test_leaves_a_child(self):
        p = subprocess.Popen(["sleep", "60"])
        Path(testhome.ORIGINAL_ENV["HOME"], "leftover").write_text(str(p.pid))
"""
# a stub in its own session that holds the pipe and outlives a group kill, then the file hangs
STUB = """import testhome  # noqa
import subprocess, time, unittest
from pathlib import Path


class T(unittest.TestCase):
    def test_hangs_beside_a_stub(self):
        p = subprocess.Popen(["sleep", "60"], start_new_session=True)
        Path(testhome.ORIGINAL_ENV["HOME"], "stub").write_text(str(p.pid))
        time.sleep(120)
"""


def alive(pid):
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


class InterruptTests(Fixture):
    def start(self, *args):
        self.make(test_a=HOLD.replace("NAME", "a"), test_b=HOLD.replace("NAME", "b"))
        env = dict(os.environ, HOME=str(self.top / "real"), PYTHONDONTWRITEBYTECODE="1")
        for k in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "CI"):
            env.pop(k, None)
        env["LANE_TEST_WATCH_HOMES"] = str(self.top / "real")
        proc = subprocess.Popen([sys.executable, str(self.top / "tests" / "run.py"), "-j", "2", *args], cwd=self.top,
                                env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        marks = [self.top / "real" / f"started-{n}" for n in "ab"]
        deadline = time.monotonic() + 60
        while not all(m.is_file() and m.read_text() for m in marks):
            self.assertLess(time.monotonic(), deadline, "the files did not start")
            time.sleep(0.1)
        pids = [int(m.read_text()) for m in marks]
        self.addCleanup(lambda: [os.kill(p, signal.SIGKILL) for p in pids if alive(p)])
        return proc, pids

    def interrupt(self, sig, code):
        proc, pids = self.start()
        t = time.monotonic()
        os.kill(proc.pid, sig)
        out = proc.communicate(timeout=30)[0]
        self.assertLess(time.monotonic() - t, 15, "the run waited for its files")
        self.assertEqual(proc.returncode, code, out)
        self.assertIn("run.py: interrupted", out)
        self.assertNotIn("ok  ", out)  # a killed file is not reported as a pass
        deadline = time.monotonic() + 5
        while any(alive(p) for p in pids) and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertEqual([p for p in pids if alive(p)], [], "a file's process is still running")

    def test_sigint_kills_every_running_file_and_returns_at_once(self):
        self.interrupt(signal.SIGINT, 130)

    def test_sigint_also_when_the_run_was_started_with_it_ignored(self):  # a background job, lane-heavy, a CI step
        self.make(test_a=HOLD.replace("NAME", "a"), test_b=HOLD.replace("NAME", "b"))
        top = self.top
        code = ("import signal, subprocess, sys; signal.signal(signal.SIGINT, signal.SIG_IGN); "
                "sys.exit(subprocess.call([sys.executable, sys.argv[1], '-j', '2']))")
        env = dict(os.environ, HOME=str(top / "real"), LANE_TEST_WATCH_HOMES=str(top / "real"))
        for k in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "CI"):
            env.pop(k, None)
        # the launcher ignores SIGINT, so the runner it starts inherits that
        proc = subprocess.Popen([sys.executable, "-c", code, str(top / "tests" / "run.py")], cwd=top, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)
        self.addCleanup(lambda: proc.poll() is None and os.killpg(proc.pid, signal.SIGKILL))
        marks = [top / "real" / f"started-{n}" for n in "ab"]
        deadline = time.monotonic() + 60
        while not all(m.is_file() and m.read_text() for m in marks):
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.1)
        pids = [int(m.read_text()) for m in marks]
        self.addCleanup(lambda: [os.kill(p, signal.SIGKILL) for p in pids if alive(p)])
        t = time.monotonic()
        os.killpg(proc.pid, signal.SIGINT)  # what Ctrl-C does: the launcher and the runner both get it
        out = proc.communicate(timeout=30)[0]
        self.assertLess(time.monotonic() - t, 15)
        self.assertEqual(proc.returncode, 130, out)
        deadline = time.monotonic() + 5
        while any(alive(p) for p in pids) and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertEqual([p for p in pids if alive(p)], [])

    def test_sigterm_does_the_same(self):
        self.interrupt(signal.SIGTERM, 143)

    def test_sighup_does_the_same(self):  # the terminal closing
        self.interrupt(signal.SIGHUP, 129)


class FileEndTests(Fixture):
    def test_a_file_that_passes_and_leaves_a_child_is_judged_by_its_exit(self):
        self.make(test_left=LEFTOVER)
        t = time.monotonic()
        r = self.run_it("--timeout", "20")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertLess(time.monotonic() - t, 15, "waited for the child holding the output")
        self.assertRegex(r.stdout, r"ok .*test_left\.py")
        pid = int((self.top / "real" / "leftover").read_text())
        deadline = time.monotonic() + 5
        while alive(pid) and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertFalse(alive(pid), "the file's leftover child keeps running")

    def test_a_timeout_returns_even_when_a_stub_in_another_session_holds_the_output(self):
        self.make(test_stub=STUB)
        t = time.monotonic()
        try:
            r = self.run_it("--timeout", "2")
        finally:
            stub = self.top / "real" / "stub"
            if stub.is_file() and alive(int(stub.read_text())):
                os.kill(int(stub.read_text()), signal.SIGKILL)
        self.assertLess(time.monotonic() - t, 30, "waited for the stub")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertRegex(r.stdout, r"FAIL .*test_stub\.py .*timed out")
        self.assertEqual(r.stdout.splitlines()[-1], "FAILED (test_stub.py)")


class RunnerTests(Fixture):
    def test_a_clean_run_is_one_line_per_file_and_exits_0(self):
        self.make(test_one=PASS, test_two=SKIP)
        r = self.run_it("-j", "2")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        lines = [x for x in r.stdout.splitlines() if x.startswith("ok ")]
        self.assertEqual(len(lines), 2, r.stdout)
        self.assertRegex(r.stdout, r"ok\s+[\d.]+s  test_one\.py  \(2 tests\)")
        self.assertRegex(r.stdout, r"ok\s+[\d.]+s  test_two\.py  \(2 tests, 1 skipped\)")
        self.assertIn("2/2 files ok, 4 tests", r.stdout)
        self.assertIn("real-home guard: ok", r.stdout)

    def test_the_guard_file_is_not_in_the_default_list(self):
        self.make(test_one=PASS)
        self.assertEqual(run.all_files(self.top / "tests"), ["test_one.py"])
        self.assertNotIn("test_zz_real_home.py", self.run_it().stdout)

    def test_every_file_serial_discover_finds_is_found(self):  # discover's pattern is test*.py, not test_*.py
        self.make(test_one=PASS, testnounderscore=PASS)
        self.assertEqual(run.all_files(self.top / "tests"), ["test_one.py", "testnounderscore.py"])
        r = self.run_it()
        self.assertRegex(r.stdout, r"ok .*testnounderscore\.py")
        self.assertIn("2/2 files ok", r.stdout)
        self.assertEqual(run.pick_files(["testnounderscore"], self.top / "tests"), ["testnounderscore.py"])
        with self.assertRaises(SystemExit):  # testhome.py is the helper, not a test file
            run.pick_files(["testhome"], self.top / "tests")

    def test_the_guard_file_is_still_left_out(self):
        self.make(test_one=PASS)
        self.assertNotIn("test_zz_real_home.py", self.run_it().stdout)

    def test_a_failing_file_fails_the_run_and_shows_only_its_tail(self):
        self.make(test_good=PASS, test_bad=FAIL)
        r = self.run_it("-j", "2", "--tail", "8")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertRegex(r.stdout, r"FAIL\s+[\d.]+s  test_bad\.py  \(2 tests, exit 1\)")
        self.assertRegex(r.stdout, r"ok\s+[\d.]+s  test_good\.py")
        self.assertIn("the-marker-of-a-failure", r.stdout)  # the end of the output is there
        self.assertNotIn("noise line 0", r.stdout)  # the beginning is not
        self.assertIn("earlier lines not shown", r.stdout)
        self.assertEqual(len([x for x in r.stdout.splitlines() if x.startswith("    | ")]), 8)
        self.assertEqual(r.stdout.splitlines()[-1], "FAILED (test_bad.py)")

    def test_the_last_line_is_one_away_merge_takes_for_a_pass_or_a_fail(self):  # --local-suite-ok reads a log's end
        am = away_merge()
        self.make(test_one=PASS)
        ok = self.run_it()
        self.assertEqual(ok.stdout.splitlines()[-1], "OK (1 files, 2 tests passed)")
        log = self.top / "ok.log"
        log.write_text(ok.stdout)
        self.assertEqual(am.suite_log_end(str(log))[1], "")
        self.make(test_one=PASS, test_bad=FAIL)
        bad = self.run_it()
        self.assertEqual(bad.stdout.splitlines()[-1], "FAILED (test_bad.py)")
        log.write_text(bad.stdout)
        self.assertNotEqual(am.suite_log_end(str(log))[1], "")
        self.make(test_leaky=LEAK)  # a guard failure also ends in FAILED
        leak = self.run_it()
        self.assertEqual(leak.stdout.splitlines()[-1], "FAILED (the real-home guard)")

    def test_a_file_that_runs_no_tests_fails(self):
        self.make(test_none=EMPTY)
        r = self.run_it()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertRegex(r.stdout, r"FAIL .*test_none\.py  \(no tests, exit 5\)")

    def test_a_file_that_hangs_is_killed_and_fails(self):
        self.make(test_hang=SLEEP, test_fine=PASS)
        r = self.run_it("--timeout", "2")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertRegex(r.stdout, r"FAIL .*test_hang\.py .*timed out")
        self.assertIn("killed", r.stdout)
        self.assertRegex(r.stdout, r"ok .*test_fine\.py")

    def test_j1_gives_the_results_of_the_serial_run(self):
        self.make(test_a=PASS, test_b=SKIP, test_c=PASS)
        r = self.run_it("-j", "1")
        s = self.serial()
        self.assertEqual((r.returncode, s.returncode), (0, 0), r.stdout + s.stderr)
        self.assertEqual(int(re.search(r"(\d+) tests", r.stdout.split("files ok,")[1]).group(1)) + 1,
                         int(re.search(r"Ran (\d+) tests", s.stderr).group(1)))  # serial has the guard module's test
        self.make(test_a=PASS, test_b=FAIL)  # and a failure fails both ways
        self.assertEqual((self.run_it("-j", "1").returncode, self.serial().returncode), (1, 1))

    def test_j1_runs_one_file_at_a_time_and_j2_two(self):
        # each file records when it ran: with -j 1 no two intervals overlap, with -j 2 they do
        body = """import testhome  # noqa
import time, unittest
from pathlib import Path


class T(unittest.TestCase):
    def test_x(self):
        start = time.monotonic()
        time.sleep(1.0)
        Path(testhome.ORIGINAL_ENV["HOME"], "NAME").write_text(f"{start} {time.monotonic()}")
"""
        self.make(test_p=body.replace("NAME", "p"), test_q=body.replace("NAME", "q"))
        spans = {}
        for j in (1, 2):
            self.run_it("-j", str(j))
            spans[j] = [tuple(map(float, (self.top / "real" / n).read_text().split())) for n in "pq"]
        (a1, b1), (a2, b2) = spans[1], spans[2]
        self.assertTrue(a1[1] <= b1[0] or b1[1] <= a1[0], "-j 1: one after the other")
        self.assertTrue(a2[0] < b2[1] and b2[0] < a2[1], "-j 2: at the same time")

    def test_files_runs_only_those(self):
        self.make(test_a=PASS, test_b=FAIL, test_c=PASS)
        r = self.run_it("--files", "test_a", "tests/test_c.py")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("test_a.py", r.stdout)
        self.assertIn("test_c.py", r.stdout)
        self.assertNotIn("test_b.py", r.stdout)
        self.assertIn("2/2 files ok", r.stdout)

    def test_files_names_what_is_not_a_test_file(self):
        self.make(test_a=PASS)
        r = self.run_it("--files", "test_a.py", "test_missing.py", "../etc/passwd")
        self.assertEqual(r.returncode, 1)  # SystemExit with a message
        self.assertIn("not a test file", r.stderr)
        self.assertIn("test_missing.py", r.stderr)
        self.assertEqual(self.run_it("-j", "0").returncode, 2)

    def test_log_dir_keeps_the_whole_output_of_each_file(self):
        self.make(test_bad=FAIL, test_ok=PASS)
        logs = self.top / "logs"
        r = self.run_it("--log-dir", str(logs), "--tail", "2")
        self.assertEqual(r.returncode, 1)
        self.assertIn("noise line 0", (logs / "test_bad.py.log").read_text())
        self.assertTrue((logs / "test_ok.py.log").is_file())

    def test_each_file_has_its_own_home(self):
        self.make(test_one=WRITES_HOME, test_two=WRITES_HOME)
        r = self.run_it("-j", "2")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(list((self.top / "real").iterdir()), [])  # the stand-in real home was never written

    def test_the_default_jobs_come_from_the_cpus_and_are_capped(self):
        self.assertGreaterEqual(run.default_jobs(), 1)
        self.assertLessEqual(run.default_jobs(), run.MAX_JOBS)
        real = os.cpu_count
        self.addCleanup(setattr, os, "cpu_count", real)
        os.cpu_count = lambda: 64
        self.assertEqual(run.default_jobs(), run.MAX_JOBS)
        os.cpu_count = lambda: None
        self.assertEqual(run.default_jobs(), 1)

    def test_the_slow_and_big_files_start_first_and_serial_ones_last(self):
        self.make(test_small=PASS, test_big=PASS + "# " + "x" * 5000 + "\n", test_mid=PASS + "# " + "x" * 50 + "\n")
        t = self.top / "tests"
        self.assertEqual(run.order(["test_small.py", "test_big.py", "test_mid.py"], t)[0],
                         ["test_big.py", "test_mid.py", "test_small.py"])
        self.addCleanup(setattr, run, "SERIAL", run.SERIAL)
        run.SERIAL = ("test_big.py",)
        self.assertEqual(run.order(["test_small.py", "test_big.py", "test_mid.py"], t),
                         (["test_mid.py", "test_small.py"], ["test_big.py"]))


class GuardTests(Fixture):
    def test_a_leak_fails_the_run_once_and_names_the_path(self):
        self.make(test_leaky=LEAK, test_a=PASS, test_b=PASS)
        r = self.run_it("-j", "3")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("real-home guard: FAIL", r.stdout)
        self.assertIn(f"new: {self.top / 'real' / '.config' / 'lane-control'}", r.stdout)
        self.assertEqual(r.stdout.count("the real home changed"), 1, r.stdout)  # said once, for the whole run
        self.assertRegex(r.stdout, r"ok .*test_a\.py")  # a file that did not leak is not blamed
        self.assertRegex(r.stdout, r"ok .*test_leaky\.py")  # nor does each file's own exit check fail it
        self.assertNotIn("FAILED:", r.stderr)  # testhome's exit-time report is not printed twice

    def test_the_guard_runs_when_files_are_named_too(self):
        self.make(test_leaky=LEAK)
        r = self.run_it("--files", "test_leaky")
        self.assertEqual(r.returncode, 1)
        self.assertIn(f"new: {self.top / 'real' / '.config' / 'lane-control'}", r.stdout)

    def test_warn_prints_the_paths_and_passes(self):
        self.make(test_leaky=LEAK)
        r = self.run_it(LANE_TEST_HOME_GUARD="warn")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("WARNING, not failed (LANE_TEST_HOME_GUARD=warn)", r.stdout)
        self.assertIn("lane-control", r.stdout)
        self.assertEqual(r.stdout.count("the real home changed"), 1)

    def test_ci_stays_strict(self):
        self.make(test_leaky=LEAK)
        r = self.run_it(LANE_TEST_HOME_GUARD="warn", CI="true")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertNotIn("WARNING, not failed", r.stdout)

    def test_the_guard_file_still_works_serially_beside_the_runner(self):  # the serial suite is unchanged
        self.make(test_leaky=LEAK)
        s = self.serial()
        self.assertEqual(s.returncode, 1, s.stderr)
        self.assertIn("FAIL: test_nothing_real_changed", s.stderr)

    def test_the_marker_is_not_handed_on_to_what_a_file_runs(self):
        probe = """import testhome  # noqa
import os, unittest


class T(unittest.TestCase):
    def test_marker(self):
        self.assertNotIn(testhome.BY_RUNNER, os.environ)
        self.assertTrue(testhome.GUARDED_BY_RUNNER)
"""
        self.make(test_probe=probe)
        r = self.run_it()
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertNotIn(testhome.BY_RUNNER, os.environ)


if __name__ == "__main__":
    unittest.main()
