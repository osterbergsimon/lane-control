"""The Claude half of the ratchet's merge guard (lc-ljsz): a PreToolUse hook, installed by `lane-improve on` in the
coordinator checkout's uncommitted .claude/settings.local.json, that refuses a `gh pr merge` only for a PR whose base
or head is an away/* branch (ratchet work: away-merge's, or the owner's summary PR) and fails closed when it cannot
tell. A queued lane's PR into main merges as usual. gh is a stub on PATH that answers `pr view N --json ...` from a
JSON file; the hook runs through the very command line the adapter installed."""
import testhome  # noqa: F401,I001  first: temp HOME and XDG_*, and the watch on the real ones
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_harnesses import HARNESSES, HomeTest, clean_env  # noqa: E402

GUARD = HARNESSES / "claude" / "away-merge-guard.py"

GH_STUB = """#!/usr/bin/env python3
# gh stand-in: `pr view N --json baseRefName,headRefName [-R repo]` from $GH_FAKE_PRS ({N: {...} | "garbage" | null}).
import json, os, sys
a = sys.argv[1:]
with open(os.environ["GH_FAKE_LOG"], "a") as f:
    f.write(json.dumps({"argv": a, "cwd": os.getcwd()}) + "\\n")
prs = json.load(open(os.environ["GH_FAKE_PRS"]))
if a[:2] == ["pr", "view"] and len(a) > 2 and a[2] in prs:
    pr = prs[a[2]]
    if pr == "garbage":
        print("not json at all"); sys.exit(0)
    print(json.dumps(pr)); sys.exit(0)
print("GraphQL: Could not resolve to a PullRequest", file=sys.stderr); sys.exit(1)
"""


class ClaudeAwayGuardTests(HomeTest):
    def setUp(self):
        super().setUp()
        self.a = self.pkg.load_harness("claude")
        self.settings = self.checkout / ".claude" / "settings.local.json"
        self.bin = self.t / "bin"
        self.bin.mkdir()
        gh = self.bin / "gh"
        gh.write_text(GH_STUB)
        gh.chmod(0o755)
        self.prs = self.t / "prs.json"
        self.log = self.t / "gh.log"
        self.log.write_text("")
        self.set_prs({"7": {"baseRefName": "main", "headRefName": "osterberg/rat-9"},
                      "8": {"baseRefName": "away/2026-11-30", "headRefName": "osterberg/away-item"},
                      "9": {"baseRefName": "main", "headRefName": "away/2026-11-30"},
                      "10": "garbage",
                      "11": {"baseRefName": "develop", "headRefName": "feature"},
                      "12": {"baseRefName": "", "headRefName": "feature"}})

    def set_prs(self, prs):
        self.prs.write_text(json.dumps(prs))

    def install(self, integration="main"):
        return self.a.install_away_denies(self.checkout, integration, "shop")

    def data(self):
        return json.loads(self.settings.read_text())

    def hook_command(self):
        entries = self.data()["hooks"]["PreToolUse"]
        ours = [h["command"] for e in entries if e.get("matcher") == "Bash" for h in e["hooks"]
                if "away-merge-guard" in h.get("command", "")]
        self.assertEqual(len(ours), 1, entries)
        return ours[0]

    def run_hook(self, command, cwd=None, tool="Bash", raw=None):
        """(exit code, stderr) of the installed hook command for one Bash call, as Claude Code runs it: a shell line,
        the call as JSON on stdin."""
        stdin = raw if raw is not None else json.dumps(
            {"session_id": "s1", "hook_event_name": "PreToolUse", "tool_name": tool,
             "tool_input": {"command": command, "description": "x"}, "cwd": str(cwd or self.checkout)})
        env = clean_env(**{**testhome.env_for(self.home), "GH_FAKE_PRS": str(self.prs), "GH_FAKE_LOG": str(self.log),
                           "PATH": f"{self.bin}:{os.environ['PATH']}"})
        r = subprocess.run(["bash", "-c", self.hook_command()], input=stdin, capture_output=True, text=True,
                           cwd=str(cwd or self.checkout), env=env, timeout=60)
        return r.returncode, r.stderr

    def verdict(self, command, **kw):
        code, err = self.run_hook(command, **kw)
        self.assertIn(code, (0, 2), err)
        return "ok" if code == 0 else "refused"

    def gh_calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    # --- installing ---------------------------------------------------------------------------------------------

    def test_the_hook_replaces_the_blanket_merge_rule_and_pushes_stay_denied(self):
        self.install()
        deny = self.data()["permissions"]["deny"]
        self.assertNotIn("Bash(gh pr merge:*)", deny)
        for rule in ("Bash(git push origin main:*)", "Bash(git push origin HEAD:main:*)",
                     "Bash(git push origin HEAD:refs/heads/main:*)"):
            self.assertIn(rule, deny)
        self.assertIn(str(GUARD), self.hook_command())
        self.assertTrue(self.hook_command().endswith("|| exit 2"))  # a guard that cannot run blocks, never waves through

    def test_installed_and_removed_exactly(self):
        before = {"permissions": {"allow": ["Bash(ls:*)"]}, "model": "sonnet",
                  "hooks": {"SessionStart": [{"matcher": "startup", "hooks": []}],
                            "PreToolUse": [{"matcher": "Edit", "hooks": [{"type": "command", "command": "mine"}]}]}}
        self.settings.parent.mkdir(parents=True)
        self.settings.write_text(json.dumps(before))
        self.install()
        self.assertEqual(self.install(), [])  # twice: nothing more
        self.assertEqual(len(self.data()["hooks"]["PreToolUse"]), 2)
        self.a.remove_away_denies(self.checkout)
        self.assertEqual(self.data(), before)

    def test_no_file_before_none_after(self):
        self.install()
        self.a.remove_away_denies(self.checkout)
        self.assertFalse(self.settings.exists())

    def test_a_period_installed_before_this_change_loses_its_blanket_rule_on_continue(self):
        rec = self.pkg.away_denies_record(self.checkout)
        rec.parent.mkdir(parents=True, exist_ok=True)
        old = ["Bash(gh pr merge:*)", "Bash(git push origin main:*)", "Bash(git push origin HEAD:main:*)",
               "Bash(git push origin HEAD:refs/heads/main:*)"]
        rec.write_text(json.dumps({"added": old, "created_file": True, "created_permissions": True, "created_deny": True}))
        self.settings.parent.mkdir(parents=True)
        self.settings.write_text(json.dumps({"permissions": {"deny": old}}))
        self.assertTrue(self.install())
        self.assertNotIn("Bash(gh pr merge:*)", self.data()["permissions"]["deny"])
        self.assertEqual(self.verdict("gh pr merge 7 --merge"), "ok")
        self.a.remove_away_denies(self.checkout)
        self.assertFalse(self.settings.exists())

    # --- what it lets through and what it refuses, with improve on --------------------------------------------------

    def test_a_queued_lanes_pr_into_main_is_allowed(self):
        self.install()
        self.assertEqual(self.verdict("gh pr merge 7 --merge --match-head-commit 0123abcd"), "ok")
        self.assertEqual(self.verdict("gh pr merge 11 --merge"), "ok")  # another target: its own rules, not ours
        self.assertEqual(self.verdict("gh pr merge 7 --merge --match-head-commit 0123abcd 2>&1"), "ok")
        self.assertEqual(self.verdict("gh pr merge 7 --merge --match-head-commit=0123abcd -d"), "ok")
        self.assertEqual(self.verdict("gh -R o/shop pr merge 7 --merge"), "ok")
        self.assertEqual(self.verdict("gh pr merge 7 --merge && bd close lc-1 && bd dolt push"), "ok")
        calls = self.gh_calls()
        self.assertTrue(calls)
        self.assertEqual(calls[0]["argv"][:3], ["pr", "view", "7"])
        self.assertEqual(calls[0]["cwd"], str(self.checkout))
        self.assertIn(["-R", "o/shop"], [c["argv"][-2:] for c in calls])

    def test_a_pr_into_an_away_branch_is_refused(self):
        self.install()
        code, err = self.run_hook("gh pr merge 8 --merge --match-head-commit 0123abcd")
        self.assertEqual(code, 2)
        self.assertIn("away/2026-11-30", err)
        self.assertIn("away-merge", err)

    def test_the_summary_pr_is_refused(self):
        self.install()
        code, err = self.run_hook("gh pr merge 9 --merge")
        self.assertEqual(code, 2)
        self.assertIn("summary PR", err)
        self.assertIn("owner", err)

    def test_an_unknown_or_unreadable_pr_is_refused(self):
        self.install()
        for n in ("404", "10", "12"):  # gh fails; gh prints no JSON; an empty base
            code, err = self.run_hook(f"gh pr merge {n} --merge")
            self.assertEqual(code, 2, n)
            self.assertIn("cannot tell", err, n)

    def test_a_pr_named_by_branch_or_url_or_odd_argv_is_refused_without_asking_gh(self):
        self.install()
        for cmd in ("gh pr merge osterberg/rat-9 --merge", "gh pr merge https://github.com/o/shop/pull/7 --merge",
                    "gh pr merge --merge", "gh pr merge 7 8 --merge", "gh pr merge 7 --frobnicate", "gh pr merge '#7'",
                    'gh pr merge "$N" --merge', "gh pr merge 7 --merge --", "gh pr merge 7 --match-head-commit",
                    "gh pr merge 07 --merge", "gh pr merge 7 -mx"):
            self.assertEqual(self.verdict(cmd), "refused", cmd)
        self.assertEqual(self.gh_calls(), [])

    def test_a_merge_hidden_from_the_reader_is_refused(self):
        self.install()
        for cmd in ("bash -c 'gh pr merge 7 --merge'", "sh -c \"gh pr merge 7\"", "echo $(gh pr merge 7)",
                    "echo `gh pr merge 7`", "eval gh pr merge 7", "echo 7 | xargs gh pr merge", "cat <(gh pr merge 7)",
                    "echo 'gh pr merge 7'", "gh api -X PUT repos/o/shop/pulls/7/merge",
                    "gh api graphql -f query='mutation { mergePullRequest(input: {}) { clientMutationId } }'",
                    "gh alias set m 'pr merge'", "echo 'unterminated gh pr merge 7", "watch gh pr merge 7",
                    "GH=gh; $GH pr merge 7", "GH=gh; ${GH} pr merge 7"):
            self.assertEqual(self.verdict(cmd), "refused", cmd)

    def test_wrappers_are_seen_through(self):
        self.install()
        for cmd in ("timeout 60 gh pr merge 8", "env GH_PROMPT_DISABLED=1 gh pr merge 8", "FOO=1 gh pr merge 8",
                    "nohup gh pr merge 8", "/usr/bin/gh pr merge 8", "time gh pr merge 8", "git status; gh pr merge 8",
                    "gh pr merge 7 && gh pr merge 8", "(gh pr merge 8)"):
            self.assertEqual(self.verdict(cmd), "refused", cmd)
        self.assertEqual(self.verdict("timeout 60 gh pr merge 7 --merge"), "ok")

    def test_the_repository_is_the_one_the_command_runs_in(self):
        self.install()
        other = self.t / "code" / "other"
        other.mkdir(parents=True)
        self.assertEqual(self.verdict(f"cd {other} && gh pr merge 7"), "ok")
        self.assertEqual(self.gh_calls()[-1]["cwd"], str(other))
        self.assertEqual(self.verdict("cd ../other && gh pr merge 7"), "ok")
        self.assertEqual(self.gh_calls()[-1]["cwd"], str(other))
        self.assertEqual(self.verdict(f"(cd {other}) && gh pr merge 7"), "ok")
        self.assertEqual(self.gh_calls()[-1]["cwd"], str(self.checkout))  # the subshell's cd ended with it
        for cmd in ('cd "$SOMEWHERE" && gh pr merge 7', "cd - && gh pr merge 7", "popd && gh pr merge 7"):
            self.assertEqual(self.verdict(cmd), "refused", cmd)
        self.assertEqual(self.verdict('cd "$SOMEWHERE" && gh pr merge 7 -R o/shop'), "ok")

    def test_everything_else_runs_without_asking_gh(self):
        self.install()
        for cmd in ("git status", "git merge origin/main", "git merge --ff-only origin/main", "gh pr view 7 --json mergeable",
                    "gh pr comment 7 --body 'Review: passed abc, ready to merge'", "gh pr create --draft --title 'merge x'",
                    "/opt/lc/core/scripts/away-merge --project shop --pr 8 --item 'x'",
                    "/opt/lc/core/scripts/away-merge --maintenance --project shop --pr 7 --item 'docs'",
                    "gh pr edit 7 --base main", "gh pr list --search 'is:merged'", "ls && git log --merges",
                    "bd dolt push", "git -C ../shop-beads push"):
            self.assertEqual(self.verdict(cmd), "ok", cmd)
        self.assertEqual(self.gh_calls(), [])

    def test_other_tools_and_odd_input(self):
        self.install()
        self.assertEqual(self.verdict("gh pr merge 8", tool="Read"), "ok")
        self.assertEqual(self.verdict(None), "ok")  # no command: nothing runs
        self.assertEqual(self.run_hook("", raw="{not json")[0], 2)  # cannot read the call: refused
        self.assertEqual(self.verdict("x" * 100000 + " gh pr merge 8"), "refused")


if __name__ == "__main__":
    unittest.main()
