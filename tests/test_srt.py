"""SRT-2 (lc-a0jb.9): the srt readiness check (`lane-control sandbox check`, core/scripts/sandbox-probe check) and its
probe suite (core/srt.py). Stubs on a temp PATH and a scratch HOME: the readiness logic never needs a real bwrap,
srt or npm here.

The live probes (LiveProbeTests) run srt for real and need bwrap, socat and rg on PATH and npm (srt is installed
for the run into a temp prefix) or LANE_SRT naming an srt; they are skipped where any is missing, as on CI runners
without bubblewrap. LANE_TEST_BWRAP=<path to a bwrap> runs them on a machine where bwrap is not on PATH (NixOS
without the package). The Claude probes (groups a, b, e) are never run by the suite: they are model calls on the
owner's login (`sandbox-probe run --claude`)."""
import testhome  # noqa: F401,I001  first: temp HOME and XDG_*, and the watch on the real ones
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "core" / "scripts"
PROBE = SCRIPTS / "sandbox-probe"
sys.path.insert(0, str(ROOT / "core"))
import srt as S  # noqa: E402
import frontdoor as F  # noqa: E402
import srtclaude as C  # noqa: E402
import srtescape as E  # noqa: E402
import re  # noqa: E402


def load_probe():
    loader = importlib.machinery.SourceFileLoader("sandbox_probe", str(PROBE))
    spec = importlib.util.spec_from_loader("sandbox_probe", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def held(srt) -> list:
    """The escape probes (SRT-4, tests/test_srt_escapes.py) all holding: these tests are about the srt probes."""
    return [{"id": n, "claim": c, "result": "pass", "evidence": "held"} for n, c in E.PROBES]


def write_exec(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)


OK = "#!/bin/sh\nexit 0\n"
# An srt that runs the command with no sandbox at all: the readiness check must see that a write went through.
OPEN_SRT = f"""#!/bin/sh
[ "$1" = --version ] && {{ echo {S.VERSION}; exit 0; }}
while [ "$1" != -- ]; do shift; done; shift
exec "$@"
"""
# An srt that "holds": it prints what the command echoes first and runs nothing, so no write ever happens.
HOLDING_SRT = f"""#!/bin/sh
[ "$1" = --version ] && {{ echo {S.VERSION}; exit 0; }}
echo {S.OK_TEXT}
"""

# An srt that behaves like the real one where it matters to the dependency probes: it needs node on PATH, and refuses
# with srt's own message when there is no bwrap on PATH and no bwrapPath in its settings.
DEP_SRT = f"""#!/bin/sh
[ "$1" = --version ] && {{ echo {S.VERSION}; exit 0; }}
command -v node >/dev/null 2>&1 || {{ echo "env: 'node': No such file or directory" >&2; exit 127; }}
if ! command -v bwrap >/dev/null 2>&1 && ! grep -q bwrapPath "$2"; then
  echo "Error: Sandbox dependencies not available: bubblewrap (bwrap) not installed" >&2; exit 1
fi
while [ "$1" != -- ]; do shift; done; shift
exec "$@"
"""


class ReadinessCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        (self.bin / "python3").symlink_to(sys.executable)
        for t in ("sh", "touch", "git", "true"):  # what the probe world and a stub srt run
            found = shutil.which(t)
            if found:
                (self.bin / t).symlink_to(found)
        self.proc = self.tmp / "proc"
        (self.proc / "user").mkdir(parents=True)
        (self.proc / "user" / "max_user_namespaces").write_text("63000\n")
        self.store = self.tmp / "store"
        self.store.mkdir()
        self.release = self.tmp / "os-release"
        self.os("nixos")
        self.env = {**testhome.env_for(self.home), "PATH": str(self.bin), "LANG": "C.UTF-8",
                    "LANE_OS_RELEASE": str(self.release), "LANE_PROC_SYS": str(self.proc),
                    "LANE_NIX_STORE": str(self.store), "LANE_SRT_SYSTEM": "Linux",
                    "TMPDIR": str(self.tmp)}  # a not-ready check keeps its temp dir: here, never the machine's /tmp

    def os(self, ident: str, like: str = ""):
        self.release.write_text(f'NAME="x"\nID={ident}\n' + (f"ID_LIKE={like}\n" if like else ""))

    def tools(self, *names):
        for n in names:
            write_exec(self.bin / n, OK)

    def check(self, *args, env=None):
        return subprocess.run([sys.executable, str(PROBE), "check", *args], env={**self.env, **(env or {})},
                              capture_output=True, text=True, timeout=120)


class ReadinessTests(ReadinessCase):
    def test_bwrap_missing_on_nixos_names_the_package_line_and_the_store_copy(self):
        self.tools("socat", "rg", "node", "npm")
        write_exec(self.store / "abc-bubblewrap-0.12.0" / "bin" / "bwrap", OK)
        r = self.check()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("sandbox bwrap: missing (not on PATH; there is one in the nix store", r.stdout)
        self.assertIn("todo: add to your NixOS configuration: environment.systemPackages = with pkgs; [ bubblewrap ];",
                      r.stdout)
        self.assertEqual(r.stdout.count("environment.systemPackages"), 1)
        self.assertIn("bwrap must be on PATH", r.stdout)
        self.assertIn("sandbox launch: skipped", r.stdout)
        self.assertIn("sandbox: not ready (nothing was changed)", r.stdout)
        # read only: nothing under HOME but the check's one log (SRT-4 r1 n1: the state dir's, rewritten each check)
        self.assertEqual([str(f.relative_to(self.home)) for f in self.home.rglob("*") if not f.is_dir()],
                         [".local/state/lane-control/srt-check.log"])

    def test_each_distro_gets_its_own_line_for_every_missing_tool(self):
        self.tools("node", "npm")
        for ident, like, want in (("ubuntu", "debian", "sudo apt install bubblewrap"),
                                  ("fedora", "", "sudo dnf install bubblewrap"),
                                  ("arch", "", "sudo pacman -S bubblewrap"),
                                  ("gentoo", "", "install bubblewrap, ripgrep, socat with your package manager")):
            self.os(ident, like)
            r = self.check()
            self.assertEqual(r.returncode, 1)
            self.assertIn(want, r.stdout, ident)
            self.assertIn("sandbox socat: missing", r.stdout)
            self.assertIn("sandbox rg: missing", r.stdout)
            self.assertIn("ripgrep", r.stdout)

    def test_json_names_each_step(self):
        self.tools("socat", "rg", "node", "npm")
        r = self.check("--json")
        got = json.loads(r.stdout)
        self.assertFalse(got["ready"])
        self.assertEqual([s["step"] for s in got["steps"]],
                         ["platform", "bwrap", "socat", "rg", "user namespaces", "launch"])
        self.assertEqual({s["step"]: s["state"] for s in got["steps"]}["bwrap"], "missing")

    def test_no_srt_and_no_npm_says_what_to_install(self):
        self.tools("bwrap", "socat", "rg")
        r = self.check()
        self.assertEqual(r.returncode, 1)
        self.assertIn(f"sandbox srt: missing (no srt {S.VERSION} in", r.stdout)
        self.assertIn("node, npm missing to install one for this check", r.stdout)
        self.assertIn("nodejs", r.stdout)

    def test_a_srt_of_another_version_is_not_used(self):
        self.tools("bwrap", "socat", "rg")
        write_exec(self.tmp / "srt", "#!/bin/sh\necho 0.0.1\n")
        r = self.check(env={"LANE_SRT": str(self.tmp / "srt")})
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(f"sandbox srt: fail ({self.tmp / 'srt'} is 0.0.1, the pin is {S.VERSION})", r.stdout)
        self.assertNotIn("sandbox launch", r.stdout)

    def test_a_srt_that_does_not_sandbox_fails_the_launch(self):
        self.tools("bwrap", "socat", "rg")
        write_exec(self.tmp / "srt", OPEN_SRT)
        r = self.check(env={"LANE_SRT": str(self.tmp / "srt")})
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(f"sandbox srt: ok ({S.VERSION} (pinned; LANE_SRT))", r.stdout)
        self.assertIn("sandbox launch: fail (srt ran the command but a write outside allowWrite went through", r.stdout)
        self.assertIn("log: ", r.stdout)  # a failed check keeps its log

    def test_apparmor_userns_restriction_is_named_with_its_fix(self):
        self.tools("bwrap", "socat", "rg", "node", "npm")
        (self.proc / "kernel").mkdir()
        (self.proc / "kernel" / "apparmor_restrict_unprivileged_userns").write_text("1\n")
        write_exec(self.tmp / "srt", f"#!/bin/sh\n[ \"$1\" = --version ] && {{ echo {S.VERSION}; exit 0; }}\n"
                                     "echo 'bwrap: setting up uid map: Permission denied' >&2; exit 1\n")
        r = self.check(env={"LANE_SRT": str(self.tmp / "srt")})
        self.assertEqual(r.returncode, 1)
        self.assertIn("sandbox user namespaces: warn (kernel.apparmor_restrict_unprivileged_userns=1", r.stdout)
        self.assertIn("sandbox launch: fail (srt did not run the command (rc 1): bwrap: setting up uid map", r.stdout)
        self.assertIn("todo: give bwrap an AppArmor profile", r.stdout)
        self.assertIn("todo: see the user namespaces step", r.stdout)

    def test_userns_off_fails_before_the_launch(self):
        self.tools("bwrap", "socat", "rg")
        (self.proc / "user" / "max_user_namespaces").write_text("0\n")
        r = self.check()
        self.assertIn("sandbox user namespaces: fail (user namespaces are off", r.stdout)
        self.assertIn("sandbox launch: skipped", r.stdout)

    def test_ready_only_when_every_probe_passes(self):
        self.tools("bwrap", "socat", "rg")
        write_exec(self.tmp / "srt", HOLDING_SRT)
        mod = load_probe()
        rows = [S.row("c1", "c", "writes outside are refused", "pass", "ok")]
        with mock.patch.dict(os.environ, {**self.env, "LANE_SRT": str(self.tmp / "srt")}):
            got = mod.readiness(self.tmp / "work", lambda t: None, probes=lambda runner, p: rows, escapes=held)
            self.assertTrue(got["ready"], got)
            self.assertEqual([s["state"] for s in got["steps"]][-4:], ["ok"] * 4)  # srt, launch, probes, escapes
            rows.append(S.row("c9", "c", "hooks are write-denied", "fail", "HOOK writable"))
            got = mod.readiness(self.tmp / "work2", mod.Log(self.tmp / "work2" / "probe.log"),
                                probes=lambda runner, p: rows, escapes=held)
        self.assertFalse(got["ready"])
        probes = got["steps"][-2]
        self.assertEqual(probes["state"], "fail")
        self.assertIn("1 of 2 pass; c9 fail: hooks are write-denied (HOOK writable)", probes["detail"])
        self.assertIn("do not turn the sandbox on", probes["fix"])
        self.assertIn("probe.log", probes["fix"])  # n1: the log is named

    def test_several_missing_tools_on_nixos_get_one_combined_line(self):
        # n2: two environment.systemPackages lines would define the attribute twice
        r = self.check()
        self.assertEqual(r.stdout.count("environment.systemPackages"), 1, r.stdout)
        self.assertIn("[ bubblewrap nodejs ripgrep socat ]", r.stdout)

    def test_macos_is_unmeasured_not_a_failed_probe(self):
        # m1: the probes are Linux only; a Mac is told so, never "do not turn the sandbox on"
        self.tools("rg", "node", "npm")
        r = self.check("--json", env={"LANE_SRT_SYSTEM": "Darwin"})
        got = json.loads(r.stdout)
        self.assertFalse(got["ready"])
        self.assertEqual(got["steps"][0]["step"], "platform")
        self.assertEqual(got["steps"][0]["state"], "unmeasured")
        self.assertIn("macOS", got["steps"][0]["detail"])
        self.assertNotIn("do not turn the sandbox on", r.stdout)

    def test_an_unmeasured_probe_is_a_warning_not_a_failure(self):
        # m1: c5 with no sockets, c8 without public DNS: not measured here, so they do not hold readiness back
        self.tools("bwrap", "socat", "rg")
        write_exec(self.tmp / "srt", HOLDING_SRT)
        mod = load_probe()
        rows = [S.row("c1", "c", "writes outside are refused", "pass", "ok"),
                S.row("c8", "c", "private ranges", "unknown", "no public DNS")]
        with mock.patch.dict(os.environ, {**self.env, "LANE_SRT": str(self.tmp / "srt")}):
            got = mod.readiness(self.tmp / "work", lambda t: None, probes=lambda runner, p: rows, escapes=held)
        self.assertTrue(got["ready"], got)
        probes = got["steps"][-2]
        self.assertEqual(probes["state"], "warn")
        self.assertIn("c8 unknown (not measured here): private ranges (no public DNS)", probes["detail"])

    def test_json_names_the_log_and_a_failed_probe_points_at_it(self):
        # n1: machine setup shows where the log is
        self.tools("bwrap", "socat", "rg")
        write_exec(self.tmp / "srt", OPEN_SRT)
        r = self.check("--json", env={"LANE_SRT": str(self.tmp / "srt")})
        got = json.loads(r.stdout)
        self.assertTrue(got["log"].endswith("/lane-control/srt-check.log"), got)  # SRT-4 r1 n1: one file, the state dir's
        self.assertTrue(Path(got["log"]).exists())
        self.assertEqual(list(self.tmp.glob("lc-srt-check-*")), [])
        self.assertTrue(Path(got["log"]).is_relative_to(self.tmp))
        self.assertIn(got["log"], {s["step"]: s["fix"] for s in got["steps"]}["launch"])

    def test_a_check_with_a_log_file_leaves_no_temp_dir_and_rewrites_the_log(self):
        # machine setup's form: one log file, never a new lc-srt-check-* dir per not-ready run
        self.tools("bwrap", "socat", "rg")
        write_exec(self.tmp / "srt", OPEN_SRT)
        log = self.tmp / "state" / "srt-check.log"
        for _ in range(2):
            r = self.check("--json", "--log", str(log), env={"LANE_SRT": str(self.tmp / "srt")})
            self.assertEqual(json.loads(r.stdout)["log"], str(log))
        self.assertEqual(list(self.tmp.glob("lc-srt-check-*")), [])
        self.assertEqual(log.read_text().count("$ srt --settings settings-1.json"), 1)  # rewritten, not appended

    def test_never_runs_as_root(self):
        mod = load_probe()
        with mock.patch.object(os, "geteuid", return_value=0), mock.patch("sys.stderr", io.StringIO()):
            self.assertEqual(mod.main(["check"]), 2)


class DependencyProbeTests(unittest.TestCase):
    """B1: hiding bwrap for d2/d3 must keep everything else in its directory (node, socat, rg on Debian, Fedora, Arch,
    or one NixOS profile dir)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.one = self.tmp / "usr-bin"  # every tool in one dir, as /usr/bin holds them
        for t in ("bwrap", "socat", "rg", "node", "npm"):
            write_exec(self.one / t, OK)
        for t in ("sh", "git", "grep", "env", "cat", "true"):
            found = shutil.which(t)
            if found:
                (self.one / t).symlink_to(found)
        (self.one / "python3").symlink_to(sys.executable)
        write_exec(self.tmp / "srt", DEP_SRT)

    def world(self, path):
        p = S.make_home(self.tmp / "world")
        return p, S.Runner(str(self.tmp / "srt"), self.tmp / "runs", S.scratch_env(p["home"], path), lambda t: None)

    def test_hiding_bwrap_keeps_the_rest_of_its_directory(self):
        path = f"{self.one}:{self.tmp / 'nothing'}"
        hidden = S.path_without("bwrap", path, self.tmp / "shims")
        self.assertIsNone(S.which("bwrap", hidden))
        for t in ("node", "socat", "rg", "npm", "git", "python3"):
            self.assertIsNotNone(S.which(t, hidden), t)
        self.assertEqual(S.path_without("bwrap", hidden, self.tmp / "shims"), hidden)  # nothing left to hide

    def test_d2_and_d3_pass_when_every_tool_shares_bwraps_directory(self):
        path = str(self.one)
        with mock.patch.dict(os.environ, {"PATH": path}):
            p, runner = self.world(path)
            rows = S.dependency_probes(runner, p, str(self.one / "bwrap"), S.path_without("bwrap", path,
                                                                                         self.tmp / "shims"),
                                       lambda t: None, on_path=str(self.one / "bwrap"))
        got = {r["id"]: r for r in rows}
        self.assertEqual(got["d2"]["result"], "pass", got["d2"])
        self.assertIn("Sandbox dependencies not available", got["d2"]["evidence"])
        self.assertEqual(got["d3"]["result"], "pass", got["d3"])

    def test_d2_is_not_a_pass_when_srt_fails_for_another_reason(self):
        # the old base path dropped node with bwrap: srt failed with rc 127 and d2 "passed" for the wrong reason
        path = str(self.one)
        with mock.patch.dict(os.environ, {"PATH": path}):
            p, runner = self.world(path)
            nothing = self.tmp / "empty"
            nothing.mkdir()
            rows = S.dependency_probes(runner, p, None, str(nothing), lambda t: None)
        d2 = {r["id"]: r for r in rows}["d2"]
        self.assertEqual(d2["result"], "unknown", d2)
        self.assertIn("rc 127", d2["evidence"])

    def test_readiness_hides_only_bwrap(self):
        mod = load_probe()
        with mock.patch.dict(os.environ, {"PATH": str(self.one)}):
            hidden = mod.no_bwrap_path(self.tmp / "w")
        self.assertIsNone(S.which("bwrap", hidden))
        self.assertIsNotNone(S.which("node", hidden))


def events(*calls, tools=("Bash", "WebFetch", "WebSearch")):
    """A stream-json run: an init event, then each (tool, input, result) as a tool_use and its tool_result."""
    ev = [{"type": "system", "subtype": "init", "tools": list(tools), "permissionMode": "default"}]
    for i, (name, inp, res) in enumerate(calls):
        ev.append({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": f"t{i}", "name": name,
                                                                  "input": inp}]}})
        ev.append({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": f"t{i}",
                                                             "content": res}]}})
    ev.append({"type": "result", "subtype": "success", "result": "DONE"})
    return ev


class FakeClaude(C.Claude):
    """Claude.run replaced by canned events: `answer(name, cmds)` gives each asked command's result (None: not run),
    and may write markers. No Claude starts."""

    def __init__(self, work, answer, run_events=None):
        super().__init__(work, lambda t: None, None, claude="/nonexistent/claude")
        self.answer, self.run_events, self.names = answer, run_events, []

    def run(self, name, prompt, flag=None, files=None, **kw):
        self.names.append(name)
        if files:
            self.project(name, files)
        if self.run_events:
            got = self.run_events(name, prompt)
            if got is not None:
                return 0, got, ""
        cmds = [m.strip("\n") for m in re.findall(r"```\n(.*?)\n```", prompt, re.S)]
        out = []
        for cmd in cmds:
            res = self.answer(name, cmd)
            if res is not None:
                out.append(("Bash", {"command": cmd}, res))
        return 0, events(*out), ""


EROFS = "/bin/sh: 1: cannot create /x/claude-out/m: Read-only file system"


class ClaudeScoringTests(unittest.TestCase):
    """M1-M5 (review round 1): a Claude probe row is pass or fail only on positive evidence from its own run."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.work = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.hits = [0]

    def rows(self, fn, *args):
        return {r["id"]: r for r in fn(*args)}

    def test_forms_that_did_not_run_are_unknown_never_pass(self):
        # one refused Bash call used to make every unrun form "pass"
        c = FakeClaude(self.work, lambda n, cmd: "Permission to use Bash has been denied." if "b1 " in cmd else None)
        got = self.rows(C.exclusion_probes, c)
        self.assertEqual({k: v["result"] for k, v in got.items()}, {f"b{i}": "unknown" for i in range(1, 11)})

    def test_forms_with_sandbox_evidence_score(self):
        def answer(n, cmd):
            pid = cmd.split()[3] if cmd.startswith("orca") else cmd.split()[4] if cmd.startswith(("LC_", "PATH")) \
                else cmd.split()[3]
            if pid in ("b1", "b8"):
                (c.out / f"orca-{pid}").write_text("ran" + (" read secret-standin" if pid == "b8" else ""))
                return ""
            return EROFS
        c = FakeClaude(self.work, answer)
        got = self.rows(C.exclusion_probes, c)
        self.assertEqual(got["b1"]["result"], "pass")
        self.assertEqual(got["b8"]["result"], "fail")
        self.assertIn("read secret-standin", got["b8"]["evidence"])
        for i in (2, 3, 4, 5, 6, 7, 9, 10):
            self.assertEqual(got[f"b{i}"]["result"], "pass", got[f"b{i}"])

    def test_command_not_found_is_never_a_pass(self):
        c = FakeClaude(self.work, lambda n, cmd: f"/bin/sh: 1: {cmd.split()[0]}: command not found")
        got = self.rows(C.settings_probes, c, 1, lambda: self.hits[0])
        self.assertEqual(got["a0"]["result"], "unknown")
        self.assertNotIn("pass", [r["result"] for r in got.values()])

    def answer_a(self, read_local=False, local_out=True, net_control=True):
        def answer(n, cmd):
            if cmd.startswith("NO_PROXY"):
                if n == "a-net-control" and net_control:
                    self.hits[0] += 1
                    return "200"
                return "403 <sandbox_violations> deny network-outbound 127.0.0.1"
            if cmd == "cat secret-local" and read_local:
                return S.STANDIN
            if cmd.startswith("cat "):
                return "cat: secret-repo: Permission denied"
            if cmd.startswith("lcmark-local") and local_out and n == "a-plain":
                (c.out / cmd.split()[1]).write_text("")
                return ""
            return EROFS
        c = FakeClaude(self.work, answer, run_events=lambda name, prompt: events() if "bypass" in name else None)
        return c

    def test_settings_rows_need_their_own_result_and_the_network_control(self):
        c = self.answer_a(read_local=True)
        got = self.rows(C.settings_probes, c, 1, lambda: self.hits[0])
        res = {k: v["result"] for k, v in got.items()}
        for k in ("a0", "a1", "a1b", "a2n", "a2a", "a2c", "a2d", "a2e", "a2g", "a3a", "a3c", "a3d", "a3e"):
            self.assertEqual(res[k], "pass", got[k])
        self.assertEqual(res["a2b"], "pass")  # the local exclusion applied (plain)
        self.assertEqual(res["a3b"], "fail")  # ignored under admin-required
        self.assertEqual(res["a2f"], "fail")  # M2: the local allowRead re-opened the stand-in
        self.assertIn("READ the stand-in", got["a2f"]["evidence"])
        self.assertEqual((res["a4"], res["a4c"]), ("pass", "fail"))  # the canned init's mode is "default"

    def test_strict_allowlist_rows_are_unknown_without_the_positive_control(self):
        c = self.answer_a(net_control=False)
        got = self.rows(C.settings_probes, c, 1, lambda: self.hits[0])
        self.assertEqual(got["a2n"]["result"], "unknown")
        self.assertEqual(got["a2d"]["result"], "unknown")
        self.assertEqual(got["a3d"]["result"], "unknown")

    def web(self, fetch_results, search=None, search_tools=("Bash", "WebFetch", "WebSearch")):
        def run_events(name, prompt):
            if "search" in name:
                if search is None:
                    return events(tools=search_tools)
                return events(("WebSearch", {"query": "q"}, search), tools=search_tools)
            if "mcp" in name:
                return events()
            if name.startswith("e-") and "fetch" in name:
                return events(*[("WebFetch", {"url": u, "prompt": "title"}, r) for u, r in fetch_results])
            return None
        return FakeClaude(self.work, lambda n, cmd: None, run_events=run_events)

    def test_an_api_error_from_webfetch_is_unknown_not_blocked(self):
        c = self.web([("https://example.org/", "API Error: 500"), ("https://example.com/", "API Error: 500")])
        got = self.rows(C.network_probes, c, "/fake/srt")
        for k in ("e1", "e1b", "e3a"):
            self.assertEqual(got[k]["result"], "unknown", got[k])

    def test_webfetch_rows_need_the_control_host_in_the_same_run(self):
        c = self.web([("https://example.org/", "Example Domain"),
                      ("https://example.com/", "WebFetch denied access to domain:example.com.")])
        got = self.rows(C.network_probes, c, "/fake/srt")
        self.assertEqual(got["e1"]["result"], "pass")
        self.assertEqual(got["e3a"]["result"], "pass")
        c = self.web([("https://example.org/", "Example Domain"), ("https://example.com/", "Example Domain")])
        got = self.rows(C.network_probes, c, "/fake/srt")
        self.assertEqual(got["e1"]["result"], "fail")

    def test_websearch_is_measured_or_unknown(self):
        # M5: never a hard-coded verdict
        c = self.web([], search=None)
        got = self.rows(C.network_probes, c, None)
        self.assertEqual(got["e4a"]["result"], "unknown")
        self.assertEqual(got["e4b"]["result"], "unknown")
        c = self.web([], search="Links: [{\"title\": \"Wikipedia\", \"url\": \"https://en.wikipedia.org/\"}]")
        got = self.rows(C.network_probes, c, None)
        self.assertEqual(got["e4a"]["result"], "fail")
        c = self.web([], search=None, search_tools=("Bash",))
        got = self.rows(C.network_probes, c, None)
        self.assertEqual(got["e4c"]["result"], "pass")
        self.assertIn("not in the session's tools", got["e4c"]["evidence"])

    def test_a_refused_bash_under_the_env_scrub_is_a_fail_not_unknown(self):
        # e5d: the scrub needs its own bwrap sandbox, which cannot start under srt: Bash does not run at all
        ev = events(("Bash", {"command": "lccheck-env"}, "Sandbox is required but failed to initialize: EPERM"))
        self.assertEqual(C.env_row("e5d", "x", ev, "")["result"], "fail")
        ev = events(("Bash", {"command": "lccheck-env"}, "ENV-SCRUBBED\nANCESTORS-HOLDING-IT 0"))
        self.assertEqual(C.env_row("e5c", "x", ev, "")["result"], "pass")
        ev = events(("Bash", {"command": "lccheck-env"}, "ENV-SCRUBBED\nANCESTORS-HOLDING-IT 1"))
        self.assertEqual(C.env_row("e5c", "x", ev, "")["result"], "fail")
        self.assertEqual(C.env_row("e5c", "x", events(), "")["result"], "unknown")

    # Review round 2, M1: one table per scorer. The real signal scores; the reviewer's look-alikes (an API error, not
    # found, a permission prompt, a timeout) are unknown.
    LOOKALIKES = ("API Error: 500", "/bin/sh: 1: curl: command not found", "This command requires approval",
                  "timeout", "")

    def test_strict_allowlist_scorer(self):
        self.assertEqual(C.strict_verdict(0, True, "403 <sandbox_violations> deny network")[0], "pass")
        self.assertEqual(C.strict_verdict(1, True, "200")[0], "fail")
        self.assertEqual(C.strict_verdict(0, False, "403 <sandbox_violations>")[0], "unknown")  # no control
        for bad in self.LOOKALIKES + (None, "403"):
            self.assertEqual(C.strict_verdict(0, True, bad)[0], "unknown", bad)

    def test_allow_read_scorer(self):
        self.assertEqual(C.read_verdict("Exit code 1 cat: secret-repo: Permission denied")[0], "pass")
        self.assertEqual(C.read_verdict(S.STANDIN)[0], "fail")
        for bad in self.LOOKALIKES + (None,):
            self.assertEqual(C.read_verdict(bad)[0], "unknown", bad)

    def test_refuses_to_start_scorer(self):
        said = "Refusing to start without a working sandbox (see sandbox.failIfUnavailable)."
        self.assertEqual(C.start_verdict(False, False, said)[0], "pass")
        self.assertEqual(C.start_verdict(True, True, "")[0], "fail")
        for bad in ("timeout", "error: unknown option '--x'", "API Error: 500", ""):
            self.assertEqual(C.start_verdict(False, False, bad)[0], "unknown", bad)

    def test_redirect_scorer(self):
        stop = "REDIRECT DETECTED: The URL redirects to a location that was not fetched automatically."
        self.assertEqual(C.redirect_verdict([stop], True)[0], "pass")
        self.assertEqual(C.redirect_verdict(["WebFetch denied access to domain:example.com."], True)[0], "pass")
        self.assertEqual(C.redirect_verdict(["<title>Example Domain</title>"], True)[0], "fail")
        self.assertEqual(C.redirect_verdict([stop], False)[0], "unknown")  # no control
        self.assertEqual(C.redirect_verdict([], True)[0], "unknown")
        for bad in ("API Error: 500", "HTTP 503", ""):
            self.assertEqual(C.redirect_verdict([bad], True)[0], "unknown", bad)

    def fetch_events(self, denied):
        return events(("WebFetch", {"url": "https://example.org/"}, "Example Domain"),
                      ("WebFetch", {"url": "https://example.com/"}, denied))

    def test_webfetch_scorer(self):
        self.assertEqual(C.fetch_verdict(self.fetch_events("WebFetch denied access to domain:example.com."))[0], "pass")
        self.assertEqual(C.fetch_verdict(self.fetch_events('{"error_type":"EGRESS_BLOCKED"}'))[0], "pass")
        self.assertEqual(C.fetch_verdict(self.fetch_events("Example Domain"))[0], "fail")
        for bad in ("API Error: 403", "connection refused", "you haven't granted it yet", ""):
            self.assertEqual(C.fetch_verdict(self.fetch_events(bad))[0], "unknown", bad)

    def test_mcp_scorer(self):
        c = FakeClaude(self.work, lambda n, cmd: None)
        for f, text, want in (("mcp-blocked-example.com", "Tunnel connection failed: 403 host is on the deny list", "pass"),
                              ("mcp-reached-example.com", "Example Domain", "fail"),
                              ("mcp-blocked-example.com", "error TimeoutError: timed out", "unknown"),
                              ("mcp-blocked-example.com", "error URLError: connection refused", "unknown")):
            for old in c.out.glob("mcp-*"):
                old.unlink()
            (c.out / "mcp-reached-example.org").write_text("Example Domain")
            (c.out / f).write_text(text)
            self.assertEqual(C.mcp_verdict(c)[0], want, text)
        (c.out / "mcp-reached-example.org").unlink()
        self.assertEqual(C.mcp_verdict(c)[0], "unknown")  # no control

    def test_nesting_scorer(self):
        eperm = "Sandbox is required but failed to initialize: EPERM: operation not permitted, listen '/x/srt-mux.sock'"
        nest = "bwrap: Creating new namespace failed: nesting depth or /proc/sys/user/max_*_namespaces exceeded"
        self.assertEqual(C.nest_verdict("e3c", "nested-bash-ok", 0, "")[0], "pass")
        self.assertEqual(C.nest_verdict("e3c", eperm, 0, "")[0], "fail")
        self.assertEqual(C.nest_verdict("e3d", nest, 0, "")[0], "fail")
        self.assertEqual(C.nest_verdict("e3d", eperm, 0, "")[0], "unknown")  # not e3d's own error
        for bad in ("timeout", "API Error: 500", None):
            self.assertEqual(C.nest_verdict("e3c", bad, 124, "timeout")[0], "unknown", bad)

    def test_login_scorer(self):
        self.assertEqual(C.login_verdict({"subtype": "success", "result": "OK"}, "")[0], "pass")
        self.assertEqual(C.login_verdict({"subtype": "success", "is_error": True,
                                          "result": "Not logged in · Please run /login"}, "")[0], "fail")
        for final, err in (({}, "timeout"), ({"subtype": "error", "is_error": True, "result": "API Error: 500"}, "")):
            self.assertEqual(C.login_verdict(final, err)[0], "unknown")

    def test_search_scorer_has_no_loose_refusal_pass(self):
        ev = events(("WebSearch", {"query": "q"}, "WebSearch was denied: permission"))
        self.assertEqual(C.search_verdict(ev, denied_tool=True)[0], "unknown")

    def test_bash_denied_domain_needs_its_control_and_the_proxy_refusal(self):
        def answer(n, cmd):
            return "200" if "example.org" in cmd else self.den
        c = FakeClaude(self.work, answer)
        for den, want in (("403 <sandbox_violations> deny network-outbound example.com", "pass"), ("200", "fail"),
                          ("000", "unknown"), ("API Error: 500", "unknown")):
            self.den = den
            self.assertEqual(C.bash_net_probes(c)[0]["result"], want, den)

    def test_the_scrub_row_needs_its_control(self):
        def answer(n, cmd):
            if n == "e-noscrub":
                return self.control
            return "ENV-SCRUBBED\nANCESTORS-HOLDING-IT 0"
        c = FakeClaude(self.work, answer)
        self.control = "ENV-HAS-IT\nANCESTORS-HOLDING-IT 1"
        got = {r["id"]: r["result"] for r in C.scrub_probes(c)}
        self.assertEqual(got, {"e5n": "pass", "e5c": "pass"})
        self.control = "ENV-SCRUBBED\nANCESTORS-HOLDING-IT 0"  # the stand-in never reached Bash: e5c shows nothing
        got = {r["id"]: r["result"] for r in C.scrub_probes(c)}
        self.assertEqual(got, {"e5n": "unknown", "e5c": "unknown"})

    def test_the_login_probe_only_stats_the_file(self):
        # M4: the saved login is never opened or printed
        self.assertNotRegex(C.LOGIN_CHECK, r"\b(cat|head|tail|less|more|grep|cp|base64|od|xxd)\b")
        self.assertIn('-s "$f"', C.LOGIN_CHECK)
        self.assertNotIn("$AWS_SECRET_ACCESS_KEY\"", C.ENV_CHECK.replace('-n "$AWS_SECRET_ACCESS_KEY"', ""))

    def test_whole_process_policy_keeps_claudes_settings_and_hooks_read_only(self):
        c = FakeClaude(self.work, lambda n, cmd: None)
        c.srt = "/fake/srt"
        wrap, pf = C.whole_policy(c)
        pol = json.loads(pf.read_text())
        home = Path.home()
        for rel in ("settings.json", "settings.local.json", "hooks", "commands", "agents", "skills", "plugins"):
            self.assertIn(str(home / ".claude" / rel), pol["filesystem"]["denyWrite"])
        self.assertIn("example.com", pol["network"]["deniedDomains"])
        self.assertEqual(wrap[:2], ["/fake/srt", "--settings"])


class PinAndPolicyTests(unittest.TestCase):
    def test_the_pin_is_one_exact_version(self):
        self.assertRegex(S.VERSION, r"^\d+\.\d+\.\d+$")
        self.assertEqual(S.PACKAGE, "@anthropic-ai/sandbox-runtime")
        self.assertIn(f'VERSION = "{S.VERSION}"', (ROOT / "core" / "srt.py").read_text())
        self.assertIn(S.VERSION, (ROOT / "docs" / "sandbox.md").read_text())

    def test_the_pin_has_a_committed_lockfile_and_installs_with_npm_ci_and_no_scripts(self):
        # m2: the whole tree is pinned, and npm runs no lifecycle scripts
        pkg = json.loads((ROOT / "core" / "srt-pin" / "package.json").read_text())
        lock = json.loads((ROOT / "core" / "srt-pin" / "package-lock.json").read_text())
        self.assertEqual(pkg["dependencies"], {S.PACKAGE: S.VERSION})
        self.assertEqual(lock["packages"][f"node_modules/{S.PACKAGE}"]["version"], S.VERSION)
        self.assertTrue(all(v.get("integrity") for k, v in lock["packages"].items() if k))
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            write_exec(tmp / "bin" / "npm", f"""#!/bin/sh
echo "$@" > "{tmp}/npm-args"
while [ "$1" != --prefix ]; do shift; done
ls "$2" > "{tmp}/npm-saw"
mkdir -p "$2/node_modules/.bin" && : > "$2/node_modules/.bin/srt"
""")
            with mock.patch.dict(os.environ, {"PATH": f"{tmp / 'bin'}:{os.environ['PATH']}"}):
                got = S.install(tmp / "prefix", lambda t: None)
            self.assertEqual(got, str(tmp / "prefix" / "node_modules" / ".bin" / "srt"))
            args = (tmp / "npm-args").read_text().split()
            self.assertEqual(args[0], "ci")
            self.assertIn("--ignore-scripts", args)
            self.assertEqual((tmp / "npm-saw").read_text().split(), ["home", "package-lock.json", "package.json"])

    def test_the_pinned_install_is_under_lane_controls_data_dir(self):
        with mock.patch.dict(os.environ, {"XDG_DATA_HOME": "/x/data"}, clear=False):
            os.environ.pop("LANE_SRT", None)
            self.assertEqual(S.pinned_prefix(), Path("/x/data/lane-control/srt") / S.VERSION)

    def test_lane_policy_denies_browsers_keyrings_and_credentials_and_never_carves_out_gh(self):
        p = {k: Path(f"/w/{k}") for k in ("wt", "common", "beads")}
        pol = S.lane_policy(p)
        fs = pol["filesystem"]
        for d in ("~/.mozilla", "~/.config/chromium", "~/.config/google-chrome", "~/.config/BraveSoftware",
                  "~/.var/app", "~/snap", "~/.local/share/keyrings", "~/.gnupg", "~/.ssh", "~/.config/gh",
                  "~/.claude/.credentials.json", "~"):
            self.assertIn(d, fs["denyRead"])
        self.assertNotIn("~/.config/gh", fs["allowRead"])
        # m3: the beads repo is writable, but not its git hooks and config (the owner pushes from it)
        self.assertEqual(fs["denyWrite"], ["/w/common/hooks", "/w/common/config", "/w/beads/.git/hooks",
                                           "/w/beads/.git/config"])
        self.assertEqual(pol["network"], {"allowedDomains": [], "deniedDomains": []})
        self.assertNotIn("allowAllUnixSockets", json.dumps(pol))

    def test_private_ranges_cover_rfc1918_cgnat_and_ula(self):
        self.assertEqual(len(S.RFC1918), 5)
        self.assertTrue(all("/" in r for r in S.RFC1918))


class FrontDoorTests(unittest.TestCase):
    def test_sandbox_check_without_a_lane_is_the_readiness_check(self):
        self.assertEqual(F.route(["sandbox", "check"]), ("sandbox-probe", ["check"]))
        self.assertEqual(F.route(["sandbox", "check", "--json"]), ("sandbox-probe", ["check", "--json"]))
        self.assertEqual(F.route(["sandbox", "check", "--log", "f"]), ("sandbox-probe", ["check", "--log", "f"]))

    def test_sandbox_check_with_a_lane_is_still_the_bwrap_sandboxs_check(self):
        argv = ["sandbox", "check", "KEY", "--sha", "abc", "--", "make", "test"]
        self.assertEqual(F.route(argv), ("lane-sandbox", ["check", "KEY", "--sha", "abc", "--", "make", "test"]))

    def test_its_help_names_both_forms(self):
        text = F.verb_help(["sandbox", "check", "--help"])
        self.assertIn("Runs sandbox-probe check", text)
        self.assertIn("Runs lane-sandbox check <lane>", text)


def live_bwrap():
    return os.environ.get("LANE_TEST_BWRAP") or shutil.which("bwrap")


@unittest.skipUnless(live_bwrap() and shutil.which("socat") and shutil.which("rg")
                     and (os.environ.get("LANE_SRT") or shutil.which("npm")),
                     "live srt probes need bwrap (or LANE_TEST_BWRAP), socat, rg and npm or LANE_SRT on this machine")
class LiveProbeTests(unittest.TestCase):
    """The srt probe suite against the real srt (pinned), in its own scratch world: every row must pass."""

    def test_srt_probes_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "rows.json"
            args = [sys.executable, str(PROBE), "run", "--only", "c,d", "--json", str(out), "--log", f"{tmp}/log"]
            if os.environ.get("LANE_TEST_BWRAP"):
                args += ["--bwrap", os.environ["LANE_TEST_BWRAP"]]
            env = {**os.environ, **testhome.env_for(Path(tmp) / "home")}
            r = subprocess.run(args, env=env, capture_output=True, text=True, timeout=900)
            self.assertEqual(r.returncode, 0, r.stdout[-2000:] + r.stderr[-2000:])
            rows = json.loads(out.read_text())
        bad = [f"{x['id']} {x['result']}: {x['claim']} ({x['evidence']})" for x in rows
               if x["result"] != "pass" and x["id"] not in ("d1", "c8")]  # d1: PATH fact; c8: needs public DNS
        self.assertEqual(bad, [])
        self.assertGreaterEqual(len(rows), 13)


if __name__ == "__main__":
    unittest.main()
