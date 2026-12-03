# lane-control

How we run software projects with coding agents, whichever orchestrator starts them: scripts, templates and written doctrine for keeping several projects moving, unattended, within a budget. You decide only what matters; the rest is queued, launched, reviewed and merged by agents that verify each other's claims.

Orchestrators change fast, so the repo keeps what does not depend on one (`core/`) apart from what does (`orchestrators/<name>/`). A project can be set up on any supported orchestrator, moved from one to another without losing its rules, work or history, and a parked orchestrator can be retested later from what we learned last time.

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
Three layers of agents, each run by the orchestrator you use:
- **Machine coordinator** (optional, one per machine): judgment only. Splits the budget across projects, watches memory and load, runs night mode where the orchestrator has one, approves rare top-tier requests, writes the owner's one report.
- **Project coordinator** (one per repo): queues work in beads (`bd`), writes briefs, launches worker lanes, reruns the gates, reviews, merges, raises owner decisions to you.
- **Worker lanes**: one issue, one branch, one PR each, on a **tier**, each in its own worktree.

Tiers are roles (swift, standard, deep, top), not model names. One config file maps each tier to an engine, command, model and budget, so other engines and Claude models can mix. Any tier may be "none". Which models a project uses is in its own tier table, outside this repo; the default tables carry no China-region hosted models ("Sandbox" below), and the default swift row is `none`. Nothing is refused by model or harness.

Why: the real constraint is a budget (say a weekly plan limit), not attention. Work is routed by the paths it touches (each project's path map, `.lane-control/routing.md` where the orchestrator uses lane-control's lane files), reviewed by risk, and throttled by lane count, never by lowering the tier. The owner sees one report and a short list of decisions.

What it is not: not a CI system, not a substitute for human review on risky changes, not a hosted service, and not tied to one project, vendor or orchestrator. It assumes a single owner who trusts the agents with their repos.

## Orchestrators
| Orchestrator | What it is | Status | Setup |
|---|---|---|---|
| native-orca | Orca worktrees and Orca's own orchestration (run, task, worker), no Cotal | in use | `orchestrators/native-orca/setup.md` |
| orca-cotal | Orca worktrees, Cotal agents and Cotal messages | parked | `orchestrators/orca-cotal/setup.md` |
| rove | Rove daemon, tasks and gates | parked | `orchestrators/rove/setup.md` |
| wsp | wsp host and agents | parked | `orchestrators/wsp/docs/wsp.md` |
| herdr | terminal multiplexer for coding agents | untested | none yet |

Each has a `record.md` (status, dated history, trial results, what would make us retest). `orchestrators/README.md` says how to add one; `orchestrators/checklist.md` is the one checklist every trial and retest uses; `orchestrators/switching.md` is the guide for moving a project.

## The front door
Everything you run on a machine goes through one command, `lane-control` (`core/scripts/`; on PATH as in `docs/getting-started.md`, and in `~/.agents/bin` once installed). `lane-control help` lists it all on one screen:

```bash
lane-control onboard                                            # the one prompt that sets a new project up
lane-control project setup|check|refresh|show <repo> [<host>]   # a project, here or on a box
lane-control project rest|wake|stop|start|status <project>      # its coordinator
lane-control machine setup|check|changes                        # this machine (or a box with --host)
lane-control ratchet on|off|status|...                          # the ratchet (unattended improvement), only on your word
lane-control install|status|doctor|prune                        # the one versioned tree
```

The old names (`project-setup`, `project-pause`, `machine-setup`, `machine-check`, `lane-improve`) run the same scripts and keep working; run by hand they say their new form on one line of stderr.

## The orchestrator command
```bash
scripts/orch status  <project>                         # which orchestrator the project is on, and what of it is present
scripts/orch setup   <project> --orchestrator <name>   # prepare the project for that orchestrator
scripts/orch strip   <project> --orchestrator <name>   # remove that orchestrator's instructions and config
scripts/orch switch  <project> --from <a> --to <b>     # strip a, set up b, then print the human steps
```
`<project>` is the path to the project's main checkout. Changes land on a new branch in a new worktree, opened as a PR; the main checkout is never touched, and nothing is merged, stopped or started. The one exception is `setup --orchestrator orca-cotal`: it runs `project-setup --no-start` in the main checkout, which commits on its own and runs its adapting and reviewing agents (it says so first, and prints how to start the coordinator). `--dry-run` shows what would change. An action an orchestrator has no adapter for fails before any change.

## Requirements
Always: beads (`bd`), `gh` (authenticated), `jq`, `git`, bash, Python 3, and Claude Code (or whichever engines your tiers use), logged in. The rest is per orchestrator, in its `setup.md`.

## The core
The shared doctrine and scripts are in `core/` (`core/README.md`): roles, model routing, beads doctrine, the reliability log, machine checks, the config, and the machine caps every orchestrator uses: `lane-heavy` (the machine-wide gate for builds and full test suites), `lane-room` (the check before opening a lane), `lane-tier` (looks up a tier in a project's tier table) and `lane-limits.sh` (their shared limits; a machine's own in a copy of `limits.example.sh`). They are installed to `~/.agents/bin` and are reachable at their old paths under `scripts/`.

The ratchet lets each project's coordinator keep improving its product on its own `away/<date>` branch while you are away, spending your usage, and keeps one draft PR for you to review (opened when the mode starts, its summary refreshed after every merge): it is off unless you switch it on with `lane-control ratchet on`, and has optional caps (`--max-items`, `--stop-at`). The owner's guide is `docs/away-improve.md`.

A merged lane's worktree is removed by Orca's own "Delete merged workspaces" cleanup rule, not by a script of ours; setup says when that rule is off and where to turn it on, and turns on GitHub's "Automatically delete head branches" (recommended; Enter means yes) (`docs/orca-cleanup.md`).

The design kit (`docs/superpowers/specs/2026-11-21-design-kit-design.md`) replaces a long-lived design lead: the frontend brief addition (`core/templates/frontend-brief.md`), a project's design file (template `core/templates/DESIGN.md`), the design reviewer (native Orca), the `component-gallery` skill (`core/skills/`) and `design-shots` (headless screenshots at phone and desktop width in both themes, installed with the lane tools). Setup installs the design skills it names for Claude and OpenCode from their upstream repos at pinned commits (`core/design-skills.tsv`); lane-control never copies their content.

### Commit identity and AI attribution
By default Claude Code (local and cloud sessions) signs commits as `Claude <noreply@anthropic.com>` or adds `Co-Authored-By` and session-link trailers, and footers to PR bodies. **You will probably want to turn this off** if commits should carry only your identity:
- commit a `.claude/settings.json` with `"attribution": {"commit": "", "pr": "", "sessionUrl": false}` and `"includeCoAuthoredBy": false` (as in `orchestrators/rove/templates/project-settings.json`; take only those two keys, the rest is Rove-specific): cloud sessions read the committed file;
- have every brief set `git config user.name/user.email` to yours before the first commit (the AGENTS template's **Identity** line);
- squash-merge PRs whose commits are AI-authored, with you as author.
Keep attribution if you prefer it; then drop the Identity line from your AGENTS.md and the two keys from the settings.

## Map of files
| Path | What |
|---|---|
| `core/` | shared doctrine (`roles.md`, `model-routing.md`, `issues.md`, `reliability.md`, `machine.md`), the config and limits examples, the ledger, the machine caps and watch scripts; `core/README.md` lists the old paths kept as links for live machines |
| `orchestrators/` | one folder per orchestrator: `record.md`, `setup.md`, `notes.md` (how it carries out the shared doctrine), its adapter, docs, scripts and templates; plus the status table, the trial checklist and the switch guide |
| `scripts/` | `orch` (the command) and links to every script at its old path |
| `tests/` | `python3 tests/run.py` (each test file in its own process, in parallel; AGENTS.md, Checks) or the serial `python3 -m unittest discover -s tests`; `test-orca-host-install.sh` runs against a real host |

## Doctrines
- **Truth lives in files**, not sessions: `AGENTS.md`, beads issues and memories. A crashed coordinator rebuilds from them (`core/roles.md`, context protocol in `core/model-routing.md`).
- **Verify, do not trust**: coordinators rerun every deterministic gate and check reviewer claims as well as worker claims.
- **Route by paths, review by risk**, correctness over token cost; the budget limits lane count, never the tier (`core/model-routing.md`).
- **One issue, one key, one lane**; claim at launch, close at merge, park resumably (`core/issues.md`).
- **Decisions surface to you** with a recommendation, the way the orchestrator offers; messages are few, terse and event-driven.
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
