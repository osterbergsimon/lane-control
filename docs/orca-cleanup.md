# Lane cleanup through Orca's own "merged" rule

What lane-control does at lane close, and why it hand-rolls almost nothing. Findings are from Orca 1.4.268's own CLI
help, its bundled `orca-cli` skill and its shipped code, read-only; nothing in Orca's settings or files was touched.

## What Orca's workspace cleanup is

- `orca-ide workspace cleanup preview --json` shows, for every workspace, what the rules would do now and why the rest
  stay (`rows[].evaluation`: `action` and `cause` or `reason`). It removes nothing. `cleanup run` removes what the rules
  match and is the owner's; `cleanup report` lists recent runs and `nextRunAt` (null when no rule is on). The rules live
  in Orca's settings, and these commands never change them.
- Five rules, each off by default: merged, unchanged, inactive, finished automation runs, released orchestration
  worker workspaces. Settings -> Workspace Cleanup -> Cleanup rules; the rule lane-control wants is **"Delete merged
  workspaces"** ("The pull request is merged and everything in the workspace is in it"), with "Delete released
  orchestration worker workspaces" recommended beside it. A project can follow the
  global rules ("Use global"), set its own ("Custom") or turn cleanup off ("Off") in its own page in Settings, section
  "Workspace cleanup".
- A scheduled runner applies the rules, and every workspace is checked again right before removal; nothing is forced.

## Rules are per server
From the field report 2026-11-26 (a site running native Orca with paired boxes); not re-run here.
- The rules are a key, `workspaceCleanupPolicy`, in each Orca server's own profile. The desktop and every box have
  their own.
- The CLI offers only `preview`, `run` and `report`: no command reads or sets the rules.
- The app's Settings page is the client's. Switching the window to a paired server does not change it, but
  Settings has a host picker, and with the box chosen the Workspace Cleanup page reads and writes that server's global
  rules (`settings.get` and `settings.update` with `workspaceCleanupPolicy`). Read in Orca 1.4.286's renderer, not run
  against a paired server.
- A project's cleanup setting is kept on its server. "Use global" means that server's global rules, which the owner
  reaches from the desktop through that host picker (read, not run).
- So a new project on a box is unprotected until its own rule is set: the global rules you turned on at the desktop do
  not apply to it. Set the project's own rule ("Custom").
- When the app is only a client of the server that was read, "No rule is on here" (`rules-off`) reports that server,
  not what the app's Settings page shows. The paths to the global rules in this page are for the Orca of the machine
  you sit at, unless Settings' host picker is on the box; for a box's project, use the project's own setting. `project-setup`'s report says so itself
  ([below](#what-lane-control-does)).

## What "merged" means

A workspace has the reason `merged` when either of these holds:

1. **The pull request is merged and contains the workspace's HEAD.** Orca reads the branch's review state from its own
   GitHub cache (written by the app, not read from GitHub at removal time) and compares the PR's head sha with the
   worktree's HEAD. Every lane merge pins `--match-head-commit`, so the merged head is exactly the commit that was
   reviewed and the worktree is on it.
2. **Git proves HEAD is in the default branch** (the base ref, else the repo's default branch) while the branch is
   ahead of it or a merged review exists. Orca checks the commits' content too, so a squash or a rebase merge counts
   as merged even when the PR was never cached. lane-control still merges with `--merge`: a merge commit keeps each
   lane's commits and its head sha is the one reviewed. After a merge commit the worktree is no longer ahead of the
   default branch, so Orca calls it merged only through a merged PR it knows of: the pinned head matches before the
   base branch is fetched, and any merged PR for the branch counts after it. Detection of a merge commit therefore
   depends on Orca's PR cache. When that entry is stale or missing, the row reads `unchanged` or `no-rule-matched`
   even with the merged rule on. Not exercised live here: the preview of a lane merged this way is the check
   (`reason: merged` on its row).

The companion rule **"Delete released orchestration worker workspaces"** ("Workspaces an orchestration worker used,
once the coordinator has released it") is **recommended**: lane-control lanes run as supervised workers. It is not a
second merged rule ([below](#the-released-workers-rule-does-not-wait-for-a-merge)). Turn it on beside the merged rule;
turning it on is the owner's, and lane-control only says so.

A workspace with no commits beyond the default branch is `unchanged`, a different rule, not `merged`.

A lane merged only into a side branch (away-improve's `away/<date>`) is not `merged` until its commits reach the
default branch, so `no-rule-matched` was seen there (field report 2026-11-26). Case 1 above does not fit that: in Orca
1.4.286's source it asks only that a merged PR for the branch hold HEAD, whatever the PR's base. So a lane whose PR
merged into a side branch should read `merged` while Orca's cache holds that PR; the field row probably had no cache
entry for it. Not run: never count on either reading.

## The released-workers rule does not wait for a merge
"Delete released orchestration worker workspaces" does not ask whether the lane merged. From Orca 1.4.274's help and
shipped code, read-only (2026-11-29): it matches a workspace that a worker start created, whose worker is released, and
whose HEAD has **landed**. Any one of these is enough:

1. **In the base.** HEAD has no commits beyond the base, or Git finds its content there already (a squash or a rebase).
   Orca looks at one base: the workspace's own base ref (what it was started from), else the project's base ref, else
   the default branch. It passes over one that is a bare commit id or a branch with the lane's own local name.
2. **In a merged pull request** that holds HEAD, as Orca's PR cache has it.
3. **In the coordinator's branch**, the local branch of the workspace's parent, by the same two tests as the base.

So lanes whose work never reached the main branch can match:
- a lane with no commits of its own (a scout, a reviewer, a lane stopped before its first commit). Seen on 2026-11-29:
  the preview row of such a released lane read `orchestration-worker`;
- a lane resumed in a new worktree made from its own branch on origin, under another local name: that branch is its
  base, so once pushed it has landed (from the source, not run);
- a lane merged only into the side branch it started from, such as away-improve's `away/<date>` (from the source, not
  run).

**The release is not only the coordinator's.** Orca can release a finished worker by itself: its auto-release setting
is on by default, and an accepted `worker_done` then releases the worker about 2 minutes later unless it is kept open
(`worker-start --keep-open`, `worker-keep-open`; a start whose receipt says `keepOpenByDefault` is kept open too).
So do not rely on holding back `worker-release` until after a merge: Orca may have released the worker already.

**What happened on 2026-11-26.** The worktrees of two parked lanes were gone although neither branch was merged;
nothing was lost, both branches were on origin. It was first laid to this rule. It was not this rule: a lane sweep with
`--apply`, run by an automation on that machine, removed both and logged them as `PR-REMOVED` (open pull request,
pushed and clean). Each lane's HEAD was then its open pull request's head, and removing such a lane is what the sweep
is designed to do ([parking](#parking-a-lane-the-branch-on-origin-is-the-lane)). That sweep was an older hand-made
script with the same open-PR rule as lane-control's `lane-sweep --apply`. Nothing we have shows this rule removing an
unmerged lane; what it can match, above, is read from the source. The sweep removes some unmerged lanes and this rule
can match others, so never count on an unmerged lane's worktree.

## `gh pr merge --delete-branch` removes a worktree
A field report (Orca 1.4.268, three times): merging a pull request with `--delete-branch` removed the Orca worktree on
that branch, and `worker-release` then answered `already_released` (it exits 0: treat it as released). The likely cause
is `gh`, not Orca: from `gh` 2.99.0, `--delete-branch` runs `git worktree remove` on another linked worktree that holds
the pull request's head branch, then deletes the branch (cli/cli#14007, read; not reproduced here). Git refuses a
worktree with changes or untracked files, but removes one that has only ignored files besides, and those are lost. So
no Orca setting changes it. lane-control never passes `--delete-branch` to a merge. GitHub's "Automatically delete head
branches" and `git push origin --delete <branch>` delete the branch on origin and touch no worktree (Orca's own cleanup
rules, above, still apply to a merged lane). A standing lane keeps a branch no pull request merges, and ships through
short-lived pull request branches cut from it.

## Parking a lane: the branch on origin is the lane
Parking is stopping a lane without a merge. **The branch on origin is the lane**; its worktree is only a checkout.
Two things can remove it:
- **Orca's cleanup rules**, as above.
- **`lane-sweep --apply`**, by design (owner, 2026-11-19; [reliability, entry 30](../core/reliability.md)): it removes a
  lane whose open pull request holds its HEAD (the PR's head is exactly HEAD) once `git status` is clean, no terminal
  has printed for 30 minutes, no agent runs in it and Orca does not keep it ([a pin, its preview row](#what-lane-control-does)).
  It asks for no release and no merge. It does not look at ignored
  files, so they go with the worktree, and it deletes the local branch (`--delete-branch`); the pull request and the
  branch on origin stay. A path listed in `lane-sweep.hold` is skipped. The sweep automation that machine setup makes
  only reports; a person, or an automation made by hand, runs `--apply`.

So, when you park:
- **Push everything** first, work in progress too. Nothing you need stays uncommitted or in ignored files, which
  never reach origin.
- **Keep the way back**: the branch on origin, its pull request and the issue's Resume note
  ([parking](../core/issues.md#parking)).
- **Resume in a new worktree** made from that branch (`--base-branch origin/<branch>`). Its local branch has another
  name, so the lane pushes with `git push origin HEAD:<branch>`, never forced.

The coordinator's checks and commands are in the `native-orca-lanes` skill, section 7, Parking. A sandboxed lane's
work is in its own clone, not in its Orca worktree: it resumes with `lane-control lane prepare` again.

## What keeps a matched workspace (so it is not removed at once)

`rows[].evaluation.cause` says why. The ones a lane meets: `rules-off` (no rule is on, lane-control's case to report),
`project-off` (cleanup off for that project), `not-removable` (a main workspace or folder project: Orca decides this
before it looks at any rule, so a project with only its main workspace shows nothing about its rules),
`recently-active` (used in the last hour), `agent-running`, `terminal-running`, `uncommitted-changes`,
`unpushed-commits`, `ignored-files` (files such as `.env`; `node_modules` and build output do not count; the setting is
"Keep workspaces with ignored files"), `pinned`. So a lane's worker is released and its reviewer stopped before the rule
can take the worktree. These keep a workspace whichever rule matched it, with one exception: once HEAD has landed (so
for every released-workers match) Orca skips the unpushed-commits check, and the place it landed can be one only this
machine has (the coordinator's local branch, a local base). `ignored-files` keeps one only while "Keep workspaces with
ignored files" is on (Orca's default). A merged branch is deleted with its workspace. For an unmerged lane count only
on the branch on origin.

## What lane-control does

- **project-setup**, **machine-setup** and **`lane-control doctor`** read the preview. When no rule is on (`rules-off`)
  or the project has cleanup off (`project-off`), they say so in one line that names both rules and the path in Orca's
  Settings. They report only, never change Orca's settings, and an Orca without the command or a failing CLI is a
  `skipped` line (doctor then says nothing). The preview cannot say which rule is on, so a project shown as "on" is told
  to check that "Delete merged workspaces" is one of them.
- **`lane-sweep --apply`**, the owner's fallback, removes a lane, merged or open-PR, only when no rule of Orca's cleanup
  took it and nothing else of Orca's keeps it: the worktree is not pinned, and its preview row has no `reason` and the
  cause `rules-off`, `project-off` or `no-rule-matched`. Otherwise, and when the preview cannot be read or has no row,
  the lane is kept (`MERGED-KEEP` or `PR-KEEP`, with Orca's reason and cause). A merged lane a rule took is not a finding, since Orca removes it, unless a pin or
  ignored files keep it. The preview names a pin only while cleanup has a rule on, so the sweep also reads it from
  `worktree list`; it names ignored files only on a row a rule took, so otherwise they go with the worktree (read from
  Orca v1.4.286's evaluation source, not run). Its own checks (pull request read live with gh, clean, quiet, no agent)
  stay.
- **On a box**, `project-setup`, `machine-setup` and `lane-control doctor` run on the box and read the box's own
  preview. Each of `project-setup`'s and `machine-setup`'s cleanup lines (and doctor's "off" line) names that server
  ("the Orca server on the box `<name>`", the box's host name). Where a rule is to be turned on, it names the
  project's own page in Settings, section "Workspace cleanup" -> "Custom", with that rule on, in place of the global
  Settings paths. (Labels from Orca 1.4.274's shipped code, read-only.) `project-setup` knows a box by `box` (kept by
  a run with a host) or `paired_environment` in the project's settings store; a box set up with `--no-desktop-lanes`
  before the store kept `box` is known after one more full run with the host (`--refresh` does not read the preview or
  keep `box`). `machine-setup` and doctor, which are about the machine, know a box by its `~/.orca-remote` folder,
  where a box's Orca server runs from.
- With the rules on they report the recommended released-workers rule in its own line (`orca cleanup workers`):
  `exists` when a row's reason is `orchestration-worker` (a rule that matched it, so it is on), and otherwise `check`:
  "cannot tell; turn it on at Settings -> Workspace Cleanup -> Cleanup rules -> 'Delete released orchestration worker
  workspaces'". Nothing read-only says more: the preview and `report` name only the rule that matched a row (merged
  first, so a released worker that also merged reads `merged`), a project with no released worker shows no row for this
  rule, and neither `orca-ide agent-context` nor any other command prints Orca's settings. (Orca 1.4.268's CLI help and
  shipped code, read-only.)
- **project-setup** also turns on GitHub's "Automatically delete head branches" (`delete_branch_on_merge`) on the
  owner's yes in a terminal, where it is marked recommended and Enter means yes (`[Y/n]`; Enter, y or yes turns
  it on, anything else leaves it off); without a terminal it says so ("recommended") and a re-run says `exists`.
- **The coordinator's lane close** (`native-orca-lanes`, section 7): merge on the owner's word with `--merge
  --match-head-commit <full head sha>`, then `bd close` and `bd dolt push`. The merged rule removes the worktree. The
  trigger for the manual route is the lane's own preview row, not the rule: a row with a reason is left to Orca; one
  with no reason and cause `rules-off`, `project-off` or `no-rule-matched` is closed by hand. First `git -C <W> status --porcelain --ignored`
  (only known build output and the `.beads` link: `worktree rm` removes ignored files such as `.env` without
  `--force`), `git fetch origin` and `git -C <W> merge-base --is-ancestor HEAD origin/<base>`; then `orca-ide terminal
  close --worktree path:<W> --all --json` and `orca-ide worktree rm --worktree path:<W> --delete-branch --json`,
  without `--force`; a dirty worktree stops it and the owner is asked. (Run once on a
  real lane: the terminal close returned ok, `worktree rm --delete-branch` removed the worktree and the merged local
  branch, and GitHub's setting removes the remote one.)

Only the project's own repo is covered by the setup report and the GitHub step; a repo attached with `--with` is not
(follow-up lc-rq7).
