"""SRT-3 (lc-a0jb.11): whole-process srt for every agent. The policy source (core/srtpolicy.py), the launcher
(core/scripts/lane-srt), `lane-control sandbox allow|deny|blocked|off|on|show` (core/scripts/sandbox-policy), the
send-only relay (core/scripts/lane-relay) and the inside shims (core/srt-inside/). Stubs and a scratch HOME: no real
srt, bwrap or Orca is needed, except in LiveLaneSrtTests, which runs lane-srt under the real pinned srt with a stub
agent and is skipped where bwrap, socat, rg, node, npm (or LANE_SRT) or curl are missing (LANE_TEST_BWRAP names a bwrap
that is not on PATH, as on NixOS without the package)."""
import testhome  # noqa: F401,I001  first: temp HOME and XDG_*, and the watch on the real ones
import json
import re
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
import srtpolicy as P  # noqa: E402


def write_exec(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)


class HomeCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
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
        c = {"project": "proj", "worktree": wt, "common": f"{wt}/.git", "beads": str(self.home / "code" / "beads"),
             "tmpdir": "~/.cache/lane-agents/tmp/t", "hook_port": None, "outbox": None, "read_extra": []}
        c.update(kw)
        return c


class RenderTests(HomeCase):
    def test_claude_defaults(self):
        r = P.render(P.defaults(), "claude", self.ctx(hook_port="4711"))
        s, fs, net = r["srt"], r["srt"]["filesystem"], r["srt"]["network"]
        self.assertEqual(fs["denyRead"][0], "~")
        for d in ("~/.mozilla", "~/.config/chromium", "~/.local/share/keyrings", "~/.ssh", "~/.gnupg", "~/.config/gh",
                  "~/.config/orca/orca-runtime.json"):
            self.assertIn(d, fs["denyRead"])
        self.assertNotIn("~/.claude/.credentials.json", fs["denyRead"])  # Claude cannot log in without it (probed)
        for w in ("~/.claude", "~/.cache/lane-agents", str(self.home / "code/proj"),
                  str(self.home / "code/beads")):
            self.assertIn(w, fs["allowWrite"])
        for d in ("~/.claude/settings.json", "~/.claude/settings.local.json", "~/.claude/hooks", "~/.claude/commands",
                  "~/.claude/agents", "~/.claude/skills", "~/.claude/plugins", "~/.claude/CLAUDE.md",
                  f"{self.home}/code/proj/.git/hooks", f"{self.home}/code/proj/.git/config",
                  f"{self.home}/code/beads/.git/hooks", f"{self.home}/code/beads/.git/config"):  # review m3
            self.assertIn(d, fs["denyWrite"])
        # review r2 M2: the user's MCP servers and the worktree's unreviewed local settings are not the agent's to plant
        self.assertIn("~/.claude.json", fs["denyWrite"])
        self.assertNotIn("~/.claude.json", fs["allowWrite"])
        for n in (".claude/settings.local.json", "opencode.json", "opencode.jsonc", ".opencode"):
            self.assertIn({"path": f"{self.home}/code/proj/{n}", "literal": True}, fs["denyWrite"])
        for rd in ("~/.config/opencode", "~/.local/share/opencode", "~/.agents/bin", "~/.local/bin"):
            self.assertIn(rd, fs["allowRead"])
        self.assertIn("127.0.0.1:4711", net["allowedDomains"])
        self.assertIn("github.com", net["allowedDomains"])
        self.assertEqual(net["deniedResolvedAddresses"], list(S.RFC1918))
        self.assertNotIn("bwrapPath", s)
        self.assertEqual(r["claude"]["sandbox"], {"enabled": False})  # srt's only; Claude's own cannot nest (e3c)
        self.assertIn("Read(~/.claude/.credentials.json)", r["claude"]["permissions"]["deny"])
        self.assertNotIn("WebSearch", r["claude"]["permissions"]["deny"])  # nothing denied: WebSearch stays
        self.assertEqual(r["env"]["XDG_CACHE_HOME"], f"{self.home}/.cache/lane-agents")
        for k, sub in (("npm_config_cache", "npm"), ("UV_CACHE_DIR", "uv"), ("CARGO_HOME", "cargo")):
            self.assertEqual(r["env"][k], f"{self.home}/.cache/lane-agents/{sub}")
        self.assertEqual(r["env"]["DISABLE_AUTOUPDATER"], "1")

    def test_opencodes_rules_deny_its_auth_file_to_its_tools_and_follow_the_domain_denies(self):
        r = P.render(P.defaults(), "opencode2", self.ctx())
        perm = r["opencode"]["permission"]
        auth = f"{self.home}/.local/share/opencode/auth.json"
        self.assertEqual((perm["read"][auth], perm["edit"][auth]), ("deny", "deny"))
        self.assertNotIn("webfetch", perm)  # nothing denied: srt's allow list alone
        self.assertNotIn("websearch", perm)
        self.assertEqual(r["env"]["OPENCODE_DISABLE_AUTOUPDATE"], "1")
        self.assertIn(f"{self.home}/.cache/lane-agents/uv-tools", r["env"]["UV_TOOL_DIR"])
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
        self.assertIn("~/.local/share/opencode", fs["allowWrite"])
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
                 f"deny openat {self.home}/.ssh/id_x"]
        (d / "x.jsonl").write_text("".join(json.dumps({"time": f"t{i}", "line": l}) + "\n"
                                           for i, l in enumerate(lines)))
        out = self.run_("blocked", "--project", "proj").stdout.splitlines()
        self.assertIn("lane-control sandbox allow pkg.example.org --project proj", out)
        self.assertEqual(sum("pkg.example.org" in l for l in out), 1)
        self.assertIn("lane-control sandbox allow 127.0.0.1:9999 --project proj", out)
        self.assertTrue(any(l.startswith("# bad.example.net: blocked by your deny list") for l in out))
        self.assertIn("lane-control sandbox allow ~/data --write --project proj", out)
        self.assertIn("# ~/.ssh/id_x: never allowed", out)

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
        (self.wt / ".beads").symlink_to(beads)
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
        P.policy_path().parent.mkdir(parents=True)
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
        self.assertEqual(inner[6], "--settings")
        self.assertEqual(json.loads(inner[7])["sandbox"], {"enabled": False})
        self.assertEqual(inner[8:], ["--plugin-dir", str(ud / "plugin"), "--model", "m"])
        pol = json.loads(Path(settings).read_text())
        fs = pol["filesystem"]
        self.assertIn("127.0.0.1:5151", pol["network"]["allowedDomains"])  # the endpoint file's port wins
        self.assertIn(str(self.wt), fs["allowWrite"])
        self.assertIn(str(self.home / "code" / "proj-beads"), fs["allowWrite"])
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
        self.assertTrue(env["LANE_SRT_TMPDIR"].startswith(f"{self.home}/.cache/lane-agents/tmp/"))
        self.assertNotIn("TMPDIR", env)  # srt keeps its sockets in TMPDIR: the agent's is set inside
        self.assertTrue((self.tmp / "relay-ensured").exists())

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
        self.assertIn("not a plain file", self.result("l")["stderr"])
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
        for argv in (["orchestration", "check", "--terminal", "x"], ["orchestration", "send", "--subject", "S",
                                                                       "--to", "dispatch:x"]):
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


if __name__ == "__main__":
    unittest.main()
