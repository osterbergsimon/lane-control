"""The sandbox policy source (SRT-3, lc-a0jb.11; docs/sandbox.md): one machine file no agent can write,
~/.config/lane-control/sandbox-policy.json, rendered once from the repo's defaults (core/templates/sandbox-policy.json),
with a per-project layer inside it. Deny beats allow everywhere: across layers, against the carve-outs lane-srt adds,
and in srt itself. What no layer can allow (ALWAYS_DENIED) is code, not data.

`render` turns the policy, the agent and the launch context into srt's settings, Claude's --settings and the agent's
environment; core/scripts/lane-srt writes them and starts the agent. `lane-control sandbox allow|deny|blocked|off|on|
show` (core/scripts/sandbox-policy) changes and reads the file. Paths keep `~` (srt expands it to the HOME it runs
with); `expand` turns them into real paths where a comparison needs one."""
import ipaddress
import json
import os
import re
import shlex
import stat
import tempfile
import time
from pathlib import Path

import gitrecords as G
import srt as S

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = ROOT / "core" / "templates" / "sandbox-policy.json"
KINDS = ("domains", "ips", "read", "write")
PRIVATE = "private"  # in deny.ips: srt's deniedResolvedAddresses gets the private ranges (core/srt.py RFC1918)

# Never readable, whatever a layer says (owner 2026-12-03: no browser profiles, cookies, saved logins or keyrings; no
# keys; ~/.config/gh holds the owner's full token; Orca's runtime file holds the token that starts unsandboxed agents;
# git's credential store keeps tokens in ~/.config/git/credentials).
ALWAYS_DENIED = (*S.DENIED_DIRS, *S.DENIED_FILES, "~/.config/orca/orca-runtime.json", "~/.password-store", "~/.netrc",
                 "~/.aws", "~/.kube", "~/.docker/config.json", "~/.local/share/kwalletd", "~/.config/git/credentials",
                 "~/.git-credentials", "~/.claude/.device-keys.json", "~/.local/share/opencode/auth.json")
# Readable by every agent (read only): lane-control's tree and its ~/.agents/bin links, ~/.local/bin (bd and the
# agents' own links), git's own config, Orca's hook scripts.
COMMON_READ = ("~/.agents/bin", "~/.local/bin", "~/.local/share/lane-control", "~/.gitconfig", "~/.config/git",
               "~/.orca/agent-hooks")
CACHE_ROOT = "~/.cache/lane-agents"  # the agents' cache root (D7): never the real ~/.cache; a folder per project
TMP_ROOT = "~/.cache/lane-agents-tmp"  # TMPDIR per launch, outside the cache root (r2 m4: never another launch's)
# What agents keep per project that something outside must never obey (r2 M5): OpenCode's own database.
DATA_ROOT = "~/.local/share/lane-agents"
CACHE_ENV = {"XDG_CACHE_HOME": "", "npm_config_cache": "npm", "UV_CACHE_DIR": "uv", "CARGO_HOME": "cargo",
             "UV_TOOL_DIR": "uv-tools", "UV_PYTHON_INSTALL_DIR": "uv-python"}  # uvx MCP servers (probed: OpenCode)

# Masked logins (policy "mask_logins": true; docs/sandbox.md 'Masked logins'): inside, the agent's login file holds
# srt's sentinels in place of its tokens and srt's proxy puts the real ones back for the hosts named here, over a
# verified TLS connection. Never a host where a token is refreshed (platform.claude.com, auth.openai.com): a refresh
# from inside carries a sentinel and is refused, so the owner's own login is never rotated away under a copy.
# Every value whose field name ends in token, key, secret or password, and OpenCode's access and refresh: the login
# and what else the file keeps (probed: Claude's holds MCP servers' api keys and a password too).
SECRET_FIELDS = r'"(?:[A-Za-z_]*(?:[Tt]oken|[Kk]ey|[Ss]ecret|[Pp]assword)|access|refresh)"\s*:\s*"([^"]+)"'
MASKS = {
    "claude": (("~/.claude/.credentials.json", SECRET_FIELDS, ("api.anthropic.com",)),),
    "opencode": (("~/.local/share/opencode/auth.json", SECRET_FIELDS,
                  ("opencode.ai", "*.opencode.ai", "api.openai.com", "chatgpt.com")),),
}
MASKS["opencode2"] = MASKS["opencode"]

# ---- what an agent can write (SRT-3 r1: an allowlist) ----
# Everything an unsandboxed process later runs or obeys must be read-only inside, and a list of known bad dirs keeps
# missing some (r1 B1-M2), so an agent writes only the paths below; everything else it can read is read-only.
# docs/sandbox.md 'What an agent can write' lists the same table. Placeholders: {wt} the worktree, {cache} this
# project's cache root, {tmp} this launch's TMPDIR, {gitdir} this worktree's own git dir, {common} the git common dir,
# {beads} the project's beads repo, {outbox} this terminal's outbox, {claude_project} Claude's folder for this worktree
# under ~/.claude/projects, {sessions} the session record folder of a start with a lane role
# (<state>/lane-control/sessions/<the worktree, encoded>; core/harnesses/__init__.py session_record).
WRITES = (
    # (path, for which agents (None: every agent), why)
    ("{wt}", None, "the work itself"),
    ("{cache}", None, "package and tool caches (XDG_CACHE_HOME, npm, uv, cargo): this project's agents only"),
    ("{tmp}", None, "TMPDIR, this terminal's alone (outside the cache root)"),
    ("{outbox}", None, "this terminal's outbox: its `orca orchestration send` (the relay sends it)"),
    ("{sessions}", None, "a session started with a lane role (a coordinator's): the record of its own session id, "
                         "which its persona hook or plugin writes and the idle signal reads (SRT-5)"),
    ("{common}/objects", None, "git: objects a commit or fetch adds (a linked worktree)"),
    ("{common}/refs", None, "git: branch and remote refs (a linked worktree)"),
    ("{common}/logs", None, "git: reflogs (a linked worktree)"),
    ("{gitdir}", None, "git: this worktree's own index, HEAD, FETCH_HEAD, ORIG_HEAD and reflog (its commondir, "
                       "gitdir and config.worktree stay read-only)"),
    ("{beads}/.beads/embeddeddolt", None, "bd: the issue database"),
    ("{beads}/.beads/backup", None, "bd: its backups"),
    ("{beads}/.beads/interactions.jsonl", None, "bd: its interaction log"),
    ("{beads}/.beads/last-touched", None, "bd: its last-touched marker"),
    ("{beads}/.beads/.local_version", None, "bd: the version that last wrote the database (after an upgrade)"),
    ("~/.claude/.credentials.json", ("claude",), "Claude rewrites its login here when the token refreshes (in "
                                                 "place): a refresh retires the old token, so a refresh it could not "
                                                 "save would log the owner out"),
    ("{claude_project}", ("claude",), "Claude's transcripts for this worktree (Orca's transcript view and --resume "
                                      "read them); its memory/ stays read-only"),
    ("{agent_data}/opencode", ("opencode", "opencode2"), "OpenCode's own database for this project's agents "
                                                         "(OPENCODE_DB): OpenCode outside obeys rows of its database "
                                                         "(probed: a config source), so a sandboxed one never writes "
                                                         "the owner's"),
    ("~/.local/share/opencode/log", ("opencode", "opencode2"), "OpenCode's logs"),
    ("~/.local/share/opencode/shell", ("opencode", "opencode2"), "the output of each command OpenCode ran (it does "
                                                                 "not start without it), never run"),
    ("~/.local/share/opencode/tool-output", ("opencode", "opencode2"), "tool output OpenCode keeps, never run"),
    ("~/.local/state/opencode", ("opencode", "opencode2"), "OpenCode's UI state, model choice and prompt history; "
                                                           "plugin-meta.json and service.json stay read-only"),
)
# OpenCode's real data folder is read only inside but for log, shell and tool-output (WRITES; lane-srt makes them):
# its database there is the owner's, and OpenCode outside obeys its rows (r2 M5, probed: two rows planted from
# inside, a well-known config source and a key for it, made OpenCode outside run that source's MCP command). Inside,
# OpenCode keeps its own database per project (OPENCODE_DB, OPENCODE_DB_FILE under DATA_ROOT), and never reads the
# owner's (OPENCODE_DB_SKIP).
OPENCODE_DATA_WRITE = ("log", "shell", "tool-output")
OPENCODE_DB_FILE = "opencode/opencode.db"
OPENCODE_DB_SKIP = tuple(f"~/.local/share/opencode/{n}{x}" for n in ("opencode.db", "opencode-stable.db")
                         for x in ("", "-wal", "-shm", "-journal"))
# OpenCode's inline config inside: no snapshots (they are git repos in its data dir that an OpenCode outside runs
# git in later; probed: it works without them, losing only its own undo of a session's edits).
OPENCODE_INLINE = {"snapshot": False}
OPENCODE_STATE_KEEP = ("kv.json", "model.json", "prompt-history.jsonl", "locks", "latest")
OPENCODE_STATE_DENY = ("plugin-meta.json", "service.json")

# Config in a worktree that an agent started there obeys, never committed in the projects here and so never reviewed:
# Claude's local settings (their hooks run), OpenCode's project config and plugins (SRT-2 r2 M2). A project's tracked
# .claude/settings.json and skills stay writable: they reach the owner through a reviewed PR.
WORKTREE_CONFIG = (".claude/settings.local.json", "opencode.json", "opencode.jsonc", ".opencode")
# An in-repo beads workspace's hooks and config (bd runs .beads/hooks, r1 B3): denied when the worktree has its own
# .beads folder at the launch. Not otherwise: srt would put its placeholder at .beads, where a lane's bd would find it
# before the main checkout's link.
BEADS_CONFIG = (".beads/hooks", ".beads/config.yaml", ".beads/metadata.json")
# What git obeys or runs in a git dir an agent may write: denied as literal entries (r1 B2).
GITDIR_DENY = ("commondir", "gitdir", "config.worktree")
# Started in the main checkout, an agent gets its .git read only (r2 M4): git status, log and diff work, a commit or a
# pull does not. A writable .git there cannot be held: a commondir an agent made in it would send the owner's git to a
# config it chose (r1 B2), and denying the name (srt's placeholder) breaks every git command (git reads a commondir
# that exists).

# Each agent reads its own config and data only (r1 M4: never another agent's logins).
AGENTS = {
    # Claude cannot log in without its credentials file (probed: denied, it says "Not logged in"): readable to
    # Claude's process and so to its Bash; its Read and Edit tools are denied it.
    "claude": {"needs": ("~/.claude/.credentials.json", "~/.claude/.device-keys.json"),
               "read": ("~/.claude", "~/.claude.json"),
               # other projects' transcripts, prompts (history.jsonl), file copies, plans, todos, shell state and
               # debug logs: never read (its own project folder is in WRITES; r2 m2). Skipped, ~/.claude/debug is
               # also not srt's own writable convenience folder (srt drops it when nothing re-opens a read deny over
               # it); this launch's debug log goes to its TMPDIR (CLAUDE_CODE_DEBUG_LOGS_DIR, SRT-5)
               "read_skip": ("~/.claude/projects", "~/.claude/history.jsonl", "~/.claude/file-history",
                             "~/.claude/plans", "~/.claude/todos", "~/.claude/session-env",
                             "~/.claude/shell-snapshots", "~/.claude/paste-cache", "~/.claude/debug")},
    # OpenCode keeps every provider's key or login in auth.json and refreshes an OAuth login there: readable to its
    # process and bash, its read and edit tools denied it (OPENCODE_CONFIG_CONTENT, probed). It reads Claude's skills
    # and instructions too (unless OPENCODE_DISABLE_CLAUDE_CODE*), never Claude's logins.
    "opencode": {"needs": ("~/.local/share/opencode/auth.json",),
                 "read": ("~/.config/opencode", "~/.local/share/opencode", "~/.local/state/opencode",
                          "~/.claude/skills", "~/.claude/CLAUDE.md"),
                 "read_skip": OPENCODE_DB_SKIP},
}
AGENTS["opencode2"] = AGENTS["opencode"]
# Orca's probes and help, per agent: run plainly, never sandboxed (they start nothing). `models` is OpenCode's alone
# (r1 m1: for Claude it is a prompt).
PASS_THROUGH = {"claude": (["--version"], ["-v"], ["--help"], ["-h"]),
                "opencode": (["--version"], ["-v"], ["--help"], ["-h"], ["models"])}
PASS_THROUGH["opencode2"] = PASS_THROUGH["opencode"]


def split_reads(reads: list, writes: list, skip=()) -> list:
    """The read carve-outs, with each folder in the home that holds a writable path read through its entries instead
    (minus the writable ones, and minus skip). srt 0.0.83 binds the denied home's read carve-outs back after its
    writable ones, read only, so a folder above a writable path would cover it (probed: ~/.claude over Claude's
    project folder and its credentials file). An entry made after the launch is not readable inside."""
    home = expand("~").rstrip("/")
    ws = [expand(w).rstrip("/") for w in writes]
    sk = {expand(s).rstrip("/") for s in skip}
    out = []

    def walk(r: str) -> None:
        if r in sk:
            return
        if not any(w.startswith(r + "/") for w in ws):
            out.append(r)
            return
        try:
            names = sorted(os.listdir(r))
        except OSError:
            return
        for n in names:
            c = f"{r}/{n}"
            if c not in ws:
                walk(c)

    kept = []
    for r in reads:
        e = expand(r).rstrip("/")
        if e.startswith(home + "/") and any(w.startswith(e + "/") for w in ws):
            out.clear()
            walk(e)
            kept += [("~" + x[len(home):]) if r.startswith("~") else x for x in out]  # spelled as the entry was
        else:
            kept.append(r)
    return list(dict.fromkeys(kept))


def claude_project_dir(wt: str) -> str:
    """Claude's folder for a worktree under ~/.claude/projects: the path with each character other than a letter or a
    digit made '-'."""
    return "~/.claude/projects/" + re.sub(r"[^A-Za-z0-9]", "-", str(wt))


def writable(agent: str, ctx: dict) -> list:
    """[(path, why)]: what this agent may write in this launch (WRITES, filled in; a row whose placeholder is unset is
    left out). A linked worktree gets git's objects, refs, logs and its own git dir; the main checkout none of its .git."""
    wt, common, gitdir = ctx["worktree"], ctx.get("common"), ctx.get("gitdir")
    linked = bool(common and gitdir and str(gitdir) != str(common))
    vals = {"wt": wt, "cache": ctx.get("cache") or cache_root(ctx.get("project")), "tmp": ctx.get("tmpdir"),
            "agent_data": data_root(ctx.get("project")),
            "outbox": ctx.get("outbox"), "sessions": ctx.get("sessions"), "beads": ctx.get("beads"),
            "claude_project": claude_project_dir(wt),
            "gitdir": gitdir if linked else None, "common": common}
    out = []
    for path, agents, why in WRITES:
        if agents and agent not in agents:
            continue
        if path.startswith("{common}/") and not linked:
            continue
        names = re.findall(r"\{(\w+)\}", path)
        if any(not vals.get(n) for n in names):
            continue
        out.append((path.format(**{n: vals[n] for n in names}), why))
    return out


def cache_root(project: "str | None") -> str:
    return f"{CACHE_ROOT}/{safe(project) if project else 'none'}"


def data_root(project: "str | None") -> str:
    return f"{DATA_ROOT}/{safe(project) if project else 'none'}"


def tmp_dir(project: "str | None", tag: str) -> str:
    return f"{TMP_ROOT}/{safe(project) if project else 'none'}/{safe(tag)}"


def opencode_db(project: "str | None") -> str:
    return f"{data_root(project)}/{OPENCODE_DB_FILE}"


DOMAIN_RE = re.compile(r"^(\*\.)?([a-z0-9-]+\.)*[a-z0-9-]+(:\d{1,5})?$")


class PolicyError(Exception):
    pass


# ---- where things live ----

def home() -> Path:
    return Path(os.environ.get("HOME") or str(Path.home()))


def config_dir() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or home() / ".config") / "lane-control"


def policy_path() -> Path:
    return config_dir() / "sandbox-policy.json"


def state_dir() -> Path:
    """Outside every sandbox's writes: srt settings per launch, the violation logs, the relay's own records."""
    return Path(os.environ.get("XDG_STATE_HOME") or home() / ".local" / "state") / "lane-control" / "srt"


def violations_dir(project: "str | None" = None) -> Path:
    d = state_dir() / "violations"
    return d / safe(project) if project else d


def outbox_root() -> Path:
    """One outbox per agent terminal, `<root>/<terminal handle>/`: the only part of it a sandbox can write."""
    return state_dir() / "outbox"


def safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", name or "none")[:120] or "none"


def expand(p: str) -> str:
    """A policy path as a real absolute path (~ is this process's HOME)."""
    if p == "~" or p.startswith("~/"):
        return str(home()) + p[1:]
    return os.path.abspath(p)


def tilde(p: str) -> str:
    """A real path spelled with ~ when it is under HOME (how the file and the messages show it)."""
    h = str(home())
    p = os.path.abspath(os.path.expanduser(p))
    return "~" + p[len(h):] if p == h or p.startswith(h + "/") else p


# What holds the sandbox's own files or what an unsandboxed process runs or obeys: no `sandbox allow` names one of
# these, something inside one or a folder above one, and no agent starts there (r1 M3, m2). The deny floor
# (ALWAYS_DENIED) and, for allow, every folder on PATH come on top. The agents' cache, TMPDIR and data roots are here
# too (r3 m2): each holds every project's or terminal's own folder, and an allow there would undo r2 m4.
PROTECTED = (CACHE_ROOT, TMP_ROOT, DATA_ROOT, "~/.config/lane-control", "~/.local/state/lane-control",
             "~/.local/share/lane-control", "~/.config/orca",
             "~/.orca", "~/.agents", "~/.local/bin", "~/.claude", "~/.claude.json", "~/.config/opencode",
             "~/.local/share/opencode", "~/.local/state/opencode", "~/.config/systemd", "~/.config/autostart",
             "~/.config/environment.d", "~/.config/fish", "~/.config/nix", "~/.config/home-manager", "~/.bashrc",
             "~/.bash_profile", "~/.profile", "~/.zshrc", "~/.zprofile", "~/.zshenv", "~/.xprofile",
             "~/.pam_environment", "~/.gitconfig", "~/.config/git", "/etc", "/usr", "/nix", "/boot", "/root")


def protected(with_path: bool = True) -> list:
    """The protected paths as real absolute paths: PROTECTED, the deny floor, lane-control's actual config and state
    folders, and with_path every folder on PATH."""
    items = [*PROTECTED, *ALWAYS_DENIED, str(config_dir()), str(state_dir().parent)]
    if with_path:
        items += [d for d in os.environ.get("PATH", "").split(":") if d.startswith("/")]
    out = []
    for i in items:
        e = expand(i).rstrip("/") or "/"
        out += [e, os.path.realpath(e)]
    return list(dict.fromkeys(out))


def hits_protected(path: str, with_path: bool = True) -> "str | None":
    """The protected path that path is, lies inside, or lies above (as real paths); None when it touches none."""
    e = expand(path).rstrip("/") or "/"
    for cand in dict.fromkeys([e, os.path.realpath(e)]):
        for p in protected(with_path):
            if cand == p or cand.startswith(p + "/") or p.startswith(cand.rstrip("/") + "/"):
                return p
    return None


# A write allow never reaches git's or bd's records (r2 M1): git obeys and runs a git dir's config, config.worktree,
# hooks, info, modules, worktrees and commondir, bd its .beads hooks and config, and something unsandboxed runs git in
# every checkout and worktree (Orca's status, the owner, lane-control). So no `sandbox allow --write` names a path in or
# above a git dir, a git work tree (a main checkout, another worktree) or a beads workspace, and `sandbox blocked`
# never offers one. The home itself is not taken as a work tree (a home kept in git: its .git is denied anyway). Every
# folder below is looked at, however deep (r3 m1: a depth limit let a checkout 7 folders down through), within the
# time and backstops a start's walk has (r6, core/gitrecords.py walk_limits: no folder skipped, node_modules included).
GUARD_BUDGET = G.WALK_FOLDERS  # folders looked at below a path; more, and it is refused: name a folder further down


def _repo_at(d: Path) -> bool:
    try:
        return (os.path.lexists(d / ".git") or os.path.lexists(d / ".beads")
                or ((d / "HEAD").is_file() and (d / "objects").is_dir() and (d / "refs").is_dir()))
    except OSError:
        return False


def git_guard(path: str) -> "str | None":
    """Why no write may be allowed at path: what git or bd record it is in or above; None when it touches none."""
    e = expand(path).rstrip("/") or "/"
    h = os.path.realpath(str(home()))
    for cand in dict.fromkeys([e, os.path.realpath(e)]):
        p = Path(cand)
        if ".git" in p.parts:
            return "it is in a git dir (git obeys and runs its config and hooks)"
        if ".beads" in p.parts:
            return "it is in a beads workspace (bd runs its hooks)"
        for a in (p, *p.parents):
            if str(a) in (h, "/") or a == Path(h).parent:
                break
            if _repo_at(a):
                return f"it is in the git checkout or git dir {tilde(str(a))}"
        if not os.path.isdir(cand) or os.path.islink(cand):
            continue
        todo, seen = [cand], 0
        deadline = time.monotonic() + G.WALK_SECONDS
        while todo:
            d = todo.pop()
            seen += 1
            if seen > GUARD_BUDGET:
                return f"it holds more than {GUARD_BUDGET} folders: name a folder further down"
            if time.monotonic() > deadline:
                return f"looking through it took more than {G.WALK_SECONDS:g} s: name a folder further down"
            if d != cand and _repo_at(Path(d)):
                return f"it holds the git checkout or git dir {tilde(d)}"
            try:
                with os.scandir(d) as it:
                    for x in it:
                        if x.name in (".git", ".beads"):
                            return f"it holds {tilde(x.path)}"
                        if x.is_dir(follow_symlinks=False):
                            todo.append(x.path)
            except OSError:
                continue
    return None


# The environment an agent gets (r1 m4): these names and prefixes, minus anything named like a secret, plus the
# agent's own login variables and Orca's hook variables (the hook script needs them, the launch and hook tokens too).
ENV_KEEP = {"PATH", "HOME", "USER", "LOGNAME", "SHELL", "TERM", "TERM_PROGRAM", "TERM_PROGRAM_VERSION", "COLORTERM",
            "LANG", "LANGUAGE", "TZ", "TZDIR", "EDITOR", "VISUAL", "PAGER", "LESS", "NO_COLOR", "FORCE_COLOR",
            "CLICOLOR", "COLUMNS", "LINES", "LOCALE_ARCHIVE", "LOCALE_ARCHIVE_2_27", "SSL_CERT_FILE", "SSL_CERT_DIR",
            "NIX_SSL_CERT_FILE", "NIX_PATH", "NIX_PROFILES", "XDG_CONFIG_DIRS", "XDG_DATA_DIRS", "XDG_CONFIG_HOME",
            "XDG_DATA_HOME", "XDG_STATE_HOME", "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME",
            "GIT_COMMITTER_EMAIL"}
ENV_PREFIXES = ("LC_", "LANE_", "CLAUDE_", "ANTHROPIC_", "OPENCODE_")
ORCA_ENV = {"ORCA_TERMINAL_HANDLE", "ORCA_PANE_KEY", "ORCA_AGENT_PANE", "ORCA_TAB_ID", "ORCA_WORKTREE_ID",
            "ORCA_AGENT_LAUNCH", "ORCA_AGENT_LAUNCH_TOKEN", "ORCA_STATUS_AGENT", "ORCA_HOOK_AGENT_PID",
            "ORCA_HOOK_ASYNC", "ORCA_INHERITED_TMUX", "ORCA_TUI_PLUGIN_ENTRY", "ORCA_OPENCODE_AGENT",
            "ORCA_OPENCODE_PLUGIN_API", "ORCA_OPENCODE_CONFIG_DIR", "ORCA_OPENCODE_SOURCE_CONFIG_DIR",
            "ORCA_CLAUDE_AGENT_VIEW_PLUGIN_DIR", "ORCA_CLAUDE_HOOK_PLUGIN_DIR", "ORCA_AGENT_HOOK_PORT",
            "ORCA_AGENT_HOOK_TOKEN", "ORCA_AGENT_HOOK_ENDPOINT", "ORCA_AGENT_HOOK_ENV", "ORCA_AGENT_HOOK_VERSION",
            "ORCA_AGENT_HOOK_TRANSPORT", "ORCA_AGENT_HOOK_OPENCODE_TUI"}
OWN_ENV = {"claude": {"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN"},
           "opencode": {"OPENCODE_API_KEY"}}
OWN_ENV["opencode2"] = OWN_ENV["opencode"]
SECRETISH = re.compile(r"TOKEN|SECRET|PASSW|CREDENTIAL|COOKIE|_KEY($|_)|^KEY|AUTH")


def agent_env(environ, agent: str) -> dict:
    """The environment passed into the sandbox: only names an agent needs (ENV_KEEP and the rest above)."""
    out = {}
    for k, v in environ.items():
        if k in OWN_ENV.get(agent, ()) or k in ORCA_ENV:
            out[k] = v
        elif agent != "claude" and re.fullmatch(r"[A-Z0-9_]+_API_KEY", k):
            out[k] = v  # OpenCode takes a provider's key from its variable
        elif (k in ENV_KEEP or k.startswith(ENV_PREFIXES)) and not SECRETISH.search(k):
            out[k] = v
    return out


def under(p: str, roots) -> bool:
    """p (a policy path) is one of roots or inside one."""
    e = expand(p).rstrip("/")
    for r in roots:
        x = expand(r).rstrip("/") or "/"
        if e == x or e.startswith(x + "/") or x == "/":
            return True
    return False


# ---- the file ----

def defaults() -> dict:
    return json.loads(TEMPLATE.read_text())


def load() -> dict:
    """The machine file; the repo's defaults when there is none yet (nothing is written)."""
    p = policy_path()
    if not p.exists():
        return defaults()
    try:
        d = json.loads(p.read_text())
    except (OSError, ValueError) as e:
        raise PolicyError(f"{tilde(str(p))} cannot be read ({e}): fix it or move it away (the defaults come back)")
    if not isinstance(d, dict):
        raise PolicyError(f"{tilde(str(p))} is not a JSON object")
    return d


def save(policy: dict) -> Path:
    p = policy_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".sandbox-policy.", dir=str(p.parent))
    with os.fdopen(fd, "w") as f:
        f.write(json.dumps(policy, indent=2) + "\n")
    os.chmod(tmp, 0o644)
    os.replace(tmp, p)
    return p


def render_file() -> "tuple[Path, bool]":
    """Write the machine file from the repo's defaults when it is missing. (path, written now)."""
    p = policy_path()
    if p.exists():
        return p, False
    return save(defaults()), True


def layer(policy: dict, project: "str | None") -> dict:
    """The layer a change goes to: the machine's, or the project's inside it."""
    if not project:
        return policy
    return policy.setdefault("projects", {}).setdefault(project, {})


def lists(d: dict, side: str) -> dict:
    s = d.get(side) if isinstance(d.get(side), dict) else {}
    return {k: [str(x) for x in s.get(k, []) if isinstance(x, str)] for k in KINDS}


CONTAINERENV = Path("/run/.containerenv")  # Podman makes it in every container; a user cannot make it on a host
# The box image's own mark (core/containers/Containerfile), root's and read-only: a Fedora toolbox, a distrobox or a
# Podman dev container has /run/.containerenv too, with your whole home mounted, but not this file (CTR-1 r1 m5)
BOXMARK = Path("/etc/lane-control-box")
ROOT_UID = 0  # tests: the uid that owns BOXMARK


def box_marked() -> bool:
    """BOXMARK is a plain file of root's that nobody else can write, not a link."""
    try:
        st = os.lstat(BOXMARK)
    except OSError:
        return False
    import stat as _stat
    return _stat.S_ISREG(st.st_mode) and st.st_uid == ROOT_UID and not st.st_mode & 0o022


def in_box() -> "str | None":
    """The box container this runs in (`lane-control box container up` names it in LANE_BOX_CONTAINER), only inside a
    real box: Podman's /run/.containerenv and the box image's own root-owned mark; else None."""
    name = os.environ.get("LANE_BOX_CONTAINER")
    return name if name and CONTAINERENV.exists() and box_marked() else None


BOX_MODE = "bypassPermissions"  # owner 2026-12-06: in a box the container is the sandbox, so its agents ask nothing


def box_mode(mode: "str | None", folder) -> "str | None":
    """The permission mode a session in this folder starts with: bypassPermissions in sandbox container inside a real
    box (docs/containers.md, 'Bypass in a box'), else mode as given; never bypass on a host, whatever the policy
    file says."""
    if not in_box():
        return mode
    try:
        st, _ = state(load(), project_of(folder))
    except PolicyError:
        return mode
    return BOX_MODE if st == "container" else mode


def state(policy: dict, project: "str | None") -> "tuple[str, str]":
    """('on'|'off'|'container', who): off when the machine or the project is off (owner's opt-out); container when
    `box container up` set it: inside that box the container is the sandbox and lane-srt is not stacked in it, and on
    the host a project set to its box starts no agent here (docs/containers.md: one sandbox, never two). A machine
    layer set to container counts only inside a box (on a host it reads on)."""
    proj = (policy.get("projects") or {}).get(project, {}) if project else {}
    proj = proj if isinstance(proj, dict) else {}
    for lay, scope in ((proj, f"project {project}"), (policy, "machine")):
        if lay.get("sandbox") == "container" and (in_box() or lay is proj):
            return "container", f"{scope}: agents in container {lay.get('container') or '?'}"
    if policy.get("sandbox") == "off":
        return "off", "machine"
    if project and (policy.get("projects") or {}).get(project, {}).get("sandbox") == "off":
        return "off", f"project {project}"
    return "on", ""


WALK_MAX = 3600  # `sandbox walk` takes up to an hour


def walk_seconds(policy: dict, project: "str | None") -> "float | None":
    """How long a start may look through its folder for a repo of its own (r6): the project's `walk_seconds`, else the
    machine's, else None (core/gitrecords.py WALK_SECONDS). A value that is no number in (0, WALK_MAX] is not taken."""
    proj = (policy.get("projects") or {}).get(project or "", {}) if project else {}
    for d in (proj if isinstance(proj, dict) else {}, policy):
        v = d.get("walk_seconds")
        if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 < v <= WALK_MAX:
            return float(v)
    return None


def set_walk(policy: dict, seconds: str, project: "str | None") -> str:
    """`sandbox walk <seconds>`: a layer's walk time (`default` drops it). Returns the line to print."""
    lay = layer(policy, project)
    where = f"project {project}" if project else "this machine"
    if seconds == "default":
        lay.pop("walk_seconds", None)
        return f"sandbox: walk time for {where} back to the default ({G.WALK_SECONDS:g} s)"
    try:
        v = float(seconds)
    except ValueError:
        v = 0
    if not 0 < v <= WALK_MAX:
        raise PolicyError(f"{seconds}: seconds, more than 0 and at most {WALK_MAX} (or `default`)")
    lay["walk_seconds"] = int(v) if v == int(v) else v
    lim = G.walk_limits(v)
    return (f"sandbox: a start in {where} looks through its folder for a repo of its own for up to {v:g} s "
            f"({lim['folders']} folders, {lim['entries']} names at most)")


def effective(policy: dict, project: "str | None") -> dict:
    """{'allow': {kind: [...]}, 'deny': {kind: [...]}}: the machine layer and the project layer, deny over allow."""
    allow, deny = lists(policy, "allow"), lists(policy, "deny")
    proj = (policy.get("projects") or {}).get(project or "", {}) if project else {}
    if isinstance(proj, dict):
        for side, into in (("allow", allow), ("deny", deny)):
            for k, v in lists(proj, side).items():
                into[k] = list(dict.fromkeys(into[k] + v))
    return {"allow": allow, "deny": deny}


# ---- one item: a domain, an IP (or range) or a dir ----

def classify(item: str) -> "tuple[str, str]":
    """('domains'|'ips'|'dir', normal form), or PolicyError with what is wrong."""
    s = item.strip()
    if not s:
        raise PolicyError("empty item")
    if s.startswith(("/", "~", ".")):
        return "dir", tilde(os.path.expanduser(s))
    host, port = s, ""
    if s.count(":") == 1 and not s.startswith("["):
        host, port = s.split(":")
    try:
        net = ipaddress.ip_network(host.strip("[]"), strict=False)
        if port and not port.isdigit():
            raise PolicyError(f"{s}: bad port")
        text = str(net.network_address) if net.num_addresses == 1 else str(net)
        return "ips", text + (f":{port}" if port else "")
    except ValueError:
        pass
    s = s.lower()
    if s.startswith(("http://", "https://")):
        s = s.split("://", 1)[1].split("/", 1)[0]
    if not DOMAIN_RE.match(s) or "." not in s.split(":")[0]:
        raise PolicyError(f"{item}: not a domain (example.com or *.example.com), an IP, a range or a dir (/path, ~/path)")
    return "domains", s


def private_address(value: str) -> bool:
    """An ips entry (an address or range, maybe with a port) inside the private ranges (core/srt.py RFC1918): an
    allow of one beats the default private-range deny, since srt checks deniedResolvedAddresses for names, not for an
    address given as it is (SRT-4's review). Such an allow is a person's (`sandbox allow`, typed in a terminal)."""
    if value.startswith("[") and "]" in value:  # [v6]:port
        host = value[1:value.index("]")]
    else:
        host = value.rsplit(":", 1)[0] if value.count(":") == 1 else value
    try:
        net = ipaddress.ip_network(host.strip("[]"), strict=False)
    except ValueError:
        return False
    mapped = net.network_address.ipv4_mapped if net.version == 6 else None
    if mapped is not None and net.prefixlen >= 96:  # r1 m6: ::ffff:10.0.0.5 is 10.0.0.5
        net = ipaddress.ip_network(f"{mapped}/{net.prefixlen - 96}", strict=False)
    for r in S.RFC1918:
        rng = ipaddress.ip_network(r)
        if rng.version == net.version and rng.overlaps(net):
            return True
    return False


def change(policy: dict, verb: str, item: str, project: "str | None" = None, write: bool = False) -> str:
    """allow or deny one item in a layer (the last word in a layer wins; deny still beats allow across layers).
    Returns the line to print."""
    kind, value = classify(item)
    lay = layer(policy, project)
    where = f"project {project}" if project else "this machine"
    if kind == "dir":
        if verb == "allow" and (under(value, ALWAYS_DENIED) or value in ("~", "/")):
            raise PolicyError(f"{value} is never allowed (browser profiles, keyrings, keys, tokens, your whole home)")
        hit = hits_protected(value) if verb == "allow" else None
        if hit:  # r1 M3: allowed, the sandbox could rewrite its own policy, a tool on PATH or an agent's config
            raise PolicyError(f"{value} is never allowed: it is, holds or lies inside {tilde(hit)}, which the sandbox "
                              "protects (its own files, the agents' config, folders on PATH)")
        why = git_guard(value) if verb == "allow" and write else None
        if why:  # r2 M1: git's and bd's records stay read only; a lane's own worktree is writable already
            raise PolicyError(f"{value} is never allowed for writing: {why}")
        if verb == "allow":
            kinds = ["read", "write"] if write else ["read"]
        else:  # deny: neither; deny --write: read only
            kinds = ["write"] if write else ["read", "write"]
    else:
        if write:
            raise PolicyError("--write is for dirs only")
        kinds = [kind]
    other = "deny" if verb == "allow" else "allow"
    removed = []
    for k in kinds:
        mine = lay.setdefault(verb, {}).setdefault(k, [])
        if value not in mine:
            mine.append(value)
        theirs = (lay.get(other) or {}).get(k, [])
        if value in theirs:
            theirs.remove(value)
            removed.append(k)
    what = {"domains": "domain", "ips": "IP", "dir": "dir"}[kind]
    how = "" if kind != "dir" else (" (read and write)" if kinds == ["read", "write"] else
                                    " (write)" if kinds == ["write"] else " (read)")
    line = f"sandbox: {verb} {what} {value}{how} for {where}"
    if verb == "deny" and kind == "domains" and not value.startswith("*."):
        line += f" (with its subdomains, *.{value})"
    if removed:
        line += f" (taken off its {other} list)"
    return line


# ---- the launch ----

def ip_entries(values) -> "tuple[list, list]":
    """deny.ips as (deniedDomains literals, deniedResolvedAddresses ranges); 'private' is the private ranges."""
    lits, ranges = [], []
    for v in values:
        if v == PRIVATE:
            ranges += list(S.RFC1918)
            continue
        host = v.rsplit(":", 1)[0] if v.count(":") == 1 else v
        try:
            net = ipaddress.ip_network(host, strict=False)
        except ValueError:
            continue
        ranges.append(str(net))
        if net.num_addresses == 1:
            lits.append(v)
    return list(dict.fromkeys(lits)), list(dict.fromkeys(ranges))


def render(policy: dict, agent: str, ctx: dict) -> dict:
    """srt settings, Claude's --settings (None for OpenCode), the agent's environment additions and the notes.

    ctx: project, worktree, common (the git common dir or None), beads (a beads repo or None), hook_port (Orca's
    status hook or None), outbox (or None), tmpdir, read_extra (Orca's plugin dirs, the agent's install), bwrap,
    own_git (a folder in no known checkout: its .git, read only)."""
    if agent not in AGENTS:
        raise PolicyError(f"unknown agent {agent} (claude, opencode, opencode2)")
    eff = effective(policy, ctx.get("project"))
    allow, deny = eff["allow"], eff["deny"]
    a = AGENTS[agent]
    always = [d for d in ALWAYS_DENIED if d not in a.get("needs", ())]
    deny_read = list(dict.fromkeys(["~", *always, *deny["read"]]))
    wt, common, gitdir, beads = ctx["worktree"], ctx.get("common"), ctx.get("gitdir"), ctx.get("beads")
    cache = ctx.get("cache") or cache_root(ctx.get("project"))
    # a write allow the policy file holds that `sandbox allow` refuses now (an older entry, a hand edit) is dropped
    dropped = [w for w in allow["write"] if hits_protected(w, with_path=False)]
    writes = [w for w, _ in writable(agent, {**ctx, "cache": cache})] + [w for w in allow["write"] if w not in dropped]
    lit = []  # literal denies: a path that is not there yet is denied too
    lit += [f"{wt}/{n}" for n in WORKTREE_CONFIG]
    own = os.path.join(expand(wt), ".beads")
    if os.path.isdir(own) and not os.path.islink(own):
        lit += [f"{wt}/{n}" for n in BEADS_CONFIG]
    main_git = []
    if common and gitdir and str(gitdir) != str(common):
        lit += [f"{gitdir}/{n}" for n in GITDIR_DENY]
        # r6: the submodules' git dirs (config, hooks, info and all), read only as the main checkout's: git outside
        # goes into a submodule and obeys them. lane-srt made the folder, so srt puts no placeholder there.
        if os.path.isdir(os.path.join(expand(gitdir), "modules")):
            lit.append(f"{gitdir}/modules")
    elif common:
        main_git = [common]  # r2 M4: the main checkout's .git, read only
    elif ctx.get("own_git"):
        main_git = [ctx["own_git"]]  # r4: a folder in no known checkout: its own .git, if any, read only
    lit += list(ctx.get("sub_gits") or [])  # r6: each named submodule's `.git` file: where its git dir is
    if agent == "claude":
        lit.append(f"{claude_project_dir(wt)}/memory")
    else:
        for root, keep, deny_names in (("~/.local/state/opencode", OPENCODE_STATE_KEEP, OPENCODE_STATE_DENY),):
            try:
                found = sorted(os.listdir(expand(root)))
            except OSError:
                found = []
            kept = lambda n: any(n == k or n.startswith(k + "-") for k in keep)  # noqa: E731 (opencode.db-wal)
            lit += [f"{root}/{n}" for n in dict.fromkeys([*deny_names, *(n for n in found if not kept(n))])]
    deny_write = list(dict.fromkeys([*deny["write"], *deny["read"], *main_git]))
    deny_write += [{"path": expand(x), "literal": True} for x in dict.fromkeys(lit)]
    gh = policy.get("gh_dir") if isinstance(policy.get("gh_dir"), str) else None
    gh_ok = bool(gh) and os.path.isdir(expand(gh))
    reads = [*writes, *COMMON_READ, *a["read"], *allow["read"], *ctx.get("read_extra", [])]
    reads += [x for x in (common, beads) if x]  # git and bd read all of them; they write only the rows above
    if gh_ok:
        reads.append(gh)
    # deny beats allow: nothing the owner or the defaults denied comes back through a carve-out
    reads = [r for r in dict.fromkeys(reads) if not under(r, [*always, *deny["read"]])]
    reads = split_reads(reads, writes, a.get("read_skip", ()))
    writes = [w for w in dict.fromkeys(writes) if not under(w, [*always, *deny["read"], *deny["write"]])]
    lits, ranges = ip_entries(deny["ips"])
    allowed = [*allow["domains"], *[i for i in allow["ips"]]]
    if ctx.get("hook_port"):
        allowed.append(f"127.0.0.1:{ctx['hook_port']}")
    # a denied domain takes its subdomains with it, or a wildcard allow would let them through (r1 m6)
    denied = list(dict.fromkeys([*(x for d in deny["domains"] for x in (d, *(() if d.startswith("*.") or
                                                                              d[:1].isdigit() else (f"*.{d}",)))),
                                 *lits]))
    allowed = [d for d in dict.fromkeys(allowed) if d not in denied]
    srt = S.settings(allow_write=writes, deny_write=deny_write, deny_read=deny_read,
                     allow_read=reads, allowed=allowed, denied=denied, deniedResolvedAddresses=ranges)
    mask_note = ""
    if policy.get("mask_logins") is True and agent in MASKS:
        files, inject = [], []
        for path, rx, hosts in MASKS[agent]:
            to = [h for h in hosts if h in allowed]  # srt injects only into allowed hosts; a denied one drops out
            if to:
                files.append({"path": expand(path), "mode": "mask", "extract": rx, "onExtractNoMatch": "deny",
                              "maskDuplicates": True, "injectHosts": to})
                inject += to
        if files:
            srt["credentials"] = {"files": files}
            # TLS is terminated for the inject hosts alone: every other allowed host stays a plain tunnel
            # srt takes host names only there: an IP or a port (Orca's hook, 127.0.0.1:<port>) makes it refuse the
            # whole config (probed); those are plain HTTP or not terminated hosts anyway
            plain = []
            for d in allowed:
                host = d.rsplit(":", 1)[0] if re.search(r":\d+$", d) else d
                if host not in inject and not host.replace(".", "").isdigit() and DOMAIN_RE.match(host):
                    plain.append(host)
            srt["network"]["tlsTerminate"] = {"excludeDomains": list(dict.fromkeys(plain))}
            mask_note = (f"logins masked: the agent sees sentinels; the real token goes to {', '.join(inject)} only (a "
                         "token that expires is not refreshed inside)")
    if ctx.get("bwrap"):
        srt["bwrapPath"] = ctx["bwrap"]
    env = {k: expand(cache) + (f"/{v}" if v else "") for k, v in CACHE_ENV.items()}
    env["TMPDIR"] = expand(ctx["tmpdir"])
    if beads:  # bd's own discovery reads the main checkout's .beads link, which is in the denied home: name it
        env["BEADS_DIR"] = expand(beads) + "/.beads"
    if gh_ok:
        env["GH_CONFIG_DIR"] = expand(gh)
        env["GH_NO_UPDATE_NOTIFIER"] = "1"  # its state file would be written into the gh dir, read only inside
    notes = [mask_note] if mask_note else []
    if dropped:
        notes.append(f"not writable, though the policy allows it (the sandbox's own files, an agent's config or every "
                     f"launch's cache, TMPDIR or data): {', '.join(dropped)}")
    claude = None
    if agent == "claude":
        env["DISABLE_AUTOUPDATER"] = "1"
        # its debug log in this launch's own TMPDIR, never ~/.claude/debug, where every session's is (SRT-5, from
        # SRT-4's review): Claude takes the variable as a file, else as a folder (<dir>/<session id>.txt)
        env["CLAUDE_CODE_DEBUG_LOGS_DIR"] = expand(ctx["tmpdir"]) + "/claude-debug.txt"
        deny_rules = ["Read(~/.claude/.credentials.json)", "Edit(~/.claude/.credentials.json)"]
        if denied:
            deny_rules.append("WebSearch")  # WebSearch runs on Anthropic's side: no sandbox filters it (e4)
            notes.append("WebSearch is off: you deny domains, and no sandbox can filter WebSearch")
        # a second layer for WebFetch, which srt's proxy already holds (e3a)
        deny_rules += [f"WebFetch(domain:{d.split(':')[0]})" for d in denied if not d[:1].isdigit()]
        claude = {"sandbox": {"enabled": False},  # under srt already; Claude's own sandbox cannot nest (e3c)
                  "permissions": {"deny": deny_rules}}
    mcp = ctx.get("mcp") or {"servers": {}, "env": [], "notes": []}
    notes += mcp.get("notes", [])
    claude_mcp = None
    if agent == "claude":  # SRT-5: only these load (--strict-mcp-config: no user, local, project, plugin or claude.ai
        # server; read from Claude Code 2.1.336's own code, docs/sandbox.md)
        claude_mcp = json.dumps({"mcpServers": mcp["servers"]}, separators=(",", ":"))
    oc = None
    if agent in ("opencode", "opencode2"):
        env["OPENCODE_DISABLE_AUTOUPDATE"] = "1"
        env["OPENCODE_DB"] = expand(opencode_db(ctx.get("project")))  # r2 M5: never the owner's database
        auth = expand("~/.local/share/opencode/auth.json")
        perm = {"read": {"*": "allow", auth: "deny"}, "edit": {"*": "allow", auth: "deny"}}
        hosts = [d.split(":")[0] for d in denied if not d[:1].isdigit()]
        if hosts:
            perm["webfetch"] = {"*": "allow", **{f"*://{h.lstrip('*.')}*": "deny" for h in hosts},
                                **{f"*://*.{h.lstrip('*.')}*": "deny" for h in hosts}}
            perm["websearch"] = "deny"  # it runs on a search service's side: no sandbox filters what it fetches
            notes.append("OpenCode's websearch is off: you deny domains")
        oc = {"permission": perm, **OPENCODE_INLINE}
        # SRT-5 r1 B1: the allowed servers are defined here (the inline config beats the global and project files),
        # and nothing else is: OpenCode reads lane-srt's own config folder in place of the owner's (no MCP server in
        # it), and a project file naming another server refused the start (launch_mcp). No switch-off entries: 2.2.1
        # drops `{"enabled": false}` and ignores `enabled` in a whole definition (probed by the review).
        if ctx.get("opencode_layout", 2) == 2:
            oc["mcp"] = {"servers": dict(mcp["servers"])}
        else:  # OpenCode 1's layout, where `enabled` is its own switch
            oc["mcp"] = {k: {**v, "enabled": True} for k, v in mcp["servers"].items()}
    if not gh_ok:
        notes.append(f"no dedicated gh dir at {gh}: gh and git push inside are not logged in "
                     "(docs/sandbox.md, 'The gh token')")
    for host in sorted({h for d in mcp["servers"].values() for h in mcp_hosts(d)}):
        if not any(host == a or (a.startswith("*.") and host.endswith(a[1:])) for a in allowed):
            notes.append(f"MCP server host {host} is not an allowed domain: lane-control sandbox allow {host}")
    return {"srt": srt, "claude": claude, "claude_mcp": claude_mcp, "opencode": oc, "env": env, "notes": notes,
            "mcp_env": mcp.get("env", []), "mcp_names": sorted(mcp["servers"])}


# ---- what srt refused: lane-control sandbox blocked ----

NET_RE = re.compile(r"deny network-outbound (\S+):(\d+) \((.*)\)")
FS_RE = re.compile(r"deny (\S+) (/.*)$")  # the path runs to the end of the line: it may hold spaces (r1 M3)


def read_violations(project: "str | None" = None) -> list:
    """Every violation line logged for a project (or all), oldest first: [{time, line, project, agent}]."""
    out = []
    base = violations_dir()
    dirs = [violations_dir(project)] if project else ([d for d in base.iterdir() if d.is_dir()] if base.is_dir() else [])
    for d in dirs:
        for f in sorted(d.glob("*.jsonl")):
            try:
                text = f.read_text(errors="replace")
            except OSError:
                continue
            for raw in text.splitlines():
                try:
                    v = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(v, dict) and isinstance(v.get("line"), str):
                    v.setdefault("project", d.name)
                    out.append(v)
    out.sort(key=lambda v: str(v.get("time", "")))
    return out


def blocked_lines(violations: list, policy: dict) -> list:
    """One ready line per blocked item: the allow command, or why it stays blocked."""
    seen, out = set(), []
    for v in violations:
        proj = v.get("project")
        flag = f" --project {shlex.quote(proj)}" if proj and proj != "none" else ""
        m = NET_RE.search(v["line"])
        if m:
            host, port, reason = m.group(1).strip("[]").lower(), m.group(2), m.group(3)
            try:
                ipaddress.ip_address(host)
                item = f"{host}:{port}" if port not in ("80", "443") else host
            except ValueError:
                item = host
            key = ("net", item, proj)
            if key in seen:
                continue
            seen.add(key)
            eff = effective(policy, proj if proj != "none" else None)
            if item in eff["deny"]["domains"] or "allow list" not in reason:
                out.append(f"# {item}: blocked by your deny list ({reason}); deny beats allow")
            else:
                out.append(f"lane-control sandbox allow {item}{flag}")
            continue
        m = FS_RE.search(v["line"])
        if m:
            # r1 M3: the exact item the agent touched, never a folder above it, shell-quoted (an agent picks the name)
            path = os.path.normpath(m.group(2))
            item = tilde(path)
            key = ("fs", item, proj)
            if key in seen:
                continue
            seen.add(key)
            shown = shlex.quote(item)
            if any(c in item for c in "\n\r\0") or "\x1b" in item:
                out.append(f"# a path with control characters: never printed (in {tilde(os.path.dirname(path))})")
            elif under(item, ALWAYS_DENIED) or item in ("~", "/"):
                out.append(f"# {shown}: never allowed")
            elif hits_protected(item):
                out.append(f"# {shown}: never allowed (the sandbox's own files, an agent's config or a folder on "
                           "PATH)")
            elif git_guard(item):  # r2 M1
                out.append(f"# {shown}: never allowed ({git_guard(item)})")
            else:
                out.append(f"lane-control sandbox allow {shown} --write{flag}")
    return out


# ---- Orca: each agent's custom command (the owner sets it; lane-control only reads it) ----

ORCA_AGENTS = {"claude": ("Claude", "claude"), "opencode2": ("OpenCode 2", "opencode2 --standalone"),
               "opencode": ("OpenCode", "opencode")}
DIFFER = "\0profiles differ"


def launcher() -> str:
    """lane-srt in the installed tree's stable path (never a checkout): what Orca's custom command names."""
    base = os.environ.get("XDG_DATA_HOME") or str(home() / ".local" / "share")
    return f"{base}/lane-control/current/core/scripts/lane-srt"


def custom_command(agent: str) -> str:
    return f"{launcher()} {ORCA_AGENTS[agent][1]}"


def orca_profiles(user_data: "str | None" = None) -> "list | None":
    """Orca's settings document of each profile (Settings), read only: each profile's database and its -wal are
    copied to a temp dir and the copy is read. user_data: that Orca's user data folder (the relay passes a terminal's
    own; default this environment's). None when it cannot be read or holds no profile."""
    import shutil
    import sqlite3
    ud = Path(user_data or os.environ.get("ORCA_USER_DATA_PATH") or
              Path(os.environ.get("XDG_CONFIG_HOME") or home() / ".config") / "orca")
    per = []
    for db in sorted((ud / "profiles").glob("*/profile-state.db")):
        found = {}
        with tempfile.TemporaryDirectory(prefix="lc-orca-settings-") as tmp:
            copy = Path(tmp) / "s.db"
            try:
                shutil.copyfile(db, copy)
                wal = Path(str(db) + "-wal")
                if wal.exists():
                    shutil.copyfile(wal, Path(str(copy) + "-wal"))
                con = sqlite3.connect(str(copy), timeout=5)
                try:
                    for (payload,) in con.execute(
                            "SELECT payload FROM profile_state_documents WHERE domain = 'settings'"):
                        d = json.loads(payload)
                        if isinstance(d, dict):
                            found.update(d)
                finally:
                    con.close()
            except (sqlite3.Error, ValueError, OSError):
                return None
        per.append(found)
    return per or None


def per_agent(per: "list | None", value) -> "dict | None":
    """{agent: what value(profile, agent) says}, over every profile: DIFFER where they disagree."""
    if per is None:
        return None
    out = {}
    for agent in ORCA_AGENTS:
        vals = {value(p, agent) for p in per}
        out[agent] = vals.pop() if len(vals) == 1 else DIFFER
    return out


def orca_overrides(user_data: "str | None" = None) -> "dict | None":
    """Orca's agentCmdOverrides (Settings -> Agents -> <agent> -> custom command), read only. None when it cannot be
    read; DIFFER for an agent whose profiles disagree."""
    per = orca_profiles(user_data)
    if per is None:
        return None
    rows = []
    for d in per:
        o = d.get("agentCmdOverrides")
        rows.append({k: v.strip() for k, v in o.items() if isinstance(v, str)} if isinstance(o, dict) else {})
    out = {}
    for agent in set().union(*rows):
        vals = {p.get(agent, "") for p in rows}
        out[agent] = vals.pop() if len(vals) == 1 else DIFFER
    return out


def surface_of(settings: dict, agent: str) -> str:
    """How Orca starts this agent in a new agent tab, an `agent launch` without --surface and a worker-start (which
    has no flag for it): `chat` or `terminal`, as Orca 1.4.286 decides it (its structured-native-chat-launch-route:
    nativeChatProviders[agent] when it is a boolean, else agentDefaultSurface == chat; r2 M7)."""
    per = settings.get("nativeChatProviders")
    own = per.get(agent) if isinstance(per, dict) else None
    if isinstance(own, bool):
        return "chat" if own else "terminal"
    return "chat" if settings.get("agentDefaultSurface") == "chat" else "terminal"


def orca_surfaces(user_data: "str | None" = None) -> "dict | None":
    """{agent: chat | terminal | DIFFER} for lane-srt's agents, from Orca's settings, read only (r2 M7). None when they
    cannot be read."""
    return per_agent(orca_profiles(user_data), surface_of)


def orca_steps(user_data: "str | None" = None) -> list:
    """Per agent: (agent, label, want, state): state set | not set | set to something else | cannot tell."""
    ov = orca_overrides(user_data)
    out = []
    for agent, (label, _) in ORCA_AGENTS.items():
        want = custom_command(agent)
        have = None if ov is None else ov.get(agent, "")
        state = ("cannot tell (Orca's settings could not be read)" if ov is None else
                 "cannot tell (Orca's profiles differ: set it in each)" if have == DIFFER else
                 "set" if have == want else "not set" if not have else "set to something else")
        out.append((agent, label, want, state))
    return out


# ---- the gh token inside (D8): the owner's one step, said by `sandbox check` ----

# gh takes a token from these before any config dir; none of them reaches the sandbox (agent_env), so the check runs
# without them (r1 m4: the owner's GH_TOKEN made it say `logged in` with an empty dedicated dir).
GH_ENV_DROP = ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN", "GH_HOST")

def token_in_dir(d: str) -> bool:
    """Whether the gh dir's own hosts.yml holds a token for github.com (an `oauth_token:` with a value under it), the
    only place gh inside can find one: no system credential store is reachable in the sandbox (no D-Bus, keyrings
    unreadable; r2 m5). Only that it is there is looked at, never the value. Read only, never through a link."""
    try:
        fd = os.open(os.path.join(d, "hosts.yml"), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return False
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > 256 * 1024:
            return False
        text = os.read(fd, st.st_size + 1).decode("utf-8", errors="replace")
    except OSError:
        return False
    finally:
        os.close(fd)
    top = None
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line[0].isspace():
            top = line.split(":", 1)[0].strip().strip("'\"")
            continue
        key, _, val = line.strip().partition(":")
        if top == "github.com" and key == "oauth_token" and val.strip().strip("'\""):
            return True
    return False


def gh_step(policy: "dict | None" = None, run=None) -> "tuple[str, str]":
    """(state, todo) for gh and git push inside: `logged in` when the policy's dedicated gh dir (D8) holds a token in
    its own hosts.yml (r2 m5: a token gh put in the system credential store never reaches the sandbox) and gh accepts
    it for github.com (`gh auth status`, its output never shown: it names the account and the token's scopes), else
    the owner's one step. Read only."""
    import shutil
    import subprocess
    try:
        policy = load() if policy is None else policy
    except PolicyError:
        policy = defaults()
    gh = policy.get("gh_dir") if isinstance(policy.get("gh_dir"), str) else None
    if not gh:
        return "off", ""
    d = expand(gh)
    step = (f"for gh and git push inside, log a fine-grained GitHub token (the selected repos; contents and pull "
            f"requests read and write; no admin, no workflows) into the dedicated gh dir, never ~/.config/gh: "
            f"DBUS_SESSION_BUS_ADDRESS=unix:path=/dev/null GH_CONFIG_DIR={tilde(d)} gh auth login --insecure-storage "
            f"--with-token < <token file> (the owner types it; the token goes into that dir, the only place gh inside "
            f"reads, and the bus pointed nowhere keeps gh off your system credential store, where your own gh may "
            f"keep its token; delete the token file after)")
    if not os.path.isdir(d):
        return f"not set up ({tilde(d)} is not there)", step
    exe = shutil.which("gh")
    if not exe:
        return "cannot tell (gh is not on PATH)", ""
    run = run or subprocess.run
    try:
        r = run([exe, "auth", "status", "--hostname", "github.com"], capture_output=True, text=True, timeout=30,
                stdin=subprocess.DEVNULL, env={**{k: v for k, v in os.environ.items() if k not in GH_ENV_DROP},
                                               "GH_CONFIG_DIR": d, "GH_NO_UPDATE_NOTIFIER": "1"},
                cwd=d)
    except (OSError, subprocess.TimeoutExpired):
        return "cannot tell (gh auth status did not answer)", ""
    if r.returncode == 0 and not token_in_dir(d):
        return (f"not logged in inside ({tilde(d)}: gh keeps its token in the system credential store, which the "
                f"sandbox cannot reach)"), step
    if r.returncode == 0:
        return f"logged in ({tilde(d)})", ""
    return f"not logged in ({tilde(d)})", step



# ---- MCP servers: an allowlist by name (SRT-5, lc-a0jb.13; docs/sandbox.md 'MCP servers and hooks') ----
# A sandboxed agent loads only the MCP servers allowed for its launch: the ones lane-control installs for its role (the
# extras of kind mcp, core/extras.py: stored where no sandbox writes) and the ones the owner allows by name
# (`lane-control sandbox mcp allow <name> [--project p]`), minus the ones denied by name (deny beats allow, the role's
# extras included). Every other server the owner has (user, local and project scope, a plugin's, claude.ai's
# connectors, OpenCode's global ones) stays off. A definition is taken only from what no sandbox writes: the extra's
# own entry, a --mcp-config given on the agent's command line (by whoever started it: Orca, the coordinator's launcher,
# the owner), the owner's ~/.claude.json (read only inside) or OpenCode's global config (read only inside).

MCP_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
MCP_LAYER = "mcp"
COORD_ROLES = ("coordinator", "machine-coordinator")
BIG_FILE = 64 * 1024 * 1024  # ~/.claude.json holds every project's state: it can be large


def read_small(path, limit: int = 1024 * 1024) -> "str | None":
    """A file's text, never through a link nor from a FIFO or a device, at most limit bytes; None otherwise."""
    try:
        fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > limit:
            return None
        chunks, left = [], st.st_size + 1
        while left > 0:
            b = os.read(fd, min(left, 1 << 20))
            if not b:
                break
            chunks.append(b)
            left -= len(b)
        return b"".join(chunks).decode("utf-8", errors="replace")
    except OSError:
        return None
    finally:
        os.close(fd)


def jsonc(text: str):
    """JSON with // and /* */ comments and trailing commas (OpenCode's opencode.jsonc); ValueError when not."""
    out, i, n, s = [], 0, len(text), None
    while i < n:
        c = text[i]
        if s:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if c == s:
                s = None
            i += 1
            continue
        if c == '"':
            s = c
        elif text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        out.append(c)
        i += 1
    return json.loads(re.sub(r",(\s*[}\]])", r"\1", "".join(out)))


def mcp_lists(policy: dict, project: "str | None") -> "tuple[list, list]":
    """(allowed, denied) MCP server names, the machine's layer and the project's; deny beats allow across them."""
    allow, deny = [], []
    proj = (policy.get("projects") or {}).get(project or "", {}) if project else {}
    for lay in (policy, proj if isinstance(proj, dict) else {}):
        m = lay.get(MCP_LAYER) if isinstance(lay.get(MCP_LAYER), dict) else {}
        allow += [x for x in m.get("allow", []) if isinstance(x, str) and MCP_NAME.fullmatch(x)]
        deny += [x for x in m.get("deny", []) if isinstance(x, str) and MCP_NAME.fullmatch(x)]
    deny = list(dict.fromkeys(deny))
    return [x for x in dict.fromkeys(allow) if x not in deny], deny


ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")


def mcp_env(policy: dict, project: "str | None") -> dict:
    """{server: [variable names]}: the variables the owner let an allowed server have from the launching environment
    (`sandbox mcp allow <name> --env NAME`), the machine's layer then the project's (SRT-5 r2 B1). Nothing else from
    the environment reaches an MCP server: a definition's ${NAME} or {env:NAME} alone passes nothing."""
    out = {}
    proj = (policy.get("projects") or {}).get(project or "", {}) if project else {}
    for lay in (policy, proj if isinstance(proj, dict) else {}):
        m = lay.get(MCP_LAYER) if isinstance(lay.get(MCP_LAYER), dict) else {}
        env = m.get("env") if isinstance(m.get("env"), dict) else {}
        for name, names in env.items():
            if MCP_NAME.fullmatch(str(name)) and isinstance(names, list):
                out.setdefault(name, [])
                out[name] += [x for x in names if isinstance(x, str) and ENV_NAME.fullmatch(x) and x not in out[name]]
    return out


def mcp_change(policy: dict, verb: str, name: str, project: "str | None" = None, env=()) -> str:
    """`sandbox mcp allow|deny|drop <name> [--env NAME ...]`: in one layer the last word wins (drop takes it off both
    lists). allow sets the variables the server gets from the launching environment to env (none when no --env);
    deny and drop take them away. Returns the line to print."""
    if not MCP_NAME.fullmatch(name or ""):
        raise PolicyError(f"{name!r}: an MCP server's name is letters, digits, '.', '-' and '_' (as the agent names it)")
    bad = [v for v in env if not ENV_NAME.fullmatch(v or "")]
    if bad:
        raise PolicyError(f"--env {bad[0]!r}: a variable's name is letters, digits and '_'")
    if env and verb != "allow":
        raise PolicyError("--env goes with `sandbox mcp allow` only")
    lay = layer(policy, project)
    m = lay.setdefault(MCP_LAYER, {})
    for side in ("allow", "deny"):
        cur = [x for x in m.get(side, []) if isinstance(x, str) and x != name]
        if side == verb:
            cur.append(name)
        m[side] = cur
    envs = m.get("env") if isinstance(m.get("env"), dict) else {}
    envs.pop(name, None)
    if verb == "allow" and env:
        envs[name] = list(dict.fromkeys(env))
    if envs:
        m["env"] = envs
    else:
        m.pop("env", None)
    where = f"project {project}" if project else "this machine"
    if verb == "drop":
        return f"sandbox: MCP server {name}: neither allowed nor denied by name for {where} (off unless a role's extra)"
    allowed, _ = mcp_lists(policy, project)
    line = f"sandbox: {verb} MCP server {name} for {where}"
    if verb == "allow":
        line += (f"; it gets {', '.join(dict.fromkeys(env))} from the launching environment" if env else
                 "; it gets no variable from the launching environment (--env NAME passes one)")
    if verb == "allow" and name not in allowed:
        line += " (still off: the machine's layer denies it, and deny beats allow)"
    return line


def claude_owner_servers(folders=()) -> dict:
    """{name: definition}: the owner's own Claude MCP servers, from ~/.claude.json (read only inside every sandbox):
    user scope (`mcpServers`) and local scope for each folder (`projects[<folder>].mcpServers`), the later winning."""
    text = read_small(home() / ".claude.json", BIG_FILE)
    try:
        d = json.loads(text) if text else {}
    except ValueError:
        d = {}
    d = d if isinstance(d, dict) else {}
    out = {}
    for src in [d.get("mcpServers"), *(((d.get("projects") or {}).get(str(f)) or {}).get("mcpServers")
                                       for f in folders if f and isinstance(d.get("projects"), dict))]:
        if isinstance(src, dict):
            out.update({k: v for k, v in src.items() if isinstance(v, dict) and MCP_NAME.fullmatch(k)})
    return out


def opencode_servers(cfg) -> dict:
    """{name: definition} of one OpenCode config: OpenCode 2's mcp.servers.<name>, and OpenCode 1's mcp.<name>. Only
    names the policy can allow (MCP_NAME): the definitions an allow takes. opencode_server_names has every name."""
    m = cfg.get("mcp") if isinstance(cfg, dict) else None
    if not isinstance(m, dict):
        return {}
    out = {}
    if isinstance(m.get("servers"), dict) and m["servers"].get("type") not in ("local", "remote"):
        out.update({k: v for k, v in m["servers"].items() if isinstance(v, dict)})
    out.update({k: v for k, v in m.items() if isinstance(v, dict) and isinstance(v.get("type"), str)})
    return {k: v for k, v in out.items() if MCP_NAME.fullmatch(k)}


def opencode_server_names(cfg) -> list:
    """Every MCP server one OpenCode config defines, whatever its name is spelled like (r1 M1: a name the policy could
    never allow still starts): mcp.servers.<name>, and each other mcp.<name> holding an object (OpenCode 2.2.1 takes
    those as OpenCode 1's layout). Left out: one marked `"disabled": true` (2.2.1 does not start it, probed by the
    review), an enabled-only entry (2.2.1 omits it), and `timeout` when it is no server."""
    m = cfg.get("mcp") if isinstance(cfg, dict) else None
    if not isinstance(m, dict):
        return []
    # r2 m2: an mcp.servers holding a `type` is a server named servers to 2.2.1 (`P==="servers"&&!lD(y)`)
    nested = isinstance(m.get("servers"), dict) and m["servers"].get("type") not in ("local", "remote")
    found = dict(m["servers"]) if nested else {}
    for k, v in m.items():
        if (k == "servers" and nested) or not isinstance(v, dict):
            continue
        if k == "timeout" and v.get("type") not in ("local", "remote"):
            continue
        found[k] = v
    return sorted(k for k, v in found.items() if isinstance(v, dict) and v.get("disabled") is not True
                  and not ("type" not in v and isinstance(v.get("enabled"), bool) and len(v) == 1))


OPENCODE_CONFIG_NAMES = ("opencode.json", "opencode.jsonc", "config.json")  # config.json: OpenCode 1's alone
OPENCODE_FILES = ("opencode.json", "opencode.jsonc")  # what OpenCode 2.2.1 reads in a config folder, in that order
OPENCODE_SYSTEM = "/etc/opencode"  # 2.2.1's managed folder on Linux: read after the inline config, so it beats it
CONFIG_LIMIT = 4 * 1024 * 1024


def read_config(path) -> "tuple[dict | None, str | None]":
    """(config, None) for a config file OpenCode reads; (None, None) when there is none; (None, why) when lane-srt
    cannot read or parse it (r1 M1: then it cannot tell which servers it starts, and the start is refused). Read
    through a link, as OpenCode reads it (a home-manager or stow link is the usual form of the owner's file), never
    from a FIFO or a device, at most CONFIG_LIMIT; a byte order mark and JSONC's comments and trailing commas taken."""
    cfg, _text, why = read_config_text(path)
    return cfg, why


def read_config_text(path) -> "tuple[dict | None, str | None, str | None]":
    """read_config's (config, text, why), with the file's text (None when there is no file or no text)."""
    shown = tilde(str(path))
    try:
        fd = os.open(str(path), os.O_RDONLY | os.O_NONBLOCK)
    except (FileNotFoundError, NotADirectoryError):
        return None, None, None
    except OSError as e:
        return None, None, f"{shown} cannot be read ({e.strerror})"
    try:
        st = os.fstat(fd)
        if stat.S_ISDIR(st.st_mode):
            return None, None, f"{shown} is a folder, not a file"
        if not stat.S_ISREG(st.st_mode):
            return None, None, f"{shown} is not a plain file"
        if st.st_size > CONFIG_LIMIT:
            return None, None, f"{shown} is over {CONFIG_LIMIT >> 20} MiB"
        chunks, left = [], st.st_size + 1
        while left > 0:
            b = os.read(fd, min(left, 1 << 20))
            if not b:
                break
            chunks.append(b)
            left -= len(b)
    except OSError as e:
        return None, None, f"{shown} cannot be read ({e.strerror})"
    finally:
        os.close(fd)
    try:
        text = b"".join(chunks).decode("utf-8")
        text = text[1:] if text.startswith("\ufeff") else text
    except UnicodeDecodeError:
        return None, None, f"{shown} is not JSON lane-srt can read"
    try:
        cfg = jsonc(text)
    except (ValueError, RecursionError):
        why = f"{shown} is not JSON lane-srt can read"
        if re.search(r"\{(env|file):", text):
            why += " (a {env:...} or {file:...} outside a string: put it in quotes)"
        return None, text, why
    return (cfg if isinstance(cfg, dict) else None), text, None


LOAD_TOKEN = re.compile(r"\{(?:env|file):")


def load_token_problem(text: str) -> "str | None":
    """Why OpenCode may read this text otherwise than lane-srt does, or None (SRT-5 r2 m2). OpenCode 2.2.1 puts each
    {env:NAME} and {file:path} into the file's text before it parses it (ConfigVariable.substitute: a file's content
    goes in JSON-escaped, so it stays in its string): one in a key (`"mc{env:X}p"`, `"{file:k}"`) makes a key lane-srt
    never saw, and one in a comment can end the comment (`/* {file:x} */`, x holding `*/`). One outside a string makes
    the text no JSON, which read_config refuses already. A string's other {env:} and {file:} are values, read as such."""
    i, n, stack, key_next = 0, len(text), [], False
    while i < n:
        c = text[i]
        if c == '"':
            j = i + 1
            while j < n and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            is_key = bool(stack) and stack[-1] == "{" and key_next
            key_next = False
            if is_key and LOAD_TOKEN.search(text[i:j]):
                return "builds a key when OpenCode loads it ({env:...} or {file:...} in a key)"
            i = j + 1
            continue
        if text.startswith("//", i) or text.startswith("/*", i):
            j = text.find("\n" if text[i + 1] == "/" else "*/", i + 2)
            j = n if j < 0 else j
            if LOAD_TOKEN.search(text[i:j]):
                return "has {env:...} or {file:...} in a comment, which OpenCode fills in before it parses"
            i = j
            continue
        if c in "{[":
            stack.append(c)
            key_next = c == "{"
        elif c in "}]":
            stack = stack[:-1]
        elif c == ",":
            key_next = bool(stack) and stack[-1] == "{"
        i += 1
    return None


def project_mcp_problem(cfg: dict, text: str) -> "str | None":
    """Why lane-srt refuses a start where OpenCode would read this project file, or None (SRT-5 r2 B1, m2). An MCP server
    comes only from what no sandbox writes (the owner's own config, lane-control's policy and extras); a project's file
    is what an agent writes (in place in a subfolder, or committed into every worktree made from its branch), and
    OpenCode reads it as it is, merged under the inline config: one that names any MCP server, in any shape (OpenCode
    2's mcp.servers, 1's mcp.<name>, an `mcp.servers` holding a `type`, which 2.2.1 takes as a server named servers),
    or that OpenCode may read otherwise than lane-srt, refuses. `mcp` holding only `timeout` (no server) is taken."""
    why = load_token_problem(text or "")
    if why:
        return why
    m = cfg.get("mcp", None) if isinstance(cfg, dict) else None
    if m is None or m == {}:
        return None
    if isinstance(m, dict) and set(m) == {"timeout"} and (
            isinstance(m["timeout"], (int, float)) and not isinstance(m["timeout"], bool)
            or isinstance(m["timeout"], dict) and "type" not in m["timeout"]
            and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in m["timeout"].values())):
        return None
    names = opencode_server_names(cfg) or ["(one lane-srt cannot name)"]
    return f"defines MCP server{'s' if len(names) > 1 else ''} {', '.join(names)}"


def opencode_project_files(start) -> list:
    """The project config files OpenCode 2.2.1 reads for a start in this folder: in the folder and every folder above
    it, to /, its opencode.json(c) and .opencode/opencode.json(c) (read from its own code: `up` with no stop)."""
    out, d = [], Path(os.path.abspath(start))
    while True:
        out += [d / "opencode.json", d / "opencode.jsonc", d / ".opencode" / "opencode.json",
                d / ".opencode" / "opencode.jsonc"]
        if d.parent == d:
            return out
        d = d.parent


def opencode_source(env: dict) -> Path:
    """The config folder an OpenCode started with this environment reads as its global one: OPENCODE_CONFIG_DIR (Orca
    names its overlay there), else $XDG_CONFIG_HOME/opencode."""
    given = env.get("OPENCODE_CONFIG_DIR")
    if given and os.path.isabs(given):
        return Path(given)
    return Path(env.get("XDG_CONFIG_HOME") or home() / ".config") / "opencode"


def opencode_configs(env: dict, start, layout: int = 2, roots=None) -> dict:
    """What an OpenCode started here reads, for lane-srt (r1 B1): {source, global: [(name, config)], explicit: config or
    None, owner: {name: definition} (the owner's own: the global files and OPENCODE_CONFIG, which define what an allow
    takes), read: [(file, [server names], {name: definition})] (the files of the owner's or the system's OpenCode
    reads as they are: the managed /etc/opencode's, and in OpenCode 1 the global ones), project: [(file, why)] (a
    project file that names an MCP server: SRT-5 r2 B1, never a definition), problems: [...] (a file lane-srt cannot
    read or parse), refuse: [...] (an OPENCODE_CONFIG lane-srt does not read: r2 m1)}. In OpenCode 2 lane-srt gives
    OpenCode its own config folder in place of the global one (made from it, less every MCP server), so the owner's
    servers are never in what it reads. roots: sandbox_writes(), where an OPENCODE_CONFIG is never read from."""
    source = opencode_source(env)
    out = {"source": str(source), "global": [], "explicit": None, "owner": {}, "read": [], "project": [],
           "problems": [], "refuse": []}
    names = OPENCODE_CONFIG_NAMES if layout == 1 else OPENCODE_FILES
    for n in names:
        cfg, why = read_config(source / n)
        if why:
            out["problems"].append(why)
        elif cfg is not None:
            out["global"].append((n, cfg))
            out["owner"].update(opencode_servers(cfg))
    explicit = env.get("OPENCODE_CONFIG")
    xf = None
    if explicit:  # r2 m1: read as the owner's only from where no sandbox writes, as Claude's --mcp-config
        bad = given_file_problem(explicit, roots) if roots is not None else None
        if bad:
            out["refuse"].append(f"OPENCODE_CONFIG={explicit[:120]}: {bad}. Never read: what an agent wrote never "
                                 "becomes its launcher's settings or MCP servers")
        else:
            xf = Path(explicit) if os.path.isabs(explicit) else Path(os.path.abspath(start)) / explicit
            cfg, why = read_config(xf)
            if why:
                out["problems"].append(why)
            elif cfg is not None:
                out["explicit"] = cfg
                out["owner"].update(opencode_servers(cfg))
    project = opencode_project_files(start)
    files = [*project, *(Path(OPENCODE_SYSTEM) / n for n in OPENCODE_FILES)]
    if layout == 1:  # OpenCode 1 reads its global folder whatever OPENCODE_CONFIG_DIR says: nothing to put in its place
        files = [*(source / n for n in names), *([xf] if xf else []), *files]
    project = set(project)
    for f in dict.fromkeys(files):
        cfg, text, why = read_config_text(f)
        if why:
            if why not in out["problems"]:
                out["problems"].append(why)
            continue
        if cfg is None and text is None:
            continue
        if f in project:  # r2 B1: never a definition; naming a server at all refuses
            bad = project_mcp_problem(cfg or {}, text or "")
            if bad:
                out["project"].append((str(f), bad))
            continue
        if cfg is not None and opencode_server_names(cfg):
            out["read"].append((str(f), opencode_server_names(cfg), opencode_servers(cfg)))
    return out


def opencode_config_files(env: dict, folders=()) -> list:
    """The owner's OpenCode config files `sandbox mcp allow` looks in for a definition: the global ones (its config
    folder, OPENCODE_CONFIG_DIR and Orca's, OPENCODE_CONFIG) and each folder's project files."""
    base = Path(env.get("XDG_CONFIG_HOME") or home() / ".config") / "opencode"
    dirs = [base, *[Path(env[k]) for k in ("OPENCODE_CONFIG_DIR", "ORCA_OPENCODE_CONFIG_DIR") if env.get(k)]]
    out = [d / n for d in dirs for n in OPENCODE_CONFIG_NAMES]
    if env.get("OPENCODE_CONFIG"):
        out.append(Path(env["OPENCODE_CONFIG"]))
    for f in folders:
        if f:
            out += [Path(f) / n for n in ("opencode.json", "opencode.jsonc")]
            out += [Path(f) / ".opencode" / n for n in ("opencode.json", "opencode.jsonc")]
    return list(dict.fromkeys(out))


def without_mcp(cfg: dict) -> dict:
    """An OpenCode config less its MCP servers: what lane-srt's own config folder holds of the owner's (r1 B1). The
    timeouts (mcp.timeout, when it is no server) stay."""
    out = {k: v for k, v in cfg.items() if k != "mcp"}
    m = cfg.get("mcp")
    if isinstance(m, dict) and "timeout" in m and not (isinstance(m["timeout"], dict)
                                                       and m["timeout"].get("type") in ("local", "remote")):
        out["mcp"] = {"timeout": m["timeout"]}
    return out


def given_mcp(values: list) -> "tuple[dict, list]":
    """({name: definition}, problems) of the --mcp-config values given on Claude's command line, read outside (a
    JSON text, or a file)."""
    out, bad = {}, []
    for v in values:
        text = v if v.lstrip().startswith("{") else read_small(v)
        try:
            d = json.loads(text) if text is not None else None
        except ValueError:
            d = None
        if not isinstance(d, dict) or not isinstance(d.get("mcpServers", {}), dict):
            bad.append(f"--mcp-config {tilde(v) if not v.lstrip().startswith('{') else '<json>'} cannot be read")
            continue
        out.update({k: s for k, s in (d.get("mcpServers") or {}).items() if isinstance(s, dict)
                    and MCP_NAME.fullmatch(k)})
    return out, bad


def sandbox_writes(extra=()) -> list:
    """Real paths some sandbox here may write (r1 B2): every agent's cache, TMPDIR and data roots, the outboxes, the
    session records, Claude's transcripts, OpenCode's writable data and state, every known checkout and its linked
    worktrees (their .git included), and extra (this launch's worktree, beads repo, the policy's write allows). A file
    lane-srt reads outside as a launcher's (--settings, --mcp-config) never comes from one of them."""
    v = os.environ.get("XDG_STATE_HOME")
    sessions = (Path(v) if v and os.path.isabs(v) else home() / ".local" / "state") / "lane-control" / "sessions"
    roots = [expand(x) for x in (CACHE_ROOT, TMP_ROOT, DATA_ROOT, "~/.claude/projects", "~/.local/share/opencode",
                                 "~/.local/state/opencode")]
    roots += [str(outbox_root()), str(sessions)]
    for main, _ in G.known_checkouts(config_dir()):
        roots.append(str(main))
        roots += [str(w[0]) for w in G.linked_worktrees(Path(main) / ".git")]
    roots += [expand(x) for x in extra if x]
    return list(dict.fromkeys(os.path.realpath(r) for r in roots))


def given_file_problem(value: str, roots: list) -> "str | None":
    """Why a file named on an agent's command line (--settings, --mcp-config) is not read outside, or None: a relative
    path (it would be read from the start folder, which the agent writes) or one in a path some sandbox writes."""
    if not os.path.isabs(value):
        return "not a full path (read from the start folder, which the agent writes)"
    real = os.path.realpath(value)
    hit = next((r for r in roots if real == r or real.startswith(r.rstrip("/") + "/")), None)
    return f"in {tilde(hit)}, which a sandbox writes" if hit else None


ENV_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-[^}]*)?\}|\{env:([A-Za-z_][A-Za-z0-9_]*)\}")


def env_refs(definition) -> list:
    """The environment variable names a server definition refers to (${NAME}, ${NAME:-x}, OpenCode's {env:NAME})."""
    return list(dict.fromkeys(a or b for a, b in ENV_REF.findall(json.dumps(definition))))


def extras_scopes(role: str, wt: Path) -> "list | None":
    """The extras scopes this launch's agent gets (core/extras.py): a coordinator's launch its role's; another (a lane
    or a reviewer, which Orca starts with no role) the scopes `lane-control lane prepare` recorded for its worktree,
    outside every sandbox (<state>/lane-control/extras/<folder>.json); None when none is recorded."""
    import extras as E
    if role in COORD_ROLES:
        return ["coordinator"]
    if role == "reviewer":
        return ["reviewer"]
    text = read_small(E.record_file(Path(wt)))
    try:
        rec = json.loads(text) if text else None
    except ValueError:
        rec = None
    if not isinstance(rec, dict) or rec.get("folder") != str(Path(wt).resolve()):
        return None
    sc = [s for s in rec.get("scopes") or [] if s in E.SCOPES]
    return sc or None


def launch_mcp(policy: dict, agent: str, project: "str | None", store: "Path | None", role: str, wt: Path,
               folders=(), given: "dict | None" = None, environ=None, start=None, layout: int = 2,
               roots=None) -> dict:
    """The MCP servers this launch gets: {servers: {name: definition in the agent's own form}, env: [the variables
    passed in for them], notes: [...], refuse: [why the start is refused], opencode: what opencode_configs found
    (OpenCode only)}. Allowed: the role's extras (not denied) and the names the policy allows; the definition only from
    what no sandbox writes (SRT-5 r2 B1): the extra, a --mcp-config or inline config its launcher gave, the owner's
    own config (Claude's ~/.claude.json; OpenCode's global config and an OPENCODE_CONFIG outside every root a sandbox
    writes), never a project's file (Claude's .mcp.json is not read: --strict-mcp-config). The variables: an extra's
    own, and the ones the policy names for a server (`sandbox mcp allow <name> --env NAME`); a definition's ${NAME}
    alone passes nothing. OpenCode (r1 B1, M1, r2 B1): a project file that names any MCP server refuses the start (it
    reads it as it is), /etc/opencode's may name only allowed servers, and one lane-srt cannot read refuses too."""
    import extras as E
    environ = os.environ if environ is None else environ
    allow, deny = mcp_lists(policy, project)
    oc = agent in ("opencode", "opencode2")
    servers, env, notes, refuse = {}, [], [], []
    scopes = extras_scopes(role, wt)
    try:
        entries = E.effective(store) if scopes else []
    except (OSError, ValueError, KeyError, TypeError):
        entries, notes = [], notes + ["the extras could not be read: no extra MCP server for this agent"]
    for e in entries:
        if e.get("kind") != "mcp" or not any(s in E.roles(e) for s in scopes):
            continue
        name = e.get("name")
        if name in deny:
            notes.append(f"MCP server {name} (an extra) is off: the policy denies it")
            continue
        why = E.mcp_problem(e)
        if why:
            notes.append(f"MCP server {name} (an extra) is off: {why}")
            continue
        servers[name] = E.opencode_mcp(e) if oc else E.claude_mcp(e)
        env += list(e.get("env") or [])
    found = None
    if oc:
        found = opencode_configs(environ, start or wt, layout, roots)
        refuse += found["refuse"]
        refuse += [f"{p}: lane-srt cannot tell which MCP servers OpenCode would start from it; the owner repairs it"
                   for p in found["problems"]]
        refuse += [f"{tilde(f)} {why}: OpenCode reads a project's file as it is, and an agent writes those (committed "
                   "or in a subfolder), so an MCP server comes only from your own config and the policy; the owner "
                   "takes it out of that file (a server of yours goes in ~/.config/opencode/opencode.json, then "
                   "`lane-control sandbox mcp allow <name>`, in a terminal)" for f, why in found["project"]]
        owner = dict(found["owner"])
    else:
        owner = claude_owner_servers(folders)
    named = mcp_env(policy, project)
    for name in allow:
        if name in servers:
            continue
        d = (given or {}).get(name) or owner.get(name)
        if not d:
            notes.append(f"MCP server {name} is allowed but defined nowhere lane-srt reads for {agent} (your own "
                         "config; never a project's file)")
            continue
        servers[name] = d
        refs = [n for n in env_refs(d) if n not in named.get(name, [])]
        if refs:
            notes.append(f"MCP server {name} names {', '.join(refs)}: not passed in (the policy names no such variable "
                         f"for it: `lane-control sandbox mcp allow {name} --env <NAME>`, in a terminal)")
    for name in servers:
        env += named.get(name, [])
    if found:
        ok = set(servers) | set(allow)
        flag = f" --project {project}" if project else ""
        for f, names, _defs in found["read"]:
            bad = [n for n in names if n not in ok]
            if bad:
                refuse.append(f"{tilde(f)} defines MCP server{'s' if len(bad) > 1 else ''} {', '.join(bad)}, which "
                              f"OpenCode would start and the policy does not allow: the owner allows one by name "
                              f"(`lane-control sandbox mcp allow <name>{flag}`, in a terminal) or takes it out of "
                              "that file")
    return {"servers": servers, "env": list(dict.fromkeys(env)), "notes": notes, "refuse": refuse,
            "opencode": found}


def mcp_hosts(definition: dict) -> list:
    """The host a remote server's URL names (http, sse): it must be an allowed domain for the server to answer."""
    url = definition.get("url") if isinstance(definition, dict) else None
    if not isinstance(url, str) or "://" not in url:
        return []
    host = url.split("://", 1)[1].split("/", 1)[0].rsplit("@", 1)[-1]
    host = host.rsplit(":", 1)[0] if re.search(r":\d+$", host) else host
    return [host.strip("[]").lower()] if host else []


# ---- the coordinators' start through lane-srt (SRT-5, lc-a0jb.18) ----

def lane_srt_path() -> str:
    """The lane-srt a coordinator's start names: the installed tree's stable one when it is there, else this tree's."""
    stable = launcher()
    return stable if os.path.isfile(stable) else str(ROOT / "core" / "scripts" / "lane-srt")


def srt_package() -> "tuple[str | None, str]":
    """The pinned srt package dir, or (None, the step)."""
    given = os.environ.get("LANE_SRT_PKG")
    pkg = Path(given) if given else S.pinned_prefix() / "node_modules" / "@anthropic-ai" / "sandbox-runtime"
    try:
        v = json.loads((pkg / "package.json").read_text()).get("version")
    except (OSError, ValueError):
        return None, (f"srt {S.VERSION} is not installed in {tilde(str(S.pinned_prefix()))}: run "
                      "`lane-control machine setup` (it installs the pinned srt)")
    if v != S.VERSION:
        return None, f"{tilde(str(pkg))} is srt {v}, the pin is {S.VERSION}: run `lane-control machine setup`"
    return str(pkg), ""


def ready() -> str:
    """'' when lane-srt can start an agent here (the policy reads, the pinned srt is there, bwrap, socat, rg and node
    are on PATH); else the step."""
    try:
        load()
    except PolicyError as e:
        return str(e)
    pkg, step = srt_package()
    if not pkg:
        return step
    missing = [t for t in (*S.tools(), "node") if not S.which(t)]
    return f"{', '.join(missing)} not on PATH; the owner's step: {S.install_line(missing)}" if missing else ""


def project_of(folder) -> "str | None":
    """The project a start in this folder is, as lane-srt takes it (the settings store and the main checkout's own
    worktree entries); None for a folder that is no known checkout."""
    found = G.locate(Path(folder), G.known_checkouts(config_dir()))
    return found["project"] if found and not found.get("untrusted") else None


AGENT_WORDS = ("claude", "opencode2", "opencode")


def sandboxed_start(cmd: list, folder) -> "tuple[list, str]":
    """A coordinator's start command (a harness adapter's: `env NAME=value ... <agent> ...`) through lane-srt, with
    LANE_ROLE set outside as the relay expects (docs/sandbox.md, 'Coordinators under lane-srt'); (cmd, the line to
    say). Under the owner's opt-out (`sandbox off`, the machine or this project) the start is left as it was, said so.
    PolicyError (nothing is started) when lane-srt cannot start an agent here: the step, and the opt-out."""
    i = next((k for k, w in enumerate(cmd) if w in AGENT_WORDS), None)
    if i is None:
        raise PolicyError(f"no agent in the start command ({' '.join(cmd[:4])} ...)")
    project = project_of(folder)
    try:
        st, who = state(load(), project)
    except PolicyError as e:
        st, who = "on", str(e)
    if st == "off":
        return cmd, f"sandbox off ({who}, the owner's opt-out): {cmd[i]} starts unsandboxed"
    if st == "container":
        if in_box():
            return cmd, f"sandbox: container ({who}): {cmd[i]} runs in the box, its sandbox; lane-srt is not stacked"
        raise PolicyError(f"project {project} runs in a box ({who}): its agents start there, never also here. Start "
                          f"it in the box, or give it back to lane-srt here: lane-control sandbox on --project "
                          f"{project}")
    why = ready()
    if why:
        flag = f" --project {project}" if project else ""
        raise PolicyError(f"the coordinator runs under lane-srt, and lane-srt cannot start an agent here: {why}. Or "
                          f"the owner's opt-out, typed in a terminal: lane-control sandbox off{flag} "
                          "(docs/sandbox.md, 'Switching it on')")
    return [*cmd[:i], lane_srt_path(), *cmd[i:]], f"{cmd[i]} under lane-srt ({tilde(lane_srt_path())})"


def started_under_lane_srt(handle: "str | None") -> "bool | None":
    """Whether the coordinator in this Orca terminal was started through lane-srt (r1 M2): lane-srt's own record of the
    terminal, written outside at the start (record_terminal), names a coordinator's launch. None for no handle."""
    if not handle:
        return None
    text = read_small(state_dir() / "terminals" / f"{safe(handle)}.json")
    try:
        rec = json.loads(text) if text else None
    except ValueError:
        rec = None
    return isinstance(rec, dict) and rec.get("launch_role") in COORD_ROLES


def status_line(project: "str | None", running=()) -> str:
    """One line for a coordinator's status: the sandbox on or off (and who turned it off), the MCP servers allowed by
    name for this project, and (r1 M2) how each running coordinator was started, when that differs from the policy:
    running is [(title, Orca terminal handle, the step that restarts it)]. Never `on` for a coordinator that runs
    outside lane-srt."""
    try:
        pol = load()
    except PolicyError as e:
        return f"sandbox: cannot tell ({e})"
    st, who = state(pol, project)
    allow, deny = mcp_lists(pol, project)
    outside = [(t, h, how) for t, h, how in running if st == "on" and started_under_lane_srt(h) is False]
    inside = [(t, h, how) for t, h, how in running if st == "off" and started_under_lane_srt(h)]
    if outside:
        head = "; ".join(f"sandbox: off for the running {t} (terminal {h}: started without lane-srt; {how})"
                         for t, h, how in outside) + ", on for every new start"
    elif inside:
        head = (f"sandbox: off for new starts (off: {who}, the owner's opt-out); "
                + "; ".join(f"the running {t} (terminal {h}) is still under lane-srt until it restarts ({how})"
                            for t, h, how in inside))
    elif st == "container":
        head = f"sandbox: container ({who}; " + ("lane-srt is not stacked inside; agents bypass permissions)"
                                                  if in_box() else "none start on this machine)")
    else:
        head = f"sandbox: {st}" + (f" (off: {who}, the owner's opt-out)" if who else " (agents under lane-srt)")
    return (head + f"; MCP allowed by name: {', '.join(allow) or 'none'}" + (f"; denied: {', '.join(deny)}" if deny else
                                                                             "")
            + f"; policy {tilde(str(policy_path()))}")
