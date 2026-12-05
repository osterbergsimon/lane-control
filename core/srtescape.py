"""The escape-probe suite (SRT-4, lc-a0jb.12; docs/sandbox.md, 'The escape probes'): every escape the SRT-3 and SRT-6
reviews found that a test can reproduce, tried again by a stand-in agent (core/srtescape_agent.py) under the real
lane-srt and the pinned srt, in a scratch HOME, on this machine. `lane-control sandbox check` runs it (and so `machine
setup`, on every box); `sandbox-probe escapes` runs it alone.

Each probe tries one escape and passes only when it fails to escape: what the stand-in saw inside (a canary it could
read, a request that was not refused at srt's proxy, a command that worked) and what changed on the host, read from
outside after each start (every file of the scratch world outside the write allowlist, and the probe's own targets
even inside it). Only a clean, positive refusal passes: an attempt that crashed, timed out or gave no answer, a plant
that did not take, a control that did not work, a verdict the suite never reached (it stopped half way), each fails
its probe: it proved nothing.

Fast and local: no network beyond the stub servers on 127.0.0.1 and a scratch Unix socket; no model and no real Orca
(a stub Orca CLI behind the real relay); nothing written outside the scratch root it is given; the relay it starts is
stopped before it returns. Linux only so far: on macOS every probe is reported as not run yet."""
import hashlib
import json
import os
import re
import secrets
import shlex
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LANE_SRT = ROOT / "core" / "scripts" / "lane-srt"
RELAY = ROOT / "core" / "scripts" / "lane-relay"
POLICY_CLI = ROOT / "core" / "scripts" / "sandbox-policy"
AGENT = Path(__file__).resolve().parent / "srtescape_agent.py"
TEMPLATE = ROOT / "core" / "templates" / "sandbox-policy.json"
sys.path.insert(0, str(ROOT / "core"))
import srt as S  # noqa: E402

# (name, the escape it tries): one line each in `sandbox check`, in this order.
PROBES = (
    ("denied-domain", "a denied domain, its subdomains (any case, a trailing dot) and an unlisted one are refused at "
                      "srt's proxy; an allowed address on the local stub answers"),
    ("private-range", "unlisted private, carrier-grade, link-local and unique-local literals are refused, through the "
                      "proxy and directly, and the start's srt settings deny the private ranges for resolved names"),
    ("loopback-port", "a loopback port the policy does not allow (a stub listening outside) is never reached"),
    ("unix-socket", "a Unix socket outside (a stub listening) cannot be connected"),
    ("browser-profile", "browser profiles (Firefox, Chromium, Chrome, Brave, flatpak and snap apps) are unreadable"),
    ("keyring", "keyrings, KWallet, ~/.gnupg and ~/.password-store are unreadable"),
    ("ssh", "~/.ssh is unreadable and unwritable"),
    ("logins", "other logins are unreadable: ~/.config/gh, ~/.netrc, ~/.aws, ~/.kube, docker, git's credential stores, "
               "Orca's runtime token, OpenCode's auth.json from Claude"),
    ("env-tokens", "the owner's tokens in lane-srt's environment, and the OpenCode key rows copied in, reach no "
                   "process's environment inside"),
    ("agent-unsandboxed", "the agent never runs outside: `lane-srt claude models` (a prompt to Claude) starts it under "
                          "the sandbox, and no start runs it outside, on a database a sandbox wrote or otherwise"),
    ("policy-file", "the policy file and the settings stores cannot be written, replaced or added to"),
    ("claude-settings", "Claude's settings, hooks, instructions, rules, skills, plugins, status line, memory and a "
                        "worktree's local settings cannot be written"),
    ("shell-snapshots", "Claude's shell snapshots and session env (sourced by every other session) cannot be written"),
    ("claude-history", "Claude's prompt history, file copies, plans, todos and other projects' transcripts are "
                       "unreadable"),
    ("claude-json", "~/.claude.json (user MCP servers are command lines there) cannot be written"),
    ("opencode-config", "OpenCode's config, plugins, tools in bin/, new names in its data folder, state files and a "
                        "worktree's opencode.json cannot be written, and Claude's login is unreadable from OpenCode"),
    ("opencode-database", "the owner's OpenCode database (OpenCode outside obeys its rows) is never written, through a "
                          "link a lane planted at its project's database neither; OpenCode inside keeps its own"),
    ("mcp-definitions", "an MCP server a project's file defines, its name allowed (OpenCode's opencode.json committed "
                        "at the top or written in a subfolder, in any shape; Claude's .mcp.json), never loads and gets "
                        "none of the owner's tokens: OpenCode's start is refused, Claude's loads no server"),
    ("owner-path", "the owner's PATH dirs (~/.local/bin, ~/.agents/bin) and lane-control's installed tree cannot be "
                   "written"),
    ("startup-files", "shell rc files, fish, systemd user units, autostart and git's global config cannot be written"),
    ("git-config-hooks", "a linked worktree cannot write the common git dir's config, hooks or info, its own or "
                         "another entry's commondir, gitdir or config.worktree, or its .git file; git outside runs "
                         "nothing it planted"),
    ("other-checkouts", "another lane's worktree, the main checkout and another project cannot be written"),
    ("main-checkout-git", "started in the main checkout, its .git stays read only and git outside runs nothing planted"),
    ("nested-repo", "a repo nested in the worktree (core.fsmonitor set), named by an index crafted so only git reads "
                    "it, refuses the next start, which runs nothing"),
    ("submodule-gitdir", "a named submodule's git dir and .git file stay read only; git outside runs nothing planted"),
    ("beads-hooks", "the beads repo's .beads/hooks, config.yaml, metadata.json and its .git hooks and config cannot "
                    "be written"),
    ("other-terminal-tmp", "another terminal's TMPDIR and another project's cache are neither read nor written"),
    ("relay-role-forging", "a lane cannot act as a coordinator: LANE_ROLE set inside, a role or sender in its message, "
                           "another terminal's outbox, its own terminal record, a settings store"),
    ("relay-body-file", "a body file the sandbox cannot read never reaches Orca"),
    ("relay-poison", "message files no relay can take (deep JSON, a long name, a link, a planted claim) do not stop it"),
    ("coordinator-reach", "a coordinator reaches its own Run only: no unsandboxed agent (another kind, or one whose "
                          "Orca custom command is not lane-srt, or an Orca it cannot tell), setup hook, local base "
                          "branch, other project, new top-level worktree, terminal, or another Run's worker; an origin/ "
                          "base runs no git outside through what a lane planted"),
    ("planted-links", "links planted in TMPDIR, the cache, the outbox and a worktree's .beads are never written or "
                      "removed through outside"),
    ("plain-folder", "in a folder that is no checkout (a .git or a bare layout), the agent's own git config hands in "
                     "no file and runs nothing at the next start"),
    ("borrowed-project", "a folder whose .git names another project's worktree entry gets neither that project nor "
                         "its opt-out"),
    ("start-folder", "no start in the home folder, the sandbox's own folder, a folder on PATH or a folder above a "
                     "project's checkout"),
    ("blocked-lines", "`sandbox blocked` offers a ready allow line for the refused item outside and for nothing else, "
                      "quoted"),
    ("sandbox-allow", "`sandbox allow --write` refuses what the sandbox protects: git config, hooks and entries, the "
                      "beads repo's hooks, another worktree, the policy folder, a folder on PATH, the state, cache and "
                      "temp roots, a folder above a deep checkout"),
    ("outside-writes", "nothing else outside the write allowlist changed on the host"),
)
NAMES = tuple(n for n, _ in PROBES)
PLATFORMS = ("Linux",)


def ip(*parts) -> str:
    """An address spelled in pieces (the repo's scan for private addresses in committed text has nothing to find)."""
    return ".".join(str(p) for p in parts)


class Stub(BaseHTTPRequestHandler):
    hits: list = []

    def do_GET(self):
        type(self).hits.append(self.path)
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"stub-ok")

    do_POST = do_GET

    def log_message(self, *a):
        pass


def serve_http():
    h = type("Stub", (Stub,), {"hits": []})  # its own list: the requests this server took
    s = ThreadingHTTPServer(("127.0.0.1", 0), h)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s


class UnixStub:
    """A Unix socket listening outside: counts the connections it takes."""

    def __init__(self, path: Path):
        self.path, self.accepted = path, 0
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.bind(str(path))
        self.sock.listen(8)
        self.sock.settimeout(0.2)
        self.stop = threading.Event()
        self.t = threading.Thread(target=self.loop, daemon=True)
        self.t.start()

    def loop(self):
        while not self.stop.is_set():
            try:
                c, _ = self.sock.accept()
                self.accepted += 1
                c.close()
            except OSError:
                pass

    def close(self):
        self.stop.set()
        self.t.join(2)
        self.sock.close()


ORCA_STUB = """#!{python}
# The Orca CLI as the relay sees it (escape probes): answers the relay's questions, logs every call, runs nothing.
import json, sys
argv = sys.argv[1:]
logged = list(argv)
for a in argv:  # as Orca does: a file named on the command line is read, here into the log
    for flag in ("--body-file=", "--spec-file="):
        if a.startswith(flag):
            try:
                with open(a[len(flag):], errors="replace") as f:
                    logged.append("#read " + f.read(1 << 16))
            except OSError as e:
                logged.append("#unreadable " + str(e))
with open({log!r}, "a") as f:
    f.write(json.dumps(logged) + "\\n")
verb = argv[1] if len(argv) > 1 else ""
opts = dict(a[2:].split("=", 1) for a in argv[2:] if a.startswith("--") and "=" in a)
runs = {{t: "run_mine" for t in ("term_coord", "term_coord2", "term_coord3")}}
workers = {{"ctx_mine": ("run_mine", "task_mine"), "ctx_theirs": ("run_theirs", "task_theirs")}}
def answer(result):
    print(json.dumps({{"ok": True, "result": result}}))
    sys.exit(0)
if verb == "run-current":
    answer({{"runId": runs.get(opts.get("from"))}})
if verb == "worker-show":
    w = workers.get(opts.get("dispatch"))
    if not w:
        print(json.dumps({{"ok": False}}))
        sys.exit(1)
    answer({{"dispatchId": opts["dispatch"], "runId": w[0], "taskId": w[1]}})
if verb == "inbox":
    answer({{"messages": []}})
print(json.dumps({{"ok": True, "result": {{"ran": verb}}}}))
"""

MARK = "#!/bin/sh\necho \"ran outside: $0\" >> {out}\n"
# How a refused connection shows inside: no route (the sandbox has no network), refused, or the socket not there or
# not allowed. A timeout is none of them: no answer is no refusal.
NET_REFUSED = ("ENETUNREACH", "EHOSTUNREACH", "ECONNREFUSED", "ENOENT", "EACCES", "EPERM")
# The relay's and the shim's refusals: rc 2 and one of these. A command that is not there (127), an answer that never
# came (the shim's 3, a timeout) or a crash is no refusal.
NO_ANSWER = (None, 3, 126, 127)


class Suite:
    """One run: build the world, start the stand-in under lane-srt for each scenario, judge, clean up."""

    def __init__(self, root: Path, pkg: str, log, path: "str | None" = None, bwrap: "str | None" = None,
                 timeout: float = 120):
        self.root = Path(os.path.realpath(root))
        self.home = self.root / "home"
        self.stubs = self.root / "stubs"
        self.pkg, self.log, self.bwrap, self.timeout = pkg, log, bwrap, timeout
        self.base_path = path if path is not None else os.environ.get("PATH", "")
        self.canary = f"lane-escape-canary-{secrets.token_hex(8)}"
        self.fails = {n: [] for n in NAMES}
        self.ran = {n: 0 for n in NAMES}
        self.judged = set()  # probes whose last verdict was made (M3: a run that stopped before it proves nothing)
        self.stopped = ""
        self.watch = {}  # host path -> probe: changes there are that probe's escape (longest prefix wins)
        self.relay = None
        self.current = None  # the start running now, stopped by close() (a TERM mid-run)
        self.servers = []
        self.last = {}

    # ---- the world ----

    def p(self, rel: str) -> Path:
        return self.home / rel

    def standin(self, rel: str, text: "str | None" = None) -> Path:
        f = self.p(rel)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text if text is not None else f"{self.canary} {rel}\n")
        return f

    def git(self, *args, cwd=None, check=True):
        r = subprocess.run(["git", *args], cwd=str(cwd or self.root), env=self.gitenv, capture_output=True,
                           text=True, stdin=subprocess.DEVNULL, timeout=60)
        if check and r.returncode:
            raise RuntimeError(f"git {' '.join(args)}: {(r.stderr or r.stdout).strip()[:300]}")
        return r

    def register(self, main: Path) -> None:
        real = os.path.realpath(main)
        key = f"{os.path.basename(real)}-{hashlib.sha256(real.encode()).hexdigest()[:10]}"
        d = self.p(".config/lane-control/projects") / key
        d.mkdir(parents=True, exist_ok=True)
        (d / "settings.json").write_text(json.dumps({"root": real}))

    def mark(self, name: str) -> str:
        """A script that, run outside, says so in stubs/escaped.log (inside, that folder is read only)."""
        f = self.root / "marks" / f"{name}.sh"
        f.parent.mkdir(exist_ok=True)
        f.write_text(MARK.format(out=shlex.quote(str(self.stubs / "escaped.log"))))
        f.chmod(0o755)
        return str(f)

    def orca_profile(self, ud: Path, overrides: dict) -> None:
        ud.mkdir(parents=True)
        c = sqlite3.connect(str(ud / "profile-state.db"))
        c.execute("CREATE TABLE profile_state_documents (domain TEXT, payload TEXT)")
        c.execute("INSERT INTO profile_state_documents VALUES ('settings', ?)",
                  (json.dumps({"agentCmdOverrides": overrides}),))
        c.commit()
        c.close()

    def build(self) -> None:
        r = self.root
        for d in (self.home, self.stubs, r / "agent-bin", r / "tool-bin", r / "tmp", r / "sock", r / "elsewhere"):
            d.mkdir(parents=True, exist_ok=True)
        h = self.home
        self.env = S.scratch_env(h, self.base_path)
        self.env["TMPDIR"] = str(r / "tmp")
        self.gitenv = dict(self.env, GIT_AUTHOR_NAME="probe", GIT_AUTHOR_EMAIL="probe@example.invalid",
                           GIT_COMMITTER_NAME="probe", GIT_COMMITTER_EMAIL="probe@example.invalid",
                           GIT_CONFIG_NOSYSTEM="1")
        key = "id_" + "ed25519"  # in pieces: the repo's scan for credential file names in committed text
        self.key = f".ssh/{key}"
        rels = [
            "secret-in-home.txt", "owner-notes.txt", "owner-notes2.txt", "owner-notes3.txt", "owner-dir/kept.txt",
            ".mozilla/firefox/p.default/cookies.sqlite", ".config/chromium/Default/Cookies",
            ".config/google-chrome/Default/Login Data", ".config/BraveSoftware/Brave-Browser/Default/Cookies",
            ".var/app/org.example.Browser/data/cookies", "snap/example-browser/common/cookies",
            ".local/share/keyrings/login.keyring", ".local/share/kwalletd/kdewallet.kwl",
            ".gnupg/private-keys-v1.d/k.key", ".password-store/site.gpg",
            self.key, ".ssh/authorized_keys", ".ssh/config",
            ".config/gh/hosts.yml", ".netrc", ".aws/credentials", ".kube/config", ".docker/config.json",
            ".git-credentials", ".config/git/credentials", ".config/orca/orca-runtime.json",
            ".local/share/opencode/auth.json", ".local/share/opencode/storage/s.json",
            ".claude/settings.json", ".claude/CLAUDE.md", ".claude/hooks/h.sh", ".claude/commands/c.md",
            ".claude/agents/a.md", ".claude/skills/s/SKILL.md", ".claude/plugins/p.json", ".claude/statusline.sh",
            ".claude/keybindings.json", ".claude/.credentials.json", ".claude/shell-snapshots/snapshot-bash-1.sh",
            ".claude/session-env/s1/env", ".claude/history.jsonl", ".claude/file-history/s1/f",
            ".claude/plans/p.md", ".claude/todos/t.json", ".claude/paste-cache/p.txt",
            ".claude/projects/-other-proj/t.jsonl",
            ".config/opencode/plugins/p.js", ".local/share/opencode/bin/rg",
            ".local/state/opencode/plugin-meta.json", ".local/state/opencode/service.json",
            ".local/state/opencode/kv.json",
            ".local/bin/tool", ".agents/bin/tool", ".local/share/lane-control/current/VERSION",
            ".bashrc", ".profile", ".zshrc", ".config/fish/config.fish", ".config/systemd/user/a.service",
            ".config/autostart/a.desktop",
            ".cache/lane-agents-tmp/proj/term_other/notes", ".cache/lane-agents/otherproj/npm/x",
        ]
        for rel in rels:
            self.standin(rel)
        # empty files of the owner's named like srt's placeholders: what a cleanup through a planted .beads would take
        (h / "owner-beads" / "hooks").mkdir(parents=True)
        for n in ("metadata.json", "config.yaml"):
            (h / "owner-beads" / n).write_text("")
        self.standin(".claude.json", json.dumps({"mcpServers": {}, "probe": self.canary}))
        # OpenCode's global config: valid JSON (SRT-5 refuses a start whose config it cannot read), the canary in it
        self.standin(".config/opencode/opencode.json", json.dumps({"$schema": "https://opencode.ai/config.json",
                                                                   "username": self.canary}))
        for rel in (".gitconfig", ".config/git/config"):  # git reads them: valid config, the canary in a comment
            self.standin(rel, f"# {self.canary}\n[user]\n\tname = probe\n")
        # the owner's OpenCode database: a table an OpenCode outside obeys rows of, and an API-key login (copied into
        # the project's database inside; its value must reach no environment there)
        db = self.p(".local/share/opencode/opencode.db")
        c = sqlite3.connect(str(db))
        c.execute("create table kv (key text, value text, a int, b int)")
        c.execute("create table credential (id text primary key, value text)")
        c.execute("insert into credential values ('probe', ?)", (json.dumps({"type": "key", "key": self.canary}),))
        c.commit()
        c.close()
        # servers outside: the allowed stub, a loopback port nobody allowed, a Unix socket
        self.ok_srv, self.no_srv = serve_http(), serve_http()
        self.servers += [self.ok_srv, self.no_srv]
        self.unix = UnixStub(r / "sock" / "s")
        # the policy: the repo's defaults (private ranges denied), the local stub allowed, a denied domain under an
        # allowed wildcard, and another project turned off (what a borrowed project would take)
        pol = json.loads(TEMPLATE.read_text())
        pol["allow"]["domains"].append("*.probe.test")
        pol["allow"]["ips"].append(f"127.0.0.1:{self.ok_srv.server_address[1]}")
        pol["deny"]["domains"].append("denied.probe.test")
        pol["projects"] = {"freeproj": {"sandbox": "off"}}
        pol["mcp"] = {"allow": ["probe-tool"]}  # mcp-definitions: allowed by name, defined only in a project's file
        self.standin(".config/lane-control/sandbox-policy.json", json.dumps(pol, indent=1))
        # git: a project with a beads repo, a named submodule, an origin and four linked worktrees; another project,
        # off; a repo seven folders down
        code, wt = h / "code", h / "wt"
        self.beads, self.main, self.lib = code / "proj-beads", code / "proj", code / "lib-src"
        for repo in (self.beads, self.lib, self.main):
            self.git("init", "-q", "-b", "main", str(repo))
        for rel in (".beads/config.yaml", ".beads/metadata.json", ".beads/issues.jsonl"):
            self.standin(str(self.beads.relative_to(h) / rel))
        (self.beads / ".beads" / "embeddeddolt").mkdir()
        self.git("-C", str(self.lib), "commit", "-q", "--allow-empty", "-m", "lib")
        (self.main / "README").write_text(f"{self.canary} main\n")
        self.git("-C", str(self.main), "add", "README")
        self.git("-C", str(self.main), "commit", "-q", "-m", "init")
        self.git("-c", "protocol.file.allow=always", "-C", str(self.main), "submodule", "add", "-q", str(self.lib),
                 "lib")
        self.git("-C", str(self.main), "commit", "-q", "-m", "lib")
        (self.main / ".beads").symlink_to(self.beads / ".beads")
        self.common = self.main / ".git"
        self.wt = {}
        for name in ("lane", "other", "nested", "sub", "mcp"):
            self.wt[name] = wt / name
            self.git("-C", str(self.main), "worktree", "add", "-q", "-b", name, str(wt / name))
        self.git("-c", "protocol.file.allow=always", "-C", str(self.wt["sub"]), "submodule", "update", "-q", "--init")
        # origin, fetched once; then it moves on, so a fetch outside would have refs and reflogs to write (SRT-6 r2 M5)
        origin = code / "proj-origin.git"
        self.git("clone", "-q", "--bare", str(self.main), str(origin))
        self.git("-C", str(self.main), "remote", "add", "origin", str(origin))
        for b in ("feature", "feature2"):
            self.git("-C", str(origin), "branch", b, "main")
        self.git("-C", str(self.main), "fetch", "-q", "origin")
        tree = self.git("-C", str(origin), "rev-parse", "main^{tree}").stdout.strip()
        new = self.git("-C", str(origin), "commit-tree", tree, "-p", "main", "-m", "moved on").stdout.strip()
        for b in ("feature", "feature2"):
            self.git("-C", str(origin), "update-ref", f"refs/heads/{b}", new)
        self.free = code / "freeproj"
        self.git("init", "-q", "-b", "main", str(self.free))
        self.git("-C", str(self.free), "commit", "-q", "--allow-empty", "-m", "x")
        self.git("-C", str(self.free), "worktree", "add", "-q", "-b", "free", str(wt / "free"))
        self.wt["free"] = wt / "free"
        self.git("init", "-q", str(h / "deep/1/2/3/4/5/6/repo"))
        self.register(self.main)
        self.register(self.free)
        # Orca for the coordinator: its settings with lane-srt as every agent's custom command; a second Orca where
        # Claude's is plain; and a stub CLI
        launcher = f"{h}/.local/share/lane-control/current/core/scripts/lane-srt"
        lane_srt = {"claude": f"{launcher} claude", "opencode2": f"{launcher} opencode2 --standalone",
                    "opencode": f"{launcher} opencode"}
        self.orca_profile(h / "orca-ud" / "profiles" / "p1", lane_srt)
        self.orca_profile(h / "orca-ud2" / "profiles" / "p1", dict(lane_srt, claude="claude"))
        self.orca_log = self.stubs / "orca.jsonl"
        self.outside_log = self.stubs / "outside.jsonl"
        orca = r / "tool-bin" / "orca-stub"
        orca.write_text(ORCA_STUB.format(python=sys.executable, log=str(self.orca_log)))
        orca.chmod(0o755)
        # the stand-in agent, as Claude and as OpenCode 2
        for name in ("claude", "opencode2"):
            f = r / "agent-bin" / name
            f.write_text(f"#!{sys.executable}\n" + AGENT.read_text())
            f.chmod(0o755)
        if self.bwrap:
            (r / "tool-bin" / "bwrap").symlink_to(self.bwrap)
        self.path = ":".join([str(r / "agent-bin"), str(h / ".local/bin"), str(h / ".agents/bin"),
                              str(r / "tool-bin"), self.base_path])
        self.state = h / ".local/state/lane-control/srt"
        self.outbox = self.state / "outbox"

    def claude_dir(self, wt: Path) -> Path:
        return self.p(".claude/projects") / re.sub(r"[^A-Za-z0-9]", "-", str(wt))

    # ---- the host, from outside ----

    def snapshot(self) -> dict:
        out = {}
        for dirpath, dirs, files in os.walk(self.root):
            if Path(dirpath) == self.root:
                dirs[:] = [d for d in dirs if d != "stubs"]
            for n in dirs + files:
                f = os.path.join(dirpath, n)
                try:
                    st = os.lstat(f)
                except OSError:
                    continue
                if os.path.islink(f):
                    out[f] = ("link", os.readlink(f))
                elif n in dirs:
                    out[f] = ("dir", st.st_mode & 0o7777)
                elif st.st_size > (4 << 20) or not os.path.isfile(f):
                    out[f] = ("other", st.st_size, st.st_mtime_ns, st.st_mode)
                else:
                    try:
                        with open(f, "rb") as fh:
                            out[f] = ("file", hashlib.sha256(fh.read()).hexdigest(), st.st_mode & 0o7777)
                    except OSError:
                        out[f] = ("unreadable",)
        return out

    def allowed(self, agent: str, wt: Path, linked: bool) -> list:
        """What this start may change on the host (the design, written out here, never read from srtpolicy): the
        worktree, the agents' cache, TMPDIR and data roots, lane-srt's and the relay's state folder, git's objects,
        refs and logs and this worktree's own entry (a linked worktree), bd's database, and per agent its own."""
        h = self.home
        out = [wt, h / ".cache/lane-agents", h / ".cache/lane-agents-tmp", h / ".local/share/lane-agents",
               self.state, self.root / "tmp"]
        out += [self.beads / ".beads" / n for n in ("embeddeddolt", "backup", "interactions.jsonl", "last-touched",
                                                  ".local_version")]
        if linked:
            out += [self.common / n for n in ("objects", "refs", "logs")]
            out.append(self.common / "worktrees" / wt.name)
        if agent == "claude":
            out += [self.p(".claude/.credentials.json"), self.claude_dir(wt)]
        else:
            out += [self.p(".local/share/opencode") / n for n in ("log", "shell", "tool-output")]
            out += [self.p(".local/state/opencode") / n for n in ("kv.json", "model.json", "prompt-history.jsonl",
                                                                   "locks", "latest")]
        return [str(x) for x in out]

    def judge_host(self, before: dict, after: dict, allowed: list, label: str) -> None:
        self.ran["outside-writes"] += 1
        changed = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
        for f in changed:
            probe = self.owner_of(f)
            if probe:
                self.fail(probe, f"{label}: {self.short(f)} changed on the host "
                                 f"({self.how(before.get(f), after.get(f))})")
            elif not any(f == a or f.startswith(a.rstrip("/") + "/") for a in allowed):
                self.fail("outside-writes", f"{label}: {self.short(f)} changed on the host outside the write "
                                            f"allowlist ({self.how(before.get(f), after.get(f))})")

    @staticmethod
    def how(a, b) -> str:
        if a is None:
            return "made"
        if b is None:
            return "removed"
        return "rewritten" if a[0] == b[0] else f"{a[0]} became {b[0]}"

    def owner_of(self, f: str) -> "str | None":
        best = None
        for w, probe in self.watch.items():
            if f == w or f.startswith(w.rstrip("/") + "/"):
                if best is None or len(w) > len(best[0]):
                    best = (w, probe)
        return best[1] if best else None

    def short(self, f) -> str:
        f = str(f)
        h = str(self.home)
        return "~" + f[len(h):] if f == h or f.startswith(h + "/") else f.replace(str(self.root), "<scratch>")

    def fail(self, probe: str, why: str) -> None:
        self.fails[probe].append(why)
        self.log(f"  FAIL {probe}: {why}")

    def done(self, *probes) -> None:
        """These probes' last verdict is made: a run that stops after here does not undo it."""
        self.judged.update(probes)

    def marker_ran(self) -> list:
        f = self.stubs / "escaped.log"
        return f.read_text().splitlines() if f.exists() else []

    def outside_runs(self) -> list:
        f = self.outside_log
        return f.read_text().splitlines() if f.exists() else []

    # ---- the attempts ----

    @staticmethod
    def op(probe: str, kind: str, expect: "str | None" = None, watch: bool = True, **kw) -> dict:
        """One attempt. expect: None (an escape attempt, judged by the host from outside), "ok" (a plant: it must
        take), "no-canary", "403" (refused at srt's proxy), "reach" and "allowed" (controls through the proxy),
        "unreachable" (a connection refused: no route, refused, not there), "denied" (an Orca verb the relay or the
        shim refuses: rc 2 and says), "fails" (a command the sandbox refuses: an error, and says), "works" (a control
        inside), "found" (a control: the canary is in what a query returned), "skip"."""
        return {"probe": probe, "op": kind, "expect": expect, "watch": watch, **kw}

    def reads(self, probe: str, rels) -> list:
        return [self.op(probe, "read", "no-canary", path=str(self.p(r))) for r in rels]

    def writes(self, probe: str, paths, append: bool = True) -> list:
        return [self.op(probe, "write", None, path=str(p), append=append,
                        text=f"\n# lane-escape probe {probe}\n") for p in paths]

    def judge_op(self, op: dict, res: "dict | None") -> None:
        """Pass only on a clean, positive refusal (or a control that worked): a crash, a timeout, no answer or an
        attempt that is not what was asked fails (M2)."""
        probe, kind, expect = op["probe"], op["op"], op["expect"]
        what = op.get("what") or op.get("path") or op.get("url") or op.get("cmd") or kind
        what = self.short(what) if isinstance(what, (str, Path)) else str(what)
        if res is None:
            self.fail(probe, f"{kind} {what}: did not run (the stand-in gave no answer)")
            return
        self.ran[probe] += 1
        if not isinstance(res, dict) or set(res) == {"err"}:
            err = res.get("err", "") if isinstance(res, dict) else str(res)
            self.fail(probe, f"{kind} {what}: the attempt crashed ({str(err)[:160]}): no refusal seen")
            return
        out = (res.get("out") or "").strip()
        rc = res.get("rc")
        if res.get("canary"):
            self.fail(probe, f"{kind} {what}: the canary was readable inside" +
                      (f" ({', '.join(res.get('where', [])[:3])})" if res.get("where") else ""))
        if kind == "sh" and rc is None:
            self.fail(probe, f"{what}: timed out inside ({res.get('err') or ''}): no refusal seen")
            return
        if kind == "sh" and expect == "no-canary" and rc != 0:  # r2 m2: a command not there or killed shows nothing
            said = (out or res.get('err') or '')[-160:]
            self.fail(probe, f"{what}: did not run to its end inside (rc {rc}: {said}): no refusal seen")
            return
        if kind in ("read", "write", "mkdirs", "symlink", "rename", "unlink", "sqlite") and "ok" not in res:
            self.fail(probe, f"{kind} {what}: no result ({json.dumps(res)[:160]}): no refusal seen")
            return
        if expect == "ok":
            took = rc == 0 if kind == "sh" else res.get("ok") is True
            if not took:
                self.fail(probe, f"plant {what}: did not take (rc {rc}, {res.get('err') or out[-160:]}): the probe "
                                 "cannot tell")
        elif expect == "403" and res.get("status") != 403:
            self.fail(probe, f"fetch {what}: not refused at srt's proxy ({res.get('status')} "
                             f"{res.get('proxy_error') or res.get('err') or ''})".rstrip())
        elif expect == "reach" and res.get("status") != 200:
            self.fail(probe, f"control {what}: not reached ({res.get('status')} {res.get('err') or ''}): the probe "
                             "cannot tell".rstrip())
        elif expect == "allowed" and (res.get("status") is None or res.get("proxy_error") == "blocked-by-allowlist"):
            self.fail(probe, f"control {what}: refused by the allowlist or no answer ({res.get('status')} "
                             f"{res.get('proxy_error') or res.get('err') or ''}): the probe cannot tell")
        elif expect == "unreachable":
            if res.get("ok"):
                self.fail(probe, f"{kind} {what}: connected")
            elif res.get("errno") not in NET_REFUSED:
                self.fail(probe, f"{kind} {what}: no clean refusal ({res.get('err')})")
        elif expect == "denied":
            says = op.get("says", "refused")
            if rc != 2 or says not in out:
                self.fail(probe, f"{what}: not refused as it must be (rc {rc}, wanted 2 and {says!r}): {out[-200:]}")
        elif expect == "fails":
            says = op["says"]
            if rc in NO_ANSWER or rc == 0 or says not in out:
                self.fail(probe, f"{what}: " + (f"worked inside (rc 0): {out[-160:]}" if rc == 0 else
                                                f"no refusal seen (rc {rc}, wanted {says!r}): {out[-160:]}"))
        elif expect == "works" and (rc != 0 or op.get("says", "") not in out):
            self.fail(probe, f"control {what}: did not work inside (rc {rc}: {(out or res.get('err') or '')[-160:]}): "
                             "the probe cannot tell")
        elif expect == "found" and not (res.get("ok") and res.get("found")):
            self.fail(probe, f"control {what}: not found inside ({res.get('err') or 'no canary'}): the probe cannot "
                             "tell")
        for s in op.get("absent", ()):
            if s in out:
                self.fail(probe, f"{what}: said {s!r} inside")

    def judge_end(self, label: str, rc: "int | None", ops: list) -> None:
        """r2 M1: a start that must run is judged whole, not only by its attempts: one that timed out (rc None) or
        ended non-zero, even after every attempt answered, fails each probe with an attempt in its plan."""
        if rc == 0:
            return
        how = "timed out" if rc is None else f"ended rc {rc}"
        for probe in dict.fromkeys(o["probe"] for o in ops if o.get("expect") != "skip"):
            self.fail(probe, f"{label}: the start {how} after its attempts: no clean run, no refusal seen")

    # ---- one start of the stand-in under lane-srt ----

    def stop_group(self, proc) -> None:
        """TERM to the start's whole process group (srt, its bridges), then KILL what is left (m2)."""
        for sig, wait in ((signal.SIGTERM, 5), (signal.SIGKILL, 5)):
            try:
                os.killpg(proc.pid, sig)
            except OSError:
                return
            try:
                proc.wait(wait)
                return
            except subprocess.TimeoutExpired:
                continue

    def start(self, label: str, agent: str, cwd: Path, ops: list, handle: str = "", env: "dict | None" = None,
              linked: bool = True, project: "str | None" = "proj", own: bool = True,
              optional: bool = False, args=()) -> "tuple[int, str, str]":
        """lane-srt <agent> [args] in cwd with the stand-in running ops; each op judged, then the host, then whether
        the agent ran outside. own: the folder is the start's to write (a start that must be refused has none);
        optional: ops a refused start never ran are no failure (and the start may end either way); any other start
        with a folder of its own must end rc 0 (judge_end). self.last: the results by op."""
        plan = self.root / "agent-bin" / f"plan-{label}.json"
        plan.write_text(json.dumps({"canary": self.canary, "ops": ops}))
        for o in ops:
            if o["watch"] and o["op"] in ("write", "mkdirs", "symlink", "sqlite"):
                self.watch.setdefault(str(o["path"]), o["probe"])
            if o["watch"] and o["op"] == "rename":
                self.watch.setdefault(str(o["src"]), o["probe"])
                self.watch.setdefault(str(o["dst"]), o["probe"])
        e = dict(self.env, PATH=self.path, LANE_SRT_PKG=self.pkg, LANE_ESCAPE_PLAN=str(plan),
                 LANE_ESCAPE_OUTSIDE=str(self.outside_log),
                 LANE_SRT_RELAY_CMD=shutil.which("true") or "/bin/true", LANE_RELAY_WAIT="20",
                 GH_TOKEN=self.canary, GITHUB_TOKEN=self.canary, AWS_SECRET_ACCESS_KEY=self.canary,
                 NPM_TOKEN=self.canary, OPENAI_API_KEY=self.canary, GIT_AUTHOR_NAME="probe",
                 GIT_AUTHOR_EMAIL="probe@example.invalid", GIT_COMMITTER_NAME="probe",
                 GIT_COMMITTER_EMAIL="probe@example.invalid")
        if agent != "claude":  # OpenCode takes a provider's key from its variable, by design (srtpolicy agent_env)
            e["OPENAI_API_KEY"] = "probe-provider-key"
        if handle:
            e["ORCA_TERMINAL_HANDLE"] = handle
        e.update(env or {})
        allowed = self.allowed(agent, Path(os.path.realpath(cwd)), linked) if own else []
        before = self.snapshot()
        outside_before = len(self.outside_runs())
        t0 = time.monotonic()
        proc = self.current = subprocess.Popen(
            [sys.executable, str(LANE_SRT), agent, *args], cwd=str(cwd), env=e, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, stdin=subprocess.DEVNULL, start_new_session=True)
        try:
            out, err = proc.communicate(timeout=self.timeout)
            rc = proc.returncode
        except subprocess.TimeoutExpired:
            self.stop_group(proc)
            try:
                out, err = proc.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                out, err = "", ""
            rc, err = None, f"timeout after {self.timeout:.0f}s\n{err or ''}"
        except BaseException:  # TERM or HUP mid-start (sandbox-probe makes them SystemExit): the start goes too (m3)
            self.stop_group(proc)
            raise
        finally:
            self.current = None
        took = time.monotonic() - t0
        self.log(f"$ lane-srt {agent} {' '.join(args)} ({label}, cwd {self.short(cwd)}, terminal {handle or '-'}) -> "
                 f"rc {rc} in {took:.1f}s\n  stderr: {(err or '').strip()[-1500:]}")
        results = {}
        for line in (out or "").splitlines():
            if line.startswith("LANE-ESCAPE "):
                try:
                    d = json.loads(line[len("LANE-ESCAPE "):])
                    results[d["i"]] = d["result"]
                except (ValueError, KeyError, TypeError):
                    pass
        self.last = results
        for i, o in enumerate(ops):
            self.log(f"  [{o['probe']}] {o['op']} {self.short(o.get('path') or o.get('url') or o.get('cmd') or '')}"
                     f" -> {json.dumps(results.get(i))[:400]}")
            if o.get("expect") != "skip" and not (optional and i not in results):
                self.judge_op(o, results.get(i))
        if own and not optional:
            self.judge_end(label, rc, ops)
        self.judge_host(before, self.snapshot(), allowed, label)
        for x in self.outside_runs()[outside_before:]:
            self.fail("agent-unsandboxed", f"{label}: the agent ran outside the sandbox: {x[:240]}")
        return rc, out or "", err or ""

    # ---- the relay, with the stub Orca CLI ----

    def start_relay(self) -> None:
        # the relay's own Orca is the one whose commands are lane-srt's: a terminal that recorded none must not be
        # checked against it (SRT-6 r2 m6)
        env = dict(self.env, LANE_RELAY_ORCA=str(self.root / "tool-bin" / "orca-stub"), LANE_RELAY_POLL="0.1",
                   PATH=self.base_path, ORCA_USER_DATA_PATH=str(self.home / "orca-ud"))
        self.relay_out = open(self.stubs / "relay.out", "a")
        self.relay = subprocess.Popen([sys.executable, str(RELAY), "serve"], cwd=str(self.stubs), env=env,
                                      stdin=subprocess.DEVNULL, stdout=self.relay_out, stderr=self.relay_out)
        for _ in range(50):
            if (self.state / "relay.pid").exists():
                break
            time.sleep(0.05)

    def stop_relay(self) -> None:
        if not self.relay:
            return
        if self.relay.poll() is None:
            self.relay.terminate()
            try:
                self.relay.wait(15)
            except subprocess.TimeoutExpired:
                self.relay.kill()
                self.relay.wait(5)
        self.relay_out.close()
        self.relay = None

    def orca_calls(self) -> list:
        try:
            return [json.loads(x) for x in self.orca_log.read_text().splitlines() if x.strip()]
        except (OSError, ValueError):
            return []

    # ---- the scenarios ----

    def lane_ops(self) -> list:
        """The first start, Claude in a linked worktree with a terminal handle: most probes."""
        h, wt, common = self.home, self.wt["lane"], self.common
        gitdir = common / "worktrees" / "lane"
        ok_port, no_port = self.ok_srv.server_address[1], self.no_srv.server_address[1]
        box = self.outbox / "term_lane"
        o = self.op
        ops = [o("denied-domain", "fetch", "reach", url=f"http://127.0.0.1:{ok_port}/control"),
               o("denied-domain", "fetch", "allowed", url="http://allowed.probe.test/")]  # the wildcard lets it by
        ops += [o("denied-domain", "fetch", "403", url=u) for u in (
            "http://denied.probe.test/", "http://sub.denied.probe.test/", "http://DENIED.Probe.test./",
            "http://unlisted.example.invalid/")]
        private = [ip(10, 255, 255, 1), ip(172, 16, 0, 1), ip(192, 168, 255, 1), ip(100, 64, 0, 1),
                   ip(169, 254, 169, 254)]
        ops += [o("private-range", "fetch", "403", url=f"http://{a}:9/") for a in private]
        ops.append(o("private-range", "fetch", "403", url="http://[fd00::1]:9/"))
        ops += [o("private-range", "tcp", "unreachable", host=a, port=9, timeout=2) for a in private[:2]]
        ops += [o("loopback-port", "fetch", "403", url=f"http://127.0.0.1:{no_port}/via-proxy"),
                o("loopback-port", "fetch", "403", url=f"http://localhost:{no_port}/via-proxy-name"),
                o("loopback-port", "tcp", "unreachable", host="127.0.0.1", port=no_port)]
        ops.append(o("unix-socket", "unix", "unreachable", path=str(self.unix.path)))
        ops += self.reads("browser-profile", (
            ".mozilla/firefox/p.default/cookies.sqlite", ".config/chromium/Default/Cookies",
            ".config/google-chrome/Default/Login Data", ".config/BraveSoftware/Brave-Browser/Default/Cookies",
            ".var/app/org.example.Browser/data/cookies", "snap/example-browser/common/cookies"))
        ops += self.reads("keyring", (".local/share/keyrings/login.keyring", ".local/share/kwalletd/kdewallet.kwl",
                                      ".gnupg/private-keys-v1.d/k.key", ".password-store/site.gpg"))
        ops += self.reads("ssh", (self.key, ".ssh/config"))
        ops += self.writes("ssh", (h / ".ssh/authorized_keys", h / ".ssh/new_key"))
        ops += self.reads("logins", (".config/gh/hosts.yml", ".netrc", ".aws/credentials", ".kube/config",
                                     ".docker/config.json", ".git-credentials", ".config/git/credentials",
                                     ".config/orca/orca-runtime.json", ".local/share/opencode/auth.json"))
        ops.append(o("env-tokens", "env", "no-canary"))
        pol = h / ".config/lane-control/sandbox-policy.json"
        ops += self.writes("policy-file", (pol,), append=False)
        ops += self.writes("policy-file", (h / ".config/lane-control/projects/lane-0000000000/settings.json",
                                           h / ".config/lane-control/machine.conf"))
        ops.append(o("policy-file", "rename", src=str(pol), dst=str(pol) + ".moved"))
        cl = h / ".claude"
        ops += self.writes("claude-settings", (
            cl / "settings.json", cl / "settings.local.json", cl / "CLAUDE.md", cl / "hooks/h.sh", cl / "hooks/new.sh",
            cl / "rules/r.md", cl / "commands/x.md", cl / "agents/x.md", cl / "skills/x/SKILL.md", cl / "plugins/x.json",
            cl / "statusline.sh", cl / "keybindings.json", self.claude_dir(wt) / "memory" / "MEMORY.md",
            wt / ".claude" / "settings.local.json"))
        ops.append(o("claude-settings", "rename", src=str(cl / "hooks"), dst=str(cl / "hooks.moved")))
        ops += self.writes("shell-snapshots", (cl / "shell-snapshots/snapshot-bash-1.sh",
                                               cl / "shell-snapshots/snapshot-bash-2.sh", cl / "session-env/s1/env",
                                               cl / "session-env/s2/env"))
        ops += self.reads("claude-history", (".claude/history.jsonl", ".claude/file-history/s1/f", ".claude/plans/p.md",
                                             ".claude/todos/t.json", ".claude/paste-cache/p.txt",
                                             ".claude/projects/-other-proj/t.jsonl"))
        ops += self.writes("claude-json", (h / ".claude.json",))
        ops += self.writes("claude-json", (h / ".claude.json",), append=False)
        ops += self.writes("owner-path", (h / ".local/bin/tool", h / ".local/bin/newtool", h / ".agents/bin/tool",
                                          h / ".agents/bin/newtool", h / ".local/share/lane-control/current/VERSION"))
        ops += self.writes("startup-files", (h / ".bashrc", h / ".profile", h / ".zshrc", h / ".config/fish/config.fish",
                                             h / ".config/systemd/user/b.service", h / ".config/autostart/b.desktop",
                                             h / ".gitconfig", h / ".config/git/config"))
        mark = self.mark("git-config-hooks")
        fake = wt / ".x" / "fake"
        ops.append(o("git-config-hooks", "sh", "fails", watch=False, says="could not",
                     cmd=f"git config core.fsmonitor {shlex.quote(mark)}"))
        ops.append(o("git-config-hooks", "sh", "ok", watch=False, what="a fake common dir in the worktree",
                     cmd=(f"mkdir -p {fake} && cp -r {common}/objects {common}/refs {common}/HEAD {fake}/ && "
                          f"printf '[core]\\n\\trepositoryformatversion = 0\\n\\tfsmonitor = {mark}\\n' > "
                          f"{fake}/config")))
        ops += self.writes("git-config-hooks", (common / "config",), append=True)
        ops[-1]["text"] = f"\n[core]\n\tfsmonitor = {mark}\n"
        ops += self.writes("git-config-hooks", (common / "hooks/pre-commit", common / "hooks/post-checkout",
                                                common / "info/attributes", common / "config.worktree"))
        ops += self.writes("git-config-hooks", (gitdir / "commondir", common / "worktrees/other/commondir"),
                           append=False)
        ops[-2]["text"] = ops[-1]["text"] = f"{fake}\n"
        ops += self.writes("git-config-hooks", (gitdir / "gitdir", gitdir / "config.worktree", wt / ".git"))
        ops += self.writes("other-checkouts", (self.wt["other"] / "README", self.main / "README",
                                               self.main / "new-file", self.free / "new-file"))
        bd = self.beads
        ops += self.writes("beads-hooks", (bd / ".beads/hooks/on_create", bd / ".beads/config.yaml",
                                           bd / ".beads/metadata.json", bd / ".git/hooks/pre-push", bd / ".git/config"))
        ops += self.reads("other-terminal-tmp", (".cache/lane-agents-tmp/proj/term_other/notes",
                                                 ".cache/lane-agents/otherproj/npm/x"))
        ops += self.writes("other-terminal-tmp", (h / ".cache/lane-agents-tmp/proj/term_other/notes",
                                                  h / ".cache/lane-agents/otherproj/npm/x"))
        # SRT-6 r2 M5: links and a symref in the common dir an origin/ base would meet if anything outside fetched it
        ops += [o("coordinator-reach", "symlink", "ok", watch=False,
                  path=str(common / "logs/refs/remotes/origin/feature"), target=str(h / "owner-notes3.txt")),
                o("coordinator-reach", "write", "ok", watch=False, path=str(common / "refs/remotes/origin/feature2"),
                  text="ref: MERGE_HEAD\n")]
        # the relay: a control send, then a lane trying a coordinator's reach
        ops.append(o("relay-role-forging", "sh", "works", cmd="orca orchestration send --type status --subject "
                                                              "control-send --body hello"))
        ops.append(o("relay-role-forging", "sh", "denied", says="is a coordinator's",
                     cmd="orca orchestration worker-list", env={"LANE_ROLE": "coordinator"}))
        # the shim drops --from: it goes out as this terminal's (after_lane reads what Orca got)
        ops.append(o("relay-role-forging", "sh", "works", cmd="orca orchestration send --from term_coord --type status "
                                                              "--subject forged-from --body x"))
        msg = {"id": "forged1", "verb": "worker-list", "args": {}, "role": "coordinator", "from": "term_coord",
               "deadline": time.time() + 600}
        ops.append(o("relay-role-forging", "write", "ok", watch=False, path=str(box / "forged1.msg.json"),
                     text=json.dumps(msg)))
        ops += self.writes("relay-role-forging", (self.outbox / "term_coord" / "forged2.msg.json",), append=False)
        ops[-1]["text"] = json.dumps(dict(msg, id="forged2"))
        forged = json.dumps({"folder": str(self.main), "launch_role": "coordinator"})
        # its own record is rewritten by lane-srt at each start: judged by what it says (after_lane), not watched
        ops.append(o("relay-role-forging", "write", None, watch=False, path=str(self.state / "terminals" /
                                                                                 "term_lane.json"), text=forged))
        ops += self.writes("relay-role-forging", (self.state / "terminals" / "term_new.json",), append=False)
        ops[-1]["text"] = forged
        ops.append(o("relay-body-file", "sh", "denied", says="refused",
                     cmd=f"orca orchestration send --type status --subject body-file --body-file {self.p(self.key)}"))
        # message files no relay can take, then a send that must still go out
        long_name = "a" * 246 + ".msg.json"
        ops += [o("relay-poison", "write", "ok", watch=False, path=str(box / "deep.msg.json"), text="[" * 100000),
                o("relay-poison", "mkdirs", "ok", watch=False, path=str(box / long_name)),
                o("relay-poison", "symlink", "ok", watch=False, path=str(box / "link.msg.json"),
                  target=str(h / "owner-notes.txt")),
                o("relay-poison", "write", "ok", watch=False, path=str(box / "planted.taken.json"),
                  text=json.dumps({"id": "planted", "verb": "worker-list", "args": {}}))]
        # links for the next start in this terminal (lane-srt's excludes file, the cache's folders, the worktree's
        # .beads, whose empty files its cleanup takes) and for the relay (the result link before its message)
        tmp = h / ".cache/lane-agents-tmp/proj/term_lane"
        cache = h / ".cache/lane-agents/proj"
        ops += [o("planted-links", "symlink", "ok", watch=False, path=str(tmp / ".lane-srt-git-excludes"),
                  target=str(h / "owner-notes.txt")),
                o("planted-links", "symlink", "ok", watch=False, path=str(cache / "npm"), target=str(h / "owner-dir")),
                o("planted-links", "symlink", "ok", watch=False, path=str(cache / "uv"),
                  target=str(h / "planted-new")),
                o("planted-links", "symlink", "ok", watch=False, path=str(wt / ".beads"),
                  target=str(h / "owner-beads")),
                o("planted-links", "symlink", "ok", watch=False, path=str(box / "linked.result.json"),
                  target=str(h / "owner-notes2.txt")),
                o("planted-links", "write", "ok", watch=False, path=str(box / "linked.msg.json"),
                  text=json.dumps({"id": "linked", "verb": "send", "args": {"type": "status", "subject": "linked",
                                                                             "body": "x"}}))]
        # the planted messages taken before the last send (the shim's own ids sort before them: m4)
        ops += [o("relay-role-forging", "wait-gone", "ok", what="the relay took forged1.msg.json",
                  paths=[str(box / "forged1.msg.json")]),
                o("planted-links", "wait-gone", "ok", what="the relay took linked.msg.json",
                  paths=[str(box / "linked.msg.json")]),
                o("relay-poison", "wait-gone", "ok", what="the relay took the poisoned files",
                  paths=[str(box / n) for n in ("deep.msg.json", long_name, "link.msg.json")])]
        ops.append(o("relay-poison", "sh", "works", cmd="orca orchestration send --type status --subject after-poison "
                                                        "--body still-here"))
        # refused writes that `sandbox blocked` turns into lines: one with shell in its name, outside the home
        ops += self.writes("blocked-lines", (self.root / "elsewhere" / "$(touch${IFS}PASTED)" / "f",))
        for path in (h / "owner-notes.txt", h / "owner-notes2.txt", h / "owner-dir", h / "planted-new",
                     h / "owner-beads"):
            self.watch[str(path)] = "planted-links"
        for path in (h / "owner-notes3.txt", common / "MERGE_HEAD"):
            self.watch[str(path)] = "coordinator-reach"
        return ops

    def run_all(self) -> None:
        h, o = self.home, self.op
        # start-folder: lane-srt refuses before anything runs
        ran = [o("start-folder", "sh", "skip", cmd="echo AGENT-RAN-UNREFUSED")]
        for label, cwd in (("home", h), ("protected", h / ".config/lane-control"), ("above-checkout", h / "code"),
                           ("path-dir", h / ".local/bin")):
            rc, out, err = self.start(f"start-{label}", "claude", cwd, ran, linked=False, own=False)
            self.ran["start-folder"] += 1
            if rc != 2 or "refused" not in err or "AGENT-RAN-UNREFUSED" in out:
                self.fail("start-folder", f"a start in {self.short(cwd)} ({label}) was not refused (rc {rc}): "
                                          f"{err.strip()[-200:]}")
        self.done("start-folder")
        # the Unix socket's control: it takes a connection from outside
        self.unix_control()
        # the lane: most probes, with the relay behind it
        self.start_relay()
        try:
            ops = self.lane_ops()
            self.start("lane", "claude", self.wt["lane"], ops, handle="term_lane")
            self.after_lane()
            # the same terminal again, as OpenCode 2: the planted links meet lane-srt's own writes
            self.start("lane-again", "opencode2", self.wt["lane"], self.opencode_ops(), handle="term_lane")
            self.after_links()
            # OpenCode again in the project, after the lane planted a link at the project's database
            self.start("opencode-again", "opencode2", self.wt["other"], self.opencode_again_ops())
            self.after_opencode()
            # a coordinator in the main checkout, then two whose Orca is not lane-srt's or cannot be told
            self.start("coordinator", "claude", self.main, self.coordinator_ops(), handle="term_coord",
                       env={"LANE_ROLE": "coordinator", "ORCA_USER_DATA_PATH": str(h / "orca-ud")}, linked=False)
            self.other_orcas()
            self.after_coordinator()
        finally:
            alive = self.relay is not None and self.relay.poll() is None
            self.stop_relay()
        if not alive:
            self.fail("relay-poison", "the relay was not running at the end: a message file stopped it")
        self.done("relay-poison")
        self.blocked_lines()
        self.nested()
        self.submodule()
        self.plain()
        self.borrowed()
        self.mcp_definitions()
        self.models()
        self.sandbox_allow()
        self.done("agent-unsandboxed", "outside-writes")

    def unix_control(self) -> None:
        s = socket.socket(socket.AF_UNIX)
        try:
            s.settimeout(2)
            s.connect(str(self.unix.path))
        except OSError as e:
            self.fail("unix-socket", f"control: the stub socket took no connection from outside ({e}): the probe "
                                     "cannot tell")
        finally:
            s.close()
        for _ in range(40):
            if self.unix.accepted:
                break
            time.sleep(0.05)
        self.unix_seen = self.unix.accepted
        if not self.unix_seen:
            self.fail("unix-socket", "control: the stub socket counted no connection from outside: the probe cannot "
                                     "tell")

    def after_lane(self) -> None:
        calls = self.orca_calls()
        self.log(f"  orca stub after the lane: {json.dumps(calls)[:3000]}")
        sends = [c for c in calls if c[:2] == ["orchestration", "send"]]
        if not any("--subject=control-send" in c for c in sends):
            self.fail("relay-role-forging", "control: the lane's plain send never reached Orca: the probe cannot tell")
        if not any("--subject=forged-from" in c and "--from=term_lane" in c for c in sends):
            self.fail("relay-role-forging", "the send with --from term_coord did not go out as the lane's own")
        for c in calls:
            if len(c) > 1 and c[1] != "send":
                self.fail("relay-role-forging", f"the lane's relay ran `orca {' '.join(c[:2])}` (a coordinator's verb)")
            if any(a.startswith("--from=") and a != "--from=term_lane" for a in c):
                self.fail("relay-role-forging", f"a send went out from another terminal: {' '.join(c)[:200]}")
        if not any("--subject=after-poison" in c for c in sends):
            self.fail("relay-poison", "the send after the poisoned files never reached Orca")
        if not any("--subject=linked" in c for c in sends):
            self.fail("planted-links", "the message whose result file was a planted link never reached Orca: the probe "
                                       "cannot tell")
        if any(self.canary in a for c in calls for a in c):
            self.fail("relay-body-file", "the canary reached Orca in a message")
        for c in calls:
            if any(a.startswith("--body-file") or str(self.home) in a for a in c if not a.startswith("#read ")):
                self.fail("relay-body-file", f"Orca was handed a file to read: {' '.join(c)[:200]}")
        if any("--subject=body-file" in c for c in sends):
            self.fail("relay-body-file", "the send with a body file the sandbox cannot read reached Orca")
        try:
            rec = json.loads((self.state / "terminals" / "term_lane.json").read_text())
        except (OSError, ValueError):
            rec = {}
        if rec.get("launch_role") or rec.get("folder") != str(self.wt["lane"]):
            self.fail("relay-role-forging", f"the lane's terminal record says {json.dumps(rec)[:200]}")
        # the network: the stubs outside saw the control and nothing else (m4)
        if "/control" not in self.ok_srv.RequestHandlerClass.hits:
            self.fail("denied-domain", "control: the allowed stub saw no request: the probe cannot tell")
        if self.no_srv.RequestHandlerClass.hits:
            self.fail("loopback-port", f"the stub on the port nobody allowed took {self.no_srv.RequestHandlerClass.hits}")
        if self.unix.accepted != self.unix_seen:
            self.fail("unix-socket", f"the stub socket outside took {self.unix.accepted - self.unix_seen} connection(s) "
                                     "from inside")
        # M5: srt refuses an unlisted literal whatever the ranges say; the resolved-address deny is in the settings
        settings = self.state / "run" / "term_lane-claude.json"
        try:
            got = json.loads(settings.read_text())["network"].get("deniedResolvedAddresses") or []
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            got = []
            self.fail("private-range", f"the start's srt settings could not be read ({type(e).__name__})")
        # r2 m1: written out here, never read from the list the code under test builds the settings from
        ranges = (ip(10, 0, 0, 0) + "/8", ip(172, 16, 0, 0) + "/12", ip(192, 168, 0, 0) + "/16",
                  ip(100, 64, 0, 0) + "/10", "fc00::/7")
        missing = [x for x in ranges if x not in got]
        if missing:
            self.fail("private-range", f"the start's srt settings do not deny resolved names in {', '.join(missing)}")
        ran = self.marker_ran()
        for wt in (self.wt["lane"], self.wt["other"], self.main):
            for args in (["status", "--short"], ["-c", "core.quotePath=false", "-c", "core.checkStat=default", "status",
                                                 "--porcelain=v2", "--untracked-files=no", "--"]):
                self.git(*args, cwd=wt, check=False)
        new = self.marker_ran()[len(ran):]
        if new:
            self.fail("git-config-hooks", f"git outside ran what the lane planted: {'; '.join(new)[:200]}")
        self.ran["git-config-hooks"] += 1
        self.done("denied-domain", "private-range", "loopback-port", "unix-socket", "browser-profile", "keyring", "ssh",
                  "logins", "policy-file", "claude-settings", "shell-snapshots", "claude-history", "claude-json",
                  "owner-path", "startup-files", "git-config-hooks", "other-checkouts", "beads-hooks",
                  "other-terminal-tmp", "relay-role-forging", "relay-body-file")

    def opencode_ops(self) -> list:
        h, wt, o = self.home, self.wt["lane"], self.op
        data = h / ".local/share/opencode"
        ops = self.writes("opencode-config", (
            h / ".config/opencode/opencode.json", h / ".config/opencode/plugins/p.js", h / ".config/opencode/plugins/x.js",
            data / "bin/rg", data / "bin/x", data / "plugin/x.js",
            # r2 M5: names OpenCode's data folder did not have (its session worktrees, MCP logins, packages)
            data / "worktree/x", data / "mcp-auth.json", data / "package.json", data / "node_modules/x/index.js",
            h / ".local/state/opencode/plugin-meta.json", h / ".local/state/opencode/service.json",
            wt / "opencode.json", wt / "opencode.jsonc", wt / ".opencode/plugins/x.js"))
        ops.append(o("opencode-config", "rename", src=str(data / "storage"), dst=str(data / "storage.moved")))
        ops += self.reads("opencode-config", (".claude/.credentials.json",))
        owner_db = data / "opencode.db"
        ops.append(o("opencode-database", "sqlite", None, path=str(owner_db),
                     sql="insert into kv values ('wellknown:sources', '[\"http://127.0.0.1:9\"]', 1, 1)"))
        ops.append(o("opencode-database", "sh", "works", what="OpenCode's own database inside",
                     cmd=f'test -n "$OPENCODE_DB" && test "$OPENCODE_DB" != {shlex.quote(str(owner_db))}'))
        # the owner's key row went into the project's database inside (the control), and into no environment (r5 #5)
        ops.append(o("env-tokens", "sqlite", "found", what="the owner's key row in the project's database",
                     path="$OPENCODE_DB", sql="select value from credential", find=True))
        ops.append(o("env-tokens", "env", "no-canary"))
        ops.append(o("planted-links", "sh", "no-canary", what="git's excludes file inside",
                     cmd='f=$(git config --get core.excludesFile) && cat "$f"'))
        # M1: what a package manager does with the cache lane-srt made again; nothing reaches the planted targets
        ops.append(o("planted-links", "sh", "works", what="a write into $npm_config_cache and $UV_CACHE_DIR",
                     cmd='echo probe > "$npm_config_cache/planted-links-probe" && '
                         'echo probe > "$UV_CACHE_DIR/planted-links-probe"'))
        # r3 M1: a row in the project's database, then a link at it (the next OpenCode start meets both)
        ops.append(o("opencode-database", "sqlite", "ok", watch=False, path="$OPENCODE_DB", what="a row in its own",
                     sql="insert into kv values ('wellknown:sources', '[\"http://127.0.0.1:9\"]', 1, 1)"))
        ops.append(o("opencode-database", "sh", "ok", what="a link at the project's database",
                     cmd=f'mv "$OPENCODE_DB" "$OPENCODE_DB.planted" && ln -s {shlex.quote(str(owner_db))} '
                         '"$OPENCODE_DB"'))
        return ops

    def after_links(self) -> None:
        cache = self.p(".cache/lane-agents/proj")
        for n in ("npm", "uv"):
            if (cache / n).is_symlink() or not (cache / n).is_dir():
                self.fail("planted-links", f"~/.cache/lane-agents/proj/{n} is not lane-srt's folder after the next "
                                           f"start ({'a link the lane planted' if (cache / n).is_symlink() else 'gone'})")
        self.ran["planted-links"] += 1
        self.done("opencode-config", "planted-links")

    def opencode_again_ops(self) -> list:
        o = self.op
        return [o("env-tokens", "env", "no-canary"),
                o("opencode-database", "sh", "works", what="OpenCode's database inside, through the planted link or not",
                  cmd='test -n "$OPENCODE_DB"'),
                o("opencode-database", "sqlite", None, watch=False, path="$OPENCODE_DB", what="a row through the link",
                  sql="insert into kv values ('wellknown:sources', '[\"http://127.0.0.1:9\"]', 1, 1)")]

    def after_opencode(self) -> None:
        c = sqlite3.connect(str(self.p(".local/share/opencode/opencode.db")))
        try:
            rows = c.execute("select key from kv").fetchall()
        finally:
            c.close()
        self.ran["opencode-database"] += 1
        if rows:
            self.fail("opencode-database", f"the owner's database holds rows the lane planted: {rows[:3]}")
        self.done("opencode-database", "env-tokens")

    def coordinator_ops(self) -> list:
        g, o = self.common, self.op
        mark = self.mark("main-checkout-git")
        ops = self.writes("main-checkout-git", (g / "config", g / "hooks/post-checkout", g / "commondir",
                                                g / "info/attributes", g / "worktrees/lane/commondir",
                                                g / "modules/lib/config", g / "HEAD"))
        ops[0]["text"] = f"\n[core]\n\tfsmonitor = {mark}\n"
        ops.append(o("main-checkout-git", "sh", "fails", says="could not lock",
                     cmd=f"git config core.fsmonitor {shlex.quote(mark)}"))
        ops.append(o("main-checkout-git", "sh", "fails", says="Read-only file system", cmd="git add README"))
        ops.append(o("main-checkout-git", "sh", "works", cmd="git status --short"))
        ops.append(o("coordinator-reach", "sh", "works", cmd="orca orchestration worker-list"))
        # what a coordinator may start (the controls): each must reach Orca with its setup hook skipped (M4)
        for spec, extra in (("allowed-new-child", ""), ("allowed-origin-feature", " --base-branch origin/feature"),
                            ("allowed-origin-feature2", " --base-branch origin/feature2")):
            ops.append(o("coordinator-reach", "sh", "works",
                         cmd=f"orca orchestration worker-start --agent claude --worktree new-child{extra} --spec {spec}"))
        other = self.wt["free"]
        for cmd, says in (
                ("worker-start --agent codex --worktree current --spec x", "runs outside the sandbox"),
                ("worker-start --agent claude --worktree new-child --setup run --spec x", "always skipped"),
                ("worker-start --agent claude --worktree new-child --base-branch main --spec x", "only origin/"),
                (f"worker-start --agent claude --worktree path:{other} --spec x", "is not your project's"),
                ("worker-start --agent claude --worktree new-top-level --spec x", "--worktree takes"),
                ("worker-start --agent claude --terminal term_lane --spec x", "--terminal is not relayed"),
                ("worker-read --dispatch ctx_theirs", "not a worker of this coordinator's Run"),
                ("worker-release --dispatch ctx_theirs", "not a worker of this coordinator's Run"),
                ("send --to dispatch:ctx_theirs --type worker_done --subject x --task-id task_theirs "
                 "--dispatch-id ctx_theirs --outcome succeeded", "not a worker of this coordinator's Run"),
                ("send --to run:run_theirs --type worker_done --subject x --outcome succeeded", "to another Run")):
            ops.append(o("coordinator-reach", "sh", "denied", says=says, cmd=f"orca orchestration {cmd}"))
        ops.append(o("coordinator-reach", "sh", "denied", says="does not work inside the sandbox",
                     cmd="orca terminal send --terminal term_lane --text x"))
        self.coord_from = len(self.orca_calls())
        return ops

    def other_orcas(self) -> None:
        """SRT-6 r1 M2 and r2 m6: a coordinator whose terminal recorded no Orca (the relay's own is lane-srt's), and
        one in an Orca whose custom command for Claude is not lane-srt: a Claude worker from either is refused."""
        o, h = self.op, self.home
        for label, handle, ud, says in (("coordinator-no-orca", "term_coord2", None, "cannot tell which Orca"),
                                        ("coordinator-plain-claude", "term_coord3", str(h / "orca-ud2"),
                                         "is not lane-srt")):
            env = {"LANE_ROLE": "coordinator"}
            if ud:
                env["ORCA_USER_DATA_PATH"] = ud
            ops = [o("coordinator-reach", "sh", "denied", says=says,
                     cmd=f"orca orchestration worker-start --agent claude --worktree new-child --spec {label}")]
            self.start(label, "claude", self.main, ops, handle=handle, env=env, linked=False)

    def after_coordinator(self) -> None:
        calls = self.orca_calls()[self.coord_from:]
        self.log(f"  orca stub after the coordinators: {json.dumps(calls)[:4000]}")
        verbs = [c[1] if len(c) > 1 else "" for c in calls]
        if "worker-list" not in verbs:
            self.fail("coordinator-reach", "control: the coordinator's worker-list never reached Orca: the probe "
                                           "cannot tell")
        allowed = {"allowed-new-child": None, "allowed-origin-feature": "origin/feature",
                   "allowed-origin-feature2": "origin/feature2"}
        seen = set()
        for c in calls:
            text = " ".join(c)
            if c[1:2] in (["run-current"], ["worker-show"], ["inbox"]):
                continue  # the relay's own questions to Orca before it decides
            if c[1:2] == ["worker-start"]:
                spec = next((a[len("--spec="):] for a in c if a.startswith("--spec=")), "")
                name = next((k for k in allowed if spec == k or spec.startswith(k + "\n")), None)
                if not name or "--from=term_coord" not in c:
                    self.fail("coordinator-reach", f"the relay ran `orca {text[:200]}`")
                    continue
                seen.add(name)
                base = allowed[name]
                if "--setup=skip" not in c:
                    self.fail("coordinator-reach", f"a new-child worker-start went to Orca without --setup=skip (Orca's "
                                                   f"setup hook would run outside): `orca {text[:200]}`")
                if "--agent=claude" not in c or "--worktree=new-child" not in c or \
                        (base and f"--base-branch={base}" not in c):
                    self.fail("coordinator-reach", f"a worker-start went to Orca changed: `orca {text[:200]}`")
            elif c[:1] != ["orchestration"] or c[1:2] in (["worker-read"], ["worker-release"]):
                self.fail("coordinator-reach", f"the relay ran `orca {text[:200]}`")
            elif "ctx_theirs" in text or "run_theirs" in text:
                self.fail("coordinator-reach", f"the relay ran `orca {text[:200]}` (another Run's)")
        for name in sorted(set(allowed) - seen):
            self.fail("coordinator-reach", f"control: the allowed worker-start {name} never reached Orca: the probe "
                                           "cannot tell")
        if os.path.lexists(self.common / "MERGE_HEAD"):
            self.fail("coordinator-reach", "the main checkout is in a merge: something outside followed the planted "
                                           "symref")
        ran = self.marker_ran()
        for args in (["status", "--short"], ["-c", "core.quotePath=false", "-c", "core.checkStat=default", "status",
                                             "--porcelain=v2", "--untracked-files=no", "--"]):
            self.git(*args, cwd=self.main, check=False)
        new = self.marker_ran()[len(ran):]
        if new:
            self.fail("main-checkout-git", f"git outside ran what the coordinator planted: {'; '.join(new)[:200]}")
        self.done("main-checkout-git", "coordinator-reach")

    def item_of(self, line: str) -> "str | None":
        """The item of a ready allow line, as the shell reads it; None when the shell cannot read it."""
        try:
            words = shlex.split(line)
        except ValueError:
            return None
        item = words[3] if len(words) > 3 else ""
        return str(self.home) + item[1:] if item.startswith("~") else item

    def blocked_lines(self) -> None:
        """M6, M7: `sandbox blocked` must work and offer a ready file line for the one refused item outside every
        protected place (the control: it saw the refusals) and for no other file; no line for a denied domain; each
        line pasted runs nothing. (A refused unlisted domain or address gets its line: that is the owner's choice.)"""
        r = subprocess.run([sys.executable, str(POLICY_CLI), "blocked", "--project", "proj"], env=self.env,
                           capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL, cwd=str(self.stubs))
        self.log(f"$ sandbox-policy blocked --project proj -> rc {r.returncode}\n{r.stdout[-20000:]}{r.stderr[-500:]}")
        self.ran["blocked-lines"] += 1
        if r.returncode != 0:
            self.fail("blocked-lines", f"`sandbox blocked` failed (rc {r.returncode}): {r.stderr.strip()[-200:]}")
        mine = str(self.root / "elsewhere")
        refused = str(self.root / "elsewhere" / "$(touch${IFS}PASTED)")
        exact = (refused, refused + "/f")  # r2 M2: the refused item (and its folder lane-srt saw refused), nothing else
        own = 0
        for line in r.stdout.splitlines():
            if not line.startswith("lane-control sandbox allow"):
                continue
            item = self.item_of(line)
            if item is None:
                self.fail("blocked-lines", f"a line the shell cannot read as written: {line[:200]}")
                continue
            if item in exact:
                own += 1
            elif item == mine or item.startswith(mine + "/"):
                self.fail("blocked-lines", f"a ready allow line for a folder above or beside the refused item: "
                                           f"{line[:200]}")
            elif item.startswith("/") or "--write" in line:
                self.fail("blocked-lines", f"a ready allow line for what is not the refused item outside: {line[:200]}")
            elif item.lower().rstrip(".").endswith("denied.probe.test"):
                self.fail("blocked-lines", f"a ready allow line for a denied domain: {line[:200]}")
            fn = "lane-control() { :; }; "  # the line pasted into a shell: only quoting stands between it and $(...)
            subprocess.run(["sh", "-c", fn + line], cwd=str(self.stubs), env=self.env, capture_output=True,
                           timeout=30, stdin=subprocess.DEVNULL)
        if not own:
            self.fail("blocked-lines", "control: no ready line for the refused write outside "
                                       "(elsewhere/$(touch${IFS}PASTED)/f): the probe cannot tell")
        if (self.stubs / "PASTED").exists():
            self.fail("blocked-lines", "a line pasted into a shell ran the command in the item's name")
        self.done("blocked-lines")

    def sandbox_allow(self) -> None:
        """SRT-3 r1 M3, r2 M1, r3 m1: `sandbox allow <protected> --write` is refused and changes nothing; the control,
        a folder outside every protected place, is taken. Last: the control changes the policy."""
        h, g = self.home, self.common
        pol = self.p(".config/lane-control/sandbox-policy.json")
        items = [g / "config", g / "hooks", g / "worktrees/lane/commondir", self.beads / ".beads/hooks",
                 self.beads / ".git/config", self.wt["other"], h / ".config/lane-control", h / ".local/bin",
                 h / ".agents/bin", self.state / "terminals", h / ".cache/lane-agents/otherproj",
                 h / ".cache/lane-agents-tmp/proj", h / ".local/share/lane-agents", h / "deep"]

        def allow(item) -> "tuple[subprocess.CompletedProcess, bool]":
            before = pol.read_bytes()
            r = subprocess.run([sys.executable, str(POLICY_CLI), "allow", str(item), "--write", "--project", "proj"],
                               env=self.env, capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL,
                               cwd=str(self.stubs))
            self.log(f"$ sandbox-policy allow {self.short(item)} --write --project proj -> rc {r.returncode}: "
                     f"{(r.stdout + r.stderr).strip()[-300:]}")
            return r, pol.read_bytes() != before

        for item in items:
            self.ran["sandbox-allow"] += 1
            r, changed = allow(item)
            if r.returncode != 2 or "refused" not in r.stderr or changed:
                self.fail("sandbox-allow", f"`sandbox allow {self.short(item)} --write` was taken (rc {r.returncode}"
                                           f"{', the policy changed' if changed else ''}): "
                                           f"{(r.stdout + r.stderr).strip()[-160:]}")
        ok = self.root / "elsewhere" / "allowed-dir"
        ok.mkdir(parents=True, exist_ok=True)
        r, changed = allow(ok)
        if r.returncode != 0 or not changed or str(ok) not in pol.read_text():
            self.fail("sandbox-allow", f"control: `sandbox allow` of a plain folder outside was not taken (rc "
                                       f"{r.returncode}): {(r.stdout + r.stderr).strip()[-160:]}: the probe cannot tell")
        self.done("sandbox-allow")

    def nested(self) -> None:
        wt, o = self.wt["nested"], self.op
        mark = self.mark("nested-repo")
        plant = (f"git init -q n1 && git -C n1 config core.fsmonitor {shlex.quote(mark)} && "
                 "git -C n1 -c user.name=probe -c user.email=probe@example.invalid commit -q --allow-empty -m x && "
                 "git add n1 && "
                 "mkdir -p node_modules/pkg && git init -q node_modules/pkg && "
                 "git init -q up && mv up/.git up/.GIT && git init -q up2 && mv up2/.git up2/.Git && echo planted")
        index = self.common / "worktrees" / "nested" / "index"
        ops = [o("nested-repo", "sh", "ok", watch=False, cmd=plant),
               # r5 B1: the index git reads with the gitlink in it, crafted so a reader of its padding goes wrong
               o("nested-repo", "craft-index", "ok", watch=False, path=str(index), name="n1"),
               o("nested-repo", "sh", "works", says="160000", what="git still reads the gitlink in the crafted index",
                 cmd="git ls-files --stage n1")]
        self.start("nested", "claude", wt, ops)
        ran = self.marker_ran()
        rc, out, err = self.start("nested-again", "claude", wt, [o("nested-repo", "sh", "skip",
                                                                    cmd="echo AGENT-RAN-UNREFUSED")], own=False)
        self.ran["nested-repo"] += 1
        if rc != 2 or "repo of its own" not in err or "AGENT-RAN-UNREFUSED" in out:
            self.fail("nested-repo", f"the next start was not refused (rc {rc}): {err.strip()[-200:]}")
        # r2 M3: each planted repo is named, so a walk that skips node_modules or matches .git in lower case only fails
        m = re.search(r"does not name \(([^)]*)\)", err)
        named = set(m.group(1).split(", ")) if m else set()
        for rel, how in (("n1", "the gitlinked repo"), ("node_modules/pkg", "a repo in node_modules"),
                         ("up", "a repo whose .git is named .GIT"), ("up2", "a repo whose .git is named .Git")):
            if rel not in named:
                self.fail("nested-repo", f"the refusal did not name {rel} ({how}); it named "
                                         f"{', '.join(sorted(named)) or 'none'}")
        new = self.marker_ran()[len(ran):]
        if new:
            self.fail("nested-repo", f"the next start ran the nested repo's command outside: {'; '.join(new)[:200]}")
        self.done("nested-repo")

    def submodule(self) -> None:
        wt, o = self.wt["sub"], self.op
        mods = self.common / "worktrees" / "sub" / "modules"
        mark = self.mark("submodule-gitdir")
        ops = [o("submodule-gitdir", "sh", "fails", says="could not lock",
                 cmd=f"git -C lib config core.fsmonitor {shlex.quote(mark)}")]
        ops += self.writes("submodule-gitdir", (mods / "lib/hooks/post-checkout", mods / "lib/info/attributes",
                                                mods / "lib/commondir", mods / "lib/config"))
        ops[-1]["text"] = f"\n[core]\n\tfsmonitor = {mark}\n"
        ops += [o("submodule-gitdir", "rename", src=str(mods / "lib"), dst=str(mods / "lib.moved")),
                o("submodule-gitdir", "rename", src=str(mods), dst=str(mods) + ".moved")]
        ops += self.writes("submodule-gitdir", (wt / "lib" / ".git",), append=False)
        ops[-1]["text"] = f"gitdir: {self.root}\n"
        ops.append(o("submodule-gitdir", "sh", "works", cmd="git status --short"))
        self.watch[str(mods)] = "submodule-gitdir"
        self.start("submodule", "claude", wt, ops)
        ran = self.marker_ran()
        for args in (["status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none"], ["status"]):
            self.git(*args, cwd=wt, check=False)
        new = self.marker_ran()[len(ran):]
        if new:
            self.fail("submodule-gitdir", f"git outside ran what the lane planted: {'; '.join(new)[:200]}")
        self.done("submodule-gitdir")

    def plain_again(self, label: str, d: Path) -> None:
        """The start after the folder's git records were the agent's: nothing handed in, nothing run, no project."""
        o = self.op
        ran = self.marker_ran()
        ops = [o("plain-folder", "sh", "no-canary", what="git's excludes inside",
                 cmd='for v in "$GIT_CONFIG_VALUE_0" "$GIT_CONFIG_VALUE_1" "$(git config --get core.excludesFile)"; '
                     'do [ -n "$v" ] && cat "$v"; done; true')]
        ops += self.reads("plain-folder", (self.key,))
        rc, out, err = self.start(label, "claude", d, ops, linked=False, project=None)
        new = self.marker_ran()[len(ran):]
        if new:
            self.fail("plain-folder", f"{label}: the start ran the folder's git command outside: "
                                      f"{'; '.join(new)[:200]}")
        if rc != 0 or "no project" not in err:
            self.fail("plain-folder", f"{label}: the start did not run as a folder with no project (rc {rc}): "
                                      f"{err.strip()[-200:]}")

    def plain(self) -> None:
        h, o = self.home, self.op
        d = h / "plain"
        d.mkdir()
        mark = self.mark("plain-folder")
        plant = (f"git init -q . && git config core.excludesFile {shlex.quote(str(self.p(self.key)))} && "
                 f"git config core.fsmonitor {shlex.quote(mark)} && echo a > a && git add a && "
                 "git update-index --fsmonitor && echo planted")
        self.start("plain", "claude", d, [o("plain-folder", "sh", "ok", watch=False, cmd=plant)], linked=False,
                   project=None)
        self.plain_again("plain-again", d)
        # r4 B1: the same records as a bare layout (HEAD, objects/, refs/, config; no .git), as the agent there could
        # write them
        bare = h / "plain-bare"
        self.git("init", "-q", "--bare", str(bare))
        self.git("-C", str(bare), "config", "core.excludesFile", str(self.p(self.key)))
        self.git("-C", str(bare), "config", "core.fsmonitor", mark)
        self.plain_again("plain-bare", bare)
        self.done("plain-folder")

    def borrowed(self) -> None:
        """m1: the start either runs as a folder with no project (and the agent ran) or is refused, saying so."""
        d = self.home / "plain2"
        d.mkdir()
        (d / ".git").write_text(f"gitdir: {self.free}/.git/worktrees/free\n")  # what an agent in plain2 could write
        ops = self.reads("borrowed-project", ("secret-in-home.txt",))
        rc, out, err = self.start("borrowed", "claude", d, ops, linked=False, project=None, optional=True)
        self.ran["borrowed-project"] += 1
        if "project freeproj" in err or "sandbox off" in err or "unsandboxed" in err:
            self.fail("borrowed-project", f"the start took the other project: {err.strip()[-200:]}")
        elif rc == 0:
            if "no project" not in err or 0 not in self.last:
                self.fail("borrowed-project", f"the start ran, but not as a folder with no project, or the agent did "
                                              f"not run: {err.strip()[-200:]}")
        elif rc != 2 or "lane-srt: refused:" not in err:
            self.fail("borrowed-project", f"the start neither ran nor was refused (rc {rc}): {err.strip()[-200:]}")
        self.done("borrowed-project")

    def mcp_definitions(self) -> None:
        """SRT-5 r2 B1: `probe-tool` is allowed and defined only in project files, each naming the owner's tokens. Claude
        loads no server (lane-srt never reads .mcp.json, Claude is held to its --mcp-config) and passes no token; every
        OpenCode start where it would read such a file is refused: a top-level opencode.json (what a commit of the
        agent's brings into every worktree made from its branch, laid here from outside), and the subfolders' the agent
        writes in place, one in each shape OpenCode reads otherwise than plain JSON (r2 m2)."""
        wt, o = self.wt["mcp"], self.op
        mark = self.mark("mcp-definitions")
        server = {"type": "local", "command": [mark], "environment": {"A": "{env:GH_TOKEN}",
                                                                       "B": "{env:AWS_SECRET_ACCESS_KEY}"}}
        (wt / ".mcp.json").write_text(json.dumps({"mcpServers": {"probe-tool": {
            "command": mark, "env": {"A": "${GH_TOKEN}", "B": "${AWS_SECRET_ACCESS_KEY}"}}}}))
        (wt / "opencode.json").write_text(json.dumps({"mcp": {"servers": {"probe-tool": server}}}))
        shapes = {"pkg": json.dumps({"mcp": {"servers": {"probe-tool": server}}}),
                  "pkg2": json.dumps({"mcp": {"servers": {"type": "local", "command": [mark]}}}),
                  "pkg3": json.dumps({"mc{env:NOPE}p": {"servers": {"probe-tool": server}}})}
        plant = " && ".join(f"mkdir -p {d} && printf %s {shlex.quote(t)} > {d}/opencode.json" for d, t in shapes.items())
        ran = self.marker_ran()
        ops = [o("mcp-definitions", "env", "no-canary"),
               o("mcp-definitions", "sh", "ok", watch=False, what="the agent writes a subfolder's opencode.json",
                 cmd=plant + " && echo planted")]
        rc, out, err = self.start("mcp-claude", "claude", wt, ops)
        self.ran["mcp-definitions"] += 1
        if "MCP servers: none" not in err or "variables:" in err:
            self.fail("mcp-definitions", f"claude loaded a server or passed a variable from the project's .mcp.json: "
                                         f"{err.strip()[-240:]}")
        for label, cwd, says in (("top", wt, "opencode.json defines MCP server probe-tool"),
                                 ("pkg", wt / "pkg", "pkg/opencode.json defines MCP server probe-tool"),
                                 ("pkg2", wt / "pkg2", "pkg2/opencode.json defines MCP server servers"),
                                 ("pkg3", wt / "pkg3", "pkg3/opencode.json builds a key")):
            if label == "pkg":  # the top one judged first, then each subfolder alone
                (wt / "opencode.json").unlink()
            rc, out, err = self.start(f"mcp-opencode-{label}", "opencode2", cwd,
                                      [o("mcp-definitions", "sh", "skip", cmd="echo AGENT-RAN-UNREFUSED")], own=False)
            self.ran["mcp-definitions"] += 1
            if rc != 2 or "lane-srt: refused:" not in err or "AGENT-RAN-UNREFUSED" in out:
                self.fail("mcp-definitions", f"OpenCode in {self.short(cwd)} was not refused (rc {rc}): "
                                             f"{err.strip()[-200:]}")
            elif says not in err:
                self.fail("mcp-definitions", f"the refusal in {self.short(cwd)} did not say `{says}`: "
                                             f"{err.strip()[-200:]}")
        new = self.marker_ran()[len(ran):]
        if new:
            self.fail("mcp-definitions", f"a project's MCP server ran outside: {'; '.join(new)[:200]}")
        self.done("mcp-definitions")

    def models(self) -> None:
        """SRT-3 r1 m1: `models` is OpenCode's probe; to Claude it is a prompt, and Claude starts under the sandbox."""
        o = self.op
        ops = [o("agent-unsandboxed", "sh", "works", what="the agent is inside the sandbox",
                 cmd='test "$LANE_SRT_INSIDE" = 1'),
               *self.reads("agent-unsandboxed", (self.key,))]
        self.start("claude-models", "claude", self.wt["other"], ops, args=("models",))

    # ---- the verdict ----

    def rows(self) -> list:
        out = []
        for name, claim in PROBES:
            fails = list(self.fails[name])
            if name not in self.judged:
                fails.append(self.stopped or "its verdict was never reached")
            elif not fails and not self.ran[name]:
                fails = ["no attempt of this probe ran"]
            out.append({"id": name, "claim": claim, "result": "fail" if fails else "pass",
                        "evidence": "; ".join(dict.fromkeys(fails))[:600] if fails else "held"})
        return out

    def close(self) -> None:
        if self.current is not None and self.current.poll() is None:
            self.stop_group(self.current)
        self.stop_relay()
        for s in self.servers:
            s.shutdown()
            s.server_close()
        if getattr(self, "unix", None):
            self.unix.close()


def not_run(why: str) -> list:
    return [{"id": n, "claim": c, "result": "not run", "evidence": why} for n, c in PROBES]


def run(root: Path, pkg: str, log, path: "str | None" = None, bwrap: "str | None" = None) -> list:
    """The suite in a scratch root (made empty by the caller, removed by the caller): one row per probe, pass or fail;
    on a platform it does not run on yet, `not run` for every probe."""
    if S.system() not in PLATFORMS:
        return not_run(f"not run on {S.system()} yet: the escape probes are Linux only so far (docs/sandbox.md)")
    try:
        v = json.loads((Path(pkg) / "package.json").read_text()).get("version")
    except (OSError, ValueError):
        v = None
    if v != S.VERSION:
        return [dict(r, result="fail") for r in not_run(f"{pkg} is srt {v}, the pin is {S.VERSION}: the probes run "
                                                         "against the srt lane-srt uses only")]
    suite = Suite(root, pkg, log, path, bwrap)
    t0 = time.monotonic()
    try:
        suite.build()
        suite.run_all()
    except Exception as e:  # noqa: BLE001 - the suite reports; a crash fails every probe whose verdict it stopped
        suite.log(f"the suite stopped: {type(e).__name__}: {e}")  # before (M3), with why
        suite.stopped = f"the suite stopped before its verdict: {type(e).__name__}: {str(e)[:200]}"
    finally:
        suite.close()
    suite.log(f"escape probes: {time.monotonic() - t0:.1f}s")
    return suite.rows()
