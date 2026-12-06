"""core/scripts/box-container and core/containers (CTR-1, lc-2h6n): one rootless container per project, the owner's
command. Run against tests/stubs/podman, which starts nothing: every call is recorded, and what `up` must and must
never ask Podman for is read from that record. The edge proxy's rules (core/containers/edge.py) are tested in
process, with no network: names only, and a refused request on a local socket."""
import testhome  # noqa: F401,I001  first: temp HOME and XDG_*, and the watch on the real ones
import asyncio
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "core" / "scripts" / "box-container"
FRONT = ROOT / "core" / "scripts" / "lane-control"
STUB = ROOT / "tests" / "stubs" / "podman"
CONTAINERFILE = ROOT / "core" / "containers" / "Containerfile"
SECRET = "STUBPAIRINGSECRETdoNotLeak"

GOOD_INFO = {"host": {"security": {"rootless": True, "selinuxEnabled": False}, "serviceIsRemote": False,
                      "cgroupVersion": "v2", "cgroupManager": "systemd",
                      "cgroupControllers": ["cpu", "io", "memory", "pids"],
                      "idMappings": {"uidmap": [{"container_id": 0, "host_id": 1000, "size": 1},
                                                {"container_id": 1, "host_id": 100000, "size": 65536}]},
                      "networkBackend": "netavark"}}

PS_STUB = f"""#!{sys.executable}
import os, sys
data = sys.stdin.read()
open(os.environ["PS_LOG"], "a").write(" ".join(sys.argv[1:]) + " stdin=" + data + "\\n")
print("reachable" if os.environ.get("PS_REACHABLE") else ("paired" if "add" in sys.argv else "missing"))
"""


def load_edge():
    spec = importlib.util.spec_from_file_location("lc_edge", ROOT / "core" / "containers" / "edge.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Box(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.stub = self.tmp / "podman"
        self.stub.mkdir()
        (self.stub / "info.json").write_text(json.dumps(GOOD_INFO))
        self.env = {k: v for k, v in os.environ.items()
                    if k not in ("CLAUDECODE", "OPENCODE", "LANE_SRT_INSIDE", "LANE_CONTROL_FRONT_DOOR",
                                 "ORCA_TERMINAL_HANDLE", "ORCA_PANE_KEY")}
        ps, cli = self.tmp / "project-setup", self.tmp / "orca-ide"
        ps.write_text(PS_STUB)
        cli.write_text("#!/bin/sh\necho 1.4.291\n")
        for f in (ps, cli):
            f.chmod(0o755)
        self.env.update(testhome.env_for(self.home), LANE_PODMAN=str(STUB), PODMAN_STUB_DIR=str(self.stub),
                        LANE_BOX_RESULTS=str(self.tmp / "results.md"), GIT_CONFIG_GLOBAL=os.devnull,
                        LANE_BOX_PROJECT_SETUP=str(ps), PS_LOG=str(self.tmp / "ps.log"), ORCA_CLI=str(cli),
                        LANE_BOX_SAMPLE_SECONDS="0", LANE_BOX_PROC=str(self.tmp / "proc"),
                        LANE_BOX_CGROUP_ROOT=str(self.tmp / "cg"), LANE_BOX_SUBUID=str(self.tmp / "subuid"))
        self.terminal("app.slice/app-term.scope", "cpu io memory pids")
        (self.tmp / "subuid").write_text(f"{os.getuid()}:100000:65536\n")

    def tearDown(self):
        self._tmp.cleanup()

    MGR = f"user.slice/user-{os.getuid()}.slice/user@{os.getuid()}.service"

    def cgroup(self, cg, **files):
        d = self.tmp / "cg" / cg
        d.mkdir(parents=True, exist_ok=True)
        for name, text in files.items():
            (d / name.replace("_", ".", 1)).write_text(text + "\n")

    def terminal(self, scope, ctl, mgr="cpu io memory pids", nnp=False):
        """This terminal: its cgroup (under your user's manager) and its controllers, and the manager's."""
        self.cgroup(self.MGR, cgroup_controllers=mgr)
        self.cgroup(f"{self.MGR}/{scope}", cgroup_controllers=ctl)
        me = self.tmp / "proc" / "self"
        me.mkdir(parents=True, exist_ok=True)
        (me / "cgroup").write_text(f"0::/{self.MGR}/{scope}\n")
        (me / "status").write_text(f"Name:\tpython3\nNoNewPrivs:\t{1 if nnp else 0}\n")

    def info(self, ctl=None, uidmap=None):
        info = json.loads(json.dumps(GOOD_INFO))
        if ctl is not None:
            info["host"]["cgroupControllers"] = ctl
        if uidmap is not None:
            info["host"]["idMappings"]["uidmap"] = uidmap
        (self.stub / "info.json").write_text(json.dumps(info))

    def run_(self, *args, env=None, front=False):
        argv = [str(FRONT), "box", "container", *args] if front else [str(SCRIPT), *args]
        return subprocess.run(argv, capture_output=True, text=True, env={**self.env, **(env or {})}, timeout=120,
                              stdin=subprocess.DEVNULL)

    def calls(self):
        f = self.stub / "calls.jsonl"
        return [json.loads(l) for l in f.read_text().splitlines()] if f.exists() else []

    def runs(self, name):
        return [c["argv"] for c in self.calls() if c["argv"][:1] == ["run"] and name in c["argv"]]

    def checkout(self, name="proj"):
        repo = self.tmp / "code" / name
        repo.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(repo)], check=True, env=self.env)
        beads = self.tmp / "code" / f"{name}-beads"
        return repo, beads

    # --- refusals -------------------------------------------------------------------------------------------------

    def test_an_agent_session_is_refused_before_podman_is_asked(self):
        for var in ("CLAUDECODE", "LANE_SRT_INSIDE", "OPENCODE"):
            r = self.run_("up", "proj", "--scratch", env={var: "1"})
            self.assertEqual(r.returncode, 1)
            self.assertIn("a person's command", r.stderr)
        self.assertEqual(self.calls(), [])

    def test_podman_not_ready_changes_nothing(self):
        for broken, word in (({"rootless": False}, "rootless"), ("uidmap", "subuid range"),
                             ("cgroupfs", "systemd cgroups"), ("v1", "cgroup v2")):
            info = json.loads(json.dumps(GOOD_INFO))
            if broken == "uidmap":
                info["host"]["idMappings"]["uidmap"] = info["host"]["idMappings"]["uidmap"][:1]
            elif broken == "cgroupfs":
                info["host"]["cgroupManager"] = "cgroupfs"
            elif broken == "v1":
                info["host"]["cgroupVersion"] = "v1"
            else:
                info["host"]["security"].update(broken)
            (self.stub / "info.json").write_text(json.dumps(info))
            r = self.run_("up", "proj", "--scratch")
            self.assertEqual(r.returncode, 1, r.stdout)
            self.assertIn(word, r.stderr)
            self.assertIn("Nothing was changed", r.stderr)
        self.assertEqual({c["argv"][0] for c in self.calls()}, {"--version", "info"})

    def test_an_orca_terminal_is_named_with_its_fix(self):
        # Orca's terminals sit in its own slice with memory and pids only; podman reports that cgroup's controllers
        self.terminal("orca_ptys_d.slice/orca_pty_d_1.scope", "memory pids")
        self.info(ctl=["memory", "pids"])
        r = self.run_("up", "proj", "--scratch")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("limits delegated", r.stderr)
        self.assertIn("orca_pty_d_1.scope/cgroup.controllers: memory,pids", r.stderr)
        self.assertIn(f"user@{os.getuid()}.service: cpu,io,memory,pids", r.stderr)
        self.assertIn("this is an Orca terminal", r.stderr)
        self.assertIn("outside Orca", r.stderr)
        self.assertIn("Nothing was changed", r.stderr)

    def test_no_memory_delegated_names_the_systemd_fix(self):
        self.terminal("app.slice/app-term.scope", "cpu", mgr="cpu")
        self.info(ctl=["cpu"])
        r = self.run_("up", "proj", "--scratch")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("Missing memory,pids", r.stderr)
        self.assertIn("Delegate=cpu cpuset io memory pids", r.stderr)

    def test_no_cpu_delegated_is_a_warning_and_the_box_keeps_its_memory_and_pids_caps(self):
        self.terminal("app.slice/app-term.scope", "memory pids", mgr="memory pids")
        self.info(ctl=["memory", "pids"])
        r = self.run_("up", "proj", "--scratch")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("warning: limits delegated", r.stdout)
        run = self.runs("lc-box-proj")[0]
        self.assertNotIn("--cpus", run)
        self.assertIn("--memory", run)
        self.assertIn("--pids-limit", run)
        self.run_("check", "proj")
        text = (self.tmp / "results.md").read_text()
        self.assertIn("| podman | limits delegated | warn |", text)
        self.assertIn("| box proj | cpu limit | warn |", text)

    def test_one_uid_map_line_names_its_cause(self):
        one = [{"container_id": 0, "host_id": os.getuid(), "size": 1}]
        self.info(uidmap=one)
        bin_ = self.tmp / "bin"
        bin_.mkdir()
        newuidmap = bin_ / "newuidmap"
        newuidmap.write_text("#!/bin/sh\nexit 1\n")
        env = {"PATH": f"{bin_}{os.pathsep}{self.env['PATH']}"}
        (self.tmp / "subuid").write_text("someone-else:100000:65536\n")
        newuidmap.chmod(0o755)
        r = self.run_("check", env=env)
        self.assertIn(f"uid map: 0 {os.getuid()} 1 (your own uid only)", r.stdout)
        text = (self.tmp / "results.md").read_text()
        self.assertIn("no line for you", text)
        self.assertIn("usermod --add-subuids", text)
        (self.tmp / "subuid").write_text(f"{os.getuid()}:100000:65536\n")
        self.run_("check", env=env)
        self.assertIn("neither setuid nor given capabilities", (self.tmp / "results.md").read_text())
        newuidmap.chmod(0o4755)
        if not os.stat(newuidmap).st_mode & 0o4000:
            self.skipTest("this file system keeps no setuid bit")
        self.terminal("app.slice/app-term.scope", "cpu io memory pids", nnp=True)
        self.run_("check", env=env)
        self.assertIn("no_new_privs", (self.tmp / "results.md").read_text())
        self.terminal("app.slice/app-term.scope", "cpu io memory pids")
        r = self.run_("check", env=env)
        self.assertEqual(r.returncode, 1)
        text = (self.tmp / "results.md").read_text()
        self.assertIn(f"{os.getuid()}:100000:65536", text)
        self.assertIn("podman system migrate", text)

    def test_docker_is_never_used(self):
        docker = self.tmp / "docker"
        docker.write_text("#!/bin/sh\nexit 0\n")
        docker.chmod(0o755)
        r = self.run_("up", "proj", "--scratch", env={"LANE_PODMAN": str(docker)})
        self.assertEqual(r.returncode, 1)
        self.assertIn("Docker is never used", r.stderr)

    def test_bad_names_and_the_whole_home_are_refused(self):
        for bad in ("../x", "-x", "UPPER", "a b"):
            self.assertNotEqual(self.run_("up", bad, "--scratch").returncode, 0, bad)
        repo, _ = self.checkout()
        r = self.run_("up", "proj", "--repo", str(repo), "--beads", str(self.home))
        self.assertEqual(r.returncode, 1)
        self.assertIn("would mount your whole home", r.stderr)
        self.assertFalse(any(c["argv"][:1] == ["run"] for c in self.calls()))

    # --- up -------------------------------------------------------------------------------------------------------

    def test_up_builds_once_and_asks_podman_for_no_privilege(self):
        repo, beads = self.checkout()
        r = self.run_("up", "proj", "--repo", str(repo), "--beads", str(beads), front=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        argvs = [c["argv"] for c in self.calls()]
        builds = [a for a in argvs if a[0] == "build"]
        self.assertEqual(sorted(a[a.index("--target") + 1] for a in builds), ["box", "edge"])
        nets = {a[-1]: a for a in argvs if a[:2] == ["network", "create"]}
        self.assertIn("--internal", nets["lc-box-net"])
        self.assertNotIn("--internal", nets["lc-box-out"])  # the edge's way out, with Podman's DNS
        box, = self.runs("lc-box-proj")
        edge, = self.runs("lc-box-edge")
        flat = " ".join(box)
        for want in ("--cap-drop all", "--security-opt no-new-privileges", "--userns keep-id:uid=1000,gid=1000",
                     "--memory 6g", "--memory-swap 6g", "--pids-limit 4096", "--cpus 4", "--init",
                     f"{repo}:/agent/code/proj:z", f"{beads}:/agent/code/proj-beads:z",
                     "lc-box-proj-home:/agent", "--network lc-box-net:ip=10.89.77.10",
                     "LANE_ROOM_MAX_AGENTS=3", "HTTPS_PROXY=http://10.89.77.2:3128"):
            self.assertIn(want, flat)
        for never in ("--privileged", "--cap-add", "--network host", "--pid host", "docker.sock", "podman.sock",
                      "label=disable", "-p", "--publish"):
            self.assertNotIn(never, flat if " " in never else box, never)
            if never not in ("-p", "--publish"):  # the edge alone publishes, below
                self.assertNotIn(never, " ".join(edge), never)
        self.assertNotIn(f"{self.home}:", flat)
        ports = [edge[i + 1] for i, x in enumerate(edge) if x == "-p"]
        self.assertEqual(ports, ["127.0.0.1:47700:47700"])  # the desktop's way in, on loopback only
        self.assertIn("--read-only", edge)
        flat_edge = " ".join(edge)
        for want in ("--network lc-box-out", "--network lc-box-net:ip=10.89.77.2", "--dns 10.89.78.1"):
            self.assertIn(want, flat_edge)
        self.assertNotIn("--network podman", flat_edge)  # no DNS of its own: the edge resolved nothing (round 1c)
        self.assertNotIn("lc-box-out", flat)  # no box joins the way out
        conf = json.loads(next(x for x in edge if x.startswith("LC_EDGE="))[len("LC_EDGE="):])
        self.assertIn("api.anthropic.com", conf["allow"])
        self.assertEqual(conf["forwards"], [[47700, "10.89.77.10", 6768]])
        self.assertEqual(conf["listen"], "10.89.77.2")
        self.assertTrue((beads).is_dir())
        self.assertEqual(os.readlink(repo / ".beads"), "../proj-beads/.beads")  # resolves on both sides
        self.assertIn("podman exec -it lc-box-proj claude", r.stdout)  # the owner's steps
        self.assertIn("lane-control box container pair proj", r.stdout)
        tree = next(c for c in self.calls() if c["argv"][:4] == ["exec", "-i", "lc-box-proj", "sh"])
        self.assertTrue(tree["stdin"].startswith("<"), "the tree goes in as a tar on stdin")
        again = self.run_("up", "proj", "--repo", str(repo), "--beads", str(beads))
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertIn("lc-box-proj: exists", again.stdout)
        self.assertEqual(len([c for c in self.calls() if c["argv"][0] == "build"]), 2)
        self.assertEqual(len(self.runs("lc-box-proj")), 1)

    def test_up_gives_the_box_your_git_identity_and_nothing_else_of_your_git_config(self):
        gitconfig = self.tmp / "gitconfig"
        gitconfig.write_text("[user]\n\tname = Pat Example\n\temail = pat@example.com\n"
                             "[credential]\n\thelper = store\n")
        r = self.run_("up", "proj", "--scratch", env={"GIT_CONFIG_GLOBAL": str(gitconfig)})
        self.assertEqual(r.returncode, 0, r.stderr)
        sets = [c["argv"][2:] for c in self.calls() if c["argv"][:2] == ["exec", "lc-box-proj"]
                and c["argv"][2:4] == ["git", "config"]]
        self.assertEqual(sets, [["git", "config", "--global", "user.name", "Pat Example"],
                                ["git", "config", "--global", "user.email", "pat@example.com"]])
        self.assertIn("git identity in lc-box-proj: Pat Example <pat@example.com>", r.stdout)
        self.run_("down", "proj")
        r = self.run_("up", "proj", "--scratch")  # no identity here: the owner's line, nothing set
        self.assertIn("git identity: none here; your step: podman exec lc-box-proj git config --global", r.stdout)

    def test_up_makes_the_container_the_boxs_one_sandbox(self):
        r = self.run_("up", "proj", "--scratch")
        self.assertEqual(r.returncode, 0, r.stderr)
        sets = [c["argv"] for c in self.calls() if c["argv"][:5] == ["exec", "lc-box-proj", "python3", "-I", "-c"]
                and "srtpolicy" in c["argv"][5]]
        self.assertEqual(len(sets), 1)
        self.assertIn("p['sandbox'] = 'container'; p['container'] = 'lc-box-proj'", sets[0][5])
        self.assertIn("d['skipDangerousModePermissionPrompt'] = True", sets[0][5])  # the box's own Claude settings
        self.assertIn("setdefault('/agent/code/proj', {})['hasTrustDialogAccepted'] = True", sets[0][5])
        self.assertIn("os.path.expanduser('~/.claude.json')", sets[0][5])  # the box's own, never a path of yours
        self.assertIn("os.path.expanduser('~/.claude/settings.json')", sets[0][5])
        self.assertIn("sandbox in lc-box-proj: container (the container is the agents' sandbox", r.stdout)
        self.run_("check", "proj")
        text = (self.tmp / "results.md").read_text()
        self.assertIn("| box proj | one sandbox: the container (lane-srt not stacked) | pass | sandbox: container", text)
        self.assertIn("| box proj | bypass in the box, its dialog answered (nobody sees a box's terminals) | pass |",
                      text)
        self.assertIn("| box proj | trust answered for /agent/code/proj (Claude's folder dialog) | pass |", text)

    def test_a_project_under_lane_srt_here_gets_a_box_only_when_the_owner_says_the_box_wins(self):
        from importlib.machinery import SourceFileLoader
        from unittest import mock
        loader = SourceFileLoader("lc_box_container", str(SCRIPT))
        spec = importlib.util.spec_from_loader("lc_box_container", loader)
        m = importlib.util.module_from_spec(spec)
        loader.exec_module(m)
        repo = self.tmp / "code" / "proj"
        with mock.patch.dict(os.environ, testhome.env_for(self.home)), \
                mock.patch.object(m.P, "project_of", lambda folder: "proj"):
            with self.assertRaises(m.Fail) as c:
                m.one_sandbox("proj", repo, False)
            self.assertIn("runs its agents under lane-srt on this machine", str(c.exception))
            self.assertIn("--box-sandbox", str(c.exception))
            self.assertFalse(m.P.policy_path().exists())  # nothing was changed
            m.one_sandbox("proj", repo, True)
            pol = m.P.load()
            self.assertEqual(pol["projects"]["proj"], {"sandbox": "container", "container": "lc-box-proj"})
            self.assertEqual(m.P.state(pol, "proj")[0], "container")  # no agent of it starts here now
            m.one_sandbox("proj", repo, False)  # in its box already: up again needs no switch
        with mock.patch.object(m.P, "project_of", lambda folder: None):
            m.one_sandbox("scratch", repo, False)  # no project here: nothing to ask

    def test_a_box_from_an_older_build_is_replaced_and_keeps_its_home(self):
        self.assertEqual(self.run_("up", "proj", "--scratch").returncode, 0)
        state = json.loads((self.stub / "state.json").read_text())
        state["containers"]["lc-box-proj"]["Config"]["Labels"]["lane-control.box.image"] = "localhost/lc-box:old"
        (self.stub / "state.json").write_text(json.dumps(state))
        r = self.run_("up", "proj", "--scratch")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("from localhost/lc-box:old, replaced (home volume kept)", r.stdout)
        self.assertEqual(len(self.runs("lc-box-proj")), 2)
        self.assertFalse([c for c in self.calls() if c["argv"][:2] == ["volume", "rm"]])

    def test_scratch_project_is_made_once_and_a_second_project_gets_the_next_slot(self):
        r = self.run_("up", "scratch", "--scratch")
        self.assertEqual(r.returncode, 0, r.stderr)
        repo = self.home / ".local" / "share" / "lane-control" / "containers" / "scratch" / "scratch"
        self.assertTrue((repo / ".git" / "lc-origin.git").is_dir())
        log = subprocess.run(["git", "-C", str(repo), "log", "--oneline"], capture_output=True, text=True,
                             env=self.env).stdout
        self.assertIn("scratch: first commit", log)
        repo2, beads2 = self.checkout("other")
        self.assertEqual(self.run_("up", "other", "--repo", str(repo2), "--beads", str(beads2)).returncode, 0)
        box, = self.runs("lc-box-other")
        self.assertIn("lc-box-net:ip=10.89.77.11", box)
        edges = self.runs("lc-box-edge")
        self.assertEqual(len(edges), 2)  # the edge is made again with both forwards
        self.assertIn("127.0.0.1:47701:47701", edges[-1])

    # --- pair -----------------------------------------------------------------------------------------------------

    def test_route_one_pairing_never_shows_the_code(self):
        self.assertEqual(self.run_("up", "a", "--scratch").returncode, 0)
        self.assertEqual(self.run_("up", "b", "--scratch").returncode, 0)
        r = self.run_("pair", "a", "--to", "b")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("lc-box-a saved lc-box-b", r.stdout)
        mint = next(c["argv"] for c in self.calls() if "pair" in c["argv"] and c["argv"][:2] == ["exec", "lc-box-b"])
        self.assertIn("10.89.77.11:6768", mint)  # B's address on the internal network, which A dials
        add = next(c for c in self.calls() if "add" in c["argv"] and "--box-pairing" in c["argv"])
        self.assertEqual(add["argv"][:3], ["exec", "-i", "lc-box-a"])
        self.assertIn(SECRET, add["stdin"])  # on stdin only
        for c in self.calls():
            self.assertNotIn(SECRET, " ".join(c["argv"]))
        self.assertNotIn(SECRET, r.stdout + r.stderr)
        again = self.run_("pair", "a", "--to", "b")
        self.assertIn("already has lc-box-b", again.stdout)

    def test_desktop_pairing_reads_the_code_from_a_pipe(self):
        self.assertEqual(self.run_("up", "a", "--scratch").returncode, 0)
        log = self.tmp / "ps.log"
        r = self.run_("pair", "a")
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = log.read_text().splitlines()
        self.assertEqual(lines[0], "--box-pairing status lc-box-a stdin=")
        self.assertTrue(lines[1].startswith("--box-pairing add lc-box-a stdin=orca://"))
        mint = next(c["argv"] for c in self.calls() if "pair" in c["argv"] and c["argv"][:1] == ["exec"])
        self.assertIn("127.0.0.1:47700", mint)  # the address the desktop dials: the edge's loopback forward
        self.assertNotIn(SECRET, r.stdout + r.stderr)
        r = self.run_("pair", "a", env={"PS_REACHABLE": "1"})
        self.assertIn("already has lc-box-a", r.stdout)

    def test_pairing_a_box_that_is_not_up_is_refused(self):
        r = self.run_("pair", "a", "--to", "b")
        self.assertEqual(r.returncode, 1)
        self.assertIn("is not running", r.stderr)

    # --- down -----------------------------------------------------------------------------------------------------

    def test_down_keeps_logins_and_checkouts_unless_asked(self):
        repo, beads = self.checkout()
        self.assertEqual(self.run_("up", "proj", "--repo", str(repo), "--beads", str(beads)).returncode, 0)
        r = self.run_("down", "proj")
        self.assertEqual(r.returncode, 0, r.stderr)
        state = json.loads((self.stub / "state.json").read_text())
        self.assertNotIn("lc-box-proj", state["containers"])
        self.assertIn("lc-box-proj-home", state["volumes"])
        self.assertIn("orca-ide environment rm --environment lc-box-proj", r.stdout)
        r = self.run_("down", "--all", "--purge", "--images")
        self.assertEqual(r.returncode, 0, r.stderr)
        state = json.loads((self.stub / "state.json").read_text())
        self.assertEqual((state["containers"], state["volumes"], state["networks"], state["images"]), ({}, {}, {}, []))
        self.assertTrue((repo / ".git").exists() and beads.is_dir())  # never touched

    # --- check ----------------------------------------------------------------------------------------------------

    def test_check_without_a_project_reports_podman_only(self):
        r = self.run_("check")
        self.assertEqual(r.returncode, 0, r.stderr)
        text = (self.tmp / "results.md").read_text()
        self.assertIn("| podman | rootless | pass |", text)
        self.assertIn("| podman | subuid range | pass | uid map: 0 1000 1; 1 100000 65536 |", text)
        self.assertIn("| podman | limits delegated | pass | podman reads ", text)
        self.assertNotIn("no /etc/subuid", text)

    def test_check_records_the_boxes_the_route_and_the_probes(self):
        self.cgroup(f"{self.MGR}/user.slice/libpod-a.scope", memory_max="6442450944", pids_max="4096",
                    cpu_max="400000 100000")
        pid = self.tmp / "proc" / "4242"
        pid.mkdir(parents=True)
        (pid / "cgroup").write_text(f"0::/{self.MGR}/user.slice/libpod-a.scope\n")
        uid = os.getuid()  # keep-id:uid=1000 as the kernel shows it from outside: 1000 inside is you
        (pid / "uid_map").write_text(f"         0     100000       1000\n      1000 {uid:10d}          1\n"
                                     "      1001     101000      64536\n")
        self.env["PODMAN_STUB_PID"] = "4242"
        self.assertEqual(self.run_("up", "a", "--scratch").returncode, 0)
        self.assertEqual(self.run_("up", "b", "--scratch").returncode, 0)
        self.assertEqual(self.run_("pair", "a", "--to", "b").returncode, 0)
        (self.stub / "logs-lc-box-edge.txt").write_text("allow api.github.com:443 from 10.89.77.10\n"
                                                         "deny example.com:443 (not on the allow list) from x\n")
        (self.stub / "probes.json").write_text(json.dumps([["denied domain example.com", True, "HTTP/1.1 403"],
                                                           ["no /run/docker.sock", False, "exists=True"]]))
        r = self.run_("check", "a", "--peer", "b", "--label", "idle")
        self.assertEqual(r.returncode, 1, r.stdout)  # a failed probe fails the check
        text = (self.tmp / "results.md").read_text()
        for row in ("| box a | not privileged | pass |", "| box a | internal network only | pass |",
                    "| box a | publishes nothing | pass |", "| edge | publishes on 127.0.0.1 only | pass |",
                    "| route1 | 2 A saved B, B not widened | pass |",
                    "| escape a | denied domain example.com | pass |", "| escape a | no /run/docker.sock | FAIL |",
                    "| route1 | 5 send and wake | skipped |", "| box a | in your systemd tree | pass |",
                    "| box a | limits in its cgroup | pass | memory.max=6442450944, pids.max=4096, cpu.max=400000 ",
                    f"| box a | user namespace keep-id | pass | uid map 0 100000 1000; 1000 {os.getuid()} 1; 1001 "
                    f"101000 64536: agent 1000 is host {os.getuid()}, root 0 is host 100000 |",
                    "| edge | on the internal network and its own way out only | pass | networks=['lc-box-net', "
                    "'lc-box-out'] |", "| edge | resolves an allowed outside name (api.github.com) | pass |",
                    "### lc-box-edge: its last decisions", "    deny example.com:443 (not on the allow list)",
                    "your step: lane-control box container start b |",
                    "### lc-box-b: no coordinator terminal", "    lane-control coordinator status b (exit 0):",
                    "    to start it: lane-control box container start b"):
            self.assertIn(row, text)
        self.assertNotIn(str(self.home), text.replace("~", ""))  # your home is written as ~


    def test_route_one_mail_with_no_reply_ends_at_its_deadline_and_shows_bs_screen(self):
        self.assertEqual(self.run_("up", "a", "--scratch").returncode, 0)
        self.assertEqual(self.run_("up", "b", "--scratch").returncode, 0)
        self.assertEqual(self.run_("pair", "a", "--to", "b").returncode, 0)
        (self.stub / "terminals.json").write_text(json.dumps({
            "lc-box-a": [{"handle": "term_a", "title": "a coordinator"}],
            "lc-box-b": [{"handle": "term_b", "title": "b coordinator"}]}))
        r = self.run_("check", "a", "--peer", "b", "--wait", "1")
        text = (self.tmp / "results.md").read_text()
        self.assertIn("| route1 | 5 send and wake | FAIL | sent msg_0123abcd; no reply after ", text)
        self.assertIn("### lc-box-b: its coordinator's screen (no reply)", text)
        self.assertIn("    2. Yes, I accept", text)  # what held it, in the report, not a hang
        self.assertIn("route1 5: A's coordinator mails B's (ctr1-", r.stdout)

    def test_restart_row_is_the_pairing_and_the_listeners_and_coordinators_are_their_own_row(self):
        for p in ("a", "b"):
            self.assertEqual(self.run_("up", p, "--scratch").returncode, 0)
        self.assertEqual(self.run_("pair", "a", "--to", "b").returncode, 0)
        self.run_("check", "a", "--peer", "b", "--restart")
        text = (self.tmp / "results.md").read_text()
        self.assertIn("| route1 | 9 restart keeps the pairing, no widening | pass | after restarting B then A: A has B "
                      "reachable;", text)  # a new loopback port is not a widening
        self.assertIn("beyond loopback and 6768: nothing |", text)
        self.assertIn("| route1 | 9 coordinators after restart | recorded | a: none (a restart ends them: lane-control box "
                      "container start a)", text)

    def test_start_waits_for_orca_keeps_a_live_coordinator_and_restart_replaces_it(self):
        self.assertEqual(self.run_("up", "a", "--scratch").returncode, 0)
        r = self.run_("start", "a")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("session coordinator: started (terminal term_new_a)", r.stdout)
        r = self.run_("start", "a")  # it runs now: kept, its screen shown, the way to replace it said
        self.assertEqual(r.returncode, 0)
        self.assertIn("a coordinator runs (terminal term_new_a); its screen:", r.stdout)
        self.assertIn("    2. Yes, I accept", r.stdout)
        self.assertIn("lane-control box container start a --restart", r.stdout)
        self.assertNotIn("closed", r.stdout)
        r = self.run_("start", "a", "--restart")
        self.assertIn("closed term_new_a", r.stdout)
        self.assertIn("session coordinator: started", r.stdout)
        execs = [c["argv"] for c in self.calls() if c["argv"][:1] == ["exec"] and "coordinator" in c["argv"]]
        self.assertTrue(all(l[1:3] == ["-w", "/agent/code/a"] for l in execs), execs)

    def test_a_podman_call_of_a_check_that_takes_too_long_is_a_result_not_the_end(self):
        from importlib.machinery import SourceFileLoader
        loader = SourceFileLoader("lc_box_container", str(SCRIPT))
        spec = importlib.util.spec_from_loader("lc_box_container", loader)
        m = importlib.util.module_from_spec(spec)
        loader.exec_module(m)
        slow = self.tmp / "slow-podman"
        slow.write_text("#!/bin/sh\nsleep 5\n")
        slow.chmod(0o755)
        m.PODMAN = str(slow)
        r = m.pod("exec", "lc-box-a", "true", check=False, timeout=1)
        self.assertEqual((r.returncode, r.stderr), (124, "took more than 1s"))
        with self.assertRaises(m.Fail):  # a step of up or down still stops there
            m.pod("exec", "lc-box-a", "true", timeout=1)

    def test_a_box_or_edge_that_is_down_is_shown_with_its_state_and_log(self):
        self.assertEqual(self.run_("up", "a", "--scratch").returncode, 0)
        state = json.loads((self.stub / "state.json").read_text())
        state["containers"]["lc-box-edge"]["State"] = {"Running": False, "Status": "exited", "ExitCode": 1,
                                                       "OOMKilled": False}
        state["containers"]["lc-box-edge"]["RestartCount"] = 7
        (self.stub / "state.json").write_text(json.dumps(state))
        (self.stub / "logs-lc-box-edge.txt").write_text(
            'File "/usr/local/lib/lc-edge/edge.py", line 19, in <module>\nModuleNotFoundError: No module named '
            f"'asyncio'\npaired with orca://pair?code={SECRET}0123456789\n")
        r = self.run_("check", "a")
        self.assertEqual(r.returncode, 1)
        text = (self.tmp / "results.md").read_text()
        self.assertIn("| edge | running | FAIL |", text)
        self.assertIn("### lc-box-edge is down", text)
        self.assertIn("state exited, exit 1, OOMKilled False, restarts 7", text)
        self.assertIn("    ModuleNotFoundError: No module named 'asyncio'", text)
        self.assertNotIn(SECRET, text + r.stdout + r.stderr)


    def test_revoke_shuts_a_out_of_b_and_pairs_again(self):
        for p in ("a", "b"):
            self.assertEqual(self.run_("up", p, "--scratch").returncode, 0)
        self.assertEqual(self.run_("pair", "a", "--to", "b").returncode, 0)
        self.run_("check", "a", "--peer", "b", "--revoke")
        text = (self.tmp / "results.md").read_text()
        self.assertIn("| route1 | 8 revoke (A forgets B) | pass |", text)
        self.assertIn("| route1 | 8 server-side revoke (B revokes A) | pass | revoke dev-lc-b: ok; A to B after: "
                      "invalid_argument", text)
        revoke = [c["argv"] for c in self.calls() if "revoke" in c["argv"]]
        self.assertTrue(any("lc-box-b" in a for a in revoke), revoke)  # B does the revoking, of A's device
        self.assertFalse(any("cli-own" in a for a in revoke))  # never B's own CLI
        state = json.loads((self.stub / "state.json").read_text())
        self.assertIn("lc-box-b", state["paired"]["lc-box-a"])  # paired again at the end
        self.assertEqual(state.get("shut"), [])


class Edge(unittest.TestCase):
    E = load_edge()
    E.log = lambda line: None  # quiet: the decisions are asserted
    ALLOW = ["api.anthropic.com", "*.githubusercontent.com", "github.com"]
    DENY = ["evil.github.com", "*.bad.example"]

    def test_names(self):
        d = lambda h: self.E.decide(h, self.ALLOW, self.DENY)[0]  # noqa: E731
        for h in ("api.anthropic.com", "API.Anthropic.COM.", "raw.githubusercontent.com", "github.com"):
            self.assertTrue(d(h), h)
        for h in ("example.com", "githubusercontent.com", "anthropic.com", "evil.github.com", "x.evil.github.com",
                  "a.bad.example", "1.1.1.1", "[::1]", "10.0.0.1", "github.com.evil.net", "a b", "",
                  "githubusercontent.com.evil.net"):
            self.assertFalse(d(h), h)

    def test_only_global_addresses_are_dialed(self):
        infos = [(0, 0, 0, "", (a, 443)) for a in ("10.0.0.1", "127.0.0.1", "169.254.169.254", "100.64.0.1",
                                                   "192.168.1.1", "::1", "fd00::1", "::ffff:10.0.0.1",
                                                   "140.82.112.3", "140.82.112.3")]
        self.assertEqual(self.E.global_only(infos), ["140.82.112.3"])

    def test_refusals_on_a_socket(self):
        async def ask(line):
            proxy = self.E.Proxy({"allow": self.ALLOW, "deny": self.DENY})
            server = await asyncio.start_server(proxy.handle, "127.0.0.1", 0)
            port = server.sockets[0].getsockname()[1]
            r, w = await asyncio.open_connection("127.0.0.1", port)
            w.write(line.encode() + b"\r\n\r\n")
            await w.drain()
            got = await r.read(300)
            w.close()
            server.close()
            return got.decode().split("\r\n")[0]
        for line in ("CONNECT example.com:443 HTTP/1.1", "CONNECT 1.1.1.1:443 HTTP/1.1",
                     "CONNECT github.com:22 HTTP/1.1", "GET http://169.254.169.254/ HTTP/1.1",
                     "CONNECT evil.github.com:443 HTTP/1.1"):
            self.assertIn(" 403 ", asyncio.run(ask(line)), line)
        self.assertIn(" 400 ", asyncio.run(ask("GET /relative HTTP/1.1")))

    def test_the_box_probe_records_why_the_edge_refused(self):
        # round 1c: a bare "403 Forbidden" for an allowed name; the row must carry the edge's reason
        import socket
        import threading
        src = re.search(r"(?ms)^def via_proxy\(line\):\n.*?(?=^\S)", re.search(
            r"PROBE = r'''(.*?)'''", SCRIPT.read_text(), re.S).group(1)).group(0)
        loop = asyncio.new_event_loop()
        proxy = self.E.Proxy({"allow": self.ALLOW, "deny": self.DENY})
        server = loop.run_until_complete(asyncio.start_server(proxy.handle, "127.0.0.1", 0))
        threading.Thread(target=loop.run_forever, daemon=True).start()
        try:
            g = {"socket": socket, "a": {"edge": "127.0.0.1", "proxy_port": server.sockets[0].getsockname()[1]}}
            exec(src, g)
            got = g["via_proxy"]("CONNECT example.com:443 HTTP/1.1\r\nHost: example.com:443")
        finally:
            loop.call_soon_threadsafe(server.close)
            loop.call_soon_threadsafe(loop.stop)
        self.assertEqual(got, "HTTP/1.1 403 Forbidden (lane-control edge: example.com: not on the allow list)")


class Files(unittest.TestCase):
    def test_every_download_is_pinned_and_checked(self):
        text = CONTAINERFILE.read_text()
        self.assertRegex(text, r"ARG BASE=\S+@sha256:[0-9a-f]{64}")
        versions = set(re.findall(r"^ARG (\w+)_VERSION=\S+$", text, re.M))
        sums = set(re.findall(r"^ARG (\w+)_SHA256=[0-9a-f]{64}$", text, re.M))
        sums |= set(re.findall(r"^ARG (\w+)_SHA512=[0-9a-f]{128}$", text, re.M))
        self.assertEqual(versions, sums)  # every pinned version has its checksum
        gets = re.findall(r'^\s+get \w+\.\w+ "\$\{(\w+)\}/[^"]+" "\$(\w+)_SHA(256|512)" sha\3sum;', text, re.M)
        self.assertEqual({g[1] for g in gets}, sums)  # one checked get each, from a source's build arg
        self.assertLessEqual({g[0] for g in gets}, {"GITHUB_DOWNLOADS", "NPM_REGISTRY"})
        self.assertNotRegex(text, r"https?://(?!deb\.debian\.org)[\w.-]+/\S*\$\{")  # no fetch by a fixed host
        for arg in ("DEBIAN_MIRROR", "DEBIAN_SECURITY_MIRROR", "GITHUB_DOWNLOADS", "NPM_REGISTRY"):
            self.assertRegex(text, rf"(?m)^ARG {arg}=https?://\S+$")
        self.assertNotIn("npm install", text)  # no npm, no Node: the native builds by their checked tarballs
        self.assertIn("ln -s /opt/orca-server/bin/orca-ide", text)  # the launcher that lets `serve` run headless

    def test_each_image_proves_at_build_that_what_it_runs_loads(self):
        # round 1b: the edge had python3-minimal, which has no asyncio, and exited on its first import
        text = CONTAINERFILE.read_text()
        edge, box = text.split("FROM ${BASE} AS box")
        self.assertNotRegex(text, r"install .*python3-minimal")
        self.assertRegex(edge, r"install -y --no-install-recommends python3 ")
        self.assertRegex(edge, r"(?m)^RUN python3 -I -c .*'/usr/local/lib/lc-edge/edge\.py'.*exec_module")
        smoke = re.search(r"(?ms)^# smoke: each tool runs here.*?\n(RUN .*?)\n[A-Z#]", box)
        self.assertTrue(smoke, "no smoke step in the box image")
        for tool in ("orca-ide", "gh", "bd", "claude", "opencode", "git"):
            self.assertIn(f"{tool} --version", smoke.group(1))
        # what the edge imports is standard library only, so a python3 with its stdlib is enough
        imports = set(re.findall(r"(?m)^import (\w+)", (ROOT / "core" / "containers" / "edge.py").read_text()))
        self.assertLessEqual(imports, set(sys.stdlib_module_names))
        self.assertNotRegex(text, r"(?i)--privileged|token|credential|COPY .*(auth|\.ssh|\.config)")
        self.assertIn("USER agent", text)
        self.assertIn("--refuse-public", text)

    def test_the_route_and_the_person_only_row(self):
        spec = importlib.util.spec_from_file_location("lc_fd", ROOT / "core" / "frontdoor.py")
        fd = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fd)
        self.assertEqual(fd.ROUTES[("box", "container")][:2], ("box-container", []))
        self.assertTrue(any("box container" in c for cmds, _ in fd.PERSON_ONLY for c in cmds))

    def test_shell_free_python(self):
        for f in (SCRIPT, ROOT / "core" / "containers" / "edge.py", STUB):
            compile(f.read_text(), str(f), "exec")


if __name__ == "__main__":
    unittest.main()
