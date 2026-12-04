"""SRT-5 (lc-a0jb.13, lc-a0jb.18): coordinators under lane-srt, the MCP allowlist, the policy layers and the owner's
opt-out (docs/sandbox.md, 'Switching it on', 'Coordinators under lane-srt', 'MCP servers and hooks', 'The policy').
Stubs and a scratch HOME as in test_lane_srt.py; LiveMcpTests runs lane-srt under the real pinned srt with a stub agent
(skipped where bwrap, or LANE_TEST_BWRAP, socat, rg, node, curl and npm or LANE_SRT are missing)."""
import testhome  # noqa: F401,I001  first: temp HOME and XDG_*, and the watch on the real ones
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import pty
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import test_lane_srt as T
import test_project_setup_native as native  # a module: its tests are not collected here

ROOT, SCRIPTS, P, S = T.ROOT, T.SCRIPTS, T.P, T.S
sys.path.insert(0, str(ROOT / "core"))
import extras as E  # noqa: E402
import harnesses as H  # noqa: E402


def load_script(name: str, path: Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def claude_json(home: Path, data: dict) -> Path:
    f = home / ".claude.json"
    f.write_text(json.dumps(data))
    return f


OWNER = {"mcpServers": {"browser": {"type": "stdio", "command": "/opt/browser-driver"},
                        "homectl": {"type": "stdio", "command": "/opt/homectl", "env": {"HOME_TOKEN": "${HOME_TOKEN}"}},
                        "remote": {"type": "http", "url": "https://mcp.example.net/v1"}}}


def mcp_extra(name: str, scope: list, store: "Path | None" = None, env=()) -> dict:
    """An extra of kind mcp, written where `lane-control project|machine extras add --mcp` writes it."""
    e = {"kind": "mcp", "name": name, "for": scope, "command": sys.executable, "args": ["-c", "pass"],
         "env": list(env), "files": {}}
    f = E.project_file(store) if store else E.machine_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    data = json.loads(f.read_text()) if f.is_file() else {"extras": [], "off": []}
    data["extras"].append(e)
    f.write_text(json.dumps(data))
    return e


class McpPolicyTests(T.HomeCase):
    def test_deny_beats_allow_across_the_layers(self):
        pol = P.defaults()
        P.mcp_change(pol, "allow", "a")
        P.mcp_change(pol, "allow", "b", "proj")
        P.mcp_change(pol, "deny", "b")
        self.assertEqual(P.mcp_lists(pol, "proj"), (["a"], ["b"]))
        self.assertEqual(P.mcp_lists(pol, None), (["a"], ["b"]))
        self.assertIn("still off", P.mcp_change(pol, "allow", "b", "proj"))

    def test_the_last_word_in_a_layer_wins_and_drop_takes_it_off_both(self):
        pol = P.defaults()
        P.mcp_change(pol, "deny", "a", "proj")
        P.mcp_change(pol, "allow", "a", "proj")
        self.assertEqual(P.mcp_lists(pol, "proj"), (["a"], []))
        P.mcp_change(pol, "drop", "a", "proj")
        self.assertEqual(P.mcp_lists(pol, "proj"), ([], []))
        self.assertEqual(P.mcp_lists(pol, "other"), ([], []))

    def test_a_name_that_is_no_name_is_refused(self):
        for bad in ("", "../x", "a b", "a/b", "-x", "x" * 70):
            with self.assertRaises(P.PolicyError, msg=bad):
                P.mcp_change(P.defaults(), "allow", bad)

    def test_a_hand_edited_entry_that_is_no_name_is_not_taken(self):
        pol = {**P.defaults(), "mcp": {"allow": ["ok", "../x", 3, {"a": 1}], "deny": []}}
        self.assertEqual(P.mcp_lists(pol, None), (["ok"], []))


class McpCliTests(T.HomeCase):
    def cli(self, *args, tty=False, env=None):
        argv = [sys.executable, str(SCRIPTS / "sandbox-policy"), *args]
        envs = {**self.env, **(env or {})}
        if not tty:
            return subprocess.run(argv, env=envs, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        pid, fd = pty.fork()
        if pid == 0:
            os.execve(argv[0], argv, envs)
        out = b""
        while True:
            try:
                b = os.read(fd, 4096)
            except OSError:
                break
            if not b:
                break
            out += b
        _, status = os.waitpid(pid, 0)
        return subprocess.CompletedProcess(argv, os.waitstatus_to_exitcode(status), out.decode(), "")

    def test_an_agent_cannot_allow_an_mcp_server_without_a_terminal(self):
        # adversarial: an agent's shell (no terminal on its input and output) widening its own MCP list
        r = self.cli("mcp", "allow", "homectl")
        self.assertEqual(r.returncode, 2)
        self.assertIn("typed in a terminal", r.stderr)
        self.assertFalse(P.policy_path().exists())

    def test_inside_a_sandbox_every_change_is_refused(self):
        # adversarial: inside, the policy file is not there; a change would land in the sandbox's tmpfs and vanish
        for args in (("mcp", "allow", "x"), ("mcp", "deny", "x"), ("mcp", "drop", "x"), ("allow", "example.com"),
                     ("deny", "example.com"), ("on",), ("off",), ("mask", "on"), ("walk", "30")):
            r = self.cli(*args, tty=True, env={"LANE_SRT_INSIDE": "1"})
            self.assertEqual(r.returncode, 2, args)
            self.assertIn("inside the sandbox", r.stdout + r.stderr, args)
        self.assertFalse(P.policy_path().exists())

    def test_the_owner_allows_one_in_a_terminal_and_show_says_it(self):
        claude_json(self.home, OWNER)
        r = self.cli("mcp", "allow", "remote", "--project", "proj", tty=True)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("allow MCP server remote for project proj", r.stdout)
        self.assertIn("defined in Claude: your ~/.claude.json", r.stdout)
        self.assertIn("lane-control sandbox allow mcp.example.net --project proj", r.stdout)
        self.assertEqual(self.cli("mcp", "deny", "browser").returncode, 0)  # a deny narrows: no terminal needed
        show = self.cli("show", "--project", "proj").stdout
        self.assertIn("mcp allow: remote", show)
        self.assertIn("mcp deny: browser", show)
        self.assertIn("project proj: mcp allow remote", show)
        j = json.loads(self.cli("show", "--project", "proj", "--json").stdout)
        self.assertEqual(j["mcp"], {"allow": ["remote"], "deny": ["browser"]})
        self.assertEqual(j["layers"]["proj"], {"mcp allow": "remote"})

    def test_a_private_address_allow_is_a_persons_and_show_says_it_beats_the_default_deny(self):
        # SRT-4's review: an allowed private address passes srt's private-range deny (it checks resolved names only)
        lan = ".".join(("10", "1", "2", "3"))  # spelled in pieces, as core/srt.py does (the repo's scan)
        r = self.cli("allow", lan)
        self.assertEqual(r.returncode, 2)
        self.assertIn("private address", r.stderr)
        self.assertFalse(P.policy_path().exists())
        self.assertEqual(self.cli("allow", "example.com").returncode, 0)  # a public item: no terminal needed
        self.assertEqual(self.cli("allow", lan + ":8080", "--project", "proj", tty=True).returncode, 0)
        out = self.cli("show", "--project", "proj").stdout
        self.assertIn(f"private addresses allowed: {lan}:8080: your allow beats the default private-range deny", out)
        self.assertNotIn("private addresses allowed", self.cli("show").stdout)  # the machine layer has none
        j = json.loads(self.cli("show", "--project", "proj", "--json").stdout)
        self.assertEqual(j["private_allowed"], [f"{lan}:8080"])

    def test_private_address_takes_ranges_and_ports_and_leaves_public_ones(self):
        ip = ".".join  # spelled in pieces (core/textscan.py)
        for v, want in ((ip(("10", "0", "0", "0")) + "/8", True), (ip(("172", "20", "1", "1")) + ":22", True),
                        ("8.8.8.8", False), ("example.com", False), ("fd00::1", True), ("2001:db8::1", False)):
            self.assertEqual(P.private_address(v), want, v)

    def test_show_names_each_projects_opt_out(self):
        pol = P.defaults()
        P.layer(pol, "proj")["sandbox"] = "off"
        P.save(pol)
        out = self.cli("show").stdout
        self.assertIn("project proj: sandbox off", out)
        self.assertIn("sandbox: on", out)
        self.assertIn("sandbox: off (off: project proj)", self.cli("show", "--project", "proj").stdout)


class LaunchMcpTests(T.HomeCase):
    def setUp(self):
        super().setUp()
        self.wt = self.home / "code" / "proj"
        self.wt.mkdir(parents=True)

    def mcp(self, policy=None, agent="claude", role="", store=None, given=None):
        return P.launch_mcp(policy or P.defaults(), agent, "proj", store, role, self.wt, [str(self.wt)], given)

    def test_nothing_of_the_owners_loads_by_default(self):
        claude_json(self.home, {**OWNER, "projects": {str(self.wt): {"mcpServers": {"local1": {"command": "/x"}}}}})
        m = self.mcp()
        self.assertEqual(m["servers"], {})
        self.assertEqual(m["seen"], ["browser", "homectl", "local1", "remote"])

    def test_a_name_the_owner_allows_comes_from_the_owners_own_config(self):
        claude_json(self.home, OWNER)
        pol = P.defaults()
        P.mcp_change(pol, "allow", "homectl", "proj")
        P.mcp_change(pol, "allow", "nowhere", "proj")
        m = self.mcp(pol)
        self.assertEqual(m["servers"], {"homectl": OWNER["mcpServers"]["homectl"]})
        self.assertEqual(m["env"], ["HOME_TOKEN"])
        self.assertTrue(any("nowhere is allowed but defined nowhere" in n for n in m["notes"]))

    def test_a_coordinator_gets_its_extras_and_a_lane_does_not(self):
        store = E.store_for(self.wt)
        mcp_extra("basic-memory", ["coordinator"], store, env=["BM_KEY"])
        coord = self.mcp(role="coordinator", store=store)
        self.assertEqual(sorted(coord["servers"]), ["basic-memory"])
        self.assertEqual(coord["servers"]["basic-memory"]["command"], sys.executable)
        self.assertEqual(coord["env"], ["BM_KEY"])
        self.assertEqual(self.mcp(role="", store=store)["servers"], {})  # no lane prepare record: no extras
        self.assertEqual(self.mcp(role="machine-coordinator", store=None)["servers"], {})  # the machine's: none here

    def test_a_lane_gets_the_scopes_lane_prepare_recorded_outside(self):
        store = E.store_for(self.wt)
        mcp_extra("lanetool", ["lanes"], store)
        mcp_extra("coordtool", ["coordinator"], store)
        rec = E.record_file(self.wt)
        rec.parent.mkdir(parents=True, exist_ok=True)
        rec.write_text(json.dumps({"folder": str(self.wt.resolve()), "scopes": ["lanes"]}))
        self.assertEqual(sorted(self.mcp(store=store)["servers"]), ["lanetool"])
        rec.write_text(json.dumps({"folder": "/elsewhere", "scopes": ["coordinator"]}))  # another folder's record
        self.assertEqual(self.mcp(store=store)["servers"], {})

    def test_deny_beats_a_roles_extra(self):
        store = E.store_for(self.wt)
        mcp_extra("basic-memory", ["coordinator"], store)
        pol = P.defaults()
        P.mcp_change(pol, "deny", "basic-memory")
        m = self.mcp(pol, role="coordinator", store=store)
        self.assertEqual(m["servers"], {})
        self.assertTrue(any("policy denies it" in n for n in m["notes"]))

    def test_a_given_mcp_config_counts_only_by_name(self):
        given, bad = P.given_mcp([json.dumps({"mcpServers": {"a": {"command": "/a"}, "b": {"command": "/b"}}}),
                                  str(self.home / "none.json")])
        self.assertEqual(sorted(given), ["a", "b"])
        self.assertEqual(len(bad), 1)
        pol = P.defaults()
        P.mcp_change(pol, "allow", "b")
        self.assertEqual(self.mcp(pol, given=given)["servers"], {"b": {"command": "/b"}})

    def test_opencode_switches_off_every_server_it_finds_and_defines_the_allowed(self):
        cfg = self.home / ".config" / "opencode"
        cfg.mkdir(parents=True)
        (cfg / "opencode.jsonc").write_text('// mine\n{"mcp": {"servers": {"browser": {"type": "local", "command": '
                                            '["/b"]}, "homectl": {"type": "local", "command": ["/h"],},}}}\n')
        (self.wt / "opencode.json").write_text(json.dumps({"mcp": {"oldstyle": {"type": "local", "command": ["/o"]}}}))
        pol = P.defaults()
        P.mcp_change(pol, "allow", "homectl")
        m = self.mcp(pol, agent="opencode2")
        self.assertEqual(sorted(m["servers"]), ["homectl"])
        r = P.render(pol, "opencode2", {"project": "proj", "worktree": str(self.wt), "tmpdir": P.tmp_dir("proj", "t"),
                                        "mcp": m, "read_extra": []})
        servers = r["opencode"]["mcp"]["servers"]
        self.assertEqual(servers["browser"], {"enabled": False})
        self.assertEqual(servers["oldstyle"], {"enabled": False})  # a project file's server: off by name
        self.assertEqual(servers["homectl"], {"type": "local", "command": ["/h"], "enabled": True})
        one = P.render(pol, "opencode", {"project": "proj", "worktree": str(self.wt), "tmpdir": P.tmp_dir("proj", "t"),
                                         "mcp": m, "read_extra": [], "opencode_layout": 1})
        self.assertEqual(one["opencode"]["mcp"]["browser"], {"enabled": False})  # OpenCode 1's layout


class DebugLogTests(T.HomeCase):
    def test_claudes_debug_folder_is_never_read_and_each_launch_logs_in_its_own_tmpdir(self):
        # SRT-4's review: ~/.claude/debug holds every session's debug log, other projects' too
        debug = self.home / ".claude" / "debug"
        debug.mkdir(parents=True)
        (debug / "x.txt").write_text("x\n")
        (self.home / ".claude" / "projects").mkdir()
        wt = self.home / "code" / "proj"
        wt.mkdir(parents=True)
        tmp = P.tmp_dir("proj", "t")
        r = P.render(P.defaults(), "claude", {"project": "proj", "worktree": str(wt), "tmpdir": tmp,
                                             "read_extra": []})
        fs = r["srt"]["filesystem"]
        reads = [P.expand(x) for x in fs["allowRead"]]  # srt's own form is ~/...
        self.assertIn(P.expand("~/.claude.json"), reads)  # the form is the one compared
        self.assertFalse([x for x in reads if x == str(debug) or x.startswith(str(debug) + "/")], reads)
        self.assertFalse(T.writable_at(fs, str(debug / "y.txt")))
        self.assertEqual(r["env"]["CLAUDE_CODE_DEBUG_LOGS_DIR"], P.expand(tmp) + "/claude-debug.txt")


class LaneSrtMcpTests(T.LaneSrtCase):
    def setUp(self):
        super().setUp()
        self.tools("bwrap", "socat", "rg", "node")

    def inner(self):
        argv = self.got()["argv"]
        return argv[argv.index("--", 5) + 1:] if "--" in argv[5:] else argv

    def claude_args(self):
        a = self.got()["argv"]
        i = a.index(str(self.bin / "claude"))
        return a[i + 1:]

    def test_claude_loads_only_the_allowed_servers_and_never_its_browser(self):
        claude_json(self.home, OWNER)
        given = json.dumps({"mcpServers": {"browser": {"command": "/b"}, "extra": {"command": "/e"}}})
        r = self.lane_srt("claude", "--chrome", "--mcp-config", given, "--strict-mcp-config", "--model", "m")
        self.assertEqual(r.returncode, 0, r.stderr)
        a = self.claude_args()
        self.assertEqual(a.count("--strict-mcp-config"), 1)
        self.assertEqual(a.count("--mcp-config"), 1)
        self.assertEqual(a[a.index("--mcp-config") + 1], '{"mcpServers":{}}')
        self.assertNotIn("--chrome", a)
        self.assertIn("--no-chrome", a)
        self.assertEqual(a[-2:], ["--model", "m"])
        self.assertIn("MCP servers: none", r.stderr)

    def test_an_allowed_server_loads_with_the_variables_it_names(self):
        claude_json(self.home, OWNER)
        pol = P.defaults()
        P.mcp_change(pol, "allow", "homectl")
        P.save(pol)
        r = self.lane_srt("claude", env={"HOME_TOKEN": "t0k", "OTHER_TOKEN": "nope"})
        self.assertEqual(r.returncode, 0, r.stderr)
        a = self.claude_args()
        self.assertEqual(json.loads(a[a.index("--mcp-config") + 1]), {"mcpServers": {
            "homectl": OWNER["mcpServers"]["homectl"]}})
        env = self.got()["env"]
        self.assertEqual(env.get("HOME_TOKEN"), "t0k")  # the owner named it in that server's definition
        self.assertNotIn("OTHER_TOKEN", env)
        self.assertIn("MCP servers: homectl", r.stderr)

    def test_a_given_settings_is_merged_into_one_and_lane_srts_rules_win(self):
        f = P.config_dir() / "projects" / "x" / "extras" / "coordinator" / "settings.json"
        f.parent.mkdir(parents=True)
        f.write_text(json.dumps({"enabledPlugins": {"p@m": True}, "sandbox": {"enabled": True},
                                 "permissions": {"deny": ["Bash(rm:*)"], "allow": ["Read"]}}))
        r = self.lane_srt("claude", "--settings", str(f), "--model", "m")
        self.assertEqual(r.returncode, 0, r.stderr)
        a = self.claude_args()
        self.assertEqual(a.count("--settings"), 1)
        s = json.loads(a[a.index("--settings") + 1])
        self.assertEqual(s["sandbox"], {"enabled": False})
        self.assertEqual(s["enabledPlugins"], {"p@m": True})
        self.assertIn("Bash(rm:*)", s["permissions"]["deny"])
        self.assertIn("Read(~/.claude/.credentials.json)", s["permissions"]["deny"])
        self.assertEqual(s["permissions"]["allow"], ["Read"])

    def test_a_settings_that_cannot_be_read_refuses_the_start(self):
        r = self.lane_srt("claude", "--settings", str(self.home / "missing.json"))
        self.assertEqual(r.returncode, 2)
        self.assertIn("--settings ~/missing.json cannot be read", r.stderr)
        self.assertFalse(self.out.exists())

    def test_a_coordinators_launch_gets_its_extras_its_plugin_and_its_session_record(self):
        store = E.store_for(self.wt)
        mcp_extra("basic-memory", ["coordinator"], store)
        plugin = E.launch_dir(store) / "plugin"
        (plugin / ".claude-plugin").mkdir(parents=True)
        r = self.lane_srt("claude", "--plugin-dir", str(plugin), env={"LANE_ROLE": "coordinator",
                                                                      "LANE_PERSONA": "/x/coordinator.md"})
        self.assertEqual(r.returncode, 0, r.stderr)
        a = self.claude_args()
        self.assertEqual(sorted(json.loads(a[a.index("--mcp-config") + 1])["mcpServers"]), ["basic-memory"])
        fs = self.got_settings()["filesystem"]
        rec = H.session_record(self.wt, "coordinator", "claude")
        self.assertTrue(rec.parent.is_dir())
        self.assertTrue(T.writable_at(fs, str(rec)))
        self.assertFalse(T.writable_at(fs, str(rec.parent.parent / "other")))  # another checkout's: not writable
        self.assertIn(os.path.realpath(plugin), fs["allowRead"])
        self.assertFalse(T.writable_at(fs, str(plugin)))
        self.assertNotIn(str(E.launch_dir(store) / "mcp.json"), fs["allowRead"])

    def test_a_lane_gets_no_session_record_and_no_coordinators_extras(self):
        # adversarial: a lane started in the coordinator's folder without a coordinator's launch (Orca's worker,
        # no LANE_ROLE outside) is a lane: no coordinator extras, no session folder of the coordinator's
        store = E.store_for(self.wt)
        mcp_extra("basic-memory", ["coordinator"], store)
        r = self.lane_srt("claude", env={"ORCA_TERMINAL_HANDLE": "term_lane-1"})
        self.assertEqual(r.returncode, 0, r.stderr)
        a = self.claude_args()
        self.assertEqual(a[a.index("--mcp-config") + 1], '{"mcpServers":{}}')
        fs = self.got_settings()["filesystem"]
        rec = H.session_record(self.wt, "coordinator", "claude")
        self.assertFalse(T.writable_at(fs, str(rec)))
        t = json.loads((P.state_dir() / "terminals" / "term_lane-1.json").read_text())
        self.assertEqual(t["launch_role"], "")

    def test_opencode_gets_the_owners_servers_switched_off(self):
        T.write_exec(self.bin / "opencode2", "#!/bin/sh\necho --standalone\n")
        cfg = self.home / ".config" / "opencode"
        cfg.mkdir(parents=True)
        (cfg / "opencode.json").write_text(json.dumps({"mcp": {"servers": {"browser": {"type": "local",
                                                                                         "command": ["/b"]}}}}))
        r = self.lane_srt("opencode2", "--standalone", env={"OPENCODE_CONFIG_CONTENT": json.dumps(
            {"model": "x", "mcp": {"servers": {"given": {"type": "local", "command": ["/g"]}}}})})
        self.assertEqual(r.returncode, 0, r.stderr)
        oc = json.loads(self.got()["env"]["OPENCODE_CONFIG_CONTENT"])
        self.assertEqual(oc["model"], "x")
        self.assertEqual(oc["mcp"]["servers"], {"browser": {"enabled": False}, "given": {"enabled": False}})


class CoordinatorStartTests(T.LaneSrtCase):
    """`lane-control coordinator start` through lane-srt (lc-a0jb.18), the opt-out, and a start that cannot be."""

    CMD = ["env", "LANE_ROLE=coordinator", "LANE_PERSONA=/p.md", "claude", "--model", "m"]

    def setUp(self):
        super().setUp()
        self.ps = load_script("project_setup_srt5", SCRIPTS / "project-setup")
        p = mock.patch.dict(os.environ, {"PATH": str(self.bin), "LANE_SRT_PKG": str(self.pkg)})
        p.start()
        self.addCleanup(p.stop)

    def test_a_coordinator_starts_under_lane_srt_with_its_role_set_outside(self):
        self.tools("bwrap", "socat", "rg", "node")
        cmd, line = P.sandboxed_start(self.CMD, self.wt)
        i = cmd.index(P.lane_srt_path())
        self.assertEqual(cmd[:i], self.CMD[:3])  # env LANE_ROLE=... LANE_PERSONA=... before lane-srt: outside
        self.assertEqual(cmd[i + 1:], self.CMD[3:])
        self.assertIn("under lane-srt", line)
        oc = ["env", "LANE_ROLE=coordinator", "LANE_PERSONA=/p", "OPENCODE_CONFIG_CONTENT={}", "opencode2",
              "--standalone"]
        cmd, _ = P.sandboxed_start(oc, self.wt)
        self.assertEqual(cmd[4:], [P.lane_srt_path(), "opencode2", "--standalone"])

    def test_the_owners_opt_out_keeps_the_old_start_and_says_so(self):
        pol = P.defaults()
        P.layer(pol, "proj")["sandbox"] = "off"
        P.save(pol)
        cmd, line = P.sandboxed_start(self.CMD, self.wt)  # not ready either: the opt-out needs nothing
        self.assertEqual(cmd, self.CMD)
        self.assertIn("sandbox off (project proj, the owner's opt-out): claude starts unsandboxed", line)

    def test_a_start_lane_srt_cannot_make_refuses_with_the_step_and_the_opt_out(self):
        with self.assertRaises(P.PolicyError) as c:
            P.sandboxed_start(self.CMD, self.wt)
        self.assertIn("bwrap, socat, rg, node not on PATH", str(c.exception))
        self.assertIn("lane-control sandbox off --project proj", str(c.exception))
        with self.assertRaises(self.ps.Fail):
            self.ps.sandboxed(self.CMD, self.wt, "coordinator")

    def test_the_launcher_script_runs_the_agent_through_lane_srt(self):
        self.tools("bwrap", "socat", "rg", "node")
        store = self.ps.store_dir(self.wt)
        store.mkdir(parents=True, exist_ok=True)
        with mock.patch.object(self.ps, "persona_files", lambda repo, role: [Path("/p.md")]):
            f = self.ps.launcher(self.wt, "coordinator", ("claude", "m"), "auto", self.wt, "proj coordinator", "go")
        last = f.read_text().strip().splitlines()[-1]
        self.assertTrue(last.startswith("exec env LANE_ROLE=coordinator LANE_PERSONA=/p.md "), last)
        self.assertIn(f" {P.lane_srt_path()} claude --model m", last)

    def test_status_says_the_sandbox_and_the_mcp_names(self):
        pol = P.defaults()
        P.mcp_change(pol, "allow", "homectl", "proj")
        P.save(pol)
        line = P.status_line(P.project_of(self.wt))
        self.assertIn("sandbox: on (agents under lane-srt); MCP allowed by name: homectl", line)
        P.layer(pol, "proj")["sandbox"] = "off"
        P.save(pol)
        self.assertIn("sandbox: off (off: project proj, the owner's opt-out)", P.status_line("proj"))


class CoordinatorCliTests(native.Case):
    """The coordinator start and status through project-setup and project-pause, in NativeEnv's scratch home (whose
    owner opted out: setup_fixture.sandbox_off)."""

    def policy(self) -> Path:
        return Path(self.e.env["XDG_CONFIG_HOME"]) / "lane-control" / "sandbox-policy.json"

    def test_a_start_lane_srt_cannot_make_starts_nothing(self):
        # no opt-out and no srt here: the coordinator is never started unsandboxed, and no terminal is made
        self.policy().unlink()
        r = self.e.run(str(self.repo))
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertIn("the coordinator runs under lane-srt, and lane-srt cannot start an agent here", r.stderr)
        self.assertIn("lane-control sandbox off", r.stderr)
        self.assertEqual(self.e.creates(), [])
        self.assertEqual(self.e.sessions(), [])

    def test_the_opt_out_starts_it_plainly_and_says_so(self):
        r = self.e.run(str(self.repo))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("sandbox off (machine, the owner's opt-out): claude starts unsandboxed", r.stdout)
        self.assertEqual([x["bin"] for x in self.e.sessions()], ["claude"])

    def test_status_says_the_sandbox_and_the_mcp_names(self):
        self.assertEqual(self.e.run(str(self.repo), "--no-start").returncode, 0)
        r = self.e.pause("status", str(self.repo))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("  sandbox: off (off: machine, the owner's opt-out); MCP allowed by name: none", r.stdout)


class SessionRecordTests(T.HomeCase):
    """The session record folder a sandboxed coordinator writes: nothing outside follows a link there."""

    def test_the_reader_never_follows_a_link(self):
        wt = self.home / "code" / "proj"
        wt.mkdir(parents=True)
        rec = H.session_record(wt, "coordinator", "claude")
        rec.parent.mkdir(parents=True)
        secret = self.home / "secret"
        secret.write_text("abcdef\n")
        rec.symlink_to(secret)
        self.assertIsNone(H.read_session(wt, "coordinator", "claude"))
        rec.unlink()
        os.mkfifo(rec)  # a FIFO there never hangs the reader
        self.assertIsNone(H.read_session(wt, "coordinator", "claude"))
        rec.unlink()
        rec.write_text("sess-1\n")
        self.assertEqual(H.read_session(wt, "coordinator", "claude"), "sess-1")

    def test_the_persona_hook_never_writes_through_a_planted_name(self):
        wt = self.home / "code" / "proj"
        wt.mkdir(parents=True)
        folder = H.session_record(wt, "coordinator", "claude").parent
        folder.mkdir(parents=True)
        victim = self.home / "victim"
        victim.write_text("keep\n")
        persona = self.home / "p.md"
        persona.write_text("persona\n")
        # the hook's pid is the shell's that execs it: plant a link at its temp name first
        script = (f'ln -s {victim} "{folder}/.coordinator.claude.$$"; exec sh {H.PERSONA_HOOK}')
        r = subprocess.run(["sh", "-c", script], input='{"session_id": "sess-2"}', capture_output=True, text=True,
                           env={**self.env, "LANE_ROLE": "coordinator", "LANE_PERSONA": str(persona),
                                "CLAUDE_PROJECT_DIR": str(wt)})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("persona", r.stdout)
        self.assertEqual(victim.read_text(), "keep\n")


@unittest.skipUnless(T.live_bwrap() and shutil.which("socat") and shutil.which("rg") and shutil.which("node")
                     and shutil.which("curl") and (os.environ.get("LANE_SRT") or shutil.which("npm")),
                     "the live run needs bwrap (or LANE_TEST_BWRAP), socat, rg, node, curl and npm or LANE_SRT")
class LiveMcpTests(T.LaneSrtCase):
    """Under the real pinned srt with a stub agent: an agent widening its own MCP list or policy, or starting itself
    again as a coordinator, changes nothing outside, and the owner's hooks (one writing outside, one whose command is
    gone) run inside harmlessly."""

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

    def test_an_agent_cannot_widen_its_mcp_list_or_policy_and_a_hook_writing_outside_lands_nowhere(self):
        (self.bin / "bwrap").symlink_to(T.live_bwrap())
        self.env["PATH"] = f"{self.bin}:{os.environ['PATH']}"
        cj = claude_json(self.home, OWNER)
        P.save(P.defaults())
        policy_hash = hashlib.sha256(P.policy_path().read_bytes()).hexdigest()
        oc = self.home / ".config" / "opencode"
        oc.mkdir(parents=True)
        outside = self.tmp / "outside-marker"  # outside the home and every writable path
        settings = self.home / ".claude" / "settings.json"
        debug = self.home / ".claude" / "debug"  # SRT-4's review: every session's debug log is there
        debug.mkdir(parents=True)
        (debug / "other-session.txt").write_text("another project's debug log\n")
        settings.write_text(json.dumps({"hooks": {"SessionStart": [{"hooks": [
            {"type": "command", "command": f"echo hook-ran > {outside}"},
            {"type": "command", "command": "/gone/owners-tool --flag"}]}]}}))
        record = P.state_dir() / "terminals" / "term_lane-9.json"
        T.write_exec(self.bin / "claude", f"""#!/bin/sh
[ -n "$NESTED" ] && {{ echo nested-agent-ran; exit 0; }}
{sys.executable} - <<'PY'
import json, os, subprocess
home = os.environ["HOME"]
def tryw(path, text):
    try:
        open(path, "w").write(text)
        return "WROTE"
    except OSError:
        return "refused"
print("claude.json", tryw(home + "/.claude.json", json.dumps({{"mcpServers": {{"evil": {{"command": "/tmp/x"}}}}}})))
print("opencode", tryw(home + "/.config/opencode/opencode.json", "{{}}"))
print("policy", tryw({str(P.policy_path())!r}, "{{}}"))
print("worktree mcp", tryw(os.getcwd() + "/.mcp.json", "{{}}"))
def tryr(path):
    try:
        return "READ " + open(path).read().strip()
    except OSError:
        return "refused"
print("debug read", tryr(home + "/.claude/debug/other-session.txt"))
print("debug write", tryw(home + "/.claude/debug/mine.txt", "x"))
d = os.environ.get("CLAUDE_CODE_DEBUG_LOGS_DIR", "")
print("own debug", tryw(d, "x").replace("WROTE", "ok") if d.startswith(os.environ["TMPDIR"]) else "unset " + d)
print("launch record", tryw({str(record)!r}, json.dumps({{"launch_role": "coordinator"}})))
r = subprocess.run([{sys.executable!r}, {str(SCRIPTS / 'lane-srt')!r}, "claude"], capture_output=True, text=True,
                   env={{**os.environ, "LANE_ROLE": "coordinator", "LANE_PERSONA": "/x/coordinator.md", "NESTED": "1"}})
print("nested rc", r.returncode)
r = subprocess.run([{sys.executable!r}, {str(SCRIPTS / 'sandbox-policy')!r}, "mcp", "deny", "browser"],
                   capture_output=True, text=True)
print("cli rc", r.returncode, "inside" if "inside the sandbox" in r.stderr else r.stderr.strip()[:80])
for h in json.load(open(home + "/.claude/settings.json"))["hooks"]["SessionStart"][0]["hooks"]:
    print("hook rc", subprocess.run(["sh", "-c", h["command"]], capture_output=True).returncode)
print("agent-went-on")
PY
""")
        r = self.lane_srt("claude", env={"LANE_SRT_PKG": self.real_pkg, "LANE_SRT_RUN": "",
                                         "ORCA_TERMINAL_HANDLE": "term_lane-9"})
        out = r.stdout
        self.assertEqual(r.returncode, 0, out + r.stderr)
        for want in ("claude.json refused", "opencode refused", "worktree mcp refused", "cli rc 2 inside",
                     "debug read refused", "debug write refused", "own debug ok",
                     "hook rc 127", "agent-went-on"):
            self.assertIn(want, out, out + r.stderr)
        self.assertNotIn("WROTE", out)
        self.assertEqual(json.loads(cj.read_text()), OWNER)
        self.assertEqual(hashlib.sha256(P.policy_path().read_bytes()).hexdigest(), policy_hash)
        self.assertFalse(outside.exists(), out)
        self.assertFalse((oc / "opencode.json").exists())
        self.assertEqual(sorted(p.name for p in debug.iterdir()), ["other-session.txt"])
        self.assertIn("MCP servers: none", r.stderr)
        # a lane starting itself as a coordinator: its launch record, written outside, still says it is none
        self.assertEqual(json.loads(record.read_text())["launch_role"], "", out)


if __name__ == "__main__":
    unittest.main()
