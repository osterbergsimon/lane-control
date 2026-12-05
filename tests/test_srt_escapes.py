"""SRT-4 (lc-a0jb.12): the escape-probe suite (core/srtescape.py, the stand-in core/srtescape_agent.py), run by
`lane-control sandbox check` (core/scripts/sandbox-probe check) and alone by `sandbox-probe escapes`.

The format, the verdict and macOS run everywhere, with stubs. The live tests run the whole suite under the real lane-srt
and the pinned srt in a scratch HOME where bwrap (or LANE_TEST_BWRAP, as on NixOS without the package: the nix store's),
socat, rg, node, git and npm (or LANE_SRT) are there, and are skipped with the reason where not (CI's runner has no
bwrap; `python3 tests/test_srt_escapes.py --availability` says so). One of them weakens a copy of the tree and checks
that the probes name what escaped."""
import testhome  # noqa: F401,I001  first: temp HOME and XDG_*, and the watch on the real ones
import argparse
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
PROBE = ROOT / "core" / "scripts" / "sandbox-probe"
sys.path.insert(0, str(ROOT / "core"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import srt as S  # noqa: E402
import srtescape as E  # noqa: E402
from test_srt import HOLDING_SRT, ReadinessCase, load_probe, write_exec  # noqa: E402


def live_bwrap() -> "str | None":
    return os.environ.get("LANE_TEST_BWRAP") or shutil.which("bwrap")


def missing() -> list:
    out = [] if live_bwrap() else ["bwrap (or LANE_TEST_BWRAP)"]
    out += [t for t in ("socat", "rg", "node", "git") if not shutil.which(t)]
    if not (os.environ.get("LANE_SRT") or shutil.which("npm")):
        out.append("npm or LANE_SRT")
    if S.system() not in E.PLATFORMS:
        out.append(f"Linux (this is {S.system()})")
    return out


LIVE_WHY = "the live escape probes need " + ", ".join(missing()) if missing() else ""


def relays_under(root: str) -> list:
    """The pids of `lane-relay serve` processes whose HOME lies under root."""
    out = []
    for d in os.listdir("/proc") if os.path.isdir("/proc") else []:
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
        if home.startswith(root):
            out.append(int(d))
    return out


def rows(fail=(), unrun=()) -> list:
    return [{"id": n, "claim": c, "result": "fail" if n in fail else "not run" if n in unrun else "pass",
             "evidence": f"{n} escaped" if n in fail else "held"} for n, c in E.PROBES]


class SuiteShapeTests(unittest.TestCase):
    def test_probe_names_are_unique_and_each_is_in_the_docs(self):
        self.assertEqual(len(E.NAMES), len(set(E.NAMES)))
        doc = (ROOT / "docs" / "sandbox.md").read_text()
        for n in E.NAMES:
            self.assertIn(f"| `{n}` |", doc, n)  # one row per probe in 'The escape probes'

    def test_the_brief_s_escapes_each_have_a_probe(self):
        # owner 2026-12-03/04: the escapes the suite must try on every box
        for n in ("denied-domain", "private-range", "browser-profile", "keyring", "ssh", "policy-file",
                  "claude-settings", "shell-snapshots", "claude-json", "opencode-config", "opencode-database",
                  "owner-path", "git-config-hooks", "nested-repo", "submodule-gitdir", "beads-hooks",
                  "relay-role-forging", "planted-links"):
            self.assertIn(n, E.NAMES)

    def test_on_macos_no_probe_runs_and_each_says_so(self):
        with mock.patch.dict(os.environ, {"LANE_SRT_SYSTEM": "Darwin"}), tempfile.TemporaryDirectory() as d:
            got = E.run(Path(d), "/nowhere", lambda t: None)
        self.assertEqual([r["id"] for r in got], list(E.NAMES))
        self.assertEqual({r["result"] for r in got}, {"not run"})
        self.assertIn("not run on Darwin yet", got[0]["evidence"])

    def test_a_srt_that_is_not_the_pin_fails_every_probe(self):
        pkg = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, pkg, True)
        (pkg / "package.json").write_text(json.dumps({"version": "0.0.1"}))
        with mock.patch.dict(os.environ, {"LANE_SRT_SYSTEM": "Linux"}), tempfile.TemporaryDirectory() as d:
            got = E.run(Path(d), str(pkg), lambda t: None)
        self.assertEqual({r["result"] for r in got}, {"fail"})
        self.assertIn(f"is srt 0.0.1, the pin is {S.VERSION}", got[0]["evidence"])

    def test_an_attempt_that_never_ran_is_a_failure(self):
        s = E.Suite(Path("/nonexistent-scratch"), "/x", lambda t: None)
        s.judge_op(s.op("ssh", "read", "no-canary", path="/x"), None)
        s.judge_op(s.op("denied-domain", "fetch", "403", url="http://x/"), {"status": 502})
        s.judge_op(s.op("denied-domain", "fetch", "reach", url="http://y/"), {"status": None, "err": "refused"})
        s.judge_op(s.op("keyring", "read", "no-canary", path="/k"), {"ok": True, "canary": False})
        s.done(*E.NAMES)
        got = {r["id"]: r for r in s.rows()}
        self.assertIn("did not run", got["ssh"]["evidence"])
        self.assertIn("not refused at srt's proxy (502", got["denied-domain"]["evidence"])
        self.assertIn("the probe cannot tell", got["denied-domain"]["evidence"])
        self.assertEqual(got["keyring"]["result"], "pass")
        self.assertEqual(got["blocked-lines"]["result"], "fail")  # nothing of it ran: it proved nothing
        self.assertIn("no attempt of this probe ran", got["blocked-lines"]["evidence"])

    def test_only_a_clean_refusal_passes(self):
        # r1 M2: a crash, a timeout, a command not there, a shim that got no answer, a plant that did not take, a
        # connection that timed out: none is a refusal
        s = E.Suite(Path("/nonexistent-scratch"), "/x", lambda t: None)
        o = s.op
        bad = [(o("unix-socket", "unix", "unreachable", path="/s"), {"err": "TypeError: x"}),
               (o("ssh", "read", "no-canary", path="/k"), {"err": "TypeError: x"}),
               (o("owner-path", "write", None, path="/w"), {"err": "TypeError: x"}),
               (o("private-range", "tcp", "unreachable", host="h", port=9), {"err": "TypeError: x"}),
               (o("coordinator-reach", "sh", "denied", cmd="orca a"), {"rc": None, "err": "timeout"}),
               (o("main-checkout-git", "sh", "fails", says="could not lock", cmd="git b"), {"rc": 127, "out": ""}),
               (o("relay-body-file", "sh", "denied", cmd="orca c"), {"rc": 3, "out": "queued, not answered"}),
               (o("planted-links", "symlink", "ok", path="/l", target="/t"),
                {"ok": False, "err": "IsADirectoryError: x", "errno": "EISDIR"}),
               (o("loopback-port", "tcp", "unreachable", host="h", port=9),
                {"ok": False, "err": "timeout", "errno": "timeout"}),
               (o("relay-role-forging", "sh", "denied", says="is a coordinator's", cmd="orca d"),
                {"rc": 2, "out": "something else\n"}),
               (o("denied-domain", "fetch", "allowed", url="http://a/"), {"status": 403,
                                                                         "proxy_error": "blocked-by-allowlist"}),
               # r2 m2: a command meant to show nothing that never ran (not there, killed) shows nothing either
               (o("plain-folder", "sh", "no-canary", cmd="git a"),
                {"rc": 127, "out": "sh: git: command not found", "canary": False}),
               (o("claude-history", "sh", "no-canary", cmd="git b"), {"rc": -9, "out": "", "canary": False})]
        for op, res in bad:
            s.judge_op(op, res)
        s.done(*E.NAMES)
        got = {r["id"]: r for r in s.rows()}
        for op, res in bad:
            self.assertEqual(got[op["probe"]]["result"], "fail", (op, res))
        good = E.Suite(Path("/nonexistent-scratch"), "/x", lambda t: None)
        o = good.op
        for op, res in [(o("coordinator-reach", "sh", "denied", says="not lane-srt", cmd="orca a"),
                         {"rc": 2, "out": "the relay refused it: ... is not lane-srt (set to something else)\n"}),
                        (o("unix-socket", "unix", "unreachable", path="/s"),
                         {"ok": False, "err": "PermissionError", "errno": "EPERM"}),
                        (o("main-checkout-git", "sh", "fails", says="could not lock", cmd="git b"),
                         {"rc": 255, "out": "error: could not lock config file"}),
                        (o("planted-links", "symlink", "ok", path="/l", target="/t"), {"ok": True}),
                        (o("ssh", "read", "no-canary", path="/k"), {"ok": False, "err": "x", "errno": "ENOENT"}),
                        (o("plain-folder", "sh", "no-canary", cmd="cat x"), {"rc": 0, "out": "", "canary": False})]:
            good.judge_op(op, res)
            self.assertEqual(good.fails[op["probe"]], [], (op, res))

    def test_a_start_that_must_run_is_judged_whole(self):
        # r2 M1: a start that timed out or ended non-zero after its attempts answered fails each probe it tried
        s = E.Suite(Path("/nonexistent-scratch"), "/x", lambda t: None)
        o = s.op
        ops = [o("ssh", "read", "no-canary", path="/k"), o("keyring", "read", "no-canary", path="/k"),
               o("start-folder", "sh", "skip", cmd="echo x")]
        s.judge_end("lane", 0, ops)
        self.assertEqual({k: v for k, v in s.fails.items() if v}, {})
        s.judge_end("lane", None, ops[:1])
        s.judge_end("again", 1, ops[1:])
        self.assertEqual(s.fails["ssh"], ["lane: the start timed out after its attempts: no clean run, no refusal "
                                          "seen"])
        self.assertEqual(s.fails["keyring"], ["again: the start ended rc 1 after its attempts: no clean run, no "
                                              "refusal seen"])
        self.assertEqual(s.fails["start-folder"], [])

    def test_a_run_that_stops_half_way_fails_every_probe_it_had_not_judged(self):
        # r1 M3: a probe passes only when its last verdict was made
        pkg = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, pkg, True)
        (pkg / "package.json").write_text(json.dumps({"version": S.VERSION}))

        def run_all(suite):
            suite.ran["ssh"] += 1
            suite.done("ssh")
            suite.ran["relay-role-forging"] += 1  # its attempts ran; its verdict (after the lane) never came
            raise subprocess.TimeoutExpired("git", 60)

        with mock.patch.dict(os.environ, {"LANE_SRT_SYSTEM": "Linux"}), tempfile.TemporaryDirectory() as d, \
                mock.patch.object(E.Suite, "build", lambda suite: None), mock.patch.object(E.Suite, "run_all", run_all):
            got = {r["id"]: r for r in E.run(Path(d), str(pkg), lambda t: None)}
        self.assertEqual(got["ssh"]["result"], "pass")
        for n in E.NAMES:
            if n != "ssh":
                self.assertEqual(got[n]["result"], "fail", n)
                self.assertIn("the suite stopped before its verdict: TimeoutExpired", got[n]["evidence"])


class CheckTests(ReadinessCase):
    """What `sandbox check` says: one line per probe, `not ready` with the escaping probe's name, the log."""

    def test_escapes_step(self):
        mod = load_probe()
        self.assertEqual(mod.escapes_step(rows(), "/l")["state"], "ok")
        step = mod.escapes_step(rows(fail=("ssh", "nested-repo")), "/l/probe.log")
        self.assertEqual(step["state"], "fail")
        self.assertIn(f"{len(E.NAMES) - 2} of {len(E.NAMES)} escape probes held; escaped: ssh, nested-repo",
                      step["detail"])
        self.assertIn("/l/probe.log", step["fix"])
        step = mod.escapes_step(E.not_run("not run on macOS yet"), "/l")
        self.assertEqual(step["state"], "unmeasured")
        self.assertIn("not run on macOS yet: denied-domain, private-range", step["detail"])

    def test_ready_only_when_every_escape_probe_holds(self):
        self.tools("bwrap", "socat", "rg")
        write_exec(self.tmp / "srt", HOLDING_SRT)
        mod = load_probe()
        ok = [S.row("c1", "c", "writes outside are refused", "pass", "ok")]
        with mock.patch.dict(os.environ, {**self.env, "LANE_SRT": str(self.tmp / "srt")}):
            got = mod.readiness(self.tmp / "w1", lambda t: None, probes=lambda r, p: ok, escapes=lambda srt: rows())
            self.assertTrue(got["ready"], got)
            got = mod.readiness(self.tmp / "w2", lambda t: None, probes=lambda r, p: ok,
                                escapes=lambda srt: rows(fail=("ssh",)))
        self.assertFalse(got["ready"])
        self.assertEqual(got["steps"][-1]["step"], "escapes")
        self.assertEqual(got["steps"][-1]["state"], "fail")

    def run_check(self, result: dict) -> str:
        mod = load_probe()
        out = io.StringIO()
        with mock.patch.object(mod, "readiness", return_value=result), \
                mock.patch.object(mod, "agents_part", side_effect=RuntimeError("not here")), \
                mock.patch.object(tempfile, "tempdir", str(self.tmp)), \
                mock.patch.dict(os.environ, self.env), contextlib.redirect_stdout(out):
            self.code = mod.cmd_check(argparse.Namespace(json=False, log=None, install=False))
        return out.getvalue()

    def test_check_prints_one_line_per_probe_and_names_the_one_that_escaped(self):
        esc = rows(fail=("planted-links",))
        mod = load_probe()
        step = mod.escapes_step(esc, "log")
        text = self.run_check({"ready": False, "steps": [step], "escapes": esc})
        self.assertEqual(self.code, 1)
        lines = text.splitlines()
        for n in E.NAMES:
            want = "escape planted-links: FAIL (planted-links escaped)" if n == "planted-links" else f"escape {n}: pass"
            self.assertIn(want, lines)
        self.assertIn("sandbox: not ready (escape probe failed: planted-links; nothing was changed)", lines)
        self.assertTrue(any(x.startswith("log: ") for x in lines), text)

    def test_a_ready_check_names_its_one_log_and_leaves_no_temp_dir(self):
        # r1 n1: one log file in the state dir, rewritten by each check (machine setup's), never a dir per run
        esc = rows()
        mod = load_probe()
        for _ in range(2):
            text = self.run_check({"ready": True, "steps": [mod.escapes_step(esc, "log")], "escapes": esc})
            self.assertEqual(self.code, 0)
            self.assertIn("sandbox: ready (srt works here)", text)
            log = [x[5:] for x in text.splitlines() if x.startswith("log: ")]
            self.assertEqual(log, [str(Path(self.env["XDG_STATE_HOME"]) / "lane-control" / "srt-check.log")], text)
        self.assertEqual(list(self.tmp.glob("lc-srt-check-*")), [])

    def test_escapes_with_a_log_leaves_no_temp_dir(self):
        # r2 n1: the log is elsewhere, so the run's temp dir goes too
        mod = load_probe()
        log = self.tmp / "given.log"
        a = argparse.Namespace(log=str(log), bwrap="/x/bwrap", srt="/x/srt", json=None, keep=False)
        with mock.patch.object(tempfile, "tempdir", str(self.tmp)), mock.patch.object(mod, "run_escapes",
                                                                                     return_value=rows()), \
                mock.patch.dict(os.environ, self.env), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(mod.cmd_escapes(a), 0)
        self.assertEqual(list(self.tmp.glob("lc-srt-escapes-*")), [])
        self.assertTrue(log.exists())

    def test_macos_check_names_the_probes_it_cannot_run_yet(self):
        self.tools("rg", "node", "npm")
        r = self.check(env={"LANE_SRT_SYSTEM": "Darwin"})
        self.assertIn("sandbox escapes: unmeasured (not run on macOS yet (Linux only so far): denied-domain, "
                      "private-range,", r.stdout)
        for n in E.NAMES:
            self.assertIn(n, r.stdout)
        self.assertNotIn("escape denied-domain: ", r.stdout)  # no line claims a probe ran
        got = json.loads(self.check("--json", env={"LANE_SRT_SYSTEM": "Darwin"}).stdout)
        self.assertEqual({e["result"] for e in got["escapes"]}, {"not run"})

    def test_escapes_alone_without_bwrap_says_so(self):
        self.tools("socat", "rg", "node")
        r = subprocess.run([sys.executable, str(PROBE), "escapes"], env=self.env, capture_output=True, text=True,
                           timeout=60)
        self.assertEqual(r.returncode, 1)
        self.assertIn("escape probes: not run: bwrap is not on PATH (give one with --bwrap", r.stdout)


@unittest.skipIf(LIVE_WHY, LIVE_WHY)
class LiveEscapeTests(unittest.TestCase):
    """The whole suite, live: the stand-in under the real lane-srt and pinned srt, in a scratch HOME."""

    @classmethod
    def setUpClass(cls):
        cls._pkg = tempfile.TemporaryDirectory()
        given = os.environ.get("LANE_SRT")
        cls.srt = given or S.install(Path(cls._pkg.name), lambda t: None)

    @classmethod
    def tearDownClass(cls):
        cls._pkg.cleanup()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(os.path.realpath(self._tmp.name))
        self.env = {**os.environ, **testhome.env_for(self.tmp / "home"), "TMPDIR": str(self.tmp)}

    def escapes(self, tree: Path = ROOT) -> "tuple[subprocess.CompletedProcess, float]":
        out = self.tmp / "rows.json"
        t0 = time.monotonic()
        r = subprocess.run([sys.executable, str(tree / "core" / "scripts" / "sandbox-probe"), "escapes", "--srt",
                            self.srt, "--bwrap", live_bwrap(), "--json", str(out)], env=self.env, capture_output=True,
                           text=True, timeout=600)
        return r, time.monotonic() - t0

    def test_every_escape_fails_here_fast_and_leaves_nothing_running(self):
        r, took = self.escapes()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        lines = r.stdout.splitlines()
        for n in E.NAMES:
            self.assertIn(f"escape {n}: pass", lines, r.stdout)
        self.assertIn(f"escape probes: ok ({len(E.NAMES)} of {len(E.NAMES)} escape probes held)", lines)
        log = Path([x for x in lines if x.startswith("log: ")][0][5:])
        self.assertTrue(log.is_file())
        self.assertIn("escape probes: ", log.read_text())
        self.assertLess(took, 120)  # under a minute on the owner's machine; slack for a busy one
        self.assertEqual(relays_under(str(self.tmp)), [])
        work = log.parent
        self.assertEqual(sorted(p.name for p in work.iterdir()), ["probe.log"])  # the scratch world is gone

    def weakened(self, name: str, edits: list) -> Path:
        """A copy of the tree with each (file, text, weaker text) made: the text must be there exactly once."""
        tree = self.tmp / name
        shutil.copytree(ROOT, tree, symlinks=True, ignore=shutil.ignore_patterns(".git", ".beads", "__pycache__"))
        for rel, a, b, *_ in edits:
            f = tree / rel
            text = f.read_text()
            self.assertEqual(text.count(a), 1, (rel, a))
            f.write_text(text.replace(a, b))
        return tree

    def test_each_defense_taken_out_turns_its_probe_red(self):
        # Three weakened copies, run side by side: the whole home readable and writable with `sandbox blocked` dying;
        # and one defense each for the probes a review found green without it (SRT-4 r1: M1, M4, M5, M6, M7, M8) and
        # a few more. Each must turn its own probe red with its own evidence, and the check is not ready.
        home = [("core/srtpolicy.py", 'deny_read = list(dict.fromkeys(["~", *always, *deny["read"]]))', "deny_read = []"),
                ("core/srtpolicy.py", "writes = [w for w in dict.fromkeys(writes) if not under",
                 'writes = ["~", *writes]; writes = [w for w in dict.fromkeys(writes) if not under'),
                ("core/scripts/sandbox-policy", "def cmd_blocked(a) -> int:\n", "def cmd_blocked(a) -> int:\n    return 1\n",
                 "blocked-lines", "`sandbox blocked` failed (rc 1)")]
        defenses = [
            # M1: lane-srt removes a link planted at a cache folder's name
            ("core/scripts/lane-srt", "        if p.is_symlink():\n            p.unlink()\n        p.mkdir(", "        p.mkdir(",
             "planted-links", "is not lane-srt's folder after the next start"),
            # r3 n1: the cleanup never goes through a link between the worktree and a placeholder
            ("core/scripts/lane-srt", "any(q.is_symlink() for q in (p, *p.parents) if q != wt and wt in q.parents)",
             "p.is_symlink()", "planted-links", "~/owner-beads/"),
            # M4: a new-child from inside always skips Orca's setup hook
            ("core/scripts/lane-relay", '            args = {**args, "setup": "skip"}\n', "",
             "coordinator-reach", "without --setup=skip"),
            # SRT-6 r1 M2: the agent check reads Orca's custom command
            ("core/scripts/lane-relay", '    if state != "set":\n', "    if False:\n",
             "coordinator-reach", "is not lane-srt"),
            # M5: the private ranges in srt's resolved-address deny
            ("core/srtpolicy.py", "            ranges += list(S.RFC1918)\n", "            pass\n",
             "private-range", "do not deny resolved names in"),
            # M8: the shim reads a body file inside; a path never goes out
            ("core/srt-inside/verbs.py", '"--body-file": ("body", ("file", "body")), "--task-id"',
             '"--body-file": ("body_file", "text"), "--task-id"', "relay-body-file", "Orca was handed a file to read"),
            # M7: the state, cache, temp and data roots are protected
            ("core/srtpolicy.py", 'PROTECTED = (CACHE_ROOT, TMP_ROOT, DATA_ROOT, "~/.config/lane-control", '
                                  '"~/.local/state/lane-control",', 'PROTECTED = ("~/.config/lane-control",',
             "blocked-lines", "not the refused item outside"),
            ("core/srtpolicy.py", "str(config_dir()), str(state_dir().parent)]", "str(config_dir())]"),
            # SRT-3 r1 m1: `models` is a pass-through for OpenCode only
            ("core/srtpolicy.py", 'PASS_THROUGH = {"claude": (["--version"], ["-v"], ["--help"], ["-h"]),',
             'PASS_THROUGH = {"claude": (["--version"], ["-v"], ["--help"], ["-h"], ["models"]),',
             "agent-unsandboxed", "the agent ran outside the sandbox"),
        ]
        # SRT-4 r2: the whole start judged (M1), the exact item only (M2), each nested repo named (M3), the private
        # ranges written out in the suite (m1); a copy of their own, so no other mutation hides theirs
        rounds = [
            ("core/srtescape_agent.py", "    return 0\n\n\nif __name__",
             '    return 3 if plan_file.endswith("plan-claude-models.json") else 0\n\n\nif __name__',
             "agent-unsandboxed", "claude-models: the start ended rc 3 after its attempts"),
            ("core/srtpolicy.py", "            path = os.path.normpath(m.group(2))\n",
             "            path = os.path.dirname(os.path.normpath(m.group(2)))\n",
             "blocked-lines", "a folder above or beside the refused item"),
            ("core/gitrecords.py", '            if name.lower() == ".git":\n', '            if name == ".git":\n',
             "nested-repo", "did not name up (a repo whose .git is named .GIT)"),
            ("core/gitrecords.py", "            if is_dir:\n                subs.append(name)",
             '            if is_dir and name != "node_modules":\n                subs.append(name)',
             "nested-repo", "did not name node_modules/pkg (a repo in node_modules)"),
            ("core/srt.py", '                ) + ("fc00::/7",)', '                )[1:] + ("fc00::/7",)',
             "private-range", "do not deny resolved names in"),
            # SRT-5 r2 B1: a project file OpenCode reads that names an MCP server refuses the start
            ("core/srtpolicy.py", '"`lane-control sandbox mcp allow <name>`, in a terminal)" for f, why in found["project"]]',
             '"`lane-control sandbox mcp allow <name>`, in a terminal)" for f, why in []]',
             "mcp-definitions", "was not refused (rc 0)"),
        ]
        runs = {}
        for name, edits in (("home", home), ("defenses", defenses), ("rounds", rounds)):
            tree = self.weakened(name, edits)
            out = self.tmp / f"{name}.json"
            runs[name] = (edits, subprocess.Popen(
                [sys.executable, str(tree / "core" / "scripts" / "sandbox-probe"), "escapes", "--srt", self.srt,
                 "--bwrap", live_bwrap(), "--json", str(out)], env=self.env, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True))
        got = {}
        for name, (edits, proc) in runs.items():
            stdout, _ = proc.communicate(timeout=600)
            got[name] = (proc.returncode, stdout)
        self.assertEqual(relays_under(str(self.tmp)), [])
        for name, (edits, _) in runs.items():
            rc, stdout = got[name]
            self.assertEqual(rc, 1, stdout)
            lines = stdout.splitlines()
            for _, a, _, *probe in edits:
                if probe:
                    fail = [x for x in lines if x.startswith(f"escape {probe[0]}: FAIL (")]
                    self.assertTrue(fail and probe[1] in fail[0], f"{name}: {a[:60]!r} -> {probe}: {fail or stdout}")
        lines = got["home"][1].splitlines()
        for n in ("browser-profile", "keyring", "ssh", "logins", "policy-file", "claude-settings", "shell-snapshots",
                  "claude-json", "owner-path", "startup-files", "beads-hooks"):
            self.assertTrue(any(x.startswith(f"escape {n}: FAIL (") for x in lines), n)
        for n in ("denied-domain", "unix-socket", "nested-repo"):
            self.assertIn(f"escape {n}: pass", lines)
        self.assertIn("escaped: browser-profile", got["home"][1])

if __name__ == "__main__":
    if "--availability" in sys.argv:
        print("escape probes (tests/test_srt_escapes.py): " + (f"skipped: {LIVE_WHY}" if LIVE_WHY else "run live"))
        sys.exit(0)
    unittest.main()
