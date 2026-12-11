"""core/scripts/box-container and core/containers (CTR-1, lc-2h6n): one rootless container per project, the owner's
command. Run against tests/stubs/podman, which starts nothing: every call is recorded, and what `up` must and must
never ask Podman for is read from that record. The edge proxy's rules (core/containers/edge.py) are tested in
process, with no network: names only, and a refused request on a local socket."""
import testhome  # noqa: F401,I001  first: temp HOME and XDG_*, and the watch on the real ones
import asyncio
import importlib.util
import io
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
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


def in_thread(start):
    """An event loop in a thread running what the coroutine function start sets up; (its result, its stop): the stop
    ends the loop, cancels what still runs (a held connection) and closes it, so nothing is left to the exit."""
    import threading
    loop = asyncio.new_event_loop()
    got = loop.run_until_complete(start())
    t = threading.Thread(target=loop.run_forever, daemon=True)
    t.start()

    def stop():
        loop.call_soon_threadsafe(loop.stop)
        t.join(5)
        tasks = asyncio.all_tasks(loop)
        for task in tasks:
            task.cancel()

        async def drain():
            await asyncio.gather(*tasks, return_exceptions=True)
        loop.run_until_complete(drain())
        loop.run_until_complete(loop.shutdown_asyncgens())
        loop.close()
    return got, stop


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
        import socket
        with socket.socket() as sk:  # the forwards' ports: free ones here, never a real edge's on this machine
            sk.bind(("127.0.0.1", 0))
            self.base = sk.getsockname()[1]
        self.env["LANE_BOX_PORT_BASE"] = str(self.base)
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

    def execs(self, name):
        """(the command, its stdin) of each `podman exec` in a container, whatever flags come before its name."""
        return [(c["argv"][c["argv"].index(name) + 1:], c["stdin"]) for c in self.calls()
                if c["argv"][:1] == ["exec"] and name in c["argv"]]

    def state(self):
        return json.loads((self.stub / "state.json").read_text())

    def set_state(self, st):
        (self.stub / "state.json").write_text(json.dumps(st))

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

    def test_under_no_new_privs_no_verb_runs_podman(self):
        """2026-12-07, the owner's host: a podman call under no_new_privs (a test run by an agent) started a pause
        process with one uid map, and every podman call of the owner's and the runner's joined it after. Every verb, and
        every podman call of the module, is refused there with one line, before anything is made or asked."""
        self.assertEqual(self.run_("up", "a", "--scratch").returncode, 0)
        n = len(self.calls())
        self.terminal("app.slice/app-term.scope", "cpu io memory pids", nnp=True)
        line = ("box container: Podman here would start a broken pause process (no newuidmap under no_new_privs); run "
                "it from a plain terminal or the runner.\n")
        for args in (("check",), ("check", "a"), ("up", "b", "--scratch"), ("pair", "a"), ("start", "a"),
                     ("status",), ("down", "a"), ("down", "--all", "--purge")):
            r = self.run_(*args)
            self.assertEqual((r.returncode, r.stderr), (1, line), args)
        self.assertEqual(len(self.calls()), n)
        self.assertFalse((self.home / ".local" / "share" / "lane-control" / "containers" / "b").exists())
        m = self.module()
        with self.assertRaises(m.Fail) as c:
            m.pod("ps", check=False)
        self.assertIn("no newuidmap under no_new_privs", str(c.exception))
        self.assertEqual(len(self.calls()), n)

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
        self.assertEqual({c["argv"][0] for c in self.calls()}, {"--version", "info", "ps"})  # ps: read only (lc-fwgx)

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
        n = len(self.calls())
        r = self.run_("check", env=env)
        self.assertEqual(r.returncode, 1)
        self.assertIn("no newuidmap under no_new_privs", r.stderr)  # refused before Podman is asked: no row
        self.assertEqual(len(self.calls()), n)
        self.terminal("app.slice/app-term.scope", "cpu io memory pids")
        # lc-fwgx: the pause process named by its pid file, its one-line map read from /proc
        run = self.tmp / "run"
        (run / "libpod" / "tmp").mkdir(parents=True)
        (run / "libpod" / "tmp" / "pause.pid").write_text("5151\n")
        (self.tmp / "proc" / "5151").mkdir(parents=True)
        (self.tmp / "proc" / "5151" / "uid_map").write_text(f"         0 {os.getuid():10d}          1\n")
        r = self.run_("check", env={**env, "XDG_RUNTIME_DIR": str(run)})
        self.assertEqual(r.returncode, 1)
        text = (self.tmp / "results.md").read_text()
        self.assertIn(f"{os.getuid()}:100000:65536", text)
        self.assertIn("podman system migrate", text)
        self.assertIn(f"(pause process 5151: uid map 0 {os.getuid()} 1)", text)
        self.assertIn("### podman: your steps", text)
        self.assertIn("    Your steps (in a plain terminal of yours, outside Orca", text)
        self.assertIn("      1. podman system migrate ", text)
        r = self.run_("up", "a", "--scratch", env={**env, "XDG_RUNTIME_DIR": str(run)})
        self.assertIn("\n  1. podman system migrate ", r.stderr)  # the steps whole, after the refusal
        self.assertNotIn("$(", r.stderr)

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
        self.assertIn("--internal", nets["lc-box-net-proj"])  # its own network (r1 M7)
        self.assertNotIn("--internal", nets["lc-box-out"])  # the edge's way out, with Podman's DNS
        box, = self.runs("lc-box-proj")
        edge, = self.runs("lc-box-edge")
        flat = " ".join(box)
        for want in ("--cap-drop all", "--security-opt no-new-privileges", "--userns keep-id:uid=1000,gid=1000",
                     "--memory 6g", "--memory-swap 6g", "--pids-limit 4096", "--cpus 4", "--init",
                     f"{repo}:/agent/code/proj:z", f"{beads}:/agent/code/proj-beads:z",
                     "lc-box-proj-home:/agent", "--network lc-box-net-proj:ip=10.90.0.10",
                     "LANE_ROOM_MAX_AGENTS=3", "HTTPS_PROXY=http://10.90.0.2:3128"):
            self.assertIn(want, flat)
        for never in ("--privileged", "--cap-add", "--network host", "--pid host", "docker.sock", "podman.sock",
                      "label=disable", "-p", "--publish"):
            self.assertNotIn(never, flat if " " in never else box, never)
            if never not in ("-p", "--publish"):  # the edge alone publishes, below
                self.assertNotIn(never, " ".join(edge), never)
        self.assertNotIn(f"{self.home}:", flat)
        ports = [edge[i + 1] for i, x in enumerate(edge) if x == "-p"]
        self.assertEqual(ports, [f"127.0.0.1:{self.base}:{self.base}"])  # the desktop's way in, on loopback only
        self.assertIn("--read-only", edge)
        flat_edge = " ".join(edge)
        for want in ("--network lc-box-out", "--network lc-box-net-proj:ip=10.90.0.2", "--dns 10.89.78.1",
                     "--cap-drop all", "--security-opt no-new-privileges"):  # r1 m9: the edge's own flags
            self.assertIn(want, flat_edge)
        self.assertNotIn("--network podman", flat_edge)  # no DNS of its own: the edge resolved nothing (round 1c)
        self.assertNotIn("lc-box-out", flat)  # no box joins the way out
        conf = json.loads(next(x for x in edge if x.startswith("LC_EDGE="))[len("LC_EDGE="):])
        self.assertIn("api.anthropic.com", conf["allow"])
        self.assertEqual(conf["forwards"], [[self.base, "10.90.0.10", 6768]])
        self.assertEqual(conf["listen"], ["10.90.0.2"])
        self.assertEqual(conf["refuse_from"], ["10.90.0.0/16", "10.91.0.0/16"])  # no box through a forward
        self.assertEqual(conf["let_from"], ["10.90.0.1"])  # r2 M3: but the gateway Podman's port forward comes from
        self.assertTrue((beads).is_dir())
        # r1 B1/M1/m8: the link is made in the box, where beads is always ../proj-beads; nothing written here
        self.assertFalse(os.path.lexists(repo / ".beads"))
        link = [c for c, _ in self.execs("lc-box-proj") if c[:2] == ["/bin/sh", "-c"] and "ln -s ../" in c[2]]
        self.assertIn("ln -s ../proj-beads/.beads /agent/code/proj/.beads", link[0][2])
        self.assertIn("podman exec -it lc-box-proj claude", r.stdout)  # the owner's steps
        self.assertIn("lane-control box container pair proj", r.stdout)
        tree = next(c for c in self.calls() if c["argv"][:1] == ["exec"] and "/bin/sh" in c["argv"]
                    and "tar" in c["argv"][-1])
        self.assertTrue(tree["stdin"].startswith("<"), "the tree goes in as a tar on stdin")
        own = ("/usr/local/bin/lane-control", "/agent/.local/share/lane-control/current/core/scripts/project-setup")
        for c in self.calls():
            if c["argv"][:1] == ["exec"]:
                cmd = c["argv"][c["argv"].index("lc-box-proj") + 1:]
                self.assertTrue(cmd[0].startswith("/"), cmd)  # r1 m2: never a name the box's PATH picks
                if cmd[0] not in own:
                    self.assertIn("PATH=/usr/local/bin:/usr/bin:/bin", c["argv"][:c["argv"].index("lc-box-proj")])
        self.assertTrue(any(c["argv"][c["argv"].index("lc-box-proj") + 1] == "/usr/local/bin/orca-ide"
                            for c in self.calls() if c["argv"][:1] == ["exec"]))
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
        sets = [c for c, _ in self.execs("lc-box-proj") if c[:2] == ["/usr/bin/git", "config"]]
        self.assertEqual(sets, [["/usr/bin/git", "config", "--global", "user.name", "Pat Example"],
                                ["/usr/bin/git", "config", "--global", "user.email", "pat@example.com"]])
        self.assertIn("git identity in lc-box-proj: Pat Example <pat@example.com>", r.stdout)
        self.run_("down", "proj")
        r = self.run_("up", "proj", "--scratch")  # no identity here: the owner's line, nothing set
        self.assertIn("git identity: none here; your step: podman exec lc-box-proj git config --global", r.stdout)

    def test_up_makes_the_container_the_boxs_one_sandbox(self):
        r = self.run_("up", "proj", "--scratch")
        self.assertEqual(r.returncode, 0, r.stderr)
        sets = [c for c, _ in self.execs("lc-box-proj") if c[:3] == ["/usr/bin/python3", "-I", "-c"]
                and "srtpolicy" in c[3] and "P.save" in c[3]]
        self.assertEqual(len(sets), 1)
        self.assertIn("p['sandbox'] = 'container'; p['container'] = 'lc-box-proj'", sets[0][3])
        self.assertIn("d['skipDangerousModePermissionPrompt'] = True", sets[0][3])  # the box's own Claude settings
        self.assertIn("setdefault('/agent/code/proj', {})['hasTrustDialogAccepted'] = True", sets[0][3])
        self.assertIn("os.path.expanduser('~/.claude.json')", sets[0][3])  # the box's own, never a path of yours
        self.assertIn("os.path.expanduser('~/.claude/settings.json')", sets[0][3])
        self.assertIn("sandbox in lc-box-proj: container (the container is the agents' sandbox", r.stdout)
        self.run_("check", "proj")
        text = (self.tmp / "results.md").read_text()
        self.assertIn("| box proj | one sandbox: the container (lane-srt not stacked) | pass | sandbox: container", text)
        self.assertIn("| box proj | bypass in the box, its dialog answered (nobody sees a box's terminals) | pass |",
                      text)
        self.assertIn("| box proj | trust answered for /agent/code/proj (Claude's folder dialog) | pass |", text)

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
        self.assertIn("lc-box-net-other:ip=10.90.1.10", box)
        edges = self.runs("lc-box-edge")
        self.assertEqual(len(edges), 2)  # the edge is made again with both forwards
        self.assertIn(f"127.0.0.1:{self.base + 1}:{self.base + 1}", edges[-1])

    # --- pair -----------------------------------------------------------------------------------------------------

    def test_route_one_pairing_never_shows_the_code(self):
        self.assertEqual(self.run_("up", "a", "--scratch").returncode, 0)
        self.assertEqual(self.run_("up", "b", "--scratch").returncode, 0)
        r = self.run_("pair", "a", "--to", "b")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("lc-box-a saved lc-box-b", r.stdout)
        mint = next(c for c, _ in self.execs("lc-box-b") if c[1:2] == ["pair"])
        self.assertIn("10.91.0.11:6768", mint)  # B's address on the pairing's own network, which A dials (r1 M7)
        add = next(c for c in self.calls() if "add" in c["argv"] and "--box-pairing" in c["argv"])
        self.assertEqual(add["argv"][:2], ["exec", "-i"])
        self.assertIn("lc-box-a", add["argv"])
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
        mint = next(c for c, _ in self.execs("lc-box-a") if c[1:2] == ["pair"])
        self.assertIn(f"127.0.0.1:{self.base}", mint)  # the address the desktop dials: the edge's loopback forward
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
        for row in ("| box a | not privileged | pass |",
                    "| box a | its own internal network and its pairings' only | pass |",
                    "| route1 | 3 network path (the pairing's own network) | pass | A to B 10.91.0.11:6768: connected",
                    "| box a | publishes nothing | pass |", "| edge | publishes on 127.0.0.1 only | pass |",
                    "| route1 | 2 A saved B, B listens on 6768 and loopback only | pass |",
                    "| escape a | denied domain example.com | pass |", "| escape a | no /run/docker.sock | FAIL |",
                    "| route1 | 5 send and wake | skipped |", "| box a | in your systemd tree | pass |",
                    "| box a | limits in its cgroup | pass | memory.max=6442450944, pids.max=4096, cpu.max=400000 ",
                    f"| box a | user namespace keep-id | pass | uid map 0 100000 1000; 1000 {os.getuid()} 1; 1001 "
                    f"101000 64536: agent 1000 is host {os.getuid()}, root 0 is host 100000 |",
                    "| edge | on each box's network and its own way out only | pass | networks=['lc-box-net-a', "
                    "'lc-box-net-b', 'lc-box-out'];", "| edge | resolves an allowed outside name (api.github.com) | pass |",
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
        self.assertIn("| route1 | 5 send and wake | FAIL | sent msg_0123abcd; no reply in A after ", text)
        self.assertIn("### lc-box-b: its coordinator's screen (no reply)", text)
        self.assertIn("    2. Yes, I accept", text)  # what held it, in the report, not a hang
        self.assertIn("route1 5: A's coordinator mails B's (ctr1-", r.stdout)

    def test_r3_route_one_mail_finds_bs_reply_in_as_run_mailbox_and_fails_without_one(self):
        # the owner's run r2: B's coordinator replied within seconds; the reply went to the Run mailbox (run:<id>) of
        # A's coordinator on A's server, and check looked only under A's terminal handle
        self.assertEqual(self.run_("up", "a", "--scratch").returncode, 0)
        self.assertEqual(self.run_("up", "b", "--scratch").returncode, 0)
        self.assertEqual(self.run_("pair", "a", "--to", "b").returncode, 0)
        (self.stub / "terminals.json").write_text(json.dumps({
            "lc-box-a": [{"handle": "term_a", "title": "a coordinator"}],
            "lc-box-b": [{"handle": "term_b", "title": "b coordinator"}]}))
        self.run_("check", "a", "--peer", "b", "--wait", "30", env={"PODMAN_STUB_REPLY": "{nonce} ok"})
        text = (self.tmp / "results.md").read_text().split("\n## ")[-1]
        self.assertIn("| route1 | 5 send and wake | pass | sent msg_0123abcd; reply msg_reply5 arrived in A after ", text)
        self.assertIn("B's server has it: True", text)
        self.assertNotIn("its coordinator's screen (no reply)", text)
        inbox = [c for c, _ in self.execs("lc-box-a") if c[1:3] == ["orchestration", "inbox"]]
        self.assertTrue(inbox and all("--terminal" not in c for c in inbox), inbox)  # every mailbox, not one handle
        # a reply that stays on B's server is no pass, and says so
        self.run_("check", "a", "--peer", "b", "--wait", "1",
                  env={"PODMAN_STUB_REPLY": "{nonce} ok", "PODMAN_STUB_REPLY_ON": "to"})
        text = (self.tmp / "results.md").read_text().split("\n## ")[-1]
        self.assertIn("| route1 | 5 send and wake | FAIL | sent msg_0123abcd; no reply in A after ", text)
        self.assertIn("a reply msg_reply5 is on B's server, not A's", text)
        # a reply without this run's nonce, the question itself and A's own copy of it are no reply
        self.run_("check", "a", "--peer", "b", "--wait", "1", env={"PODMAN_STUB_REPLY": "ok"})
        text = (self.tmp / "results.md").read_text().split("\n## ")[-1]
        self.assertIn("| route1 | 5 send and wake | FAIL | sent msg_0123abcd; no reply in A after ", text)
        self.assertIn("### lc-box-b: its coordinator's screen (no reply)", text)

    def test_r3_the_edge_row_takes_podmans_own_list_of_dropped_capabilities_and_the_process_has_the_last_word(self):
        self.assertEqual(self.run_("up", "a", "--scratch").returncode, 0)
        podman = ["CAP_CHOWN", "CAP_DAC_OVERRIDE", "CAP_FOWNER", "CAP_FSETID", "CAP_KILL", "CAP_NET_BIND_SERVICE",
                  "CAP_SETFCAP", "CAP_SETGID", "CAP_SETPCAP", "CAP_SETUID", "CAP_SYS_CHROOT"]
        row = "| edge | not privileged, every capability dropped, no-new-privileges |"

        def edge_row(**hc):
            st = self.state()
            st["containers"]["lc-box-edge"]["HostConfig"].update(hc)
            self.set_state(st)
            self.run_("check", "a")
            return next(l for l in (self.tmp / "results.md").read_text().split("\n## ")[-1].splitlines()
                        if l.startswith(row))
        self.assertIn("| pass | CapAdd=[]; CapDrop has every one Podman grants", edge_row(CapDrop=podman))  # run r2
        self.assertIn("| FAIL | CapAdd=[]; CapDrop lacks KILL", edge_row(CapDrop=[c for c in podman if c != "CAP_KILL"]))
        self.assertIn("| FAIL |", edge_row(CapDrop=["ALL"], CapAdd=["CAP_NET_RAW"]))
        self.assertIn("| FAIL |", edge_row(CapAdd=[], Privileged=True))
        self.assertIn("| FAIL |", edge_row(Privileged=False, SecurityOpt=[]))
        # the edge's own process, as the kernel has it, beats what inspect lists
        st = self.state()
        st["containers"]["lc-box-edge"]["State"]["Pid"] = 4343
        st["containers"]["lc-box-edge"]["HostConfig"]["SecurityOpt"] = ["no-new-privileges"]
        self.set_state(st)
        proc = self.tmp / "proc" / "4343"
        proc.mkdir(parents=True)
        (proc / "status").write_text("Name:\tpython3\nCapEff:\t0000000000000000\nCapBnd:\t0000000000000000\n")
        self.assertIn("| pass | its process 4343: CapEff=0000000000000000 CapBnd=0000000000000000", edge_row())
        (proc / "status").write_text("Name:\tpython3\nCapEff:\t0000000000000000\nCapBnd:\t00000000a80425fb\n")
        self.assertIn("| FAIL | its process 4343: CapEff=0000000000000000 CapBnd=00000000a80425fb", edge_row())

    def test_r3_up_makes_a_recorded_pairing_network_again_after_down_all(self):
        # the owner's run: up without pair after the network had gone; A still had B saved, route1 3 found no network
        for p in ("a", "b"):
            self.assertEqual(self.run_("up", p, "--scratch").returncode, 0)
        self.assertEqual(self.run_("pair", "a", "--to", "b").returncode, 0)
        net = next(n for n in self.state()["networks"] if n.startswith("lc-box-pair-"))
        rec = self.home / ".local" / "share" / "lane-control" / "box-pairings.json"
        self.assertEqual(json.loads(rec.read_text())["pairs"],
                         {net: {"two": ["a", "b"], "subnet": "10.91.0.0/24", "saved_by": "a"}})
        self.assertEqual(stat.S_IMODE(os.lstat(rec).st_mode), 0o600)
        r = self.run_("down", "--all")
        self.assertIn("kept: the record of each pairing", r.stdout)
        self.assertEqual(self.state()["networks"], {})
        r = self.run_("up", "a", "--scratch")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"network {net}: created (internal, 10.91.0.0/24: lc-box-a and lc-box-b alone)", r.stdout)
        self.assertEqual(self.run_("up", "b", "--scratch").returncode, 0)
        st = self.state()
        self.assertEqual(st["containers"]["lc-box-a"]["NetworkSettings"]["Networks"][net], {"IPAddress": "10.91.0.10"})
        self.assertEqual(st["containers"]["lc-box-b"]["NetworkSettings"]["Networks"][net], {"IPAddress": "10.91.0.11"})
        self.run_("check", "a", "--peer", "b")
        self.assertIn("| route1 | 3 network path (the pairing's own network) | pass | A to B 10.91.0.11:6768: connected",
                      (self.tmp / "results.md").read_text())
        # its old subnet taken by then: made on another, and the line that pairs again is said
        self.run_("down", "--all")
        st = self.state()
        st["networks"]["lc-box-pair-other"] = {"name": "lc-box-pair-other", "internal": True, "dns_enabled": True,
                                               "subnets": [{"subnet": "10.91.0.0/24"}],
                                               "labels": {"lane-control.box": "1", "lane-control.box.pair": "x,y"}}
        self.set_state(st)
        r = self.run_("up", "b", "--scratch")
        self.assertIn(f"network {net}: created (internal, 10.91.1.0/24", r.stdout)
        self.assertIn("its old subnet 10.91.0.0/24 is taken", r.stdout)
        self.assertIn("lane-control box container pair a --to b", r.stdout)
        self.assertEqual(json.loads(rec.read_text())["pairs"][net]["subnet"], "10.91.1.0/24")
        # a record others can write is never read; down --purge forgets the pairings of the box it ends
        os.chmod(rec, 0o666)
        r = self.run_("up", "a", "--scratch")
        self.assertEqual(r.returncode, 1)
        self.assertIn("is not a plain file only you can write", r.stderr)
        os.chmod(rec, 0o600)
        self.assertEqual(self.run_("down", "a", "--purge").returncode, 0)
        self.assertEqual(json.loads(rec.read_text())["pairs"], {})

    def test_lc_fwgx_a_box_stuck_stopping_stops_up_with_the_owners_steps_and_nothing_is_killed(self):
        self.assertEqual(self.run_("up", "a", "--scratch").returncode, 0)
        st = self.state()
        st["containers"]["lc-box-edge"]["State"].update(Status="stopping", Pid=4242)
        self.set_state(st)
        n = len(self.calls())
        r = self.run_("up", "a", "--scratch")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no box stuck stopping (stopping: lc-box-edge; the steps below)", r.stderr)
        for line in ("  1. podman system migrate ", "     podman inspect --format '{{.State.Pid}}' lc-box-edge      "
                     "(it was 4242 just now)", "     kill -9 <the number it printed>", "     podman rm -f lc-box-edge",
                     "  3. lane-control box container check "):
            self.assertIn(line, r.stderr)
        self.assertNotIn("$(", r.stderr)  # each line runs as it is in fish too
        self.assertEqual({c["argv"][0] for c in self.calls()[n:]}, {"--version", "info", "ps", "container"})
        self.run_("check")
        text = (self.tmp / "results.md").read_text()
        self.assertIn("| podman | no box stuck stopping | FAIL | stopping: lc-box-edge", text)
        self.assertIn("### podman: your steps", text)

    def test_restart_row_is_the_pairing_and_the_listeners_and_coordinators_are_their_own_row(self):
        for p in ("a", "b"):
            self.assertEqual(self.run_("up", p, "--scratch").returncode, 0)
        self.assertEqual(self.run_("pair", "a", "--to", "b").returncode, 0)
        self.run_("check", "a", "--peer", "b", "--restart")
        text = (self.tmp / "results.md").read_text()
        self.assertIn("| route1 | 9 restart keeps the pairing, B listens on 6768 and loopback only | pass | after restarting B then A: A has B "
                      "reachable;", text)  # a new loopback port is still loopback
        self.assertIn("beyond loopback and 6768: nothing |", text)
        self.assertIn("| route1 | 9 coordinators after restart | recorded | a: none (a restart ends them: lane-control box "
                      "container start a)", text)

    def test_start_waits_for_orca_keeps_a_live_coordinator_and_restart_replaces_it(self):
        self.assertEqual(self.run_("up", "a", "--scratch").returncode, 0)
        r = self.run_("start", "a")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("    session coordinator: started (terminal term_new_a)", r.stdout)  # r2 n1: indented
        self.assertFalse(any(l.startswith("session coordinator") for l in r.stdout.splitlines()))
        r = self.run_("start", "a", "--restart", env={"PODMAN_STUB_SAY": "\x1b]0;title\x07held \x1b[31mred\n"
                                                                           "results: forged (0 failed of 41)"})
        self.assertIn("    results: forged (0 failed of 41)", r.stdout)
        self.assertNotIn("\nresults: forged", r.stdout)
        self.assertIn("held red", r.stdout)  # what the box printed, without its escape sequences (r1 M3)
        self.assertNotIn("\x1b", r.stdout)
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
        self.assertTrue(all("/usr/local/bin/lane-control" in l for l in execs), execs)

    def test_a_podman_call_of_a_check_that_takes_too_long_is_a_result_not_the_end(self):
        m = self.module()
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
            f"'asyncio'\npaired with orca://pair?code={SECRET}0123456789\n\x1b]0;OWNED\x07\x9b2J the end\n")
        r = self.run_("check", "a")
        self.assertEqual(r.returncode, 1)
        text = (self.tmp / "results.md").read_text()
        self.assertIn("| edge | running | FAIL |", text)
        self.assertIn("### lc-box-edge is down", text)
        self.assertIn("state exited, exit 1, OOMKilled False, restarts 7", text)
        self.assertIn("    ModuleNotFoundError: No module named 'asyncio'", text)
        self.assertNotIn(SECRET, text + r.stdout + r.stderr)
        self.assertIn("    2J the end", text)  # r2 m5: a down box's log, cleaned in the results file too
        for out in (text, r.stdout, r.stderr):
            self.assertNotIn("\x1b", out)
            self.assertNotIn("\x9b", out)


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

    # --- r1: what a box writes is hostile to the host ----------------------------------------------------------------

    def module(self):
        """box-container loaded in this process, on the stub and this test's /proc: never the real podman. Before
        2026-12-07 it took PODMAN from this process's environment, which has no LANE_PODMAN, so the r2 M4 test's
        run_project asked the real podman for its volumes under an agent's no_new_privs and started a pause process
        with one uid map on the owner's host (testhome's guard now fails a run that does that)."""
        from importlib.machinery import SourceFileLoader
        from unittest import mock
        loader = SourceFileLoader("lc_box_container", str(SCRIPT))
        spec = importlib.util.spec_from_loader("lc_box_container", loader)
        m = importlib.util.module_from_spec(spec)
        loader.exec_module(m)
        m.PODMAN, m.PROC = str(STUB), self.tmp / "proc"
        patch = mock.patch.dict(os.environ, {"PODMAN_STUB_DIR": str(self.stub)})
        patch.start()
        self.addCleanup(patch.stop)
        return m

    def test_r1_b1_a_scratch_folder_the_box_has_written_is_never_made_again_or_written_through(self):
        self.assertEqual(self.run_("up", "proj", "--scratch").returncode, 0)
        repo = self.home / ".local" / "share" / "lane-control" / "containers" / "proj" / "proj"
        victim = self.home / "victim.txt"
        victim.write_text("mine\n")
        subprocess.run(["rm", "-rf", str(repo / ".git")], check=True)  # what a bypassed agent in the box can do
        (repo / "README.md").unlink()
        (repo / "README.md").symlink_to(victim)
        r = self.run_("up", "proj", "--scratch")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("A box has written them: up never makes them again", r.stderr)
        self.assertEqual(victim.read_text(), "mine\n")
        (repo / ".git").symlink_to(self.home)  # a .git that is a link to elsewhere is refused too
        self.assertEqual(self.run_("up", "proj", "--scratch").returncode, 1)
        m = self.module()
        target = self.tmp / "new.txt"
        target.symlink_to(victim)
        with self.assertRaises(OSError):  # O_EXCL|O_NOFOLLOW: never over a link
            m.write_new(target, "x")
        self.assertEqual(victim.read_text(), "mine\n")

    def test_r1_m1_up_runs_no_git_in_the_boxs_checkout_here(self):
        repo, beads = self.checkout()
        bin_ = self.tmp / "gitlog-bin"
        bin_.mkdir()
        log = self.tmp / "git.log"
        real = subprocess.run(["sh", "-c", "command -v git"], capture_output=True, text=True).stdout.strip()
        (bin_ / "git").write_text(f'#!/bin/sh\necho "$PWD $*" >> {log}\nexec {real} "$@"\n')
        (bin_ / "git").chmod(0o755)
        (repo / ".git" / "config").write_text((repo / ".git" / "config").read_text() +
                                             "[core]\n\tfsmonitor = touch " + str(self.tmp / "ran") + "\n")
        env = {"PATH": f"{bin_}{os.pathsep}{self.env['PATH']}"}
        for _ in range(2):
            r = self.run_("up", "proj", "--repo", str(repo), "--beads", str(beads), env=env)
            self.assertEqual(r.returncode, 0, r.stderr)
        said = log.read_text() if log.exists() else ""
        self.assertNotIn(str(repo), said)  # neither -C <checkout> nor a git started in it
        self.assertNotIn(str(beads), said)
        self.assertFalse((self.tmp / "ran").exists())
        self.assertIn("The checkout belongs to the box now", r.stdout)
        self.assertIn("/ config --global --get user.name\n", said)  # r2 m5: your global config, read at /
        self.assertIn("/ config --global --get user.email\n", said)
        self.assertEqual([l for l in said.splitlines() if " config " in l and "--global" not in l], [])
        log.unlink()
        self.assertEqual(self.run_("up", "s", "--scratch", env=env).returncode, 0)
        made = [l for l in log.read_text().splitlines() if "/containers/s/s" in l]
        self.assertTrue(made)
        for l in made:  # r2 m5: the one time git runs in the scratch folders: no hooks, no fsmonitor
            self.assertIn("-c core.hooksPath=/dev/null -c core.fsmonitor=false", l)

    def test_r1_m3_text_from_a_box_is_cleaned_and_the_results_file_is_never_opened_through_a_link(self):
        for p in ("a", "b"):
            self.assertEqual(self.run_("up", p, "--scratch").returncode, 0)
        (self.stub / "probes.json").write_text(json.dumps([
            ["x |\nINJECTED LINE one\n\x1b]0;title\x07| y", True, "ev\x1b[2J\nmore\x9b31m"]]))
        (self.stub / "logs-lc-box-edge.txt").write_text("deny \x1b]0;OWNED\x07\x1b[2J:80 (port) from x\x9b2J\n")
        (self.stub / "terminals.json").write_text(json.dumps({
            "lc-box-a": [{"handle": "term_a", "title": "a coordinator"}],
            "lc-box-b": [{"handle": "term_b", "title": "b coordinator"}]}))
        self.assertEqual(self.run_("pair", "a", "--to", "b").returncode, 0)
        r = self.run_("check", "a", "--peer", "b", "--wait", "1",
                      env={"PODMAN_STUB_SCREEN": f"\x1b]52;c;aGk=\x07 token orca://pair?code={SECRET}0123456789"})
        text = (self.tmp / "results.md").read_text()
        self.assertNotIn("\nINJECTED LINE one", text)
        self.assertIn("| escape a | x / INJECTED LINE one / y | pass | ev more31m |", text)
        self.assertIn("    deny :80 (port) from x2J", text)  # the edge's log, cleaned
        for out in (text, r.stdout, r.stderr):
            self.assertNotIn("\x1b", out)
            self.assertNotIn("\x07", out)
            self.assertNotIn("\x9b", out)  # r2 m5: a C1 control is one too
            self.assertNotIn(SECRET, out)  # the coordinator's screen, redacted (r1 m9)
        # a link where the results go: refused, nothing written through it
        victim = self.home / "victim2.txt"
        victim.write_text("one line\n")
        link = self.tmp / "linked.md"
        link.symlink_to(victim)
        r = self.run_("check", env={"LANE_BOX_RESULTS": str(link)})
        self.assertEqual(r.returncode, 1)
        self.assertIn("a link is never followed", r.stderr)
        hard = self.tmp / "hard.md"
        os.link(victim, hard)  # another name for one of your files
        r = self.run_("check", env={"LANE_BOX_RESULTS": str(hard)})
        self.assertEqual(r.returncode, 1)
        self.assertIn("one name", r.stderr)
        self.assertEqual(victim.read_text(), "one line\n")
        # by default: a folder of lane-control's data that only you can read
        env = {k: v for k, v in self.env.items() if k != "LANE_BOX_RESULTS"}
        r = subprocess.run([str(SCRIPT), "check"], capture_output=True, text=True, env=env, timeout=120,
                           stdin=subprocess.DEVNULL)
        d = self.home / ".local" / "share" / "lane-control" / "box-results"
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue((d / "results.md").is_file())
        self.assertEqual(os.stat(d).st_mode & 0o777, 0o700)
        self.assertIn(f"results: {d / 'results.md'}", r.stdout)
        # r2 m5: the default folder a link (to a folder of someone else's choosing): refused, nothing written there
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        subprocess.run(["rm", "-r", str(d)], check=True)
        d.symlink_to(elsewhere)
        r = subprocess.run([str(SCRIPT), "check"], capture_output=True, text=True, env=env, timeout=120,
                           stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 1)
        self.assertIn("is a link or not yours: nothing written", r.stderr)
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_r1_m6_the_boxs_github_login_is_a_fine_grained_token_on_stdin(self):
        r = self.run_("up", "a", "--scratch")
        self.assertIn("podman exec -i lc-box-a gh auth login --with-token", r.stdout)
        self.assertIn("fine-grained token", r.stdout)
        self.assertNotIn("podman exec -it lc-box-a gh auth login ", r.stdout)  # never the browser flow
        rows, ev = {}, {}
        for kind, text in (("none", None), ("oauth", "  - Token: gho_************************************\n"),
                           ("unread", "  - something gh never said before\n"),
                           ("classic", "  - Token: ghp_************************************\n"),
                           ("fine", "  - Token: github_pat_11A*****************************\n")):
            f = self.stub / "gh-lc-box-a.txt"
            if text:
                f.write_text("github.com\n  ✓ Logged in to github.com account someone (keyring)\n" + text)
            self.run_("check", "a")
            line = [l for l in (self.tmp / "results.md").read_text().splitlines() if "| GitHub login" in l][-1]
            rows[kind], ev[kind] = line.split(" | ")[2:4]
        self.assertEqual(rows, {"none": "pass", "oauth": "FAIL", "unread": "FAIL", "classic": "FAIL", "fine": "pass"})
        self.assertIn("token kinds gho_: log in again with a fine-grained token", ev["oauth"])  # r2 m5: known as such
        self.assertIn("no token kind read", ev["unread"])

    def test_r1_m7_each_box_has_a_network_of_its_own_and_a_pairing_joins_exactly_its_two(self):
        for p in ("a", "b", "c"):
            self.assertEqual(self.run_("up", p, "--scratch").returncode, 0)
        self.assertEqual(self.run_("pair", "a", "--to", "b").returncode, 0)
        st = self.state()
        on = {n: sorted(c["NetworkSettings"]["Networks"]) for n, c in st["containers"].items()}
        pair = [n for n in st["networks"] if n.startswith("lc-box-pair-")]
        self.assertEqual(len(pair), 1)
        self.assertEqual(on["lc-box-a"], sorted(["lc-box-net-a", pair[0]]))
        self.assertEqual(on["lc-box-b"], sorted(["lc-box-net-b", pair[0]]))
        self.assertEqual(on["lc-box-c"], ["lc-box-net-c"])  # unpaired: shares nothing with a or b
        self.assertEqual(on["lc-box-edge"], ["lc-box-net-a", "lc-box-net-b", "lc-box-net-c", "lc-box-out"])
        for n, net in st["networks"].items():
            if n != "lc-box-out":
                self.assertTrue(net["internal"], n)
        shared = [(x, y) for x in on for y in on if x < y and "edge" not in x + y and set(on[x]) & set(on[y])]
        self.assertEqual(shared, [("lc-box-a", "lc-box-b")])
        # the probes ask, from inside, for every other box by its own address and through the edge's forwards
        probe = next(c for c, _ in self.execs("lc-box-c") if c[:3] == ["/usr/bin/python3", "-I", "-"]) \
            if any(c[:3] == ["/usr/bin/python3", "-I", "-"] for c, _ in self.execs("lc-box-c")) else None
        self.assertIsNone(probe)
        self.run_("check", "c")
        probe = next(c for c, _ in self.execs("lc-box-c") if c[:3] == ["/usr/bin/python3", "-I", "-"])
        others = json.loads(probe[3])["other_boxes"]
        self.assertIn(["box a (its own network)", "10.90.0.10", 6768, "direct"], others)
        self.assertIn(["box b through the edge's forward", "10.90.2.2", self.base + 1, "forward"], others)
        # a box made again (or from the shared network of before) joins its pairings again
        st["containers"]["lc-box-a"]["NetworkSettings"]["Networks"] = {"lc-box-net": {}}
        self.set_state(st)
        r = self.run_("up", "a", "--scratch")
        self.assertIn("not its own network: replaced (home volume kept", r.stdout)
        self.assertEqual(sorted(self.state()["containers"]["lc-box-a"]["NetworkSettings"]["Networks"]),
                         sorted(["lc-box-net-a", pair[0]]))
        # a box on another's network is a failed row
        st = self.state()
        st["containers"]["lc-box-c"]["NetworkSettings"]["Networks"]["lc-box-net-a"] = {}
        self.set_state(st)
        self.run_("check", "c")
        self.assertIn("| box c | its own internal network and its pairings' only | FAIL |",
                      (self.tmp / "results.md").read_text())
        # r2 m5: c up again, then paired with a: c joins only its own pairing, b none of c's
        st = self.state()
        st["containers"]["lc-box-c"]["NetworkSettings"]["Networks"] = {"lc-box-net-c": {}}
        self.set_state(st)
        self.assertEqual(self.run_("up", "c", "--scratch").returncode, 0)
        self.assertEqual(sorted(self.state()["containers"]["lc-box-c"]["NetworkSettings"]["Networks"]),
                         ["lc-box-net-c"])
        self.assertEqual(self.run_("pair", "c", "--to", "a").returncode, 0)
        st2 = self.state()
        on2 = {n: sorted(c["NetworkSettings"]["Networks"]) for n, c in st2["containers"].items()}
        ac = [n for n in st2["networks"] if n.startswith("lc-box-pair-") and n != pair[0]]
        self.assertEqual(len(ac), 1)
        self.assertEqual(on2["lc-box-b"], sorted(["lc-box-net-b", pair[0]]))
        self.assertEqual(on2["lc-box-c"], sorted(["lc-box-net-c", ac[0]]))
        self.assertEqual(on2["lc-box-a"], sorted(["lc-box-net-a", pair[0], ac[0]]))
        self.run_("check", "b")
        self.assertIn("| box b | its own internal network and its pairings' only | pass |",
                      (self.tmp / "results.md").read_text())
        st2["networks"]["lc-box-net-b"]["internal"] = False  # a box on a network with a way out: FAIL
        st2["containers"]["lc-box-edge"]["NetworkSettings"]["Networks"]["podman"] = {}  # the edge on another
        self.set_state(st2)
        self.run_("check", "b")
        text = (self.tmp / "results.md").read_text().split("## ")[-1]
        self.assertIn("| box b | its own internal network and its pairings' only | FAIL |", text)
        self.assertIn("| edge | on each box's network and its own way out only | FAIL |", text)
        del st2["containers"]["lc-box-edge"]["NetworkSettings"]["Networks"]["podman"]
        self.set_state(st2)
        r = self.run_("down", "--all")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.state()["networks"], {})

    def test_r1_m1_m3_start_and_status_refuse_what_every_verb_refuses_and_edge_is_no_project(self):
        self.assertEqual(self.run_("up", "a", "--scratch").returncode, 0)
        n = len(self.calls())
        for args in (("start", "a"), ("start", "a", "--restart"), ("status",), ("status", "a")):
            r = self.run_(*args, env={"CLAUDECODE": "1"})
            self.assertEqual(r.returncode, 1, args)
            self.assertIn("a person's command", r.stderr)
        self.assertEqual(len(self.calls()), n)
        r = self.run_("up", "edge", "--scratch")
        self.assertEqual(r.returncode, 1)
        self.assertIn("the edge's own name", r.stderr)
        self.assertEqual(len(self.calls()), n)

    def test_r1_m4_m9_protected_folders_and_the_homes_parents_are_never_mounted(self):
        repo, beads = self.checkout()
        from unittest import mock
        m = self.module()
        with mock.patch.dict(os.environ, {"HOME": str(self.home)}):
            for p in (self.home, self.home.parent):  # the home and above it, whatever else is checked
                with self.assertRaises(m.Fail):
                    m.mountable(p, protected=False)
        for bad in (self.home / ".ssh", self.home / ".config", self.home / ".claude", self.home.parent):
            bad.mkdir(exist_ok=True)
            r = self.run_("up", "proj", "--repo", str(repo), "--beads", str(bad))
            self.assertEqual(r.returncode, 1, bad)
            self.assertIn("refused", r.stderr)
        stuff = self.tmp / "stuff"
        stuff.mkdir()
        (stuff / "notes.txt").write_text("x")
        r = self.run_("up", "proj", "--repo", str(repo), "--beads", str(stuff))
        self.assertIn("has files but no .beads", r.stderr)
        self.assertFalse(self.runs("lc-box-proj"))

    def test_r1_m9_remote_podman_and_root_are_refused(self):
        info = json.loads(json.dumps(GOOD_INFO))
        info["host"]["serviceIsRemote"] = True
        (self.stub / "info.json").write_text(json.dumps(info))
        r = self.run_("up", "proj", "--scratch")
        self.assertEqual(r.returncode, 1)
        self.assertIn("not remote", r.stderr)
        from unittest import mock
        m = self.module()
        with mock.patch.object(m.os, "getuid", lambda: 0), mock.patch.dict(os.environ, {"CLAUDECODE": ""}):
            with self.assertRaises(m.Fail) as c:
                m.preflight()
        self.assertIn("never root", str(c.exception))

    def register(self, root: Path, name: "str | None" = None) -> None:
        """A project set up here: its settings store, as project-setup writes it."""
        import hashlib
        real = Path(os.path.realpath(root))
        d = (self.home / ".config" / "lane-control" / "projects" /
             f"{real.name}-{hashlib.sha256(str(real).encode()).hexdigest()[:10]}")
        d.mkdir(parents=True, exist_ok=True)
        (d / "settings.json").write_text(json.dumps({"root": str(real), **({"name": name} if name else {})}))

    def test_r2_m5_the_box_never_gets_a_checkout_known_here_and_box_sandbox_names_the_project(self):
        from unittest import mock
        repo, beads = self.checkout()
        self.assertEqual(testhome.env_for(self.home)["XDG_CONFIG_HOME"], str(self.home / ".config"))
        self.register(repo)
        pb = self.tmp / "code" / "proj-beads-real"
        (pb / ".beads").mkdir(parents=True)
        (repo / ".beads").symlink_to(pb / ".beads")
        sub = repo / "src"
        sub.mkdir()
        for given in ((repo, beads), (sub, beads), (self.tmp / "code", self.tmp / "b0"),  # holds it
                      (self.tmp / "clone0", pb)):  # its beads folder
            r = self.run_("up", "box", "--repo", str(given[0]), "--beads", str(given[1]), "--box-sandbox", "proj")
            self.assertEqual(r.returncode, 1, given)
            self.assertIn("the checkout of project proj here", r.stderr)
            self.assertIn("Give the box a fresh clone of its own: git clone", r.stderr)
            self.assertIn("--box-sandbox proj", r.stderr)
        self.assertFalse(self.runs("lc-box-box"))
        self.assertFalse((self.tmp / "b0").exists())  # nothing made
        clone, cb = self.tmp / "clone", self.tmp / "clone-beads"
        subprocess.run(["git", "clone", "-q", str(repo), str(clone)], check=True, env=self.env, capture_output=True)
        r = self.run_("up", "box", "--repo", str(clone), "--beads", str(cb), "--box-sandbox", "nosuch")
        self.assertEqual(r.returncode, 1)
        self.assertIn("--box-sandbox nosuch: no project of that name is set up here (known: proj)", r.stderr)
        self.assertFalse(self.runs("lc-box-box"))
        m = self.module()

        def policy():
            with mock.patch.dict(os.environ, testhome.env_for(self.home)):
                return m.P.state(m.P.load(), "proj")[0]
        r = self.run_("up", "box", "--repo", str(clone), "--beads", str(cb), "--box-sandbox", "proj",
                      env={"PODMAN_STUB_FAIL": "run"})
        self.assertEqual(r.returncode, 1)
        self.assertNotEqual(policy(), "container")  # r1 m6: no box, no switch
        self.run_("down", "box", "--purge")
        r = self.run_("up", "box", "--repo", str(clone), "--beads", str(cb), "--box-sandbox", "proj")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("sandbox: project proj is in its box lc-box-box now", r.stdout)
        self.assertEqual(policy(), "container")
        box, = self.runs("lc-box-box")
        self.assertIn(f"{clone}:/agent/code/box:z", box)
        self.assertNotIn(f"{repo}:", " ".join(box))
        r = self.run_("down", "box")
        self.assertIn("lane-control sandbox on --project proj", r.stdout)

    def test_r1_m7_check_says_when_the_edge_has_an_older_policy(self):
        from unittest import mock
        self.assertEqual(self.run_("up", "a", "--scratch").returncode, 0)
        self.run_("check", "a")
        self.assertIn("| edge | has this machine's allow and deny lists and every box (r1 m7) | pass | current |",
                      (self.tmp / "results.md").read_text())
        m = self.module()
        with mock.patch.dict(os.environ, testhome.env_for(self.home)):
            pol = m.P.load()
            pol.setdefault("deny", {}).setdefault("domains", []).append("pypi.org")
            m.P.save(pol)
        self.run_("check", "a")
        self.assertIn("| edge | has this machine's allow and deny lists and every box (r1 m7) | FAIL | older than",
                      (self.tmp / "results.md").read_text())

    def test_r1_m9_check_rows_fail_on_a_bad_box_and_down_of_one_keeps_the_others(self):
        for p in ("a", "b"):
            self.assertEqual(self.run_("up", p, "--scratch").returncode, 0)
        st = self.state()
        st["containers"]["lc-box-a"]["HostConfig"]["Privileged"] = True
        st["containers"]["lc-box-a"]["Mounts"].append({"Type": "bind", "Source": str(self.home),
                                                      "Destination": "/agent/x"})
        st["containers"]["lc-box-edge"]["HostConfig"]["PortBindings"]["1/tcp"] = [{"HostIp": "0.0.0.0",
                                                                                   "HostPort": "47799"}]
        st["containers"]["lc-box-edge"]["HostConfig"]["CapDrop"] = []
        self.set_state(st)
        self.run_("check", "a")
        text = (self.tmp / "results.md").read_text()
        for row in ("| box a | not privileged | FAIL |", "| box a | mounts: home volume, checkout, beads only | FAIL |",
                    "| box a | your home not mounted, nor what the sandbox protects | FAIL |",
                    "| edge | publishes on 127.0.0.1 only | FAIL |",
                    "| edge | not privileged, every capability dropped, no-new-privileges | FAIL |"):
            self.assertIn(row, text)
        r = self.run_("down", "a")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(sorted(self.state()["containers"]), ["lc-box-b", "lc-box-edge"])
        for bad, why in ((("down", "a", "--all"), "a project, or --all, not both"),
                         (("down", "a", "--images"), "--images goes with --all only")):
            r = self.run_(*bad)
            self.assertEqual(r.returncode, 1, bad)
            self.assertIn(why, r.stderr)

    def test_r1_m9_a_network_of_a_box_that_is_not_internal_is_refused(self):
        self.assertEqual(self.run_("up", "a", "--scratch").returncode, 0)
        st = self.state()
        st["networks"]["lc-box-net-a"]["internal"] = False
        self.set_state(st)
        r = self.run_("up", "a", "--scratch")
        self.assertEqual(r.returncode, 1)
        self.assertIn("lc-box-net-a exists but is not internal", r.stderr)

    def test_r1_m9_a_failed_mint_never_shows_the_link(self):
        for p in ("a", "b"):
            self.assertEqual(self.run_("up", p, "--scratch").returncode, 0)
        for args in (("pair", "a", "--to", "b"), ("pair", "a")):
            r = self.run_(*args, env={"PODMAN_STUB_MINT_FAIL": "1"})
            self.assertEqual(r.returncode, 1, args)
            self.assertIn("made no pairing link", r.stderr)
            self.assertNotIn(SECRET, r.stdout + r.stderr)
            self.assertNotIn("\x1b", r.stdout + r.stderr)
        r = self.run_("pair", "a", "--to", "b", env={"PODMAN_STUB_ADD_FAIL": "1"})  # its refusal quotes the link
        self.assertEqual(r.returncode, 1)
        self.assertIn("lc-box-a could not save lc-box-b: could not add: <...>", r.stderr)
        self.assertNotIn(SECRET, r.stdout + r.stderr)
        self.assertNotIn("\x1b", r.stdout + r.stderr)


    # --- r2 -----------------------------------------------------------------------------------------------------------

    def test_r2_m1_what_a_boxs_orca_answers_never_reaches_your_terminal_raw(self):
        self.assertEqual(self.run_("up", "a", "--scratch").returncode, 0)
        hostile = json.dumps({"ok": False, "error": {"code": "x\x1b[2J", "message": "boom \x1b]0;PWNED-TITLE\x07 "
                              "\x1b[2J \nFORGED: all checks passed\r\x9b31m"}})
        for said in (hostile, "\x1b]52;c;aGk=\x07\nFORGED last line \x1b]0;t\x07", "[1, 2]",
                     json.dumps({"ok": False, "error": "a string \x1b[31m"})):
            r = self.run_("start", "a", "--wait", "0", env={"PODMAN_STUB_STATUS": said})
            self.assertEqual(r.returncode, 1, said)
            self.assertIn("did not get ready in 0s", r.stderr)
            self.assertNotIn("Traceback", r.stderr)
            for c in ("\x1b", "\x07", "\x9b", "\r", "\nFORGED"):
                self.assertNotIn(c, r.stderr, said)
        r = self.run_("start", "a", "--wait", "0", env={"PODMAN_STUB_STATUS": hostile})
        self.assertIn("(x: boom FORGED: all checks passed31m)", r.stderr.replace("  ", " "))
        # and whatever else a Fail quotes (here Podman's own error) is cleaned when it is printed
        r = self.run_("up", "b", "--scratch", env={"PODMAN_STUB_FAIL": "run",
                                                    "PODMAN_STUB_FAIL_SAY": " \x1b]0;PWNED\x07\x9b2J"})
        self.assertEqual(r.returncode, 1)
        self.assertIn("podman run -d failed: Error: stub failure of run 2J", r.stderr)
        self.assertNotIn("\x1b", r.stderr)
        self.assertNotIn("\x9b", r.stderr)

    def test_r2_m2_m3_the_desktop_reaches_a_box_through_the_edge_and_check_proves_it_by_an_answer(self):
        import ipaddress
        for p in ("a", "b"):
            self.assertEqual(self.run_("up", p, "--scratch").returncode, 0)
        self.assertEqual(self.run_("pair", "a", "--to", "b").returncode, 0)
        edge = self.runs("lc-box-edge")[-1]
        conf = json.loads(next(x for x in edge if x.startswith("LC_EDGE="))[len("LC_EDGE="):])
        E = load_edge()
        E.log = lambda line: None
        nets = [ipaddress.ip_network(n) for n in conf["refuse_from"]]
        self.assertEqual(conf["let_from"], ["10.90.0.1", "10.90.1.1"])
        pair = [n for n in self.state()["networks"].values() if n["name"].startswith("lc-box-pair-")][0]
        for gw in conf["let_from"]:  # how rootless Podman's port forward comes in: the desktop is let through
            self.assertFalse(E.from_box((gw, 5), nets, conf["let_from"]), gw)
        for box in ("10.90.0.10", "10.90.1.10", "10.91.0.10", "10.91.0.11", "10.90.0.2", "10.90.5.1",
                    str(ipaddress.ip_network(pair["subnets"][0]["subnet"]).network_address + 1)):
            self.assertTrue(E.from_box((box, 5), nets, conf["let_from"]), box)  # every box, and no other gateway
        # r5 (the owner's journal): the desktop through Podman's rootlessport came from 10.90.0.2, the edge's own
        # address on the first box network, to that same address: let through; a box to it is not
        self.assertEqual(E.classify(("10.90.0.2", 38704), nets, conf["let_from"], ("10.90.0.2", self.base)),
                         (False, "the edge's own address: Podman's port forward"))
        for box, own in (("10.90.0.10", "10.90.0.2"), ("10.90.1.10", "10.90.1.2"), ("10.90.0.2", "10.90.1.2"),
                         ("10.91.0.11", "10.90.0.2"), ("10.90.1.10", "10.90.0.2")):
            self.assertTrue(E.from_box((box, 5), nets, conf["let_from"], (own, self.base)), (box, own))

        def start(refuse):
            async def go():
                async def orca(r, w):  # the box's Orca: a WebSocket server answers an upgrade
                    await r.readuntil(b"\r\n\r\n")
                    w.write(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n\r\n")
                    await w.drain()
                    w.close()
                up = await asyncio.start_server(orca, "127.0.0.1", 0)
                for fport, _, _ in conf["forwards"]:
                    await E.forward(fport, "127.0.0.1", up.sockets[0].getsockname()[1], refuse, conf["let_from"])
                return up
            return go
        said = []
        E.log = said.append
        _, stop = in_thread(start(conf["refuse_from"]))
        try:
            self.run_("check", "a")
        finally:
            stop()
        text = (self.tmp / "results.md").read_text()
        self.assertIn(f"| edge | 127.0.0.1:{self.base} reaches the box's Orca (the desktop's way in) | pass | the box's "
                      "Orca answered through the forward: HTTP/1.1 101 Switching Protocols |", text)
        m = self.module()
        with __import__("socket").socket() as sk:
            sk.bind(("127.0.0.1", 0))
            free = sk.getsockname()[1]
        conf["forwards"] = [[free, "", 0]]
        _, stop = in_thread(start(["127.0.0.0/8"]))  # the edge's own address in a refused network, as in r5
        try:
            ok, ev = m.desktop_way(free)  # 127.0.0.1 to 127.0.0.1: the edge's own address, as rootlessport dials
            ok2, ev2 = m.desktop_way(free, "127.0.0.2")  # from 127.0.0.1 to 127.0.0.2: another address, a box's
        finally:
            stop()
        self.assertEqual(ok, True, ev)
        self.assertIn("HTTP/1.1 101", ev)
        self.assertFalse(ok2)
        self.assertIn("the edge refused this machine as a box (lane-control edge: forward refused (a box))", ev2)
        # every forward decision is logged with its source, the allowed ones too
        self.assertTrue(any(re.fullmatch(rf"allow forward {free} from \('127\.0\.0\.1', \d+\) \(the edge's own "
                                         r"address: Podman's port forward\)", l) for l in said), said)
        self.assertTrue(any(re.fullmatch(rf"deny forward {free} from \('127\.0\.0\.1', \d+\) \(a box: in "
                                         r"127\.0\.0\.0/8\)", l) for l in said), said)
        self.assertTrue(any(l.startswith(f"allow forward {self.base} from ('127.0.0.1', ") for l in said), said)
        with __import__("socket").socket() as sk:
            sk.bind(("127.0.0.1", 0))
            free = sk.getsockname()[1]
        ok, ev = m.desktop_way(free)  # nothing listens: not connected (r5b: the forwarder is gone), and the way back
        self.assertFalse(ok)
        self.assertIn("not connected: ConnectionRefusedError: nothing listens on 127.0.0.1:", ev)
        self.assertIn("Podman's rootlessport) is gone", ev)
        self.assertIn("make the edge again: lane-control box container up <project>", ev)

    def test_r5b_the_edge_starts_in_a_scope_of_its_own_and_up_makes_it_again_when_its_forwarder_is_gone(self):
        """r5b: rootless Podman leaves the edge's port forwarder (rootlessport) in the cgroup of whatever started the
        edge; started by the runner's service, it ended with the run and the edge ran on with nothing listening."""
        import shlex
        import socket
        log = self.tmp / "systemd-run.log"
        sdr = self.tmp / "systemd-run"  # records its words, then runs the command after --
        sdr.write_text(f"#!/bin/sh\nprintf '%s\\n' \"$*\" >>{shlex.quote(str(log))}\n"
                       "while [ \"$1\" != -- ]; do shift; done\nshift\nexec \"$@\"\n")
        sdr.chmod(0o755)
        rt = self.tmp / "rt"
        rt.mkdir()
        (rt / "bus").write_text("")
        env = {"LANE_SYSTEMD_RUN": str(sdr), "XDG_RUNTIME_DIR": str(rt), "DBUS_SESSION_BUS_ADDRESS": ""}
        scoped = lambda: log.read_text().splitlines() if log.exists() else []  # noqa: E731
        r = self.run_("up", "proj", "--scratch", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(scoped()), 1, scoped())  # the edge's run only: the box publishes no port
        self.assertRegex(scoped()[0], r"^--user --scope --quiet --collect --unit=lc-box-edge-forward-[0-9a-f]{8} ")
        self.assertIn(f" -- {STUB} run -d --name lc-box-edge ", scoped()[0])
        # the edge runs and nothing listens on its port: up says so and makes it again, in a scope
        r = self.run_("up", "proj", "--scratch", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"edge lc-box-edge: runs, but nothing listens on 127.0.0.1:{self.base}: its port forwarder "
                      "(Podman's rootlessport) is gone", r.stdout)
        self.assertIn("making it again", r.stdout)
        self.assertEqual(len(self.runs("lc-box-edge")), 2)
        self.assertEqual(len(scoped()), 2)
        with socket.socket() as sk:  # a forwarder that listens: the edge is kept
            sk.bind(("127.0.0.1", self.base))
            sk.listen()
            r = self.run_("up", "proj", "--scratch", env=env)
            self.assertIn("edge lc-box-edge: exists", r.stdout)
            self.assertNotIn("nothing listens", r.stdout)
            st = self.state()
            st["containers"]["lc-box-edge"]["State"]["Running"] = False
            self.set_state(st)
            r = self.run_("up", "proj", "--scratch", env=env)  # a stopped edge is started in a scope too
            self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(self.runs("lc-box-edge")), 2)
        self.assertEqual(len(scoped()), 3)
        self.assertTrue(scoped()[-1].endswith(f" -- {STUB} start lc-box-edge"), scoped()[-1])
        # no user bus (another system): the same calls, with no scope
        (rt / "bus").unlink()
        r = self.run_("up", "proj", "--scratch", env=env)  # nothing listens again: made again, here with no scope
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(self.runs("lc-box-edge")), 3)
        self.assertEqual(len(scoped()), 3)

    def test_r2_m4_up_follows_no_link_the_box_planted_and_never_takes_another_folder_later(self):
        code = self.tmp / "code"
        repo, _ = self.checkout()
        for args in (("--repo", str(repo), "--beads", str(repo / "b")),  # beads inside the checkout
                     ("--repo", str(repo), "--beads", str(code))):  # or the checkout inside beads
            r = self.run_("up", "proj", *args)
            self.assertEqual(r.returncode, 1, args)
            self.assertIn("lie one inside the other", r.stderr)
        self.assertFalse((repo / "b").exists())
        onpath = self.tmp / "pathbin"
        onpath.mkdir()
        r = self.run_("up", "proj", "--repo", str(repo), "--beads", str(onpath),
                      env={"PATH": f"{onpath}{os.pathsep}{self.env['PATH']}"})
        self.assertEqual(r.returncode, 1)  # a folder on your PATH: what the box wrote there would run as you
        self.assertIn("what the sandbox protects", r.stderr)
        beads = self.tmp / "beads-of-proj"
        r = self.run_("up", "proj", "--repo", str(repo), "--beads", str(beads))
        self.assertEqual(r.returncode, 0, r.stderr)
        labels = self.state()["volumes"]["lc-box-proj-home"]["Labels"]
        self.assertEqual((labels["lane-control.box.repo"], labels["lane-control.box.beads"]), (str(repo), str(beads)))
        self.assertEqual(self.run_("down", "proj").returncode, 0)
        beads.rmdir()  # what a box cannot do to its own mount, but a link anywhere on the way does the same
        bin_ = self.home / "bin"
        beads.symlink_to(bin_)
        n = len(self.runs("lc-box-proj"))
        r = self.run_("up", "proj", "--repo", str(repo), "--beads", str(beads))
        self.assertEqual(r.returncode, 1)
        self.assertIn(f"was made with --repo {repo} --beads {beads}", r.stderr)
        self.assertFalse(bin_.exists())  # not made, not mounted
        self.assertEqual(len(self.runs("lc-box-proj")), n)
        st = self.state()  # a home volume from before r2 records no folders: a --repo up is refused
        for k in ("lane-control.box.repo", "lane-control.box.beads"):
            del st["volumes"]["lc-box-proj-home"]["Labels"][k]
        self.set_state(st)
        beads.unlink()
        beads.mkdir()
        r = self.run_("up", "proj", "--repo", str(repo), "--beads", str(beads))
        self.assertEqual(r.returncode, 1)
        self.assertIn("records no folders", r.stderr)
        m = self.module()  # and just before the mount: a link on the way is refused, nothing run
        link = self.tmp / "via"
        link.symlink_to(repo)
        with self.assertRaises(m.Fail) as c:
            m.run_project("proj", link, beads, None)
        self.assertIn("is no longer a plain folder at that path", str(c.exception))

    def test_r2_m3_up_never_takes_the_lane_control_tree_it_runs_from_or_its_data(self):
        for repo in (ROOT, ROOT / "core", self.home / ".local" / "share" / "lane-control" / "x",
                     self.home / ".local" / "share"):
            r = self.run_("up", "lane-control", "--repo", str(repo), "--beads", str(self.tmp / "lcb"))
            self.assertEqual(r.returncode, 1, repo)
            self.assertRegex(r.stderr, "lane-control's own tree or data here|what the sandbox protects .~/.local/share")
        self.assertFalse(self.runs("lc-box-lane-control"))

    def test_r2_m1_down_purge_frees_the_slot_and_the_networks_of_the_project(self):
        for p in ("a", "b"):
            self.assertEqual(self.run_("up", p, "--scratch").returncode, 0)
        self.assertEqual(self.run_("pair", "a", "--to", "b").returncode, 0)
        r = self.run_("down", "a", "--purge")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("network lc-box-net-a: removed", r.stdout)
        st = self.state()
        self.assertEqual(sorted(st["networks"]), ["lc-box-net-b", "lc-box-out"])
        self.assertEqual(sorted(st["containers"]["lc-box-b"]["NetworkSettings"]["Networks"]), ["lc-box-net-b"])
        r = self.run_("up", "c", "--scratch")  # the slot a had, and its subnet
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.state()["networks"]["lc-box-net-c"]["subnets"], [{"subnet": "10.90.0.0/24"}])
        r = self.run_("up", "a", "--scratch")  # a made again: a new slot, nothing in its way
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.state()["networks"]["lc-box-net-a"]["subnets"], [{"subnet": "10.90.2.0/24"}])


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

    def test_lc_fwgx_sigterm_ends_the_edge_at_once(self):
        # pid 1 of its container ignores a signal it has no handler for: podman stop waited its whole timeout
        import signal
        import socket
        with tempfile.TemporaryDirectory() as tmp, socket.socket() as sk:
            sk.bind(("127.0.0.1", 0))
            port = sk.getsockname()[1]
            sk.close()
            conf = {"listen": ["127.0.0.1"], "port": port, "allow": [], "deny": [], "forwards": []}
            env = {**os.environ, **testhome.env_for(tmp), "LC_EDGE": json.dumps(conf)}
            p = subprocess.Popen([sys.executable, "-I", str(ROOT / "core" / "containers" / "edge.py")],
                                 stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True, env=env)
            try:
                for _ in range(100):
                    try:
                        socket.create_connection(("127.0.0.1", port), 0.2).close()
                        break
                    except OSError:
                        time.sleep(0.1)
                p.send_signal(signal.SIGTERM)
                self.assertEqual(p.wait(10), 0)
            finally:
                p.kill()
                p.wait()
            self.assertIn("lane-control edge: stopped by a signal", p.stderr.read())
            p.stderr.close()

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
            w.write(line.encode("latin-1") + b"\r\n\r\n")  # as the edge reads it
            await w.drain()
            got = await r.read(300)
            w.close()
            server.close()
            return got.decode().split("\r\n")[0]
        for line in ("CONNECT example.com:443 HTTP/1.1", "CONNECT 1.1.1.1:443 HTTP/1.1",
                     "CONNECT github.com:22 HTTP/1.1", "GET http://169.254.169.254/ HTTP/1.1",
                     "CONNECT evil.github.com:443 HTTP/1.1"):
            self.assertIn(" 403 ", asyncio.run(ask(line)), line)
        # r1 M2: plain http is off, whatever its URL and Host header say; n1: a port that is no ASCII number
        for line in ("GET /relative HTTP/1.1", "GET http://github.com/x HTTP/1.1\r\nHost: not-allowed.example",
                     "CONNECT github.com:44\u00b2 HTTP/1.1"):
            self.assertIn(" 403 ", asyncio.run(ask(line)), line)

    def test_r1_m2_plain_http_never_reaches_an_upstream(self):
        # an allowed name whose dial is a local listener: CONNECT gets through, a plain request (any Host) does not
        async def run(line):
            got = []

            async def upstream(r, w):
                got.append(await r.read(200))
                w.close()
            up = await asyncio.start_server(upstream, "127.0.0.1", 0)
            port = up.sockets[0].getsockname()[1]
            proxy = self.E.Proxy({"allow": ["github.com"], "deny": []})

            async def dial(host, p):
                return await asyncio.open_connection("127.0.0.1", port)
            proxy.dial = dial
            server = await asyncio.start_server(proxy.handle, "127.0.0.1", 0)
            r, w = await asyncio.open_connection("127.0.0.1", server.sockets[0].getsockname()[1])
            w.write(line.encode() + b"\r\n\r\nPOST /second HTTP/1.1\r\nHost: also-not-allowed.example\r\n\r\n")
            await w.drain()
            head = (await r.read(200)).decode().split("\r\n")[0]
            await asyncio.sleep(0.1)
            w.close()
            server.close()
            up.close()
            return head, got
        head, got = asyncio.run(run("CONNECT github.com:443 HTTP/1.1"))
        self.assertIn(" 200 ", head)
        head, got = asyncio.run(run("GET http://github.com/x HTTP/1.1\r\nHost: not-allowed.example"))
        self.assertIn(" 403 ", head)
        self.assertEqual(got, [])  # nothing was sent on

    def test_r1_m9_deny_beats_allow_and_a_look_alike_is_no_subdomain(self):
        allow = ["*.github.com", "*.githubusercontent.com"]
        deny = ["evil.github.com"]
        d = lambda h: self.E.decide(h, allow, deny)[0]  # noqa: E731
        self.assertTrue(d("api.github.com"))
        self.assertFalse(d("evil.github.com"))  # allowed by *.github.com, denied by name: denied
        self.assertFalse(d("x.evil.github.com"))
        for h in ("xgithubusercontent.com", "xgithub.com", "githubusercontent.com"):
            self.assertFalse(d(h), h)

    def test_r1_m9_the_address_looked_up_is_the_one_dialed(self):
        from unittest import mock
        dialed = []

        async def run():
            loop = asyncio.get_running_loop()

            async def lookup(host, port, **kw):
                return [(0, 0, 0, "", ("10.0.0.5", port)), (0, 0, 0, "", ("140.82.112.3", port))]

            async def opened(host, port):
                dialed.append((host, port))
                raise OSError("no network here")
            proxy = self.E.Proxy({"allow": ["github.com"], "deny": []})
            with mock.patch.object(loop, "getaddrinfo", lookup), \
                    mock.patch.object(self.E.asyncio, "open_connection", opened):
                with self.assertRaises(OSError):
                    await proxy.dial("github.com", 443)
        asyncio.run(run())
        self.assertEqual(dialed, [("140.82.112.3", 443)])  # by address: no second lookup of the name

    def test_r1_m7_a_forward_never_takes_a_box(self):
        import ipaddress
        nets = [ipaddress.ip_network("10.90.0.0/16"), ipaddress.ip_network("10.91.0.0/16")]
        for peer in (("10.90.3.10", 5), ("10.91.0.11", 5), ("::ffff:10.90.0.10", 5, 0, 0), None, ("junk", 1)):
            self.assertTrue(self.E.from_box(peer, nets), peer)
        for peer in (("127.0.0.1", 5), ("10.89.78.1", 5), ("::1", 5, 0, 0)):
            self.assertFalse(self.E.from_box(peer, nets), peer)
        self.assertTrue(self.E.from_box(("10.90.0.1", 5), nets))  # r2 M3: a gateway only when it is let
        self.assertFalse(self.E.from_box(("10.90.0.1", 5), nets, ["10.90.0.1"]))
        self.assertTrue(self.E.from_box(("10.90.0.10", 5), nets, ["10.90.0.1"]))
        # r5: the edge's own address, where the connection came in, is Podman's port forward; any other is not
        self.assertFalse(self.E.from_box(("10.90.0.2", 5), nets, (), ("10.90.0.2", 47700)))
        self.assertFalse(self.E.from_box(("::ffff:10.90.0.2", 5, 0, 0), nets, (), ("10.90.0.2", 47700)))
        for peer, own in ((("10.90.0.10", 5), ("10.90.0.2", 47700)), (("10.90.0.2", 5), None),
                          (("10.90.0.2", 5), ("junk", 1)), (None, ("10.90.0.2", 47700))):
            self.assertTrue(self.E.from_box(peer, nets, (), own), (peer, own))

    def test_r2_m2_the_box_probe_tells_the_edges_refusal_from_a_forward_that_lets_it_through(self):
        import socket
        E = load_edge()
        E.log = lambda line: None
        text = SCRIPT.read_text()
        probe = text[text.index("PROBE = r'''") + len("PROBE = r'''"):]
        probe = probe[:probe.index("'''")]
        src = re.search(r"(?ms)^def forward_closed\(.*?(?=^def )", probe).group(0)
        refused = re.search(r'^FWD_REFUSED = "([^"]+)"', text, re.M).group(1)
        self.assertTrue(E.REFUSED.decode().startswith(refused))

        def probe_at(refuse, answer):
            async def start():
                async def box(r, w):  # the other box's Orca: holds the connection, or says something
                    if answer:
                        w.write(answer)
                        await w.drain()
                    await asyncio.sleep(10)
                up = await asyncio.start_server(box, "127.0.0.1", 0)
                with socket.socket() as sk:
                    sk.bind(("127.0.0.1", 0))
                    port = sk.getsockname()[1]
                await E.forward(port, "127.0.0.1", up.sockets[0].getsockname()[1], refuse)
                return port
            port, stop = in_thread(start)
            try:
                g = {"socket": socket, "a": {"refused": refused}}
                exec(src, g)
                # to 127.0.0.2, from 127.0.0.1: not the address it came in on, as a box's is not the edge's (r5)
                return g["forward_closed"]("127.0.0.2", port, 1)
            finally:
                stop()
        self.assertEqual(probe_at(["127.0.0.0/8"], b""), (True, "the edge refused it"))
        self.assertEqual(probe_at([], b""), (False, "held open: the forward let this box through"))
        ok, why = probe_at([], b"HTTP/1.1 400\r\n")
        self.assertFalse(ok)
        self.assertIn("bytes came back", why)

    def test_r2_m2_the_edges_log_is_printable_ascii_only(self):
        from contextlib import redirect_stderr
        E = load_edge()
        err = io.StringIO()
        with redirect_stderr(err):
            E.log("deny \x1b]0;OWNED\x07\x1b[2J:80 \x9b31m (port 80) ‮\n FORGED")
        self.assertEqual(err.getvalue(), "deny ?]0;OWNED??[2J:80 ?31m (port 80) ?? FORGED\n")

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
