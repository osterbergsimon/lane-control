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
import tempfile
from pathlib import Path

import srt as S

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = ROOT / "core" / "templates" / "sandbox-policy.json"
KINDS = ("domains", "ips", "read", "write")
PRIVATE = "private"  # in deny.ips: srt's deniedResolvedAddresses gets the private ranges (core/srt.py RFC1918)

# Never readable, whatever a layer says (owner 2026-12-03: no browser profiles, cookies, saved logins or keyrings; no
# keys; ~/.config/gh holds the owner's full token; Orca's runtime file holds the token that starts unsandboxed agents).
ALWAYS_DENIED = (*S.DENIED_DIRS, *S.DENIED_FILES, "~/.config/orca/orca-runtime.json", "~/.password-store", "~/.netrc",
                 "~/.aws", "~/.kube", "~/.docker/config.json", "~/.local/share/kwalletd")
# Readable by every agent (read only): lane-control's tree and its ~/.agents/bin links, ~/.local/bin (bd and the
# agents' own links), git's own config, Orca's hook scripts.
COMMON_READ = ("~/.agents/bin", "~/.local/bin", "~/.local/share/lane-control", "~/.gitconfig", "~/.config/git",
               "~/.orca/agent-hooks")
CACHE_ROOT = "~/.cache/lane-agents"  # the agents' cache root (D7): never the real ~/.cache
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

# Config in a worktree that an agent started there obeys, never committed in the projects here and so never reviewed:
# Claude's local settings (their hooks run), OpenCode's project config and plugins (SRT-2 r2 M2). A project's tracked
# .claude/settings.json and skills stay writable: they reach the owner through a reviewed PR.
WORKTREE_CONFIG = (".claude/settings.local.json", "opencode.json", "opencode.jsonc", ".opencode")

# Each agent's own config and data: readable always; writable for that agent only, minus what its next unsandboxed
# start would run or obey (settings, hooks, commands, agents, skills, plugins, instructions).
AGENTS = {
    # Claude cannot log in without its credentials file, and rewrites it when the token refreshes (probed: denied, it
    # says "Not logged in"): readable to Claude's process and so to its Bash; its Read and Edit tools are denied it.
    "claude": {"needs": ("~/.claude/.credentials.json",),
               "read": ("~/.claude", "~/.claude.json"),
               # ~/.claude.json holds the user's MCP servers and settings an unsandboxed session would obey: read only
               # (SRT-2 r2 M2; probed: Claude works without writing it, a planted server never reaches it)
               "write": ("~/.claude",),
               "deny_write": ("~/.claude.json", *(f"~/.claude/{n}" for n in (
                   "settings.json", "settings.local.json", "CLAUDE.md", "hooks", "commands", "agents", "skills",
                   "plugins", "output-styles", "keybindings.json")))},
    # OpenCode keeps every provider's key or login in auth.json (`opencode auth list`) and refreshes an OAuth login
    # there: readable and writable to its process, its read and edit tools denied it (OPENCODE_CONFIG_CONTENT, probed).
    "opencode": {"read": ("~/.config/opencode", "~/.local/share/opencode", "~/.local/state/opencode"),
                 "write": ("~/.local/share/opencode", "~/.local/state/opencode"),
                 "deny_write": ()},
}
AGENTS["opencode2"] = AGENTS["opencode"]
ALL_AGENT_READ = tuple(dict.fromkeys(p for a in AGENTS.values() for p in a["read"]))
# Orca's probes and help: run plainly, never sandboxed (they start nothing).
PASS_THROUGH = (["--version"], ["-v"], ["--help"], ["-h"], ["models"])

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


def state(policy: dict, project: "str | None") -> "tuple[str, str]":
    """('on'|'off', who): off when the machine or the project is off (owner's opt-out)."""
    if policy.get("sandbox") == "off":
        return "off", "machine"
    if project and (policy.get("projects") or {}).get(project, {}).get("sandbox") == "off":
        return "off", f"project {project}"
    return "on", ""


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


def change(policy: dict, verb: str, item: str, project: "str | None" = None, write: bool = False) -> str:
    """allow or deny one item in a layer (the last word in a layer wins; deny still beats allow across layers).
    Returns the line to print."""
    kind, value = classify(item)
    lay = layer(policy, project)
    where = f"project {project}" if project else "this machine"
    if kind == "dir":
        if verb == "allow" and (under(value, ALWAYS_DENIED) or value in ("~", "/")):
            raise PolicyError(f"{value} is never allowed (browser profiles, keyrings, keys, tokens, your whole home)")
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
    status hook or None), outbox (or None), tmpdir, read_extra (Orca's plugin dirs, the agent's install), bwrap."""
    if agent not in AGENTS:
        raise PolicyError(f"unknown agent {agent} (claude, opencode, opencode2)")
    eff = effective(policy, ctx.get("project"))
    allow, deny = eff["allow"], eff["deny"]
    a = AGENTS[agent]
    always = [d for d in ALWAYS_DENIED if d not in a.get("needs", ())]
    deny_read = list(dict.fromkeys(["~", *always, *deny["read"]]))
    deny_write = list(dict.fromkeys([*a["deny_write"], *deny["write"], *deny["read"]]))
    wt, common, beads = ctx["worktree"], ctx.get("common"), ctx.get("beads")
    cache = CACHE_ROOT
    writes = [wt, cache, ctx["tmpdir"], *a["write"], *allow["write"]]
    if common:
        writes.append(common)
        deny_write += [f"{common}/hooks", f"{common}/config"]
    if beads:
        writes.append(beads)
        deny_write += [f"{beads}/.git/hooks", f"{beads}/.git/config"]  # srt's own .git denies cover the cwd only
    if ctx.get("outbox"):
        writes.append(ctx["outbox"])
    gh = policy.get("gh_dir") if isinstance(policy.get("gh_dir"), str) else None
    gh_ok = bool(gh) and os.path.isdir(expand(gh))
    reads = [*writes, *COMMON_READ, *ALL_AGENT_READ, *allow["read"], *ctx.get("read_extra", [])]
    if gh_ok:
        reads.append(gh)
    # deny beats allow: nothing the owner or the defaults denied comes back through a carve-out
    reads = [r for r in dict.fromkeys(reads) if not under(r, [*always, *deny["read"]])]
    writes = [w for w in dict.fromkeys(writes) if not under(w, [*always, *deny["read"], *deny["write"]])]
    lits, ranges = ip_entries(deny["ips"])
    allowed = [*allow["domains"], *[i for i in allow["ips"]]]
    if ctx.get("hook_port"):
        allowed.append(f"127.0.0.1:{ctx['hook_port']}")
    denied = list(dict.fromkeys([*deny["domains"], *lits]))
    allowed = [d for d in dict.fromkeys(allowed) if d not in denied]
    # config in the worktree that no review sees (srt itself denies .mcp.json and .claude/commands|agents): literal
    # entries, so what is not there yet is denied too
    deny_write = [*dict.fromkeys(deny_write), *({"path": f"{wt}/{n}", "literal": True} for n in WORKTREE_CONFIG)]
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
            srt["network"]["tlsTerminate"] = {"excludeDomains": [d for d in allowed if d not in inject]}
            mask_note = (f"logins masked: the agent sees sentinels; the real token goes to {', '.join(inject)} only (a "
                         "token that expires is not refreshed inside)")
    if ctx.get("bwrap"):
        srt["bwrapPath"] = ctx["bwrap"]
    env = {k: expand(cache) + (f"/{v}" if v else "") for k, v in CACHE_ENV.items()}
    env["TMPDIR"] = expand(ctx["tmpdir"])
    if gh_ok:
        env["GH_CONFIG_DIR"] = expand(gh)
    notes = [mask_note] if mask_note else []
    claude = None
    if agent == "claude":
        env["DISABLE_AUTOUPDATER"] = "1"
        deny_rules = ["Read(~/.claude/.credentials.json)", "Edit(~/.claude/.credentials.json)"]
        if denied:
            deny_rules.append("WebSearch")  # WebSearch runs on Anthropic's side: no sandbox filters it (e4)
            notes.append("WebSearch is off: you deny domains, and no sandbox can filter WebSearch")
        # a second layer for WebFetch, which srt's proxy already holds (e3a)
        deny_rules += [f"WebFetch(domain:{d.split(':')[0]})" for d in denied if not d[:1].isdigit()]
        claude = {"sandbox": {"enabled": False},  # under srt already; Claude's own sandbox cannot nest (e3c)
                  "permissions": {"deny": deny_rules}}
    oc = None
    if agent in ("opencode", "opencode2"):
        env["OPENCODE_DISABLE_AUTOUPDATE"] = "1"
        auth = expand("~/.local/share/opencode/auth.json")
        perm = {"read": {"*": "allow", auth: "deny"}, "edit": {"*": "allow", auth: "deny"}}
        hosts = [d.split(":")[0] for d in denied if not d[:1].isdigit()]
        if hosts:
            perm["webfetch"] = {"*": "allow", **{f"*://{h.lstrip('*.')}*": "deny" for h in hosts},
                                **{f"*://*.{h.lstrip('*.')}*": "deny" for h in hosts}}
            perm["websearch"] = "deny"  # it runs on a search service's side: no sandbox filters what it fetches
            notes.append("OpenCode's websearch is off: you deny domains")
        oc = {"permission": perm}
    if not gh_ok:
        notes.append(f"no dedicated gh dir at {gh}: gh and git push inside are not logged in "
                     "(docs/sandbox.md, 'The gh token')")
    return {"srt": srt, "claude": claude, "opencode": oc, "env": env, "notes": notes}


# ---- what srt refused: lane-control sandbox blocked ----

NET_RE = re.compile(r"deny network-outbound (\S+):(\d+) \((.*)\)")
FS_RE = re.compile(r"deny (\S+) (/\S*)")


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
        flag = f" --project {proj}" if proj and proj != "none" else ""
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
            path = m.group(2)
            d = path if os.path.isdir(path) else os.path.dirname(path)
            item = tilde(d)
            key = ("fs", item, proj)
            if key in seen:
                continue
            seen.add(key)
            if under(item, ALWAYS_DENIED) or item in ("~", "/"):
                out.append(f"# {tilde(path)}: never allowed")
            else:
                out.append(f"lane-control sandbox allow {item} --write{flag}")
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


def orca_overrides() -> "dict | None":
    """Orca's agentCmdOverrides (Settings -> Agents -> <agent> -> custom command), read only: each profile's database
    and its -wal are copied to a temp dir and the copy is read. None when it cannot be read; DIFFER for an agent
    whose profiles disagree."""
    import shutil
    import sqlite3
    ud = Path(os.environ.get("ORCA_USER_DATA_PATH") or Path(os.environ.get("XDG_CONFIG_HOME") or home() / ".config")
              / "orca")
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
                        o = d.get("agentCmdOverrides") if isinstance(d, dict) else None
                        if isinstance(o, dict):
                            found.update({k: v.strip() for k, v in o.items() if isinstance(v, str)})
                finally:
                    con.close()
            except (sqlite3.Error, ValueError, OSError):
                return None
        per.append(found)
    if not per:
        return None
    out = {}
    for agent in set().union(*per):
        vals = {p.get(agent, "") for p in per}
        out[agent] = vals.pop() if len(vals) == 1 else DIFFER
    return out


def orca_steps() -> list:
    """Per agent: (agent, label, want, state): state set | not set | set to something else | cannot tell."""
    ov = orca_overrides()
    out = []
    for agent, (label, _) in ORCA_AGENTS.items():
        want = custom_command(agent)
        have = None if ov is None else ov.get(agent, "")
        state = ("cannot tell (Orca's settings could not be read)" if ov is None else
                 "cannot tell (Orca's profiles differ: set it in each)" if have == DIFFER else
                 "set" if have == want else "not set" if not have else "set to something else")
        out.append((agent, label, want, state))
    return out
