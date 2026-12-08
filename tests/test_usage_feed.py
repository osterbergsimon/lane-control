"""USAGE-1 (lc-hnlk): `core/scripts/usage-feed`, the example config's usage feed. It reads the highest of the last 60
samples that share the newest reset time (idle sessions log stale, lower values), and a persisted drop (every sample of
the last 10 minutes, 3 at least, low) under one reset time is a free (off-cycle) reset. A scratch HOME only: never the real history."""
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


T0 = 1_700_000_000   # the status line logs a ts per sample (seconds)


def sample(weekly, session=0.1, wr=1000, sr=500, ts=T0):
    return {"ts": ts, "weekly": weekly, "weekly_reset": wr, "session": session, "session_reset": sr}


def run(values, step=300, session=0.1, **kw):
    """Weekly samples `step` seconds apart: a drop of three lows is 600 s old at the third."""
    return [sample(w, session, ts=T0 + k * step, **kw) for k, w in enumerate(values)]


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
    def test_a_free_reset_that_has_persisted_reads_the_new_value(self):
        # the bug: 99, 100, 100 then 3, 4, 4 ten minutes apart under one weekly_reset read 100 for about 2 hours
        self.reads(run((0.99, 1.0, 1.0, 0.03, 0.04, 0.04)), "4 10")

    def test_a_drop_younger_than_ten_minutes_reads_high(self):
        self.reads(run((0.99, 1.0, 1.0, 0.03, 0.04, 0.04), step=100), "100 10")
        self.reads(run((0.99, 1.0, 1.0, 0.03, 0.04), step=300), "100 10")  # two lows only
        self.reads(run((1.0, 0.03, 0.04, 0.05, 0.05), step=199), "100 10")  # 597 s old
        self.reads(run((1.0, 0.03, 0.04, 0.05, 0.05), step=200), "5 10")  # exactly 600 s old

    def test_a_persisted_drop_over_ten_minutes_reads_low_with_samples_seconds_apart(self):
        self.reads(run([1.0] * 5 + [0.03] * 3 + [0.04] * 300 + [0.05], step=3)[-60:], "5 10")

    def test_at_least_three_samples_in_the_last_ten_minutes(self):
        rows = [sample(1.0, ts=T0), sample(0.03, ts=T0 + 1), sample(0.04, ts=T0 + 700), sample(0.04, ts=T0 + 1300)]
        self.reads(rows, "100 10")  # the first low one is old enough, but only two samples are in the last 10 minutes
        self.reads(rows + [sample(0.05, ts=T0 + 1301)], "100 10")  # still two in 701..1301 plus this: 1300, 1301
        self.reads(rows[:3] + [sample(0.04, ts=T0 + 1000), sample(0.04, ts=T0 + 1300)], "4 10")

    def test_usage_after_the_reset_rises_and_is_read_as_it_climbs(self):
        self.reads(run((0.99, 1.0, 1.0, 0.03, 0.04, 0.04, 0.10, 0.30, 0.45, 0.45)), "45 10")

    def test_two_stale_low_samples_among_live_high_ones_read_high(self):
        # an idle session logs the same stale value on every tick: 0.97, 0.97, 0.40, 0.40 interleaved with live highs
        for step in (1, 3, 60, 300, 700):
            self.reads(run((0.97, 0.97, 0.40, 0.40, 0.97, 0.97, 0.40, 0.40, 0.97), step=step), "97 10")
        self.reads(run((0.97, 0.97, 0.40, 0.40, 0.97), step=500), "97 10")
        self.reads(run((0.8, 0.8, 0.2, 0.2, 0.8), step=500), "80 10")

    def test_stale_lows_with_highs_only_outside_the_ten_minutes_still_need_the_whole_drop_low(self):
        # a high one after the first low one, however long ago, keeps the reading high
        rows = run((0.97, 0.97), step=1) + [sample(0.40, ts=T0 + 100), sample(0.97, ts=T0 + 200),
                                           sample(0.40, ts=T0 + 3000), sample(0.40, ts=T0 + 3200),
                                           sample(0.40, ts=T0 + 3400), sample(0.40, ts=T0 + 3700)]
        self.reads(rows, "40 10")  # the high one is before the first low of the persisted drop (T0 + 3000)

    def test_one_low_sample_among_high_ones_is_an_idle_session_and_does_not_count(self):
        self.reads(run((0.99, 1.0, 0.03, 1.0)), "100 10")
        self.reads(run((0.99, 1.0, 1.0, 0.03)), "100 10")  # newest alone is still one sample

    def test_a_drop_of_less_than_half_is_not_a_reset(self):
        self.reads(run((0.90, 0.60, 0.46, 0.46, 0.46)), "90 10")
        self.reads(run((0.90, 0.46, 0.46, 0.46)), "90 10")  # 44 under, just over half

    def test_exactly_half_counts_and_just_over_does_not(self):
        self.reads(run((0.40, 0.20, 0.20, 0.20)), "20 10")
        self.reads(run((0.40, 0.21, 0.21, 0.21)), "40 10")
        self.reads(run((0.70, 0.35, 0.35, 0.35)), "35 10")  # float noise at the half point is tolerated

    def test_the_drop_must_be_at_least_fifteen_points(self):
        self.reads(run((0.30, 0.15, 0.15, 0.15)), "15 10")
        self.reads(run((0.30, 0.16, 0.16, 0.16)), "30 10")  # over half
        self.reads(run((0.10, 0.04, 0.04, 0.04)), "10 10")  # under half but only 6 points
        self.reads(run((0.20, 0.08, 0.08, 0.08)), "20 10")  # 12 points
        self.reads(run((0.20, 0.05, 0.05, 0.05)), "5 10")   # 15
        self.reads(run((0.29, 0.14, 0.14, 0.14)), "14 10")  # 15 points, 0.29 - 0.14 is 0.14999999999999997 in float

    def test_a_free_reset_from_below_fifty_two_percent_counts(self):
        # a ceiling at or under 52 steps to stop before the old 50-point rule could see a drop
        self.reads(run((0.39, 0.40, 0.02, 0.03, 0.03)), "3 10")
        self.reads(run((0.39, 0.40, 0.02, 0.03, 0.03, 0.03)), "3 10")

    def test_a_second_free_reset_starts_again(self):
        self.reads(run((1.0, 0.03, 0.04, 0.04, 0.9, 0.95, 0.02, 0.03, 0.03)), "3 10")

    def test_the_drop_is_measured_from_the_series_after_an_earlier_reset(self):
        # 1.0 -> 0.2 persisted is a reset; 0.2 -> 0.15 is not a second one (it would be, measured from 1.0)
        self.reads(run((1.0, 0.2, 0.2, 0.2, 0.15, 0.15, 0.15)), "20 10")
        self.reads(run((1.0, 0.03, 0.04, 0.04, 0.4, 0.4, 0.1, 0.1)), "40 10")

    def test_two_persisted_drops_in_a_row_read_the_last(self):
        self.reads(run((1.0, 0.4, 0.4, 0.4, 0.1, 0.1, 0.1)), "10 10")

    def test_stale_samples_before_the_drop_do_not_matter_and_the_old_max_stays_out(self):
        self.reads(run((0.97, 1.0, 0.99, 1.0, 0.0, 0.01, 0.01)), "1 10")

    def test_a_stale_high_after_a_real_reset_reads_high_again_as_the_old_line_did(self):
        self.reads(run((1.0, 1.0, 0.03, 0.04, 0.04, 1.0)), "100 10")

    def test_samples_without_a_ts_are_never_a_reset(self):
        rows = run((0.99, 1.0, 1.0, 0.03, 0.04, 0.04))
        for r in rows:
            del r["ts"]
        self.reads(rows, "100 10")

    def test_a_ts_in_milliseconds_is_read_as_such(self):
        rows = run((0.99, 1.0, 1.0, 0.03, 0.04, 0.04))
        for r in rows:
            r["ts"] *= 1000
        self.reads(rows, "4 10")

    def test_a_new_weekly_reset_still_wins_as_before(self):
        rows = [sample(0.99, wr=1000), sample(1.0, wr=1000), sample(0.07, wr=2000), sample(0.05, wr=2000)]
        self.reads(rows, "7 10")
        # the older reset's samples are left out whatever order they come in
        self.reads([sample(0.5, wr=2000), sample(0.99, wr=1000), sample(0.4, wr=2000)], "50 10")

    def test_only_the_last_sixty_lines_are_read(self):
        self.reads([sample(1.0)] + [sample(0.2)] * 60, "20 10")

    def test_the_figure_is_floored_like_the_old_line(self):
        self.reads([sample(0.299), sample(0.299)], "29 10")

    def test_float_noise_never_reads_a_whole_percent_low(self):
        # lc-yflq: 0.29 * 100, 0.57 * 100 and 0.58 * 100 land just under the whole number in float
        for pct in (29, 57, 58):
            self.reads([sample(pct / 100, pct / 100)], f"{pct} {pct}")


class ResetKeys(FeedCase):
    def test_string_reset_keys_compare_by_value_as_jq_did(self):
        a, b = "2026-12-03T00:00:00Z", "2026-12-10T00:00:00Z"
        self.reads([sample(0.9, wr=a), sample(0.5, wr=b), sample(0.4, wr=b)], "50 10")
        self.reads([sample(0.9, wr=a), sample(0.5, wr=b), sample(0.4, wr=b), sample(0.95, wr=a)], "50 10")

    def test_a_drop_under_one_string_reset_key_counts_too(self):
        b = "2026-12-10T00:00:00Z"
        self.reads(run((0.99, 1.0, 1.0, 0.03, 0.04, 0.04), wr=b), "4 10")

    def test_a_string_key_sorts_over_a_number_and_a_bool_or_null_is_no_key(self):
        rows = [sample(0.9, wr=5), sample(0.2, wr="a"), sample(0.8, wr=True), sample(0.7, wr=None)]
        self.reads(rows, "20 10")
        self.reads([sample(0.9, wr=1000), sample(0.5, wr=1000.0)], "90 10")  # 1000 == 1000.0

    def test_the_weekly_and_the_session_key_are_each_their_own(self):
        rows = [sample(0.5, 0.97, wr="x", sr="p"), sample(0.5, 0.2, wr="x", sr="q")]
        self.reads(rows, "50 20")


class Session(FeedCase):
    def test_a_session_drop_under_one_session_reset_reads_the_new_value(self):
        rows = [sample(0.3, s, ts=T0 + k * 300) for k, s in enumerate((0.97, 0.99, 0.98, 0.02, 0.03, 0.03))]
        self.reads(rows, "30 3")

    def test_two_stale_low_session_samples_among_live_ones_read_high(self):
        rows = [sample(0.3, s, ts=T0 + k * 5) for k, s in enumerate((0.97, 0.97, 0.40, 0.40, 0.97, 0.97, 0.40, 0.40))]
        self.reads(rows, "30 97")

    def test_a_young_session_drop_reads_high(self):
        rows = [sample(0.3, s, ts=T0 + k * 100) for k, s in enumerate((0.97, 0.99, 0.98, 0.02, 0.03, 0.03))]
        self.reads(rows, "30 99")

    def test_one_low_session_sample_does_not_count(self):
        self.reads([sample(0.3, s, ts=T0 + k * 300) for k, s in enumerate((0.97, 0.99, 0.02, 0.98))], "30 99")

    def test_a_new_session_reset_still_wins(self):
        self.reads([sample(0.3, 0.99, sr=500), sample(0.3, 0.04, sr=900)], "30 4")

    def test_weekly_and_session_are_read_apart(self):
        # the weekly series dropped, the session one did not
        rows = [sample(w, s, ts=T0 + k * 300) for k, (w, s) in
                enumerate(((0.99, 0.5), (1.0, 0.6), (0.03, 0.55), (0.04, 0.58), (0.04, 0.58)))]
        self.reads(rows, "4 60")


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
        self.write(run((0.99, 1.0, 1.0, 0.03, 0.04, 0.04)))
        self.assertIn("main weekly=4 window=10 ceiling=60 step=0 none", state())
        self.write([])
        self.assertIn("main unknown", state())


class Shape(unittest.TestCase):
    def test_it_is_an_executable_script_with_a_shebang(self):
        self.assertTrue(os.access(FEED, os.X_OK))
        self.assertEqual(FEED.read_text().splitlines()[0], "#!/usr/bin/env python3")


if __name__ == "__main__":
    unittest.main()
