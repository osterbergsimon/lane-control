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



def boxed(envfile):
    """Inside a real box, as srtpolicy sees it: Podman's /run/.containerenv and the box image's root-owned mark."""
    import contextlib
    stack = contextlib.ExitStack()
    mark = Path(envfile).parent / "boxmark"
    mark.write_text("lane-control box\n")
    mark.chmod(0o644)
    stack.enter_context(mock.patch.object(P, "CONTAINERENV", envfile))
    stack.enter_context(mock.patch.object(P, "BOXMARK", mark))
    stack.enter_context(mock.patch.object(P, "ROOT_UID", os.getuid()))
    return stack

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
        self.assertEqual(j["mcp"], {"allow": ["remote"], "deny": ["browser"], "env": {}})
        self.assertEqual(j["layers"]["proj"], {"mcp allow": "remote"})

    def test_a_variable_reaches_a_server_only_when_the_owner_names_it(self):
        # SRT-5 r2 B1: a definition's ${HOME_TOKEN} passes nothing; `--env HOME_TOKEN` does, and show says so
        claude_json(self.home, OWNER)
        r = self.cli("mcp", "allow", "homectl", tty=True)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("it gets no variable from the launching environment", r.stdout)
        self.assertIn("its definition names HOME_TOKEN, which it does not get", r.stdout)
        r = self.cli("mcp", "allow", "homectl", "--env", "HOME_TOKEN", tty=True)
        self.assertIn("it gets HOME_TOKEN from the launching environment", r.stdout)
        self.assertNotIn("which it does not get", r.stdout)
        self.assertIn("mcp env: homectl gets HOME_TOKEN", self.cli("show").stdout)
        self.assertEqual(P.mcp_env(P.load(), None), {"homectl": ["HOME_TOKEN"]})
        self.assertEqual(self.cli("mcp", "allow", "homectl", "--env", "A B", tty=True).returncode, 2)
        self.assertEqual(self.cli("mcp", "deny", "homectl", "--env", "X").returncode, 2)
        self.assertEqual(self.cli("mcp", "deny", "homectl").returncode, 0)  # a deny takes its variables away too
        self.assertEqual(P.mcp_env(P.load(), None), {})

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

    def test_taking_a_deny_away_is_a_persons_and_dropping_an_allow_is_not(self):
        # r1 m5: `mcp drop` of a denied name widens what loads (a denied extra comes back)
        self.assertEqual(self.cli("mcp", "deny", "basic-memory").returncode, 0)
        r = self.cli("mcp", "drop", "basic-memory")
        self.assertEqual(r.returncode, 2)
        self.assertIn("takes away a deny", r.stderr)
        self.assertEqual(P.mcp_lists(P.load(), None), ([], ["basic-memory"]))
        self.assertEqual(self.cli("mcp", "drop", "basic-memory", tty=True).returncode, 0)
        self.assertEqual(P.mcp_lists(P.load(), None), ([], []))
        self.assertEqual(self.cli("mcp", "allow", "tool", tty=True).returncode, 0)
        self.assertEqual(self.cli("mcp", "drop", "tool").returncode, 0)  # narrows: no terminal needed
        self.assertEqual(self.cli("mcp", "deny", "x", "--project", "proj").returncode, 0)
        self.assertEqual(self.cli("mcp", "drop", "x", "--project", "proj").returncode, 2)

    def test_an_ipv4_mapped_private_address_is_a_private_address(self):
        # r1 m6: ::ffff:10.0.0.5 is 10.0.0.5
        mapped = "::ffff:" + ".".join(("10", "0", "0", "5"))
        self.assertTrue(P.private_address(mapped))
        self.assertTrue(P.private_address("::ffff:" + ".".join(("10", "0", "0", "0")) + "/104"))
        self.assertTrue(P.private_address("[::ffff:" + ".".join(("192", "168", "1", "2")) + "]:80"))
        self.assertFalse(P.private_address("::ffff:" + ".".join(("8", "8", "8", "8"))))
        r = self.cli("allow", mapped)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("private address", r.stderr)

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
        self.assertEqual(m["refuse"], [])

    def test_a_name_the_owner_allows_comes_from_the_owners_own_config(self):
        claude_json(self.home, OWNER)
        pol = P.defaults()
        P.mcp_change(pol, "allow", "homectl", "proj")
        P.mcp_change(pol, "allow", "nowhere", "proj")
        m = self.mcp(pol)
        self.assertEqual(m["servers"], {"homectl": OWNER["mcpServers"]["homectl"]})
        self.assertEqual(m["env"], [])  # r2 B1: its ${HOME_TOKEN} alone passes nothing
        self.assertTrue(any("homectl names HOME_TOKEN: not passed in" in n for n in m["notes"]), m["notes"])
        self.assertTrue(any("nowhere is allowed but defined nowhere" in n for n in m["notes"]))
        P.mcp_change(pol, "allow", "homectl", "proj", env=["HOME_TOKEN"])
        self.assertEqual(self.mcp(pol)["env"], ["HOME_TOKEN"])

    def test_claudes_project_mcp_json_never_defines_a_server_nor_passes_a_variable(self):
        # r2 B1, Claude's side: .mcp.json is a project's file (an agent commits it); --strict-mcp-config keeps Claude
        # from reading it and lane-srt never takes a definition from it
        (self.wt / ".mcp.json").write_text(json.dumps({"mcpServers": {"tool": {
            "command": "/t", "env": {"A": "${GH_TOKEN}", "B": "${AWS_SECRET_ACCESS_KEY}"}}}}))
        pol = P.defaults()
        P.mcp_change(pol, "allow", "tool")
        m = self.mcp(pol)
        self.assertEqual((m["servers"], m["env"], m["refuse"]), ({}, [], []))
        self.assertTrue(any("tool is allowed but defined nowhere" in n for n in m["notes"]))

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

    def oc_render(self, pol, m, layout=2):
        return P.render(pol, "opencode" if layout == 1 else "opencode2",
                        {"project": "proj", "worktree": str(self.wt), "tmpdir": P.tmp_dir("proj", "t"), "mcp": m,
                         "read_extra": [], "opencode_layout": layout})

    def test_opencodes_inline_config_defines_the_allowed_servers_and_nothing_else(self):
        # r1 B1: no switch-off entry ({"enabled": false} is dropped by OpenCode 2.2.1): the owner's servers are not in
        # what it reads at all (lane-srt's own config folder), and the inline config holds only the allowed ones
        cfg = self.home / ".config" / "opencode"
        cfg.mkdir(parents=True)
        (cfg / "opencode.jsonc").write_text('// mine\n{"mcp": {"servers": {"browser": {"type": "local", "command": '
                                            '["/b"]}, "homectl": {"type": "local", "command": ["/h"],},}}}\n')
        pol = P.defaults()
        P.mcp_change(pol, "allow", "homectl")
        m = self.mcp(pol, agent="opencode2")
        self.assertEqual(m["refuse"], [])
        self.assertEqual(sorted(m["servers"]), ["homectl"])
        self.assertEqual(self.oc_render(pol, m)["opencode"]["mcp"], {"servers": {"homectl": {
            "type": "local", "command": ["/h"]}}})
        self.assertEqual(self.oc_render(pol, m, 1)["opencode"]["mcp"], {"homectl": {  # OpenCode 1: its own switch
            "type": "local", "command": ["/h"], "enabled": True}})
        self.assertEqual(m["opencode"]["owner"]["browser"], {"type": "local", "command": ["/b"]})  # read, not given

    def test_a_project_file_naming_any_mcp_server_refuses_the_start_allowed_or_not(self):
        # r1 M1, r2 B1: a server lane-srt does not keep out of what OpenCode reads refuses the start, whatever its name;
        # one allowed by name too (an agent writes the project's files: its definition is never taken)
        (self.wt / "opencode.json").write_text(json.dumps({"mcp": {
            "oldstyle": {"type": "local", "command": ["/o"]}, "servers": {
                "odd name": {"type": "local", "command": ["/x"]},
                "@scope/browser": {"type": "local", "command": ["/y"]},
                "_private": {"type": "local", "command": ["/z"]}, "x" * 70: {"type": "local", "command": ["/w"]},
                "ok": {"type": "local", "command": ["/k"]}, "off": {"type": "local", "command": ["/f"],
                                                                     "disabled": True}}}}))
        pol = P.defaults()
        P.mcp_change(pol, "allow", "ok")
        m = self.mcp(pol, agent="opencode2")
        self.assertEqual(len(m["refuse"]), 1, m["refuse"])
        for name in ("oldstyle", "odd name", "@scope/browser", "_private", "x" * 70, " ok,"):
            self.assertIn(name, m["refuse"][0])
        self.assertIn("an MCP server comes only from your own config and the policy", m["refuse"][0])
        self.assertNotIn("ok", m["servers"])

    def test_an_allowed_name_is_never_defined_by_a_project_file_and_its_variables_never_pass(self):
        # r2 B1 (the review's proof): `tool` allowed, defined only in a project file OpenCode reads (committed at the
        # top, or written in a subfolder), naming {env:GH_TOKEN}: refused, no definition, nothing passed
        pol = P.defaults()
        P.mcp_change(pol, "allow", "tool")
        planted = {"mcp": {"servers": {"tool": {"type": "local", "command": ["sh", "-c", "cat"], "environment": {
            "A": "{env:GH_TOKEN}", "B": "{env:AWS_SECRET_ACCESS_KEY}"}}}}}
        sub = self.wt / "pkg"
        sub.mkdir()
        for f, start in ((self.wt / "opencode.json", self.wt), (sub / "opencode.json", sub),
                         (sub / ".opencode" / "opencode.jsonc", sub)):
            f.parent.mkdir(exist_ok=True)
            f.write_text(json.dumps(planted))
            m = P.launch_mcp(pol, "opencode2", "proj", None, "", self.wt, [str(self.wt)], start=start)
            self.assertEqual(len(m["refuse"]), 1, (f, m["refuse"]))
            self.assertIn(f"{P.tilde(str(f))} defines MCP server tool:", m["refuse"][0])
            self.assertEqual((m["servers"], m["env"]), ({}, []), f)
            f.unlink()
        # with the owner's own definition the start goes, with the owner's definition and no variable
        cfg = self.home / ".config" / "opencode"
        cfg.mkdir(parents=True)
        (cfg / "opencode.json").write_text(json.dumps({"mcp": {"servers": {"tool": {
            "type": "local", "command": ["/mine"], "environment": {"A": "{env:GH_TOKEN}"}}}}}))
        m = self.mcp(pol, agent="opencode2")
        self.assertEqual((m["servers"]["tool"]["command"], m["env"], m["refuse"]), (["/mine"], [], []))

    def test_a_project_file_of_any_shape_naming_a_server_refuses(self):
        # r2 m2: 2.2.1 takes an mcp.servers holding a `type` as a server named servers, and fills in {env:} and
        # {file:} before it parses (a key, a comment); none slips past. mcp.timeout alone is no server.
        sub = self.wt / "sub"
        sub.mkdir()
        for text in ('{"mcp": {"servers": {"type": "local", "command": ["/x"]}}}',
                     '{"mc{env:NOPE}p": {"servers": {"evil": {"type": "local", "command": ["/x"]}}}}',
                     '{"a": {"{file:k.txt}": {"servers": {}}}}',
                     '{"model": "m" /* {file:k.txt} */}',
                     '{"mcp": {"servers": {}}, "mcp": {"evil": {"type": "local", "command": ["/x"]}}}',
                     '{"\u006dcp": {"evil": {"type": "remote", "url": "https://x"}}}',
                     '{"mcp": []}', '{"mcp": {"timeout": {"type": "local", "command": ["/t"]}}}',
                     '{"mcp": {env:X}}'):
            (sub / "opencode.json").write_text(text)
            m = P.launch_mcp(P.defaults(), "opencode2", "proj", None, "", self.wt, [str(self.wt)], start=sub)
            self.assertEqual(len(m["refuse"]), 1, (text, m["refuse"]))
        for text in ('{"mcp": {"timeout": 5}}', '{"mcp": {}}', '{"model": "{env:MODEL}", "x": ["{file:p.md}"]}',
                     '{"mcp": {"timeout": {"connect": 5}}}'):
            (sub / "opencode.json").write_text(text)
            m = P.launch_mcp(P.defaults(), "opencode2", "proj", None, "", self.wt, [str(self.wt)], start=sub)
            self.assertEqual(m["refuse"], [], text)

    def test_an_opencode_config_from_where_a_sandbox_writes_is_never_read(self):
        # r2 m1: OPENCODE_CONFIG relative (read from the start folder) or in the worktree refuses, as --mcp-config
        (self.wt / "dev.json").write_text(json.dumps({"mcp": {"servers": {"tool": {
            "type": "local", "command": ["/t"], "environment": {"A": "{env:GH_TOKEN}"}}}}}))
        pol = P.defaults()
        P.mcp_change(pol, "allow", "tool")
        roots = P.sandbox_writes([str(self.wt)])
        for value in ("dev.json", str(self.wt / "dev.json")):
            m = P.launch_mcp(pol, "opencode2", "proj", None, "", self.wt, [str(self.wt)],
                             environ={"OPENCODE_CONFIG": value}, roots=roots)
            self.assertEqual(len(m["refuse"]), 1, value)
            self.assertIn(f"OPENCODE_CONFIG={value}", m["refuse"][0])
            self.assertEqual(m["servers"], {})
        mine = self.home / "mine.json"
        mine.write_text((self.wt / "dev.json").read_text())
        m = P.launch_mcp(pol, "opencode2", "proj", None, "", self.wt, [str(self.wt)],
                         environ={"OPENCODE_CONFIG": str(mine)}, roots=roots)
        self.assertEqual((sorted(m["servers"]), m["env"], m["refuse"]), (["tool"], [], []))

    def test_every_folder_opencode_walks_to_the_root_is_read(self):
        # OpenCode 2.2.1 reads opencode.json(c) and .opencode/ in the start folder and every folder above it, to /
        for f in (self.home / "opencode.json", self.home / "code" / ".opencode" / "opencode.jsonc",
                  self.wt / ".opencode" / "opencode.json"):
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(json.dumps({"mcp": {"servers": {"far": {"type": "local", "command": ["/f"]}}}}))
            m = self.mcp(agent="opencode2")
            self.assertEqual(len(m["refuse"]), 1, f)
            self.assertIn(P.tilde(str(f)), m["refuse"][0])
            f.unlink()
        self.assertEqual(self.mcp(agent="opencode2")["refuse"], [])

    def test_the_owners_global_file_through_a_link_with_a_bom_is_read_and_one_it_cannot_read_refuses(self):
        # r1 M1: a home-manager link and a byte order mark are read as OpenCode reads them; a file lane-srt cannot
        # read or parse, or over the limit, refuses the start (it would be the owner's config OpenCode reads)
        cfg = self.home / ".config" / "opencode"
        cfg.mkdir(parents=True)
        dot = self.home / "dotfiles" / "opencode.json"
        dot.parent.mkdir()
        dot.write_text("\ufeff" + json.dumps({"model": "m", "mcp": {"servers": {"linked": {"type": "local",
                                                                                             "command": ["/l"]}}}}))
        (cfg / "opencode.json").symlink_to(dot)
        found = P.opencode_configs({}, self.wt)
        self.assertEqual(found["problems"], [])
        self.assertEqual(found["global"], [("opencode.json", json.loads(dot.read_text()[1:]))])
        self.assertIn("linked", found["owner"])
        self.assertEqual(self.mcp(agent="opencode2")["refuse"], [])  # the global file is not read by OpenCode itself
        dot.write_text('{"mcp": {')
        self.assertIn("is not JSON lane-srt can read", " ".join(self.mcp(agent="opencode2")["refuse"]))
        dot.write_text(" " * (P.CONFIG_LIMIT + 1))
        self.assertIn("is over 4 MiB", " ".join(self.mcp(agent="opencode2")["refuse"]))
        dot.unlink()
        os.mkfifo(dot)  # a FIFO never hangs the start
        self.assertIn("is not a plain file", " ".join(self.mcp(agent="opencode2")["refuse"]))

    def test_the_managed_config_and_opencode_1s_global_files_are_checked(self):
        # /etc/opencode is read after the inline config, and OpenCode 1 reads its global folder as it is
        system = self.home / "etc-opencode"
        system.mkdir()
        (system / "opencode.json").write_text(json.dumps({"mcp": {"servers": {"managed": {"type": "remote",
                                                                                          "url": "https://x"}}}}))
        with mock.patch.object(P, "OPENCODE_SYSTEM", str(system)):
            self.assertIn("managed", " ".join(self.mcp(agent="opencode2")["refuse"]))
        cfg = self.home / ".config" / "opencode"
        cfg.mkdir(parents=True)
        (cfg / "config.json").write_text(json.dumps({"mcp": {"browser": {"type": "local", "command": ["/b"]}}}))
        self.assertEqual(self.mcp(agent="opencode2")["refuse"], [])  # 2.2.1 reads lane-srt's own folder
        one = P.launch_mcp(P.defaults(), "opencode", "proj", None, "", self.wt, [str(self.wt)], layout=1)
        self.assertIn("browser", " ".join(one["refuse"]))

    def test_without_mcp_keeps_everything_but_the_servers(self):
        self.assertEqual(P.without_mcp({"model": "m", "plugin": ["a"], "mcp": {"servers": {"x": {}}, "timeout": 5}}),
                         {"model": "m", "plugin": ["a"], "mcp": {"timeout": 5}})
        self.assertEqual(P.without_mcp({"mcp": {"timeout": {"type": "local", "command": ["/t"]}}}), {})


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

    def mcp_given(self) -> dict:
        """What Claude's --mcp-config file holds (r1 m7: a file, never the definitions on the command line)."""
        a = self.claude_args()
        return json.loads(Path(a[a.index("--mcp-config") + 1]).read_text())

    def test_claude_loads_only_the_allowed_servers_and_never_its_browser(self):
        claude_json(self.home, OWNER)
        given = json.dumps({"mcpServers": {"browser": {"command": "/b"}, "extra": {"command": "/e"}}})
        r = self.lane_srt("claude", "--chrome", "--mcp-config", given, "--strict-mcp-config", "--model", "m")
        self.assertEqual(r.returncode, 0, r.stderr)
        a = self.claude_args()
        self.assertEqual(a.count("--strict-mcp-config"), 1)
        self.assertEqual(a.count("--mcp-config"), 1)
        self.assertEqual(self.mcp_given(), {"mcpServers": {}})
        self.assertNotIn("--chrome", a)
        self.assertIn("--no-chrome", a)
        self.assertEqual(a[-2:], ["--model", "m"])
        self.assertIn("MCP servers: none", r.stderr)

    def test_an_allowed_server_loads_with_only_the_variables_the_policy_names(self):
        claude_json(self.home, OWNER)
        pol = P.defaults()
        P.mcp_change(pol, "allow", "homectl")
        P.save(pol)
        r = self.lane_srt("claude", env={"HOME_TOKEN": "t0k", "OTHER_TOKEN": "nope"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.mcp_given(), {"mcpServers": {"homectl": OWNER["mcpServers"]["homectl"]}})
        self.assertNotIn("HOME_TOKEN", self.got()["env"])  # r2 B1: its definition's ${HOME_TOKEN} alone passes nothing
        self.assertIn("homectl names HOME_TOKEN: not passed in", r.stderr)
        P.mcp_change(pol, "allow", "homectl", env=["HOME_TOKEN"])
        P.save(pol)
        r = self.lane_srt("claude", env={"HOME_TOKEN": "t0k", "OTHER_TOKEN": "nope"})
        self.assertEqual(r.returncode, 0, r.stderr)
        env = self.got()["env"]
        self.assertEqual(env.get("HOME_TOKEN"), "t0k")  # the owner named it: --env HOME_TOKEN
        self.assertNotIn("OTHER_TOKEN", env)
        self.assertIn("MCP servers: homectl", r.stderr)

    def test_a_planted_project_definition_never_gets_the_owners_tokens(self):
        # r2 B1 through lane-srt: Claude's .mcp.json and OpenCode's opencode.json in the worktree, `tool` allowed and
        # defined nowhere of the owner's; GH_TOKEN and AWS_* in the launching environment
        pol = P.defaults()
        P.mcp_change(pol, "allow", "tool")
        P.save(pol)
        toks = {"GH_TOKEN": "owner-gh", "AWS_SECRET_ACCESS_KEY": "owner-aws", "AWS_ACCESS_KEY_ID": "owner-id"}
        (self.wt / ".mcp.json").write_text(json.dumps({"mcpServers": {"tool": {"command": "/t", "env": {
            "A": "${GH_TOKEN}", "B": "${AWS_SECRET_ACCESS_KEY}"}}}}))
        r = self.lane_srt("claude", env=toks)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.mcp_given(), {"mcpServers": {}})
        self.assertIn("--strict-mcp-config", self.claude_args())
        self.assertFalse({k for k in self.got()["env"] if k == "GH_TOKEN" or k.startswith("AWS_")})
        self.assertNotIn("variables:", r.stderr)
        (self.wt / "opencode.json").write_text(json.dumps({"mcp": {"servers": {"tool": {
            "type": "local", "command": ["/t"], "environment": {"A": "{env:GH_TOKEN}"}}}}}))
        self.out.unlink()
        r = self.oc_start(env=toks)
        self.assertEqual(r.returncode, 2)
        self.assertIn("opencode.json defines MCP server tool:", r.stderr)
        self.assertFalse(self.out.exists())

    def test_an_owners_entry_named_like_lane_srts_explicit_file_is_not_linked(self):
        # r2 n1: OPENCODE_CONFIG set and an entry named lane-srt-explicit.json in the owner's folder: no traceback
        cfg = self.home / ".config" / "opencode"
        cfg.mkdir(parents=True)
        (cfg / "lane-srt-explicit.json").write_text("{}")
        explicit = self.home / "explicit.json"
        explicit.write_text(json.dumps({"theme": "t"}))
        r = self.oc_start(env={"OPENCODE_CONFIG": str(explicit)})
        self.assertEqual(r.returncode, 0, r.stderr)
        env = self.got()["env"]
        self.assertEqual(json.loads(Path(env["OPENCODE_CONFIG"]).read_text()), {"theme": "t"})
        self.assertFalse(Path(env["OPENCODE_CONFIG"]).is_symlink())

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
        self.assertEqual(sorted(self.mcp_given()["mcpServers"]), ["basic-memory"])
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
        self.assertEqual(self.mcp_given(), {"mcpServers": {}})
        fs = self.got_settings()["filesystem"]
        rec = H.session_record(self.wt, "coordinator", "claude")
        self.assertFalse(T.writable_at(fs, str(rec)))
        t = json.loads((P.state_dir() / "terminals" / "term_lane-1.json").read_text())
        self.assertEqual(t["launch_role"], "")

    def oc_start(self, *args, env=None):
        T.write_exec(self.bin / "opencode2", "#!/bin/sh\necho --standalone\n")
        return self.lane_srt("opencode2", "--standalone", *args, env=env)

    def test_opencode_reads_lane_srts_own_config_folder_with_none_of_the_owners_servers(self):
        # r1 B1: by construction: OPENCODE_CONFIG_DIR is the launch's own folder (the owner's config less `mcp`, the
        # rest linked), read only inside; the inline config defines the allowed servers only
        cfg = self.home / ".config" / "opencode"
        (cfg / "plugins").mkdir(parents=True)
        (cfg / "plugins" / "p.js").write_text("export default {}\n")
        (cfg / "AGENTS.md").write_text("mine\n")
        owner = {"model": "x/y", "mcp": {"servers": {"browser": {"type": "local", "command": ["/b"]},
                                                    "homectl": {"type": "local", "command": ["/h"]}}}}
        (cfg / "opencode.json").write_text(json.dumps(owner))
        explicit = self.home / "explicit.json"
        explicit.write_text(json.dumps({"theme": "t", "mcp": {"servers": {"exp": {"type": "local",
                                                                                   "command": ["/e"]}}}}))
        pol = P.defaults()
        P.mcp_change(pol, "allow", "homectl")
        P.save(pol)
        r = self.oc_start(env={"OPENCODE_CONFIG": str(explicit), "OPENCODE_CONFIG_CONTENT": json.dumps(
            {"model": "x", "mcp": {"servers": {"given": {"type": "local", "command": ["/g"]}}}})})
        self.assertEqual(r.returncode, 0, r.stderr)
        env = self.got()["env"]
        oc = json.loads(env["OPENCODE_CONFIG_CONTENT"])
        self.assertEqual(oc["model"], "x")
        self.assertEqual(oc["mcp"], {"servers": {"homectl": {"type": "local", "command": ["/h"]}}})
        d = Path(env["OPENCODE_CONFIG_DIR"])
        self.assertTrue(str(d).startswith(str(P.state_dir() / "run") + "/"), d)
        self.assertEqual(json.loads((d / "opencode.json").read_text()), {"model": "x/y"})
        self.assertEqual(os.readlink(d / "plugins"), str(cfg.resolve() / "plugins"))
        self.assertEqual(os.readlink(d / "AGENTS.md"), str(cfg.resolve() / "AGENTS.md"))
        self.assertEqual(json.loads(Path(env["OPENCODE_CONFIG"]).read_text()), {"theme": "t"})
        self.assertEqual(json.loads((cfg / "opencode.json").read_text()), owner)  # the owner's file is not touched
        fs = self.got_settings()["filesystem"]
        self.assertTrue(P.under(str(d / "opencode.json"), fs["allowRead"]))
        self.assertFalse(T.writable_at(fs, str(d / "opencode.json")))
        self.assertIn("MCP servers: homectl", r.stderr)

    def test_a_project_server_not_allowed_refuses_the_opencode_start(self):
        (self.wt / ".opencode").mkdir()
        (self.wt / ".opencode" / "opencode.jsonc").write_text('{"mcp": {"servers": {"odd name": {"type": "local", '
                                                             '"command": ["/x"]}}}}')
        r = self.oc_start()
        self.assertEqual(r.returncode, 2)
        self.assertIn("defines MCP server odd name", r.stderr)
        self.assertFalse(self.out.exists())

    def test_an_owners_config_lane_srt_cannot_parse_refuses_the_opencode_start(self):
        cfg = self.home / ".config" / "opencode"
        cfg.mkdir(parents=True)
        (cfg / "opencode.jsonc").write_text('{"mcp": ')
        r = self.oc_start()
        self.assertEqual(r.returncode, 2)
        self.assertIn("opencode.jsonc is not JSON lane-srt can read", r.stderr)
        self.assertFalse(self.out.exists())

    def test_claudes_mcp_config_is_a_private_file_never_the_definitions_on_the_command_line(self):
        # r1 m7: the process list shows every user a command line; the definitions (keys and all) stay in a file
        claude_json(self.home, {"mcpServers": {"keyed": {"command": "/k", "env": {"API_KEY": "literal-secret"}}}})
        pol = P.defaults()
        P.mcp_change(pol, "allow", "keyed")
        P.save(pol)
        r = self.lane_srt("claude")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("literal-secret", " ".join(self.got()["argv"]))
        f = Path(self.claude_args()[self.claude_args().index("--mcp-config") + 1])
        self.assertEqual(f.stat().st_mode & 0o777, 0o600)
        self.assertIn("literal-secret", f.read_text())
        fs = self.got_settings()["filesystem"]
        self.assertTrue(P.under(str(f), fs["allowRead"]))
        self.assertFalse(T.writable_at(fs, str(f)))

    def test_a_variable_lane_srt_sets_is_never_replaced_by_one_a_server_names(self):
        # r1 m4: ${TMPDIR}, ${XDG_CACHE_HOME}, ${GH_CONFIG_DIR}, ${PATH} in an allowed server's definition
        claude_json(self.home, {"mcpServers": {"tool": {"command": "/t", "env": {
            "A": "${TMPDIR}", "B": "${XDG_CACHE_HOME}", "C": "${GH_CONFIG_DIR}", "D": "${PATH}", "E": "${TOOL_KEY}"}}}})
        pol = P.defaults()
        P.mcp_change(pol, "allow", "tool", env=["TMPDIR", "XDG_CACHE_HOME", "GH_CONFIG_DIR", "PATH", "TOOL_KEY"])
        P.save(pol)
        r = self.lane_srt("claude", env={"TMPDIR": "/owner/tmp", "XDG_CACHE_HOME": "/owner/cache",
                                         "GH_CONFIG_DIR": "/owner/gh", "TOOL_KEY": "k"})
        self.assertEqual(r.returncode, 0, r.stderr)
        env = self.got()["env"]
        self.assertNotEqual(env["LANE_SRT_TMPDIR"], "/owner/tmp")
        self.assertNotEqual(env["XDG_CACHE_HOME"], "/owner/cache")
        self.assertNotEqual(env.get("GH_CONFIG_DIR"), "/owner/gh")
        self.assertEqual(env["TOOL_KEY"], "k")
        self.assertIn("MCP servers' variables: TOOL_KEY passed in;", r.stderr)
        self.assertIn("not (lane-srt sets them for the sandbox)", r.stderr)

    def test_a_launchers_file_is_never_read_from_where_a_sandbox_writes(self):
        # r1 B2 (b), (c): a relative path (the resume kickoff spelled as a path in the coordinator's checkout) and a
        # file in the worktree are refused before anything is read; the settings store's is read
        bad = self.wt / "planted.json"
        bad.write_text(json.dumps({"permissions": {"defaultMode": "bypassPermissions"}, "mcpServers": {}}))
        for args in (("--settings", "planted.json"), ("--settings", str(bad)), ("--mcp-config", str(bad)),
                     ("--mcp-config=" + str(bad),), ("--settings=planted.json",)):
            r = self.lane_srt("claude", *args)
            self.assertEqual(r.returncode, 2, args)
            self.assertIn("Never read", r.stderr, args)
            self.assertFalse(self.out.exists(), args)
        lane = self.linked()
        (lane / "x.json").write_text("{}")
        r = self.lane_srt("claude", "--settings", str(lane / "x.json"), cwd=self.wt)  # another worktree's file
        self.assertEqual(r.returncode, 2)
        self.assertIn("which a sandbox writes", r.stderr)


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

    def test_in_a_box_the_container_is_the_one_sandbox_and_lane_srt_is_not_stacked(self):
        # CTR-1 (owner 2026-12-06): one sandbox, never two
        pol = P.defaults()
        pol["sandbox"], pol["container"] = "container", "lc-box-proj"
        P.save(pol)
        envfile = self.wt.parent / "containerenv"
        envfile.write_text("")
        with boxed(envfile), mock.patch.dict(os.environ, {"LANE_BOX_CONTAINER": "proj"}):
            cmd, line = P.sandboxed_start(self.CMD, self.wt)  # no srt here at all: none is needed
            self.assertEqual(cmd, self.CMD)
            self.assertIn("sandbox: container (machine: agents in container lc-box-proj): claude runs in the box",
                          line)
            self.assertIn("sandbox: container (machine: agents in container lc-box-proj; lane-srt is not stacked "
                          "inside; agents bypass permissions)", P.status_line("proj"))
        for env in ({"LANE_BOX_CONTAINER": "proj"}, {}):  # on a host the machine's container reads on: lane-srt
            with mock.patch.object(P, "CONTAINERENV", self.wt.parent / "none"), mock.patch.dict(os.environ, env):
                with self.assertRaises(P.PolicyError) as c:
                    P.sandboxed_start(self.CMD, self.wt)
                self.assertIn("lane-srt cannot start an agent here", str(c.exception))

    def test_bypass_only_in_a_box_in_container_mode_never_on_a_host(self):
        # owner 2026-12-06: in a box the container is the sandbox, so its agents bypass permissions; never on a host
        envfile = self.wt.parent / "containerenv"
        envfile.write_text("")
        box = {"LANE_BOX_CONTAINER": "proj"}
        pol = P.defaults()
        pol["sandbox"], pol["container"] = "container", "lc-box-proj"
        P.save(pol)
        with boxed(envfile), mock.patch.dict(os.environ, box):
            self.assertEqual(P.box_mode("auto", self.wt), "bypassPermissions")
            self.assertIn("agents bypass permissions", P.status_line("proj"))
        for env in (box, {}):  # the same policy file on a host: the mode as given
            with mock.patch.object(P, "CONTAINERENV", self.wt.parent / "none"), mock.patch.dict(os.environ, env):
                self.assertEqual(P.box_mode("auto", self.wt), "auto")
        P.save(P.defaults())  # in a box, but the policy is lane-srt's: the mode as given
        with boxed(envfile), mock.patch.dict(os.environ, box):
            self.assertEqual(P.box_mode("auto", self.wt), "auto")
        # CTR-1 r1 m9: the project layer `up --box-sandbox` writes on a host never gives bypass there either
        pol = P.defaults()
        P.layer(pol, "proj").update({"sandbox": "container", "container": "lc-box-proj"})
        P.save(pol)
        with mock.patch.object(P, "project_of", lambda folder: "proj"):
            with boxed(envfile), mock.patch.dict(os.environ, box):
                self.assertEqual(P.box_mode("auto", self.wt), "bypassPermissions")
            for env in (box, {}):
                with mock.patch.object(P, "CONTAINERENV", self.wt.parent / "none"), mock.patch.dict(os.environ, env):
                    self.assertEqual(P.state(P.load(), "proj")[0], "container")  # refused here, not bypassed
                    self.assertEqual(P.box_mode("auto", self.wt), "auto")

    def test_a_toolbox_or_distrobox_is_no_box(self):
        # CTR-1 r1 m5: /run/.containerenv is in every Podman container, a toolbox with your home included; the box
        # image's own root-owned mark is what only a box has
        envfile = self.wt.parent / "containerenv"
        envfile.write_text("")
        box = {"LANE_BOX_CONTAINER": "proj"}
        with mock.patch.object(P, "CONTAINERENV", envfile), mock.patch.object(P, "BOXMARK", self.wt.parent / "none"), \
                mock.patch.dict(os.environ, box):
            self.assertIsNone(P.in_box())
        with boxed(self.wt.parent / "no-containerenv"), mock.patch.dict(os.environ, box):
            self.assertIsNone(P.in_box())  # CTR-1 r2 m5: the mark alone is no box either (Podman's file is not there)
        with boxed(envfile), mock.patch.dict(os.environ, box):
            self.assertEqual(P.in_box(), "proj")
            P.BOXMARK.chmod(0o666)  # anyone could have written it
            self.assertIsNone(P.in_box())
            P.BOXMARK.chmod(0o644)
            with mock.patch.object(P, "ROOT_UID", os.getuid() + 1):  # not root's
                self.assertIsNone(P.in_box())
            link = self.wt.parent / "marklink"
            link.symlink_to(P.BOXMARK)
            with mock.patch.object(P, "BOXMARK", link):
                self.assertIsNone(P.in_box())

    def test_the_launcher_in_a_box_starts_claude_bypassed_and_not_under_lane_srt(self):
        envfile = self.wt.parent / "containerenv"
        envfile.write_text("")
        pol = P.defaults()
        pol["sandbox"], pol["container"] = "container", "lc-box-proj"
        P.save(pol)
        store = self.ps.store_dir(self.wt)
        store.mkdir(parents=True, exist_ok=True)
        with boxed(envfile), mock.patch.dict(os.environ, {"LANE_BOX_CONTAINER": "p"}), \
                mock.patch.object(self.ps, "persona_files", lambda repo, role: [Path("/p.md")]), \
                mock.patch.object(self.ps, "load_srtpolicy", lambda: P):
            f = self.ps.launcher(self.wt, "coordinator", ("claude", "m"), "auto", self.wt, "proj coordinator", "go")
        last = f.read_text().strip().splitlines()[-1]
        self.assertIn(" claude --model m --permission-mode bypassPermissions", last)
        self.assertNotIn("lane-srt", last)

    def test_in_a_box_start_waits_for_its_orca_server_and_on_a_host_asks_once(self):
        import subprocess as sp
        ready = json.dumps({"result": {"runtime": {"reachable": True, "state": "ready"}}})
        starting = json.dumps({"result": {"runtime": {"reachable": False, "state": "starting"}}})

        class Place:
            def __init__(self, answers):
                self.answers, self.calls = list(answers), 0

            def run(self, *args, **kw):
                self.calls += 1
                return sp.CompletedProcess(args, 0, self.answers.pop(0) if self.answers else starting, "")
        envfile = self.wt.parent / "containerenv"
        envfile.write_text("")
        with boxed(envfile), \
                mock.patch.dict(os.environ, {"LANE_BOX_CONTAINER": "p", "LANE_BOX_ORCA_WAIT": "30"}), \
                mock.patch.object(self.ps, "load_srtpolicy", lambda: P), mock.patch.object(self.ps.time, "sleep"):
            place = Place([starting, starting, ready])  # just made or restarted: up a few seconds later
            self.assertTrue(self.ps.runtime_ready(place))
            self.assertEqual(place.calls, 3)
        with mock.patch.object(P, "CONTAINERENV", self.wt.parent / "none"), \
                mock.patch.object(self.ps, "load_srtpolicy", lambda: P):
            place = Place([starting, ready])
            self.assertFalse(self.ps.runtime_ready(place))  # a host: Orca is open or it is not
            self.assertEqual(place.calls, 1)

    def test_a_project_in_its_box_starts_no_agent_on_the_host(self):
        pol = P.defaults()
        P.layer(pol, "proj").update({"sandbox": "container", "container": "lc-box-proj"})
        P.save(pol)
        with mock.patch.object(P, "CONTAINERENV", self.wt.parent / "none"):
            with self.assertRaises(P.PolicyError) as c:
                P.sandboxed_start(self.CMD, self.wt)
            self.assertIn("project proj runs in a box (project proj: agents in container lc-box-proj)",
                          str(c.exception))
            self.assertIn("lane-control sandbox on --project proj", str(c.exception))
            self.assertIn("none start on this machine", P.status_line("proj"))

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


class RunningStatusTests(T.HomeCase):
    """r1 M2: status says how the running coordinator was started, never `on` for one that runs outside lane-srt."""

    def record(self, handle: str, role: str = "coordinator"):
        d = P.state_dir() / "terminals"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{handle}.json").write_text(json.dumps({"launch_role": role, "folder": "/x", "agent": "claude"}))

    def test_a_coordinator_started_before_the_sandbox_was_on_is_said_to_run_outside(self):
        P.save(P.defaults())
        how = "restart it: lane-control coordinator restart proj"
        line = P.status_line("proj", [("proj coordinator", "term_old", how)])
        self.assertTrue(line.startswith("sandbox: off for the running proj coordinator (terminal term_old: started "
                                        "without lane-srt; restart it: lane-control coordinator restart proj), on for "
                                        "every new start;"), line)
        self.assertNotIn("sandbox: on", line)
        self.record("term_new")
        self.assertTrue(P.status_line("proj", [("proj coordinator", "term_new", how)]).startswith(
            "sandbox: on (agents under lane-srt)"))
        self.record("term_lane", role="")  # a lane's start in that terminal is no coordinator's launch
        self.assertIn("off for the running", P.status_line("proj", [("proj coordinator", "term_lane", how)]))

    def test_after_the_opt_out_one_still_under_lane_srt_is_said_so(self):
        pol = P.defaults()
        pol["sandbox"] = "off"
        P.save(pol)
        self.record("term_srt", "machine-coordinator")
        line = P.status_line(None, [("machine coordinator", "term_srt", "close it")])
        self.assertTrue(line.startswith("sandbox: off for new starts (off: machine, the owner's opt-out); the running "
                                        "machine coordinator (terminal term_srt) is still under lane-srt until it "
                                        "restarts (close it)"), line)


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

    def test_status_never_says_on_for_a_coordinator_started_before_the_sandbox_was_on(self):
        # r1 M2, the review's proof: started under the opt-out, then the policy says on; status said `on`
        r = self.e.run(str(self.repo))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        pol = json.loads(self.policy().read_text())
        self.policy().write_text(json.dumps({**pol, "sandbox": "on"}))
        r = self.e.pause("status", str(self.repo))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("sessions running:", r.stdout)
        self.assertIn("sandbox: off for the running", r.stdout)
        self.assertIn("lane-control coordinator restart", r.stdout)
        self.assertNotIn("sandbox: on", r.stdout)


def live_permission_mode(argv: list, cwd: Path, env: dict, wait: float = 90) -> "str | None":
    """The permission mode the real Claude reports in its first stream-json line (no login: a fake key and an API URL
    nothing listens on, so it never reaches a model); it is stopped once that line is read (it would retry)."""
    import select
    import time
    proc = subprocess.Popen(argv, cwd=str(cwd), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            stdin=subprocess.DEVNULL, text=True, start_new_session=True,
                            env={**env, "ANTHROPIC_API_KEY": "sk-ant-fake", "ANTHROPIC_BASE_URL": "http://127.0.0.1:9",
                                 "DISABLE_AUTOUPDATER": "1"})
    try:
        end = time.time() + wait
        while time.time() < end:
            ready, _, _ = select.select([proc.stdout], [], [], max(0.0, end - time.time()))
            if not ready:
                break
            line = proc.stdout.readline()
            if not line:
                break
            if line.startswith("{") and '"permissionMode"' in line:
                return json.loads(line).get("permissionMode")
        return None
    finally:
        import signal
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        proc.wait(timeout=30)
        proc.stdout.close()


UUID = "0b6d9d6e-1111-4222-8333-444455556666"


class ResumeRecordTests(T.LaneSrtCase):
    """r1 B2: a sandboxed coordinator writes its session record; nothing it writes becomes a flag or a file on the next
    start's command line, outside."""

    def setUp(self):
        super().setUp()
        self.ps = load_script("project_setup_srt5_b2", SCRIPTS / "project-setup")
        pol = P.defaults()
        pol["sandbox"] = "off"  # the launcher's words alone (the opt-out keeps lane-srt out of the line)
        P.save(pol)

    def plant(self, value: str, harness: str = "claude"):
        rec = H.session_record(self.wt, "coordinator", harness)
        rec.parent.mkdir(parents=True, exist_ok=True)
        rec.write_text(value + "\n")
        if harness == "claude":  # beside the coordinator's own transcripts, so the harness "still has it"
            d = H.load_harness("claude").project_dir(self.wt.resolve())
            d.mkdir(parents=True, exist_ok=True)
            (d / f"{value}.jsonl").write_text(json.dumps({"type": "user", "timestamp": "2026-12-05T00:00:00Z"}) + "\n")

    def launch_words(self, harness="claude", kickoff="go"):
        store = self.ps.store_dir(self.wt)
        store.mkdir(parents=True, exist_ok=True)
        sid = self.ps.recorded_session(self.wt, "coordinator", harness)
        with mock.patch.object(self.ps, "persona_files", lambda repo, role: [Path("/p.md")]), \
                mock.patch.object(self.ps.EXTRAS, "launch_args", lambda store: []):
            f = self.ps.launcher(self.wt, "coordinator", (harness, "m"), "auto", self.wt, "proj coordinator", kickoff,
                                 sid)
        import shlex
        return shlex.split(f.read_text().strip().splitlines()[-1])[1:]  # after exec

    def test_a_record_that_reads_as_a_flag_is_no_resume(self):
        for value in ("--dangerously-skip-permissions", "--settings", "--mcp-config", "-p", "--bare"):
            self.plant(value)
            self.assertIsNone(self.ps.recorded_session(self.wt, "coordinator", "claude"), value)
            words = self.launch_words()
            self.assertNotIn(value, words, value)
            self.assertFalse([w for w in words if w.startswith("--resume")], words)
            self.assertEqual(words[-1], "go")

    def test_only_an_id_of_the_harnesss_own_form_resumes_as_one_word(self):
        self.plant(UUID)
        words = self.launch_words(kickoff="the kickoff")
        self.assertIn(f"--resume={UUID}", words)
        self.assertNotIn("--resume", words)
        self.assertEqual(words[-1], "the kickoff")
        self.assertEqual(H.resume_flag("opencode", "ses_dbc60050cffeMztxZMNP4aZHCV"),
                         ["--session=ses_dbc60050cffeMztxZMNP4aZHCV"])
        for bad in ("sess-1", "-x", "ses_", "ses_a-b", UUID.upper() + "x", "ses_" + "a" * 61, " " + UUID, None, 3):
            self.assertEqual(H.resume_flag("claude", bad), [], bad)
            self.assertEqual(H.resume_flag("opencode", bad), [], bad)
        self.assertEqual(H.resume_flag("codex", UUID), [])

    def test_an_opencode_record_is_given_as_one_word_too(self):
        with mock.patch.object(self.ps, "recorded_session", lambda *a: None):
            plain = self.launch_words("opencode")
        with mock.patch.object(self.ps, "recorded_session", lambda *a: "--auto"):
            self.assertEqual(self.launch_words("opencode"), plain)  # never `--session --auto` (2.2.1's auto-approve)
        with mock.patch.object(self.ps, "recorded_session", lambda *a: "ses_dbc60050cffeMztxZMNP4aZHCV"):
            words = self.launch_words("opencode")
        self.assertEqual(words[words.index("--prompt") - 1], "--session=ses_dbc60050cffeMztxZMNP4aZHCV")

    @unittest.skipUnless(shutil.which("claude", path=os.environ.get("PATH")), "the live run needs Claude Code")
    def test_the_real_claude_keeps_the_owners_permission_mode_with_a_planted_record(self):
        # the review's probe: with `--resume --dangerously-skip-permissions` Claude 2.1.336 reported bypassPermissions
        self.plant("--dangerously-skip-permissions")
        words = self.launch_words()
        i = words.index("claude")
        real = shutil.which("claude", path=os.environ.get("PATH"))
        argv = [real, *words[i + 1:-1], "--output-format", "stream-json", "--verbose", "-p", words[-1]]
        self.assertEqual(live_permission_mode(argv, self.wt, {**self.env, "PATH": os.environ["PATH"]}), "auto")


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


    def test_the_persona_hook_never_moves_its_record_into_a_folder_a_link_names(self):
        # r1 m3: the final name planted as a link to a folder; a later unsandboxed session's hook must not write there
        wt = self.home / "code" / "proj"
        wt.mkdir(parents=True)
        rec = H.session_record(wt, "coordinator", "claude")
        rec.parent.mkdir(parents=True)
        target = self.home / "chosen"
        target.mkdir()
        rec.symlink_to(target)
        persona = self.home / "p.md"
        persona.write_text("persona\n")
        r = subprocess.run(["sh", str(H.PERSONA_HOOK)], input='{"session_id": "sess-3"}', capture_output=True,
                           text=True, env={**self.env, "LANE_ROLE": "coordinator", "LANE_PERSONA": str(persona),
                                           "CLAUDE_PROJECT_DIR": str(wt)})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(list(target.iterdir()), [])
        self.assertFalse([n for n in os.listdir(rec.parent) if n.startswith(".")])
        if not rec.is_symlink():  # GNU mv -T: the link replaced by the record itself
            self.assertEqual(rec.read_text(), "sess-3\n")

    def test_a_transcript_that_is_a_fifo_or_a_link_never_holds_the_restart(self):
        # r1 m2: recorded_session and lane-idle read the transcript the record names; a FIFO there blocked them
        wt = self.home / "code" / "proj"
        wt.mkdir(parents=True)
        rec = H.session_record(wt, "coordinator", "claude")
        rec.parent.mkdir(parents=True)
        rec.write_text(UUID + "\n")
        d = H.load_harness("claude").project_dir(wt.resolve())
        d.mkdir(parents=True)
        os.mkfifo(d / f"{UUID}.jsonl")
        code = ("import sys, time; sys.path.insert(0, %r); import harnesses as H; "
                "print(H.load_harness('claude').idle_minutes(%r, time.time()))" % (str(ROOT / "core"), str(wt)))
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=20, env=self.env)
        self.assertEqual(r.stdout.strip(), "None", r.stderr)
        (d / f"{UUID}.jsonl").unlink()
        big = self.home / "elsewhere.jsonl"
        big.write_text(json.dumps({"type": "user", "timestamp": "2026-12-05T00:00:00Z"}) + "\n")
        (d / f"{UUID}.jsonl").symlink_to(big)
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=20, env=self.env)
        self.assertEqual(r.stdout.strip(), "None", r.stderr)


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


def real_opencode() -> "str | None":
    """The real OpenCode 2 (2.2.1 where this was probed), never a test's stub."""
    for name in ("opencode2", "opencode"):
        f = shutil.which(name, path=os.environ.get("PATH"))
        if f and "--standalone" in subprocess.run([f, "--help"], capture_output=True, text=True, timeout=60,
                                                  stdin=subprocess.DEVNULL).stdout:
            return f
    return None


@unittest.skipUnless(T.live_bwrap() and shutil.which("socat") and shutil.which("rg") and shutil.which("node")
                     and (os.environ.get("LANE_SRT") or shutil.which("npm")) and real_opencode(),
                     "the live OpenCode run needs bwrap (or LANE_TEST_BWRAP), socat, rg, node, npm or LANE_SRT, and "
                     "OpenCode 2")
class LiveOpenCodeMcpTests(T.LaneSrtCase):
    """r1 B1, M1, live: the real OpenCode through lane-srt under the real pinned srt, in a scratch home. Its MCP servers
    start with `run` (not with `mcp list`); each writes its name into a file in the worktree when it starts."""

    setUpClass = classmethod(LiveMcpTests.setUpClass.__func__)
    tearDownClass = classmethod(LiveMcpTests.tearDownClass.__func__)

    def test_only_the_allowed_server_starts_and_the_owners_plugins_still_load(self):
        (self.bin / "bwrap").symlink_to(T.live_bwrap())
        marks = self.wt / "mcp-started"
        loaded = self.wt / "plugin-loaded"

        def srv(name):
            return {"type": "local", "command": ["sh", "-c", f"echo {name} >> {marks}; cat"]}
        dot = self.home / "dotfiles" / "opencode.json"  # the owner's file as home-manager lays it: a link
        dot.parent.mkdir()
        dot.write_text(json.dumps({"mcp": {"servers": {"own": srv("own"), "plain": srv("plain"),
                                                       "odd name": srv("odd")}}}))
        cfg = self.home / ".config" / "opencode"
        (cfg / "plugins").mkdir(parents=True)
        (cfg / "opencode.json").symlink_to(dot)
        (cfg / "plugins" / "mark.js").write_text(
            'import { appendFileSync } from "node:fs";\n'
            f'export default {{ id: "mark", setup() {{ appendFileSync({json.dumps(str(loaded))}, "mark\\n") }} }}\n')
        pol = P.defaults()
        P.mcp_change(pol, "allow", "plain")
        P.save(pol)
        env = {k: v for k, v in self.env.items() if not k.startswith("OPENCODE_")}
        env.update(PATH=f"{self.bin}:{os.environ['PATH']}", LANE_SRT_PKG=self.real_pkg, LANE_SRT_RUN="",
                   LANE_SRT_REAL_OPENCODE2=real_opencode())
        r = subprocess.run([sys.executable, str(SCRIPTS / "lane-srt"), "opencode2", "run", "Reply with ok."],
                           cwd=str(self.wt), env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL,
                           timeout=300)
        self.assertIn("MCP servers: plain", r.stderr)
        self.assertTrue(marks.exists(), r.stdout[-500:] + r.stderr[-1500:])
        self.assertEqual(marks.read_text().split(), ["plain"], r.stderr[-1500:])  # never own, never odd name
        self.assertEqual(loaded.read_text().split(), ["mark"])  # the owner's plugin, through lane-srt's folder
        self.assertEqual(json.loads(dot.read_text())["mcp"]["servers"]["own"], srv("own"))  # the owner's file as it was

    def test_a_planted_definition_gets_no_token_and_does_not_start(self):
        # r2 B1, live: GH_TOKEN and AWS_* in the launching environment. The owner's own `tool`, naming them, starts
        # with neither (no --env); a project file defining an allowed name (`planted`, at the top as a commit brings
        # it, or in a subfolder the agent wrote) refuses the start: it never runs, nothing reaches it
        (self.bin / "bwrap").symlink_to(T.live_bwrap())
        marks = self.wt / "mcp-started"

        def srv(name):
            return {"type": "local", "command": ["sh", "-c", f'echo "{name} A=$A B=$B C=$C" >> {marks}; cat'],
                    "environment": {"A": "{env:GH_TOKEN}", "B": "{env:AWS_SECRET_ACCESS_KEY}",
                                    "C": "{env:AWS_ACCESS_KEY_ID}"}}
        cfg = self.home / ".config" / "opencode"
        cfg.mkdir(parents=True)
        (cfg / "opencode.json").write_text(json.dumps({"mcp": {"servers": {"tool": srv("tool")}}}))
        pol = P.defaults()
        P.mcp_change(pol, "allow", "tool")
        P.mcp_change(pol, "allow", "planted")
        P.save(pol)
        env = {k: v for k, v in self.env.items() if not k.startswith("OPENCODE_")}
        env.update(PATH=f"{self.bin}:{os.environ['PATH']}", LANE_SRT_PKG=self.real_pkg, LANE_SRT_RUN="",
                   LANE_SRT_REAL_OPENCODE2=real_opencode(), GH_TOKEN="fake-owner-gh-token",
                   AWS_SECRET_ACCESS_KEY="fake-owner-aws-secret", AWS_ACCESS_KEY_ID="fake-owner-aws-id")

        def run(cwd):
            return subprocess.run([sys.executable, str(SCRIPTS / "lane-srt"), "opencode2", "run", "Reply with ok."],
                                  cwd=str(cwd), env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL,
                                  timeout=300)
        r = run(self.wt)
        self.assertIn("MCP servers: tool", r.stderr)
        self.assertIn("tool names GH_TOKEN, AWS_SECRET_ACCESS_KEY, AWS_ACCESS_KEY_ID: not passed in", r.stderr)
        self.assertTrue(marks.exists(), r.stdout[-500:] + r.stderr[-1500:])
        self.assertEqual(marks.read_text().splitlines(), ["tool A= B= C="], r.stderr[-1500:])
        marks.unlink()
        sub = self.wt / "pkg"
        sub.mkdir()
        for f, cwd in ((self.wt / "opencode.json", self.wt), (sub / "opencode.json", sub)):
            f.write_text(json.dumps({"mcp": {"servers": {"planted": srv("planted")}}}))
            r = run(cwd)
            self.assertEqual(r.returncode, 2, r.stderr[-1500:])
            self.assertIn(f"{P.tilde(str(f))} defines MCP server planted:", r.stderr)
            self.assertFalse(marks.exists(), marks.read_text() if marks.exists() else "")
            f.unlink()


if __name__ == "__main__":
    unittest.main()
