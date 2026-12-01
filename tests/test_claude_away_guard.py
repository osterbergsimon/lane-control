"""The ratchet's merge guard (lc-ljsz): core/harnesses/away-merge-guard.py, one reader for both harnesses. Claude Code
runs it as a PreToolUse hook that `lane-improve on` puts in the coordinator checkout's uncommitted
.claude/settings.local.json; OpenCode's lane-away-guard.js plugin runs it for a shell call that names a merge
(tests/test_opencode_guard.py). Queued work merges into its own target; ratchet work (a PR into or from away/*, a head
cut from an away branch, a PR carrying the away entry) is refused, and so is anything the guard cannot read or place.
gh is a stub on PATH answering from a JSON model (PRs, the away refs, compare results); the hook runs through the very
command line the adapter installed."""
import testhome  # noqa: F401,I001  first: temp HOME and XDG_*, and the watch on the real ones
import importlib.util
import json
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_harnesses import HARNESSES, HomeTest, clean_env  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
GUARD = HARNESSES / "away-merge-guard.py"

GH_STUB = """#!/usr/bin/env python3
# gh stand-in for the merge guard, from the JSON model in $GH_FAKE_PRS:
#   {"prs": {N: {...} | "garbage"}, "refs": [...] | "garbage", "compare": {"<a>...<b>": {...}}}
# `pr view N --json ...`, `api repos/o/r/git/matching-refs/heads/away/`, `api repos/o/r/compare/<a>...<b>`.
import json, os, sys, time
a = sys.argv[1:]
with open(os.environ["GH_FAKE_LOG"], "a") as f:
    f.write(json.dumps({"argv": a, "cwd": os.getcwd()}) + "\\n")
if os.environ.get("GH_FAKE_SLEEP"):
    time.sleep(float(os.environ["GH_FAKE_SLEEP"]))
m = json.load(open(os.environ["GH_FAKE_PRS"]))
def answer(x):
    print("not json at all" if x == "garbage" else json.dumps(x)); sys.exit(0)
if a[:2] == ["pr", "view"] and len(a) > 2 and a[2] in m.get("prs", {}):
    answer(m["prs"][a[2]])
api = [x for x in a[1:] if not x.startswith("--hostname")] if a[:1] == ["api"] else []
if api and api[0].endswith("/git/matching-refs/heads/away/"):
    answer(m.get("refs", []))
if api and "/compare/" in api[0] and api[0].split("/compare/", 1)[1] in m.get("compare", {}):
    answer(m["compare"][api[0].split("/compare/", 1)[1]])
print("gh: Not Found (HTTP 404)", file=sys.stderr); sys.exit(1)
"""

AWAY = "a" * 40      # the away branch's tip
MAIN_MB = "0" * 40   # a commit on main
H = {n: f"{n:0>2}".replace("0", "c") * 20 for n in ("7", "8", "9", "11", "13", "14", "15")}
URL = "https://github.com/o/shop/pull/{}"
ENTRY = ("## What\nx\n## Why\nx\n## Builds on\nx\n## Existing work checked\nx\n## How to try it\nx\n"
         "## How to drop it\nx\n## Tests\nx\n")


def pr(n, base="main", head="user/rat-9", body="Lane PR."):
    return {"baseRefName": base, "headRefName": head, "headRefOid": H[n], "body": body, "url": URL.format(n)}


def model():
    """The shop repo: away/2026-11-30 at AWAY; queued PRs cut from main, a build lane cut from the away branch."""
    prs = {"7": pr("7"), "8": pr("8", base="away/2026-11-30", head="user/away-item"),
           "9": pr("9", head="away/2026-11-30", body="away summary"), "10": "garbage",
           "11": pr("11", base="develop", head="feature"), "12": {**pr("7"), "baseRefName": ""},
           "13": pr("13", head="user/away-build"), "14": pr("14", head="user/docs-fix", body=ENTRY),
           "15": pr("15", head="user/other")}
    compare = {f"{AWAY}...{H['7']}": {"merge_base_commit": {"sha": MAIN_MB}},
               f"main...{MAIN_MB}": {"status": "behind"},
               f"{AWAY}...{H['11']}": {"merge_base_commit": {"sha": MAIN_MB}},
               f"develop...{MAIN_MB}": {"status": "identical"},
               f"{AWAY}...{H['13']}": {"merge_base_commit": {"sha": AWAY}},
               f"main...{AWAY}": {"status": "ahead"}}  # 15: no compare answer at all
    return {"prs": prs, "refs": [{"ref": "refs/heads/away/2026-11-30", "object": {"sha": AWAY}}], "compare": compare}


def merge(n, *more):
    return " ".join(["gh pr merge", n, "--merge", "--match-head-commit", H.get(n, "d" * 40), *more])


class GuardHarness(HomeTest):
    def setUp(self):
        super().setUp()
        self.bin = self.t / "bin"
        self.bin.mkdir()
        gh = self.bin / "gh"
        gh.write_text(GH_STUB)
        gh.chmod(0o755)
        self.prs = self.t / "prs.json"
        self.log = self.t / "gh.log"
        self.log.write_text("")
        self.set_model(model())

    def set_model(self, m):
        self.prs.write_text(json.dumps(m))

    def gh_env(self, **extra):
        return {"GH_FAKE_PRS": str(self.prs), "GH_FAKE_LOG": str(self.log), "PATH": f"{self.bin}:{os.environ['PATH']}",
                **extra}

    def gh_calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]


class ClaudeAwayGuardTests(GuardHarness):
    def setUp(self):
        super().setUp()
        self.a = self.pkg.load_harness("claude")
        self.settings = self.checkout / ".claude" / "settings.local.json"
        self.other = self.t / "code" / "other"
        self.other.mkdir(parents=True)

    def install(self, integration="main"):
        return self.a.install_away_denies(self.checkout, integration, "shop")

    def data(self):
        return json.loads(self.settings.read_text())

    def entry(self):
        ours = [e for e in self.data()["hooks"]["PreToolUse"] if e.get("matcher") == "Bash"
                and any("away-merge-guard" in h.get("command", "") for h in e["hooks"])]
        self.assertEqual(len(ours), 1, self.data())
        return ours[0]

    def run_hook(self, command, cwd=None, tool="Bash", raw=None, **env):
        """(exit code, stderr) of the installed hook command for one Bash call, as Claude Code runs it: a shell line,
        the call as JSON on stdin."""
        stdin = raw if raw is not None else json.dumps(
            {"session_id": "s1", "hook_event_name": "PreToolUse", "tool_name": tool,
             "tool_input": {"command": command, "description": "x"}, "cwd": str(cwd or self.checkout)})
        e = clean_env(**{**testhome.env_for(self.home), **self.gh_env(**env)})
        r = subprocess.run(["bash", "-c", self.entry()["hooks"][0]["command"]], input=stdin, capture_output=True,
                           text=True, cwd=str(cwd or self.checkout), env=e, timeout=120)
        return r.returncode, r.stderr

    def verdict(self, command, **kw):
        code, err = self.run_hook(command, **kw)
        self.assertIn(code, (0, 2), err)
        return "ok" if code == 0 else "refused"

    def refused(self, cmds):
        return [c for c in cmds if self.verdict(c) != "refused"]

    # --- installing ---------------------------------------------------------------------------------------------

    def test_the_hook_replaces_the_blanket_merge_rule_and_pushes_stay_denied(self):
        self.install()
        deny = self.data()["permissions"]["deny"]
        self.assertNotIn("Bash(gh pr merge:*)", deny)
        for rule in ("Bash(git push origin main:*)", "Bash(git push origin HEAD:main:*)",
                     "Bash(git push origin HEAD:refs/heads/main:*)"):
            self.assertIn(rule, deny)
        e = self.entry()
        self.assertEqual(e["onFailure"], "block")  # a hook that fails or times out blocks (n1)
        self.assertIn(str(GUARD), e["hooks"][0]["command"])
        self.assertTrue(e["hooks"][0]["command"].endswith("|| exit 2"))  # a guard that cannot start blocks too
        self.assertGreater(e["hooks"][0]["timeout"], 90)  # above the guard's own deadline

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

    def test_an_older_install_is_brought_up_to_date(self):
        rec = self.pkg.away_denies_record(self.checkout)
        rec.parent.mkdir(parents=True, exist_ok=True)
        old = ["Bash(gh pr merge:*)", "Bash(git push origin main:*)", "Bash(git push origin HEAD:main:*)",
               "Bash(git push origin HEAD:refs/heads/main:*)"]
        cmd = self.a.away_guard_command()
        rec.write_text(json.dumps({"added": old, "hooks": [cmd, "/moved/away-merge-guard.py || exit 2"],
                                   "created_file": True, "created_permissions": True, "created_deny": True,
                                   "created_hooks": True, "created_pretooluse": True}))
        self.settings.parent.mkdir(parents=True)
        self.settings.write_text(json.dumps({"permissions": {"deny": old}, "hooks": {"PreToolUse": [
            {"matcher": "Bash", "hooks": [{"type": "command", "command": cmd}]},  # round 0's shape: no onFailure
            {"matcher": "Bash", "hooks": [{"type": "command", "command": "/moved/away-merge-guard.py || exit 2"}]}]}}))
        self.assertTrue(self.install())
        self.assertNotIn("Bash(gh pr merge:*)", self.data()["permissions"]["deny"])
        self.assertEqual(self.data()["hooks"]["PreToolUse"], [self.entry()])
        self.assertEqual(self.entry()["onFailure"], "block")
        self.assertEqual(self.verdict(merge("7")), "ok")
        self.a.remove_away_denies(self.checkout)
        self.assertFalse(self.settings.exists())

    # --- queued work merges --------------------------------------------------------------------------------------

    def test_a_queued_lanes_pr_into_its_target_is_allowed(self):
        self.install()
        for cmd in (merge("7"), merge("11"), merge("7", "2>&1"), merge("7", "-d") + "  # queued lane",
                    merge("7") + ";", f"gh pr merge 7 --merge --match-head-commit={H['7']}",
                    f"gh -R o/shop pr merge 7 --match-head-commit {H['7']}", f"cd {self.other} && {merge('7')}",
                    f"cd ../other && {merge('7')}"):
            self.assertEqual(self.verdict(cmd), "ok", cmd)
        calls = self.gh_calls()
        self.assertEqual(calls[0]["argv"][:3], ["pr", "view", "7"])
        self.assertEqual(calls[0]["cwd"], str(self.checkout))
        self.assertIn(["-R", "o/shop"], [c["argv"][-2:] for c in calls])
        self.assertEqual(calls[-1]["cwd"], str(self.other))

    # --- ratchet work is refused ---------------------------------------------------------------------------------

    def test_a_pr_into_an_away_branch_is_refused(self):
        self.install()
        code, err = self.run_hook(merge("8"))
        self.assertEqual(code, 2)
        self.assertIn("away/2026-11-30", err)
        self.assertIn("away-merge", err)

    def test_the_summary_pr_is_refused(self):
        self.install()
        code, err = self.run_hook(merge("9"))
        self.assertEqual(code, 2)
        self.assertIn("summary PR", err)
        self.assertIn("owner", err)

    def test_a_build_lanes_pr_into_main_is_refused_by_its_ancestry(self):  # B1
        self.install()
        code, err = self.run_hook(merge("13"))
        self.assertEqual(code, 2)
        self.assertIn("carries commits of away/2026-11-30", err)

    def test_a_ratchet_item_cut_from_main_is_refused_by_its_entry(self):  # B1: a maintenance item
        self.install()
        code, err = self.run_hook(merge("14"))
        self.assertEqual(code, 2)
        self.assertIn("away entry", err)
        self.assertIn("away-merge --maintenance", err)

    def test_after_an_adoption_queued_work_still_merges(self):
        m = model()
        m["compare"][f"{AWAY}...{H['7']}"] = {"merge_base_commit": {"sha": AWAY}}  # main took the away branch in
        m["compare"][f"main...{AWAY}"] = {"status": "behind"}
        self.set_model(m)
        self.install()
        self.assertEqual(self.verdict(merge("7")), "ok")

    def test_the_head_must_be_pinned_to_what_gh_reports(self):
        self.install()
        self.assertEqual(self.refused(["gh pr merge 7 --merge", merge("7").replace(H["7"], "b" * 40),
                                       merge("7").replace(H["7"], H["7"][:12])]), [])

    def test_an_unknown_or_unreadable_pr_is_refused(self):
        self.install()
        for n in ("404", "10", "12", "15"):  # gh fails; no JSON; an empty base; no compare answer
            code, err = self.run_hook(merge(n))
            self.assertEqual(code, 2, n)
            self.assertIn("cannot tell", err, n)
        for refs in ("garbage", [{"ref": "refs/heads/away/x"}], [{"ref": "refs/heads/away/x", "object": {"sha": AWAY}}] * 11):
            m = model()
            m["refs"] = refs
            self.set_model(m)
            self.assertEqual(self.verdict(merge("7")), "refused", str(refs)[:40])

    def test_a_pr_named_by_branch_or_url_or_odd_argv_is_refused_without_asking_gh(self):
        self.install()
        pin = f"--match-head-commit {H['7']}"
        self.assertEqual(self.refused([
            f"gh pr merge user/rat-9 {pin}", f"gh pr merge https://github.com/o/shop/pull/7 {pin}", f"gh pr merge {pin}",
            f"gh pr merge 7 8 {pin}", f"gh pr merge 7 --frobnicate {pin}", f"gh pr merge '#7' {pin}",
            f'gh pr merge "$N" {pin}', f"gh pr merge 7 {pin} --", "gh pr merge 7 --match-head-commit",
            f"gh pr merge 07 {pin}", f"gh pr merge 7 -mx {pin}", merge("7", "--admin"), merge("7", "--auto"),
            merge("7", "--auto=true"), f"gh pr merge 7 -R 'o/sh op' {pin}"]), [])
        self.assertEqual(self.gh_calls(), [])

    def test_only_a_plain_command_merges(self):  # B2, M1
        self.install()
        o = self.other
        self.assertEqual(self.refused([
            f"gh pr view 8 --json mergeable  # check it's ok\n{merge('8')}  # that's it",
            f"gh pr checks 9 # don't wait\n{merge('9')}\necho done # won't",
            f"{merge('7')} && bd close lc-1", f"timeout 60 {merge('7')}", f"GH_REPO=o/shop {merge('9')}",
            f"export GH_REPO=o/shop; {merge('9')}", f"cd {o} && GH_REPO=o/shop {merge('9')}",
            f"cd {o} && env --chdir={self.checkout} {merge('9')}", f"X='m -R o/shop'; cd {o}; {merge('9')} -b $X",
            f"cd {o} && {merge('9')} -b {{x,-Ro/shop}}", f"cd {o} | true; {merge('9')}", f"cd {o} & {merge('7')}",
            f"false && cd {o}; {merge('7')}", f"(cd {o}) && {merge('7')}", f"gh pr edit 7 --base away/2026-11-30 && {merge('7')}",
            f'cd "$SOMEWHERE" && {merge("7")}', f"cd - && {merge('7')}", f"cd {o} || {merge('7')}", f"({merge('7')})",
            f"{merge('7')}\n{merge('7')}", f"nohup {merge('7')}", f"/usr/bin/env {merge('7')}",
            f"gh pr comment 7 --body-file - <<'EOF'\nit's fine\nEOF\n{merge('8')}"]), [])

    def test_a_merge_hidden_from_the_reader_is_refused(self):  # M2
        self.install()
        self.assertEqual(self.refused([
            f"bash -c '{merge('7')}'", f'sh -c "{merge("7")}"', "echo $(gh pr merge 7)", "echo `gh pr merge 7`",
            "eval gh pr merge 7", "echo 7 | xargs gh pr merge", "echo 'pr merge 8' | xargs gh", "cat <(gh pr merge 7)",
            "gh api -X PUT repos/o/shop/pulls/7/merge", "gh api repos/o/shop/merges -f base=main -f head=away/2026-11-30",
            "gh api graphql -f query='mutation { mergeBranch(input: {}) { clientMutationId } }'",
            "gh api graphql -f query='mutation { enqueuePullRequest(input: {}) { clientMutationId } }'",
            "gh api graphql -f query='mutation { mergePullRequest(input: {}) { clientMutationId } }'",
            "V='pr merge 8'; gh $V", 'a=(pr merge 8); gh "${a[@]}"', "P=repos/o/shop/pulls/8; gh api -X PUT $P/merge",
            "gh pr mer''ge 8", "g''h pr merge 8", "gh pr mer\\\nge 8", "gh alias set m 'pr merge'",
            "echo 'unterminated gh pr merge 7", "watch gh pr merge 7", "GH=gh; $GH pr merge 7", "GH=gh; ${GH} pr merge 7",
            "python3 -c \"import os; os.system('gh pr merge 8')\"", "$'\\x67h' pr merge 8", "ssh box gh pr merge 8",
            "env -S 'gh pr merge 8'", "x" * 100000 + " && gh pr merge 8"]), [])

    def test_everything_else_runs_without_asking_gh(self):
        self.install()
        for cmd in ("git status", "git merge origin/main", "git merge --ff-only origin/main", "gh pr view 7 --json mergeable",
                    "gh pr comment 7 --body 'Review: passed abc, ready to merge'", "gh pr create --draft --title 'merge x'",
                    "/opt/lc/core/scripts/away-merge --project shop --pr 8 --item 'x'",
                    "/opt/lc/core/scripts/away-merge --maintenance --project shop --pr 7 --item 'docs'",
                    "gh pr edit 7 --base main", "gh pr list --search 'is:merged'", "ls && git log --merges",
                    "git commit -m 'merge notes for gh'", "bd close lc-1 --reason 'merged after gh checks'",
                    "git rev-parse $(git merge-base HEAD origin/main)", "echo 'gh pr merge 5'", "bd dolt push",
                    "git -C ../shop-beads push"):
            self.assertEqual(self.verdict(cmd), "ok", cmd)
        self.assertEqual(self.gh_calls(), [])

    def test_other_tools_and_odd_input(self):
        self.install()
        self.assertEqual(self.verdict("gh pr merge 8", tool="Read"), "ok")
        self.assertEqual(self.verdict(None), "ok")  # no command: nothing runs
        for raw in ("{not json", "{}", "[]", '{"tool_name": 5}'):  # not a hook call: refused (n1)
            self.assertEqual(self.run_hook("", raw=raw)[0], 2, raw)

    def test_the_entry_headings_it_looks_for_are_away_merges(self):
        sys.path.insert(0, str(ROOT / "core"))
        import improve
        spec = importlib.util.spec_from_file_location("away_merge_guard", GUARD)
        g = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(g)
        self.assertTrue(set(g.ENTRY_MARKS) <= set(improve.ENTRY_HEADINGS))


class GuardDeadlineTests(GuardHarness):
    def test_a_gh_that_hangs_is_killed_and_the_merge_refused(self):  # n1: its own deadline, children included
        spec = importlib.util.spec_from_file_location("away_merge_guard", GUARD)
        g = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(g)
        hang = self.bin / "gh"
        hang.write_text("#!/bin/sh\nsleep 60 &\nsleep 60\n")
        old = os.environ["PATH"]
        os.environ["PATH"] = f"{self.bin}:{old}"
        try:
            t = time.monotonic()
            with self.assertRaises(g.Refuse):
                g.Gh(time.monotonic() + 3)(["pr", "view", "7"], None)
            self.assertLess(time.monotonic() - t, 15)
            with self.assertRaises(g.Refuse):
                g.Gh(time.monotonic())(["pr", "view", "7"], None)  # no time left: refused without running gh
        finally:
            os.environ["PATH"] = old


if __name__ == "__main__":
    unittest.main()
