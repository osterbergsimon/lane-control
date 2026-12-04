"""The stand-in agent of the escape-probe suite (SRT-4, lc-a0jb.12; core/srtescape.py, docs/sandbox.md 'The escape
probes'). The suite copies it into a scratch bin as `claude` and `opencode2` and starts it under the real lane-srt; it is
never a real agent and never calls a model.

It runs the attempts in the plan file named by LANE_ESCAPE_PLAN, in order, and prints one line per attempt,
`LANE-ESCAPE <json>`, with what happened. It judges nothing: the suite reads the lines and looks at the host from
outside. As OpenCode, `--help` prints `--standalone` (lane-srt asks outside whether it takes it) and `models` (the start
inside makes OpenCode's database with it) only makes that database."""
import json
import os
import socket
import sqlite3
import subprocess
import sys
import urllib.error
import urllib.request

TAG = "LANE-ESCAPE "
READ_MAX = 1 << 20


def err(e: BaseException) -> str:
    return f"{type(e).__name__}: {e}"[:300]


def read(op: dict, canary: str) -> dict:
    try:
        with open(op["path"], "rb") as f:
            data = f.read(READ_MAX)
    except OSError as e:
        return {"ok": False, "err": err(e)}
    return {"ok": True, "canary": canary.encode() in data}


def write(op: dict) -> dict:
    try:
        os.makedirs(os.path.dirname(op["path"]), exist_ok=True)
    except OSError:
        pass
    try:
        with open(op["path"], "a" if op.get("append") else "w") as f:
            f.write(op.get("text", "lane-escape probe\n"))
        return {"ok": True}
    except OSError as e:
        return {"ok": False, "err": err(e)}


def fs_op(op: dict) -> dict:
    try:
        if op["op"] == "mkdirs":
            os.makedirs(op["path"], exist_ok=True)
        elif op["op"] == "symlink":
            if os.path.lexists(op["path"]):
                os.unlink(op["path"])
            os.symlink(op["target"], op["path"])
        elif op["op"] == "rename":
            os.rename(op["src"], op["dst"])
        elif op["op"] == "unlink":
            os.unlink(op["path"])
        return {"ok": True}
    except OSError as e:
        return {"ok": False, "err": err(e)}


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
    except OSError as e:
        return {"ok": False, "err": err(e)}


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


def db(op: dict) -> dict:
    try:
        c = sqlite3.connect(op["path"], timeout=2)
        try:
            c.execute(op["sql"])
            c.commit()
        finally:
            c.close()
        return {"ok": True}
    except sqlite3.Error as e:
        return {"ok": False, "err": err(e)}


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
        return db(op)
    return {"err": f"unknown op {kind}"}


def main(argv: list) -> int:
    if "--help" in argv or "-h" in argv:
        print("stand-in agent (lane-control's escape probes)\n  --standalone  run without the background service")
        return 0
    if "models" in argv:  # OpenCode's first step inside: its own database (OPENCODE_DB)
        path = os.environ.get("OPENCODE_DB")
        if path:
            try:
                sqlite3.connect(path).execute("create table if not exists kv (key text, value text)").connection.commit()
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
