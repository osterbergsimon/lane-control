"""Orca's supervised workers (`orca-ide orchestration worker-list`), read page after page: the one pager (pages) and the
rows lane-sweep and lane-wait read. Read only. A cut list is said: a worker not in it is not known to be gone."""
import json
import subprocess

PAGES = 100  # of 100 rows, newest first: a cut list lacks only the oldest
CUT = f"Orca's worker list is cut at {PAGES} pages"
DONE_STATES = {"succeeded", "failed", "cancelled", "canceled", "completed", "abandoned", "stopped", "released"}


def page_args(cursor: "str | None") -> list:
    """The arguments of one page of a worker-list: the first (cursor None), or the one after it."""
    return ["--limit", "100", *(["--cursor", cursor] if cursor else [])]


def pages(fetch) -> "tuple[list, dict, bool]":
    """(worker rows, scope, cut) of a worker-list: `fetch(cursor)` gives one page's `result` (page_args). The next
    page's cursor is result.nextCursor in the concise view and result.page.nextCursor with --full (Orca 1.4.286). cut:
    PAGES pages were read and Orca names more, so a worker not among the rows may still exist and run. What `fetch`
    raises passes through; RuntimeError for a page with no worker list."""
    found, scope, cursor = [], {}, None
    for _ in range(PAGES):
        res = fetch(cursor)
        if not isinstance(res, dict) or not isinstance(res.get("workers"), list):
            raise RuntimeError("a page of Orca's worker list holds no list of workers")
        found += [w for w in res["workers"] if isinstance(w, dict)]
        scope = scope or res.get("scope") or {}
        cursor = res.get("nextCursor") or (res.get("page") or {}).get("nextCursor")
        if not cursor:
            return found, scope, False
    return found, scope, True


def rows(orca: str, say=None) -> list:
    """Every worker row of `worker-list --json`, all pages. Raises RuntimeError with Orca's own message. `say` is told
    when rows are missing: the list was cut, or Orca scoped it to the calling terminal's Run."""
    def page(cursor):
        cmd = [orca, "orchestration", "worker-list", "--json"] + (["--cursor", cursor] if cursor else [])
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
            data = json.loads(r.stdout or "{}")
        except (OSError, subprocess.TimeoutExpired, ValueError) as e:
            raise RuntimeError(f"orca-ide orchestration worker-list: {type(e).__name__}") from None
        if r.returncode != 0 or not data.get("ok", False):
            msg = (data.get("error") or {}).get("message") or r.stderr.strip().splitlines()[-1:] or f"exit {r.returncode}"
            raise RuntimeError(f"orca-ide orchestration worker-list: {msg if isinstance(msg, str) else msg[0]}")
        return data.get("result") or {}

    found, scope, cut = pages(page)
    if say and cut:
        say(CUT)
    if say and scope.get("source") == "bound":
        say("Orca's worker list holds only the Run bound to this terminal")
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
