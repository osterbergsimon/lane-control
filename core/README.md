# Core: the shared doctrine and scripts

One orchestrator: native Orca. The others were deleted on 2026-12-03; git history keeps them (last in main at fefffa6).
These files do not depend on the orchestrator; what does is in `orchestrators/native-orca/`. New here? Read
[how the parts fit](../docs/how-it-fits.md); for one line on each script, [Scripts](#scripts) below.

| File | What |
|---|---|
| `roles.md` | jobs and rules of the machine coordinator and a project coordinator |
| `model-routing.md` | tiers, routing by path map, escalation, limits, weekly and window steps, night mode, message protocol, third-party lane conventions, context protocol, cloud sessions |
| `issues.md` | beads doctrine: claim, close, parking, filing bar, weekly grooming, stale claims |
| `reliability.md` | numbered failure, fix, reuse log; entries that came from one orchestrator say which |
| `machine.md` | what is machine-specific; checks for a new box; CI runner patterns |
| `config.example.sh` | the one config the scripts read: tiers, budgets, thresholds, coordinators |
| `limits.example.sh` | a machine's own limits for the heavy-work and room gates |
| `lane-ledger.tsv` | one row per finished task, used to calibrate routing |
| `scripts/lane-heavy`, `lane-room`, `lane-tier`, `lane-limits.sh` | the machine caps: the gate for builds and full test suites, the check before opening a lane, the tier lookup, their shared limits |
| `scripts/lane-away`, `ci-presence`, `budget-state`, `budget-ceiling` | presence (the away file), the CI slice's limits by presence, each budget's step (`budget-state --project <name>` with that project's own ceiling) and the `budget-stopped` marker, and the one command that sets a ceiling (`lane-control budget`) |
| `improve.py` | the ratchet (unattended improvement)'s state (`~/.config/lane-control/improve.json`), written by `lane-improve on` (and a PR number recorded by `away-merge`, and `pr`); every reader treats a missing or bad file as off |
| `scripts/lane-improve` | the ratchet's switch (`lane-control ratchet`): `on` (also opens each project's draft summary PR; optional caps `--max-items`, `--stop-at`; `--maintenance [docs,tests]` lets docs (and, when named, new test files) merge into the integration branch through `away-merge --maintenance`), `off`, `drained`, `pr` (open or refresh that PR from the merge commits and `--summary-file`), `rest` (a coordinator has nothing left within the limits: idle nudges stop for 12 h), `status` (separate from `lane-away`, which is presence only); the owner's guide is `docs/away-improve.md` |
| `scripts/away-merge` | the only merge route into a project's `away/<date>` branch while improve mode is on: checks base, review marker, CI, secret scan, deny paths and the owner's gate hooks, then merges as `away: <item>` (`--local-suite-ok` takes the log of a passing full-suite run; the PR body's log entry is copied into the merge commit, a draft PR is marked ready first), records the merge for `--max-items` and refreshes the draft summary PR; `--maintenance` (a period switched on with `--maintenance`, while the mode is on) merges a docs item (or a new test file) into the integration branch instead, after the same checks plus its paths at the head sha, the branch protection and the take-in, then merges the integration branch into the away branch |
| `maintenance.py` | the ratchet's maintenance merges, its policy in one place: the kinds (docs, the default: content files; tests, opt-in: new test files only), the never-list (agent instructions, CI, tooling, at any depth and case), a project's `maintenance_paths` (they only narrow), the files at the head from GitHub's compare, the take-in (a merge commit pushed to the away branch without force) and the summary PR's maintenance section |
| `scripts/queued-merge` | queued work's merge route while the ratchet is on (works off too): a PR number only, the repo from the project's checkout; refuses an `away/*` base or head, the summary PR, a PR the ratchet's cycle record or ledger holds, a body with the away entry (away-merge's parser), a head carrying away-branch commits its base and the integration branch lack (git `rev-list` after a fetch), red or pending CI and no `Review: passed <head sha>` comment, then merges pinned to the head; shares `prchecks.py` with `away-merge` |
| `harnesses/opencode/lane-away-guard.js` | OpenCode's counterpart of Claude's deny rules in the ratchet: a plugin hook that refuses a PR merge and a push to the integration branch in the coordinator's shell while the mode is on or draining |
| `templates/away-*.md` | the innovation prompt, the scout and build briefs and the log entry format (`away-entry.md`, the PR body's headings) of the ratchet, installed with the `away-improve` skill (`orchestrators/native-orca/skills/away-improve`) |
| `scripts/lane-idle`; `harnesses/session-record.md` | how long a marked session has been idle, and waiting for it; the session record both read, a stable interface |
| `scripts/model-env`; `modelenv.py` | the model environment: one source, the shell file, fish file and Claude settings `env` written from it, the value-by-value `--check`, and the served-model check run before a model id is written (`tiersuggest.py` asks the gateway) |
| `scripts/night-precheck`, `lane-sweep`, `machine-check`, `machine-setup`; `machineconf.py` | native Orca's machine setup: the night manager's (with away-improve's `DUE <name> improve` and `DUE <name> wrapup` nudges), lane sweep's and machine check's prechecks, the setup itself, and the `machine.conf` reader they share |
| `orcaworkers.py` | Orca's supervised workers from `worker-list`, all pages, read-only: which are finished, which live; for `lane-sweep` and `lane-wait` |
| `prlookup.py` | the one way a lane is mapped to its PR, for `lane-sweep` and `lane-control lane list`: the branch name, then this repo's PR whose head commit is the lane's HEAD and whose branch is the lane's without Orca's `-<n>`; read-only gh, and "could not check" is never "no PR" |
| `scripts/window-guard.sh`, `window-guard-install` | budget orders and the low-memory notice; it reads budgets. Kept (the budget window guard), but it sends its orders with `cotal send`, so nothing runs it on native Orca today |
| `scripts/stale-claims.sh`, `park-check.sh`, `lib.sh` | daily beads checks and the shared config and budget helpers; the two checks send through `rove api` (`stale-claims.sh` also reads live tasks from `rove api list`), so nothing runs them on native Orca today (`issues.md`) |
| `templates/budget-ceiling.json`, `window-guard.service` | the weekly ceiling file and the guard's systemd unit |
| `templates/machine.conf.example`, `ci-presence.service`, `ci-presence.timer` | the machine config's example and the ci-presence user units |
| `lcroot.py` | finds the lane-control checkout by its marker file, `.lane-control-root` |
| `frontdoor.py` | the one front door's table: each `lane-control project\|machine\|improve <verb>` form, the script it runs and the arguments it puts first (every other argument goes through unchanged), and the one-line hint an old name gives a person in a terminal (never a script, an automation or a box run) |
| `hooks.py` | lifecycle hooks (`--hook` extras): runs the owner's pinned scripts at after-setup, lane-start, gate, after-merge and on-report, with facts as `LANE_HOOK_*` variables and never a secret, in an empty folder, with a timeout; shows each exit code and the last 20 lines ([how-it-fits](../docs/how-it-fits.md#hooks)) |
| `scripts/lane-extras`; `extras.py`; `design-skills.tsv` | the owner's extras (`lane-control project\|machine extras`, `lane-control lane prepare`): skills, MCP servers (secrets as env var names only), personas and plugins, per project and machine-wide, stored outside every repo; each role's only where that role's sessions read them (the coordinator's Claude extras at its launch, a lane's or reviewer's in its own worktree), written all or nothing into files lane-control owns; listed and checked by `project check` and `doctor`. The built-in design skills (`design-skills.tsv`) are the default machine extras ([how-it-fits](../docs/how-it-fits.md#extras)) |
| `install.py` | the versioned install: lays a commit's tree, switches `current`, links the lane tools, the box copy, doctor and prune |
| `boxhealth.py` | what a listening port does not prove, read-only: a tunnel unit's state, restart counter and socket owner, one Orca server runtime per host, the user manager's SHELL, lane-control paths in Orca's automations; used by `lane-control doctor` and `project-setup --check` |
| `anchor.py` | the persona anchor: the few lines in a coordinator folder's `CLAUDE.local.md` (written by `machine-setup` and `project-setup`, kept out of git) that send a session started by hand to its persona; both setups' `--check` reads it |
| `agentsdoc.py` | where generated coordination goes in a project: `AGENTS.lane-control.md` and AGENTS.md's one pointer line (`orchestrators/README.md`) |

Why shared: roles, routing, budgets, the heavy-work gate, beads and the reliability log are how we work, whatever
starts the agents.

## Scripts

Every script in `core/scripts/`, `scripts/` and `orchestrators/*/scripts/`, one row each. How they work together:
[docs/how-it-fits.md](../docs/how-it-fits.md). Other paths in a row are links to the first one. "Run by" is who starts
it: you (owner), a coordinator, a lane (reviewers too), an automation (an Orca automation, a timer or a routine) or
setup; "library" is only read by other scripts. A **parked** script does not run on native Orca.

| Script | What it does | Run by | Doc |
|---|---|---|---|
| `core/scripts/away-merge` | the only merge into a project's `away/<date>` branch, after its checks and the owner's gate hooks (after it, the after-merge hooks, which only warn); with `--maintenance`, a docs item (or, when named, a new test file) into the integration branch, which the away branch then takes in | coordinator | [away-improve](../docs/away-improve.md) |
| `core/scripts/away-watchdog` | watches each away-improve cycle: tells a stalled coordinator, with the evidence, then the machine coordinator (an escalation also runs the owner's on-report hooks, which only warn); a daily summary; merges and changes nothing | automation | [away-improve](../docs/away-improve.md#the-watchdog) |
| `core/scripts/budget-state` | prints each metered budget's step now (`lane-control budget`, `lane-control budget state`); `--steps` (`lane-control budget steps`) prints the percent each step starts at, from the ceiling minus the machine's configured margins | coordinator, owner, automation | [budget steps](model-routing.md#budget-thresholds-per-metered-budget-ceiling--the-owners-weekly-percent) |
| `core/scripts/budget-ceiling` | the one command that changes a ceiling: `lane-control budget ceiling <pct> [--project <name>] [--note <text>]` writes the ceiling file `budget-state` reads (atomically, a dated `set` note, other fields kept) and prints `budget-state` after | owner, coordinator | [reliability entry 49](reliability.md#49-a-ceiling-changes-through-one-command) |
| `core/scripts/ci-presence` | sets CI's CPU and memory limits by whether you are there | automation | [machine caps](machine.md#machine-caps) |
| `core/scripts/design-shots` | screenshots of a UI at two widths in both themes, and a before/after page | lane | [design kit](../docs/superpowers/specs/2026-11-21-design-kit-design.md) |
| `core/scripts/lane-control`, `scripts/lane-control` | the one front door: `lane-control project\|coordinator\|lane\|machine\|ratchet <verb> ...` runs the script below that form names, with every argument unchanged (`lane-control help` lists them on one screen; `core/frontdoor.py`); prints the one onboarding prompt (`onboard`: `Read <path>/ONBOARDING.md and follow it.`, the installed tree's path); and installs one versioned lane-control tree per machine (`install`, `status`, `doctor`, `prune`); `doctor` also reads each tunnel unit (state, restart counter, socket owner), the Orca server runtimes, the SHELL on a box and the paths in Orca's automations, and `prune` names a flat install's leftovers | owner, setup | [the install](#the-install-one-versioned-tree-per-machine-and-per-box) |
| `core/scripts/lane-away` | tells the machine you are away or back | owner, coordinator (the machine one, on your word) | [a machine](../orchestrators/native-orca/setup.md#a-machine) |
| `core/scripts/lane-extras` | `lane-control project extras add\|list\|remove <project>`, `lane-control machine extras add\|list\|remove`, `lane-control lane prepare <project> <worktree> --role lanes\|reviewer`, `lane-control project gate <project> <PR>` and `lane-control project hook <project> <event>`: keeps the owner's extras (skills, MCP servers, personas, plugins, lifecycle hooks) in the project's settings store or `~/.config/lane-control/extras.json`, refusing secrets, unpinned sources and files inside a project checkout; `add` and `remove` are a person's only; `prepare` puts a lane's or reviewer's into its worktree before its worker starts and runs a lane's lane-start hooks; `gate` runs the gate hooks before a merge (exit 1: not green); `hook` runs one event's hooks (after-merge and on-report only warn) | owner, coordinator | [extras](../docs/how-it-fits.md#extras), [hooks](../docs/how-it-fits.md#hooks) |
| `core/scripts/lane-sandbox` | the OpenCode lane sandbox outside the lane: `lane-control machine setup --sandbox` (pins, probe, selftest) and `machine setup --check --sandbox` (read only: what to set in Orca, whether it is set, CI), `lane-control sandbox selftest\|inspect\|close\|check`, `lane-control lane started <worktree> --nonce N --dispatch D` (stops an unsandboxed start) and `lane-control lane approve-ci <lane> <sha>` (a person's) | owner, coordinator | [the sandbox](../orchestrators/native-orca/setup.md#the-opencode-lane-sandbox-phase-1) |
| `core/scripts/lane-sandbox-shim` | the launcher Orca runs as OpenCode's custom command: takes a sandboxed lane's ticket, starts its broker and the chain (scope, pasta, bwrap `--cap-drop ALL`), sets the network filter, then lets the agent start; passes everything else through; as a PATH link it only detects | lane | [the sandbox](../docs/how-it-fits.md#the-lane-sandbox-opencode-phase-1) |
| `core/scripts/lane-broker` | one per sandboxed ticket, outside: the lane's only way out, typed requests by role (report, ask, push through a quarantine, base fetch, its own PR and issue, heavy slots) | lane | [design](../docs/superpowers/specs/2026-11-27-agent-sandbox-design.md#the-broker) |
| `core/scripts/sandbox-probe` | srt (Anthropic's sandbox-runtime, pinned in `core/srt.py`, its whole tree locked in `core/srt-pin/`): `check` is `lane-control sandbox check` with no lane, the read-only readiness check machine setup reports (bwrap, socat, rg, user namespaces, the pin, a real launch, the srt probes); `run [--claude]` is the probe suite, a row per claim (`core/srt.py`, `core/srtclaude.py`) | owner, setup | [sandboxing with srt](../docs/sandbox.md) |
| `core/scripts/lane-srt` | the launcher Orca runs as each agent's custom command (`lane-srt claude`, `lane-srt opencode2 --standalone`, `lane-srt opencode`): writes srt's settings from the sandbox policy (`core/srtpolicy.py`) and execs the agent as a whole process under the pinned srt (`core/srt-run.mjs`, which logs refusals; `core/srt-inside/` runs first inside: Orca's status hook forwarder, the `orca` send shim); fails closed; the owner's opt-out runs it plainly; only the MCP servers the policy allows load (`--strict-mcp-config`; OpenCode: its own config folder in place of the owner's, and a project file naming another server refuses the start); `lane-control coordinator start` starts coordinators through it (role set outside); `lane-srt trial <agent> --spec-file f` tries one Orca worker under it before the switch; srt's helpers (its socat bridges) are recorded and stopped even when the runner is killed (`core/srthelpers.py`: a watcher, a sweep at each start, `sandbox check` reports) | lane, coordinator, owner | [sandboxing with srt](../docs/sandbox.md#lane-srt-what-an-agent-gets) |
| `core/scripts/sandbox-policy` | `lane-control sandbox allow\|deny <domain\|ip\|dir> [--write] [--project p]`, `blocked`, `off\|on` (off: a person's only), `mask on\|off` (logins as srt's sentinels), `walk <seconds>\|default [--project p]` (how long a start looks for a nested repo), `mcp allow\|deny\|drop <name> [--env NAME] [--project p]` (the MCP servers agents load by name, defined in your own config; --env: a variable one gets, none unless named; allow: a person's only; every change refused inside a sandbox), `show`: the one policy file `~/.config/lane-control/sandbox-policy.json`, deny beats allow | owner, coordinator | [the policy](../docs/sandbox.md#the-policy) |
| `core/scripts/lane-relay` | the relay, one per machine (`lane-control sandbox relay`; lane-srt starts it): runs the Orca verbs a sandboxed agent leaves in its outbox, by role (a lane's `send`; a coordinator's orchestration verbs on its own Run), with the sender fixed to that outbox's terminal | automation | [the relay](../docs/sandbox.md#reporting-from-inside-the-relay) |
| `core/scripts/lane-heavy`, `scripts/lane-heavy` | runs a build or full test suite under the machine-wide limit; `--light` runs a dependency install in slots of its own; `--status` names the slot holders and marks one with no CPU seen in its tree | lane, coordinator | [machine caps](machine.md#machine-caps) |
| `core/scripts/lane-idle` | says how long a marked session has been idle, or waits for it | owner, coordinator | [session record](harnesses/session-record.md) |
| `core/scripts/lane-improve` | `lane-control ratchet on\|off\|drained\|status\|rest\|pr\|cycle`: switches the ratchet on or off and keeps its state and summary PR | owner, coordinator | [away-improve](../docs/away-improve.md) |
| `core/scripts/lane-limits.sh`, `scripts/lane-limits.sh` | works out this machine's limits for the lane tools | library | [limits example](limits.example.sh) |
| `core/scripts/lane-room`, `scripts/lane-room` | says whether there is room to open another lane | coordinator | [machine caps](machine.md#machine-caps) |
| `core/scripts/lane-spawn` | `lane-control coordinator start\|restart\|status <project>\|machine [--on <host>]` and `lane-control lane new\|list\|status <project>`: starts a coordinator only when the live check says it is not running (`--force`, a person's only, asked once and recorded, past `cannot tell`, never past `running`), restarts one only on its own `ready to stop` reply (a person's only; any other way out sends `carry on`), sends a coordinator a request for a lane by Orca message (a person's only; the coordinator confirms with the owner), and lists each lane's own worker from Orca's worker list | owner | [starting the coordinator](../docs/getting-started.md#5-start-the-coordinator-and-give-it-a-first-issue) |
| `core/scripts/lane-wait` | `lane-control lane wait <dispatch id\|worktree path>` (also `lane-control lane-wait`): read only; whether a lane Orca flags as "waiting on its background task" still moves: `working` (a process of the worktree uses cpu, or a file changed in the worktree or the agent's scratch), `queued` (a lane-heavy waits for a slot), `waiting-ci` (nothing local, checks pending), `stalled` (exit 3: nothing moves, nothing pending, past `--idle-min`, default 15; also an agent that exited without reporting), `done` (the worker reported or was released), with the processes, newest file changes (names, ages, sizes) and the PR's checks behind it | coordinator | [lanes on native Orca](../orchestrators/native-orca/skills/native-orca-lanes/SKILL.md) |
| `core/scripts/lane-lessons` | `lane-control lessons search\|read\|add`: the private cross-project lessons store (Basic Memory, run pinned) where `machine.conf` names one (`LESSONS_STORE`); search and read reach that one Basic Memory project only, add writes one new note into it after a private-data scan and refuses a lane (sandboxed, or in a linked worktree); exit 3 where the machine has no store | coordinator, owner | [a lessons store](../docs/getting-started.md#a-lessons-store-optional) |
| `core/scripts/lane-sweep` | reports merged, parked, broken and stuck lanes (stuck: no live worker, since Orca reports its own); removes some only with `--apply`, and none Orca keeps (a pin, its cleanup preview) | automation, owner | [lane cleanup](../docs/orca-cleanup.md) |
| `core/scripts/lane-tier`, `scripts/lane-tier` | looks a tier up in a project's tier table | coordinator, setup | [model routing](model-routing.md#tiers) |
| `core/scripts/lane-tunnel` | `lane-tunnel@<host>` (`ssh -R`, direction 2): starts, stops and checks the box's way back to the desktop; its ssh never multiplexes (`ControlPath=none`), and it runs through a link | setup, owner | [direction 2](../orchestrators/native-orca/remote.md#direction-2-the-boxs-coordinator-runs-lanes-here) |
| `core/scripts/lib.sh`, `scripts/lib.sh` | the config and budget helpers `budget-state` and the watch scripts share | library | [config example](config.example.sh) |
| `core/scripts/machine-check` | finds changes in budget step, memory, runners, coordinators and `lane-heavy` slot holders with no CPU; the `machine check` automation runs it by this name (it records what it finds); `lane-control machine report` runs its read-only `--peek`, and `machine report --last` its `--last` | automation | [a machine](../orchestrators/native-orca/setup.md#a-machine) |
| `core/scripts/machine-setup` | `lane-control machine setup` (its `--check` reads only): sets a machine up once, here or on a box | owner, setup | [a machine](../orchestrators/native-orca/setup.md#a-machine) |
| `core/scripts/model-env` | writes the model environment from one source; `--check` compares every place that sets it | owner | [the model environment](../orchestrators/native-orca/setup.md#the-model-environment-claude-through-a-gateway) |
| `core/scripts/night-precheck` | says which coordinators are due a night or away-improve check-in | automation | [night manager](../orchestrators/native-orca/night-manager.md) |
| `core/scripts/pairing-code-stdin.cjs` | feeds a pairing code to Orca's CLI from stdin, so it is in no command line: on a box the desktop's link (direction 2), on the desktop the box's code (`orca-host-install`) | setup | [direction 2](../orchestrators/native-orca/remote.md#direction-2-the-boxs-coordinator-runs-lanes-here) |
| `core/scripts/park-check.sh`, `scripts/park-check.sh` | **parked** (sends through `rove api`): daily check that parked lanes can be resumed | automation | [the check](issues.md#daily-parked-lane-check-script-no-tokens) |
| `core/scripts/project-pause`, `scripts/project-pause` | `lane-control project rest\|wake\|stop\|start\|status <project>`: rests, wakes, stops or starts a project's coordinator; `start --force [--yes]` is what `lane-control coordinator start --force` runs | owner, coordinator | [stopping](../docs/getting-started.md#stopping) |
| `core/scripts/project-setup`, `scripts/project-setup` | `lane-control project setup\|check\|refresh\|show <repo> [<host>]` and `lane-control project remove-host <host>`: sets a project up, here or on a box (direction 2's link made with `orca pair` after a yes, or by hand with `--pair-by-hand`); with `--check` lists what a box setup still needs; refreshes or removes it | owner | [native Orca setup](../orchestrators/native-orca/setup.md), [a box](../orchestrators/native-orca/remote.md) |
| `core/scripts/queued-merge` | while the ratchet is on, the merge of a queued lane's PR into its own target (a PR number only; it refuses ratchet work and anything it cannot check, then merges pinned to the head) | coordinator | [away-improve](../docs/away-improve.md) |
| `core/scripts/stale-claims.sh`, `scripts/stale-claims.sh` | **parked** (needs `rove api`): daily check for claimed issues with no live task | automation | [the check](issues.md#daily-stale-claim-check-script-no-tokens) |
| `core/scripts/window-guard.sh`, `scripts/window-guard.sh` | **parked** (sends through `cotal send`): sends budget-window and low-memory orders | automation | [window steps](model-routing.md#weekly-ceiling-steps-and-window-steps-rule-enforced-by-scriptswindow-guardsh) |
| `core/scripts/window-guard-install`, `scripts/window-guard-install` | **parked** (with the window guard): installs it as a systemd user service | owner | [window steps](model-routing.md#weekly-ceiling-steps-and-window-steps-rule-enforced-by-scriptswindow-guardsh) |
| `orchestrators/native-orca/scripts/orca-host-install`, `scripts/orca-host-install` | puts Orca's server on a box; with `--pair` makes `orca-tunnel-<host>` (`ssh -L`, direction 1, `ControlPath=none`), stops an older build's server processes, proves one runtime and pairs it; `--tunnel` restores only that unit. | setup, owner | [direction 1](../orchestrators/native-orca/remote.md#direction-1-this-machine-drives-the-box) |

## Paths kept for live machines

Machines, installed units and running agents call some files by their old paths. Each old path is a relative
symlink to the file's new home, so nothing on a machine has to change. Remove one only after every machine that
uses it has been updated.

| Old path | Now | Who uses it |
|---|---|---|
| `scripts/window-guard.sh` | `core/scripts/window-guard.sh` | the installed `lane-control-window-guard.service` runs it (written by `window-guard-install`) |
| `scripts/lane-heavy`, `lane-room`, `lane-tier`, `lane-limits.sh` | `core/scripts/` | docs and briefs; `project-setup` and `lane-control install` link them into `~/.agents/bin` (from the installed tree's `core/scripts/`), which project build scripts call |
| `scripts/lib.sh` | `core/scripts/lib.sh` | sourced by every watch script, wherever it is started from |
| `scripts/stale-claims.sh`, `park-check.sh` | `core/scripts/` | a daily routine (`bash <repo>/scripts/...`) |
| `scripts/window-guard-install` | `core/scripts/window-guard-install` | the install steps in the docs |
| `scripts/project-setup`, `project-pause` | `core/scripts/` | settings.md (personas read in place), `project-setup --host` and the docs; `project-setup` also reports the integration branch's protection (read only, `protection.py`) |
| `scripts/orca-host-install` | `orchestrators/native-orca/scripts/` | `project-setup <repo> <host>`, the repair lines `doctor` prints and the docs |
| `roles.md`, `model-routing.md` | `core/` | a machine coordinator whose persona was rendered before the move reads them there |
| `model-routing.md`, `reliability.md`, `lane-ledger.tsv` | `core/` | an old quickstart linked them into `~/.config/rove/` |

`~/.agents/bin/lane-heavy`, `lane-limits.sh` and the other lane tools are links into the installed tree
(`~/.local/share/lane-control/current/core/scripts/`, `core/install.py`), not into a checkout: `lane-control install`
switches `current` by rename, and a running script keeps the file it opened because old trees are kept. A machine
set up before the install had copies there; its next `project-setup` run (or `lane-control install`) replaces them with
the links.

## The install: one versioned tree per machine and per box

`core/scripts/lane-control` (a link at `scripts/lane-control`, and at `~/.agents/bin/lane-control` once installed) is
also the front door (`core/frontdoor.py`): `lane-control project|machine|improve <verb>` runs the script that form
names. The install's own commands:

- `lane-control install [--version <sha|tag>] [--from <checkout>]`: `git archive` of that commit (default the
  checkout's HEAD; no network) laid at `${XDG_DATA_HOME:-~/.local/share}/lane-control/<sha>/`, then `current` switched
  to it by renaming a new link over it. Prints `installed <sha>` or `exists <sha>`. Old trees are kept.
- `lane-control status`: the current sha, the checkout's sha, and whether they differ.
- `lane-control doctor [--json] [--no-ssh]`: the installed sha against each project's (its settings store), the
  `~/.agents/bin` links, the lane skills, and each box a tree was sent to (its `current` over ssh). Exit 1 with a
  `todo:` line saying what to run for each thing out of date.
- `lane-control prune [--apply]`: the trees that are not current, that no running process of yours uses (its cwd,
  an open file or its command line) and that no project's hook or persona, user unit, plugin or `~/.agents/bin` link
  names; a dry run unless `--apply`, under the install lock, and nothing at all without a valid `current`.
- `project-setup` and `machine-setup` run from the main checkout on its default branch install its HEAD first (or use
  the tree they run from). From a lane worktree, another branch or a commit not shown to be newer than the installed one
  (older, unrelated, or a checkout that lacks the installed commit) they keep the installed tree (`lane-control: kept
  ...`) and run that tree's own script instead, so its skills and personas are rendered, not the checkout's, unless the
  owner answers yes in a terminal or `LANE_CONTROL_SWITCH=1` is set. After `lane-control install --version <older>`,
  the next setup from the main checkout at a newer commit switches back; run setups from that older tree's
  `.../current/scripts/` to stay (the tests set it, in their scratch HOME); with nothing installed that is an error. A failed install exits 1 and
  renders nothing. They render `{{LANE_CONTROL}}` and the persona hook as `.../lane-control/current`, link the lane
  tools (a link is never turned back into a copy), and record the sha in the project's settings store (`lane_control`;
  `lane_control_dirty` when the rendered text was not the installed tree's); `--show` says `lane-control <a>
  installed, project set up with <b>: run project-setup --refresh` when they differ. A box (`project-setup <repo>
  <host>`, `machine-setup --host`) is sent the same tree at the same sha into its own `.../lane-control/<sha>/`: every
  box command goes as `sh -c '...'` (a fish login shell runs it too), the box counts the entries before it writes the
  mark and switches `current` (a short stream lays nothing), and a box from before the install still runs its old
  copy until then. `--show` sends and switches nothing.
