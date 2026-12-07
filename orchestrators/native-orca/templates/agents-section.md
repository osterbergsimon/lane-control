<!-- orchestrator: native-orca -->
## Orchestration: native Orca

Agents in this repo are run by Orca's own orchestration (`orca-ide orchestration`; plain `orca` on some hosts).

Coordinator:
- Plan the work as a run with tasks (`run-create`, `task-create`, with dependencies), then start every ready task
  yourself: a run never schedules work on its own.
- Start each worker with `worker-start`, one task per worker, each in its own worktree and branch, briefed by the task
  and this file. Never let a worker work in the main checkout. Before a brief, search the lessons store for the lane's
  area (`lane-control lessons search <words>`) and paste in the few notes that apply (exit 3: no store, skip it).
- Talk with `send`, `ask` and `reply`; read with `check` when a message wakes you. A worker's report arrives as a
  one-line prompt to run `check`. If a reply seems lost, ask the worker to run `check`.
- A worker starts its own worker only when its task asks; Orca's nested worker depth (default 4) caps it.
- Release a worker as soon as its report is in and its work is pushed; a fix or review round gets a fresh worker.
  Merge only on the owner's word.
- At every lane's close, a deviation, `agents-md` line or review finding that would help another project becomes one
  short note, written by you (`lane-control lessons add`), never by a worker. No store on this machine (exit 3): send
  the lesson to the machine coordinator.
- Before any edit or state-changing command, write one line naming whom it is for: `LANE: <KEY>-<n>` for the lane
  you act for, or `DOCTRINE: <why>` for one of the three exceptions below. The three exceptions, and no others:
  1. Merging on the owner's word; 2. Closing lanes (workers, reviewers, merged worktrees; `worker-abandon` only on
  the owner's word); 3. Your own records (beads memories, lesson notes, issue notes, messages).
- Reading, searching, checking and waiting are yours: use built-in subagents, and run tests or CI waits in the
  background (it wakes you; never a sleep or poll loop). Your subagents never edit, commit or merge.

Worker:
- Work only in your own worktree and branch. Report once at the end with `reply` (or `send`): branch, PR, gates run,
  deviations, issues filed.

Heavy work: every build and full test suite runs through `~/.agents/bin/lane-heavy <command>`, one machine-wide gate
for every project and lane; before opening a worker, `~/.agents/bin/lane-room` must exit 0.

Handovers: the latest is the beads memory `handover-latest` (`bd recall handover-latest`); refresh it at every
natural stop. After a switch from another orchestrator, its last dated handover memory holds what was carried over.
<!-- /orchestrator: native-orca -->
