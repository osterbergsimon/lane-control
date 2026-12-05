"""The helpers srt starts for a lane-srt session, and stopping them when the session ends (TCM7, lc-tcm7;
docs/sandbox.md, 'The helpers srt starts').

srt (0.0.83, Linux) starts one or two socat bridges per launch (`UNIX-LISTEN:<tmp>/claude-http-<id>.sock` -> its proxy
on localhost) as children of the process that runs it, core/srt-run.mjs, and stops them when that process exits. When
the runner itself is killed (SIGKILL: a tool's timeout, the OOM killer, `kill -9`), nothing stops them: they run on,
reparented, until someone kills them. So:

- core/srt-run.mjs records its own helpers (its children right after srt has started them) in a record outside every
  sandbox, `~/.local/state/lane-control/srt/run/helpers/<pid>-<start>.json`: the runner's pid and start time (the
  owner), the boot, and each helper's pid, start time, name and command line.
- lane-srt starts a watcher before it execs the runner (`watch`, below: its own session, no terminal, no other fd of
  lane-srt's): it waits on a pidfd for the runner to end, then stops the recorded helpers that still run and removes
  the record.
- Each lane-srt start sweeps (`sweep`): a record whose owner is gone (its pid no longer names a process started at the
  recorded time in this boot) gets its helpers stopped, then is removed. A record whose owner still runs is another
  live session's and is never touched.
- `lane-control sandbox check` reports what is left (`leftovers`, `orphan_bridges`); it stops nothing.

A process is stopped only when its pid, its start time (in clock ticks since boot, /proc/<pid>/stat) and its name are
what the record says, in the boot the record names, and it runs as this user: never by name or pattern alone, so a pid
the system has handed to another process since is never signalled. The record lives where no sandbox writes; it is
read without following a link, as a regular file under a size cap.
"""
import json
import os
import re
import select
import signal
import stat
import sys
import time
from pathlib import Path

RECORD_MAX = 64 << 10
STOP_WAIT = 2.0  # seconds a helper gets after TERM before KILL (srt itself gives its bridges 1.5)
# srt's bridge sockets: <tmpdir>/claude-http-<16 hex>.sock and claude-socks-<16 hex>.sock
SOCKET_NAME = re.compile(r"claude-(http|socks)-[0-9a-f]{16}\.sock")
BRIDGE_ARG = re.compile(r"UNIX-LISTEN:([^,]*/claude-(?:http|socks)-[0-9a-f]{16}\.sock)(,|$)")


def state_dir() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "lane-control" / "srt"


def records_dir() -> Path:
    return state_dir() / "run" / "helpers"


def supported() -> bool:
    """Linux with /proc: where srt starts its bridges and a process's start time can be read."""
    return sys.platform.startswith("linux") and os.path.isfile("/proc/self/stat")


# ---- processes ----

def proc_stat(pid: int) -> "dict | None":
    """pid's state, parent, start time (clock ticks since boot) and name, from /proc/<pid>/stat; None when there is
    no such process."""
    try:
        with open(f"/proc/{int(pid)}/stat", "rb") as f:
            s = f.read().decode("utf-8", "replace")
    except (OSError, ValueError):
        return None
    lp, rp = s.find("("), s.rfind(")")
    rest = s[rp + 2:].split()
    try:
        return {"state": rest[0], "ppid": int(rest[1]), "start": int(rest[19]), "comm": s[lp + 1:rp]}
    except (IndexError, ValueError):
        return None


def boot_id() -> str:
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    except OSError:
        return ""


def uid_of(pid: int) -> "int | None":
    try:
        return os.stat(f"/proc/{int(pid)}").st_uid
    except (OSError, ValueError):
        return None


def cmdline(pid: int) -> list:
    try:
        with open(f"/proc/{int(pid)}/cmdline", "rb") as f:
            raw = f.read()
    except (OSError, ValueError):
        return []
    return [a.decode("utf-8", "replace") for a in raw.split(b"\0")[:-1]] if raw else []


def running(pid, start, comm: "str | None" = None) -> bool:
    """pid names the process started at `start` (and named comm, when given), not ended (a zombie has ended), and it
    runs as this user."""
    if not isinstance(pid, int) or not isinstance(start, int) or isinstance(pid, bool) or pid <= 1:
        return False
    st = proc_stat(pid)
    if not st or st["start"] != start or st["state"] in ("Z", "X", "x"):
        return False
    if comm is not None and st["comm"] != comm:
        return False
    return uid_of(pid) == os.getuid()


def started_at(start_ticks: int) -> str:
    """A start time in clock ticks since boot as local time, for a report."""
    try:
        btime = next(int(line.split()[1]) for line in Path("/proc/stat").read_text().splitlines()
                     if line.startswith("btime "))
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(btime + start_ticks / os.sysconf("SC_CLK_TCK")))
    except (OSError, StopIteration, ValueError, IndexError):
        return "?"


# ---- records ----

def record_path(pid: int, start: int) -> Path:
    return records_dir() / f"{int(pid)}-{int(start)}.json"


def read_record(path: Path) -> "dict | None":
    """A record as written by core/srt-run.mjs: a regular file under the cap, opened without following a link or
    blocking; None when it is not one, or its owner or helpers are not in the shape written."""
    try:
        fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > RECORD_MAX or st.st_uid != os.getuid():
            return None
        with os.fdopen(fd, "rb", closefd=False) as f:
            d = json.loads(f.read(RECORD_MAX + 1).decode("utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    finally:
        os.close(fd)
    if not isinstance(d, dict) or not isinstance(d.get("owner"), dict) or not isinstance(d.get("helpers"), list):
        return None
    o = d["owner"]
    if not all(isinstance(o.get(k), int) and not isinstance(o.get(k), bool) for k in ("pid", "start")):
        return None
    helpers = []
    for h in d["helpers"]:
        if (isinstance(h, dict) and isinstance(h.get("comm"), str) and
                all(isinstance(h.get(k), int) and not isinstance(h.get(k), bool) for k in ("pid", "start"))):
            helpers.append(h)
    d["helpers"] = helpers
    d["sockets"] = [s for s in d.get("sockets") or [] if isinstance(s, str)]
    return d


def records() -> list:
    """(path, record) for each record in this home's state folder; one that does not read is left out (and left)."""
    d = records_dir()
    try:
        names = sorted(os.listdir(d))
    except OSError:
        return []
    out = []
    for n in names:
        if not n.endswith(".json"):
            continue
        r = read_record(d / n)
        if r is not None:
            out.append((d / n, r))
    return out


def owner_running(rec: dict) -> bool:
    """The session that wrote rec still runs: same boot, its runner's pid started at the recorded time."""
    if rec.get("boot") != boot_id():
        return False
    return running(rec["owner"]["pid"], rec["owner"]["start"])


def live_helpers(rec: dict) -> list:
    """The helpers rec names that still run (same boot, pid, start time and name, this user)."""
    if rec.get("boot") != boot_id():
        return []
    return [h for h in rec["helpers"] if running(h["pid"], h["start"], h["comm"])]


def remove_socket(path: str) -> bool:
    """One of srt's bridge sockets, by the name srt gives them, a socket of this user's: never a link, never another
    kind of file."""
    if not SOCKET_NAME.fullmatch(os.path.basename(path)) or not os.path.isabs(path):
        return False
    try:
        st = os.lstat(path)
        if not stat.S_ISSOCK(st.st_mode) or st.st_uid != os.getuid():
            return False
        os.unlink(path)
        return True
    except OSError:
        return False


def stop(rec: dict, wait: float = STOP_WAIT) -> list:
    """TERM each helper of rec that still runs, KILL any still there after `wait`; each checked again just before
    its signal. Then its bridge sockets go. Returns the helpers it signalled."""
    hit = []
    for h in live_helpers(rec):
        try:
            os.kill(h["pid"], signal.SIGTERM)
            hit.append(h)
        except OSError:
            pass
    deadline = time.monotonic() + wait
    while hit and time.monotonic() < deadline and any(running(h["pid"], h["start"], h["comm"]) for h in hit):
        time.sleep(0.05)
    for h in hit:
        if running(h["pid"], h["start"], h["comm"]):
            try:
                os.kill(h["pid"], signal.SIGKILL)
            except OSError:
                pass
    for s in rec["sockets"]:
        remove_socket(s)
    return hit


def remove(path: Path) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def sweep() -> list:
    """At a lane-srt start: for each record whose owner is gone, stop its helpers and remove it. Returns (owner pid,
    helpers stopped) for each record that still had helpers running."""
    if not supported():
        return []
    out = []
    for path, rec in records():
        if owner_running(rec):
            continue  # another live session's
        hit = stop(rec)
        remove(path)
        if hit:
            out.append((rec["owner"]["pid"], hit))
    return out


def describe(h: dict) -> str:
    argv = h.get("argv") if isinstance(h.get("argv"), list) else []
    sock = next((m.group(1) for a in argv if isinstance(a, str) for m in [BRIDGE_ARG.search(a)] if m), "")
    return f"{h['comm']} pid {h['pid']}" + (f" ({sock})" if sock else "") + f", started {started_at(h['start'])}"


def leftovers() -> list:
    """What `sandbox check` reports: for each record whose owner is gone, the helpers that still run."""
    if not supported():
        return []
    out = []
    for path, rec in records():
        if owner_running(rec):
            continue
        live = live_helpers(rec)
        if live:
            out.append({"record": str(path), "owner": rec["owner"]["pid"], "helpers": live})
    return out


def orphan_bridges() -> list:
    """srt bridges of this user's that no record names and whose parent is gone (reparented to pid 1 or to a
    subreaper such as systemd): a run in another HOME, or one from before records were kept. Reported only: a
    process is never stopped by its name or command line alone."""
    if not supported():
        return []
    named = {(h["pid"], h["start"]) for _, rec in records() for h in rec["helpers"]}
    me = os.getuid()
    out = []
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        pid = int(d)
        st = proc_stat(pid)
        if not st or st["comm"] != "socat" or st["state"] in ("Z", "X") or uid_of(pid) != me:
            continue
        sock = next((m.group(1) for a in cmdline(pid) for m in [BRIDGE_ARG.search(a)] if m), "")
        if not sock or (pid, st["start"]) in named:
            continue
        parent = proc_stat(st["ppid"]) if st["ppid"] > 1 else None
        if st["ppid"] > 1 and parent and parent["comm"] not in ("systemd", "init"):
            continue  # its runner is still there (a live run, lane-srt's or another srt user's such as Claude's own)
        out.append({"pid": pid, "start": st["start"], "comm": "socat", "argv": [f"UNIX-LISTEN:{sock}"]})
    return out


def report_lines() -> list:
    """`sandbox check`'s lines about helpers left running."""
    lines = []
    left = leftovers()
    for x in left:
        lines.append(f"sandbox helpers: left by an ended session (runner pid {x['owner']} is gone): "
                     f"{'; '.join(describe(h) for h in x['helpers'])}")
    if left:
        lines.append("todo: the next lane-srt start stops them (by their recorded pid and start time)")
    orphans = orphan_bridges()
    for h in orphans:
        lines.append(f"sandbox helpers: an srt bridge with no runner and no lane-srt record: {describe(h)} (a run "
                     f"under another HOME, or from before lane-srt recorded its helpers)")
    if orphans:
        lines.append(f"todo: if they are yours, stop them yourself: kill {' '.join(str(h['pid']) for h in orphans)}")
    if not lines:
        lines.append("sandbox helpers: none left running")
    return lines


# ---- the watcher ----

def start_watcher(record: Path) -> "int | None":
    """Before lane-srt execs the runner: a watcher in its own session, holding a pidfd on this process (the runner
    after the exec) and nothing else of lane-srt's (no terminal, no lock, no pipe), that stops the runner's recorded
    helpers when it ends. Double forked, so it is no child of the runner (whose own children are its helpers).
    Returns the first child's pid (reaped here), or None where it cannot run (no pidfd: the sweep remains)."""
    if not supported() or not hasattr(os, "pidfd_open"):
        return None
    me = os.getpid()
    try:
        pfd = os.pidfd_open(me)
    except OSError:
        return None
    try:
        pid = os.fork()
    except OSError:
        os.close(pfd)
        return None
    if pid == 0:  # pragma: no cover - the child execs or exits
        try:
            os.setsid()
            if os.fork():
                os._exit(0)
            null = os.open(os.devnull, os.O_RDWR)
            for fd in (0, 1, 2):
                os.dup2(null, fd)
            os.set_inheritable(pfd, True)
            maxfd = os.sysconf("SC_OPEN_MAX") if hasattr(os, "sysconf") else 65536
            os.closerange(3, pfd)
            os.closerange(pfd + 1, max(maxfd, pfd + 2))
            os.chdir("/")
            os.execv(sys.executable, [sys.executable, "-I", str(Path(__file__).resolve()), "watch", str(pfd),
                                      str(me), str(record)])
        finally:
            os._exit(1)
    os.close(pfd)
    try:
        os.waitpid(pid, 0)
    except OSError:
        pass
    return pid


def watch(fd: int, owner: int, record: Path) -> int:
    """Wait for the runner (pidfd fd) to end, then stop the helpers its record names and remove the record."""
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    p = select.poll()
    p.register(fd, select.POLLIN)
    while not p.poll():
        pass
    rec = read_record(record)
    if rec is None or rec["owner"]["pid"] != owner or owner_running(rec):
        return 0
    stop(rec)
    remove(record)
    return 0


def main(argv: list) -> int:
    if len(argv) == 4 and argv[0] == "watch":
        return watch(int(argv[1]), int(argv[2]), Path(argv[3]))
    print("usage: srthelpers.py watch <pidfd> <owner pid> <record>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
