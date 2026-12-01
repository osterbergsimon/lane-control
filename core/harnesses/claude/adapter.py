"""Claude Code harness adapter (core/harnesses/__init__.py has the interface).

Persona: a SessionStart hook (matchers startup|resume|clear|compact) in the checkout's uncommitted
.claude/settings.local.json runs core/harnesses/persona-hook.sh (path shell-quoted: Claude runs hook commands in a
shell), which prints $LANE_PERSONA for the session started with the markers and nothing for any other.
Idle: the time of the newest turn in the transcripts in ~/.claude/projects/<encoded path>/.
"""
import json
import os
import re
import shlex
import stat
import sys
import tempfile
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
import beads  # noqa: E402
import harnesses  # noqa: E402

NAME = "claude"
STATUS = "in use"
ORCA_AGENT_ID = "claude"
MODEL_FLAGS = frozenset({"model", "effort"})
MATCHER = beads.OUR_HOOK_MATCHER  # one place, so beads.hook_notes can tell our own entry from another
HOOK_TAIL = ("core", "harnesses", "persona-hook.sh")
TURN_TYPES = ("user", "assistant")
TAIL_FIRST = 64 * 1024
TAIL_MAX = 16 * 1024 * 1024  # one line can be megabytes (a tool result): the longest seen was under 5 MB


def start_command(role: str, persona: Path, model: str, permission_mode: "str | None") -> list:
    """argv for an Orca terminal's --command: env LANE_ROLE=<role> LANE_PERSONA=<persona> claude --model <model>."""
    cmd = harnesses.env_prefix(role, persona, model) + ["claude", "--model", model]
    if permission_mode:
        cmd += ["--permission-mode", permission_mode]
    return cmd


def _ours(hook) -> bool:
    """Our hook: one command word, a path ending core/harnesses/persona-hook.sh (another tool's script of the same
    name is not ours)."""
    if not isinstance(hook, dict):
        return False
    try:
        words = shlex.split(str(hook.get("command", "")))
    except ValueError:
        return False
    return len(words) == 1 and Path(words[0]).parts[-3:] == HOOK_TAIL


def _read_settings(path: Path):
    """(data, SessionStart list) of an uncommitted settings file; ValueError (file left as it is) when it is not JSON or
    not shaped as expected."""
    data = {}
    if path.exists():
        try:
            data = json.loads(path.read_text().strip() or "{}")
        except json.JSONDecodeError as e:
            raise ValueError(f"{path}: not valid JSON ({e}); fix it by hand, it was left as it is") from None
    hooks = data.get("hooks", {}) if isinstance(data, dict) else None
    starts = hooks.get("SessionStart", []) if isinstance(hooks, dict) else None
    if not isinstance(starts, list):
        raise ValueError(f"{path}: not an object with hooks.SessionStart a list; fix it by hand, it was left as it is")
    return data, starts


def install_persona_hook(checkout: Path) -> list:
    """Add the persona hook to <checkout>/.claude/settings.local.json once, as its own SessionStart entry; every other
    setting, entry and hook is kept as it is. Our hook found anywhere else (a moved lane-control, an entry shared
    with someone else's hook, a duplicate) is taken out of that place only, so the file ends with exactly one entry
    of ours. Returns change lines."""
    path = Path(checkout) / ".claude" / "settings.local.json"
    data, starts = _read_settings(path)
    hooks = data.get("hooks", {})
    want = {"matcher": MATCHER, "hooks": [{"type": "command", "command": shlex.quote(str(harnesses.PERSONA_HOOK))}]}

    def holds_ours(e):
        return isinstance(e, dict) and isinstance(e.get("hooks"), list) and any(_ours(h) for h in e["hooks"])
    if [e for e in starts if holds_ours(e)] == [want]:
        return []
    kept = []
    for e in starts:
        if not holds_ours(e):
            kept.append(e)
            continue
        others = [h for h in e["hooks"] if not _ours(h)]
        if others:  # someone else's hooks share this entry: keep the entry and them, take only ours out
            kept.append({**e, "hooks": others})
    data["hooks"] = {**hooks, "SessionStart": kept + [want]}
    _write_atomic(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    what = "updated" if any(holds_ours(e) for e in starts) else "added"
    return [f"{path}: {what} the SessionStart persona hook ({MATCHER})"]


def install_beads_hook(checkout: Path) -> list:
    """Add `bd prime` as a SessionStart hook (same matchers as the persona hook) to <checkout>/.claude/settings.local.json
    once, as its own entry; nothing else in the file changes. Nothing is added when bd is missing or has no working
    `bd prime`, or when any settings layer (the user's, the committed .claude/settings.json, this file) already runs
    `bd prime` as a SessionStart hook whose matcher covers `startup`, as a plain command or a shell line (two would
    run it twice: core/beads.py hook_notes says so). A `bd prime` on another event (PreCompact, Stop) or for other
    matchers only (`compact`, `resume`) does not stop it: a session would start with no beads context. Only this file is
    ever written. Returns change lines."""
    checkout = Path(checkout)
    if any(h.covers_start and h.runs is not False for h in beads.prime_hooks(checkout)):
        return []
    command = beads.bd_prime_command(checkout)
    if command is None:
        return []
    path = checkout / ".claude" / "settings.local.json"
    data, starts = _read_settings(path)

    def holds_bd(e):
        return (isinstance(e, dict) and e.get("matcher") == MATCHER and isinstance(e.get("hooks"), list)
                and any(isinstance(h, dict) and h.get("command") == command for h in e["hooks"]))
    if any(holds_bd(e) for e in starts):
        return []
    want = {"matcher": MATCHER, "hooks": [{"type": "command", "command": command}]}
    data["hooks"] = {**data.get("hooks", {}), "SessionStart": starts + [want]}
    _write_atomic(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    return [f"{path}: added the SessionStart beads hook `{command}` ({MATCHER})"]


BRANCH = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]*")
AWAY_GUARD = harnesses.AWAY_GUARD
GUARD_TIMEOUT_S = 120  # above the guard's own deadline (90 s), so it refuses by itself before Claude Code gives up on it


def away_deny_rules(integration: str) -> list:
    """The deny rules of the ratchet: no push to the integration branch. A merge is judged by the PreToolUse hook
    (away_guard_command), which refuses only ratchet work, so queued work still merges into its own target."""
    if not BRANCH.fullmatch(integration or ""):
        raise ValueError(f"not a branch name: {integration!r}")
    return [f"Bash(git push origin {integration}:*)", f"Bash(git push origin HEAD:{integration}:*)",
            f"Bash(git push origin HEAD:refs/heads/{integration}:*)"]


def away_guard_command() -> str:
    """The PreToolUse hook's command line: core/harnesses/away-merge-guard.py, shell-quoted (Claude runs hook commands in
    a shell), and `|| exit 2` so that a guard which cannot start (moved, no python3) blocks the call rather than letting
    it through."""
    return f"{shlex.quote(str(AWAY_GUARD))} || exit 2"


def _read_denies(path: Path):
    """(data, permissions dict, deny list) of the uncommitted settings file; ValueError (file left as it is) when it is
    not JSON or permissions.deny or hooks.PreToolUse is not shaped as expected. Missing parts come back empty, not
    created."""
    data = {}
    if path.exists():
        try:
            data = json.loads(path.read_text().strip() or "{}")
        except json.JSONDecodeError as e:
            raise ValueError(f"{path}: not valid JSON ({e}); fix it by hand, it was left as it is") from None
    perms = data.get("permissions", {}) if isinstance(data, dict) else None
    deny = perms.get("deny", []) if isinstance(perms, dict) else None
    hooks = data.get("hooks", {}) if isinstance(data, dict) else None
    pre = hooks.get("PreToolUse", []) if isinstance(hooks, dict) else None
    if not isinstance(deny, list) or not isinstance(pre, list):
        raise ValueError(f"{path}: not an object with permissions.deny and hooks.PreToolUse lists; fix it by hand, it "
                         "was left as it is")
    return data, perms, deny


def _guard_entry(command: str) -> dict:
    """The guard's PreToolUse entry. `onFailure: "block"` makes a hook that fails or times out block the call (Claude
    Code 2.1.332 has it; an older one ignores the field, and then the guard's own deadline under `timeout` is what
    holds)."""
    return {"matcher": "Bash", "onFailure": "block",
            "hooks": [{"type": "command", "command": command, "timeout": GUARD_TIMEOUT_S}]}


def _without_guard(pre: list, commands: set) -> list:
    """PreToolUse entries with our guard hooks (any of `commands`) taken out; an entry left with no hook goes."""
    out = []
    for e in pre:
        if isinstance(e, dict) and isinstance(e.get("hooks"), list):
            kept = [h for h in e["hooks"] if not (isinstance(h, dict) and h.get("command") in commands)]
            if len(kept) != len(e["hooks"]):
                if kept:
                    out.append({**e, "hooks": kept})
                continue
        out.append(e)
    return out


def install_away_denies(checkout: Path, integration: str, project: "str | None" = None) -> list:
    """Put the ratchet's guards in <checkout>/.claude/settings.local.json: the push rules (away_deny_rules) in
    permissions.deny, skipping any already there, and the merge guard as a PreToolUse hook on Bash. A blanket
    `Bash(gh pr merge:*)` an older period added is taken out, and a guard hook recorded at another path is replaced.
    What was added, and which parts of the file did not exist before, is noted in harnesses.away_denies_record, so
    remove_away_denies takes out only ours. Returns change lines (none when nothing changed)."""
    rules = away_deny_rules(integration)
    command = away_guard_command()
    path = Path(checkout) / ".claude" / "settings.local.json"
    data, perms, deny = _read_denies(path)
    rec_path = harnesses.away_denies_record(checkout)
    try:
        rec = json.loads(rec_path.read_text())
        added = [r for r in rec["added"] if isinstance(r, str)]
        old_hooks = [h for h in rec.get("hooks", []) if isinstance(h, str)]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        rec, added, old_hooks = {}, [], []
    stale = [r for r in added if r not in rules and r in deny]
    missing = [r for r in rules if r not in deny]
    hooks = data.get("hooks", {})
    pre = hooks.get("PreToolUse", [])
    want = _guard_entry(command)
    has_guard = want in pre
    stale_hooks = {h for h in old_hooks if h != command}  # a guard recorded at another path
    if not has_guard:
        stale_hooks.add(command)  # our entry in an older shape goes; the new one comes
    if not missing and not stale and has_guard and _without_guard(pre, stale_hooks) == pre:
        return []
    rec = {"added": [r for r in added if r not in stale] + missing,
           "hooks": [command],
           "created_file": rec.get("created_file", not path.exists()),
           "created_permissions": rec.get("created_permissions", "permissions" not in data),
           "created_deny": rec.get("created_deny", "deny" not in perms),
           "created_hooks": rec.get("created_hooks", "hooks" not in data),
           "created_pretooluse": rec.get("created_pretooluse", "PreToolUse" not in hooks)}
    rec_path.parent.mkdir(parents=True, exist_ok=True)
    _write_atomic(rec_path, json.dumps(rec, indent=2) + "\n")  # the record first: nothing is in place unrecorded
    pre = _without_guard(pre, stale_hooks)
    if not has_guard:
        pre = pre + [want]
    data["permissions"] = {**perms, "deny": [r for r in deny if r not in stale] + missing}
    data["hooks"] = {**hooks, "PreToolUse": pre}
    _write_atomic(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    lines = []
    if missing:
        lines.append(f"{path}: added {len(missing)} ratchet deny rule(s): {', '.join(missing)}")
    if stale:
        lines.append(f"{path}: took out the blanket rule(s) {', '.join(stale)}: queued work merges as usual")
    if not has_guard:
        lines.append(f"{path}: added the ratchet merge guard (a PreToolUse hook on Bash: {command})")
    return lines


def remove_away_denies(checkout: Path) -> list:
    """Take out the deny rules and the guard hook install_away_denies added (and the file or sections it created, if
    they are empty now); every other rule and hook stays. Nothing recorded, nothing removed. Returns change lines."""
    rec_path = harnesses.away_denies_record(checkout)
    try:
        rec = json.loads(rec_path.read_text())
        added = [r for r in rec["added"] if isinstance(r, str)]
        ours = set(h for h in rec.get("hooks", []) if isinstance(h, str))
    except FileNotFoundError:
        return []
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise ValueError(f"{rec_path}: cannot be read; the ratchet's deny rules and guard hook in the checkout's settings "
                         "must be taken out by hand") from None
    path = Path(checkout) / ".claude" / "settings.local.json"
    lines = []
    if path.exists():
        data, perms, deny = _read_denies(path)
        hooks = data.get("hooks", {})
        pre = hooks.get("PreToolUse", [])
        gone = [r for r in added if r in deny]
        pre_left = _without_guard(pre, ours)
        if gone or pre_left != pre:
            if gone:
                perms = {k: v for k, v in perms.items() if k != "deny"}
                rest = [r for r in deny if r not in added]
                if rest or not rec.get("created_deny"):
                    perms["deny"] = rest
                data = {k: v for k, v in data.items() if k != "permissions"}
                if perms or not rec.get("created_permissions"):
                    data["permissions"] = perms
            if pre_left != pre:
                hooks = {k: v for k, v in hooks.items() if k != "PreToolUse"}
                if pre_left or not rec.get("created_pretooluse"):
                    hooks["PreToolUse"] = pre_left
                data = {k: v for k, v in data.items() if k != "hooks"}
                if hooks or not rec.get("created_hooks"):
                    data["hooks"] = hooks
            if not data and rec.get("created_file"):
                path.unlink()
            else:
                _write_atomic(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
            lines.append(f"{path}: removed the ratchet's guards ({len(gone)} deny rule(s)"
                         + (", the merge guard hook)" if pre_left != pre else ")"))
    rec_path.unlink(missing_ok=True)
    return lines


def _write_atomic(path: Path, text: str):
    """Write through a temp file and a rename beside the real file (a symlink stays a link, its target is replaced),
    keeping the file's mode, so a crash never leaves the owner's settings cut short."""
    target = path.resolve() if path.is_symlink() else path
    target.parent.mkdir(parents=True, exist_ok=True)
    mode = stat.S_IMODE(target.stat().st_mode) if target.exists() else None
    fd, tmp = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def project_dir(checkout: Path) -> Path:
    """Claude's transcript folder for a working directory: every character but letters and digits becomes '-'. The
    base is $CLAUDE_CONFIG_DIR when it is set (absolute), else ~/.claude, read from this process's environment: a
    session started with another config folder (an Orca-managed profile) keeps its transcripts there."""
    base = os.environ.get("CLAUDE_CONFIG_DIR")
    base = Path(base) if base and os.path.isabs(base) else Path.home() / ".claude"
    return base / "projects" / harnesses.encode_path(checkout)


def _turn_time(line: bytes) -> "float | None":
    """The time of one transcript line when it is a turn (a user or assistant record with a timestamp that names its
    zone), else None."""
    try:
        record = json.loads(line)
        if record["type"] not in TURN_TYPES:
            return None
        at = datetime.fromisoformat(record["timestamp"].replace("Z", "+00:00"))
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return None  # half-written, not an object, or no usable timestamp
    return at.timestamp() if at.tzinfo else None


def _read_tail(path: Path) -> "tuple[float | None, float] | None":
    """(time of the newest turn near the end of a transcript, its mtime); None when the file is gone. Reads the last
    TAIL_FIRST bytes and grows that only while they hold no turn, never past TAIL_MAX; the time is None when none of
    the bytes read is a turn. An unreadable file raises OSError."""
    try:
        f = path.open("rb")
    except FileNotFoundError:
        return None
    with f:
        st = os.fstat(f.fileno())
        window = TAIL_FIRST
        while True:
            start = max(0, st.st_size - window)
            f.seek(max(0, start - 1))
            lines = f.read(st.st_size - f.tell()).split(b"\n")
            if start:  # the end of a line that began earlier; empty when a line starts right at `start`
                del lines[0]
            times = [t for t in map(_turn_time, lines) if t is not None]
            if times or not start or window >= TAIL_MAX:
                return max(times, default=None), st.st_mtime
            window = min(window * 4, TAIL_MAX)


def idle_minutes(checkout: Path, now: float, role: str = "coordinator") -> "int | None":
    """Minutes since the newest turn of the checkout's <role> session (recorded by persona-hook.sh when the session
    started with the markers), its own sub-agents' turns included. A turn is a user or assistant record. The
    transcript's mtime is not used while any of them has one: Claude Code appends untimestamped metadata to a session
    that is doing nothing. With no turn in any of them, the newest mtime stands in. Other sessions in the same
    checkout do not count. None when no marked session is recorded or its transcript is gone. An unreadable folder,
    record or transcript raises OSError, so a caller can tell it from "no session"."""
    sid = harnesses.read_session(checkout, role, NAME)
    if sid is None:
        return None
    d = project_dir(Path(checkout).resolve())
    paths = [d / f"{sid}.jsonl"]
    sub = d / sid
    if sub.is_dir():
        for root, _dirs, files in os.walk(sub, onerror=_raise):
            paths += [Path(root) / f for f in files if f.endswith(".jsonl")]
    tails = [t for t in map(_read_tail, paths) if t is not None]
    if not tails:
        return None
    newest = max([turn for turn, _ in tails if turn is not None] or [mtime for _, mtime in tails])
    return max(0, int((now - newest) // 60))


def _raise(err: OSError):
    raise err
