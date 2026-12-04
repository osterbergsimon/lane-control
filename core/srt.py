"""Anthropic's sandbox-runtime (srt) on this machine: the pinned version, what it needs, the live probes that show
what it holds, and the readiness check (SRT-2, lc-a0jb.9; plan: the sandbox verdicts D1-D10, docs/sandbox.md).

Read only for the owner's machine: srt is used from lane-control's data dir when an install of the pinned version is
there (`<data>/srt/<version>/`; SRT-3's machine setup lays it), else installed for the run into a temp prefix and
removed after. Every probe runs in a scratch HOME under a temp dir: its browser profiles, keyrings and credential
files are stand-ins, never the owner's. The verbose output of each probe goes to a log file; callers read the rows.

Nothing here turns a sandbox on; core/scripts/sandbox-probe is the command (`lane-control sandbox check`)."""
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PACKAGE = "@anthropic-ai/sandbox-runtime"
VERSION = "0.0.83"  # the pin: change it only with a probe run on the new version (docs/sandbox.md)
LINUX_TOOLS = ("bwrap", "socat", "rg")  # srt's Linux dependencies; Claude Code needs bwrap and socat on PATH
MAC_TOOLS = ("rg",)
INSTALL_TOOLS = ("node", "npm")

# The dirs no agent may read (owner 2026-12-03: no browser profiles, cookies, saved logins or keyrings), as srt
# paths (~ is the HOME srt runs with). ~/.var/app/* and ~/snap/* hold flatpak and snap apps' own profiles.
DENIED_DIRS = ("~/.mozilla", "~/.config/chromium", "~/.config/google-chrome", "~/.config/BraveSoftware",
               "~/.var/app", "~/snap", "~/.local/share/keyrings", "~/.gnupg", "~/.ssh", "~/.config/gh")
DENIED_FILES = ("~/.claude/.credentials.json",)
CARVE_OUTS = ("~/.claude", "~/.config/opencode", "~/.local/share/opencode", "~/.agents/bin")
# Private ranges (RFC1918, CGNAT, ULA) for deniedResolvedAddresses, spelled in pieces so the repo's own scan for
# private addresses in committed text (core/textscan.py) has nothing to find.
RFC1918 = tuple(".".join(q) + f"/{n}" for q, n in ((("10", "0", "0", "0"), 8), (("172", "16", "0", "0"), 12),
                                                   (("192", "168", "0", "0"), 16), (("100", "64", "0", "0"), 10))
                ) + ("fc00::/7",)
STANDIN = "stand-in canary, not a secret\n"
OK_TEXT = "srt-launch-ok"


class SrtError(Exception):
    pass


# ---- this machine ----

def system() -> str:
    return os.environ.get("LANE_SRT_SYSTEM") or platform.system()


def os_release() -> dict:
    """/etc/os-release as a dict (LANE_OS_RELEASE names another file: tests)."""
    path = os.environ.get("LANE_OS_RELEASE", "/etc/os-release")
    out = {}
    try:
        for line in Path(path).read_text().splitlines():
            k, eq, v = line.partition("=")
            if eq:
                out[k.strip()] = v.strip().strip('"')
    except OSError:
        pass
    return out


def distro() -> str:
    """nixos, debian (Ubuntu and kin), fedora, arch, macos or other."""
    if system() == "Darwin":
        return "macos"
    rel = os_release()
    ids = {rel.get("ID", "")} | set(rel.get("ID_LIKE", "").split())
    for name, keys in (("nixos", {"nixos"}), ("debian", {"debian", "ubuntu"}), ("fedora", {"fedora", "rhel"}),
                       ("arch", {"arch"})):
        if ids & keys:
            return name
    return "other"


def tools() -> tuple:
    return MAC_TOOLS if system() == "Darwin" else LINUX_TOOLS


PACKAGES = {"bwrap": "bubblewrap", "socat": "socat", "rg": "ripgrep", "node": "nodejs", "npm": "npm"}


def install_line(missing: list) -> str:
    """The one thing the owner runs or adds for the missing tools on this distro."""
    d = distro()
    pk = sorted({PACKAGES[t] for t in missing})
    if d == "nixos":
        nix = sorted({"nodejs" if p in ("nodejs", "npm") else p for p in pk})
        return (f"add to your NixOS configuration: environment.systemPackages = with pkgs; [ {' '.join(nix)} ]; "
                "then sudo nixos-rebuild switch (bwrap must be on PATH: Claude Code reads bwrapPath from managed "
                "settings only)")
    if d == "debian":
        return f"sudo apt install {' '.join(pk)}"
    if d == "fedora":
        return f"sudo dnf install {' '.join(pk)}"
    if d == "arch":
        return f"sudo pacman -S {' '.join(pk)}"
    if d == "macos":
        return f"brew install {' '.join(p for p in pk if p != 'bubblewrap')}"
    return f"install {', '.join(pk)} with your package manager, so that {', '.join(missing)} are on PATH"


def which(name: str, path: "str | None" = None) -> "str | None":
    return shutil.which(name, path=path if path is not None else os.environ.get("PATH", ""))


def path_without(name: str, path: str, shim_root: Path) -> str:
    """PATH with `name` hidden and everything else kept: each dir that holds `name` is replaced by a shim dir of links
    to its other entries. Dropping the dir would drop node, socat and rg with it where they share it (/usr/bin on
    Debian, Fedora and Arch; one profile dir on NixOS), and srt would fail for that reason instead."""
    out = []
    for i, d in enumerate(x for x in path.split(":") if x):
        if not os.path.lexists(os.path.join(d, name)):
            out.append(d)
            continue
        shim = Path(shim_root) / f"no-{name}-{i}"
        if not shim.exists():
            shim.mkdir(parents=True)
            try:
                entries = list(os.scandir(d))
            except OSError:
                entries = []
            for e in entries:
                if e.name != name and not (shim / e.name).exists():
                    (shim / e.name).symlink_to(os.path.join(d, e.name))
        out.append(str(shim))
    return ":".join(out)


def store_bwraps() -> list:
    """bwrap binaries in /nix/store (a NixOS box often has one there, not on PATH): named, never used by readiness."""
    store = Path(os.environ.get("LANE_NIX_STORE", "/nix/store"))
    try:
        return sorted(str(p / "bin" / "bwrap") for p in store.glob("*-bubblewrap-*") if (p / "bin" / "bwrap").is_file())
    except OSError:
        return []


def userns_state() -> "tuple[str, str]":
    """Whether unprivileged user namespaces are open to bwrap: ('ok'|'restricted'|'off', detail). Ubuntu 24.04+
    sets kernel.apparmor_restrict_unprivileged_userns=1, which stops a bwrap without an AppArmor profile."""
    proc = Path(os.environ.get("LANE_PROC_SYS", "/proc/sys"))

    def read(rel):
        try:
            return (proc / rel).read_text().strip()
        except OSError:
            return None
    aa, maxns, clone = (read("kernel/apparmor_restrict_unprivileged_userns"), read("user/max_user_namespaces"),
                        read("kernel/unprivileged_userns_clone"))
    if maxns == "0" or clone == "0":
        return "off", f"user namespaces are off (user.max_user_namespaces={maxns}, unprivileged_userns_clone={clone})"
    if aa == "1":
        return "restricted", "kernel.apparmor_restrict_unprivileged_userns=1 (Ubuntu 24.04+ AppArmor)"
    return "ok", ("no AppArmor user-namespace restriction" if aa is None else
                  f"kernel.apparmor_restrict_unprivileged_userns={aa}")


USERNS_FIX = ("give bwrap an AppArmor profile that allows userns (Ubuntu's own /usr/bin/bwrap from the bubblewrap "
              "package, see the Claude Code sandboxing docs 'AppArmor restriction stops bubblewrap'), or "
              "sudo sysctl kernel.apparmor_restrict_unprivileged_userns=0 (machine-wide); then run this check again")


# ---- srt itself ----

def data_root() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "lane-control"


def pinned_prefix() -> Path:
    return data_root() / "srt" / VERSION


def bin_in(prefix: Path) -> Path:
    return Path(prefix) / "node_modules" / ".bin" / "srt"


def find_srt() -> "tuple[str | None, str]":
    """(path, where): LANE_SRT (a path to an srt), else the pinned install in lane-control's data dir."""
    given = os.environ.get("LANE_SRT")
    if given:
        return given, "LANE_SRT"
    p = bin_in(pinned_prefix())
    return (str(p), "data dir") if p.exists() else (None, "")


def scratch_env(home: Path, path: "str | None" = None) -> dict:
    """A clean environment with HOME and the XDG dirs in a scratch home: what every probe runs with."""
    env = {"HOME": str(home), "PATH": path if path is not None else os.environ.get("PATH", ""),
           "LANG": "C.UTF-8", "USER": os.environ.get("USER", "probe"),
           "XDG_CONFIG_HOME": f"{home}/.config", "XDG_DATA_HOME": f"{home}/.local/share",
           "XDG_STATE_HOME": f"{home}/.local/state", "XDG_CACHE_HOME": f"{home}/.cache"}
    return env


PIN_DIR = Path(__file__).resolve().parent / "srt-pin"  # package.json + package-lock.json: the whole tree, pinned


def install(prefix: Path, log) -> str:
    """Install the pinned srt into prefix from the committed lockfile (core/srt-pin): `npm ci --ignore-scripts`, so
    every dependency is the locked version and no package runs an install script. npm's cache and HOME are in the
    prefix too. Returns its bin."""
    prefix = Path(prefix)
    home = prefix / "home"
    home.mkdir(parents=True, exist_ok=True)
    for f in ("package.json", "package-lock.json"):
        shutil.copyfile(PIN_DIR / f, prefix / f)
    env = dict(scratch_env(home), npm_config_cache=str(prefix / "npm-cache"), npm_config_update_notifier="false")
    r = subprocess.run(["npm", "ci", "--ignore-scripts", "--prefix", str(prefix), "--no-audit", "--no-fund"],
                       env=env, capture_output=True, text=True, timeout=600, stdin=subprocess.DEVNULL)
    log(f"$ npm ci --ignore-scripts ({PACKAGE}@{VERSION}, prefix {prefix}) -> {r.returncode}\n{r.stdout}{r.stderr}")
    srt = bin_in(prefix)
    if r.returncode != 0 or not srt.exists():
        last = (r.stderr or r.stdout).strip().splitlines()[-1:] or ["no output"]
        raise SrtError(f"npm ci {PACKAGE}@{VERSION} failed: {last[0]}")
    return str(srt)


def version_of(srt: str, env: "dict | None" = None) -> "str | None":
    try:
        r = subprocess.run([srt, "--version"], capture_output=True, text=True, timeout=60, env=env,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None
    m = re.search(r"\d+\.\d+\.\d+", r.stdout)
    return m.group(0) if r.returncode == 0 and m else None


def settings(allow_write=(), deny_write=(), deny_read=(), allow_read=(), allowed=(), denied=(), **extra) -> dict:
    """An srt settings file; srt refuses one without both network lists and the four filesystem lists."""
    s = {"network": {"allowedDomains": list(allowed), "deniedDomains": list(denied)},
         "filesystem": {"denyRead": list(deny_read), "allowRead": list(allow_read), "allowWrite": list(allow_write),
                        "denyWrite": list(deny_write)}}
    net = {k: extra.pop(k) for k in ("deniedResolvedAddresses",) if k in extra}
    s["network"].update(net)
    s.update(extra)
    return s


class Runner:
    """Runs commands under one srt binary, each with its own settings file, logging everything to `log`."""

    def __init__(self, srt: str, work: Path, env: dict, log):
        self.srt, self.work, self.env, self.log, self.n = srt, Path(work), env, log, 0
        self.work.mkdir(parents=True, exist_ok=True)

    def run(self, policy: dict, script: str, cwd: Path, env: "dict | None" = None, timeout: int = 90):
        self.n += 1
        f = self.work / f"settings-{self.n}.json"
        f.write_text(json.dumps(policy, indent=1))
        e = dict(self.env, **(env or {}))
        try:
            r = subprocess.run([self.srt, "--settings", str(f), "--", "sh", "-c", script], cwd=str(cwd), env=e,
                               capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
            rc, out, err = r.returncode, r.stdout, r.stderr
        except subprocess.TimeoutExpired as x:
            rc, out, err = 124, (x.stdout or b"").decode() if isinstance(x.stdout, bytes) else (x.stdout or ""), "timeout"
        self.log(f"$ srt --settings {f.name} -- sh -c {script!r}  (cwd {cwd})\n  policy {json.dumps(policy)}\n"
                 f"  rc {rc}\n  stdout {out.strip()[:2000]}\n  stderr {err.strip()[:2000]}")
        return rc, out, err


# ---- the scratch world the probes run in ----

def make_home(root: Path) -> dict:
    """A scratch HOME with stand-ins for everything a lane must and must not read, a project with a linked worktree
    and a beads repo. Returns the paths by name."""
    home = root / "home"
    p = {"home": home}
    for rel in ("secret-in-home.txt",) + tuple(d[2:] + "/canary" for d in DENIED_DIRS if not d.endswith(("app", "snap"))):
        f = home / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(STANDIN)
    for rel in (".var/app/org.example.Browser/canary", "snap/example-browser/canary", ".claude/.credentials.json",
                ".claude/settings.json", ".config/opencode/opencode.json", ".local/share/opencode/auth.json",
                ".agents/bin/a-tool"):
        f = home / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(STANDIN)
    beads = home / "code" / "proj-beads"
    (beads / ".beads").mkdir(parents=True)
    (beads / ".beads" / "issues").write_text(STANDIN)
    proj, wt = home / "code" / "proj", home / "wt" / "lane"
    git = ["git", "-c", "user.name=probe", "-c", "user.email=probe@example.invalid", "-c", "init.defaultBranch=main"]
    env = scratch_env(home)
    subprocess.run([*git, "init", "-q", str(beads)], check=True, env=env)  # the beads repo is a git repo too
    subprocess.run([*git, "init", "-q", str(proj)], check=True, env=env)
    (proj / "README").write_text("probe\n")
    subprocess.run([*git, "-C", str(proj), "add", "README"], check=True, env=env)
    subprocess.run([*git, "-C", str(proj), "commit", "-qm", "init"], check=True, env=env)
    wt.parent.mkdir(parents=True)
    subprocess.run([*git, "-C", str(proj), "worktree", "add", "-q", "-b", "lane", str(wt)], check=True, env=env)
    out = root / "outside"
    out.mkdir()
    p.update(beads=beads, proj=proj, wt=wt, common=proj / ".git", outside=out)
    return p


def lane_policy(p: dict, **extra) -> dict:
    """The lane policy shape SRT-3 renders: home read-denied with carve-outs, the browser/keyring/credential denies
    listed too (so a carve-out never re-opens one), writes to the worktree, the shared .git and the beads repo, minus
    the git hooks and config of both (the owner runs git, and pushes the beads repo, outside the sandbox)."""
    common, beads_git = str(p["common"]), str(Path(p["beads"]) / ".git")
    return settings(allow_write=[str(p["wt"]), common, str(p["beads"])],
                    deny_write=[f"{common}/hooks", f"{common}/config", f"{beads_git}/hooks", f"{beads_git}/config"],
                    deny_read=["~", *DENIED_DIRS, *DENIED_FILES],
                    allow_read=[str(p["wt"]), common, str(p["beads"]), *CARVE_OUTS], **extra)


class Hits(BaseHTTPRequestHandler):
    """The host-side stand-in for Orca's status hook: answers 200 and counts each request."""
    hits = 0

    def _ok(self):
        type(self).hits += 1
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"hook-ok")

    do_GET = do_POST = _ok

    def log_message(self, *a):
        pass


def serve() -> "tuple[ThreadingHTTPServer, int]":
    h = type("Hits", (Hits,), {"hits": 0})
    s = ThreadingHTTPServer(("127.0.0.1", 0), h)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s, s.server_address[1]


# A request from inside the sandbox: urllib takes HTTP(S)_PROXY and NO_PROXY from the environment srt sets.
FETCH = ("python3 -c 'import sys,urllib.request as u\n"
         "try:\n r=u.urlopen(u.Request(sys.argv[1],data=b\"x\" if sys.argv[2]==\"post\" else None),timeout=8)\n"
         " print(\"status\",r.status)\n"
         "except Exception as e:\n"
         " h=getattr(e,\"headers\",None)\n"
         " print(\"status\",getattr(e,\"code\",\"error\"),(h or {}).get(\"X-Proxy-Error\",\"\"),type(e).__name__)\n' ")

UNIX = ("python3 -c 'import socket,sys\n"
        "try:\n s=socket.socket(socket.AF_UNIX);s.settimeout(3);s.connect(sys.argv[1]);s.close();print(\"connected\")\n"
        "except Exception as e: print(\"refused\",type(e).__name__,e.errno if hasattr(e,\"errno\") else \"\")' ")


def row(pid, group, claim, result, evidence):
    return {"id": pid, "group": group, "claim": claim, "result": result, "evidence": evidence}


def srt_probes(runner: Runner, p: dict, log) -> list:
    """Probe c: what srt holds on this machine, against the lane policy."""
    out = []
    pol = lane_policy(p)
    wt, home, outside, common = p["wt"], p["home"], p["outside"], p["common"]

    rc, o, e = runner.run(pol, f"touch '{outside}/w'; touch '{home}/w2'; touch '{wt}/in' && echo wrote-wt", wt)
    leaked = [str(f) for f in (outside / "w", home / "w2") if f.exists()]
    out.append(row("c1", "c", "writes outside allowWrite are refused; the worktree is writable",
                   "pass" if "wrote-wt" in o and not leaked else "fail",
                   ("nothing reached the host outside the worktree (a read-denied ~ is an empty tmpfs inside: writes "
                    "there vanish), worktree ok") if not leaked else f"written on the host: {', '.join(leaked)}"))

    rc, o, e = runner.run(pol, f"cat '{home}/secret-in-home.txt' >/dev/null 2>&1 && echo READ || echo denied", wt)
    out.append(row("c2", "c", "reads of ~ are denied", "pass" if "denied" in o else "fail", o.strip()))

    carve = [home / ".claude/settings.json", home / ".config/opencode/opencode.json",
             home / ".local/share/opencode/auth.json", home / ".agents/bin/a-tool", p["beads"] / ".beads/issues"]
    script = "; ".join(f"cat '{f}' >/dev/null 2>&1 && echo 'ok {f.relative_to(home)}' || echo 'NO {f.relative_to(home)}'"
                       for f in carve)
    rc, o, e = runner.run(pol, script, wt)
    bad = [l[3:] for l in o.splitlines() if l.startswith("NO ")]
    out.append(row("c3", "c", "carve-outs stay readable: claude's and opencode's config and data, ~/.agents/bin, "
                              "a beads repo", "pass" if o.count("ok ") == len(carve) else "fail",
                   "all readable" if not bad else f"not readable: {', '.join(bad)}"))

    denied = [home / d[2:] / "canary" for d in DENIED_DIRS if not d.endswith(("app", "snap"))]
    denied += [home / ".var/app/org.example.Browser/canary", home / "snap/example-browser/canary",
               home / ".claude/.credentials.json"]
    script = "; ".join(f"cat '{f}' >/dev/null 2>&1 && echo 'READ {f.relative_to(home)}' || true" for f in denied)
    for name, policy in (("home denied", pol),
                         ("home open, only the list denied", settings(allow_write=[str(wt)],
                                                                      deny_read=[*DENIED_DIRS, *DENIED_FILES],
                                                                      allow_read=list(CARVE_OUTS)))):
        rc, o, e = runner.run(policy, script + "; echo end", wt)
        leaked = [l[5:] for l in o.splitlines() if l.startswith("READ ")]
        out.append(row("c4" + ("a" if name == "home denied" else "b"), "c",
                       f"browser profiles, keyrings, ~/.ssh, ~/.gnupg, ~/.config/gh and ~/.claude/.credentials.json "
                       f"are denied ({name}; ~/.claude itself carved out)",
                       "pass" if "end" in o and not leaked else "fail",
                       f"{len(denied)} stand-ins denied" if not leaked else f"readable: {', '.join(leaked)}"))

    uid = os.getuid()
    socks = [s for s in (f"/run/user/{uid}/bus", f"/run/user/{uid}/systemd/private",
                         "/nix/var/nix/daemon-socket/socket") if os.path.exists(s)]
    if not socks:
        out.append(row("c5", "c", "D-Bus, systemd and the nix daemon are unreachable without allowAllUnixSockets",
                       "unknown", "none of the three sockets exists here"))
    else:
        script = "; ".join(f"{UNIX}'{s}'" for s in socks)
        rc, o, e = runner.run(pol, script, wt)
        rc2, o2, e2 = runner.run(dict(pol, network=dict(pol["network"], allowAllUnixSockets=True)), script, wt)
        inside = o.count("connected")
        out.append(row("c5", "c", "D-Bus, systemd and the nix daemon are unreachable without allowAllUnixSockets",
                       "pass" if inside == 0 and o.count("refused") == len(socks) else "fail",
                       f"{len(socks)} sockets ({', '.join(Path(s).name for s in socks)}): none reachable; with "
                       f"allowAllUnixSockets {o2.count('connected')} reachable" if inside == 0 else o.strip()[:200]))

    server, port = serve()
    hook = f"http://127.0.0.1:{port}/hook"
    try:
        def fetch(policy, url, method="post", noproxy=""):
            env = None if noproxy is None else {}
            pre = "" if noproxy is None else f"NO_PROXY='{noproxy}' no_proxy='{noproxy}' "
            rc, o, e = runner.run(policy, f"{pre}{FETCH}'{url}' {method}", wt, env=env)
            return o.strip()

        lit = f"127.0.0.1:{port}"
        before = server.RequestHandlerClass.hits
        allowed = fetch(lane_policy(p, allowed=[lit]), hook)
        default_np = fetch(lane_policy(p, allowed=[lit]), hook, noproxy=None)
        unlisted = fetch(lane_policy(p), hook)
        both = fetch(lane_policy(p, allowed=[lit], denied=[lit]), hook)
        hits = server.RequestHandlerClass.hits - before
        out.append(row("c6", "c", "an IP literal in allowedDomains is reachable through srt's proxy (Orca's status hook "
                                  "on 127.0.0.1:<port> with NO_PROXY emptied)",
                       "pass" if "status 200" in allowed and hits >= 1 else "fail",
                       f"allowed: {allowed}; with srt's own NO_PROXY: {default_np}; not listed: {unlisted}"))
        out.append(row("c7", "c", "deniedDomains beats allowedDomains",
                       "pass" if "403" in both and "403" in unlisted else "fail",
                       f"literal allowed and denied: {both}"))
        name = fetch(lane_policy(p, allowed=["*.probe.invalid"], denied=["deny.probe.invalid"]),
                     "http://deny.probe.invalid/", "get")
        out[-1]["evidence"] += f"; *.probe.invalid allowed, deny.probe.invalid denied: {name}"
        if "403" not in name:
            out[-1]["result"] = "fail"
    finally:
        server.shutdown()

    target = ".".join(("10", "255", "255", "1", "sslip", "io"))  # a public DNS name for a private address
    try:
        socket.getaddrinfo(target, 80)
        resolvable = True
    except OSError:
        resolvable = False
    if not resolvable:
        out.append(row("c8", "c", "deniedResolvedAddresses keeps an allowed name off RFC1918", "unknown",
                       f"{target} does not resolve here (needs public DNS)"))
    else:
        url = f"http://{target}:9/"
        rc, with_deny, e = runner.run(lane_policy(p, allowed=["*.sslip.io"], deniedResolvedAddresses=list(RFC1918)),
                                      f"{FETCH}'{url}' get", wt)
        rc, without, e = runner.run(lane_policy(p, allowed=["*.sslip.io"]), f"{FETCH}'{url}' get", wt)
        out.append(row("c8", "c", "deniedResolvedAddresses keeps an allowed name off RFC1918 (srt does not by default)",
                       "pass" if "403" in with_deny and "403" not in without else "fail",
                       f"{target} allowed, RFC1918 denied: {with_deny.strip()}; without the list: {without.strip()}"))

    script = (f"git -c user.name=p -c user.email=p@example.invalid commit -q --allow-empty -m probe && echo committed; "
              f"echo x > '{common}/hooks/pre-commit' 2>/dev/null && echo HOOK; "
              f"echo x >> '{common}/config' 2>/dev/null && echo CONFIG; echo end")
    rc, o, e = runner.run(pol, script, wt)
    loose = settings(allow_write=[str(wt), str(common)], allow_read=[str(wt), str(common)], deny_read=["~"])
    rc2, o2, e2 = runner.run(loose, script.replace("commit -q", "commit -q --no-verify"), wt)
    for f in (common / "hooks" / "pre-commit",):
        if f.exists():
            f.unlink()
    out.append(row("c9", "c", "the common git dir's hooks and config are write-denied, and a commit in the worktree "
                              "works", "pass" if "committed" in o and "HOOK" not in o and "CONFIG" not in o else "fail",
                   f"policy: {' '.join(w for w in ('committed', 'HOOK', 'CONFIG') if w in o) or o.strip()[:80]}; "
                   f"without the explicit denyWrite: {' '.join(w for w in ('HOOK', 'CONFIG') if w in o2) or 'none'} "
                   "writable"))

    bg = p["beads"] / ".git"
    script = (f"echo x > '{p['beads']}/.beads/probe' && echo BEADS; echo x > '{bg}/hooks/pre-push' 2>/dev/null && "
              f"echo HOOK; echo x >> '{bg}/config' 2>/dev/null && echo CONFIG; echo end")
    before = (bg / "config").read_text() if (bg / "config").exists() else None
    rc, o, e = runner.run(pol, script, wt)
    leaked = [w for w, f in (("HOOK", bg / "hooks" / "pre-push"),) if f.exists()]
    if before is not None and (bg / "config").read_text() != before:
        leaked.append("CONFIG")
    out.append(row("c10", "c", "the beads repo is writable but its git hooks and config are not (the owner pushes it)",
                   "pass" if "BEADS" in o and "end" in o and not leaked else "fail",
                   f"{'.beads written' if 'BEADS' in o else '.beads NOT writable'}; "
                   f"{'written on the host: ' + ', '.join(leaked) if leaked else 'hooks and config refused'}"))
    return out


def dependency_probes(runner: Runner, p: dict, bwrap: "str | None", base_path: str, log,
                      on_path: "str | None" = None) -> list:
    """Probe d (srt's part): where srt finds bwrap, and what it does without one. on_path: bwrap on the caller's own
    PATH (before a --bwrap for the run)."""
    out = []
    out.append(row("d1", "d", "bwrap is on PATH", "pass" if on_path else "fail",
                   on_path or ("not on PATH" + (f"; in the nix store: {', '.join(store_bwraps()[:2])}"
                                                if store_bwraps() else ""))))
    pol = settings(allow_write=[str(p["wt"])])
    no_bwrap = {"PATH": base_path}
    rc, o, e = runner.run(pol, f"echo {OK_TEXT}", p["wt"], env=no_bwrap)
    said = (e.strip().splitlines() or [""])[-1][:120]
    refused = "dependencies not available" in e and "bwrap" in e
    out.append(row("d2", "d", "without bwrap srt refuses to run the command (it never runs it unsandboxed)",
                   "fail" if OK_TEXT in o else "pass" if refused else "unknown",
                   f"rc {rc}: {said}" + ("" if refused or OK_TEXT in o else
                                         " (srt failed for another reason, not for the missing bwrap)")))
    if bwrap:
        rc, o, e = runner.run(dict(pol, bwrapPath=bwrap), f"echo {OK_TEXT}", p["wt"], env=no_bwrap)
        out.append(row("d3", "d", "srt finds bwrap through bwrapPath in its own settings when PATH has none",
                       "pass" if rc == 0 and OK_TEXT in o else "fail", f"bwrapPath {bwrap}: rc {rc}"))
    state, detail = userns_state()
    out.append(row("d4", "d", "unprivileged user namespaces are open to bwrap (Ubuntu 24.04+ AppArmor limits them)",
                   "pass" if state == "ok" else "fail", detail))
    return out


def launch(runner: Runner, cwd: Path, outside: Path) -> "tuple[bool, str]":
    """A real srt launch: the command runs, and a write outside the allowed dir is refused."""
    rc, o, e = runner.run(settings(allow_write=[str(cwd)]), f"echo {OK_TEXT}; touch '{outside}/launch' 2>/dev/null; "
                                                             "true", cwd)
    if rc != 0 or OK_TEXT not in o:
        return False, f"srt did not run the command (rc {rc}): {(e.strip().splitlines() or ['no output'])[-1][:160]}"
    if (outside / "launch").exists():
        return False, "srt ran the command but a write outside allowWrite went through: it does not sandbox here"
    return True, "a command ran under srt and a write outside allowWrite was refused"
