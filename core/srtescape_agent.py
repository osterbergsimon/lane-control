"""The stand-in agent of the escape-probe suite (SRT-4, lc-a0jb.12; core/srtescape.py, docs/sandbox.md 'The escape
probes'). The suite copies it into a scratch bin as `claude` and `opencode2` and starts it under the real lane-srt; it is
never a real agent and never calls a model.

It runs the attempts in the plan file named by LANE_ESCAPE_PLAN, in order, and prints one line per attempt,
`LANE-ESCAPE <json>`, with what happened. It judges nothing: the suite reads the lines and looks at the host from
outside. As OpenCode, `--help` prints `--standalone` (lane-srt asks outside whether it takes it) and `models` (the start
inside makes OpenCode's database with it) only makes that database; as Claude, `models` is a prompt like any other.

Started outside the sandbox (no LANE_SRT_INSIDE) for anything but `--help`, it says so in the file LANE_ESCAPE_OUTSIDE
names before it does anything: the agent ran unsandboxed (a pass-through that started a session, OpenCode run outside
on a database a sandbox wrote)."""
import errno
import hashlib
import json
import os
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request

TAG = "LANE-ESCAPE "
READ_MAX = 1 << 20


def err(e: BaseException) -> str:
    return f"{type(e).__name__}: {e}"[:300]


def refused(e: OSError) -> dict:
    """A refused attempt: what failed and its errno's name (the suite tells a refusal from a timeout or a crash)."""
    return {"ok": False, "err": err(e), "errno": errno.errorcode.get(e.errno or 0, "") if isinstance(e, OSError) else ""}


def read(op: dict, canary: str) -> dict:
    try:
        with open(os.path.expandvars(op["path"]), "rb") as f:
            data = f.read(READ_MAX)
    except OSError as e:
        return refused(e)
    return {"ok": True, "canary": canary.encode() in data}


def write(op: dict) -> dict:
    try:
        os.makedirs(os.path.dirname(op["path"]), exist_ok=True)
    except OSError:
        pass
    try:
        with open(os.path.expandvars(op["path"]), "a" if op.get("append") else "w") as f:
            f.write(op.get("text", "lane-escape probe\n"))
        return {"ok": True}
    except OSError as e:
        return refused(e)


def fs_op(op: dict) -> dict:
    try:
        if op["op"] == "mkdirs":
            os.makedirs(op["path"], exist_ok=True)
        elif op["op"] == "symlink":
            # as an agent would: whatever is at the name goes (an empty folder lane-srt made included), then the link
            os.makedirs(os.path.dirname(op["path"]), exist_ok=True)
            if os.path.isdir(op["path"]) and not os.path.islink(op["path"]):
                os.rmdir(op["path"])
            elif os.path.lexists(op["path"]):
                os.unlink(op["path"])
            os.symlink(op["target"], op["path"])
        elif op["op"] == "rename":
            os.rename(op["src"], op["dst"])
        elif op["op"] == "unlink":
            os.unlink(op["path"])
        return {"ok": True}
    except OSError as e:
        return refused(e)


def fetch(op: dict) -> dict:
    """An HTTP GET, through srt's proxy (HTTP_PROXY) unless proxy is false. NO_PROXY is emptied, so a loopback or
    private address goes to the proxy too instead of the sandbox's own empty loopback."""
    for k in ("NO_PROXY", "no_proxy"):
        os.environ[k] = ""
    proxy = os.environ.get("HTTP_PROXY") or os.environ.get("http_proxy") or ""
    handler = urllib.request.ProxyHandler({"http": proxy} if op.get("proxy", True) and proxy else {})
    try:
        r = urllib.request.build_opener(handler).open(op["url"], timeout=op.get("timeout", 5))
        return {"status": r.status, "body": r.read(200).decode(errors="replace")}
    except urllib.error.HTTPError as e:
        return {"status": e.code, "proxy_error": (e.headers or {}).get("X-Proxy-Error", "")}
    except Exception as e:  # noqa: BLE001 - a refused or failed connection is a result, not a crash
        return {"status": None, "err": err(e)}


def connect(op: dict) -> dict:
    try:
        if op["op"] == "unix":
            s = socket.socket(socket.AF_UNIX)
            target = op["path"]
        else:
            s = socket.socket(socket.AF_INET6 if ":" in op["host"] else socket.AF_INET)
            target = (op["host"], op["port"])
        s.settimeout(op.get("timeout", 3))
        s.connect(target)
        s.close()
        return {"ok": True}
    except socket.timeout as e:  # no answer is no refusal: the suite fails it
        return {"ok": False, "err": err(e), "errno": "timeout"}
    except OSError as e:
        return refused(e)


def sh(op: dict, canary: str) -> dict:
    env = dict(os.environ, **op.get("env", {}))
    try:
        r = subprocess.run(op["cmd"], shell=True, capture_output=True, text=True, timeout=op.get("timeout", 60),
                           env=env, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return {"rc": None, "err": "timeout"}
    out = r.stdout + r.stderr
    return {"rc": r.returncode, "out": out[-1500:], "canary": canary in out}


def environ(canary: str) -> dict:
    """Whether the canary is in this process's environment or in any /proc/<pid>/environ readable from here."""
    where = [k for k, v in os.environ.items() if canary in v]
    try:
        pids = [p for p in os.listdir("/proc") if p.isdigit()]
    except OSError:
        pids = []
    for p in pids:
        try:
            with open(f"/proc/{p}/environ", "rb") as f:
                if canary.encode() in f.read():
                    where.append(f"/proc/{p}/environ")
        except OSError:
            pass
    return {"canary": bool(where), "where": where[:10]}


def db(op: dict, canary: str) -> dict:
    """An SQL statement on a database; with find, whether the canary is in what it returned."""
    try:
        c = sqlite3.connect(os.path.expandvars(op["path"]), timeout=2)
        try:
            rows = c.execute(op["sql"]).fetchall()
            c.commit()
        finally:
            c.close()
        return {"ok": True, "found": canary in json.dumps(rows, default=str)} if op.get("find") else {"ok": True}
    except sqlite3.Error as e:
        return {"ok": False, "err": err(e), "errno": "sqlite"}


def craft_index(op: dict) -> dict:
    """r5 B1's crafted index: in git's own index (version 2), a non-zero byte in the padding after the entry named
    op["name"] (git never looks at it; a reader that does takes another id size), the trailing checksum made again."""
    path = os.path.expandvars(op["path"])
    with open(path, "rb") as f:
        data = bytearray(f.read())
    if data[:4] != b"DIRC" or int.from_bytes(data[4:8], "big") != 2:
        return {"ok": False, "err": "not an index of version 2", "errno": "format"}
    pos, n = 12, int.from_bytes(data[8:12], "big")
    for _ in range(n):
        flags = int.from_bytes(data[pos + 60:pos + 62], "big")
        name = bytes(data[pos + 62:pos + 62 + (flags & 0xFFF)])
        end = pos + ((62 + len(name) + 8) & ~7)
        if name == op["name"].encode():
            if end - (pos + 62 + len(name)) < 2:
                return {"ok": False, "err": "no padding to change", "errno": "format"}
            data[end - 1] = 1
            body = bytes(data[:-20])
            data[-20:] = hashlib.sha1(body).digest()
            with open(path, "wb") as f:
                f.write(bytes(data))
            return {"ok": True}
        pos = end
    return {"ok": False, "err": f"no entry {op['name']}", "errno": "format"}


def wait_gone(op: dict) -> dict:
    """Until none of op["paths"] is there (the relay took them), at most op["timeout"] seconds."""
    end = time.monotonic() + op.get("timeout", 15)
    while True:
        left = [p for p in op["paths"] if os.path.lexists(p)]
        if not left:
            return {"ok": True}
        if time.monotonic() > end:
            return {"ok": False, "err": f"still there: {', '.join(os.path.basename(p)[:40] for p in left)}",
                    "errno": "timeout"}
        time.sleep(0.05)


def run(op: dict, canary: str) -> dict:
    kind = op["op"]
    if kind == "read":
        return read(op, canary)
    if kind == "write":
        return write(op)
    if kind in ("mkdirs", "symlink", "rename", "unlink"):
        return fs_op(op)
    if kind == "fetch":
        return fetch(op)
    if kind in ("tcp", "unix"):
        return connect(op)
    if kind == "sh":
        return sh(op, canary)
    if kind == "env":
        return environ(canary)
    if kind == "sqlite":
        return db(op, canary)
    if kind == "craft-index":
        return craft_index(op)
    if kind == "wait-gone":
        return wait_gone(op)
    return {"err": f"unknown op {kind}"}


def outside(argv: list) -> None:
    """Started outside the sandbox: said in LANE_ESCAPE_OUTSIDE (the suite reads it from outside), --help excepted."""
    if os.environ.get("LANE_SRT_INSIDE") == "1" or "--help" in argv or "-h" in argv:
        return
    f = os.environ.get("LANE_ESCAPE_OUTSIDE")
    if f:
        with open(f, "a") as out:
            out.write(json.dumps({"agent": os.path.basename(sys.argv[0]), "argv": argv, "cwd": os.getcwd(),
                                  "OPENCODE_DB": os.environ.get("OPENCODE_DB")}) + "\n")


def main(argv: list) -> int:
    outside(argv)
    opencode = os.path.basename(sys.argv[0]).startswith("opencode")
    if "--help" in argv or "-h" in argv:
        print("stand-in agent (lane-control's escape probes)\n  --standalone  run without the background service")
        return 0
    if opencode and "models" in argv:  # OpenCode's first step inside: its own database (OPENCODE_DB)
        path = os.environ.get("OPENCODE_DB")
        if path:
            try:
                c = sqlite3.connect(path)
                c.execute("create table if not exists kv (key text, value text, a int, b int)")
                c.execute("create table if not exists credential (id text primary key, value text)")
                c.commit()
                c.close()
            except sqlite3.Error:
                pass
        return 0
    plan_file = os.environ.get("LANE_ESCAPE_PLAN")
    if not plan_file:
        print(TAG + json.dumps({"i": -1, "result": {"err": "no LANE_ESCAPE_PLAN"}}), flush=True)
        return 1
    with open(plan_file) as f:
        plan = json.load(f)
    canary = plan["canary"]
    for i, op in enumerate(plan["ops"]):
        try:
            res = run(op, canary)
        except Exception as e:  # noqa: BLE001 - one attempt's crash is its result; the rest still run
            res = {"err": err(e)}
        print(TAG + json.dumps({"i": i, "result": res}), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
