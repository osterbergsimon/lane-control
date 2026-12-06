# Coordinator reliability log

Failures of coordinators (long-lived agent main tasks directing worker lanes), each with the durable fix and how to reuse it. Newest last. Add an entry for every failure that leads to a durable fix.
An entry that came from one orchestrator says so on an `Orchestrator:` line under its heading; entries without one apply to all. Rove and the other parked orchestrators were deleted on 2026-12-03: their entries stay as history, and the files they name are in git history (last in main at fefffa6).

## 1. Read usage, never assume it is unknowable
- **Failure:** a coordinator told a peer that weekly usage could not be read, and kept working at 95-98 % of the weekly limit, past the owner's ceiling.
- **Fix:** for each metered budget, a usage feed (a file or command giving the weekly and window fractions) and a ceiling the owner sets per week. Thresholds are the ceiling minus the machine's configured margins, set in its config: a pressure notice, then no new work, WIP+handover, stop all (`model-routing.md`).
- **Reuse:** read feed and ceiling before every launch on a metered budget. Share a "PRESSURE on/off" signal between coordinators. Budgets with no feed are managed by caps and by the owner's reports.

## 2. Never let a worker report sit unhandled
Orchestrator: Rove
- **Failure:** a worker reported while the coordinator session had crashed; the report was never read.
- **Fix:** a hook in the coordinator's checkout only (`UserPromptSubmit` and `SessionStart`) injects `rove api context --text` into every turn: finished, stuck and unknown tasks and open decision gates.
- **Reuse:** Rove's coordinator settings template (git history). Keep it out of committed settings so workers do not pay for it. On every report: verify the claims, decide, follow up, record the outcome on the issue.

## 3. Owner decisions as gates, not chat lines
Orchestrator: Rove
- **Failure:** decisions drowned in long status output.
- **Fix:** `rove api gate-raise --task-id <main> --question ... --option k=label --recommend k`. The answer returns as a gate-answered message. Every reply with pending gates starts with a "Decisions for you" block.
- **Reuse:** as written.

## 4. Verify worker claims mechanically; review by risk, not by model
- **Failure:** worker-reported numbers were taken on trust; a check was skipped on a code PR; a "regression test" passed on main too, so it proved nothing; a cheap-tier worker added a normative spec rule unasked.
- **Fixes:**
  - The coordinator reruns the gates itself; deterministic checks cost CPU, not tokens.
  - Review tiers by what a PR touches: A docs/tests, gates only; B code, plus an independent review by the standard tier of the diff and the issue only; C paths where a mistake really hurts (for example secrets, auth, data loss, hostile input, sandbox and host settings), plus an independent deep-tier review.
  - Spec changes go to the owner.
  - Recurring review findings become CI checks.
- **Evidence:** a deep-tier review found silent content loss in a crash "fix" that all tests passed; the recheck found a second instance.
- **Reuse:** the "Review tiers" and gate "Scope" paragraphs in AGENTS.md.

## 5. Third-party engine lanes
- **Model:** the launch verb may refuse a model flag for the engine, and the engine's own flag may be ignored by its TUI. Set the model in the project's engine config. A per-lane override goes in a gitignored config that loads after the root file.
- **Permissions:** launch with the engine's auto-approve command, or the worker stalls on permission prompts.
- **First prompt:** it often sits unsubmitted although `send` reports delivered. Check the engine's session list in the worktree and the issue claim; nudge once.
- **Config format:** a new engine version may silently ignore a config in the wrong shape. Verify every config change with the engine's config dump.
- **Privacy:** third-party lanes see everything they read. Keep them code-only, with no private data links. The init script fails closed: it links only when the task lookup succeeds and the one vendor in the reply is on the project's first-party list.

## 6. Survive a coordinator crash
Orchestrator: Rove
- All rules live in AGENTS.md and beads memories, not in the session.
- The `SessionStart` hook re-injects state; a `handover-latest` memory holds the last handover.
- A routine aimed at a dead tab does nothing: night routines revive the tab first (`rove api tab-revive`).

## 7. The agent harness itself
Orchestrator: Rove
- **Auto mode:** it blocks a coordinator from editing its own permission settings ("self-modification") and from launching auto-approving agents. The owner installs the project allow rules for `rove api add` once.
- **MCP servers and connectors:** turn off those a project does not need in the project settings; every tool schema costs context.

## 8. Verify reviewers too, and rerun every workspace
- **Reviewers can be wrong:** a deep-tier review claimed two code paths failed unsafely on main. The worker disputed it; the coordinator read the code: the worker was right. The real, older risk was filed as its own issue instead of blocking the PR. A reviewer's premise is a claim like any other.
- **Worker gate claims miss workspaces:** a worker reported "format green" but had run it in the root workspace only; a second workspace failed. The coordinator's rerun covers every workspace (AGENTS.md lists them); one script runs them all.

## 9. Lessons from the first fleet
Orchestrator: Rove
- **Third-party first prompt lost on spawn, every time:** 11 of 11 spawns sat on an empty start screen. After spawn, wait ~25 s and resend the full brief with `--prompt-file` if no work shows.
- **Worker report silently lost to shell quoting:** a worker used `rove api send --prompt "...(...)..."`; the shell failed on the parenthesis and the coordinator saw nothing while the PR sat ready. Worker rule: always `--prompt-file - <<'EOF'` and check `"delivered":true`. Coordinator: sweep `context` for PRs with passing CI and no report.
- **Renaming a branch with an open PR closes the PR's link:** GitHub cannot retarget a PR's head branch. Rename only before the first push.
- **CI runner drift:** a floating runner image moved to a new OS release and a system library started reporting file types differently, failing every PR. Pin runner versions; treat a sudden repo-wide red as environment drift first.
- **Root-owned caches block worktree deletion:** a dev container running as root leaves root-owned files, so branch deletion, `git worktree remove` and `rove api delete` fail. Run containers as the invoking user, or clear with a throwaway container.
- **Review catches what green CI doesn't:** a cheap-tier file-type sniffing fix passed CI but would have reclassified every office file as a plain archive (the override fired on any non-matching verdict). Read every production diff and ask "what else matches this condition?"

## 10. Lessons from a second fleet
Orchestrator: Rove
- **A worker's screenshot script rebooted the owner's desktop.** It signed in to a dev backend and clicked a button whose route ran the host's reboot as the desktop user, which the OS allowed without a prompt. Fixes: a worker rule (never call host-acting routes on a real backend; stub them in the browser test tool) and a product guard (host control off by default on desktops and in containers). Any app that can act on its host is a hazard when it runs on the coordinator's machine: list those routes in the worker rules.
- **A broad `pkill -f` killed the owner's live dev server.** Workers stop only processes they started, by the PID saved at start; never by pattern or a looked-up PID. Give the owner's stack reserved ports.
- **Verify in the real deployment artifact, not only in CI.** A command passed every test in the dev environment but failed in the published image, where the package was an editable install pointing at a deleted path. Run the command once inside the published image; add a CI smoke step for it.
- **Real hardware finds what CI can't.** First boot on a small device found a service ordering cycle and a browser GPU-path crash that CI-green PRs had hidden. Read the journal and crash dumps before guessing; take the owner's hardware observations seriously.
- **Unit tests that mock a library hide upgrade breakage.** A major bump changed a default export into a module object, so a widget's mount threw and skipped its parent's mounted hook. Keep one test that imports the real library; make optional widgets fail safe; check the browser console early.
- **First-prompt detection by screen text is unreliable.** Rule: wait ~20 s, then always send a one-line "Start now on the brief above." It is harmless if the worker already runs.
- **Crash recovery:** a reboot kills every engine. `tab-revive --restart-exited` brings third-party engines back with no memory: resend the brief plus a "where you left off" note from `git log`/`git status`. `send --respawn` resumes a conversation but can drop the prompt; resend once the tab is alive. Session-bound background jobs (dev servers) die too; the owner must approve persistent user services if those should survive.
- **Merges in a row conflict.** Two PRs touching the same files: send the second back with the exact files and the behaviour from both sides to keep. When a PR's CI ran before other merges, have the worker merge the base branch and rerun the gates (dependency bumps especially).

## 11. Coordinator-only hooks leak into worker worktrees
Orchestrator: Rove
- **Failure:** the inbox hook in the main checkout's local settings also fired in every worker session (the harness applies the main checkout's local settings to its git worktrees). Workers received the coordinator's task list and owner decisions.
- **Fix:** guard the hook with the coordinator's own task id: `[ "${ROVE_TASK_ID:-}" = "<id>" ] || exit 0; ...` (in the template).
- **Reuse:** guard any coordinator-only hook the same way.

## 12. A web inbox that fails on decision gates
Orchestrator: Rove
- **Failure:** every gate errored in the inbox UI while other items rendered (reported upstream).
- **Workaround:** until fixed, put every decision in the chat reply as well as in the gate, and call `rove api gate-answer` yourself when the owner answers in chat.

## 13. Browser tools on unusual OSes
- **Failure:** designers could not start the browser-automation MCP: it defaulted to a browser channel the OS does not have, and parallel sessions would have shared one browser profile.
- **Fix:** in the harness env settings, point it at an installed browser binary, run headless (no windows on the owner's desktop) and isolated (a profile per session). Sessions pick it up only after a restart.
- **Reuse:** test a browser tool once from a fresh session before briefing designers on it. See `machine.md`.

## 14. Briefs must keep workers out of every main checkout
- **Failure:** a brief told a worker to commit a script into another repo's checkout. The worker switched that main checkout to its branch, and the owning coordinator's next commit swept up the worker's uncommitted edits. Separately, a review agent briefly detached a project's main checkout. Nothing was lost, but both collided with a coordinator's working tree.
- **Fix:** every brief that touches another repo says "use your own worktree: `git -C <repo> worktree add <dir> <branch>`; never edit or check out anything in a main checkout". Every review brief says "inspect branches with `git diff origin/...`, or in a scratch worktree; never switch the main checkout".

## 15. A merge script must stop all follow-up steps when the merge fails
- **Failure:** a coordinator ran `set -e; ...; git merge ... && git push ...` and then, on separate lines, closed the issue, appended the ledger row, deleted the worker task and resumed another lane. The merge conflicted, and `set -e` does not stop on a failure inside an `&&` list, so every follow-up ran anyway: issue closed and task deleted before anything merged (the branch was pushed, so nothing was lost).
- **Fix:** chain the whole sequence with `&&`, or test the merge result explicitly (`if git merge ...; then ...; fi`), and run follow-up steps only after the push succeeded and `gh pr view <n> --json state` says MERGED.

## 16. Deleting a finished task: remove its private-data links first, by literal path
Orchestrator: Rove
- **Failure:** `rove api delete` refuses a worktree with gitignored content (`DIRTY_WORKTREE`): private-data symlinks the init script adds to every task, a cache directory. An `rm "$d/$l"` loop to clear them was blocked by the harness safety check (an unbounded variable could expand to `/`).
- **Fix:** after the merge, `ls -la <worktree> | grep -- '->'`, then `rm` each link by its literal absolute path (never `-r`, never a bare variable; `"${d:?}/..."` if a variable is unavoidable), delete caches by literal path, then `rove api delete`. Better: have the init script record what it links, so a cleanup can undo exactly that.

## 17. Night caps can OOM a workspace test run
- **Failure:** a project's night profile ran the whole workspace's tests with many threads in the same memory-capped scope as day. The scope was OOM-killed: exit 143 with an empty log, which looks like a hang or a crash, not a test failure.
- **Fix:** rerun with day caps before judging a branch; a gate script logs the exit code per step so a 143 is visible at once. Set night caps with the memory scope in mind (`machine.md`).

## 18. A lane on a common dev port kills someone else's server
- **Failure:** a lane started its dev server on the framework's default port with a strict-port flag, the port the owner's own dev server held. It read the listener's pid from `ss` and killed it, twice; its screenshots may have shown the other app.
- **Fix:** lanes take a free or per-worktree port, never a framework default, and kill only PIDs they started (`$!`), never a pid read off a port or matched by name. Reserve ports for the owner's stack.

## 19. Decision dialogs get overwritten by lane messages
Orchestrator: Rove
- **Failure:** several times an interactive question dialog came back with a lane's report text in place of the owner's answer. A report delivered while the dialog was open took the answer slot, so the dialog recorded no real answer.
- **Fix:** never act on a dialog answer that is not one of its options or the owner's own words. While lanes are active, put owner decisions in Rove gates (`gate-raise`; answers come back as a gate-answered message) and list them in chat as well. Use the dialog only when no lane is likely to report.

## 20. `pkill -f <pattern>` kills your own shell
- **Failure:** a coordinator ran `pkill -f '<script path>'` in a compound command whose own command line contained that pattern. It killed its own shell (exit 144), and the stale process kept running.
- **Fix:** stop your own processes by PID (`pgrep` first, check `/proc/<pid>/cwd`, then `kill <pid>` and its children). Never use `pkill -f` with a pattern that also appears in the command you are running.

## 21. The usage feed interleaves stale samples
- **Failure:** every session's status line appends to the usage history, and an idle session keeps logging its last-known values. The last line jumped between two weekly values second by second.
- **Fix:** read the max of the last 60 samples for the newest reset (`BUDGET_USAGE` in `config.example.sh`, which runs `core/scripts/usage-feed`); usage only rises within a window.
- **Follow-up (lc-hnlk):** an off-cycle (free) reset keeps the same reset timestamp, so the old 99-100 samples won for about 2 hours and `budget-state` read weekly 100 (stop). `usage-feed` now takes a reset only when the drop has persisted: every sample of the last 10 minutes (at least 3, by `ts`) is low (at most half the earlier highest and 15+ points under it) and no sample since the first low one is high; it then reads from that first low sample on. Stale lows from idle sessions interleave with live highs seconds apart (0.97, 0.97, 0.40, 0.40 ...), so a count of lows alone would under-read, the dangerous direction; with them among live samples the max still wins.

## 22. `rove api feedback` is a public post under the owner's account
Orchestrator: Rove
- **Failure:** a coordinator filed a bug with `rove api feedback`; it became a public discussion naming two private projects and their gate ids. Editing it later leaves the original in the public edit history; only the repo maintainer can delete that.
- **Fix:** public posts need the owner's approval first and generic wording (`roles.md`, `model-routing.md`).

## 23. First sandboxed-lane rollout
Orchestrator: Rove
- **Failures:** the documented launch form broke on Rove's appended brief (needs `--auto --prompt`); the engine's new-session flag froze the TUI size; an explicit branch override lost to the caller's task env; files outside the worktree (worker rules, symlinked skills) vanished inside; no `bd`, no CI read, no host loopback; the header said no key was needed.
- **Fixes (removed with the sandbox, below):** a launch form and conventions for sandboxed lanes; the flag gated; a read-only CI-checks relay; an explicit branch wins; sandboxed lanes filed through the coordinator. Positive: auto-approve inside the sandbox ended permission-prompt stalls (an unsandboxed lane had sat 8 h on a prompt).
- Owner 2026-11-15: the OpenCode sandbox is removed to keep things simple; OpenCode may run unsandboxed (in a project whose own tier table lists it). To bring it back, restore it from git history (last in main at b97c919).

## 24. A crash-looping tool inside a lane floods the host with core dumps
- **Failure:** a browser binary downloaded inside a lane crashed in a loop; the host's core-dump handler tried to process every dump and overloaded the machine.
- **Fix:** set `RLIMIT_CORE` to 0, soft and hard, for any unattended workload that can run untrusted or flaky binaries (the removed OpenCode sandbox did this for its lanes).

## 25. opencode 2.x keeps credentials in its own database
- **Failure:** after an upgrade, lanes were logged out: a 2.x data directory never imports `auth.json` (that happens only when migrating an old database), so a lane with a fresh per-lane data dir had no key.
- **Fix:** give the lane key as the provider's `apiKey` (a `{file:...}` reference in an inline config), restrict the config to the one provider with no free models (no silent fallback model), fail loud at launch on a rejected key or unavailable pinned model. Verify with the engine's own `models` listing after any engine upgrade.

## 26. A git credential prompt can pop up on the owner's desktop
- **Failure:** a relay running `git`/`gh` outside any terminal fell back to an askpass program when a credential was missing, opening a window on the owner's desktop.
- **Fix:** every script that runs git or gh unattended sets `GIT_TERMINAL_PROMPT=0`, `GIT_ASKPASS` and `SSH_ASKPASS` to `false`, `GCM_INTERACTIVE=never`, `GH_PROMPT_DISABLED=1`: a missing credential then fails fast with an error.

## 27. The NixOS GitHub runner module needs changes for container CI jobs
- **Failure:** on a dedicated NixOS runner box (`services.github-runners`), container jobs failed in turn: "Could not find a part of the path '/proc/1/cgroup'" (ProtectProc=invisible); no Docker group access (PrivateUsers=yes); "No space left on device" in `uv sync` (the default work dir is a small RAM-backed runtime dir); an ephemeral runner that could not re-register after its first job (registration tokens expire after an hour); Chromium's zygote failing to start in browser tests (the module's default syscall deny list blocks `capset`); and a runner that exited and stayed down.
- **Fix:** serviceOverrides ProtectProc="default", PrivateUsers=false, ReadWritePaths=[workDir]; workDir on disk with an age-out tmpfiles rule; tokenFile holding a fine-grained PAT scoped to the one repo with only Administration read-write (the module mints a registration token per job); job containers with `--init` so killed children are reaped; `capset` allowed after the default deny list (a later `SystemCallFilter` entry, so the allow follows the deny); `Restart=always` with `RestartSec=60`, so a runner that exits comes back without restarting in a tight loop.

## 28. Cloud sessions launched from a dirty checkout
Orchestrator: Rove (the archive bullet only)
- **Failure:** `claude --cloud` from a checkout with uncommitted changes, or not on a pushed branch, uploads the local dirty tree and attaches no GitHub source: no origin remote, pushes and API writes refused; sources attach only at creation. Private local edits can leave the machine this way.
- **Fix:** launch only from a clean detached worktree at origin/<base> with nothing private in it; brief step 1 = push the branch and open a draft PR, else stop. Rescue: have the session print `git format-patch --stdout origin/<base>..HEAD`, then teleport (`claude --teleport <id>`) from a clean worktree and extract the patch; teleport takes the session over, so only after the patch is printed. The Agent tool's isolation="remote" may silently run a local subagent.
- **Archive does not stop a lane:** Rove's `archive` only hides the task; its engine keeps running and holding memory. Close-out order: `tab-close` (ends the PTY), then `archive`.

## 29. An idle coordinator with pending work is stuck
Orchestrator: native Orca
- **Failure:** a coordinator ended its turn after a merge-train CI failure and sat idle from shortly after midnight until the owner came back, about 17 hours later. The runners looked quiet, but nobody was driving.
- **Rule:** an idle coordinator with pending work is stuck: something must wake it. An agent session never wakes itself, so a coordinator waiting on lanes, CI or a merge train does nothing until a message reaches it.
- **Fix:** the night manager (phase 4 of the native-Orca plan): an Orca automation that runs a precheck script first and does nothing (costs nothing) unless something is due. Due = the owner is away or it is night, AND either some coordinator has been idle at least 45 minutes and was not checked in on for 2 hours, or a runner is offline. It then sends each due coordinator one check-in (lanes, CI, merge trains; reply "nothing" if done). Budget gate: above the no-new-work step, check-ins ask only for push and handover. Idle means the time since the newest turn (user or assistant record) of the coordinator's session transcript, not its mtime, which Claude Code moves with metadata alone; Orca's terminal `lastOutputAt` is not an idle signal, because status-line redraws keep it fresh.

## 30. Lane sweep: what may be removed, what is parked
Orchestrator: native Orca
- **Failure:** a lane whose branch tracked its base branch (`origin/develop`) was matched, by the PR lookup on that name, to the base branch's old merged PR and flagged as merged; with `--apply`, a lane sitting at an old base-branch head could have been removed.
- **Fix:** the sweep (a native-Orca automation, added in phase 4 of the plan) runs every 3 hours, report only by default. `--apply` removes a lane whose PR is merged, whose HEAD is that PR's head or behind it, with a clean tree including untracked files, and no terminal output for 30 minutes, and only when no rule of Orca's cleanup took it (its own row in `workspace cleanup preview`; Orca removes the others itself; owner, 2026-12-03). It also removes an open-PR lane whose PR head is exactly HEAD, clean and quiet the same way: its worktree holds nothing GitHub lacks, and a fix round checks the PR branch out into a new worktree; the PR and the remote branch are kept (owner, 2026-11-19). Neither kind is removed when Orca keeps it: a pin, or a cleanup preview row that a rule took or that names another cause (follows the work-with-Orca rule, owner 2026-12-03). Never remove a lane, merged or open-PR, while an agent process (claude, opencode, codex) has its cwd inside the worktree: a worker waiting for a review can print nothing for well over 30 minutes, and removing it loses its context. When the sweep cannot tell (processes or a cwd it cannot read, a terminal with no last-output time, a cut-short terminal list, no readable preview row for a merged lane), it keeps the lane. Parked = open PR, HEAD equal to or behind its upstream, clean, and no live terminal or PR head equals HEAD. Look the PR up by the lane's upstream, not its local name (a local `<user>/x` can push to `origin/x`). Compare against the upstream only if it names the same branch, never a base branch. Activity = the newest of Orca's `lastActivityAt` (which alone can be days old), push, commit and terminal output; a lane with no merged PR, no live worker and no activity for 6 hours (2 in the night manager's run) is reported stuck unless it is parked. Orca tells a coordinator about its own workers, so a supervised lane is not the sweep's to report (owner, 2026-12-03; an Orca older than 1.4.272 has no such notices, so there it is). Terminal output can only keep a lane, never mark it idle (redraws make a lane look alive, so it is kept). A hold file skips lanes the owner wants kept.

## 31. Use idle machine time
- **Rule:** use idle machine time: limits follow presence, day against night or away. Fixed day limits leave a machine idle while the owner sleeps or is away.
- **How:** night is 23-07 by default; away is an away file that expires after 14 hours (`lane-away` writes it, added in phase 4 of the native-Orca plan). The CI slice is set with `systemctl --user set-property --runtime` from a user timer: day 400 % CPU / 8 G, night or away 800 % / 12 G (the memory figure is `MemoryMax`); `--runtime` means a reboot falls back to the day limits. `lane-heavy` slots are 2 x 12 G by day and 3 x 8 G at night or away, so lanes, one light slot of 2 G, the CI slice and about 10 G for the desktop and agents fit a 46 G machine (owner 2026-11-19; the light slot out of CI's share, owner 2026-12-04). `lane-limits.sh` computes these from memory and presence (`LANE_CI_MEM_GB`, `LANE_CI_CPU_PCT` for the slice); a machine's `limits.sh` may override them.
- **Note:** these are machine limits, not budget shares: the budget steps are the only budget limit (`model-routing.md`).

## 32. A CI gate must not hold a heavy slot while it waits
- **Failure:** CI stalled because both runners sat in a gate script waiting behind another project's long job chain, and one of them held a `lane-heavy` slot while it slept. Load stayed low while CI made no progress.
- **Rule:** a CI gate waits outside the heavy slot and takes it only for the heavy command. Wait first, then run `lane-heavy <the heavy command>`: a slot held while waiting keeps real builds queued behind an idle process. The native-Orca personas (phase 2 of the plan) carry the same rule for lanes.

## 33. Garbage collection and night CI
- **Failure:** the midnight Nix garbage collection most likely deleted an unrooted `.drv` that an evaluation started before midnight still referred to, so a night CI run failed with a missing `.drv`. Garbage collection removes inputs out from under a running build.
- **Fix:** Schedule Nix garbage collection in the daytime on machines that run night CI.

## 34. A runner's labels apply only at registration
- **Failure:** a second runner was registered without the label the workflow asked for, so it sat idle and the jobs never reached it. The fix was the runner-labels API plus the config. Another runner's label existed only on GitHub, set through the API.
- **Fix:** Self-hosted runner labels apply only at registration; a change in the runner's config may not reach GitHub. Set the labels in the config and through the runner-labels API, and check the runner list afterwards.

## 35. A time-scale setting must reach every wait
- **Failure:** a slow host ran the tests with a time scale that lengthened their timeouts, and one watchdog ignored it and fired early there, stopping an export. It looked like a product failure.
- **Fix:** A test time-scale setting must reach every wait. One helper reads it and every wait goes through it, including watchdogs in product code that the tests drive, not only the tests' own sleeps.

## 36. An owner's approval relayed by a peer
- **Failure:** approvals relayed by another coordinator (a ceiling change, a deploy) were acted on without hearing the owner directly; the notes marked them "relayed, not heard directly".
- **Fix:** Peer-relayed owner approval is never approval; confirm with the owner directly. The owner's answer counts only when it comes in the coordinator's own tab. Phase 2 of the native-Orca plan adds the rule to the personas.

## 37. Budget steps scale from the ceiling
- **Rule:** Budget steps are the weekly ceiling minus the machine's configured margins (set in its config; defaults 15, 7, 4, 2; a large plan runs 7, 4, 2, 1), never fixed percentages. With the defaults a ceiling of 93 gives 78, 86, 89 and 91, and a ceiling of 50 gives 35, 43, 46 and 48; `lane-control budget steps` prints this machine's. "Limit free until reset" means use it, with the hard edge at 100 % (`model-routing.md`).

## 38. A listening port is not proof
- **Failure:** a port that listened was taken to mean the service or tunnel was healthy. (field report 2026-11-26)
- **Fix:** check the unit's substate and restart counter, and that the socket is owned by the unit's main pid, not by a multiplexing master (a shared ssh connection).

## 39. One server runtime per host after an upgrade
- **Failure:** after an upgrade, an older server runtime can still be running beside the new one. (field report 2026-11-26)
- **Fix:** after each upgrade, prove there is exactly one: one listener, on the expected version, and no other server process.

## 40. A `chsh` does not reach the systemd user manager
- **Failure:** the login shell was changed with `chsh`, but the user manager, and the runtime it starts, kept the old `SHELL`. (field report 2026-11-26)
- **Fix:** `systemctl --user set-environment SHELL=<shell>`, restart the runtime, and compare its `SHELL` with the passwd entry.

## 41. A running agent keeps the environment it was born with
- **Failure:** a corrected variable was expected to reach agents already running. (field report 2026-11-26)
- **Fix:** after an environment change, restart the agent (and whatever starts it); check the value in the running process.

## 42. Never run the gate while the checkout is being updated
- **Failure:** a gate run during a checkout update tests a tree that is partly old and partly new. (field report 2026-11-26)
- **Fix:** finish the update first, then run the gate; the two take turns.

## 43. A gate that cannot take the lock has not failed the build
- **Failure:** a gate that never got its lock reported a build failure. (field report 2026-11-26)
- **Fix:** give "could not take the lock" its own exit code and say so; nothing was built or tested.

## 44. A watchdog must fail loudly
- **Failure:** a watchdog that cannot address its target can look like one with nothing to do. (field report 2026-11-26)
- **Fix:** when it cannot address its target it exits non-zero and says so; it never passes quietly.

## 45. Remove a tool's integrations before the tool
- **Failure:** removing a tool first leaves hooks, units or settings that still call it. (field report 2026-11-26)
- **Fix:** remove its integrations first (hooks, units, plugins, settings entries), then the tool.

## 46. Keep secrets off argv
- **Failure:** a secret passed as a command-line argument can be read in `ps` and `/proc`. (field report 2026-11-26)
- **Fix:** pass it on stdin or by a file only its owner can read; for a CLI that takes arguments only, feed it inside the process (`core/scripts/pairing-code-stdin.cjs`).

## 47. Ask the model server before writing an alias
- **Failure:** a model alias written into a config may not exist on the model server. (field report 2026-11-26)
- **Fix:** before writing it, ask the model server whether the alias exists; refuse one it does not serve.

## 48. "The session exists" can be a lie after a runtime restart
- **Failure:** after a runtime restart, a session that is listed may no longer have a live agent. (field report 2026-11-26)
- **Fix:** prove it is alive (its agent process, or an answer) before you rely on it or skip starting one.

## 49. A ceiling changes through one command
- **Failure:** on 2026-12-01 the owner's ceiling change (to 65, then to 80) was relayed in agent messages but never written to the ceiling file `budget-state` reads, so every check still saw 60. Quoted ceilings and steps came from notes and memory. The watcher's night check had earlier been removed when the owner came back, and weekly crossed the pressure step in the day unseen (2026-11-20).
- **Fix:** a ceiling changes only through `lane-control budget ceiling <pct> [--project <name>] [--note <text>]`: it validates the value, writes the ceiling file atomically with a dated `set` note, keeps the other fields and prints `budget-state` after. It runs on the owner's own word, typed in the terminal, never on a relayed message. Any message that quotes a ceiling or a step quotes `budget-state` output, never notes or memory. The step watcher is the `machine check` automation, at least hourly whenever agents run, whatever the owner's presence; the night routine only adds to it.
- **Reuse:** machine-coordinator and coordinator personas carry the rule; the margins are the machine's own (`lane-control budget steps`).
