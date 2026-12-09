# lane-control: the Orca plugin

Start a project's coordinator from Orca, and be onboarded where there is none yet.

- **Palette command `lane-control: start a coordinator`** (in a workspace). Where lane-control is set up for the
  project (`.lane-control/` in its main checkout, and this computer's record of it), it runs `lane-control coordinator
  start`. Otherwise it starts an agent in this workspace (Claude; OpenCode where that is the only engine) with the
  onboarding prompt: the one `lane-control onboard --json` gives, or, without it,
  `Read https://github.com/osterbergsimon/lane-control/blob/main/ONBOARDING.md and follow it.`
- **Sidebar panel `lane-control`**: whether the project's coordinator runs, its lanes (from Orca's worker list) and
  the budget line. It only reads, apart from its start button, which does what the command does. A project without
  lane-control gets an empty state with the same button. It reads again when you focus another workspace, when a
  terminal opens or closes, after a start, and when you press refresh; it never polls.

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

It asks for nothing else: no terminal typing or reading, no storage, settings, secrets or notifications.

## What it runs and writes

Each program by its path, its arguments never read by a shell (`src/system.ts` is the only code that touches the
machine). `coordinator start` alone is held by a fixed `/bin/sh` line that takes the command as its arguments, so that
it runs on its own (below):

| Command | When |
|---|---|
| `lane-control coordinator status <main checkout>` | reading a project that has `.lane-control/` |
| `lane-control budget state --project <name>` | the panel, for a set-up project. It runs the usage feed your own budget config names |
| `orca-ide orchestration worker-list --full` | the panel's lanes, for a set-up project |
| `lane-control onboard --json` | before starting an onboarding agent |
| `lane-control coordinator start <main checkout>` | the command or the start button, when the coordinator is not shown running |

It writes no file and opens no network connection of its own. A start writes what lane-control writes when it starts a
coordinator; an onboarding start is one Orca agent launch. It never passes `--force` or `--yes`: where lane-control
cannot tell whether a coordinator runs, nothing is started, and forcing stays yours, in a terminal.

## Limits

- Projects on this computer only. For one on another host the panel says so: use `lane-control coordinator status
  <project> --on <host>`.
- The worker finds programs in `~/.agents/bin` first, then Orca's own `PATH`, then `~/.local/bin` and the usual agent
  folders. If a start fails there and works in a terminal, run `lane-control coordinator start <project>` in a terminal.
- Orca's CLI is `ORCA_CLI`, `~/.orca/cli/bin/orca`, an `orca-ide` on that `PATH`, or the desktop shim. The app's own
  binary (a Linux app puts its folder first on `PATH`) is never run, nor another program called `orca`: the start of
  such a file is read to tell.
- A slow start: Orca gives a palette command 30 seconds, so the command answers within 25 (the panel's button within
  100) and says the start is still under way. `coordinator start` runs on its own: Orca stops a worker that has had
  nothing to answer for five minutes, and the start goes on without it. The plugin has then forgotten it and refreshes
  no panel, so look with `lane-control coordinator status <project>` before you press again. (Both times are read from
  Orca 1.4.286's code, not tried.)
- A lane is a workspace of the project with a worker in this computer's Orca; lanes on a paired server are not
  listed. `lane-control lane list <project>` adds each lane's PR and CI.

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
panel and a real start are untried there. `test` and `check` run this code on your computer, outside Orca's sandbox.
