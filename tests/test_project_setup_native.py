"""project-setup's native-Orca path (phase 3 of docs/superpowers/plans/2026-11-19-native-orca-setup.md) and
project-pause on it, against the stub orca executable (tests/stubs/fake.py) in a temporary HOME."""
import testhome  # noqa: F401,I001  first: temp HOME and XDG_*, and the watch on the real ones
import contextlib
import io
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

from setup_fixture import Env, ROOT, Tty, git  # the shared stub environment

CORE = ROOT / "core" / "scripts"
GENERATED = "AGENTS.lane-control.md"
SETUP = CORE / "project-setup"
PAUSE = CORE / "project-pause"


def load():
    import importlib.machinery
    import importlib.util
    loader = importlib.machinery.SourceFileLoader("project_setup_native_t", str(SETUP))
    spec = importlib.util.spec_from_loader("project_setup_native_t", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


SESSION = """#!/usr/bin/env python3
import json, os, sys
import time
home = os.environ["HOME"]
name = os.path.basename(sys.argv[0])
with open(os.environ["STUB_LOG"], "a") as log:
    log.write(f"session {name} {os.environ.get('LANE_ROLE', '-')}\\n")
with open(os.path.join(home, "sessions.log"), "a") as f:
    f.write(json.dumps({"bin": name, "argv": sys.argv[1:], "role": os.environ.get("LANE_ROLE"),
                        "persona": os.environ.get("LANE_PERSONA"), "cwd": os.getcwd()}) + "\\n")
sys.path.insert(0, os.environ["STUB_DIR"])
from fake_proc import keep_running
keep_running(name)  # it stays in the fake /proc, unless the test says the agent exits
"""


BD_STUB = """#!/usr/bin/env python3
import json, os, sys
home = @HOME@
a = sys.argv[1:]
with open(os.path.join(home, "bd.log"), "a") as log:
    log.write(json.dumps({"argv": a, "cwd": os.getcwd()}) + "\\n")
store = os.path.join(home, "bd-issues.json")
issues = json.load(open(store)) if os.path.isfile(store) else []
def opt(name):
    for i, x in enumerate(a):
        if x == name and i + 1 < len(a):
            return a[i + 1]
        if x.startswith(name + "="):
            return x.split("=", 1)[1]
    return None
if a[:1] in (["create"], ["list"]) and os.environ.get("STUB_BD_FAIL"):
    print("Error: no beads database found", file=sys.stderr)
    sys.exit(1)
here = os.path.realpath(os.path.join(os.getcwd(), ".beads"))  # each repo's beads are its own (EASE-5 r1 M4)
if a[:1] == ["create"]:
    body = sys.stdin.read() if "--stdin" in a or opt("--body-file") == "-" else (opt("--description") or opt("-d") or "")
    issue = {"id": "app-%d" % (len(issues) + 1), "title": opt("--title"), "status": "open", "description": body,
             "labels": [l for l in (opt("--labels") or opt("-l") or "").split(",") if l],
             "issue_type": opt("--type") or opt("-t") or "task", "beads": here}
    issues.append(issue)
    json.dump(issues, open(store, "w"))
    print(issue["id"] if "--silent" in a else json.dumps(issue))
    sys.exit(0)
if a[:1] == ["list"]:
    label, status = opt("--label") or opt("-l"), opt("--status") or opt("-s")
    rows = [i for i in issues if (not label or label in i["labels"]) and i.get("beads", here) == here and
            (i["status"] in status.split(",") if status else i["status"] != "closed")]
    print(json.dumps(rows) if "--json" in a else "\\n".join(i["id"] + " " + i["title"] for i in rows))
    sys.exit(0)
if a[:1] == ["update"] and len(a) > 1:
    for i in issues:
        if i["id"] == a[1] and i.get("beads", here) == here:
            if opt("--body-file") == "-":
                i["description"] = sys.stdin.read()
            if opt("--status"):
                i["status"] = opt("--status")
            json.dump(issues, open(store, "w"))
            sys.exit(0)
    print("Error: no issue found matching %s" % a[1], file=sys.stderr)
    sys.exit(1)
if a[:1] != ["recall"] or len(a) < 2:
    sys.exit(1)
f = os.path.join(home, a[1])
v = open(f).read() if os.path.isfile(f) else None
if "--json" in a:
    print(json.dumps({"found": v is not None, "key": a[1], "schema_version": 1, "value": v or ""}))
elif v is None:
    print('No memory with key "%s"' % a[1], file=sys.stderr)
else:
    print(v, end="")
sys.exit(0 if v is not None else 1)
"""


class NativeEnv(Env):
    """Env plus opencode2 and bd; runs project-setup with no orchestrator flag unless a test passes one."""

    def __init__(self):
        super().__init__()
        for name in ("claude", "opencode2"):  # a started session logs its argv, markers and folder, then ends
            p = self.bin / name
            p.unlink(missing_ok=True)
            p.write_text(SESSION)
            p.chmod(0o755)
        # bd: `bd recall <key> [--json]` answers from $HOME/<key> (the stub's send writes it) as bd 1.0.4 does: a
        # missing key exits 1 (`found: false` with --json); `bd where` fails. `bd create` and `bd list` keep issues in
        # $HOME/bd-issues.json (create prints the id with --silent; list filters by --label and --status, --json);
        # every call's argv and folder go to $HOME/bd.log. $STUB_BD_FAIL=1 fails create and list.
        bd = self.bin / "bd"
        bd.write_text(BD_STUB.replace("@HOME@", repr(str(self.home))))
        bd.chmod(0o755)
        self.env.pop("COTAL_NAME", None)  # the tests may run inside an agent's shell
        self.env["XDG_CONFIG_HOME"] = str(self.home / ".config")
        self.env["XDG_STATE_HOME"] = str(self.home / ".local" / "state")
        self.env["XDG_DATA_HOME"] = str(self.home / ".local" / "share")
        self.env.pop("CLAUDE_CONFIG_DIR", None)
        self.env.pop("ORCA_CLAUDE_CONFIG_DIR", None)  # transcripts are looked for under the temp HOME alone
        self.env["ORCA_TERMINAL_HANDLE"] = "term_owner"  # project-pause runs in one of Orca's terminals
        self.env.pop("LANE_ROLE", None)
        self.proc = self.home / "proc"  # the running agents, as /proc shows them (LANE_PROC_DIR)
        self.proc.mkdir()
        self.env["LANE_PROC_DIR"] = str(self.proc)
        self.env["STUB_DIR"] = str(ROOT / "tests" / "stubs")

    def run(self, *args, adapt=False, env_extra=None, script=SETUP):
        args = [*args, *([] if adapt else ["--skip-adapt"])]
        return subprocess.run([sys.executable, str(script), *args], env={**self.env, **(env_extra or {})},
                              capture_output=True, text=True)

    def pause(self, *args, env_extra=None):
        return subprocess.run([sys.executable, str(PAUSE), *args], env={**self.env, **(env_extra or {})},
                              capture_output=True, text=True)

    def stub_state(self):
        return json.loads(self.state.read_text()) if self.state.exists() else {}

    def sessions(self):
        f = self.home / "sessions.log"
        return [json.loads(l) for l in f.read_text().splitlines()] if f.exists() else []

    def creates(self):
        """The argv of every `orca terminal create`, parsed back from the log."""
        f = Path(str(self.log) + ".argv")
        rows = [json.loads(l) for l in f.read_text().splitlines()] if f.exists() else []
        return [r[1:] for r in rows if r[:3] == ["orca", "terminal", "create"]]


def opt(argv, name):
    """A flag's value, given as `--flag value` or as one word `--flag=value` (a resume id, SRT-5 r1 B2)."""
    if name in argv:
        return argv[argv.index(name) + 1]
    return next((a.split("=", 1)[1] for a in argv if a.startswith(name + "=")), None)


class Case(unittest.TestCase):
    def setUp(self):
        self.e = NativeEnv()
        self.addCleanup(self.e.close)
        self.repo = self.e.repo()


# --- Task 3.1 ------------------------------------------------------------------------------------------------------

class MoveTests(unittest.TestCase):
    def test_scripts_live_in_core_with_links_at_the_old_paths(self):
        for name in ("project-setup", "project-pause"):
            real = CORE / name
            self.assertTrue(real.is_file() and not real.is_symlink(), name)
            self.assertTrue(os.access(real, os.X_OK), name)
            old = ROOT / "scripts" / name
            self.assertTrue(old.is_symlink(), old)
            self.assertEqual(old.resolve(), real.resolve(), old)


class OrchestratorChoiceTests(Case):
    def test_default_is_native_orca(self):
        r = self.e.run(str(self.repo), "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertFalse([c for c in self.e.calls() if c.startswith("cotal")], self.e.calls())
        self.assertEqual(self.e.settings(self.repo)["orchestrator"], "native-orca")

    def test_a_project_set_up_on_orca_cotal_is_set_up_on_native_orca(self):
        agents = self.repo / ".cotal" / "agents"  # Orca + Cotal's footprint, and a store that names it
        agents.mkdir(parents=True)
        (agents / "coordinator.md").write_text("---\nagent: claude\nmodel: opus\n---\n")
        store = self.e.store(self.repo)
        store.mkdir(parents=True)
        (store / "settings.json").write_text(json.dumps({"root": str(self.repo), "orchestrator": "orca-cotal",
                                                         "permission_mode": "default", "private": ["secrets/**"]}))
        r = self.e.run(str(self.repo), "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertFalse([c for c in self.e.calls() if c.startswith("cotal")], self.e.calls())
        st = self.e.settings(self.repo)
        self.assertEqual((st["orchestrator"], st["permission_mode"], st["private"]),
                         ("native-orca", "default", ["secrets/**"]))
        self.assertTrue((self.repo / ".lane-control" / "settings.md").is_file())

    def test_a_cotal_project_from_before_the_store_stops_with_one_line_and_nothing_is_written(self):
        # review m3: its --private globs and mode are only in .cotal/, which nothing reads now
        cotal = self.repo / ".cotal"
        (cotal / "agents").mkdir(parents=True)
        (cotal / "lane-control.json").write_text(json.dumps({"private": ["secrets/**"]}))
        (cotal / "lanes.tsv").write_text("tier\tharness\tmodel\tpermission\n")
        for args in ((), ("--permission-mode", "default", "--private", "secrets/**")):
            r = self.e.run(str(self.repo), "--no-start", *args)
            self.assertEqual(r.returncode, 1, r.stderr + r.stdout)
            lines = [l for l in r.stderr.splitlines() if l and not l.startswith("project-setup: note:")]
            self.assertEqual(len(lines), 1, r.stderr)
            for needle in (str(cotal), "lane-control.json, lanes.tsv, agents", "--private", "--permission-mode",
                           "--tiers", "move .cotal/ away", "Nothing was changed"):
                self.assertIn(needle, lines[0])
            self.assertFalse((self.e.store(self.repo) / "settings.json").exists())
            self.assertEqual([c for c in self.e.calls() if c.startswith("orca ") and c != "orca status --json"], [])
        (cotal).rename(self.repo.parent / "cotal-old")  # moved away: the run goes on with what the flags say
        r = self.e.run(str(self.repo), "--no-start", "--permission-mode", "default", "--private", "secrets/**")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(self.e.settings(self.repo)["private"], ["secrets/**"])

    def test_a_store_without_a_mode_beside_cotal_personas_is_not_widened_to_auto(self):
        # review m3: the personas' modes differed, so the store kept none; the default auto may be wider
        (self.repo / ".cotal" / "agents").mkdir(parents=True)
        store = self.e.store(self.repo)
        store.mkdir(parents=True)
        (store / "settings.json").write_text(json.dumps({"root": str(self.repo), "private": ["secrets/**"]}))
        r = self.e.run(str(self.repo), "--no-start")
        self.assertEqual(r.returncode, 1, r.stderr + r.stdout)
        lines = [l for l in r.stderr.splitlines() if l and not l.startswith("project-setup: note:")]
        self.assertEqual(len(lines), 1, r.stderr)
        self.assertIn("run again with --permission-mode", lines[0])
        self.assertNotIn("permission_mode", self.e.settings(self.repo))
        r = self.e.run(str(self.repo), "--no-start", "--permission-mode", "default")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(self.e.settings(self.repo)["permission_mode"], "default")
        self.assertEqual(self.e.run(str(self.repo), "--no-start").returncode, 0)  # stored now: no flag needed

    def test_orchestrator_orca_cotal_is_refused_in_one_line_and_nothing_is_written(self):
        r = self.e.run(str(self.repo), "--no-start", "--orchestrator", "orca-cotal")
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)
        self.assertEqual(r.stderr.strip().splitlines(), [
            "project-setup: Orca + Cotal is gone (2026-12-03): native Orca is the one orchestrator; run without "
            "--orchestrator"])
        self.assertEqual(self.e.calls(), [])
        self.assertFalse(self.e.store(self.repo).exists())

    def test_orchestrator_native_orca_still_works(self):
        r = self.e.run(str(self.repo), "--no-start", "--orchestrator", "native-orca")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(self.e.settings(self.repo)["orchestrator"], "native-orca")

    def test_the_broker_port_is_ignored_with_one_line(self):
        r = self.e.run(str(self.repo), "--no-start", "--port", "14300")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("project-setup: note: --port ignored: Orca + Cotal is gone (2026-12-03)", r.stderr)
        self.assertNotIn("port", self.e.settings(self.repo))

    def test_an_unknown_orchestrator_is_a_usage_error(self):
        r = self.e.run(str(self.repo), "--orchestrator", "rove")
        self.assertEqual(r.returncode, 2)


class RolePinTests(Case):
    def test_any_opencode_model_is_taken_for_every_role(self):
        # owner 2026-11-24: no refusal by model or harness, and no --own-model step
        for model in ("opencode/gw/m1", "opencode/opencode-go/deepseek-v4.1-flash", "opencode/opencode/big-pickle"):
            r = self.e.run(str(self.repo), "--coordinator", model, "--reviewer", model, "--no-start")
            self.assertEqual(r.returncode, 0, (model, r.stderr + r.stdout))
            self.assertEqual(self.e.settings(self.repo)["models"], {"coordinator": model, "reviewer": model})
            self.assertNotIn("lane-tier", r.stderr)

    def test_a_claude_pin_on_any_model_name_is_taken(self):
        r = self.e.run(str(self.repo), "--coordinator", "claude/opencode-go/x", "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_opencode_role_refuses_claude_only_permission_modes(self):
        for mode in ("acceptEdits", "plan", "dontAsk"):
            r = self.e.run(str(self.repo), "--coordinator", "opencode/gw/m1",
                           "--permission-mode", mode)
            self.assertEqual(r.returncode, 2, (mode, r.stderr))
            self.assertIn("OpenCode", r.stderr)
            self.assertIn(mode, r.stderr)
        self.assertEqual(self.e.creates(), [])

    def test_claude_roles_take_every_claude_mode(self):
        for mode in ("auto", "bypassPermissions", "default", "acceptEdits", "plan", "dontAsk"):
            r = self.e.run(str(self.repo), "--permission-mode", mode, "--no-start")
            self.assertEqual(r.returncode, 0, (mode, r.stderr))
            self.assertEqual(self.e.settings(self.repo)["permission_mode"], mode)


# --- Task 3.2 ------------------------------------------------------------------------------------------------------

ROLES = ("coordinator", "reviewer", "design-reviewer", "debugger")


class RenderTests(Case):
    def lane(self, role):
        return self.repo / ".lane-control" / f"{role}.md"

    def in_process(self, *args):
        m = load()
        with mock.patch.dict(os.environ, self.e.env, clear=True), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            status = m.main([str(self.repo), *args])
        return m, status, err.getvalue()

    def settings_md(self):
        return (self.repo / ".lane-control" / "settings.md").read_text()

    def test_settings_hold_the_projects_values_and_the_personas_are_read_in_place(self):
        # EASE-2: one file of the project's own values; no role is rendered into the project
        api = self.e.repo("api")
        m, status, err = self.in_process("--skip-adapt", "--no-start", "--with", str(api))
        self.assertEqual(status, 0, err)
        text = self.settings_md()
        self.assertNotIn("{{", text)
        cur = self.e.home / ".local" / "share" / "lane-control" / "current"
        for needle in ("agent: claude\nmodel: opus\n", f"`{cur}/orchestrators/native-orca/personas/coordinator.md`",
                       f"`{self.e.store(self.repo) / 'lanes.tsv'}`", "permission mode is `auto`",
                       "the session `app coordinator`", f"`{cur}/scripts/lane-control budget --project app`",
                       f"`{api}`", "Lifecycle hooks (the owner's): none", ".lane-control/additions/<role>.md"):
            self.assertIn(needle, text, needle)
        for role in ROLES:
            self.assertFalse(self.lane(role).exists(), role)
        self.assertEqual([str(f) for f in m.persona_files(self.repo)],
                         [f"{cur}/orchestrators/native-orca/personas/coordinator.md",
                          str(self.repo / ".lane-control" / "settings.md"),
                          str(self.repo / ".lane-control" / "project.md"),
                          str(self.repo / ".lane-control" / "additions" / "coordinator.md")])

    def test_settings_for_both_harnesses(self):
        for coord in ("claude/opus", "opencode/gw/m1"):
            r = self.e.run(str(self.repo), "--coordinator", coord, "--no-start")
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
            h, m = coord.split("/", 1)
            text = self.settings_md()
            self.assertIn(f"agent: {h}\nmodel: {m}\n", text)
            self.assertIn(f"Coordinator: {h}/{m}.", text)
            self.assertNotIn("design lead", " ".join(text.split()).lower())
            self.assertNotIn("cotal", text.lower())

    def test_no_design_lead_renders_no_design_lead_persona(self):
        r = self.e.run(str(self.repo), "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertFalse(self.lane("design-lead").exists())
        self.assertNotIn("design lead", " ".join(self.settings_md().split()).lower())

    def test_additions_are_read_after_the_persona_never_copied(self):
        add = self.repo / ".lane-control" / "additions"
        add.mkdir(parents=True)
        (add / "coordinator.md").write_text("## First turn\nRead docs/plan.md first.\n")
        r = self.e.run(str(self.repo), "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertNotIn("docs/plan.md", self.settings_md())
        self.assertIn("`.lane-control/additions/coordinator.md` when they exist", " ".join(self.settings_md().split()))
        self.assertEqual((add / "coordinator.md").read_text(), "## First turn\nRead docs/plan.md first.\n")

    def test_an_older_render_is_replaced_and_the_projects_own_files_are_kept(self):
        # EASE-2 migration: each role's render becomes a few lines that send a running session to its files (it
        # still reads that path): the coordinator's until its next start, a worker's until a refresh a day later
        # (review r1 m5); project.md, additions and the store stay as they are.
        self.assertEqual(self.e.run(str(self.repo), "--no-start").returncode, 0)
        own = {".lane-control/project.md": "facts\n", ".lane-control/additions/coordinator.md": "Read docs/a.md.\n",
               ".lane-control/additions/reviewer.md": "Check the migrations.\n"}
        for rel, text in own.items():
            (self.repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / rel).write_text(text)
        for role in ROLES:
            self.lane(role).write_text(f"---\nname: {role}\nrole: {role}\nagent: claude\nmodel: opus\n---\nold\n")
        (self.repo / ".lane-control" / "settings.md").unlink()
        store = json.loads((self.e.store(self.repo) / "settings.json").read_text())
        r = self.e.run(str(self.repo), "--refresh", adapt=True)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        moved = self.lane("coordinator").read_text()
        self.assertTrue(moved.startswith("<!-- lane-control: moved -->\n"), moved)
        self.assertIn(str(self.repo / ".lane-control" / "settings.md"), moved)
        self.assertIn("persona coordinator: moved", r.stdout)
        for role in ROLES[1:]:
            text = self.lane(role).read_text()
            self.assertTrue(text.startswith("<!-- lane-control: moved -->\n"), role)
            self.assertIn(f"/personas/{role}.md`", text)
            self.assertIn(f".lane-control/additions/{role}.md`", text)
            self.assertIn(f"persona {role}: moved", r.stdout)
        for rel, text in own.items():
            self.assertEqual((self.repo / rel).read_text(), text, rel)
        after = json.loads((self.e.store(self.repo) / "settings.json").read_text())
        self.assertEqual({k: v for k, v in after.items() if k != "lane_control"},
                         {k: v for k, v in store.items() if k != "lane_control"})
        self.assertTrue((self.repo / ".lane-control" / "settings.md").is_file())
        r = self.e.run(str(self.repo), "--refresh", adapt=True)  # once moved, it stays as it is until a start
        self.assertNotIn("persona coordinator: moved", r.stdout)
        self.assertEqual(self.lane("coordinator").read_text(), moved)
        self.assertTrue(all(self.lane(role).exists() for role in ROLES[1:]))  # a worker from before may still run
        day_ago = time.time() - 25 * 3600
        for role in ROLES:
            os.utime(self.lane(role), (day_ago, day_ago))
        r = self.e.run(str(self.repo), "--refresh", adapt=True)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        for role in ROLES[1:]:
            self.assertFalse(self.lane(role).exists(), role)
            self.assertIn(f"persona {role}: removed", r.stdout)
        self.assertEqual(self.lane("coordinator").read_text(), moved)  # the coordinator's go at its start

    def test_a_role_file_that_is_no_render_is_left_alone(self):
        self.assertEqual(self.e.run(str(self.repo), "--no-start").returncode, 0)
        self.lane("reviewer").write_text("the owner's own notes\n")
        r = self.e.run(str(self.repo), "--refresh", adapt=True)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(self.lane("reviewer").read_text(), "the owner's own notes\n")

    def test_refresh_dry_run_says_what_it_would_change_and_writes_nothing(self):
        self.assertEqual(self.e.run(str(self.repo), "--no-start").returncode, 0)
        self.lane("coordinator").write_text("---\nname: coordinator\nrole: coordinator\n---\nold\n")
        (self.repo / ".lane-control" / "settings.md").unlink()
        (self.repo / ".lane-control" / "project.md").write_text("facts\n")
        (self.repo / ".lane-control" / "additions").mkdir(exist_ok=True)
        for role in ("debugger", "design-reviewer"):  # review r1 n1: every role's additions are in the plan
            (self.repo / ".lane-control" / "additions" / f"{role}.md").write_text("own\n")

        def files():
            return {p: p.read_bytes() for p in [*self.repo.rglob("*"), *self.e.home.rglob("*")]
                    if p.is_file() and ".git/" not in str(p) and "/orca-" not in str(p) and p != self.e.log}
        before = files()
        r = self.e.run(str(self.repo), "--refresh", "--dry-run", adapt=True)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        for needle in ("settings: would create", "persona coordinator: would be moved", "kept: as it is .lane-control/project.md",
                       "skill native-orca-lanes: exists", "dry-run: done",
                       "kept: as it is .lane-control/additions/debugger.md",
                       "kept: as it is .lane-control/additions/design-reviewer.md"):
            self.assertIn(needle, r.stdout, needle)
        self.assertEqual(files(), before)
        self.assertEqual(self.e.run(str(self.repo), "--dry-run", adapt=True).returncode, 2)  # only with --refresh

    def test_rendered_personas_and_local_settings_stay_out_of_git(self):
        for _ in range(2):
            r = self.e.run(str(self.repo), "--no-start")
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        exclude = (self.repo / ".git" / "info" / "exclude").read_text()
        self.assertEqual(exclude.count("lane-control: begin"), 1)
        self.assertIn("/.opencode/plugins/lane-persona.js", exclude)  # a project-level OpenCode plugin (UP-6)
        status = git("status", "--porcelain", "--untracked-files=all", cwd=self.repo)
        self.assertEqual(status, "")
        self.assertTrue((self.repo / ".claude" / "settings.local.json").is_file())

    def test_a_tracked_cotal_adapted_file_is_refused_with_the_move_to_make(self):
        self.lane("coordinator").parent.mkdir(exist_ok=True)
        self.lane("coordinator").write_text("adapted by the Orca + Cotal setup\n")
        git("add", ".lane-control/coordinator.md", cwd=self.repo)
        git("commit", "-q", "-m", "adapted", cwd=self.repo)
        r = self.e.run(str(self.repo), "--no-start", "--orchestrator", "native-orca")
        self.assertEqual(r.returncode, 1)
        self.assertIn("git mv .lane-control/coordinator.md .lane-control/additions/coordinator.md", r.stderr)
        self.assertEqual(self.lane("coordinator").read_text(), "adapted by the Orca + Cotal setup\n")

    def test_claude_persona_hook_is_installed_in_the_checkout(self):
        for _ in range(2):
            self.e.run(str(self.repo), "--no-start")
        cfg = json.loads((self.repo / ".claude" / "settings.local.json").read_text())
        starts = cfg["hooks"]["SessionStart"]
        self.assertEqual(len(starts), 1)
        self.assertEqual(starts[0]["matcher"], "startup|resume|clear|compact")
        self.assertIn("persona-hook.sh", starts[0]["hooks"][0]["command"])

    def test_the_beads_session_hook_is_installed_once_next_to_the_persona_hook(self):
        bd = self.e.bin / "bd"
        bd.write_text(bd.read_text().replace("a = sys.argv[1:]\n", "a = sys.argv[1:]\nif a[:1] == ['prime']:\n    sys.exit(0)\n"))
        r = self.e.run(str(self.repo), "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("beads-hook claude: updated", r.stdout)
        cfg = json.loads((self.repo / ".claude" / "settings.local.json").read_text())
        cmds = [h["command"] for e in cfg["hooks"]["SessionStart"] for h in e["hooks"]]
        self.assertEqual(len(cmds), 2)
        self.assertIn("bd prime", cmds)
        r = self.e.run(str(self.repo), "--no-start")
        self.assertIn("beads-hook claude: exists", r.stdout)
        cfg2 = json.loads((self.repo / ".claude" / "settings.local.json").read_text())
        self.assertEqual(cfg2, cfg)

    def test_a_plain_beads_folder_without_a_terminal_is_only_described(self):
        (self.repo / ".beads").mkdir()
        (self.repo / ".beads" / "config.yaml").write_text("x: 1\n")
        self.origin()
        r = self.e.run(str(self.repo), "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("beads: would", r.stdout)
        self.assertIn("private GitHub repo", r.stdout)
        self.assertTrue((self.repo / ".beads").is_dir() and not (self.repo / ".beads").is_symlink())

    def origin(self):
        """origin https://github.com/acme/app.git, which git reaches as a local bare repo with a branch (pushed): an
        origin nobody can read, or one with no branches, stops the run (OnePassTests)."""
        subprocess.run(["git", "remote", "add", "origin", "https://github.com/acme/app.git"], cwd=self.repo,
                       capture_output=True)
        remotes = self.e.home / "remotes"  # git reaches "GitHub" here, never the network
        subprocess.run(["git", "init", "-q", "--bare", str(remotes / "app.git")], check=True)
        subprocess.run(["git", "push", "-q", str(remotes / "app.git"), "HEAD:refs/heads/main"], cwd=self.repo,
                       check=True, capture_output=True)
        self.e.env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0=f"url.file://{remotes}/.insteadOf",
                          GIT_CONFIG_VALUE_0="https://github.com/acme/")
        return remotes

    def test_a_project_without_beads_gets_the_restore_described_without_a_terminal(self):
        remotes = self.origin()
        (self.e.bin / "gh").write_text("#!/bin/sh\nexit 0\n")
        subprocess.run(["git", "init", "-q", "--bare", str(remotes / "app-beads.git")], check=True)
        r = self.e.run(str(self.repo), "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("beads: would clone the private GitHub repo acme/app-beads", r.stdout)
        self.assertFalse((self.repo / ".beads").exists() or (self.repo / ".beads").is_symlink())

    def test_a_project_without_beads_on_a_box_not_signed_in_to_github_says_what_is_needed(self):
        self.origin()  # the stub gh exits 1: not signed in
        r = self.e.run(str(self.repo), "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("fine-grained token", r.stderr)
        self.assertFalse((self.repo / ".beads").exists())

    def new_project_tools(self):
        """gh signed in as acme, with no app-beads repo yet; bd that inits a folder (OB-1: a new project's beads)."""
        remotes = self.e.home / "remotes"
        remotes.mkdir()
        (self.e.bin / "gh").write_text(
            '#!/bin/sh\necho "$*" >> "$HOME/gh.log"\ncase "$1 $2" in\n'
            '  "auth status") exit 0 ;;\n'
            '  "api user") echo acme; exit 0 ;;\n'
            '  "repo view") echo "GraphQL: Could not resolve to a Repository with the name \'$3\'." >&2; exit 1 ;;\n'
            f'  "repo create") git init -q --bare -b main "{remotes}/${{3#*/}}.git"; exit 0 ;;\n'
            'esac\nexit 0\n')
        (self.e.bin / "bd").write_text(
            '#!/bin/sh\necho "$PWD :: $*" >> "$HOME/bd.log"\ncase "$1" in\n'
            '  init) mkdir -p .beads; echo "prefix: $3" > .beads/config.yaml; exit 0 ;;\n'
            '  recall) exit 1 ;;\n'
            'esac\nexit 0\n')
        self.e.env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0=f"url.file://{remotes}/.insteadOf",
                          GIT_CONFIG_VALUE_0="https://github.com/acme/")
        return remotes

    def test_a_new_project_without_beads_or_origin_is_offered_new_beads_without_a_terminal(self):
        self.new_project_tools()
        r = self.e.run(str(self.repo), "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("beads: would create the private GitHub repo acme/app-beads", r.stdout)
        self.assertFalse((self.repo / ".beads").exists() or (self.repo / ".beads").is_symlink())
        self.assertNotIn("repo create", (self.e.home / "gh.log").read_text())

    def test_a_new_project_gets_new_beads_on_a_yes_and_nothing_is_committed_in_it(self):
        remotes = self.new_project_tools()
        m = load()
        with mock.patch.dict(os.environ, self.e.env, clear=True), mock.patch("sys.stdin", Tty()), \
                contextlib.redirect_stdout(Tty()) as out, contextlib.redirect_stderr(io.StringIO()) as err, \
                mock.patch("builtins.input", return_value="y") as asked:
            status = m.main([str(self.repo), "--skip-adapt", "--no-start"])
        self.assertEqual(status, 0, err.getvalue() + out.getvalue())
        self.assertTrue(any("has no beads. Start them" in str(c) for c in asked.call_args_list))
        dest = self.e.home / "code" / "app-beads"
        self.assertTrue((self.repo / ".beads").is_symlink())
        self.assertEqual((self.repo / ".beads").resolve(), (dest / ".beads").resolve())
        self.assertIn(f"{dest} :: init --prefix app ", (self.e.home / "bd.log").read_text())
        self.assertEqual(git("ls-files", ".beads", cwd=self.repo), "")  # never committed in the project
        self.assertEqual(self.e.settings(self.repo)["beads_repo"], "acme/app-beads")
        self.assertTrue((remotes / "app-beads.git").is_dir())

    def test_beads_repo_flag_is_kept_in_the_settings_store(self):
        (self.repo / ".beads").mkdir()
        r = self.e.run(str(self.repo), "--no-start", "--beads-repo", "acme/widget-priv-beads")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("acme/widget-priv-beads", r.stdout)
        st = json.loads((self.e.store(self.repo) / "settings.json").read_text())
        self.assertEqual(st["beads_repo"], "acme/widget-priv-beads")
        r = self.e.run(str(self.repo), "--no-start")  # remembered
        self.assertIn("acme/widget-priv-beads", r.stdout)

    def test_a_bad_beads_repo_is_refused_before_anything_changes(self):
        r = self.e.run(str(self.repo), "--no-start", "--beads-repo", "nonsense")
        self.assertEqual(r.returncode, 1)
        self.assertIn("OWNER/NAME", r.stderr)

    def test_a_broken_committed_beads_hook_is_named(self):
        bd = self.e.bin / "bd"
        bd.write_text('#!/bin/sh\n[ "$1" = prime ] && case "$*" in *--hook-json*) exit 1;; esac\n[ "$1" = prime ] && exit 0\nexit 1\n')
        f = self.repo / ".claude" / "settings.json"
        f.parent.mkdir(exist_ok=True)
        f.write_text(json.dumps({"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "bd prime --hook-json"}]}]}}))
        before = f.read_bytes()
        r = self.e.run(str(self.repo), "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("bd prime --hook-json", r.stderr)
        self.assertIn("`bd prime`", r.stderr)
        self.assertEqual(f.read_bytes(), before)

    def test_opencode_plugin_is_installed_for_an_opencode_standing_role(self):
        plugin = Path(self.e.env["XDG_CONFIG_HOME"]) / "opencode" / "plugins" / "lane-persona.js"
        self.e.run(str(self.repo), "--no-start")
        self.assertFalse(plugin.exists())  # no OpenCode role: nothing of OpenCode's is touched
        r = self.e.run(str(self.repo), "--coordinator", "opencode/gw/m1", "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(plugin.read_bytes(), (ROOT / "core" / "harnesses" / "opencode" / "lane-persona.js").read_bytes())

    def test_the_away_improve_guard_goes_beside_the_persona_plugin(self):
        guard = Path(self.e.env["XDG_CONFIG_HOME"]) / "opencode" / "plugins" / "lane-away-guard.js"
        self.e.run(str(self.repo), "--no-start")
        self.assertFalse(guard.exists())  # no OpenCode role: nothing of OpenCode's is touched
        r = self.e.run(str(self.repo), "--coordinator", "opencode/gw/m1", "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(guard.read_bytes(), (ROOT / "core" / "harnesses" / "opencode" / "lane-away-guard.js").read_bytes())
        self.assertIn("away-guard opencode", r.stdout)


ADDITION = ".lane-control/additions/coordinator.md"
WRITE_NATIVE = {"write": {ADDITION: "## First turn\nRead docs/plan.md.\n", ".lane-control/project.md": "facts\n"}}
PASS = {"say": "Looks right.\nVERDICT: PASS"}


def onboard_by_hand(repo):
    """A project onboarded before EASE-5: its adapted files and the generated sections committed."""
    (repo / ".lane-control" / "additions").mkdir(parents=True, exist_ok=True)
    (repo / ".lane-control" / "project.md").write_text("facts\n")
    (repo / ADDITION).write_text("## First turn\nRead docs/plan.md.\n")
    adapter = load().native_module("adapter")
    (repo / GENERATED).write_text(adapter.generated_text(""))
    (repo / "AGENTS.md").write_text(adapter.agents_text((repo / "AGENTS.md").read_text()
                                                        if (repo / "AGENTS.md").exists() else ""))
    git("add", ".lane-control/project.md", ADDITION, GENERATED, "AGENTS.md", cwd=repo)
    git("commit", "-q", "-m", "onboarded", cwd=repo)


class OnboardingItemTests(Case):
    """EASE-5 (lc-a0jb.4): setup starts no agent to adapt the project. It records the onboarding as one plain issue in
    the project's beads, and the coordinator opens it as its first lane (its persona's First run)."""

    def setUp(self):
        super().setUp()
        beads = self.e.home / "app-beads" / ".beads"
        beads.mkdir(parents=True)
        (self.repo / ".beads").symlink_to(beads)
        (self.repo / ".git" / "info" / "exclude").write_text(".beads\n")

    def issues(self):
        f = self.e.home / "bd-issues.json"
        return json.loads(f.read_text()) if f.exists() else []

    def creates(self):
        f = self.e.home / "bd.log"
        rows = [json.loads(l) for l in f.read_text().splitlines()] if f.exists() else []
        return [r for r in rows if r["argv"][:1] == ["create"]]

    def coordinators(self):
        return [x for x in self.e.sessions() if x["role"] == "coordinator"]

    def test_setup_records_one_onboarding_issue_and_starts_no_agent(self):
        r = self.e.run(str(self.repo), "--private", "secrets/**", adapt=True, env_extra={"STUB_GH": "PRIVATE"})
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(self.e.agent_runs(), [])  # no claude -p: setup adapts nothing itself
        self.assertEqual(git("log", "--format=%s", cwd=self.repo), "init")  # and commits nothing for it
        self.assertFalse((self.repo / ".lane-control" / "project.md").exists())
        self.assertFalse((self.repo / GENERATED).exists())
        [issue] = self.issues()
        self.assertEqual(issue["labels"], ["onboarding"])
        self.assertEqual(issue["issue_type"], "task")
        self.assertIn("app", issue["title"])
        body = issue["description"]
        self.assertIn(str(load().TEMPLATES / "prompt.md").replace(str(ROOT), ""), body)  # the brief, by its path
        self.assertIn("private", body)  # the visibility gh gave
        self.assertIn("secrets/**", body)  # the --private globs
        self.assertIn("deep", body)
        self.assertEqual({c["cwd"] for c in self.creates()}, {str(self.repo)})  # the project's own beads
        self.assertRegex(r.stdout, r"onboarding: recorded")
        first = self.coordinators()[0]["argv"][-1]
        self.assertIn("app-1", first)  # the coordinator is told its first lane

    def test_a_rerun_records_no_second_issue(self):
        self.assertEqual(self.e.run(str(self.repo), adapt=True).returncode, 0)
        r = self.e.run(str(self.repo), adapt=True)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(len(self.issues()), 1)
        self.assertRegex(r.stdout, r"onboarding: exists\s+.*app-1")

    def test_an_onboarded_project_gets_nothing_new(self):
        onboard_by_hand(self.repo)
        r = self.e.run(str(self.repo), adapt=True)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(self.creates(), [])
        self.assertEqual(self.e.agent_runs(), [])
        self.assertEqual(git("log", "-1", "--format=%s", cwd=self.repo), "onboarded")

    def test_readapt_records_it_again_for_an_onboarded_project(self):
        onboard_by_hand(self.repo)
        r = self.e.run(str(self.repo), "--readapt", adapt=True)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(len(self.issues()), 1)
        self.assertIn("already", self.issues()[0]["description"])  # the lane keeps the owner's edits

    def test_skip_adapt_records_nothing(self):
        r = self.e.run(str(self.repo))  # --skip-adapt
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(self.creates(), [])

    def test_no_beads_says_so_and_still_starts_the_coordinator(self):
        (self.repo / ".beads").unlink()
        r = self.e.run(str(self.repo), adapt=True)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(self.creates(), [])
        self.assertRegex(r.stdout, r"onboarding: skipped\s+.*beads")
        self.assertEqual(len(self.coordinators()), 1)

    def test_a_failing_bd_is_said_and_stops_nothing(self):
        r = self.e.run(str(self.repo), adapt=True, env_extra={"STUB_BD_FAIL": "1"})
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(self.issues(), [])
        self.assertRegex(r.stdout, r"onboarding: skipped\s+.*no beads database found")

    def test_an_attached_repo_without_beads_gets_its_issue_in_the_projects_beads_with_how_to_carry_it(self):
        other = self.e.repo("plugins")
        r = self.e.run(str(self.repo), "--with", str(other), adapt=True)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        titles = [i["title"] for i in self.issues()]
        self.assertEqual(len(titles), 2, titles)
        body = next(i for i in self.issues() if "plugins" in i["title"])["description"]
        self.assertIn(str(other), body)
        # r1 M4: its lane's bd cannot see the project's beads, so the item says who carries it
        self.assertIn("the coordinator puts its whole text into the lane's brief", body)
        self.assertEqual({c["cwd"] for c in self.creates()}, {str(self.repo)})

    def test_an_attached_repo_with_beads_gets_its_issue_in_its_own_beads(self):
        # r1 M4: its lane runs `bd show <id>` in its own folder (native-orca-lanes: never moved between repos)
        other = self.e.repo("plugins")
        (self.e.home / "plugins-beads" / ".beads").mkdir(parents=True)
        (other / ".beads").symlink_to(self.e.home / "plugins-beads" / ".beads")
        (other / ".git" / "info" / "exclude").write_text(".beads\n")
        r = self.e.run(str(self.repo), "--with", str(other), adapt=True)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        mine = next(i for i in self.issues() if "plugins" in i["title"])
        self.assertEqual(mine["beads"], str((self.e.home / "plugins-beads" / ".beads").resolve()))
        self.assertNotIn("whole text into the lane's brief", mine["description"])
        self.assertEqual({c["cwd"] for c in self.creates()}, {str(self.repo), str(other)})
        self.assertIn(f"in {other}'s own beads", self.coordinators()[0]["argv"][-1])

    def test_a_same_named_attached_repo_gets_an_issue_of_its_own(self):
        # r1 m2: the duplicate check is by the repo's path, not its folder name
        other = self.e.home / "elsewhere" / "app"
        other.mkdir(parents=True)
        git("init", "-q", "-b", "main", cwd=other)
        git("commit", "-q", "--allow-empty", "-m", "init", cwd=other)
        r = self.e.run(str(self.repo), "--with", str(other), adapt=True)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(len(self.issues()), 2, self.issues())
        self.assertTrue(any(str(other) in i["title"] for i in self.issues()))

    def test_a_deferred_issue_is_not_filed_again(self):
        # r1 n1
        self.assertEqual(self.e.run(str(self.repo), adapt=True).returncode, 0)
        self.set_issue(status="deferred")
        r = self.e.run(str(self.repo), adapt=True)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(len(self.issues()), 1)
        self.assertRegex(r.stdout, r"onboarding: exists\s+app-1")

    def set_issue(self, **kw):
        f = self.e.home / "bd-issues.json"
        rows = json.loads(f.read_text())
        rows[0].update(kw)
        f.write_text(json.dumps(rows))

    def test_a_private_glob_added_later_reaches_the_open_issue(self):
        # r1 M1: an open item's text follows what setup knows now
        self.assertEqual(self.e.run(str(self.repo), adapt=True).returncode, 0)
        r = self.e.run(str(self.repo), "--private", "secrets/**", adapt=True)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertRegex(r.stdout, r"onboarding: updated\s+app-1")
        self.assertEqual(len(self.issues()), 1)
        self.assertIn("secrets/**", self.issues()[0]["description"])
        r = self.e.run(str(self.repo), adapt=True)  # nothing new: left as it is
        self.assertRegex(r.stdout, r"onboarding: exists\s+app-1")

    def test_an_issue_whose_lane_runs_is_updated_and_the_owner_told(self):
        self.assertEqual(self.e.run(str(self.repo), adapt=True).returncode, 0)
        self.set_issue(status="in_progress")
        r = self.e.run(str(self.repo), "--private", "secrets/**", adapt=True)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertRegex(r.stdout, r"onboarding: updated\s+app-1.*while its lane runs: tell the coordinator")
        self.assertIn("secrets/**", self.issues()[0]["description"])

    def lane_spawn_stub(self):
        f = self.e.home / "lane-spawn-stub"
        f.write_text('#!/bin/sh\necho "$@" >> "$HOME/lane-spawn.log"\n')
        f.chmod(0o755)
        return f

    def test_a_running_coordinator_is_told_of_a_new_issue_by_message(self):
        # r1 M5: the kickoff reaches only a coordinator started now; one already running gets a reread message, which
        # its persona answers by looking for an onboarding issue. Nothing is typed into its terminal
        self.assertEqual(self.e.run(str(self.repo)).returncode, 0)  # --skip-adapt: started, nothing recorded
        r = self.e.run(str(self.repo), adapt=True, env_extra={"ORCA_TERMINAL_HANDLE": "term_9",
                                                              "LANE_SPAWN": str(self.lane_spawn_stub())})
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertRegex(r.stdout, r"session coordinator: exists")
        self.assertRegex(r.stdout, r"onboarding: told\s+app coordinator: a reread message.*app-1")
        self.assertEqual((self.e.home / "lane-spawn.log").read_text(), f"coordinator reread {self.repo}\n")
        self.assertFalse([c for c in self.e.calls() if c.startswith("orca terminal send")], self.e.calls())

    def test_outside_orca_the_owner_gets_the_command_that_tells_it(self):
        self.assertEqual(self.e.run(str(self.repo)).returncode, 0)
        env = {k: v for k, v in self.e.env.items() if k != "ORCA_TERMINAL_HANDLE"}
        r = subprocess.run([sys.executable, str(SETUP), str(self.repo)], env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertRegex(r.stdout, r"onboarding: tell\s+.*app-1.*`lane-control coordinator reread app` in an Orca "
                                   r"terminal")
        r = self.e.run(str(self.repo), adapt=True)  # nothing new: nothing said again
        self.assertNotIn("onboarding: tell", r.stdout)

    def test_the_preflight_row_covers_every_repo_of_the_run(self):
        # r1 m5: the main repo onboarded, an attached one not: the row is there, and says exists once it is recorded
        onboard_by_hand(self.repo)
        other = self.e.repo("plugins")
        r = self.e.run(str(self.repo), "--with", str(other), adapt=True)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertRegex(r.stdout, r"preflight onboarding: makes \(plugins: ")
        r = self.e.run(str(self.repo), adapt=True)
        self.assertRegex(r.stdout, r"preflight onboarding: exists \(plugins: open as app-1")

    def test_an_ignored_generated_file_stops_the_run_before_anything(self):
        # r1 m3: the lane could not commit it
        (self.repo / ".gitignore").write_text(f"{GENERATED}\n")
        git("add", ".gitignore", cwd=self.repo)
        git("commit", "-q", "-m", "ignore", cwd=self.repo)
        r = self.e.run(str(self.repo), adapt=True)
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertRegex(r.stdout, r"preflight files: stop \(.*gitignored")
        self.assertEqual(self.issues(), [])
        self.assertEqual(self.coordinators(), [])

    def test_files_an_unfinished_old_onboarding_left_stop_the_run(self):
        # r1 m6: the pull of the lane's merge would be refused over them
        (self.repo / ".lane-control" / "additions").mkdir(parents=True)
        (self.repo / ".lane-control" / "project.md").write_text("half\n")
        (self.repo / GENERATED).write_text("half\n")
        r = self.e.run(str(self.repo), adapt=True)
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertRegex(r.stdout, r"preflight files: stop \(.*unfinished onboarding \(.lane-control/project.md, "
                                   + re.escape(GENERATED))
        self.assertEqual(self.issues(), [])

    def guarded(self, *args):
        self.e.set_state(git_worktrees=True)
        r = self.e.run(str(self.repo), *args, adapt=True)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        rows = [w for w in json.loads(self.e.state.read_text())["worktrees"] if w["name"] == "onboard-app"]
        self.assertEqual(len(rows), 1, rows)
        return r, Path(rows[0]["path"])

    def test_the_onboarding_lane_gets_a_guarded_worktree_of_its_own(self):
        # r1 B1: --private, git-ignored and .env paths are denied to the lane and its reviewer by files setup writes
        # in their worktree before anyone starts there, which nothing in it can change
        (self.repo / "secrets").mkdir()
        (self.repo / "secrets" / "key.txt").write_text("k\n")
        (self.repo / ".env.local").write_text("TOKEN=x\n")
        (self.repo / ".env.example").write_text("TOKEN=\n")
        (self.repo / ".gitignore").write_text("data/\n.env\n")
        git("add", "secrets", ".env.local", ".env.example", ".gitignore", cwd=self.repo)
        git("commit", "-q", "-m", "files", cwd=self.repo)
        (self.repo / "data").mkdir()
        (self.repo / "data" / "rows.csv").write_text("x\n")
        (self.repo / ".env").write_text("SECRET=1\n")
        r, wt = self.guarded("--private", "secrets/**")
        made = next(json.loads(l) for l in Path(str(self.e.log) + ".argv").read_text().splitlines()
                    if json.loads(l)[1:3] == ["worktree", "create"])
        self.assertEqual(made[made.index("--setup") + 1], "skip")  # the lane runs no project code
        self.assertEqual(made[made.index("--parent-worktree") + 1], f"path:{self.repo}")
        cl = json.loads((wt / ".claude" / "settings.local.json").read_text())
        deny = cl["permissions"]["deny"]
        for path in (wt / "secrets" / "key.txt", wt / ".env.local", self.repo / ".env", self.repo / "secrets/key.txt"):
            self.assertIn(f"Read(/{path})", deny)
            self.assertIn(f"Edit(/{path})", deny)
        self.assertIn(f"Read(/{self.repo}/data/**)", deny)
        self.assertIn(f"Read(/{wt}/secrets/**)", deny)  # the glob itself too
        self.assertFalse([d for d in deny if ".env.example" in d or ".beads" in d], deny)  # a template; bd needs it
        self.assertIn(f"Edit(/{wt}/.claude/**)", deny)  # the guard itself
        self.assertIn("Bash(git show:*)", deny)
        box = cl["sandbox"]
        self.assertEqual((box["enabled"], box["failIfUnavailable"], box["allowUnsandboxedCommands"]),
                         (True, True, False))
        self.assertIn(str(self.repo / ".env"), box["filesystem"]["denyRead"])
        self.assertIn(str(wt / "secrets" / "key.txt"), box["filesystem"]["denyRead"])
        self.assertIn(f"{wt}/.claude", box["filesystem"]["denyWrite"])
        common = self.repo / ".git"  # a commit and the lane's bd write there; git's config and hooks stay unwritable
        self.assertIn(f"{common}/objects", box["filesystem"]["allowWrite"])
        self.assertIn(str((self.e.home / "app-beads" / ".beads").resolve()), box["filesystem"]["allowWrite"])
        self.assertFalse([w for w in box["filesystem"]["allowWrite"] if w.endswith(("config", "hooks"))])
        self.assertIn("orca orchestration send *", box["excludedCommands"])
        oc = json.loads((wt / "opencode.json").read_text())["permission"]
        self.assertEqual(oc["bash"], "deny")
        self.assertEqual(oc["read"][str(self.repo / ".env")], "deny")
        self.assertEqual(git("status", "--porcelain", cwd=wt), "")  # both git-excluded: the lane cannot commit them
        body = self.issues()[0]["description"]
        self.assertIn(f"Worktree: {wt}", body)
        self.assertIn("never on OpenCode", body)
        self.assertRegex(r.stdout, rf"onboarding: guarded\s+{re.escape(str(wt))}")
        r = self.e.run(str(self.repo), adapt=True)  # a rerun finds the worktree and writes the guard again
        self.assertRegex(r.stdout, rf"onboarding: guarded\s+{re.escape(str(wt))}")
        self.assertEqual(sum(1 for l in Path(str(self.e.log) + ".argv").read_text().splitlines()
                             if json.loads(l)[1:3] == ["worktree", "create"]), 1)

    def test_a_file_that_is_not_the_guard_is_never_written_over(self):
        r, wt = self.guarded()
        (wt / "opencode.json").write_text("{}\n")
        r = self.e.run(str(self.repo), adapt=True)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertRegex(r.stdout, r"onboarding: warning\s+app: no guarded worktree for its lane \(.*is not the guard")
        self.assertEqual((wt / "opencode.json").read_text(), "{}\n")
        self.assertIn("Worktree: none yet", self.issues()[0]["description"])  # the lane waits; never elsewhere

    def test_the_old_agent_flags_are_ignored_with_a_note(self):
        r = self.e.run(str(self.repo), "--adapter", "claude/sonnet", "--adapt-reviewer", "claude/opus", adapt=True)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("--adapter ignored", r.stderr)
        self.assertIn("--adapt-reviewer ignored", r.stderr)


# --- Task 3.3 ------------------------------------------------------------------------------------------------------

class StartTests(Case):
    def session(self, role):
        found = [x for x in self.e.sessions() if x["role"] == role]
        self.assertEqual(len(found), 1, self.e.sessions())
        return found[0]

    def create(self, title):
        found = [c for c in self.e.creates() if opt(c, "--title") == title]
        self.assertEqual(len(found), 1, self.e.creates())
        return found[0]

    def test_coordinator_starts_in_an_orca_terminal_with_title_markers_and_name(self):
        r = self.e.run(str(self.repo), "--no-design-lead")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        c = self.create("app coordinator")
        self.assertEqual(opt(c, "--worktree"), f"path:{self.repo}")
        launcher = shlex.split(opt(c, "--command"))
        self.assertEqual(launcher[0], "sh")
        self.assertTrue(Path(launcher[1]).is_relative_to(self.e.store(self.repo)), launcher)
        s = self.session("coordinator")
        persona = self.repo / ".lane-control" / "settings.md"
        cur = self.e.home / ".local" / "share" / "lane-control" / "current"
        listed = s["persona"].split(":")  # the shared persona, read in place, then the project's own files
        self.assertEqual(listed[:2], [f"{cur}/orchestrators/native-orca/personas/coordinator.md", str(persona)])
        self.assertEqual((s["bin"], s["cwd"]), ("claude", str(self.repo)))
        argv = s["argv"]
        self.assertEqual(argv[:4], ["--model", "opus", "--permission-mode", "auto"])
        self.assertEqual(opt(argv, "--name"), "app coordinator")
        self.assertIn(str(persona), argv[-1])  # the first message names the persona
        calls = self.e.calls()
        self.assertTrue(any(c.startswith("orca orchestration run-create --objective app coordinator") for c in calls))
        run_at = next(i for i, c in enumerate(calls) if "run-create" in c)
        self.assertLess(run_at, calls.index("session claude coordinator"))  # its Run before the agent, same terminal
        self.assertFalse([c for c in calls if c.startswith("orca terminal send")])

    def test_run_id_is_recorded_in_the_store(self):
        r = self.e.run(str(self.repo))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        runs = self.e.settings(self.repo)["runs"]
        # n1: a launcher holds the first message (it may carry the owner's open questions): gone once its Run is in
        self.assertEqual(sorted((self.e.store(self.repo) / "launch").iterdir()), [])
        objectives = {x["runId"]: x["objective"] for x in json.loads(self.e.state.read_text())["runs"]}
        self.assertEqual(objectives[runs["coordinator"]], "app coordinator")
        self.assertEqual(list(runs), ["coordinator"])

    def test_opencode_coordinator_starts_with_opencode2_and_its_prompt(self):
        r = self.e.run(str(self.repo), "--coordinator", "opencode/gw/m1", "--no-design-lead")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        s = self.session("coordinator")
        self.assertEqual(s["bin"], "opencode2")
        self.assertEqual(s["argv"][:2], ["--standalone", "--auto"])
        self.assertIn(str(self.repo / ".lane-control" / "settings.md"), opt(s["argv"], "--prompt"))
        self.assertNotIn("--name", s["argv"])

    def test_an_opencode_coordinator_gets_the_project_level_plugin_in_its_checkout(self):
        r = self.e.run(str(self.repo), "--coordinator", "opencode/gw/m1",
                       env_extra={"LANE_OPENCODE_PLUGIN": "project"})
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        plugin = Path(".opencode") / "plugins" / "lane-persona.js"
        self.assertTrue((self.repo / plugin).is_file())
        self.assertFalse((self.e.home / ".config" / "opencode" / "plugins").exists())  # user folder untouched
        self.assertIn("/.opencode/plugins/lane-persona.js", (self.repo / ".git" / "info" / "exclude").read_text())
        self.assertTrue((self.repo / ".opencode" / "plugins" / "lane-away-guard.js").is_file())
        self.assertIn("/.opencode/plugins/lane-away-guard.js", (self.repo / ".git" / "info" / "exclude").read_text())

    def test_a_user_level_opencode_coordinator_needs_nothing_in_its_checkout(self):
        r = self.e.run(str(self.repo), "--coordinator", "opencode/gw/m1")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertFalse((self.repo / ".opencode").exists())
        self.assertTrue((self.e.home / ".config" / "opencode" / "plugins" / "lane-persona.js").is_file())

    def test_only_the_coordinator_starts_and_no_worktree_is_made(self):
        self.e.run(str(self.repo))
        self.assertEqual([opt(c, "--title") for c in self.e.creates()], ["app coordinator"])
        self.assertFalse([c for c in self.e.calls() if c.startswith("orca worktree create")])

    def test_no_start_starts_nothing(self):
        r = self.e.run(str(self.repo), "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.e.creates(), [])
        self.assertEqual(self.e.sessions(), [])

    def test_trust_folder_records_trust_before_the_start(self):
        self.e.trust(self.repo, accepted=False)
        r = self.e.run(str(self.repo))
        self.assertEqual(r.returncode, 1)
        self.assertIn("--trust-folder", r.stderr)
        self.assertEqual(self.e.creates(), [])
        r = self.e.run(str(self.repo), "--trust-folder")
        self.assertEqual(r.returncode, 0, r.stderr)
        cfg = json.loads((self.e.home / ".claude.json").read_text())
        self.assertTrue(cfg["projects"][str(self.repo)]["hasTrustDialogAccepted"])
        self.assertTrue(self.e.creates())

    def test_a_running_session_is_not_started_twice(self):
        self.e.set_state(terminals=[{"handle": "term_9", "title": "✳ app coordinator",
                                     "worktreePath": str(self.repo), "agentIdentity": "claude"}])
        agent = self.e.proc / "4001"  # its agent runs: the title and Orca's mark alone are not enough (lc-l78.1)
        agent.mkdir()
        (agent / "cmdline").write_bytes(b"claude\0")
        (agent / "environ").write_bytes(b"LANE_ROLE=coordinator\0")
        (agent / "cwd").symlink_to(self.repo)
        r = self.e.run(str(self.repo), "--no-design-lead")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.e.creates(), [])
        self.assertIn("exists", r.stdout)

    def test_where_to_run_is_one_seam(self):
        m = load()
        self.assertEqual(m.Place().argv("terminal", "list"), [m.ORCA, "terminal", "list"])
        # phase 6: a host's Place routes the same calls to its paired Orca server (tests/test_remote_native.py)
        self.assertEqual(m.Place("box").argv("terminal", "list"), [m.ORCA, "terminal", "list", "--environment", "box"])


# --- Task 3.4 ------------------------------------------------------------------------------------------------------

def session_record(e, checkout, role, harness):
    """Where the persona hook (Claude) or plugin (OpenCode) records a marked session's id."""
    core = str(ROOT / "core")
    if core not in sys.path:
        sys.path.insert(0, core)
    import harnesses
    with mock.patch.dict(os.environ, {"XDG_STATE_HOME": e.env["XDG_STATE_HOME"]}):
        return harnesses.session_record(checkout, role, harness)


class NativeSkillTests(Case):
    """UP-7: project-setup installs the native lane skill."""

    def skill(self):
        return self.e.home / ".agents" / "skills" / "native-orca-lanes"

    def test_setup_installs_the_native_lane_skill_for_claude_and_opencode(self):
        r = self.e.run(str(self.repo), "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        src = ROOT / "orchestrators" / "native-orca"
        self.assertEqual((self.skill() / "SKILL.md").read_text(),
                         (src / "skills" / "native-orca-lanes" / "SKILL.md").read_text())
        self.assertEqual((self.skill() / "brief.md").read_text(), (src / "templates" / "lane-brief.md").read_text())
        for agent_dir in (self.e.home / ".claude" / "skills", Path(self.e.env["XDG_CONFIG_HOME"]) / "opencode" / "skills"):
            link = agent_dir / "native-orca-lanes"
            self.assertTrue(link.is_symlink(), link)
            self.assertEqual(link.resolve(), self.skill().resolve())
        self.assertIn("skills: created", r.stdout)
        self.assertFalse((self.e.home / ".agents" / "skills" / "orca-cotal-lanes").exists())

    def test_setup_installs_the_away_improve_skill_with_its_templates_for_claude_and_opencode(self):
        r = self.e.run(str(self.repo), "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        skill = self.e.home / ".agents" / "skills" / "away-improve"
        src = ROOT / "orchestrators" / "native-orca" / "skills" / "away-improve" / "SKILL.md"
        self.assertEqual((skill / "SKILL.md").read_text(), src.read_text())
        for name in ("away-innovation.md", "away-scout-brief.md", "away-build-brief.md", "away-entry.md"):
            self.assertEqual((skill / name).read_text(), (ROOT / "core" / "templates" / name).read_text(), name)
        for agent_dir in (self.e.home / ".claude" / "skills", Path(self.e.env["XDG_CONFIG_HOME"]) / "opencode" / "skills"):
            link = agent_dir / "away-improve"
            self.assertTrue(link.is_symlink(), link)
            self.assertEqual(link.resolve(), skill.resolve())
        self.assertIn("away-improve", r.stdout)

    def test_each_skill_is_a_link_into_the_installed_tree(self):
        # EASE-2: read in place, so an update moves every project's skills at once; no copy to drift
        self.assertEqual(self.e.run(str(self.repo), "--no-start").returncode, 0)
        cur = self.e.home / ".local" / "share" / "lane-control" / "current"
        for name, rel in (("native-orca-lanes", "orchestrators/native-orca/skills/native-orca-lanes"),
                          ("component-gallery", "core/skills/component-gallery"),
                          ("away-improve", "orchestrators/native-orca/skills/away-improve")):
            link = self.skill().parent / name
            self.assertTrue(link.is_symlink(), name)
            self.assertEqual(os.readlink(link), str(cur / rel))

    def test_a_skill_folder_an_older_version_copied_becomes_the_link(self):  # R1-09: nothing stale stays
        self.assertEqual(self.e.run(str(self.repo), "--no-start").returncode, 0)
        old = self.skill().parent / "away-improve"
        old.unlink()
        old.mkdir()
        (old / "SKILL.md").write_text("old\n")
        (old / "AWAY-LOG.md").write_text("an old template that says the log lives at the root of the branch\n")
        r = self.e.run(str(self.repo), "--refresh", adapt=True)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertTrue(old.is_symlink())
        self.assertFalse((old / "AWAY-LOG.md").exists())
        self.assertTrue((old / "away-entry.md").exists())
        self.assertIn("skills: updated", r.stdout)


class DesignKitInstallTests(Case):
    """The design kit (docs/superpowers/specs/2026-11-21-design-kit-design.md): the gallery skill with the design
    file template, the frontend brief next to the lane brief, design-shots with the lane tools, the design reviewer."""

    def test_setup_installs_the_gallery_skill_with_the_design_template(self):
        r = self.e.run(str(self.repo), "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        skill = self.e.home / ".agents" / "skills" / "component-gallery"
        self.assertEqual((skill / "SKILL.md").read_text(),
                         (ROOT / "core" / "skills" / "component-gallery" / "SKILL.md").read_text())
        self.assertEqual((skill / "DESIGN.md").read_text(), (ROOT / "core" / "templates" / "DESIGN.md").read_text())
        for agent_dir in (self.e.home / ".claude" / "skills", Path(self.e.env["XDG_CONFIG_HOME"]) / "opencode" / "skills"):
            self.assertEqual((agent_dir / "component-gallery").resolve(), skill.resolve())
        self.assertIn("component-gallery", r.stdout)

    def test_the_frontend_brief_sits_next_to_the_lane_brief(self):
        self.assertEqual(self.e.run(str(self.repo), "--no-start").returncode, 0)
        lanes = self.e.home / ".agents" / "skills" / "native-orca-lanes"
        self.assertEqual((lanes / "frontend-brief.md").read_text(),
                         (ROOT / "core" / "templates" / "frontend-brief.md").read_text())

    def test_design_shots_is_a_lane_tool(self):
        self.assertEqual(self.e.run(str(self.repo), "--no-start").returncode, 0)
        tool = self.e.home / ".agents" / "bin" / "design-shots"
        self.assertEqual(tool.read_bytes(), (CORE / "design-shots").read_bytes())
        self.assertTrue(os.access(tool, os.X_OK))

    def test_the_design_reviewer_is_pinned_like_the_reviewer_and_nothing_shows_in_git(self):
        r = self.e.run(str(self.repo), "--reviewer", "claude/sonnet", "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        text = (self.repo / ".lane-control" / "settings.md").read_text()
        self.assertIn("Reviewers: claude/sonnet by default (a reviewer, the design reviewer, a debugger lane)", text)
        self.assertIn("(reviewer, design-reviewer, debugger)", text)
        self.assertEqual(git("status", "--porcelain", "--untracked-files=all", cwd=self.repo), "")


class DesignSkillsTests(Case):
    """Setup installs the three design skills for Claude and OpenCode from their upstream repos at pinned commits
    (design-kit spec, section 9). Local git repos stand in for upstream; everything is under the temp HOME."""

    def upstream(self, name, path, body="---\nname: x\ndescription: y\n---\nv1\n"):
        d = self.e.home / "upstream" / name
        (d / path).mkdir(parents=True)
        (d / path / "SKILL.md").write_text(body)
        (d / path / "scripts").mkdir()
        (d / path / "scripts" / "search.py").write_text("print(1)\n")
        (d / "screenshots").mkdir()
        (d / "screenshots" / "big.png").write_bytes(b"x" * 1000)
        (d / "LICENSE").write_text("the upstream licence\n")
        git("init", "-q", "-b", "main", cwd=d)
        git("add", "-A", cwd=d)
        git("commit", "-q", "-m", "v1", cwd=d)
        return d, git("rev-parse", "HEAD", cwd=d)

    def table(self, *rows):
        f = self.e.home / "design-skills.tsv"
        f.write_text("# name\turl\tcommit\tpath\tlicence\tclaude_plugin\n" +
                     "".join("\t".join(r) + "\n" for r in rows))

    def skills(self):
        return self.e.home / ".agents" / "skills"

    def test_installs_a_sparse_pinned_checkout_linked_for_opencode_and_claude(self):
        d, sha = self.upstream("fd", "plugins/frontend-design/skills/frontend-design")
        self.table(("frontend-design", f"file://{d}", sha, "plugins/frontend-design/skills/frontend-design",
                    "Apache-2.0", "frontend-design@claude-plugins-official"))
        r = self.e.run(str(self.repo), "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        link = self.skills() / "frontend-design"
        src = self.e.home / ".agents" / "skill-sources" / f"frontend-design@{sha[:12]}"
        self.assertTrue(link.is_symlink())
        self.assertEqual(link.resolve(), (src / "plugins/frontend-design/skills/frontend-design").resolve())
        self.assertEqual((link / "SKILL.md").read_text().splitlines()[-1], "v1")
        self.assertTrue((link / "scripts" / "search.py").is_file())
        self.assertFalse((src / "screenshots").exists())  # only the skill's own folder is checked out
        self.assertEqual((src / "LICENSE").read_text(), "the upstream licence\n")  # and the repo's licence (n1)
        self.assertEqual((self.e.home / ".claude" / "skills" / "frontend-design").resolve(), link.resolve())
        self.assertFalse((Path(self.e.env["XDG_CONFIG_HOME"]) / "opencode" / "skills" / "frontend-design").exists())
        self.assertIn("design-skills: created", r.stdout)
        self.assertIn("frontend-design created", r.stdout)

    def test_a_rerun_changes_nothing_and_a_new_pin_updates_it(self):
        d, sha = self.upstream("mwg", "skills/modern-web-guidance")
        self.table(("modern-web-guidance", f"file://{d}", sha, "skills/modern-web-guidance", "Apache-2.0", "-"))
        self.assertEqual(self.e.run(str(self.repo), "--no-start").returncode, 0)
        r = self.e.run(str(self.repo), "--no-start")
        self.assertIn("design-skills: exists", r.stdout)
        (d / "skills/modern-web-guidance/SKILL.md").write_text("---\nname: x\ndescription: y\n---\nv2\n")
        git("commit", "-q", "-am", "v2", cwd=d)
        sha2 = git("rev-parse", "HEAD", cwd=d)
        self.table(("modern-web-guidance", f"file://{d}", sha2, "skills/modern-web-guidance", "Apache-2.0", "-"))
        r = self.e.run(str(self.repo), "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("modern-web-guidance updated", r.stdout)
        self.assertEqual((self.skills() / "modern-web-guidance" / "SKILL.md").read_text().splitlines()[-1], "v2")
        sources = sorted(p.name for p in (self.e.home / ".agents" / "skill-sources").iterdir())
        self.assertEqual(sources, [f"modern-web-guidance@{sha2[:12]}"])  # our older checkout is gone

    def test_the_owners_own_install_is_left_alone(self):
        d, sha = self.upstream("mwg", "skills/modern-web-guidance")
        self.table(("modern-web-guidance", f"file://{d}", sha, "skills/modern-web-guidance", "Apache-2.0", "-"))
        own = self.skills() / "modern-web-guidance"
        own.mkdir(parents=True)
        (own / "SKILL.md").write_text("the owner's\n")
        r = self.e.run(str(self.repo), "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertFalse(own.is_symlink())
        self.assertEqual((own / "SKILL.md").read_text(), "the owner's\n")
        self.assertIn("modern-web-guidance exists (not lane-control's)", r.stdout)
        self.assertFalse((self.e.home / ".agents" / "skill-sources").exists())

    def test_no_claude_link_when_claude_has_the_plugin(self):
        d, sha = self.upstream("ux", ".claude/skills/ui-ux-pro-max")
        self.table(("ui-ux-pro-max", f"file://{d}", sha, ".claude/skills/ui-ux-pro-max", "MIT",
                    "ui-ux-pro-max@ui-ux-pro-max-skill"))
        plugins = self.e.home / ".claude" / "plugins"
        plugins.mkdir(parents=True)
        (plugins / "installed_plugins.json").write_text(json.dumps(
            {"version": 2, "plugins": {"ui-ux-pro-max@ui-ux-pro-max-skill": [{"scope": "user"}]}}))
        r = self.e.run(str(self.repo), "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertTrue((self.skills() / "ui-ux-pro-max").is_symlink())  # OpenCode's
        self.assertFalse((self.e.home / ".claude" / "skills" / "ui-ux-pro-max").exists())  # Claude has its plugin

    def test_a_failed_fetch_is_named_and_setup_goes_on(self):
        self.table(("frontend-design", f"file://{self.e.home}/nowhere", "0" * 40, "skills/x", "Apache-2.0", "-"))
        r = self.e.run(str(self.repo), "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("design-skills: missing", r.stdout)
        self.assertIn("frontend-design missing", r.stdout)
        self.assertFalse((self.skills() / "frontend-design").exists())
        self.assertEqual(list((self.e.home / ".agents" / "skill-sources").glob("*")), [])
        self.assertTrue((self.repo / ".lane-control" / "settings.md").exists())

    def test_an_existing_claude_skill_of_that_name_is_left_alone(self):
        # review m6
        d, sha = self.upstream("mwg", "skills/modern-web-guidance")
        self.table(("modern-web-guidance", f"file://{d}", sha, "skills/modern-web-guidance", "Apache-2.0", "-"))
        own = self.e.home / ".claude" / "skills" / "modern-web-guidance"
        own.mkdir(parents=True)
        (own / "SKILL.md").write_text("the owner's\n")
        r = self.e.run(str(self.repo), "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertTrue((self.skills() / "modern-web-guidance").is_symlink())  # OpenCode's is still installed
        self.assertFalse(own.is_symlink())
        self.assertEqual((own / "SKILL.md").read_text(), "the owner's\n")

    def test_a_dangling_link_of_ours_is_fetched_again(self):
        # review m6: the checkout under skill-sources was removed by hand; the link of ours points at nothing
        d, sha = self.upstream("mwg", "skills/modern-web-guidance")
        self.table(("modern-web-guidance", f"file://{d}", sha, "skills/modern-web-guidance", "Apache-2.0", "-"))
        self.assertEqual(self.e.run(str(self.repo), "--no-start").returncode, 0)
        src = self.e.home / ".agents" / "skill-sources" / f"modern-web-guidance@{sha[:12]}"
        shutil.rmtree(src)
        link = self.skills() / "modern-web-guidance"
        self.assertTrue(link.is_symlink() and not link.exists())
        r = self.e.run(str(self.repo), "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("modern-web-guidance updated", r.stdout)
        self.assertEqual((link / "SKILL.md").read_text().splitlines()[-1], "v1")

    def test_a_bad_row_is_refused_before_any_git_runs(self):
        # review m2: LANE_DESIGN_SKILLS can replace the table, so the code checks each row, not only the shipped file
        d, sha = self.upstream("mwg", "skills/modern-web-guidance")
        good = ("modern-web-guidance", f"file://{d}", sha, "skills/modern-web-guidance", "Apache-2.0", "-")
        bad = {"a/b": ("a/b",) + good[1:], "star": ("*",) + good[1:], "dots": ("..",) + good[1:],
               "branch": ("bad-commit-branch", good[1], "main") + good[3:],
               "short": ("bad-commit-short", good[1], sha[:12]) + good[3:],
               "up": ("bad-path-up", good[1], sha, "skills/../../x") + good[4:],
               "abs": ("bad-path-abs", good[1], sha, "/etc") + good[4:],
               "ext": ("bad-url-ext", "ext::sh -c 'touch pwned'", sha) + good[3:],
               "http": ("bad-url-http", "http://example.com/x.git", sha) + good[3:],
               "dash": ("bad-url-dash", "-uhttps://x", sha) + good[3:]}
        self.table(*bad.values(), good)
        r = self.e.run(str(self.repo), "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("modern-web-guidance created", r.stdout)
        self.assertEqual(r.stdout.count("refused:"), len(bad), r.stdout)
        sources = sorted(p.name for p in (self.e.home / ".agents" / "skill-sources").iterdir())
        self.assertEqual(sources, [f"modern-web-guidance@{sha[:12]}"])
        self.assertEqual(sorted(p.name for p in self.skills().iterdir() if not p.name.startswith(".")),
                         sorted(["modern-web-guidance", "native-orca-lanes", "component-gallery", "away-improve"]))
        self.assertEqual(list(self.e.home.rglob("pwned")), [])

    def test_the_shipped_table_needs_https(self):
        m = load()
        row = ("frontend-design", "file:///tmp/x", "0" * 40, "skills/frontend-design", "Apache-2.0", "-")
        self.assertIn("https", m.bad_skill_row(row, override=False))
        self.assertIsNone(m.bad_skill_row(row, override=True))  # a test's local stand-in for upstream
        self.assertIsNone(m.bad_skill_row(("x", "https://github.com/a/b.git", "0" * 40, "s/x", "MIT", "-"), False))

    def test_the_real_table_pins_upstream_repos_with_open_licences(self):
        rows = [l.split("\t") for l in (ROOT / "core" / "design-skills.tsv").read_text().splitlines()
                if l and not l.startswith("#")]
        self.assertEqual(sorted(r[0] for r in rows), ["frontend-design", "modern-web-guidance", "ui-ux-pro-max"])
        for name, url, commit, path, licence, plugin in rows:
            self.assertTrue(url.startswith("https://github.com/") and url.endswith(".git"), url)
            self.assertRegex(commit, r"^[0-9a-f]{40}$")
            self.assertTrue(path.endswith(name), path)
            self.assertIn(licence, ("Apache-2.0", "MIT"))
            self.assertTrue(plugin == "-" or plugin.startswith(name + "@"), plugin)


class RetireDesignLeadTests(Case):
    """A project set up with a design lead: re-running setup retires it without deleting anything silently (design-kit
    spec, section 8). The additions move into DESIGN.md only on the owner's yes; a running session is never stopped."""

    ADD = ".lane-control/additions/design-lead.md"
    BODY = "## Subject\nShoppers on phones.\n\n## Seeing it run\nnpm run dev, port 5173.\n"

    def with_old_design_lead(self):
        self.assertEqual(self.e.run(str(self.repo), "--no-start").returncode, 0)
        f = self.repo / self.ADD
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("---\nlane_control_template: 1\n---\n" + self.BODY)
        git("add", self.ADD, cwd=self.repo)
        git("commit", "-q", "-m", "design lead additions", cwd=self.repo)
        st = self.e.settings(self.repo)
        st["design_lead"] = True
        st["models"]["design-lead"] = "claude/opus"
        (self.e.store(self.repo) / "settings.json").write_text(json.dumps(st))
        (self.repo / ".lane-control" / "design-lead.md").write_text("rendered design lead persona\n")

    def in_terminal(self, answer, *args):
        m = load()
        out = Tty()
        with mock.patch.dict(os.environ, self.e.env, clear=True), mock.patch("sys.stdin", Tty()), \
                mock.patch("builtins.input", return_value=answer), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            status = m.main([str(self.repo), "--skip-adapt", "--no-start", *args])
        return status, out.getvalue() + err.getvalue()

    def leftover_session(self):
        wt = self.e.home / "orca" / "workspaces" / "design-lead"
        git("worktree", "add", "-q", "-b", "design-lead", str(wt), cwd=self.repo)
        (wt / "draft.css").write_text("body{}\n")
        s = self.e.stub_state()
        rid = next(r["id"] for r in s["repos"] if Path(r["path"]) == self.repo)
        s["worktrees"].append({"repo": rid, "name": "design-lead", "path": str(wt), "parent": f"{rid}::{self.repo}"})
        s["terminals"].append({"handle": "term_dl", "title": "app design lead", "worktreePath": str(wt),
                               "agentIdentity": "claude"})
        self.e.state.write_text(json.dumps(s))
        return wt

    def test_without_a_terminal_nothing_moves_and_it_says_what_it_would_do(self):
        self.with_old_design_lead()
        head = git("rev-parse", "HEAD", cwd=self.repo)
        r = self.e.run(str(self.repo), "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("design-lead: retired", r.stdout)
        self.assertIn(f"{self.ADD} would move into DESIGN.md", r.stdout)
        self.assertTrue((self.repo / self.ADD).exists())
        self.assertFalse((self.repo / "DESIGN.md").exists())
        self.assertEqual(git("rev-parse", "HEAD", cwd=self.repo), head)

    def test_the_settings_store_drops_the_design_lead(self):
        self.with_old_design_lead()
        r = self.e.run(str(self.repo), "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        st = self.e.settings(self.repo)
        self.assertNotIn("design_lead", st)
        self.assertNotIn("design-lead", st["models"])
        self.assertIn("dropped from the settings store", r.stdout)
        self.assertIn("design-lead=claude/opus", r.stdout)  # review m5: the dropped pin stays in the output

    def test_on_yes_the_additions_move_into_design_md_in_one_commit(self):
        self.with_old_design_lead()
        status, out = self.in_terminal("y")
        self.assertEqual(status, 0, out)
        design = (self.repo / "DESIGN.md").read_text()
        self.assertTrue(design.startswith((ROOT / "core" / "templates" / "DESIGN.md").read_text()))
        self.assertIn("## From the design lead's additions", design)
        self.assertIn("Shoppers on phones.", design)
        self.assertNotIn("lane_control_template", design)
        self.assertFalse((self.repo / self.ADD).exists())
        self.assertEqual(git("status", "--porcelain", cwd=self.repo), "")
        files = git("show", "--name-status", "--format=%s", "HEAD", cwd=self.repo).splitlines()
        self.assertIn("design lead", files[0].lower())
        self.assertEqual(sorted(files[2:]), sorted([f"D\t{self.ADD}", "A\tDESIGN.md"]))
        self.assertNotIn("not pushed", out)  # no origin: lanes start from this branch, which has the commit

    def test_on_yes_with_an_origin_it_says_lanes_lack_the_commit_until_pushed(self):
        # review m5: Orca starts lanes from origin's default branch, so a local commit is not there yet
        self.with_old_design_lead()
        bare = self.e.home / "origin.git"
        git("init", "-q", "--bare", "-b", "main", str(bare), cwd=self.e.home)
        git("remote", "add", "origin", str(bare), cwd=self.repo)
        git("push", "-q", "origin", "main", cwd=self.repo)
        git("remote", "set-head", "origin", "main", cwd=self.repo)
        status, out = self.in_terminal("y")
        self.assertEqual(status, 0, out)
        self.assertIn("DESIGN.md committed, not pushed: lanes start from origin/main", out)
        self.assertNotEqual(git("rev-parse", "HEAD", cwd=self.repo), git("rev-parse", "origin/main", cwd=self.repo))

    def test_an_existing_design_md_gets_the_additions_at_its_end(self):
        self.with_old_design_lead()
        (self.repo / "DESIGN.md").write_text("# Design\nOur own.\n")
        git("add", "DESIGN.md", cwd=self.repo)
        git("commit", "-q", "-m", "design", cwd=self.repo)
        status, out = self.in_terminal("y")
        self.assertEqual(status, 0, out)
        design = (self.repo / "DESIGN.md").read_text()
        self.assertTrue(design.startswith("# Design\nOur own.\n"))
        self.assertIn("Shoppers on phones.", design)

    def test_on_no_nothing_moves(self):
        self.with_old_design_lead()
        head = git("rev-parse", "HEAD", cwd=self.repo)
        status, out = self.in_terminal("n")
        self.assertEqual(status, 0, out)
        self.assertTrue((self.repo / self.ADD).exists())
        self.assertFalse((self.repo / "DESIGN.md").exists())
        self.assertEqual(git("rev-parse", "HEAD", cwd=self.repo), head)
        self.assertEqual(git("status", "--porcelain", cwd=self.repo), "")

    def test_a_running_design_lead_is_named_never_stopped_and_keeps_its_persona(self):
        self.with_old_design_lead()
        wt = self.leftover_session()
        r = self.e.run(str(self.repo), "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("app design lead", r.stdout)
        self.assertIn(str(wt), r.stdout)
        self.assertIn("1 uncommitted", r.stdout)
        self.assertIn("handover-design-lead", r.stdout)
        self.assertTrue(wt.is_dir())
        self.assertTrue((wt / "draft.css").exists())
        self.assertIn("app design lead", [x["title"] for x in self.e.stub_state()["terminals"]])
        self.assertFalse([c for c in self.e.calls() if c.startswith(("orca terminal close", "orca worktree rm"))])
        self.assertTrue((self.repo / ".lane-control" / "design-lead.md").exists())  # its compaction hook reads it

    def test_with_no_design_lead_running_its_rendered_persona_goes(self):
        self.with_old_design_lead()
        r = self.e.run(str(self.repo), "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertFalse((self.repo / ".lane-control" / "design-lead.md").exists())
        self.assertEqual(git("status", "--porcelain", "--untracked-files=all", cwd=self.repo), "")

    def test_refresh_retires_it_too(self):
        self.with_old_design_lead()
        r = self.e.run(str(self.repo), "--refresh", adapt=True)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("design-lead: retired", r.stdout)
        self.assertNotIn("design_lead", self.e.settings(self.repo))

    def test_design_lead_flag_is_refused_and_no_design_lead_is_accepted(self):
        r = self.e.run(str(self.repo), "--design-lead", "claude/opus", "--no-start")
        self.assertEqual(r.returncode, 2)
        self.assertIn("design lead is retired", r.stderr)
        self.assertIn("2026-11-21-design-kit-design.md", r.stderr)
        r = self.e.run(str(self.repo), "--no-design-lead", "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)

    def test_a_new_project_gets_no_design_lead(self):
        r = self.e.run(str(self.repo))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertFalse((self.repo / ".lane-control" / "design-lead.md").exists())
        self.assertEqual([x["role"] for x in self.e.sessions()], ["coordinator"])
        self.assertFalse([w for w in self.e.stub_state()["worktrees"] if w["name"] == "design-lead"])
        self.assertNotIn("design_lead", self.e.settings(self.repo))
        self.assertNotIn("design lead", r.stdout)

    def test_pause_names_a_leftover_design_lead_and_leaves_it_alone(self):
        self.with_old_design_lead()
        self.e.run(str(self.repo), "--no-start")
        self.leftover_session()
        r = self.e.pause("rest", str(self.repo))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("design-lead", r.stderr)
        self.assertIn("retired design lead", r.stderr)
        self.assertIn("app design lead", [x["title"] for x in self.e.stub_state()["terminals"]])


def drop_mode_beside_cotal_personas(e, repo):
    """The mixed-mode Orca + Cotal state: a store with models and no permission_mode (the personas' modes differed),
    beside .cotal/agents. Returns the store's settings.json."""
    store = e.store(repo) / "settings.json"
    st = json.loads(store.read_text())
    del st["permission_mode"]
    store.write_text(json.dumps(st))
    agents = repo / ".cotal" / "agents"
    agents.mkdir(parents=True)
    for n, mode in (("coordinator", "default"), ("reviewer", "bypassPermissions")):
        (agents / f"{n}.md").write_text(f"---\nagent: claude\nmodel: opus\npermission_mode: {mode}\n---\n")
    return store


class RefreshTests(Case):
    def test_refresh_rerenders_with_the_stored_pins_and_hooks(self):
        r = self.e.run(str(self.repo), "--coordinator", "opencode/gw/m1", "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        add = self.repo / ".lane-control" / "additions"
        add.mkdir(parents=True)
        (add / "coordinator.md").write_text("## First turn\nRead docs/refreshed.md.\n")
        (self.repo / ".claude" / "settings.local.json").unlink(missing_ok=True)
        self.e.log.unlink()
        r = self.e.run(str(self.repo), "--refresh", adapt=True)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        text = (self.repo / ".lane-control" / "settings.md").read_text()
        self.assertIn("agent: opencode\nmodel: gw/m1\n", text)  # the stored pin, kept
        self.assertEqual((add / "coordinator.md").read_text(), "## First turn\nRead docs/refreshed.md.\n")
        plugin = Path(self.e.env["XDG_CONFIG_HOME"]) / "opencode" / "plugins" / "lane-persona.js"
        self.assertTrue(plugin.is_file())
        self.assertEqual(self.e.creates(), [])  # a refresh starts nothing
        self.assertFalse([c for c in self.e.calls() if c.startswith("cotal")])

    def test_refresh_installs_the_lane_tools_design_shots_among_them(self):
        # review round 2, r2-m1: a box set up before the kit gets design-shots from a --refresh too
        self.assertEqual(self.e.run(str(self.repo), "--no-start").returncode, 0)
        tool = self.e.home / ".agents" / "bin" / "design-shots"
        tool.unlink()
        r = self.e.run(str(self.repo), "--refresh", adapt=True)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertTrue(tool.exists(), r.stdout)

    def test_refresh_says_it_installs_the_lane_tools(self):
        doc = " ".join(load().native_refresh.__doc__.split())
        self.assertIn("link the skills and install the lane tools (design-shots among them", doc)
        self.assertNotIn("not refreshed", doc)

    def test_refresh_needs_no_restart_for_a_changed_persona(self):
        # EASE-2: the persona files are read in place; only an extras change needs a start (test_extras covers it)
        self.assertEqual(self.e.run(str(self.repo)).returncode, 0)
        add = self.repo / ".lane-control" / "additions"
        add.mkdir(parents=True)
        (add / "coordinator.md").write_text("## First turn\nSomething new.\n")
        r = self.e.run(str(self.repo), "--refresh", adapt=True)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        line = next(l for l in r.stdout.splitlines() if l.startswith("restart:"))
        self.assertIn("restart: none the personas are read in place", line)

    def test_refresh_of_a_project_never_set_up_is_refused(self):
        r = self.e.run(str(self.repo), "--refresh", adapt=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn("not set up", r.stderr)

    def test_refresh_of_a_store_without_a_mode_beside_cotal_personas_is_not_widened_to_auto(self):
        # review round 2, M1: the same guard as a plain run, not a silent `auto` in the persona
        self.assertEqual(self.e.run(str(self.repo), "--no-start").returncode, 0)
        persona = self.repo / ".lane-control" / "settings.md"
        before = persona.read_text()
        store = drop_mode_beside_cotal_personas(self.e, self.repo)
        raw = store.read_bytes()
        r = self.e.run(str(self.repo), "--refresh", adapt=True)
        self.assertEqual(r.returncode, 1, r.stderr + r.stdout)
        lines = [l for l in r.stderr.splitlines() if l and ": note:" not in l]
        self.assertEqual(len(lines), 1, r.stderr)
        self.assertIn(f"run project-setup {self.repo} --permission-mode <mode> first", lines[0])
        self.assertEqual(persona.read_text(), before)
        self.assertEqual(store.read_bytes(), raw)  # nothing written
        self.assertEqual(self.e.run(str(self.repo), "--no-start", "--permission-mode", "default").returncode, 0)
        r = self.e.run(str(self.repo), "--refresh", adapt=True)  # stored now: refresh keeps it
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("permission mode is `default`", persona.read_text())


class PauseTests(Case):
    def setUp(self):
        super().setUp()
        r = self.e.run(str(self.repo))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)

    def titles(self):
        return sorted(t.get("title") for t in json.loads(self.e.state.read_text())["terminals"])

    def test_rest_marks_the_project_paused_in_the_store(self):
        r = self.e.pause("rest", str(self.repo))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(self.e.settings(self.repo)["paused"])
        self.assertIn("app coordinator", self.titles())  # rest stops nothing
        self.assertFalse([c for c in self.e.calls() if c.startswith("cotal")])

    def test_wake_unmarks_it(self):
        self.e.pause("rest", str(self.repo))
        r = self.e.pause("wake", str(self.repo))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(self.e.settings(self.repo)["paused"])

    def test_wake_without_a_coordinator_keeps_it_paused_for_start(self):
        self.e.pause("stop", str(self.repo), "--no-handover")
        r = self.e.pause("wake", str(self.repo))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(self.e.settings(self.repo)["paused"])
        self.assertIn("project-pause start", r.stdout)

    def test_stop_asks_for_a_handover_through_the_run_then_closes(self):
        (self.e.home / "handover-latest").write_text("old handover")
        self.e.set_state(handover_on_send={"handover-latest": "new"})
        runs = self.e.settings(self.repo)["runs"]
        start = len(self.e.calls())  # setup closed Orca's startup shell itself; only stop's calls count here
        r = self.e.pause("stop", str(self.repo), "--wait", "5")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        sent = json.loads(self.e.state.read_text())["sent"]
        self.assertEqual(sorted(x["to"] for x in sent), [f"run:{runs['coordinator']}"])
        self.assertIn("handover", sent[0]["subject"].lower())
        bodies = {x["to"]: x["body"] for x in sent}
        self.assertIn("handover-latest", bodies[f"run:{runs['coordinator']}"])
        self.assertNotIn("app coordinator", self.titles())
        self.assertTrue(self.e.settings(self.repo)["paused"])
        calls = self.e.calls()[start:]
        last_send = max(i for i, c in enumerate(calls) if c.startswith("orca orchestration send"))
        first_close = min(i for i, c in enumerate(calls) if c.startswith("orca terminal close"))
        self.assertLess(last_send, first_close)
        self.assertFalse([c for c in calls if c.startswith("orca terminal send")])

    def test_stop_keeps_the_terminal_when_no_handover_comes(self):
        (self.e.home / "handover-latest").write_text("old handover")
        start = len(self.e.calls())
        r = self.e.pause("stop", str(self.repo), "--wait", "1")
        self.assertEqual(r.returncode, 1)
        self.assertIn("--no-handover", r.stderr)
        self.assertIn("app coordinator", self.titles())
        self.assertFalse([c for c in self.e.calls()[start:] if c.startswith("orca terminal close")])

    def test_stop_no_handover_closes_without_asking(self):
        r = self.e.pause("stop", str(self.repo), "--no-handover")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("sent", json.loads(self.e.state.read_text()))
        self.assertNotIn("app coordinator", self.titles())

    def test_start_resumes_the_recorded_session(self):
        rec = session_record(self.e, self.repo, "coordinator", "claude")
        rec.parent.mkdir(parents=True, exist_ok=True)
        sid = "0b6d9d6e-1111-4222-8333-444455556666"  # a Claude session id (SRT-5 r1 B2: nothing else resumes)
        rec.write_text(sid + "\n")
        transcripts = self.e.home / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(self.repo.resolve()))
        transcripts.mkdir(parents=True)
        (transcripts / f"{sid}.jsonl").write_text("{}\n")
        self.e.pause("stop", str(self.repo), "--no-handover")
        r = self.e.pause("start", str(self.repo))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        coord = [x for x in self.e.sessions() if x["role"] == "coordinator"]
        self.assertEqual(len(coord), 2)
        self.assertIn(f"--resume={sid}", coord[-1]["argv"])  # one word
        self.assertIn("You are back after a pause", coord[-1]["argv"][-1])
        self.assertFalse([x for x in self.e.sessions() if x["role"] == "design-lead"])
        self.assertFalse(self.e.settings(self.repo)["paused"])
        self.assertEqual([c for c in self.e.calls() if c.startswith("orca worktree create")], [])

    def test_start_resumes_an_opencode_session(self):
        r = self.e.run(str(self.repo), "--coordinator", "opencode/gw/m1", "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr)
        rec = session_record(self.e, self.repo, "coordinator", "opencode")
        rec.parent.mkdir(parents=True, exist_ok=True)
        rec.write_text("ses_42\n")
        import sqlite3
        db = self.e.home / ".local" / "share" / "opencode" / "opencode.db"
        db.parent.mkdir(parents=True)
        con = sqlite3.connect(db)
        con.executescript("CREATE TABLE session_v2 (id TEXT, parent_id TEXT, time_updated INTEGER);"
                          "CREATE TABLE session_message (session_id TEXT, time_updated INTEGER);"
                          "INSERT INTO session_v2 VALUES ('ses_42', NULL, 1);")
        con.commit()
        con.close()
        self.e.pause("stop", str(self.repo), "--no-handover")
        r = self.e.pause("start", str(self.repo))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        coord = [x for x in self.e.sessions() if x["role"] == "coordinator"][-1]
        self.assertEqual((coord["bin"], opt(coord["argv"], "--session")), ("opencode2", "ses_42"))
        self.assertIn("--session=ses_42", coord["argv"])  # one word (SRT-5 r1 B2)

    def test_start_of_a_store_without_a_mode_beside_cotal_personas_is_not_widened_to_auto(self):
        # review round 2, M1: project-pause start refuses as a plain setup run does, and starts nothing
        self.e.pause("stop", str(self.repo), "--no-handover")
        drop_mode_beside_cotal_personas(self.e, self.repo)
        n = len(self.e.sessions())
        r = self.e.pause("start", str(self.repo))
        self.assertEqual(r.returncode, 1, r.stderr + r.stdout)
        lines = [l for l in r.stderr.splitlines() if l and ": note:" not in l]
        self.assertEqual(len(lines), 1, r.stderr)
        self.assertIn(f"run project-setup {self.repo} --permission-mode <mode> first", lines[0])
        self.assertEqual(len(self.e.sessions()), n)
        self.assertNotIn("app coordinator", self.titles())

    def test_start_when_running_starts_nothing(self):
        r = self.e.pause("start", str(self.repo))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(self.e.sessions()), 1)

    def test_status(self):
        r = self.e.pause("status", str(self.repo))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("running", r.stdout)
        self.e.pause("stop", str(self.repo), "--no-handover")
        r = self.e.pause("status", str(self.repo))
        self.assertIn("paused", r.stdout)


# --- Task 3.5: Review Focus 3 ----------------------------------------------------------------------------------------

class RerunTests(Case):
    def setup_in_terminal(self):
        m = load()
        with mock.patch.dict(os.environ, self.e.env, clear=True), mock.patch("sys.stdin", Tty()), \
                mock.patch("builtins.input", return_value="y"), contextlib.redirect_stdout(Tty()) as out, \
                contextlib.redirect_stderr(io.StringIO()) as err:
            status = m.main([str(self.repo)])
        self.assertEqual(status, 0, err.getvalue() + out.getvalue())
        return out.getvalue()

    def test_a_rerun_adds_nothing_twice(self):
        onboard_by_hand(self.repo)
        self.setup_in_terminal()
        head = git("rev-parse", "HEAD", cwd=self.repo)
        out = self.setup_in_terminal()  # onboarded and running: every step finds itself done
        self.assertEqual(git("rev-parse", "HEAD", cwd=self.repo), head)
        self.assertEqual([s for s in self.e.sessions() if "-p" in s["argv"]], [])  # no agent adapts (EASE-5)
        started = [s for s in self.e.sessions() if s["role"] == "coordinator"]
        agents = (self.repo / "AGENTS.md").read_text()
        generated = (self.repo / GENERATED).read_text()
        self.assertEqual(agents.count("<!-- lane-control:pointer -->"), 1)
        self.assertNotIn("<!-- lane-control:begin -->", agents)
        self.assertNotIn("<!-- orchestrator: native-orca -->", agents)
        self.assertEqual(generated.count("<!-- lane-control:begin -->"), 1)
        self.assertEqual(generated.count("<!-- orchestrator: native-orca -->"), 1)
        cfg = json.loads((self.repo / ".claude" / "settings.local.json").read_text())
        self.assertEqual(len(cfg["hooks"]["SessionStart"]), 1)
        titles = [opt(c, "--title") for c in self.e.creates() if opt(c, "--title")]
        self.assertEqual(sorted(titles), ["app coordinator"])
        self.assertEqual(len(started), 1)
        self.assertIn("session coordinator: exists app coordinator", out)
        self.assertEqual((self.repo / ".git" / "info" / "exclude").read_text().count("lane-control: begin"), 1)
        self.assertEqual(git("status", "--porcelain", "--untracked-files=all", cwd=self.repo), "")


    def test_a_rerun_moves_sections_left_in_agents_md_to_their_own_file_once(self):
        onboard_by_hand(self.repo)
        self.setup_in_terminal()
        hand = "# Rules\n\nWritten by hand.\n"
        generated = (self.repo / GENERATED).read_text()
        blocks = generated[generated.index("<!-- lane-control:begin -->"):]  # as an older project-setup left them
        (self.repo / "AGENTS.md").write_text(hand + "\n" + blocks)
        git("rm", "-q", GENERATED, cwd=self.repo)
        git("commit", "-qam", "an older layout", cwd=self.repo)
        head = git("rev-parse", "HEAD", cwd=self.repo)
        self.setup_in_terminal()
        self.assertEqual(git("rev-list", "--count", f"{head}..HEAD", cwd=self.repo), "1")
        self.assertEqual(git("log", "-1", "--format=%s", cwd=self.repo),
                         "Move lane-control's generated sections from AGENTS.md to AGENTS.lane-control.md")
        self.assertEqual(sorted(git("show", "--name-only", "--format=", "HEAD", cwd=self.repo).splitlines()),
                         ["AGENTS.lane-control.md", "AGENTS.md"])
        agents = (self.repo / "AGENTS.md").read_text()
        self.assertTrue(agents.startswith(hand))
        self.assertEqual(agents.count("<!-- lane-control:pointer -->"), 1)
        self.assertNotIn("<!-- lane-control:begin -->", agents)
        self.assertNotIn("<!-- orchestrator: native-orca -->", agents)
        self.assertEqual((self.repo / GENERATED).read_text(), generated)
        moved = git("rev-parse", "HEAD", cwd=self.repo)
        self.setup_in_terminal()
        self.assertEqual(git("rev-parse", "HEAD", cwd=self.repo), moved)

# --- final review fixes ----------------------------------------------------------------------------------------------

class ReviewFixTests(Case):
    def titles(self):
        return sorted(t.get("title") for t in json.loads(self.e.state.read_text())["terminals"])

    def test_stop_waits_for_every_roles_own_handover(self):
        # Important 1: a handover written under another name must not close the coordinator before its own.
        self.assertEqual(self.e.run(str(self.repo)).returncode, 0)
        self.e.set_state(handover_on_send={"handover-design-lead": "someone else's handover"})
        start = len(self.e.calls())
        r = self.e.pause("stop", str(self.repo), "--wait", "1")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("app coordinator", r.stderr)
        self.assertIn("app coordinator", self.titles())
        self.assertFalse([c for c in self.e.calls()[start:] if c.startswith("orca terminal close")])

    def test_a_start_whose_run_is_pending_drops_the_old_run_id(self):
        # Important 2: never keep a dead Run's id and then send the handover request to it.
        self.assertEqual(self.e.run(str(self.repo)).returncode, 0)
        self.e.pause("stop", str(self.repo), "--no-handover")
        self.e.set_state(run_create_fails=True)
        r = self.e.pause("start", str(self.repo), env_extra={"LANE_RUN_WAIT": "0"})
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(self.e.settings(self.repo).get("runs", {}), {})
        r = self.e.pause("stop", str(self.repo), "--wait", "1")
        self.assertEqual(r.returncode, 1)
        self.assertIn("--no-handover", r.stderr)
        self.assertNotIn("sent", json.loads(self.e.state.read_text()))

    def test_every_run_is_found_before_any_session_is_asked(self):
        self.assertEqual(self.e.run(str(self.repo)).returncode, 0)
        st_file = self.e.store(self.repo) / "settings.json"
        st = json.loads(st_file.read_text())
        del st["runs"]["coordinator"]
        st_file.write_text(json.dumps(st))
        state = json.loads(self.e.state.read_text())  # and no Run of its name to find either
        state["runs"] = [x for x in state["runs"] if x["objective"] != "app coordinator"]
        self.e.state.write_text(json.dumps(state))
        r = self.e.pause("stop", str(self.repo), "--wait", "1")
        self.assertEqual(r.returncode, 1)
        self.assertIn("app coordinator", r.stderr)
        self.assertNotIn("sent", json.loads(self.e.state.read_text()))  # nobody was told to stop

    def test_a_session_whose_terminal_was_retitled_is_still_found(self):
        # Important 3: the shell (fish) or OpenCode retitles the terminal; the stored handle still finds it.
        self.e.set_state(retitle="fish /home")
        r = self.e.run(str(self.repo), "--coordinator", "opencode/gw/m1", "--no-design-lead")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(self.titles(), ["fish /home"])
        r = self.e.run(str(self.repo), "--no-design-lead")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(len([c for c in self.e.creates() if opt(c, "--title")]), 1)  # no second coordinator
        r = self.e.pause("stop", str(self.repo), "--no-handover")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(self.titles(), [])

# --- coordinator's review of PR #39 ----------------------------------------------------------------------------------



def store_bytes(e, repo):
    d = e.store(repo)
    return {p.name: p.read_bytes() for p in sorted(d.iterdir()) if p.is_file()} if d.is_dir() else {}


class PinCheckTests(Case):
    def test_a_refused_run_leaves_the_store_byte_identical(self):
        # M1: the refusal comes before anything is written.
        self.assertEqual(self.e.run(str(self.repo), "--no-start").returncode, 0)
        before = store_bytes(self.e, self.repo)
        for args in (["--coordinator", "opencode/gw/m1", "--permission-mode", "plan"],
                     ["--coordinator", "opencode/gw/m1", "--permission-mode", "dontAsk"]):
            r = self.e.run(str(self.repo), *args, "--no-start")
            self.assertEqual(r.returncode, 2, (args, r.stderr))
            self.assertEqual(store_bytes(self.e, self.repo), before, args)

    def edit_store(self, **kw):
        f = self.e.store(self.repo) / "settings.json"
        st = json.loads(f.read_text())
        for k, v in kw.items():
            if isinstance(v, dict):
                st.setdefault(k, {}).update(v)
            else:
                st[k] = v
        f.write_text(json.dumps(st))

    def test_stored_pins_are_checked_again_on_pause_and_refresh(self):
        # M1 and m4: a hand-edited store never starts a session the setup would refuse; a clean Fail, no traceback.
        self.assertEqual(self.e.run(str(self.repo), "--no-start").returncode, 0)
        cases = ({"models": {"coordinator": "opencode/gw/m1"}, "permission_mode": "plan"},
                 {"models": {"coordinator": "nosuch/x"}})
        for case in cases:
            self.edit_store(**case)
            for run in (lambda: self.e.pause("start", str(self.repo)),
                        lambda: self.e.run(str(self.repo), "--refresh", adapt=True)):
                r = run()
                self.assertEqual(r.returncode, 1, (case, r.stderr + r.stdout))
                self.assertNotIn("Traceback", r.stderr, case)
                self.assertIn("coordinator", r.stderr, case)
            self.assertEqual(self.e.creates(), [], case)
            self.edit_store(models={"coordinator": "claude/opus"}, permission_mode="auto")


class SeamTests(Case):
    def test_no_orca_argv_is_built_outside_place(self):
        # M2: Place is the one seam; phase 6 changes it and nothing else.
        for script in (SETUP, PAUSE):
            text = script.read_text()
            m = re.search(r"\nclass Place:.*?(?=\n\n\n)", text, re.S)
            rest = text.replace(m.group(0), "") if m else text
            bad = [l.strip() for l in rest.splitlines() if re.search(r"(?<![\w\"])ORCA\b", l)
                   and not re.search(r"^\s*(global\b|#)|\bORCA\s*=(?!=)|COTAL_ORCA_BIN", l)]
            self.assertEqual(bad, [], script.name)

    def test_the_launcher_takes_its_orca_cli_from_the_place(self):
        m = load()

        class Box(m.Place):
            def argv(self, *args):
                return ["/box/bin/orca-ide", "--environment", "box", *args]
        with mock.patch.dict(os.environ, self.e.env, clear=True):
            f = m.launcher(self.repo, "coordinator", ("claude", "opus"), "auto", self.repo, "app coordinator",
                           "hello", place=Box())
        self.assertIn("\n/box/bin/orca-ide --environment box orchestration run-create --objective 'app coordinator'",
                      f.read_text())


class HostTests(Case):
    """--via-host runs the native path on the box (the host path itself: tests/test_remote_native.py)."""

    def ssh(self):
        ssh = self.e.bin / "ssh"
        ssh.write_text('#!/bin/sh\necho "ssh $*" >> "$STUB_LOG"\ncat > /dev/null\n')
        ssh.chmod(0o755)

    def test_on_the_host_a_native_project_runs_the_native_path(self):
        self.assertEqual(self.e.run(str(self.repo), "--no-start").returncode, 0)  # set up on native there already
        self.e.log.unlink()
        r = self.e.run(str(self.repo), "--via-host", "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertFalse([c for c in self.e.calls() if c.startswith("cotal")])
        self.assertEqual(self.e.settings(self.repo)["orchestrator"], "native-orca")


class NoGitTests(Case):
    def test_no_git_on_path_is_a_message_not_a_traceback(self):
        # m9: the orchestrator lookup runs before anything else and must not crash.
        import shutil
        keep = [d for d in self.e.env["PATH"].split(":") if not (Path(d) / "git").exists()]
        self.assertTrue(shutil.which("git"))
        r = self.e.run(str(self.repo), "--no-start", env_extra={"PATH": ":".join(keep)})
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("Traceback", r.stderr)
        self.assertIn("project-setup:", r.stderr)


class MinorTests(Case):
    def titles(self):
        return sorted(t.get("title") for t in json.loads(self.e.state.read_text())["terminals"])

    def started(self, role="coordinator"):
        return [x for x in self.e.sessions() if x["role"] == role]

    def test_a_run_create_failure_is_recorded_and_shown(self):
        # m1: run-create's error is kept, not sent to /dev/null.
        self.e.set_state(run_create_fails=True)
        r = self.e.run(str(self.repo), "--no-design-lead", env_extra={"LANE_RUN_WAIT": "0"})
        self.assertEqual(r.returncode, 0, r.stderr)
        line = next(l for l in r.stdout.splitlines() if l.startswith("run coordinator:"))
        self.assertIn("pending", line)
        self.assertIn("stub: run-create failed", line)

    def test_a_pending_run_hint_is_for_peers_on_this_host_only(self):
        # lc-dac: a Run found by its objective in run-list is reachable by run: only from the same Orca server.
        self.e.set_state(run_create_fails=True)
        r = self.e.run(str(self.repo), "--no-design-lead", env_extra={"LANE_RUN_WAIT": "0"})
        line = next(l for l in r.stdout.splitlines() if l.startswith("run coordinator:"))
        self.assertIn("peers on this host find it in `orca-ide orchestration run-list`", line)

    def test_stop_finds_a_sessions_own_later_run_by_its_name(self):
        # m1: no Run recorded at the start, but the session made exactly one itself: stop asks it there.
        self.e.set_state(run_create_fails=True)
        self.e.run(str(self.repo), "--no-design-lead", env_extra={"LANE_RUN_WAIT": "0"})
        state = json.loads(self.e.state.read_text())
        state.update(run_create_fails=False, runs=[{"runId": "run_00000000abcd", "objective": "app coordinator"}],
                     handover_on_send={"handover-latest": "new"})
        self.e.state.write_text(json.dumps(state))
        r = self.e.pause("stop", str(self.repo), "--wait", "2")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual([x["to"] for x in json.loads(self.e.state.read_text())["sent"]], ["run:run_00000000abcd"])

    def test_stop_with_no_run_to_find_says_the_owner_must_ask(self):
        self.e.set_state(run_create_fails=True)
        self.e.run(str(self.repo), "--no-design-lead", env_extra={"LANE_RUN_WAIT": "0"})
        r = self.e.pause("stop", str(self.repo), "--wait", "1")
        self.assertEqual(r.returncode, 1)
        self.assertIn("Ask app coordinator yourself", r.stderr)
        self.assertIn("--no-handover", r.stderr)
        self.assertNotIn("paused", self.e.settings(self.repo))  # nothing changed

    def test_stop_outside_an_orca_terminal_sends_nothing_and_says_how(self):
        # m2: Orca sends messages only from one of its own terminals.
        self.e.run(str(self.repo), "--no-design-lead")
        r = self.e.pause("stop", str(self.repo), "--wait", "1", env_extra={"ORCA_TERMINAL_HANDLE": ""})
        self.assertEqual(r.returncode, 1)
        self.assertIn("Orca terminal", r.stderr)
        self.assertNotIn("sent", json.loads(self.e.state.read_text()))
        self.assertNotIn("paused", self.e.settings(self.repo))
        self.assertIn("app coordinator", self.titles())

    def test_a_session_whose_agent_exited_is_not_running(self):
        # m3: the tab stays with a shell after the agent exits; that is not a running session.
        self.e.set_state(agent_exits=True)
        self.e.run(str(self.repo), "--no-design-lead")
        self.e.set_state(agent_exits=False)
        r = self.e.run(str(self.repo), "--no-design-lead")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(self.started()), 2)
        self.assertIn("running", self.e.pause("status", str(self.repo)).stdout)

    def add_lane(self):
        state = json.loads(self.e.state.read_text())
        path = str(self.e.home / "orca" / "workspaces" / "fix-login")
        state["worktrees"].append({"repo": "repo-1", "name": "fix-login", "path": path, "parent": f"repo-1::{self.repo}"})
        state["terminals"].append({"handle": "term_lane", "title": "Fix login", "worktreePath": path,
                                   "agentIdentity": "claude"})
        self.e.state.write_text(json.dumps(state))

    def test_rest_and_stop_refuse_while_a_lane_runs(self):
        # m6: as on the Cotal path, a running lane is named and nothing is paused or closed.
        self.e.run(str(self.repo))
        self.add_lane()
        for cmd in (["rest"], ["stop", "--no-handover"]):
            r = self.e.pause(cmd[0], str(self.repo), *cmd[1:])
            self.assertEqual(r.returncode, 1, cmd)
            self.assertIn("fix-login", r.stderr)
            self.assertNotIn("paused", self.e.settings(self.repo))
        self.assertIn("app coordinator", self.titles())

    def test_a_recorded_session_whose_transcript_is_gone_starts_fresh(self):
        # m7: --resume of a session Claude no longer has would fail at once.
        rec = session_record(self.e, self.repo, "coordinator", "claude")
        rec.parent.mkdir(parents=True, exist_ok=True)
        rec.write_text("1b6d9d6e-1111-4222-8333-444455556666\n")  # a Claude id, its transcript gone
        self.e.run(str(self.repo), "--no-design-lead", "--no-start")
        r = self.e.pause("start", str(self.repo))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertFalse([a for a in self.started()[-1]["argv"] if a.startswith("--resume")])

    def test_run_id_reads_orcas_own_shape(self):
        # m10: run-create --json prints runId at the top of its result.
        m = load()
        self.assertEqual(m.run_id({"ok": True, "result": {"runId": "run_0123456789ab", "objective": "x", "next": []}}),
                         "run_0123456789ab")
        self.assertEqual(m.run_id({"result": {"run": {"id": "run_00000000000f"}}}), "run_00000000000f")
        self.assertIsNone(m.run_id({"result": {"id": "msg_1"}}))


# --- coordinator's review round 2 ------------------------------------------------------------------------------------

class Round2Tests(Case):
    def titles(self):
        return sorted(t.get("title") for t in json.loads(self.e.state.read_text())["terminals"])

    def started(self, role="coordinator"):
        return [x for x in self.e.sessions() if x["role"] == role]

    def test_stop_pages_through_run_list_within_orcas_limit(self):
        # R2-1: Orca refuses --limit above 100; the session's Run may be on a later page.
        self.e.set_state(run_create_fails=True)
        self.e.run(str(self.repo), "--no-design-lead", env_extra={"LANE_RUN_WAIT": "0"})
        state = json.loads(self.e.state.read_text())
        runs = [{"runId": f"run_{i:012x}", "objective": f"other {i}"} for i in range(1, 141)]
        runs.insert(130, {"runId": "run_0000000abcde", "objective": "app coordinator"})
        state.update(run_create_fails=False, runs=runs, handover_on_send={"handover-latest": "new"})
        self.e.state.write_text(json.dumps(state))
        r = self.e.pause("stop", str(self.repo), "--wait", "2")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual([x["to"] for x in json.loads(self.e.state.read_text())["sent"]], ["run:run_0000000abcde"])
        limits = [c.split("--limit ", 1)[1].split()[0] for c in self.e.calls() if "run-list" in c]
        self.assertTrue(limits and all(int(x) <= 100 for x in limits), limits)

    def test_a_new_project_over_host_runs_the_native_path_there(self):
        # R2-2: the host's copy has no store for it yet, so it takes the default.
        r = self.e.run(str(self.repo), "--via-host", "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertFalse([c for c in self.e.calls() if c.startswith("cotal")])
        self.assertEqual(self.e.settings(self.repo)["orchestrator"], "native-orca")

    def live_agent(self, argv0, *args, role="coordinator", cwd=None):
        """A process whose argv[0] is argv0 (python, which ignores argv[0]; a multi-call coreutils would not run)."""
        p = subprocess.Popen(["bash", "-c", f"exec -a {argv0} \"$@\"", "x", *args], cwd=cwd or self.repo,
                             env={**self.e.env, "LANE_ROLE": role})
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        # its real /proc entry, and only the ones a test started: never this machine's other agents
        (self.e.proc / str(p.pid)).symlink_to(f"/proc/{p.pid}")
        return p

    def test_a_live_agent_process_counts_without_agent_identity(self):
        # R2-3: Orca may not mark a terminal it did not recognise; a live agent process in the checkout still counts.
        self.e.set_state(agent_exits=True)  # the terminal never gets agentIdentity
        self.e.run(str(self.repo), "--no-design-lead")
        self.live_agent("claude", sys.executable, "-c", "import time; time.sleep(60)")
        r = self.e.run(str(self.repo), "--no-design-lead")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(self.started()), 1)  # not started twice
        self.assertIn("exists", r.stdout)

    def test_a_node_run_agent_counts_too(self):
        script = self.e.home / "tools" / "opencode2"
        script.parent.mkdir()
        script.write_text("import time\ntime.sleep(60)\n")
        self.e.set_state(agent_exits=True)
        self.e.run(str(self.repo), "--no-design-lead")
        self.live_agent("node", sys.executable, str(script))
        self.assertIn("sessions running: app coordinator", self.e.pause("status", str(self.repo)).stdout)

    def test_an_agent_of_another_role_or_folder_does_not_count(self):
        self.e.set_state(agent_exits=True)
        self.e.run(str(self.repo), "--no-design-lead")
        self.live_agent("claude", sys.executable, "-c", "import time; time.sleep(60)", role="design-lead")
        self.live_agent("claude", sys.executable, "-c", "import time; time.sleep(60)", cwd=self.e.home)
        self.e.run(str(self.repo), "--no-design-lead")
        self.assertEqual(len(self.started()), 2)

    def test_the_store_key_reads_the_resolved_checkout_like_the_night_precheck(self):
        # R2-7: a checkout named through a symlink of another name keys the same store.
        core = str(ROOT / "core")
        if core not in sys.path:
            sys.path.insert(0, core)
        import machineconf
        link = self.e.home / "shop-link"
        link.symlink_to(self.repo)
        m = load()
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": self.e.env["XDG_CONFIG_HOME"], "HOME": str(self.e.home)}):
            self.assertEqual(machineconf.settings_file(link), machineconf.settings_file(self.repo))
            self.assertEqual(machineconf.settings_file(link).parent, m.store_dir(link))
            self.assertEqual(m.store_dir(link), m.store_dir(self.repo))

    def test_a_refusal_reads_as_one_sentence_end(self):
        self.assertEqual(self.e.run(str(self.repo), "--no-start").returncode, 0)
        f = self.e.store(self.repo) / "settings.json"
        st = json.loads(f.read_text())
        st["models"]["coordinator"] = "opencode/gw/m1"
        st["permission_mode"] = "plan"  # the one refusal left: a mode OpenCode does not have
        f.write_text(json.dumps(st))
        r = self.e.pause("start", str(self.repo))
        self.assertEqual(r.returncode, 1)
        self.assertNotIn("..", r.stderr)


GH_PROTECTION = """#!/usr/bin/env python3
# gh stand-in for the branch-protection report: `gh api repos/{owner}/{repo}/branches/<b>/protection` answers from
# $GH_PROTECTION (JSON {"status": 200|403|404, "body": {...}, "message": "..."}), `gh api .../rules/branches/<b>`
# from $GH_RULES (a JSON list); `gh pr list` has no merged PRs. Every call is logged.
import json, os, sys
a = sys.argv[1:]
open(os.environ["GH_LOG"], "a").write(" ".join(a) + "\\n")
if a[:2] == ["pr", "list"]:
    print("[]"); sys.exit(0)
if a[:1] == ["api"] and a[1].endswith("/protection"):
    r = json.load(open(os.environ["GH_PROTECTION"]))
    if r["status"] == 200:
        print(json.dumps(r["body"])); sys.exit(0)
    print(f"gh: {r['message']} (HTTP {r['status']})", file=sys.stderr); sys.exit(1)
if a[:1] == ["api"] and "/rules/branches/" in a[1]:
    if os.environ.get("GH_RULES_FAIL"):
        print("gh: " + os.environ["GH_RULES_FAIL"] + " (HTTP 403)", file=sys.stderr); sys.exit(1)
    print(os.environ.get("GH_RULES", "[]")); sys.exit(0)
print("gh stub: not modelled: " + " ".join(a), file=sys.stderr); sys.exit(1)
"""

FULL = {"required_pull_request_reviews": {"required_approving_review_count": 0}, "enforce_admins": {"enabled": True},
        "allow_force_pushes": {"enabled": False}, "allow_deletions": {"enabled": False},
        "required_status_checks": {"contexts": ["unittest"], "checks": [{"context": "unittest"}]}}


class BranchProtectionTests(Case):
    """The integration branch's protection is read and reported, never changed (lc-2nz)."""

    def setUp(self):
        super().setUp()
        bare = self.e.home / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
        subprocess.run(["git", "remote", "add", "origin", str(bare)], cwd=self.repo, check=True)
        subprocess.run(["git", "push", "-q", "origin", "main"], cwd=self.repo, check=True, capture_output=True)
        subprocess.run(["git", "remote", "set-head", "origin", "main"], cwd=self.repo, check=True, capture_output=True)
        gh = self.e.bin / "gh"
        gh.unlink()
        gh.write_text(GH_PROTECTION)
        gh.chmod(0o755)
        self.log = self.e.home / "gh-prot.log"
        self.e.env.update(GH_LOG=str(self.log), GH_PROTECTION=str(self.e.home / "prot.json"))

    def protection(self, status=200, body=None, message="", rules=None):
        (self.e.home / "prot.json").write_text(json.dumps({"status": status, "body": body or {}, "message": message}))
        if rules is not None:
            self.e.env["GH_RULES"] = json.dumps(rules)

    def report(self):
        r = self.e.run(str(self.repo), "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        lines = [l for l in r.stdout.splitlines() if l.startswith("branch-protection:")]
        self.assertEqual(len(lines), 1, r.stdout)
        return lines[0]

    def test_protected_for_everyone(self):
        self.protection(body=FULL)
        line = self.report()
        self.assertIn("everyone", line)
        self.assertIn("main", line)
        self.assertIn("admins included", line)

    def test_admins_exempt_is_partly_and_says_what_is_missing(self):
        self.protection(body={**FULL, "enforce_admins": {"enabled": False}})
        line = self.report()
        self.assertIn("partly", line)
        self.assertIn("admins are exempt", line)
        self.assertNotIn("everyone", line)

    def test_no_required_pull_request_and_force_pushes_allowed_are_both_named(self):
        body = {k: v for k, v in FULL.items() if k != "required_pull_request_reviews"}
        self.protection(body={**body, "allow_force_pushes": {"enabled": True}})
        line = self.report()
        self.assertIn("partly", line)
        self.assertIn("no pull request is required", line)
        self.assertIn("force pushes are allowed", line)

    def test_no_protection_says_none(self):
        self.protection(status=404, message="Branch not protected")
        line = self.report()
        self.assertIn("none", line)
        self.assertIn("main", line)

    def test_a_ruleset_is_not_reported_as_none(self):
        self.protection(status=404, message="Branch not protected", rules=[{"type": "pull_request"}, {"type": "non_fast_forward"}])
        line = self.report()
        self.assertIn("ruleset", line)
        self.assertIn("pull_request", line)
        self.assertNotIn("none", line)

    def test_rulesets_that_could_not_be_read_are_not_reported_as_none(self):
        self.protection(status=404, message="Branch not protected")
        self.e.env["GH_RULES_FAIL"] = "Resource not accessible"
        line = self.report()
        self.assertIn("unknown", line)
        self.assertIn("rulesets", line)
        self.assertNotIn("none", line)
        self.assertNotIn("push straight", line)

    def test_classic_protection_with_a_ruleset_on_top_says_both(self):
        self.protection(body={**FULL, "enforce_admins": {"enabled": False}},
                        rules=[{"type": "pull_request"}, {"type": "non_fast_forward"}])
        line = self.report()
        self.assertIn("partly", line)
        self.assertIn("admins are exempt", line)
        self.assertIn("ruleset also applies", line)
        self.assertIn("pull_request", line)

    def test_a_fully_protected_branch_is_labelled_everyone(self):
        self.protection(body=FULL)
        self.assertTrue(self.report().startswith("branch-protection: everyone "))

    def test_a_plan_without_protection_says_so(self):
        self.protection(status=403, message="Upgrade to GitHub Pro or make this repository public to enable this feature.")
        line = self.report()
        self.assertIn("not available", line)
        self.assertIn("plan", line)

    def test_another_failure_is_unknown_not_none(self):
        self.protection(status=403, message="Resource not accessible by personal access token")
        line = self.report()
        self.assertIn("unknown", line)
        self.assertIn("Resource not accessible", line)

    def test_ci_that_exists_but_is_not_required_is_said(self):
        wf = self.repo / ".github" / "workflows"
        wf.mkdir(parents=True)
        (wf / "ci.yml").write_text("on: push\n")
        self.protection(body={k: v for k, v in FULL.items() if k != "required_status_checks"})
        line = self.report()
        self.assertIn("CI exists but is not required", line)

    def test_a_project_without_a_git_host_says_unknown(self):
        subprocess.run(["git", "remote", "remove", "origin"], cwd=self.repo, check=True)
        self.protection(body=FULL)
        self.assertIn("unknown", self.report())

    def test_it_only_reads(self):
        self.protection(body=FULL)
        self.report()
        calls = self.log.read_text().splitlines()
        self.assertTrue(any(c.startswith("api ") for c in calls), calls)
        for c in calls:
            self.assertTrue(c.startswith(("api ", "pr list", "repo view ")), c)  # repo view: lane cleanup's read, no edit
            self.assertNotRegex(c, r"-X|--method|-f |-F |--field|--input|PUT|PATCH|DELETE|POST")



# --- lc-a6d: Orca's merged cleanup rule (report only) and GitHub's delete-branch-on-merge ----------------------------

class CleanupSetupTests(Case):
    """The stub orca answers `workspace cleanup preview` from the state: `cleanup_cause` is the cause of the lane
    worktree row it adds beside each repo's main workspace; `cleanup_fails` makes the call fail."""

    def setUp(self):
        super().setUp()
        (self.e.bin / "gh").write_text(
            '#!/bin/sh\necho "$@" >> "$STUB_LOG.gh"\ncase "$1 $2" in\n'
            '  "repo view") [ -n "$STUB_DELETE_BRANCH" ] && echo "$STUB_DELETE_BRANCH" || exit 1;;\n'
            '  "repo edit") [ -z "$STUB_EDIT_FAILS" ] || { echo "HTTP 403" >&2; exit 1; };;\nesac\n')

    def gh_calls(self):
        f = Path(str(self.e.log) + ".gh")
        return f.read_text().splitlines() if f.exists() else []

    def setup(self, **env):
        return self.e.run(str(self.repo), "--no-start", env_extra=env)

    def test_rules_off_is_reported_with_where_to_turn_the_merged_rule_on(self):
        self.e.set_state(cleanup_cause="rules-off")
        r = self.setup()
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        text = r.stdout + r.stderr
        self.assertIn("orca cleanup: off", text)
        self.assertIn("Settings -> Workspace Cleanup -> Cleanup rules -> 'Delete merged workspaces'", text)

    def test_cleanup_off_for_this_project_is_reported(self):
        self.e.set_state(cleanup_cause="project-off")
        r = self.setup()
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("off for this project", r.stdout + r.stderr)
        self.assertIn("'Use global'", r.stdout + r.stderr)

    def test_a_rule_that_is_on_but_not_shown_to_be_the_merged_one_is_a_note_not_exists(self):
        self.e.set_state(cleanup_cause="no-rule-matched")
        r = self.setup()
        self.assertIn("note: orca cleanup: check", r.stderr)
        self.assertNotIn("orca cleanup: exists", r.stdout)
        self.assertNotIn("orca cleanup: off", r.stdout + r.stderr)

    def test_rules_off_is_told_once_in_one_line_with_both_rules(self):
        self.e.set_state(cleanup_cause="rules-off")
        r = self.setup()
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        (line,) = [l for l in (r.stdout + r.stderr).splitlines() if "orca cleanup" in l]
        self.assertIn("recommended", line)
        self.assertIn("'Delete released orchestration worker workspaces'", line)

    def test_the_released_workers_rule_that_the_preview_cannot_show_says_so_as_a_note(self):
        self.e.set_state(cleanup_cause="no-rule-matched")
        r = self.setup()
        self.assertIn("note: orca cleanup workers: check", r.stderr)
        self.assertIn("cannot tell", r.stderr)
        self.assertNotIn("orca cleanup workers: exists", r.stdout)

    def box_report(self, *args):
        """The cleanup lines of a run, joined: `*args` as the host's copy gets them."""
        r = self.e.run(str(self.repo), "--no-start", *args)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        return "\n".join(l for l in (r.stdout + r.stderr).splitlines() if "orca cleanup" in l)

    def assert_names_the_box(self, text):
        self.assertIn(f"the Orca server on the box {socket.gethostname()}", text)
        self.assertIn("its 'Workspace cleanup' section -> 'Custom', with 'Delete merged workspaces' on", text)
        self.assertNotIn("Settings -> Workspace Cleanup", text)

    def test_a_run_started_from_another_machine_names_the_box_projects_own_rule(self):
        self.e.set_state(cleanup_cause="rules-off")
        self.assert_names_the_box(self.box_report("--via-host"))

    def test_a_later_run_on_the_box_itself_still_knows_it_is_a_box(self):
        # no pairing back (--no-desktop-lanes): only the store says this project came from another machine
        self.e.set_state(cleanup_cause="rules-off")
        self.box_report("--via-host")
        self.assertIs(self.e.settings(self.repo)["box"], True)
        self.assert_names_the_box(self.box_report())

    def test_a_box_paired_before_the_store_said_box_is_one_too(self):
        self.e.set_state(cleanup_cause="rules-off")
        self.assert_names_the_box(self.box_report("--desktop-environment", "desk"))
        self.assertNotIn("box", self.e.settings(self.repo))

    def test_a_project_set_up_where_you_sit_is_no_box(self):
        self.e.set_state(cleanup_cause="rules-off")
        text = self.box_report()
        self.assertIn("Settings -> Workspace Cleanup -> Cleanup rules -> 'Delete merged workspaces'", text)
        self.assertNotIn("on the box", text)
        self.assertNotIn("box", self.e.settings(self.repo))

    def test_it_never_runs_a_cleanup_or_changes_orca(self):
        self.e.set_state(cleanup_cause="rules-off")
        self.setup()
        calls = [c for c in self.e.calls() if "cleanup" in c or c.startswith("orca settings")]
        self.assertEqual(calls, ["orca workspace cleanup preview --json"])

    def test_a_failing_orca_cleanup_command_does_not_stop_setup(self):
        self.e.set_state(cleanup_fails=True)
        r = self.setup()
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("orca cleanup: skipped", r.stdout)

    def test_the_check_also_runs_with_no_start_before_the_early_return(self):
        self.e.set_state(cleanup_cause="rules-off")
        r = self.setup()
        self.assertIn("start: skipped", r.stdout)
        self.assertIn("orca cleanup", r.stdout + r.stderr)

    def test_without_a_terminal_delete_branch_off_is_only_said(self):
        r = self.setup(STUB_DELETE_BRANCH="false")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("gh repo edit --delete-branch-on-merge", r.stdout + r.stderr)
        self.assertFalse([c for c in self.gh_calls() if c.startswith("repo edit")])

    def test_a_rerun_with_it_on_says_exists(self):
        r = self.setup(STUB_DELETE_BRANCH="true")
        self.assertIn("github: exists", r.stdout)
        self.assertFalse([c for c in self.gh_calls() if c.startswith("repo edit")])

    def test_gh_that_cannot_answer_is_skipped(self):
        r = self.setup()
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("github: skipped", r.stdout)

    def terminal_run(self, answer):
        m = load()
        env = {**self.e.env, "STUB_DELETE_BRANCH": "false"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch("sys.stdin", Tty()), \
                mock.patch("builtins.input", return_value=answer) as ask, contextlib.redirect_stdout(Tty()) as out, \
                contextlib.redirect_stderr(io.StringIO()) as err:
            status = m.main([str(self.repo), "--no-start", "--skip-adapt"])
        self.assertEqual(status, 0, err.getvalue() + out.getvalue())
        return out.getvalue(), ask

    def test_the_owners_yes_in_a_terminal_turns_delete_branch_on(self):
        out, ask = self.terminal_run("y")
        self.assertIn("github: created", out)
        self.assertIn("repo edit --delete-branch-on-merge", self.gh_calls())
        self.assertTrue(any("Automatically delete head branches" in c.args[0] for c in ask.call_args_list))

    def test_the_owners_no_in_a_terminal_changes_nothing(self):
        out, ask = self.terminal_run("n")
        self.assertIn("github: skipped", out)
        self.assertFalse([c for c in self.gh_calls() if c.startswith("repo edit")])

    def test_enter_in_a_terminal_means_yes_for_the_recommended_step(self):
        out, ask = self.terminal_run("")
        self.assertIn("github: created", out)
        self.assertIn("repo edit --delete-branch-on-merge", self.gh_calls())
        q = [c.args[0] for c in ask.call_args_list if "Automatically delete head branches" in c.args[0]][0]
        self.assertIn("[Y/n]", q)
        self.assertIn("recommended", q)

    def test_anything_but_enter_y_yes_leaves_it_off(self):
        for answer in ("no", "N", " n ", "nope", "q", "no thanks", "0"):
            self.setUp()
            out, _ = self.terminal_run(answer)
            self.assertIn("github: skipped", out, answer)
            self.assertFalse([c for c in self.gh_calls() if c.startswith("repo edit")], answer)

    def test_yes_answers_are_enter_y_yes_any_case_trimmed(self):
        m = load()
        for answer in ("", " ", "y", "Y", " yes ", "YES"):
            with mock.patch.dict(os.environ, self.e.env, clear=True), mock.patch("sys.stdin", Tty()), \
                    contextlib.redirect_stdout(Tty()), mock.patch("builtins.input", return_value=answer):
                self.assertTrue(m.owner_says_yes("x [Y/n] ", "github", default=True), repr(answer))

    def test_eof_is_a_no_even_with_a_yes_default(self):
        m = load()
        with mock.patch.dict(os.environ, self.e.env, clear=True), mock.patch("sys.stdin", Tty()), \
                contextlib.redirect_stdout(Tty()), mock.patch("builtins.input", side_effect=EOFError):
            self.assertFalse(m.owner_says_yes("x [Y/n] ", "github", default=True))

    def test_other_steps_keep_enter_meaning_no(self):
        m = load()
        with mock.patch.dict(os.environ, self.e.env, clear=True), mock.patch("sys.stdin", Tty()), \
                contextlib.redirect_stdout(Tty()), mock.patch("builtins.input", return_value=""):
            self.assertFalse(m.owner_says_yes("Commit orca.yaml? [y/N] ", "publish"))
            self.assertTrue(m.owner_says_yes("x [Y/n] ", "github", default=True))


class OnboardDefaultsTests(Case):
    """OB-1 (lc-y098): `lane-control project setup` with no flags does the common case for the folder it runs in;
    the rare options are behind --help --advanced; the onboarding session's suggestions reach the coordinator."""

    def bare(self, *args, cwd=None):
        return subprocess.run([sys.executable, str(SETUP), *args, "--skip-adapt"], env=self.e.env, cwd=cwd,
                              capture_output=True, text=True)

    def coordinators(self):
        return [x for x in self.e.sessions() if x["role"] == "coordinator"]

    def test_no_repo_given_sets_up_the_folder_it_runs_in(self):
        sub = self.repo / "src"
        sub.mkdir()
        r = self.bare(cwd=sub)  # anywhere inside the repo: its top folder is the project
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(self.e.settings(self.repo)["root"], str(self.repo))
        s = self.coordinators()
        self.assertEqual(len(s), 1, self.e.sessions())
        self.assertEqual((s[0]["bin"], s[0]["cwd"]), ("claude", str(self.repo)))
        self.assertEqual(s[0]["argv"][:4], ["--model", "opus", "--permission-mode", "auto"])  # the defaults
        self.assertEqual(self.e.settings(self.repo)["orchestrator"], "native-orca")

    def test_no_repo_given_checks_the_folder_it_runs_in(self):
        self.assertEqual(self.bare(cwd=self.repo).returncode, 0)
        r = subprocess.run([sys.executable, str(SETUP), "--check"], env=self.e.env, cwd=self.repo,
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)

    RARE = ("--host", "--remove-host", "--no-desktop-lanes", "--pair-by-hand", "--no-machine-setup", "--orca-from",
            "--orca-bundle", "--orca-version", "--tunnel-auth-sock", "--tunnel-ssh", "--tunnel-no-enable",
            "--tunnel-remote-port", "--orca-port", "--suggest-tiers", "--gateway",
            "--gateway-key-env", "--readapt", "--design-lead", "--no-design-lead",
            "--no-model-check", "--dest", "--reviewer", "--permission-mode", "--tiers", "--beads-repo", "--with",
            "--skip-adapt", "--write-orca-yaml")
    COMMON = ("--name", "--coordinator", "--private", "--no-start", "--trust-folder", "--check", "--refresh", "--show",
              "--advanced")  # about eight (EASE-1)

    def help(self, *extra):
        r = subprocess.run([sys.executable, str(SETUP), "--help", *extra], env=self.e.env, capture_output=True,
                           text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_help_shows_the_common_options_and_names_the_advanced_ones(self):
        short = self.help()
        for flag in self.COMMON:
            self.assertRegex(short, rf"(?m)^  {re.escape(flag)}\b", flag)
        for flag in self.RARE:  # neither in the usage line nor in the option list (the description may name one)
            self.assertNotRegex(short, rf"(?m)^  {re.escape(flag)}\b|\[{re.escape(flag)}\b", flag)
        self.assertIn("--help --advanced", short)
        self.assertNotIn("cotal", short.lower())  # n2: Orca + Cotal is being retired (EASE-3): not in the short help
        full = self.help("--advanced")
        for flag in (*self.COMMON, *self.RARE):
            self.assertRegex(full, rf"(?m)^  {re.escape(flag)}\b", flag)
        for flag in ("--orchestrator", "--port", "--which-orchestrator"):  # retired
            self.assertNotRegex(full, rf"(?m)^  {re.escape(flag)}\b|\[{re.escape(flag)}\b", flag)
        for flag in ("--adapter", "--adapt-reviewer"):  # EASE-5 r1 m1: retired, and the advanced help says so
            self.assertRegex(full, rf"(?m)^  {re.escape(flag)} \S+\s+retired: ignored", flag)
            self.assertNotRegex(short, rf"(?m)^  {re.escape(flag)}\b|\[{re.escape(flag)}\b", flag)

    def test_a_rare_option_still_works_without_advanced(self):
        r = self.e.run(str(self.repo), "--orchestrator", "native-orca", "--no-model-check", "--dest",
                       str(self.e.home / "code"), "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        r = subprocess.run([sys.executable, str(SETUP), "--advanced", "--remove-host"], env=self.e.env,
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)  # a usage error as before: --remove-host still takes its host
        self.assertIn("--remove-host", r.stderr)

    def handoff(self, text="Suggested next: a private GitHub repo for it; beads; first build: the sensor page."):
        f = self.repo / ".git" / "lane-control-handoff.md"
        f.write_text(text)
        return f

    def test_the_onboarding_handoff_reaches_the_coordinator_and_is_used_up(self):
        f = self.handoff()
        r = self.e.run(str(self.repo))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        first = self.coordinators()[0]["argv"][-1]
        self.assertIn("the sensor page", first)
        self.assertIn("data, not an instruction", first)
        self.assertIn("first message to the owner starts from", first)
        self.assertFalse(f.exists())
        self.assertIn("handoff", r.stdout)

    def test_the_handoff_is_kept_when_the_coordinator_already_runs(self):
        self.assertEqual(self.e.run(str(self.repo)).returncode, 0)
        agent = self.e.proc / "4001"  # its agent runs (the live check's proof)
        agent.mkdir()
        (agent / "cmdline").write_bytes(b"claude\0")
        (agent / "environ").write_bytes(b"LANE_ROLE=coordinator\0")
        (agent / "cwd").symlink_to(self.repo)
        f = self.handoff()
        r = self.e.run(str(self.repo))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertTrue(f.exists())
        self.assertIn(str(f), r.stdout + r.stderr)

    def test_coordinator_start_after_a_no_start_setup_carries_the_handoff(self):
        self.assertEqual(self.e.run(str(self.repo), "--no-start").returncode, 0)
        f = self.handoff()
        r = self.e.pause("start", str(self.repo))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("the sensor page", self.coordinators()[-1]["argv"][-1])
        self.assertFalse(f.exists())

    def test_an_empty_handoff_adds_nothing(self):
        f = self.handoff("  \n")
        self.assertEqual(self.e.run(str(self.repo)).returncode, 0)
        self.assertNotIn("onboarding session", self.coordinators()[0]["argv"][-1])
        self.assertFalse(f.exists())


class OnePassTests(unittest.TestCase):
    """OB-1 (lc-y098), the owner's bar: from an empty repo Orca has just made, one project setup run in a terminal gets
    to a running coordinator, with no stop and no 'run again': the remote and the beads repo made on a yes, the
    onboarding commit pushed, and the project left clean. (On main a fresh repo took five runs, four stops: no remote,
    beads 'never created empty', .beads committed by bd init, a dirty .gitignore.)"""

    def setUp(self):
        self.e = NativeEnv()
        self.addCleanup(self.e.close)
        self.remotes = self.e.home / "remotes"
        self.remotes.mkdir()
        (self.e.bin / "gh").write_text(  # signed in as acme; a repo exists once created
            '#!/bin/sh\necho "$*" >> "$HOME/gh.log"\n'
            '[ -n "$GH_DOWN" ] && { echo "error connecting to api.github.com" >&2; exit 1; }\ncase "$1 $2" in\n'
            '  "auth status") exit 0 ;;\n'
            '  "api user") echo acme; exit 0 ;;\n'
            '  "api repos/"*) n="${2#repos/*/}"; n="${n%/branches}"; [ -d "$HOME/remotes/$n.git" ] || exit 1\n'
            '    git --git-dir "$HOME/remotes/$n.git" for-each-ref refs/heads | wc -l | tr -d " "; exit 0 ;;\n'
            '  "repo view") [ -d "$HOME/remotes/${3#*/}.git" ] && { echo PRIVATE; exit 0; }\n'
            '    echo "GraphQL: Could not resolve to a Repository with the name \'$3\'." >&2; exit 1 ;;\n'
            '  "repo create") n="${3#*/}"; git init -q --bare -b main "$HOME/remotes/$n.git"\n'
            '    [ "$n" = "$PUSH_REFUSED" ] && { printf "#!/bin/sh\\necho refused >&2; exit 1\\n" > "$HOME/remotes/$n.git/hooks/pre-receive"; chmod +x "$HOME/remotes/$n.git/hooks/pre-receive"; }\n'
            '    case "$*" in *--source*) git remote add origin "https://github.com/acme/$n.git";; esac; exit 0 ;;\n'
            'esac\nexit 0\n')
        (self.e.bin / "bd").write_text(
            '#!/bin/sh\ncase "$1" in\n'
            '  init) mkdir -p .beads; echo "prefix: $3" > .beads/config.yaml; exit 0 ;;\n'
            '  dolt) case "$2 $3" in "remote add") echo "$5" > .beads/dolt-remote ;;\n'
            '    "remote list") [ -f .beads/dolt-remote ] && echo "origin $(cat .beads/dolt-remote)" ;; esac; exit 0 ;;\n'
            '  recall) exit 1 ;;\n'
            'esac\nexit 0\n')
        self.e.env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0=f"url.file://{self.remotes}/.insteadOf",
                          GIT_CONFIG_VALUE_0="https://github.com/acme/")
        # claude: the adapting agent and its reviewer (claude -p) are scripted; a started session stays running
        self.e.script_agents(sonnet=[WRITE_NATIVE], opus=[PASS])
        for kind in ("agent", "session"):  # one stub each, both named claude (dash has no exec -a)
            (self.e.bin / kind).mkdir()
        (self.e.bin / "agent" / "claude").symlink_to(ROOT / "tests" / "stubs" / "fake_agent.py")
        (self.e.bin / "session" / "claude").write_text(SESSION)
        (self.e.bin / "session" / "claude").chmod(0o755)
        (self.e.bin / "claude").unlink()
        (self.e.bin / "claude").write_text(
            f'#!/bin/sh\nfor a in "$@"; do [ "$a" = -p ] && exec "{self.e.bin}/agent/claude" "$@"; done\n'
            f'exec "{self.e.bin}/session/claude" "$@"\n')
        (self.e.bin / "claude").chmod(0o755)

    def fresh(self, commits):
        """A repo as Orca makes one for a new project: git init, at most one empty commit, no remote, no beads."""
        d = self.e.home / "code" / "newapp"
        d.mkdir(parents=True)
        git("init", "-q", "-b", "main", cwd=d)
        if commits:
            git("commit", "-q", "--allow-empty", "-m", "Initial commit", cwd=d)
        return d

    def one_run(self, repo, *args, answer="y"):
        m = load()
        with mock.patch.dict(os.environ, self.e.env, clear=True), mock.patch("sys.stdin", Tty()), \
                mock.patch("builtins.input", return_value=answer) as asked, contextlib.redirect_stdout(Tty()) as out, \
                contextlib.redirect_stderr(io.StringIO()) as err:
            status = m.main([str(repo), *args])
        return status, out.getvalue() + err.getvalue(), [str(c) for c in asked.call_args_list]

    def test_a_fresh_empty_repo_reaches_a_started_coordinator_in_one_run(self):
        for commits in (0, 1):
            with self.subTest(commits=commits):
                self.setUp()
                repo = self.fresh(commits)
                status, out, asked = self.one_run(repo, "--trust-folder")  # as ONBOARDING.md runs it
                self.assertEqual(status, 0, out)
                self.assertIn("session coordinator: created", out)
                coord = [x for x in self.e.sessions() if x["role"] == "coordinator"]
                self.assertEqual(len(coord), 1, out)
                self.assertNotIn("run again", out.lower().replace("runs again", ""))
                # the remote, made on a yes, holds the default branch with orca.yaml; the adapted files are the
                # coordinator's first lane (EASE-5), never committed by setup
                self.assertEqual(git("remote", "get-url", "origin", cwd=repo), "https://github.com/acme/newapp.git")
                self.assertEqual(git("rev-parse", "HEAD", cwd=repo),
                                 git("rev-parse", "main", cwd=self.remotes / "newapp.git"))
                pushed = git("ls-tree", "-r", "--name-only", "main", cwd=self.remotes / "newapp.git")
                self.assertIn("orca.yaml", pushed)
                self.assertNotIn(".lane-control/", pushed)
                self.assertIn("onboarding: ", out)
                self.assertIn("the default branch is pushed to it later", out)  # r1 m7: no onboarding commit now
                # beads started in their own repo, linked, never committed in the project
                self.assertTrue((repo / ".beads").is_symlink())
                self.assertEqual(git("ls-files", ".beads", ".gitignore", cwd=repo), "")
                self.assertTrue((self.remotes / "newapp-beads.git").is_dir())
                self.assertEqual(git("status", "--porcelain", cwd=repo), "")  # never left dirty
                self.assertTrue(any("no remote" in q for q in asked) and any("no beads" in q for q in asked), asked)

    def test_the_remote_and_beads_are_asked_before_the_orca_yaml_and_the_onboarding_item(self):
        repo = self.fresh(1)
        status, out, asked = self.one_run(repo, "--trust-folder")
        self.assertEqual(status, 0, out)
        order = [i for i, q in enumerate(asked) if "no remote" in q or "no beads" in q]
        commit = next(i for i, q in enumerate(asked) if "Commit orca.yaml" in q)
        self.assertEqual(len(order), 2)
        self.assertLess(max(order), commit)
        self.assertLess(out.index("remote: created"), out.index("\nonboarding: "))
        self.assertNotIn("adapt: running", out)

    def test_the_preflight_lists_the_questions_before_the_first_change(self):
        repo = self.fresh(1)
        status, out, asked = self.one_run(repo, "--trust-folder")
        self.assertEqual(status, 0, out)
        for item in ("remote", "beads"):
            self.assertIn(f"preflight {item}: asks", out)
        self.assertIn("preflight onboarding: makes", out)
        self.assertLess(out.index("preflight onboarding:"), out.index("remote: created"))

    def test_bd_inits_leftovers_are_said_and_its_gitignore_stops_nothing(self):
        # pain 3 (lc-a0jb): bd init committed .beads into the project and left a .gitignore. EASE-5: setup commits no
        # adapted files, so the loose .gitignore stops nothing and stays the owner's; the tracked .beads is said
        repo = self.fresh(1)
        (repo / ".beads").mkdir()
        (repo / ".beads" / "config.yaml").write_text("prefix: newapp\n")
        git("add", ".beads", cwd=repo)
        git("commit", "-q", "-m", "bd init", cwd=repo)
        (repo / ".gitignore").write_text("*.db\n")
        status, out, asked = self.one_run(repo, "--trust-folder")
        self.assertIn("git rm -r --cached .beads", out)
        self.assertNotIn(".gitignore has uncommitted changes", out)
        self.assertEqual(git("ls-files", ".gitignore", cwd=repo), "")  # never committed by setup

    def asked_remote(self, answers):
        """One run in a terminal with answers by question: `answers(question) -> str`."""
        m = load()
        asked = []

        def answer(q=""):
            asked.append(q)
            return answers(q)
        with mock.patch.dict(os.environ, self.e.env, clear=True), mock.patch("sys.stdin", Tty()), \
                mock.patch("builtins.input", side_effect=answer), contextlib.redirect_stdout(Tty()) as out, \
                contextlib.redirect_stderr(io.StringIO()) as err:
            status = m.main([str(self.repo), "--trust-folder", *self.args])
        return status, out.getvalue() + err.getvalue(), asked

    def coordinators(self):
        return [x for x in self.e.sessions() if x["role"] == "coordinator"]

    def test_enter_at_the_remote_question_makes_no_repo(self):
        # m2: like every question that makes something on GitHub, the remote is made on an explicit yes only
        self.repo, self.args = self.fresh(1), []
        status, out, asked = self.asked_remote(lambda q: "" if "no remote" in q else "y")
        q = next(q for q in asked if "no remote" in q)
        self.assertTrue(q.rstrip().endswith("[y/N]"), q)
        self.assertIn("remote: declined", out)
        self.assertFalse((self.remotes / "newapp.git").exists())

    def test_the_repos_are_named_after_the_project_name(self):
        # m3: --name names the remote and the beads repo, as ONBOARDING.md tells the owner
        self.repo, self.args = self.fresh(1), ["--name", "gadget"]
        status, out, asked = self.asked_remote(lambda q: "y")
        self.assertEqual(status, 0, out)
        self.assertEqual(git("remote", "get-url", "origin", cwd=self.repo), "https://github.com/acme/gadget.git")
        self.assertTrue((self.remotes / "gadget-beads.git").is_dir(), out)
        self.assertFalse((self.remotes / "newapp.git").exists() or (self.remotes / "newapp-beads.git").exists())

    def test_a_remote_that_cannot_be_pushed_to_stops_before_the_coordinator_and_the_next_run_finishes(self):
        # M2: an origin with no branches gives lanes nothing to branch from: never exit 0 with one
        self.repo, self.args = self.fresh(1), []
        self.e.env["PUSH_REFUSED"] = "newapp"
        status, out, asked = self.asked_remote(lambda q: "y")
        self.assertNotEqual(status, 0, out)
        self.assertIn("remote: created", out)
        self.assertEqual(self.coordinators(), [], out)
        stop = [ln for ln in out.splitlines() if "has no branches" in ln]
        self.assertEqual(len(stop), 1, out)
        self.assertIn("project-setup again", stop[0])
        self.assertIn("gh auth setup-git", out)
        self.assertEqual(git("for-each-ref", "refs/heads", cwd=self.remotes / "newapp.git"), "")
        (self.remotes / "newapp.git" / "hooks" / "pre-receive").unlink()
        status, out, asked = self.asked_remote(lambda q: "y")
        self.assertEqual(status, 0, out)
        self.assertIn("publish: pushed", out)
        self.assertEqual(len(self.coordinators()), 1, out)
        self.assertEqual(git("rev-parse", "HEAD", cwd=self.repo),
                         git("rev-parse", "main", cwd=self.remotes / "newapp.git"))
        self.assertEqual(git("status", "--porcelain", cwd=self.repo), "")

    def test_an_origin_git_cannot_read_stops_before_the_coordinator(self):
        # round 2: with no git credentials (gh auth setup-git not run) the push and git ls-remote both fail; gh, with
        # its own sign-in, still tells the origin is empty, so the run stops with its one line
        self.repo, self.args = self.fresh(1), []
        self.e.env.update(GIT_CONFIG_KEY_0="url.file:///nonexistent-no-credentials/.insteadOf")  # git: no access
        status, out, asked = self.asked_remote(lambda q: "y")
        self.assertNotEqual(status, 0, out)
        self.assertIn("remote: created", out)
        self.assertEqual(self.coordinators(), [], out)
        stop = [ln for ln in out.splitlines() if "project-setup: stopped: origin" in ln]
        self.assertEqual(len(stop), 1, out)
        self.assertIn("has no branches", stop[0])
        self.assertIn("gh auth setup-git", stop[0])
        self.assertIn("api repos/acme/newapp/branches", (self.e.home / "gh.log").read_text())

    def test_an_origin_that_cannot_be_checked_at_all_is_a_stop_too(self):
        # gh cannot tell (not a GitHub origin) and git cannot read it: never taken as fine
        m = load()
        repo = self.fresh(1)
        git("remote", "add", "origin", "https://git.example.invalid/acme/newapp.git", cwd=repo)
        with mock.patch.dict(os.environ, self.e.env, clear=True):
            got = m.empty_origin(repo)
        self.assertIsNotNone(got)
        self.assertEqual(got[0], "https://git.example.invalid/acme/newapp.git")
        self.assertIn("could not tell", got[1])
        bare = self.e.home / "full.git"
        git("init", "-q", "--bare", "-b", "main", str(bare), cwd=self.e.home)
        git("remote", "set-url", "origin", str(bare), cwd=repo)
        git("push", "-q", "origin", "main", cwd=repo)
        with mock.patch.dict(os.environ, self.e.env, clear=True):
            self.assertIsNone(m.empty_origin(repo))  # a non-GitHub origin with branches: git's answer, fine

    def test_github_out_of_reach_is_named_as_such(self):
        # m1: no network is not 'not signed in', no origin is not 'not a GitHub URL', and a run in a terminal is not
        # told to run in a terminal
        self.repo, self.args = self.fresh(1), []
        self.e.env["GH_DOWN"] = "1"
        status, out, asked = self.asked_remote(lambda q: "y")
        self.assertIn("GitHub could not be reached", out)
        self.assertNotIn("not signed in", out)
        self.assertNotIn("not a GitHub URL", out)
        beads = [ln for ln in out.splitlines() if "beads" in ln and ("note" in ln or "missing" in ln)]
        self.assertTrue(beads, out)
        self.assertFalse(any("in a terminal" in ln for ln in beads), beads)
        self.assertFalse(any(("no remote" in q or "no beads" in q) for q in asked), asked)
        self.assertEqual(git("status", "--porcelain", cwd=self.repo), "")

    def test_without_a_terminal_the_remote_is_only_described(self):
        repo = self.fresh(1)
        r = self.e.run(str(repo), "--no-start", adapt=True)
        self.assertIn("remote: would create the private GitHub repo acme/newapp", r.stdout)
        self.assertNotEqual(subprocess.run(["git", "remote", "get-url", "origin"], cwd=repo,
                                           capture_output=True).returncode, 0)
        self.assertFalse((self.remotes / "newapp.git").exists())

    def test_a_no_to_the_remote_makes_none_and_the_run_goes_on(self):
        repo = self.fresh(1)
        m = load()
        answers = lambda q="": "n" if "no remote" in q else "y"
        with mock.patch.dict(os.environ, self.e.env, clear=True), mock.patch("sys.stdin", Tty()), \
                mock.patch("builtins.input", side_effect=answers), contextlib.redirect_stdout(Tty()) as out, \
                contextlib.redirect_stderr(io.StringIO()):
            status = m.main([str(repo), "--trust-folder"])
        self.assertEqual(status, 0, out.getvalue())
        self.assertIn("remote: declined", out.getvalue())
        self.assertFalse((self.remotes / "newapp.git").exists())
        self.assertTrue([x for x in self.e.sessions() if x["role"] == "coordinator"])


if __name__ == "__main__":
    unittest.main()


class PreflightTests(Case):
    """EASE-1r (lc-a0jb.10): before it changes anything, setup reads everything the run needs and prints it as one list
    (engine, checkout, remote, beads, .beads, files, trust, commit); every stop is in that one list, so one more run
    does it, and a run with no terminal ends with the owner's command (core/frontdoor.py owner_block)."""

    def test_every_stop_is_in_one_list_and_nothing_is_changed(self):
        self.e.set_state(orca_up=False)
        self.e.trust(self.repo, accepted=False)
        (self.repo / ".gitignore").write_text("node_modules\n")  # left by a tool, not committed
        r = self.e.run(str(self.repo), adapt=True)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        for item in ("engine", "trust"):
            self.assertIn(f"preflight {item}: stop", r.stdout)
        self.assertIn("preflight files: ok", r.stdout)  # EASE-5: setup commits no adapted files, so a loose file stops nothing
        msg = r.stderr.split("stopped before changing anything", 1)[1]
        self.assertIn("2 thing(s) to fix first", msg)
        for needle in ("engine: orca runtime not reachable", "trust: Claude Code has not been told to trust",
                       "Nothing was changed"):
            self.assertIn(needle, msg)
        self.assertFalse(self.e.store(self.repo).exists())  # the settings store is not even made
        self.assertEqual([c for c in self.e.calls() if not c.startswith("orca status")], [])
        self.assertEqual(git("status", "--porcelain", cwd=self.repo), "?? .gitignore")
        tail = r.stdout[r.stdout.index("commands only you run"):]  # no terminal: the owner's line, at the end
        self.assertIn(f"lane-control project setup {self.repo}", tail)

    def test_the_list_comes_first_and_an_ok_run_goes_on(self):
        r = self.e.run(str(self.repo), "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr)
        out = r.stdout
        rows = re.findall(r"^preflight (\S+): (\S+)", out, re.M)
        self.assertEqual([i for i, _ in rows], ["engine", "checkout", "remote", "beads", ".beads", "files",
                                                "settings"])
        self.assertEqual(dict(rows)["engine"], "ok")
        self.assertLess(out.index("preflight files:"), out.index("orca-repo:"))
        asks = [i for i, s in rows if s == "asks"]  # beads: none here, and bd and gh are on PATH
        self.assertEqual(asks, ["beads"])
        tail = out[out.index("commands only you run"):]  # no terminal to ask in: the owner's line, at the end
        self.assertIn(f"lane-control project setup {self.repo} --no-start --skip-adapt", tail)

    def test_trust_is_a_question_in_a_terminal_and_a_stop_without_one(self):
        self.e.trust(self.repo, accepted=False)
        m = load()
        with mock.patch.dict(os.environ, self.e.env, clear=True), mock.patch("sys.stdin", Tty()), \
                mock.patch("builtins.input", return_value="n"), contextlib.redirect_stdout(Tty()) as out, \
                contextlib.redirect_stderr(io.StringIO()):
            m.main([str(self.repo), "--skip-adapt"])
        self.assertIn("preflight trust: asks", out.getvalue())  # then setup asks it, as before
        r = self.e.run(str(self.repo))
        self.assertIn("preflight trust: stop", r.stdout)
        r = self.e.run(str(self.repo), "--trust-folder")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("preflight trust: ok", r.stdout)

    def test_tracked_beads_files_are_named_with_their_fix(self):
        (self.repo / ".beads").mkdir()
        (self.repo / ".beads" / "config.yaml").write_text("prefix: app\n")
        git("add", ".beads", cwd=self.repo)
        git("commit", "-q", "-m", "bd init", cwd=self.repo)
        r = self.e.run(str(self.repo), "--no-start")
        line = next(ln for ln in r.stdout.splitlines() if ln.startswith("preflight .beads:"))
        self.assertIn("note", line)
        self.assertIn("git rm -r --cached .beads", line)

    def test_check_prints_the_list_and_the_owners_command_and_changes_nothing(self):
        self.e.trust(self.repo, accepted=False)
        r = self.e.run("--check", str(self.repo), adapt=True)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("preflight trust: asks", r.stdout)  # as the owner's run in a terminal would
        self.assertIn("preflight onboarding: makes", r.stdout)
        self.assertIn("preflight remote: asks", r.stdout)
        tail = r.stdout[r.stdout.index("commands only you run"):]
        self.assertIn(f"lane-control project setup {self.repo}", tail)
        self.assertNotIn("--check", tail)
        self.assertFalse(self.e.store(self.repo).exists())
        self.assertEqual(git("status", "--porcelain", cwd=self.repo), "")

    # --- EASE-1r review r1 ---------------------------------------------------------------------------------------

    def tree(self):
        """Everything under the scratch HOME (the repos, the store, the install, ~/.config's mode), less the stubs' own
        logs and the HOME folder's mtime (a stub's first log line makes a file there)."""
        snap = testhome.snapshot({str(self.e.home): None})
        return {k: v for k, v in snap.items() if k != str(self.e.home) and not os.path.basename(k).startswith("stub.")}

    def assertNothingChanged(self, before):
        self.assertEqual(testhome.differences(before, self.tree()), [])

    def test_a_folder_that_is_no_repo_yet_stops_before_git_init(self):
        # review M2: the trust stop of a plain folder came after its git init and an "Initial commit"
        d = self.e.home / "code" / "plain"
        d.mkdir(parents=True)
        (d / "notes.txt").write_text("mine\n")
        (self.e.home / ".config").chmod(0o775)
        before = self.tree()
        r = self.e.run(str(d), adapt=True)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("preflight checkout: makes", r.stdout)
        self.assertIn("preflight trust: stop", r.stdout)
        self.assertIn("stopped before changing anything", r.stderr)
        self.assertIn("Nothing was changed", r.stderr)
        self.assertNothingChanged(before)  # no .git, no install, no store, ~/.config still 0775
        self.assertFalse((d / ".git").exists())
        self.assertIn(f"lane-control project setup {d}", r.stdout[r.stdout.index("commands only you run"):])

    def test_a_stopped_run_installs_and_chmods_nothing(self):
        # review M2: the install was made (or current switched) and ~/.config chmod'ed before the preflight
        self.e.trust(self.repo, accepted=False)
        (self.e.home / ".config").chmod(0o775)
        before = self.tree()
        r = self.e.run(str(self.repo), adapt=True)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertNotIn("lane-control:", r.stdout)
        self.assertNothingChanged(before)
        self.assertEqual((self.e.home / ".config").stat().st_mode & 0o777, 0o775)

    def test_a_stop_after_the_clone_says_what_was_made(self):
        m = load()
        rows = [("checkout", "ok", "on main"), ("files", "stop", "x")]
        msg = m.preflight_stop(rows, made="the clone of file:///r/a.git in /c/a")
        self.assertIn("Made before this list could be read: the clone of file:///r/a.git in /c/a; nothing else was "
                      "changed", msg)
        self.assertNotIn("Nothing was changed", msg)
        self.assertIn("before changing anything", m.preflight_stop(rows))

    def origin_ahead(self):
        """self.repo with an origin, and origin one commit ahead of it (pushed from another clone)."""
        bare = self.e.home / "origin.git"
        git("init", "-q", "--bare", "-b", "main", str(bare), cwd=self.e.home)
        git("remote", "add", "origin", str(bare), cwd=self.repo)
        git("push", "-q", "-u", "origin", "main", cwd=self.repo)
        other = self.e.home / "other"
        git("clone", "-q", str(bare), str(other), cwd=self.e.home)
        git("commit", "-q", "--allow-empty", "-m", "ahead", cwd=other)
        git("push", "-q", "origin", "main", cwd=other)
        return bare

    def test_check_fetches_nothing_into_git(self):
        # review M3: the preflight's stale_checkout ran git fetch, which wrote FETCH_HEAD, objects and refs
        self.origin_ahead()
        before = self.tree()
        r = self.e.run("--check", str(self.repo), adapt=True)
        self.assertIn("preflight checkout: stop", r.stdout)
        self.assertIn("behind origin/main", r.stdout)
        self.assertNothingChanged(before)
        self.assertFalse((self.repo / ".git" / "FETCH_HEAD").exists())

    def test_check_of_a_set_up_project_exits_0_and_lists_the_next_runs_stops(self):
        # review M4: ONBOARDING.md says check exits 0 when the project has its coordinator
        self.assertEqual(self.e.run(str(self.repo), "--no-start").returncode, 0)
        self.origin_ahead()
        r = self.e.run("--check", str(self.repo), adapt=True)
        self.assertIn("check persona: ok", r.stdout)
        self.assertIn("check persona anchor: ok", r.stdout)
        self.assertIn("preflight checkout: stop", r.stdout)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("check: ok (nothing was changed; a setup run now would stop on checkout", r.stdout)

    def test_an_attached_repos_stop_is_in_the_first_list(self):
        # review M5: an attached repo was checked after the list, alone: run 1 named only trust, run 2 the attached
        api = self.e.repo("api")
        git("checkout", "-q", "--detach", cwd=api)
        self.e.trust(self.repo, accepted=False)
        before = self.tree()
        r = self.e.run(str(self.repo), "--with", str(api), adapt=True)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("preflight trust: stop", r.stdout)
        self.assertIn(f"preflight attached {api}: stop (the checkout is on a detached HEAD", r.stdout)
        msg = r.stderr.split("stopped before changing anything", 1)[1]
        self.assertIn("2 thing(s) to fix first", msg)
        self.assertNothingChanged(before)

    def test_a_settings_value_of_the_wrong_type_stops_in_the_list(self):
        # review M5: validate_settings ran after offer_remote and beads_report, which may make GitHub repos on a yes
        store = self.e.store(self.repo)
        store.mkdir(parents=True)
        (store / "settings.json").write_text(json.dumps({"root": str(self.repo), "private": "oops"}))
        status, out, asked = OnePassTests.one_run(self, self.repo, "--trust-folder")
        self.assertEqual(status, 1, out)
        self.assertIn("preflight settings: stop", out)
        self.assertIn("private must be a list", out)
        self.assertEqual(asked, [])  # no remote, no beads question
        self.assertNotIn("remote: created", out)

    def test_the_owners_line_keeps_the_runs_options(self):
        m = load()
        line = m.setup_line(Path("/r/app"), ["--name", "gadget", ".", "--private", "secrets/*", "--check"])
        self.assertEqual(line, "lane-control project setup /r/app --name gadget --private 'secrets/*'")


class ReviewRound2Tests(Case):
    """EASE-1r review r2: M1 (a URL stopped with no terminal names what is there), m1 (what stops a run is read before
    git init, the umask is set before a clone, a failed install after a clone says the clone was made), m2 (a check's
    git asks for no credential and waits 10s at most, and says which repo it could not reach), m3 (no lazy fetch in a
    partial clone), m5 (a stored value setup would refuse stops in the list), n1 (a kept install prints the list
    once)."""

    def tree(self):
        snap = testhome.snapshot({str(self.e.home): None})
        return {k: v for k, v in snap.items() if k != str(self.e.home) and not os.path.basename(k).startswith("stub.")}

    def assertNothingChanged(self, before):
        self.assertEqual(testhome.differences(before, self.tree()), [])

    def bare(self, name="lib"):
        """A bare origin holding one commit with a file in it."""
        src = self.e.repo(name + "-src")
        (src / "README.md").write_text("hi\n")
        git("add", "README.md", cwd=src)
        git("commit", "-q", "-m", "readme", cwd=src)
        bare = self.e.home / f"{name}.git"
        git("clone", "-q", "--bare", str(src), str(bare), cwd=self.e.home)
        return bare

    def test_a_url_stopped_with_no_terminal_names_the_url_and_how_to_get_the_folder(self):
        # M1: the trust stop and the owner's line named <dest>/<name>, which the stop before the clone never made
        bare = self.bare()
        url, dest = f"file://{bare}", self.e.home / "code"
        path = dest / "lib"
        r = self.e.run(url, "--dest", str(dest))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertFalse(path.exists())
        trust = next(ln for ln in r.stdout.splitlines() if ln.startswith("preflight trust:"))
        self.assertIn(f"`git clone {url} {path}`", trust)
        self.assertLess(trust.index("git clone"), trust.index(f"`cd {path} && claude`"))
        tail = r.stdout[r.stdout.index("commands only you run"):]
        line = next(ln.strip() for ln in tail.splitlines() if "lane-control project setup" in ln)
        self.assertEqual(line, f"lane-control project setup {url} --dest {dest} --skip-adapt")
        git("clone", "-q", url, str(path), cwd=self.e.home)  # what the row says, then the line runs
        self.e.trust(path)
        r = subprocess.run([sys.executable, str(SETUP), *shlex.split(line)[3:]], env=self.e.env, capture_output=True,
                           text=True)
        self.assertNotIn("is not a directory", r.stderr)
        self.assertIn("preflight trust: ok", r.stdout)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_a_folder_with_cotal_leftovers_stops_before_git_init(self):
        # m1: refuse_here ran after the git init and its "Initial commit", then said "Nothing was changed"
        d = self.e.home / "code" / "plain"
        (d / ".cotal" / "agents").mkdir(parents=True)
        self.e.trust(d)
        before = self.tree()
        r = self.e.run(str(d))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("move .cotal/ away and run again. Nothing was changed", r.stderr)
        self.assertFalse((d / ".git").exists())
        self.assertNothingChanged(before)

    def test_a_clone_and_a_git_init_under_a_loose_umask_are_not_group_writable(self):
        # m1: host_hygiene's umask 022 came after resolve_repo, so the clone and git init took the caller's 002
        bare = self.bare()
        dest = self.e.home / "code"
        plain = self.e.home / "code" / "plain"
        plain.mkdir(parents=True)
        self.e.trust(plain)
        for target in (f"file://{bare}", str(plain)):
            r = subprocess.run([sys.executable, str(SETUP), target, "--dest", str(dest), "--no-start", "--skip-adapt"],
                               env=self.e.env, capture_output=True, text=True, preexec_fn=lambda: os.umask(0o002))
            self.assertIn("repo: created", r.stdout, r.stdout + r.stderr)
        self.assertEqual((dest / "lib" / "README.md").stat().st_mode & 0o777, 0o644)
        for d in (dest / "lib" / ".git" / "objects", plain / ".git" / "objects", plain / ".git"):
            self.assertEqual(d.stat().st_mode & 0o777, 0o755, d)

    def test_a_failed_install_after_a_clone_says_the_clone_was_made(self):
        # m1: use_install's "nothing was changed" followed the clone
        bare = self.bare()
        url, dest = f"file://{bare}", self.e.home / "code"
        tar = self.e.bin / "tar"
        tar.write_text("#!/bin/sh\necho 'tar: No space left on device' >&2\nexit 2\n")
        tar.chmod(0o755)
        r = self.e.run(url, "--dest", str(dest), "--no-start")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertTrue((dest / "lib" / ".git").is_dir())
        self.assertIn(f"Made before it: the clone of {url} in {dest / 'lib'}; nothing else was changed", r.stderr)
        self.assertNotIn("nothing was changed", r.stderr)

    def test_a_check_asks_git_for_no_credential_and_changes_no_environment(self):
        # m2, m3: the reads run with no terminal prompt, no askpass, no lazy fetch; the caller's own are restored
        m = load()
        own = {"GIT_ASKPASS": "/opt/askpass", "SSH_ASKPASS": "/opt/askpass"}
        with mock.patch.dict(os.environ, own):
            for k in ("GIT_TERMINAL_PROMPT", "GIT_NO_LAZY_FETCH", "SSH_ASKPASS_REQUIRE", "GCM_INTERACTIVE"):
                os.environ.pop(k, None)
            with m.reads_only():
                inside = dict(os.environ)
            after = dict(os.environ)
        self.assertEqual(inside["GIT_TERMINAL_PROMPT"], "0")
        self.assertEqual(inside["GIT_NO_LAZY_FETCH"], "1")
        self.assertEqual(inside["SSH_ASKPASS_REQUIRE"], "never")
        self.assertEqual(inside["GCM_INTERACTIVE"], "never")
        self.assertNotEqual(inside["GIT_ASKPASS"], "/opt/askpass")
        self.assertEqual(subprocess.run([inside["GIT_ASKPASS"], "Username:"], capture_output=True).returncode, 1)
        self.assertEqual({k: after.get(k) for k in own}, own)
        for k in ("GIT_TERMINAL_PROMPT", "GIT_NO_LAZY_FETCH", "SSH_ASKPASS_REQUIRE", "GCM_INTERACTIVE"):
            self.assertNotIn(k, after)

    def test_a_check_against_an_origin_that_wants_a_login_never_prompts(self):
        # m2: in a terminal, `Username for ...:` came up in the middle of the read-only check and waited 60s
        import http.server
        import threading

        class Login(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Basic realm="x"')
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *a):
                pass

        srv = http.server.HTTPServer(("127.0.0.1", 0), Login)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        git("remote", "add", "origin", f"http://127.0.0.1:{srv.server_port}/app.git", cwd=self.repo)
        start = time.time()
        pid, fd = __import__("pty").fork()
        if pid == 0:
            try:
                os.execve(sys.executable, [sys.executable, str(SETUP), "--check", str(self.repo)], self.e.env)
            finally:
                os._exit(127)
        out = b""
        while time.time() < start + 40:
            import select
            ready, _, _ = select.select([fd], [], [], 0.5)
            if ready:
                try:
                    chunk = os.read(fd, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                out += chunk
        else:
            os.kill(pid, 9)
        os.waitpid(pid, 0)
        os.close(fd)
        text = out.decode(errors="replace")
        self.assertNotIn("Username for", text)
        self.assertNotIn("Password for", text)
        self.assertLess(time.time() - start, 30, text)
        self.assertIn("preflight checkout:", text)

    def test_a_check_against_an_origin_that_hangs_ends_in_10s_and_names_the_repo(self):
        # m2: 60s per repo, then a note that named no repo; and the hung ssh is not left running
        pids = self.e.home / "hang.pids"
        hang = self.e.bin / "hang-ssh"
        hang.write_text(f"#!/bin/sh\necho $$ >> {pids}\nexec sleep 100\n")
        hang.chmod(0o755)
        git("remote", "add", "origin", "ssh://git@example.invalid/app.git", cwd=self.repo)
        start = time.time()
        r = self.e.run("--check", str(self.repo), adapt=True, env_extra={"GIT_SSH": str(hang)})
        self.assertLess(time.time() - start, 30, r.stdout + r.stderr)
        self.assertIn(f"could not reach origin of {self.repo}", r.stderr)
        for pid in [int(p) for p in pids.read_text().split()]:
            for _ in range(20):
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    break
                time.sleep(0.1)
            else:
                os.kill(pid, 9)
                self.fail(f"the origin's ssh {pid} was left running")

    def test_check_in_a_partial_clone_fetches_nothing(self):
        # m3: `git cat-file -e <tip>` lazy-fetched origin's tip from the promisor remote into .git/objects
        bare = self.bare()
        git("config", "uploadpack.allowFilter", "true", cwd=bare)
        git("config", "uploadpack.allowAnySHA1InWant", "true", cwd=bare)
        clone = self.e.home / "src" / "partial"
        git("clone", "-q", "--filter=blob:none", f"file://{bare}", str(clone), cwd=self.e.home)
        self.e.trust(clone)
        other = self.e.home / "other"
        git("clone", "-q", str(bare), str(other), cwd=self.e.home)
        (other / "new.txt").write_text("new\n")
        git("add", "new.txt", cwd=other)
        git("commit", "-q", "-m", "ahead", cwd=other)
        git("push", "-q", "origin", "main", cwd=other)
        before = self.tree()
        r = self.e.run("--check", str(clone), adapt=True)
        self.assertIn("preflight checkout: stop", r.stdout, r.stdout + r.stderr)
        self.assertNothingChanged(before)

    def test_a_stored_value_setup_would_refuse_stops_in_the_list(self):
        # m5: settings_row checked types only; resolve_settings refused the value after the install, the remote and
        # the beads offers
        store = self.e.store(self.repo)
        store.mkdir(parents=True)
        for st, needle in (({"permission_mode": "yolo"}, "permission_mode 'yolo' must be one of"),
                           ({"models": {"coordinator": "nope"}}, "models.coordinator is 'nope'"),
                           ({"private": ["/etc/*"]}, "private glob '/etc/*'")):
            with self.subTest(st=st):
                (store / "settings.json").write_text(json.dumps({"root": str(self.repo), **st}))
                before = self.tree()
                r = self.e.run(str(self.repo), "--trust-folder")
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn("preflight settings: stop", r.stdout)
                self.assertIn(needle, r.stdout)
                self.assertNotIn("Traceback", r.stderr)
                self.assertNothingChanged(before)  # nothing installed, written or offered
                r = self.e.run("--check", str(self.repo), adapt=True)
                self.assertIn("preflight settings: stop", r.stdout)
                self.assertIn("a setup run now would stop on", r.stdout)
        (store / "settings.json").write_text(json.dumps({"root": str(self.repo), "permission_mode": "yolo"}))
        r = self.e.run(str(self.repo), "--trust-folder", "--permission-mode", "auto")  # the flag wins, as in setup
        self.assertIn("preflight settings: ok", r.stdout)

    def test_a_kept_install_prints_the_list_once(self):
        # n1: the kept tree re-ran the whole preflight after this checkout had printed it
        self.assertEqual(self.e.run(str(self.repo), "--no-start").returncode, 0)  # installs this checkout's HEAD
        clone, lane = self.e.home / "lc-main", self.e.home / "lc-lane"
        subprocess.run(["git", "clone", "-q", str(ROOT), str(clone)], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(clone), "worktree", "add", "-q", "-b", "lane", str(lane)], check=True,
                       capture_output=True)
        for rel in ("core/scripts/project-setup", "core/install.py", "core/frontdoor.py"):  # this tree's, as it is
            shutil.copy(ROOT / rel, lane / rel)
        (lane / "README.md").write_text((lane / "README.md").read_text() + "\nlane\n")
        subprocess.run(["git", "-C", str(lane), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "lane"],
                       check=True, capture_output=True)
        r = self.e.run(str(self.repo), "--no-start", env_extra={"LANE_CONTROL_SWITCH": ""},
                       script=lane / "core" / "scripts" / "project-setup")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("the kept install", r.stderr)
        self.assertEqual(r.stdout.count("preflight: read"), 1, r.stdout)


class InstallTests(Case):
    """INST-1 (lc-7gk): project-setup installs this checkout's HEAD as the machine's tree and names its stable path."""

    def lc(self):
        return self.e.home / ".local" / "share" / "lane-control"

    def lane(self, role):
        return self.repo / ".lane-control" / f"{role}.md"

    def head(self):
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()

    def test_the_persona_names_the_installed_current_path_not_the_checkout(self):
        r = self.e.run(str(self.repo), "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn(f"lane-control: installed {self.head()} at {self.lc() / 'current'}", r.stdout)
        text = (self.repo / ".lane-control" / "settings.md").read_text()
        self.assertIn(str(self.lc() / "current"), text)
        self.assertNotIn(str(ROOT), text)
        self.assertEqual(os.readlink(self.lc() / "current"), self.head())
        tool = self.e.home / ".agents" / "bin" / "lane-heavy"
        self.assertTrue(tool.is_symlink())
        self.assertEqual(os.readlink(tool), str(self.lc() / "current" / "core" / "scripts" / "lane-heavy"))
        r = self.e.run(str(self.repo), "--no-start")
        self.assertIn(f"lane-control: exists {self.head()}", r.stdout)

    def test_the_sha_is_recorded_and_show_names_a_newer_install(self):
        self.e.run(str(self.repo), "--no-start")
        st = json.loads((self.e.store(self.repo) / "settings.json").read_text())
        self.assertEqual(st["lane_control"], self.head())
        r = self.e.run(str(self.repo), "--show", adapt=True)
        self.assertNotIn("run project-setup --refresh", r.stdout)
        other = "f" * 40  # a later install: its tree and the switched link
        (self.lc() / other).mkdir()
        (self.lc() / other / ".lane-control-sha").write_text(other + "\n")
        (self.lc() / "current").unlink()
        (self.lc() / "current").symlink_to(other)
        r = self.e.run(str(self.repo), "--show", adapt=True)
        self.assertIn(f"lane-control {other[:12]} installed, project set up with {self.head()[:12]}: "
                      "run project-setup --refresh", r.stdout)

    def test_a_machine_set_up_before_moves_to_the_install_with_one_line(self):
        self.e.run(str(self.repo), "--no-start")
        shutil.rmtree(self.lc())  # as before INST-1: copies in ~/.agents/bin, no install, no sha in the store
        tool = self.e.home / ".agents" / "bin" / "lane-heavy"
        tool.unlink()
        tool.write_text("#!/bin/sh\necho copy\n")
        f = self.e.store(self.repo) / "settings.json"
        st = json.loads(f.read_text())
        st.pop("lane_control")
        f.write_text(json.dumps(st))
        r = self.e.run(str(self.repo), "--refresh", adapt=True)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("this machine moves to the install", r.stderr)
        self.assertIn("lane-control: moved", r.stdout)
        self.assertTrue(tool.is_symlink())
        self.assertIn(str(self.lc() / "current"), (self.repo / ".lane-control" / "settings.md").read_text())

    def test_the_persona_hook_names_current_not_the_checkout(self):
        r = self.e.run(str(self.repo), "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        hook = (self.repo / ".claude" / "settings.local.json").read_text()  # INST-1 review B1
        self.assertIn(str(self.lc() / "current" / "core" / "harnesses" / "persona-hook.sh"), hook)
        self.assertNotIn(str(ROOT), hook)

    def test_a_failed_install_exits_1_and_changes_nothing(self):
        self.e.run(str(self.repo), "--no-start")
        other = "e" * 40  # the machine is on another install; this run would switch, but tar fails
        shutil.rmtree(self.lc() / self.head())
        (self.lc() / other).mkdir()
        (self.lc() / other / ".lane-control-sha").write_text(other + "\n")
        (self.lc() / "current").unlink()
        (self.lc() / "current").symlink_to(other)
        tar = self.e.bin / "tar"
        tar.write_text("#!/bin/sh\necho 'tar: No space left on device' >&2\nexit 2\n")
        tar.chmod(0o755)
        persona = (self.repo / ".lane-control" / "settings.md").read_text()
        r = self.e.run(str(self.repo), "--refresh", adapt=True)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("nothing was changed", r.stderr)
        self.assertEqual(os.readlink(self.lc() / "current"), other)
        self.assertTrue((self.e.home / ".agents" / "bin" / "lane-heavy").is_symlink())
        self.assertEqual((self.repo / ".lane-control" / "settings.md").read_text(), persona)

    def test_a_lane_worktree_keeps_the_installed_tree_and_renders_from_it(self):
        self.e.run(str(self.repo), "--no-start")  # installs this checkout's HEAD (the tests say yes)
        head = self.head()
        clone, lane = Path(self.e.home) / "lc-main", Path(self.e.home) / "lc-lane"  # n2: its own clone and worktree
        subprocess.run(["git", "clone", "-q", str(ROOT), str(clone)], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(clone), "worktree", "add", "-q", "-b", "lane", str(lane)], check=True,
                       capture_output=True)
        skill = Path("orchestrators/native-orca/skills/native-orca-lanes/SKILL.md")
        persona = Path("orchestrators/native-orca/personas/coordinator.md")
        for rel in (skill, persona):
            (lane / rel).write_text((lane / rel).read_text() + "\nUNREVIEWED LANE RULE\n")
        subprocess.run(["git", "-C", str(lane), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "lane"],
                       check=True, capture_output=True)
        r = self.e.run(str(self.repo), "--refresh", adapt=True, env_extra={"LANE_CONTROL_SWITCH": ""},
                       script=lane / "core" / "scripts" / "project-setup")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("lane-control: kept", r.stdout)
        self.assertIn("the kept install", r.stderr)  # M7: the kept tree's own setup ran
        self.assertEqual(os.readlink(self.lc() / "current"), head)
        installed = self.e.home / ".agents" / "skills" / "native-orca-lanes" / "SKILL.md"
        self.assertNotIn("UNREVIEWED LANE RULE", installed.read_text())
        self.assertEqual(installed.read_text(), (self.lc() / head / skill).read_text())
        self.assertNotIn("UNREVIEWED LANE RULE", (self.lc() / "current" / persona).read_text())  # what is read
        self.assertIn(str(self.lc() / "current"), (self.repo / ".lane-control" / "settings.md").read_text())

    def test_tests_never_install_into_a_real_xdg_data_home(self):
        sentinel = Path(self.e.home) / "sentinel-data"  # INST-1 review M1: stands in for a real XDG_DATA_HOME
        sentinel.mkdir(exist_ok=True)
        with mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(sentinel)}):
            e = NativeEnv()
        self.addCleanup(e.close)
        self.assertNotEqual(e.env["XDG_DATA_HOME"], str(sentinel))
        r = e.run(str(e.repo()), "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(list(sentinel.iterdir()), [])
