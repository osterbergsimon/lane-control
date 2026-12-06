# lane-control

How we run software projects with coding agents, whichever orchestrator starts them: scripts, templates and written doctrine for keeping several projects moving, unattended, within a budget. You decide only what matters; the rest is queued, launched, reviewed and merged by agents that verify each other's claims.

One orchestrator: native Orca. The others were deleted on 2026-12-03; git history keeps them (last in main at fefffa6). The repo keeps what does not depend on the orchestrator (`core/`) apart from what does (`orchestrators/native-orca/`).

New here? Follow [Getting started](docs/getting-started.md): an empty machine to a first merged lane. To see what each part does and how they connect, read [How the parts fit](docs/how-it-fits.md). Every doc is listed in the [docs index](docs/README.md).

## Quick start
Open the project's folder in Orca, start a Claude Code or OpenCode session there, and give it one line:

```text
Read <lane-control>/ONBOARDING.md and follow it.
```

`lane-control onboard` prints that line with the real path. On a machine without lane-control yet, use
[ONBOARDING.md](ONBOARDING.md) at this repo's root on GitHub. The session:

1. installs what is missing,
2. asks you at most four questions,
3. gives you one block to paste into a terminal,
4. ends once the project's coordinator runs.

The manual way: run `lane-control project setup` in the project's folder ([Getting started](docs/getting-started.md),
step 4).

## What it is
Three layers of agents, run by Orca:
- **Machine coordinator** (optional, one per machine): judgment only. Splits the budget across projects, watches memory and load, runs night mode, approves rare top-tier requests, writes the owner's one report.
- **Project coordinator** (one per repo): queues work in beads (`bd`), writes briefs, launches worker lanes, reruns the gates, reviews, merges, raises owner decisions to you.
- **Worker lanes**: one issue, one branch, one PR each, on a **tier**, each in its own worktree.

Tiers are roles (swift, standard, deep, top), not model names. One config file maps each tier to an engine, command, model and budget, so other engines and Claude models can mix. Any tier may be "none". Which models a project uses is in its own tier table, outside this repo; the default tables carry no China-region hosted models ("Sandbox" below), and the default swift row is `none`. Nothing is refused by model or harness.

Why: the real constraint is a budget (say a weekly plan limit), not attention. Work is routed by the paths it touches (each project's path map, `.lane-control/routing.md`), reviewed by risk, and throttled by lane count, never by lowering the tier. The owner sees one report and a short list of decisions.

What it is not: not a CI system, not a substitute for human review on risky changes, not a hosted service, and not tied to one project or model vendor. It assumes a single owner who trusts the agents with their repos.

## The orchestrator
Native Orca: Orca worktrees and Orca's own orchestration (run, task, worker). Setup: `orchestrators/native-orca/setup.md`; status, decisions and history: `orchestrators/native-orca/record.md`.

## The front door
Everything you run on a machine goes through one command, `lane-control` (`core/scripts/`; on PATH as in `docs/getting-started.md`, and in `~/.agents/bin` once installed). `lane-control help` lists it all on one screen:

```bash
lane-control onboard                                            # the one prompt that sets a new project up
lane-control project setup|check [<repo>]                       # a project on this machine
lane-control project refresh|show <repo> [<host>]               # its settings, here or on a box
lane-control box setup|check <repo> <host>                      # a project on an SSH host (box remove <host>)
lane-control box container up|check|down <project>              # trial: one rootless container per project (docs/containers.md)
lane-control project rest|wake|stop|start|status <project>      # its coordinator
lane-control machine setup|check|changes                        # this machine (or a box with --host)
lane-control ratchet on|off|status|...                          # the ratchet (unattended improvement), only on your word
lane-control install|status|doctor|prune                        # the one versioned tree
```

The old names (`project-setup`, `project-pause`, `machine-setup`, `machine-check`, `lane-improve`) run the same scripts and keep working; run by hand they say their new form on one line of stderr.

## Requirements
Always: beads (`bd`), `gh` (authenticated), `jq`, `git`, bash, Python 3, and Claude Code (or whichever engines your tiers use), logged in. The rest is native Orca's, in `orchestrators/native-orca/setup.md`.

## The core
The shared doctrine and scripts are in `core/` (`core/README.md`): roles, model routing, beads doctrine, the reliability log, machine checks, the config, and the machine caps: `lane-heavy` (the machine-wide gate for builds and full test suites), `lane-room` (the check before opening a lane), `lane-tier` (looks up a tier in a project's tier table) and `lane-limits.sh` (their shared limits; a machine's own in a copy of `limits.example.sh`). They are installed to `~/.agents/bin` and are reachable at their old paths under `scripts/`.

The ratchet lets each project's coordinator keep improving its product on its own `away/<date>` branch while you are away, spending your usage, and keeps one draft PR for you to review (opened when the mode starts, its summary refreshed after every merge): it is off unless you switch it on with `lane-control ratchet on`, and has optional caps (`--max-items`, `--stop-at`). The owner's guide is `docs/away-improve.md`.

A merged lane's worktree is removed by Orca's own "Delete merged workspaces" cleanup rule, not by a script of ours; setup says when that rule is off and where to turn it on, and turns on GitHub's "Automatically delete head branches" (recommended; Enter means yes) (`docs/orca-cleanup.md`).

The design kit (`docs/superpowers/specs/2026-11-21-design-kit-design.md`) replaces a long-lived design lead: the frontend brief addition (`core/templates/frontend-brief.md`), a project's design file (template `core/templates/DESIGN.md`), the design reviewer (native Orca), the `component-gallery` skill (`core/skills/`) and `design-shots` (headless screenshots at phone and desktop width in both themes, installed with the lane tools). Setup installs the design skills it names for Claude and OpenCode from their upstream repos at pinned commits (`core/design-skills.tsv`); lane-control never copies their content.

### Commit identity and AI attribution
By default Claude Code (local and cloud sessions) signs commits as `Claude <noreply@anthropic.com>` or adds `Co-Authored-By` and session-link trailers, and footers to PR bodies. **You will probably want to turn this off** if commits should carry only your identity:
- commit a `.claude/settings.json` with `"attribution": {"commit": "", "pr": "", "sessionUrl": false}` and `"includeCoAuthoredBy": false`: cloud sessions read the committed file;
- have every brief set `git config user.name/user.email` to yours before the first commit (the AGENTS template's **Identity** line);
- squash-merge PRs whose commits are AI-authored, with you as author.
Keep attribution if you prefer it; then drop the Identity line from your AGENTS.md and the two keys from the settings.

## Map of files
| Path | What |
|---|---|
| `core/` | shared doctrine (`roles.md`, `model-routing.md`, `issues.md`, `reliability.md`, `machine.md`), the config and limits examples, the ledger, the machine caps and watch scripts; `core/README.md` lists the old paths kept as links for live machines |
| `orchestrators/` | `native-orca/` (`record.md`, `setup.md`, `remote.md`, personas, skills, scripts, templates) and the trial checklist |
| `scripts/` | links to scripts at their old paths |
| `tests/` | `python3 tests/run.py` (each test file in its own process, in parallel; AGENTS.md, Checks) or the serial `python3 -m unittest discover -s tests`; `test-orca-host-install.sh` runs against a real host |

## Doctrines
- **Truth lives in files**, not sessions: `AGENTS.md`, beads issues and memories. A crashed coordinator rebuilds from them (`core/roles.md`, context protocol in `core/model-routing.md`).
- **Verify, do not trust**: coordinators rerun every deterministic gate and check reviewer claims as well as worker claims.
- **Route by paths, review by risk**, correctness over token cost; the budget limits lane count, never the tier (`core/model-routing.md`).
- **One issue, one key, one lane**; claim at launch, close at merge, park resumably (`core/issues.md`).
- **Decisions surface to you** with a recommendation, the way Orca offers; messages are few, terse and event-driven.
- **Scripts enforce only limits the owner decided**; no silent machine-wide caps.
- **Use Orca where we can** (owner 2026-11-25: "lets use orca where we can"): when Orca has its own feature that does
  the job, use it instead of lane-control code; lane-control keeps only what Orca lacks. Before adding plumbing, read
  Orca's help and its release notes since the pinned version. What overlaps today, with a replace, wrap or keep each:
  `docs/research/2026-11-25-orca-overlap.md`.
- **Every failure with a durable fix** goes into `core/reliability.md`.

## Sandbox
Owner 2026-11-15: the OpenCode sandbox is removed to keep things simple; OpenCode may run unsandboxed (in a project whose own tier table lists it). To bring it back, restore it from git history (last in main at b97c919). Owner 2026-11-24: no refusals by model or harness ("why refuse anything? let me, per project, define models/tiers myself"). Each project's own tier table (written by project-setup, outside this repo) is the only place that says which models it uses, and a self-hosted gateway (for example LiteLLM, with any models behind it) is first class: project-setup can suggest a table from the gateway's model list for the owner to accept or edit (`--suggest-tiers`, `orchestrators/native-orca/setup.md`). A tier whose harness is `opencode` is started from that table, on a worktree made first with `orca-ide worktree create`: `orca-ide orchestration worker-start --worktree path:<that worktree> --agent opencode --model <provider>/<model>`, no `--effort` (the checks before it: the `native-orca-lanes` skill). `scripts/lane-tier` refuses nothing (exit 3 only skips a tier whose harness is `none`), and project-setup and machine-setup take any harness and model the owner gives. lane-control's default tables stay as they were: they carry no China-region hosted models (swift and top are `none`). The owner may restrict a project in its own conf: that project's tier table lists only what it may use.

## License
MIT, see `LICENSE`.
