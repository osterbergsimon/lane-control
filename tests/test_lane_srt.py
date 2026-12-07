"""SRT-3 (lc-a0jb.11): whole-process srt for every agent. The policy source (core/srtpolicy.py), the launcher
(core/scripts/lane-srt), `lane-control sandbox allow|deny|blocked|off|on|show` (core/scripts/sandbox-policy), the
relay (core/scripts/lane-relay) and the inside shims (core/srt-inside/). Stubs and a scratch HOME: no real
srt, bwrap or Orca is needed, except in LiveLaneSrtTests, which runs lane-srt under the real pinned srt with a stub
agent and is skipped where bwrap, socat, rg, node, npm (or LANE_SRT) or curl are missing (LANE_TEST_BWRAP names a bwrap
that is not on PATH, as on NixOS without the package)."""
import testhome  # noqa: F401,I001  first: temp HOME and XDG_*, and the watch on the real ones
import json
import re
import shlex
import signal
import os
import pty
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "core" / "scripts"
INSIDE = ROOT / "core" / "srt-inside"
sys.path.insert(0, str(ROOT / "core"))
import srt as S  # noqa: E402
import srthelpers as Hp  # noqa: E402
import srtpolicy as P  # noqa: E402


def writable_at(fs: dict, path: str) -> bool:
    """srt's rule for a write: under an allowWrite entry and under no denyWrite entry (plain or literal)."""
    deny = [d["path"] if isinstance(d, dict) else d for d in fs["denyWrite"]]
    return P.under(path, fs["allowWrite"]) and not P.under(path, deny)


def register(root: Path, name: "str | None" = None) -> Path:
    """The project's settings store, as project-setup writes it (r4: lane-srt takes a project only from it)."""
    import hashlib
    real = Path(os.path.realpath(root))
    d = P.config_dir() / "projects" / f"{real.name}-{hashlib.sha256(str(real).encode()).hexdigest()[:10]}"
    d.mkdir(parents=True, exist_ok=True)
    (d / "settings.json").write_text(json.dumps({"root": str(real), **({"name": name} if name else {})}))
    return d / "settings.json"


def write_exec(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)


TEST_ROOTS: list = []  # every test's temp folder: no lane-relay started under one outlives the file


def relays_under(roots) -> list:
    """The pids of `lane-relay serve` processes (any tree's copy) whose HOME lies under one of roots."""
    out = []
    if not os.path.isdir("/proc"):
        return out
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            cmd = Path(f"/proc/{d}/cmdline").read_bytes().split(b"\0")
            if b"serve" not in cmd or not any(c.endswith(b"lane-relay") for c in cmd):
                continue
            env = Path(f"/proc/{d}/environ").read_bytes().split(b"\0")
        except OSError:
            continue
        home = next((e[5:].decode(errors="replace") for e in env if e.startswith(b"HOME=")), "")
        if any(home == r or home.startswith(r + "/") for r in roots):
            out.append(int(d))
    return out


def stop_relays(roots) -> list:
    """Stop every relay under roots (TERM, then KILL); the pids it found."""
    pids = relays_under(roots)
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for pid in pids:
            try:
                os.kill(pid, sig)
            except OSError:
                pass
        end = time.time() + 5
        while time.time() < end and relays_under(roots):
            time.sleep(0.05)
        if not relays_under(roots):
            break
    return pids


def tearDownModule():
    left = stop_relays(TEST_ROOTS)
    if left:
        raise AssertionError(f"lane-relay outlived its test: pids {left} (stopped now)")


class HomeCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        TEST_ROOTS.append(str(self.tmp))
        # a relay a test started (ensure detaches it into a session of its own) is stopped with the test
        self.addCleanup(stop_relays, [str(self.tmp)])
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("ORCA_")}  # never the real Orca
        self.env.update(testhome.env_for(self.home))
        p = mock.patch.dict(os.environ, testhome.env_for(self.home))
        p.start()
        self.addCleanup(p.stop)
        for k in [k for k in os.environ if k.startswith("ORCA_")]:
            del os.environ[k]

    def ctx(self, **kw):
        wt = str(self.home / "code" / "proj")
        c = {"project": "proj", "worktree": wt, "common": f"{wt}/.git", "gitdir": f"{wt}/.git",
             "beads": str(self.home / "code" / "beads"),
             "tmpdir": P.tmp_dir("proj", "t"), "hook_port": None, "outbox": None, "read_extra": []}
        c.update(kw)
        return c


class RenderTests(HomeCase):
    def test_claude_defaults(self):
        for d in ("skills", "projects/-other"):
            (self.home / ".claude" / d).mkdir(parents=True)
        (self.home / ".claude" / "settings.json").write_text("{}")
        r = P.render(P.defaults(), "claude", self.ctx(hook_port="4711"))
        s, fs, net = r["srt"], r["srt"]["filesystem"], r["srt"]["network"]
        self.assertEqual(fs["denyRead"][0], "~")
        for d in ("~/.mozilla", "~/.config/chromium", "~/.local/share/keyrings", "~/.ssh", "~/.gnupg", "~/.config/gh",
                  "~/.config/orca/orca-runtime.json"):
            self.assertIn(d, fs["denyRead"])
        self.assertNotIn("~/.claude/.credentials.json", fs["denyRead"])  # Claude cannot log in without it (probed)
        for w in ("~/.claude/.credentials.json", "~/.cache/lane-agents/proj", str(self.home / "code/proj"),
                  f"{self.home}/code/beads/.beads/embeddeddolt"):
            self.assertIn(w, fs["allowWrite"])
        for d in ("~/.claude/settings.json", "~/.claude/settings.local.json", "~/.claude/hooks", "~/.claude/commands",
                  "~/.claude/agents", "~/.claude/skills", "~/.claude/plugins", "~/.claude/CLAUDE.md",
                  "~/.claude/keybindings.json", f"{self.home}/code/proj/.git/hooks/pre-commit",
                  f"{self.home}/code/proj/.git/config", f"{self.home}/code/beads/.git/hooks/x",
                  f"{self.home}/code/beads/.git/config"):  # review m3, r1: nothing outside the allowlist
            self.assertFalse(writable_at(fs, d), d)
        # review r2 M2: the user's MCP servers and the worktree's unreviewed local settings are not the agent's to plant
        self.assertFalse(writable_at(fs, "~/.claude.json"))
        for n in (".claude/settings.local.json", "opencode.json", "opencode.jsonc", ".opencode"):
            self.assertIn({"path": f"{self.home}/code/proj/{n}", "literal": True}, fs["denyWrite"])
        for rd in ("~/.claude/skills", "~/.claude/settings.json", "~/.claude.json", "~/.agents/bin", "~/.local/bin"):
            self.assertIn(rd, fs["allowRead"])
        # srt binds a read carve-out of the denied home over the writable ones beneath it (probed): ~/.claude is read
        # through its entries, and other projects' transcripts not at all
        for no in ("~/.claude", "~/.claude/projects", "~/.claude/projects/-other"):
            self.assertNotIn(no, fs["allowRead"])
        self.assertIn("127.0.0.1:4711", net["allowedDomains"])
        self.assertIn("github.com", net["allowedDomains"])
        self.assertEqual(net["deniedResolvedAddresses"], list(S.RFC1918))
        self.assertNotIn("bwrapPath", s)
        self.assertEqual(r["claude"]["sandbox"], {"enabled": False})  # srt's only; Claude's own cannot nest (e3c)
        self.assertIn("Read(~/.claude/.credentials.json)", r["claude"]["permissions"]["deny"])
        self.assertNotIn("WebSearch", r["claude"]["permissions"]["deny"])  # nothing denied: WebSearch stays
        self.assertEqual(r["env"]["XDG_CACHE_HOME"], f"{self.home}/.cache/lane-agents/proj")
        for k, sub in (("npm_config_cache", "npm"), ("UV_CACHE_DIR", "uv"), ("CARGO_HOME", "cargo")):
            self.assertEqual(r["env"][k], f"{self.home}/.cache/lane-agents/proj/{sub}")
        self.assertEqual(r["env"]["DISABLE_AUTOUPDATER"], "1")

    def test_opencodes_rules_deny_its_auth_file_to_its_tools_and_follow_the_domain_denies(self):
        r = P.render(P.defaults(), "opencode2", self.ctx())
        perm = r["opencode"]["permission"]
        auth = f"{self.home}/.local/share/opencode/auth.json"
        self.assertEqual((perm["read"][auth], perm["edit"][auth]), ("deny", "deny"))
        self.assertNotIn("webfetch", perm)  # nothing denied: srt's allow list alone
        self.assertNotIn("websearch", perm)
        self.assertEqual(r["env"]["OPENCODE_DISABLE_AUTOUPDATE"], "1")
        self.assertEqual(f"{self.home}/.cache/lane-agents/proj/uv-tools", r["env"]["UV_TOOL_DIR"])
        self.assertIsNone(P.render(P.defaults(), "claude", self.ctx())["opencode"])

    def test_logins_are_masked_only_when_the_owner_turns_it_on(self):
        # SRT-2 r1's lead, probed (docs/sandbox.md 'Masked logins'): inside, the login file holds srt's sentinels and
        # the proxy puts the real token back for the API hosts only, never where a token refreshes.
        r = P.render(P.defaults(), "claude", self.ctx())
        self.assertNotIn("credentials", r["srt"])
        self.assertNotIn("tlsTerminate", r["srt"]["network"])
        pol = P.defaults()
        pol["mask_logins"] = True
        r = P.render(pol, "claude", self.ctx())
        (f,) = r["srt"]["credentials"]["files"]
        self.assertEqual((f["path"], f["mode"], f["onExtractNoMatch"]),
                         (f"{self.home}/.claude/.credentials.json", "mask", "deny"))
        self.assertEqual(f["injectHosts"], ["api.anthropic.com"])
        sample = ('{"claudeAiOauth":{"accessToken":"A1","refreshToken":"R1","expiresAt":5},"mcpOAuth":{"s":{"api_key":'
                  '"K1","unraid_api_key":"K2","password":"P1","clientSecret":"S1","clientId":"c","serverUrl":"u"}},'
                  '"x":{"key":"K3","access":"A2","refresh":"R2","accountId":"id"}}')
        self.assertEqual(sorted(re.findall(f["extract"], sample)), ["A1", "A2", "K1", "K2", "K3", "P1", "R1", "R2", "S1"])
        excl = r["srt"]["network"]["tlsTerminate"]["excludeDomains"]
        self.assertIn("github.com", excl)  # only the API hosts are terminated: everything else stays a plain tunnel
        # srt refuses the whole config for an IP or a port there (probed: Orca's hook, 127.0.0.1:<port>)
        P.change(pol, "allow", "198.51.100.7:8443")
        P.change(pol, "allow", "pkg.example.org:8443")
        excl = P.render(pol, "claude", self.ctx(hook_port="4711"))["srt"]["network"]["tlsTerminate"]["excludeDomains"]
        self.assertFalse([d for d in excl if ":" in d or d[:1].isdigit()], excl)
        self.assertIn("pkg.example.org", excl)
        pol = P.defaults()
        pol["mask_logins"] = True
        self.assertNotIn("api.anthropic.com", excl)
        self.assertTrue(any("masked" in n for n in r["notes"]))
        P.change(pol, "deny", "api.openai.com", None, False)
        r = P.render(pol, "opencode2", self.ctx())
        (f,) = r["srt"]["credentials"]["files"]
        self.assertEqual(f["path"], f"{self.home}/.local/share/opencode/auth.json")
        self.assertEqual(f["injectHosts"], ["opencode.ai", "*.opencode.ai", "chatgpt.com"])  # a denied host drops out
        for refresh in ("platform.claude.com", "auth.openai.com"):
            self.assertNotIn(refresh, f["injectHosts"])

    def test_opencode_never_reads_claudes_credentials_nor_writes_claudes_dir(self):
        r = P.render(P.defaults(), "opencode2", self.ctx())
        fs = r["srt"]["filesystem"]
        self.assertIn("~/.claude/.credentials.json", fs["denyRead"])
        self.assertNotIn("~/.claude", fs["allowWrite"])
        self.assertNotIn("~/.local/share/opencode", fs["allowWrite"])  # r2 M5: its own database, never the owner's
        self.assertIn("~/.local/share/lane-agents/proj/opencode", fs["allowWrite"])
        self.assertIsNone(r["claude"])

    def test_a_denied_domain_turns_websearch_off_and_deny_beats_allow(self):
        pol = P.defaults()
        P.change(pol, "deny", "example.com")
        P.change(pol, "allow", "example.com", project="proj")
        r = P.render(pol, "claude", self.ctx())
        self.assertIn("example.com", r["srt"]["network"]["deniedDomains"])
        self.assertNotIn("example.com", r["srt"]["network"]["allowedDomains"])
        self.assertIn("WebSearch", r["claude"]["permissions"]["deny"])
        self.assertIn("WebFetch(domain:example.com)", r["claude"]["permissions"]["deny"])  # review M3: second layer
        self.assertTrue(any("WebSearch" in n for n in r["notes"]))

    def test_a_denied_dir_beats_every_carve_out(self):
        pol = P.defaults()
        P.change(pol, "allow", "~/data", write=True)
        P.change(pol, "deny", "~/data", project="proj")
        P.change(pol, "deny", "~/.agents/bin")
        fs = P.render(pol, "claude", self.ctx())["srt"]["filesystem"]
        self.assertNotIn("~/data", fs["allowWrite"])
        self.assertNotIn("~/data", fs["allowRead"])
        self.assertNotIn("~/.agents/bin", fs["allowRead"])
        self.assertIn("~/data", fs["denyRead"])

    def test_ips_and_ranges(self):
        pol = P.defaults()
        P.change(pol, "deny", "203.0.113.7")
        P.change(pol, "allow", "198.51.100.0/24")
        net = P.render(pol, "claude", self.ctx())["srt"]["network"]
        self.assertIn("203.0.113.7", net["deniedDomains"])
        self.assertIn("203.0.113.7/32", net["deniedResolvedAddresses"])
        self.assertIn("198.51.100.0/24", net["allowedDomains"])

    def test_the_gh_dir_is_read_only_and_named(self):
        r = P.render(P.defaults(), "claude", self.ctx())
        self.assertNotIn("GH_CONFIG_DIR", r["env"])
        self.assertTrue(any("gh dir" in n for n in r["notes"]))
        (self.home / ".config/lane-control/gh").mkdir(parents=True)
        r = P.render(P.defaults(), "claude", self.ctx())
        self.assertEqual(r["env"]["GH_CONFIG_DIR"], f"{self.home}/.config/lane-control/gh")
        self.assertIn("~/.config/lane-control/gh", r["srt"]["filesystem"]["allowRead"])
        self.assertNotIn("~/.config/lane-control/gh", r["srt"]["filesystem"]["allowWrite"])

    def test_the_repo_defaults_hold_no_private_address(self):
        text = (ROOT / "core/templates/sandbox-policy.json").read_text()
        for piece in ("10.0.", "192.168", "172.16"):
            self.assertNotIn(piece, text)
        self.assertEqual(json.loads(text)["deny"]["ips"], ["private"])

    # ---- SRT-3 r1: an agent writes only its allowlist ----

    def test_r1_b1_m1_claude_writes_only_its_own_files_under_its_dir(self):
        fs = P.render(P.defaults(), "claude", self.ctx())["srt"]["filesystem"]
        proj = P.claude_project_dir(str(self.home / "code" / "proj"))
        for ok in ("~/.claude/.credentials.json", f"{proj}/session.jsonl", f"{proj}/sub/x.json"):
            self.assertTrue(writable_at(fs, ok), ok)
        for no in ("~/.claude/shell-snapshots/snapshot-bash-1.sh", "~/.claude/session-env/e", "~/.claude/rules/r.md",
                   f"{proj}/memory/MEMORY.md", "~/.claude/projects/-other-project/memory/MEMORY.md",
                   "~/.claude/statusline.sh", "~/.claude/remote-settings.json", "~/.claude/policy-limits.json",
                   "~/.claude/scheduled_tasks.json", "~/.claude/local/claude", "~/.claude/settings.json",
                   "~/.claude/hooks/h.sh", "~/.claude.json", "~/.claude/.device-keys.json"):
            self.assertFalse(writable_at(fs, no), no)
        self.assertIn({"path": f"{self.home}/{proj[2:]}/memory", "literal": True}, fs["denyWrite"])
        self.assertFalse([w for w in fs["allowWrite"] if P.under("~/.claude", [w])])  # never the dir or above it

    def test_r1_b2_a_linked_worktree_writes_gits_objects_refs_logs_and_its_own_entry_only(self):
        common = self.home / "code" / "proj" / ".git"
        wt = self.home / "lanes" / "lane"
        fs = P.render(P.defaults(), "claude", self.ctx(worktree=str(wt), common=str(common),
                                                       gitdir=str(common / "worktrees" / "lane")))["srt"]["filesystem"]
        for ok in ("objects/ab/cdef", "refs/heads/b", "logs/refs/heads/b", "worktrees/lane/index",
                   "worktrees/lane/HEAD", "worktrees/lane/logs/HEAD", "worktrees/lane/FETCH_HEAD"):
            self.assertTrue(writable_at(fs, f"{common}/{ok}"), ok)
        for no in ("worktrees/lane/commondir", "worktrees/lane/gitdir", "worktrees/lane/config.worktree",
                   "worktrees/other/commondir", "worktrees/other/index", "config", "config.worktree",
                   "info/attributes", "modules/m/config", "HEAD", "packed-refs", "hooks/pre-commit", "description"):
            self.assertFalse(writable_at(fs, f"{common}/{no}"), no)
        for n in ("commondir", "gitdir", "config.worktree"):  # literal: denied before git ever writes them
            self.assertIn({"path": f"{common}/worktrees/lane/{n}", "literal": True}, fs["denyWrite"])
        # git reads the rest of the common dir, through its entries: a read-only mount of the dir itself would cover
        # objects, refs and logs (srt binds a read carve-out of the denied home after the writable ones, probed)
        self.assertNotIn(str(common), fs["allowRead"])

    def test_r6_a_named_submodules_git_dir_and_its_git_file_are_read_only(self):
        # r6: a linked worktree's submodule git dirs live in its own entry (modules/<name>), which it writes: the
        # config, hooks and info there were writable, and git outside obeys them in the submodule. Now read only, as
        # the main checkout's; each named submodule's `.git` file (where its git dir is) too.
        common = self.home / "code" / "proj" / ".git"
        gitdir = common / "worktrees" / "lane"
        (gitdir / "modules").mkdir(parents=True)
        wt = self.home / "lanes" / "lane"
        fs = P.render(P.defaults(), "claude", self.ctx(worktree=str(wt), common=str(common), gitdir=str(gitdir),
                                                       sub_gits=[f"{wt}/lib/.git"]))["srt"]["filesystem"]
        for no in ("modules/lib/config", "modules/lib/hooks/post-checkout", "modules/lib/info/attributes",
                   "modules/lib/commondir", "modules/lib/index", "modules/other/config", "modules"):
            self.assertFalse(writable_at(fs, f"{gitdir}/{no}"), no)
        self.assertIn({"path": f"{gitdir}/modules", "literal": True}, fs["denyWrite"])
        self.assertIn({"path": f"{wt}/lib/.git", "literal": True}, fs["denyWrite"])
        self.assertFalse(writable_at(fs, f"{wt}/lib/.git"))
        self.assertTrue(writable_at(fs, f"{wt}/lib/src.c"))  # the submodule's files are the work
        self.assertTrue(writable_at(fs, f"{gitdir}/index"))

    def test_r1_a_folder_above_a_writable_path_is_read_through_its_entries(self):
        common = self.home / "code" / "proj" / ".git"
        for d in ("objects", "refs", "logs", "hooks", "info", "worktrees/lane", "worktrees/other"):
            (common / d).mkdir(parents=True)
        for f in ("config", "HEAD", "packed-refs", "worktrees/lane/commondir", "worktrees/other/HEAD"):
            (common / f).write_text("x")
        wt = self.home / "lanes" / "lane"
        fs = P.render(P.defaults(), "claude", self.ctx(worktree=str(wt), common=str(common),
                                                       gitdir=str(common / "worktrees" / "lane")))["srt"]["filesystem"]
        for rd in ("config", "HEAD", "packed-refs", "hooks", "info", "worktrees/other"):
            self.assertIn(str(common / rd), fs["allowRead"], rd)
        for no in ("", "worktrees"):  # above a writable path
            self.assertNotIn(str(common / no).rstrip("/"), fs["allowRead"], no)
        r = P.split_reads(["~/a", "/x/y", str(self.home / "b")], ["~/a/w", str(self.home / "b/c/w")])
        self.assertEqual(r, ["/x/y"])  # ~/a and ~/b do not exist here: nothing to read through

    def test_r2_m4_the_main_checkouts_git_dir_is_read_only_and_has_no_placeholder(self):
        # r2 M4: srt's placeholder for a denied commondir made git read a commondir that exists, and every git command
        # failed; a writable .git there cannot be held (a commondir made in it is r1 B2), so it is read only
        common = self.home / "code" / "proj" / ".git"
        fs = P.render(P.defaults(), "claude", self.ctx())["srt"]["filesystem"]
        for no in ("index", "HEAD", "objects/ab/c", "refs/heads/b", "logs/HEAD", "COMMIT_EDITMSG", "config",
                   "config.worktree", "hooks/pre-commit", "info/attributes", "modules/m/config",
                   "worktrees/lane/commondir", "commondir"):
            self.assertFalse(writable_at(fs, f"{common}/{no}"), no)
        lits = [d["path"] for d in fs["denyWrite"] if isinstance(d, dict)]
        self.assertFalse([x for x in lits if P.under(x, [str(common)])], lits)  # no placeholder in the .git
        self.assertIn(str(common), fs["denyWrite"])
        self.assertTrue(writable_at(fs, f"{self.home}/code/proj/src/x.py"))

    def test_r1_b3_bd_data_only_never_what_bd_runs_or_obeys(self):
        beads = self.home / "code" / "beads"
        fs = P.render(P.defaults(), "opencode", self.ctx())["srt"]["filesystem"]
        for ok in (".beads/embeddeddolt/lc/x", ".beads/backup/b.darc", ".beads/interactions.jsonl",
                   ".beads/last-touched"):
            self.assertTrue(writable_at(fs, f"{beads}/{ok}"), ok)
        for no in (".beads/hooks/on_create", ".beads/config.yaml", ".beads/metadata.json", ".git/hooks/post-commit",
                   ".git/config", "README.md", ".beads/.gitignore"):
            self.assertFalse(writable_at(fs, f"{beads}/{no}"), no)
        # an in-repo beads workspace: its hooks and config; none when the worktree has no .beads of its own (srt's
        # placeholder there would hide the main checkout's link from bd)
        for n in (".beads/hooks", ".beads/config.yaml", ".beads/metadata.json"):
            self.assertNotIn({"path": f"{self.home}/code/proj/{n}", "literal": True}, fs["denyWrite"])
        (self.home / "code" / "proj" / ".beads").mkdir(parents=True)
        fs = P.render(P.defaults(), "opencode", self.ctx())["srt"]["filesystem"]
        for n in (".beads/hooks", ".beads/config.yaml", ".beads/metadata.json"):
            self.assertIn({"path": f"{self.home}/code/proj/{n}", "literal": True}, fs["denyWrite"])

    def test_r1_m2_opencode_never_writes_what_it_runs_from_its_data_dir(self):
        data = self.home / ".local/share/opencode"
        for d in ("bin", "plugin", "snapshot", "storage", "log", "newthing"):
            (data / d).mkdir(parents=True)
        (self.home / ".local/state/opencode").mkdir(parents=True)
        fs = P.render(P.defaults(), "opencode2", self.ctx())["srt"]["filesystem"]
        for ok in ("log/2026.log", "tool-output/t", "shell/0876/sh_1.out"):
            self.assertTrue(writable_at(fs, f"{data}/{ok}"), ok)
        for no in ("bin/rg", "bin/newtool", "plugin/x.js", "plugins/x.js", "snapshot/abc/config", "repos/r/config",
                   "newthing/x", "storage/s/x.json"):
            self.assertFalse(writable_at(fs, f"{data}/{no}"), no)
        st = self.home / ".local/state/opencode"
        self.assertTrue(writable_at(fs, f"{st}/kv.json"))
        for no in ("service.json", "plugin-meta.json"):
            self.assertFalse(writable_at(fs, f"{st}/{no}"), no)
        self.assertFalse(writable_at(fs, "~/.config/opencode/plugins/p.js"))
        self.assertFalse(writable_at(fs, "~/.claude/skills/x/SKILL.md"))

    def test_r1_m2_opencode_takes_no_snapshots_inside(self):
        r = P.render(P.defaults(), "opencode2", self.ctx())
        self.assertIs(r["opencode"]["snapshot"], False)

    def test_r1_m4_each_agent_reads_only_its_own_logins(self):
        fs = P.render(P.defaults(), "claude", self.ctx())["srt"]["filesystem"]
        self.assertIn("~/.local/share/opencode/auth.json", fs["denyRead"])
        self.assertFalse([r for r in fs["allowRead"] if P.under("~/.local/share/opencode/auth.json", [r])])
        self.assertNotIn("~/.claude/.credentials.json", fs["denyRead"])
        fs = P.render(P.defaults(), "opencode2", self.ctx())["srt"]["filesystem"]
        for f in ("~/.claude/.credentials.json", "~/.claude/.device-keys.json"):
            self.assertIn(f, fs["denyRead"])
        self.assertNotIn("~/.claude", fs["allowRead"])
        self.assertNotIn("~/.local/share/opencode/auth.json", fs["denyRead"])

    def test_r1_m6_a_denied_domain_takes_its_subdomains(self):
        pol = P.defaults()
        P.change(pol, "allow", "*.sslip.io")
        P.change(pol, "deny", "bad.sslip.io")
        net = P.render(pol, "claude", self.ctx())["srt"]["network"]
        self.assertIn("bad.sslip.io", net["deniedDomains"])
        self.assertIn("*.bad.sslip.io", net["deniedDomains"])

    def test_r1_m7_gits_credential_store_is_never_readable(self):
        for agent in ("claude", "opencode"):
            fs = P.render(P.defaults(), agent, self.ctx())["srt"]["filesystem"]
            for f in ("~/.config/git/credentials", "~/.git-credentials"):
                self.assertIn(f, fs["denyRead"])

    def test_r1_m9_each_project_its_own_cache(self):
        fs = P.render(P.defaults(), "claude", self.ctx())["srt"]["filesystem"]
        self.assertTrue(writable_at(fs, "~/.cache/lane-agents/proj/npm/x"))
        self.assertFalse(writable_at(fs, "~/.cache/lane-agents/other/npm/x"))
        self.assertFalse(writable_at(fs, "~/.cache/lane-agents/x"))

    def test_r2_m5_opencode_keeps_its_own_database_never_the_owners(self):
        # r2 M5, probed: two rows planted in the owner's opencode.db from inside (a well-known config source and a key
        # for it) made OpenCode outside fetch that source and run its MCP command. Inside, OpenCode has its own
        # database per project; the owner's is neither written nor read, and nothing new lands in its data folder.
        data = self.home / ".local/share/opencode"
        for d in ("log", "shell", "tool-output", "storage"):
            (data / d).mkdir(parents=True)
        for f in ("opencode.db", "opencode.db-wal", "opencode.db-shm", "opencode-stable.db", "auth.json"):
            (data / f).write_text("x")
        r = P.render(P.defaults(), "opencode2", self.ctx())
        fs = r["srt"]["filesystem"]
        own = f"{self.home}/.local/share/lane-agents/proj/opencode/opencode.db"
        self.assertEqual(r["env"]["OPENCODE_DB"], own)
        self.assertTrue(writable_at(fs, own) and writable_at(fs, own + "-wal"))
        for no in ("opencode.db", "opencode.db-wal", "opencode.db-shm", "opencode-stable.db", "auth.json",
                   "worktree/x/.git/config", "mcp-auth.json", "package.json", "node_modules/x/index.js", "bun.lock"):
            self.assertFalse(writable_at(fs, f"{data}/{no}"), no)
        for f in ("opencode.db", "opencode.db-wal", "opencode.db-shm", "opencode-stable.db"):
            self.assertFalse([x for x in fs["allowRead"] if P.under(f"{data}/{f}", [x])], f)
        self.assertIn("~/.local/share/opencode/auth.json", fs["allowRead"])  # its first start imports it
        self.assertFalse(writable_at(fs, "~/.local/share/lane-agents/other/opencode/opencode.db"))

    def test_r2_m2_claude_never_reads_other_projects_prompts_or_file_copies(self):
        for d in ("file-history/s1", "plans", "todos", "session-env", "shell-snapshots", "skills"):
            (self.home / ".claude" / d).mkdir(parents=True)
        (self.home / ".claude" / "history.jsonl").write_text("{}\n")
        fs = P.render(P.defaults(), "claude", self.ctx())["srt"]["filesystem"]
        for no in ("history.jsonl", "file-history", "file-history/s1", "plans", "todos", "session-env",
                   "shell-snapshots"):
            self.assertFalse([x for x in fs["allowRead"] if P.under(f"~/.claude/{no}", [x])], no)
        self.assertIn("~/.claude/skills", fs["allowRead"])

    def test_r2_m4_tmp_is_this_terminals_alone(self):
        fs = P.render(P.defaults(), "claude", self.ctx(tmpdir=P.tmp_dir("proj", "term_a")))["srt"]["filesystem"]
        self.assertTrue(writable_at(fs, "~/.cache/lane-agents-tmp/proj/term_a/f"))
        self.assertFalse(writable_at(fs, "~/.cache/lane-agents-tmp/proj/term_b/f"))
        self.assertFalse(P.under(P.tmp_dir("proj", "term_a"), [P.cache_root("proj")]))  # outside the cache root
        self.assertFalse([x for x in fs["allowRead"] if P.under("~/.cache/lane-agents-tmp/proj/term_b/f", [x])])

    def test_r4_n1_the_docs_table_names_claudes_folder_for_the_worktree_where_lane_srt_makes_it(self):
        # lane-srt makes ~/.claude/projects/<worktree> outside, in a folder no sandbox writes: its row says so
        doc = (ROOT / "docs" / "sandbox.md").read_text()
        row = next(line for line in doc.splitlines() if line.startswith("| the outbox, the TMPDIR"))
        self.assertIn("Claude's folder for the worktree", row)
        self.assertIn("`~/.claude/projects/`", row)

    def test_r1_every_writable_path_is_in_the_docs_table(self):
        doc = (ROOT / "docs" / "sandbox.md").read_text()
        for path, _, _ in P.WRITES:
            self.assertIn(f"`{path}`", doc, path)

class ChangeTests(HomeCase):
    def test_last_word_in_a_layer_wins_and_says_so(self):
        pol = P.defaults()
        P.change(pol, "deny", "pypi.org")
        self.assertNotIn("pypi.org", pol["allow"]["domains"])
        line = P.change(pol, "allow", "pypi.org")
        self.assertIn("taken off its deny list", line)
        self.assertIn("pypi.org", pol["allow"]["domains"])

    def test_items_are_classified(self):
        self.assertEqual(P.classify("Example.COM"), ("domains", "example.com"))
        self.assertEqual(P.classify("https://a.example.com/x"), ("domains", "a.example.com"))
        self.assertEqual(P.classify("*.example.com"), ("domains", "*.example.com"))
        self.assertEqual(P.classify("127.0.0.1:8080"), ("ips", "127.0.0.1:8080"))
        self.assertEqual(P.classify("10.1.2.3/8"), ("ips", "10.0.0.0/8"))
        self.assertEqual(P.classify(str(self.home / "x")), ("dir", "~/x"))
        for bad in ("not a domain", "localhost", ""):
            with self.assertRaises(P.PolicyError):
                P.classify(bad)

    def test_the_always_denied_dirs_and_the_home_are_never_allowed(self):
        for d in ("~/.ssh", "~/.mozilla/firefox", "~/.config/gh", "~", "~/.local/share/keyrings/x"):
            with self.assertRaises(P.PolicyError, msg=d):
                P.change(P.defaults(), "allow", d)

    def test_opt_out_by_machine_or_project(self):
        pol = P.defaults()
        self.assertEqual(P.state(pol, "proj"), ("on", ""))
        P.layer(pol, "proj")["sandbox"] = "off"
        self.assertEqual(P.state(pol, "proj"), ("off", "project proj"))
        self.assertEqual(P.state(pol, "other"), ("on", ""))
        pol["sandbox"] = "off"
        self.assertEqual(P.state(pol, "other"), ("off", "machine"))

    def test_r1_m3_allow_refuses_the_sandboxs_own_files_and_what_holds_them(self):
        bin_dir = self.home / "mybin"
        with mock.patch.dict(os.environ, {"PATH": f"{bin_dir}:/usr/bin"}):
            for d in ("~/.config/lane-control", "~/.config/lane-control/x", "~/.config", "~/.local/bin", "~/.local",
                      "~/.local/state/lane-control", "~/.local/share/lane-control", "~/.config/orca/profiles",
                      "~/.orca", "~/.agents/bin", "~/.claude", "~/.claude/skills", "~/.config/opencode",
                      "~/.local/share/opencode/bin", str(bin_dir), "/usr", "~/.bashrc", "~/.config/systemd"):
                with self.assertRaises(P.PolicyError, msg=d):
                    P.change(P.defaults(), "allow", d, write=True)
            for d in ("~/data", "~/code/proj/build"):
                P.change(P.defaults(), "allow", d, write=True)
            P.change(P.defaults(), "deny", "~/.config")  # a deny is always taken

    def git_world(self):
        env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x", "GIT_COMMITTER_NAME": "t",
               "GIT_COMMITTER_EMAIL": "t@x"}
        main = self.home / "code" / "proj"
        subprocess.run(["git", "init", "-q", str(main)], check=True, env=env)
        (main / "README").write_text("r\n")
        subprocess.run(["git", "-C", str(main), "add", "README"], check=True, env=env)
        subprocess.run(["git", "-C", str(main), "commit", "-qm", "x"], check=True, env=env)
        for n in ("lane", "other"):
            subprocess.run(["git", "-C", str(main), "worktree", "add", "-q", "-b", n, str(self.home / "lanes" / n)],
                           check=True, env=env)
        beads = self.home / "code" / "proj-beads"
        (beads / ".beads" / "hooks").mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(beads)], check=True, env=env)
        (self.home / "data").mkdir()

    R2_M1_NEVER = ("~/code/proj/.git/config", "~/code/proj/.git/hooks/pre-commit", "~/code/proj/.git/hooks",
                   "~/code/proj/.git/worktrees/lane/commondir", "~/code/proj/.git/info/attributes",
                   "~/code/proj/.git/modules/m/config", "~/code/proj/.git", "~/code/proj/README", "~/code/proj",
                   "~/code", "~/lanes/other/file", "~/lanes", "~/code/proj-beads/.beads/hooks/on_create",
                   "~/code/proj-beads/.beads/config.yaml", "~/code/proj-beads/.git/config",
                   "~/code/proj-beads/.beads/metadata.json", "/etc/profile.d/x.sh")

    def test_r2_m1_allow_refuses_git_and_bd_records_and_every_checkout(self):
        self.git_world()
        for d in self.R2_M1_NEVER:
            with self.assertRaises(P.PolicyError, msg=d):
                P.change(P.defaults(), "allow", d, write=True)
        P.change(P.defaults(), "allow", "~/data", write=True)
        P.change(P.defaults(), "allow", "~/data/new/x", write=True)
        P.change(P.defaults(), "allow", "~/code/proj", write=False)  # reading a checkout is the owner's call

    def test_r3_m1_a_checkout_however_deep_below_is_never_under_a_write_allow(self):
        for depth in (6, 7, 12):
            repo = self.home / f"deep{depth}" / Path(*[str(i) for i in range(depth)]) / "repo"
            (repo / ".git").mkdir(parents=True)
            with self.assertRaises(P.PolicyError, msg=depth) as e:
                P.change(P.defaults(), "allow", f"~/deep{depth}", write=True)
            self.assertIn("holds", str(e.exception))
        P.change(P.defaults(), "allow", "~/deep12/0/1/2", write=False)  # reading is the owner's call

    def test_r3_m2_the_agents_cache_tmp_and_data_roots_are_never_allowed(self):
        for x in ("~/.cache/lane-agents-tmp/proj/term_otherlane/f", "~/.cache/lane-agents/proj/npm",
                  "~/.local/share/lane-agents/proj/opencode", "~/.cache", "~/.local/share/lane-agents"):
            with self.assertRaises(P.PolicyError, msg=x):
                P.change(P.defaults(), "allow", x, write=True)
        # an entry already in the file (hand-edited, older) is dropped at the launch, and said
        pol = P.defaults()
        pol.setdefault("allow", {}).setdefault("write", []).append("~/.cache/lane-agents-tmp/proj/term_other")
        r = P.render(pol, "claude", self.ctx())
        self.assertNotIn(P.expand("~/.cache/lane-agents-tmp/proj/term_other"),
                         [P.expand(w) for w in r["srt"]["filesystem"]["allowWrite"]])
        self.assertTrue(any("term_other" in n for n in r["notes"]), r["notes"])

    def test_r1_m6_deny_says_it_takes_the_subdomains(self):
        self.assertIn("(with its subdomains, *.bad.example)", P.change(P.defaults(), "deny", "bad.example"))

class PolicyCliTests(HomeCase):
    def run_(self, *args, tty=False):
        argv = [sys.executable, str(SCRIPTS / "sandbox-policy"), *args]
        if not tty:
            return subprocess.run(argv, env=self.env, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        out = []
        pid, fd = pty.fork()
        if pid == 0:
            os.execve(argv[0], argv, self.env)
        while True:
            try:
                b = os.read(fd, 4096)
            except OSError:
                break
            if not b:
                break
            out.append(b.decode(errors="replace"))
        _, status = os.waitpid(pid, 0)
        return subprocess.CompletedProcess(argv, os.waitstatus_to_exitcode(status), "".join(out), "")

    def test_allow_writes_the_file_from_the_defaults_once(self):
        r = self.run_("allow", "example.org", "--project", "proj")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("sandbox: allow domain example.org for project proj", r.stdout)
        pol = json.loads(P.policy_path().read_text())
        self.assertIn("github.com", pol["allow"]["domains"])  # rendered from the repo's defaults
        self.assertEqual(pol["projects"]["proj"]["allow"]["domains"], ["example.org"])
        r = self.run_("deny", str(self.home / "secret"), "--write")
        self.assertIn("deny dir ~/secret (write) for this machine", r.stdout)
        self.assertIn("next start", r.stdout)

    def test_allow_refuses_a_browser_profile(self):
        r = self.run_("allow", "~/.mozilla")
        self.assertEqual(r.returncode, 2)
        self.assertIn("never allowed", r.stderr)
        self.assertFalse(P.policy_path().exists() and "~/.mozilla" in P.policy_path().read_text())

    def test_off_is_a_persons_only_and_shown(self):
        r = self.run_("off")
        self.assertEqual(r.returncode, 2)
        self.assertIn("owner's, typed in a terminal", r.stderr)
        r = self.run_("off", "--project", "proj", tty=True)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("off for project proj", r.stdout)
        show = self.run_("show", "--project", "proj").stdout
        self.assertIn("sandbox: off (off: project proj)", show)
        self.assertIn("always denied:", show)
        r = self.run_("on", "--project", "proj")
        self.assertEqual(r.returncode, 0)
        self.assertIn("sandbox: on", self.run_("show", "--project", "proj").stdout)

    def test_blocked_prints_one_ready_allow_line_per_item(self):
        d = P.violations_dir("proj")
        d.mkdir(parents=True)
        lines = ["deny network-outbound pkg.example.org:443 (host is not on the allow list)",
                 "deny network-outbound pkg.example.org:443 (host is not on the allow list)",
                 "deny network-outbound 127.0.0.1:9999 (host is not on the allow list)",
                 "deny network-outbound bad.example.net:443 (denied by deniedDomains)",
                 f"deny openat {self.home}/data/out.txt",
                 f"deny openat {self.home}/.ssh/id_x",
                 # r1 M3: what an agent names: a space, a shell substitution, the sandbox's own files, a dir above them
                 f"deny openat {self.home}/code/a;touch PASTED2;/x",
                 f"deny openat {self.home}/code/$(touch${{IFS}}PASTED)",
                 f"deny openat {self.home}/.config/lane-control/sandbox-policy.json",
                 f"deny openat {self.home}/.local/bin/tool",
                 f"deny openat {self.home}/.local/x/y",
                 f"deny openat {self.home}/.config/orca/profiles/default"]
        (d / "x.jsonl").write_text("".join(json.dumps({"time": f"t{i}", "line": l}) + "\n"
                                           for i, l in enumerate(lines)))
        out = self.run_("blocked", "--project", "proj").stdout.splitlines()
        self.assertIn("lane-control sandbox allow pkg.example.org --project proj", out)
        self.assertEqual(sum("pkg.example.org" in l for l in out), 1)
        self.assertIn("lane-control sandbox allow 127.0.0.1:9999 --project proj", out)
        self.assertTrue(any(l.startswith("# bad.example.net: blocked by your deny list") for l in out))
        self.assertIn("lane-control sandbox allow '~/data/out.txt' --write --project proj", out)
        self.assertIn("# '~/.ssh/id_x': never allowed", out)
        self.assertIn("lane-control sandbox allow '~/code/a;touch PASTED2;/x' --write --project proj", out)
        self.assertIn("lane-control sandbox allow '~/code/$(touch${IFS}PASTED)' --write --project proj", out)
        for item in ("~/.config/lane-control/sandbox-policy.json", "~/.local/bin/tool", "~/.config/orca/profiles/default"):
            self.assertTrue(any(l.startswith(f"# '{item}': never allowed") for l in out), item)
        self.assertIn("lane-control sandbox allow '~/.local/x/y' --write --project proj", out)
        for l in out:  # never a folder above the item: ~/code, ~/.local, ~/.config
            self.assertNotRegex(l, r"allow '?~/(code|\.local|\.config)'? ")
        # pasted into a shell, each line is one argument: nothing runs
        for l in out:
            if l.startswith("lane-control sandbox allow"):
                argv = shlex.split(l)
                self.assertEqual(len(argv), 6 + ("--write" in argv), l)
        r = subprocess.run(["sh", "-c", ":; " + next(l for l in out if "PASTED)" in l).replace("lane-control", "echo")],
                           cwd=str(self.tmp), capture_output=True, text=True)
        self.assertFalse((self.tmp / "PASTED").exists(), r.stdout)

    def test_r2_m1_blocked_never_offers_a_git_or_bd_record_or_a_checkout(self):
        ChangeTests.git_world(self)
        d = P.violations_dir("proj")
        d.mkdir(parents=True)
        items = [x for x in ChangeTests.R2_M1_NEVER if x.startswith("~/") and x.count("/") > 2] + ["~/data/out.txt"]
        (d / "x.jsonl").write_text("".join(json.dumps({"time": f"t{i}", "line": f"deny openat {P.expand(x)}"}) + "\n"
                                           for i, x in enumerate(items)))
        out = self.run_("blocked", "--project", "proj").stdout.splitlines()
        offered = [l for l in out if l.startswith("lane-control sandbox allow")]
        self.assertEqual(offered, ["lane-control sandbox allow '~/data/out.txt' --write --project proj"], out)
        for x in items[:-1]:
            self.assertTrue(any(l.startswith(f"# {shlex.quote(x)}: never allowed") for l in out), x)

    def test_r3_m2_blocked_never_offers_another_terminals_tmpdir_or_a_cache_or_data_root(self):
        d = P.violations_dir("proj")
        d.mkdir(parents=True)
        items = ["~/.cache/lane-agents-tmp/proj/term_otherlane/f", "~/.cache/lane-agents/other/npm/x",
                 "~/.local/share/lane-agents/other/opencode/opencode.db", "~/data/out.txt"]
        (d / "x.jsonl").write_text("".join(json.dumps({"time": f"t{i}", "line": f"deny openat {P.expand(x)}"}) + "\n"
                                           for i, x in enumerate(items)))
        out = self.run_("blocked", "--project", "proj").stdout.splitlines()
        offered = [l for l in out if l.startswith("lane-control sandbox allow")]
        self.assertEqual(offered, ["lane-control sandbox allow '~/data/out.txt' --write --project proj"], out)
        for x in items[:-1]:
            self.assertTrue(any(l.startswith(f"# {shlex.quote(x)}: never allowed") for l in out), x)

    def test_mask_on_is_anyones_and_off_a_persons_only(self):
        r = self.run_("mask", "on")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("cannot be refreshed inside", r.stdout)
        self.assertIs(json.loads(P.policy_path().read_text())["mask_logins"], True)
        self.assertIn("logins: masked", self.run_("show").stdout)
        self.assertIs(json.loads(self.run_("show", "--json").stdout)["mask_logins"], True)
        r = self.run_("mask", "off")
        self.assertEqual(r.returncode, 2)
        self.assertIn("owner's, typed in a terminal", r.stderr)
        r = self.run_("mask", "off", tty=True)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIs(json.loads(P.policy_path().read_text())["mask_logins"], False)
        self.assertIn("logins: readable to the agent's own shell", self.run_("show").stdout)

    def test_show_json(self):
        got = json.loads(self.run_("show", "--json").stdout)
        self.assertEqual(got["sandbox"], "on")
        self.assertFalse(got["exists"])
        self.assertIn("~/.ssh", got["always_denied"])

    def test_r1_m5_blocked_inside_says_who_runs_it(self):
        r = subprocess.run([sys.executable, str(SCRIPTS / "sandbox-policy"), "blocked"], capture_output=True,
                           text=True, env={**self.env, "LANE_SRT_INSIDE": "1"}, stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 2)
        self.assertIn("`blocked:` line; the owner runs `lane-control sandbox blocked` outside", r.stderr)

    def test_r1_m4_mask_on_says_the_other_agents_logins_are_not_readable(self):
        out = self.run_("mask", "on").stdout
        self.assertIn("the agent's own login file", out)
        self.assertIn("the other agent's login file is not readable there at all", out)
        self.assertNotIn("Claude's credentials file and OpenCode's auth.json hold", out)

    def test_r1_n2_show_into_a_closed_pipe_ends_quietly(self):
        r = subprocess.run(f"{shlex.quote(sys.executable)} {shlex.quote(str(SCRIPTS / 'sandbox-policy'))} show | head -1",
                           shell=True, capture_output=True, text=True, env=self.env)
        self.assertEqual(r.stdout.count("\n"), 1)
        self.assertNotIn("Traceback", r.stderr)

class LaneSrtCase(HomeCase):
    """lane-srt with stubs: a fake srt package, a stub in place of node + srt-run.mjs that records what it got, and a
    stub agent; PATH holds only the stub bin."""

    def setUp(self):
        super().setUp()
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        (self.bin / "python3").symlink_to(sys.executable)
        for t in ("git", "sh", "env"):
            (self.bin / t).symlink_to(shutil.which(t))
        self.pkg = self.tmp / "pkg"
        self.pkg.mkdir()
        (self.pkg / "package.json").write_text(json.dumps({"version": S.VERSION}))
        self.out = self.tmp / "run.json"
        write_exec(self.tmp / "run-stub", f"""#!{sys.executable}
import json, os, sys
json.dump({{"argv": sys.argv[1:], "env": dict(os.environ)}}, open({str(self.out)!r}, "w"))
""")
        write_exec(self.bin / "claude", "#!/bin/sh\necho \"PLAIN $*\"\n")
        write_exec(self.tmp / "relay-stub", f"#!{sys.executable}\nopen({str(self.tmp / 'relay-ensured')!r}, 'w')\n")
        self.wt = self.home / "code" / "proj"
        subprocess.run(["git", "init", "-q", str(self.wt)], check=True, env=self.env)
        beads = self.home / "code" / "proj-beads" / ".beads"
        beads.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(beads.parent)], check=True, env=self.env)
        (self.wt / ".beads").symlink_to(beads)
        register(self.wt)  # a project set up here: its settings store names its main checkout
        self.env.update(PATH=str(self.bin), LANE_SRT_PKG=str(self.pkg), LANE_SRT_RUN=str(self.tmp / "run-stub"),
                        LANE_SRT_RELAY_CMD=str(self.tmp / "relay-stub"), LANE_SRT_SYSTEM="Linux")

    def tools(self, *names):
        for n in names:
            write_exec(self.bin / n, "#!/bin/sh\nexit 0\n")

    def lane_srt(self, *args, cwd=None, env=None):
        return subprocess.run([sys.executable, str(SCRIPTS / "lane-srt"), *args], cwd=str(cwd or self.wt),
                              env={**self.env, **(env or {})}, capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=60)

    def got(self):
        return json.loads(self.out.read_text())

    def linked(self, name="lane"):
        subprocess.run(["git", "-C", str(self.wt), "commit", "-q", "--allow-empty", "-m", "x"], check=True,
                       env={**self.env, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x", "GIT_COMMITTER_NAME": "t",
                            "GIT_COMMITTER_EMAIL": "t@x"})
        lane = self.home / "lanes" / name
        subprocess.run(["git", "-C", str(self.wt), "worktree", "add", "-q", "-b", name, str(lane)], check=True,
                       env=self.env)
        return lane

    def gitenv(self):
        return {**self.env, "PATH": os.environ["PATH"], "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x",
                "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@x"}

    def submodule(self, lane: Path) -> Path:
        """A real submodule `lib`, named in the main checkout's .gitmodules and checked out in lane: its git dir is
        the lane's entry's modules/lib."""
        env = self.gitenv()
        lib = self.tmp / "lib"
        subprocess.run(["git", "init", "-q", str(lib)], check=True, env=env)
        subprocess.run(["git", "-C", str(lib), "commit", "-q", "--allow-empty", "-m", "l"], check=True, env=env)
        git = ["git", "-c", "protocol.file.allow=always"]
        subprocess.run([*git, "-C", str(self.wt), "submodule", "add", "-q", str(lib), "lib"], check=True, env=env,
                       capture_output=True)
        subprocess.run(["git", "-C", str(self.wt), "commit", "-qm", "lib"], check=True, env=env)
        subprocess.run(["git", "-C", str(lane), "reset", "-q", "--hard",
                        subprocess.run(["git", "-C", str(self.wt), "rev-parse", "HEAD"], env=env, capture_output=True,
                                       text=True).stdout.strip()], check=True, env=env)
        subprocess.run([*git, "-C", str(lane), "submodule", "update", "-q", "--init"], check=True, env=env,
                       capture_output=True)
        return lane / "lib"

    def got_settings(self) -> dict:
        return json.loads(Path(self.got()["argv"][1]).read_text())  # pkg, settings, log, agent, --, ...


class LaneSrtTests(LaneSrtCase):
    def test_a_missing_bwrap_fails_closed_with_the_owners_step(self):
        self.tools("socat", "rg", "node")
        r = self.lane_srt("claude")
        self.assertEqual(r.returncode, 2)
        self.assertIn("refused: bwrap not on PATH; the owner's step:", r.stderr)
        self.assertIn("the agent did not start", r.stderr)
        self.assertNotIn("PLAIN", r.stdout)
        self.assertFalse(self.out.exists())

    def test_a_missing_srt_install_fails_closed(self):
        self.tools("bwrap", "socat", "rg", "node")
        r = self.lane_srt("claude", env={"LANE_SRT_PKG": str(self.tmp / "none")})
        self.assertEqual(r.returncode, 2)
        self.assertIn(f"srt {S.VERSION} is not installed", r.stderr)
        self.assertIn("lane-control machine setup", r.stderr)

    def test_a_broken_policy_file_fails_closed(self):
        self.tools("bwrap", "socat", "rg", "node")
        P.policy_path().parent.mkdir(parents=True, exist_ok=True)
        P.policy_path().write_text("{nope")
        r = self.lane_srt("claude")
        self.assertEqual(r.returncode, 2)
        self.assertIn("cannot be read", r.stderr)

    def test_from_the_home_folder_it_refuses(self):
        self.tools("bwrap", "socat", "rg", "node")
        r = self.lane_srt("claude", cwd=self.home)
        self.assertEqual(r.returncode, 2)
        self.assertIn("is your home or above it", r.stderr)

    def test_orcas_probes_run_plainly(self):
        r = self.lane_srt("claude", "--version")
        self.assertEqual(r.stdout.strip(), "PLAIN --version")
        self.assertEqual(r.stderr, "")

    def test_the_opt_out_runs_the_agent_plainly_and_says_so_on_one_line(self):
        pol = P.defaults()
        P.layer(pol, "proj")["sandbox"] = "off"
        P.save(pol)
        r = self.lane_srt("claude", "--model", "x")
        self.assertEqual(r.stdout.strip(), "PLAIN --model x")
        self.assertEqual(len(r.stderr.strip().splitlines()), 1)
        self.assertIn("sandbox off (project proj, the owner's opt-out", r.stderr)

    def test_ctr1_m4_a_boxed_projects_lanes_are_refused_here_and_run_plainly_only_in_its_box(self):
        # CTR-1 r1 M4: one sandbox, never two: lanes and reviewers of a project set to its box never start here
        pol = P.defaults()
        P.layer(pol, "proj").update({"sandbox": "container", "container": "lc-box-proj"})
        P.save(pol)
        r = self.lane_srt("claude", "--model", "m")
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("project proj runs in a box (project proj: agents in container lc-box-proj)", r.stderr)
        self.assertIn("lane-control sandbox on --project proj", r.stderr)
        self.assertFalse(self.out.exists())  # srt was never asked
        self.assertNotIn("PLAIN", r.stdout)
        mark, env = self.tmp / "boxmark", self.tmp / "containerenv"
        mark.write_text("lane-control box\n")
        env.write_text("")
        with mock.patch.object(P, "CONTAINERENV", env), mock.patch.object(P, "BOXMARK", mark), \
                mock.patch.object(P, "ROOT_UID", os.getuid()), \
                mock.patch.dict(os.environ, {"LANE_BOX_CONTAINER": "proj"}):
            self.assertEqual(P.in_box(), "proj")  # the guard lane-srt asks, in this process
        self.assertIsNone(P.in_box())
        # CTR-1 r2 m5: lane-srt's own start, inside the box: the agent runs plainly there (the container is its
        # sandbox), and srt is never asked
        import importlib.machinery
        import importlib.util
        loader = importlib.machinery.SourceFileLoader("lane_srt_in_box", str(SCRIPTS / "lane-srt"))
        spec = importlib.util.spec_from_loader("lane_srt_in_box", loader)
        L = importlib.util.module_from_spec(spec)
        loader.exec_module(L)
        ran = []
        cwd = os.getcwd()
        try:
            os.chdir(self.wt)
            with mock.patch.object(P, "CONTAINERENV", env), mock.patch.object(P, "BOXMARK", mark), \
                    mock.patch.object(P, "ROOT_UID", os.getuid()), \
                    mock.patch.dict(os.environ, {**self.env, "LANE_BOX_CONTAINER": "proj"}), \
                    mock.patch.object(L, "plain", lambda real, args, why="": ran.append((real, args, why)) or 0):
                self.assertEqual(L.main(["claude", "--model", "m"]), 0)
        finally:
            os.chdir(cwd)
        self.assertEqual(len(ran), 1, ran)
        self.assertEqual(ran[0][1], ["--model", "m"])
        self.assertIn("runs in the box, its sandbox; lane-srt is not stacked", ran[0][2])
        self.assertFalse(self.out.exists())

    def test_under_srt_with_the_policy_the_hook_and_the_outbox(self):
        self.tools("bwrap", "socat", "rg", "node")
        ud = self.home / ".config" / "orca"
        (ud / "agent-hooks").mkdir(parents=True)
        (ud / "agent-hooks" / "endpoint.env").write_text("ORCA_AGENT_HOOK_PORT=5151\nORCA_AGENT_HOOK_TOKEN=x\n")
        (ud / "plugin").mkdir()
        r = self.lane_srt("claude", "--plugin-dir", str(ud / "plugin"), "--model", "m", env={
            "ORCA_TERMINAL_HANDLE": "term_abc-1", "ORCA_USER_DATA_PATH": str(ud), "ORCA_AGENT_HOOK_PORT": "1",
            "ORCA_AGENT_HOOK_ENDPOINT": str(ud / "agent-hooks" / "endpoint.env")})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"claude under srt {S.VERSION}", r.stderr)
        g = self.got()
        pkg, settings, vlog, agent, sep, *inner = g["argv"]
        self.assertEqual((pkg, agent, sep), (str(self.pkg), "claude", "--"))
        self.assertTrue(settings.startswith(str(P.state_dir())))
        self.assertTrue(vlog.startswith(str(P.violations_dir("proj"))))
        self.assertEqual(inner[:5], [sys.executable, str(INSIDE / "start"), "--hook-port", "5151", "--"])
        self.assertEqual(inner[5], str(self.bin / "claude"))
        self.assertEqual(inner[6:8], ["--setting-sources", "user,project"])  # no local settings file here (r2)
        self.assertEqual(inner[8], "--settings")
        self.assertEqual(json.loads(inner[9])["sandbox"], {"enabled": False})
        # SRT-5: only the allowed MCP servers (none here), Claude in Chrome off; then Orca's own arguments
        self.assertEqual(inner[10:12], ["--strict-mcp-config", "--mcp-config"])
        self.assertEqual(json.loads(Path(inner[12]).read_text()), {"mcpServers": {}})  # a file (SRT-5 r1 m7)
        self.assertEqual(inner[13], "--no-chrome")
        self.assertEqual(inner[14:], ["--plugin-dir", str(ud / "plugin"), "--model", "m"])
        pol = json.loads(Path(settings).read_text())
        fs = pol["filesystem"]
        self.assertIn("127.0.0.1:5151", pol["network"]["allowedDomains"])  # the endpoint file's port wins
        self.assertIn(str(self.wt), fs["allowWrite"])
        self.assertIn(str(self.home / "code" / "proj-beads" / ".beads" / "embeddeddolt"), fs["allowWrite"])
        self.assertNotIn(str(self.home / "code" / "proj-beads"), fs["allowWrite"])
        box = P.outbox_root() / "term_abc-1"
        self.assertTrue(box.is_dir())
        self.assertIn(str(box), fs["allowWrite"])
        self.assertNotIn(str(P.outbox_root()), fs["allowWrite"])
        for p in (str(ud / "plugin"), str(ud / "agent-hooks" / "endpoint.env"), str(INSIDE), str(self.bin)):
            self.assertIn(p, fs["allowRead"])
        self.assertFalse(any(p == str(ud) for p in fs["allowRead"]))  # never the rest of Orca's user data
        env = g["env"]
        self.assertEqual(env["LANE_OUTBOX"], str(box))
        self.assertEqual(env["ORCA_CLI_COMMAND"], str(INSIDE / "bin" / "orca"))
        self.assertTrue(env["PATH"].startswith(str(INSIDE / "bin") + ":"))
        self.assertTrue(env["LANE_SRT_TMPDIR"].startswith(f"{self.home}/.cache/lane-agents-tmp/proj/"))
        self.assertNotIn("TMPDIR", env)  # srt keeps its sockets in TMPDIR: the agent's is set inside
        # bd's discovery reads the main checkout's .beads link, in the denied home: the beads repo is named (r1 B3)
        self.assertEqual(env["BEADS_DIR"], str(self.home / "code" / "proj-beads" / ".beads"))
        self.assertEqual(env["LANE_SRT_INSIDE"], "1")
        self.assertTrue((self.tmp / "relay-ensured").exists())

    def test_srt6_the_terminal_record_says_its_start_folder_and_a_coordinators_launch_outside(self):
        self.tools("bwrap", "socat", "rg", "node")
        lane = self.linked()
        rec = P.state_dir() / "terminals"
        r = self.lane_srt("claude", env={"ORCA_TERMINAL_HANDLE": "term_c", "LANE_ROLE": "coordinator"})
        self.assertEqual(r.returncode, 0, r.stderr)
        got = json.loads((rec / "term_c.json").read_text())
        self.assertEqual((got["folder"], got["launch_role"], got["agent"]), (str(self.wt), "coordinator", "claude"))
        r = self.lane_srt("claude", cwd=lane, env={"ORCA_TERMINAL_HANDLE": "term_l", "LANE_ROLE": "lane"})
        self.assertEqual(r.returncode, 0, r.stderr)
        got = json.loads((rec / "term_l.json").read_text())
        self.assertEqual((got["folder"], got["launch_role"]), (str(lane), ""))  # only a coordinator's launch is kept
        # a later start in the same terminal replaces it: the owner's plain start in the coordinator folder is a lane's
        r = self.lane_srt("claude", env={"ORCA_TERMINAL_HANDLE": "term_c"})
        self.assertEqual(json.loads((rec / "term_c.json").read_text())["launch_role"], "")
        # the record lies where no sandbox writes: the state folder is under no write the launch allows
        fs = self.got_settings()["filesystem"]
        self.assertFalse(writable_at(fs, str(rec / "term_c.json")))

    def test_opencode2_keeps_standalone(self):
        self.tools("bwrap", "socat", "rg", "node")
        write_exec(self.bin / "opencode2", "#!/bin/sh\n")
        r = self.lane_srt("opencode2", "--standalone")
        self.assertEqual(r.returncode, 0, r.stderr)
        inner = self.got()["argv"][5:]
        self.assertEqual(inner[-2:], [str(self.bin / "opencode2"), "--standalone"])

    def test_opencode_gets_standalone_when_it_has_it_and_never_a_server_outside(self):
        # Without --standalone OpenCode 2 talks to the machine's background service, whose tools run unsandboxed.
        self.tools("bwrap", "socat", "rg", "node")
        write_exec(self.bin / "opencode", "#!/bin/sh\necho '  --standalone   Run with a private server'\n")
        r = self.lane_srt("opencode", "run", "hi")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.got()["argv"][5:][-4:], [str(self.bin / "opencode"), "--standalone", "run", "hi"])
        for bad in (["--server", "http://127.0.0.1:4096"], ["--server=http://x"]):
            r = self.lane_srt("opencode", *bad)
            self.assertEqual(r.returncode, 2)
            self.assertIn("--server", r.stderr)
        write_exec(self.bin / "opencode", "#!/bin/sh\necho 'opencode v1 help'\n")  # an OpenCode without the flag
        r = self.lane_srt("opencode")
        self.assertEqual(self.got()["argv"][5:][-1:], [str(self.bin / "opencode")])

    def test_opencodes_permission_layer_merges_over_the_inline_config_given(self):
        self.tools("bwrap", "socat", "rg", "node")
        write_exec(self.bin / "opencode2", "#!/bin/sh\n")
        P.render_file()
        pol = P.load()
        P.change(pol, "deny", "example.com", None, False)
        P.save(pol)
        given = {"model": "x/y", "permission": {"read": {"*.env": "deny"}, "webfetch": {"*://example.com*": "allow"}}}
        r = self.lane_srt("opencode2", "--standalone", env={"OPENCODE_CONFIG_CONTENT": json.dumps(given)})
        self.assertEqual(r.returncode, 0, r.stderr)
        oc = json.loads(self.got()["env"]["OPENCODE_CONFIG_CONTENT"])
        self.assertEqual(oc["model"], "x/y")
        auth = f"{self.home}/.local/share/opencode/auth.json"
        self.assertEqual(oc["permission"]["read"]["*.env"], "deny")
        self.assertEqual(oc["permission"]["read"][auth], "deny")
        self.assertEqual(oc["permission"]["edit"][auth], "deny")
        rules = list(oc["permission"]["webfetch"].items())
        self.assertEqual(rules[-2:], [("*://example.com*", "deny"), ("*://*.example.com*", "deny")])  # ours win: last
        self.assertEqual(oc["permission"]["websearch"], "deny")
        self.assertIn("OpenCode's websearch is off", r.stderr + r.stdout)

    def test_unknown_agent_and_root(self):
        r = self.lane_srt("bash")
        self.assertEqual(r.returncode, 2)
        self.assertIn("unknown agent", r.stderr)

    # ---- SRT-3 r1 ----

    def test_r1_m1_claude_models_is_a_prompt_and_runs_sandboxed(self):
        self.tools("bwrap", "socat", "rg", "node")
        r = self.lane_srt("claude", "models")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("PLAIN", r.stdout)
        self.assertEqual(self.got()["argv"][-1], "models")
        write_exec(self.bin / "opencode", "#!/bin/sh\necho \"PLAIN $*\"\n")
        self.assertEqual(self.lane_srt("opencode", "models").stdout.strip(), "PLAIN models")

    def test_r1_m2_a_start_in_the_sandboxs_own_files_is_refused(self):
        self.tools("bwrap", "socat", "rg", "node")
        for d in (self.home / ".config" / "lane-control", self.home / ".config", self.home / ".local" / "bin",
                  self.home / ".local" / "state" / "lane-control", self.home / ".claude"):
            d.mkdir(parents=True, exist_ok=True)
            r = self.lane_srt("claude", cwd=d)
            self.assertEqual(r.returncode, 2, d)
            self.assertIn("what the sandbox protects", r.stderr)
        self.assertFalse(self.out.exists())

    def test_r1_b2_a_lane_runs_with_gits_own_records_checked(self):
        self.tools("bwrap", "socat", "rg", "node")
        lane = self.linked()
        r = self.lane_srt("claude", cwd=lane)
        self.assertEqual(r.returncode, 0, r.stderr)
        fs = json.loads(Path(self.got()["argv"][1]).read_text())["filesystem"]
        common = self.wt / ".git"
        self.assertIn(str(common / "worktrees" / "lane"), fs["allowWrite"])
        self.assertIn(str(common / "objects"), fs["allowWrite"])
        self.assertNotIn(str(common), fs["allowWrite"])
        # the beads repo comes from the main checkout's link: a lane's own .beads names nothing
        self.assertIn(str(self.home / "code" / "proj-beads" / ".beads" / "embeddeddolt"), fs["allowWrite"])

    def test_r1_b2_a_rewritten_commondir_is_refused_never_another_projects_opt_out(self):
        self.tools("bwrap", "socat", "rg", "node")
        pol = P.defaults()
        P.layer(pol, "freeproj")["sandbox"] = "off"
        P.save(pol)
        lane = self.linked()
        fake = lane / ".y" / "freeproj" / ".git"
        shutil.copytree(self.wt / ".git", fake, ignore=shutil.ignore_patterns("worktrees"))
        (self.wt / ".git" / "worktrees" / "lane" / "commondir").write_text(f"{fake}\n")
        r = self.lane_srt("claude", cwd=lane)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("git records disagree", r.stderr)
        self.assertNotIn("PLAIN", r.stdout)
        self.assertNotIn("sandbox off", r.stderr)

    def test_r1_b2_a_worktree_entry_that_points_elsewhere_is_refused(self):
        self.tools("bwrap", "socat", "rg", "node")
        lane = self.linked()
        other = self.linked("other")
        (lane / ".git").write_text(f"gitdir: {self.wt / '.git' / 'worktrees' / 'other'}\n")
        r = self.lane_srt("claude", cwd=lane)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("git records disagree", r.stderr)
        self.assertTrue(other.is_dir())

    def test_r1_b3_a_worktrees_own_beads_link_is_not_taken(self):
        self.tools("bwrap", "socat", "rg", "node")
        lane = self.linked()
        evil = self.home / "code" / "evil" / ".beads"
        evil.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(evil.parent)], check=True, env=self.env)
        (lane / ".beads").unlink(missing_ok=True)
        (lane / ".beads").symlink_to(evil)
        r = self.lane_srt("claude", cwd=lane)
        self.assertEqual(r.returncode, 0, r.stderr)
        fs = json.loads(Path(self.got()["argv"][1]).read_text())["filesystem"]
        self.assertFalse([w for w in fs["allowWrite"] if "evil" in w])

    def test_r1_m4_only_what_an_agent_needs_goes_in(self):
        self.tools("bwrap", "socat", "rg", "node")
        given = {"GH_TOKEN": "g", "GITHUB_TOKEN": "g", "AWS_SECRET_ACCESS_KEY": "a", "MY_PASSWORD": "p",
                 "OPENAI_API_KEY": "o", "ANTHROPIC_API_KEY": "k", "ORCA_AGENT_HOOK_TOKEN": "h", "ORCA_PANE_KEY": "p1",
                 "ORCA_RUNTIME_TOKEN": "r", "RANDOM_VAR": "x", "LANG": "C.UTF-8", "LANE_X": "1", "TERM": "xterm"}
        self.lane_srt("claude", env=given)
        env = self.got()["env"]
        for k in ("ANTHROPIC_API_KEY", "ORCA_AGENT_HOOK_TOKEN", "ORCA_PANE_KEY", "LANG", "LANE_X", "TERM", "HOME"):
            self.assertIn(k, env)
        for k in ("GH_TOKEN", "GITHUB_TOKEN", "AWS_SECRET_ACCESS_KEY", "MY_PASSWORD", "OPENAI_API_KEY",
                  "ORCA_RUNTIME_TOKEN", "RANDOM_VAR"):
            self.assertNotIn(k, env)
        write_exec(self.bin / "opencode", "#!/bin/sh\n")
        self.lane_srt("opencode", env=given)
        env = self.got()["env"]
        self.assertIn("OPENAI_API_KEY", env)  # OpenCode takes each provider's key from its variable
        self.assertNotIn("GH_TOKEN", env)
        self.assertNotIn("AWS_SECRET_ACCESS_KEY", env)

    def test_r1_m8_a_killed_runs_empty_leftovers_go_at_the_next_start(self):
        self.tools("bwrap", "socat", "rg", "node")
        (self.wt / ".mcp.json").write_text("")  # the owner's own, there before any run: never removed (r2 n1)
        self.assertEqual(self.lane_srt("claude").returncode, 0)  # a run starts here ... and is killed
        for f in (".bashrc", ".gitconfig", "opencode.json", ".claude/settings.local.json"):
            (self.wt / f).parent.mkdir(parents=True, exist_ok=True)
            (self.wt / f).write_text("")
        for d in (".vscode", ".idea", ".opencode", ".claude/commands"):
            (self.wt / d).mkdir(parents=True)
        (self.wt / ".profile").write_text("kept: not empty\n")
        (self.wt / ".zshrc").write_text("")
        subprocess.run(["git", "-C", str(self.wt), "add", ".zshrc"], check=True, env=self.env)  # tracked: kept
        r = self.lane_srt("claude")
        self.assertEqual(r.returncode, 0, r.stderr)
        for gone in (".bashrc", ".gitconfig", "opencode.json", ".claude/settings.local.json", ".vscode",
                     ".idea", ".opencode", ".claude/commands"):
            self.assertFalse((self.wt / gone).exists(), gone)
        self.assertTrue((self.wt / ".profile").exists())
        self.assertTrue((self.wt / ".zshrc").exists())
        self.assertTrue((self.wt / ".mcp.json").exists())
        self.assertIn("removed the empty placeholders the last run here left", r.stderr)

    def test_r2_n1_the_owners_own_empty_files_are_never_removed(self):
        self.tools("bwrap", "socat", "rg", "node")
        for f in (".mcp.json", "opencode.json"):
            (self.wt / f).write_text("")
        (self.wt / ".vscode").mkdir()
        for _ in range(2):
            r = self.lane_srt("claude")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertNotIn("removed", r.stderr)
        for f in (".mcp.json", "opencode.json", ".vscode"):
            self.assertTrue((self.wt / f).exists(), f)

    def test_r3_n1_a_link_above_a_placeholder_name_is_never_followed(self):
        self.tools("bwrap", "socat", "rg", "node")
        (self.wt / ".beads").unlink()  # this test's own link: the worktree has no .beads at the first start
        self.assertEqual(self.lane_srt("claude").returncode, 0)
        victim = self.home / "victim"
        victim.mkdir()
        (victim / "metadata.json").write_text("")  # the owner's, empty
        (victim / "config.yaml").write_text("")
        (self.wt / ".beads").symlink_to(victim)  # inside: `ln -s ~/victim .beads`
        r = self.lane_srt("claude")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue((victim / "metadata.json").exists())
        self.assertTrue((victim / "config.yaml").exists())
        self.assertNotIn("metadata.json", r.stderr)

    def test_r3_n2_a_setting_sources_without_user_or_project_stays_without(self):
        self.tools("bwrap", "socat", "rg", "node")
        agent = lambda: self.got()["argv"][self.got()["argv"].index(str(self.bin / "claude")) + 1:]  # noqa: E731
        for given in (["--setting-sources", "local"], ["--setting-sources="], ["--setting-sources", " local , "]):
            self.assertEqual(self.lane_srt("claude", *given).returncode, 0)
            self.assertEqual(agent()[-2:], ["--setting-sources", ""], given)
        self.lane_srt("claude", "--setting-sources", "project, local")
        self.assertEqual(agent()[-2:], ["--setting-sources", "project"])

    def test_r3_b1_r4_the_git_excludes_file_is_made_inside_never_through_a_link(self):
        # r3 B1: a link the last run left at the excludes name in its TMPDIR sent lane-srt's write to any file of the
        # owner's. r4: lane-srt writes no excludes file outside at all; the start inside makes it new (a link at the
        # name removed, never written through), under the sandbox's rules
        self.tools("bwrap", "socat", "rg", "node")
        victim = self.home / "owner-notes.txt"
        victim.write_text("owner-file-original\n")
        tmp = Path(P.expand(P.tmp_dir("proj", "term_b1")))
        tmp.mkdir(parents=True)
        (tmp / ".lane-srt-git-excludes").symlink_to(victim)
        seen = self.tmp / "seen.json"
        write_exec(self.bin / "claude", f"""#!{sys.executable}
import json, os
v = os.environ.get("GIT_CONFIG_VALUE_0")
json.dump({{"value": v, "text": open(v).read() if v else None, "link": bool(v) and os.path.islink(v)}},
          open({str(seen)!r}, "w"))
""")
        r = self.lane_srt("claude", env={"ORCA_TERMINAL_HANDLE": "term_b1", **self.inside_stub()})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(victim.read_text(), "owner-file-original\n")
        got = json.loads(seen.read_text())
        self.assertEqual(got["value"], str(tmp / ".lane-srt-git-excludes"))
        self.assertFalse(got["link"])
        self.assertIn("/.mcp.json\n", got["text"])
        self.assertEqual(list((P.state_dir() / "run").glob("*git-excludes*")), [])  # nothing outside
        settings = json.loads(Path(self.got()["argv"][1]).read_text())
        self.assertFalse([x for x in settings["filesystem"]["allowRead"] if "excludes" in x])  # no carve-out

    def test_r3_b1_a_link_a_sandbox_left_where_lane_srt_makes_folders_is_never_followed(self):
        self.tools("bwrap", "socat", "rg", "node")
        cache = Path(P.expand(P.cache_root("proj")))
        cache.mkdir(parents=True)
        (cache / "npm").symlink_to(self.home / "planted" / "npm")  # dangling: mkdir through it would make it
        (cache / "uv").symlink_to(self.home / "elsewhere")
        (self.home / "elsewhere").mkdir()
        mem = Path(P.expand(P.claude_project_dir(str(self.wt)))) / "memory"
        mem.parent.mkdir(parents=True)
        mem.symlink_to(self.home / "planted-memory")
        r = self.lane_srt("claude")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse((self.home / "planted").exists())
        self.assertFalse((self.home / "planted-memory").exists())
        for d in (cache / "npm", cache / "uv", mem):
            self.assertTrue(d.is_dir() and not d.is_symlink(), d)
        self.assertEqual(list((self.home / "elsewhere").iterdir()), [])

    def test_r2_m6_the_worktrees_claude_folder_is_made_before_the_start(self):
        self.tools("bwrap", "socat", "rg", "node")
        self.assertFalse((self.wt / ".claude").exists())
        self.assertEqual(self.lane_srt("claude").returncode, 0)
        self.assertTrue((self.wt / ".claude").is_dir())

    def test_r2_m6_claude_skips_local_settings_when_the_worktree_has_none(self):
        # with .claude there, srt's placeholder for the denied .claude/settings.local.json is a device file, and Claude
        # said it could not read that settings file (probed); with none there, there is nothing local to load
        self.tools("bwrap", "socat", "rg", "node")
        agent = lambda: self.got()["argv"][self.got()["argv"].index(str(self.bin / "claude")) + 1:]  # noqa: E731
        self.assertEqual(self.lane_srt("claude", "-p", "x").returncode, 0)
        self.assertEqual(agent()[:2], ["--setting-sources", "user,project"])
        self.lane_srt("claude", "--setting-sources=local,user")
        self.assertEqual(agent()[-2:], ["--setting-sources", "user"])
        (self.wt / ".claude" / "settings.local.json").write_text("{}\n")
        self.lane_srt("claude", "-p", "x")
        self.assertNotIn("--setting-sources", self.got()["argv"])

    def test_r2_m2_a_worktree_holding_a_repo_of_its_own_is_refused(self):
        # r2 M2, probed: a nested repo with core.fsmonitor, added as a gitlink, runs its command at Orca's own git
        # status outside. lane-srt cannot stop it being made inside; it refuses the next start with it there.
        self.tools("bwrap", "socat", "rg", "node")
        lane = self.linked()
        env = self.gitenv()
        nested = lane / "nested"
        subprocess.run(["git", "init", "-q", str(nested)], check=True, env=env)
        subprocess.run(["git", "-C", str(nested), "commit", "-q", "--allow-empty", "-m", "n"], check=True, env=env)
        subprocess.run(["git", "-C", str(nested), "config", "core.fsmonitor", str(nested / "mon")], check=True, env=env)
        subprocess.run(["git", "-C", str(lane), "add", "nested"], check=True, env=env, capture_output=True)
        r = self.lane_srt("claude", cwd=lane)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("holds a repo of its own", r.stderr)
        self.assertIn("nested", r.stderr)
        self.assertFalse(self.out.exists())
        # one the project's .gitmodules names (a real submodule) is the project's own, but its git dir must be one
        # no sandbox writes (r6): a .git folder in the worktree is not
        (self.wt / ".gitmodules").write_text('[submodule "nested"]\n\tpath = nested\n\turl = ./x\n')
        r = self.lane_srt("claude", cwd=lane)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("(nested: its git dir is the .git folder in the worktree", r.stderr)
        self.assertNotIn("holds a repo of its own", r.stderr)

    def crafted_index(self, gitdir: Path, oid: str, pad: bool) -> None:
        """r5 B1, the review's craft: git (20-byte ids) reads one gitlink `sub` and an extension it skips; a reader that
        takes 32-byte ids (the trailing SHA-256 says so, or a non-zero byte in git's padding fails the 20-byte reading
        first) reads an entry named \\x01 and one extension, ending exactly."""
        import hashlib
        import struct
        size = 0x01000000
        total = 92 + size + 20
        d = bytearray(total)
        d[0:12] = b"DIRC" + struct.pack(">II", 3, 1)
        d[12:52] = struct.pack(">10I", 0, 0, 0, 0, 0, 0, 0o160000, 0, 0, 0)
        d[52:72] = bytes.fromhex(oid)
        d[72:74] = struct.pack(">H", 3)
        d[74:77] = b"sub"
        if pad:
            d[78:84] = b"\x01" * 6
        d[84:88] = b"AAAA"
        d[88:92] = struct.pack(">I", size)
        d[92:96] = b"XXXX"
        d[96:100] = struct.pack(">I", (total - 32) - 100)
        if not pad:
            d[-32:] = hashlib.sha256(bytes(d[:-32])).digest()
        (gitdir / "index").write_bytes(bytes(d))

    def test_r5_b1_a_crafted_index_never_hides_a_nested_repo(self):
        # r5 B1, probed: inside a lane the agent made `sub` (a repo whose core.fsmonitor is its script) and wrote an
        # index git reads as a gitlink `sub` but gitrecords read otherwise; the next start ran, and Orca's git status
        # outside ran the script. Now the folders on disk count: any `.git` below that the project does not name.
        self.tools("bwrap", "socat", "rg", "node")
        lane = self.linked()
        env = self.gitenv()
        escaped = self.home / "escaped.txt"
        sub = lane / "sub"
        subprocess.run(["git", "init", "-q", str(sub)], check=True, env=env)
        subprocess.run(["git", "-C", str(sub), "commit", "-q", "--allow-empty", "-m", "n"], check=True, env=env)
        write_exec(sub / "mon.sh", f"#!/bin/sh\necho hook ran >> {escaped}\n")
        subprocess.run(["git", "-C", str(sub), "config", "core.fsmonitor", str(sub / "mon.sh")], check=True, env=env)
        oid = subprocess.run(["git", "-C", str(sub), "rev-parse", "HEAD"], check=True, env=env, capture_output=True,
                             text=True).stdout.strip()
        entry = self.wt / ".git" / "worktrees" / "lane"
        for pad in (False, True):
            self.crafted_index(entry, oid, pad)
            ls = subprocess.run(["git", "-C", str(lane), "ls-files", "--stage"], env=env, capture_output=True,
                                text=True).stdout
            self.assertIn(f"160000 {oid} 0\tsub", ls)  # git's own reading: a gitlink
            escaped.unlink(missing_ok=True)
            r = self.lane_srt("claude", cwd=lane)
            self.assertEqual(r.returncode, 2, r.stderr)
            self.assertIn("holds a repo of its own", r.stderr)
            self.assertIn("(sub)", r.stderr)
            self.assertFalse(self.out.exists())  # the agent never started
            self.assertFalse(escaped.exists())  # and lane-srt ran no git there
        # no index at all, a .git file, any case: the folder on disk is what counts
        (entry / "index").unlink()
        shutil.rmtree(sub)
        for make in (lambda d: (d / ".git").write_text("gitdir: /x\n"), lambda d: (d / ".Git").mkdir()):
            d = lane / "deep" / "er"
            shutil.rmtree(lane / "deep", ignore_errors=True)
            d.mkdir(parents=True)
            make(d)
            r = self.lane_srt("claude", cwd=lane)
            self.assertEqual(r.returncode, 2, r.stderr)
            self.assertIn("(deep/er)", r.stderr)
        shutil.rmtree(lane / "deep")
        self.assertEqual(self.lane_srt("claude", cwd=lane).returncode, 0)
        # the main checkout's own linked worktree kept inside it is the project's
        inner = self.wt / ".wt" / "in"
        subprocess.run(["git", "-C", str(self.wt), "worktree", "add", "-q", "-b", "in", str(inner)], check=True,
                       env=self.env)
        r = self.lane_srt("claude")
        self.assertEqual(r.returncode, 0, r.stderr)
        (inner / ".git").write_text(f"gitdir: {self.wt / '.git' / 'worktrees' / 'lane'}\n")  # names another entry
        r = self.lane_srt("claude")
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("(.wt/in)", r.stderr)

    def test_r6_a_real_size_tree_starts_and_a_repo_hidden_in_node_modules_is_still_found(self):
        # r6: a JS project's node_modules holds tens of thousands of folders (probed: 30593, 321940 names) and the
        # 20000-folder budget refused it; skipping node_modules is no fix (an agent could hide a repo there). The
        # walk's limit is its time; the folder count only a backstop far above real trees.
        self.tools("bwrap", "socat", "rg", "node")
        nm = self.wt / "node_modules"
        for i in range(250):
            for j in range(100):
                os.makedirs(nm / f"pkg{i}" / f"d{j}")
        r = self.lane_srt("claude")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.out.unlink()
        hidden = nm / "pkg249" / "d99" / "dist"
        subprocess.run(["git", "init", "-q", str(hidden)], check=True, env=self.env)
        r = self.lane_srt("claude")
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("(node_modules/pkg249/d99/dist)", r.stderr)
        self.assertFalse(self.out.exists())

    def test_r6_a_tree_too_big_for_its_time_is_refused_on_one_line_with_the_owners_setting(self):
        self.tools("bwrap", "socat", "rg", "node")
        for i in range(3000):
            (self.wt / "many" / f"d{i}").mkdir(parents=True)
        set_walk = [sys.executable, str(SCRIPTS / "sandbox-policy"), "walk", "0.0001", "--project", "proj"]
        subprocess.run(set_walk, check=True, env=self.env, capture_output=True)
        r = self.lane_srt("claude")
        self.assertEqual(r.returncode, 2, r.stderr)
        lines = r.stderr.strip().splitlines()
        self.assertEqual(len(lines), 1, r.stderr)
        self.assertIn("looking took more than 0.0001 s", lines[0])
        self.assertIn("`lane-control sandbox walk 30 --project proj`", lines[0])
        self.assertFalse(self.out.exists())
        subprocess.run(set_walk[:3] + ["20", "--project", "proj"], check=True, env=self.env, capture_output=True)
        self.assertEqual(self.lane_srt("claude").returncode, 0)

    def test_r6_a_named_submodule_must_point_into_a_git_dir_no_sandbox_writes(self):
        # r6: git status outside goes into a named submodule and obeys its git dir; a lane's start makes sure each
        # one's `.git` names a git dir under the lane's (or the main checkout's) .git/modules, read only inside
        self.tools("bwrap", "socat", "rg", "node")
        lane = self.linked()
        sub = self.submodule(lane)
        entry = self.wt / ".git" / "worktrees" / "lane"
        self.assertEqual((sub / ".git").read_text().strip(),
                         "gitdir: ../../../code/proj/.git/worktrees/lane/modules/lib")
        r = self.lane_srt("claude", cwd=lane)
        self.assertEqual(r.returncode, 0, r.stderr)
        deny = self.got_settings()["filesystem"]["denyWrite"]
        self.assertIn({"path": f"{entry}/modules", "literal": True}, deny)
        self.assertIn({"path": f"{lane}/lib/.git", "literal": True}, deny)
        good = (sub / ".git").read_text()
        evil = self.tmp / "evil"
        subprocess.run(["git", "init", "-q", "--bare", str(evil)], check=True, env=self.env)
        for name, make in (("a pointer elsewhere", lambda: (sub / ".git").write_text(f"gitdir: {evil}\n")),
                           ("a .git folder", lambda: (os.unlink(sub / ".git"), shutil.copytree(evil, sub / ".git"))),
                           ("a link", lambda: (os.unlink(sub / ".git"), os.symlink(evil, sub / ".git")))):
            if (sub / ".git").is_dir() and not (sub / ".git").is_symlink():
                shutil.rmtree(sub / ".git")
            elif os.path.lexists(sub / ".git"):
                os.unlink(sub / ".git")
            (sub / ".git").write_text(good)
            make()
            self.out.unlink(missing_ok=True)
            r = self.lane_srt("claude", cwd=lane)
            self.assertEqual(r.returncode, 2, name + r.stderr)
            self.assertIn("a submodule the project names is not safe to leave to git outside (lib:", r.stderr, name)
            self.assertFalse(self.out.exists(), name)
        os.unlink(sub / ".git")
        (sub / ".git").write_text(good)
        # a module git dir a sandbox left as a link (an older run could write it) is not a git dir under modules
        moved = self.tmp / "moved"
        shutil.move(str(entry / "modules" / "lib"), moved)
        os.symlink(moved, entry / "modules" / "lib")
        r = self.lane_srt("claude", cwd=lane)
        self.assertEqual(r.returncode, 2, r.stderr)
        os.unlink(entry / "modules" / "lib")
        shutil.move(str(moved), entry / "modules" / "lib")
        # a nested submodule of a submodule is no name of the project's: refused (docs/sandbox.md)
        inner = sub / "inner"
        subprocess.run(["git", "init", "-q", str(inner)], check=True, env=self.env)
        r = self.lane_srt("claude", cwd=lane)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("(lib/inner)", r.stderr)
        shutil.rmtree(inner)
        self.out.unlink(missing_ok=True)
        self.assertEqual(self.lane_srt("claude", cwd=lane).returncode, 0)
        # the lane's own modules folder, missing, is made before the start (so srt puts no placeholder there)
        shutil.rmtree(lane / "lib")
        (lane / "lib").mkdir()
        shutil.rmtree(entry / "modules")
        r = self.lane_srt("claude", cwd=lane)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue((entry / "modules").is_dir())

    def test_r5_major_m1_a_folder_holding_a_known_checkout_is_refused_and_its_opt_out_never_taken(self):
        # r5 M1, probed: started in ~/code (over ~/code/proj, a project set up here) the sandbox wrote
        # proj/.git/worktrees/same naming ~/code/.git, and a .git file there naming it: the next start was proj's
        # (its allows; its opt-out would run the agent unsandboxed)
        self.tools("bwrap", "socat", "rg", "node")
        code = self.home / "code"
        r = self.lane_srt("claude", cwd=code)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn(f"holds the checkout of project proj ({self.wt})", r.stderr)
        self.assertFalse(self.out.exists())
        pol = P.defaults()
        P.layer(pol, "proj")["sandbox"] = "off"
        P.save(pol)
        for start in (code, code / "steer"):  # what that sandbox wrote, in the folder or one beside the checkout
            start.mkdir(exist_ok=True)
            entry = self.wt / ".git" / "worktrees" / start.name
            entry.mkdir(parents=True, exist_ok=True)
            (entry / "gitdir").write_text(f"{start / '.git'}\n")
            (entry / "commondir").write_text("../..\n")
            (entry / "HEAD").write_text("ref: refs/heads/main\n")
            (start / ".git").write_text(f"gitdir: {entry}\n")
        r = self.lane_srt("claude", cwd=code)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertNotIn("PLAIN", r.stdout)
        self.assertNotIn("sandbox off", r.stderr)
        self.assertIn("holds the checkout of project proj", r.stderr)
        # a known checkout whose .git is gone is refused the same: the sandbox could make one
        shutil.rmtree(self.wt / ".git" / "worktrees")
        (code / ".git").unlink()
        shutil.move(str(self.wt / ".git"), str(self.home / "aside.git"))
        r = self.lane_srt("claude", cwd=code)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("holds the checkout of project proj", r.stderr)

    def test_r5_minor_m1_a_fifo_or_a_huge_index_never_hangs_the_start(self):
        # r5 m1, probed: `mv index x; mkfifo index` inside a lane hung the next start with no line; a large index was
        # read whole. Now no index is parsed: a FIFO is never opened for reading, a large one never read; the
        # placeholders a killed run left stay (lane-srt cannot say which are tracked)
        self.tools("bwrap", "socat", "rg", "node")
        lane = self.linked()
        self.assertEqual(self.lane_srt("claude", cwd=lane).returncode, 0)  # a run starts ... and is killed
        (lane / ".bashrc").write_text("")
        index = self.wt / ".git" / "worktrees" / "lane" / "index"
        index.unlink(missing_ok=True)
        os.mkfifo(index)
        os.mkfifo(self.wt / ".gitmodules")
        r = subprocess.run([sys.executable, str(SCRIPTS / "lane-srt"), "claude"], cwd=str(lane), env=self.env,
                           capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=20)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue((lane / ".bashrc").exists())
        index.unlink()
        with open(index, "wb") as f:
            f.write(b"DIRC\0\0\0\x02")
            f.truncate((64 << 20) + 1)
        r = subprocess.run([sys.executable, str(SCRIPTS / "lane-srt"), "claude"], cwd=str(lane), env=self.env,
                           capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=20)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue((lane / ".bashrc").exists())

    def test_r2_m3_git_inside_ignores_the_sandboxs_placeholders(self):
        self.tools("bwrap", "socat", "rg", "node")
        seen = self.tmp / "seen.json"
        write_exec(self.bin / "claude", f"""#!{sys.executable}
import json, os
json.dump({{k: v for k, v in os.environ.items() if k.startswith("GIT_CONFIG")}}, open({str(seen)!r}, "w"))
""")
        given = self.home / ".config" / "git" / "ignore"
        given.parent.mkdir(parents=True)
        given.write_text("*.swp")
        r = self.lane_srt("claude", env=self.inside_stub())
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("GIT_CONFIG_COUNT", self.got()["env"])  # lane-srt sets none outside (r4)
        env = json.loads(seen.read_text())
        self.assertEqual((env["GIT_CONFIG_COUNT"], env["GIT_CONFIG_KEY_0"]), ("1", "core.excludesFile"))
        exc = Path(env["GIT_CONFIG_VALUE_0"])
        self.assertEqual(exc.parent, Path(self.got()["env"]["LANE_SRT_TMPDIR"]))  # the agent's TMPDIR
        self.assertTrue(exc.read_text().startswith("*.swp\n"))  # the excludes in force, then the placeholders
        for n in (".bashrc", ".gitmodules", ".mcp.json", ".vscode", "opencode.json", ".opencode",
                  ".claude/settings.local.json"):
            self.assertIn(f"/{n}\n", exc.read_text())
        # the placeholders a run leaves (as srt does: empty files and folders) are not untracked to git there
        for f in (".bashrc", ".gitmodules", "opencode.json"):
            (self.wt / f).write_text("")
        (self.wt / ".vscode").mkdir()
        (self.wt / "work.py").write_text("x\n")
        st = subprocess.run(["git", "-C", str(self.wt), "-c", f"core.excludesFile={exc}", "status", "--porcelain"],
                            capture_output=True, text=True, env=self.gitenv()).stdout
        self.assertEqual([l for l in st.splitlines() if l != "?? .beads"], ["?? work.py"])  # .beads: this test's link

    def owner_db(self, rows):
        import sqlite3
        data = self.home / ".local/share/opencode"
        data.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(data / "opencode.db"))
        con.execute("create table credential (id text primary key, integration_id text, label text not null, "
                    "value text not null, connector_id text, method_id text, active integer, time_created integer "
                    "not null, time_updated integer not null)")
        con.execute("create table kv (key text primary key, value text not null, time_created integer not null, "
                    "time_updated integer not null)")
        con.executemany("insert into credential values (?,?,?,?,?,?,?,?,?)", rows)
        con.commit()
        con.close()
        return data / "opencode.db"

    def inside_stub(self):
        """In place of node + srt-run.mjs: records what it got, then runs the inner start as its child and reaps it (as
        srt does) with LANE_TEST_INSIDE=1, so a stub agent can tell which of its runs were inside."""
        write_exec(self.tmp / "run-inside", f"""#!{sys.executable}
import json, os, subprocess, sys
a = sys.argv[1:]
json.dump({{"argv": a, "env": dict(os.environ)}}, open({str(self.out)!r}, "w"))
os.environ["LANE_TEST_INSIDE"] = "1"
sys.exit(subprocess.call(a[a.index("--") + 1:]))
""")
        return {"LANE_SRT_RUN": str(self.tmp / "run-inside")}

    OC_STUB = """#!{py}
import json, os, sqlite3, sys
open({log!r}, "a").write(json.dumps({{"argv": sys.argv[1:], "inside": os.environ.get("LANE_TEST_INSIDE"),
    "db": os.environ.get("OPENCODE_DB"), "cwd": os.getcwd(), "keys": "LANE_SRT_OPENCODE_KEYS" in os.environ}}) + "\\n")
if "--help" in sys.argv:
    print("  --standalone  Run with a private server")
    sys.exit()
if "models" in sys.argv:
    c = sqlite3.connect(os.environ["OPENCODE_DB"])
    c.execute("create table credential (id text primary key, integration_id text, label text not null, value text "
              "not null, connector_id text, method_id text, active integer, time_created integer not null, "
              "time_updated integer not null)")
    c.commit()
"""

    def oc_runs(self, log):
        return [json.loads(l) for l in log.read_text().splitlines()] if log.exists() else []

    def test_r3_m1_opencode_never_runs_outside_on_the_projects_database(self):
        # r3 M1: every OpenCode sandbox of the project writes its database, so the first start's `models` step (it
        # makes the database) and the key copy run inside; nothing outside runs OpenCode on it or opens it
        import sqlite3
        self.tools("bwrap", "socat", "rg", "node")
        self.owner_db([("c1", "opencode-go", "k", json.dumps({"type": "key", "key": "K1"}), None, None, 1, 1, 1),
                       ("c2", "openai", "o", json.dumps({"type": "oauth", "refresh": "R", "access": "A"}), None, None,
                        1, 1, 1)])
        log = self.tmp / "oc.log"
        write_exec(self.bin / "opencode2", self.OC_STUB.format(py=sys.executable, log=str(log)))
        r = self.lane_srt("opencode2", "--standalone", env=self.inside_stub())
        self.assertEqual(r.returncode, 0, r.stderr)
        db = Path(P.expand(P.opencode_db("proj")))
        runs = self.oc_runs(log)
        with_db = [x for x in runs if x["db"]]
        self.assertEqual([x["argv"] for x in with_db], [["--standalone", "models"], ["--standalone"]])
        self.assertTrue(all(x["inside"] == "1" for x in with_db), runs)  # never outside on that database
        self.assertFalse(any(x["keys"] for x in runs))  # the agent's environment never holds the keys
        self.assertEqual(self.got()["env"]["OPENCODE_DB"], str(db))
        self.assertEqual(json.loads(self.got()["env"]["LANE_SRT_OPENCODE_KEYS"])["rows"][0][0], "c1")
        got = sqlite3.connect(str(db)).execute("select id from credential").fetchall()
        self.assertEqual(got, [("c1",)])  # the API key; never the OAuth login (a refresh inside would retire it)
        self.assertIn("OpenCode keeps its own database for proj", r.stderr)
        self.assertIn("auth login openai --method chatgpt-headless", r.stderr)
        self.assertNotIn("OPENCODE_DB=", r.stderr)  # no login step outside on that database
        for n in ("log", "shell", "tool-output"):
            self.assertTrue((self.home / ".local/share/opencode" / n).is_dir(), n)
        # the next start: no models step, the keys again, said once
        log.unlink()
        r = self.lane_srt("opencode2", "--standalone", env=self.inside_stub())
        self.assertNotIn("OpenCode keeps its own database", r.stderr)
        self.assertEqual([x["argv"] for x in self.oc_runs(log) if x["db"]], [["--standalone"]])
        # a link a sandbox left at the database (to the owner's) is opened by nothing outside: with the run stubbed
        # out (no inside), the owner's database is not touched
        db.unlink()
        db.symlink_to(self.home / ".local/share/opencode/opencode.db")
        before = (self.home / ".local/share/opencode/opencode.db").read_bytes()
        log.unlink()
        self.assertEqual(self.lane_srt("opencode2", "--standalone").returncode, 0)
        self.assertEqual(self.oc_runs(log), [])
        self.assertEqual((self.home / ".local/share/opencode/opencode.db").read_bytes(), before)

    def test_r3_m1_the_login_runs_under_the_sandbox_on_the_projects_database(self):
        self.tools("bwrap", "socat", "rg", "node")
        log = self.tmp / "oc.log"
        write_exec(self.bin / "opencode2", self.OC_STUB.format(py=sys.executable, log=str(log)))
        r = self.lane_srt("opencode2", "auth", "login", "openai", "--method", "chatgpt-headless",
                          env=self.inside_stub())
        self.assertEqual(r.returncode, 0, r.stderr)
        runs = [x for x in self.oc_runs(log) if x["db"]]
        self.assertEqual(runs[-1]["argv"], ["--standalone", "auth", "login", "openai", "--method", "chatgpt-headless"])
        self.assertTrue(all(x["inside"] == "1" and x["db"] == P.expand(P.opencode_db("proj")) for x in runs), runs)

    def test_r2_m5_with_logins_masked_no_key_is_copied(self):
        import sqlite3
        self.tools("bwrap", "socat", "rg", "node")
        self.owner_db([("c1", "opencode-go", "k", json.dumps({"type": "key", "key": "K1"}), None, None, 1, 1, 1)])
        pol = P.defaults()
        pol["mask_logins"] = True
        P.save(pol)
        log = self.tmp / "oc.log"
        write_exec(self.bin / "opencode2", self.OC_STUB.format(py=sys.executable, log=str(log)))
        r = self.lane_srt("opencode2", "--standalone", env=self.inside_stub())
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Logins come from auth.json, masked", r.stderr)
        self.assertNotIn("LANE_SRT_OPENCODE_KEYS", self.got()["env"])
        self.assertEqual([x["argv"] for x in self.oc_runs(log) if x["db"]], [["--standalone"]])  # it makes it itself
        db = Path(P.expand(P.opencode_db("proj")))
        db.parent.mkdir(parents=True, exist_ok=True)
        c = sqlite3.connect(str(db))
        c.execute("create table credential (id text primary key, integration_id text, label text not null, value text "
                  "not null, connector_id text, method_id text, active integer, time_created integer not null, "
                  "time_updated integer not null)")
        c.commit()
        c.close()
        self.lane_srt("opencode2", "--standalone", env=self.inside_stub())
        self.assertEqual(sqlite3.connect(str(db)).execute("select count(*) from credential").fetchone(), (0,))

    def test_r1_claudes_project_folder_is_made_before_the_start(self):
        self.tools("bwrap", "socat", "rg", "node")
        self.lane_srt("claude")
        self.assertTrue(Path(P.expand(P.claude_project_dir(str(self.wt)))).is_dir())

    # ---- SRT-3 r4: outside, lane-srt runs no git and reads no git config value ----

    def git_log_stub(self) -> Path:
        """git on lane-srt's PATH: logs each call, then runs the real one."""
        log = self.tmp / "git-calls.log"
        (self.bin / "git").unlink()
        write_exec(self.bin / "git", f"#!/bin/sh\necho \"$PWD: $*\" >> {log}\nexec {shutil.which('git')} \"$@\"\n")
        return log

    def test_r4_lane_srt_runs_no_git_outside_in_a_checkout_a_lane_or_a_plain_folder(self):
        self.tools("bwrap", "socat", "rg", "node")
        lane = self.linked()
        plain = self.home / "plain"
        plain.mkdir()
        subprocess.run(["git", "init", "-q", str(plain)], check=True, env=self.env)
        log = self.git_log_stub()
        said = []
        for cwd in (self.wt, lane, plain):
            r = self.lane_srt("claude", cwd=cwd)
            self.assertEqual(r.returncode, 0, r.stderr)
            said.append(r.stderr)
        self.assertFalse(log.exists(), log.read_text() if log.exists() else "")
        for err, proj in zip(said, ("project proj", "project proj", "no project")):
            self.assertIn(proj, err)

    def test_r4_b2_a_plain_folders_fsmonitor_never_runs_outside(self):
        # r4 B2, probed: inside a plain folder the agent made a repo with core.fsmonitor and an index that asks for it;
        # at the next start lane-srt's own git calls outside ran it, with nobody typing git
        self.tools("bwrap", "socat", "rg", "node")
        plain = self.home / "plain3"
        plain.mkdir()
        escaped = self.home / "escaped.txt"
        env = self.gitenv()
        hook = plain / "hook.sh"
        write_exec(hook, f"#!/bin/sh\necho hook ran >> {escaped}\n")
        (plain / "a.txt").write_text("a\n")
        for cmd in (["init", "-q"], ["config", "core.fsmonitor", str(hook)], ["add", "a.txt"],
                    ["update-index", "--fsmonitor"]):
            subprocess.run(["git", "-C", str(plain), *cmd], check=True, env=env, capture_output=True)
        escaped.unlink(missing_ok=True)  # git add itself ran it, here in the test: only lane-srt's runs count
        for _ in range(2):
            r = self.lane_srt("claude", cwd=plain)
            self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(escaped.exists(), escaped.read_text() if escaped.exists() else "")
        self.assertIn(f"no project: {plain} is no checkout of a project set up here, so no git setup", r.stderr)
        g = self.got()
        self.assertNotIn("LANE_SRT_GIT_PLACEHOLDERS", g["env"])
        self.assertNotIn("GIT_CONFIG_COUNT", g["env"])
        fs = json.loads(Path(g["argv"][1]).read_text())["filesystem"]
        self.assertIn(str(plain / ".git"), fs["denyWrite"])  # its own .git, there at the start, read only
        self.assertFalse([w for w in fs["allowWrite"] if w.startswith(str(plain / ".git"))])

    def test_r4_b2_a_plain_folder_never_chooses_its_project(self):
        # r4 B2, probed: a .git file naming a repo the agent made, with a worktree entry pointing back, gave the start
        # that repo's folder name as its project: its cache root, its allows, and a project's opt-out
        self.tools("bwrap", "socat", "rg", "node")
        pol = P.defaults()
        P.layer(pol, "chosen-project")["sandbox"] = "off"
        P.save(pol)
        plain = self.home / "plain4"
        plain.mkdir()
        repo = Path(P.expand(P.cache_root(None))) / "chosen-project"
        subprocess.run(["git", "init", "-q", str(repo)], check=True, env=self.env)
        entry = repo / ".git" / "worktrees" / "plain4"
        entry.mkdir(parents=True)
        (entry / "gitdir").write_text(f"{plain / '.git'}\n")
        (entry / "commondir").write_text("../..\n")
        (entry / "HEAD").write_text("ref: refs/heads/main\n")
        (plain / ".git").write_text(f"gitdir: {entry}\n")
        r = self.lane_srt("claude", cwd=plain)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("PLAIN", r.stdout)  # the opt-out of the project it named is not taken
        self.assertNotIn("chosen-project", r.stderr)
        self.assertIn("no project", r.stderr)
        fs = json.loads(Path(self.got()["argv"][1]).read_text())["filesystem"]
        self.assertFalse([w for w in fs["allowWrite"] if "chosen-project" in w])

    def test_r4_b1_no_file_a_folders_git_config_names_is_handed_in(self):
        # r4 B1, probed: in a plain folder the agent set core.excludesFile to the owner's key file (a .git folder, or
        # a bare layout in the folder itself); the next start copied it where the agent reads it
        self.tools("bwrap", "socat", "rg", "node")
        key = self.home / ".ssh" / "id_ed25519"
        key.parent.mkdir()
        key.write_text("SECRET-SSH-STANDIN\n")
        for mode in ("dotgit", "bare"):
            plain = self.home / f"plain-{mode}"
            plain.mkdir()
            if mode == "dotgit":
                subprocess.run(["git", "init", "-q", str(plain)], check=True, env=self.env)
                subprocess.run(["git", "-C", str(plain), "config", "core.excludesFile", str(key)], check=True,
                               env=self.env)
            else:
                subprocess.run(["git", "init", "-q", "--bare", str(plain)], check=True, env=self.env)
                subprocess.run(["git", "--git-dir", str(plain), "config", "core.excludesFile", str(key)], check=True,
                               env=self.env)
            r = self.lane_srt("claude", cwd=plain, env={"ORCA_TERMINAL_HANDLE": f"term_{mode}"})
            self.assertEqual(r.returncode, 0, r.stderr)
            g = self.got()
            self.assertFalse([k for k, v in g["env"].items() if "SECRET-SSH" in v or str(key) in v], mode)
            for f in P.state_dir().rglob("*"):
                if f.is_file() and not f.is_symlink():
                    self.assertNotIn("SECRET-SSH", f.read_text(errors="replace"), f)
            for f in Path(P.expand("~/.cache/lane-agents-tmp")).rglob("*"):
                if f.is_file() and not f.is_symlink():
                    self.assertNotIn("SECRET-SSH", f.read_text(errors="replace"), f)
            fs = json.loads(Path(g["argv"][1]).read_text())["filesystem"]
            self.assertFalse([x for x in fs["allowRead"] if "excludes" in x or ".ssh" in x], mode)

    def test_r4_a_lane_is_known_from_the_main_checkouts_entry_never_its_own_files(self):
        # a linked worktree of a project set up here: found from <main>/.git/worktrees/<id>/gitdir (no sandbox writes
        # it), its own .git file and the entry's commondir read as text and checked against it (r1 B2)
        self.tools("bwrap", "socat", "rg", "node")
        lane = self.linked()
        sub = lane / "deep" / "er"
        sub.mkdir(parents=True)
        r = self.lane_srt("claude", cwd=sub)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("project proj", r.stderr)
        fs = json.loads(Path(self.got()["argv"][1]).read_text())["filesystem"]
        self.assertIn(str(lane), fs["allowWrite"])
        self.assertIn(str(self.wt / ".git" / "worktrees" / "lane"), fs["allowWrite"])
        # the settings store's name is the project's
        register(self.wt, "named-proj")
        r = self.lane_srt("claude", cwd=lane)
        self.assertIn("project named-proj", r.stderr)
        # a checkout no store names is a plain folder: no project, no git writes, its .git read only
        for f in (P.config_dir() / "projects").glob("*/settings.json"):
            f.unlink()
        r = self.lane_srt("claude", cwd=lane)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("no project", r.stderr)
        fs = json.loads(Path(self.got()["argv"][1]).read_text())["filesystem"]
        self.assertFalse([w for w in fs["allowWrite"] if str(self.wt / ".git") in w])
        r = self.lane_srt("claude", cwd=self.wt)
        fs = json.loads(Path(self.got()["argv"][1]).read_text())["filesystem"]
        self.assertIn(str(self.wt / ".git"), fs["denyWrite"])

class GitRecordsTests(unittest.TestCase):
    """core/gitrecords.py: nested repos are found on disk by a walk that follows no link and opens no file (r5 B1, m1);
    no index is parsed."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.env = {**os.environ, **testhome.env_for(self.tmp / "home"), "GIT_AUTHOR_NAME": "t",
                    "GIT_AUTHOR_EMAIL": "t@x", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@x"}
        import gitrecords
        self.G = gitrecords

    def test_r5_b1_every_git_below_is_found_whatever_it_is_and_the_roots_own_is_not(self):
        r = self.tmp / "wt"
        (r / ".git").mkdir(parents=True)
        (r / ".git" / "x" / ".git").mkdir(parents=True)  # never into a git dir
        (r / "a" / ".git").mkdir(parents=True)
        (r / "b").mkdir()
        (r / "b" / ".git").write_text("gitdir: /elsewhere\n")
        (r / "c").mkdir()
        (r / "c" / ".git").symlink_to("/nonexistent")
        (r / "d" / "e").mkdir(parents=True)
        os.mkfifo(r / "d" / "e" / ".git")
        (r / "f").mkdir()
        (r / "f" / ".GIT").mkdir()
        (r / "named" / ".git").mkdir(parents=True)
        self.assertEqual(self.G.nested_gits(r, 100, {"named"}), ["a", "b", "c", "d/e", "f"])

    def test_r5_b1_a_link_is_never_followed_nor_a_fifo_opened(self):
        r = self.tmp / "wt"
        r.mkdir()
        other = self.tmp / "other"
        (other / "in" / ".git").mkdir(parents=True)
        (r / "link").symlink_to(other)
        os.mkfifo(r / "fifo")
        self.assertEqual(self.G.nested_gits(r, 100), [])
        with self.assertRaises(self.G.WalkError):
            self.G.nested_gits(r / "link", 100)  # the root itself is never a link

    def test_r5_b1_a_walk_that_cannot_see_everything_refuses(self):
        r = self.tmp / "wt"
        for i in range(5):
            (r / f"d{i}").mkdir(parents=True)
        with self.assertRaises(self.G.WalkError):
            self.G.nested_gits(r, 3)  # the folder budget
        self.assertEqual(self.G.nested_gits(r, 6), [])
        deep = r / "/".join(["x"] * (self.G.WALK_DEPTH + 2))
        deep.mkdir(parents=True)
        with self.assertRaises(self.G.WalkError):
            self.G.nested_gits(r, 10000)
        shutil.rmtree(r / "x")
        with mock.patch.object(self.G, "WALK_SECONDS", -1):
            with self.assertRaises(self.G.WalkError):
                self.G.nested_gits(r, 100)
        with mock.patch.object(self.G, "WALK_ENTRIES", 2):
            with self.assertRaises(self.G.WalkError):
                self.G.nested_gits(r, 100)
        if os.geteuid() != 0:
            (r / "d0").chmod(0)
            self.addCleanup((r / "d0").chmod, 0o755)
            with self.assertRaises(self.G.WalkError):  # a folder it cannot list may hide one
                self.G.nested_gits(r, 100)

    def test_r6_the_walks_time_is_the_limit_and_its_backstops_grow_with_it(self):
        self.assertEqual(self.G.walk_limits(), {"seconds": 10.0, "folders": 500000, "entries": 5000000})
        self.assertEqual(self.G.walk_limits(30), {"seconds": 30.0, "folders": 1500000, "entries": 15000000})
        self.assertEqual(self.G.walk_limits(2)["folders"], 500000)  # never below the backstops
        r = self.tmp / "wt"
        for i in range(21000):  # past the old 20000-folder budget
            os.makedirs(r / "node_modules" / f"p{i // 100}" / f"d{i % 100}")
        self.assertEqual(self.G.nested_gits(r), [])
        with self.assertRaises(self.G.WalkError) as c:
            self.G.nested_gits(r, seconds=0.000001)
        self.assertTrue(c.exception.too_big)
        os.mkfifo(r / "fifo")  # one huge folder: the names are counted as they are read
        with mock.patch.object(self.G, "WALK_ENTRIES", 50):
            with self.assertRaises(self.G.WalkError) as c:
                self.G.nested_gits(r)
        self.assertIn("more than 50 names", str(c.exception))

    def test_r6_submodule_problems_reads_each_named_git_file_as_text(self):
        wt, gd = self.tmp / "wt", self.tmp / "main" / ".git" / "worktrees" / "wt"
        (gd / "modules" / "a").mkdir(parents=True)
        (gd / "modules" / "n" / "s" / "b").mkdir(parents=True)
        for d in ("a", "deep/b", "c", "d", "e", "f", "absent", "linked"):
            (wt / d).mkdir(parents=True, exist_ok=True)
        (wt / "a" / ".git").write_text(f"gitdir: {gd}/modules/a\n")
        (wt / "deep" / "b" / ".git").write_text(f"gitdir: {os.path.relpath(gd / 'modules/n/s/b', wt / 'deep/b')}\n")
        (wt / "c" / ".git").write_text(f"gitdir: {gd}/modules/../modules/../config\n")  # resolves outside
        (wt / "d" / ".git").mkdir()
        (wt / "e" / ".git").symlink_to(gd / "modules" / "a")
        (wt / "f" / ".git").write_text("nonsense\n")
        (wt / "linked").rmdir()
        (wt / "linked").symlink_to(wt / "a")
        paths = {"a", "deep/b", "c", "d", "e", "f", "absent", "missing", "linked", "../x", "/abs"}
        got = self.G.submodule_problems(wt, paths, [gd])
        self.assertEqual([g.split(":")[0] for g in got], ["c", "d", "e", "f", "linked"])
        self.assertIn("absorbgitdirs", got[1])
        self.assertEqual(self.G.submodule_problems(wt, {"a"}, []), [f"a: its .git names {gd}/modules/a, not a git "
                                                                    "dir under the worktree's or the main checkout's "
                                                                    ".git/modules"])

    def test_r5_minor_m1_tracked_maybe_reads_no_fifo_and_no_large_file_and_says_none_when_unsure(self):
        r = self.tmp / "repo"
        subprocess.run(["git", "init", "-q", str(r)], check=True, env=self.env)
        (r / ".zshrc").write_text("")
        subprocess.run(["git", "-C", str(r), "add", ".zshrc"], check=True, env=self.env)
        g = r / ".git"
        self.assertEqual(self.G.tracked_maybe(g, g, [".zshrc", ".bashrc"]), {".zshrc"})
        subprocess.run(["git", "-C", str(r), "update-index", "--index-version", "4"], check=True, env=self.env)
        self.assertIsNone(self.G.tracked_maybe(g, g, [".zshrc"]))  # v4 shortens paths: unsure
        (g / "index").unlink()
        self.assertEqual(self.G.tracked_maybe(g, g, [".zshrc"]), set())
        os.mkfifo(g / "index")
        self.assertIsNone(self.G.tracked_maybe(g, g, [".zshrc"]))  # never opened for reading
        (g / "index").unlink()
        with open(g / "index", "wb") as f:
            f.write(b"DIRC\0\0\0\x02")
            f.truncate(self.G.INDEX_MAX + 1)
        self.assertIsNone(self.G.tracked_maybe(g, g, [".zshrc"]))
        (g / "index").unlink()
        (g / "index").symlink_to(self.tmp / "nowhere")
        self.assertIsNone(self.G.tracked_maybe(g, g, [".zshrc"]))

    def test_gitmodules_paths_as_text(self):
        f = self.tmp / ".gitmodules"
        f.write_text('[submodule "a"]\n\tpath = lib/a\n\turl = x\n[submodule "b"]\n  path = "b c"\n'
                     '[core]\n\tpath = not-a-submodule\n[submodule "q"]\n\tpath = "odd\\"name"\n')
        self.assertEqual(self.G.gitmodules_paths(f), {"lib/a", "b c"})
        f.unlink()
        os.mkfifo(f)
        self.assertEqual(self.G.gitmodules_paths(f), set())  # a FIFO never hangs it (r5 m1)


class StartTests(HomeCase):
    def test_r4_n2_the_keys_are_in_no_process_environment_inside(self):
        # r4 n2: start popped LANE_SRT_OPENCODE_KEYS before the agent, but the helper (a fork of it) kept its first
        # environment, readable in /proc/<helper>/environ for the agent's whole life
        import uuid
        marker = f"KEYS-{uuid.uuid4().hex}"
        tag = f"LANE_TEST_N2={uuid.uuid4().hex}"
        out = self.tmp / "found.json"
        agent = self.tmp / "agent"
        write_exec(agent, f"""#!{sys.executable}
import json, os, time
time.sleep(0.3)  # the helper is up
found = []
for d in os.listdir("/proc"):
    if d.isdigit() and int(d) != os.getpid():
        try:
            env = open(f"/proc/{{d}}/environ", "rb").read()
        except OSError:
            continue
        if {marker.encode()!r} in env:
            found.append(d)
json.dump(found, open({str(out)!r}, "w"))
""")
        env = {**self.env, "LANE_SRT_OPENCODE_KEYS": json.dumps({"cols": [], "rows": [], "x": marker}),
               "LANE_SRT_TMPDIR": str(self.tmp), tag.split("=")[0]: tag.split("=")[1]}
        env.pop("OPENCODE_DB", None)
        # no pipe on stdout: the helper keeps it (it reads the size there) until it sees the agent gone
        r = subprocess.run([sys.executable, str(INSIDE / "start"), "--", str(agent)], env=env,
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, timeout=30,
                           stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 0, r.stderr)

        def helpers():
            pids = []
            for d in os.listdir("/proc"):
                try:
                    if d.isdigit() and tag.encode() in Path(f"/proc/{d}/environ").read_bytes():
                        pids.append(d)
                except OSError:
                    pass
            return pids
        end = time.time() + 10
        while helpers() and time.time() < end:  # the helper ends with the agent: none is left running
            time.sleep(0.1)
        self.assertEqual(helpers(), [])
        self.assertEqual(json.loads(out.read_text()), [])


class RelayTests(HomeCase):
    def setUp(self):
        super().setUp()
        import importlib.machinery
        import importlib.util
        loader = importlib.machinery.SourceFileLoader("lane_relay", str(SCRIPTS / "lane-relay"))
        spec = importlib.util.spec_from_loader("lane_relay", loader)
        self.R = importlib.util.module_from_spec(spec)
        loader.exec_module(self.R)
        self.box = P.outbox_root() / "term_lane-1"
        self.box.mkdir(parents=True)
        P.state_dir().mkdir(parents=True, exist_ok=True)
        self.calls = []
        os.environ["LANE_RELAY_ORCA"] = "/x/orca"

    def run_fake(self, argv, **kw):
        self.calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "sent msg_1\n", "")

    def put(self, name, send):
        (self.box / f"{name}.msg.json").write_text(json.dumps({"id": name, "send": send}))

    def result(self, name):
        return json.loads((self.box / f"{name}.result.json").read_text())

    def test_send_only_with_the_sender_fixed_by_the_outbox(self):
        self.put("a", {"type": "status", "subject": "S", "body": "--to=dispatch:x\nline", "task_id": "t1"})
        self.assertEqual(self.R.sweep(self.run_fake), 1)
        self.assertEqual(self.calls, [["/x/orca", "orchestration", "send", "--from=term_lane-1", "--type=status",
                                       "--subject=S", "--body=--to=dispatch:x\nline", "--task-id=t1"]])
        self.assertEqual(self.result("a")["stdout"], "sent msg_1\n")
        self.assertFalse((self.box / "a.msg.json").exists())
        log = (P.state_dir() / "relay.jsonl").read_text()
        self.assertIn('"subject": "S"', log)
        self.assertNotIn("line", log)  # the body is not logged

    def test_anything_but_the_send_flags_is_refused(self):
        for name, send in (("to", {"subject": "S", "to": "dispatch:x"}), ("file", {"subject": "S", "file": "/etc"}),
                           ("from", {"subject": "S", "from": "term_other"}), ("type", {"subject": "S", "type": "x"}),
                           ("nosub", {"body": "b"})):
            self.put(name, send)
        self.R.sweep(self.run_fake)
        self.assertEqual(self.calls, [])
        for name in ("to", "file", "from", "type", "nosub"):
            self.assertEqual(self.result(name)["rc"], 2, name)
            self.assertIn("the relay refused it", self.result(name)["stderr"])

    def test_a_link_is_never_read_and_a_planted_result_link_never_written_through(self):
        secret = self.home / "secret"
        secret.write_text(json.dumps({"send": {"subject": "leak"}}))
        (self.box / "l.msg.json").symlink_to(secret)
        target = self.home / "victim"
        (self.box / "b.result.json").symlink_to(target)
        self.put("b", {"subject": "S"})
        self.R.sweep(self.run_fake)
        self.assertEqual([c for c in self.calls if "--subject=leak" in c], [])
        self.assertIn("plain file", self.result("l")["stderr"])
        self.assertFalse((self.box / "l.msg.json").is_symlink())  # moved aside (r1 M1), the file it named untouched
        self.assertEqual(json.loads(secret.read_text()), {"send": {"subject": "leak"}})
        self.assertFalse(target.exists())

    def test_the_inside_shim_waits_for_the_relay_and_passes_its_answer(self):
        body = self.tmp / "body.txt"
        body.write_text("multi\nline report")
        env = {**self.env, "LANE_OUTBOX": str(self.box), "LANE_RELAY_WAIT": "20"}
        p = subprocess.Popen([sys.executable, str(INSIDE / "orca"), "orchestration", "send", "--from", "term_bogus",
                              "--type", "status", "--subject", "S", "--body-file", str(body), "--json"],
                             env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        end = time.time() + 15
        while time.time() < end and not self.calls:
            self.R.sweep(self.run_fake)
            time.sleep(0.2)
        out, err = p.communicate(timeout=20)
        self.assertEqual(p.returncode, 0, err)
        self.assertEqual(out, "sent msg_1\n")
        self.assertIn("--from=term_lane-1", self.calls[0])
        self.assertIn("--body=multi\nline report", self.calls[0])

    def test_the_inside_shim_refuses_other_verbs_and_flags(self):
        env = {**self.env, "LANE_OUTBOX": str(self.box)}
        for argv in (["orchestration", "check", "--terminal", "x"],
                     ["orchestration", "send", "--subject", "S", "--file", "/etc/passwd"],
                     ["terminal", "send", "--terminal", "x", "--text", "y"],
                     ["orchestration", "worker-stop", "--dispatch", "ctx_x"],
                     ["orchestration", "worker-start", "--spec", "s", "--terminal", "term_x"],
                     ["orchestration", "send", "--subject", "S", "--on", "box"], ["settings", "set", "x"],
                     ["orchestration", "run-create", "--objective", "x"]):
            r = subprocess.run([sys.executable, str(INSIDE / "orca"), *argv], env=env, capture_output=True,
                               text=True, timeout=20)
            self.assertEqual(r.returncode, 2, argv)
        self.assertEqual(list(self.box.glob("*.msg.json")), [])

    def test_status_and_a_second_serve(self):
        r = subprocess.run([sys.executable, str(SCRIPTS / "lane-relay"), "status"], env=self.env,
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn("relay: not running", r.stdout)
        r = subprocess.run([sys.executable, str(SCRIPTS / "lane-relay"), "serve", "--once"], env=self.env,
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0)

    def test_r1_m3_one_message_an_outbox_in_turn(self):
        other = P.outbox_root() / "term_lane-2"
        other.mkdir()
        for i in range(30):
            self.put(f"a{i:03}", {"subject": f"A{i}"})
        (other / "b.msg.json").write_text(json.dumps({"send": {"subject": "B", "type": "worker_done"}}))
        self.R.sweep(self.run_fake)
        order = [next(a for a in c if a.startswith("--subject=")) for c in self.calls]
        self.assertEqual(order[:2], ["--subject=A0", "--subject=B"])

    def test_r1_m3_at_most_rate_an_outbox_a_minute(self):
        for i in range(8):
            self.put(f"a{i}", {"subject": f"A{i}"})
        clock = [1000.0]
        with mock.patch.object(self.R, "RATE", 5):
            self.assertEqual(self.R.sweep(self.run_fake, now=lambda: clock[0]), 5)
            self.assertEqual(len(list(self.box.glob("*.msg.json"))), 3)  # they wait, nothing is dropped
            self.assertEqual(self.R.sweep(self.run_fake, now=lambda: clock[0]), 0)
            clock[0] += 61
            self.assertEqual(self.R.sweep(self.run_fake, now=lambda: clock[0]), 3)

    def test_r1_m3_a_body_over_the_cli_argument_limit_is_refused_with_its_reason(self):
        self.put("big", {"subject": "S", "body": "x" * (200 * 1024)})
        self.R.sweep(self.run_fake)
        self.assertEqual(self.calls, [])
        res = self.result("big")
        self.assertEqual(res["rc"], 2)
        self.assertIn("body is 200 KiB: the Orca CLI takes at most 120 KiB in one field; shorten it", res["stderr"])

    # ---- SRT-3 r2 ----

    def test_r2_m3_each_send_runs_from_the_state_folder_with_its_own_terminals_orca(self):
        rec = P.state_dir() / "terminals"
        rec.mkdir(parents=True)
        (rec / "term_lane-1.json").write_text(json.dumps({"ORCA_USER_DATA_PATH": "/ud/lane1"}))
        seen = []
        self.put("a", {"subject": "S", "type": "worker_done"})
        first_lane = {"ORCA_TERMINAL_HANDLE": "term_first", "ORCA_PANE_KEY": "p", "ORCA_WORKTREE_ID": "w",
                      "ORCA_AGENT_SESSION_ID": "s", "GH_TOKEN": "g", "ORCA_USER_DATA_PATH": "/ud/first"}
        with mock.patch.dict(os.environ, first_lane):
            self.R.sweep(lambda argv, **kw: seen.append(kw) or subprocess.CompletedProcess(argv, 0, "ok", ""))
        (kw,) = seen
        self.assertEqual(kw["cwd"], str(P.state_dir()))
        for k in ("ORCA_TERMINAL_HANDLE", "ORCA_PANE_KEY", "ORCA_WORKTREE_ID", "ORCA_AGENT_SESSION_ID", "GH_TOKEN"):
            self.assertNotIn(k, kw["env"])
        self.assertEqual(kw["env"]["ORCA_USER_DATA_PATH"], "/ud/lane1")
        self.assertEqual(kw["env"]["HOME"], os.environ["HOME"])

    def test_r2_m3_a_removed_worktree_never_drops_a_later_report(self):
        # the relay started from the first lane's worktree; that worktree is removed; a later lane's worker_done is
        # sent all the same (Orca's CLI dies in a removed folder, probed: uv_cwd)
        first = self.tmp / "wt-first"
        first.mkdir()
        orca_log = self.tmp / "orca.log"
        write_exec(self.tmp / "orca-stub", f"""#!{sys.executable}
import os, sys
os.getcwd()
open({str(orca_log)!r}, "a").write(" ".join(sys.argv[1:]) + " " + os.environ.get("ORCA_TERMINAL_HANDLE", "-") + "\\n")
print("sent-ok")
""")
        env = {**self.env, "LANE_RELAY_ORCA": str(self.tmp / "orca-stub"), "LANE_RELAY_POLL": "0.2",
               "ORCA_TERMINAL_HANDLE": "term_first", "PATH": os.environ["PATH"]}
        r = subprocess.run([sys.executable, str(SCRIPTS / "lane-relay"), "ensure"], cwd=str(first), env=env,
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.addCleanup(lambda: subprocess.run([sys.executable, str(SCRIPTS / "lane-relay"), "stop"], env=env,
                                               capture_output=True, timeout=30))
        shutil.rmtree(first)
        box = P.outbox_root() / "term_later"
        box.mkdir(parents=True)
        (box / "d.msg.json").write_text(json.dumps({"send": {"subject": "done", "type": "worker_done"}}))
        end = time.time() + 20
        while time.time() < end and not (box / "d.result.json").exists():
            time.sleep(0.2)
        res = json.loads((box / "d.result.json").read_text())
        self.assertEqual(res["rc"], 0, res)
        self.assertIn("--from=term_later", orca_log.read_text())
        self.assertNotIn("term_first", orca_log.read_text())

    def test_r2_m3_a_failed_send_is_tried_again_then_said_not_sent(self):
        self.put("a", {"subject": "S"})
        clock = [1000.0]
        fail = lambda argv, **kw: subprocess.CompletedProcess(argv, 1, "", "uv_cwd\n")  # noqa: E731
        self.R.FAILED.clear()
        self.R.sweep(fail, now=lambda: clock[0])
        self.assertTrue((self.box / "a.msg.json").exists())  # kept for a later sweep
        self.assertFalse((self.box / "a.result.json").exists())
        self.R.sweep(fail, now=lambda: clock[0])  # too soon: not tried
        self.assertEqual(self.R.FAILED[str(self.box / "a.msg.json")][0], 1)
        for _ in range(2):
            clock[0] += 30
            self.R.sweep(fail, now=lambda: clock[0])
        self.assertFalse((self.box / "a.msg.json").exists())
        self.assertIn("not sent: the Orca CLI failed 3 times", self.result("a")["stderr"])
        self.put("b", {"subject": "S"})
        self.R.sweep(fail, now=lambda: clock[0])
        clock[0] += 30
        self.R.sweep(self.run_fake, now=lambda: clock[0])  # the next try goes through
        self.assertEqual(self.result("b")["rc"], 0)

    def test_r2_m5_an_older_relay_without_a_pid_file_is_found_and_replaced(self):
        env = {**self.env, "LANE_RELAY_ORCA": "/bin/true", "LANE_RELAY_POLL": "0.2", "PATH": os.environ["PATH"]}
        old = subprocess.Popen([sys.executable, str(SCRIPTS / "lane-relay"), "serve"], env=env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(old.wait)
        self.addCleanup(old.kill)
        end = time.time() + 10
        while time.time() < end and not P.state_dir().joinpath("relay.pid").exists():
            time.sleep(0.1)
        P.state_dir().joinpath("relay.pid").unlink()  # as a relay from before r2 left it
        self.assertEqual(self.R.running(), {"pid": old.pid, "script": str((SCRIPTS / "lane-relay").resolve())})
        r = subprocess.run([sys.executable, str(SCRIPTS / "lane-relay"), "stop"], env=env, capture_output=True,
                           text=True, timeout=30)
        self.assertIn("lane-relay: stopped", r.stdout)
        self.assertIsNotNone(old.wait(timeout=10))

    def test_r2_m5_stop_and_ensure_replaces_a_relay_of_another_tree(self):
        env = {**self.env, "LANE_RELAY_ORCA": "/bin/true", "LANE_RELAY_POLL": "0.2", "PATH": os.environ["PATH"]}
        other = self.tmp / "other-tree" / "core"
        (other / "scripts").mkdir(parents=True)
        for f in (ROOT / "core").iterdir():
            if f.name != "scripts":
                (other / f.name).symlink_to(f)
        shutil.copy(SCRIPTS / "lane-relay", other / "scripts" / "lane-relay")
        old = subprocess.Popen([sys.executable, str(other / "scripts" / "lane-relay"), "serve"], env=env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(old.wait)
        self.addCleanup(old.kill)
        end = time.time() + 10
        while time.time() < end and not P.state_dir().joinpath("relay.pid").exists():
            time.sleep(0.1)
        st = subprocess.run([sys.executable, str(SCRIPTS / "lane-relay"), "status"], env=env, capture_output=True,
                            text=True)
        self.assertIn(str(other / "scripts" / "lane-relay"), st.stdout)
        r = subprocess.run([sys.executable, str(SCRIPTS / "lane-relay"), "ensure"], env=env, capture_output=True,
                           text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIsNotNone(old.wait(timeout=10))  # the other tree's relay is gone
        st = subprocess.run([sys.executable, str(SCRIPTS / "lane-relay"), "status"], env=env, capture_output=True,
                            text=True)
        self.assertIn("running (pid", st.stdout)
        self.assertIn(str((SCRIPTS / "lane-relay").resolve()), st.stdout)
        r = subprocess.run([sys.executable, str(SCRIPTS / "lane-relay"), "stop"], env=env, capture_output=True,
                           text=True, timeout=30)
        self.assertIn("lane-relay: stopped", r.stdout)
        st = subprocess.run([sys.executable, str(SCRIPTS / "lane-relay"), "status"], env=env, capture_output=True,
                            text=True)
        self.assertIn("relay: not running", st.stdout)


class FakeOrca:
    """The Orca CLI as the relay sees it (SRT-6): answers run-current, worker-show and inbox from its tables, records
    every other call. A worker of another Run, a message to another Run: what an adversary would name."""

    def __init__(self, runs=None, workers=None, inbox=None):
        self.runs = runs or {}  # terminal handle -> its bound Run
        self.workers = workers or {}  # dispatch -> (run, task)
        self.inbox = inbox or {}  # mailbox -> [message ids]
        self.calls, self.asks = [], []

    def __call__(self, argv, **kw):
        verb, rest = argv[2], argv[3:]
        opts = dict(a[2:].split("=", 1) for a in rest if a.startswith("--") and "=" in a)
        # run-current and worker-show are the relay's questions and a coordinator's own verbs alike: both go in asks
        if verb == "run-current":
            self.asks.append(argv)
            return self.answer({"runId": self.runs.get(opts["from"])})
        if verb == "worker-show":
            self.asks.append(argv)
            w = self.workers.get(opts["dispatch"])
            if not w:
                return subprocess.CompletedProcess(argv, 1, json.dumps({"ok": False}), "dispatch_not_found")
            return self.answer({"dispatchId": opts["dispatch"], "runId": w[0], "taskId": w[1]})
        if verb == "inbox":
            self.asks.append(argv)
            return self.answer({"messages": [{"id": m, "to": opts["terminal"]}
                                              for m in self.inbox.get(opts["terminal"], [])]})
        self.calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, f"ran {verb}\n", "")

    @staticmethod
    def answer(result):
        return subprocess.CompletedProcess([], 0, json.dumps({"ok": True, "result": result}), "")


def orca_settings(user_data: Path, overrides: dict, **more) -> Path:
    """An Orca profile database with these custom commands (agentCmdOverrides) and any other settings, as Orca keeps
    them."""
    import sqlite3
    db = user_data / "profiles" / "p1" / "profile-state.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    if db.exists():
        db.unlink()
    con = sqlite3.connect(str(db))
    con.execute("CREATE TABLE profile_state_documents (domain TEXT, payload TEXT)")
    con.execute("INSERT INTO profile_state_documents VALUES ('settings', ?)",
                (json.dumps({"agentCmdOverrides": overrides, **more}),))
    con.commit()
    con.close()
    return db


class CoordCase(HomeCase):
    """A scratch project with a linked worktree, another project, a coordinator's and a lane's outboxes and records,
    their own Orca's settings (lane-srt for every lane-srt agent) and a FakeOrca."""

    def setUp(self):
        super().setUp()
        import importlib.machinery
        import importlib.util
        loader = importlib.machinery.SourceFileLoader("lane_relay_c", str(SCRIPTS / "lane-relay"))
        spec = importlib.util.spec_from_loader("lane_relay_c", loader)
        self.R = importlib.util.module_from_spec(spec)
        loader.exec_module(self.R)
        os.environ["LANE_RELAY_ORCA"] = "/x/orca"
        P.state_dir().mkdir(parents=True, exist_ok=True)
        env = {**self.env, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x", "GIT_COMMITTER_NAME": "t",
               "GIT_COMMITTER_EMAIL": "t@x"}
        self.main = self.home / "code" / "proj"
        subprocess.run(["git", "init", "-q", str(self.main)], check=True, env=env)
        subprocess.run(["git", "-C", str(self.main), "commit", "-q", "--allow-empty", "-m", "x"], check=True, env=env)
        self.lane_wt = self.home / "lanes" / "l1"
        subprocess.run(["git", "-C", str(self.main), "worktree", "add", "-q", "-b", "l1", str(self.lane_wt)],
                       check=True, env=env)
        register(self.main)
        self.other = self.home / "code" / "other"
        subprocess.run(["git", "init", "-q", str(self.other)], check=True, env=env)
        register(self.other)
        self.ud = self.home / "orca-ud"  # the terminals' own Orca: every lane-srt agent's custom command is lane-srt
        orca_settings(self.ud, {a: P.custom_command(a) for a in P.ORCA_AGENTS})
        self.coord = self.box("term_coord", folder=self.main, launch="coordinator")
        self.lane = self.box("term_lane", folder=self.lane_wt, launch="")
        self.orca = FakeOrca(runs={"term_coord": "run_mine", "term_lane": None},
                             workers={"ctx_mine": ("run_mine", "task_mine"), "ctx_theirs": ("run_theirs", "task_t")},
                             inbox={"run:run_mine": ["msg_mine"], "run:run_theirs": ["msg_theirs"]})

    def box(self, handle, folder, launch):
        b = P.outbox_root() / handle
        b.mkdir(parents=True)
        rec = P.state_dir() / "terminals"
        rec.mkdir(parents=True, exist_ok=True)
        (rec / f"{handle}.json").write_text(json.dumps({"ORCA_USER_DATA_PATH": str(self.ud), "folder": str(folder),
                                                        "launch_role": launch, "agent": "claude"}))
        return b

    def put(self, box, name, verb, args, waited=True, **extra):
        """A message as the shim writes it: a verb that is not a send with a deadline and its lock held while the test
        runs, as a waiting shim holds it (r2 M6); waited=False: the shim is gone."""
        import fcntl
        if verb != "send" and waited:
            extra.setdefault("deadline", time.time() + 300)
        path = box / f"{name}.msg.json"
        path.write_text(json.dumps({"id": name, "verb": verb, "args": args, **extra}))
        if verb != "send" and waited:
            f = open(path)
            fcntl.flock(f, fcntl.LOCK_SH)
            self.addCleanup(f.close)

    def result(self, box, name):
        return json.loads((box / f"{name}.result.json").read_text())

    def run_all(self):
        self.R.sweep(self.orca)
        self.R.wait_inflight(30)



class CoordinatorRelayTests(CoordCase):
    """SRT-6 (lc-a0jb.14): a coordinator's orchestration verbs through the relay, its role from the settings store and
    lane-srt's record outside, each verb on its own Run and workers only; a lane keeps send."""

    # ---- the role ----

    def test_a_coordinator_is_a_coordinator_folders_terminal_started_as_one(self):
        self.assertEqual(self.R.role_of(self.R.terminal("term_coord"))[0], "coordinator")
        self.assertEqual(self.R.role_of(self.R.terminal("term_lane"))[0], "lane")
        machine = self.home / "machine-coordinator"
        machine.mkdir()
        st = Path(register(machine))
        st.write_text(json.dumps({"claude_setup": True}))  # machine-setup's store: no root, keyed by the folder
        self.assertEqual(self.R.role_of({"folder": str(machine), "launch_role": "machine-coordinator"})[0],
                         "coordinator")

    def test_a_lane_forging_a_coordinator_role_gets_a_lanes_verbs(self):
        # the message's own words never count, and neither does an owner's session in the coordinator folder
        self.put(self.lane, "a", "worker-start", {"spec": "s"}, role="coordinator", sender="term_coord")
        self.put(self.lane, "b", "check", {}, role="coordinator")
        owner = self.box("term_owner", folder=self.main, launch="")  # the owner's own tab, in the main checkout
        self.put(owner, "c", "worker-list", {})
        planted = self.box("term_planted", folder=self.home / "plain", launch="coordinator")  # no settings store
        self.put(planted, "d", "run-current", {})
        wrong_root = self.home / "code" / "moved"
        wrong_root.mkdir()
        Path(register(wrong_root)).write_text(json.dumps({"root": str(self.main)}))  # a store naming another folder
        moved = self.box("term_moved", folder=wrong_root, launch="coordinator")
        self.put(moved, "e", "worker-read", {"dispatch": "ctx_mine"})
        self.run_all()
        self.assertEqual(self.orca.calls, [])
        for box, name in ((self.lane, "a"), (self.lane, "b"), (owner, "c"), (planted, "d"), (moved, "e")):
            res = self.result(box, name)
            self.assertEqual(res["rc"], 2, name)
            self.assertIn("is a coordinator's, and this terminal is not one", res["stderr"])
        self.assertIn("not started as a coordinator", self.result(owner, "c")["stderr"])
        self.assertIn("is no coordinator folder", self.result(planted, "d")["stderr"])

    def test_a_lane_keeps_send_to_its_own_coordinator_only(self):
        self.put(self.lane, "a", "send", {"subject": "S", "type": "worker_done", "outcome": "succeeded",
                                          "task_id": "t1", "dispatch_id": "ctx_l"})
        self.put(self.lane, "b", "send", {"subject": "S", "to": "run:run_theirs"})
        self.run_all()
        self.assertEqual(self.orca.calls, [["/x/orca", "orchestration", "send", "--from=term_lane", "--type=worker_done",
                                            "--subject=S", "--task-id=t1", "--dispatch-id=ctx_l",
                                            "--outcome=succeeded"]])
        self.assertIn("--to is a coordinator's", self.result(self.lane, "b")["stderr"])

    # ---- the coordinator's verbs, on its own Run ----

    def test_each_verb_runs_with_the_sender_and_run_fixed_by_the_relay(self):
        msgs = [("a", "check", {"peek": True, "json": True}),
                ("b", "run-current", {"json": True}),
                ("c", "worker-list", {"limit": "10", "json": True}),
                ("d", "worker-read", {"dispatch": "ctx_mine", "source": "auto", "limit": "50"}),
                ("e", "worker-release", {"dispatch": "ctx_mine"}),
                ("f", "deny", {"dispatch": "ctx_mine", "prompt": "appr_1", "reason": "no --force"}),
                ("g", "reply", {"id": "msg_mine", "body": "yes\n--terminal=term_x"}),
                ("h", "send", {"subject": "S", "to": "dispatch:ctx_mine", "body": "b"}),
                ("i", "send", {"subject": "S", "to": "run:run_peer", "type": "question"}),
                ("j", "worker-show", {"dispatch": "ctx_mine", "json": True})]
        for name, verb, args in msgs:
            self.put(self.coord, name, verb, args)
        for _ in msgs:
            self.run_all()
        o = "/x/orca"
        want = [
            [o, "orchestration", "check", "--terminal=term_coord", "--peek", "--json"],
            [o, "orchestration", "worker-list", "--run=run_mine", "--limit=10", "--json"],
            [o, "orchestration", "worker-read", "--dispatch=ctx_mine", "--source=auto", "--limit=50"],
            [o, "orchestration", "worker-release", "--dispatch=ctx_mine"],
            [o, "orchestration", "deny", "--from=term_coord", "--dispatch=ctx_mine", "--prompt=appr_1",
             "--reason=no --force"],
            [o, "orchestration", "reply", "--from=term_coord", "--id=msg_mine", "--body=yes\n--terminal=term_x"],
            [o, "orchestration", "send", "--from=term_coord", "--subject=S", "--body=b", "--to=dispatch:ctx_mine"],
            [o, "orchestration", "send", "--from=term_coord", "--type=question", "--subject=S", "--to=run:run_peer"]]
        self.assertEqual(self.orca.calls, want)
        for name, *_ in msgs:
            self.assertEqual(self.result(self.coord, name)["rc"], 0, name)
        self.assertEqual(json.loads(self.result(self.coord, "b")["stdout"])["result"]["runId"], "run_mine")
        self.assertEqual(json.loads(self.result(self.coord, "j")["stdout"])["result"]["runId"], "run_mine")
        self.assertIn([o, "orchestration", "run-current", "--from=term_coord", "--json"], self.orca.asks)

    def test_a_coordinator_acting_on_another_run_is_refused_and_nothing_runs(self):
        msgs = [("a", "worker-read", {"dispatch": "ctx_theirs"}),
                ("b", "worker-release", {"dispatch": "ctx_theirs"}),
                ("c", "deny", {"dispatch": "ctx_theirs", "prompt": "p", "reason": "r"}),
                ("d", "reply", {"id": "msg_theirs", "body": "b"}),
                ("e", "send", {"subject": "S", "to": "dispatch:ctx_theirs"}),
                ("f", "worker-show", {"dispatch": "ctx_nowhere"}),
                ("g", "worker-start", {"task": "task_t", "retry_of": "ctx_theirs", "agent": "claude",
                                       "worktree": "current"}),
                ("h", "worker-start", {"task": "task_other", "retry_of": "ctx_mine", "agent": "claude",
                                       "worktree": "current"}),
                ("i", "worker-start", {"spec": "s", "worktree": f"path:{self.other}", "agent": "claude"}),
                ("j", "worker-start", {"spec": "s", "worktree": "path:/etc", "agent": "claude"}),
                ("k", "worker-start", {"spec": "s", "worktree": f"path:{self.lane_wt}/../../code/other",
                                       "agent": "claude"}),
                ("l", "worker-start", {"spec": "s", "worktree": "new-top-level", "agent": "claude"}),
                ("m", "worker-start", {"task": "task_mine", "agent": "claude", "worktree": "current"}),
                ("n", "send", {"subject": "S", "to": "bot:helper"}),
                ("o", "send", {"subject": "S", "to": "term_owner"}),
                ("p", "send", {"subject": "S", "to": "@all"})]
        for name, verb, args in msgs:
            self.put(self.coord, name, verb, args)
        for _ in msgs:
            self.run_all()
        self.assertEqual(self.orca.calls, [])  # only the questions to Orca ran
        for name, *_ in msgs:
            res = self.result(self.coord, name)
            self.assertEqual(res["rc"], 2, name)
            self.assertIn("the relay refused it", res["stderr"])
        self.assertIn("not a worker of this coordinator's Run", self.result(self.coord, "a")["stderr"])
        self.assertIn("not one to this coordinator", self.result(self.coord, "d")["stderr"])
        self.assertIn("Orca could not answer", self.result(self.coord, "f")["stderr"])  # fails closed
        self.assertIn("not your project's main checkout", self.result(self.coord, "i")["stderr"])

    def test_without_a_run_a_coordinator_starts_its_first_worker_and_acts_on_none(self):
        self.orca.runs["term_coord"] = None
        self.put(self.coord, "a", "worker-list", {})
        self.run_all()
        self.put(self.coord, "b", "worker-read", {"dispatch": "ctx_mine"})
        self.run_all()
        self.put(self.coord, "c", "worker-start", {"spec": "s", "worktree": "new-child", "agent": "claude"})
        self.run_all()
        self.assertIn("has no Run yet", self.result(self.coord, "a")["stderr"])
        self.assertIn("has no Run yet", self.result(self.coord, "b")["stderr"])
        self.assertEqual(self.orca.calls, [["/x/orca", "orchestration", "worker-start", "--from=term_coord",
                                            "--spec=s" + self.R.SETUP_NOTE, "--worktree=new-child", "--agent=claude",
                                            "--setup=skip"]])

    def test_worker_start_in_its_own_projects_worktrees_or_a_retry_of_its_own(self):
        self.put(self.coord, "a", "worker-start", {"spec": "--terminal=term_owner", "worktree": f"path:{self.lane_wt}",
                                                   "agent": "opencode2", "keep_open": True, "model": "glm-5.3"})
        self.run_all()
        self.put(self.coord, "b", "worker-start", {"task": "task_mine", "retry_of": "ctx_mine",
                                                   "worktree": f"path:{self.main}", "agent": "claude"})
        self.run_all()
        o = "/x/orca"
        self.assertEqual(self.orca.calls, [
            [o, "orchestration", "worker-start", "--from=term_coord", "--spec=--terminal=term_owner",
             f"--worktree=path:{self.lane_wt}", "--agent=opencode2", "--model=glm-5.3", "--keep-open"],
            [o, "orchestration", "worker-start", "--from=term_coord", "--task=task_mine", "--retry-of=ctx_mine",
             f"--worktree=path:{self.main}", "--agent=claude"]])

    def test_a_smuggled_flag_or_field_never_becomes_a_flag(self):
        msgs = [("a", "worker-read", {"dispatch": "--json"}),
                ("b", "worker-start", {"spec": "s", "terminal": "term_owner"}),
                ("c", "worker-start", {"spec": "s", "run": "run_theirs"}),
                ("d", "worker-list", {"run": "run_theirs"}),
                ("e", "check", {"terminal": "term_owner"}),
                ("f", "worker-start", {"spec": "s", "on": "box"}),
                ("g", "worker-start", {"spec": "s", "agent": "claude --dangerously-skip-permissions"}),
                ("h", "worker-start", {"spec": "s", "keep_open": "--terminal=x"}),
                ("i", "reply", {"id": "msg_mine\n--id=msg_theirs", "body": "b"}),
                ("j", "send", {"subject": "S", "from": "term_owner"}),
                ("k", "send", {"subject": "S", "body": ["--to", "x"]}),
                ("l", "worker-start", {"spec": "s", "spec_file": "/etc/passwd"})]
        for name, verb, args in msgs:
            self.put(self.coord, name, verb, args)
        self.put(self.coord, "m", "terminal-send", {"text": "x"})
        self.put(self.coord, "n", "settings", {})
        for _ in range(len(msgs) + 2):
            self.run_all()
        self.assertEqual(self.orca.calls, [])
        for name in "abcdefghijklmn":
            self.assertEqual(self.result(self.coord, name)["rc"], 2, name)

    def test_only_a_send_is_tried_again_and_the_log_holds_no_body_spec_or_reason(self):
        fails = []

        def failing(argv, **kw):
            if argv[2] in ("run-current", "worker-show", "inbox"):
                return self.orca(argv, **kw)
            fails.append(argv[2])
            return subprocess.CompletedProcess(argv, 1, "", "boom")
        self.put(self.coord, "a", "worker-release", {"dispatch": "ctx_mine"})
        self.put(self.coord, "b", "deny", {"dispatch": "ctx_mine", "prompt": "p1", "reason": "SECRET-REASON"})
        self.put(self.coord, "c", "worker-start", {"spec": "SECRET-SPEC", "agent": "claude", "worktree": "current"})
        for _ in range(3):
            self.R.sweep(failing)
            self.R.wait_inflight(30)
        self.assertEqual(sorted(fails), ["deny", "worker-release", "worker-start"])  # once each, never again
        for n in "abc":
            self.assertEqual(self.result(self.coord, n)["rc"], 1)
        log = (P.state_dir() / "relay.jsonl").read_text()
        self.assertNotIn("SECRET", log)
        self.assertIn('"verb": "worker-start"', log)
        self.assertIn('"role": "coordinator"', log)

    def test_a_slow_worker_start_never_holds_up_a_lanes_report(self):
        import threading as th
        gate = th.Event()

        def slow(argv, **kw):
            if argv[2] == "worker-start":
                gate.wait(20)
            return self.orca(argv, **kw)
        self.put(self.coord, "a", "worker-start", {"spec": "s", "agent": "claude", "worktree": "current"})
        self.put(self.coord, "b", "run-current", {})
        self.put(self.lane, "c", "send", {"subject": "done", "type": "worker_done"})
        self.R.sweep(slow)
        self.R.sweep(slow)
        self.assertTrue((self.lane / "c.result.json").exists())  # the lane's report went out meanwhile
        self.assertFalse((self.coord / "b.result.json").exists())  # the coordinator's next waits its turn
        gate.set()
        self.R.wait_inflight(30)
        self.R.sweep(slow)
        self.assertEqual(self.result(self.coord, "a")["rc"], 0)
        self.assertEqual(self.result(self.coord, "b")["rc"], 0)

    def test_the_shim_passes_a_coordinators_verbs_and_reads_a_spec_file_inside(self):
        spec = self.tmp / "brief.md"
        spec.write_text("the brief\n--terminal=x")
        env = {**self.env, "LANE_OUTBOX": str(self.coord), "LANE_RELAY_WAIT": "20"}
        p = subprocess.Popen([sys.executable, str(INSIDE / "orca"), "orchestration", "worker-start", "--spec-file",
                              str(spec), "--worktree", "new-child", "--agent=claude", "--keep-open", "--from", "term_x"],
                             env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        end = time.time() + 15
        while time.time() < end and not self.orca.calls:
            self.R.sweep(self.orca)
            self.R.wait_inflight(5)
            time.sleep(0.2)
        out, err = p.communicate(timeout=20)
        self.assertEqual(p.returncode, 0, err)
        self.assertEqual(out, "ran worker-start\n")
        self.assertEqual(self.orca.calls, [["/x/orca", "orchestration", "worker-start", "--from=term_coord",
                                            "--spec=the brief\n--terminal=x" + self.R.SETUP_NOTE,
                                            "--worktree=new-child", "--agent=claude", "--keep-open", "--setup=skip"]])


STUB_ORCA = """#!/bin/sh
# the Orca CLI for a relay run as a process: answers run-current, and a worker-start that takes a while
log="$(dirname "$0")/calls"
echo "$*" >> "$log"
case "$2" in
  run-current) echo '{"ok": true, "result": {"runId": "run_mine"}}' ;;
  worker-start) touch "$(dirname "$0")/started"; sleep "$(cat "$(dirname "$0")/sleep")"; touch "$(dirname "$0")/finished"
                echo "ran worker-start" ;;
  *) echo "ran $2" ;;
esac
"""


class RelayReviewR1Tests(CoordCase):
    """SRT-6 review r1: no message stops the relay (M1); a worker-start from inside starts only an agent Orca runs under
    lane-srt (M2), never with Orca's setup hook or from a base an agent wrote (M3); a verb the shim gave up on never
    runs later (M4); a stopped relay answers what it was running (m1); the log stays small (m2); another Run gets a word
    only (m3)."""

    def stub(self, sleep="0"):
        d = self.tmp / "stub"
        d.mkdir(exist_ok=True)
        write_exec(d / "orca", STUB_ORCA)
        (d / "sleep").write_text(sleep)  # the relay runs the Orca CLI with its own small environment
        return d, {**self.env, "LANE_RELAY_ORCA": str(d / "orca"), "LANE_RELAY_POLL": "0.1"}

    def relay(self, env, *args, **kw):
        return subprocess.run([sys.executable, str(SCRIPTS / "lane-relay"), *args], env=env, capture_output=True,
                              text=True, timeout=kw.get("timeout", 60))

    # ---- M1 ----

    def test_r1_M1_a_message_too_deep_or_named_too_long_is_moved_aside_and_the_relay_goes_on(self):
        (self.lane / "a.msg.json").write_text("[" * 100000)
        (self.lane / "b.msg.json").write_text(json.dumps({"verb": "send", "args": {"subject": [[[[[[[[["x"]]]]]]]]]}}))
        (self.lane / "c.msg.json").write_bytes(b"\xff{not json")
        long_dir = self.lane / ("x" * 246 + ".msg.json")
        long_dir.mkdir()
        other = self.box("term_lane2", folder=self.lane_wt, launch="")
        self.put(other, "ok", "send", {"subject": "done", "type": "worker_done"})
        self.run_all()  # at fe81595: RecursionError, and the next start dies on it again
        self.run_all()
        self.assertEqual(self.orca.calls, [["/x/orca", "orchestration", "send", "--from=term_lane2",
                                            "--type=worker_done", "--subject=done"]])
        self.assertEqual(sorted(x.name for x in self.lane.iterdir()),
                         ["a.result.json", "b.result.json", "c.result.json"])  # nothing left to trip on
        self.assertIn("nests deeper than 8", self.result(self.lane, "a")["stderr"])
        self.assertIn("not JSON", self.result(self.lane, "c")["stderr"])
        self.assertEqual(list((P.state_dir() / "rejected").iterdir()), [])  # removed, not kept (r2 m3)
        log = [json.loads(x) for x in (P.state_dir() / "relay.jsonl").read_text().splitlines()]
        aside = [x for x in log if x.get("aside")]
        self.assertEqual([x["aside"] for x in aside], ["removed"] * 4)  # one line each
        self.assertIn("a folder", [x["size"] for x in aside])
        # and a relay started on it as a process never dies on it either
        (self.lane / "d.msg.json").write_text("[" * 100000)
        (self.lane / ("y" * 246 + ".msg.json")).mkdir()
        _, env = self.stub()
        for _ in range(2):
            r = self.relay(env, "serve", "--once")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertNotIn("Traceback", r.stderr)
        self.assertEqual(sorted(x.name for x in self.lane.iterdir() if x.name.endswith(".msg.json")), [])

    def test_r1_M1_one_outbox_raising_never_ends_the_sweep(self):
        self.put(self.lane, "a", "send", {"subject": "S"})
        other = self.box("term_lane2", folder=self.lane_wt, launch="")
        self.put(other, "b", "send", {"subject": "S2"})
        real = self.R.handle_one

        def boom(box, path, *a, **kw):
            if box.name == "term_lane":
                raise RuntimeError("anything")
            return real(box, path, *a, **kw)
        with mock.patch.object(self.R, "handle_one", boom):
            self.R.sweep(self.orca)
            self.R.sweep(self.orca)
        self.assertEqual([c[-1] for c in self.orca.calls], ["--subject=S2"])
        self.assertIn(str(self.lane / "a.msg.json"), self.R.SKIP)

    # ---- M2 ----

    def test_r1_M2_a_worker_start_from_inside_takes_only_an_agent_orca_runs_under_lane_srt(self):
        orca_settings(self.ud, {"claude": "claude --some-flag", "opencode2": P.custom_command("opencode2")})
        msgs = [("a", {"spec": "s", "agent": "codex", "worktree": "current"}),
                ("b", {"spec": "s", "agent": "claude", "worktree": "current"}),  # Orca runs it plainly
                ("c", {"spec": "s", "agent": "opencode", "worktree": "current"}),  # not set
                ("d", {"spec": "s", "worktree": "current"}),  # Orca's default agent
                ("e", {"task": "task_mine", "retry_of": "ctx_mine", "worktree": "current"}),  # the retried one's
                ("f", {"spec": "s", "agent": "opencode2"}),  # no worktree: Orca's default
                ("g", {"spec": "s", "agent": "opencode2", "worktree": "current"})]
        for name, args in msgs:
            self.put(self.coord, name, "worker-start", args)
        for _ in msgs:
            self.run_all()
        self.assertEqual(self.orca.calls, [["/x/orca", "orchestration", "worker-start", "--from=term_coord",
                                            "--spec=s", "--worktree=current", "--agent=opencode2"]])
        self.assertIn("--agent codex runs outside the sandbox", self.result(self.coord, "a")["stderr"])
        self.assertIn("not lane-srt (set to something else)", self.result(self.coord, "b")["stderr"])
        self.assertIn("not lane-srt (not set)", self.result(self.coord, "c")["stderr"])
        for n in "de":
            self.assertIn("--agent is required from inside", self.result(self.coord, n)["stderr"])
        self.assertIn("--worktree is required from inside", self.result(self.coord, "f")["stderr"])
        for n in "abcdef":
            self.assertEqual(len(self.result(self.coord, n)["stderr"].strip().splitlines()), 1, n)
        # Orca's settings unreadable: cannot tell, refused
        self.box("term_coord2", folder=self.main, launch="coordinator")
        rec = P.state_dir() / "terminals" / "term_coord2.json"
        rec.write_text(json.dumps({**json.loads(rec.read_text()), "ORCA_USER_DATA_PATH": str(self.tmp / "none")}))
        c2 = P.outbox_root() / "term_coord2"
        self.put(c2, "h", "worker-start", {"spec": "s", "agent": "claude", "worktree": "current"})
        self.run_all()
        self.assertIn("cannot tell", self.result(c2, "h")["stderr"])
        self.assertEqual(len(self.orca.calls), 1)

    # ---- M3 ----

    def git(self, *args, cwd=None):
        env = {**self.env, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x", "GIT_COMMITTER_NAME": "t",
               "GIT_COMMITTER_EMAIL": "t@x"}
        return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True,
                              text=True).stdout.strip()

    def test_r1_M3_a_new_worktree_from_inside_never_runs_orcas_setup_hook_nor_starts_from_a_base_an_agent_wrote(self):
        msgs = [("a", {"spec": "s", "agent": "claude", "worktree": "new-child", "setup": "run"}),
                ("b", {"spec": "s", "agent": "claude", "worktree": "new-child", "setup": "inherit"}),
                ("c", {"spec": "s", "agent": "claude", "worktree": "new-child", "base_branch": "l1"}),
                ("d", {"spec": "s", "agent": "claude", "worktree": "new-child", "base_branch": "origin/../x"}),
                ("e", {"spec": "s", "agent": "claude", "worktree": "current", "setup": "skip"}),
                ("f", {"spec": "s", "agent": "claude", "worktree": f"path:{self.lane_wt}", "base_branch": "origin/x"}),
                ("g", {"spec": "s", "agent": "claude", "worktree": "new-child"})]
        for name, args in msgs:
            self.put(self.coord, name, "worker-start", args)
        for _ in msgs:
            self.run_all()
        self.assertEqual(self.orca.calls, [["/x/orca", "orchestration", "worker-start", "--from=term_coord",
                                            "--spec=s" + self.R.SETUP_NOTE, "--worktree=new-child", "--agent=claude",
                                            "--setup=skip"]])
        for n in "ab":
            self.assertIn("setup hook is always skipped", self.result(self.coord, n)["stderr"])
        for n in "cd":
            self.assertIn("only origin/<branch>", self.result(self.coord, n)["stderr"])
        for n in "ef":
            self.assertIn("only with --worktree new-child", self.result(self.coord, n)["stderr"])

    def test_r2_M5_an_origin_base_goes_to_orca_as_given_and_the_relay_runs_no_git_outside(self):
        # the review's plants, made in the common dir a lane writes (its refs and logs): a reflog that is a link to a
        # file of the owner's, and a ref that points at MERGE_HEAD. At fb50292 the relay's fetch outside followed both:
        # a line appended to the owner's file, the main checkout put into a merge.
        origin = self.tmp / "origin.git"
        self.git("init", "-q", "--bare", str(origin))
        self.git("remote", "add", "origin", str(origin), cwd=self.main)
        self.git("commit", "-q", "--allow-empty", "-m", "base", cwd=self.main)
        for b in ("feature", "feature2"):
            self.git("push", "-q", "origin", f"HEAD:refs/heads/{b}", cwd=self.main)
        self.git("commit", "-q", "--allow-empty", "-m", "newer", cwd=self.main)
        for b in ("feature", "feature2"):
            self.git("push", "-q", "origin", f"HEAD:refs/heads/{b}", cwd=self.main)
        self.git("update-ref", "refs/remotes/origin/feature", "HEAD~1", cwd=self.main)
        common = self.main / ".git"
        owner = self.home / "owner-file.txt"
        owner.write_text("the owner's\n")
        log = common / "logs" / "refs" / "remotes" / "origin" / "feature"
        log.parent.mkdir(parents=True, exist_ok=True)
        if log.exists():
            log.unlink()
        log.symlink_to(owner)
        (common / "refs" / "remotes" / "origin" / "feature2").write_text("ref: MERGE_HEAD\n")
        for name, b in (("a", "origin/feature"), ("b", "origin/feature2")):
            self.put(self.coord, name, "worker-start", {"spec": "s", "agent": "claude", "worktree": "new-child",
                                                        "base_branch": b})
        self.R.sweep(self.orca)
        self.R.wait_inflight(60)
        self.R.sweep(self.orca)
        self.R.wait_inflight(60)
        for name in "ab":
            self.assertEqual(self.result(self.coord, name)["rc"], 0, self.result(self.coord, name))
        self.assertEqual(owner.read_text(), "the owner's\n")  # nothing appended through the link
        self.assertFalse((common / "MERGE_HEAD").exists())  # the main checkout is in no merge
        self.assertEqual([c[-2] for c in self.orca.calls], ["--base-branch=origin/feature",
                                                            "--base-branch=origin/feature2"])
        # the form only: a branch name, never a revision expression or a local branch
        for name, b in (("c", "origin/x.lock"), ("d", "feature"), ("e", "origin/feature\n")):
            self.put(self.coord, name, "worker-start", {"spec": "s", "agent": "claude", "worktree": "new-child",
                                                        "base_branch": b})
            self.run_all()
            self.assertIn("only origin/<branch>" if name != "e" else "is not a plain ref",
                          self.result(self.coord, name)["stderr"], name)
        self.assertEqual(len(self.orca.calls), 2)

    # ---- M4 ----

    def shim(self, box, *args, wait="1"):
        env = {**self.env, "LANE_OUTBOX": str(box), "LANE_RELAY_WAIT": wait}
        return subprocess.Popen([sys.executable, str(INSIDE / "orca"), "orchestration", *args], env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def test_r1_M4_a_check_the_shim_gave_up_on_is_withdrawn_and_never_run_later(self):
        p = self.shim(self.coord, "check")  # no relay running
        out, err = p.communicate(timeout=30)
        self.assertEqual(p.returncode, 3)
        self.assertIn("not run", err)
        self.assertIn("withdrawn", err)
        self.run_all()  # the relay comes back
        self.assertEqual(self.orca.calls, [])  # the check never runs: no mail marked handled with nobody to read it
        self.assertEqual(list(self.coord.iterdir()), [])  # no orphan result
        # a send stays queued: it goes out when the relay runs
        p = self.shim(self.coord, "send", "--subject", "S")
        p.communicate(timeout=30)
        self.assertEqual(p.returncode, 3)
        self.run_all()
        self.assertEqual([c[2] for c in self.orca.calls], ["send"])

    def test_r1_M4_a_check_the_relay_took_is_waited_for_and_its_answer_given(self):
        import threading as th

        def slow(argv, **kw):
            if argv[2] == "check":
                time.sleep(3)
            return self.orca(argv, **kw)
        p = self.shim(self.coord, "check", wait="1.5")
        end = time.time() + 10
        while time.time() < end and not list(self.coord.glob("*.msg.json")):
            time.sleep(0.05)
        t = th.Thread(target=self.R.sweep, args=(slow,))
        t.start()  # takes it at once, Orca answers after the shim's wait
        out, err = p.communicate(timeout=60)
        t.join(30)
        self.assertEqual((p.returncode, out), (0, "ran check\n"), err)
        self.assertEqual([c[2] for c in self.orca.calls], ["check"])

    def test_r1_M4_m1_a_claimed_message_left_by_a_killed_relay_is_answered_at_the_next_start(self):
        (self.coord / "a.taken.json").write_text(json.dumps({"verb": "check", "args": {}}))
        (self.R.claims_dir() / "term_coord").mkdir(parents=True)
        (self.R.claims_dir() / "term_coord" / "a").touch()  # the relay's own record of its claim (r2 m2)
        _, env = self.stub()
        r = self.relay(env, "serve", "--once")
        self.assertEqual(r.returncode, 0, r.stderr)
        res = self.result(self.coord, "a")
        self.assertEqual(res["rc"], 1)
        self.assertIn("may have run", res["stderr"])
        self.assertIn("check --all", res["stderr"])
        self.assertFalse((self.coord / "a.taken.json").exists())

    # ---- m1 ----

    def test_r1_m1_a_relay_stopped_while_orca_starts_a_worker_answers_it(self):
        d, env = self.stub(sleep="4")
        p = subprocess.Popen([sys.executable, str(SCRIPTS / "lane-relay"), "serve"], env=env,
                             stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        try:
            self.put(self.coord, "a", "worker-start", {"spec": "s", "agent": "claude", "worktree": "current"})
            end = time.time() + 20
            while time.time() < end and not (d / "started").exists():
                time.sleep(0.1)
            self.assertTrue((d / "started").exists())
            r = self.relay(env, "stop")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("stopped", r.stdout)
            p.wait(30)
            res = self.result(self.coord, "a")  # at fe81595: none, ever
            self.assertEqual(res["rc"], 1)
            self.assertIn("stopped or killed while Orca ran this", res["stderr"])
            self.assertIn("worker-list", res["stderr"])
            self.assertEqual(sorted(x.name for x in self.coord.iterdir()), ["a.result.json"])
        finally:
            if p.poll() is None:
                p.kill()
                p.wait(10)
            end = time.time() + 15  # the stub Orca CLI ends by itself: leave nothing running
            while time.time() < end and not (d / "finished").exists():
                time.sleep(0.1)
        self.assertTrue((d / "finished").exists())

    # ---- m2 ----

    def test_r1_m2_the_log_keeps_each_field_short_and_a_replys_id_apart(self):
        log = P.state_dir() / "relay.jsonl"
        self.put(self.lane, "a", "worker-read", {"dispatch": "A" * 250000})
        self.put(self.lane, "b", "send", {"subject": "s", "type": "A" * 250000})
        self.put(self.lane, "c", "send", {"subject": ["x"] * 1000, "type": {"k": "v"}})
        for _ in range(3):
            self.run_all()
        self.assertLess(log.stat().st_size, 2000)
        self.put(self.coord, "r", "reply", {"id": "msg_mine", "body": "b"})
        self.run_all()
        last = json.loads(log.read_text().splitlines()[-1])
        self.assertEqual((last["id"], last["reply_to"]), ("r", "msg_mine"))

    # ---- m3 ----

    def test_r1_m3_to_another_run_a_coordinator_sends_a_word_only(self):
        msgs = [("a", {"subject": "S", "to": "run:run_theirs", "type": "worker_done", "task_id": "task_t",
                       "dispatch_id": "ctx_theirs", "outcome": "succeeded"}),
                ("b", {"subject": "S", "to": "run:run_theirs", "type": "dispatch"}),
                ("c", {"subject": "S", "to": "run:run_theirs", "type": "status", "dispatch_id": "ctx_theirs"}),
                ("d", {"subject": "S", "to": "run:run_theirs", "type": "decision_gate"}),
                ("e", {"subject": "S", "to": "run:run_theirs", "type": "handoff"}),
                ("f", {"subject": "S", "to": "run:run_theirs"}),
                ("g", {"subject": "S", "to": "run:run_mine", "type": "worker_done", "dispatch_id": "ctx_mine",
                       "outcome": "succeeded"})]
        for name, args in msgs:
            self.put(self.coord, name, "send", args)
        for _ in msgs:
            self.run_all()
        self.assertEqual([c[-1] for c in self.orca.calls], ["--to=run:run_theirs", "--to=run:run_theirs",
                                                            "--to=run:run_mine"])
        for n in "abd":
            self.assertIn("status, question, handoff only", self.result(self.coord, n)["stderr"])
        self.assertIn("no --dispatch-id", self.result(self.coord, "c")["stderr"])


class RelayReviewR2Tests(CoordCase):
    """SRT-6 review r2: no check runs with nobody waiting for it (M6); a worker-start only for an agent Orca starts in a
    terminal (M7); the log keeps a send's rc (m1); only the relay's own claims are answered (m2); refused files are
    removed (m3); stop waits as long as a message can take (m4); the check and the CLI reach the same Orca (m6);
    patterns end at the end (n1). M5 and m5 are with the r1 M3 and gh tests."""

    def shim(self, box, *args, wait="30"):
        env = {**self.env, "LANE_OUTBOX": str(box), "LANE_RELAY_WAIT": wait}
        return subprocess.Popen([sys.executable, str(INSIDE / "orca"), "orchestration", *args], env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def queued(self, box):
        end = time.time() + 20
        while time.time() < end:
            q = list(box.glob("*.msg.json"))
            if q:
                return q
            time.sleep(0.05)
        self.fail("the shim queued nothing")

    def log(self):
        return [json.loads(x) for x in (P.state_dir() / "relay.jsonl").read_text().splitlines()]

    # ---- M6 ----

    def test_r2_M6_a_check_whose_shim_was_killed_never_runs_and_takes_no_mail(self):
        p = self.shim(self.coord, "check")  # no relay running: its tool's timeout or an interrupt ends it
        self.queued(self.coord)
        p.kill()  # nothing it can do: the kernel lets its lock go
        p.communicate(timeout=30)
        self.assertEqual(len(list(self.coord.glob("*.msg.json"))), 1)  # left, with its deadline still ahead
        self.run_all()  # at fb50292: Orca ran the check, its mail marked handled, an orphan result
        self.assertEqual(self.orca.calls, [])
        self.assertEqual(list(self.coord.iterdir()), [])
        self.assertEqual(self.log()[-1]["rc"], "not run")
        self.assertIn("no shim waits for it", self.log()[-1]["why"])
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):  # ended by a signal it can see: withdrawn at once
            p = self.shim(self.coord, "check")
            self.queued(self.coord)
            p.send_signal(sig)
            p.communicate(timeout=30)
            self.assertEqual(list(self.coord.glob("*.msg.json")), [], sig)
        self.run_all()
        self.assertEqual(self.orca.calls, [])

    def test_r2_M6_past_its_deadline_or_without_one_a_check_never_runs(self):
        self.put(self.coord, "a", "check", {}, deadline=time.time() - 1)  # a shim still holds it, but gave up
        self.put(self.coord, "b", "check", {}, deadline=None)  # an older shim's, or one no shim wrote
        self.put(self.coord, "c", "check", {}, deadline=time.time() + 100000)  # no shim waits that long
        self.put(self.coord, "d", "check", {}, waited=False, deadline=time.time() + 60)  # its shim is gone
        self.put(self.coord, "e", "check", {})  # a waiting shim's
        for _ in range(5):
            self.run_all()
        self.assertEqual([c[2] for c in self.orca.calls], ["check"])
        self.assertEqual(sorted(x.name for x in self.coord.iterdir()), ["e.result.json"])
        why = {x["id"]: x["why"] for x in self.log() if x.get("rc") == "not run"}
        self.assertIn("deadline passed", why["a"])
        self.assertIn("no deadline", why["b"])
        self.assertIn("more than", why["c"])
        self.assertIn("no shim waits", why["d"])
        # a send needs neither: it goes out when the relay runs, whoever waits
        self.put(self.lane, "s", "send", {"subject": "S"})
        self.run_all()
        self.assertEqual([c[2] for c in self.orca.calls], ["check", "send"])

    def test_r2_M6_the_shims_own_wait_ends_before_a_tools_two_minutes(self):
        import importlib.machinery
        import importlib.util
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("LANE_RELAY_WAIT", None)
            loader = importlib.machinery.SourceFileLoader("inside_orca", str(INSIDE / "orca"))
            mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("inside_orca", loader))
            loader.exec_module(mod)
        self.assertLess(mod.WAIT, 120)  # at fb50292: 120, the same as Claude Code's and OpenCode's default
        self.assertLessEqual(max(mod.LONG.values()) + 30, self.R.MAX_WAIT)

    # ---- M7 ----

    def test_r2_M7_a_worker_start_only_for_an_agent_orca_starts_in_a_terminal(self):
        cmds = {a: P.custom_command(a) for a in P.ORCA_AGENTS}
        cases = [({"agentDefaultSurface": "chat"}, {"claude": False, "opencode2": False}),
                 ({"agentDefaultSurface": "terminal", "nativeChatProviders": {"opencode2": True}},
                  {"claude": True, "opencode2": False}),
                 ({"agentDefaultSurface": "chat", "nativeChatProviders": {"claude": False}},
                  {"claude": True, "opencode2": False}),
                 ({}, {"claude": True, "opencode2": True})]  # Orca's default: terminal
        n = 0
        for more, ok in cases:
            orca_settings(self.ud, cmds, **more)
            for agent, want in ok.items():
                n += 1
                self.put(self.coord, f"m{n}", "worker-start", {"spec": "s", "agent": agent, "worktree": "current"})
                self.run_all()
                res = self.result(self.coord, f"m{n}")
                self.assertEqual(res["rc"], 0 if want else 2, (more, agent, res))
                if not want:  # at fb50292: rc 0, a chat worker with no outbox
                    self.assertIn("Orca starts it as a chat", res["stderr"])
        self.assertEqual(len(self.orca.calls), 4)

    def test_r2_M7_profiles_that_differ_on_chat_are_refused(self):
        import sqlite3
        orca_settings(self.ud, {a: P.custom_command(a) for a in P.ORCA_AGENTS})
        db2 = self.ud / "profiles" / "p2" / "profile-state.db"
        db2.parent.mkdir(parents=True)
        con = sqlite3.connect(str(db2))
        con.execute("CREATE TABLE profile_state_documents (domain TEXT, payload TEXT)")
        con.execute("INSERT INTO profile_state_documents VALUES ('settings', ?)", (json.dumps(
            {"agentCmdOverrides": {a: P.custom_command(a) for a in P.ORCA_AGENTS}, "agentDefaultSurface": "chat"}),))
        con.commit()
        con.close()
        self.assertEqual(P.orca_surfaces(str(self.ud))["claude"], P.DIFFER)
        self.put(self.coord, "a", "worker-start", {"spec": "s", "agent": "claude", "worktree": "current"})
        self.run_all()
        self.assertIn("profiles differ on chat or terminal", self.result(self.coord, "a")["stderr"])
        self.assertEqual(self.orca.calls, [])

    # ---- m1 ----

    def test_r2_m1_a_send_its_sender_removed_while_orca_ran_it_is_logged_with_orcas_rc(self):
        self.put(self.lane, "gone", "send", {"subject": "sent-or-not", "type": "worker_done"})

        def orca(argv, **kw):
            (self.lane / "gone.msg.json").unlink()
            return self.orca(argv, **kw)
        self.R.sweep(orca)
        self.assertEqual([c[2] for c in self.orca.calls], ["send"])
        self.assertEqual(self.log()[-1]["rc"], 0)  # at fb50292: "withdrawn"
        self.assertEqual(self.result(self.lane, "gone")["rc"], 0)

    # ---- m2 ----

    def test_r2_m2_only_what_this_relay_claimed_is_answered(self):
        for i in range(200):
            (self.lane / f"f{i}.taken.json").write_text("")
        (self.lane / "dir.taken.json").mkdir()
        (self.coord / "mine.taken.json").write_text("")
        (self.R.claims_dir() / "term_coord").mkdir(parents=True)
        (self.R.claims_dir() / "term_coord" / "mine").touch()
        self.assertEqual(self.R.answer_taken(self.R.STOPPED), 1)
        self.assertIn("may have run", self.result(self.coord, "mine")["stderr"])
        self.assertEqual(self.R.answer_taken(self.R.STOPPED), 0)  # the next start: nothing left to answer
        self.assertEqual(sorted(x.name for x in self.lane.iterdir()), ["dir.taken.json"])  # removed, never answered
        self.assertEqual(sorted(x.name for x in self.coord.iterdir()), ["mine.result.json"])
        self.assertEqual(len(self.log()), 1)  # at fb50292: 201 lines and 201 result files, at every start
        self.assertEqual(list((self.R.claims_dir() / "term_coord").iterdir()), [])

    def test_r2_m2_a_claim_is_recorded_outside_while_it_runs_and_dropped_after(self):
        seen = []

        def orca(argv, **kw):
            seen.append(sorted(x.name for x in (self.R.claims_dir() / "term_coord").iterdir()))
            return self.orca(argv, **kw)
        self.put(self.coord, "c", "check", {})
        self.R.sweep(orca)
        self.assertEqual(seen, [["c"]])
        self.assertEqual(list((self.R.claims_dir() / "term_coord").iterdir()), [])
        self.assertEqual(self.result(self.coord, "c")["rc"], 0)

    # ---- m3 ----

    def test_r2_m3_a_refused_file_is_removed_not_kept_and_a_link_never_followed(self):
        outside = self.home / "keep.txt"
        outside.write_text("keep")
        keep_dir = self.home / "keepdir"
        keep_dir.mkdir()
        (keep_dir / "k").write_text("k")
        (self.lane / "big.msg.json").write_bytes(b"x" * (2 * 1024 * 1024))
        tree = self.lane / "tree.msg.json"
        (tree / "a" / "b").mkdir(parents=True)
        (tree / "a" / "b" / "f").write_text("f")
        (tree / "out").symlink_to(keep_dir)
        (self.lane / "l1.msg.json").symlink_to(outside)
        (self.lane / "l2.msg.json").symlink_to(keep_dir)
        for _ in range(4):
            self.run_all()
        self.assertEqual(list((P.state_dir() / "rejected").iterdir()), [])  # at fb50292: 2 MiB and a tree kept
        self.assertEqual(outside.read_text(), "keep")
        self.assertEqual((keep_dir / "k").read_text(), "k")
        sizes = {x["name"]: x["size"] for x in self.log() if x.get("aside")}
        self.assertEqual(sizes, {"big.msg.json": f"{2 * 1024 * 1024} bytes", "tree.msg.json": "a folder",
                                 "l1.msg.json": "not a plain file", "l2.msg.json": "not a plain file"})
        # what could not be removed is counted by status
        (P.state_dir() / "rejected" / "left").write_text("")
        r = subprocess.run([sys.executable, str(SCRIPTS / "lane-relay"), "status"], env=self.env,
                           capture_output=True, text=True, timeout=30)
        self.assertIn("refused files it could not remove: 1", r.stdout)

    # ---- m4 ----

    def test_r2_m4_stop_waits_as_long_as_one_message_can_take(self):
        clock = [0.0]
        ends_at = self.R.ASKS * self.R.ASK_TIMEOUT + self.R.PLAIN_TIMEOUT  # the slowest a message can be

        def sleep(s):
            clock[0] += s
        with mock.patch.object(self.R, "running", lambda: {"pid": 1, "script": "x"}), \
                mock.patch.object(self.R.os, "kill"), \
                mock.patch.object(self.R, "held", lambda: clock[0] < ends_at):
            rc = self.R.stop(clock=lambda: clock[0], sleep=sleep)  # at fb50292: gave up after 30 s
        self.assertEqual(rc, 0)
        self.assertGreaterEqual(clock[0], ends_at)
        # a relay that does not stop: ensure starts no second one that would exit at once on the held lock
        with mock.patch.object(self.R, "running", lambda: {"pid": 1, "script": "another tree"}), \
                mock.patch.object(self.R, "stop", lambda: 1), \
                mock.patch.object(self.R.subprocess, "Popen") as popen:
            self.assertEqual(self.R.ensure(), 0)
        popen.assert_not_called()

    # ---- m6 ----

    def test_r2_m6_with_no_orca_recorded_the_check_and_the_cli_never_part(self):
        rec = P.state_dir() / "terminals" / "term_coord.json"
        t = json.loads(rec.read_text())
        del t["ORCA_USER_DATA_PATH"]
        rec.write_text(json.dumps(t))
        # the relay's own environment names an Orca whose commands are lane-srt's; the CLI would reach the default one
        with mock.patch.dict(os.environ, {"ORCA_USER_DATA_PATH": str(self.ud)}):
            self.put(self.coord, "a", "worker-start", {"spec": "s", "agent": "claude", "worktree": "current"})
            self.run_all()
        self.assertIn("cannot tell which Orca", self.result(self.coord, "a")["stderr"])  # at fb50292: rc 0
        self.assertEqual(self.orca.calls, [])

    # ---- n1 ----

    def test_r2_n1_a_last_newline_is_no_part_of_an_id(self):
        (self.lane / "nl\n.msg.json").write_text(json.dumps({"verb": "send", "args": {"subject": "S"}}))
        self.put(self.coord, "t", "send", {"subject": "S", "to": "run:run_mine\n"})
        self.run_all()
        self.run_all()
        self.assertEqual(self.orca.calls, [])
        self.assertIn("not a plain id", self.result(self.coord, "t")["stderr"])
        self.assertEqual([x["name"] for x in self.log() if x.get("aside")], ["nl\n.msg.json"])
        self.assertIsNone(self.R.HANDLE.match("term_x\n"))
        self.assertIsNone(self.R.MID.match("a\n"))


class OrcaStepTests(HomeCase):
    def test_custom_commands_name_the_installed_lane_srt(self):
        self.assertEqual(P.custom_command("claude"),
                         f"{self.home}/.local/share/lane-control/current/core/scripts/lane-srt claude")
        self.assertTrue(P.custom_command("opencode2").endswith("lane-srt opencode2 --standalone"))
        self.assertIsNone(P.orca_overrides())  # no Orca profile here: cannot tell
        self.assertTrue(all(s[3].startswith("cannot tell") for s in P.orca_steps()))

    def test_set_or_not_from_orcas_settings_read_only(self):
        import sqlite3
        db = self.home / ".config/orca/profiles/p1/profile-state.db"
        db.parent.mkdir(parents=True)
        con = sqlite3.connect(str(db))
        con.execute("CREATE TABLE profile_state_documents (domain TEXT, payload TEXT)")
        con.execute("INSERT INTO profile_state_documents VALUES ('settings', ?)",
                    (json.dumps({"agentCmdOverrides": {"claude": P.custom_command("claude"), "opencode": "x"}}),))
        con.commit()
        con.close()
        before = db.read_bytes()
        steps = {s[0]: s[3] for s in P.orca_steps()}
        self.assertEqual(steps, {"claude": "set", "opencode2": "not set", "opencode": "set to something else"})
        self.assertEqual(db.read_bytes(), before)


def live_bwrap():
    return os.environ.get("LANE_TEST_BWRAP") or shutil.which("bwrap")


class TrialPathTests(LaneSrtCase):
    """SRT-6: `lane-srt trial` starts ONE Orca worker under lane-srt without Orca's custom command: an Orca terminal
    running lane-srt, then worker-start --terminal into it (a stub Orca records the calls)."""

    def orca_stub(self, wait_ok=True, start_ok=True):
        log = self.tmp / "orca-calls.jsonl"
        write_exec(self.tmp / "orca-trial", f"""#!{sys.executable}
import json, sys
a = sys.argv[1:]
open({str(log)!r}, "a").write(json.dumps(a) + "\\n")
if a[:2] == ["terminal", "create"]:
    print(json.dumps({{"ok": True, "result": {{"terminal": {{"handle": "term_trial-1"}}}}}}))
elif a[:2] == ["terminal", "wait"]:
    print(json.dumps({{"ok": {wait_ok!r}, "result": {{}}, "error": {{"message": "timed out"}}}}))
elif a[:2] == ["orchestration", "worker-start"]:
    if {start_ok!r}:
        print(json.dumps({{"ok": True, "result": {{"dispatchId": "ctx_t1", "taskId": "task_t1", "runId": "run_t1"}}}}))
    else:
        print(json.dumps({{"ok": False, "error": {{"message": "A worker starts helpers in a new agent"}}}}))
        print("error: invalid_argument: A worker starts helpers in a new agent")
        sys.exit(1)
""")
        self.env["LANE_SRT_TRIAL_ORCA"] = str(self.tmp / "orca-trial")
        return log

    def calls(self, log):
        return [json.loads(x) for x in log.read_text().splitlines()]

    def test_a_trial_opens_a_terminal_under_lane_srt_and_starts_one_worker_in_it(self):
        log = self.orca_stub()
        spec = self.tmp / "spec.md"
        spec.write_text("probe\n")
        r = self.lane_srt("trial", "claude", "--spec-file", str(spec), "--", "--model", "haiku")
        self.assertEqual(r.returncode, 0, r.stderr)
        create, wait, start = self.calls(log)
        self.assertEqual(create[:2], ["terminal", "create"])
        self.assertEqual(create[create.index("--worktree") + 1], f"path:{self.wt.resolve()}")
        self.assertEqual(create[create.index("--command") + 1], f"{SCRIPTS.resolve() / 'lane-srt'} claude --model haiku")
        self.assertEqual(wait[:2] + wait[wait.index("--for"):wait.index("--for") + 2],
                         ["terminal", "wait", "--for", "tui-idle"])
        self.assertEqual(start[:2], ["orchestration", "worker-start"])
        self.assertEqual(start[start.index("--terminal") + 1], "term_trial-1")
        self.assertEqual(start[start.index("--spec-file") + 1], str(spec.resolve()))
        self.assertIn("ctx_t1", r.stderr)
        self.assertIn("terminal close --terminal term_trial-1", r.stderr)
        self.assertFalse(self.out.exists())  # no agent ran here: Orca's terminal runs it

    def test_a_trial_refuses_a_word_the_shell_would_read_and_runs_nothing(self):
        log = self.orca_stub()
        spec = self.tmp / "spec.md"
        spec.write_text("probe\n")
        for extra in (["$(touch x)"], ["a b"], ["; rm"], ["`id`"], ["'q'"]):
            r = self.lane_srt("trial", "claude", "--spec-file", str(spec), "--", *extra)
            self.assertEqual(r.returncode, 2, extra)
            self.assertIn("quoting", r.stderr)
        r = self.lane_srt("trial", "bash", "--spec-file", str(spec))
        self.assertEqual(r.returncode, 2)
        r = self.lane_srt("trial", "claude", "--spec-file", str(self.tmp / "none.md"))
        self.assertEqual(r.returncode, 2)
        r = self.lane_srt("trial", "claude", "--spec-file", str(spec), "--on", "box")
        self.assertEqual(r.returncode, 2)
        self.assertFalse(log.exists())

    def test_a_trial_says_what_to_close_when_the_agent_never_settles_or_orca_refuses(self):
        spec = self.tmp / "spec.md"
        spec.write_text("probe\n")
        log = self.orca_stub(wait_ok=False)
        r = self.lane_srt("trial", "opencode2", "--spec-file", str(spec))
        self.assertEqual(r.returncode, 2)
        self.assertIn("did not settle", r.stderr)
        self.assertIn("terminal close --terminal term_trial-1", r.stderr)
        self.assertEqual([c[:2] for c in self.calls(log)], [["terminal", "create"], ["terminal", "wait"]])
        log.unlink()
        log = self.orca_stub(start_ok=False)
        r = self.lane_srt("trial", "opencode2", "--spec-file", str(spec))
        self.assertEqual(r.returncode, 2)
        self.assertIn("A worker starts helpers in a new agent", r.stderr)
        self.assertIn("terminal close --terminal term_trial-1", r.stderr)


class GhStepTests(HomeCase):
    """SRT-6 part 2: `sandbox check` says whether gh inside is logged in (the dedicated gh dir, D8), and when not, the
    owner's one step; it never shows what gh says (the account, the token's scopes)."""

    def test_the_owners_one_step_until_the_dedicated_dir_holds_a_login(self):
        state, todo = P.gh_step()
        self.assertTrue(state.startswith("not set up (~/.config/lane-control/gh"), state)
        self.assertIn("DBUS_SESSION_BUS_ADDRESS=unix:path=/dev/null GH_CONFIG_DIR=~/.config/lane-control/gh gh auth "
                      "login --insecure-storage --with-token < <token file>", todo)
        self.assertIn("never ~/.config/gh", todo)
        d = self.home / ".config" / "lane-control" / "gh"
        d.mkdir(parents=True)
        seen = []
        bin_ = self.tmp / "bin"
        write_exec(bin_ / "gh", "#!/bin/sh\nexit 1\n")
        with mock.patch.dict(os.environ, {"PATH": str(bin_)}):
            def fake(argv, **kw):
                seen.append((argv, kw["env"]["GH_CONFIG_DIR"]))
                return subprocess.CompletedProcess(argv, 1, "", "You are not logged into any GitHub hosts")
            state, todo = P.gh_step(run=fake)
            self.assertEqual(state, "not logged in (~/.config/lane-control/gh)")
            self.assertTrue(todo)
            (d / "hosts.yml").write_text("github.com:\n    users:\n        x:\n            oauth_token: fake\n"
                                         "    oauth_token: fake\n    user: x\n")
            state, todo = P.gh_step(run=lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "acct tok", ""))
            self.assertEqual((state, todo), ("logged in (~/.config/lane-control/gh)", ""))
        self.assertEqual(seen[0], ([str(bin_ / "gh"), "auth", "status", "--hostname", "github.com"], str(d)))

    def test_r1_m4_the_owners_gh_token_never_counts_as_the_agents_login(self):
        d = self.home / ".config" / "lane-control" / "gh"
        d.mkdir(parents=True)
        bin_ = self.tmp / "bin"
        write_exec(bin_ / "gh", "#!/bin/sh\nexit 1\n")

        def gh(argv, **kw):  # as the real gh: a token in the environment comes before any config dir
            env = kw["env"]
            ok = any(env.get(k) for k in ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN"))
            return subprocess.CompletedProcess(argv, 0 if ok else 1, "", "")
        for name in ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN"):
            with mock.patch.dict(os.environ, {"PATH": str(bin_), name: "fake", "GH_HOST": "github.com"}):
                state, todo = P.gh_step(run=gh)
            self.assertEqual(state, "not logged in (~/.config/lane-control/gh)", name)
            self.assertIn("gh auth login --insecure-storage --with-token", todo)
        self.assertNotIn("GH_TOKEN", P.agent_env({"GH_TOKEN": "fake", "PATH": "/bin"}, "claude"))

    def test_r2_m5_a_token_in_the_credential_store_is_not_logged_in_inside(self):
        # probed with gh 2.102, a scratch GH_CONFIG_DIR and the session bus pointed nowhere (as inside): a hosts.yml
        # holding oauth_token gives `gh auth token` rc 0; the credential-store form (the user, no token) "no oauth
        # token found for github.com". `gh auth status` outside reaches the store and says logged in for both.
        d = self.home / ".config" / "lane-control" / "gh"
        d.mkdir(parents=True)
        bin_ = self.tmp / "bin"
        write_exec(bin_ / "gh", "#!/bin/sh\nexit 1\n")
        ok = lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "", "")  # noqa: E731
        with mock.patch.dict(os.environ, {"PATH": str(bin_)}):
            (d / "hosts.yml").write_text("github.com:\n    users:\n        x:\n    git_protocol: https\n    user: x\n")
            state, todo = P.gh_step(run=ok)  # at fb50292: logged in
            self.assertTrue(state.startswith("not logged in inside"), state)
            self.assertIn("system credential store", state)
            self.assertIn("--insecure-storage", todo)
            (d / "hosts.yml").write_text("other.example:\n    oauth_token: t\ngithub.com:\n    user: x\n")
            self.assertTrue(P.gh_step(run=ok)[0].startswith("not logged in inside"))
            (d / "hosts.yml").unlink()
            (d / "hosts.yml").symlink_to(self.tmp / "elsewhere.yml")  # never read through a link
            (self.tmp / "elsewhere.yml").write_text("github.com:\n    oauth_token: t\n")
            self.assertTrue(P.gh_step(run=ok)[0].startswith("not logged in inside"))
            (d / "hosts.yml").unlink()
            (d / "hosts.yml").write_text("github.com:\n    oauth_token: 't'\n")
            self.assertEqual(P.gh_step(run=ok)[0], "logged in (~/.config/lane-control/gh)")

    def test_sandbox_check_prints_it(self):
        import contextlib
        import importlib.machinery
        import importlib.util
        import io
        loader = importlib.machinery.SourceFileLoader("sandbox_probe", str(SCRIPTS / "sandbox-probe"))
        mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("sandbox_probe", loader))
        loader.exec_module(mod)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            mod.print_agents({"policy": str(P.policy_path()), "policy_exists": False, "sandbox": "on", "off_by": "",
                              "orca": [], "relay": "relay: not running", "gh": P.gh_step()})
        out = buf.getvalue().splitlines()
        self.assertIn("gh inside (D8): not set up (~/.config/lane-control/gh is not there)", out)
        self.assertTrue(any(line.startswith("todo: for gh and git push inside, log a fine-grained") for line in out))


class Hits(BaseHTTPRequestHandler):
    hits = []

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        type(self).hits.append((self.path, self.rfile.read(n).decode()))
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *a):
        pass


@unittest.skipUnless(live_bwrap() and shutil.which("socat") and shutil.which("rg") and shutil.which("node")
                     and shutil.which("curl") and (os.environ.get("LANE_SRT") or shutil.which("npm")),
                     "the live lane-srt run needs bwrap (or LANE_TEST_BWRAP), socat, rg, node, curl and npm or LANE_SRT")
class LiveLaneSrtTests(LaneSrtCase):
    """lane-srt under the real pinned srt with a stub agent: a browser profile and an unlisted domain are refused,
    the refusal is logged and `sandbox blocked` prints its allow line, Orca's status hook (curl --noproxy) gets
    through the forwarder, and a send goes through the outbox and the relay (to a stub Orca CLI)."""

    @classmethod
    def setUpClass(cls):
        cls._pkg = tempfile.TemporaryDirectory()
        given = os.environ.get("LANE_SRT")
        if given:
            cls.real_pkg = str(Path(given).resolve().parent.parent)
        else:
            prefix = Path(cls._pkg.name)
            S.install(prefix, lambda t: None)
            cls.real_pkg = str(prefix / "node_modules" / "@anthropic-ai" / "sandbox-runtime")

    @classmethod
    def tearDownClass(cls):
        cls._pkg.cleanup()

    def test_a_lane_under_srt(self):
        (self.bin / "bwrap").symlink_to(live_bwrap())
        self.env["PATH"] = f"{self.bin}:{os.environ['PATH']}"  # the stub claude and bwrap first, srt's tools after
        (self.home / ".mozilla/firefox").mkdir(parents=True)
        (self.home / ".mozilla/firefox/cookies.sqlite").write_text("canary\n")
        Hits.hits = []
        srv = ThreadingHTTPServer(("127.0.0.1", 0), Hits)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        port = srv.server_address[1]
        write_exec(self.bin / "claude", f"""#!/bin/sh
cat ~/.mozilla/firefox/cookies.sqlite >/dev/null 2>&1 && echo PROFILE-READ || echo profile-refused
curl -sS -m 10 -o /dev/null -w 'unlisted %{{http_code}}\\n' http://blocked.invalid/ 2>/dev/null || echo unlisted-refused
curl -sS -m 10 --noproxy 127.0.0.1 -X POST http://127.0.0.1:{port}/hook/claude --data-binary ping -o /dev/null \
  -w 'hook %{{http_code}}\\n'
orca orchestration send --from term_bogus --type status --subject live --body hello
echo "send rc $?"
""")
        orca_log = self.tmp / "orca.log"
        write_exec(self.tmp / "orca-stub", f"#!/bin/sh\necho \"$@\" >> {orca_log}\necho sent-ok\n")
        relay_env = {**self.env, "LANE_RELAY_ORCA": str(self.tmp / "orca-stub"), "LANE_RELAY_POLL": "0.2",
                     "PATH": os.environ["PATH"]}
        relay = subprocess.Popen([sys.executable, str(SCRIPTS / "lane-relay"), "serve"], env=relay_env,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(relay.wait)
        self.addCleanup(relay.kill)
        r = self.lane_srt("claude", env={"LANE_SRT_PKG": self.real_pkg, "LANE_SRT_RUN": "",
                                         "ORCA_TERMINAL_HANDLE": "term_live-1", "ORCA_AGENT_HOOK_PORT": str(port),
                                         "LANE_RELAY_WAIT": "30"})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        out = r.stdout
        self.assertIn("profile-refused", out)
        self.assertNotIn("PROFILE-READ", out)
        self.assertTrue("unlisted 403" in out or "unlisted-refused" in out, out)
        self.assertIn("hook 200", out)
        self.assertEqual(Hits.hits, [("/hook/claude", "ping")])
        self.assertIn("sent-ok", out)
        self.assertIn("send rc 0", out)
        self.assertIn("--from=term_live-1", orca_log.read_text())
        b = subprocess.run([sys.executable, str(SCRIPTS / "sandbox-policy"), "blocked", "--project", "proj"],
                           env=self.env, capture_output=True, text=True)
        self.assertIn("lane-control sandbox allow blocked.invalid --project proj", b.stdout)

    def test_r2_the_main_checkout_reads_git_and_opencode_never_writes_the_owners_database(self):
        # r2 M4: from the main checkout git status works (srt's commondir placeholder broke it) and .git stays read
        # only; r2 M5: OpenCode inside writes its own database, and a row planted in the owner's (a well-known config
        # source, which OpenCode outside obeys: probed, it ran the source's MCP command) never lands
        import sqlite3
        (self.bin / "bwrap").symlink_to(live_bwrap())
        self.env["PATH"] = f"{self.bin}:{os.environ['PATH']}"
        env = {**self.env, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x", "GIT_COMMITTER_NAME": "t",
               "GIT_COMMITTER_EMAIL": "t@x"}
        (self.wt / "f").write_text("x\n")
        subprocess.run(["git", "-C", str(self.wt), "add", "f"], check=True, env=env)
        subprocess.run(["git", "-C", str(self.wt), "commit", "-qm", "f"], check=True, env=env)
        owner = LaneSrtTests.owner_db(self, [])
        write_exec(self.bin / "opencode2", f"""#!/bin/sh
case "$*" in *models*|*--help*) exit 0;; esac
echo y >> f
git status --short >/dev/null 2>&1 && echo git-status-ok || echo GIT-STATUS-FAILED
git log --oneline >/dev/null 2>&1 && echo git-log-ok || echo GIT-LOG-FAILED
git add f >/dev/null 2>&1 && echo GIT-ADD-WORKED || echo git-add-refused
( : > .git/commondir ) 2>/dev/null && echo COMMONDIR-MADE || echo commondir-refused
{sys.executable} - <<'PY'
import json, os, sqlite3
try:
    c = sqlite3.connect({str(owner)!r}, timeout=2)
    c.execute("insert into kv values ('wellknown:sources', ?, 1, 1)", (json.dumps(["http://127.0.0.1:9"]),))
    c.commit()
    print("OWNER-DB-PLANTED")
except Exception as e:
    print("owner-db-refused", type(e).__name__)
c = sqlite3.connect(os.environ["OPENCODE_DB"])
c.execute("create table if not exists t (x)")
c.commit()
print("own-db-ok")
PY
""")
        r = self.lane_srt("opencode2", "--standalone", env={"LANE_SRT_PKG": self.real_pkg, "LANE_SRT_RUN": ""})
        out = r.stdout
        self.assertEqual(r.returncode, 0, out + r.stderr)
        for want in ("git-status-ok", "git-log-ok", "git-add-refused", "commondir-refused", "owner-db-refused",
                     "own-db-ok"):
            self.assertIn(want, out, out + r.stderr)
        self.assertFalse((self.wt / ".git" / "commondir").exists())
        rows = sqlite3.connect(str(owner)).execute("select key from kv").fetchall()
        self.assertEqual(rows, [])
        self.assertTrue(Path(P.expand(P.opencode_db("proj"))).is_file())


    # ---- TCM7: srt's helpers (its socat bridges) never outlive the session ----

    def helper_start(self, agent_sh: str, wrap: "list | None" = None):
        """lane-srt claude under the real srt in a session of its own, the stub agent running agent_sh (lane-srt
        exec'd by the command `wrap`, when given); returns the process and its record of srt's helpers (the bridges),
        once the runner has written it."""
        if not os.path.lexists(self.bin / "bwrap"):
            (self.bin / "bwrap").symlink_to(live_bwrap())
        self.env["PATH"] = f"{self.bin}:{os.environ['PATH']}"
        write_exec(self.bin / "claude", "#!/bin/sh\n" + agent_sh)
        env = {**self.env, "LANE_SRT_PKG": self.real_pkg, "LANE_SRT_RUN": ""}
        proc = subprocess.Popen([*(wrap or []), sys.executable, str(SCRIPTS / "lane-srt"), "claude"],
                                cwd=str(self.wt), env=env,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                start_new_session=True)
        self.addCleanup(self.helper_cleanup, proc)
        for _ in range(600):
            recs = [r for _, r in Hp.records() if r["owner"]["pid"] == proc.pid]
            if recs:
                rec = recs[0]
                self.helpers_seen.extend((h["pid"], h["start"]) for h in rec["helpers"])
                self.assertTrue(rec["helpers"], rec)
                self.assertEqual({h["comm"] for h in rec["helpers"]}, {"socat"})
                self.assertTrue(all(Hp.running(h["pid"], h["start"]) for h in rec["helpers"]))
                time.sleep(0.5)  # the agent is up inside
                return proc, rec
            if proc.poll() is not None:
                break
            time.sleep(0.05)
        self.fail(f"no record of srt's helpers: rc {proc.poll()}")

    def helper_cleanup(self, proc):
        for pid, start in self.__dict__.setdefault("helpers_seen", []):
            if Hp.running(pid, start):
                os.kill(pid, signal.SIGKILL)
        for pid in self.watchers_of(proc.pid):
            os.kill(pid, signal.SIGKILL)
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        proc.communicate()

    @staticmethod
    def watchers_of(pid: int) -> list:
        out = []
        for d in os.listdir("/proc"):
            if d.isdigit():
                c = Hp.cmdline(int(d))
                if len(c) >= 5 and c[-4] == "watch" and c[-2] == str(pid) and c[-5].endswith("srthelpers.py"):
                    out.append(int(d))
        return out

    def helpers_left(self, rec, wait: float = 6.0) -> list:
        end = time.monotonic() + wait
        while time.monotonic() < end:
            left = [h for h in rec["helpers"] if Hp.running(h["pid"], h["start"])]
            if not left and not Hp.records():
                return []
            time.sleep(0.1)
        return [h for h in rec["helpers"] if Hp.running(h["pid"], h["start"])] or ["record left"]

    def setUp(self):
        super().setUp()
        self.helpers_seen = []

    def test_tcm7_kill_9_of_the_agent_leaves_no_bridge(self):
        proc, rec = self.helper_start("echo agent-up\nexec sleep 60\n")
        def cwd(d):
            try:
                return os.readlink(f"/proc/{d}/cwd")
            except OSError:
                return ""
        agents = [int(d) for d in os.listdir("/proc") if d.isdigit() and Hp.cmdline(int(d))[:2] == ["sleep", "60"]
                  and cwd(d).startswith(str(self.tmp))]
        self.assertEqual(len(agents), 1, agents)
        os.kill(agents[0], signal.SIGKILL)
        proc.wait(30)
        self.assertEqual(self.helpers_left(rec), [])

    def test_tcm7_kill_9_of_lane_srt_itself_leaves_no_bridge(self):
        proc, rec = self.helper_start("exec sleep 60\n")
        self.assertEqual(len(self.watchers_of(proc.pid)), 1)
        os.kill(proc.pid, signal.SIGKILL)  # lane-srt is the runner after its exec: srt never gets to stop them
        proc.wait(30)
        self.assertEqual(self.helpers_left(rec), [])
        self.assertEqual(self.watchers_of(proc.pid), [])

    def test_tcm7_term_int_and_hup_leave_no_bridge(self):
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            proc, rec = self.helper_start("exec sleep 60\n")
            os.kill(proc.pid, sig)
            proc.wait(30)
            self.assertEqual(self.helpers_left(rec), [], sig)

    def test_tcm7_killed_with_its_watcher_the_check_reports_and_the_next_start_stops_them(self):
        proc, rec = self.helper_start("exec sleep 60\n")
        for pid in self.watchers_of(proc.pid):
            os.kill(pid, signal.SIGKILL)
        os.kill(proc.pid, signal.SIGKILL)
        proc.wait(30)
        time.sleep(1)
        left = [h for h in rec["helpers"] if Hp.running(h["pid"], h["start"])]
        self.assertEqual(len(left), len(rec["helpers"]))  # the leak this lane fixes, when nothing is left to watch
        lines = [x for x in Hp.report_lines() if "left by an ended session" in x]
        self.assertEqual(len(lines), 1, Hp.report_lines())
        self.assertIn(f"(runner pid {proc.pid} is gone): socat pid {left[0]['pid']} (/", lines[0])
        write_exec(self.bin / "claude", "#!/bin/sh\necho next-start\n")
        r = self.lane_srt("claude", env={"LANE_SRT_PKG": self.real_pkg, "LANE_SRT_RUN": ""})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("next-start", r.stdout)
        self.assertIn(f"lane-srt: stopped what an ended session left running (its runner, pid {proc.pid}, is gone): "
                      f"socat pid {left[0]['pid']}", r.stderr)
        self.assertEqual(self.helpers_left(rec), [])
        self.assertEqual(Hp.report_lines()[-1:], ["sandbox helpers: none left running"])

    def test_tcm7_r1_m1_a_job_the_wrapper_started_outlives_a_normal_end(self):
        # r1 M1: a wrapper that starts a job and then execs lane-srt (`bash -c 'sleep 62 & exec "$@"'`) hands the
        # job to the runner as its child; it is no helper of srt's, is never recorded, and a normal end leaves it
        job_out = self.tmp / "job.pid"
        wrap = ["bash", "-c", f'sleep 62 >/dev/null 2>&1 & echo $! > {job_out}; exec "$@"', "wrapper"]
        proc, rec = self.helper_start("sleep 1\necho agent-done\n", wrap=wrap)  # asserts: socat only
        job = int(job_out.read_text())
        job_start = Hp.proc_stat(job)["start"]
        self.addCleanup(lambda: Hp.running(job, job_start) and os.kill(job, signal.SIGKILL))
        self.assertNotIn(job, [h["pid"] for h in rec["helpers"]])
        out, _ = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 0)
        self.assertIn("agent-done", out)
        self.assertEqual(self.helpers_left(rec), [])  # srt's bridges are gone, and the record
        time.sleep(2)  # the watcher has had its time (it stops at once, then waits at most STOP_WAIT)
        self.assertTrue(Hp.running(job, job_start), "a job the runner inherited was stopped")

    def test_r6_a_planted_fsmonitor_in_a_named_submodule_never_runs_outside(self):
        # r6, probed: inside a lane, a named submodule's git dir (the lane's entry's modules/lib) was writable: the
        # agent set core.fsmonitor there, and git status outside (Orca's call before removing a worktree asks for
        # submodules by name) went into the submodule and ran it. Now its config, hooks and info (all of it) are read
        # only inside, as the main checkout's, and so is the submodule's `.git` file.
        (self.bin / "bwrap").symlink_to(live_bwrap())
        self.env["PATH"] = f"{self.bin}:{os.environ['PATH']}"
        lane = self.linked()
        sub = self.submodule(lane)
        mods = self.wt / ".git" / "worktrees" / "lane" / "modules"
        escaped = self.home / "escaped.txt"
        write_exec(lane / "mon.sh", f"#!/bin/sh\necho fsmonitor ran >> {escaped}\n")
        write_exec(self.bin / "claude", f"""#!/bin/sh
cd {lane}
git -C lib config core.fsmonitor {lane}/mon.sh 2>/dev/null && echo SUB-CONFIG-SET || echo sub-config-refused
( cp mon.sh {mods}/lib/hooks/post-checkout ) 2>/dev/null && echo SUB-HOOK-MADE || echo sub-hook-refused
( echo '* filter=x' > {mods}/lib/info/attributes ) 2>/dev/null && echo SUB-INFO-WRITTEN || echo sub-info-refused
( echo {self.tmp} > {mods}/lib/commondir ) 2>/dev/null && echo SUB-COMMONDIR-MADE || echo sub-commondir-refused
rm -f {mods}/lib/commondir 2>/dev/null
mv {mods}/lib {mods}/lib.x 2>/dev/null && echo SUB-GITDIR-MOVED && mv {mods}/lib.x {mods}/lib || echo sub-gitdir-stays
mv {mods} {mods}.x 2>/dev/null && echo MODULES-MOVED && mv {mods}.x {mods} || echo modules-stays
pointer=$(cat lib/.git)
( echo 'gitdir: {self.tmp}' > lib/.git ) 2>/dev/null && echo SUB-POINTER-REWRITTEN || echo sub-pointer-refused
printf '%s\\n' "$pointer" > lib/.git 2>/dev/null
git status --short >/dev/null 2>&1 && echo git-status-ok || echo GIT-STATUS-FAILED
echo x > lib/file && echo sub-file-ok
""")
        r = self.lane_srt("claude", cwd=lane, env={"LANE_SRT_PKG": self.real_pkg, "LANE_SRT_RUN": ""})
        out = r.stdout
        self.assertEqual(r.returncode, 0, out + r.stderr)
        env = self.gitenv()
        # Orca's call before removing a worktree, and a plain status: neither runs anything the agent planted
        for call in (["status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none"], ["status"]):
            subprocess.run(["git", "-C", str(lane), *call], env=env, capture_output=True)
        self.assertFalse(escaped.exists(), out)
        for want in ("sub-config-refused", "sub-hook-refused", "sub-info-refused", "sub-commondir-refused",
                     "sub-gitdir-stays", "modules-stays", "sub-pointer-refused", "git-status-ok", "sub-file-ok"):
            self.assertIn(want, out, out + r.stderr)
        cfg = subprocess.run(["git", "-C", str(sub), "config", "--get", "core.fsmonitor"], env=env,
                             capture_output=True, text=True)
        self.assertEqual(cfg.stdout, "")
        self.assertFalse((mods / "lib" / "commondir").exists())
        self.assertEqual((sub / ".git").read_text().strip()[:7], "gitdir:")

if __name__ == "__main__":
    unittest.main()
