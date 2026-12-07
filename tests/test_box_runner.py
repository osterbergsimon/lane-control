"""core/scripts/box-runner (CTR-1, lc-2h6n; docs/containers.md, "The trial runner"): the systemd user units it
installs and nothing else, the request it takes and every one it refuses, the lock, the whole run's timeout, SIGTERM, and
the new folder each run fetches into. systemctl, git and the run's box-container are stubs here (nothing is installed
in a real user manager, no Podman runs), but for the tests marked real git, which fetch from a local repo in a temp
folder: a replace ref and a smudge filter are not obeyed, and only https is fetched."""
import testhome  # noqa: F401,I001  first: temp HOME and XDG_*, and the watch on the real ones
import fcntl
import hashlib
import importlib.util
import json
import os
import shutil
import signal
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

# The stubs take their orders from <tmp>/stub.json and log beside it: the service gives a run's children only its
# allow list of variables (m4), so an order in the environment would not reach them.
SYSTEMCTL = f"""#!{sys.executable}
import json, os, sys
top = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ctl = json.load(open(os.path.join(top, "stub.json")))
open(os.path.join(top, "systemctl.log"), "a").write(" ".join(sys.argv[1:]) + "\\n")
if sys.argv[2:3] and sys.argv[2] in ctl.get("systemctl_fail", []):
    print("Failed to stop: stub", file=sys.stderr); sys.exit(1)
if "is-enabled" in sys.argv: print("enabled")
elif "is-active" in sys.argv: print(ctl.get("active", "active") if sys.argv[-1].endswith(".path") else "inactive")
"""

# git: ls-remote answers the heads below; init makes a folder with .git; fetch notes what FETCH_HEAD is; checkout lays
# the commit out as a tree whose box-container records each call (its path, its cwd, its argv) and prints check's
# results line; in the installing tree, rev-parse and status answer for a clean checkout
GIT = f"""#!{sys.executable}
import json, os, sys
top = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ctl = json.load(open(os.path.join(top, "stub.json")))
argv = sys.argv[1:]
open(os.path.join(top, "git.log"), "a").write(json.dumps({{"argv": argv, "cwd": os.getcwd(),
    "env": {{k: v for k, v in os.environ.items() if k.startswith(("GIT_", "LANE_", "SSH_")) or k == "PATH"}}}}) + "\\n")
args = [a for i, a in enumerate(argv) if a != "-c" and (i == 0 or argv[i - 1] != "-c")]
where = os.getcwd()
if args[:1] == ["-C"]:
    where, args = args[1], args[2:]
if args[:2] == ["remote", "get-url"]:
    print(ctl.get("origin", "")); sys.exit(0 if ctl.get("origin") else 2)
if args[:1] == ["status"]:
    print(ctl.get("dirty", "")); sys.exit(0)
if args[:3] == ["rev-parse", "--verify", "--quiet"] and args[3] == "HEAD^{{commit}}":
    print("{"d" * 40}"); sys.exit(0)
if args[:1] == ["init"]:
    os.makedirs(os.path.join(args[-1], ".git")); sys.exit(0)
if args[:1] == ["ls-remote"]:
    if ctl.get("ls_fail"): print("fatal: unreachable", file=sys.stderr); sys.exit(128)
    print("{HEAD}\\trefs/heads/osterbergsimon/container-trial\\n{"c" * 40}\\trefs/heads/main"); sys.exit(0)
if args[:1] == ["fetch"]:
    open(os.path.join(where, ".git", "FETCH"), "w").write(ctl.get("moved") or "{HEAD}"); sys.exit(0)
if args[:3] == ["rev-parse", "--verify", "--quiet"]:
    print(open(os.path.join(where, ".git", "FETCH")).read()); sys.exit(0)
if args[:1] == ["checkout"]:
    sha = args[-1]
    if not ctl.get("no_script"):
        d = os.path.join(where, "core", "scripts"); os.makedirs(d, exist_ok=True)
        f = os.path.join(d, "box-container")
        open(f, "w").write(open(os.path.join(top, "box-stub")).read()); os.chmod(f, 0o755)
    open(os.path.join(where, ".git", "HEAD_SHA"), "w").write(sha); sys.exit(0)
if args[:2] == ["rev-parse", "HEAD"]:
    print(open(os.path.join(where, ".git", "HEAD_SHA")).read()); sys.exit(0)
sys.exit(0)
"""

BOX = """import json, os, signal, sys, time
top = os.path.dirname(os.environ["HOME"])
ctl = json.load(open(os.path.join(top, "stub.json")))
argv = sys.argv[1:]
open(os.path.join(top, "box.log"), "a").write(json.dumps({"script": os.path.abspath(__file__), "cwd": os.getcwd(),
    "argv": argv, "pid": os.getpid(), "env": sorted(os.environ)}) + "\\n")
if argv[0] == ctl.get("sleep"):
    if ctl.get("ignore_term"):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    time.sleep(60)
if argv[0] == ctl.get("fail"):
    print("box container: stub failure", file=sys.stderr); sys.exit(3)
if argv[0] == "check":
    if ctl.get("mkdir_done"):
        os.mkdir(ctl["mkdir_done"])
    print("route1 5 send and wake: pass"); print(ctl.get("results", "results: /x/box-results/results.md (0 failed of 178)"))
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
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        for name, text in (("systemctl", SYSTEMCTL), ("git", GIT)):
            (self.bin / name).write_text(text)
            (self.bin / name).chmod(0o755)
        (self.tmp / "box-stub").write_text(BOX)
        self.ctl = {"origin": REMOTE}
        self.stub()
        self.env = {k: v for k, v in os.environ.items() if k not in ("CLAUDECODE", "OPENCODE", "LANE_SRT_INSIDE",
                                                                    "ORCA_TERMINAL_HANDLE", "ORCA_PANE_KEY",
                                                                    "LANE_CONTROL_FRONT_DOOR", "LANE_BOX_RUNNER_TIMEOUT")}
        self.env.update(testhome.env_for(self.home), LANE_SYSTEMCTL=str(self.bin / "systemctl"),
                        LANE_GIT=str(self.bin / "git"))
        self.data = self.home / ".local" / "share" / "lane-control"
        self.results = self.data / "box-results"
        self.queue = self.results / "requests"
        self.units = self.home / ".config" / "systemd" / "user"
        self.mine = self.data / "box-runner"

    def tearDown(self):
        self._tmp.cleanup()

    def stub(self, **orders):
        self.ctl.update(orders)
        (self.tmp / "stub.json").write_text(json.dumps(self.ctl))

    def run_(self, *args, env=None, front=False, script=None, timeout=120):
        argv = [str(FRONT), "box", "container", "runner", *args] if front else \
            [sys.executable, "-I", str(script or RUNNER), *args]
        return subprocess.run(argv, capture_output=True, text=True, env={**self.env, **(env or {})}, timeout=timeout,
                              stdin=subprocess.DEVNULL)

    def install(self, *extra, env=None):
        r = self.run_("install", *extra, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r

    def as_service(self, nnp=False):
        """The installed runner reads this test's /proc/self/status, as the service's own would read 0 (the unit sets
        no NoNewPrivileges), while the test itself may run under an agent's no_new_privs. The one line that differs."""
        status = self.tmp / "status"
        status.write_text(f"Name:\tpython3\nNoNewPrivs:\t{1 if nnp else 0}\n")
        f = self.mine / "runner.py"
        old = 'PROC_STATUS = "/proc/self/status"\n'
        text = f.read_text()
        if old in text:
            f.write_text(text.replace(old, f"PROC_STATUS = {str(status)!r}\n", 1))

    def serve(self, env=None, timeout=120):
        self.as_service()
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

    def git_calls(self):
        f = self.tmp / "git.log"
        return [json.loads(l) for l in f.read_text().splitlines()] if f.exists() else []

    def done(self, rid):
        return dict(l.split("=", 1) for l in (self.results / f"{rid}.done").read_text().splitlines())

    def files(self, top):
        return sorted(str(p.relative_to(top)) for p in Path(top).rglob("*"))

    # --- install and uninstall --------------------------------------------------------------------------------------

    def test_install_writes_only_the_two_units_and_uninstall_takes_them_and_the_runners_folder(self):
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
        self.assertIn("TimeoutStartSec=2880\n", svc)  # the run's 45 minutes and the grace: systemd ends the cgroup
        self.assertNotIn("infinity", svc)
        self.assertNotIn("NoNewPrivileges", svc.split("[Service]")[1])  # newuidmap's setuid bit must work
        # the runner runs its own copy (an agent's worktree is never what the service runs)
        self.assertEqual((self.mine / "runner.py").read_text(), RUNNER.read_text())
        conf = json.loads((self.mine / "config.json").read_text())
        self.assertEqual((conf["projects"], conf["remote"], conf["timeout"]), (["scratch", "scratch2"], REMOTE, 2700))
        self.assertEqual(conf["git"], str(self.bin / "git"))
        self.assertEqual(conf["env"]["HOME"], str(self.home))
        for d in (self.results, self.queue, self.mine):
            self.assertEqual(stat.S_IMODE(os.lstat(d).st_mode), 0o700, d)
        log = (self.tmp / "systemctl.log").read_text().splitlines()
        self.assertEqual(log, ["--user daemon-reload", "--user enable --now lane-control-box-runner.path"])
        self.assertIn("what you give up: code from any pushed branch head of that remote runs as you, with rootless "
                      "Podman", r.stdout)
        self.assertIn("A convenience, not a wall", r.stdout)
        # m8: the copied file's sha256 and the commit it came from
        self.assertIn(f"sha256 {hashlib.sha256(RUNNER.read_bytes()).hexdigest()}, from {ROOT} at {'d' * 40}", r.stdout)
        self.assertIn("default.target.wants", r.stdout)  # N2
        self.assertIn("PATH kept: ", r.stdout)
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
        self.assertTrue((self.results / "results.md").exists())  # results and logs stay
        # m6: a waiting request is refused (it would run at the next install), and what stays is named
        self.assertEqual(os.listdir(self.queue), [])
        self.assertEqual(self.done("left")["exit"], "refused")
        self.assertIn("uninstalled", self.done("left")["why"])
        self.assertIn("left: refused waiting request 'left.req'", r.stdout)
        self.assertIn("box container down --all --purge", r.stdout)
        log = (self.tmp / "systemctl.log").read_text().splitlines()
        self.assertIn("--user disable --now lane-control-box-runner.path", log)
        self.assertIn("--user reset-failed lane-control-box-runner.path lane-control-box-runner.service", log)
        self.assertEqual(log[-1], "--user daemon-reload")

    def test_install_and_uninstall_refuse_an_agent_session_and_a_remote_that_is_no_public_https_url(self):
        for verb in ("install", "uninstall"):
            for var in ("CLAUDECODE", "OPENCODE", "LANE_SRT_INSIDE"):
                r = self.run_(verb, env={var: "1"})
                self.assertEqual(r.returncode, 1, (verb, var))
                self.assertIn(f"`runner {verb}` is the owner's", r.stderr)
        r = self.run_("install", front=True, env={"CLAUDECODE": "1"})  # through the front door and box-container
        self.assertEqual(r.returncode, 1)
        self.assertIn("is the owner's", r.stderr)
        for remote in ("/home/u/code/lane-control", "file:///tmp/x", "../lane-control", "-oProxy=x",
                       "ssh://git@example.invalid/x.git", "git@example.invalid:x.git", "http://example.invalid/x.git",
                       "https://u:secret@example.invalid/x.git", "https://u@example.invalid/x.git",
                       "https://example.invalid/x.git?x=1", "https://example.invalid/x\x1b[2J"):
            r = self.run_("install", f"--remote={remote}")
            self.assertEqual(r.returncode, 1, remote)
            self.assertIn("is not a public https URL", r.stderr)
            self.assertNotIn("\x1b", r.stderr)
            self.assertNotIn("secret", r.stderr)  # N4: a password is never printed back
        self.stub(origin="")
        r = self.run_("install")
        self.assertIn("(none found)", r.stderr)
        self.stub(origin=REMOTE)
        r = self.run_("install", "--projects", "scratch", "scratch")
        self.assertIn("two different projects", r.stderr)
        r = self.run_("install", "--projects", "Bad", "scratch2")
        self.assertIn("is not a project name", r.stderr)
        for t in ("nan", "inf", "-inf", "0", "-5", "abc", "1e9"):  # M3: a time that ends
            r = self.run_("install", env={"LANE_BOX_RUNNER_TIMEOUT": t})
            self.assertEqual(r.returncode, 1, t)
            self.assertIn("the run's time", r.stderr)
        self.stub(dirty=" M core/scripts/box-runner")  # m8: never a tree with changes not committed
        r = self.run_("install")
        self.assertEqual(r.returncode, 1)
        self.assertIn("has changes not committed: install from a clean checkout of the reviewed head", r.stderr)
        self.assertFalse(os.path.lexists(self.units))
        self.assertFalse(os.path.lexists(self.mine))
        self.assertFalse((self.tmp / "systemctl.log").exists())

    def test_uninstall_refuses_a_linked_runner_folder_and_keeps_everything_when_systemctl_fails(self):
        self.install()
        self.stub(systemctl_fail=["stop"])
        r = self.run_("uninstall")
        self.assertEqual(r.returncode, 1)
        self.assertIn("systemctl --user stop lane-control-box-runner.service failed", r.stderr)
        self.assertIn("nothing was removed", r.stderr)
        self.assertTrue((self.mine / "runner.py").exists())
        self.assertEqual(len(os.listdir(self.units)), 2)
        self.stub(systemctl_fail=[])
        os.rename(self.mine, self.tmp / "elsewhere")
        self.mine.symlink_to(self.tmp / "elsewhere")
        r = self.run_("uninstall")
        self.assertEqual(r.returncode, 1)
        self.assertIn("is a link or no folder", r.stderr)
        self.assertTrue((self.tmp / "elsewhere" / "runner.py").exists())
        self.assertEqual(len(os.listdir(self.units)), 2)

    def test_the_serve_of_an_agent_session_or_of_a_runner_not_installed_is_refused(self):
        self.install()
        self.request("r3", self.good())
        r = self.serve(env={"CLAUDECODE": "1"})
        self.assertEqual(r.returncode, 1)
        r = self.run_("serve")  # the tree's own copy: only the installed runner serves
        self.assertEqual(r.returncode, 1)
        self.assertIn("serve is the installed runner's", r.stderr)
        self.assertEqual(self.box_calls(), [])
        self.assertTrue((self.queue / "r3.req").exists())

    def test_under_no_new_privs_serve_runs_no_plan_and_refuses_the_queue(self):
        """2026-12-07: a podman call under no_new_privs started a pause process with one uid map on the owner's host,
        and the runner's first run joined it and stopped at preflight. A serve there runs nothing."""
        self.install()
        self.request("r3", self.good())
        self.request("r4", self.good(label="r4"))
        self.as_service(nnp=True)
        gits = len(self.git_calls())
        r = self.run_("serve", script=self.mine / "runner.py")
        line = ("Podman here would start a broken pause process (no newuidmap under no_new_privs); run it from a plain "
                "terminal or the runner.")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stderr, f"box runner: {line}\n")
        self.assertEqual((self.box_calls(), len(self.git_calls())), ([], gits))  # not even the ls-remote
        self.assertEqual(os.listdir(self.queue), [])  # out of the queue: the path unit does not start it for ever
        for rid in ("r3", "r4"):
            self.assertEqual(self.done(rid), {"exit": "refused", "why": line})
        self.assertIn(f"no run: {line}", (self.results / "runner.log").read_text())
        self.assertNotIn("PROC_STATUS = '/proc", RUNNER.read_text())  # the real runner reads the real one
        self.assertIn('\nPROC_STATUS = "/proc/self/status"\n', RUNNER.read_text())

    # --- the plans --------------------------------------------------------------------------------------------------

    def test_full_runs_the_fixed_commands_from_a_new_folder_at_the_commit_with_gits_config_off(self):
        self.install("--projects", "pa", "pb")
        self.request("r3-full", self.good(label="r3-x"))
        r = self.serve()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        calls = self.box_calls()
        self.assertEqual([c["argv"] for c in calls], [
            ["up", "pa", "--scratch"], ["up", "pb", "--scratch"], ["pair", "pa", "--to", "pb"],
            ["start", "pa", "--restart"], ["start", "pb", "--restart"],
            ["check", "pa", "--peer", "pb", "--label", "r3-x"]])
        scripts = {c["script"] for c in calls}
        self.assertEqual(len(scripts), 1)
        work = Path(scripts.pop()).parent.parent.parent
        self.assertEqual(work.parent, self.mine)
        self.assertTrue(work.name.startswith("run-r3-full."))
        self.assertFalse(os.path.lexists(work))  # M2: the run's folder is removed after
        self.assertTrue(all(c["cwd"] == str(self.mine) for c in calls))
        git = self.git_calls()
        runs = [g for g in git if "-C" not in g["argv"]]  # but install's own looks at this tree
        self.assertEqual([g for g in git if g not in runs and str(ROOT) not in g["argv"]], [])
        for g in runs:
            a = g["argv"]
            for kv in ("core.hooksPath=/dev/null", "core.fsmonitor=false", "core.attributesFile=/dev/null",
                       "protocol.allow=never", "protocol.https.allow=always", "maintenance.auto=false"):
                self.assertIn(kv, a, a)
            self.assertNotIn("protocol.file.allow=always", a)
            e = g["env"]
            self.assertEqual((e["GIT_CONFIG_GLOBAL"], e["GIT_CONFIG_" + "NOSYSTEM"], e["GIT_NO_REPLACE_OBJECTS"],
                              e["GIT_ATTR_NOSYSTEM"], e["GIT_CEILING_DIRECTORIES"], e["GIT_TERMINAL_PROMPT"]),
                             (os.devnull, "1", "1", "1", str(self.mine), "0"))
        verbs = [[a for i, a in enumerate(g["argv"]) if a != "-c" and g["argv"][i - 1] != "-c"][0] for g in runs]
        self.assertEqual(verbs, ["init", "config", "config", "config", "config", "config", "ls-remote", "fetch",
                                 "rev-parse", "checkout", "rev-parse"])
        fetch = runs[verbs.index("fetch")]["argv"]
        self.assertEqual(fetch[-4:], ["--no-tags", "--depth=1", REMOTE, "refs/heads/osterbergsimon/container-trial"])
        self.assertEqual(runs[verbs.index("checkout")]["argv"][-3:], ["--force", "--detach", HEAD])
        d = self.done("r3-full")
        self.assertEqual(d["exit"], "0")
        self.assertEqual(d["results"], "results: /x/box-results/results.md (0 failed of 178)")
        self.assertEqual((d["commit"], d["plan"], d["label"], d["branch"]),
                         (HEAD, "full", "r3-x", "osterbergsimon/container-trial"))
        log = self.results / "run-r3-full.log"
        self.assertEqual(stat.S_IMODE(os.lstat(log).st_mode), 0o600)
        self.assertIn("route1 5 send and wake: pass", log.read_text())
        self.assertIn(f"=== run r3-full: plan full, commit {HEAD}", log.read_text())
        self.assertEqual(os.listdir(self.queue), [])
        self.assertIn("run r3-full: exit 0", (self.results / "runner.log").read_text())
        # a second run starts from a new folder again: nothing of the first carries over
        self.request("r3-again", self.good(plan="check"))
        self.serve()
        self.assertEqual(sum(1 for g in self.git_calls() if "init" in g["argv"]), 2)
        self.assertEqual(self.box_calls()[-1]["argv"], ["check", "pa", "--peer", "pb", "--label", "r3"])
        self.assertEqual(sorted(os.listdir(self.mine)), ["config.json", "lock", "runner.py"])

    def test_a_run_takes_its_environment_from_an_allow_list_and_the_service_reads_no_seam(self):
        self.install()
        self.request("env", self.good(plan="check"))
        hostile = {"LANE_GIT": "/nonexistent/git", "LANE_PODMAN": "/nonexistent/podman", "LANE_BOX_RESULTS": "/x",
                   "LANE_BOX_RUNNER_TIMEOUT": "nan", "GIT_SSH_COMMAND": "touch /x", "SSH_ASKPASS": "/x",
                   "GIT_ASKPASS": "/x", "GIT_CONFIG_COUNT": "1", "GIT_EXEC_PATH": "/x", "PYTHONUSERBASE": "/x",
                   "PYTHONPATH": "/x", "GIT_DIR": "/x", "XDG_RUNTIME_DIR": str(self.tmp / "rt")}
        r = self.serve(env=hostile)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.done("env")["exit"], "0")  # the stub git of config.json ran, not LANE_GIT's
        allowed = {"HOME", "PATH", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME",
                   "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "USER", "LOGNAME",
                   "GIT_TERMINAL_PROMPT", "GIT_NO_REPLACE_OBJECTS", "GIT_ATTR_NOSYSTEM", "GIT_CEILING_DIRECTORIES"}
        box_env = set(self.box_calls()[0]["env"]) - {"LC_CTYPE"}  # python's own locale coercion may add it
        self.assertLessEqual(box_env, allowed)
        self.assertIn("XDG_RUNTIME_DIR", box_env)
        for g in self.git_calls():
            if "-C" not in g["argv"]:
                self.assertEqual({k for k in g["env"] if k.startswith(("LANE_", "SSH_"))}, set())
                self.assertNotIn("GIT_SSH_COMMAND", g["env"])
                self.assertNotIn("GIT_DIR", g["env"])

    def test_full_stops_at_the_first_step_that_fails_and_down_takes_both_without_purge(self):
        self.install()
        self.request("one", self.good())
        self.stub(fail="pair")
        self.serve()
        self.assertEqual([c["argv"][0] for c in self.box_calls()], ["up", "up", "pair"])
        self.assertEqual(self.done("one")["exit"], "3")
        self.assertEqual(self.done("one")["results"], "none")
        self.request("two", self.good(plan="down"))
        self.stub(fail="down")
        self.serve()
        self.assertEqual([c["argv"] for c in self.box_calls()[3:]], [["down", "scratch"], ["down", "scratch2"]])
        self.assertEqual(self.done("two")["exit"], "3")

    def test_one_request_per_start_of_the_service(self):
        self.install()
        self.request("first", self.good(plan="check"))
        self.request("second", self.good(plan="check"))
        self.serve()
        self.assertEqual(len(self.box_calls()), 1)
        self.assertEqual(os.listdir(self.queue), ["second.req"])  # the path unit starts the service again for it
        self.serve()
        self.assertEqual(len(self.box_calls()), 2)
        self.assertEqual(os.listdir(self.queue), [])

    def test_a_commit_that_is_no_branch_head_a_moved_branch_or_no_script_runs_nothing(self):
        self.install()
        self.request("nohead", self.good(commit=OTHER))
        self.serve()
        self.assertEqual(self.box_calls(), [])
        self.assertEqual(self.done("nohead")["exit"], "2")
        self.assertIn(f"refused: {OTHER} is not the head of a branch on {REMOTE}",
                      (self.results / "run-nohead.log").read_text())
        self.assertFalse(any("checkout" in g["argv"] or "fetch" in g["argv"] for g in self.git_calls()))
        self.request("lsfail", self.good())
        self.stub(ls_fail=True)
        self.serve()
        self.assertIn("git ls-remote", (self.results / "run-lsfail.log").read_text())
        self.stub(ls_fail=False, moved=OTHER)
        self.request("moved", self.good())
        self.serve()
        self.assertIn(f"moved to {OTHER} before the fetch", (self.results / "run-moved.log").read_text())
        self.stub(moved="", no_script=True)
        self.request("noscript", self.good())
        self.serve()
        self.assertIn("has no core/scripts/box-container", (self.results / "run-noscript.log").read_text())
        self.assertEqual(self.box_calls(), [])
        for rid in ("lsfail", "moved", "noscript"):
            self.assertEqual(self.done(rid)["exit"], "2", rid)
        self.assertEqual(sorted(os.listdir(self.mine)), ["config.json", "lock", "runner.py"])

    def test_an_edited_config_is_refused_and_empties_the_queue(self):
        self.install()
        good = json.loads((self.mine / "config.json").read_text())
        for what, change in (("path", {"path": f"{self.tmp}:/usr/bin"}), ("projects", {"projects": ["lane-control",
                                                                                                   "lane-control"]}),
                             ("remote", {"remote": "git@example.invalid:x.git"}), ("timeout", {"timeout": "nan"}),
                             ("git", {"git": "git"}), ("env", {"env": {"HOME": "rel"}}),
                             ("its set of keys", {"extra": 1})):
            if what == "path":
                os.chmod(self.tmp, 0o777)  # a folder others can write
            (self.mine / "config.json").write_text(json.dumps({**good, **change}))
            rid = f"cfg-{what.split()[0]}"
            self.request(rid, self.good())
            r = self.serve()
            os.chmod(self.tmp, 0o700)
            self.assertEqual(r.returncode, 1, what)
            self.assertIn(f"config.json: {what} is not of its form", r.stderr)
            self.assertEqual(os.listdir(self.queue), [], what)  # the path unit does not start the service for ever
            self.assertEqual(self.done(rid)["exit"], "refused")
        (self.mine / "config.json").write_text(json.dumps({**good, "timeout": float("inf")}).replace("Infinity", "1e999"))
        self.request("cfg-inf", self.good())
        self.assertEqual(self.serve().returncode, 1)
        self.assertEqual(self.box_calls(), [])

    def test_a_whole_run_has_its_timeout_and_its_process_group_is_stopped(self):
        self.install(env={"LANE_BOX_RUNNER_TIMEOUT": "3"})
        self.assertIn("TimeoutStartSec=183\n", (self.units / "lane-control-box-runner.service").read_text())
        self.request("slow", self.good(plan="full"))
        self.stub(sleep="up")
        t0 = time.monotonic()
        r = self.serve()
        self.assertLess(time.monotonic() - t0, 40)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.done("slow")["exit"], "124")
        self.assertIn("=== timeout: the whole run may take 3s", (self.results / "run-slow.log").read_text())
        self.assertEqual([c["argv"][0] for c in self.box_calls()], ["up"])  # nothing after the time is up

    def test_a_step_that_ignores_sigterm_is_killed(self):
        mod = load_runner()
        p = subprocess.Popen([sys.executable, "-c", "import signal, time; signal.signal(signal.SIGTERM, "
                              "signal.SIG_IGN); print('up', flush=True); time.sleep(60)"], start_new_session=True,
                             stdout=subprocess.PIPE)
        p.stdout.readline()
        with mock.patch.object(mod, "KILL_GRACE", 1):
            t0 = time.monotonic()
            mod.stop_group(p)
        self.assertEqual(p.returncode, -9)
        self.assertLess(time.monotonic() - t0, 10)
        p.stdout.close()

    def test_sigterm_during_a_run_writes_143_and_an_unfinished_log_is_marked_interrupted(self):
        self.install()
        self.request("cut", self.good(plan="full"))
        self.stub(sleep="up")
        self.as_service()
        p = subprocess.Popen([sys.executable, "-I", str(self.mine / "runner.py"), "serve"], env=self.env,
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            for _ in range(300):
                if self.box_calls():
                    break
                time.sleep(0.1)
            pid = self.box_calls()[0]["pid"]
            p.send_signal(signal.SIGTERM)
            out, err = p.communicate(timeout=60)
        finally:
            if p.poll() is None:
                p.kill()
                p.communicate()
        self.assertEqual(p.returncode, 143, err)
        self.assertEqual(self.done("cut")["exit"], "143")
        self.assertIn("=== stopped: SIGTERM", (self.results / "run-cut.log").read_text())
        with self.assertRaises(ProcessLookupError):  # the step's process group went with it
            for _ in range(50):
                os.kill(pid, 0)
                time.sleep(0.1)
        self.assertEqual(sorted(os.listdir(self.mine)), ["config.json", "lock", "runner.py"])
        # a log with no result (SIGKILL, the machine off) is marked at the next start
        fd = os.open(self.results / "run-gone.log", os.O_WRONLY | os.O_CREAT, 0o600)
        os.close(fd)
        self.stub(sleep="")
        self.serve()
        self.assertEqual(self.done("gone")["exit"], "interrupted")
        self.assertEqual(self.done("cut")["exit"], "143")  # a finished one is left as it is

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
            self.assertTrue((self.queue / "queued.req").exists())  # left for the next start
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
        self.serve()
        self.assertEqual(len(self.box_calls()), 1)

    def test_the_results_line_is_read_from_the_open_log_and_a_result_that_cannot_be_written_ends_well(self):
        self.install()
        self.request("swap", self.good(plan="check"))
        done = self.results / "swap.done"
        self.stub(mkdir_done=str(done), results="results: " + "\x1b[2J" + "/x/r.md (0 failed of 1)")
        r = self.serve()
        self.assertEqual(r.returncode, 0, r.stderr)  # m7: no traceback, the queue goes on
        self.assertNotIn("Traceback", r.stderr)
        self.assertTrue(done.is_dir())
        self.assertIn("could not write swap.done", (self.results / "runner.log").read_text())
        self.assertIn("run swap: exit 0; results: /x/r.md (0 failed of 1)", r.stdout)  # cleaned
        self.assertEqual(os.listdir(self.queue), [])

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
            "label-dash": self.good(label="--purge"),  # N1: never an option at the check's argv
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
        odd = ("noext", "UPPER.req", ".hidden.req", "a b.req", "x" * 41 + ".req", "y" * 240 + ".req")
        for name in odd:  # m7: a name too long to take a suffix is still taken out of the queue
            (self.queue / name).write_text(self.good())
            os.chmod(self.queue / name, 0o600)
        r = self.serve()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.box_calls(), [])
        self.assertEqual(os.listdir(self.queue), [])  # every one left the queue: the path unit does not spin
        moved = os.listdir(self.results / "refused")
        self.assertEqual(len(moved), len(bad) + 6 + len(odd))
        self.assertTrue(all(len(m) < 60 for m in moved))
        log = (self.results / "runner.log").read_text()
        for rid in list(bad) + ["nonascii", "open", "group", "link", "hard", "dir"]:
            self.assertEqual(self.done(rid)["exit"], "refused", rid)
            self.assertIn(f"refused '{rid}.req'", log)
        why = {rid: self.done(rid)["why"] for rid in ("extra", "key", "twice", "short", "label-shell", "open", "link",
                                                      "hard", "dir", "big", "nonascii", "cr", "label-dash")}
        self.assertEqual(why["extra"], "4 lines, not 3 (commit=, label=, plan=)")
        self.assertIn("a line that is not commit=, label= or plan=", why["key"])
        self.assertIn("commit= twice", why["twice"])
        self.assertIn("commit= is not of its form", why["short"])
        self.assertIn("label= is not of its form", why["label-shell"])
        self.assertIn("label= is not of its form", why["label-dash"])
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
                    f" commit={HEAD}\nlabel=r3\nplan=check".encode(), f"commit={HEAD}\nlabel=r3\nplan=check ".encode(),
                    f"commit={HEAD}\nlabel=-x\nplan=check".encode()):
            with self.assertRaises(mod.Fail, msg=raw):
                mod.parse(raw)

    def test_the_path_kept_drops_folders_others_can_write_and_folders_in_a_git_work_tree(self):
        mod = load_runner()
        ok, shared, tree = self.tmp / "ok", self.tmp / "shared", self.tmp / "tree"
        for d in (ok, shared, tree / "bin"):
            d.mkdir(parents=True)
        os.chmod(shared, 0o777)
        (tree / ".git").mkdir()
        with mock.patch.dict(os.environ, {"PATH": f"{ok}:{shared}:{tree / 'bin'}:relative:{self.tmp}/missing:{ok}"}):
            path, dropped = mod.kept_path()
        self.assertEqual(path, str(ok))
        self.assertEqual(dropped, [str(shared), str(tree / "bin"), "relative", f"{self.tmp}/missing"])

    def test_the_runners_clean_is_box_containers(self):
        def ctrl(f):
            t = f.read_text()
            return t[t.index("CTRL = re.compile("):].split("\n\n")[0].strip()
        self.assertEqual(ctrl(RUNNER), ctrl(ROOT / "core" / "scripts" / "box-container"))

    # --- real git: what a run's folder obeys -------------------------------------------------------------------------

    def real_git_run(self, mod, plant=None):
        """A Run of `real` (the head of main in a local repo, served as the remote) with real git; plant(work) runs
        after the fetch, as a writer of the runner's folder would. (the box-container it checked out, the run)."""
        git = shutil.which("git")
        if not git:
            self.skipTest("no git here")
        src = self.tmp / "src"
        g = [git, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-C", str(src)]
        env = {**os.environ, **testhome.env_for(self.tmp / "src-home"), **testhome.git_env()}  # not the run's home
        sh = lambda *a: subprocess.run([*g, *a], check=True, capture_output=True, text=True, env=env).stdout.strip()
        subprocess.run([git, "init", "-q", "-b", "main", str(src)], check=True, env=env)
        (src / "core" / "scripts").mkdir(parents=True)
        (src / "core" / "scripts" / "box-container").write_text("real\n")
        (src / ".gitattributes").write_text("* filter=x\n")
        sh("add", "-A")
        sh("commit", "-qm", "real")
        real = sh("rev-parse", "HEAD")
        sh("checkout", "-qb", "fake")
        (src / "core" / "scripts" / "box-container").write_text("fake\n")
        sh("commit", "-qam", "fake")
        fake = sh("rev-parse", "HEAD")
        sh("checkout", "-q", "main")
        conf = {"projects": ["scratch", "scratch2"], "remote": str(src), "path": os.environ["PATH"], "git": git,
                "python": sys.executable, "env": testhome.env_for(self.home), "timeout": 120}
        for d in (self.results, self.mine):
            d.mkdir(parents=True, exist_ok=True)
        orig = mod.Run.git

        def spy(run, *args, **kw):
            out = orig(run, *args, **kw)
            if "fetch" in args and plant:
                plant(run.work, src, real, fake, env)
            return out
        with mock.patch.dict(os.environ, testhome.env_for(self.home)), \
                mock.patch.object(mod, "PROTOCOLS", ("https", "file")), mock.patch.object(mod.Run, "git", spy):
            run = mod.Run("real-git", {"commit": real, "label": "r3", "plan": "check"}, conf)
            try:
                script = run.checkout()
                got = script.read_text() if script else (self.results / "run-real-git.log").read_text()
            finally:
                work = run.work
                run.close()
        self.assertFalse(os.path.lexists(work))  # removed after
        return got, work

    def test_real_git_a_replace_ref_in_the_runs_folder_is_not_obeyed(self):
        def plant(work, src, real, fake, env):
            subprocess.run(["git", "-C", str(work), "fetch", "-q", "--no-write-fetch-head", str(src),
                            "fake:refs/planted"], check=True, env=env)
            subprocess.run(["git", "-C", str(work), "update-ref", f"refs/replace/{real}", fake], check=True, env=env)
            shown = subprocess.run(["git", "-C", str(work), "cat-file", "-p", f"{real}:core/scripts/box-container"],
                                   capture_output=True, text=True, env=env).stdout
            self.assertEqual(shown, "fake\n")  # the plant works for a git that obeys replace refs
        got, _ = self.real_git_run(load_runner(), plant)
        self.assertEqual(got, "real\n")

    def test_real_git_a_smudge_filter_in_your_git_config_does_not_run(self):
        marker = self.tmp / "smudged"
        smudge = self.tmp / "smudge.sh"
        smudge.write_text(f"#!/bin/sh\ntouch {marker}\ncat\n")
        smudge.chmod(0o755)
        (self.home / ".gitconfig").write_text(f'[filter "x"]\n\tsmudge = {smudge}\n\tclean = cat\n')
        attrs = self.home / ".config" / "git" / "attributes"
        attrs.parent.mkdir(parents=True)
        attrs.write_text("* filter=x\n")
        got, _ = self.real_git_run(load_runner())
        self.assertEqual(got, "real\n")
        self.assertFalse(marker.exists())
        # the same home makes a plain git clone run it: the filter was live
        env = {**os.environ, **testhome.env_for(self.home), **testhome.git_env()}
        subprocess.run(["git", "clone", "-q", str(self.tmp / "src"), str(self.tmp / "plain")], check=True, env=env,
                       capture_output=True)
        self.assertTrue(marker.exists())

    def test_real_git_only_https_is_fetched(self):
        mod = load_runner()
        git = shutil.which("git") or self.skipTest("no git here")
        (self.tmp / "src").mkdir()
        subprocess.run([git, "init", "-q", str(self.tmp / "src")], check=True)
        conf = {"projects": ["scratch", "scratch2"], "remote": str(self.tmp / "src"), "path": os.environ["PATH"],
                "git": git, "python": sys.executable, "env": testhome.env_for(self.home), "timeout": 60}
        for d in (self.results, self.mine):
            d.mkdir(parents=True, exist_ok=True)
        with mock.patch.dict(os.environ, testhome.env_for(self.home)):
            run = mod.Run("file", {"commit": HEAD, "label": "r3", "plan": "check"}, conf)
            try:
                self.assertIsNone(run.checkout())
            finally:
                run.close()
        self.assertIn("transport 'file' not allowed", (self.results / "run-file.log").read_text())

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
                     (HEAD, "--label=-x", "--plan", "full"),
                     (HEAD, "--label", "r3", "--plan", "full", "--id", "Bad Id")):
            self.assertEqual(self.run_("request", *args).returncode, 1, args)
        r = self.run_("status", front=True)
        self.assertIn("lane-control-box-runner.path enabled, active", r.stdout)
        self.assertIn("projects: scratch and scratch2", r.stdout)
        self.assertIn("queued: 'r3-one.req'", r.stdout)
        self.serve()
        r = self.run_("status")
        self.assertIn("queued: none", r.stdout)
        self.assertIn("r3-one.done: exit=0 results=results: /x/box-results/results.md (0 failed of 178)", r.stdout)
        self.stub(active="failed")
        r = self.run_("status")
        self.assertIn("a unit has failed", r.stdout)
        self.assertIn("systemctl --user reset-failed lane-control-box-runner.path", r.stdout)

    def test_status_prints_hostile_names_and_results_cleaned_and_follows_no_link(self):
        self.install()
        secret = self.tmp / "secret"
        secret.write_text("the secret text\n")
        (self.queue / "x\x1b]0;title\x07\nrunner: not installed.req").write_text("x")
        os.close(os.open(os.fsencode(self.queue) + b"/\xff\xfe.req", os.O_WRONLY | os.O_CREAT, 0o600))
        (self.results / "forged.done").write_text("exit=0\x1b[2J\nresults=results: forged\n")
        (self.results / "dangling.done").symlink_to(self.tmp / "nothing")
        (self.results / "linked.done").symlink_to(secret)
        (self.results / "big.done").write_text("x" * 10000)
        r = self.run_("status")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertNotIn("\x1b", r.stdout)
        self.assertNotIn("\x07", r.stdout)
        self.assertNotIn("\nrunner: not installed", r.stdout)
        self.assertIn("forged.done: exit=0 results=results: forged", r.stdout)
        self.assertNotIn("the secret text", r.stdout)
        self.assertIn("big.done: (not a plain file of yours, or too big)", r.stdout)
        self.assertIn("\\udcff\\udcfe.req", r.stdout)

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
