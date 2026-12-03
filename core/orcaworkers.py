"""Orca's supervised workers (`orca-ide orchestration worker-list`), as lane-sweep and lane-wait read them. Read only."""
import json
import subprocess

DONE_STATES = {"succeeded", "failed", "cancelled", "canceled", "completed", "abandoned", "stopped", "released"}


def rows(orca: str) -> list:
    """Every worker row of `worker-list --json`, all pages. Raises RuntimeError with Orca's own message."""
    found, cursor = [], None
    for _ in range(20):  # 100 rows a page, newest first: a cut list lacks only the oldest
        cmd = [orca, "orchestration", "worker-list", "--json"] + (["--cursor", cursor] if cursor else [])
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
            data = json.loads(r.stdout or "{}")
        except (OSError, subprocess.TimeoutExpired, ValueError) as e:
            raise RuntimeError(f"orca-ide orchestration worker-list: {type(e).__name__}") from None
        if r.returncode != 0 or not data.get("ok", False):
            msg = (data.get("error") or {}).get("message") or r.stderr.strip().splitlines()[-1:] or f"exit {r.returncode}"
            raise RuntimeError(f"orca-ide orchestration worker-list: {msg if isinstance(msg, str) else msg[0]}")
        res = data.get("result") or {}
        found += [w for w in res.get("workers") or [] if isinstance(w, dict)]
        cursor = res.get("nextCursor")
        if not cursor:
            break
    return found


def path_of(w: dict) -> str:
    ws = str(w.get("workspace") or "")
    return ws.split("::", 1)[1] if "::" in ws else ""


def is_done(w: dict) -> bool:
    """A finished state or a released terminal. An exited agent with an unfinished state is not done: it died without
    reporting."""
    return str(w.get("state") or "").lower() in DONE_STATES or w.get("terminalState") == "released"


def is_live(w: dict) -> bool:
    """A worker on this machine that has not finished and whose agent Orca sees running."""
    return w.get("host") in (None, "", "local") and not is_done(w) and w.get("liveness") == "live"
