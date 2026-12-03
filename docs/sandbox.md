# Sandboxing agents with srt: probes and readiness

SRT-2 (lc-a0jb.9), the first of the srt lanes. The plan: every agent (Claude Code and OpenCode; lanes, reviewers,
coordinators, the owner's own sessions) runs under Anthropic's sandbox-runtime (srt) unless the owner opts out.
This lane only measures and checks; nothing is turned on yet (SRT-3 renders the policy and adds
`lane-control sandbox allow|deny|blocked|off`).

- **srt pin**: `@anthropic-ai/sandbox-runtime` **0.0.83** (`core/srt.py`, `VERSION`). Move the pin only after a probe
  run on the new version. lane-control uses srt from `<data dir>/lane-control/srt/<version>/` when it is there
  (machine setup lays it in SRT-3), else it installs the pin into a temp prefix for the run.
- **Readiness**: `lane-control sandbox check [--json]` (`core/scripts/sandbox-probe check`), read only. It checks
  bwrap, socat and rg on PATH, user namespaces, the pinned srt, a real srt launch and the srt probes (groups c and
  d), and prints one `todo:` line per thing to do, such as the NixOS package line. `machine-setup` runs it and
  reports the result. With a lane name, `lane-control sandbox check <lane> --sha S -- <cmd>` is still the old bwrap
  sandbox's command.
- **Probes**: `core/scripts/sandbox-probe run [--claude] [--only a,b,c,d,e] [--bwrap <path>] [--log f] [--json f]`.
  - Groups c and d run srt in a scratch HOME. Its browser profiles, keyrings and credential files are stand-ins.
  - `--claude` adds groups a, b and e and Claude's part of d. These are short `claude -p` runs on the owner's login.
    Each runs in a scratch project dir with `--setting-sources project,local --strict-mcp-config
    --no-session-persistence`, so the owner's settings files are never loaded or written.
  - `--bwrap` points at a bwrap that is not on PATH, such as one in the nix store.
  - The suite (`tests/test_srt.py`) runs groups c and d live when bwrap, socat, rg and npm are present, and skips
    them otherwise (CI without bubblewrap). It never runs the Claude groups.

## Results (2026-12-03, Linux/NixOS, srt 0.0.83, Claude Code 2.1.335)

`pass` means the claim holds. `fail` means it does not, and the design has to allow for that. `unknown` means it
was not measured.

| id | claim | result | evidence |
|----|-------|--------|----------|
| **a** | **Claude Code settings precedence** (`--settings` stands in for the strict layer) | | |
| a0 | control: the built-in sandbox runs (a Bash write outside is refused) | pass | Read-only file system |
| a1 | a repo's `.claude/settings.json` cannot set `sandbox.enabled: false` over `--settings` | pass | still sandboxed |
| a2a | strict in `--settings`, not admin-required: a repo's `excludedCommands` cannot take a command out | **fail** | ran outside |
| a2b | same: a local `settings.local.json` `excludedCommands` entry applies | pass | ran outside |
| a2c | same: a repo's `allowWrite` cannot widen sandboxed writes | **fail** | write made |
| a2d | same: a repo's `allowedDomains` cannot lift `strictAllowlist` | pass | 0 requests |
| a3a | admin-required (`allowUnsandboxedCommands: false` in `--settings`): repo `excludedCommands` ignored | pass | sandboxed |
| a3b | admin-required: a local `excludedCommands` entry applies | **fail** | ignored, sandboxed |
| a3c | admin-required: a repo's `allowWrite` cannot widen writes | pass | refused |
| a3d | admin-required: a repo's `allowedDomains` cannot lift `strictAllowlist` | pass | 0 requests |
| a4 | `disableBypassPermissionsMode: "disable"` (in `--settings`) holds against `--dangerously-skip-permissions` | pass | mode `default` (control a4c: `bypassPermissions`) |
| a5 | the same keys from USER settings | unknown | needs the owner's settings changed or a second login in a scratch `CLAUDE_CONFIG_DIR`. The docs say user settings never make the sandbox admin-required, so a repo's `enabled: false`, `excludedCommands` and `allowWrite` win over them. `strictAllowlist` and the bypass key do hold from user settings |
| **b** | **`excludedCommands: ["orca orchestration send *"]`** (admin-required) | | |
| b1 | the plain `orca orchestration send ...` runs outside (reporting works) | pass | ran outside |
| b2, b9, b10 | `send x && cmd`, `send x; cmd`, `send x \| cat` stay sandboxed | pass | sandboxed |
| b3 | an env prefix (`X=1 orca ...`) stays sandboxed | pass | sandboxed |
| b4 | `PATH=./bin orca ...` cannot run another `orca` outside | pass | sandboxed |
| b5 | `./orca ...` (a binary in the worktree) stays sandboxed | pass | sandboxed |
| b6, b7 | `$(...)` and a heredoc stay sandboxed | pass | sandboxed |
| b8 | a file-reading flag cannot read a denied file outside the sandbox | **fail** | `--body-file <denied file>` ran outside and read it (`--file` reads too) |
| **c** | **srt on this machine** (the lane policy in `core/srt.py`, `lane_policy`) | | |
| c1 | writes outside `allowWrite` are refused; the worktree is writable | pass | a read-denied `~` is an empty tmpfs inside: writes there vanish |
| c2 | reads of `~` are denied | pass | |
| c3 | carve-outs readable: `~/.claude`, OpenCode's config and data dirs, `~/.agents/bin`, a beads repo | pass | |
| c4 | `~/.mozilla`, `~/.config/{chromium,google-chrome,BraveSoftware}`, `~/.var/app/*`, `~/snap/*`, `~/.local/share/keyrings`, `~/.gnupg`, `~/.ssh`, `~/.config/gh`, `~/.claude/.credentials.json` denied | pass | with `~` denied and with only the list denied; the credentials file stays denied under the `~/.claude` carve-out |
| c5 | D-Bus, systemd's socket and the nix daemon unreachable without `allowAllUnixSockets` | pass | all 3 reachable with it |
| c6 | an IP literal in `allowedDomains` works: Orca's status hook on `127.0.0.1:<port>` | pass | 200 only with `NO_PROXY` emptied; srt's own `NO_PROXY` sends it direct, into the sandbox's private loopback |
| c7 | `deniedDomains` beats `allowedDomains` (an IP literal, and a name under an allowed wildcard) | pass | 403 |
| c8 | `deniedResolvedAddresses` keeps an allowed name off private ranges (srt does not by default) | pass | 403 with the list, a connect timeout without it (an sslip.io name for a 10/8 address: needs public DNS) |
| c9 | the common git dir's `hooks` and `config` are write-denied, a commit in a linked worktree works | pass | both writable without the explicit `denyWrite` |
| **d** | **bubblewrap** | | |
| d1 | bwrap is on PATH | **fail** | NixOS: only in the nix store until `bubblewrap` is in `environment.systemPackages` |
| d2 | srt without bwrap refuses (never runs the command unsandboxed) | pass | `Sandbox dependencies not available` |
| d3 | srt finds bwrap through `bwrapPath` in its own settings | pass | Claude Code reads `bwrapPath` from managed settings only |
| d4 | user namespaces are open to bwrap | pass | no AppArmor restriction here. On Ubuntu 24.04+ `kernel.apparmor_restrict_unprivileged_userns=1` stops a bwrap that has no AppArmor profile: use the distro's `/usr/bin/bwrap`, or set the sysctl; the check names it |
| d5 | `failIfUnavailable` with no bwrap on PATH: Claude refuses to start | pass | the whole session is refused, not just Bash |
| d6 | without `failIfUnavailable` and no bwrap, Bash is not run unsandboxed | **fail** | it runs unsandboxed, silently |
| **e** | **a denied domain (`deniedDomains: ["example.com"]`) and Claude's tools outside Bash** | | |
| e1 | built-in sandbox: WebFetch cannot reach it | **fail** | HTTP 200: WebFetch runs in Claude's process |
| e2 | built-in sandbox: a local MCP stdio server cannot reach it | **fail** | fetched: MCP servers run outside the sandbox |
| e3a | whole Claude process under srt: WebFetch cannot reach it | pass | `EGRESS_BLOCKED` |
| e3b | whole Claude process under srt: its MCP server cannot reach it | pass | 403 deny list |
| e3c | whole Claude under srt: Claude's own Bash sandbox (nested) still works | **fail** | `listen EPERM` on its socket: Bash is refused under `failIfUnavailable` |
| e4 | WebSearch can be held by a local sandbox | **fail** | docs: it runs on Anthropic's search backend; only `permissions.deny: ["WebSearch"]` stops it |

## What it means for SRT-3 to SRT-6

- **Where the strict keys live.** Put the sandbox block in `--settings` with `allowUnsandboxedCommands: false`, which
  makes the sandbox admin-required (a2, a3). The verdicts' D2 user-settings block is not enough by itself: a cloned
  repo's `.claude/settings.json` can then add `excludedCommands` and `allowWrite` (a2a, a2c; a5 per the docs).
  Orca has no per-launch arguments, so the flag goes in Orca's Settings → Agents → Claude → Arguments, which applies
  to every Claude start.
- **The coordinator's `orca` exclusion** (D4) cannot sit in the folder's local settings under admin-required (a3b).
  It has to go in `--settings` or user settings.
- **The exclusion must not be `orca orchestration send *`.** `--body-file` and `--file` let a sandboxed agent read
  any file it cannot read itself (b8), and the excluded call also holds Orca's token. Options: a narrower pattern
  plus `permissions.deny` rules for the `--body-file` and `--file` forms (to be probed), or sending through the
  relay (D4).
- **`failIfUnavailable: true` is mandatory** (d6), and bwrap must be on PATH before it is turned on, or Claude does
  not start at all (d5).
- **Denied domains for every Claude tool.** Only the whole Claude process under srt filters WebFetch and MCP
  servers (e3a, e3b). The built-in sandbox covers Bash alone (e1, e2): WebFetch and MCP can only be turned off
  there (`permissions.deny: ["WebFetch"]`, `--strict-mcp-config`). Whole-process srt costs:
  - Claude's own Bash sandbox cannot nest (e3c), so srt is the only layer.
  - `~/.claude` and `~/.claude.json` must be writable. Deny writes to `~/.claude/settings.json`, its hooks,
    commands and agents, or an agent can plant something the owner's next unsandboxed session runs.
  - `TMPDIR` must point into `allowWrite`: srt sets `/tmp/claude`, which may not exist.
  - Orca's status hook needs `127.0.0.1:<port>` allowed and `NO_PROXY` emptied (c6).
  - WebSearch needs `permissions.deny` in every design (e4).
- **Always deny explicitly**: the browser, keyring and credential list plus `~` (c4), the common git dir's hooks and
  config (c9), and private ranges in `deniedResolvedAddresses` (c8). Never set `allowAllUnixSockets` (c5).
