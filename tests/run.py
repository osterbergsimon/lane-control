#!/usr/bin/env python3
"""The parallel test runner (lc-at19): each tests/test*.py file (discover's pattern; testhome.py is the helper) in its own
process, N at a time.

    python3 tests/run.py                     every file, -j from the cpu count (at most 8)
    python3 tests/run.py -j 4                four at a time; -j 1 is one file after another, still one process each
    python3 tests/run.py --files test_orch.py tests/test_content.py     only those (name, name.py or a path)
    python3 tests/run.py --log-dir DIR       also keep each file's whole output as DIR/<file>.log

Why tests/run.py and not a script in core/scripts: it is the test tree's own tool (it needs testhome.py beside it) and
no machine installs it, so there is no link or install check to keep in step.

One line per file when it ends (ok or FAIL, seconds, tests run), and for a failing file the last lines of its output
only (`--tail N`, default 40; `--log-dir` keeps the rest). The exit code is 1 when any file failed, timed out or ran
no tests, or when the real-home guard fails; 2 for a bad argument. The last line is `OK (N files, M tests passed)` or
`FAILED (what failed)`, the kind of line `away-merge --local-suite-ok` wants at the end of a log. The slowest files start first, so the run ends
about when the longest one does.

Ctrl-C, SIGTERM and SIGHUP kill every running file (each is in its own session, so the terminal's signal does not reach
it) and return at once with 130, 143 or 129. A file is judged by its process ending, not by its output pipe: a child it
leaves is killed with it, and a timeout never waits for a stub in another session.

A file runs as `python3 -m unittest discover -s tests -p <file>`: the same loading as the serial
`python3 -m unittest discover -s tests`, one file at a time. Serial stays the way to run a single file by hand
(`python3 -m unittest discover -s tests -p test_x.py`) and the reference this runner is compared with.

The real-home guard (tests/testhome.py: AGENTS.md, the suite fails when the real lane-control folders, ~/.agents or a
watched cache change) runs once around the whole run, as it does in the serial suite. This file imports testhome first,
which takes the listing before any file starts. Each file's process is told the guard is the runner's
(LANE_TEST_GUARD_BY_RUNNER), so its own check at exit stays quiet: a write by one file would otherwise fail every file
that ran at the same moment, and the report could not name the file that wrote. The runner checks after the last file
and prints the changed paths. tests/test_zz_real_home.py is not part of the default list for the same reason (the
runner's check is its replacement); name it with `--files` to run it as an ordinary file. LANE_TEST_HOME_GUARD=warn
and CI behave as in testhome.py.

Parallel safety: each file imports testhome, so each process has its own temp HOME, XDG_* dirs and LANE_STATE_DIR
(lane-heavy slots); stub servers bind port 0; temp dirs come from mkdtemp. A file that cannot run beside the others
is listed in SERIAL below, with the reason, and runs alone after the parallel ones.
"""
import testhome  # noqa: I001  first: the real-home listing is taken here, before any file starts

import argparse
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

TESTS = Path(__file__).resolve().parent
HELPER = "testhome.py"  # matches discover's pattern, holds no tests
GUARD_FILE = "test_zz_real_home.py"  # replaced by this runner's own check; see the docstring
SERIAL: tuple = ()  # files that must not share the machine with another file, with the reason beside each name
# Files that took the longest in measured runs, started first. A file not named here goes by its size: the bigger
# first. Only the order depends on this list, never what runs.
SLOW_FIRST = (
    "test_remote_native.py", "test_project_setup.py", "test_project_setup_native.py", "test_sandbox_escapes.py",
    "test_away_merge.py", "test_away_maintenance.py", "test_queued_merge.py", "test_coordinator_liveness.py",
    "test_spawn.py", "test_away_watchdog.py", "test_sandbox_shim.py", "test_machine_setup.py",
    "test_orca_host_install.py", "test_lane_away.py")
MAX_JOBS = 8  # what the default never goes over: the files spawn many children of their own
DEFAULT_TAIL = 40
DEFAULT_TIMEOUT = 1800  # seconds a single file may take before it counts as failed
CHILD_MARK = "LANE_TEST_GUARD_BY_RUNNER"  # read and removed by testhome.py
LIVE: set = set()  # the files' processes now running, for an interrupt
STOP = threading.Event()  # set on an interrupt: no file starts or reports after it
DRAIN = 10  # seconds to wait for a killed file's process to be gone


def default_jobs() -> int:
    return max(1, min(os.cpu_count() or 1, MAX_JOBS))


def all_files(tests: Path = TESTS) -> list:
    """What `unittest discover -s tests` finds (its pattern is test*.py), minus testhome.py (the helper) and the guard."""
    return sorted(p.name for p in tests.glob("test*.py") if p.name not in (GUARD_FILE, HELPER))


def pick_files(names, tests: Path = TESTS) -> list:
    """The `--files` list as file names; SystemExit(2) naming each one that is not a test file here."""
    out, bad = [], []
    for n in names:
        name = Path(n).name
        if not name.endswith(".py"):
            name += ".py"
        if not (name.startswith("test") and name != HELPER and (tests / name).is_file()):
            bad.append(n)
        elif name not in out:
            out.append(name)
    if bad:
        raise SystemExit(f"run.py: not a test file in {tests}: {', '.join(bad)}")
    return out


def order(files, tests: Path = TESTS) -> tuple:
    """(files that may run together, biggest or known-slow first; files that run alone, after them)."""
    def key(name):
        slow = SLOW_FIRST.index(name) if name in SLOW_FIRST else len(SLOW_FIRST)
        return (slow, -(tests / name).stat().st_size, name)
    return sorted((f for f in files if f not in SERIAL), key=key), [f for f in files if f in SERIAL]


class Result:
    def __init__(self, name):
        self.name = name
        self.code, self.seconds, self.tests, self.skipped, self.output, self.timed_out = None, 0.0, None, 0, "", False

    @property
    def ok(self) -> bool:
        return self.code == 0 and not self.timed_out

    def word(self) -> str:
        return "ok  " if self.ok else "FAIL"


def count_tests(output: str):
    """(tests run, skipped) from unittest's closing lines, or (None, 0) when there are none."""
    ran, skipped = None, 0
    for line in output.splitlines()[-12:]:
        if line.startswith("Ran "):
            try:
                ran = int(line.split()[1])
            except (IndexError, ValueError):
                pass
        elif line.startswith(("OK", "FAILED")) and "skipped=" in line:
            skipped = int(line.split("skipped=")[1].split(")")[0].split(",")[0])
    return ran, skipped


def run_file(name: str, tests: Path, timeout: float, log_dir=None) -> Result:
    """One file in its own process and session. The output goes to a temp file, not a pipe: the file is judged by its
    process ending, never by who else still holds its output (a child it left, a stub in another session)."""
    res = Result(name)
    # the environment the run started with (testhome reads HOME); unbuffered, so a file's print and unittest's report
    # reach the output in the order they happened and the tail ends with the report
    env = dict(testhome.ORIGINAL_ENV, PYTHONUNBUFFERED="1", **{CHILD_MARK: "1"})
    start = time.monotonic()
    with tempfile.TemporaryFile("w+b") as sink:
        proc = subprocess.Popen([sys.executable, "-m", "unittest", "discover", "-s", str(tests), "-p", name],
                                stdout=sink, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=env,
                                start_new_session=True)
        LIVE.add(proc)
        try:
            if STOP.is_set():  # an interrupt came between the file's turn and its start
                kill_group(proc)
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            res.timed_out = True
            kill_group(proc)
            try:
                proc.wait(timeout=DRAIN)
            except subprocess.TimeoutExpired:  # not reachable: SIGKILL; never block the run on it
                pass
        finally:
            LIVE.discard(proc)
        kill_group(proc)  # what the file left running in its session goes with it, as an end of the serial run would
        sink.seek(0)
        res.output = sink.read().decode(errors="replace")
    if res.timed_out:
        res.output += f"\nrun.py: {name} still running after {timeout:g}s: killed\n"
    res.seconds = time.monotonic() - start
    res.code = proc.returncode
    res.tests, res.skipped = count_tests(res.output)
    if res.code == 0 and not res.tests:
        res.code = 5  # unittest itself says so since Python 3.12; older ones exit 0 on an empty file
        res.output += f"\nrun.py: {name} ran no tests\n"
    if log_dir:
        (Path(log_dir) / f"{name}.log").write_text(res.output)
    return res


def kill_group(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        try:
            proc.kill()
        except OSError:
            pass


class Interrupted(BaseException):
    """SIGTERM or SIGHUP (the terminal closing) reaching the runner: handled as Ctrl-C is, with the signal's exit code."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _raise_interrupted(signum, frame):
    raise Interrupted(128 + signum)


def line_for(res: Result) -> str:
    n = "no tests" if not res.tests else f"{res.tests} tests" + (f", {res.skipped} skipped" if res.skipped else "")
    why = "" if res.ok else (", timed out" if res.timed_out else f", exit {res.code}")
    return f"{res.word()} {res.seconds:7.1f}s  {res.name}  ({n}{why})"


def tail_of(res: Result, n: int) -> str:
    lines = res.output.rstrip().splitlines()
    cut = len(lines) - n
    body = lines[-n:] if n > 0 else []
    head = f"    ... {cut} earlier lines not shown (--tail, --log-dir)" if cut > 0 and n > 0 else ""
    return "\n".join(([head] if head else []) + [f"    | {x}" for x in body])


def guard_result():
    """(failed, text): the real-home check, once, after the last file. Same words and the same opt-out as testhome."""
    changed = testhome.check()
    if not changed:
        return False, "real-home guard: ok (nothing the watch covers changed)"
    testhome.reported.update(changed)  # said here: the check at this process's exit stays quiet about them
    if testhome.WARN_ONLY:
        return False, testhome.warning(changed).lstrip("\n")
    return True, "real-home guard: FAIL\n" + testhome.report(changed)


def fmt_time(s: float) -> str:
    return f"{int(s // 60)}m{int(s % 60):02d}s" if s >= 60 else f"{s:.1f}s"


def run(files, jobs: int, tests: Path = TESTS, tail: int = DEFAULT_TAIL, timeout: float = DEFAULT_TIMEOUT,
        log_dir=None, out=sys.stdout) -> int:
    parallel, serial = order(files, tests)
    lock = threading.Lock()
    results = []

    def one(name):
        res = run_file(name, tests, timeout, log_dir)
        with lock:
            if STOP.is_set():  # killed by an interrupt: not a result
                return res
            results.append(res)
            print(line_for(res), file=out, flush=True)
            if not res.ok:
                print(tail_of(res, tail), file=out, flush=True)
        return res

    if log_dir:
        Path(log_dir).mkdir(parents=True, exist_ok=True)
    start = time.monotonic()
    print(f"run.py: {len(files)} files, {jobs} at a time" + (f", {len(serial)} alone at the end" if serial else ""),
          file=out, flush=True)
    STOP.clear()
    old = {}
    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGTERM, signal.SIGHUP):
            old[sig] = signal.signal(sig, _raise_interrupted)
        # a run started in the background (`&`, lane-heavy, a CI step) inherits SIGINT ignored: Ctrl-C must still stop it
        old[signal.SIGINT] = signal.signal(signal.SIGINT, signal.default_int_handler)
    pool = ThreadPoolExecutor(max_workers=jobs)
    try:
        list(pool.map(one, parallel))
        for name in serial:
            one(name)
        pool.shutdown()
    except (KeyboardInterrupt, Interrupted) as e:
        STOP.set()
        for proc in list(LIVE):  # before anything waits for the pool: its threads end when their files are killed
            kill_group(proc)
        pool.shutdown(wait=False, cancel_futures=True)
        for proc in list(LIVE):  # a file started between the two
            kill_group(proc)
        print("run.py: interrupted", file=out, flush=True)
        return e.code if isinstance(e, Interrupted) else 130
    finally:
        for sig, handler in old.items():
            signal.signal(sig, handler)
    wall = time.monotonic() - start
    bad = [r for r in results if not r.ok]
    total = sum(r.tests or 0 for r in results)
    guard_failed, guard_text = guard_result()
    print(f"run.py: {len(results) - len(bad)}/{len(results)} files ok, {total} tests, wall {fmt_time(wall)}, "
          f"files added up {fmt_time(sum(r.seconds for r in results))}", file=out, flush=True)
    print(guard_text, file=out, flush=True)
    # The last line of the log is what `away-merge --local-suite-ok` reads (a pass: OK or "passed"; a failure: FAILED).
    if bad or guard_failed:
        what = [r.name for r in sorted(bad, key=lambda r: r.name)] + (["the real-home guard"] if guard_failed else [])
        print("FAILED (" + ", ".join(what) + ")", file=out, flush=True)
        return 1
    print(f"OK ({len(results)} files, {total} tests passed)", file=out, flush=True)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Run each tests/test_*.py file in its own process, N at a time.")
    ap.add_argument("-j", "--jobs", type=int, default=default_jobs(), metavar="N",
                    help=f"files at a time (default: the cpu count, at most {MAX_JOBS}; here {default_jobs()})")
    ap.add_argument("--files", nargs="+", metavar="FILE", help="only these (test_x.py, test_x or a path)")
    ap.add_argument("--tail", type=int, default=DEFAULT_TAIL, metavar="N",
                    help=f"lines of a failing file's output to show (default {DEFAULT_TAIL})")
    ap.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT, metavar="SECONDS",
                    help=f"per file (default {DEFAULT_TIMEOUT})")
    ap.add_argument("--log-dir", metavar="DIR", help="keep each file's whole output here as <file>.log")
    args = ap.parse_args(argv)
    if args.jobs < 1:
        ap.error("-j must be 1 or more")
    files = pick_files(args.files) if args.files else all_files()
    return run(files, args.jobs, TESTS, args.tail, args.timeout, args.log_dir)


if __name__ == "__main__":
    sys.exit(main())
