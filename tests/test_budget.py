"""BUD-1 (lc-3lm0, lc-16m): `lane-control budget ceiling <pct> [--project <name>] [--note <text>]` is the one command that
writes the ceiling file budget-state reads; the step margins come from the machine's config (PRESSURE_MARGIN, STEP_*) and
`budget-state --steps` prints the numbers they give. A scratch HOME and config only: never the real ceiling file."""
import testhome  # noqa: F401,I001  first: temp HOME and XDG_*, and the watch on the real ones
import json
import os
import re
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "core" / "scripts"

CONF = """
declare -A BUDGET_USAGE=( [main]="cat {feed}" [cheap]="" )
declare -A BUDGET_CEILING=( [main]="file:{ceiling}" [cheap]="" )
DEFAULT_CEILING=40
TIERS="standard"
declare -A TIER_ENGINE=( [standard]=claude )
declare -A TIER_BUDGET=( [standard]=main )
{margins}
"""
MARGINS_DEFAULT = "STEP_NO_NEW=7\nSTEP_WIP_STOP=4\nSTEP_STOP_ALL=2\nPRESSURE_MARGIN=15\n"
MARGINS_BIG_PLAN = "STEP_NO_NEW=4\nSTEP_WIP_STOP=2\nSTEP_STOP_ALL=1\nPRESSURE_MARGIN=7\n"  # lc-16m: 7/4/2/1


class BudgetCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.ceiling = self.tmp / "claude-usage-ceiling.json"
        self.feed = self.tmp / "feed"
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("LANE_", "PLAYBOOK"))}
        self.env.update(testhome.env_for(self.home))
        self.config(MARGINS_DEFAULT)
        self.known("app", "lane-control", "alpha", *(f"p{i}" for i in range(8)))
        self.usage(59)
        self.ceiling.write_text(json.dumps({"ceiling": 60, "set": "2026-11-24 (week to 2026-11-30)",
                                            "note": "weekly ceiling, set by the owner", "projects": {
                                                "app": {"ceiling": 70, "why": "mostly cheap"}}}, indent=2) + "\n")

    def config(self, margins, ceiling=None):
        conf = self.tmp / "playbook.conf.sh"
        conf.write_text(CONF.format(feed=self.feed, ceiling=ceiling or self.ceiling, margins=margins))
        self.env["PLAYBOOK_CONFIG"] = str(conf)

    def known(self, *names):
        """The machine's own config (machine.conf in the scratch HOME): the projects --project may name."""
        conf = self.home / ".config" / "lane-control" / "machine.conf"
        conf.parent.mkdir(parents=True, exist_ok=True)
        conf.write_text('COORDINATORS="\n' + "".join(f"{n} {self.tmp}/{n}\n" for n in names) + '"\n')

    def usage(self, weekly, window=10):
        self.feed.write_text(f"{weekly} {window}\n")

    def run_(self, *argv, tool="budget-ceiling"):
        return subprocess.run([str(SCRIPTS / tool), *argv], capture_output=True, text=True, env=self.env,
                              stdin=subprocess.DEVNULL, timeout=60)

    def front(self, *argv):
        return subprocess.run([str(SCRIPTS / "lane-control"), *argv], capture_output=True, text=True, env=self.env,
                              stdin=subprocess.DEVNULL, timeout=60)

    def read(self):
        return json.loads(self.ceiling.read_text())


class CeilingCommand(BudgetCase):
    def test_it_writes_the_file_budget_state_reads_and_prints_budget_state_after(self):
        # the lesson 2026-12-01: a ceiling relayed in messages, never written, so every check still saw 60
        self.assertIn("ceiling=60 step=4", self.run_(tool="budget-state").stdout)
        r = self.run_("80", "--note", "owner, in the terminal")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.read()["ceiling"], 80)
        self.assertIn("main weekly=59 window=10 ceiling=80 step=0 none window_step=0\n", r.stdout)
        self.assertEqual(self.run_(tool="budget-state").stdout, "main weekly=59 window=10 ceiling=80 step=0 none "
                                                                "window_step=0\n")  # what any later check reads

    def test_the_set_note_is_dated_and_carries_the_old_value_and_the_note(self):
        self.run_("65", "--note", "owner asked   in\nterminal")
        s = self.read()["set"]
        self.assertRegex(s, r"^\d{4}-\d{2}-\d{2} set 65 \(was 60\)")
        self.assertIn("owner asked in terminal", s)  # one line: whitespace collapsed
        self.run_("80")
        self.assertRegex(self.read()["set"], r"^\d{4}-\d{2}-\d{2} set 80 \(was 65\)$")

    def test_the_other_fields_stay(self):
        self.run_("65")
        d = self.read()
        self.assertEqual(d["note"], "weekly ceiling, set by the owner")
        self.assertEqual(d["projects"], {"app": {"ceiling": 70, "why": "mostly cheap"}})
        self.assertEqual(list(d)[:2], ["ceiling", "set"])  # the file's own order

    def test_a_project_ceiling_changes_only_that_project_and_prints_its_line(self):
        self.usage(70)
        r = self.run_("90", "--project", "app", "--note", "cheap allowance")
        self.assertEqual(r.returncode, 0, r.stderr)
        d = self.read()
        self.assertEqual(d["ceiling"], 60)
        self.assertEqual(d["set"], "2026-11-24 (week to 2026-11-30)")
        self.assertEqual(d["projects"]["app"]["ceiling"], 90)
        self.assertEqual(d["projects"]["app"]["why"], "mostly cheap")
        self.assertRegex(d["projects"]["app"]["set"], r"^\d{4}-\d{2}-\d{2} set 90 \(was 70\); cheap allowance$")
        self.assertIn("main weekly=70 window=10 ceiling=60 step=4 stop window_step=0\n", r.stdout)
        self.assertIn("main weekly=70 window=10 ceiling=90 step=0 none window_step=0\n", r.stdout)  # --project app

    def test_an_unknown_project_is_refused_and_the_known_ones_named(self):
        # review M1: a typo must not look like success (the printed budget-state vouched for `.projects.typoo`)
        before = self.ceiling.read_text()
        r = self.run_("75", "--project", "typoo")
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertEqual(r.stdout, "")
        self.assertIn("typoo", r.stderr)
        for name in ("app", "lane-control", "alpha"):
            self.assertIn(name, r.stderr)
        self.assertEqual(self.ceiling.read_text(), before)
        (self.home / ".config" / "lane-control" / "machine.conf").unlink()  # no machine config: nothing to check against
        r = self.run_("75", "--project", "app")
        self.assertEqual(r.returncode, 2)
        self.assertIn("machine.conf", r.stderr)
        self.assertEqual(self.ceiling.read_text(), before)
        self.assertEqual(self.run_("75").returncode, 0)  # the budget's own ceiling needs no project list

    def test_a_new_project_gets_its_entry(self):
        self.run_("85", "--project", "lane-control")
        self.assertEqual(self.read()["projects"]["lane-control"]["ceiling"], 85)
        self.assertEqual(self.read()["projects"]["app"]["ceiling"], 70)

    def test_it_validates_the_value_and_changes_nothing_when_it_refuses(self):
        before = self.ceiling.read_text()
        for bad in ("", "abc", "0", "101", "-5", "6.5", "65 80", "1e2", "٦٥"):
            r = self.run_(bad) if bad else self.run_()
            self.assertEqual(r.returncode, 2, (bad, r.stdout, r.stderr))
            self.assertEqual(r.stdout, "", bad)
            self.assertIn("usage: lane-control budget ceiling <pct>", r.stderr, bad)
            self.assertEqual(self.ceiling.read_text(), before, bad)
        self.assertEqual(self.run_("65%").returncode, 0)  # a typed percent sign is the same number
        self.assertEqual(self.read()["ceiling"], 65)

    def test_a_ceiling_at_or_below_the_pressure_margin_is_refused_naming_the_margins(self):
        # review m2: ceiling 3 on 15/7/4/2 made every reading the stop step, and nothing said why
        before = self.ceiling.read_text()
        for pct in ("3", "15"):
            r = self.run_(pct)
            self.assertEqual(r.returncode, 2, (pct, r.stdout))
            self.assertEqual(r.stdout, "", pct)
            self.assertIn("15/7/4/2", r.stderr)
            self.assertIn("PRESSURE_MARGIN", r.stderr)
            self.assertEqual(self.ceiling.read_text(), before, pct)
        r = self.run_("20", "--project", "app")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.run_("16").returncode, 0)  # one above the pressure margin: every step is above zero
        self.config(MARGINS_BIG_PLAN)
        self.assertEqual(self.run_("8").returncode, 0)  # the same value on 7/4/2/1
        self.assertEqual(self.run_("7").returncode, 2)

    def test_a_sandboxed_lane_never_changes_a_ceiling(self):
        before = self.ceiling.read_text()
        r = subprocess.run([str(SCRIPTS / "budget-ceiling"), "65"], capture_output=True, text=True,
                           env={**self.env, "LANE_SANDBOX": "1"}, stdin=subprocess.DEVNULL, timeout=60)
        self.assertEqual(r.returncode, 2)
        self.assertIn("sandboxed", r.stderr)
        self.assertEqual(self.ceiling.read_text(), before)

    def test_concurrent_runs_never_lose_a_write(self):
        # review m3: a read-modify-write without a lock kept only the last writer's view (6 of 8 projects lost)
        procs = [subprocess.Popen([str(SCRIPTS / "budget-ceiling"), f"{50 + i}", "--project", f"p{i}"], env=self.env,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True) for i in range(8)]
        for pr in procs:
            self.assertEqual(pr.wait(timeout=120), 0, pr.stderr.read())
        projects = self.read()["projects"]
        self.assertEqual({f"p{i}": projects[f"p{i}"]["ceiling"] for i in range(8)}, {f"p{i}": 50 + i for i in range(8)})
        self.assertEqual(projects["app"]["ceiling"], 70)  # what was there stays

    def test_a_project_on_a_missing_file_leaves_the_budget_ceiling_the_default_not_null(self):
        # review m4: `.ceiling` null read as 0 by the parked guards ($(( null + 0 )))
        gone = self.tmp / "fresh.json"
        self.config(MARGINS_DEFAULT, ceiling=gone)
        self.assertEqual(self.run_("55", "--project", "alpha").returncode, 0)
        got = subprocess.run(["bash", "-c", '. "$1"; budget_ceiling main', "x", str(SCRIPTS / "lib.sh")],
                             capture_output=True, text=True, env=self.env)
        self.assertEqual(got.stdout.strip(), "40")  # DEFAULT_CEILING
        for text in ('{"ceiling": null}', '{"ceiling": "high"}', '{"ceiling": 61.9}', "{}"):
            gone.write_text(text)
            got = subprocess.run(["bash", "-c", '. "$1"; budget_ceiling main', "x", str(SCRIPTS / "lib.sh")],
                                 capture_output=True, text=True, env=self.env)
            self.assertEqual(got.stdout.strip(), "61" if "61.9" in text else "40", text)

    def test_a_ceiling_path_that_is_not_absolute_is_refused(self):
        # review n3: lib.sh reads the path as given, so a quoted `file:~/x.json` is read where `~` does not expand
        before = self.ceiling.read_text()
        self.config(MARGINS_DEFAULT, ceiling="~/ceiling.json")
        r = self.run_("65")
        self.assertEqual(r.returncode, 2)
        self.assertIn("absolute", r.stderr)
        self.assertFalse((self.home / "ceiling.json").exists())
        self.assertEqual(self.ceiling.read_text(), before)

    def test_a_bad_project_name_or_option_is_refused(self):
        before = self.ceiling.read_text()
        for argv in (("65", "--project"), ("65", "--project", ""), ("65", "--project", "a b"),
                     ("65", "--project", "../x"), ("65", "--note"), ("65", "--bogus")):
            r = self.run_(*argv)
            self.assertEqual(r.returncode, 2, argv)
            self.assertEqual(self.ceiling.read_text(), before, argv)

    def test_a_ceiling_file_that_is_not_json_is_never_overwritten(self):
        self.ceiling.write_text("{not json")
        r = self.run_("65")
        self.assertEqual(r.returncode, 1)
        self.assertIn("not valid JSON", r.stderr)
        self.assertEqual(self.ceiling.read_text(), "{not json")

    def test_a_missing_file_is_created_with_its_folder(self):
        gone = self.tmp / "new" / "ceiling.json"
        self.config(MARGINS_DEFAULT, ceiling=gone)
        r = self.run_("65", "--project", "app")
        self.assertEqual(r.returncode, 0, r.stderr)
        d = json.loads(gone.read_text())
        self.assertEqual(d["projects"]["app"]["ceiling"], 65)
        self.assertNotIn("ceiling", d)  # a project's raise does not invent the budget's own
        self.assertEqual(self.run_("50").returncode, 0)
        self.assertEqual(json.loads(gone.read_text())["ceiling"], 50)

    def test_the_write_is_atomic_keeps_the_mode_and_follows_a_link(self):
        real = self.tmp / "elsewhere.json"
        real.write_text(self.ceiling.read_text())
        self.ceiling.unlink()
        self.ceiling.symlink_to(real)
        real.chmod(0o640)
        self.assertEqual(self.run_("65").returncode, 0)
        self.assertTrue(self.ceiling.is_symlink())
        self.assertEqual(json.loads(real.read_text())["ceiling"], 65)
        self.assertEqual(stat.S_IMODE(real.stat().st_mode), 0o640)
        self.assertEqual(sorted(p.name for p in self.tmp.iterdir() if p.name.startswith(".") or "tmp" in p.name),
                         [".elsewhere.json.lock"])  # no half-written file; the lock file stays for the next run
        self.assertEqual(real.read_text().count("\n"), len(real.read_text().splitlines()))  # ends with a newline
        self.assertTrue(real.read_text().endswith("}\n"))

    def test_two_ceiling_files_need_the_budget_named(self):
        other = self.tmp / "other.json"
        self.config(MARGINS_DEFAULT)
        conf = Path(self.env["PLAYBOOK_CONFIG"])
        conf.write_text(conf.read_text() + f'BUDGET_CEILING[cheap]="file:{other}"\n')
        r = self.run_("65")
        self.assertEqual(r.returncode, 2)
        self.assertIn("--budget", r.stderr)
        self.assertEqual(self.read()["ceiling"], 60)
        self.assertEqual(self.run_("65", "--budget", "cheap").returncode, 0)
        self.assertEqual(json.loads(other.read_text())["ceiling"], 65)
        self.assertEqual(self.read()["ceiling"], 60)
        self.assertEqual(self.run_("65", "--budget", "nope").returncode, 2)

    def test_a_budget_with_no_ceiling_file_is_said_not_guessed(self):
        conf = Path(self.env["PLAYBOOK_CONFIG"])
        conf.write_text(conf.read_text() + 'BUDGET_CEILING[main]=45\nBUDGET_CEILING[cheap]=""\n')
        r = self.run_("65")
        self.assertEqual(r.returncode, 2)
        self.assertIn("BUDGET_CEILING", r.stderr)
        self.assertIn("file:<path>", r.stderr)

    def test_no_config_is_said(self):
        self.env["PLAYBOOK_CONFIG"] = str(self.tmp / "none.sh")
        r = self.run_("65")
        self.assertEqual(r.returncode, 2)
        self.assertIn("no config", r.stderr)

    def test_the_help_names_the_command_the_persona_rule_and_the_file(self):
        r = self.run_("--help")
        self.assertEqual(r.returncode, 0)
        for needle in ("lane-control budget ceiling <pct>", "--project <name>", "--note <text>", "--budget <name>",
                       "BUDGET_CEILING", "owner's own word"):
            self.assertIn(needle, r.stdout)


class FrontDoor(BudgetCase):
    def test_budget_alone_prints_budget_state(self):
        r = self.front("budget")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, self.run_(tool="budget-state").stdout)
        self.assertEqual(self.front("budget", "state").stdout, r.stdout)
        self.assertIn("ceiling=60", r.stdout)
        self.assertIn("ceiling=70", self.front("budget", "--project", "app").stdout)  # a flag first reaches it too

    def test_budget_ceiling_goes_through_the_front_door(self):
        r = self.front("budget", "ceiling", "80", "--project", "app")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.read()["projects"]["app"]["ceiling"], 80)

    def test_the_help_of_each_form_answers(self):
        for argv in (("budget", "ceiling", "--help"), ("budget", "steps", "--help"), ("budget", "state", "--help")):
            r = self.front(*argv)
            self.assertEqual(r.returncode, 0, (argv, r.stderr))
            self.assertIn("usage: lane-control budget", r.stdout, argv)
        for argv in (("budget", "--help"), ("help", "budget")):
            r = self.front(*argv)
            self.assertEqual(r.returncode, 0, (argv, r.stderr))
            for verb in ("state", "steps", "ceiling"):
                self.assertIn(f"lane-control budget {verb}", r.stdout, argv)


class Margins(BudgetCase):
    def test_budget_state_steps_follow_the_machines_margins(self):
        # lc-16m: a large plan runs 7/4/2/1 at ceiling 45: pressure 38, no new work 41, push 43, stop 44
        self.config(MARGINS_BIG_PLAN)
        self.ceiling.write_text('{"ceiling": 45}\n')
        for weekly, want in ((37, "step=0 none"), (38, "step=1 pressure"), (41, "step=2 no-new-work"),
                             (43, "step=3 push-and-handover"), (44, "step=4 stop")):
            self.usage(weekly)
            self.assertIn(want, self.run_(tool="budget-state").stdout, weekly)
        self.config(MARGINS_DEFAULT)  # the same readings on the default margins
        self.usage(38)
        self.assertIn("step=2 no-new-work", self.run_(tool="budget-state").stdout)

    def test_steps_prints_the_thresholds_the_config_gives(self):
        self.config(MARGINS_BIG_PLAN)
        self.ceiling.write_text('{"ceiling": 45, "projects": {"app": {"ceiling": 60}}}\n')
        r = self.run_("--steps", tool="budget-state")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "main ceiling=45 margins=7/4/2/1 pressure=38 no-new-work=41 push-and-handover=43 "
                                   "stop=44\n")
        r = self.run_("--steps", "--project", "app", tool="budget-state")
        self.assertEqual(r.stdout, "main ceiling=60 margins=7/4/2/1 pressure=53 no-new-work=56 push-and-handover=58 "
                                   "stop=59\n")
        self.config(MARGINS_DEFAULT)
        self.assertIn("main ceiling=45 margins=15/7/4/2 pressure=30 no-new-work=38 push-and-handover=41 stop=43\n",
                      self.run_("--steps", tool="budget-state").stdout)

    def test_steps_needs_no_usage_feed(self):
        self.feed.unlink()
        r = self.run_("--steps", tool="budget-state")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("main ceiling=60 margins=15/7/4/2 ", r.stdout)

    def test_a_config_without_margins_gets_the_defaults(self):
        self.config("")
        self.assertIn("margins=15/7/4/2", self.run_("--steps", tool="budget-state").stdout)

    def test_margins_out_of_order_or_not_numbers_fall_back_to_the_defaults_and_say_so(self):
        for margins in ("PRESSURE_MARGIN=2\nSTEP_NO_NEW=7\nSTEP_WIP_STOP=4\nSTEP_STOP_ALL=2\n",
                        "PRESSURE_MARGIN=7\nSTEP_NO_NEW=4\nSTEP_WIP_STOP=2\nSTEP_STOP_ALL=ten\n",
                        "PRESSURE_MARGIN=09\nSTEP_NO_NEW=08\nSTEP_WIP_STOP=4\nSTEP_STOP_ALL=2\n",  # review m1: octal
                        "PRESSURE_MARGIN=4\nSTEP_NO_NEW=4\nSTEP_WIP_STOP=4\nSTEP_STOP_ALL=4\n",  # equal skips steps
                        "PRESSURE_MARGIN=7\nSTEP_NO_NEW=4\nSTEP_WIP_STOP=2\nSTEP_STOP_ALL=-1\n"):
            self.config(margins)
            r = self.run_("--steps", tool="budget-state")
            self.assertEqual(r.returncode, 0)
            self.assertIn("margins=15/7/4/2", r.stdout, margins)
            self.assertIn("PRESSURE_MARGIN", r.stderr)
            self.assertEqual(len(r.stderr.strip().splitlines()), 1, r.stderr)

    def test_bad_margins_fail_closed_budget_state_still_prints_each_budget(self):
        # review m1: `08: value too great for base`, no line at all, exit 0: night-precheck read that as no metered budget
        self.config("PRESSURE_MARGIN=09\nSTEP_NO_NEW=08\nSTEP_WIP_STOP=4\nSTEP_STOP_ALL=2\n")
        self.usage(50)
        r = self.run_(tool="budget-state")
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout, "main weekly=50 window=10 ceiling=60 step=1 pressure window_step=0\n")  # 60-15 <= 50
        self.assertNotIn("value too great", r.stderr)
        self.ceiling.write_text('{"ceiling": 60}\n')
        self.usage("08")  # a reading with a leading zero is a number too
        self.assertIn("weekly=08", self.run_(tool="budget-state").stdout)

    def test_the_ceiling_command_prints_the_new_thresholds_with_the_state(self):
        self.config(MARGINS_BIG_PLAN)
        r = self.run_("45")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("margins=7/4/2/1 pressure=38 no-new-work=41 push-and-handover=43 stop=44", r.stdout)
        self.assertIn("ceiling=45 step=", r.stdout)

    def test_the_example_config_and_template_name_the_margins_not_fixed_steps(self):
        ex = (ROOT / "core" / "config.example.sh").read_text()
        for name in ("PRESSURE_MARGIN", "STEP_NO_NEW", "STEP_WIP_STOP", "STEP_STOP_ALL"):
            self.assertIn(name, ex)
        t = json.loads((ROOT / "core" / "templates" / "budget-ceiling.json").read_text())
        self.assertNotRegex(t["note"], r"ceiling-\d+")
        self.assertIn("configured margins", t["note"])
        self.assertRegex(t["set"], r"lane-control budget ceiling")


if __name__ == "__main__":
    unittest.main()
