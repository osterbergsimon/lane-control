# Orchestrators

What starts, runs and connects the agents. One orchestrator: native Orca. The others were deleted on 2026-12-03; git
history keeps them (last in main at fefffa6). What does not depend on the orchestrator is in `../core/`.

| Orchestrator | What it is | Status |
|---|---|---|
| `native-orca` | Orca worktrees and Orca's own orchestration (run, task, worker) | in use |

`native-orca/` holds its `record.md` (status, owner decisions, history, trial results), `setup.md`, `remote.md` (a
box), the night manager, personas, skills, templates, scripts, and the module project-setup loads (`adapter.py`).

## What lane-control writes into a project
Generated coordination goes to its own file, never into the text the project's people write (coordinator's call
2026-11-20; the owner may change it):
- `AGENTS.lane-control.md` at the repo root holds every generated section: lane-control's own section and the
  native-orca section, each between its comment markers. The onboarding lane writes them with `native-orca/adapter.py
  sections` (EASE-5); project-setup brings an onboarded project's up to date. Nobody edits it by hand.
- `AGENTS.md` gets exactly one pointer line to that file (it ends `<!-- lane-control:pointer -->`) and nothing else;
  the project's own rules stay there, untouched. A symlinked AGENTS.md gets the line in its target.
- A re-run replaces each marked section in place and never adds a second block or a second pointer.
- A generated section still in AGENTS.md (from before this file) is moved out on the next run, on the owner's yes in
  project-setup; hand-written text around it stays as it was.
- Markers that do not pair, or two pointer lines, stop the run: fix them by hand, nothing is guessed.
- A replaced or moved section that differs from what this lane-control writes (an older version or a hand edit) is
  named: project-setup says where its old text is (`git show <commit>:<file>`).

The one implementation is `core/agentsdoc.py`, used by `core/scripts/project-setup` and `native-orca/adapter.py`.

## Trials
`checklist.md`: the points a trial or retest records (of an agent harness, or of native Orca after an upgrade), and the
result format.
