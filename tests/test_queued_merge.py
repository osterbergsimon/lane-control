"""core/scripts/queued-merge: the one route for the coordinator to merge queued work while the ratchet is on (lc-ljsz). gh
is away-merge's stub (tests/test_away_merge.py); git is real, over the temp origin `lane-improve on` cut the away branch
on, with each PR's head pushed to refs/pull/<n>/head as GitHub keeps it. Nothing merges anywhere real."""
import testhome  # noqa: F401,I001  first: temp HOME and XDG_*, and the watch on the real ones
import hashlib
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT / "core"))
import improve  # noqa: E402
from test_away_merge import ENTRY, AwayMergeTest  # noqa: E402
from test_lane_away import git  # noqa: E402

PLAIN_BODY = "Fixes the login form.\n\n## What\nA fix.\n\n## Why\nIt broke.\n\n## Tests\nSuite green.\n"
GREEN_CI = [{"name": "unittest", "status": "COMPLETED", "conclusion": "SUCCESS"}]


class QueuedMergeTest(AwayMergeTest):
    def setUp(self):
        super().setUp()  # the ratchet is on for shop, with its away branch on origin
        self.work = self.tmp / "work-queued"
        subprocess.run(["git", "clone", "-q", str(self.tmp / "shop.git"), str(self.work)], check=True, capture_output=True)
        self.prs = {}
        (self.tmp / "prs.json").write_text("{}")
        self.n = 0

    def commit(self, start: str, name: str = "") -> str:
        """A new commit on top of `start` (a ref of the work clone, after a fetch): returns its sha."""
        git(self.work, "fetch", "-q", "origin")
        git(self.work, "checkout", "-q", "--detach", start)
        self.n += 1
        f = name or f"change-{self.n}.txt"
        (self.work / f).write_text(f"{self.n}\n")
        git(self.work, "add", f)
        git(self.work, "commit", "-qm", f"change {self.n}")
        return git(self.work, "rev-parse", "HEAD").strip()

    def merge_into(self, ref: str, other: str) -> str:
        """`ref` (detached) merges `other` in with a merge commit: returns its sha."""
        git(self.work, "checkout", "-q", "--detach", ref)
        git(self.work, "merge", "-q", "--no-ff", "--no-edit", other)
        return git(self.work, "rev-parse", "HEAD").strip()

    def push(self, sha: str, ref: str):
        git(self.work, "push", "-q", "-f", "origin", f"{sha}:{ref}")

    def queued(self, n=7, start="origin/main", sha=None, **over) -> str:
        """A queued lane's PR into main, its head pushed to refs/pull/<n>/head: returns the head sha."""
        sha = sha or self.commit(start)
        self.push(sha, f"refs/pull/{n}/head")
        pr = {"baseRefName": "main", "headRefName": f"lane/q{n}", "headRefOid": sha, "state": "OPEN", "body": PLAIN_BODY,
              "comments": [self.marker(sha)], "statusCheckRollup": GREEN_CI, "merge_oid": "abc1234"}
        pr.update(over)
        self.pr(n, **pr)
        return sha

    def qmerge(self, *args, pr=7, env=None):
        (self.tmp / "gh.log").write_text("")
        return self.run_script("queued-merge", "--project", "shop", "--pr", pr, *args, env=env)

    def settings(self, data: dict):
        """The project's settings store (outside the repo), as machineconf.settings_file keys it."""
        real = self.shop.resolve()
        key = f"{real.name}-{hashlib.sha256(str(real).encode()).hexdigest()[:10]}"
        f = Path(self.env["XDG_CONFIG_HOME"]) / "lane-control" / "projects" / key / "settings.json"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(data))

    def assertMerged(self, r, n=7, sha=None):
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.merged(), [f"pr merge {n} --merge --match-head-commit {sha}"])
        self.assertIn("abc1234", r.stdout)


class QueuedMergeTests(QueuedMergeTest):
    def test_a_queued_pr_into_main_merges_with_the_ratchet_on(self):
        sha = self.queued()
        self.assertTrue(self.improve_file().exists())  # the ratchet is on
        r = self.qmerge()
        self.assertMerged(r, sha=sha)
        self.assertNotIn("--squash", " ".join(self.gh_calls()))
        self.assertNotIn("--admin", " ".join(self.gh_calls()))

    def test_it_merges_while_draining_and_with_the_ratchet_off(self):
        sha = self.queued()
        self.assertEqual(self.run_script("lane-improve", "off").returncode, 0)
        self.assertMerged(self.qmerge(), sha=sha)
        self.assertEqual(self.run_script("lane-improve", "drained", "--all").returncode, 0)
        self.assertMerged(self.qmerge(), sha=sha)  # the away branch is still on origin: still checked, still clean

    def test_a_draft_is_marked_ready_first(self):
        sha = self.queued(isDraft=True)
        r = self.qmerge()
        self.assertMerged(r, sha=sha)
        self.assertIn("pr ready 7", self.gh_calls())

    def test_refused_into_an_away_branch(self):
        self.queued(baseRefName=self.branch)
        self.assertRefused(self.qmerge(), "base")

    def test_refused_from_an_away_branch_and_the_summary_pr(self):
        self.queued(headRefName=self.branch)
        r = self.qmerge()
        self.assertRefused(r, "head")
        summary = self.state()["prs"]["shop"]
        db = json.loads((self.tmp / "gh-summary.json").read_text())
        db["prs"].pop(str(summary))  # the PR stub answers for it: named like a lane, but the number is the summary PR's
        (self.tmp / "gh-summary.json").write_text(json.dumps(db))
        self.queued(n=summary)
        self.assertRefused(self.qmerge(pr=summary), "summary")

    def test_refused_a_head_cut_from_the_away_branch(self):
        self.queued(start=f"origin/{self.branch}")
        r = self.qmerge()
        self.assertRefused(r, "away")
        self.assertIn(self.branch, r.stderr)

    def test_refused_a_head_carrying_away_commits_through_two_merge_bases(self):  # RAT-3 r2 M3
        item = self.commit(f"origin/{self.branch}", "unapproved-item.txt")  # a build lane cut from the away branch
        main1 = self.commit("origin/main", "main-1.txt")
        self.push(main1, "refs/heads/main")
        took = self.merge_into(f"origin/{self.branch}", main1)  # the away branch takes main in
        self.push(took, f"refs/heads/{self.branch}")
        head = self.merge_into(item, main1)  # the lane brings in the newer main
        bases = git(self.work, "merge-base", "--all", took, head).split()
        self.assertEqual(len(bases), 2, "the history this test needs: two merge bases")
        self.queued(sha=head)
        r = self.qmerge()
        self.assertRefused(r, "away")

    def test_a_pr_into_a_lane_base_after_its_lane_took_in_main_merges(self):  # RAT-3 r2 M5
        feature = self.commit("origin/main", "feature.txt")
        self.push(feature, "refs/heads/feature")
        main1 = self.commit("origin/main", "main-1.txt")
        self.push(main1, "refs/heads/main")
        self.push(self.merge_into(f"origin/{self.branch}", main1), f"refs/heads/{self.branch}")  # away takes main in
        head = self.merge_into(self.commit(feature), main1)  # the lane brings in the newer main
        self.queued(sha=head, baseRefName="feature")
        self.assertRefused(self.qmerge(), "base")  # not a base the project names
        self.settings({"lane_bases": ["feature"]})
        self.assertMerged(self.qmerge(), sha=head)

    def test_a_lane_base_list_naming_an_away_branch_refuses(self):
        self.settings({"lane_bases": ["feature", "away/2026-01-01"]})
        self.queued()
        self.assertRefused(self.qmerge(), "base")
        self.settings({"lane_bases": "feature"})
        self.assertRefused(self.qmerge(), "base")

    def test_refused_a_body_carrying_an_away_entry_in_every_heading_form_away_merge_accepts(self):  # RAT-3 r2 M4
        forms = ["## How to drop it", "## How to drop it:", "### how to drop it", "# **How to drop it**",
                 "## How to drop it <!-- c -->", "## How to drop it ##", "###### `Existing work checked`",
                 "## HOW TO TRY IT:", "## Builds on", "#### _Existing work checked_ :"]
        for form in forms:
            body = f"Fix.\n\n{form}\nSomething real.\n"
            entry, absent, _empty = improve.entry_problems(body)
            self.assertLess(len(absent), len(improve.ENTRY_HEADINGS), f"away-merge's parser reads {form!r}")
            self.queued(body=body)
            self.assertRefused(self.qmerge(), "entry")
        self.queued(body="Adds x.\n\n" + ENTRY)  # the whole entry, as a build lane writes it
        self.assertRefused(self.qmerge(), "entry")

    def test_entry_headings_only_quoted_in_a_fence_and_common_headings_merge(self):
        for body in ("Fix.\n\n```\n## How to drop it\nrevert\n```\n", PLAIN_BODY, ""):
            sha = self.queued(body=body)
            self.assertMerged(self.qmerge(), sha=sha)

    def test_refused_a_pr_recorded_in_the_ratchet_cycle_or_ledger(self):
        self.queued()
        cyc = self.run_script("lane-improve", "cycle", "shop", "--phase", "build", "--item", "x", "--worktree",
                              str(self.tmp / "wt"), "--pr", "7")
        self.assertEqual(cyc.returncode, 0, cyc.stderr)
        r = self.qmerge()
        self.assertRefused(r, "ratchet")
        findings = self.tmp / "findings.txt"
        findings.write_text("two rounds not clean")
        cyc = self.run_script("lane-improve", "cycle", "shop", "--close", "parked", "--findings-file", findings)
        self.assertEqual(cyc.returncode, 0, cyc.stderr)
        self.assertRefused(self.qmerge(), "ratchet")  # parked into the ledger: still ratchet work

    def test_a_queued_lane_recorded_as_queued_merges(self):
        sha = self.queued()
        cyc = self.run_script("lane-improve", "cycle", "shop", "--phase", "queued", "--pr", "7")
        self.assertEqual(cyc.returncode, 0, cyc.stderr)
        self.assertMerged(self.qmerge(), sha=sha)

    def test_refused_ci_red_pending_or_absent(self):
        for rollup in ([{"name": "unittest", "status": "COMPLETED", "conclusion": "FAILURE"}],
                       [{"name": "unittest", "status": "IN_PROGRESS", "conclusion": None}], []):
            self.queued(statusCheckRollup=rollup)
            self.assertRefused(self.qmerge(), "ci")

    def test_refused_without_the_review_comment_for_this_head(self):
        sha = self.queued(comments=[])
        self.assertRefused(self.qmerge(), "review")
        self.queued(sha=sha, comments=[self.marker(oid="f" * 40)])  # an older head's
        self.assertRefused(self.qmerge(), "review")
        self.queued(sha=sha, comments=[self.marker(oid=sha, login="someone")])
        self.assertRefused(self.qmerge(), "review")
        self.queued(sha=sha, comments=[], body=PLAIN_BODY + f"\nReview: passed {sha}\n")  # the body never counts
        self.assertRefused(self.qmerge(), "review")

    def test_refused_a_head_that_moved_after_the_check(self):
        self.queued(after={"headRefOid": "e" * 40})
        r = self.qmerge()
        self.assertRefused(r, "changed")

    # --- review round 1 (RAT-3b r1)

    def test_b1_a_base_changed_after_the_checks_is_refused_before_the_merge(self):
        for after in ({"baseRefName": self.branch}, {"body": PLAIN_BODY + "\nmore"}, {"comments": []},
                      {"statusCheckRollup": [{"name": "unittest", "status": "IN_PROGRESS", "conclusion": None}]},
                      {"state": "CLOSED"}, {"headRefName": "lane/other"}):
            self.queued(after=after)
            r = self.qmerge()
            self.assertRefused(r, "changed")

    def test_b1_a_lane_base_retargeted_to_main_after_the_checks_is_refused(self):
        feature = self.commit("origin/main", "feature.txt")
        self.push(feature, "refs/heads/feature")
        self.settings({"lane_bases": ["feature"]})
        self.queued(start="refs/remotes/origin/main", baseRefName="feature", after={"baseRefName": "main"})
        self.assertRefused(self.qmerge(), "changed")

    def test_b1_a_base_changed_in_the_last_seconds_is_said_loudly_after_the_merge(self):
        sha = self.queued(after={"baseRefName": self.branch}, after_views=2)  # first read and the re-read see main
        r = self.qmerge()
        self.assertEqual(r.returncode, 4, r.stdout + r.stderr)
        self.assertEqual(self.merged(), [f"pr merge 7 --merge --match-head-commit {sha}"])
        self.assertIn(f"NOT into 'main'", r.stderr)
        self.assertIn("tell the owner now", r.stderr)
        self.assertNotIn("merged PR 7 into main", r.stdout)

    def away_item(self) -> str:
        """An item merged into the away branch on origin (as away-merge makes it): returns the away tip's sha."""
        self.merge_item(self.shop, self.branch, "Unapproved thing", pr=12)
        git(self.work, "fetch", "-q", "origin")
        return git(self.work, "rev-parse", f"origin/{self.branch}").strip()

    def test_m1_a_rebased_copy_of_away_work_is_refused(self):
        self.away_item()
        lane = self.commit(f"origin/{self.branch}", "lane.txt")  # a lane cut from the away branch
        self.push(self.commit("origin/main", "main-1.txt"), "refs/heads/main")  # main moves on
        git(self.work, "fetch", "-q", "origin")
        git(self.work, "checkout", "-q", "--detach", lane)
        git(self.work, "rebase", "-q", "origin/main")  # "update your branch": every away item replays under new ids
        head = git(self.work, "rev-parse", "HEAD").strip()
        self.assertEqual(git(self.work, "rev-list", head, "^origin/main", f"^origin/{self.branch}").split(),
                         git(self.work, "rev-list", head, "^origin/main").split(), "no away commit id is left")
        self.assertIn("item-12.txt", git(self.work, "diff", "--name-only", "origin/main", head))
        self.queued(sha=head)
        r = self.qmerge()
        self.assertRefused(r, "away")
        self.assertIn("same patch", r.stderr)

    def test_m1_a_cherry_picked_away_commit_is_refused(self):
        self.away_item()
        item = git(self.work, "rev-list", "--no-merges", "-1", f"origin/{self.branch}", "--", "item-12.txt").strip()
        git(self.work, "checkout", "-q", "--detach", "origin/main")
        git(self.work, "cherry-pick", item)
        self.queued(sha=git(self.work, "rev-parse", "HEAD").strip())
        self.assertRefused(self.qmerge(), "away")

    def test_m1_a_squashed_copy_of_away_work_is_refused_by_its_files(self):
        self.away_item()
        lane = self.commit(f"origin/{self.branch}", "lane.txt")
        git(self.work, "checkout", "-q", "--detach", "origin/main")
        git(self.work, "merge", "-q", "--squash", lane)
        git(self.work, "commit", "-qm", "one squashed commit")
        self.queued(sha=git(self.work, "rev-parse", "HEAD").strip())
        r = self.qmerge()
        self.assertRefused(r, "away")
        self.assertIn("item-12.txt", r.stderr)
        self.assertIn("update the branch from main", r.stderr)  # R2-M2: a refusal left names the way out

    def test_m1_queued_work_beside_away_items_still_merges(self):
        self.away_item()
        sha = self.queued()  # cut from main, its own file
        self.assertMerged(self.qmerge(), sha=sha)

    def test_m2_an_unreadable_or_malformed_record_refuses(self):
        self.queued()
        cases = []
        good = self.improve_file().read_text()
        self.improve_file().write_text("{not json")
        cases.append(("improve.json malformed", self.qmerge()))
        self.improve_file().write_text(good)
        cyc = self.conf_dir / "improve-cycle.json"
        cyc.write_text("[1, 2]")
        cases.append(("cycle record malformed", self.qmerge()))
        cyc.write_text(json.dumps({"period": self.state()["started"], "projects": {"shop": "x"}}))
        cases.append(("cycle record of the project malformed", self.qmerge()))
        cyc.unlink()
        ledger = self.conf_dir / "improve-ledger.jsonl"
        ledger.write_text('{"project": "shop", "pr": 99, "outcome": "parked"}\n{"project": "shop", "pr": 7, "outc\n')
        cases.append(("ledger line torn", self.qmerge()))
        ledger.write_text("")
        ledger.chmod(0)
        try:
            cases.append(("ledger unreadable", self.qmerge()))
        finally:
            ledger.chmod(0o644)
        for what, r in cases:
            with self.subTest(what):
                self.assertRefused(r, "ratchet")

    def test_m3_a_queued_lane_keeps_its_mark_through_review_and_parking(self):
        sha = self.queued()
        for step in (["--phase", "queued", "--pr", "7"], ["--phase", "review", "--round", "1"], ["--phase", "merge"]):
            cyc = self.run_script("lane-improve", "cycle", "shop", *step)
            self.assertEqual(cyc.returncode, 0, cyc.stderr)
            self.assertMerged(self.qmerge(), sha=sha)
        findings = self.tmp / "findings.txt"
        findings.write_text("two rounds not clean")
        cyc = self.run_script("lane-improve", "cycle", "shop", "--close", "parked", "--findings-file", findings)
        self.assertEqual(cyc.returncode, 0, cyc.stderr)
        self.assertMerged(self.qmerge(), sha=sha)  # parked, then fixed in a new round: still queued work
        # a new build lane ends the mark: the same PR number recorded there is ratchet work
        cyc = self.run_script("lane-improve", "cycle", "shop", "--phase", "build", "--item", "x", "--worktree",
                              str(self.tmp / "wt"), "--pr", "7")
        self.assertEqual(cyc.returncode, 0, cyc.stderr)
        self.assertRefused(self.qmerge(), "ratchet")

    def test_m1b_a_narrow_fetch_config_hides_no_away_branch(self):  # r1 m1
        git(self.shop, "config", "remote.origin.fetch", "+refs/heads/main:refs/remotes/origin/main")
        git(self.shop, "update-ref", "-d", f"refs/remotes/origin/{self.branch}")
        self.assertEqual(self.run_script("lane-improve", "off").returncode, 0)
        self.assertEqual(self.run_script("lane-improve", "drained", "--all").returncode, 0)
        self.queued(start=f"origin/{self.branch}")
        self.assertRefused(self.qmerge(), "away")

    def test_m2b_git_variables_cannot_point_it_at_another_repository(self):  # r1 m2
        sha = self.queued()
        self.assertMerged(self.qmerge(env={"GIT_DIR": str(self.blog / ".git"), "GH_HOST": "example.invalid"}), sha=sha)

    def test_m3b_a_gh_failure_reading_the_integration_branch_refuses(self):  # r1 m3
        self.queued()
        self.assertEqual(self.run_script("lane-improve", "off").returncode, 0)
        self.assertEqual(self.run_script("lane-improve", "drained", "--all").returncode, 0)
        self.assertRefused(self.qmerge(env={"GH_LIST_FAIL": "HTTP 502"}), "base")

    def test_n1_odd_gh_json_and_a_store_that_is_not_an_object_refuse(self):
        self.queued(comments=["x"])
        r = self.qmerge()
        self.assertEqual(r.returncode, 1)
        self.assertIn("refused", r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertEqual(self.merged(), [])
        self.queued()
        self.settings(["feature"])
        self.assertRefused(self.qmerge(), "base")

    def test_refused_when_origin_does_not_hold_the_head_gh_names(self):
        sha = self.queued()
        self.queued(sha=sha)
        other = self.commit("origin/main")
        self.push(other, "refs/pull/7/head")  # gh read another repository than origin, or the PR moved
        self.assertRefused(self.qmerge(), "head")

    def test_a_pr_named_by_branch_or_url_is_refused_before_gh(self):
        self.queued()
        for given in ("lane/q7", "https://github.com/o/shop/pull/7", "#7", "7abc", "-7", "0", "07", "7 ", " 7"):
            r = self.qmerge(pr=given)
            self.assertEqual(r.returncode, 2, given)
            self.assertEqual(self.gh_calls(), [], given)

    def test_a_repo_override_is_refused(self):
        self.queued()
        for extra in (["--repo", "o/shop"], ["-R", "o/shop"], ["--repo=o/shop"]):
            r = self.qmerge(*extra)
            self.assertEqual(r.returncode, 2, extra)
            self.assertEqual(self.gh_calls(), [], extra)
        r = self.qmerge(env={"GH_REPO": "o/shop"})
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("GH_REPO", r.stderr)
        self.assertEqual(self.gh_calls(), [])

    def test_an_unknown_project_is_refused(self):
        self.queued()
        r = self.run_script("queued-merge", "--project", "nope", "--pr", "7")
        self.assertEqual(r.returncode, 1)
        self.assertIn("not a coordinator", r.stderr)

    def test_a_closed_pr_is_refused(self):
        self.queued(state="MERGED")
        self.assertRefused(self.qmerge(), "open")

    def test_a_failed_merge_says_so(self):
        self.queued()
        r = self.qmerge(env={"GH_MERGE_FAIL": "HTTP 502", "GH_STATE_AFTER": "OPEN"})
        self.assertEqual(r.returncode, 1)
        self.assertIn("did not go through", r.stderr)

    # --- review round 2 (RAT-3b r2)

    def write(self, start: str, files: dict, push: "str | None" = None) -> str:
        """A commit on `start` writing `files` ({path: bytes}); pushed to `push` when given: returns its sha."""
        git(self.work, "fetch", "-q", "origin")
        git(self.work, "checkout", "-q", "--detach", start)
        for name, data in files.items():
            (self.work / name).parent.mkdir(parents=True, exist_ok=True)
            (self.work / name).write_bytes(data)
            git(self.work, "add", name)
        git(self.work, "commit", "-qm", "write " + ", ".join(files))
        sha = git(self.work, "rev-parse", "HEAD").strip()
        if push:
            self.push(sha, push)
        return sha

    def test_r2_m1_a_latin1_file_on_the_away_branch_or_in_the_pr_is_no_crash(self):
        latin1 = "café = 1\n".encode("latin-1")  # text to git (no NUL), not UTF-8
        self.write(f"origin/{self.branch}", {"legacy.py": latin1}, push=f"refs/heads/{self.branch}")
        sha = self.queued()  # an unrelated queued PR
        r = self.qmerge()
        self.assertNotIn("Traceback", r.stderr)
        self.assertMerged(r, sha=sha)
        sha = self.queued(sha=self.write("origin/main", {"other-legacy.py": latin1}))  # the PR adds one itself
        r = self.qmerge()
        self.assertNotIn("Traceback", r.stderr)
        self.assertMerged(r, sha=sha)

    def test_r2_m2_a_behind_main_pr_after_an_away_revert_merges(self):
        self.write("origin/main", {"config.txt": b"A\n"}, push="refs/heads/main")
        old_main = git(self.work, "rev-parse", "HEAD").strip()
        took = self.merge_into(f"origin/{self.branch}", old_main)  # the away branch has config.txt at A
        b = self.write(took, {"config.txt": b"B\n"}, push=f"refs/heads/{self.branch}")
        git(self.work, "checkout", "-q", "--detach", b)
        git(self.work, "revert", "--no-edit", b)  # the documented drop of an item: config.txt back to A
        self.push(git(self.work, "rev-parse", "HEAD").strip(), f"refs/heads/{self.branch}")
        self.write("origin/main", {"config.txt": b"C\n"}, push="refs/heads/main")  # main moves on
        sha = self.queued(start=old_main)  # cut before; it never touches config.txt
        self.assertMerged(self.qmerge(), sha=sha)

    def test_r2_m2_the_same_bump_on_away_and_main_then_a_later_one_merges(self):
        self.write(f"origin/{self.branch}", {"VERSION": b"2\n"}, push=f"refs/heads/{self.branch}")  # an away item bumps
        two = self.write("origin/main", {"VERSION": b"2\n"}, push="refs/heads/main")  # queued work made the same bump
        self.write("origin/main", {"VERSION": b"3\n"}, push="refs/heads/main")  # main bumps again
        sha = self.queued(start=two)
        self.assertMerged(self.qmerge(), sha=sha)

    def test_r2_m1b_the_queued_mark_never_passes_to_another_pr(self):
        def cycle(*args):
            r = self.run_script("lane-improve", "cycle", "shop", *args)
            self.assertEqual(r.returncode, 0, r.stderr)
        findings = self.tmp / "findings.txt"
        findings.write_text("not clean")
        sha5 = self.queued(n=5)
        self.queued(n=9, body=PLAIN_BODY)
        cycle("--phase", "queued", "--pr", "5")
        cycle("--close", "parked", "--pr", "9", "--item", "ratchet item", "--findings-file", findings)  # E1
        self.assertRefused(self.qmerge(pr=9), "ratchet")
        cycle("--phase", "queued", "--pr", "5")
        cycle("--phase", "review", "--round", "1")
        cycle("--phase", "build", "--item", "ratchet item", "--worktree", str(self.tmp / "wt"))  # E2
        cycle("--pr", "9")
        self.assertRefused(self.qmerge(pr=9), "ratchet")
        self.assertMerged(self.qmerge(pr=5), n=5, sha=sha5)
        cycle("--phase", "queued", "--pr", "5")
        cycle("--close", "merged", "--pr", "5")  # a merged close (as away-merge's) never marks its row
        rows = [json.loads(l) for l in (self.conf_dir / "improve-ledger.jsonl").read_text().splitlines()]
        self.assertEqual([r.get("queued", False) for r in rows if r["pr"] == 5 and r["outcome"] == "merged"], [False])

    def test_r2_m2b_two_commits_that_only_add_the_same_empty_file_are_no_copy(self):
        self.write(f"origin/{self.branch}", {"pkg/__init__.py": b""}, push=f"refs/heads/{self.branch}")
        sha = self.queued(sha=self.write("origin/main", {"pkg/__init__.py": b""}))
        self.assertMerged(self.qmerge(), sha=sha)

    def test_r2_m3_only_the_variables_that_move_the_repository_are_dropped(self):
        import importlib.machinery
        import importlib.util
        from unittest import mock
        loader = importlib.machinery.SourceFileLoader("queued_merge_mod", str(ROOT / "core" / "scripts" / "queued-merge"))
        spec = importlib.util.spec_from_loader("queued_merge_mod", loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        kept = {"GH_CONFIG_DIR": "x", "GIT_CONFIG_GLOBAL": "x", "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "k",
                "GIT_CONFIG_VALUE_0": "v", "GIT_CONFIG_PARAMETERS": "'a.b=c'"}
        dropped = {"GIT_DIR": "x", "GIT_WORK_TREE": "x", "GIT_COMMON_DIR": "x", "GIT_OBJECT_DIRECTORY": "x",
                   "GIT_NAMESPACE": "x", "GIT_GRAFT_FILE": "x", "GIT_SHALLOW_FILE": "x", "GH_HOST": "x"}
        with mock.patch.dict("os.environ", {**kept, **dropped}):
            mod.clean_env()
            import os
            self.assertEqual({k: os.environ.get(k) for k in kept}, kept)
            self.assertEqual([k for k in dropped if k in os.environ], [])


if __name__ == "__main__":
    unittest.main()
