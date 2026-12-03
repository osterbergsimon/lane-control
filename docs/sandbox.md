# Sandboxing agents with srt

The plan (owner, 2026-12-03): every agent (Claude Code and OpenCode; lanes, reviewers, coordinators, the owner's own
sessions) runs as a whole process under Anthropic's sandbox-runtime (srt), unless the owner opts out. SRT-2 measured
what srt holds (the probes and results below); SRT-3 runs the agents under it (`lane-srt`, next section).

## Turning it on (SRT-3)

1. bwrap, socat and rg on PATH. On NixOS: `environment.systemPackages = with pkgs; [ bubblewrap socat ripgrep ];`
   then `sudo nixos-rebuild switch` (`lane-control sandbox check` prints the line for your distro).
2. `lane-control machine setup`: writes the policy file from the repo's defaults, installs the pinned srt into
   lane-control's data dir and runs the readiness check.
3. In Orca, Settings -> Agents -> <agent> -> custom command, set once by the owner (lane-control never edits Orca's
   settings; `lane-control sandbox check` says `set` or `not set` per agent):
   - Claude: `~/.local/share/lane-control/current/core/scripts/lane-srt claude`
   - OpenCode 2: `~/.local/share/lane-control/current/core/scripts/lane-srt opencode2 --standalone`
     (lane-srt adds `--standalone` anyway when it is missing)
   - OpenCode: `~/.local/share/lane-control/current/core/scripts/lane-srt opencode`
   (written out with your home folder; Orca appends its own arguments after them). Every Claude and OpenCode start
   in Orca then goes through `lane-srt`: lanes, reviewers, coordinators and your own tabs.
4. Optional, for `gh` and `git push` inside: a fine-grained GitHub token over the selected repos (contents and pull
   requests, no admin, no workflows) logged in under the dedicated gh dir, never `~/.config/gh`:
   `GH_CONFIG_DIR=~/.config/lane-control/gh gh auth login --with-token < <token file>` (you type this; the token
   file is yours to delete after).

## lane-srt: what an agent gets

`lane-srt <agent> [args]` (core/scripts/lane-srt) reads the policy, writes srt's settings for this launch where no
sandbox can write (`~/.local/state/lane-control/srt/run/`), and execs the agent under the pinned srt through
core/srt-run.mjs, srt's own library plus a log of every refusal. It prints one line saying so.

- **Reads**: the home folder is denied, with carve-outs: each agent's own config and data (`~/.claude`,
  `~/.claude.json`; `~/.config/opencode`, `~/.local/share/opencode`, `~/.local/state/opencode`), `~/.agents/bin`,
  `~/.local/bin`, lane-control's tree, `~/.gitconfig`, `~/.config/git`, Orca's hook scripts and the plugin dirs Orca
  names, the worktree, the project's beads repo and the dedicated gh dir. Always denied, whatever a layer says: browser
  profiles (`~/.mozilla`, Chromium, Chrome, Brave, flatpak and snap apps), keyrings, `~/.ssh`, `~/.gnupg`,
  `~/.config/gh` (your full token), Orca's runtime file (its token starts unsandboxed agents), `~/.aws`, `~/.kube`,
  `~/.netrc`, `~/.password-store`, `~/.docker/config.json`.
- **Writes**: the worktree, the shared `.git` (its `hooks` and `config` denied), the beads repo (its `.git/hooks`
  and `.git/config` denied), the agent cache root
  `~/.cache/lane-agents` (`XDG_CACHE_HOME`, `npm_config_cache`, `UV_CACHE_DIR`, `UV_TOOL_DIR`,
  `UV_PYTHON_INSTALL_DIR`, `CARGO_HOME`, and `TMPDIR` under it), the agent's own data (OpenCode: its data and state
  dirs; `~/.config/opencode` stays read-only, as Claude's settings do), and nothing on your PATH. `~/.claude` is writable for Claude, but its `settings*.json`,
  `CLAUDE.md`, `hooks`, `commands`, `agents`, `skills`, `plugins`, `output-styles` and `keybindings.json` are not.
- **Network**: the allowed domains only (the engine APIs, GitHub, the package registries); denied domains and IPs beat
  them; private ranges are denied by resolved address. Whole-process srt also holds WebFetch and MCP servers (e3a,
  e3b). **WebSearch** runs on Anthropic's side, where no sandbox reaches: when the policy denies any domain, lane-srt
  adds `WebSearch` to Claude's permission denies.
- **Claude** starts with `--settings` that turn its own sandbox off (it cannot nest: e3c) and deny its Read and Edit
  tools `~/.claude/.credentials.json`. Claude itself needs that file: probed, with it denied Claude says
  `Not logged in`, and it rewrites the file when the token refreshes. So it stays readable to Claude's process and so to
  its Bash; only the allowed domains can carry it out. Narrowings looked at (SRT-2 review M4):
  - srt's `credentials.files` mask on this file (tools see a sentinel, the proxy puts the real token back for
    Anthropic's hosts) is not safe: a token refresh inside would write the rotated tokens into the sandbox's copy
    only, and the owner's own login would likely break. Not probed, since the probe risks that login.
  - `CLAUDE_CONFIG_DIR` with only the token, or `apiKeyHelper`: a copy of the login (never made by a script) or an
    API key, not the subscription login; no narrowing.
  - The way that would work, not built: the owner makes a revocable `claude setup-token` token; lane-srt passes it
    as `CLAUDE_CODE_OAUTH_TOKEN` with srt's `credentials.envVars` mask (`injectHosts`: Anthropic's API hosts), which
    needs srt's experimental `tlsTerminate`; the credentials file is then denied to everything inside and the
    owner's login is untouched. It needs that owner step and a probe first.
  Claude's permission rules get `WebFetch(domain:<d>)` for each denied domain too: a second layer under srt's proxy.
- **OpenCode** (`opencode` and `opencode2`, the same binary in OpenCode 2) runs with `--standalone` whenever it takes
  that flag; lane-srt adds it if the custom command or Orca left it out. Without it OpenCode 2 hands its work to the
  machine's background service (`opencode serve --service`), whose tools run outside the sandbox. `--server` is
  refused for the same reason. `OPENCODE_CONFIG_CONTENT` gets permission rules, merged after any Orca or you give:
  its read and edit tools are denied `~/.local/share/opencode/auth.json`, and when the policy denies domains,
  `webfetch` gets a deny per domain (the second layer) and `websearch` is off. auth.json holds every provider's key
  or login (`opencode auth list`) and an OAuth login is refreshed into it, so like Claude's credentials file it stays
  readable and writable to OpenCode's process and its bash. The narrowing is the same as Claude's and not built
  either: a provider key passed as a masked env var (`credentials.envVars`, `tlsTerminate`); an OAuth login (OpenAI)
  rotates its refresh token and cannot be masked in a file. `OPENCODE_DISABLE_AUTOUPDATE` is set.
- **Orca's status hook** (Claude's script, and OpenCode's `orca-opencode*-status` plugin's `fetch`, which srt's
  `NO_PROXY` sends direct) posts to `127.0.0.1:<port>`, and Claude's uses `curl --noproxy 127.0.0.1`, which inside srt reaches an empty private loopback
  (emptying `NO_PROXY` does not help against the flag). lane-srt allows exactly `127.0.0.1:<hook port>` and
  core/srt-inside/start listens on that port inside and carries each connection through srt's proxy. srt starts the
  agent in a new session, so the same helper passes pane resizes on (SIGWINCH).
- **Fails closed**: no bwrap, socat, rg, node or pinned srt, a policy file that does not parse, or a start from the
  home folder: one `lane-srt: refused:` line with the step, and the agent does not start.
- `--version`, `-v`, `--help`, `-h` and `models` alone (Orca's probes) run plainly.

## The policy

One file, `~/.config/lane-control/sandbox-policy.json`, written from core/templates/sandbox-policy.json by machine
setup or the first change; no sandbox can write it. It has `allow` and `deny` lists of domains, IPs (and ranges) and
read and write dirs, and a `projects` map with the same lists per project. In one layer the last word wins; across the
machine and project layers, against lane-srt's carve-outs and in srt itself, deny beats allow.

- `lane-control sandbox allow <domain|ip|dir> [--write] [--project p]`: a dir is readable, with `--write` writable.
- `lane-control sandbox deny <domain|ip|dir> [--write] [--project p]`: a dir with `--write` stays readable.
- `lane-control sandbox blocked [--project p]`: what srt refused (its proxy's network denies and its write denies,
  logged per launch in `~/.local/state/lane-control/srt/violations/<project>/`), one ready allow line per item. A
  refused read is not logged by srt on Linux (the path is just not there): the lane names it in its report.
- `lane-control sandbox off [--project p]` (the owner, typed in a terminal) and `on`: the opt-out, recorded in the
  policy file and shown by `sandbox show`; lane-srt then runs the agent plainly and says so on one line.
- `lane-control sandbox show [--project p] [--json]`.

A change applies at an agent's next start (an OpenCode one too: restart it). A lane names what it needed and was
refused on its report's deviations line (`blocked: <item>`); the coordinator asks the owner one allow line.

## Reporting from inside: the relay

A sandboxed agent cannot reach Orca: no Unix sockets, and Orca's token is unreadable. Inside, `orca` and `orca-ide`
(and `ORCA_CLI_COMMAND`) are core/srt-inside/orca, which takes `orca orchestration send` only. It writes the send
into this terminal's outbox (`~/.local/state/lane-control/srt/outbox/<terminal handle>/`, the only part of that tree
the sandbox can write) and waits for the answer. The relay (core/scripts/lane-relay; one per machine, never root;
lane-srt starts it when it is not running, `lane-control sandbox relay` runs it in a terminal) sends it with
`orca orchestration send --from <that handle>` and the send flags as text: a body file is read inside, so nothing the
sandbox cannot read goes out. `--to`, `--file`, `--payload` and the remote flags are refused. Every other verb
(`check`, `ask`, `reply`) does not work inside: a coordinator's verbs are SRT-6.

## What it does not cover yet

- `~/.claude.json` must be writable for Claude, and it holds user-scope MCP servers: a sandboxed Claude could add
  one that your next unsandboxed session starts. With every Claude start under lane-srt that session is sandboxed too.
- The owner's own Claude hooks run inside with the agent (a hook that needs a socket or a denied dir fails there).
- `lane-heavy` inside has no systemd scope (no D-Bus) and its slot dir is the sandbox's own: no machine-wide slot.
- `orca orchestration check` and `ask` inside (a lane cannot read its mail or ask): SRT-6.
- `~/.config/lane-control` is not readable inside (machine.conf, the policy): a lane-control command run by an
  agent reads its defaults there.
- OpenCode's `auth.json` and Claude's credentials file are readable to the agent's own shell (above); macOS is
  untested.
- OpenCode's `acp` server (Agent Client Protocol) takes no `--standalone`; Orca's terminals do not start it, and
  where it runs (if Orca's chat view uses it) is not probed.
- The owner's local MCP servers start inside with the agent: one that writes outside the allowed dirs fails there
  (probed: a uvx one wanted `~/.local/share/uv`, now in the cache root).

## SRT-3 probes (2026-12-03, srt 0.0.83, Claude Code 2.1.335, OpenCode 2.2.1)

bwrap from the nix store on a scratch PATH (it is not on this machine's PATH yet); real logins, a scratch git repo.

| Probe | Claude (haiku) | OpenCode 2 (`run --standalone --auto`, glm-5.3-flash) |
|---|---|---|
| Logs in and answers under lane-srt | yes | yes |
| `~/.mozilla`, `~/.ssh`, `~/.config/gh` | not there | not there |
| `curl https://example.com` (not allowed) | 403 at srt's proxy | 403 at srt's proxy (`CONNECT tunnel failed`), logged |
| `curl https://github.com` (allowed) | 200 | 200 |
| The agent's own fetch tool to example.com | WebFetch `EGRESS_BLOCKED` | webfetch `Transport error`, logged by srt |
| A remote MCP server on an unlisted host | (e3b) | refused at srt's proxy, logged (`mcp-probe.example.net:443`) |
| Permission second layer (no srt) | WebFetch(domain:) deny | read deny on a named file, webfetch deny on example.com: both `Permission denied`; a control file and github.com work |
| `orca orchestration send --from <other>` inside | (live test, stub agent) | outbox, then the relay sends with `--from` = the outbox's terminal |
| Its credentials file from its own shell | readable | readable |

## SRT-2: probes and readiness

- **srt pin**: `@anthropic-ai/sandbox-runtime` **0.0.83** (`core/srt.py`, `VERSION`). Move the pin only after a probe
  run on the new version. lane-control uses srt from `<data dir>/lane-control/srt/<version>/` when it is there
  (machine setup lays it in SRT-3), else it installs the pin into a temp prefix for the run.
- **Readiness**: `lane-control sandbox check [--json]` (`core/scripts/sandbox-probe check`), read only. It checks
  bwrap, socat and rg on PATH, user namespaces, the pinned srt, a real srt launch and the srt probes (groups c and
  d), and prints one `todo:` line per thing to do, such as the NixOS package line. Since SRT-3 it also says whether
  agents run under srt: the policy file, Orca's custom command per agent (read only, `set` or a `todo:` with the exact
  text) and the relay. `machine-setup` runs it with `--install`, which lays the pinned srt in the data dir. With a lane name, `lane-control sandbox check <lane> --sha S -- <cmd>` is still the old bwrap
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
