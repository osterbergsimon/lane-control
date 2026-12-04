# lane-control: agent rules

Scripts, personas, skills and written doctrine for running software projects with coding agents (README.md).
Shared doctrine and scripts are in `core/` (`roles.md`, `model-routing.md`, `issues.md`, `reliability.md`,
`machine.md`, `core/scripts/`). One orchestrator: native Orca, in `orchestrators/native-orca/` (record, setup,
scripts, personas, skills, templates). Every file in `scripts/` is a link kept at an old path (`core/README.md`). Scripts find the repo root by `.lane-control-root`.

## Checks
- The suite (about 3000 tests in 46 files, stubs for Orca, the agents and a gateway in `tests/stubs/`) is not fast: about 20 minutes
  one file after another, so run it through `~/.agents/bin/lane-heavy` in the background and read only the summary.
  `python3 tests/run.py` is the way: each `tests/test_*.py` file in its own process, `-j N` at a time (default: the
  cpu count, at most 8), one line per file and the tail of a failing one, exit 1 on any failure; `--files test_a
  test_b` runs only those; `--log-dir DIR` keeps each file's whole output. The serial `python3 -m unittest discover -s
  tests` runs the same tests and is the reference (the runner must agree with it). While you work, run the files you
  touch; the whole suite must pass before your first report, after the last merge of main (a review-fix round is below).
- A review-fix round runs only the test files the fix touches and `tests/test_content.py`
  (`python3 tests/run.py --files test_x test_content`); CI on the PR runs everything and is the full gate before merge.
- The real-home guard (`tests/testhome.py`, below) runs once around a `tests/run.py` run, and in the serial run as
  `tests/test_zz_real_home.py`; a file run alone checks at its own exit.
- `sh -n` / `bash -n` on every shell script you change.
- Where pipefail is set, never pipe into a reader that stops early, such as `head` (it can exit 141 by timing): use
  one that consumes all its input (`sed -n 1p`, `awk 'NR==1'`) or a limit on a command that is not reading a pipe
  (`git log -1`, `grep -m1 PATTERN FILE`). `tests/test_content.py` checks pipes into `head` only.
- Never run `tests/test-orca-host-install.sh` unless the issue says so: it wipes a real host user's Orca. Say in your
  report that you did not.

## Rules
- Work WITH Orca, not against it: a layer on top, never a parallel system (owner 2026-12-03). Where Orca has a
  feature for the job, use it rather than building our own.
- The repo is **public**. No hostnames, IPs, keys, tokens, usernames of real machines or private paths in anything
  you commit; examples use `user@host`, `trial-vps`, `~/code/<project>`.
- Never edit files outside this repo. Tests write only to their own temp dirs: each `tests/test_*.py` imports
  `testhome` first (temp `HOME` and `XDG_*`), takes its own with `testhome.env_for(<temp dir>)`, and never runs a child
  without `HOME` (it falls back to the real one). The suite fails when the real lane-control folders, `~/.agents` or
  the top of a watched package cache change while it runs (`tests/testhome.py` lists them). `LANE_TEST_HOME_GUARD=warn`
  is only for the machine's own writes on a busy machine, after reading each path; CI ignores it.
- Scripts never run agents as root, never copy credentials (`auth.json`, `.credentials.json`, tokens) by hand, and
  never start privileged containers.
- Beads (`bd`, prefix `lc`) lives in `~/code/lane-control-beads`; `.beads` here is a gitignored symlink. Never commit
  `.beads`, never install bd git hooks.
- Commits use the owner's git identity, no tool or AI attribution (no `Co-Authored-By`). No force-push, no
  `git stash`, never switch branches in a shared checkout.
- Personas and skills are prompts for other agents: keep them short, concrete and in plain words; a change to one
  needs a matching check in `tests/test_content.py` when it adds a rule.
- Doctrine files record decisions the owner approved; change one only when the issue says so.
