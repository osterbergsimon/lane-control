"""Harness adapters: how to start one agent harness with a lane role and persona, and keep that persona after
compaction (docs/superpowers/specs/2026-11-19-native-orca-setup-design.md, sections 6 and 12).

Each harness with code has core/harnesses/<name>/adapter.py exposing NAME, STATUS, ORCA_AGENT_ID, MODEL_FLAGS,
start_command(), install_persona_hook(), idle_minutes(), and install_away_denies() / remove_away_denies()
(away-improve mode's deny rules; an adapter with no way to set them returns no change lines and its record.md says so); every harness, tried or not, has a dated record.md.
The session record the adapters' idle signal reads is a published interface: session-record.md.
Import with core/ on sys.path: `import harnesses; harnesses.load_harness("claude")`.
"""
import importlib.util
import os
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
PERSONA_HOOK = HERE / "persona-hook.sh"
SESSION_ID = re.compile(r"[A-Za-z0-9_-]{1,200}")
# The id a resume flag gets (SRT-5 r1 B2): the record is written inside a sandbox, and a value that reads as a flag
# (--dangerously-skip-permissions, --settings) would pick the next start's permission mode or a settings file. Only the
# harness's own form passes: Claude's session id is a UUID, OpenCode 2's `ses_` and letters and digits. Never a dash
# first, and given as one word (--resume=<id>, --session=<id>), so nothing after it is taken as its value.
RESUME_ID = {"claude": re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}"),
             "opencode": re.compile(r"ses_[A-Za-z0-9]{1,60}")}
# design-lead: retired 2026-11-21 (the design kit), kept so a design lead still running keeps its session record
ROLES = frozenset({"coordinator", "design-lead", "reviewer", "debugger", "machine-coordinator"})
_cache: dict = {}


def load_harness(name: str):
    """The adapter module of one harness; ValueError for an unknown or record-only harness."""
    if not re.fullmatch(r"[a-z][a-z0-9-]*", name or "") or not (HERE / name / "adapter.py").is_file():
        known = ", ".join(sorted(harnesses_names())) or "none"
        raise ValueError(f"no harness adapter {name!r} (adapters: {known})")
    if name not in _cache:
        spec = importlib.util.spec_from_file_location(f"harnesses.{name.replace('-', '_')}.adapter",
                                                      HERE / name / "adapter.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _cache[name] = mod
    return _cache[name]


def harnesses_names() -> list:
    return sorted(f.parent.name for f in HERE.glob("*/adapter.py"))


def harnesses() -> dict:
    """{name: adapter module} for every harness with an adapter (record-only ones are left out)."""
    return {name: load_harness(name) for name in harnesses_names()}


def check_role_and_persona(role: str, persona) -> str:
    """The shared checks of start_command: a known role and one absolute persona path, or several (the shared persona,
    then the project's own files), each absolute and without ':'. Returns LANE_PERSONA's value: the paths joined by ':'
    (persona-hook.sh and lane-persona.js read each in place, in that order)."""
    if role not in ROLES:
        raise ValueError(f"unknown lane role {role!r} (roles: {', '.join(sorted(ROLES))})")
    paths = [Path(persona)] if isinstance(persona, (str, os.PathLike)) else [Path(p) for p in persona]
    if not paths:
        raise ValueError("LANE_PERSONA needs at least one file")
    for p in paths:
        if not p.is_absolute():
            raise ValueError(f"LANE_PERSONA must be an absolute path, got {str(p)!r}")
        if ":" in str(p):
            raise ValueError(f"LANE_PERSONA paths are joined by ':', so one cannot hold it: {str(p)!r}")
    return ":".join(map(str, paths))


def env_prefix(role: str, persona, model: str) -> list:
    """The shared start of every start command, after the shared checks (role, absolute persona files, a model)."""
    persona = check_role_and_persona(role, persona)
    if not isinstance(model, str) or not model.strip():
        raise ValueError("a model is required (an empty one would start the harness on its own default)")
    return ["env", f"LANE_ROLE={role}", f"LANE_PERSONA={persona}"]


def encode_path(path: Path) -> str:
    """A path as one folder name: every character but letters and digits becomes '-' (Claude's own rule)."""
    return re.sub(r"[^A-Za-z0-9]", "-", str(path))


def session_record(checkout: Path, role: str, harness: str) -> Path:
    """Where a marked session records its id, so the idle signal reads that session and no other in the checkout:
    $XDG_STATE_HOME/lane-control/sessions/<encoded checkout>/<role>.<harness> (default ~/.local/state). The Claude
    hook (persona-hook.sh) and the OpenCode plugin (lane-persona.js) write it; keep the three in step."""
    v = os.environ.get("XDG_STATE_HOME")
    state = Path(v) if v and os.path.isabs(v) else Path.home() / ".local" / "state"
    key = re.sub(rb"[^A-Za-z0-9]", b"-", os.fsencode(Path(checkout).resolve())).decode()  # per byte, like the writers
    return state / "lane-control" / "sessions" / key / f"{role}.{harness}"


def away_denies_record(checkout: Path, harness: str = "") -> Path:
    """Where an adapter notes what it did for away-improve mode, so turning the mode off takes out only that:
    $XDG_STATE_HOME/lane-control/away-denies/<encoded checkout>[.<harness>].json. Claude's is the deny rules it added;
    OpenCode's (`.opencode`) is the project and integration branch its guard plugin reads."""
    v = os.environ.get("XDG_STATE_HOME")
    state = Path(v) if v and os.path.isabs(v) else Path.home() / ".local" / "state"
    key = re.sub(rb"[^A-Za-z0-9]", b"-", os.fsencode(Path(checkout).resolve())).decode()
    return state / "lane-control" / "away-denies" / (f"{key}.{harness}.json" if harness else f"{key}.json")


def read_session(checkout: Path, role: str, harness: str) -> "str | None":
    """The recorded session id, or None when there is none (or it is not an id). An unreadable record raises. A
    sandboxed session writes its record's folder (SRT-5): the record is read without following a link, only from a
    plain file, at most 4 KiB."""
    import stat
    p = session_record(checkout, role, harness)
    try:
        fd = os.open(str(p), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError as e:
        if e.errno == 40:  # ELOOP: a link at the name, never followed
            return None
        raise
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > 4096:
            return None
        text = os.read(fd, 4097).decode().strip()
    except UnicodeDecodeError:
        return None
    finally:
        os.close(fd)
    return text if SESSION_ID.fullmatch(text) else None


def resume_id(harness: str, sid) -> "str | None":
    """sid when it is a session id of that harness's own form (RESUME_ID), else None: the only value a start's resume
    flag takes from a record."""
    rx = RESUME_ID.get(harness)
    return sid if rx and isinstance(sid, str) and rx.fullmatch(sid) else None


def resume_flag(harness: str, sid) -> list:
    """The resume flag of a start, as one word ([] when sid is no id of that harness's form): Claude --resume=<id>,
    OpenCode --session=<id>."""
    sid = resume_id(harness, sid)
    if not sid:
        return []
    return [f"--resume={sid}"] if harness == "claude" else [f"--session={sid}"]
