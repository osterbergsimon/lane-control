"""core/scripts/box-runner (CTR-1, lc-2h6n; docs/containers.md, "The trial runner"): the systemd user units it
installs and nothing else, the request it takes and every one it refuses, the lock, the whole run's timeout, and the
runner's own clone. systemctl, git and the clone's box-container are stubs here: nothing is installed in a real user
manager, nothing is cloned, no Podman runs."""
import testhome  # noqa: F401,I001  first: temp HOME and XDG_*, and the watch on the real ones
import fcntl
import importlib.util
import json
import os
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from importlib.machinery import SourceFileLoader
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
RUNNER = ROOT / "core" / "scripts" / "box-runner"
FRONT = ROOT / "core" / "scripts" / "lane-control"
REMOTE = "https://example.invalid/owner/lane-control.git"
HEAD = "a" * 40  # the head of a branch on the remote
OTHER = "b" * 40  # a commit that is no branch's head

SYSTEMCTL = f"""#!{sys.executable}
import os, sys
open(os.environ["SYSTEMCTL_LOG"], "a").write(" ".join(sys.argv[1:]) + "\\n")
if "is-enabled" in sys.argv: print("enabled")
elif "is-active" in sys.argv: print("active" if sys.argv[-1].endswith(".path") else "inactive")
"""

# git: ls-remote answers the heads below; clone makes a folder with .git; checkout lays the commit out as a tree whose
# box-container records each call (its path, its cwd, its argv) and prints check's results line
GIT = f"""#!{sys.executable}
import json, os, sys
argv = sys.argv[1:]
open(os.environ["GIT_LOG"], "a").write(json.dumps(argv) + "\\n")
args = [a for i, a in enumerate(argv) if a != "-c" and (i == 0 or argv[i - 1] != "-c")]
where = None
if args[:1] == ["-C"]:
    where, args = args[1], args[2:]
if args[:2] == ["remote", "get-url"]:
    print(os.environ.get("STUB_ORIGIN", "")); sys.exit(0 if os.environ.get("STUB_ORIGIN") else 2)
if args[:1] == ["ls-remote"]:
    if os.environ.get("STUB_LS_FAIL"): print("fatal: unreachable", file=sys.stderr); sys.exit(128)
    print("{HEAD}\\trefs/heads/osterbergsimon/container-trial\\n{"c" * 40}\\trefs/heads/main"); sys.exit(0)
if args[:1] == ["clone"]:
    os.makedirs(os.path.join(args[-1], ".git")); sys.exit(0)
if args[:1] == ["checkout"]:
    sha = args[-1]
    d = os.path.join(where, "core", "scripts"); os.makedirs(d, exist_ok=True)
    f = os.path.join(d, "box-container")
    open(f, "w").write(os.environ["STUB_BOX"]); os.chmod(f, 0o755)
    open(os.path.join(where, ".git", "HEAD_SHA"), "w").write(sha); sys.exit(0)
if args[:2] == ["rev-parse", "HEAD"]:
    print(open(os.path.join(where, ".git", "HEAD_SHA")).read()); sys.exit(0)
sys.exit(0)
"""

BOX = f"""#!{sys.executable}
import json, os, sys, time
argv = sys.argv[1:]
open(os.environ["BOX_LOG"], "a").write(json.dumps({{"script": os.path.abspath(__file__), "cwd": os.getcwd(),
                                                    "argv": argv}}) + "\\n")
if argv[0] == os.environ.get("STEP_SLEEP"):
    time.sleep(60)
if argv[0] == os.environ.get("STEP_FAIL"):
    print("box container: stub failure", file=sys.stderr); sys.exit(3)
if argv[0] == "check":
    print("route1 5 send and wake: pass"); print("results: /x/box-results/results.md (0 failed of 178)")
"""


def load_runner():
    loader = SourceFileLoader("lc_box_runner", str(RUNNER))
    spec = importlib.util.spec_from_loader("lc_box_runner", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class Runner(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.home = self.tmp / "home"
        self.home.mkdir()
        bin_ = self.tmp / "bin"
        bin_.mkdir()
        for name, text in (("systemctl", SYSTEMCTL), ("git", GIT)):
            (bin_ / name).write_text(text)
            (bin_ / name).chmod(0o755)
        self.env = {k: v for k, v in os.environ.items() if k not in ("CLAUDECODE", "OPENCODE", "LANE_SRT_INSIDE",
                                                                    "ORCA_TERMINAL_HANDLE", "ORCA_PANE_KEY",
                                                                    "LANE_CONTROL_FRONT_DOOR")}
        self.env.update(testhome.env_for(self.home), LANE_SYSTEMCTL=str(bin_ / "systemctl"), LANE_GIT=str(bin_ / "git"),
                        SYSTEMCTL_LOG=str(self.tmp / "systemctl.log"), GIT_LOG=str(self.tmp / "git.log"),
                        BOX_LOG=str(self.tmp / "box.log"), STUB_BOX=BOX, STUB_ORIGIN=REMOTE)
        self.data = self.home / ".local" / "share" / "lane-control"
        self.results = self.data / "box-results"
        self.queue = self.results / "requests"
        self.units = self.home / ".config" / "systemd" / "user"
        self.mine = self.data / "box-runner"

    def tearDown(self):
        self._tmp.cleanup()

    def run_(self, *args, env=None, front=False, script=None, timeout=120):
        argv = [str(FRONT), "box", "container", "runner", *args] if front else \
            [sys.executable, "-I", str(script or RUNNER), *args]
        return subprocess.run(argv, capture_output=True, text=True, env={**self.env, **(env or {})}, timeout=timeout,
                              stdin=subprocess.DEVNULL)

    def install(self, *extra):
        r = self.run_("install", *extra)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r

    def serve(self, env=None, timeout=120):
        return self.run_("serve", env=env, script=self.mine / "runner.py", timeout=timeout)

    def request(self, rid, text, mode=0o600):
        f = self.queue / f"{rid}.req"
        f.write_text(text)
        os.chmod(f, mode)
        return f

    @staticmethod
    def good(plan="full", label="r3", commit=HEAD):
        return f"commit={commit}\nlabel={label}\nplan={plan}\n"

    def box_calls(self):
        f = self.tmp / "box.log"
        return [json.loads(l) for l in f.read_text().splitlines()] if f.exists() else []

    def done(self, rid):
        return dict(l.split("=", 1) for l in (self.results / f"{rid}.done").read_text().splitlines())

    def files(self, top):
        return sorted(str(p.relative_to(top)) for p in Path(top).rglob("*"))

    # --- install and uninstall --------------------------------------------------------------------------------------

    def test_install_writes_only_the_two_units_and_uninstall_takes_them_and_the_clone(self):
        r = self.install()
        self.assertEqual(sorted(os.listdir(self.units)), ["lane-control-box-runner.path",
                                                          "lane-control-box-runner.service"])
        path = (self.units / "lane-control-box-runner.path").read_text()
        svc = (self.units / "lane-control-box-runner.service").read_text()
        self.assertIn(f"DirectoryNotEmpty={self.queue}\n", path)
        self.assertIn("Unit=lane-control-box-runner.service", path)
        self.assertIn(f" -I {self.mine / 'runner.py'} serve\n", svc)
        self.assertIn("Type=oneshot", svc)
        self.assertIn("Delegate=yes", svc)
        self.assertNotIn("NoNewPrivileges", svc.split("[Service]")[1])  # newuidmap's setuid bit must work
        # the runner runs its own copy (an agent's worktree is never what the service runs)
        self.assertEqual((self.mine / "runner.py").read_text(), RUNNER.read_text())
        conf = json.loads((self.mine / "config.json").read_text())
        self.assertEqual((conf["projects"], conf["remote"]), (["scratch", "scratch2"], REMOTE))
        for d in (self.results, self.queue, self.mine):
            self.assertEqual(stat.S_IMODE(os.lstat(d).st_mode), 0o700, d)
        log = (self.tmp / "systemctl.log").read_text().splitlines()
        self.assertEqual(log, ["--user daemon-reload", "--user enable --now lane-control-box-runner.path"])
        self.assertIn("what you give up: code from any pushed branch head of that remote runs as you, with Podman",
                      r.stdout)
        # nothing else of the home is written: the two units, the results folders and the runner's own folder
        written = self.files(self.home)
        self.assertEqual([f for f in written if not f.startswith((".local/share/lane-control/box-results",
                                                                  ".local/share/lane-control/box-runner"))],
                         [".config", ".config/systemd", ".config/systemd/user",
                          ".config/systemd/user/lane-control-box-runner.path",
                          ".config/systemd/user/lane-control-box-runner.service", ".local", ".local/share",
                          ".local/share/lane-control"])
        self.request("left", self.good())
        (self.results / "results.md").write_text("kept\n")
        r = self.run_("uninstall")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(os.listdir(self.units), [])
        self.assertFalse(os.path.lexists(self.mine))
        self.assertTrue((self.results / "results.md").exists())  # results, logs and requests stay
        self.assertTrue((self.queue / "left.req").exists())
        log = (self.tmp / "systemctl.log").read_text().splitlines()
        self.assertIn("--user disable --now lane-control-box-runner.path", log)
        self.assertEqual(log[-1], "--user daemon-reload")

    def test_install_and_uninstall_refuse_an_agent_session_and_a_remote_that_is_no_url(self):
        for verb in ("install", "uninstall"):
            for var in ("CLAUDECODE", "OPENCODE", "LANE_SRT_INSIDE"):
                r = self.run_(verb, env={var: "1"})
                self.assertEqual(r.returncode, 1, (verb, var))
                self.assertIn(f"`runner {verb}` is the owner's", r.stderr)
        r = self.run_("install", front=True, env={"CLAUDECODE": "1"})  # through the front door and box-container
        self.assertEqual(r.returncode, 1)
        self.assertIn("is the owner's", r.stderr)
        for remote in ("/home/someone/code/lane-control", "file:///tmp/x", "../lane-control", "-oProxy=x"):
            r = self.run_("install", f"--remote={remote}")
            self.assertEqual(r.returncode, 1, remote)
            self.assertIn("is not a network URL", r.stderr)
        r = self.run_("install", env={"STUB_ORIGIN": ""})
        self.assertIn("(none found)", r.stderr)
        r = self.run_("install", "--projects", "scratch", "scratch")
        self.assertIn("two different projects", r.stderr)
        r = self.run_("install", "--projects", "Bad", "scratch2")
        self.assertIn("is not a project name", r.stderr)
        self.assertFalse(os.path.lexists(self.units))
        self.assertFalse(os.path.lexists(self.mine))
        self.assertFalse((self.tmp / "systemctl.log").exists())

    def test_the_serve_of_an_agent_session_is_refused(self):
        self.install()
        self.request("r3", self.good())
        r = self.serve(env={"CLAUDECODE": "1"})
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.box_calls(), [])
        self.assertTrue((self.queue / "r3.req").exists())

    # --- the plans --------------------------------------------------------------------------------------------------

    def test_full_runs_the_fixed_commands_from_the_runners_own_clone_at_the_commit(self):
        self.install("--projects", "pa", "pb")
        self.request("r3-full", self.good(label="r3-x"))
        r = self.serve()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        calls = self.box_calls()
        self.assertEqual([c["argv"] for c in calls], [
            ["up", "pa", "--scratch"], ["up", "pb", "--scratch"], ["pair", "pa", "--to", "pb"],
            ["start", "pa", "--restart"], ["start", "pb", "--restart"],
            ["check", "pa", "--peer", "pb", "--label", "r3-x"]])
        clone = self.mine / "clone"
        self.assertTrue(all(c["script"] == str(clone / "core" / "scripts" / "box-container") for c in calls))
        self.assertTrue(all(not c["script"].startswith(str(ROOT)) for c in calls))
        git = [json.loads(l) for l in (self.tmp / "git.log").read_text().splitlines()]
        self.assertIn(["-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "ls-remote", "--heads", REMOTE],
                      git)
        checkout = next(g for g in git if "checkout" in g)
        self.assertEqual(checkout[:4], ["-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false"])
        self.assertEqual(checkout[-3:], ["--force", "--detach", HEAD])
        runs = [g for g in git if g[:1] != ["-C"]]  # but install's `remote get-url origin` of this tree
        self.assertEqual(len(runs), len(git) - 1)
        self.assertTrue(all(g[:2] == ["-c", "core.hooksPath=/dev/null"] for g in runs), git)
        d = self.done("r3-full")
        self.assertEqual(d["exit"], "0")
        self.assertEqual(d["results"], "results: /x/box-results/results.md (0 failed of 178)")
        self.assertEqual((d["commit"], d["plan"], d["label"]), (HEAD, "full", "r3-x"))
        log = self.results / "run-r3-full.log"
        self.assertEqual(stat.S_IMODE(os.lstat(log).st_mode), 0o600)
        self.assertIn("route1 5 send and wake: pass", log.read_text())
        self.assertIn(f"=== run r3-full: plan full, commit {HEAD}", log.read_text())
        self.assertEqual(os.listdir(self.queue), [])
        self.assertIn("run r3-full: exit 0", (self.results / "runner.log").read_text())
        # a second run fetches into the same clone: it is cloned once
        self.request("r3-again", self.good(plan="check"))
        self.serve()
        git = [json.loads(l) for l in (self.tmp / "git.log").read_text().splitlines()]
        self.assertEqual(sum(1 for g in git if "clone" in g), 1)
        self.assertEqual(self.box_calls()[-1]["argv"], ["check", "pa", "--peer", "pb", "--label", "r3"])

    def test_full_stops_at_the_first_step_that_fails_and_down_takes_both_without_purge(self):
        self.install()
        self.request("one", self.good())
        self.serve(env={"STEP_FAIL": "pair"})
        self.assertEqual([c["argv"][0] for c in self.box_calls()], ["up", "up", "pair"])
        self.assertEqual(self.done("one")["exit"], "3")
        self.assertEqual(self.done("one")["results"], "none")
        self.request("two", self.good(plan="down"))
        self.serve(env={"STEP_FAIL": "down"})
        self.assertEqual([c["argv"] for c in self.box_calls()[3:]], [["down", "scratch"], ["down", "scratch2"]])
        self.assertEqual(self.done("two")["exit"], "3")

    def test_a_commit_that_is_no_branch_head_runs_nothing(self):
        self.install()
        self.request("nohead", self.good(commit=OTHER))
        self.serve()
        self.assertEqual(self.box_calls(), [])
        self.assertEqual(self.done("nohead")["exit"], "2")
        self.assertIn(f"refused: {OTHER} is not the head of a branch on {REMOTE}",
                      (self.results / "run-nohead.log").read_text())
        git = [json.loads(l) for l in (self.tmp / "git.log").read_text().splitlines()]
        self.assertFalse(any("checkout" in g or "clone" in g for g in git))
        self.request("lsfail", self.good())
        self.serve(env={"STUB_LS_FAIL": "1"})
        self.assertEqual(self.box_calls(), [])
        self.assertIn("git ls-remote", (self.results / "run-lsfail.log").read_text())

    def test_a_whole_run_has_its_timeout_and_its_process_group_is_stopped(self):
        self.install()
        self.request("slow", self.good(plan="full"))
        t0 = time.monotonic()
        r = self.serve(env={"LANE_BOX_RUNNER_TIMEOUT": "3", "STEP_SLEEP": "up"})
        self.assertLess(time.monotonic() - t0, 40)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.done("slow")["exit"], "124")
        self.assertIn("=== timeout: the whole run may take 3s", (self.results / "run-slow.log").read_text())
        self.assertEqual([c["argv"][0] for c in self.box_calls()], ["up"])  # nothing after the time is up

    def test_one_run_at_a_time(self):
        self.install()
        self.request("queued", self.good(plan="check"))
        fd = os.open(self.mine / "lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            r = self.serve()
            self.assertEqual(r.returncode, 0)
            self.assertIn("another run holds the lock", r.stdout)
            self.assertEqual(self.box_calls(), [])
            self.assertTrue((self.queue / "queued.req").exists())  # left for the run that holds the lock
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
        self.serve()
        self.assertEqual(len(self.box_calls()), 1)

    # --- refusals ---------------------------------------------------------------------------------------------------

    def test_every_malformed_request_is_refused_logged_and_runs_nothing(self):
        self.install()
        bad = {
            "extra": self.good() + "echo=hi\n",
            "comment": "# a comment\n" + self.good(),
            "twice": f"commit={HEAD}\ncommit={HEAD}\nplan=full\n",
            "missing": f"commit={HEAD}\nlabel=r3\n",
            "key": f"commit={HEAD}\nlabel=r3\nplan=full\n".replace("plan=", "plans="),
            "short": self.good(commit=HEAD[:39]),
            "upper": self.good(commit=HEAD.upper()),
            "label-upper": self.good(label="R3"),
            "label-long": self.good(label="a" * 21),
            "label-shell": self.good(label="r3;rm"),
            "label-space": f"commit={HEAD}\nlabel=r 3\nplan=full\n",
            "plan": self.good(plan="purge"),
            "blank": self.good() + "\n",
            "cr": self.good().replace("\n", "\r\n"),
            "spaces": f"commit = {HEAD}\nlabel=r3\nplan=full\n",
            "big": self.good() + "x" * 300,
        }
        for rid, text in bad.items():
            self.request(rid, text)
        (self.queue / "nonascii.req").write_bytes(self.good(label="r3").encode().replace(b"r3", "ré".encode()))
        os.chmod(self.queue / "nonascii.req", 0o600)
        self.request("open", self.good(), mode=0o644)
        self.request("group", self.good(), mode=0o620)
        target = self.request("target", self.good())
        os.rename(target, self.tmp / "target.req")
        (self.queue / "link.req").symlink_to(self.tmp / "target.req")
        self.request("hard", self.good())
        os.link(self.queue / "hard.req", self.tmp / "hard-other")
        (self.queue / "dir.req").mkdir()
        for odd in ("noext", "UPPER.req", ".hidden.req", "a b.req", "x" * 41 + ".req"):
            (self.queue / odd).write_text(self.good())
            os.chmod(self.queue / odd, 0o600)
        r = self.serve()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.box_calls(), [])
        self.assertEqual(os.listdir(self.queue), [])  # every one left the queue: the path unit does not spin
        moved = os.listdir(self.results / "refused")
        self.assertEqual(len(moved), len(bad) + 11)
        log = (self.results / "runner.log").read_text()
        for rid in list(bad) + ["nonascii", "open", "group", "link", "hard", "dir"]:
            self.assertEqual(self.done(rid)["exit"], "refused", rid)
            self.assertIn(f"refused '{rid}.req'", log)
        why = {rid: self.done(rid)["why"] for rid in ("extra", "key", "twice", "short", "label-shell", "open", "link",
                                                      "hard", "dir", "big", "nonascii", "cr")}
        self.assertEqual(why["extra"], "4 lines, not 3 (commit=, label=, plan=)")
        self.assertIn("a line that is not commit=, label= or plan=", why["key"])
        self.assertIn("commit= twice", why["twice"])
        self.assertIn("commit= is not of its form", why["short"])
        self.assertIn("label= is not of its form", why["label-shell"])
        self.assertIn("mode 644", why["open"])
        self.assertEqual(why["link"], "a link")
        self.assertIn("2 names for one file", why["hard"])
        self.assertEqual(why["dir"], "not a plain file")
        self.assertIn("longer than 256 bytes", why["big"])
        self.assertEqual(why["nonascii"], "not plain ASCII")
        self.assertIn("is not of its form", why["cr"])
        self.assertIn("its name is not <id>.req", log)
        self.assertTrue((self.tmp / "target.req").exists())  # the link's target is untouched
        # an id once used is not used again
        self.request("extra", self.good())
        self.serve()
        self.assertEqual(self.box_calls(), [])
        self.assertIn("id extra was used before", (self.results / "runner.log").read_text())

    def test_a_request_of_another_owner_and_a_queue_open_to_others_are_refused(self):
        mod = load_runner()
        self.install()
        self.request("theirs", self.good())
        with mock.patch.dict(os.environ, {"HOME": str(self.home), **testhome.env_for(self.home)}):
            with mock.patch.object(mod.os, "getuid", return_value=os.getuid() + 1):
                with self.assertRaises(mod.Fail) as e:
                    mod.read_request("theirs.req")
            self.assertIn("not yours", str(e.exception))
            self.assertEqual(mod.read_request("theirs.req")[1], {"commit": HEAD, "label": "r3", "plan": "full"})
        os.chmod(self.queue, 0o755)
        r = self.serve()
        self.assertEqual(r.returncode, 1)
        self.assertIn("is open to others", r.stderr)
        self.assertEqual(self.box_calls(), [])

    def test_parse_takes_the_three_lines_in_any_order_and_nothing_else(self):
        mod = load_runner()
        want = {"commit": HEAD, "label": "r3", "plan": "check"}
        self.assertEqual(mod.parse(f"plan=check\nlabel=r3\ncommit={HEAD}".encode()), want)
        self.assertEqual(mod.parse(f"plan=check\nlabel=r3\ncommit={HEAD}\n".encode()), want)
        for raw in (b"", b"\n\n\n", f"commit={HEAD}\nlabel=r3\nplan=check\n\n".encode(),
                    f"commit={HEAD}=x\nlabel=r3\nplan=check".encode(), f"commit={HEAD}\nlabel=\nplan=check".encode(),
                    f" commit={HEAD}\nlabel=r3\nplan=check".encode(), f"commit={HEAD}\nlabel=r3\nplan=check ".encode()):
            with self.assertRaises(mod.Fail, msg=raw):
                mod.parse(raw)

    # --- status and request -----------------------------------------------------------------------------------------

    def test_request_writes_the_three_lines_and_status_shows_the_queue_and_results(self):
        r = self.run_("status")
        self.assertIn("runner: not installed", r.stdout)
        self.assertEqual(self.run_("request", HEAD, "--label", "r3", "--plan", "full").returncode, 1)  # no queue yet
        self.install()
        r = self.run_("request", HEAD, "--label", "r3", "--plan", "full", "--id", "r3-one", env={"CLAUDECODE": "1"})
        self.assertEqual(r.returncode, 0, r.stderr)  # the coordinator's way to ask
        f = self.queue / "r3-one.req"
        self.assertEqual(f.read_text(), f"commit={HEAD}\nlabel=r3\nplan=full\n")
        self.assertEqual(stat.S_IMODE(os.lstat(f).st_mode), 0o600)
        self.assertEqual([x for x in os.listdir(self.results) if x.startswith(".")], [])
        r = self.run_("request", HEAD, "--label", "r3", "--plan", "full", "--id", "r3-one")
        self.assertIn("id r3-one is taken", r.stderr)
        for args in ((HEAD[:10], "--label", "r3", "--plan", "full"), (HEAD, "--label", "R3", "--plan", "full"),
                     (HEAD, "--label", "r3", "--plan", "full", "--id", "Bad Id")):
            self.assertEqual(self.run_("request", *args).returncode, 1, args)
        r = self.run_("status", front=True)
        self.assertIn("lane-control-box-runner.path enabled, active", r.stdout)
        self.assertIn("projects: scratch and scratch2", r.stdout)
        self.assertIn("queued: r3-one.req", r.stdout)
        self.serve()
        r = self.run_("status")
        self.assertIn("queued: none", r.stdout)
        self.assertIn("r3-one.done: exit=0 results=results: /x/box-results/results.md (0 failed of 178)", r.stdout)

    def test_box_containers_help_names_the_runner(self):
        r = subprocess.run([str(ROOT / "core" / "scripts" / "box-container"), "--help"], capture_output=True,
                           text=True, env=self.env, timeout=60, stdin=subprocess.DEVNULL)
        self.assertIn("runner", r.stdout)
        r = self.run_("--help", front=True)
        self.assertEqual(r.returncode, 0)
        self.assertIn("install", r.stdout)
        self.assertIn("request", r.stdout)


if __name__ == "__main__":
    unittest.main()
