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


def load_probe():
    loader = importlib.machinery.SourceFileLoader("sandbox_probe", str(PROBE))
    spec = importlib.util.spec_from_loader("sandbox_probe", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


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
                    "LANE_NIX_STORE": str(self.store), "LANE_SRT_SYSTEM": "Linux"}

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
        self.assertIn("bwrap must be on PATH", r.stdout)
        self.assertIn("sandbox launch: skipped", r.stdout)
        self.assertIn("sandbox: not ready (nothing was changed)", r.stdout)
        self.assertEqual(list(self.home.iterdir()), [])  # read only: nothing under HOME

    def test_each_distro_gets_its_own_line_for_every_missing_tool(self):
        self.tools("node", "npm")
        for ident, like, want in (("ubuntu", "debian", "sudo apt install bubblewrap"),
                                  ("fedora", "", "sudo dnf install bubblewrap"),
                                  ("arch", "", "sudo pacman -S bubblewrap"),
                                  ("gentoo", "", "install bubblewrap with your package manager")):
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
            got = mod.readiness(self.tmp / "work", lambda t: None, probes=lambda runner, p: rows)
            self.assertTrue(got["ready"], got)
            self.assertEqual([s["state"] for s in got["steps"]][-3:], ["ok", "ok", "ok"])  # srt, launch, probes
            rows.append(S.row("c9", "c", "hooks are write-denied", "fail", "HOOK writable"))
            got = mod.readiness(self.tmp / "work2", lambda t: None, probes=lambda runner, p: rows)
        self.assertFalse(got["ready"])
        probes = got["steps"][-1]
        self.assertEqual(probes["state"], "fail")
        self.assertIn("1 of 2 pass; c9 fail: hooks are write-denied (HOOK writable)", probes["detail"])
        self.assertIn("do not turn the sandbox on", probes["fix"])

    def test_never_runs_as_root(self):
        mod = load_probe()
        with mock.patch.object(os, "geteuid", return_value=0), mock.patch("sys.stderr", io.StringIO()):
            self.assertEqual(mod.main(["check"]), 2)


class PinAndPolicyTests(unittest.TestCase):
    def test_the_pin_is_one_exact_version(self):
        self.assertRegex(S.VERSION, r"^\d+\.\d+\.\d+$")
        self.assertEqual(S.PACKAGE, "@anthropic-ai/sandbox-runtime")
        self.assertIn(f'VERSION = "{S.VERSION}"', (ROOT / "core" / "srt.py").read_text())
        self.assertIn(S.VERSION, (ROOT / "docs" / "sandbox.md").read_text())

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
        self.assertEqual(fs["denyWrite"], ["/w/common/hooks", "/w/common/config"])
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
