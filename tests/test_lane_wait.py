"""core/scripts/lane-wait (lc-wyfi): is a lane that Orca flags as "waiting on a background task" still moving? Stubs for
orca-ide (worker-list) and gh, a scratch git worktree, a busy child for "working", a sleeping one for "stalled"; the
home and the agent scratch folder are temp dirs, so nothing real is read."""
import testhome  # noqa: F401,I001  first: temp HOME and XDG_*, and the watch on the real ones
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "core" / "scripts" / "lane-wait"
FRONT = ROOT / "core" / "scripts" / "lane-control"
DISPATCH = "ctx_aaaaaaaaaaaa"
SECRET = "sk-test-NOT-A-REAL-TOKEN"  # in the environment and in a file: it must never be printed

ORCA_STUB = f"""#!{sys.executable}
import json, os, sys
with open(os.environ["STUB_LOG"], "a") as f:
    f.write("orca " + " ".join(sys.argv[1:]) + "\\n")
if os.environ.get("ORCA_FAIL"):
    print(json.dumps({{"ok": False, "error": {{"code": "runtime_unavailable", "message": "Orca is not running"}}}}))
    sys.exit(1)
if sys.argv[1:3] == ["orchestration", "worker-list"]:
    print(open(os.environ["STUB_WORKERS"]).read())
    sys.exit(0)
print(json.dumps({{"ok": False, "error": {{"code": "stub", "message": "not modelled"}}}}))
sys.exit(1)
"""

GH_STUB = f"""#!{sys.executable}
import os, sys
a = sys.argv[1:]
with open(os.environ["STUB_LOG"], "a") as f:
    f.write("gh " + " ".join(a) + "\\n")
if os.environ.get("GH_FAIL"):
    print("gh: " + os.environ["GH_FAIL"], file=sys.stderr)
    sys.exit(4)
if a[:2] == ["pr", "list"]:
    print(open(os.environ["GH_PRS"]).read() if os.environ.get("GH_PRS") else "[]")
elif a[:1] == ["api"]:
    print("[]")
elif a[:2] == ["pr", "checks"]:
    rows = open(os.environ["GH_CHECKS"]).read() if os.environ.get("GH_CHECKS") else "[]"
    print(rows)
    sys.exit(8 if '"pending"' in rows else 0)  # the real gh exits 8 while checks are pending, 1 when one failed
else:
    print("gh stub: not modelled: " + " ".join(a), file=sys.stderr)
    sys.exit(1)
"""


def git(*args, cwd):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "gc.auto=0",
                           "-c", "maintenance.auto=false", *map(str, args)], cwd=cwd, capture_output=True, text=True,
                          check=True, stdin=subprocess.DEVNULL).stdout.strip()


def workers(*rows):
    return json.dumps({"ok": True, "result": {"workers": list(rows)}})


class LaneWaitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.t = Path(self.tmp.name).resolve()
        self.home = self.t / "home"
        self.home.mkdir()
        self.bin = self.t / "bin"
        self.bin.mkdir()
        for name, body in (("orca-ide", ORCA_STUB), ("gh", GH_STUB)):
            (self.bin / name).write_text(body)
            (self.bin / name).chmod(0o755)
        self.log = self.t / "stub.log"
        self.wt = self.t / "orca" / "app" / "lane-1"
        self.wt.mkdir(parents=True)
        git("init", "-q", "-b", "lane/x", cwd=self.wt)
        (self.wt / "src").mkdir()
        (self.wt / "src" / "main.py").write_text(f"token = '{SECRET}'\n")
        git("add", ".", cwd=self.wt)
        git("commit", "-q", "-m", "first", cwd=self.wt)
        self.scratch_root = self.t / "claude-scratch"
        self.scratch = self.scratch_root / ("-" + str(self.wt).strip("/").replace("/", "-")) / "s1" / "scratchpad"
        self.scratch.mkdir(parents=True)
        (self.scratch / "run.log").write_text("suite output\n")
        self.make_old()
        self.workers_file = self.t / "workers.json"
        self.workers_file.write_text(workers(self.worker()))
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("XDG_", "LANE_", "ORCA_", "GH_", "STUB_"))}
        self.env.update(testhome.env_for(self.home))
        self.env.update(PATH=f"{self.bin}:{os.environ['PATH']}", ORCA_CLI=str(self.bin / "orca-ide"),
                        STUB_LOG=str(self.log), STUB_WORKERS=str(self.workers_file), GIT_CONFIG_NOSYSTEM="1",
                        SOME_API_TOKEN=SECRET)
        self.children = []
        self.addCleanup(self.reap)

    def reap(self):
        for c in self.children:
            c.kill()
            c.wait()

    def worker(self, state="ready", terminal="retained", liveness="live", dispatch=DISPATCH, wt=None):
        return {"dispatchId": dispatch, "taskId": "task_x", "state": state, "liveness": liveness,
                "terminalState": terminal, "workspace": f"ws-id::{wt or self.wt}", "host": "local"}

    def set_workers(self, *rows):
        self.workers_file.write_text(workers(*rows))

    def make_old(self, minutes=120):
        old = time.time() - minutes * 60
        for base in (self.wt, self.scratch_root):
            for p in [base, *base.rglob("*")]:
                if not p.is_symlink():
                    os.utime(p, (old, old))

    def child(self, busy: bool):
        code = "while True: pass" if busy else "import time; time.sleep(600)"
        c = subprocess.Popen([sys.executable, "-c", code], cwd=self.wt, stdin=subprocess.DEVNULL)
        self.children.append(c)
        self.settle(c, busy)
        return c

    def settle(self, c, busy: bool):
        """Wait until the child has started: busy, its cpu ticks move; asleep, it is in state S with stable ticks."""
        def read():
            raw = Path(f"/proc/{c.pid}/stat").read_text().rpartition(")")[2].split()
            return raw[0], int(raw[11]) + int(raw[12])
        deadline, prev = time.time() + 20, None
        while time.time() < deadline:
            now = read()
            if busy and prev and now[1] > prev[1]:
                return
            if not busy and prev and now[0] == "S" and now[1] == prev[1]:
                return
            prev = now
            time.sleep(0.2)
        self.fail("the child did not settle")

    def heavy_waiter(self, queued: bool):
        """A stand-in for lane-heavy in the worktree: bash running a script named lane-heavy, which polls with sleep
        (queued) or has a job child running (a held slot)."""
        d = self.t / "tools"
        d.mkdir(exist_ok=True)
        script = d / "lane-heavy"
        job = "" if queued else f"{sys.executable} -c 'import time; time.sleep(600)' &\n"
        script.write_text("#!/usr/bin/env bash\necho 'waiting for a turn' >&2\n" + job + "while :; do sleep 1; done\n")
        script.chmod(0o755)
        c = subprocess.Popen(["bash", str(script), "python3", "tests/run.py"], cwd=self.wt,
                             stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.children.append(c)
        time.sleep(1.5)  # bash, its sleep and (when running) the job child are up
        return c

    def checks(self, *buckets):
        f = self.t / "checks.json"
        f.write_text(json.dumps([{"name": f"job{i}", "bucket": b, "state": b.upper()} for i, b in enumerate(buckets)]))
        self.env["GH_CHECKS"] = str(f)

    def pr(self, number=7, state="OPEN"):
        f = self.t / "prs.json"
        f.write_text(json.dumps([{"number": number, "headRefOid": git("rev-parse", "HEAD", cwd=self.wt),
                                  "url": f"https://example.invalid/pr/{number}", "state": state}]))
        self.env["GH_PRS"] = str(f)

    def run_wait(self, *args, env=None, timeout=60):
        return subprocess.run([sys.executable, str(SCRIPT), *args, "--scratch-root", str(self.scratch_root),
                               "--sample", "1"], capture_output=True, text=True, env=env or self.env, timeout=timeout,
                              stdin=subprocess.DEVNULL, cwd=self.t)

    def verdict(self, r):
        return r.stdout.splitlines()[0] if r.stdout else ""

    # -- bad input
    def test_bad_input_is_exit_2(self):
        for args in ([], ["nothing-like-either"], [str(self.t / "gone")], ["ctx_unknown000000"],
                     [str(self.wt), "--idle-min", "soon"], [str(self.wt), "--idle-min", "-3"]):
            r = self.run_wait(*args)
            self.assertEqual(r.returncode, 2, (args, r.stdout, r.stderr))
            self.assertTrue(r.stderr.startswith("lane-wait:") or "usage:" in r.stderr, (args, r.stderr))

    def test_an_unknown_dispatch_is_named_not_guessed(self):
        r = self.run_wait("ctx_unknown000000")
        self.assertEqual(r.returncode, 2)
        self.assertIn("ctx_unknown000000", r.stderr)
        self.assertIn("worker-list", r.stderr)

    def test_a_cut_worker_list_is_said(self):
        # review r1 m2: a cut list was silent, and a dispatch not read was said to be no worker's
        self.workers_file.write_text(json.dumps({"ok": True, "result": {"workers": [self.worker()],
                                                                        "nextCursor": "more"}}))
        r = self.run_wait("ctx_unknown000000")
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("no worker among those read has dispatch ctx_unknown000000", r.stderr)
        self.assertIn("Orca's worker list is cut at 100 pages", r.stderr)
        for target in (DISPATCH, str(self.wt)):
            r = self.run_wait(target)
            (line,) = [l for l in r.stdout.splitlines() if l.startswith("worker: ")]
            self.assertIn("Orca's worker list is cut at 100 pages", line, r.stdout)

    def test_a_dispatch_id_with_orca_down_is_exit_2_and_says_why(self):
        r = self.run_wait(DISPATCH, env={**self.env, "ORCA_FAIL": "1"})
        self.assertEqual(r.returncode, 2)
        self.assertIn("Orca is not running", r.stderr)

    def test_a_folder_that_is_no_git_worktree_still_gets_the_local_evidence(self):
        plain = self.t / "plain"
        plain.mkdir()
        (plain / "f").write_text("x")
        r = self.run_wait(str(plain), "--idle-min", "1")
        self.assertIn(r.returncode, (0, 3), r.stderr)
        self.assertIn("no git branch", r.stdout)

    # -- the verdicts
    def test_a_busy_child_is_working_and_its_cpu_is_moving(self):
        self.child(busy=True)
        r = self.run_wait(DISPATCH)
        self.assertEqual((r.returncode, self.verdict(r)), (0, "lane-wait: working"), r.stdout + r.stderr)
        self.assertIn("cpu moving", r.stdout)
        self.assertIn("python", r.stdout)  # the process name

    def test_a_sleeping_child_is_alive_but_does_not_make_it_working(self):
        self.child(busy=False)
        r = self.run_wait(DISPATCH)
        self.assertIn("cpu idle", r.stdout)
        self.assertEqual((r.returncode, self.verdict(r)), (3, "lane-wait: stalled"), r.stdout)

    def test_a_recent_file_change_in_the_worktree_is_working(self):
        (self.wt / "src" / "out.log").write_text("progress\n")
        r = self.run_wait(DISPATCH)
        self.assertEqual((r.returncode, self.verdict(r)), (0, "lane-wait: working"), r.stdout)
        self.assertIn("src/out.log", r.stdout)

    def test_a_recent_change_in_the_agent_scratch_is_working(self):
        (self.scratch / "run.log").write_text("more suite output\n")
        r = self.run_wait(DISPATCH)
        self.assertEqual((r.returncode, self.verdict(r)), (0, "lane-wait: working"), r.stdout)
        self.assertIn("run.log", r.stdout)

    def test_the_tasks_output_of_the_agent_counts_too(self):
        tasks = self.scratch.parent / "tasks"
        tasks.mkdir()
        (tasks / "bg1.output").write_text("tick\n")
        r = self.run_wait(DISPATCH)
        self.assertEqual((r.returncode, self.verdict(r)), (0, "lane-wait: working"), r.stdout)
        self.assertIn("bg1.output", r.stdout)

    def test_pending_checks_and_nothing_local_is_waiting_ci(self):
        self.child(busy=False)
        self.pr()
        self.checks("pass", "pending", "pending")
        r = self.run_wait(DISPATCH)
        self.assertEqual((r.returncode, self.verdict(r)), (0, "lane-wait: waiting-ci"), r.stdout)
        self.assertIn("#7", r.stdout)
        self.assertIn("2 pending", r.stdout)

    def test_working_wins_over_pending_checks(self):
        self.child(busy=True)
        self.pr()
        self.checks("pending")
        r = self.run_wait(DISPATCH)
        self.assertEqual(self.verdict(r), "lane-wait: working", r.stdout)

    def test_nothing_moving_and_no_pending_checks_is_stalled_exit_3(self):
        self.pr()
        self.checks("pass", "fail")
        r = self.run_wait(DISPATCH)
        self.assertEqual((r.returncode, self.verdict(r)), (3, "lane-wait: stalled"), r.stdout)
        self.assertIn("1 failed", r.stdout)
        self.assertIn("1 passed", r.stdout)

    def test_no_pr_is_said_and_can_stall(self):
        r = self.run_wait(DISPATCH)
        self.assertEqual((r.returncode, self.verdict(r)), (3, "lane-wait: stalled"), r.stdout)
        self.assertIn("no PR", r.stdout)

    def test_gh_missing_is_said_and_the_local_evidence_still_decides(self):
        tools = self.t / "tools"  # a PATH with git and python and no gh
        tools.mkdir()
        for name in ("git",):
            (tools / name).symlink_to(shutil.which(name))
        r = self.run_wait(DISPATCH, env={**self.env, "PATH": str(tools)})
        self.assertEqual((r.returncode, self.verdict(r)), (3, "lane-wait: stalled"), r.stdout + r.stderr)
        self.assertIn("PR: could not check (gh is not installed", r.stdout)

    def test_gh_failing_is_said_and_never_a_failure_of_the_command(self):
        self.child(busy=True)
        r = self.run_wait(DISPATCH, env={**self.env, "GH_FAIL": "not logged in"})
        self.assertEqual((r.returncode, self.verdict(r)), (0, "lane-wait: working"), r.stdout + r.stderr)
        self.assertIn("PR: could not check", r.stdout)

    def test_idle_min_moves_the_threshold(self):
        (self.wt / "src" / "out.log").write_text("progress\n")
        old = time.time() - 20 * 60
        os.utime(self.wt / "src" / "out.log", (old, old))
        self.assertEqual(self.run_wait(DISPATCH).returncode, 3)  # 20 min is past the default 15
        r = self.run_wait(DISPATCH, "--idle-min", "30")
        self.assertEqual((r.returncode, self.verdict(r)), (0, "lane-wait: working"), r.stdout)

    # -- done
    def test_a_worker_that_reported_is_done(self):
        self.set_workers(self.worker(state="succeeded", terminal="retained"))
        r = self.run_wait(DISPATCH)
        self.assertEqual((r.returncode, self.verdict(r)), (0, "lane-wait: done"), r.stdout)

    def test_a_released_worker_is_done(self):
        self.set_workers(self.worker(state="ready", terminal="released", liveness="exited"))
        r = self.run_wait(DISPATCH)
        self.assertEqual((r.returncode, self.verdict(r)), (0, "lane-wait: done"), r.stdout)

    def test_a_worktree_path_with_only_finished_workers_is_done(self):
        self.set_workers(self.worker(state="succeeded"), self.worker(state="failed", dispatch="ctx_bbbbbbbbbbbb"))
        r = self.run_wait(str(self.wt))
        self.assertEqual((r.returncode, self.verdict(r)), (0, "lane-wait: done"), r.stdout)

    def test_a_worktree_path_with_a_live_worker_among_finished_ones_is_not_done(self):
        self.set_workers(self.worker(state="succeeded"), self.worker(state="ready", dispatch="ctx_bbbbbbbbbbbb"))
        r = self.run_wait(str(self.wt))
        self.assertEqual((r.returncode, self.verdict(r)), (3, "lane-wait: stalled"), r.stdout)
        self.assertIn("ctx_bbbbbbbbbbbb", r.stdout)

    def test_a_worktree_path_works_without_orca(self):
        self.child(busy=True)
        r = self.run_wait(str(self.wt), env={**self.env, "ORCA_FAIL": "1"})
        self.assertEqual((r.returncode, self.verdict(r)), (0, "lane-wait: working"), r.stdout)
        self.assertIn("worker: not known", r.stdout)

    def test_the_dispatch_resolves_to_its_worktree(self):
        other = self.t / "orca" / "app" / "lane-2"
        other.mkdir()
        self.set_workers(self.worker(wt=other))
        r = self.run_wait(DISPATCH)
        self.assertIn(str(other), r.stdout)
        self.assertNotIn(str(self.wt), r.stdout)

    # -- what it prints and never does
    def test_it_prints_names_times_and_sizes_never_contents_or_secrets(self):
        self.child(busy=True)
        (self.scratch / "run.log").write_text(f"{SECRET}\n")
        r = self.run_wait(DISPATCH)
        self.assertNotIn(SECRET, r.stdout + r.stderr)
        self.assertNotIn("SOME_API_TOKEN", r.stdout + r.stderr)
        self.assertRegex(r.stdout, r"run\.log")
        self.assertRegex(r.stdout, r"\b\d+ (B|KB)\b")

    def test_it_only_reads(self):
        self.child(busy=True)
        self.pr()
        self.checks("pending")

        def tree():
            return sorted((str(p), p.stat().st_mtime_ns) for p in self.wt.rglob("*")
                          if ".git" not in p.relative_to(self.wt).parts)
        before = tree()
        r = self.run_wait(DISPATCH)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(before, tree())
        self.assertIsNone(self.children[0].poll(), "it killed the child")
        calls = self.log.read_text().splitlines()
        self.assertTrue(calls)
        for c in calls:
            if c.startswith("orca "):
                self.assertRegex(c, r"^orca orchestration worker-list --json( --cursor \S+)?$", c)
            else:
                self.assertRegex(c, r"^gh (pr list|api|pr checks) ", c)

    def test_each_process_of_the_worktree_is_listed_with_its_age(self):
        self.child(busy=False)
        r = self.run_wait(DISPATCH)
        self.assertRegex(r.stdout, r"pid \d+ python\S* +age \d+(s|m|h)")

    # -- review round 1 (PR #104 @4dc0b9b)
    def test_a_lane_queued_for_a_lane_heavy_slot_is_queued_not_stalled(self):
        self.heavy_waiter(queued=True)
        r = self.run_wait(DISPATCH)
        self.assertEqual((r.returncode, self.verdict(r)), (0, "lane-wait: queued"), r.stdout + r.stderr)
        self.assertIn("lane-heavy", r.stdout)
        self.assertNotIn(str(self.t / "tools"), r.stdout)  # never its argv

    def test_a_lane_heavy_that_runs_its_job_and_is_quiet_is_not_queued(self):
        self.heavy_waiter(queued=False)
        r = self.run_wait(DISPATCH)
        self.assertEqual((r.returncode, self.verdict(r)), (3, "lane-wait: stalled"), r.stdout + r.stderr)

    def test_queued_does_not_hide_pending_ci_or_working(self):
        self.heavy_waiter(queued=True)
        (self.wt / "src" / "out.log").write_text("x\n")
        r = self.run_wait(DISPATCH)
        self.assertEqual(self.verdict(r), "lane-wait: working", r.stdout)

    def test_an_agent_that_exited_without_reporting_is_stalled_not_done(self):
        self.set_workers(self.worker(state="ready", terminal="retained", liveness="exited"))
        r = self.run_wait(DISPATCH)
        self.assertEqual((r.returncode, self.verdict(r)), (3, "lane-wait: stalled"), r.stdout)
        self.assertIn("the worker's agent exited without reporting", r.stdout)

    def test_an_exited_agent_is_stalled_even_with_a_recent_file(self):
        self.set_workers(self.worker(state="running", terminal="retained", liveness="exited"))
        (self.wt / "src" / "out.log").write_text("x\n")
        r = self.run_wait(DISPATCH)
        self.assertEqual((r.returncode, self.verdict(r)), (3, "lane-wait: stalled"), r.stdout)

    def test_a_finished_state_with_an_exited_agent_is_done(self):
        self.set_workers(self.worker(state="succeeded", terminal="retained", liveness="exited"))
        r = self.run_wait(DISPATCH)
        self.assertEqual((r.returncode, self.verdict(r)), (0, "lane-wait: done"), r.stdout)

    def test_checks_that_could_not_be_read_are_not_called_no_check_pending(self):
        r = self.run_wait(DISPATCH, env={**self.env, "GH_FAIL": "not logged in"})
        self.assertEqual((r.returncode, self.verdict(r)), (3, "lane-wait: stalled"), r.stdout)
        self.assertIn("checks could not be read", r.stdout)
        self.assertNotIn("no check is pending", r.stdout)

    def test_checks_that_were_read_say_none_is_pending(self):
        self.pr()
        self.checks("pass")
        r = self.run_wait(DISPATCH)
        self.assertIn("no check is pending", r.stdout)

    def test_a_gone_worktree_under_an_unfinished_worker_is_stalled_with_its_reason(self):
        gone = self.t / "orca" / "app" / "lane-9"
        self.set_workers(self.worker(wt=gone))
        r = self.run_wait(DISPATCH)
        self.assertEqual((r.returncode, self.verdict(r)), (3, "lane-wait: stalled"), r.stdout + r.stderr)
        self.assertIn("worktree is gone", r.stdout)

    def test_the_root_the_home_and_what_is_above_it_are_refused(self):
        for target in ("/", str(self.home), str(self.t)):
            r = self.run_wait(target)
            self.assertEqual(r.returncode, 2, (target, r.stdout))
            self.assertIn("refuses", r.stderr)
        self.set_workers(self.worker(wt=self.home))
        r = self.run_wait(DISPATCH)
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("refuses", r.stderr)

    def test_a_folder_below_home_is_accepted(self):
        below = self.home / "proj"
        below.mkdir()
        (below / "f").write_text("x")
        r = self.run_wait(str(below), "--idle-min", "1")
        self.assertIn(r.returncode, (0, 3), r.stderr)

    def test_a_symlinked_workspace_path_still_finds_its_processes(self):
        link = self.t / "link"
        link.symlink_to(self.wt)
        self.set_workers(self.worker(wt=link))
        self.child(busy=True)
        r = self.run_wait(DISPATCH)
        self.assertEqual(self.verdict(r), "lane-wait: working", r.stdout)
        self.assertIn("cpu moving", r.stdout)

    def test_a_file_dated_in_the_future_does_not_keep_a_lane_working(self):
        f = self.wt / "src" / "future.log"
        f.write_text("x\n")
        future = time.time() + 7 * 86400
        os.utime(f, (future, future))
        r = self.run_wait(DISPATCH)
        self.assertEqual((r.returncode, self.verdict(r)), (3, "lane-wait: stalled"), r.stdout)
        self.assertNotIn("future.log", r.stdout)

    def test_the_front_door_forms_run_the_script(self):
        self.child(busy=True)
        for argv in (["lane-wait"], ["lane", "wait"]):
            r = subprocess.run([sys.executable, str(FRONT), *argv, DISPATCH, "--scratch-root", str(self.scratch_root),
                                "--sample", "1"], capture_output=True, text=True, env=self.env, timeout=60,
                               stdin=subprocess.DEVNULL, cwd=self.t)
            self.assertEqual((r.returncode, self.verdict(r)), (0, "lane-wait: working"), (argv, r.stdout, r.stderr))

    def test_the_help_line_is_on_the_front_door_screen(self):
        r = subprocess.run([sys.executable, str(FRONT), "help"], capture_output=True, text=True, env=self.env,
                           timeout=30, stdin=subprocess.DEVNULL)
        self.assertIn("lane-control lane wait", r.stdout)
        self.assertTrue(all(len(line) <= 100 for line in r.stdout.splitlines()))


if __name__ == "__main__":
    unittest.main()
