"""USAGE-1 (lc-hnlk): `core/scripts/usage-feed`, the example config's usage feed. It reads the highest of the last 60
samples that share the newest reset time (idle sessions log stale, lower values), and a drop of the newest samples far
under that highest, under one reset time, is a free (off-cycle) reset. A scratch HOME only: never the real history."""
import testhome  # noqa: F401,I001  first: temp HOME and XDG_*, and the watch on the real ones
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "core" / "scripts"
FEED = SCRIPTS / "usage-feed"


def sample(weekly, session=0.1, wr=1000, sr=500):
    return {"weekly": weekly, "weekly_reset": wr, "session": session, "session_reset": sr}


class FeedCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.home = self.tmp / "home"
        (self.home / ".claude").mkdir(parents=True)
        self.history = self.home / ".claude" / "usage-history.jsonl"
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("LANE_", "PLAYBOOK"))}
        self.env.update(testhome.env_for(self.home))

    def write(self, samples):
        self.history.write_text("".join((s if isinstance(s, str) else json.dumps(s)) + "\n" for s in samples))

    def feed(self, *argv):
        return subprocess.run([str(FEED), *argv], capture_output=True, text=True, env=self.env,
                              stdin=subprocess.DEVNULL, timeout=60)

    def reads(self, samples, want):
        self.write(samples)
        r = self.feed()
        self.assertEqual((r.returncode, r.stdout), (0, want + "\n"), r.stderr)


class Weekly(FeedCase):
    def test_a_free_reset_under_the_same_reset_time_reads_the_new_value(self):
        # the bug: 99, 100, 100 then 3, 4 under one weekly_reset read 100 for about 2 hours
        self.reads([sample(w) for w in (0.99, 1.0, 1.0, 0.03, 0.04)], "4 10")

    def test_usage_after_the_reset_rises_and_is_read_as_it_climbs(self):
        self.reads([sample(w) for w in (0.99, 1.0, 1.0, 0.03, 0.04, 0.10, 0.30, 0.60)], "60 10")

    def test_one_low_sample_among_high_ones_is_an_idle_session_and_does_not_count(self):
        self.reads([sample(w) for w in (0.99, 1.0, 0.03, 1.0)], "100 10")
        self.reads([sample(w) for w in (0.99, 1.0, 1.0, 0.03)], "100 10")  # newest alone is still one sample

    def test_a_drop_of_less_than_fifty_points_is_not_a_reset(self):
        self.reads([sample(w) for w in (0.90, 0.60, 0.45, 0.45)], "90 10")
        self.reads([sample(w) for w in (0.90, 0.41, 0.41)], "90 10")  # 49 under

    def test_a_drop_of_exactly_fifty_points_counts(self):
        self.reads([sample(w) for w in (0.90, 0.40, 0.40)], "40 10")

    def test_a_second_free_reset_starts_again(self):
        self.reads([sample(w) for w in (1.0, 0.03, 0.04, 0.9, 0.95, 0.02, 0.03)], "3 10")

    def test_stale_samples_before_the_drop_do_not_matter_and_the_old_max_stays_out(self):
        self.reads([sample(w) for w in (0.97, 1.0, 0.99, 1.0, 0.0, 0.01)], "1 10")

    def test_a_new_weekly_reset_still_wins_as_before(self):
        rows = [sample(0.99, wr=1000), sample(1.0, wr=1000), sample(0.07, wr=2000), sample(0.05, wr=2000)]
        self.reads(rows, "7 10")
        # the older reset's samples are left out whatever order they come in
        self.reads([sample(0.5, wr=2000), sample(0.99, wr=1000), sample(0.4, wr=2000)], "50 10")

    def test_only_the_last_sixty_lines_are_read(self):
        self.reads([sample(1.0)] + [sample(0.2)] * 60, "20 10")

    def test_the_figure_is_floored_like_the_old_line(self):
        self.reads([sample(0.299), sample(0.299)], "29 10")


class Session(FeedCase):
    def test_a_session_drop_under_one_session_reset_reads_the_new_value(self):
        self.reads([sample(0.3, s) for s in (0.97, 0.99, 0.98, 0.02, 0.03)], "30 3")

    def test_one_low_session_sample_does_not_count(self):
        self.reads([sample(0.3, s) for s in (0.97, 0.99, 0.02, 0.98)], "30 99")

    def test_a_new_session_reset_still_wins(self):
        self.reads([sample(0.3, 0.99, sr=500), sample(0.3, 0.04, sr=900)], "30 4")

    def test_weekly_and_session_are_read_apart(self):
        # the weekly series dropped, the session one did not
        self.reads([sample(w, s) for w, s in ((0.99, 0.5), (1.0, 0.6), (0.03, 0.55), (0.04, 0.58))], "4 60")


class NoReading(FeedCase):
    """As the old `tail -60 | jq` line: nothing on stdout and a non-zero exit, which budget-state reads as unknown."""

    def gives_nothing(self, *argv):
        r = self.feed(*argv)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(r.stdout, "")

    def test_an_empty_history(self):
        self.write([])
        self.gives_nothing()

    def test_a_missing_history(self):
        self.gives_nothing()
        self.gives_nothing(str(self.tmp / "nope.jsonl"))

    def test_a_malformed_line_among_the_last_sixty(self):
        self.write([sample(0.5), "{not json", sample(0.5)])
        self.gives_nothing()
        self.write(["[1, 2]"])
        self.gives_nothing()

    def test_a_malformed_line_before_the_last_sixty_is_not_read(self):
        self.write(["{not json"] + [sample(0.5)] * 60)
        r = self.feed()
        self.assertEqual((r.returncode, r.stdout), (0, "50 10\n"), r.stderr)

    def test_samples_without_the_fields(self):
        self.write([{"weekly": 0.5}])
        self.gives_nothing()
        self.write([{"weekly_reset": 1, "session_reset": 2}])
        self.gives_nothing()


class FromTheConfig(FeedCase):
    def test_the_example_config_feeds_budget_state_through_the_script(self):
        # config.example.sh's own feed line, run by budget-state; the ceiling file is the scratch one
        conf = (ROOT / "core" / "config.example.sh").read_text()
        ceiling = self.tmp / "ceiling.json"
        ceiling.write_text(json.dumps({"ceiling": 60}))
        cfg = self.tmp / "playbook.conf.sh"
        cfg.write_text(conf + f'\nBUDGET_CEILING[main]="file:{ceiling}"\n')
        self.env["PLAYBOOK_CONFIG"] = str(cfg)
        self.assertIn("usage-feed", conf)
        self.assertNotIn("jq -rs", conf)

        def state():
            return subprocess.run([str(SCRIPTS / "budget-state")], capture_output=True, text=True, env=self.env,
                                  stdin=subprocess.DEVNULL, timeout=60).stdout

        self.write([sample(w) for w in (0.99, 1.0, 1.0)])
        self.assertIn("main weekly=100 ", state())
        self.write([sample(w) for w in (0.99, 1.0, 1.0, 0.03, 0.04)])
        self.assertIn("main weekly=4 window=10 ceiling=60 step=0 none", state())
        self.write([])
        self.assertIn("main unknown", state())


class Shape(unittest.TestCase):
    def test_it_is_an_executable_script_with_a_shebang(self):
        self.assertTrue(os.access(FEED, os.X_OK))
        self.assertEqual(FEED.read_text().splitlines()[0], "#!/usr/bin/env python3")


if __name__ == "__main__":
    unittest.main()
