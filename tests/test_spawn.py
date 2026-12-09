"""CLI-2 (lc-wja): spawn from the front door. `lane-control coordinator start|restart|status` uses LIV-1's live check
(running / recorded but dead / cannot tell) and never starts a second coordinator without a person's --force, which is
refused on `running` and recorded with how it was confirmed; restart closes a coordinator only on its own `ready to
stop <code>` reply; `lane-control lane new` is one request message to the coordinator's exactly-tied Run; `lane-control
lane list|status` reads Orca's worker list and shows each lane's own worker. Stub orca and a fake process table
(LANE_PROC_DIR) in a temporary HOME, as the liveness tests (tests/test_coordinator_liveness.py).

What only a person may do (lane new, --force) refuses whenever an agent may run it, and a test process has no
terminal: those paths' successes run in-process with project-setup's person check (agent_caller) patched, their
refusals as real subprocesses; agent_caller itself is tested on its own."""
import testhome  # noqa: F401,I001  first: temp HOME and XDG_*, and the watch on the real ones
import contextlib
import importlib.machinery
import importlib.util
import io
import itertools
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import test_coordinator_liveness as liveness  # a module, so its tests are not collected here a second time
import test_project_setup_native as native
from setup_fixture import Tty

ROOT = native.ROOT
SPAWN = ROOT / "core" / "scripts" / "lane-spawn"
CLI = ROOT / "core" / "scripts" / "lane-control"
AGENT_MARKS = ("LANE_ROLE", "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "OPENCODE", "OPENCODE_PID", "CODEX_SANDBOX")
_n = itertools.count()


def helpers(c):
    """A test class's helpers without its tests: a TestCase bound in this module would run its tests a second time."""
    return type(c.__name__, (), {k: v for k, v in vars(c).items() if not k.startswith("test")})


L, R = helpers(liveness.Liveness), helpers(liveness.Restored)


def load(path: Path, name: str):
    loader = importlib.machinery.SourceFileLoader(f"{name}_{next(_n)}", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class Spawn(native.Case):
    setup_project = L.setup_project
    process, terminals, started, closes = L.process, L.terminals, L.started, L.closes
    restart_server, unreadable = L.restart_server, L.unreadable
    restore, argv, transcript = R.restore, R.argv, R.transcript

    def env(self, extra=None):
        env = {k: v for k, v in self.e.env.items() if k not in AGENT_MARKS}  # the test's own agent session, if any
        env.update(extra or {})
        return {k: v for k, v in env.items() if v is not None}

    def spawn(self, *args, env_extra=None):
        return subprocess.run([sys.executable, str(SPAWN), *args], env=self.env(env_extra), capture_output=True,
                              text=True, stdin=subprocess.DEVNULL, timeout=180)

    def as_person(self, path, name, args, answer="y", env_extra=None, patches=()):
        """main() of a script in this process, as a person at a terminal: the person check passes, `answer` is what
        they type; `patches`: (attribute, value) on the loaded module. (exit, stdout and the output of the scripts it
        runs, stderr, the input mock)."""
        with mock.patch.dict(os.environ, self.env(env_extra), clear=True), tempfile.TemporaryFile() as sub:
            mod = load(path, name)
            ps = getattr(mod, "ps", mod)
            saved = os.dup(1)
            os.dup2(sub.fileno(), 1)  # what the scripts it runs print
            try:
                with mock.patch.object(ps, "agent_caller", return_value=""), \
                        mock.patch("sys.stdin", Tty()), \
                        mock.patch("builtins.input", return_value=answer) as ask, \
                        contextlib.ExitStack() as more, \
                        contextlib.redirect_stdout(Tty()) as out, \
                        contextlib.redirect_stderr(io.StringIO()) as err:
                    for attr, value in patches:
                        more.enter_context(mock.patch.object(mod, attr, value))
                    code = mod.main(list(args))
            finally:
                os.dup2(saved, 1)
                os.close(saved)
            sub.seek(0)
            return code, out.getvalue() + sub.read().decode(errors="replace"), err.getvalue(), ask

    def pause_person(self, *args, answer="y"):
        return self.as_person(ROOT / "core" / "scripts" / "project-pause", "pause_t", ["start", str(self.repo), *args],
                              answer)

    def spawn_person(self, *args, answer="y", env_extra=None, patches=()):
        return self.as_person(SPAWN, "spawn_t", args, answer, env_extra, patches)

    def state(self):
        return json.loads(self.e.state.read_text())

    def sent(self):
        return [m for m in self.state().get("sent", []) if not str(m.get("subject", "")).startswith("Re: ")]

    def forced(self):
        return self.e.settings(self.repo).get("forced_starts", [])


class PersonCheck(unittest.TestCase):
    """project-setup's agent_caller: every signal it has, and doubt refuses."""

    def setUp(self):
        self.m = native.load()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.proc = Path(tmp.name)

    def proc_entry(self, pid, argv, ppid):
        d = self.proc / str(pid)
        d.mkdir()
        (d / "cmdline").write_bytes(b"".join(a.encode() + b"\0" for a in argv))
        (d / "status").write_text(f"Name:\t{argv[0]}\nPPid:\t{ppid}\n")

    def ask(self, env=None, tty=True, place=None):
        return self.m.agent_caller(place, env={"ORCA_TERMINAL_HANDLE": "term_me", **(env or {})}, tty=tty,
                                   proc=str(self.proc), pid=500)

    def test_a_person_in_a_plain_orca_terminal_passes(self):
        self.proc_entry(500, ["/x/bin/fish"], 400)
        self.proc_entry(400, ["/x/orca-app/orca", "--type=pty-host"], 1)
        self.assertEqual(self.ask(env={"ORCA_AGENT_PANE": "1", "ORCA_AGENT_HOOK_PORT": "1"}), "")  # every Orca shell

    def test_each_agent_signal_refuses(self):
        self.proc_entry(500, ["/x/bin/fish"], 1)
        for k in AGENT_MARKS:
            self.assertIn(k, self.ask(env={k: "1"}))
        self.assertIn("no terminal", self.ask(tty=False))

    def test_an_agent_among_the_parents_refuses(self):
        self.proc_entry(500, ["/bin/bash", "-c", "lane-control lane new app x"], 400)
        self.proc_entry(400, ["claude", "--plugin-dir", "/x"], 300)
        self.proc_entry(300, ["/x/bin/fish"], 1)
        self.assertIn("parent process 400 is an agent (claude)", self.ask())

    def test_an_unreadable_process_tree_refuses(self):
        self.proc_entry(500, ["/x/bin/fish"], 400)  # 400 is not there
        self.assertIn("cannot tell a person runs it", self.ask())

    def test_orca_naming_the_terminal_a_workers_or_an_agents_refuses(self):
        self.proc_entry(500, ["/x/bin/fish"], 1)

        class Place:
            def __init__(self, terms, workers):
                self.answers = {"terminal": {"result": {"terminals": terms}},
                                "orchestration": {"result": {"workers": workers}}}

            def jrun(self, *args):
                return self.answers[args[0]]
        self.assertEqual(self.ask(place=Place([{"handle": "term_me"}], [])), "")
        self.assertIn("worker", self.ask(place=Place([], [{"terminal": "term_me"}])))
        self.assertIn("worker", self.ask(place=Place([], [{"terminal": "term_me", "state": "working"}])))
        # a finished worker's tab, now the owner's shell, is not a worker's any more
        self.assertEqual(self.ask(place=Place([], [{"terminal": "term_me", "state": "succeeded"}])), "")

    def test_orcas_agent_mark_on_the_tab_alone_is_no_agent(self):
        # lc-voo2, field 2026-12-07: Orca keeps claude-agent-teams on the owner's tab that once ran an agent
        class Place:
            def jrun(self, *args):
                if args[0] == "terminal":
                    return {"result": {"terminals": [{"handle": "term_me", "agentIdentity": "claude-agent-teams"}]}}
                return {"result": {"workers": []}}
        self.proc_entry(500, ["/x/bin/fish"], 400)
        self.proc_entry(400, ["/x/orca-app/orca", "--type=pty-host"], 1)
        self.assertEqual(self.ask(place=Place()), "")
        # an agent that does run there is among the parents, and refused
        self.proc_entry(600, ["/bin/bash", "-c", "lane-control coordinator start app --force"], 450)
        self.proc_entry(450, ["claude", "--name", "x"], 500)
        self.assertIn("parent process 450 is an agent (claude)", self.m.agent_caller(
            Place(), env={"ORCA_TERMINAL_HANDLE": "term_me"}, tty=True, proc=str(self.proc), pid=600))


    @staticmethod
    def paged(pages, endless=False, where="top", terms=()):
        """A Place whose worker-list is `pages` (lists of rows), the next cursor at the top or in result.page; endless:
        the last page names a next one for ever."""
        class Place:
            asked = []

            def jrun(self, *args):
                if args[0] == "terminal":
                    return {"result": {"terminals": list(terms)}}
                self.asked.append(args)
                i = int(args[args.index("--cursor") + 1]) if "--cursor" in args else 0
                more = {"nextCursor": str(i + 1)} if endless or i + 1 < len(pages) else {}
                res = {"workers": pages[min(i, len(pages) - 1)]}
                res.update({"page": more} if where == "page" else more)
                return {"result": res}
        return Place()

    def test_a_workers_terminal_is_found_on_a_later_page(self):
        # lc-tlsp: only the newest 100 workers were read
        self.proc_entry(500, ["/x/bin/fish"], 1)
        for where in ("top", "page"):
            with self.subTest(cursor=where):
                older = self.paged([[{"terminal": "term_a"}], [{"agentTerminalHandle": "term_me"}]], where=where)
                self.assertIn("is a worker's in Orca's worker list", self.ask(place=older))
                self.assertIn(("--limit", "100", "--cursor", "1"), [a[-4:] for a in older.asked])
                self.assertEqual(self.ask(place=self.paged([[{"terminal": "term_a"}], []], where=where)), "")

    def test_a_cut_worker_list_does_not_refuse_for_good_and_says_so_in_one_line(self):
        # review r1 m1: once Orca holds more rows than are read, every call was refused, with no way out
        self.proc_entry(500, ["/x/bin/fish"], 1)
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(self.ask(place=self.paged([[{"terminal": "term_a"}]], endless=True)), "")
        (line,) = err.getvalue().splitlines()
        self.assertIn("Orca's worker list is cut at 100 pages", line)
        self.assertIn("term_me is not among the rows read", line)
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(self.ask(place=self.paged([[]])), "")  # a whole list: nothing to say
            mine = self.paged([[{"terminal": "term_me"}]], endless=True)  # seen: still refused
            self.assertIn("is a worker's", self.ask(place=mine))
            marked = self.paged([[]], endless=True, terms=[{"handle": "term_me", "agentIdentity": "claude"}])
            self.assertEqual(self.ask(place=marked), "")  # Orca's mark is no signal (lc-voo2): the note again
        self.assertEqual(len(err.getvalue().splitlines()), 1)

    def test_a_page_with_no_worker_list_refuses(self):
        self.proc_entry(500, ["/x/bin/fish"], 1)

        class Place:
            def jrun(self, *args):
                return {"result": {"terminals": []} if args[0] == "terminal" else {}}
        self.assertIn("could not be read", self.ask(place=Place()))


class LaneListPages(unittest.TestCase):
    """lane-spawn's all_pages: a cut worker list is said (lc-tlsp, PAGE-1 review m1)."""

    class Place:
        def __init__(self, pages):
            self.pages = pages

        def jrun(self, *args):
            i = int(args[args.index("--cursor") + 1]) if "--cursor" in args else 0
            more = {"nextCursor": str(i + 1)} if i + 1 < self.pages else {}
            return {"result": {"workers": [{"dispatchId": f"ctx_{i}"}], "page": more}}

    def test_every_page_up_to_the_cap_and_a_cut_is_marked(self):
        mod = load(SPAWN, "spawn_pages")
        rows, scope = mod.all_pages(self.Place(100), "orchestration", "worker-list", "--full")
        self.assertEqual((len(rows), bool(scope.get("cut"))), (100, False))
        rows, scope = mod.all_pages(self.Place(101), "orchestration", "worker-list", "--full")
        self.assertEqual((len(rows), scope.get("cut")), (100, True))


@unittest.skipIf(os.geteuid() == 0, "root reads every file")
class CoordinatorStart(Spawn):
    def test_a_running_coordinator_is_said_and_nothing_starts(self):
        self.setup_project()
        r = self.spawn("coordinator", "start", str(self.repo))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("session coordinator: exists", r.stdout)
        self.assertEqual(len(self.started()), 1)

    def test_recorded_but_dead_starts_it(self):
        self.setup_project()
        self.restart_server()
        r = self.spawn("coordinator", "start", str(self.repo))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("recorded but dead", r.stdout)
        self.assertEqual((len(self.started()), self.forced()), (2, []))

    def test_cannot_tell_starts_no_second_coordinator_without_force(self):
        self.restore()
        before = self.e.settings(self.repo)["terminals"]
        r = self.spawn("coordinator", "start", "app")  # by its name, as the owner types it
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("cannot tell", r.stdout)
        self.assertIn("4101", r.stdout)  # what it found: the process it could not place
        self.assertEqual((len(self.started()), self.e.settings(self.repo)["terminals"]), (1, before))
        self.assertEqual(self.forced(), [])

    def test_force_is_refused_when_an_agent_may_run_it(self):
        # review B2/M4: a worker has no LANE_ROLE; an agent's marker, no terminal or an agent parent each refuse
        self.restore()
        for extra in ({"CLAUDECODE": "1"}, {"LANE_ROLE": "machine-coordinator"}, {}):
            for yes in ((), ("--yes",)):
                r = self.spawn("coordinator", "start", str(self.repo), "--force", *yes, env_extra=extra)
                self.assertEqual(r.returncode, 1, (extra, r.stdout))
                self.assertIn("is for a person at a terminal", r.stderr)
                # review M3 (lc-voo2): a refusal names the way past it
                self.assertIn("Nothing was started: run it yourself in a new terminal tab with no agent in it",
                              r.stderr)
        self.assertEqual((len(self.started()), self.forced()), (1, []))

    def test_force_yes_starts_it_and_records_how_it_was_confirmed(self):
        self.restore()
        old = self.e.settings(self.repo)
        code, out, err, ask = self.pause_person("--force", "--yes")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(ask.call_count, 0)  # --yes: not asked
        found = next(l for l in out.splitlines() if l.strip().startswith("found:"))
        for needed in (old["terminals"]["coordinator"], "pid 4101", "--resume"):  # the terminal and the process
            self.assertIn(needed, found)
        self.assertIn("session coordinator: forced", out)
        self.assertNotIn("recorded but dead", out)
        self.assertEqual(len(self.started()), 2)
        (rec,) = self.forced()
        new = self.e.settings(self.repo)
        self.assertEqual((rec["role"], rec["confirmed"], rec["from_terminal"]), ("coordinator", "--yes", "term_owner"))
        self.assertEqual(rec["outcome"], f"started in {new['terminals']['coordinator']}")
        self.assertNotIn("by", rec)  # it never claims who typed it
        self.assertIn("4101", rec["doubt"])
        self.assertEqual(rec["terminals"], [old["terminals"]["coordinator"]])
        self.assertRegex(rec["at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertIn(old["runs"]["coordinator"], new["old_runs"])
        self.assertEqual(self.closes(), [])  # what it could not place is left open, never closed for the owner

    def test_a_forced_start_that_fails_says_so_and_keeps_the_old_record(self):
        # review m4: recorded after the terminal exists, with what came of it
        self.restore()
        old = self.e.settings(self.repo)
        self.e.set_state(create_fails=True)
        code, out, err, _ = self.pause_person("--force", "--yes")
        self.assertEqual(code, 1, out + err)
        (rec,) = self.forced()
        self.assertTrue(rec["outcome"].startswith("failed"), rec)
        st = self.e.settings(self.repo)
        self.assertEqual((st["terminals"], st["runs"]), (old["terminals"], old["runs"]))

    def test_force_is_refused_on_a_running_coordinator(self):
        self.setup_project()
        for extra in ((), ("--yes",)):
            code, out, err, _ = self.pause_person("--force", *extra)
            self.assertEqual(code, 1, out)
            self.assertIn("never starts a second one", err)
            self.assertIn("restart", err)
            self.assertEqual((len(self.started()), self.forced()), (1, []))

    def test_force_on_a_dead_coordinator_is_not_needed_and_records_nothing(self):
        self.setup_project()
        self.restart_server()
        code, out, err, _ = self.pause_person("--force")
        self.assertEqual(code, 0, out + err)
        self.assertIn("force: not needed", out)
        self.assertEqual((len(self.started()), self.forced()), (2, []))

    def test_yes_alone_is_a_usage_error(self):
        self.restore()
        self.assertEqual(self.spawn("coordinator", "start", str(self.repo), "--yes").returncode, 2)
        self.assertEqual(self.e.pause("start", str(self.repo), "--yes").returncode, 2)
        self.assertEqual(len(self.started()), 1)

    def test_force_asks_once_in_a_terminal(self):
        self.restore()
        code, out, err, ask = self.pause_person("--force", answer="n")
        self.assertEqual(code, 1, out + err)
        self.assertEqual(ask.call_count, 1)
        self.assertIn("second app coordinator", ask.call_args[0][0])
        self.assertIn("pid 4101", out)
        self.assertEqual((len(self.started()), self.forced()), (1, []))
        code, out, err, ask = self.pause_person("--force", answer="y")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(ask.call_count, 1)
        self.assertEqual((len(self.started()), [r["confirmed"] for r in self.forced()]), (2, ["y typed in a terminal"]))

    def test_status_says_what_the_check_found(self):
        self.restore()
        r = self.spawn("coordinator", "status", str(self.repo))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("cannot tell", r.stdout)

    def test_the_front_door_runs_it(self):
        self.setup_project()
        r = subprocess.run([str(CLI), "coordinator", "start", str(self.repo)], env=self.env(), capture_output=True,
                           text=True, stdin=subprocess.DEVNULL, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("session coordinator: exists", r.stdout)
        self.assertEqual(len(self.started()), 1)

    def test_options_are_never_abbreviated_and_waits_are_finite(self):
        # review n1, n2: `--o host` would reach the box as `--o host`; --wait nan or inf would wait forever
        for args in (["coordinator", "status", "app", "--o", "trial-vps"],
                     ["coordinator", "restart", "app", "--wait", "nan"],
                     ["coordinator", "restart", "app", "--wait", "inf"],
                     ["coordinator", "restart", "app", "--wait", "-1"]):
            self.assertEqual(self.spawn(*args).returncode, 2, args)


class Result:
    def __init__(self, code, out, err):
        self.returncode, self.stdout, self.stderr = code, out, err


class Restart(Spawn):
    READY = {"lane-control restart": "ready to stop {code}"}

    def restart(self, *args, env_extra=None, patches=()):
        """restart as a person at a terminal (it refuses agents: test_an_agent_is_refused)."""
        code, out, err, _ = self.spawn_person("coordinator", "restart", str(self.repo), *args, env_extra=env_extra,
                                              patches=patches)
        return Result(code, out, err)

    def test_an_agent_is_refused(self):
        # review round 2, m3
        self.setup_project()
        self.e.set_state(replies=self.READY)
        for extra in ({"CLAUDECODE": "1", "LANE_ROLE": "machine-coordinator"}, {}):
            r = self.spawn("coordinator", "restart", str(self.repo), env_extra=extra)
            self.assertEqual(r.returncode, 1, r.stdout)
            self.assertIn("restart is for a person at a terminal", r.stderr)
        self.assertEqual((self.sent(), len(self.started())), ([], 1))

    def test_an_agent_is_told_in_one_line_the_command_the_owner_runs(self):
        # lc-85bq: from an agent session it says, in one line, what the owner runs, and that a persona change needs none
        self.setup_project()
        r = self.spawn("coordinator", "restart", str(self.repo), env_extra={"CLAUDECODE": "1"})
        self.assertEqual(r.returncode, 1, r.stdout)
        lines = [l for l in r.stderr.splitlines() if l.strip()]
        self.assertEqual(len(lines), 1, r.stderr)
        self.assertIn("the owner runs `lane-control coordinator restart app` in an Orca terminal", lines[0])
        self.assertIn("`lane-control coordinator reread", lines[0])
        self.assertIn("Nothing was sent or started", lines[0])

    def test_reread_tells_the_running_coordinator_at_its_own_run_and_restarts_nothing(self):
        self.setup_project()
        n = len(self.started())
        r = self.spawn("coordinator", "reread", str(self.repo), env_extra={"CLAUDECODE": "1"})
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        (m,) = self.sent()
        rid = self.e.settings(self.repo)["runs"]["coordinator"]
        self.assertEqual((m["to"], m["subject"]), (f"run:{rid}", "lane-control updated: reread your persona"))
        self.assertIn(str(self.repo / ".lane-control" / "settings.md"), m["body"])
        self.assertEqual(len(self.started()), n)
        self.assertFalse([c for c in self.e.calls() if c.startswith("orca terminal send")])

    def test_reread_from_a_checkout_names_the_installed_persona(self):
        # review r1 m4: something installed is what every session reads, wherever the command runs from
        self.setup_project()
        env = self.env()
        data = Path(env.get("XDG_DATA_HOME") or Path(env["HOME"]) / ".local" / "share") / "lane-control"
        if not (data / "current").exists():
            sha = "a" * 40
            (data / sha).mkdir(parents=True)
            (data / sha / ".lane-control-sha").write_text(sha + "\n")
            (data / "current").symlink_to(sha)
        r = self.spawn("coordinator", "reread", str(self.repo))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        (m,) = self.sent()
        self.assertIn(f"`{data / 'current' / 'orchestrators' / 'native-orca' / 'personas' / 'coordinator.md'}`",
                      m["body"])
        self.assertNotIn(str(ROOT / "orchestrators"), m["body"])

    def test_reread_outside_an_orca_terminal_sends_nothing_and_says_so(self):
        # review r1 m1: Orca sends only from its own terminals; update names the coordinator it could not tell
        self.setup_project()
        r = self.spawn("coordinator", "reread", str(self.repo), env_extra={"ORCA_TERMINAL_HANDLE": None})
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("Orca terminal", r.stderr)
        self.assertIn("Nothing was sent", r.stderr)
        self.assertEqual(self.sent(), [])

    def test_the_order_claims_no_owner(self):
        self.setup_project()
        self.e.set_state(replies=self.READY)
        self.assertEqual(self.restart("--wait", "5").returncode, 0)
        body = self.sent()[0]["body"]
        self.assertTrue(body.startswith("A restart order from `lane-control coordinator restart`"), body)
        self.assertNotIn("The owner asks", body)

    def test_a_failed_mailbox_read_is_retried_and_then_calls_the_order_off(self):
        # review round 2, M2 (a)
        self.setup_project()
        self.e.set_state(inbox_fails=True)
        r = self.restart("--wait", "1", env_extra={"LANE_RESTART_POLL": "0.2"})
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("the last mailbox read failed", r.stderr)
        self.assertIn("`carry on", r.stderr)
        self.assertEqual((len(self.cancels()), self.closes(), len(self.started())), (1, [], 1))
        self.assertGreater(sum(c.startswith("orca orchestration inbox") for c in self.e.calls()), 1)

    def test_a_failed_worker_list_after_ready_calls_the_order_off(self):
        # review round 2, M2 (b)
        self.setup_project()
        self.e.set_state(replies=self.READY, worker_list_fails_on_reply=True)
        r = self.restart("--wait", "5")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("worker list", r.stderr)
        self.assertIn("`carry on", r.stderr)
        self.assertEqual((len(self.cancels()), self.closes(), len(self.started())), (1, [], 1))

    def test_ctrl_c_or_sigterm_while_waiting_calls_the_order_off(self):
        # review round 2, M2 (c)
        import signal

        def ctrl_c(*_):
            raise KeyboardInterrupt

        def sigterm(*_):
            os.kill(os.getpid(), signal.SIGTERM)  # handled by restart's own handler, in this thread
            time.sleep(1)
        before = signal.getsignal(signal.SIGTERM)
        for name, fake in (("interrupted (Ctrl-C)", ctrl_c), ("stopped by signal", sigterm)):
            with self.subTest(name):
                self.setUp()
                self.setup_project()
                r = self.restart("--wait", "5", patches=(("reply_to", fake),))
                self.assertEqual(r.returncode, 1, r.stdout)
                self.assertIn(name, r.stderr)
                self.assertIn("`carry on", r.stderr)
                self.assertEqual((len(self.cancels()), self.closes(), len(self.started())), (1, [], 1))
                self.assertIs(signal.getsignal(signal.SIGTERM), before)  # put back

    def test_a_box_lane_on_a_later_page_of_the_worker_list_is_seen(self):
        # review round 2, m6
        self.setup_project()
        run = self.e.settings(self.repo)["runs"]["coordinator"]
        done = [{"dispatchId": f"ctx_{i}", "runId": run, "liveness": "exited", "outcome": "succeeded"}
                for i in range(100)]
        self.e.set_state(workers=[*done, {"dispatchId": "ctx_late", "runId": run, "liveness": "live",
                                          "outcome": "in_progress", "host": "trial-vps"}])
        r = self.restart("--wait", "1")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("ctx_late (trial-vps, live)", r.stderr)
        self.assertEqual(self.sent(), [])

    def test_the_first_reply_is_by_number(self):
        # review round 2, n1: sequence 999 comes before 1000
        sp = load(SPAWN, "spawn_t")

        class Place:
            def jrun(self, *a):
                return {"result": {"messages": [
                    {"id": "m2", "thread_id": "m0", "from_handle": "run:r", "sequence": 1000, "body": "ready to stop x"},
                    {"id": "m1", "thread_id": "m0", "from_handle": "run:r", "sequence": 999, "body": "not now: merging"}]}}
        self.assertEqual(sp.reply_to(Place(), "term_me", "m0", {"run:r"})["id"], "m1")

    def cancels(self):
        return [m for m in self.sent() if m["subject"].endswith(": carry on")]

    def sends(self):
        return [c for c in self.e.calls() if c.startswith("orca orchestration send")]

    def test_the_message_id_is_read_from_the_full_and_the_compact_answers(self):
        # lc-km6p: Orca 1.4.291 prints `messageId` without --full; a relay's whole result has `relay.messageId`
        sp = load(SPAWN, "spawn_t")
        for result in ({"message": {"id": "msg_9"}}, {"messageId": "msg_9"},
                       {"relay": {"messageId": "msg_9", "dispatchId": "ctx_1"}}):
            self.assertEqual(sp.message_id({"ok": True, "result": result}), "msg_9", result)
        for got in (None, [], {}, {"result": None}, {"result": {"message": None, "relay": None}},
                    {"result": {"messageIds": ["msg_9"]}}):
            self.assertIsNone(sp.message_id(got), got)

    HELD = "Queued. run:run_1's terminal has typed text that is not sent yet; delivery is held until it is sent or " \
           "cleared."
    SOON = {"LANE_RESTART_NOTICE": "0.3", "LANE_RESTART_POLL": "0.2"}

    def notes(self, r, what):
        return [l for l in r.stdout.splitlines() if l.startswith(f"note: {what}")]

    def test_restart_says_nothing_is_sent_yet_before_its_first_look_at_orca(self):
        # lc-l15x: the checks before the order took 27 s with no line, and the owner went to nudge the coordinator
        self.setup_project()
        doubt = SimpleNamespace(live=None, doubt="its terminal is not read yet", found=[])
        r = self.restart(patches=(("live_coordinator", lambda *a: doubt),))
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("restart: checking app coordinator: nothing has been sent to it yet", r.stdout)
        self.assertEqual(self.sent(), [])

    def test_an_order_orca_holds_is_said_at_once_with_orcas_reason_and_the_terminal(self):
        # lc-l15x: Orca's send receipt says it is not typing its prompt, and restart waited without a word
        self.setup_project()
        handle = self.e.settings(self.repo)["terminals"]["coordinator"]
        self.e.set_state(delivery_hold=self.HELD, mail_state={"read": 0, "delivered_at": None})
        r = self.restart("--wait", "2", env_extra=self.SOON)  # still unread at the later look: no second note
        self.assertEqual(r.returncode, 1, r.stdout)
        (line,) = self.notes(r, "order")
        self.assertTrue(line.startswith("note: order held"), line)
        for needed in (self.HELD, handle, "orca-ide orchestration check"):
            self.assertIn(needed, line)
        self.assertEqual(len(self.cancels()), 1)

    def test_an_order_not_read_after_a_while_is_said_once(self):
        # lc-l15x: an order stored for an idle coordinator, never typed into its terminal, and no word of it
        self.setup_project()
        handle = self.e.settings(self.repo)["terminals"]["coordinator"]
        for delivered, said in ((None, "Orca has not typed its prompt"), ("2026-12-07T21:44:09Z", "Orca marked it delivered")):
            self.e.set_state(mail_state={"read": 0, "delivered_at": delivered}, sent=[])
            r = self.restart("--wait", "2", env_extra=self.SOON)
            self.assertEqual(r.returncode, 1, r.stdout)
            (line,) = self.notes(r, "order unread")
            for needed in (said, handle, "orca-ide orchestration check"):
                self.assertIn(needed, line)
            self.assertEqual(self.notes(r, "order held"), [])

    def test_an_unread_look_answered_in_another_shape_does_not_end_the_wait(self):
        # lc-l15x review m1: the look is for a note only, so no answer of it may call the order off early
        self.setup_project()
        for answer in ([], {"result": []}, {"result": {"messages": 1}}):
            self.e.set_state(run_inbox=answer, sent=[])
            r = self.restart("--wait", "2", env_extra=self.SOON)
            self.assertEqual((r.returncode, self.notes(r, "order")), (1, []), r.stdout)
            self.assertIn("no reply from app coordinator within 2s", r.stderr, answer)

    def test_an_order_it_has_read_or_answers_gets_no_note(self):
        self.setup_project()
        r = self.restart("--wait", "1", env_extra=self.SOON)  # read (the stub's default), still getting ready
        self.assertEqual((r.returncode, self.notes(r, "order")), (1, []), r.stdout)
        self.e.set_state(replies=self.READY, sent=[])
        r = self.restart("--wait", "5", env_extra=self.SOON)
        self.assertEqual((r.returncode, self.notes(r, "order")), (0, []), r.stderr + r.stdout)

    def test_restart_matches_the_reply_whatever_shape_the_send_answers(self):
        # lc-km6p: the order was delivered and restart said Orca gave no message id
        self.setup_project()
        for n, view in enumerate(("compact", "relay"), 2):
            self.e.set_state(replies=self.READY, send_view=view, sent=[])
            r = self.restart("--wait", "5")
            self.assertEqual(r.returncode, 0, view + r.stderr + r.stdout)
            self.assertIn("msg_1, code", r.stdout, view)
            self.assertEqual((len(self.started()), self.cancels()), (n, []), view)

    def test_restart_closes_it_only_after_its_own_ready_reply_then_starts_it(self):
        self.setup_project()
        run = self.e.settings(self.repo)["runs"]["coordinator"]
        old = self.e.settings(self.repo)["terminals"]["coordinator"]
        self.e.set_state(replies=self.READY)
        r = self.restart("--wait", "5")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        (order,) = self.sent()
        self.assertEqual(order["to"], f"run:{run}")
        code = order["subject"].split()[2].rstrip(":")
        for needed in (f"ready to stop {code}", "not now: <why>", "merge", "very last step", "expires at",
                       f"carry on {code}", "handover-latest", "bd dolt push"):
            self.assertIn(needed, order["body"])
        self.assertLess(order["body"].index("handover-latest"), order["body"].index("bd dolt push"))  # review m3
        steps = [l.split(":")[0] for l in r.stdout.splitlines() if l.startswith("restart ")]
        self.assertEqual(steps, ["restart 1/4 asked", "restart 2/4 ready", "restart 3/4 stop", "restart 4/4 start"])
        self.assertEqual(self.closes(), [f"orca terminal close --terminal {old} --json"])
        self.assertEqual((len(self.started()), self.cancels()), (2, []))
        self.assertTrue(all(" --full" in c for c in self.sends()), self.sends())  # lc-km6p
        self.assertFalse(self.e.settings(self.repo).get("paused"))

    def test_a_handover_change_alone_never_closes_it(self):
        # review B1/M1: beads is never read for readiness; a failing bd changes nothing either
        self.setup_project()
        (self.e.bin / "bd").write_text("#!/bin/sh\nexit 1\n")
        self.e.set_state(handover_on_send={"handover-latest": "new"})
        r = self.restart("--wait", "1")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("no reply", r.stderr)
        self.assertEqual((len(self.started()), self.closes()), (1, []))

    def test_no_reply_in_time_closes_nothing_and_calls_the_order_off(self):
        self.setup_project()
        before = self.e.settings(self.repo)["terminals"]
        r = self.restart("--wait", "1")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("nothing was stopped or started", r.stderr)
        self.assertIn("carry on", r.stderr)
        (order, cancel) = self.sent()
        self.assertEqual((cancel["to"], cancel["subject"]), (order["to"], order["subject"].split(":")[0] + ": carry on"))
        self.assertEqual((len(self.started()), self.closes()), (1, []))
        self.assertEqual(self.e.settings(self.repo)["terminals"], before)

    def test_not_now_is_shown_and_nothing_is_stopped(self):
        self.setup_project()
        self.e.set_state(replies={"lane-control restart": "not now: merging PR 7"})
        r = self.restart("--wait", "5")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("not now: merging PR 7", r.stderr)
        self.assertEqual((len(self.started()), self.closes(), self.cancels()), (1, [], []))

    def test_any_other_answer_or_another_code_calls_it_off(self):
        for answer in ("ok", "ready to stop 000000000000"):
            with self.subTest(answer=answer):
                self.setUp()
                self.setup_project()
                self.e.set_state(replies={"lane-control restart": answer})
                r = self.restart("--wait", "1")
                self.assertEqual(r.returncode, 1, r.stdout)
                self.assertEqual((len(self.started()), self.closes(), len(self.cancels())), (1, [], 1))

    def test_a_reply_from_anyone_else_is_no_answer(self):
        self.setup_project()
        self.e.set_state(replies=self.READY, reply_from="term_lane")
        r = self.restart("--wait", "1")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertEqual((len(self.started()), self.closes(), len(self.cancels())), (1, [], 1))

    def test_a_lane_started_while_it_got_ready_calls_it_off(self):
        self.setup_project()
        run = self.e.settings(self.repo)["runs"]["coordinator"]
        self.e.set_state(replies=self.READY, workers_on_reply=[
            {"dispatchId": "ctx_9", "runId": run, "liveness": "live", "outcome": "in_progress"}])
        r = self.restart("--wait", "5")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("ctx_9", r.stderr)
        self.assertEqual((len(self.started()), self.closes(), len(self.cancels())), (1, [], 1))

    def test_a_running_lane_here_or_on_a_box_refuses_before_anything_is_sent(self):
        self.setup_project()
        rid = self.state()["repos"][0]["id"]
        lane = self.e.home / "orca" / "workspaces" / "app-1"
        lane.mkdir(parents=True)
        self.e.set_state(worktrees=[{"repo": rid, "name": "app-1", "path": str(lane), "parent": None}],
                         terminals=[*self.terminals(), {"handle": "term_lane", "title": "lane",
                                                        "worktreePath": str(lane), "agentIdentity": "claude"}])
        r = self.restart("--wait", "1")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("app-1", r.stderr)
        self.e.set_state(worktrees=[], terminals=[t for t in self.terminals() if t["handle"] != "term_lane"],
                         workers=[{"dispatchId": "ctx_box", "runId": self.e.settings(self.repo)["runs"]["coordinator"],
                                   "liveness": "live", "outcome": "in_progress", "host": "trial-vps"}])
        r = self.restart("--wait", "1")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("ctx_box (trial-vps, live)", r.stderr)  # review m5
        self.e.set_state(workers=[], worker_list_fails=True)
        r = self.restart("--wait", "1")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("worker list", r.stderr)
        self.assertEqual((self.sent(), len(self.started())), ([], 1))

    def test_an_old_process_still_exiting_starts_no_second_one(self):
        # review m6
        self.setup_project()
        self.e.set_state(replies=self.READY, close_keeps_processes=True)
        r = self.restart("--wait", "5", env_extra={"LANE_RESTART_EXIT_WAIT": "1"})
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("old process is still there", r.stderr)
        self.assertEqual((len(self.started()), len(self.closes())), (1, 1))

    def test_outside_an_orca_terminal_nothing_is_sent(self):
        self.setup_project()
        r = self.restart(env_extra={"ORCA_TERMINAL_HANDLE": None})
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("Orca terminal", r.stderr)
        self.assertEqual(self.sent(), [])

    @unittest.skipIf(os.geteuid() == 0, "root reads every file")
    def test_cannot_tell_is_not_restarted(self):
        self.restore()
        r = self.restart()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("--force", r.stderr)
        self.assertEqual((self.sent(), len(self.started())), ([], 1))

    def test_a_dead_coordinator_is_only_started(self):
        self.setup_project()
        self.restart_server()
        r = self.restart()
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("restart: not running", r.stdout)
        self.assertEqual((self.sent(), len(self.started())), ([], 2))


class StartLock(Spawn):
    def test_a_start_whose_agent_is_not_up_yet_is_not_started_again(self):
        # review round 2, m2: the first start's launcher has not reached its Run, and its agent is not in /proc yet
        self.e.set_state(run_create_fails=True, agent_exits=True)
        self.setup_project()
        r = self.e.pause("start", str(self.repo))
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("its launcher has not reached its Run yet", r.stdout)
        self.assertEqual(len(self.started()), 1)
        r = self.e.pause("start", str(self.repo), env_extra={"LANE_START_GRACE": "0"})  # long after: dead, started
        self.assertIn("recorded but dead", r.stdout)
        self.assertEqual(len(self.started()), 2)


class ProjectStopHandover(Spawn):
    def test_a_handover_never_written_is_none_yet_and_stop_asks_for_it(self):
        # review round 2, M1: bd exits 1 for a missing key (`found: false`), which is no read failure
        self.setup_project()
        self.assertFalse((self.e.home / "handover-latest").exists())
        self.e.set_state(handover_on_send={"handover-latest": "new"})
        r = self.e.pause("stop", str(self.repo), "--wait", "5")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(len(self.sent()), 1)
        self.assertNotIn("app coordinator", [t["title"] for t in self.terminals()])


    def test_a_failed_bd_read_is_never_a_new_handover(self):
        # review B1, for project stop (the same helper): nothing is asked or closed when bd cannot be read
        self.setup_project()
        (self.e.bin / "bd").write_text("#!/bin/sh\nexit 1\n")
        self.e.set_state(handover_on_send={"handover-latest": "new"})
        r = self.e.pause("stop", str(self.repo), "--wait", "2")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("`bd recall` failed", r.stderr)
        self.assertEqual((self.sent(), self.closes()), ([], []))


class OnHost(Spawn):
    def setUp(self):
        super().setUp()
        ssh = self.e.bin / "ssh"
        ssh.write_text("#!/usr/bin/env python3\nimport json, os, sys\n"
                       "open(os.environ['HOME'] + '/ssh.log', 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n")
        ssh.chmod(0o755)

    def ssh_calls(self):
        f = self.e.home / "ssh.log"
        return [json.loads(l) for l in f.read_text().splitlines()] if f.exists() else []

    def test_on_runs_the_boxs_own_lane_control_there(self):
        r = self.spawn("coordinator", "start", "~/code/app", "--on", "trial-vps", "--force", "--yes")
        self.assertEqual(r.returncode, 0, r.stderr)
        (call,) = self.ssh_calls()
        self.assertEqual(call[-3:-1], ["--", "trial-vps"])
        cmd = call[-1]
        self.assertIn("current/core/scripts/lane-control", cmd)
        self.assertIn("coordinator start ~/code/app --force --yes", cmd)  # the box checks for a person itself
        self.assertNotIn("--on", cmd)
        self.assertEqual(self.e.calls(), [])  # nothing of this machine's Orca

    def test_a_host_that_is_no_ssh_host_is_refused(self):
        r = self.spawn("coordinator", "status", "app", "--on", "-oProxyCommand=x")
        self.assertEqual(r.returncode, 2)
        self.assertEqual(self.ssh_calls(), [])

    def test_an_empty_host_is_refused_and_nothing_runs_here(self):
        # review round 2, m1: `--on "$BOX"` with BOX unset
        self.setup_project()
        self.restart_server()
        for verb in ("start", "status", "restart"):
            for on in (["--on", ""], ["--on="]):
                r = self.spawn("coordinator", verb, str(self.repo), *on)
                self.assertEqual(r.returncode, 2, (verb, on, r.stdout))
        self.assertEqual((self.ssh_calls(), len(self.started())), ([], 1))


class LaneNew(Spawn):
    def new(self, *args, env_extra=None):
        return self.spawn_person("lane", "new", *args, env_extra=env_extra)

    def test_it_sends_one_request_to_the_coordinators_run(self):
        self.setup_project()
        run = self.e.settings(self.repo)["runs"]["coordinator"]
        code, out, err, _ = self.new("app", "app-7", "--tier", "deep", "--note", "keep the old API")
        self.assertEqual(code, 0, err + out)
        (msg,) = self.sent()
        self.assertEqual((msg["to"], msg["from"]), (f"run:{run}", "term_owner"))
        self.assertEqual(msg["subject"], "lane-control lane new: app-7")
        for needed in ("A request from `lane-control lane new`", "issue app-7", "deep tier", "keep the old API",
                       "not the owner's approval", "names prove nothing", "normal gate",
                       "Confirm it with the owner in your terminal first", "term_owner"):
            self.assertIn(needed, msg["body"])
        self.assertNotIn("The owner asks", msg["body"])
        handle = self.e.settings(self.repo)["terminals"]["coordinator"]
        self.assertIn(f"terminal {handle}", out)  # where it asks
        self.assertIn("lane-control lane list app", out)  # and where the lane shows
        self.assertIn(f"(run:{run}, msg_1)", out)
        (call,) = [c for c in self.e.calls() if c.startswith("orca orchestration send")]
        self.assertIn(" --full", call)
        self.assertEqual(len(self.started()), 1)  # nothing is started by the front door itself

    def test_it_names_the_message_id_of_a_compact_answer(self):
        # lc-km6p
        self.setup_project()
        self.e.set_state(send_view="compact")
        code, out, err, _ = self.new("app", "app-7")
        self.assertEqual(code, 0, err + out)
        self.assertIn(", msg_1)", out)

    def test_without_tier_or_note_it_asks_for_the_lane_alone(self):
        self.setup_project()
        self.assertEqual(self.new(str(self.repo), "app-8")[0], 0)
        body = self.sent()[0]["body"]
        self.assertNotIn("tier", body.split("It is not")[0])
        self.assertNotIn("note", body)

    def test_an_agent_is_refused(self):
        # review B2: a worker's environment (ORCA_TERMINAL_HANDLE and CLAUDECODE, no LANE_ROLE), any agent marker,
        # or no terminal at all
        self.setup_project()
        for extra in ({"CLAUDECODE": "1"}, {"LANE_ROLE": "coordinator"}, {}):
            r = self.spawn("lane", "new", "app", "app-7", env_extra=extra)
            self.assertEqual(r.returncode, 1, extra)
            self.assertIn("is for a person at a terminal", r.stderr)
            self.assertIn("Nothing was sent or started: run it yourself in a new Orca terminal tab with no agent in "
                          "it", r.stderr)  # review M3: the way past it
        self.assertEqual(self.sent(), [])

    def test_nothing_is_sent_to_a_coordinator_that_is_not_running(self):
        self.setup_project()
        self.restart_server()
        code, _, err, _ = self.new("app", "app-7")
        self.assertEqual(code, 1)
        self.assertIn("coordinator start", err)
        self.assertEqual(self.sent(), [])

    def test_a_stale_record_is_never_the_address(self):
        # review M3: the recorded coordinator died; the live one was started by hand in another terminal
        self.setup_project()
        self.restart_server()
        dead_run = self.e.settings(self.repo)["runs"]["coordinator"]
        self.e.set_state(terminals=[{"handle": "term_hand", "title": "\u2733 app coordinator",
                                     "worktreePath": str(self.repo), "agentIdentity": "claude"}])
        self.process(4001, ["claude", "--name", "app coordinator"], {"LANE_ROLE": "coordinator",
                                                                    "ORCA_TERMINAL_HANDLE": "term_hand"})
        code, _, err, _ = self.new("app", "app-7")
        self.assertEqual(code, 1, err)
        self.assertIn("0 Runs whose coordinator is that terminal", err)
        self.assertEqual(self.sent(), [])
        st = self.state()
        st["runs"].append({"runId": "run_hand", "objective": "app coordinator", "coordinator_handle": "term_hand"})
        self.e.state.write_text(json.dumps(st))
        code, out, err, _ = self.new("app", "app-7")
        self.assertEqual(code, 0, err + out)
        self.assertEqual([m["to"] for m in self.sent()], ["run:run_hand"])
        self.assertIn(f"recorded Run {dead_run} is not the live coordinator's", out)
        self.assertIn("terminal term_hand", out)

    def test_a_terminal_not_titled_exactly_is_no_address(self):
        self.setup_project()
        self.e.set_state(terminals=[{**t, "title": "app coordinator (old)"} for t in self.terminals()])
        code, _, err, _ = self.new("app", "app-7")
        self.assertEqual(code, 1)
        self.assertIn("not 'app coordinator'", err)
        self.assertEqual(self.sent(), [])

    def test_a_run_named_after_a_batch_is_the_address_when_its_coordinator_is_the_terminal(self):
        # review round 2, M3: the coordinators here name their Runs after a batch ("2026-11-16 batch: ...")
        self.setup_project()
        st = self.state()
        st["runs"] = [{**r, "objective": "2026-11-16 batch: state-machine audit (app-3), archive"} for r in st["runs"]]
        self.e.state.write_text(json.dumps(st))
        code, out, err, _ = self.new("app", "app-7")
        self.assertEqual(code, 0, err + out)
        self.assertEqual([m["to"] for m in self.sent()], [f"run:{st['runs'][0]['runId']}"])
        st["runs"].append({**st["runs"][0], "runId": "run_second"})  # two Runs of that terminal: never a guess
        self.e.state.write_text(json.dumps(st))
        code, _, err, _ = self.new("app", "app-7")
        self.assertEqual(code, 1)
        self.assertIn("2 Runs whose coordinator is that terminal", err)

    def test_outside_an_orca_terminal_nothing_is_sent(self):
        self.setup_project()
        code, _, err, _ = self.new("app", "app-7", env_extra={"ORCA_TERMINAL_HANDLE": None})
        self.assertEqual(code, 1)
        self.assertIn("Orca terminal", err)
        self.assertEqual(self.sent(), [])

    def test_a_notes_hidden_characters_reach_the_coordinator_as_text(self):  # lc-44da: it goes into a brief
        self.setup_project()
        code, out, err, _ = self.new("app", "app-7", "--note", "keep \u2068the\u2069 old\u2028API\x1b")
        self.assertEqual(code, 0, err)
        (msg,) = self.sent()
        self.assertIn("keep U+2068theU+2069 oldU+2028APIU+001B", msg["body"])
        (line,) = [l for l in out.splitlines() if l.startswith("lane new: --note")]
        self.assertIn("U+2068", line)

    def test_a_bad_issue_tier_or_note_is_a_usage_error(self):
        self.setup_project()
        for args in (["app", "-x"], ["app", "a b"], ["app", "app-7", "--tier", "huge"],
                     ["app", "app-7", "--note", "two\nlines"]):
            self.assertEqual(self.spawn("lane", "new", *args).returncode, 2, args)
        self.assertEqual(self.sent(), [])


# every kind a brief may not hold (lc-44da): bidi and other format (Cf), controls (Cc), line and paragraph separators
HIDDEN = "\u2068\u2069\u202e\u200b\ufeff\U000e0041\x00\x1b\r\x7f\x85\u2028\u2029"


class LaneBrief(unittest.TestCase):
    """lc-44da: `lane-control lane brief <file>` writes a brief's invisible characters as U+XXXX text before
    worker-start reads it. It needs no Orca, no project and no person."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.env = {"PATH": os.environ["PATH"], **testhome.env_for(self.tmp / "home")}
        self.file = self.tmp / "brief.md"

    def brief(self, *args, cli=False):
        cmd = [str(CLI), "lane", "brief"] if cli else [str(SPAWN), "lane", "brief"]
        return subprocess.run([sys.executable, *cmd, *args], env=self.env, capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=60)

    def test_each_hidden_character_is_written_as_text_and_said_in_one_line(self):
        self.file.write_bytes(f"one\n\ttwo \u2068rtl\u2069\nthree {HIDDEN}\n".encode())
        r = self.brief(str(self.file), cli=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        want = "".join(f"U+{ord(c):04X}" for c in HIDDEN)
        self.assertEqual(self.file.read_bytes(), f"one\n\ttwo U+2068rtlU+2069\nthree {want}\n".encode())
        (line,) = r.stdout.splitlines()
        for needle in (str(self.file), f"{len(HIDDEN) + 2} ", "U+2068 (line 2, 2 times)", "U+202E (line 3)",
                       "more kinds"):
            self.assertIn(needle, line)
        self.assertEqual(r.stderr, "")

    def test_visible_text_newlines_and_tabs_stay_and_nothing_is_written(self):
        text = "caf\u00e9 \u2192 \u05e9\u05dc\u05d5\u05dd\n\tindented\u00a0space\n".encode()
        self.file.write_bytes(text)
        os.utime(self.file, (1, 1))
        r = self.brief(str(self.file))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((self.file.read_bytes(), self.file.stat().st_mtime), (text, 1))
        self.assertEqual(len(r.stdout.splitlines()), 1)
        self.assertIn("no invisible characters", r.stdout)

    def test_a_second_run_changes_nothing(self):
        self.file.write_bytes("a\u2068b\n".encode())
        self.brief(str(self.file))
        self.assertIn("no invisible characters", self.brief(str(self.file)).stdout)
        self.assertEqual(self.file.read_bytes(), b"aU+2068b\n")

    def test_a_crlf_line_end_stays_and_any_other_carriage_return_is_written_as_text(self):
        self.file.write_bytes(b"one\r\ntwo\rthree\r\r\nfour\r")
        r = self.brief(str(self.file))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.file.read_bytes(), b"one\r\ntwoU+000DthreeU+000D\r\nfourU+000D")
        self.assertIn("3 invisible characters", r.stdout)
        r = self.brief(str(self.tmp / "no\r\nsuch.md"))  # a file's name is shown on one line, its \r as text too
        self.assertIn("noU+000DU+000Asuch.md", r.stderr)

    def test_a_link_is_refused_and_its_target_left_untouched(self):
        target = self.tmp / "target.txt"
        for text in ("target a⁨b\n", "clean\n"):
            target.write_bytes(text.encode())
            self.file.unlink(missing_ok=True)
            self.file.symlink_to(target)
            r = self.brief(str(self.file))
            self.assertEqual((r.returncode, r.stdout), (1, ""), r.stderr)
            for needle in (str(self.file), "symbolic link", "do not start a worker"):
                self.assertIn(needle, r.stderr)
            self.assertTrue(self.file.is_symlink())
            self.assertEqual(target.read_bytes(), text.encode())

    def test_anything_but_a_regular_file_is_refused(self):
        os.mkfifo(self.tmp / "pipe")  # with no writer: opening it must not wait for one
        (self.tmp / "dir").mkdir()
        for name in ("pipe", "dir"):
            r = self.brief(str(self.tmp / name))
            self.assertEqual(r.returncode, 1, r.stderr)
            self.assertIn("not a regular file", r.stderr)
            self.assertNotIn("Traceback", r.stderr)

    def test_the_rewrite_replaces_the_file_whole_and_keeps_its_mode(self):
        old = "a⁨b\n".encode()
        self.file.write_bytes(old)
        self.file.chmod(0o600)
        other = self.tmp / "other-name.md"
        os.link(self.file, other)  # a second name of the old file: a write in place would change it too
        r = self.brief(str(self.file))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((self.file.read_bytes(), self.file.stat().st_mode & 0o777), (b"aU+2068b\n", 0o600))
        self.assertEqual(other.read_bytes(), old)
        self.assertEqual(sorted(p.name for p in self.tmp.iterdir() if p.name != "home"),
                         ["brief.md", "other-name.md"])

    def test_a_file_that_cannot_be_checked_is_refused(self):
        r = self.brief(str(self.tmp / "none.md"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("none.md", r.stderr)
        self.file.write_bytes(b"caf\xe9\n")
        r = self.brief(str(self.file))
        self.assertEqual(r.returncode, 1)
        self.assertIn("not UTF-8", r.stderr)
        self.assertEqual(self.file.read_bytes(), b"caf\xe9\n")
        for r in (r, self.brief()):
            self.assertNotIn("Traceback", r.stderr)
        self.assertEqual(self.brief().returncode, 2)


# gh stand-in for lane list: prs.json is {head branch or "number only": view}; `pr list --head` finds a view by its
# branch, `pr view` by its number, and commits.json answers `gh api .../commits/<sha>/pulls`.
LANE_GH = """#!/usr/bin/env python3
import json, os, sys
a = sys.argv[1:]
home = os.environ['HOME'] + '/'
def read(name):
    return json.load(open(home + name)) if os.path.exists(home + name) else {}
if os.environ.get('GH_BROKEN') or (os.environ.get('GH_NO_API') and a[0] == 'api'):
    sys.exit(print('error connecting to api.github.com', file=sys.stderr) or 1)
prs = read('prs.json')
if a[0] == 'api':
    print(json.dumps(read('commits.json').get(a[1].split('/commits/')[1].split('/')[0], [])))
elif a[:2] == ['pr', 'list']:
    ref = a[a.index('--head') + 1]
    print(json.dumps([{'number': p['number'], 'state': p['state'], 'headRefOid': 'a' * 40, 'url': 'u'}
                      for k, p in prs.items() if k == ref]))
elif a[:2] == ['pr', 'view']:
    found = [p for p in prs.values() if str(p['number']) == a[2]]
    if not found:
        sys.exit(print('no pull requests found', file=sys.stderr) or 1)
    print(json.dumps(found[0]))
else:
    sys.exit(print('gh stub: not modelled: ' + ' '.join(a), file=sys.stderr) or 1)
"""


class LaneList(Spawn):
    def setUp(self):
        super().setUp()
        gh = self.e.bin / "gh"
        gh.unlink()
        gh.write_text(LANE_GH)
        gh.chmod(0o755)

    def full(self, dispatch, task, rid, path, terminal, state, liveness, origin=None, run="run_c"):
        """A worker as `worker-list --full` gives it."""
        return {"dispatchId": dispatch, "taskId": task, "runId": run, "workerState": state,
                "agentTerminalHandle": terminal, "terminalState": "active",
                "resource": {"worktreeId": f"{rid}::{path}", "originDispatchId": origin or dispatch,
                             "terminalHandle": terminal},
                "projection": {"liveness": {"verdict": liveness}, "outcome": "in_progress",
                               "provider": {"id": "claude", "model": "opus"}, "workspace": {"id": f"{rid}::{path}"}}}

    def git_lane(self, path, branch) -> str:
        """A repo of its own at `path` on `branch` with no upstream and one commit: its HEAD."""
        env = {**self.e.env, **testhome.env_for(self.e.home)}  # the harness's git, config and PATH
        for args in (["init", "-q", "-b", branch], ["commit", "-q", "--allow-empty", "-m", path.name]):
            subprocess.run(["git", *args], cwd=path, env=env, check=True, capture_output=True)
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=path, env=env, check=True, capture_output=True,
                              text=True).stdout.strip()

    def recreate(self, name):
        """The lane's local branch gets Orca's -2, as when Orca recreated the lane: no PR has that name."""
        st = self.state()
        wt = next(w for w in st["worktrees"] if w["name"] == name)
        wt["branch"] = f"refs/heads/o/{name}-2"
        self.e.state.write_text(json.dumps(st))
        subprocess.run(["git", "branch", "-m", f"o/{name}-2"], cwd=wt["path"], env=self.e.env, check=True,
                       capture_output=True)

    def by_commit(self, sha, head_sha, number=42, title="APP-11 docs (app-11)", ref="o/app-11-docs",
                  fork=False):
        """GitHub lists PR `number`, whose head commit is `head_sha`, for commit `sha`; `pr view` can read it."""
        (self.e.home / "commits.json").write_text(json.dumps({sha: [
            {"number": number, "state": "open", "merged_at": None, "html_url": "u",
             "head": {"sha": head_sha, "ref": ref, "repo": {"full_name": "someone/app" if fork else "o/app"}},
             "base": {"ref": "main", "repo": {"full_name": "o/app", "default_branch": "main"}}}]}))
        prs = json.loads((self.e.home / "prs.json").read_text())
        prs[str(number)] = {"number": number, "title": title, "state": "OPEN",
                            "statusCheckRollup": [{"status": "COMPLETED", "conclusion": "SUCCESS"}]}
        (self.e.home / "prs.json").write_text(json.dumps(prs))

    def row(self, out, name):
        return next(l for l in out.splitlines() if l.startswith(name))

    def lanes(self):
        self.heads = {}
        self.setup_project()
        rid = self.state()["repos"][0]["id"]
        now = int(time.time() * 1000)
        ws = self.e.home / "orca" / "workspaces"
        rows, terms, paths = [], [], {}
        for i, (name, linked) in enumerate((("app-7-login", None), ("app-9-cache", 41), ("app-11-docs", None))):
            paths[name] = path = ws / name
            path.mkdir(parents=True)
            self.heads[name] = self.git_lane(path, f"o/{name}")
            rows.append({"repo": rid, "name": name, "path": str(path), "parent": None,
                         "branch": f"refs/heads/o/{name}", "lastActivityAt": now - 3 * 3600_000,
                         **({"linkedPR": linked} if linked else {})})
            terms.append({"handle": f"term_w{i}", "title": name, "worktreePath": str(path),
                          "lastOutputAt": now - (12 + 60 * i) * 60_000})
        terms.append({"handle": "term_rev", "title": "review", "worktreePath": str(paths["app-7-login"]),
                      "lastOutputAt": now - 180 * 60_000})
        login, cache, docs = (str(paths[n]) for n in ("app-7-login", "app-9-cache", "app-11-docs"))
        workers = [  # newest first, as Orca lists them
            self.full("ctx_rev", "task_rev", rid, login, "term_rev", "succeeded", "exited"),  # its reviewer, newer
            self.full("ctx_fix", "task_fix", rid, login, "term_w0", "ready", "live", origin="ctx_0"),  # a fix round
            self.full("ctx_1", "task_1", rid, cache, "term_w1", "ready", "live"),
            self.full("ctx_2", "task_2", rid, docs, "term_w2", "ready", "live"),
            {"dispatchId": "ctx_0", "taskId": "task_0", "runId": "run_c", "workerState": "succeeded",  # moved on
             "projection": {"liveness": {"verdict": "unverifiable"}, "workspace": {"id": f"{rid}::{login}"}}},
            {"dispatchId": "ctx_x", "state": "ready", "liveness": "live", "workspace": f"repo-x::{ws / 'shop-1'}"},
        ]
        self.e.set_state(worktrees=rows, workers=workers, terminals=[*self.terminals(), *terms],
                         tasks=[{"id": "task_2", "run_id": "run_c", "spec": "You are lane APP-11 of app. Your task: "
                                 "APP-11 (bd app-11) \"docs\"."}])
        (self.e.home / "prs.json").write_text(json.dumps({
            "o/app-7-login": {"number": 40, "title": "APP-7 login (app-7)", "state": "OPEN",
                              "statusCheckRollup": [{"status": "COMPLETED", "conclusion": "SUCCESS"},
                                                    {"status": "COMPLETED", "conclusion": "FAILURE"}]},
            "41": {"number": 41, "title": "APP-9 cache (app-9)", "state": "OPEN",
                   "statusCheckRollup": [{"status": "COMPLETED", "conclusion": "SUCCESS"},
                                         {"state": "PENDING"}]}}))

    def test_list_gives_lane_issue_pr_ci_idle_time_and_the_lanes_own_worker(self):
        self.lanes()
        r = self.spawn("lane", "list", "app")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        lines = r.stdout.splitlines()
        self.assertEqual(len(lines), 4, r.stdout)  # the header and one row per lane of this project
        login = next(l for l in lines if l.startswith("app-7-login"))
        for needed in ("app-7 ", "PR #40", "failing", "12m", "ready/live +ctx_rev succeeded/exited"):  # its own
            self.assertIn(needed, login)
        cache = next(l for l in lines if l.startswith("app-9-cache"))
        for needed in ("app-9 ", "PR #41", "pending", "1h12m"):
            self.assertIn(needed, cache)
        docs = next(l for l in lines if l.startswith("app-11-docs"))
        for needed in ("app-11 ", "no PR"):  # review m2: the issue from its brief before there is a PR
            self.assertIn(needed, docs)
        self.assertNotIn("shop-1", r.stdout)
        self.assertEqual(r.stderr, "")

    def test_list_reads_every_page_of_the_full_worker_list_wherever_orca_puts_the_cursor(self):
        # lc-dqem: Orca 1.4.286 gives `worker-list --full` its cursor in result.page, not at the top
        self.lanes()
        st = self.state()
        newer = [{"dispatchId": f"ctx_other{i}", "workspace": "repo-x::/nonexistent"} for i in range(100)]
        st["workers"] = newer + st["workers"]  # every lane of this project is on the second page
        for shape in ("page", "top"):
            with self.subTest(cursor=shape):
                self.e.set_state(**{**st, "worker_full_cursor": shape})
                r = self.spawn("lane", "list", "app")
                self.assertEqual(r.returncode, 0, r.stderr)
                for name in ("app-7-login", "app-9-cache", "app-11-docs"):
                    self.assertIn(name, r.stdout)

    def test_a_cut_worker_list_is_said_and_never_reads_as_no_lane(self):
        self.lanes()
        real = load(SPAWN, "spawn_real").all_pages
        for seen, line in ((True, "app-7-login"), (False, "app: no lane among the workers read")):
            def cut(place, *args, _seen=seen):
                rows, scope = real(place, *args)
                return (rows if _seen else []), {**scope, "cut": True}
            with self.subTest(seen=seen):
                code, out, err, _ = self.spawn_person("lane", "list", "app", patches=(("all_pages", cut),))
                self.assertEqual(code, 0, err)
                self.assertIn("note: Orca's worker list is cut at 100 pages: a lane whose workers are all older is not "
                              "listed", out)
                self.assertIn(line, out)
                self.assertNotIn("no lane in Orca's worker list", out)

    def test_status_gives_each_lane_in_full_and_names_its_reviewer_as_such(self):
        self.lanes()
        r = self.spawn("lane", "status", "app")
        self.assertEqual(r.returncode, 0, r.stderr)
        for needed in ("app-7-login: issue app-7 · PR #40 · ci failing · idle 12m",
                       "worker ctx_fix (task task_fix): ready, live", "earlier in its chain: ctx_0",
                       "also on it (another chain: a reviewer, or a worker that replaced the first): ctx_rev",
                       "branch o/app-7-login",
                       "terminal term_w1 (active)"):
            self.assertIn(needed, r.stdout)

    def test_a_worker_that_replaced_the_first_is_shown_and_not_called_not_the_lane(self):
        # review round 2, m5
        self.lanes()
        st = self.state()
        login = next(w["path"] for w in st["worktrees"] if w["name"] == "app-7-login")
        rid = st["repos"][0]["id"]
        st["workers"] = [self.full("ctx_new", "task_new", rid, login, "term_w0", "ready", "live"),
                         {**self.full("ctx_0", "task_0", rid, login, "term_old", "failed", "exited")}]
        self.e.state.write_text(json.dumps(st))
        line = next(l for l in self.spawn("lane", "list", "app").stdout.splitlines() if l.startswith("app-7-login"))
        self.assertIn("failed/exited +ctx_new ready/live", line)
        out = self.spawn("lane", "status", "app").stdout
        self.assertIn("also on it (another chain: a reviewer, or a worker that replaced the first): ctx_new", out)
        self.assertNotIn("not the lane", out)

    def test_gh_that_cannot_answer_is_not_no_pr(self):
        # review m1
        self.lanes()
        r = self.spawn("lane", "list", "app", env_extra={"GH_BROKEN": "1"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("no PR", r.stdout)
        self.assertIn("could not check", r.stdout)
        self.assertEqual(r.stderr.count("error connecting to api.github.com"), 1, r.stderr)

    def test_a_branch_the_name_misses_finds_the_pr_by_its_head_commit(self):
        # lc-38y3: a lane Orca recreated has a local branch no PR is named after
        self.lanes()
        self.recreate("app-11-docs")
        head = self.heads["app-11-docs"]
        self.by_commit(head, head)
        r = self.spawn("lane", "list", "app")
        self.assertEqual(r.returncode, 0, r.stderr)
        docs = self.row(r.stdout, "app-11-docs")
        for needed in ("app-11 ", "PR #42", "passing"):
            self.assertIn(needed, docs)
        self.assertIn("app-11-docs: issue app-11 · PR #42 · ci passing", self.spawn("lane", "status", "app").stdout)

    def test_a_pr_that_holds_head_but_has_another_head_commit_is_not_the_lanes(self):
        self.lanes()
        self.recreate("app-11-docs")
        head = self.heads["app-11-docs"]
        self.by_commit(head, "f" * 40)
        r = self.spawn("lane", "list", "app")
        said = f"no PR found for o/app-11-docs-2 @{head[:7]}"
        self.assertIn(said, self.row(r.stdout, "app-11-docs"), r.stderr)
        self.assertNotIn("#42", r.stdout)
        self.assertNotIn("never pushed", r.stdout)
        self.assertIn(said, self.spawn("lane", "status", "app").stdout)

    def test_another_lanes_or_a_forks_pr_with_this_head_is_not_the_lanes(self):
        self.lanes()
        head = self.heads["app-11-docs"]
        for ref, fork in (("o/app-7-docs-base", False), ("o/app-11-docs", True), ("release-1", False)):
            with self.subTest(ref=ref, fork=fork):
                self.by_commit(head, head, ref=ref, fork=fork)
                r = self.spawn("lane", "list", "app")
                self.assertIn(f"no PR found for o/app-11-docs @{head[:7]}", self.row(r.stdout, "app-11-docs"), r.stderr)
                self.assertNotIn("#42", r.stdout)

    def test_a_head_commit_lookup_that_fails_is_could_not_check(self):
        self.lanes()
        r = self.spawn("lane", "list", "app", env_extra={"GH_NO_API": "1"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("could not check", self.row(r.stdout, "app-11-docs"))
        self.assertNotIn("no PR", r.stdout)
        self.assertIn("PR #40", self.row(r.stdout, "app-7-login"))  # found by name: no head lookup needed
        self.assertEqual(r.stderr.count("error connecting to api.github.com"), 1, r.stderr)

    def test_no_lanes(self):
        self.setup_project()
        r = self.spawn("lane", "list", "app")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "app: no lane in Orca's worker list"))


@unittest.skipIf(os.geteuid() == 0, "root reads every file")
class Machine(Spawn):
    def setUp(self):
        super().setUp()
        self.folder = self.e.home / "machine-coordinator"
        (self.folder / ".lane-control").mkdir(parents=True)
        (self.folder / ".lane-control" / "settings.md").write_text(  # EASE-2: its values; the persona read in place
            "---\nagent: claude\nmodel: opus\n---\n# Machine coordinator: lane-control settings\n")
        self.e.trust(self.folder)

    def machine(self):
        return [x for x in self.e.sessions() if x["role"] == "machine-coordinator"]

    def test_start_then_status_then_start_again_starts_one(self):
        r = self.spawn("coordinator", "start", "machine")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("machine coordinator: created", r.stdout)
        self.assertIn("machine coordinator: mode auto", r.stdout)  # review m7: the mode it used, said
        self.assertIn("--permission-mode auto", " ".join(self.machine()[0]["argv"]))
        status = self.spawn("coordinator", "status", "machine").stdout
        self.assertIn("machine coordinator: running", status)
        self.assertIn("machine coordinator: sandbox sandbox: off (off: machine, the owner's opt-out)", status)  # SRT-5
        r = self.spawn("coordinator", "start", "machine")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("nothing was started", r.stdout)
        self.assertEqual(len(self.machine()), 1)
        code, out, err, _ = self.spawn_person("coordinator", "start", "machine", "--force", "--yes")
        self.assertEqual(code, 1)
        self.assertIn("never starts a second one", err)
        self.assertEqual(len(self.machine()), 1)

    def test_one_started_before_the_sandbox_was_on_is_said_to_run_outside_with_the_restart(self):
        # SRT-5 r1 M2: started under the opt-out, then the owner switches the sandbox on: status never says `on` for
        # it, and a start names the steps that restart it (the machine coordinator has no restart verb)
        self.assertEqual(self.spawn("coordinator", "start", "machine").returncode, 0)
        policy = Path(self.e.env["XDG_CONFIG_HOME"]) / "lane-control" / "sandbox-policy.json"
        policy.write_text(json.dumps({**json.loads(policy.read_text()), "sandbox": "on"}))
        status = self.spawn("coordinator", "status", "machine").stdout
        self.assertIn("machine coordinator: sandbox sandbox: off for the running machine coordinator", status)
        self.assertNotIn("sandbox: on", status)
        r = self.spawn("coordinator", "start", "machine")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("running outside lane-srt", r.stdout)
        self.assertIn("then lane-control coordinator start machine", r.stdout)
        self.assertEqual(len(self.machine()), 1)
        r = self.spawn("coordinator", "restart", "machine")
        self.assertIn("close that terminal, then lane-control coordinator start machine", r.stderr + r.stdout)

    def test_a_folder_with_only_an_older_render_is_refused_with_the_refresh_that_moves_it(self):
        own = self.folder / ".lane-control"
        (own / "settings.md").unlink()
        (own / "machine-coordinator.md").write_text("---\nname: machine-coordinator\nrole: machine-coordinator\n"
                                                    "agent: claude\nmodel: opus\n---\nold\n")
        r = self.spawn("coordinator", "start", "machine")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn(f"run lane-control machine refresh --folder {self.folder} first", r.stderr)
        self.assertEqual(self.machine(), [])

    def test_reread_tells_the_running_machine_coordinator_by_orca_message(self):
        self.assertEqual(self.spawn("coordinator", "start", "machine").returncode, 0)
        r = self.spawn("coordinator", "reread", "machine", env_extra={"CLAUDECODE": "1"})  # an agent may run it
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("reread: sent machine coordinator", r.stdout)
        (m,) = self.sent()
        self.assertEqual(m["subject"], "lane-control updated: reread your persona")
        self.assertIn(str(self.folder / ".lane-control" / "settings.md"), m["body"])
        self.assertTrue(any("orchestration send" in c and "--type handoff" in c for c in self.e.calls()))
        self.assertFalse([c for c in self.e.calls() if c.startswith("orca terminal send")])

    def test_a_machine_reread_orca_refuses_is_one_line_and_exit_1(self):
        # review r1 m1: Orca's refusal there is said like any other, never a traceback
        self.assertEqual(self.spawn("coordinator", "start", "machine").returncode, 0)
        st = json.loads(self.e.state.read_text())
        self.e.state.write_text(json.dumps({**st, "send_fails": True}))
        r = self.spawn("coordinator", "reread", "machine")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertIn("stub: send failed", r.stderr)

    def test_the_permission_mode_is_the_given_one(self):
        r = self.spawn("coordinator", "start", "machine", "--permission-mode", "default")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("--permission-mode default", " ".join(self.machine()[0]["argv"]))
        self.assertEqual(self.spawn("coordinator", "start", "app", "--permission-mode", "default").returncode, 2)

    def doubt(self):
        self.unreadable(4201, ["claude", "--resume", "x"])
        (self.e.proc / "4201" / "cwd").unlink()
        (self.e.proc / "4201" / "cwd").symlink_to(self.folder)
        self.e.set_state(terminals=[{"handle": "term_9", "title": "machine coordinator",
                                     "worktreePath": str(self.folder), "agentIdentity": "claude"}])

    def test_cannot_tell_needs_a_persons_force_and_the_forced_start_is_recorded(self):
        self.doubt()
        r = self.spawn("coordinator", "start", "machine")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("cannot tell", r.stdout)
        r = self.spawn("coordinator", "start", "machine", "--force", "--yes", env_extra={"CLAUDECODE": "1"})
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("is for a person", r.stderr)
        self.assertEqual(self.machine(), [])
        code, out, err, _ = self.spawn_person("coordinator", "start", "machine", "--force", "--yes")
        self.assertEqual(code, 0, err + out)
        self.assertIn("term_9", out)
        self.assertEqual(len(self.machine()), 1)
        (rec,) = json.loads((self.folder / ".lane-control" / "forced-starts.json").read_text())
        self.assertEqual((rec["confirmed"], rec["terminals"], rec["from_terminal"]), ("--yes", ["term_9"], "term_owner"))
        self.assertTrue(rec["outcome"].startswith("created"), rec)

    def test_no_persona_says_to_set_the_machine_up(self):
        (self.folder / ".lane-control" / "settings.md").unlink()
        r = self.spawn("coordinator", "start", "machine")
        self.assertEqual(r.returncode, 1)
        self.assertIn("lane-control machine setup", r.stderr)


if __name__ == "__main__":
    unittest.main()
