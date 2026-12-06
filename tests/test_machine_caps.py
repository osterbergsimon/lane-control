"""lane-heavy and lane-room against stubbed systemd and a fake /proc; only temp dirs, and no real load."""
import testhome  # noqa: F401,I001  first: temp HOME and XDG_*, and the watch on the real ones
import fcntl
import os
import re
import shutil
import signal
import stat
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HEAVY = ROOT / "scripts" / "lane-heavy"
ROOM = ROOT / "scripts" / "lane-room"
LIMITS = ROOT / "scripts" / "lane-limits.sh"
EXAMPLE = ROOT / "core" / "limits.example.sh"
TIMEOUT = 60   # the ceiling of a wait on something observable; generous, since a loaded machine is slow and not broken

# The fake scope: the probe answers with a real memory limit, anything else runs the command after `--`. Like the real
# one it rewrites $$ to $ in the command unless told not to; old-systemd refuses that option and does not rewrite, unless
# old-expands says it does too.
SYSTEMD_RUN = """#!/usr/bin/env sh
echo "$*" >> "$STUB_DIR/systemd-run.log"
limit=1073741824
cpu=100000
[ -e "$STUB_DIR/no-cpu" ] && cpu=max
expand=1
case "$*" in *--expand-environment=no*)
  [ -e "$STUB_DIR/old-systemd" ] && { echo "unrecognized option" >&2; exit 1; }
  expand= ;;
esac
[ -e "$STUB_DIR/old-systemd" ] && [ ! -e "$STUB_DIR/old-expands" ] && expand=
# The probe reads its scope's limits and its slice's: the slot's own slice holds the same ones, unless slice-uncapped.
slice="$limit $cpu"
[ -e "$STUB_DIR/slice-uncapped" ] && slice="max max"
case "$*" in *-probe*)
  [ -e "$STUB_DIR/no-scope" ] && exit 1
  if [ -n "$expand" ]; then echo "\\$ $limit $cpu $slice"; else echo "\\$\\$ $limit $cpu $slice"; fi
  exit 0 ;;
esac
while [ "$1" != "--" ]; do shift; done
shift
if [ -n "$expand" ]; then
  for a; do shift; set -- "$@" "$(printf %s "$a" | sed 's/[$][$]/$/g')"; done
fi
exec "$@"
"""
SYSTEMCTL = """#!/usr/bin/env sh
echo "$*" >> "$STUB_DIR/systemctl.log"
case "$*" in
  *ControlGroup*) for last; do :; done; if [ -e "$STUB_DIR/cg.$last" ]; then cat "$STUB_DIR/cg.$last"; else echo /slot; fi ;;
  *" kill "*) : > "$STUB_DIR/killed" ;;
  *MemoryMax*) if [ -e "$STUB_DIR/slice-unlimited" ]; then echo infinity; else echo 10737418240; fi ;;
  *show*) [ -e "$STUB_DIR/scope-result" ] && cat "$STUB_DIR/scope-result" ;;
esac
exit 0
"""

# The slot's slice: StartTransientUnit through busctl; no-slice makes the host refuse it.
BUSCTL = """#!/usr/bin/env sh
echo "$*" >> "$STUB_DIR/busctl.log"
[ -e "$STUB_DIR/no-slice" ] && exit 1
exit 0
"""
SHIM = ROOT / "core" / "scripts" / "lane-heavy-bin" / "systemd-run"
REAL_SYSTEMD = os.environ.get("LANE_TEST_REAL_SYSTEMD") == "1"


def started_at(pid):
    """When the process began: field 22 of its stat, ticks since boot."""
    return Path(f"/proc/{pid}/stat").read_text().rpartition(") ")[2].split()[19]


class Machine(unittest.TestCase):
    """A fake 12-core, 64G machine with a free slot directory."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.proc = self.dir / "proc"
        self.stubs = self.dir / "stubs"
        self.proc.mkdir()
        self.stubs.mkdir()
        self.set_proc(avail_gb=40)
        self.task(900, "init", "S")   # a readable /proc always has tasks; an empty one is "cannot read"
        (self.proc / "vmstat").write_text("oom_kill 5\n")
        self.limits = self.dir / "limits.sh"
        self.write_limits(LANE_HEAVY_SLOTS=1, LANE_HEAVY_MEM_GB=3, LANE_HEAVY_POLL_SECS=0.05)
        self.stub("nproc", "#!/usr/bin/env sh\necho 12\n")
        self.stub("systemd-run", SYSTEMD_RUN)
        self.stub("systemctl", SYSTEMCTL)
        self.stub("busctl", BUSCTL)
        self.env = dict(os.environ, PATH=f"{self.stubs}:{os.environ['PATH']}", STUB_DIR=str(self.stubs),
                        LANE_PROC_DIR=str(self.proc), LANE_STATE_DIR=str(self.dir / "state"),
                        LANE_LIMITS_FILE=str(self.limits), LANE_CGROUP_DIR=str(self.dir / "cgroup"),
                        LANE_AWAY_FILE=str(self.dir / "away"), LANE_HOUR="12",
                        LANE_BUDGET_STOPPED_FILE=str(self.dir / "budget-stopped"))
        # a CI run of this suite is no CI job, and a run inside lane-heavy's job is not that job (lc-8me B1)
        for name in ("LANE_HEAVY_HOLDS_SLOT", "GITHUB_ACTIONS", "LANE_HEAVY_CI", "LANE_HEAVY_SLICE",
                     "LANE_HEAVY_SYSTEMD_RUN"):
            self.env.pop(name, None)

    def stub(self, name, body):
        path = self.stubs / name
        path.write_text(body)
        path.chmod(path.stat().st_mode | stat.S_IXUSR)

    def set_proc(self, avail_gb):
        (self.proc / "meminfo").write_text(f"MemTotal: {64 * 1048576} kB\nMemAvailable: {avail_gb * 1048576} kB\n")

    def task(self, pid, comm, state="R", nice=0, policy=0, tid=None, ppid=0):
        """A thread's stat file as the kernel writes it: 52 fields, comm in parentheses, nice 19th, policy 41st."""
        f = ["0"] * 53
        f[1], f[2], f[3], f[4], f[19], f[41] = str(pid), f"({comm})", state, str(ppid), str(nice), str(policy)
        d = self.proc / str(pid) / "task" / str(tid or pid)
        d.mkdir(parents=True, exist_ok=True)
        (d / "stat").write_text(" ".join(f[1:]) + "\n")
        return d / "stat"

    def write_limits(self, **settings):
        # lane-room samples three times, instantly, unless a test asks otherwise.
        settings = {"LANE_ROOM_SAMPLES": 3, "LANE_ROOM_SAMPLE_SECS": 0, **settings}
        new = self.limits.with_suffix(".next")
        new.write_text("".join(f"{k}={v}\n" for k, v in settings.items()) +
                       'echo $$ >>"$STUB_DIR/limits.reads"\n')   # who read them: a waiter does at every poll
        os.replace(new, self.limits)   # a waiter polling beside us never reads half a file

    def reads(self, p):
        """How often the lane-heavy `p` has read the limits."""
        f = self.stubs / "limits.reads"
        return f.read_text().split().count(str(p.pid)) if f.exists() else 0

    def limits_seen(self, cores=12, mem_gb=64):
        self.stub("nproc", f"#!/usr/bin/env sh\necho {cores}\n")
        (self.proc / "meminfo").write_text(f"MemTotal: {mem_gb * 1048576} kB\nMemAvailable: 1048576 kB\n")
        names = ("LANE_RESERVE_GB LANE_HEAVY_SLOTS LANE_HEAVY_MEM_GB LANE_CI_SLOTS LANE_CI_MEM_GB LANE_CI_CPU_PCT "
                 "LANE_ROOM_MIN_MEM_GB LANE_ROOM_MAX_LOAD LANE_ROOM_MAX_AGENTS LANE_ROOM_SAMPLES "
                 "LANE_LIGHT_SLOTS LANE_LIGHT_MEM_GB LANE_HEAVY_STALL_MIN LANE_HEAVY_MAX_CPU_PRESSURE").split()
        show = "; ".join(f'echo "{n}=${n}"' for n in names) + '; echo "presence=$LANE_PRESENCE,$LANE_PRESENCE_WHY,$LANE_OWNER_AWAY"'

        r = subprocess.run(["bash", "-c", f". {LIMITS}; {show}"], env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.stderr = r.stderr
        seen = dict(l.split("=", 1) for l in r.stdout.splitlines())
        self.presence = seen.pop("presence")
        return {k: int(v) for k, v in seen.items()}

    def job_lines(self):
        return [l for l in (self.stubs / "systemd-run.log").read_text().splitlines() if "-probe" not in l]

    def heavy(self, *cmd, **kw):
        return subprocess.run([str(HEAVY), *cmd], env=self.env, capture_output=True, text=True, timeout=TIMEOUT, **kw)

    def start(self, *cmd):
        p = subprocess.Popen([str(HEAVY), *cmd], env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True)
        self.addCleanup(self.reap, p)
        return p

    @staticmethod
    def reap(p):
        if p.poll() is None:
            p.kill()
        p.communicate()

    def wait_for(self, path, seconds=TIMEOUT):
        end = time.monotonic() + seconds
        while not path.exists():
            self.assertLess(time.monotonic(), end, f"{path} never appeared")
            time.sleep(0.02)

    def said(self, p):
        """The next line `p` writes to stderr ('' when it ends without one). A waiter's first is its wait line: until
        it is read, `p` may not have asked for a slot, however long the test slept."""
        line = []
        reader = threading.Thread(target=lambda: line.append(p.stderr.readline()), daemon=True)
        reader.start()
        reader.join(TIMEOUT)
        if reader.is_alive():
            p.kill()
            reader.join()
            self.fail(f"nothing on stderr in {TIMEOUT} s")
        return line[0]

    def rest(self, p):
        """What `p`, which must end by itself and well, wrote to stderr after the lines `said` took. Not communicate():
        that skips what readline buffered."""
        self.assertEqual(p.wait(timeout=TIMEOUT), 0)
        return p.stderr.read()

    def assert_waits(self, p, marker, polls=3):
        """`p`, which has said that it waits, looks again and still does not start: it reads the limits `polls` more
        times, so at least `polls - 1` whole looks for a slot come after this call."""
        end, seen = time.monotonic() + TIMEOUT, self.reads(p)
        while self.reads(p) < seen + polls and p.poll() is None:
            self.assertLess(time.monotonic(), end, "the waiter stopped looking")
            time.sleep(0.02)
        self.assertIsNone(p.poll())
        self.assertFalse(marker.exists())

    def holder(self, name):
        """A job that holds a slot until its release file appears."""
        started, release = self.dir / f"{name}.started", self.dir / f"{name}.release"
        p = self.start("sh", "-c", f'touch {started}; until [ -e {release} ]; do sleep 0.02; done')
        self.wait_for(started)
        return p, release


class HeavyTests(Machine):
    def test_exit_code_passes_through(self):
        r = self.heavy("sh", "-c", "exit 7")
        self.assertEqual(r.returncode, 7)
        self.assertEqual(r.stderr, "")

    def test_stdin_and_stdout_are_the_commands(self):
        r = self.heavy("cat", input="through the gate\n")
        self.assertEqual((r.returncode, r.stdout), (0, "through the gate\n"))

    def test_runs_in_a_low_priority_memory_limited_scope(self):
        self.assertEqual(self.heavy("true").returncode, 0)
        run = [l for l in (self.stubs / "systemd-run.log").read_text().splitlines() if "-probe" not in l]
        self.assertEqual(len(run), 1)
        for needle in ("--user --scope", "MemoryMax=3G", "MemorySwapMax=0", "nice -n 19", "ionice -t -c 2 -n 7"):
            self.assertIn(needle, run[0])

    DOLLARS = 'x=kept; echo "$x $$"'

    def assert_dollars_survived(self, r):
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stdout, r"^kept \d+\n$")

    def test_dollars_reach_the_job_unchanged(self):
        r = self.heavy("sh", "-c", self.DOLLARS)
        self.assert_dollars_survived(r)
        self.assertEqual(r.stderr, "")
        self.assertIn("--expand-environment=no", self.job_lines()[0])

    def test_systemd_too_old_for_the_option_still_gets_the_scope(self):
        (self.stubs / "old-systemd").touch()
        r = self.heavy("sh", "-c", self.DOLLARS)
        self.assert_dollars_survived(r)
        self.assertEqual(r.stderr, "")
        self.assertNotIn("--expand-environment", self.job_lines()[0])
        self.assertIn("MemoryMax=3G", self.job_lines()[0])

    def test_a_scope_that_would_rewrite_the_job_is_not_used(self):
        (self.stubs / "old-systemd").touch()
        (self.stubs / "old-expands").touch()
        r = self.heavy("sh", "-c", self.DOLLARS)
        self.assert_dollars_survived(r)
        self.assertEqual(r.stderr.count("no memory limit"), 1)
        self.assertEqual(self.job_lines(), [])

    def test_no_working_scope_still_runs_and_says_so(self):
        (self.stubs / "no-scope").touch()
        r = self.heavy("sh", "-c", "exit 3")
        self.assertEqual(r.returncode, 3)
        self.assertEqual(r.stderr.count("no memory limit"), 1)

    def test_scope_that_ignores_the_limit_counts_as_no_limit(self):
        # systemd-run succeeds, but the memory controller is not delegated: the scope reads back as "max" or nothing.
        self.stub("systemd-run", SYSTEMD_RUN.replace("limit=1073741824", "limit=max"))
        r = self.heavy("true")
        self.assertEqual(r.returncode, 0)
        self.assertIn("no memory limit", r.stderr)

    def test_oom_killed_scope_is_plain(self):
        (self.stubs / "scope-result").write_text("ActiveState=failed\nResult=oom-kill\n")
        r = self.heavy("sh", "-c", "exit 143")
        self.assertEqual(r.returncode, 143)
        self.assertIn("OUT OF MEMORY", r.stderr)
        self.assertNotIn("POSSIBLE", r.stderr)
        self.assertIn("reset-failed", (self.stubs / "systemctl.log").read_text())

    def test_machine_wide_oom_during_a_failed_job_is_named(self):
        self.write_limits(LANE_HEAVY_SLOTS=1, LANE_HEAVY_MEM_GB=0, LANE_HEAVY_POLL_SECS=0.05)
        r = self.heavy("sh", "-c", f'echo "oom_kill 8" > {self.proc}/vmstat; exit 137')
        self.assertEqual(r.returncode, 137)
        self.assertIn("POSSIBLE OUT OF MEMORY", r.stderr)
        self.assertIn("killed 3 process", r.stderr)

    def test_ordinary_failure_mentions_no_oom(self):
        r = self.heavy("sh", "-c", "exit 1")
        self.assertEqual(r.returncode, 1)
        self.assertNotIn("OUT OF MEMORY", r.stderr)

    def test_waits_for_a_slot_and_says_so_once(self):
        holder, release = self.holder("first")
        marker = self.dir / "second.ran"
        waiter = self.start("sh", "-c", f"touch {marker}")
        said = self.said(waiter)
        self.assert_waits(waiter, marker, polls=10)   # many polls: the message must not repeat
        release.touch()
        err = said + self.rest(waiter)
        self.assertTrue(marker.exists())
        self.assertEqual(err.count("waiting for a turn"), 1, err)
        self.assertEqual(holder.wait(timeout=TIMEOUT), 0)

    def test_a_waiter_takes_a_slot_that_opens_while_it_waits(self):
        # Night starts, the owner leaves or the budget stops: the waiter does not keep looking for the day's slots.
        holder, release = self.holder("first")
        marker = self.dir / "second.ran"
        waiter = self.start("sh", "-c", f"touch {marker}")
        said = self.said(waiter)
        self.assert_waits(waiter, marker)
        self.write_limits(LANE_HEAVY_SLOTS=2, LANE_HEAVY_MEM_GB=3, LANE_HEAVY_POLL_SECS=0.05)
        err = said + self.rest(waiter)
        self.assertTrue(marker.exists())
        self.assertEqual(err.count("waiting for a turn"), 1, err)
        self.assertIsNone(holder.poll())             # the first job still holds its slot
        release.touch()
        self.assertEqual(holder.wait(timeout=TIMEOUT), 0)

    def test_when_night_begins_day_jobs_keep_their_memory_and_the_pool_holds(self):
        # 2 x 12G running by day; night brings 3 x 8G (24G pool). The third slot is free, but 12 + 12 + 8 > 24.
        self.write_limits(LANE_HEAVY_SLOTS=2, LANE_HEAVY_MEM_GB=12, LANE_HEAVY_POLL_SECS=0.02)
        (a, rel_a), (b, rel_b) = self.holder("day-a"), self.holder("day-b")
        self.write_limits(LANE_HEAVY_SLOTS=3, LANE_HEAVY_MEM_GB=8, LANE_HEAVY_POLL_SECS=0.02)
        m1, m2 = self.dir / "night-1.ran", self.dir / "night-2.ran"
        n1 = self.start("sh", "-c", f"touch {m1}; until [ -e {self.dir}/night.release ]; do sleep 0.02; done")
        said = self.said(n1)
        self.assertIn("hold 24G of the 24G pool", said)
        self.assert_waits(n1, m1)
        rel_a.touch()                                   # 12 + 8 = 20: fits
        self.wait_for(m1)
        n2 = self.start("sh", "-c", f"touch {m2}")
        self.assertIn("hold 20G of the 24G pool", self.said(n2))
        self.assert_waits(n2, m2)                       # 12 + 8 + 8 = 28: waits for the other day job
        rel_b.touch()
        self.rest(n2)
        (self.dir / "night.release").touch()
        self.assertEqual((said + self.rest(n1)).count("waiting for a turn"), 1)
        self.assertEqual((a.wait(timeout=TIMEOUT), b.wait(timeout=TIMEOUT)), (0, 0))

    def test_when_day_begins_night_jobs_keep_their_memory_and_the_pool_holds(self):
        self.write_limits(LANE_HEAVY_SLOTS=3, LANE_HEAVY_MEM_GB=8, LANE_HEAVY_POLL_SECS=0.02)
        held = [self.holder(f"night-{i}") for i in range(3)]
        self.write_limits(LANE_HEAVY_SLOTS=2, LANE_HEAVY_MEM_GB=12, LANE_HEAVY_POLL_SECS=0.02)
        marker = self.dir / "day.ran"
        day = self.start("sh", "-c", f"touch {marker}")
        self.assertIn("all 2 heavy-work slot(s)", self.said(day))
        held[0][1].touch()                              # slot 0 frees: 8 + 8 + 12 = 28 > 24
        self.assertEqual(held[0][0].wait(timeout=TIMEOUT), 0)
        self.assert_waits(day, marker)                  # it looks at the free slot, and the pool holds it
        held[1][1].touch()                              # 8 + 12 = 20
        self.rest(day)
        self.assertTrue(marker.exists())
        held[2][1].touch()
        for p, _ in held:
            self.assertEqual(p.wait(timeout=TIMEOUT), 0)

    def test_ci_admission_counts_slots_only_the_slice_holds_the_sum(self):
        # Each CI job may use the whole CI budget; the CI slice's MemoryMax bounds them together, so two 10G CI jobs
        # run at once in a 10G budget, and a third waits only for a slot.
        self.env["LANE_HEAVY_CI"] = "1"
        self.write_limits(LANE_HEAVY_SLOTS=1, LANE_HEAVY_MEM_GB=3, LANE_CI_MEM_GB=10, LANE_HEAVY_POLL_SECS=0.02)
        (a, rel_a), (b, rel_b) = self.holder("ci-a"), self.holder("ci-b")
        self.assertTrue(all("MemoryMax=10G" in l for l in self.job_lines()))
        marker = self.dir / "ci-c.ran"
        c = self.start("sh", "-c", f"touch {marker}")
        said = self.said(c)
        self.assertIn("all 2 CI heavy-work slot(s)", said)
        self.assert_waits(c, marker)
        rel_a.touch()
        self.assertNotIn("pool", said + self.rest(c))
        self.assertTrue(marker.exists())
        rel_b.touch()
        self.assertEqual((a.wait(timeout=TIMEOUT), b.wait(timeout=TIMEOUT)), (0, 0))

    def test_a_stale_size_on_a_free_slot_is_ignored(self):
        # A job that ended left its size behind: its slot is free, so its size counts for nothing.
        self.write_limits(LANE_HEAVY_SLOTS=2, LANE_HEAVY_MEM_GB=12, LANE_HEAVY_POLL_SECS=0.02)
        state = Path(self.env["LANE_STATE_DIR"])
        state.mkdir(mode=0o700, parents=True)
        for n in (0, 1):
            (state / f"heavy.{n}").touch()
            (state / f"heavy.{n}.gb").write_text("999\n")
        r = self.heavy("true")
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        holder, release = self.holder("one")
        r = self.heavy("true")                       # beside a running 12G job: 12 + 12 fits 24
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        release.touch()
        self.assertEqual(holder.wait(timeout=TIMEOUT), 0)

    def test_a_busy_slot_with_no_or_a_bad_size_counts_as_the_waiting_jobs_own(self):
        # Counted as the waiting job's own 12G, a 12G job fits beside it: the pool never blocks for ever on a lost,
        # junk or overlong size, and no wrapped number is printed.
        self.write_limits(LANE_HEAVY_SLOTS=2, LANE_HEAVY_MEM_GB=12, LANE_HEAVY_POLL_SECS=0.02)
        gb = Path(self.env["LANE_STATE_DIR"]) / "heavy.0.gb"
        for size in (None, "lots", "9" * 23):
            holder, release = self.holder(f"busy-{size and len(size)}")
            gb.unlink() if size is None else gb.write_text(size)
            r = self.heavy("true")
            self.assertEqual((r.returncode, r.stderr), (0, ""), size)
            release.touch()
            self.assertEqual(holder.wait(timeout=TIMEOUT), 0)

    def test_an_older_lane_limits_beside_it_still_runs_ci(self):
        # A hand copy of a new lane-heavy next to an old lane-limits.sh with none of the CI settings.
        d = self.dir / "old-install"
        d.mkdir()
        shutil.copy(HEAVY, d / "lane-heavy")
        (d / "lane-limits.sh").write_text(
            "LANE_PROC_DIR=${LANE_PROC_DIR:-/proc}\nLANE_HEAVY_SLOTS=1\nLANE_HEAVY_MEM_GB=3\nLANE_HEAVY_POLL_SECS=2\n")
        self.env["GITHUB_ACTIONS"] = "true"
        r = subprocess.run([str(d / "lane-heavy"), "sh", "-c", "exit 4"], env=self.env, capture_output=True, text=True,
                           timeout=TIMEOUT)
        self.assertEqual(r.returncode, 4, r.stderr)
        self.assertIn("--slice=ci.slice", self.job_lines()[0])

    def test_never_more_than_the_slots(self):
        self.write_limits(LANE_HEAVY_SLOTS=2, LANE_HEAVY_MEM_GB=0, LANE_HEAVY_POLL_SECS=0.02)
        log = self.dir / "overlap.log"
        script = f'echo in >> {log}; sleep 0.15; echo out >> {log}'
        jobs = [self.start("sh", "-c", script) for _ in range(5)]
        for j in jobs:
            j.communicate(timeout=TIMEOUT)
            self.assertEqual(j.returncode, 0)
        running = peak = 0
        for line in log.read_text().split():
            running += 1 if line == "in" else -1
            peak = max(peak, running)
        self.assertEqual(peak, 2)

    def test_killed_job_frees_its_slot(self):
        pidfile = self.dir / "job.pid"
        p = self.start("sh", "-c", f'echo $$ > {pidfile}.tmp; mv {pidfile}.tmp {pidfile}; exec sleep 60')
        self.wait_for(pidfile)
        os.kill(int(pidfile.read_text()), signal.SIGKILL)
        p.communicate(timeout=TIMEOUT)
        self.assertEqual(p.returncode, 137)
        r = self.heavy("true")
        self.assertEqual((r.returncode, r.stderr), (0, ""))

    def sigkill_the_gate(self):
        """SIGKILL lane-heavy while its job runs; the job's pid."""
        pidfile = self.dir / "job.pid"
        p = self.start("sh", "-c", f'echo $$ > {pidfile}.tmp; mv {pidfile}.tmp {pidfile}; exec sleep 60')
        self.wait_for(pidfile)
        job = int(pidfile.read_text())
        self.addCleanup(lambda: self.is_running(job) and os.kill(job, signal.SIGKILL))
        p.kill()
        p.wait(timeout=TIMEOUT)
        return job

    @unittest.skipIf(subprocess.run("setpriv --pdeathsig KILL true", shell=True, capture_output=True).returncode,
                     "this host's setpriv has no --pdeathsig")
    def test_sigkilled_gate_takes_the_job_with_it(self):
        job = self.sigkill_the_gate()
        end = time.time() + TIMEOUT
        while self.is_running(job):
            self.assertLess(time.time(), end, "the job outlived the gate")
            time.sleep(0.02)
        r = self.heavy("true")
        self.assertEqual((r.returncode, r.stderr), (0, ""))

    def test_setpriv_without_pdeathsig_is_not_used(self):
        self.stub("setpriv", '#!/usr/bin/env sh\necho "setpriv: unrecognized option" >&2\nexit 1\n')
        r = self.heavy("echo", "ran")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "ran"))
        job = self.sigkill_the_gate()   # the limit the header states: the job lives on, and the slot still frees
        self.assertTrue(self.is_running(job))
        r = self.heavy("true")
        self.assertEqual((r.returncode, r.stderr), (0, ""))

    def test_term_stops_the_job_and_reports_it(self):
        self.write_limits(LANE_HEAVY_SLOTS=1, LANE_HEAVY_MEM_GB=0, LANE_HEAVY_POLL_SECS=0.05)
        mark, done = self.dir / "term.started", self.dir / "term.handled"
        p = self.start("sh", "-c", f"trap 'touch {done}; exit 143' TERM; touch {mark}; while :; do sleep 0.02; done")
        self.wait_for(mark)
        p.terminate()
        p.communicate(timeout=TIMEOUT)
        self.assertEqual(p.returncode, 143)
        self.assertTrue(done.exists())
        self.assertEqual(self.heavy("true").returncode, 0)

    def test_term_stops_every_step_of_a_multi_step_job_without_a_scope(self):
        self.write_limits(LANE_HEAVY_SLOTS=1, LANE_HEAVY_MEM_GB=0, LANE_HEAVY_POLL_SECS=0.05)
        step, after = self.dir / "step.pid", self.dir / "after"
        inner = f"echo \\$\\$ > {step}.tmp; mv {step}.tmp {step}; exec sleep 60"
        p = self.start("sh", "-c", f'sh -c "{inner}"; touch {after}')
        self.wait_for(step)
        pid = int(step.read_text())
        self.addCleanup(lambda: self.is_running(pid) and os.kill(pid, signal.SIGKILL))
        p.terminate()
        p.communicate(timeout=TIMEOUT)
        self.assertEqual(p.returncode, 143)
        end = time.time() + TIMEOUT
        while self.is_running(pid):
            self.assertLess(time.time(), end, "a step of the job outlived the gate")
            time.sleep(0.02)
        time.sleep(0.1)
        self.assertFalse(after.exists(), "the job went on to its next step")

    @staticmethod
    def is_running(pid):
        try:
            return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
        except OSError:
            return False

    def test_daemon_left_behind_does_not_hold_the_slot(self):
        pidfile = self.dir / "daemon.pid"
        r = self.heavy("sh", "-c", f"sleep 60 >/dev/null 2>&1 </dev/null & echo $! > {pidfile}")
        self.assertEqual(r.returncode, 0)
        daemon = int(pidfile.read_text())
        self.addCleanup(lambda: os.kill(daemon, signal.SIGKILL) if Path(f"/proc/{daemon}").exists() else None)
        r = self.heavy("true")
        self.assertEqual((r.returncode, r.stderr), (0, ""))

    def test_nested_call_runs_inside_the_slot(self):
        r = self.heavy(str(HEAVY), "sh", "-c", "exit 4")
        self.assertEqual(r.returncode, 4)
        self.assertNotIn("waiting", r.stderr)

    def test_a_read_only_slot_file_still_takes_the_slot_and_stays_empty(self):
        # A slot file the lane can lock and not write.
        state = Path(self.env["LANE_STATE_DIR"])
        state.mkdir(mode=0o700, parents=True, exist_ok=True)
        slot = state / "heavy.0"
        slot.touch()
        slot.chmod(0o444)
        self.addCleanup(slot.chmod, 0o644)
        self.env["LANE_HEAVY_SLOTS"] = "1"
        r = self.heavy("true")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("without the machine-wide limit", r.stderr)
        self.assertEqual(slot.stat().st_size, 0)

    def test_the_gate_creates_a_missing_slot_file(self):
        state = Path(self.env["LANE_STATE_DIR"])
        self.env["LANE_HEAVY_SLOTS"] = "1"
        self.assertEqual(self.heavy("true").returncode, 0)
        self.assertTrue((state / "heavy.0").is_file())

    def test_a_ci_job_takes_a_ci_slot_in_the_ci_slice(self):
        state = Path(self.env["LANE_STATE_DIR"])
        for flag in ({"GITHUB_ACTIONS": "true"}, {"LANE_HEAVY_CI": "1"}):
            env = {k: v for k, v in self.env.items() if k not in ("GITHUB_ACTIONS", "LANE_HEAVY_CI")}
            self.env = {**env, **flag}
            (self.stubs / "systemd-run.log").unlink(missing_ok=True)
            r = self.heavy("sh", "-c", "exit 5")
            self.assertEqual((r.returncode, r.stderr), (5, ""), flag)
            self.assertRegex(self.job_lines()[0], r"--slice=ci-lane_heavy_\d+_\d+\.slice ")   # its own, in the CI slice
        self.assertTrue((state / "ci-heavy.0").is_file())
        self.assertFalse((state / "heavy.0").exists())

    def test_a_lane_job_stays_out_of_the_ci_slice(self):
        self.env.pop("GITHUB_ACTIONS", None)
        for off in ("", "0", "false", "no"):
            self.env["LANE_HEAVY_CI"] = off
            (self.stubs / "systemd-run.log").unlink(missing_ok=True)
            self.assertEqual(self.heavy("true").returncode, 0)
            self.assertNotIn("ci", re.search(r"--slice=(\S+)", self.job_lines()[0]).group(1))

    def test_ci_never_waits_behind_lanes_and_has_its_own_limit(self):
        self.write_limits(LANE_HEAVY_SLOTS=1, LANE_CI_SLOTS=1, LANE_HEAVY_MEM_GB=3, LANE_HEAVY_POLL_SECS=0.02)
        holder, release = self.holder("lane")
        self.env["GITHUB_ACTIONS"] = "true"
        r = self.heavy("true")                       # the lane holds the only lane slot; CI goes straight in
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        ci, ci_release = self.holder("ci")           # the one CI slot is taken: the next CI job waits for it
        marker = self.dir / "ci2.ran"
        waiter = self.start("sh", "-c", f"touch {marker}")
        said = waiter.stderr.readline()              # a fixed sleep lost to a slow start on a loaded machine
        self.assertIn("all 1 CI heavy-work slot(s)", said)
        self.assertFalse(marker.exists())
        ci_release.touch()
        waiter.communicate(timeout=TIMEOUT)
        self.assertTrue(marker.exists())
        release.touch()
        self.assertEqual((holder.wait(timeout=TIMEOUT), ci.wait(timeout=TIMEOUT)), (0, 0))

    def test_a_ci_job_has_the_ci_memory_limit_and_names_it_on_oom(self):
        self.env["LANE_HEAVY_CI"] = "1"
        self.write_limits(LANE_HEAVY_SLOTS=1, LANE_HEAVY_MEM_GB=3, LANE_CI_MEM_GB=10)   # each CI job: the whole budget
        (self.stubs / "scope-result").write_text("ActiveState=failed\nResult=oom-kill\n")
        r = self.heavy("sh", "-c", "exit 137")
        self.assertIn("MemoryMax=10G", self.job_lines()[0])
        self.assertIn("hit its 10G limit", r.stderr)
        self.assertIn("raise LANE_CI_MEM_GB", r.stderr)

    def test_a_ci_slice_with_no_memory_limit_is_named(self):
        self.env["LANE_HEAVY_CI"] = "1"
        (self.stubs / "slice-unlimited").touch()
        r = self.heavy("true")
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stderr.count("ci.slice has no MemoryMax"), 1, r.stderr)

    def test_the_ci_slice_is_a_setting_and_a_bad_one_falls_back(self):
        self.env["LANE_HEAVY_CI"] = "1"
        self.write_limits(LANE_HEAVY_SLOTS=1, LANE_HEAVY_MEM_GB=3, LANE_CI_SLICE="runners.slice")
        self.assertEqual(self.heavy("true").returncode, 0)
        self.assertIn("--slice=runners-lane_heavy_", self.job_lines()[-1])
        self.write_limits(LANE_HEAVY_SLOTS=1, LANE_HEAVY_MEM_GB=3, LANE_CI_SLICE="'x y'")
        r = self.heavy("true")
        self.assertEqual(r.returncode, 0)
        self.assertIn("LANE_CI_SLICE", r.stderr)
        self.assertIn("--slice=ci-lane_heavy_", self.job_lines()[-1])

    def test_missing_command_takes_no_slot_and_exits_127(self):
        self.assertEqual(self.heavy("no-such-command-here").returncode, 127)
        self.assertFalse((self.dir / "state").exists())

    def test_unusable_state_dir_still_runs_and_says_so(self):
        blocked = self.dir / "a-file"
        blocked.touch()
        self.env["LANE_STATE_DIR"] = str(blocked / "state")
        r = self.heavy("sh", "-c", "exit 6")
        self.assertEqual(r.returncode, 6)
        self.assertIn("without the machine-wide limit", r.stderr)


class SliceTests(Machine):
    """lc-8me: a project's caps wrapper inside a job starts its own `systemd-run --user --scope`, which landed in
    app.slice beside the job's scope, outside its limits. The job now runs in a slice of its own that holds the slot's
    limits, and every nested --user unit goes into that slice."""

    NESTED = "systemd-run --user --scope --quiet --unit=proj-test -p MemoryMax=1G -- sh -c 'echo nested'"

    def slot_slice(self, parent="app"):
        """The last job's slice."""
        found = re.findall(rf"--slice=({parent}-lane_heavy_\d+_\d+\.slice) ", "\n".join(self.job_lines()))
        self.assertTrue(found, self.job_lines())
        return found[-1]

    def systemctl(self):
        log = self.stubs / "systemctl.log"
        return log.read_text().splitlines() if log.exists() else []

    def slice_cgroup(self, **files):
        d = self.dir / "cgroup" / "slot"
        d.mkdir(parents=True, exist_ok=True)
        for name, text in files.items():
            (d / name.replace("_", ".")).write_text(text)

    def test_the_job_runs_in_a_slice_of_its_own_that_holds_the_slots_limits(self):
        r = self.heavy("true")
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        slice_ = self.slot_slice()
        self.assertEqual((self.stubs / "busctl.log").read_text().splitlines(), [
            "--user call org.freedesktop.systemd1 /org/freedesktop/systemd1 org.freedesktop.systemd1.Manager "
            f"StartTransientUnit ssa(sv)a(sa(sv)) {slice_} fail 4 CPUWeight t 20 IOWeight t 20 "
            "MemoryMax t 3221225472 MemorySwapMax t 0 0"])
        probes = [l for l in (self.stubs / "systemd-run.log").read_text().splitlines() if "-probe" in l]
        self.assertIn(f"--slice={slice_} ", probes[-1])   # the limits are read back from inside it
        self.assertIn("MemoryMax=3G", self.job_lines()[0])   # the scope keeps its own limits too

    def test_a_light_jobs_slice_is_held_to_one_cpu(self):
        self.write_limits(LANE_HEAVY_SLOTS=1, LANE_HEAVY_MEM_GB=3, LANE_LIGHT_SLOTS=1, LANE_LIGHT_MEM_GB=2)
        r = self.heavy("--light", "true")
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertIn(f" {self.slot_slice()} fail 5 CPUWeight t 20 IOWeight t 20 MemoryMax t 2147483648 "
                      "MemorySwapMax t 0 CPUQuotaPerSecUSec t 1000000 0", (self.stubs / "busctl.log").read_text())

    def test_a_ci_jobs_slice_sits_in_the_ci_slice(self):
        self.env["LANE_HEAVY_CI"] = "1"
        r = self.heavy("true")
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertIn(f" {self.slot_slice('ci')} fail ", (self.stubs / "busctl.log").read_text())

    def test_a_nested_user_scope_lands_in_the_slots_slice_and_keeps_its_own_limit(self):
        r = self.heavy("sh", "-c", self.NESTED)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "nested\n", ""))
        nested = self.job_lines()[1:]
        self.assertEqual(nested, [f"--slice={self.slot_slice()} --user --scope --quiet --unit=proj-test "
                                  "-p MemoryMax=1G -- sh -c echo nested"])

    def test_the_jobs_own_scope_is_started_by_the_real_systemd_run(self):
        self.assertEqual(self.heavy("true").returncode, 0)
        self.assertEqual(self.job_lines()[0].count("--slice="), 1)

    def test_a_host_that_cannot_make_the_slice_runs_the_job_as_before_and_says_so(self):
        (self.stubs / "no-slice").touch()
        r = self.heavy("sh", "-c", 'command -v systemd-run; ' + self.NESTED)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, f"{self.stubs}/systemd-run\nnested\n")   # no shim: nested units pass as they are
        self.assertEqual(r.stderr.count("nested systemd-run --user units are not held"), 1, r.stderr)
        job, nested = self.job_lines()
        self.assertNotIn("--slice", job)
        self.assertIn("MemoryMax=3G", job)
        self.assertTrue(nested.startswith("--user --scope"), nested)
        # a refused name may be another job's slice: it is never stopped (m2)
        self.assertFalse([l for l in self.systemctl() if " stop " in f" {l} "], self.systemctl())
        self.assertEqual(list((self.dir / "state" / "slices").iterdir()), [])

    def outer_env(self, path_first):
        """As inside an outer lane-heavy job: its slice, its shim first on PATH, and the variable an older lane-heavy
        set to the real systemd-run, here a stand-in that only logs."""
        self.stub("standin", '#!/usr/bin/env sh\necho "$*" >> "$STUB_DIR/standin.log"\nexit 1\n')
        dirs = [str(SHIM.parent), str(self.stubs)]
        if path_first == "stubs":
            dirs.reverse()
        self.env.update(LANE_HEAVY_SLICE="app-outer.slice", LANE_HEAVY_SYSTEMD_RUN=str(self.stubs / "standin"),
                        PATH=":".join([*dirs, os.environ["PATH"]]))

    def test_inside_an_outer_job_the_stub_on_path_and_a_slice_of_its_own_are_used(self):
        # lc-8me B1: this suite run through lane-heavy reached the real systemd-run and left real slices
        for first in ("stubs", "shim"):
            self.outer_env(first)
            (self.stubs / "systemd-run.log").unlink(missing_ok=True)
            r = self.heavy("sh", "-c", self.NESTED)
            self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "nested\n", ""), first)
            slice_ = self.slot_slice()
            self.assertEqual(self.job_lines()[1:], [f"--slice={slice_} --user --scope --quiet --unit=proj-test "
                                                    "-p MemoryMax=1G -- sh -c echo nested"], first)
        self.assertFalse((self.stubs / "standin.log").exists())

    def test_inside_an_outer_job_a_job_with_no_slice_of_its_own_gets_no_slice(self):
        (self.stubs / "no-slice").touch()
        self.outer_env("shim")
        r = self.heavy("sh", "-c", 'echo "[${LANE_HEAVY_SLICE-unset}]"; ' + self.NESTED)
        self.assertEqual((r.returncode, r.stdout), (0, "[unset]\nnested\n"), r.stderr)
        self.assertNotIn("outer", (self.stubs / "systemd-run.log").read_text())
        self.assertFalse((self.stubs / "standin.log").exists())

    def test_a_slice_that_does_not_hold_the_limits_is_stopped_and_not_used(self):
        (self.stubs / "slice-uncapped").touch()
        r = self.heavy("true")
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stderr.count("nested systemd-run --user units are not held"), 1, r.stderr)
        self.assertNotIn("--slice", self.job_lines()[0])
        slice_ = re.search(r"(app-lane_heavy_\d+_\d+\.slice)", (self.stubs / "busctl.log").read_text()).group(1)
        self.assertIn(f"--user stop {slice_}", self.systemctl())

    def records(self):
        d = self.dir / "state" / "slices"
        return sorted(p.name for p in d.iterdir()) if d.exists() else []

    def stops(self):
        return [l.rsplit(" ", 1)[1] for l in self.systemctl() if l.startswith("--user stop ")]

    def test_an_empty_slice_is_stopped_when_the_job_ends(self):
        self.slice_cgroup(cgroup_events="populated 0\nfrozen 0\n")
        self.assertEqual(self.heavy("true").returncode, 0)
        self.assertEqual(self.stops(), [self.slot_slice()])
        self.assertEqual(self.records(), [])

    def test_a_slice_something_still_runs_in_is_left_to_it_and_a_later_job_ends_it(self):
        # a daemon the job left behind runs on, as in the job's scope, and stays under the slot's limits (lc-8me M1)
        self.slice_cgroup(cgroup_events="populated 1\nfrozen 0\n")
        self.assertEqual(self.heavy("true").returncode, 0)
        first = self.slot_slice()
        self.assertEqual((self.stops(), self.records()), ([], [first]))
        self.assertEqual(self.heavy("true").returncode, 0)   # still in use: left again
        second = self.slot_slice()
        self.assertEqual((self.stops(), self.records()), ([], sorted([first, second])))
        self.slice_cgroup(cgroup_events="populated 0\nfrozen 0\n")   # the daemon ended
        self.assertEqual(self.heavy("true").returncode, 0)
        self.assertEqual(sorted(self.stops()), sorted([first, second, self.slot_slice()]))
        self.assertEqual(self.records(), [])

    def test_a_sigkilled_lane_heavy_leaves_its_slice_to_the_next_jobs_end(self):
        self.slice_cgroup(cgroup_events="populated 0\n")
        mark = self.dir / "killed.started"
        p = self.start("sh", "-c", f"touch {mark}; sleep 30")
        self.wait_for(mark)
        p.kill()
        p.communicate(timeout=TIMEOUT)
        killed = self.slot_slice()
        self.assertEqual((self.stops(), self.records()), ([], [killed]))
        (self.stubs / "systemd-run.log").unlink()
        self.assertEqual(self.heavy("true").returncode, 0)
        self.assertEqual(sorted(self.stops()), sorted([killed, self.slot_slice()]))
        self.assertEqual(self.records(), [])

    def test_the_sweep_ends_only_recorded_unused_slices_whose_lane_heavy_is_gone(self):
        self.slice_cgroup(cgroup_events="populated 0\n")
        busy = self.dir / "cgroup" / "busy"
        busy.mkdir(parents=True)
        (busy / "cgroup.events").write_text("populated 1\n")
        slices = self.dir / "state" / "slices"
        slices.mkdir(parents=True)
        me = f"{os.getpid()} {started_at(os.getpid())}"
        records = {"app-lane_heavy_1_1.slice": "999999 1",           # gone, empty: stopped
                   "app-lane_heavy_2_2.slice": me,                   # its lane-heavy still runs
                   "app-lane_heavy_3_3.slice": "999999 1",           # gone, but something runs in it
                   "app-lane_heavy_4_4.slice": "999999 1",           # gone, and the slice is gone too
                   "app-lane_heavy_5_5.slice": f"{os.getpid()} 1",   # its pid is someone else's now
                   "app.slice": "999999 1", "user-x.slice": "999999 1"}   # never names lane-heavy makes
        for name, text in records.items():
            (slices / name).write_text(text + "\n")
        (self.stubs / "cg.app-lane_heavy_3_3.slice").write_text("/busy\n")
        (self.stubs / "cg.app-lane_heavy_4_4.slice").write_text("")
        self.assertEqual(self.heavy("true").returncode, 0)
        self.assertEqual(sorted(self.stops()), sorted(["app-lane_heavy_1_1.slice", "app-lane_heavy_5_5.slice",
                                                       self.slot_slice()]))
        self.assertEqual(self.records(), ["app-lane_heavy_2_2.slice", "app-lane_heavy_3_3.slice", "app.slice",
                                          "user-x.slice"])

    def test_term_stops_everything_in_the_slice(self):
        mark, killed = self.dir / "term.started", self.stubs / "killed"   # the stub's kill
        p = self.start("sh", "-c", f"touch {mark}; until [ -e {killed} ]; do sleep 0.02; done; exit 143")
        self.wait_for(mark)
        p.terminate()
        p.communicate(timeout=TIMEOUT)
        self.assertIn(f"--user kill --signal=TERM {self.slot_slice()}", self.systemctl())

    def test_an_oom_at_the_slots_limit_is_the_jobs(self):
        self.slice_cgroup(cgroup_events="populated 0\n", memory_events="low 0\nhigh 0\nmax 9\noom 1\noom_kill 1\n",
                          memory_events_local="low 0\nhigh 0\nmax 9\noom 1\noom_kill 0\n")
        r = self.heavy("sh", "-c", "exit 1")
        self.assertEqual(r.returncode, 1)
        self.assertIn("OUT OF MEMORY: the job hit its 3G limit", r.stderr)

    def test_an_oom_where_the_kernel_cannot_tell_is_the_jobs(self):
        self.slice_cgroup(cgroup_events="populated 0\n", memory_events="oom 1\noom_kill 1\n")
        r = self.heavy("sh", "-c", "exit 1")
        self.assertIn("OUT OF MEMORY: the job hit its 3G limit", r.stderr)

    def test_an_oom_at_a_nested_units_own_limit_is_that_units(self):
        # lc-8me m1: a memory-capped test killed at its own cap is not the slot's limit, also when the job passed
        self.slice_cgroup(cgroup_events="populated 0\n", memory_events="max 0\noom 0\noom_kill 1\n",
                          memory_events_local="max 0\noom 0\noom_kill 0\n")
        r = self.heavy("true")
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stderr, "lane-heavy: OUT OF MEMORY in a unit the job started: 1 process(es) killed at that "
                                   "unit's own memory limit (its MemoryMax), not the job's 3G; exit 0.\n")

    def test_no_oom_in_the_slice_says_nothing(self):
        self.slice_cgroup(cgroup_events="populated 0\n", memory_events="oom 0\noom_kill 0\n")
        r = self.heavy("sh", "-c", "exit 1")
        self.assertEqual((r.returncode, r.stderr), (1, ""))


class ShimTests(Machine):
    """The systemd-run first on a job's PATH: what it hands the real one, the next systemd-run on PATH."""

    S = "app-lane_heavy_1_2.slice"
    ARGV = '#!/usr/bin/env sh\nprintf "%s\\n" "$@"\nexit 6\n'

    def setUp(self):
        super().setUp()
        self.real = self.dir / "real"
        self.real.mkdir()
        (self.real / "systemd-run").write_text(self.ARGV)
        (self.real / "systemd-run").chmod(0o755)

    def shim(self, *args, **env):
        env = {"LANE_HEAVY_SLICE": self.S, "PATH": f"{SHIM.parent}:{self.real}:/usr/bin:/bin", **env}
        r = subprocess.run([str(SHIM), *args], env={**self.env, **env}, capture_output=True, text=True,
                           timeout=TIMEOUT)
        self.assertEqual((r.returncode, r.stderr), (6, ""))
        return r.stdout.splitlines()

    def test_a_user_unit_goes_into_the_slot_slice_and_the_command_is_untouched(self):
        cases = {
            ("--user", "--scope", "-p", "MemoryMax=1G", "make", "--slice=keep"):
                ["--user", "--scope", "-p", "MemoryMax=1G", "make", "--slice=keep"],
            ("--user", "--slice", "x.slice", "--scope", "--", "--slice-inherit"):
                ["--user", "--scope", "--", "--slice-inherit"],
            ("--slice=x.slice", "--user", "--slice-inherit", "cmd"): ["--user", "cmd"],
            ("--user", "-u", "--slice=a-name", "cmd"): ["--user", "-u", "--slice=a-name", "cmd"],
            ("--user", "-qp", "--slice=a-value", "cmd"): ["--user", "-qp", "--slice=a-value", "cmd"],
            ("--user", "-pCPUWeight=5", "--slice=x.slice", "cmd"): ["--user", "-pCPUWeight=5", "cmd"],
            ("--user", "--unit", "u", "--slice", "x.slice", "cmd"): ["--user", "--unit", "u", "cmd"],
            ("--system", "--user", "cmd"): ["--system", "--user", "cmd"],   # the last of the two wins
        }
        for args, kept in cases.items():
            self.assertEqual(self.shim(*args), [f"--slice={self.S}", *kept], args)

    def test_long_options_cut_short_are_read_as_systemd_run_reads_them(self):
        # lc-8me n1: systemd-run takes a unique prefix of a long option
        cases = {
            ("--us", "--scope", "cmd"): ["--us", "--scope", "cmd"],
            ("--use", "--slice", "x.slice", "--slice-i", "cmd"): ["--use", "cmd"],
            ("--user", "--uni", "u", "--prop", "--slice=v", "--slice=x", "cmd"):
                ["--user", "--uni", "u", "--prop", "--slice=v", "cmd"],
            ("--user", "--sl", "cmd"): ["--user", "--sl", "cmd"],   # ambiguous: systemd-run refuses it itself
        }
        for args, kept in cases.items():
            self.assertEqual(self.shim(*args), [f"--slice={self.S}", *kept], args)

    def test_other_managers_and_calls_outside_a_job_pass_unchanged(self):
        for args in (("--scope", "--slice=x.slice", "cmd"),            # the system manager
                     ("--user", "--system", "--slice=mine.slice", "cmd"),   # lc-8me m3: the last of the two wins
                     ("--user", "--sys", "cmd"),
                     ("--user", "-H", "user@host", "--slice=x.slice", "cmd"),
                     ("--user", "--machine=box", "cmd"), ("--user", "-qM", "box", "cmd"),
                     ("--user", "--ma=box", "cmd"), ("--user", "--ho", "h", "cmd"), ("--user", "-C", "c", "cmd"),
                     ("cmd", "--user")):
            self.assertEqual(self.shim(*args), list(args), args)
        self.assertEqual(self.shim("--user", "cmd", LANE_HEAVY_SLICE=""), ["--user", "cmd"])

    def test_the_real_one_is_the_next_on_path_in_no_lane_heavy_bin_folder(self):
        # another copy's shim (an installed lane-heavy beside this one) is skipped too; an old variable is not read
        other = self.dir / "other" / "lane-heavy-bin"
        other.mkdir(parents=True)
        (other / "systemd-run").write_text("#!/usr/bin/env sh\necho wrong; exit 6\n")
        (other / "systemd-run").chmod(0o755)
        out = self.shim("--user", "cmd", PATH=f"{SHIM.parent}:{other}:{self.dir}/none:{self.real}:/usr/bin:/bin",
                        LANE_HEAVY_SYSTEMD_RUN=str(other / "systemd-run"))
        self.assertEqual(out, [f"--slice={self.S}", "--user", "cmd"])

    def test_with_no_real_one_it_says_so(self):
        only = self.dir / "only-bash"
        only.mkdir()
        (only / "bash").symlink_to(shutil.which("bash"))
        r = subprocess.run([str(SHIM), "--user", "cmd"], env={**self.env, "PATH": f"{SHIM.parent}:{only}",
                           "LANE_HEAVY_SLICE": self.S}, capture_output=True, text=True, timeout=TIMEOUT)
        self.assertEqual((r.returncode, r.stderr), (127, "systemd-run: not found\n"))


@unittest.skipUnless(REAL_SYSTEMD, "opt-in: LANE_TEST_REAL_SYSTEMD=1 (real transient units in your systemd user "
                                   "manager, named app-lane_heavy_*, lane-heavy-* and lc-8me-probe-*)")
class RealSliceTests(unittest.TestCase):
    """The probe lc-8me asks for: a real nested scope started in a real job lands under the slot and its limits; and
    the slot's slice ends, also when something outlives the job or lane-heavy is SIGKILLed. Every slice is one these
    tests' own lane-heavy made, and each is stopped by its name at the end."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        (self.tmp / "limits.sh").write_text("LANE_HEAVY_SLOTS=1\nLANE_HEAVY_MEM_GB=1\n")
        self.env = {**os.environ, **testhome.env_for(self.tmp), "XDG_RUNTIME_DIR": f"/run/user/{os.getuid()}",
                    "LANE_STATE_DIR": str(self.tmp / "state"), "LANE_LIMITS_FILE": str(self.tmp / "limits.sh"),
                    "LANE_AWAY_FILE": str(self.tmp / "away"), "LANE_BUDGET_STOPPED_FILE": str(self.tmp / "stopped")}
        for name in ("LANE_HEAVY_HOLDS_SLOT", "GITHUB_ACTIONS", "LANE_HEAVY_CI", "LANE_PROC_DIR", "LANE_CGROUP_DIR",
                     "LANE_HEAVY_SLICE", "LANE_HEAVY_SYSTEMD_RUN"):
            self.env.pop(name, None)
        self.made = set()
        self.addCleanup(self.stop_made)

    def heavy(self, *cmd):
        r = subprocess.run([str(HEAVY), "timeout", "-k", "5", "60", *cmd], env=self.env, capture_output=True,
                           text=True, timeout=90)
        self.note_made()
        return r

    def note_made(self):
        d = self.tmp / "state" / "slices"
        self.made |= {p.name for p in d.iterdir()} if d.exists() else set()

    def stop_made(self):
        self.note_made()
        for name in self.made:
            subprocess.run(["systemctl", "--user", "stop", name], env=self.env, capture_output=True)

    def state(self, unit):
        return subprocess.run(["systemctl", "--user", "show", "-p", "ActiveState", "--value", unit], env=self.env,
                              capture_output=True, text=True).stdout.strip()

    def wait_state(self, unit, want, seconds=10):
        end = time.time() + seconds
        while self.state(unit) != want and time.time() < end:
            time.sleep(0.2)
        return self.state(unit)

    def test_a_nested_scope_stays_in_the_slot_and_under_its_memory_limit(self):
        (self.tmp / "inner.sh").write_text('cg=$(cut -d: -f3 /proc/self/cgroup)\n'
                                           'echo "inner $cg $(cat "/sys/fs/cgroup$cg/../memory.max")"\n')
        (self.tmp / "outer.sh").write_text(f'echo "outer $(cut -d: -f3 /proc/self/cgroup)"\n'
                                           'systemd-run --user --scope --quiet --unit=lc-8me-probe-$$ -- '
                                           f'sh {self.tmp}/inner.sh\n')
        r = self.heavy("sh", str(self.tmp / "outer.sh"))
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        lines = dict(l.split(" ", 1) for l in r.stdout.splitlines())
        outer = lines["outer"]
        inner, limit = lines["inner"].rsplit(" ", 1)
        slot = outer.rsplit("/", 1)[0]
        self.assertRegex(slot, r"/app\.slice/app-lane_heavy_\d+_\d+\.slice$")
        self.assertTrue(inner.startswith(slot + "/lc-8me-probe-"), (outer, inner))
        self.assertEqual(limit, str(1 << 30))
        self.assertEqual(self.state(slot.rsplit("/", 1)[1]), "inactive")   # stopped once empty

    def slice_of(self, out):
        return re.search(r"(app-lane_heavy_\d+_\d+\.slice)", out).group(1)

    def test_a_slice_something_outlived_the_job_in_is_ended_by_the_next_job(self):
        r = self.heavy("sh", "-c", 'cut -d: -f3 /proc/self/cgroup; sleep 2 & exit 0')
        self.assertEqual(r.returncode, 0, r.stderr)
        left = self.slice_of(r.stdout)
        self.assertEqual(self.state(left), "active")   # the sleep still runs in it
        time.sleep(3)
        self.assertEqual(self.heavy("true").returncode, 0)
        self.assertEqual(self.wait_state(left, "inactive"), "inactive")

    def test_the_slice_of_a_sigkilled_lane_heavy_is_ended_by_the_next_job(self):
        mark = self.tmp / "started"
        # exec: the job's main process is the one pdeathsig ends; anything it started would keep the slice in use
        p = subprocess.Popen([str(HEAVY), "sh", "-c",
                              f'cut -d: -f3 /proc/self/cgroup > {mark}.tmp; mv {mark}.tmp {mark}; exec sleep 50'],
                             env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: p.poll() is not None or p.kill())
        end = time.time() + 30
        while not mark.exists() and time.time() < end:
            time.sleep(0.1)
        left = self.slice_of(mark.read_text())
        self.note_made()
        p.kill()
        p.wait(timeout=10)
        time.sleep(1)   # pdeathsig ends the job's main process
        self.assertEqual(self.heavy("true").returncode, 0)
        self.assertEqual(self.wait_state(left, "inactive"), "inactive")

    def test_an_oom_at_a_nested_units_own_limit_is_that_units(self):
        unit = f"lc-8me-probe-oom-{os.getpid()}"
        # an OOM-killed scope stays loaded as failed: clear this one, by its name
        self.addCleanup(subprocess.run, ["systemctl", "--user", "reset-failed", f"{unit}.scope"], env=self.env,
                        capture_output=True)
        r = self.heavy("sh", "-c", f"systemd-run --user --scope --quiet --unit={unit} -p MemoryMax=64M "
                       "-p MemorySwapMax=0 -- python3 -c 'b = bytearray(200 << 20)'; echo nested $?")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("nested 137", r.stdout)
        self.assertIn("OUT OF MEMORY in a unit the job started", r.stderr)
        self.assertNotIn("hit its 1G limit", r.stderr)


class HolderTests(Machine):
    """Who holds a slot, and which holder stalled (lc-651b: a hung probe held 1 of 2 slots for 4h45m)."""

    def repo(self):
        """A project `proj` with a worktree `my-lane`, as Orca makes one per lane."""
        main, wt = self.dir / "proj", self.dir / "workspaces" / "my-lane"
        main.mkdir()
        git = ["git", "-C", str(main), "-c", "user.name=t", "-c", "user.email=t@example.com"]
        for args in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "x"], ["worktree", "add", "-q", str(wt)]):
            subprocess.run([*git, *args], check=True, capture_output=True, env=self.env)
        return main, wt

    def hold(self, *flags, cwd=None, release="release", prelude=""):
        """A job that holds its slot until `release` exists; returns it once it runs."""
        started, done = self.dir / f"{release}.started", self.dir / release
        p = subprocess.Popen([str(HEAVY), *flags, "sh", "-c",
                              f'{prelude}touch "{started}"; until [ -e "{done}" ]; do sleep 0.05; done'],
                             env=self.env, cwd=cwd or self.dir, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True)
        self.addCleanup(self.reap, p)
        self.addCleanup(done.touch)
        self.wait_for(started.exists, "the job never started")
        return p

    def wait_for(self, what, why):
        end = time.monotonic() + TIMEOUT
        while not what():
            self.assertLess(time.monotonic(), end, why)
            time.sleep(0.02)

    def record(self, slot="heavy.0"):
        f = self.dir / "state" / f"{slot}.holder"
        return dict(l.split("=", 1) for l in f.read_text().splitlines())

    def age(self, minutes, slot="heavy.0"):
        """As if the holder took its slot `minutes` ago (and any cpu mark was made then)."""
        d = self.dir / "state"
        r = self.record(slot)
        since = int(time.time()) - minutes * 60
        r["since"] = str(since)
        (d / f"{slot}.holder").write_text("".join(f"{k}={v}\n" for k, v in r.items()))
        mark = d / f"{slot}.cpu"
        if mark.exists():
            pid, _, _, ticks = mark.read_text().split()
            mark.write_text(f"{pid} {since} {since} {ticks}\n")

    def fake(self, pid, ppid, cpu_s=0.0, session=None, comm="a (job) x"):
        """/proc/<pid>/stat of a fake process that has used cpu_s seconds of cpu."""
        f = ["0"] * 53
        f[1], f[2], f[3], f[4], f[6] = str(pid), f"({comm})", "S", str(ppid), str(session or pid)
        f[14] = str(int(cpu_s * os.sysconf("SC_CLK_TCK")))
        d = self.proc / str(pid)
        d.mkdir(parents=True, exist_ok=True)
        (d / "stat").write_text(" ".join(f[1:]) + "\n")

    def status(self):
        return self.heavy("--status")

    def test_nothing_held(self):
        r = self.status()
        self.assertEqual((r.returncode, r.stdout), (0, "lane-heavy: no slot is held\n"), r.stderr)

    def test_a_holder_is_recorded_with_its_project_lane_pid_and_start(self):
        _, wt = self.repo()
        (wt / "sub").mkdir()
        before = int(time.time())
        p = self.hold(cwd=wt / "sub")
        r = self.record()
        self.assertEqual((r["pid"], r["name"]), (str(p.pid), "proj/my-lane"))
        self.assertTrue(before <= int(r["since"]) <= int(time.time()), r)
        self.assertEqual(r["start"], started_at(p.pid))
        s = self.status()
        self.assertEqual(s.returncode, 0, s.stderr)
        self.assertRegex(s.stdout, rf"^heavy\.0 ok proj/my-lane pid {p.pid}, running 0m, cpu 0s\n$")
        (self.dir / "release").touch()
        p.communicate(timeout=TIMEOUT)
        self.assertEqual(list((self.dir / "state").glob("*.holder")) + list((self.dir / "state").glob("*.cpu")), [])
        self.assertIn("no slot is held", self.status().stdout)

    def test_the_main_checkout_a_plain_folder_and_a_ci_job_have_names_too(self):
        main, _ = self.repo()
        plain = self.dir / "a folder\x1b[2J"
        plain.mkdir()
        for cwd, want, slot, extra in (
                (main, "proj", "heavy.0", {}), (plain, "a_folder__2J", "heavy.0", {}), ("/", "-", "heavy.0", {}),
                (plain, "owner/repo:test", "ci-heavy.0",
                 {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": "owner/repo", "GITHUB_JOB": "test"})):
            env, self.env = self.env, dict(self.env, **extra)
            p = self.hold(cwd=cwd, release=f"r-{want.replace('/', '-')}")
            self.assertEqual(self.record(slot)["name"], want)
            self.assertIn(f"{slot} ok {want} pid {p.pid},", self.status().stdout)
            (self.dir / f"r-{want.replace('/', '-')}").touch()
            p.communicate(timeout=TIMEOUT)
            self.env = env

    def test_a_holder_with_near_zero_cpu_is_stalled_and_is_not_killed(self):
        _, wt = self.repo()
        p = self.hold(cwd=wt)
        self.fake(40001, p.pid, cpu_s=1)   # the hung probe: 4h45m on about 1 s of cpu
        self.age(285)
        s = self.status()
        self.assertEqual(s.returncode, 3, s.stdout + s.stderr)
        self.assertIn(f"heavy.0 NO-CPU proj/my-lane pid {p.pid}, running 4h45m, cpu 1s: "
                      "no CPU seen in its tree for 4h45m (under 1 s a minute)", s.stdout)
        self.assertIn("a daemon outside it", s.stdout)   # review m1: it claims only what it measured
        self.assertNotIn("STALLED", s.stdout)
        self.assertIsNone(p.poll())
        self.assertEqual(self.status().returncode, 3)   # still, at the next look

    def test_the_stall_window_is_a_setting_20_minutes_by_default(self):
        self.hold()
        for window, minutes, want in ((None, 19, 0), (None, 20, 3), (60, 59, 0), (60, 60, 3)):
            settings = dict(LANE_HEAVY_SLOTS=1, LANE_HEAVY_MEM_GB=3)
            if window:
                settings["LANE_HEAVY_STALL_MIN"] = window
            self.write_limits(**settings)
            self.age(minutes)
            self.assertEqual(self.status().returncode, want, (window, minutes))

    def test_a_job_that_worked_and_then_hung_is_stalled_from_the_next_look_and_ok_when_it_works_again(self):
        p = self.hold()
        self.fake(40001, p.pid, cpu_s=100)
        # a grandchild whose parent is gone still counts: it is in the session the job leads
        self.fake(40002, 1, cpu_s=500, session=40001)
        self.fake(40003, 1, cpu_s=9000)   # nobody's of ours
        self.age(180)
        s = self.status()
        self.assertEqual(s.returncode, 0, s.stdout)   # 600 s in 180 min: it worked since it began
        self.assertIn("cpu 600s", s.stdout)
        mark = self.dir / "state" / "heavy.0.cpu"
        pid, since, _, ticks = mark.read_text().split()
        mark.write_text(f"{pid} {since} {int(time.time()) - 30 * 60} {ticks}\n")   # that look was 30 min ago
        self.assertEqual(self.status().returncode, 3)
        self.fake(40002, 1, cpu_s=560, session=40001)
        s = self.status()
        self.assertEqual(s.returncode, 0, s.stdout)

    def test_cpu_that_leaves_the_tree_does_not_read_as_a_stall(self):
        p = self.hold()
        self.fake(40001, p.pid, cpu_s=900)
        self.assertEqual(self.status().returncode, 0)
        mark = self.dir / "state" / "heavy.0.cpu"
        pid, since, _, ticks = mark.read_text().split()
        mark.write_text(f"{pid} {since} {int(time.time()) - 30 * 60} {ticks}\n")
        self.fake(40001, p.pid, cpu_s=3)
        self.assertEqual(self.status().returncode, 0)

    def test_a_real_idle_job_is_read_from_the_real_proc(self):
        self.env["LANE_PROC_DIR"] = "/proc"
        with open(self.limits, "a") as f:
            f.write("LANE_HEAVY_MAX_CPU_PRESSURE=0\n")   # the real machine may be saturated beside a real CI job
        p = self.hold()
        self.age(25)
        s = self.status()
        self.assertEqual(s.returncode, 3, s.stdout + s.stderr)
        self.assertIn("heavy.0 NO-CPU", s.stdout)
        self.assertIsNone(p.poll())

    def test_the_record_of_a_killed_holder_is_ignored(self):
        p = self.hold()
        p.send_signal(signal.SIGKILL)
        p.wait(timeout=TIMEOUT)
        self.assertTrue((self.dir / "state" / "heavy.0.holder").exists())
        s = self.status()
        self.assertEqual((s.returncode, s.stdout), (0, "lane-heavy: no slot is held\n"))

    def test_a_slot_held_without_a_record_is_still_listed(self):
        state = self.dir / "state"
        state.mkdir(mode=0o700)
        (state / "heavy.0.holder").write_text("pid=999999999\nsince=1\nname=gone/lane\n")
        with open(state / "heavy.0", "w") as f:
            fcntl.flock(f, fcntl.LOCK_EX)   # as the sandbox broker holds one
            s = self.status()
        self.assertEqual(s.returncode, 0, s.stderr)
        self.assertEqual(s.stdout, "heavy.0 held (no record: a sandboxed lane or an older lane-heavy)\n")

    def test_a_record_whose_pid_is_another_process_now_names_nobody(self):
        # review m2: after a SIGKILLed gate its pid can be used again while a holder with no record has the slot
        state = self.dir / "state"
        state.mkdir(mode=0o700)
        other = subprocess.Popen(["sleep", "60"])
        self.addCleanup(other.wait)
        self.addCleanup(other.kill)
        started = started_at(other.pid)
        with open(state / "heavy.0", "w") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            for start in ("", f"start={int(started) - 1}\n"):
                (state / "heavy.0.holder").write_text(f"pid={other.pid}\n{start}since=1\nname=gone/lane\n")
                s = self.status()
                self.assertEqual(s.stdout, "heavy.0 held (no record: a sandboxed lane or an older lane-heavy)\n", start)
            (state / "heavy.0.holder").write_text(f"pid={other.pid}\nstart={started}\nsince=1\nname=gone/lane\n")
            self.assertIn(f"gone/lane pid {other.pid},", self.status().stdout)

    def test_status_takes_no_more_arguments(self):
        r = self.heavy("--status", "make")
        self.assertEqual((r.returncode, r.stdout), (2, ""))

    def test_a_waiter_is_told_where_to_look(self):
        self.hold()
        p = self.start("true")
        self.assertIn("lane-heavy --status", p.stderr.readline())
        (self.dir / "release").touch()
        p.communicate(timeout=TIMEOUT)


class LightTests(Machine):
    """--light: worktree setup (uv sync, npm ci) never waits behind builds (lc-651b)."""
    hold, wait_for, record = HolderTests.hold, HolderTests.wait_for, HolderTests.record

    def setUp(self):
        super().setUp()
        self.write_limits(LANE_HEAVY_SLOTS=1, LANE_HEAVY_MEM_GB=3, LANE_HEAVY_POLL_SECS=0.05, LANE_LIGHT_SLOTS=1,
                          LANE_LIGHT_MEM_GB=2)

    def test_a_light_job_never_waits_behind_builds(self):
        self.hold()
        r = self.heavy("--light", "sh", "-c", "exit 7")
        self.assertEqual((r.returncode, r.stderr), (7, ""))
        self.assertIn("MemoryMax=2G", self.job_lines()[-1])

    def test_a_build_never_waits_behind_light_work(self):
        p = self.hold("--light")
        self.assertEqual(self.record("light.0")["pid"], str(p.pid))
        r = self.heavy("true")
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertIn("MemoryMax=3G", self.job_lines()[-1])
        s = self.heavy("--status")
        self.assertIn("light.0 ok ", s.stdout)

    def test_light_jobs_wait_behind_light_jobs(self):
        self.hold("--light")
        p = self.start("--light", "--", "true")
        self.assertIn("all 1 light slot(s) on this machine are busy", p.stderr.readline())
        self.assertIsNone(p.poll())
        (self.dir / "release").touch()
        self.assertEqual(p.wait(timeout=TIMEOUT), 0)

    def test_a_build_inside_a_light_job_takes_a_build_slot(self):
        r = self.heavy("--light", str(HEAVY), "sh", "-c", 'echo "$LANE_HEAVY_HOLDS_SLOT"')
        self.assertEqual((r.returncode, r.stdout), (0, "1\n"), r.stderr)
        self.assertEqual([re.search(r"MemoryMax=(\d+)G", l).group(1) for l in self.job_lines()], ["2", "3"])

    def test_a_light_call_inside_a_job_runs_inside_it(self):
        for outer, held in ((["--light"], "light"), ([], "1")):
            r = self.heavy(*outer, str(HEAVY), "--light", "sh", "-c", 'echo "$LANE_HEAVY_HOLDS_SLOT"')
            self.assertEqual((r.returncode, r.stdout), (0, f"{held}\n"), r.stderr)
        self.assertEqual(len(self.job_lines()), 2)

    def test_in_ci_light_is_a_ci_job(self):
        self.env["GITHUB_ACTIONS"] = "true"
        r = self.heavy("--light", "true")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("--slice=ci-lane_heavy_", self.job_lines()[-1])

    def test_an_oom_in_a_light_job_names_the_light_setting(self):
        (self.stubs / "scope-result").write_text("ActiveState=failed\nResult=oom-kill\n")
        r = self.heavy("--light", "sh", "-c", "exit 137")
        self.assertIn("2G limit", r.stderr)
        self.assertIn("LANE_LIGHT_MEM_GB", r.stderr)

    def test_an_older_lane_limits_beside_it_still_runs_light_work(self):
        d = self.dir / "old"
        d.mkdir()
        shutil.copy(HEAVY.resolve(), d / "lane-heavy")
        (d / "lane-limits.sh").write_text(
            f'LANE_HEAVY_SLOTS=1 LANE_HEAVY_MEM_GB=3 LANE_HEAVY_POLL_SECS=0.05 LANE_STATE_DIR={self.dir}/state\n'
            'LANE_PROC_DIR=${LANE_PROC_DIR:-/proc}\n')
        r = subprocess.run([str(d / "lane-heavy"), "--light", "true"], env=self.env, capture_output=True, text=True,
                           timeout=TIMEOUT)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_light_defaults(self):
        self.write_limits()
        # one slot on any machine; builds x memory, then CI: on 4G CI keeps its last 1G and the builds give the 1G
        for mem, want in ((64, (1, 2, 2, 18, 14)), (16, (1, 2, 1, 8, 2)), (4, (1, 1, 1, 1, 1))):
            seen = self.limits_seen(12, mem)
            self.assertEqual(tuple(seen[f"LANE_{n}"] for n in ("LIGHT_SLOTS", "LIGHT_MEM_GB", "HEAVY_SLOTS",
                                                               "HEAVY_MEM_GB", "CI_MEM_GB")), want, mem)
            self.assertEqual(seen["LANE_HEAVY_STALL_MIN"], 20)

    def test_a_light_job_is_held_to_one_cpu_and_a_build_is_not(self):
        # review M2: only a cap keeps `lane-heavy --light cargo build` from being one more full build
        self.assertEqual(self.heavy("--light", "true").returncode, 0)
        self.assertIn("CPUQuota=100%", self.job_lines()[-1])
        self.assertEqual(self.heavy("true").returncode, 0)
        self.assertNotIn("CPUQuota", self.job_lines()[-1])

    def test_light_work_the_host_cannot_cap_takes_a_build_slot(self):
        (self.stubs / "no-cpu").touch()   # systemd runs the scope, but the cpu controller is not delegated
        self.hold()
        p = self.start("--light", "true")
        self.assertIn("it takes a build slot", p.stderr.readline())
        self.assertIn("all 1 heavy-work slot(s) on this machine are busy", p.stderr.readline())
        self.assertIsNone(p.poll())
        (self.dir / "release").touch()
        self.assertEqual(p.wait(timeout=TIMEOUT), 0)
        self.assertIn("MemoryMax=3G", self.job_lines()[-1])
        self.assertNotIn("CPUQuota", self.job_lines()[-1])

    def test_light_work_with_no_scope_at_all_takes_a_build_slot_and_runs(self):
        (self.stubs / "no-scope").touch()
        r = self.heavy("--light", "sh", "-c", 'echo "$LANE_HEAVY_HOLDS_SLOT"')
        self.assertEqual((r.returncode, r.stdout), (0, "1\n"), r.stderr)
        self.assertIn("it takes a build slot", r.stderr)

    def test_light_work_with_no_memory_limit_still_has_its_cpu_cap(self):
        self.write_limits(LANE_LIGHT_SLOTS=1, LANE_LIGHT_MEM_GB=0)
        self.stub("systemd-run", SYSTEMD_RUN.replace("limit=1073741824", "limit=max"))
        r = self.heavy("--light", "true")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("no memory limit: LANE_LIGHT_MEM_GB is 0", r.stderr)
        self.assertNotIn("build slot", r.stderr)
        self.assertIn("CPUQuota=100%", self.job_lines()[-1])
        self.assertNotIn("MemoryMax", self.job_lines()[-1])


class PressureTests(Machine):
    """No new build slot while the cpu is saturated and a CI job runs (owner 2026-12-04): CI's timing tests failed at
    a load of 3.5 times the cores while memory looked fine."""

    def setUp(self):
        super().setUp()
        self.write_limits(LANE_HEAVY_SLOTS=2, LANE_HEAVY_MEM_GB=3, LANE_HEAVY_POLL_SECS=0.02)

    def pressure(self, avg60):
        d = self.proc / "pressure"
        d.mkdir(exist_ok=True)
        (d / "next").write_text(f"some avg10=0.00 avg60={avg60:.2f} avg300=0.00 total=1\n"
                                "full avg10=0.00 avg60=0.00 avg300=0.00 total=0\n")
        os.replace(d / "next", d / "cpu")   # a waiter polling beside us never reads half a file

    def ci_job(self, name="ci"):
        self.env["LANE_HEAVY_CI"] = "1"
        try:
            return self.holder(name)
        finally:
            del self.env["LANE_HEAVY_CI"]

    def process(self, pid, comm):
        (self.proc / str(pid)).mkdir()
        (self.proc / str(pid) / "comm").write_text(comm + "\n")

    def waiter(self, *args):
        marker = self.dir / "waiter.ran"
        return self.start(*args, "sh", "-c", f"touch {marker}"), marker

    def assert_runs_at_once(self, *args, **env):
        r = subprocess.run([str(HEAVY), *args, "true"], env={**self.env, **env}, capture_output=True, text=True,
                           timeout=TIMEOUT)
        self.assertEqual((r.returncode, r.stderr), (0, ""))

    def test_a_new_build_waits_while_the_cpu_is_saturated_and_a_ci_job_runs(self):
        running, release = self.holder("build")
        self.ci_job()
        self.pressure(63.5)
        p, marker = self.waiter()
        said = p.stderr.readline()
        for needle in ("CPU pressure", "some avg60 63.50", "over 50", "a CI job runs", "waiting for a turn"):
            self.assertIn(needle, said)
        self.assert_waits(p, marker)
        self.assertIsNone(running.poll())            # a running job is never stopped
        self.pressure(49.9)
        self.assertEqual(p.wait(timeout=TIMEOUT), 0)
        self.assertTrue(marker.exists())
        release.touch()
        self.assertEqual(running.wait(timeout=TIMEOUT), 0)

    def test_the_waiter_starts_when_the_ci_job_ends(self):
        _, release = self.ci_job()
        self.pressure(90)
        p, marker = self.waiter()
        self.assertIn("CPU pressure", p.stderr.readline())
        self.assert_waits(p, marker)
        release.touch()                              # the pressure stays high
        self.assertEqual(p.wait(timeout=TIMEOUT), 0)
        self.assertTrue(marker.exists())

    def test_pressure_alone_or_a_ci_job_alone_holds_nothing(self):
        self.pressure(99)
        self.assert_runs_at_once()                   # saturated, but no CI job
        self.ci_job()
        self.pressure(50)
        self.assert_runs_at_once()                   # a CI job, and not over the limit
        (self.proc / "pressure" / "cpu").write_text("junk\n")
        self.assert_runs_at_once()
        (self.proc / "pressure" / "cpu").unlink()    # a kernel without pressure figures
        self.assert_runs_at_once()

    def test_a_github_runners_job_counts_as_a_ci_job(self):
        # a self-hosted runner's job need not go through lane-heavy; its worker process lasts as long as the job
        self.pressure(80)
        self.process(700, "Runner.Listener")         # an idle runner
        self.assert_runs_at_once()
        self.process(701, "Runner.Worker")
        p, marker = self.waiter()
        self.assertIn("a CI job runs", p.stderr.readline())
        self.assert_waits(p, marker)
        shutil.rmtree(self.proc / "701")
        self.assertEqual(p.wait(timeout=TIMEOUT), 0)

    def test_ci_and_light_jobs_are_not_held(self):
        self.ci_job()
        self.pressure(99)
        self.assert_runs_at_once(LANE_HEAVY_CI="1")
        self.assert_runs_at_once("--light")

    def test_the_limit_is_a_setting_and_0_turns_the_guard_off(self):
        self.ci_job()
        self.pressure(63)
        for limit in (80, 0):
            self.write_limits(LANE_HEAVY_SLOTS=2, LANE_HEAVY_MEM_GB=3, LANE_HEAVY_MAX_CPU_PRESSURE=limit)
            self.assert_runs_at_once()
        self.write_limits(LANE_HEAVY_SLOTS=2, LANE_HEAVY_MEM_GB=3, LANE_HEAVY_POLL_SECS=0.02,
                          LANE_HEAVY_MAX_CPU_PRESSURE=60)
        p, _ = self.waiter()
        self.assertIn("over 60", p.stderr.readline())

    def test_a_waiter_for_a_busy_slot_says_when_the_pressure_is_what_holds_it(self):
        self.write_limits(LANE_HEAVY_SLOTS=1, LANE_HEAVY_MEM_GB=3, LANE_HEAVY_POLL_SECS=0.02)
        _, release = self.holder("build")
        p, marker = self.waiter()
        self.assertIn("all 1 heavy-work slot(s) on this machine are busy", p.stderr.readline())
        self.ci_job()
        self.pressure(70)
        release.touch()
        said = p.stderr.readline()
        for needle in ("CPU pressure", "some avg60 70.00", "still waiting"):
            self.assertIn(needle, said)
        self.assert_waits(p, marker)                 # over many polls, and it says it once
        self.pressure(10)
        _, err = p.communicate(timeout=TIMEOUT)
        self.assertEqual((p.returncode, err), (0, ""))
        self.assertTrue(marker.exists())


class RoomTests(Machine):
    def room(self):
        return subprocess.run([str(ROOM)], env=self.env, capture_output=True, text=True, timeout=TIMEOUT)

    def test_room_when_idle(self):
        r = self.room()
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("40.0G available of 64G", r.stdout)
        self.assertIn("on 12 cores", r.stdout)
        self.assertNotIn("lane agents", r.stdout)  # only Orca + Cotal marked them; it is gone
        self.assertIn("0.0 runnable", r.stdout)
        self.assertIn("limits  day (day): lane-heavy 1 x 3G; CI 2 in ci.slice", r.stdout)

    def test_no_page_says_lane_room_holds_a_lane_on_the_agent_count(self):
        # EASE-3b review m1: lane-room counts no lane agents until lc-sq0, so LANE_ROOM_MAX_AGENTS holds nothing
        for rel in ("core/machine.md", "docs/getting-started.md", "docs/how-it-fits.md"):
            text = " ".join((ROOT / rel).read_text().split())
            for claim in ("number of lane agents", "lane count is reached"):
                self.assertNotIn(claim, text, rel)
        line = next(l for l in (ROOT / "core" / "limits.example.sh").read_text().splitlines()
                    if "LANE_ROOM_MAX_AGENTS=" in l)
        self.assertIn("not read", line)
    def test_too_little_memory(self):
        self.set_proc(avail_gb=3)
        r = self.room()
        self.assertEqual(r.returncode, 1)
        self.assertIn("TOO BUSY: memory 3.0G", r.stdout)

    def test_idle_priority_work_does_not_hold_a_lane(self):
        # 30 build threads under SCHED_IDLE and 30 at nice 19: a load average of 60, but nothing is held up.
        for i in range(30):
            self.task(1000 + i, "cc1plus", "R", nice=0, policy=5)
            self.task(2000 + i, "rustc", "R", nice=19)
        r = self.room()
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("0.0 runnable", r.stdout)
        self.assertIn("left out 30.0 SCHED_IDLE, 30.0 nice 19", r.stdout)
        self.assertIn("room for another lane", r.stdout)

    def test_runnable_sessions_at_nice_17_hold_a_lane(self):
        for i in range(20):
            self.task(3000 + i, "claude", "R", nice=17)
        r = self.room()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("20.0 runnable", r.stdout)
        self.assertIn("3 samples", r.stdout)
        self.assertIn("TOO BUSY: load 20.0 runnable", r.stdout)

    def test_only_runnable_threads_count_and_every_thread_counts(self):
        for i in range(30):
            self.task(4000 + i, "idle-sleeper", "S")
            self.task(4100 + i, "disk-wait", "D")
        self.task(5000, "threaded", "R")
        for tid in (5001, 5002):
            self.task(5000, "threaded", "R", tid=tid)
        self.assertIn("3.0 runnable", self.room().stdout)

    def test_the_limit_is_the_setting(self):
        for i in range(5):
            self.task(3000 + i, "claude", "R", nice=17)
        self.assertEqual(self.room().returncode, 0)
        self.write_limits(LANE_ROOM_MAX_LOAD=4)
        r = self.room()
        self.assertEqual(r.returncode, 1)
        self.assertIn("hold over 4", r.stdout)

    def test_a_comm_with_spaces_and_parentheses_is_parsed(self):
        self.task(6000, "Web Content) R 0 (x", "S", nice=0, policy=0)
        self.task(6001, "a) b (c) 5", "R", nice=19)        # a nice-19 runnable task, however its name looks
        self.task(6002, ") 5 19 (", "R", nice=17)          # counted
        out = self.room().stdout
        self.assertIn("1.0 runnable", out)
        self.assertIn("1.0 nice 19", out)

    def test_a_task_that_vanishes_is_skipped(self):
        self.task(7000, "gone", "R", nice=17)
        self.task(7001, "here", "R", nice=17)
        (self.proc / "7002" / "task" / "7002").mkdir(parents=True)        # thread with no stat
        (self.proc / "7003" / "task").mkdir(parents=True)                 # process with no threads
        self.task(7004, "half", "R").write_text("7004 (half")             # cut off mid-write
        self.task(7005, "empty", "R").write_text("")
        (self.proc / "7006").mkdir()
        (self.proc / "7006" / "task").write_text("a file, not a directory\n")
        shutil.rmtree(self.proc / "7000")
        r = self.room()
        self.assertEqual((r.returncode, r.stderr), (0, ""), r.stdout)
        self.assertIn("1.0 runnable", r.stdout)

    def test_lane_room_does_not_count_its_own_reader(self):
        # The reader (sed) is a runnable child of the sampling subshell. A stub sed rewrites a task as that child
        # just before reading, so the count is 1 (the other task) only if lane-room skips its own children.
        self.task(9100, "sed", "R", ppid=1)
        stat = self.proc / "9100" / "task" / "9100" / "stat"
        line = stat.read_text().split()
        line[3] = "$PPID"
        self.stub("sed", f'#!/usr/bin/env sh\necho "{" ".join(line)}" > "{stat}"\nexec {shutil.which("sed")} "$@"\n')
        self.task(9101, "other", "R")
        self.assertIn("1.0 runnable", self.room().stdout)

    def test_samples_are_averaged(self):
        a, b = self.task(8000, "a", "R", nice=17), self.task(8001, "b", "R", nice=17)
        self.write_limits(LANE_ROOM_SAMPLES=3, LANE_ROOM_SAMPLE_SECS=0.5)
        self.stub("sleep", f'#!/usr/bin/env sh\necho "$1" >> "$STUB_DIR/sleep.log"\n'
                           f'sed "s/ R / S /" {b} > {b}.new && mv {b}.new {b}\n')
        r = self.room()
        self.assertIn("1.3 runnable", r.stdout)                  # 2, 1, 1
        self.assertIn("3 samples 0.5 s apart", r.stdout)
        self.assertEqual((self.stubs / "sleep.log").read_text().split(), ["0.5", "0.5"])

    def test_unreadable_machine_state_holds_the_lane(self):
        (self.proc / "meminfo").unlink()
        self.assertEqual(self.room().returncode, 2)
        self.set_proc(avail_gb=40)
        shutil.rmtree(self.proc / "900")                 # no task to read at all
        r = self.room()
        self.assertEqual(r.returncode, 2)
        self.assertIn("cannot read", r.stderr)

    def test_room_is_looser_than_the_gate(self):
        out = self.limits_seen()
        self.assertGreater(out["LANE_ROOM_MAX_AGENTS"], out["LANE_HEAVY_SLOTS"])


class LimitsTests(Machine):
    def test_defaults_follow_the_machine_when_the_file_is_absent(self):
        self.limits.unlink()
        self.assertEqual(self.limits_seen(12, 64), {"LANE_RESERVE_GB": 10, "LANE_HEAVY_SLOTS": 2,
                                                    "LANE_HEAVY_MEM_GB": 18, "LANE_CI_SLOTS": 2, "LANE_CI_MEM_GB": 14,
                                                    "LANE_CI_CPU_PCT": 400, "LANE_ROOM_MIN_MEM_GB": 8,
                                                    "LANE_ROOM_MAX_LOAD": 18, "LANE_ROOM_MAX_AGENTS": 12,
                                                    "LANE_ROOM_SAMPLES": 5, "LANE_LIGHT_SLOTS": 1,
                                                    "LANE_LIGHT_MEM_GB": 2, "LANE_HEAVY_STALL_MIN": 20,
                                                    "LANE_HEAVY_MAX_CPU_PRESSURE": 50})
        self.assertEqual((self.presence, self.stderr), ("day,day,", ""))
        small = self.limits_seen(2, 4)
        self.assertEqual(small["LANE_HEAVY_SLOTS"], 1)
        self.assertGreaterEqual(small["LANE_HEAVY_MEM_GB"], 1)
        self.assertEqual(small["LANE_ROOM_MAX_AGENTS"], 2)

    def sizing(self, mem_gb=46):
        s = self.limits_seen(12, mem_gb)
        return (s["LANE_HEAVY_SLOTS"], s["LANE_HEAVY_MEM_GB"], s["LANE_CI_MEM_GB"], s["LANE_CI_CPU_PCT"])

    def test_lanes_light_work_ci_and_the_reserve_fit_memory_by_day_and_night_or_away(self):
        self.limits.unlink()
        self.assertEqual(self.sizing(), (2, 12, 8, 400))            # the owner's 46G example, day
        self.env["LANE_HOUR"] = "02"
        self.assertEqual(self.sizing(), (3, 8, 12, 800))            # night: one more slot, CI gets more
        self.assertEqual(self.presence, "away,night,1")
        for mem in (4, 8, 16, 32, 46, 64, 128):
            for hour in ("12", "02"):
                self.env["LANE_HOUR"] = hour
                s = self.limits_seen(12, mem)
                used = (s["LANE_HEAVY_SLOTS"] * s["LANE_HEAVY_MEM_GB"] + s["LANE_CI_MEM_GB"]
                        + s["LANE_LIGHT_SLOTS"] * s["LANE_LIGHT_MEM_GB"])
                reserve = min(10, mem // 4)
                self.assertLessEqual(used + reserve - reserve // 5 * (hour == "02"), mem, (mem, hour))
                if mem == 46:   # the light slot comes out of CI: the desktop keeps what it had without light work
                    self.assertEqual(mem - used, 8 if hour == "02" else 12, hour)

    def test_the_light_pool_comes_out_of_cis_share_and_then_the_builds(self):
        self.write_limits(LANE_LIGHT_SLOTS=3)                        # 6G of CI's 10G: builds keep theirs
        self.assertEqual(self.sizing(), (2, 12, 4, 400))
        self.write_limits(LANE_LIGHT_SLOTS=4, LANE_LIGHT_MEM_GB=3)   # 12G: CI keeps 1G, the builds give 3G
        self.assertEqual(self.sizing(), (2, 10, 1, 400))
        self.write_limits(LANE_LIGHT_MEM_GB=0)                       # no limit: nothing to count
        self.assertEqual(self.sizing(), (2, 12, 10, 400))
        self.write_limits(LANE_LIGHT_SLOTS=5, LANE_LIGHT_MEM_GB=8)   # 40G: nothing would be left for builds
        self.assertEqual(self.sizing(), (2, 12, 8, 400))
        self.assertIn("LANE_LIGHT_SLOTS", self.stderr)
        seen = self.limits_seen(12, 46)
        self.assertEqual((seen["LANE_LIGHT_SLOTS"], seen["LANE_LIGHT_MEM_GB"]), (1, 2))

    def test_a_fresh_away_file_counts_and_a_stale_one_does_not(self):
        self.limits.unlink()
        away = Path(self.env["LANE_AWAY_FILE"])
        away.touch()
        self.assertEqual(self.sizing(), (3, 8, 12, 800))
        self.assertEqual(self.presence, "away,owner away,1")
        old = time.time() - 15 * 3600
        os.utime(away, (old, old))
        self.assertEqual(self.sizing(), (2, 12, 8, 400))
        self.assertEqual(self.presence, "day,day,")

    def test_owner_away_is_never_a_stopped_budget(self):
        self.limits.unlink()
        Path(self.env["LANE_BUDGET_STOPPED_FILE"]).touch()
        self.sizing()
        self.assertEqual(self.presence, "away,budget stopped,")       # limits away, the owner not
        self.env["LANE_HOUR"] = "01"
        self.sizing()
        self.assertEqual(self.presence, "away,night,1")
        self.env["LANE_HOUR"] = "12"
        Path(self.env["LANE_BUDGET_STOPPED_FILE"]).unlink()
        Path(self.env["LANE_AWAY_FILE"]).touch()
        self.sizing()
        self.assertEqual(self.presence, "away,owner away,1")

    def test_a_reserve_not_below_memory_falls_back_and_says_so(self):
        self.write_limits(LANE_RESERVE_GB=46)
        self.assertEqual(self.sizing(), (2, 12, 8, 400))
        self.assertIn("LANE_RESERVE_GB", self.stderr)
        self.write_limits(LANE_RESERVE_GB=4)                           # smaller than the default is the owner's call
        self.assertEqual(self.limits_seen(12, 46)["LANE_RESERVE_GB"], 4)
        self.assertEqual(self.stderr, "")

    def test_a_stopped_budget_gives_ci_the_away_limits_for_an_hour(self):
        self.limits.unlink()
        stopped = Path(self.env["LANE_BUDGET_STOPPED_FILE"])
        stopped.touch()
        self.assertEqual(self.sizing(), (3, 8, 12, 800))
        self.assertEqual(self.presence, "away,budget stopped,")
        old = time.time() - 61 * 60                                    # its writer stopped touching it
        os.utime(stopped, (old, old))
        self.assertEqual(self.sizing(), (2, 12, 8, 400))
        Path(self.env["LANE_AWAY_FILE"]).touch()                       # the owner's word is named first
        stopped.touch()
        self.sizing()
        self.assertEqual(self.presence, "away,owner away,1")

    def test_the_file_can_branch_on_presence_and_move_the_reserve(self):
        self.limits.write_text('[ "$LANE_PRESENCE" = away ] && LANE_HEAVY_SLOTS=4\nLANE_RESERVE_GB=16\n')
        self.assertEqual(self.sizing(), (2, 10, 5, 400))            # 20G lanes, CI 10 - 3 - 2 light
        self.env["LANE_HOUR"] = "23"
        self.assertEqual(self.sizing(), (4, 5, 11, 800))

    def test_settings_come_from_the_file_not_the_environment(self):
        self.limits.unlink()
        self.env.update(LANE_HEAVY_SLOTS="7", LANE_CI_MEM_GB="99", LANE_CI_SLICE="other.slice")
        self.assertEqual(self.sizing(), (2, 12, 8, 400))
        self.env["LANE_HEAVY_CI"] = "1"
        self.assertEqual(self.heavy("true").returncode, 0)
        self.assertIn("--slice=ci-lane_heavy_", self.job_lines()[-1])

    def test_memory_can_be_what_limits_the_slots(self):
        self.limits.unlink()
        self.assertEqual(self.limits_seen(48, 16)["LANE_HEAVY_SLOTS"], 1)

    def test_the_file_overrides_and_can_follow_the_machine(self):
        self.write_limits(LANE_HEAVY_SLOTS="$((LANE_CORES / 3))", LANE_ROOM_MAX_LOAD=30)
        seen = self.limits_seen(12, 64)
        self.assertEqual((seen["LANE_HEAVY_SLOTS"], seen["LANE_ROOM_MAX_LOAD"]), (4, 30))

    def test_a_bad_value_falls_back_and_says_so(self):
        for bad in ("many", "0"):
            self.write_limits(LANE_HEAVY_SLOTS=bad)
            self.assertEqual(self.limits_seen(12, 64)["LANE_HEAVY_SLOTS"], 2)
            self.assertIn("LANE_HEAVY_SLOTS", self.stderr)


    def test_leading_zeros_are_plain_decimals(self):
        self.write_limits(LANE_HEAVY_SLOTS="08", LANE_ROOM_MIN_MEM_GB="09")
        seen = self.limits_seen(12, 64)
        self.assertEqual((seen["LANE_HEAVY_SLOTS"], seen["LANE_ROOM_MIN_MEM_GB"], self.stderr), (8, 9, ""))
        r = self.heavy("sh", "-c", "exit 9")
        self.assertEqual((r.returncode, r.stderr.count("value too great")), (9, 0))

    def test_a_broken_file_does_not_stop_the_job(self):
        for line in ("LANE_HEAVY_SLOTS=$NOPE", "LANE_HEAVY_SLOTS=$((1 / 0))", "if then"):
            self.limits.write_text(line + "\n")
            r = self.heavy("sh", "-c", "exit 9")
            self.assertEqual(r.returncode, 9, f"{line}: {r.stderr}")


class ContentTests(unittest.TestCase):
    def test_every_setting_is_documented(self):
        text = LIMITS.read_text()
        names = set(re.findall(r"^lane_(?:setting|seconds) (LANE_[A-Z_]+) ", text, re.M)) | {"LANE_CI_SLICE"}
        self.assertEqual(len(names), 17)
        unset = re.search(r"^unset (LANE_.*?)\n\n", text, re.M | re.S).group(1)
        self.assertEqual(set(re.findall(r"LANE_[A-Z_]+", unset)), names)   # none comes from the environment
        example = EXAMPLE.read_text()
        for name in names:
            self.assertIn(f"# {name}=", example)

    def test_the_contract_is_in_the_header(self):
        for tool, needles in ((HEAVY, ("Exit:", "slot", "OUT OF MEMORY", "stderr")), (ROOM, ("Exit:", "not counted"))):
            header = tool.read_text().split("\nset -u")[0]
            for needle in needles:
                self.assertIn(needle, header)

    def test_machine_md_has_the_machine_wide_rule(self):
        text = (ROOT / "core" / "machine.md").read_text()
        self.assertNotIn("one heavy build or run at a time per project", text)
        self.assertIn("## Machine caps", text)
        self.assertIn("~/.agents/bin/lane-heavy", text)
        self.assertIn("~/.agents/bin/lane-room", text)

    def test_the_brief_sends_heavy_work_through_the_gate(self):
        brief = " ".join((ROOT / "orchestrators" / "native-orca" / "templates" / "lane-brief.md").read_text().split())
        self.assertIn("Heavy builds and full test suites run only through `~/.agents/bin/lane-heavy", brief)

    def test_probes_under_the_gate_run_under_timeout(self):
        # lc-651b: a probe with no timeout hung for 4h45m in 1 of 2 slots
        native = ROOT / "orchestrators" / "native-orca"
        for f in (native / "templates" / "lane-brief.md", native / "skills" / "native-orca-lanes" / "SKILL.md"):
            t = " ".join(f.read_text().split())
            self.assertIn("A probe or diagnostic under `lane-heavy` always runs under `timeout`", t, f.name)
            self.assertIn("`~/.agents/bin/lane-heavy timeout -k 30 15m <probe>`", t, f.name)

    def test_the_docs_send_worktree_setup_to_the_light_class(self):
        for f in (ROOT / "core" / "machine.md", ROOT / "orchestrators" / "native-orca" / "setup.md"):
            t = " ".join(f.read_text().split())
            for needle in ("`~/.agents/bin/lane-heavy --light", "never waits behind builds"):
                self.assertIn(needle, t, f.name)

    def test_the_machine_watcher_points_at_the_status(self):
        t = " ".join((ROOT / "orchestrators" / "native-orca" / "personas" / "machine-coordinator.md").read_text().split())
        for needle in ("`CHANGED heavy:`", "`~/.agents/bin/lane-heavy --status`", "no CPU seen in its tree",
                       "Never kill a slot holder yourself"):
            self.assertIn(needle, t, needle)

    def test_light_is_said_to_be_for_installs_only(self):
        native = ROOT / "orchestrators" / "native-orca"
        for f in (native / "templates" / "lane-brief.md", native / "skills" / "native-orca-lanes" / "SKILL.md"):
            self.assertIn("`--light` is for dependency installs and fetches only", " ".join(f.read_text().split()), f.name)

    def test_the_header_states_what_light_work_holds_and_may_use(self):
        lines = HEAVY.read_text().split("\nset -u")[0].splitlines()
        header = " ".join(" ".join(l.lstrip("# ") for l in lines).split())
        for needle in ("held to one cpu", "the light slot stays taken"):   # review M2, m3
            self.assertIn(needle, header)

    def test_machine_md_says_where_light_memory_comes_from(self):
        t = " ".join((ROOT / "core" / "machine.md").read_text().split())
        for needle in ("day 2 x 12G lanes + light 2G + CI 8G", "night or away 3 x 8G lanes + light 2G + CI 12G",
                       "out of CI's share", "owner 2026-12-04"):
            self.assertIn(needle, t)

    def test_the_cpu_pressure_guard_is_documented(self):
        header = " ".join(" ".join(l.lstrip("# ") for l in HEAVY.read_text().split("\nset -u")[0].splitlines()).split())
        machine = " ".join((ROOT / "core" / "machine.md").read_text().split())
        for t in (header, machine):
            for needle in ("/proc/pressure/cpu", "LANE_HEAVY_MAX_CPU_PRESSURE", "Runner.Worker"):
                self.assertIn(needle, t)

    def test_the_header_states_what_a_killed_gate_leaves_behind(self):
        header = HEAVY.read_text().split("\nset -u")[0]
        self.assertIn("--pdeathsig", header)
        self.assertIn("outside the limit", header)

    def test_the_readme_lists_the_tools(self):
        text = (ROOT / "README.md").read_text()
        for tool in ("lane-heavy", "lane-room", "lane-limits.sh", "limits.example.sh"):
            self.assertIn(f"`{tool}`", text)

    def test_config_comments_sit_on_their_own_settings(self):
        lines = (ROOT / "core" / "config.example.sh").read_text().splitlines()
        self.assertTrue(any(l.startswith("MEM_LOW_GB=4") and "2 polls in a row" in l for l in lines))
        self.assertFalse(any(l.startswith("WINDOW_STOP_PCT") and "2 polls in a row" in l for l in lines))


if __name__ == "__main__":
    unittest.main()
