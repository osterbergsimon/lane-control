# Getting started

This guide takes a new owner from an empty machine to a first merged lane, on native Orca (the orchestrator in use).
Each step has the command, what you should see, and what to do if you do not. Most of the time is spent
waiting for agents. The index of every other doc is [docs/README.md](README.md).

Placeholders: `<project>` is your repo's name, `example-host` is an SSH host, `http://127.0.0.1:4000` is a model
gateway. Replace them with yours.

## What lane-control is

- Scripts, templates and written rules for running coding agents on your repos, within a budget, mostly unattended.
- Three layers of agents. The **machine coordinator** (optional, one per machine) splits the budget and watches the machine.
- The **project coordinator** (one per repo) queues work in beads (`bd`), starts lanes, reviews them and merges on your word.
- A **lane** is a worker agent with one issue, one branch, one PR and its own worktree, on a **tier**.
- Tiers are roles (swift, standard, deep, top). Each project's tier table says which engine and model fills each one.

Every part and how they connect, on one page: [How the parts fit](how-it-fits.md).

More in the [README](../README.md) and in [core/roles.md](../core/roles.md).

## 1. Requirements

Check each one. All are needed on the machine that runs the agents, as a normal user (never root).

| Need | Check | You should see |
|---|---|---|
| Orca desktop app, running | `orca-ide status` | `appRunning: true` and `runtimeState: ready` |
| beads | `bd version` | `bd version 1.0.4` or newer |
| GitHub CLI, signed in | `gh auth status` | `Logged in to github.com` |
| jq, git, Python 3 | `jq --version && git --version && python3 --version` | three versions |
| Git identity | `git config user.name && git config user.email` | your name and email; onboarding a project refuses without them |
| Your agent engine, signed in once | Claude: `claude --version`. OpenCode: `command -v opencode2`, and for lanes `opencode --version` (2.0.14 or newer) | a version, or a path |

If not: on Linux, Orca's CLI is `orca-ide`; plain `orca` may be another program. If `orca-ide status` cannot connect,
start the Orca app first. For bd, `lane-control machine setup` (step 3) says how to fix it and never installs it. The
full list is in [the native Orca setup](../orchestrators/native-orca/setup.md).

**Claude is needed to onboard a new project, even when every role runs on OpenCode.** The agents that adapt a project's
files and review them always run on Claude (`claude -p`), because they read the whole project. So the machine where you
first run `lane-control project setup` on a project needs `claude` installed and signed in. Once a project is onboarded
(its `.lane-control/` files and `AGENTS.lane-control.md` committed and pushed), any machine can set it up again without
Claude. A machine with only OpenCode does that: onboard the project once on a machine with Claude, push it, and clone it
on the OpenCode machine. Step 4B has the details.

## 2. Get lane-control, its tools and your engine config

### 2.1 The checkout and the lane tools

```bash
git clone <lane-control repo URL> ~/code/lane-control
export PATH="$HOME/code/lane-control/core/scripts:$PATH"   # also add this line to your shell profile
lane-room
```

You should see four lines (`memory`, `load`, `lanes`, `limits`) and last `room for another lane`, exit code 0.
`lane-room` is the check a coordinator runs before it opens a lane.

Then install it: `~/code/lane-control/scripts/lane-control install` prints `installed <sha>`. That puts the repo at
its last commit in `~/.local/share/lane-control/<sha>/` with a `current` link, and links the lane tools (`lane-heavy`,
`lane-room`, `lane-tier`, `lane-limits.sh`, `design-shots`) and `lane-control` into `~/.agents/bin`, where agents call
them. It also links `lane-control` into `~/.local/bin`; when that folder is not on your PATH it prints the one line to
add for fish or bash, and after that the bare name `lane-control` works. Personas and hooks name
`.../lane-control/current`, never this checkout. (`lane-control project setup`, step 4, also installs when nothing is
installed yet and says `lane-control: installed <sha>`.)

`lane-control` is the one command you run from here on; `lane-control help` lists everything it does on one screen.
Each `lane-control project|coordinator|lane|machine|ratchet ...` form runs a script of the tree that `lane-control` is
in: the one on your PATH above is this checkout's, so a setup from it installs the checkout's last commit first, as the scripts always
did; `~/.agents/bin/lane-control` runs the installed tree's. The old names (`project-setup`, `project-pause`,
`machine-setup`, `machine-check`, `lane-improve`) still work and say their new form when you type them.

If not: `lane-room: command not found` means the PATH line did not take effect in this shell. `lane-room` exiting
non-zero says why: memory or load is too high. That is a real answer, not a fault.

Optional: if the machine needs its own limits (builds at once, memory kept for the desktop), copy the example and
keep only the lines you change:

```bash
mkdir -p ~/.config/lane-control && cp ~/code/lane-control/core/limits.example.sh ~/.config/lane-control/limits.sh
```

`lane-room` prints the limits it uses on its `limits` line. Without the file it works them out from your cores and
memory.

### 2.2 The budget config (every path)

The scripts that watch the budget (`budget-state`, the night manager, the machine check) read one config. Without it
every budget is unknown, night check-ins stay off, and `budget-state` exits 2 with `no config ...: every budget is
unknown`.

```bash
mkdir -p ~/.config/rove && cp ~/code/lane-control/core/config.example.sh ~/.config/rove/playbook.conf.sh
```

(The folder name is the default the scripts look in; `PLAYBOOK_CONFIG` names another file.)

**With Claude as a metered budget:** the example reads Claude Code's usage file and a ceiling file. One command makes
the ceiling file and sets the weekly percent you allow (it needs the install from 2.1; the file is the one the config's
`BUDGET_CEILING` names as `file:<path>`):

```bash
lane-control budget ceiling 40
```

Run that same command each time you change the ceiling: it is the only way the ceiling changes. It writes the file
atomically with a dated `set` note, keeps the other fields, and prints `budget-state` after, so you see the value every
check now reads (`--project <name>` sets one project's own ceiling, `--note "<why>"` adds to the note). The usage
file, `~/.claude/usage-history.jsonl`, must be written by Claude Code's status line ([core/machine.md](../core/machine.md),
"Usage feeds"). Then `lane-control budget` (the same as `budget-state`) prints one line per budget,
`main weekly=<w> window=<s> ceiling=<c> step=<n> <name> window_step=<m>`, or `main unknown` when the usage file is
missing or stale.

The steps count from the ceiling minus your machine's margins: the config's `PRESSURE_MARGIN`, `STEP_NO_NEW`,
`STEP_WIP_STOP` and `STEP_STOP_ALL` (15, 7, 4 and 2 unless you set them; a large plan may want 7, 4, 2 and 1).
`lane-control budget steps` prints the percent each step starts at.

**With no usage feed at all** (only a self-hosted gateway): there is no budget to meter and the caps are the limit.
In the copy, set the feed under `BUDGET_USAGE` to empty (`[main]=""`). Then `budget-state` prints
`budget-state: no metered budget (no usage feed in the config): no budget steps; the caps are the limit` and exits 0,
and night check-ins still go out.

### 2.3 OpenCode on a self-hosted gateway: tell OpenCode about it

Skip this if you use Claude only. Do it before step 3: `lane-control machine setup` and every OpenCode role start on the
provider named here. Models are named by the gateway's aliases, such as `chat` and `code`.

1. OpenCode's config, `~/.config/opencode/opencode.json`, names the gateway, with the key as a reference to an
   environment variable (never the key itself), and a default model:

   ```json
   { "model": "litellm/chat",
     "provider": { "litellm": { "npm": "@ai-sdk/openai-compatible",
       "options": { "baseURL": "http://127.0.0.1:4000/v1", "apiKey": "{env:LITELLM_API_KEY}" },
       "models": { "chat": {}, "code": {} } } } }
   ```

   The alias `chat` is then `litellm/chat` in OpenCode. The `"model"` line matters: Orca passes no model to an
   OpenCode automation, so the four machine automations (night manager, lane sweep, machine check, away watchdog) run on whatever
   OpenCode's default is. Without that line OpenCode picks a model itself, and on a machine that has only the gateway
   it may pick one that does not exist.

2. The agents get the key from the environment of the program that starts them, which is Orca. Quit Orca fully, set
   the variable in a shell, and start Orca from that shell (or set it where your login or desktop session starts
   apps):

   ```bash
   export LITELLM_API_KEY=<your gateway key>
   ```

   Then check it from a terminal inside Orca, which prints nothing secret:

   ```bash
   test -n "$LITELLM_API_KEY" && echo set
   ```

   You should see `set`. If you see nothing, Orca kept an older environment: quit it again, including a background
   runtime if it left one, and start it from the shell that has the variable. Whether closing the window alone is
   enough has not been tested here; the check above is the proof.

3. Check the gateway answers (the key stays in your shell):

   ```bash
   curl -s -H "Authorization: Bearer $LITELLM_API_KEY" http://127.0.0.1:4000/v1/models
   ```

   You should see JSON that lists `chat` and `code`. If not, the gateway is down, or the URL or key is wrong.

## 3. Set up the machine

Once per machine. It makes the machine coordinator and four small automations (night manager, lane sweep, machine
check, away watchdog), and checks the usage feed.

Claude on this machine:

```bash
lane-control machine setup
```

No model is built in, so the first run asks two things: the machine coordinator's model, as `claude/<model>` (for
example `claude/sonnet`), and the model for the automations (for example `sonnet`). To answer up front: `lane-control
machine setup --machine-coordinator claude/sonnet --automation-model sonnet`, or set `MACHINE_COORDINATOR=` and
`AUTOMATION_MODEL=` in `machine.conf`. A later run keeps what the machine has and changes no automation's model unless
you add `--replace-automation-model`.

Claude through a gateway: **do this before `lane-control machine setup`.** An alias such as `sonnet` can only be checked
once it is mapped to a name your gateway lists; unmapped, `lane-control machine setup` asks whether to write it
unchecked, and without a terminal writes nothing. First run `model-env` (it asks for the gateway, its model names and
the auto-mode classifier model), with your gateway key set in that shell. Add the line it prints to your shell profile,
restart Orca from a shell that has the values, and check with `model-env --check`. Details: [the model
environment](../orchestrators/native-orca/setup.md#the-model-environment-claude-through-a-gateway).

OpenCode only, on a gateway (the machine coordinator and the automations then run on OpenCode; step 2.3 comes first):

```bash
lane-control machine setup --machine-coordinator opencode/litellm/chat
```

You should see one line per step, in the shape `<step>: <state> <detail>`. The states are, for example, `created`,
`exists`, `updated`, `ok`, `missing`, `stale` and `warning`. Among them:

- `machine.conf: created ~/.config/lane-control/machine.conf (fill in COORDINATORS and RUNNER_REPOS)`
- `bd: exists (1.0.4, floor 1.0.4)`
- `usage feed: ok ...`
- `orca folder: created ...` and the machine coordinator started in an Orca terminal titled `machine coordinator`.

Every step says `exists` on a re-run, so running it again is safe. `--no-start` sets up without starting the coordinator.

If not:
- `bd: missing` or `too old`: install or update bd the way you installed it, then re-run.
- `usage feed: missing` or `stale`: on Claude, the status line must write `~/.claude/usage-history.jsonl` (step 2.2).
  Budget steps stay unknown and night check-ins stay off until it does. With no metered budget at all, an empty feed
  in the config (step 2.2) is the answer.
- The machine coordinator started before OpenCode knew the gateway (you ran this before step 2.3): finish step 2.3,
  then close the `machine coordinator` terminal in Orca and run `lane-control machine setup` again, which starts it.
- An automation of an earlier hand-made setup (`night-manager`, `lane-sweep`) is reported with the command to remove it.
  Nothing is doubled or replaced for you.

Then open `~/.config/lane-control/machine.conf` and fill in `COORDINATORS` after step 4 (one line per project:
`<project> ~/code/<project>`), so the night manager knows whom it may wake. Night hours, idle minutes and the length of
`lane-away on` are in the same file. Nothing from it goes in a repo.

Check later: `lane-control machine report --last` prints what the last 30-minute check found; `lane-control machine
report` alone looks now, read only, so the automation still passes on what it finds.

## 4. Set up a first project

The short way is one line. Open the project's folder in Orca (a new project can be an empty folder), start a Claude
Code or OpenCode session there, and give it the line this prints:

```bash
lane-control onboard
```

It prints `Read <path>/ONBOARDING.md and follow it.` ([ONBOARDING.md](../ONBOARDING.md)). On a machine without
lane-control yet, point the session at `ONBOARDING.md` at the root of the lane-control repo on GitHub instead. The
session:

1. installs what is missing,
2. asks you at most four questions,
3. gives you one block to paste into a terminal: the steps that ask you yes or no, such as the commit of the adapted
   files and Claude's folder question,
4. ends once the project's coordinator runs.

The coordinator then brings you the project's own decisions, starting from the session's suggestions: a remote repo,
beads, what to build first.

The rest of this step is the manual way, and the reference for what the onboarding runs. `lane-control project setup`
with no repo sets up the git repo of the folder you are in: native Orca, Claude, the default tiers. Its rare options (a
gateway, the adapting agents) are listed by `lane-control project setup --help --advanced`. A project on an SSH host (a
box) is `lane-control box setup <repo> <host>`; its options (the tunnel, the pairing, Orca's server there) are listed by
`lane-control box setup --help`.

`lane-control project setup` onboards one repo in one run. A repo with no remote is offered a private GitHub repo as
origin. A project with no beads is offered new ones in a private `<project>-beads` repo. Never run `bd init` in the project
itself, because bd 1.x commits `.beads` there. Where beads lives and how it is backed up:
[core/issues.md](../core/issues.md), "Where beads lives".

```bash
git clone <project repo URL> ~/code/<project>
```

First choose the tier table. Two paths: A for Claude, B for OpenCode on a self-hosted gateway. Both write the same
kind of file, the project's own tier table, outside the repo.

### 4A. Claude

Do nothing: the default table is used.

| tier | harness | model | for |
|---|---|---|---|
| swift | none | - | skipped |
| standard | claude | sonnet | everyday lanes |
| deep | claude | opus | careful lanes, reviews |
| top | none | - | skipped |

Then run the setup:

```bash
lane-control project setup ~/code/<project>
```

### 4B. OpenCode on a self-hosted gateway

Do step 2.3 first (the gateway in OpenCode's config, the key in Orca's environment). Nothing is refused by model or
harness, and the table is yours to edit.

1. Let `lane-control project setup` suggest the table from the gateway's model list. It needs the clone from above, and
   the key variable set in the shell you run it in:

   ```bash
   lane-control project setup ~/code/<project> --suggest-tiers litellm
   ```

   You should see `gateway: read <n> models at http://127.0.0.1:4000`, each alias with the model behind it, a suggested
   table, and the question `Write this as the tier table of <project> (...)? [y/N]`. Answer `y`. The table looks like this:

   ```
   tier      harness   model          permission
   swift     none      -              -
   standard  opencode  litellm/code   -
   deep      opencode  litellm/code   -
   top       none      -              -
   ```

   Edit it if you want other aliases: save the printed table to a file, change it, and give it to the setup below
   with `--tiers <file>`. The suggestion warns when the lane tools installed on this machine are older than this
   checkout. That is fixed by the setup below, or by [updating an existing host](#updating-an-existing-host).

   If not: `the gateway key's environment variable ... is not set` means the variable is missing in this shell.
   `has the apiKey ... written in it` means the config holds the key itself, which is never used: write it as
   `{env:LITELLM_API_KEY}`. Without a terminal it writes nothing and exits 3.

2. Run the setup with OpenCode as the coordinator and the reviewer:

   ```bash
   lane-control project setup ~/code/<project> \
     --coordinator opencode/litellm/chat --reviewer opencode/litellm/code
   ```

   A later run keeps the table you accepted. Do not pass `--adapter` or `--adapt-reviewer`: they must be Claude models
   (the defaults, `claude/sonnet` and `claude/opus`), and setup refuses anything else with exit 2: `--adapter
   and --adapt-reviewer must be claude/<model>`.

**Onboarding a new project needs Claude on that machine.** The adapting agent and its reviewer are always Claude, so the
first `lane-control project setup` of a project fails with `claude not on PATH, but the onboarding agents use it` on a
machine without it. (Making onboarding run on OpenCode is planned work; this step will change when it lands.) What a
machine with only OpenCode can do today:

- **The project is already onboarded** (its `.lane-control/` files and `AGENTS.lane-control.md` are committed on the
  default branch). Clone or pull it and run the command above. You should see `adapt: exists .lane-control/ is
  committed`, and no Claude is needed.
- **The project is new.** Onboard it once on a machine with Claude: `lane-control project setup ~/code/<project>
  --no-start`, answer `y` to the commit and the push. Then pull it on the OpenCode machine and run the command above.
- **No machine with Claude at all.** `--skip-adapt` runs the rest of the setup without Claude, but it writes none of
  the project's lane-control files (no path map, no `AGENTS.lane-control.md`), and the coordinator is told to read
  them. That is a stopgap, not a setup. (Read from the source; not run.)

### What the setup does, and what you should see

In order, roughly:

0. Before it changes anything, a preflight reads everything the run needs and lists it, one `preflight <item>:` line
   each: `engine` (Orca ready, the coordinator's harness and claude on PATH), `checkout`, `remote`, `beads`, `.beads`
   (beads files tracked in the project, as `bd init` leaves them), `files` (uncommitted `.gitignore` or `AGENTS.md`,
   git's user), `trust` (Claude's folder question) and `commit`. Each says `ok`, `asks` (it asks you below), `note`
   (it goes on without it; the line says what to do) or `stop`. Any `stop` ends the run there, with every stop in one
   list and nothing changed, so one more run does it. `lane-control project check` prints the same list and changes
   nothing. Run without a terminal (from an agent), it ends with `commands only you run`: the line to paste in yours.
1. With no origin remote (a repo Orca has just made), it offers `This project has no remote ... Create the private
   GitHub repo <account>/<project> and add it as origin? [y/N]`. The onboarding commit is pushed there later in the
   same run. Then it reads the integration branch's protection (reads only). Turn on branch protection if it says
   none.
2. It looks at the repo's beads, and may ask to change them. A plain `.beads` folder (what `bd init` makes) is offered
   a move: `Move <repo>/.beads to a private repo <owner>/<project>-beads ...? [y/N]`, then `Create the private
   GitHub repo ... now? This publishes beads data to GitHub (private). [y/N]`. Stop agents that write to beads first.
   Yes to both creates the private repo, copies the folder there, pushes it and links `.beads` to it; the old folder
   is kept beside it. No to either changes nothing, and beads stays local with no off-machine copy (the setup says so).
   With no beads and a private beads repo already on GitHub it offers `Restore beads: ...? [y/N]` instead. With no
   beads and no beads repo yet, it offers `This project has no beads. Start them: ...? [y/N]`. Yes creates the private
   repo (`<origin owner>/<project>-beads`, or your gh account's when there is no GitHub origin) and runs `bd init` in a
   new checkout of it at `~/code/<project>-beads`. Both are pushed, and the project's `.beads` is a git-ignored link to
   it, so nothing about beads is committed in the project.
3. On a project not onboarded yet, an adapting agent (Claude) writes the project's lane files, and a reviewer checks
   them. Then it asks `Commit these files and run the Orca setup? [y/N]`. Answer `y`; on no, or without a terminal,
   nothing more runs and it exits 3. An onboarded project says `adapt: exists` and skips this.
4. It may ask to commit a drafted `orca.yaml` and to push the default branch. Say yes to the push: Orca cuts lane
   worktrees from `origin/<branch>`.
5. `orca-repo: created ...`, `lane-tools: created ...` and the skills (`native-orca-lanes`, `component-gallery`,
   `away-improve`, each a link into the installed tree), `settings: created ...` (the project's values; the personas
   are read in place), `tiers: created ...`.
6. A report on Orca's cleanup rules, and GitHub's "Automatically delete head branches" (`[Y/n]`: Enter turns it on).
7. The coordinator starts in an Orca terminal titled `<project> coordinator`, and the last line is
   `summary: <project> · native Orca · orca repo <id> · sessions <project> coordinator`.

Check the table the project now has:

```bash
lane-control project show ~/code/<project>
lane-tier <the lanes.tsv path that --show prints> standard
```

You should see `harness=claude model=sonnet permission=inherit` (path A) or `harness=opencode model=litellm/code
permission=-` (path B). `lane-tier ... swift` exits 3 and says to skip it, because its harness is `none`.

If not:
- `claude not on PATH` or `opencode2 not on PATH`: the coordinator's engine is not installed for this user.
- A re-run reports `exists` for what is done, so a run that stopped halfway is safe to run again.
- `--no-start` does everything but start the coordinator; start it later with `lane-control project start
  ~/code/<project>`.
- Claude asks `Do you trust this folder?` the first time; `--trust-folder` answers yes for unattended runs.
- Orca's cleanup report: if it says no rule is on, turn on "Delete merged workspaces" at Settings -> Workspace Cleanup
  -> Cleanup rules, and "Delete released orchestration worker workspaces" beside it. On a box, do what its lines say
  instead (each project's own page, "Workspace cleanup" -> "Custom"): rules are per server. Setup never
  changes Orca's settings ([docs/orca-cleanup.md](orca-cleanup.md#rules-are-per-server)).

## 5. Start the coordinator and give it a first issue

The setup started it. In Orca, open the terminal titled `<project> coordinator`. After it has read its persona and
`AGENTS.md`, it says in one line that it is ready.

If the terminal is not there (you used `--no-start`, or Orca restarted): `lane-control coordinator start <project>`
(the same as `lane-control project start ~/code/<project>`; `<project>` is its folder or its name). It resumes the
recorded session. It first asks the live check whether the coordinator runs, and does one of three things:

- **running**: it says so and starts nothing.
- **recorded but dead** (a record or a terminal, and no live agent): it says so and starts it.
- **cannot tell** (an agent it cannot place, as after an Orca restore): it starts nothing, says what it found and exits
  1, so there is never a second coordinator. Look at the terminal it names: if the coordinator runs there, nothing is
  to do; if it is an empty shell, close it and run start again. If you can tell it is not running and the check cannot,
  `lane-control coordinator start <project> --force` shows what the check found (the terminal and the process it
  could not place), asks you once, starts it, and records in the project's settings store (`forced_starts`) how it
  was confirmed, from which terminal, and whether it started. `--force --yes` skips the question. Both are for a
  person at a terminal: they refuse when an agent may run them (an agent's marker such as `CLAUDECODE`, no terminal,
  an agent among the parent processes, or a terminal Orca marks as a worker's or an agent's), so run them in a plain
  Orca terminal, not through an agent. The check stops accidents and is no proof (an agent could open a fresh
  terminal), so the personas also forbid agents these forms. `--force` never starts a second one beside a
  coordinator that is proven to run: that is `lane-control coordinator restart <project>`.

`lane-control coordinator status <project>` says which of these it is, and `lane-control coordinator start machine`
(and `status machine`) does the same for the machine coordinator. On a box, add `--on <host>`: it runs the box's own
lane-control there over ssh, so the box's coordinator starts on the box (refresh the box first, `lane-control project
refresh <repo> <host>`, so it has these forms).

Make a small first issue and tell the coordinator, in its terminal:

```bash
cd ~/code/<project> && bd create "Add a short section on running the tests to the README"
bd ready
```

You should see the new issue in `bd ready`. Then type to the coordinator: `Take <issue id> as a lane.` You can also
just describe the job in words, and the coordinator files the issue itself.

You should see the coordinator check the gate (the issue, the tier from your path map, the budget, `lane-room`, a clean
and current checkout), then open a lane and say in one line which lanes run. If it holds the lane, it tells you
why. The usual reasons are no room (`lane-room`), a budget step, or a checkout that is behind or on another branch.

From a plain Orca terminal, without switching to the coordinator's: `lane-control lane new <project> <issue id>
[--tier swift|standard|deep] [--note "<one line for the brief>"]`. It sends the running coordinator one Orca message:
a request from `lane-control lane new` for a lane for that issue. That is no approval (an agent could send the same
words), so the coordinator asks you in its own terminal first (the command prints which), then gates, briefs,
reviews and merges it as any lane. It sends nothing when the coordinator is not running or cannot be tied exactly
to its terminal and Run, refuses when an agent may run it (as `--force` does), and never starts a lane itself.

## 6. Watch a lane, its report, review and merge

You do not need to poll. The lane's report wakes the coordinator, and the coordinator tells you.
`lane-control lane list <project>` shows each lane in Orca's worker list, one line each: lane, issue, PR, CI and how
long its terminal has been quiet. The worker shown is the lane's own (the current dispatch of the chain that began it),
never its reviewer. The issue comes from the PR title's `(<id>)`, or before there is a PR from the lane brief's `(bd
<id>)`. The PR is found by the lane's branch name. A lane Orca recreated has a local `<name>-2` branch no PR is named
after, so next comes the PR whose head commit is the lane's HEAD, only if it is from this repo and its branch is
`<name>`. `no PR found for <branch> @<commit>` means both found nothing, and `could not check` that GitHub could not be
asked. `lane-control lane status <project>` shows each in full (worker,
task, liveness, branch, and any reviewer on it, named as such).

- In Orca, a new worktree appears under the project. Its card carries a comment `<KEY> <tier> <harness>/<model>: <one line>`.
- The lane works, merges `origin/<base>` into its branch (never rebase), runs the project's checks and opens a PR.
- It reports once, at the end, in at most six lines:

  ```
  <KEY> succeeded|failed|blocked|NEEDS_STANDARD|NEEDS_DEEP: <one line>
  branch <b> · PR #<n> · ci passing|pending|failing · base <BASE> @<sha7>
  gates: <command> ok|fail, ...
  deviations: none | <one line each>
  filed: none | <issue ids>
  agents-md: none | <one line>
  ```

- `NEEDS_STANDARD` or `NEEDS_DEEP` means the lane stopped instead of guessing. The coordinator reopens it one tier up.
- The coordinator does not trust the numbers. It reads the diff and reruns the fast checks. When the project's risk rules
  call for it, or whenever you ask, a reviewer on a different model reviews the exact commit. Its findings come back as
  `### <ID> [blocker|major|minor|nit] <title>`, and the lane fixes every blocker and major one (two rounds at most; if the second still holds one, the findings
  become issues, the PR is parked with them quoted and you are asked what to do).
- Read the PR yourself: `gh pr view <n> --web`, or ask the coordinator for its summary.

If a report does not come: ask the coordinator, in its terminal, what the lane waits for. A lane that cannot report
(for example after an Orca restart) is covered in
[the remote doc](../orchestrators/native-orca/remote.md), "A dispatch that can no longer report".

When you are happy, say so in the coordinator's terminal: `Merge <KEY>-<n>.` Only your own words in its terminal count;
a message relayed by another agent never does.

## 7. Close it

The coordinator closes the lane after your yes, in this order, and tells you:

1. `gh pr merge <n> --merge --match-head-commit <full head sha>`: a merge commit, pinned to the commit that was reviewed.
2. `bd close <id>`, then `bd dolt push` (the backup of issues and memories).
3. It releases the lane's worker and stops the reviewer.

Orca's own cleanup rule then removes the merged worktree and branch. Check it yourself, read only:

```bash
bd show <id>                              # status: closed
orca-ide workspace cleanup preview --json # the lane's row says evaluation.reason: merged, until Orca removes it
```

If its row has no `evaluation.reason` (cause `rules-off`, `project-off` or `no-rule-matched`), no rule takes it, and the coordinator
removes the clean, merged worktree by hand or asks you ([docs/orca-cleanup.md](orca-cleanup.md)). You never need to delete a lane's worktree yourself.

## 8. Where to go next

- **Let it work while you are away:** [docs/away-improve.md](away-improve.md). It is off until you run `lane-control
  improve on`. Presence alone is `lane-away on` (night hours check in on idle coordinators); it never starts improve
  mode.
- **Put a project on an SSH host:** run `ssh example-host` once by hand, then `lane-control box check
  ~/code/<project> example-host`: it lists every prerequisite (ssh, Orca on both sides and their versions, pairing both
  ways, the tunnel, the agent and the gateway key on the host) and changes nothing. Then `lane-control box setup
  ~/code/<project> example-host`, driven from this machine's Orca
  ([orchestrators/native-orca/remote.md](../orchestrators/native-orca/remote.md)). For the host's coordinator to run
  lanes here it needs a link to this desktop's Orca. Setup makes it for you with `orca pair`, once you say yes: first it
  says what the link grants (terminals here, so any command as you on this computer, which can reach your screen too),
  that its `--rotate` ends every other unused access link of this Orca, that this desktop's Orca will then listen on
  every network interface (revoking does not narrow that; restarting Orca does), and how to revoke it. To keep the
  desktop on loopback, answer no (or pass `--pair-by-hand`) and make the link by hand in Orca instead: Settings >
  Servers > "Share this computer", choosing 127.0.0.1, then paste it at setup's hidden prompt (with `--pair-by-hand`
  setup gives these steps before it starts, so you can make it while it runs).
- **Cleanup and branches:** [docs/orca-cleanup.md](orca-cleanup.md).
- **Run OpenCode lanes in a sandbox:** `lane-control machine setup --sandbox`, then set the custom command
  `lane-control machine setup --check --sandbox` names in Orca's Settings -> Agents, then add the project to
  `SANDBOX_PROJECTS` in `machine.conf` ([the sandbox](../orchestrators/native-orca/setup.md#the-opencode-lane-sandbox-phase-1)).
  It keeps a lane away from your secrets and other repos; the internet, CI with a read-only token, and your own
  sessions stay open in phase 1.
- **More projects and models:** repeat step 4 per repo; tiers and routing are in [core/model-routing.md](../core/model-routing.md).
- **Everything else:** [docs/README.md](README.md).

## Commands only you run

Some commands refuse an agent session or ask you yes or no, so they need your own terminal (in Orca, a terminal tab).
Agents print them for you to paste. `lane-control person-only` prints this list (its one source is `PERSON_ONLY` in
core/frontdoor.py), and when a setup run needs one of them it prints them together at its end, under `commands only
you run`, ready to paste; the onboarding session gives you its ones in one block.

| Command | Why it is yours |
|---|---|
| `lane-control project setup [<repo>]` | asks you: the remote, beads, Claude's folder question, the commit of the adapted files, the push. It does not refuse an agent session, so agents print it for you and never run it |
| `lane-control box setup <repo> <host>` | asks you what project setup asks, and whether this machine's Orca may pair with the box; like project setup, agents print it for you |
| `lane-control box container up\|pair\|start\|check\|status\|down <project>` | runs Podman, which works only outside an agent sandbox, and never hands an agent its socket (that would let it mount your home); it refuses an agent session |
| `lane-control box container runner install\|uninstall` | the trial runner: once installed, a request the coordinator writes (`runner request`) runs a fixed plan of the verbs above for two scratch boxes, from a pushed branch head, as you, with Podman; it refuses an agent session |
| `lane-control machine setup` | asks you for the machine coordinator's model and Claude's folder question; like project setup, agents print it for you |
| `lane-control project extras add\|remove ...`, `lane-control machine extras add\|remove ...` | refuses an agent; then restart each coordinator, since a coordinator reads its extras when it starts |
| `lane-control coordinator restart <project>` | refuses an agent, in one line naming this command; asks the coordinator to stop, then starts it again. A changed persona needs none: `lane-control coordinator reread <project>` |
| `lane-control coordinator start <project> --force` | refuses an agent; only when the live check cannot tell, and asks you once |
| `lane-control lane new <project> <issue>` | refuses an agent; the coordinator confirms with you |
| `lane-control lane approve-ci <lane> <sha>` | lets a sandboxed lane's CI change through |
| `lane-control project gate\|hook ... --skip-hook <name> --reason <why>` | refuses an agent; skips one failing hook once, recorded with the reason |
| `lane-control sandbox off`, `lane-control sandbox mask off`, `lane-control sandbox allow <private address>`, `lane-control sandbox mcp allow <name>`, `lane-control sandbox mcp drop <a denied name>` | refuses an agent (it is typed in your terminal): each widens what sandboxed agents reach (the opt-out from srt, the mask, a private address, an MCP server, a deny taken away) |
| `lane-control budget ceiling <pct>` | only on your word |
| `lane-control ratchet on` | only on your word |

`lane-control coordinator start <project>` works from an agent session: it starts the coordinator only when it is not
running. After an extras `add` or `remove`, restart each coordinator that should have the change
(`lane-control coordinator restart <project>`).

## Start a coordinator from Orca (optional plugin)

A small Orca plugin adds the palette command `lane-control: start a coordinator` and a sidebar panel with the
project's coordinator, lanes and budget. On a project lane-control is set up for, the command starts its coordinator;
on any other, it opens an agent there with the onboarding prompt. Install it yourself, in your own terminal:

```bash
orca-ide plugin install ~/.local/share/lane-control/current/orchestrators/native-orca/plugin
```

Orca lists what the plugin may do (its worker has your user account's access to this computer; it asks to read your
workspaces and to start agents) and prints the command again with `--approve <fingerprint>`: run that one if you want
it. It runs on this computer's projects only. Without lane-control installed yet, updating and removing it, and
everything it runs: [the plugin's README](../orchestrators/native-orca/plugin/README.md).

## Adding extras

Give your agents more: a skill, an MCP server, a lane persona of your own or a plugin. One project, or every project on
the machine:

```sh
lane-control project extras add ~/code/<project> --mcp github --env GITHUB_TOKEN -- npx -y @modelcontextprotocol/server-github
lane-control project extras add ~/code/<project> --persona migrations --prompt-file ~/notes/migrations.md --tier deep
lane-control machine extras add --skill https://github.com/<owner>/<repo>.git@<full commit>:skills/<name> --for lanes
lane-control project extras list ~/code/<project>    # every extra, and who gets it
lane-control project refresh ~/code/<project>        # puts them in place; restart the coordinator to load its own
```

Run `add` and `remove` yourself, in a terminal. `--for lanes|coordinator|reviewer|all` says who gets one (default
all). A secret is never stored: name it with `--env` and keep its value in the agent's own environment. Lanes get
theirs when the coordinator starts them; `lane-control project check` says what is missing or changed. More: [how the
parts fit](how-it-fits.md#extras).

With OpenCode, after setup and after every OpenCode upgrade, run `opencode mcp list` in the checkout (or a lane's
worktree) and see each MCP server connected. Right after OpenCode's server starts, the first run may say "No MCP
servers configured": run it again.

Hooks are your own scripts that lane-control runs at a moment of a lane's life, not an agent's extras:

```sh
lane-control project extras add ~/code/<project> --hook gate --script ~/hooks/integration-tests.sh --timeout 1200
lane-control machine extras add --hook after-merge --script ~/hooks/notify.sh
lane-control machine extras add --hook on-report --script https://github.com/<owner>/<hooks>.git@<full commit>:notify.sh
lane-control project hook ~/code/<project> on-report --lane APP-3 --outcome succeeded   # try one now
```

The events: `after-setup` (end of setup or refresh), `lane-start` (a lane's worktree is ready, before its agent
starts), `gate` (before the coordinator merges: a failing one means not green, and the ratchet's away-merge refuses),
`after-merge` and `on-report` (a lane's report, or the away watchdog's escalation); a failing `after-merge` or
`on-report` only warns. A script gets its facts as `LANE_HOOK_*` variables (project, PR, head sha, lane, issue,
outcome, ...), never a secret and no argument, and runs in an empty folder of its own, never in a lane's worktree,
with a timeout (default 10 minutes). Keep it outside every project repo; it is pinned by its hash (or commit), so
after editing it, add it again. Its exit code and last 20 lines are shown (with known secret shapes masked: still,
never print one). A broken gate or lane-start hook blocks until you fix or remove it; for one run, a person can pass
`--skip-hook <name> --reason "<why>"` (recorded). More: [hooks](how-it-fits.md#hooks).

## A lessons store (optional)

[Basic Memory](https://github.com/basicmachines-co/basic-memory), a Markdown-plus-SQLite MCP server with a CLI, can
keep one private log of lessons that your code projects share. Without it nothing changes: lessons go to the machine
coordinator.

1. Make its project once, in a private folder that is in no public repo:

   ```sh
   uvx basic-memory@1.0.0 tool project create --name lessons --path <notes folder>
   ```

2. Name it in `~/.config/lane-control/machine.conf` (the project's name is yours to choose; empty is off):

   ```sh
   LESSONS_STORE="basic-memory:lessons"
   ```

3. In your own terminal (`extras add` refuses an agent session), give each project's coordinator its MCP server,
   pinned, under Claude Code and OpenCode alike, then refresh each project:

   ```sh
   lane-control machine extras add --mcp basic-memory --for coordinator -- <absolute path to uvx> basic-memory@1.0.0 mcp --project lessons
   lane-control project refresh ~/code/<project>
   ```

   The server is pinned to the lessons store: `--project` (the name from step 2) limits its tools to that one Basic
   Memory project, and with a name Basic Memory does not know it does not start. Lanes and reviewers get no Basic Memory
   tools from it: `--for coordinator` keeps the server, with its write and delete tools, from them.

   **Take Basic Memory out of your user settings.** A Basic Memory server in your own user settings of Claude Code or
   OpenCode reaches every lane and reviewer, with write and delete tools over all your Basic Memory projects, whatever
   the command above says: remove it there and let the coordinator-only extra carry it. If you keep one, pin it there
   with `mcp --project lessons`; lanes then still get its write and delete tools, over the lessons store. To check, run
   `claude mcp list` and `opencode mcp list` in a lane's worktree: with it removed, neither shows a Basic Memory server.

4. Restart each coordinator, also in your own terminal (`lane-control coordinator restart <project>` refuses an agent
   session): a coordinator started before step 3 has no Basic Memory server. Then check that the server shows connected: `/mcp` in the coordinator's Claude session (it
   is given to that session at launch), or `opencode mcp list` in the project's checkout, where an OpenCode coordinator
   reads it.

How it is used: each project's coordinator writes the notes with `lane-control lessons add` (the CLI underneath, so it
is the same under Claude Code and OpenCode) and searches the lessons store before a brief (`lessons search`,
`lessons read`); the machine coordinator dedupes it in its weekly lessons merge. `lessons search` and `lessons read`
reach that one Basic Memory project and nothing else you keep there; lanes never write, and `lessons add` refuses a
sandboxed lane and a linked git worktree, so run it from the main checkout. One folder per topic (tooling/opencode,
tooling/orca, ci, nixos), the project the lesson came from as a `project:` tag. A note holds a title, a one-line rule,
why, how to apply, that tag and the date: no hosts, IPs, usernames or private paths, and no secrets; `add` refuses the
ones it recognises (a scan proves nothing: read your note first). The lane-control repo stays the binding doctrine (a
lesson that changes how lanes run goes there through a lane, and its note links the PR), `bd remember` holds one
project's state, and a session's auto memory only the harness's own preferences. Basic Memory's lifecycle hooks stay
off: they exist for Claude Code and Codex only, with no OpenCode parity.

## Updating an existing host

Each machine and each box has one installed lane-control: the whole repo at one commit, in
`~/.local/share/lane-control/<sha>/` (`$XDG_DATA_HOME` when set), with a `current` link to the one in use. The
personas and skills are read in place from `current`: a project keeps only its own values in a generated
`.lane-control/settings.md` (beside its `project.md` and `additions/`, which are yours and stay), its `CLAUDE.local.md`
(or OpenCode's plugin) points at the shared persona plus those files, and each skill in `~/.agents/skills` (and
Claude's and OpenCode's skill folders) is a link into `current`. The lane tools in `~/.agents/bin` are links into it
too. Old trees are kept: a running lane may still read one. So every project moves together; there is no per-project
pin.

Run it in an Orca terminal (Orca sends the coordinators' messages only from its own terminals), from the checkout:
an install from before this command has no `update`, and `lane-control` on your PATH is that install's.

```bash
cd ~/code/lane-control && git pull
scripts/lane-control update --dry-run   # per project and the machine coordinator: what would change; writes nothing
scripts/lane-control update             # install, refresh every project and the machine coordinator, tell them
```

`lane-control update` (`--version <sha or tag>` for another commit, `--from <checkout>` for another checkout):
- installs the commit as `current` (no network; uncommitted changes are never installed; a failed install exits 1
  and changes nothing);
- runs `lane-control project refresh` for every project in the settings stores on this machine, with the new tree's
  own scripts: settings.md, the skill links, the hooks and the anchor, each project's `project.md`, additions and
  settings kept as they are;
- runs `lane-control machine refresh` for the machine coordinator, in the folder machine setup noted, else the folder
  its automations run in. It adopts that folder's Orca automations by name (night manager, lane sweep, machine check
  and the like) and makes no duplicate; it changes a precheck or prompt only where it is exactly lane-control's own
  text from an earlier version or another tree. One you wrote or added to is kept, and its line shows the change to
  make by hand; the dry run lists each change;
- tells each running coordinator by Orca message to reread its persona files (`lane-control coordinator reread
  <project>|machine` does that one at a time); nothing is typed into a terminal, and nothing needs a restart;
- prints one block per project and a last line: `update: did <sha>; <n> project(s) refreshed`. It exits 1 and the
  last line names each coordinator it could not tell and each failed refresh; it also names a machine coordinator it
  did not find. A box is not moved: its line names the command for each of its projects not refreshed at the new sha
  (below).

Moving from a version that rendered the personas into each project: the first update replaces each rendered
persona in `.lane-control/` (coordinator, reviewer, design reviewer, debugger) with a few lines that send a session
still reading it to its new files. The coordinator's go at its next start, the others at a refresh a day later; a file
there that lane-control did not write is left alone. A copied skill folder becomes the link. Restart a coordinator
only after an extras change: `restart: needed ...` says so.

```bash
lane-control status                            # the installed sha, the checkout's, and whether they differ
lane-control doctor                            # every project, link, skill and box against the install, with what to run
```

### A project that runs on Claude and should move to the gateway

`--refresh` keeps the engine each persona was set up with, so it never moves a project. Run the setup with the new
engine instead (step 2.3 first, and the key set in the shell you run these in):

```bash
cd ~/code/lane-control && git pull
lane-control project setup ~/code/<project> --suggest-tiers litellm      # answer y: it replaces the old table
lane-control project setup ~/code/<project> --coordinator opencode/litellm/chat --reviewer opencode/litellm/code
lane-control project stop ~/code/<project>
lane-control project start ~/code/<project>
```

- The second command stores the new engines, writes settings.md, and links the current lane tools and skills (so
  it also does what `--refresh` does). It needs no Claude when the project is onboarded. It leaves the running
  Claude coordinator alone (`session coordinator: exists`), which is why the stop and start follow.
- `start` runs the coordinator on OpenCode. A recorded Claude session is not used: it starts fresh and reads
  `handover-latest`, which `stop` asked the old coordinator to write.
- An OpenCode coordinator takes only the permission modes `auto`, `bypassPermissions` or `default`. A project set up
  with `acceptEdits`, `plan` or `dontAsk` is refused with exit 2 and the reason; add `--permission-mode auto` to the
  second command.

### A box driven from a desktop

A box has two connections, both tunnels started on the desktop ([how the parts fit](how-it-fits.md#a-box-two-directions)):
`orca-tunnel-<host>` (`ssh -L`, direction 1: the desktop controls the box, made by `orca-host-install --pair`) and
`lane-tunnel@<host>` (`ssh -R`, direction 2: the box's coordinator starts lanes on the desktop, made by
`lane-control box setup` before it sends the box its link to the desktop).

A box set up with `lane-control box setup <repo> <host>` has no lane-control checkout of its own. It gets the
desktop's installed tree, whole and at the same sha, in its own `~/.local/share/lane-control/<sha>/` with its own
`current` link, on every `lane-control box setup <repo> <host>` run (sent over ssh; kept when the box has that sha
already; [the remote doc](../orchestrators/native-orca/remote.md)). So update it from the desktop:

```bash
cd ~/code/lane-control && git pull && scripts/lane-control update   # this machine; each box line says what follows
lane-control box check <repo on the host> example-host         # what is missing; changes nothing
lane-control project refresh <repo on the host> example-host
```

Then, in an Orca terminal on the box, `~/.local/share/lane-control/current/scripts/lane-control coordinator reread
<project>` tells its coordinator to reread its persona files.

`--check` also says when the box's Orca and this desktop's differ (`check versions: warn`): keep them on one version.

The box gets the tree (`lane-control: copied <sha> on example-host`) and the box's own `--refresh` runs there (lane
tools and skills as links into the box's own `current`, where its personas are read). A box set up before has its old
copy in the same folder; it stays and is no longer used. The box has the whole tree, so `lane-control project stop|start|rest|wake` and
`--suggest-tiers` are there too, under `~/.local/share/lane-control/current/scripts/`. To restart the box's coordinator,
tell it in its terminal to write its handover, close its terminal in Orca (it shows in your window), then run
`lane-control box setup <repo on the host> example-host` again: it starts the missing coordinator, which reads
`handover-latest`. (From the source; not run.) A persona change needs no restart, only the reread above. To move a
box to a gateway, the simpler way is a lane-control checkout on the box itself: clone it there and use the second
case.

If not: `lane-control project stop` refusing and naming a lane means wait for the lane, or ask the coordinator to finish
or park it. Never stop a live lane without your word.

## Stopping

- **One project's coordinator:** `lane-control project stop ~/code/<project>` (it hands over, then closes the terminal;
  it refuses while a lane or reviewer runs). To start it again fresh at once, `lane-control coordinator restart
  <project>`: it sends the coordinator an order with a one-time code, and the coordinator finishes what is in hand,
  writes its handover, backs up and, as its last step, replies `ready to stop <code>` (or `not now: <why>`, for
  example during a merge). Only that reply closes it; then it is started again. No reply within `--wait` (default 10
  minutes), or any other way out before the stop (an Orca error, Ctrl-C), closes and starts nothing and sends `carry
  on` first. Each step is said. Like stop, it refuses while a lane of its Run runs (here or on a box) and runs from an
  Orca terminal; like `--force`, it is a person's only. `lane-control project rest ~/code/<project>` stops no agent: it only makes
  the night manager skip the project, and `lane-control project wake ~/code/<project>` undoes it.
- **A running lane:** ask its coordinator. It stops a live lane only on your word, and puts the issue back to open.
- **Away modes:** `lane-away off` says you are back. `lane-control ratchet off` ends the ratchet (unattended
  improvement); what is running drains first ([docs/away-improve.md](away-improve.md)).
- **The machine coordinator and the automations:** close the `machine coordinator` terminal in Orca. The four
  automations wake coordinators at night, so remove them to stop that: `orca-ide automations list`, then `orca-ide
  automations remove <id>` for `night manager`, `lane sweep`, `machine check` and `away watchdog`. Running `lane-control
  machine setup` again makes them again. The CI limits follow presence through a user timer: `systemctl --user disable
  --now ci-presence.timer`.
