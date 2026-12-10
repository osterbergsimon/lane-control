# lane-control: the Orca plugin

Start a project's coordinator from Orca, and be onboarded where there is none yet.

- **Palette command `lane-control: start a coordinator`** (in a workspace). Where lane-control is set up for the
  project (`.lane-control/` in its main checkout, and this computer's record of it), it runs `lane-control coordinator
  start`. Otherwise it starts an agent in this workspace (Claude; OpenCode where that is the only engine) with the
  onboarding prompt: the one `lane-control onboard --json` gives, or, without it,
  `Read https://github.com/osterbergsimon/lane-control/blob/main/ONBOARDING.md and follow it.`
- **Sidebar panel `lane-control`**: whether the project's coordinator runs, its lanes (from Orca's worker list), the PRs
  waiting and the budget line. It only reads, apart from its start button, which does what the command does. A project
  without lane-control gets an empty state with the same button. It reads again when you focus another workspace, when a
  terminal opens or closes, after a start, and when you press refresh; it never polls. The waiting list is asked for
  apart, so the rest shows without waiting for GitHub; it is read only as the panel opens, when you focus another
  workspace and on refresh (untried in a real Orca).
- **Your waiting list** (in the panel, headed `Open PRs, CI passing`, untried in a real Orca): the open PRs with passing
  CI of the lanes that `lane-control lane list` names, with the other open PRs and any lane GitHub could not be asked
  about named below, and the time it was read. lane-control cannot say which of them wait for your yes: nothing records
  that. A PR whose lane has left Orca's worker list is not listed. A list that failed says so and is never shown as
  empty.
- **Status bar item** (untried in a real Orca): the focused project's budgets, each with its weekly %, step and any
  short-window stop, and the date and time of the reading, for example
  `demo · claude 73% · step 1 pressure · 10 Dec 14:05`. It is read when you focus another project and every 5 minutes. A
  failed or unreadable reading shows `budget unknown`, one over 10 minutes old `budget stale`; a project without
  lane-control here, one on another host or no workspace hides it. Hover for the lines `budget state` printed.

## Install

Installing runs code, so you do it yourself, in your own terminal. With lane-control installed on this computer:

```bash
orca-ide plugin install ~/.local/share/lane-control/current/orchestrators/native-orca/plugin
```

Without it yet, from a clone (`git clone https://github.com/osterbergsimon/lane-control ~/code/lane-control`):

```bash
orca-ide plugin install ~/code/lane-control/orchestrators/native-orca/plugin
```

Orca installs nothing at first: it lists the access below and prints the same command with `--approve <fingerprint>`.
Run that one if you want the plugin. No agent runs it for you. `plugin_system_disabled` means plugins are off: turn
them on in Orca's Settings -> Plugins. `orca-ide` is the CLI's name on Linux; use yours.

Orca copies the folder. After upgrading lane-control, replace the copy: `orca-ide plugin uninstall
local.lane-control`, then install again as above. Remove it with the same uninstall.

## The access it asks for

| Asked for | Why |
|---|---|
| `trusted-worker` | its worker is a Node process **with your user account's access to this computer**: a palette command needs one, and only it can look for `.lane-control/` and run lane-control. Orca cannot narrow this, so what the code does is listed below |
| `workspace:read` | the focused workspace, its project's main checkout and the project's other workspaces |
| `agent:launch` | starting the onboarding agent |

It asks for nothing else: no terminal typing or reading, no storage, settings, secrets or notifications. The status bar
item needs no access of its own; its worker hears `workspace.changed` (covered by `workspace:read`) and, having a status
bar item, runs for as long as the plugin is enabled.

## What it runs and writes

Each program by its path, its arguments never read by a shell (`src/system.ts` is the only code that touches the
machine). `coordinator start` alone is held by a fixed `/bin/sh` line that takes the command as its arguments, so that
it runs on its own (below):

| Command | When |
|---|---|
| `lane-control coordinator status <main checkout>` | reading a project that has `.lane-control/` (the status bar item: once per project, for its name) |
| `lane-control budget state --project <name>` | the panel and the status bar item (every 5 minutes while the plugin is on), for a set-up project. It runs the usage feed your own budget config names |
| `lane-control lane list <main checkout>` | the panel's waiting list, for a set-up project. It reads Orca's worker, worktree and terminal lists, git, and GitHub through `gh` |
| `orca-ide orchestration worker-list --full` | the panel's lanes, for a set-up project |
| `lane-control onboard --json` | before starting an onboarding agent |
| `lane-control coordinator start <main checkout>` | the command or the start button, when the coordinator is not shown running |

It writes no file and opens no network connection of its own. A start writes what lane-control writes when it starts a
coordinator; an onboarding start is one Orca agent launch. It never passes `--force` or `--yes`: where lane-control
cannot tell whether a coordinator runs, nothing is started, and forcing stays yours, in a terminal.

## Limits

- The status bar item stays up when its worker is gone. If its time does not move, the worker has stopped:
  `orca-ide plugin restart local.lane-control`.
- Projects on this computer only. For one on another host the panel says so: use `lane-control coordinator status
  <project> --on <host>`.
- The worker finds programs in `~/.agents/bin` first, then Orca's own `PATH`, then `~/.local/bin` and the usual agent
  folders. If a start fails there and works in a terminal, run `lane-control coordinator start <project>` in a terminal.
- A slow start: Orca gives a palette command 30 seconds, so the command answers within 25 (the panel's button within
  100) and says the start is still under way. `coordinator start` runs on its own: Orca stops a worker that has had
  nothing to answer for five minutes, and the start goes on without it (with the status bar item Orca's docs say the
  worker is kept running; not tried). A worker that was stopped has forgotten it and refreshes no panel, so look with
  `lane-control coordinator status <project>` before you press again. (Both times are read from Orca 1.4.286's code,
  not tried.)
- A lane is a workspace of the project with a worker in this computer's Orca; lanes on a paired server are not
  listed. The panel's `Lanes` come straight from Orca's worker list; its waiting list from `lane-control lane list`.

## Develop

Made with `orca-ide plugin create --template worker-panel`, the smallest template with both a worker (which a command
that runs code needs) and a panel that asks it. No build step: Orca strips the types when it loads. Tests use a fake
machine and stub scripts, and every `src/panel.check.ts` scenario stubs the worker, so none starts anything:

```bash
orca-ide plugin test .
orca-ide plugin check .
orca-ide plugin validate .
```

Its tests, `check` and `validate` pass on Orca 1.4.286; it has not been loaded into a running Orca, so the command, the
panel and a real start are untried there. The status bar item and the waiting list were added later, pass the same on
1.4.300 and are untried in a running Orca too. `test` and `check` run this code on your computer, outside Orca's sandbox.
