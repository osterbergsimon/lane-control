# native Orca: setup

Orca's own orchestration (runs, tasks, workers, messages), with no Cotal. Status and trial results: `record.md`.
Pin the Orca version you tested: Orca ships often and its orchestration commands change (`record.md`).
Where Orca has a feature that does the job, use it rather than adding lane-control code (README, Doctrines, "Use Orca
where we can"; what overlaps today: `docs/research/2026-11-25-orca-overlap.md`).

## Install
- The Orca desktop app on the workstation (on Linux its CLI is `orca-ide`; plain `orca` may be another program).
  Agents run as a normal user, never root.
- Always: beads (`bd`, bd 1.0.4 or newer: `lane-control machine setup` checks it and says how to fix it, never installs
  it), `gh` (authenticated), `jq`, `git`, bash, and the agent harnesses you use (Claude Code), signed in once as the
  user the agents run as.
- lane-control itself, installed once per machine: `scripts/lane-control install` from a checkout lays its last commit
  at `~/.local/share/lane-control/<sha>/` with a `current` link (`lane-control project setup` does it too when run from
  a checkout; `core/README.md`, "The install"). Personas name `.../lane-control/current`, never the checkout.
- The machine caps: `~/.agents/bin/lane-heavy` and `lane-room` (links into `.../lane-control/current/core/scripts/`;
  `lane-control project setup` and `lane-control install` make them, with `lane-limits.sh`, `lane-tier`, `design-shots`
  and `lane-control`).
- The lane skill, `skills/native-orca-lanes` (gate, lane, messages, report shape, review, close): `lane-control project
  setup` installs it with the caps in `~/.agents/skills/native-orca-lanes` (with the lane brief as its `brief.md`),
  linked into `~/.claude/skills` and `~/.config/opencode/skills`; `--refresh` puts back a changed or missing file.
  Orca's own `orchestration` guide (`orca-ide skills get orchestration`) stays the command reference.
- Check: `orca-ide orchestration --help` lists the commands below. `orca-ide status` answering `runtime_access_denied`
  (Orca 1.4.272 or later) means that command may not reach Orca (a sandbox, a file's permissions), not that Orca is
  down: run it outside the sandbox, and never restart Orca or run `orca-ide open` for it. `lane-control project setup`
  still reports it as an unreachable runtime.

## A project
`lane-control project setup` writes a short section
(`templates/agents-section.md`) into the project's `AGENTS.lane-control.md`, with one pointer line to it in AGENTS.md:
how the coordinator works on Orca's orchestration, the heavy-work rule and where the handovers live. The project's own
facts stay in its AGENTS.md (the policy: `../README.md`, "What lane-control writes into a project").

`lane-control project setup` also keeps the coordinator findable and honest. The main checkout's `CLAUDE.local.md` gets
a **persona anchor** (`core/anchor.py`): a session started there by hand is told to read the persona; workers and
headless runs are told to ignore it. Other lines in the file are kept and it is never committed. Where the folder has an
`AGENTS.md` and no `CLAUDE.md`, the anchor imports it, because Claude would otherwise stop reading it. `lane-control
project check <repo>` says whether the persona and anchor are as setup writes them. Whether the coordinator **runs** is
decided by its processes, never by a terminal's title or Orca's agent mark (both stay on an empty shell, as after a
server restart). Three answers: running (left alone); `recorded but dead` (`lane-control project start` clears the
record and starts it; the old terminal is left open for you to close); and `cannot tell`, when an agent that may be it
cannot be read or placed. After an Orca restore, a coordinator can run as `claude --resume <id>` in a sandbox whose
environment lane-control cannot read. Such an agent is ruled out when its command line names another session, Claude's
transcript for its resumed id is under other folders alone, it was given a prompt file outside the checkout, herdr's
process tree with no Orca holds it, or its working directory can be read and is outside the checkout; never when its
transcript is under this checkout or its readable working directory is in it. `cannot tell` starts nothing, so there is never a second
coordinator; if the terminal it names is an empty shell, close it and run again. When you can tell it is not running
and the check cannot, `lane-control coordinator start <project> --force` (a person at a terminal only) asks once,
starts it and records how it was confirmed (`forced_starts` in the settings store); it never overrides `running`.

### Onboarding a new project
Adapting a project to lane-control is the coordinator's first lane (EASE-5), not a step of setup: setup starts no agent
for it. For each repo of the project not onboarded yet (no committed `.lane-control/` with lane-control's section),
setup records one plain issue in that repo's own beads (an attached repo with none: the project's, and the item says the
coordinator carries its text into the brief), labelled `onboarding`, and makes the lane's own worktree, guarded. A
coordinator started now has the id in its first message; one already running gets a reread message (from an Orca
terminal; elsewhere setup prints `lane-control coordinator reread <project>`), and its persona (Onboarding) looks for
an open onboarding issue at every start, compaction and reread. It opens it before any other lane, on the deep tier,
gated and merged like any lane (`core/scripts/project-setup`, `record_onboarding`):

- **The guard.** The onboarding lane works only in the worktree setup made for it (`onboard-<repo>`, no setup script)
  and wrote two git-excluded files into before anyone starts there: `.claude/settings.local.json` and `opencode.json`
  (`onboarding_worktree`, `guard_texts`). They deny every `--private` glob, every git-ignored path and every `.env*`
  file but templates, in that worktree and in the main checkout (where the ignored files and `.env` live), to the
  lane, its later workers and its reviewer, who all start there on Claude. Claude: its Read and Edit tools are denied
  them, and the guard files; Claude's own sandbox is on (`failIfUnavailable`, `allowUnsandboxedCommands: false`), so
  its shell cannot read or write them either and cannot leave the sandbox; `orca orchestration send|ask|check` run
  outside it, never with a file flag; git's ways of printing a committed file (`git show`, `git log -p`, `git diff`,
  `git -C` ...) are denied. OpenCode gets no shell at all and the same read and edit denies, so the lane runs on
  Claude. **Sandbox off**: Claude's own sandbox holds the shell, and the lane cannot change the guard (its tools and
  its shell are write-denied it). It needs bubblewrap and socat on PATH: without them the lane refuses to start, and
  setup says so. **Sandbox on** (Orca's agents through lane-srt): lane-srt turns Claude's own sandbox off (it cannot
  nest) and srt holds the shell: the main checkout, where the ignored and `.env` files are, is outside every carve-out
  of the denied home, and srt write-denies both guard files in every worktree; the tool, git and report rules above
  still apply. **Not covered, in either mode**: a tracked file is in git's objects, which a commit needs, so a shell
  that reaches git another way than the denied commands (a script, an alias) can still print a tracked `--private`
  or `.env` file, and with the sandbox on, the shell can read the worktree's own tracked private files by path. The
  old headless agents had no shell at all; an Orca lane must commit, push and report.

- **The lane.** Its brief is the lane brief plus `templates/adapt/prompt.md`: it fills the four templates beside it
  (`.lane-control/project.md` and `routing.md`, `.lane-control/additions/coordinator.md` and `reviewer.md`), writes
  `AGENTS.lane-control.md` and AGENTS.md's pointer line with `adapter.py sections` (never by hand), and runs none of
  the project's code. Its PR body lists the questions it could not settle and the AGENTS.md edits it would make; the
  coordinator asks you one at a time, and an answer that changes a file is a fix round.
- **The review.** A reviewer on another model, with `templates/adapt/review-prompt.md` beside its persona: the same
  checks setup's own reviewer used to run, `adapter.py sections --check` among them. A finding marked `[safety]`
  (private data, weakened doctrine, smuggled instructions) is taken first. Fix rounds and their cap are the
  coordinator's usual ones.
- **Visibility is looked up, not guessed.** Setup reads it with `gh repo view` (read-only, 20 seconds at most) and puts
  it in the issue, with your `--private` globs, which the lane lists under Private data in `project.md` (its reviewer
  checks that). When gh cannot say, it is `unknown` and the lane treats the repo as
  public; a hand edit of the Exposure slot then needs the "(owner's answer)" mark, or a re-run's review flags it.
- **Once.** An open (or deferred) onboarding issue is never filed twice; a rerun rewrites its text when what setup
  knows changed (a `--private` added, the worktree made) and says so, and tells you to tell the coordinator when its
  lane already runs. A project onboarded before gets nothing new; `--readapt` records the item again for one (the
  lane keeps your edits), and `--skip-adapt` records none. With no beads, setup says so and a later run records it.
  A git-ignored `AGENTS.lane-control.md`, or files an unfinished onboarding of setup's old kind left uncommitted, stop
  the run in the preflight.

### Two repos, one coordinator: `--with`
For two repos that belong together (an app and its plugins repo), set up the main one and attach the other:
`lane-control project setup ~/code/<project> --with ~/code/<project>-plugins` (a git URL is cloned; repeat the flag for
more). The one coordinator is rooted at the main repo. An attached repo gets the per-repo work (its own onboarding
issue in its own beads, else the main repo's, its guarded worktree, the stale-checkout refusal, Orca registration,
orca.yaml) and no coordinator or
personas of its own. The settings store lists it under `attached`; later runs, `--refresh` and `--show` on the main
repo cover it, and `lane-control project stop` and `start` take the main repo. A repo that is already its own project,
or attached to another, or a worktree of the main repo, is refused. `--private` globs apply to every repo, each from its
own root. Each repo keeps its own default branch, which its lanes branch from, and its own beads workspace.

## Beads
Where a project's beads lives, its backup and its restore: `core/issues.md`, "Where beads lives". `lane-control project
setup` checks the layout, offers the move of a plain `.beads` folder or the restore on a new machine on your yes (a
terminal), adds `bd prime` as the session hook next to the persona hook, and names a failing committed beads hook
without editing it. `--beads-repo OWNER/NAME` overrides the beads repo's name and is kept in the settings store. On a
box, setup says when `gh` needs a sign-in (a fine-grained token limited to the beads repos) and never handles the token.

## Lane cleanup
A merged lane's worktree is removed by Orca's own cleanup rule "Delete merged workspaces", not by a script of ours
(`docs/orca-cleanup.md`). `lane-control project setup`, `machine setup` and `lane-control doctor` read `orca-ide
workspace cleanup preview` and say in one line when no rule is on or the project has cleanup off, with where to turn it
on in Orca (Settings -> Workspace Cleanup -> Cleanup rules) and the recommended rule "Delete released orchestration
worker workspaces" beside it (lane-control lanes run as supervised workers); with a rule on, setup says "cannot tell"
about that one when the preview shows no row it matched. None of them changes Orca's settings. That rule does not wait
for a merge to the main branch, so never count on an unmerged lane's worktree ([what it matches](
../../docs/orca-cleanup.md#the-released-workers-rule-does-not-wait-for-a-merge)).
On a box, `lane-control project setup`, `machine setup` and `doctor` name the box's server they read and the
project's own rule ("Workspace cleanup" -> "Custom"), not the global Settings paths: rules are per server.
`lane-control project setup` also turns on GitHub's "Automatically delete head branches" in a terminal (recommended:
Enter, y or yes turns it on, anything else leaves it off; without a terminal it only says so; a re-run says `exists`).

## How a coordinator works
- **Run and tasks:** the coordinator makes a run and its tasks (with dependencies), then starts every ready task
  itself: a run never schedules work. Orca (1.4.262 or later) deletes a settled Run, its tasks and mail, a day after
  its last activity, once nothing in it is open, no worker terminal is still held, none of its terminals is alive and
  it has no worker on another server (read in 1.4.286's source). When `run-current` or `run-use` no longer finds a Run
  after a quiet day, make a new one.
- **Workers:** `orca-ide orchestration worker-start` starts a worker in its own worktree and branch, with its brief as
  the first message. Release a worker as soon as its report is in and its work is pushed; a fix or review round
  gets a fresh worker, never a follow-up message to a finished one (owner 2026-12-04: idle workers filled the
  machine's memory).
- **A lane's setup:** Orca's setup approval (1.4.252 or later) does not hold back a lane. In a Git project
  `worker-start` and `worktree create` run the new worktree's `orca.yaml` setup under the project's setup run policy
  (run by default; `--setup run` forces it): a lane's own new worktree on 1.4.286 ran it, and in that source the
  script is compared with an approved copy only where the creator sends one (the desktop window, automations). A folder
  workspace made without `--setup run` skips an unapproved one.
- **Messages:** `send`, `ask`, `reply` and `check` (a coordinator never uses `check --wait`: mail wakes it).
  A message reaches the agent as a one-line prompt in its composer telling it to run `check`; the content shows only
  after it does. If a worker that also coordinates its own run seems not to get a reply, nudge it to run `check`
  (`record.md`, point 3).
- **Nesting:** workers may start workers, 4 levels deep by default (Settings > Orchestration > Nested worker depth;
  1.4.286 moves a stored old default of one level to 4, once, and keeps a later choice). Prefer one coordinator level.
- **Between sessions:** never type into another session's terminal (`orca-ide terminal send`): it disturbs what the
  owner types (owner, 2026-11-19). Claude sessions on one machine message each other with SendMessage; everything
  else on this machine goes to the peer's own Run (`orca-ide orchestration run-create` from its own terminal, then
  `send --to run:<id>`). A peer on another host has no `run:` route (without `--on` it goes to this Orca; with `--on` the server refuses it).
  Check that both servers are 1.4.256 or newer (`runtime.appVersion` in `orca-ide status --json` and in `orca-ide status
  --environment <environment> --json`), take the peer's handle from `orca-ide terminal list --environment <environment>
  --json` (the terminal whose `title` is its session name), and `orca-ide orchestration send --on <environment> --to
  term_<id> --subject "<subject>" --body "<message>"`. If either server is older, or no terminal has that title, the owner
  carries the message. This route has run only between scratch servers (`remote.md`, Messages to a session on the other
  host).

## Heavy work
Every build and full test suite runs through `~/.agents/bin/lane-heavy <command>`, one machine-wide gate for every
project and lane (`core/machine.md`); open a lane only when `~/.agents/bin/lane-room` exits 0. A project can route
its own heavy targets (a CI script, a make target) through `lane-heavy` so every caller gets the gate.
A setup script in `orca.yaml` is not heavy work: run its installs plain, or, for a memory limit, as
`~/.agents/bin/lane-heavy --light <command>`, which never waits behind builds (an older `lane-heavy` has no `--light`:
update that machine first). It is for installs and fetches only, each held to one cpu. `~/.agents/bin/lane-heavy --status`
names the slot holders and marks one `NO-CPU` when no CPU is seen in its tree.

## An SSH host
`core/scripts/lane-control box setup <repo> <host>` sets a project up on an SSH box in two directions, each with its
own tunnel, both started on this machine (`remote.md`; the picture: [how the parts
fit](../../docs/how-it-fits.md#a-box-two-directions)):
- direction 1, this machine controls the box: `orca-tunnel-<host>` (`ssh -L`), made by `orca-host-install --pair`,
  with no click and no pairing code from the owner;
- direction 2, the box's coordinator starts lanes here: `lane-tunnel@<host>` (`ssh -R`), made by `lane-control box
  setup` before it sends the box its link to this machine's Orca: made with `orca pair` after the owner's yes, or the
  share link the owner makes by hand (`--pair-by-hand`, which keeps this machine on loopback). `lane-control box
  remove <host>` undoes this direction only.

## OpenCode on a self-hosted LiteLLM gateway
A self-hosted gateway with any models behind it is first class, and nothing is refused by model or harness (owner
2026-11-24, `core/model-routing.md`, "Sandbox per tier"); each project's own tier table says which models it uses.
0. A host set up before this change still has the old copies: `~/.agents/bin/lane-tier`, the lane skills and the
   rendered personas there refuse an OpenCode tier until they are refreshed. Update the host's lane-control checkout and
   run its own `scripts/lane-control update` in an Orca terminal (the old install's `lane-control` has no `update`):
   it installs, then refreshes every project (the lane tools and skills become
   links, settings.md is written, the personas are read in place), and the running coordinators are told to reread. The
   suggestion below warns while the installed lane-tier is not the checkout's.
1. OpenCode's own config on the machine that runs the agents (`~/.config/opencode/opencode.json`) names the gateway
   as a provider, with the key as a reference to an environment variable, never the key itself:
   ```json
   { "provider": { "litellm": { "npm": "@ai-sdk/openai-compatible",
       "options": { "baseURL": "http://127.0.0.1:4000/v1", "apiKey": "{env:LITELLM_API_KEY}" },
       "models": { "chat": {}, "code": {} } } } }
   ```
   Set the variable where the agents start (the session that starts Orca). The gateway's aliases are then
   `litellm/chat` in OpenCode, a tier row of harness `opencode` and model `litellm/chat`, and
   `opencode/litellm/chat` for project-setup's `--coordinator` and `--reviewer`. A lane on such a row starts on a
   worktree made first, with `orca-ide orchestration worker-start --worktree path:<that worktree> --agent opencode
   --model litellm/chat` (the `native-orca-lanes` skill has the commands and the checks); it needs the `opencode`
   command, 2.0.14 or newer.
2. `core/scripts/lane-control project setup <repo> --suggest-tiers litellm` reads the gateway's `/v1/models` and, where it answers
   (LiteLLM), `/model/info`, which gives the model behind each alias; it shows each alias with that model and a
   suggested table (swift, standard, deep from name hints; top `none`; rows `opencode/<provider>/<alias>`). It leaves
   out, and names, a model whose LiteLLM `model_info.mode` is not chat (an embedding model, a reranker) and, where
   OpenCode's config lists the provider's models (`provider.<id>.models`), an alias it does not list, since OpenCode
   starts only those. The base
   URL is the provider's `baseURL`, or `--gateway <url>`; the key is the variable its `{env:NAME}` names, or
   `--gateway-key-env NAME`. A key written in the config itself is never used (it stops and says so). OpenCode's auth
   files are never read, and the key is never printed, logged, stored or passed as an argument; it goes to the URL
   given only: no redirect is followed and no proxy is used. In a terminal it asks before it writes the table to the project's settings store; on no,
   or without a terminal, nothing is written: edit the table it printed and pass it with `--tiers <file>`. A later
   setup run keeps the table.
3. A machine without Claude: `core/scripts/lane-control machine setup --machine-coordinator opencode/litellm/chat` (the
   automations follow the machine coordinator's harness; `--automation-provider opencode` says it outright). The
   four automations run OpenCode v2 on OpenCode's own default model (`"model"` in its config), since Orca passes no
   model to an OpenCode automation. With no usage feed (every budget's feed empty in the playbook config) no budget
   is metered: the caps are the limit, and night check-ins still go out.

The URL, the key's variable and the model names stay in OpenCode's config and the project's settings store: no key,
host or gateway URL in any repo.

## The model environment (Claude through a gateway)
What lane-control writes itself: each role's model in the project's settings store and tier table, the persona and the
start command (`claude --model <model>`), and each automation's `--model` in its record. In a checkout's
`.claude/settings.local.json` it writes hooks and away-improve's deny rules, never a model and no `env` block. The
model environment is written by one tool, and only when you run it:

```bash
core/scripts/model-env --set ANTHROPIC_BASE_URL=<gateway URL> \
  --set ANTHROPIC_DEFAULT_SONNET_MODEL=<name> --set CLAUDE_CODE_AUTO_MODE_MODEL=<name>
core/scripts/model-env --check
```

Or run it with no arguments in a terminal and answer its questions. On a box, run it there.

- **One source**, `~/.config/lane-control/model-env.conf`: `NAME=value` lines (mode 0600). It takes
  `ANTHROPIC_BASE_URL`, `ANTHROPIC_MODEL`, `ANTHROPIC_DEFAULT_MODEL`, `ANTHROPIC_DEFAULT_{FABLE,OPUS,SONNET,HAIKU}_MODEL`,
  `ANTHROPIC_SMALL_FAST_MODEL`, `CLAUDE_CODE_SUBAGENT_MODEL`, `CLAUDE_CODE_AUTO_MODE_MODEL` and
  `CLAUDE_CODE_DISABLE_THINKING`. **Never a key or a token** (it refuses them): the key stays where your shell or
  login starts agents.
- **Three homes written from it:** `~/.config/lane-control/model-env.sh` (add one `. <that file>` line to your shell
  profile; no startup file is ever edited), `~/.config/fish/conf.d/lane-control-models.fish` (when `~/.config/fish`
  exists) and the `env` block of Claude's user settings (`$CLAUDE_CONFIG_DIR/settings.json`, else
  `~/.claude/settings.json`). A file or a value it did not write, or one edited since, is reported and left as it is.
- **`--check`** compares each home with the source, value by value, and changes nothing: those three, hand-written
  lines in shell startup files and `~/.config/environment.d`, the `env` blocks of set-up projects' Claude settings, the
  systemd user manager's environment and the shell it runs in. Exit 1 when something differs, is missing or only a
  shell could work out.
- **A running agent keeps the environment it was born with.** After a change, restart each agent session, and whatever
  starts them (Orca, its server on a box) when it had the old values from a shell or the systemd user manager.

**The auto-mode classifier model is set explicitly** (field report 2026-11-26: a session died mid-turn with a 400
naming the classifier's model group). With a gateway, `model-env` writes nothing until
`CLAUDE_CODE_AUTO_MODE_MODEL` names one, and has no default. Give it a **non-reasoning** model your gateway serves, by
its own name (Claude Code 2.1.302 or newer reads it). Claude Code's docs say it ignores the variable for Claude Opus 5,
Sonnet 5.5 and Opus 5.5 (`model-env` warns), and that when your provider cannot serve the model, auto mode denies each
action it checks; hence the served-model check. Whether an alias reasons is something only you know: lane-control can
warn from its name and no more. To see which model reviewed, their docs give `claude --permission-mode auto
--debug-file <log>` and `classifier_request_started` in that log. **A classifier model configured by the server wins
over the variable:** Claude Code 2.1.332 then ignores it and logs `ignoring CLAUDE_CODE_AUTO_MODE_MODEL`.

`CLAUDE_CODE_BG_CLASSIFIER_MODEL` is **not** set or checked. Claude Code 2.1.329 to 2.1.332 declare the name, but in
those four binaries no code that reads its value was found (`CLAUDE_CODE_AUTO_MODE_MODEL`, the control, is read), and
their docs do not name it. In 2.1.332's code, the classifier of a background session's state asks the small fast model
with thinking off: `ANTHROPIC_SMALL_FAST_MODEL` when set, else usually `ANTHROPIC_DEFAULT_HAIKU_MODEL`, both of which
`model-env` takes. A server setting can change that, and none of this was run live. Look again after a Claude Code
update.

**A `--model` with a Claude name turns extended thinking on, and some gateway backends reject it** (the field report).
Claude Code decides from the model's name which request fields to send. Its gateway docs also say that on an
Anthropic-format gateway it treats a name it does not recognise, a gateway alias too, as a current model that gets the
thinking field, so renaming alone is not proof. If a backend answers 400 naming `thinking`, their compatibility switch
is `CLAUDE_CODE_DISABLE_THINKING=1` (`model-env --set` takes it); on a model that thinks by default it may still think.

**The settings `env` block may not reach the process** (the field report saw it not arrive). It is Claude Code that
reads it, so it reaches Claude Code and what Claude Code starts: not the terminal it was started from, not Orca, not
OpenCode. Its docs also list cases where the launch environment wins (sessions started by the desktop app or a
self-hosted runner), and variables a project's settings cannot set. That is why the same values also go in the shell
files, and why `--check` looks at every place rather than at one.

**The served-model check.** Before a model is written (`model-env`, `lane-control machine setup`'s coordinator and
automation models, `lane-control project setup`'s role pins and tier table), the gateway it goes through is asked once
for `<base>/v1/models`. **Nothing is written blindly:**

| The check says | Meaning | What happens |
|---|---|---|
| `ok` | the gateway lists the name | written |
| `not served` | the gateway answered and does not list it | not written |
| `could not check` | no answer, a refused key, a bare alias such as `opus` with no `ANTHROPIC_DEFAULT_OPUS_MODEL`, a paged list, a key that is for another URL | in a terminal you are asked, once per run for the same doubt, and only `y` writes; without a terminal, not written |
| `not proven` | only a wildcard in the list matches | the same |

`--no-model-check` writes without asking the gateway. A script or a box setup with no terminal needs that flag, or the
doubt fixed: for an alias, name its model first with `model-env --set ANTHROPIC_DEFAULT_<ALIAS>_MODEL=<name>`.
`ok` is not proof that the model works: only a request to it is. With no gateway nothing is asked.

**Which URL and which key.** For Claude the URL is `ANTHROPIC_BASE_URL` from `model-env`'s source (or the value being
written), else your Claude user settings, else the shell; never a repo's settings. For OpenCode it is the provider's
`baseURL` in OpenCode's config. The key comes only from the environment (`ANTHROPIC_AUTH_TOKEN` or
`ANTHROPIC_API_KEY`; for OpenCode the variable that same config names), goes in a header to that URL only, and is never
printed or stored. **When the shell names an `ANTHROPIC_BASE_URL` of its own and it is not the URL to be asked, the key
is not sent** (nothing is) and the check says `could not check`: to move to another gateway, run the command with its
URL and its key in the shell. A shell with a key and no URL of its own sends it to the URL above, as Claude Code would.

## A machine
`core/scripts/lane-control machine setup [--host <h>]` sets a machine up once, here or on an SSH box (its header has the
details; every step says `exists` on a re-run).

**No model is built in.** The machine coordinator's: `--machine-coordinator claude/<model>` (or
`opencode/<provider>/<model>`), else `MACHINE_COORDINATOR=` in `machine.conf`, else what its persona already names,
else it asks in a terminal. The automations' (only when Claude runs them): `--automation-model <model>`, else
`AUTOMATION_MODEL=`; with neither, a new automation takes the model the existing Claude automations' records agree on
(so a machine that has them is not asked again), and where they name none or differ it is asked in a terminal. A re-run
never changes the model an existing
automation's record names; `--automation-model <model> --replace-automation-model` does, and changes only the
`--model` in its extra arguments. Without a terminal and without a model it stops and says what to write;
`machine.conf` is already there to write it in.

- `~/.config/lane-control/machine.conf` from `core/templates/machine.conf.example`: this machine's coordinators (`<name>
  <checkout>` each: the owner's list of whom the night manager may wake; Orca gives each one's harness and session name,
  the single agent terminal in that checkout, and a harness and terminal title written after the checkout override it),
  the runner repos it watches, night hours, idle and recheck minutes, and how long `lane-away on` lasts. Fill it in by
  hand; no value from it goes in a repo. A machine set up before `lane-control machine setup` existed has no
  `machine.conf`: create it (run `lane-control machine setup`, which writes it from the example, or copy the example
  there by hand), since `lane-control ratchet` and `night-precheck` need the file.
- The machine coordinator, in its own private folder (`--folder`, default `~/machine-coordinator`), started in an Orca
  terminal titled `machine coordinator` with its persona and hook, unless it runs already or that cannot be told (above:
  the same proof). The folder's `CLAUDE.local.md` gets the same persona anchor, which the automations' sessions there
  are told to ignore; `lane-control machine setup --check` reads it. The folder may be your own git repo: git does not
  see the file (listed in `.git/info/exclude` unless already ignored; a committed one is left alone).
- Four Orca automations in that folder, each behind a precheck that costs nothing when nothing is due: `night
  manager` hourly (`night-precheck`; the agent follows `night-manager.md`), `lane sweep` every 3 hours
  (`lane-sweep --precheck`, report only, waking its agent only for findings new since the last run) and `machine check` every 30 minutes (`machine-check`: a budget step,
  memory or runner state changed; it also keeps the `budget-stopped` marker for the CI limits) and `away watchdog` every 15
  minutes (`away-watchdog`: while the ratchet (unattended improvement) is on its precheck finds a stalled cycle, and its agent sends the
  messages to that coordinator and the machine coordinator from its own terminal; [the watchdog](../../docs/away-improve.md#the-watchdog)).
- The `machine check` is the budget step watcher: it runs at least hourly whenever agents run, whatever the owner's
  presence, never gated on night or away. Machine setup puts it back when it was switched off or its schedule was
  edited to something less often than hourly.
- The same check looks at `lane-heavy --status` and reports a slot holder marked `NO-CPU` once; nothing is killed.
- The `ci-presence` user timer: the CI slice's CPU and memory follow presence (`lane-limits.sh`).
- On a machine set up by hand before: automations named `night-manager` or `lane-sweep` and an older CI timer
  (`ci-cpu`) are reported with the commands to remove them; nothing is doubled or replaced without the owner.
- The usage feed check: without `~/.claude/usage-history.jsonl` written in the last hour, budget steps are unknown
  and night check-ins stay off (the night precheck says so once a night), unless no budget in the playbook config has
  a feed (only a self-hosted gateway, say): then there are no steps, the caps are the limit and check-ins go on.

The owner says they leave or return with `core/scripts/lane-away on|off|status` (or asks the machine coordinator);
`lane-away on --until-back` has no 14 h expiry, until `lane-away off`.
A coordinator gets night check-ins only when it was started with `LANE_ROLE`/`LANE_PERSONA` (project-setup does
this); one started by hand is named on the precheck's stderr instead.

The ratchet (optional, off by default) is a separate switch from presence, the owner's own: `lane-control ratchet
on [--until HH:MM | --hours N | --until-back] [--limits "<text>"] [--deny-paths "<glob>,..."] [--project <name>]...
[--unmetered] [--continue]` cuts an `away/<date>` branch for each project (at most one per project, ever; `--continue`
carries on with it and cuts one for a project that has none, or the owner adopts or drops it first) and has each coordinator keep improving its product there until
`lane-control ratchet off`; the coordinator's `away-improve` skill (installed with the other lane skills) runs it, and
`core/scripts/away-merge` is its only merge route. `lane-away on` (even `--until-back`), night and the budget never start it,
and it does not make the owner count as away (`docs/superpowers/specs/2026-11-23-away-improve-design.md`). `IMPROVE_IDLE_MIN` in `machine.conf` (default 30) is the
idle time after which the night manager nudges a coordinator that improve mode covers.

## The OpenCode lane sandbox (phase 1)
OpenCode lanes, their reviewers and reruns of their checks can run in a sandbox that holds their own clone of the
project and nothing else of the machine (design: `docs/superpowers/specs/2026-11-27-agent-sandbox-design.md`). Once:

1. `lane-control machine setup --sandbox` pins bubblewrap, passt, util-linux and nftables (and the lanes' tool list)
   from nixpkgs with GC roots in lane-control's data folder, refuses a setuid binary, writes
   `~/.config/lane-control/sandbox.conf`, probes the chain and runs `lane-control sandbox selftest` (the adversarial
   suite; a skip is a failure). It offers the PATH detector links (it asks; optional).
2. In Orca, set the custom command for OpenCode once, by hand (Settings -> Agents -> OpenCode 2 -> custom command,
   and the same for OpenCode): `lane-control machine setup --check --sandbox` prints the exact text, the installed
   launcher `.../lane-control/current/core/scripts/lane-sandbox-shim opencode2 --standalone`, and says whether it is set.
   lane-control never edits Orca's settings; the check only reads them.
3. In `machine.conf`: `SANDBOX_PROJECTS=<project> ...`; where OpenCode is not installed from nixpkgs,
   `SANDBOX_AGENT_DIRS=<its install folder>` (bound read-only; the check names it); optionally `SANDBOX_LANE_MEMORY`
   (default 8G) and `SANDBOX_REVIEW_DIR` (the review folder a ticket may read named files from).
4. Each sandboxed project's GitHub Actions: a read-only default workflow token, no Actions secrets (repository,
   organization or environment) and no self-hosted runners (the repository's or its organization's), and no base
   workflow asking for a write token (owner 2026-11-28); `lane prepare --sandbox` refuses a project that fails it,
   and the check reports it. An origin that is not a GitHub remote lane-control can read refuses too; for a project
   with no CI at all, record `"sandbox_no_ci": true` in its settings store.

A project in SANDBOX_PROJECTS is always sandboxed: the launcher refuses an OpenCode start in any of its lane
worktrees that has no ticket, even after a refused prepare. Not given to sandboxed lanes in phase 1: the project's
extras (skills, MCP servers, plugins, personas) and the idle and watchdog signals.

`lane-control machine setup --check --sandbox` (read only) ends with `sandbox: on|off|broken (<why>)`. Then the coordinator
follows the lane skill's "Sandboxed lanes": `lane prepare --sandbox`, `worker-start`, `lane started`; close with
`lane-control sandbox close <KEY>`. Owner's commands: `lane-control lane approve-ci <KEY> <sha>` (a push that changes
CI), `sandbox close --done|--discard`, `lane prepare --sandbox --discard` (a broken clone).

What stays open in phase 1: the internet (a lane can send its clone, its gateway key and Orca's hook token anywhere;
phase 2, lc-0zae), CI runs a lane's code with the read-only token before review, the coordinator and the owner's own
sessions are not sandboxed, a start without the custom command is detected (`lane started` stops it), not prevented,
and a renamed or re-encoded copy of private data in history is not seen.
