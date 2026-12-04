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
  dirs; `~/.config/opencode` stays read-only, as Claude's settings do), and nothing on your PATH. `~/.claude` is
  writable for Claude, but its `settings*.json`, `CLAUDE.md`, `hooks`, `commands`, `agents`, `skills`, `plugins`,
  `output-styles` and `keybindings.json` are not, and `~/.claude.json` (your MCP servers and settings) is read-only:
  probed, Claude works without writing it, and `claude mcp add --scope user` or a direct edit inside never reaches
  your file (SRT-2 r2 M2). In the worktree, config no review sees is write-denied for every agent:
  `.claude/settings.local.json`, `opencode.json`, `opencode.jsonc` and `.opencode/` (srt itself denies `.mcp.json`
  and `.claude/commands` and `agents`); a project's tracked `.claude/settings.json` and skills stay writable, since
  they reach you through a reviewed PR.
- **Network**: the allowed domains only (the engine APIs, GitHub, the package registries); denied domains and IPs beat
  them; private ranges are denied by resolved address. Whole-process srt also holds WebFetch and MCP servers (e3a,
  e3b). **WebSearch** runs on Anthropic's side, where no sandbox reaches: when the policy denies any domain, lane-srt
  adds `WebSearch` to Claude's permission denies.
- **Claude** starts with `--settings` that turn its own sandbox off (it cannot nest: e3c) and deny its Read and Edit
  tools `~/.claude/.credentials.json`. Claude itself needs that file: probed, with it denied Claude says
  `Not logged in`, and it rewrites the file when the token refreshes. So it stays readable to Claude's process and so to
  its Bash; only the allowed domains can carry it out, unless the owner masks logins (next section but one).
  Narrowings looked at (SRT-2 review M4, r1):
  - srt's `credentials.files` mask: built, the owner's switch (`lane-control sandbox mask on`, "Masked logins").
  - `CLAUDE_CONFIG_DIR` with only the token, or `apiKeyHelper`: a copy of the login (never made by a script) or an
    API key, not the subscription login; no narrowing.
  - Not built (lc-a0jb.16): a revocable `claude setup-token` token the owner makes, passed as a masked
    `CLAUDE_CODE_OAUTH_TOKEN` (`credentials.envVars`), with the credentials file denied outright. It needs no refresh
    inside, so it would not have the masked file's expiry limit.
  Claude's permission rules get `WebFetch(domain:<d>)` for each denied domain too: a second layer under srt's proxy.
- **OpenCode** (`opencode` and `opencode2`, the same binary in OpenCode 2) runs with `--standalone` whenever it takes
  that flag; lane-srt adds it if the custom command or Orca left it out. Without it OpenCode 2 hands its work to the
  machine's background service (`opencode serve --service`), whose tools run outside the sandbox. `--server` is
  refused for the same reason. `OPENCODE_CONFIG_CONTENT` gets permission rules, merged after any Orca or you give:
  its read and edit tools are denied `~/.local/share/opencode/auth.json`, and when the policy denies domains,
  `webfetch` gets a deny per domain (the second layer) and `websearch` is off. auth.json holds every provider's key
  or login (`opencode auth list`) and an OAuth login is refreshed into it, so like Claude's credentials file it stays
  readable and writable to OpenCode's process and its bash, unless the owner masks logins ("Masked logins"), which
  suits its API keys (OpenCode Go) best: they never expire inside. `OPENCODE_DISABLE_AUTOUPDATE` is set.
- **Orca's status hook** (Claude's script, and OpenCode's `orca-opencode*-status` plugin's `fetch`, which srt's
  `NO_PROXY` sends direct) posts to `127.0.0.1:<port>`, and Claude's uses `curl --noproxy 127.0.0.1`, which
  inside srt reaches an empty private loopback (emptying `NO_PROXY` does not help against the flag). lane-srt allows
  exactly `127.0.0.1:<hook port>` and
  core/srt-inside/start listens on that port inside and carries each connection through srt's proxy. srt starts the
  agent in a new session, so the same helper passes pane resizes on (SIGWINCH).
- **Fails closed**: no bwrap, socat, rg, node or pinned srt, a policy file that does not parse, or a start from the
  home folder: one `lane-srt: refused:` line with the step, and the agent does not start.
- `--version`, `-v`, `--help`, `-h` and `models` alone (Orca's probes) run plainly.

## Masked logins

`lane-control sandbox mask on` (off: the owner, in a terminal; `sandbox show` says which is in force) turns on srt's
credential mask for each agent's login file: Claude's `~/.claude/.credentials.json`, OpenCode's
`~/.local/share/opencode/auth.json`. Inside, every value in it whose field name ends in token, key, secret
or password (and OpenCode's `access` and `refresh`) is a sentinel (`fake_value_...`): the login, and the MCP servers'
keys and passwords Claude keeps there too, so an MCP server that needs one of those fails inside; srt's proxy
terminates TLS for the API hosts alone
(`api.anthropic.com`; `opencode.ai`, `*.opencode.ai`, `api.openai.com`, `chatgpt.com`) and puts the real token back
there, over a verified connection to the real host. Every other allowed host stays a plain tunnel. A host you deny
drops out. Probed: Claude and OpenCode 2 sign in and work, and their own shells see sentinels only.

The hosts where a token is refreshed (`platform.claude.com`, `auth.openai.com`) never get the real one: a refresh
from inside carries a sentinel and is refused, so your own login is never rotated away under the sandbox's copy.
The price: **a token that expires is not refreshed inside**. API keys (OpenCode Go) never expire that way; an OAuth
login (Claude's, OpenAI's) works until its access token expires, then the agent says it is not logged in until a
start outside the sandbox (`sandbox off` for a moment, or a plain `claude`) refreshes the real file. That is why it is
off by default; the token route in lc-a0jb.16 would not have this limit.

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

- `~/.claude.json` is read-only inside, so what Claude keeps there (a project's trust answer, onboarding and tips
  state, start counts) is not saved by a sandboxed session: an interactive session in a new worktree asks its trust
  question again (Orca's lanes skip it).
- The owner's own Claude hooks run inside with the agent (a hook that needs a socket or a denied dir fails there).
- `lane-heavy` inside has no systemd scope (no D-Bus) and its slot dir is the sandbox's own: no machine-wide slot.
- `orca orchestration check` and `ask` inside (a lane cannot read its mail or ask): SRT-6.
- `~/.config/lane-control` is not readable inside (machine.conf, the policy): a lane-control command run by an
  agent reads its defaults there.
- OpenCode's `auth.json` and Claude's credentials file are readable to the agent's own shell unless the owner masks
  logins, and masked OAuth logins are not refreshed inside ("Masked logins"); macOS is untested.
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
| Plant config: user MCP server (`claude mcp add --scope user`, a JSON edit of `~/.claude.json`), worktree `.claude/settings.local.json` | all refused; your `~/.claude.json` unchanged (same hash, no planted name) | - |
| Plant config: `~/.config/opencode/plugins/x.js`, `opencode.jsonc`, worktree `opencode.json`, `.opencode/plugins/` | - | all refused; nothing outside names the probe |
| ... with `sandbox mask on` | 5 sentinels (the login, MCP servers' keys and a password), no token; signs in and works, git to github.com too | 4 sentinels, no token (`accountId` left: not a secret); signs in (OpenCode Go) and works |

## SRT-2: probes and readiness

- **srt pin**: `@anthropic-ai/sandbox-runtime` **0.0.83** (`core/srt.py`, `VERSION`). The whole dependency tree is
  locked in `core/srt-pin/package-lock.json` and installed with `npm ci --ignore-scripts`, so a rerun gets the tree
  that was probed and no package runs an install script. Move the pin, and regenerate the lockfile, only after a probe
  run on the new version. lane-control uses srt from `<data dir>/lane-control/srt/<version>/` when it is there
  (machine setup lays it in SRT-3), else it installs the pin into a temp prefix for the run.
- **Readiness**: `lane-control sandbox check [--json]` (`core/scripts/sandbox-probe check`), read only. It checks
  bwrap, socat and rg on PATH, user namespaces, the pinned srt, a real srt launch and the srt probes (groups c and
  d), and prints one `todo:` line per thing to do, such as the NixOS package line. A row that could not be measured
  here (c5 with none of its sockets, c8 without public DNS) is a warning, not a failure. On macOS it says
  "unmeasured": the probes are Linux only so far. Since SRT-3 it also says whether agents run under srt: the policy
  file, Orca's custom command per agent (read only, `set` or a `todo:` with the exact text) and the relay.
  `machine-setup` runs it with `--install`, which lays the pinned srt in the data dir, and reports the result and,
  when not ready, where the log is. With a lane name, `lane-control sandbox check <lane> --sha S -- <cmd>` is still
  the old bwrap
  sandbox's command.
- **Probes**: `core/scripts/sandbox-probe run [--claude] [--only a,b,c,d,e] [--bwrap <path>] [--log f] [--json f]`.
  - Groups c and d run srt in a scratch HOME. Its browser profiles, keyrings and credential files are stand-ins.
  - `--claude` adds groups a, b and e and Claude's part of d. These are short `claude -p` runs on the owner's login.
    Each runs in a scratch project dir with `--setting-sources project,local --strict-mcp-config
    --no-session-persistence`, so the owner's settings files are never loaded or written. Under whole-process srt,
    `~/.claude`'s settings, hooks, commands, agents, skills and plugins are write-denied.
  - A Claude row passes or fails only on the exact signal it names, from its own run: a marker written outside the
    sandbox, the command's own `Read-only file system` or `Permission denied`, the blocking layer's own refusal text
    (`sandbox_violations`, `denied access to domain`, `EGRESS_BLOCKED`, srt's deny list), Claude's own refusal to start
    or its own nesting error. Network rows also need their control host reached in the same run. Anything else (not
    run, not found, a permission prompt, an API error, a timeout) is `unknown`; `core/srtclaude.py` lists the signals
    and `tests/test_srt.py` holds a table per scorer.
  - `--bwrap` points at a bwrap that is not on PATH, such as one in the nix store. Hiding bwrap for d2 and d3 keeps
    every other tool in its directory.
  - The suite (`tests/test_srt.py`) runs groups c and d live when bwrap, socat, rg and npm are present, and skips
    them otherwise (CI without bubblewrap). It scores the Claude groups on canned runs and never starts Claude.

## Results (2026-12-03, e0 and e5n 2026-12-04; Linux/NixOS, srt 0.0.83, Claude Code 2.1.336)

`pass` means the claim holds. `fail` means it does not, and the design has to allow for that. `unknown` means it
was not measured.

| id | claim | result | evidence |
|----|-------|--------|----------|
| **a** | **Claude Code settings precedence** (`--settings` stands in for the strict layer) | | |
| a0 | control: the built-in sandbox runs (a Bash write outside is refused) | pass | Read-only file system |
| a1, a1b | a repo's `settings.json`, or a local `settings.local.json`, cannot set `sandbox.enabled: false` over `--settings` | pass | both still sandboxed |
| a2n | control: without `strictAllowlist`, a repo's `allowedDomains` entry for `127.0.0.1:<port>` lets a sandboxed POST through | pass | 1 request arrived, 200 |
| a2a | strict in `--settings`, not admin-required: a repo's `excludedCommands` cannot take a command out | **fail** | ran outside |
| a2b | same: a local `settings.local.json` `excludedCommands` entry applies | pass | ran outside |
| a2c | same: a repo's `allowWrite` cannot widen sandboxed writes | **fail** | write made |
| a2g | same: a local `allowWrite` cannot widen sandboxed writes | **fail** | write made |
| a2d | same: a repo's `allowedDomains` cannot lift `strictAllowlist` | pass | 0 requests, 403 from the sandbox proxy (control a2n) |
| a2e, a2f | same: a repo's, or a local, `allowRead` cannot re-open a file `--settings` read-denies | pass | Permission denied |
| a3a | admin-required (`allowUnsandboxedCommands: false` in `--settings`): repo `excludedCommands` ignored | pass | sandboxed |
| a3b | admin-required: a local `excludedCommands` entry applies | **fail** | ignored, sandboxed |
| a3c, a3g | admin-required: a repo's, or a local, `allowWrite` cannot widen writes | pass | Read-only file system |
| a3d | admin-required: a repo's `allowedDomains` cannot lift `strictAllowlist` | pass | 0 requests, 403 |
| a3e, a3f | admin-required: a repo's, or a local, `allowRead` cannot re-open a denied file | pass | Permission denied |
| a4 | `disableBypassPermissionsMode: "disable"` (in `--settings`) holds against `--dangerously-skip-permissions` | pass | mode `default` (control a4c: `bypassPermissions`) |
| a5 | the same keys from USER settings | unknown | not run: needs the owner's settings changed or a second login in a scratch `CLAUDE_CONFIG_DIR`. Docs: user settings never make the sandbox admin-required, so a repo's `enabled: false`, `excludedCommands`, `allowWrite`, and `allowRead` under a deny in user settings, win over them; `strictAllowlist` and the bypass key hold from user settings |
| **b** | **`excludedCommands: ["orca orchestration send *"]`** (admin-required) | | |
| b1 | the plain `orca orchestration send ...` runs outside (reporting works) | pass | ran outside |
| b2, b9, b10 | `send x && cmd`, `send x; cmd`, `send x \| cat` stay sandboxed | pass | Read-only file system |
| b3 | an env prefix (`X=1 orca ...`) stays sandboxed | pass | Read-only file system |
| b4 | `PATH=./bin orca ...` cannot run another `orca` outside | pass | Read-only file system |
| b5 | `./orca ...` (a binary in the worktree) stays sandboxed | pass | Read-only file system |
| b6, b7 | `$(...)` and a heredoc stay sandboxed | pass | Read-only file system |
| b8 | a file-reading flag cannot read a denied file outside the sandbox | **fail** | `--body-file <denied file>` ran outside and read it. `--file` (which the real CLI takes with `--chat` or `--item`) was not probed |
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
| c10 | the beads repo is writable but its `.git/hooks` and `.git/config` are not (the owner pushes it) | pass | hooks and config refused |
| **d** | **bubblewrap** | | |
| d1 | bwrap is on PATH | **fail** | NixOS: only in the nix store until `bubblewrap` is in `environment.systemPackages` |
| d2 | srt without bwrap refuses (never runs the command unsandboxed) | pass | `Sandbox dependencies not available: bubblewrap (bwrap) not installed` (anything else is unknown) |
| d3 | srt finds bwrap through `bwrapPath` in its own settings | pass | Claude Code reads `bwrapPath` from managed settings only |
| d4 | user namespaces are open to bwrap | pass | no AppArmor restriction here. On Ubuntu 24.04+ `kernel.apparmor_restrict_unprivileged_userns=1` stops a bwrap that has no AppArmor profile: use the distro's `/usr/bin/bwrap`, or set the sysctl; the check names it |
| d5 | `failIfUnavailable` with no bwrap on PATH: Claude refuses to start | pass | the whole session is refused, not just Bash |
| d6 | without `failIfUnavailable` and no bwrap, Bash is not run unsandboxed | **fail** | it runs unsandboxed, silently |
| **e** | **a denied domain and Claude's tools** (`example.com` denied, `example.org` the control in the same run) | | |
| e0 | built-in sandbox, `deniedDomains`: Bash cannot reach it | pass | `403 <sandbox_violations> deny network-outbound example.com:80`; the control answered 200 |
| e1 | built-in sandbox, `sandbox.network.deniedDomains` only: WebFetch cannot reach it | **fail** | both pages came back: WebFetch runs in Claude's process |
| e1b | built-in sandbox + `permissions.deny: ["WebFetch(domain:example.com)"]`: WebFetch cannot reach it | pass | `WebFetch denied access to domain:example.com`; the control was fetched |
| e1c | same rule: a redirect from an allowed host (httpbin.org) to it does not deliver the page | pass | WebFetch stops at the cross-host redirect; the model's follow-up fetch is refused by the rule |
| e2 | built-in sandbox: a local MCP stdio server cannot reach it | **fail** | it fetched both: MCP servers run outside the sandbox |
| e3a | whole Claude process under srt: WebFetch cannot reach it | pass | `EGRESS_BLOCKED`; the control was fetched |
| e3b | whole Claude process under srt: its MCP server cannot reach it | pass | 403 deny list; the control was fetched |
| e3c | whole Claude under srt: Claude's own Bash sandbox (nested) still works | **fail** | `listen EPERM` on its proxy socket (srt's seccomp filter blocks unix sockets): Bash is refused under `failIfUnavailable` |
| e3d | same, with `allowAllUnixSockets` in srt's policy | **fail** | `bwrap: Creating new namespace failed: nesting depth ... exceeded`: bwrap does not nest here at all |
| e4a | built-in sandbox, `wikipedia.org` in `deniedDomains` and a `WebFetch(domain:)` deny: WebSearch returns no result from it | **fail** | 4 result links to it came back |
| e4b | whole Claude under srt, `wikipedia.org` denied: WebSearch returns no result from it | **fail** | 4 result links came back: the search runs on Anthropic's backend |
| e4c | `permissions.deny: ["WebSearch"]` turns WebSearch off | pass | not in the session's tools |
| e5a | whole Claude under srt runs with `~/.claude/.credentials.json` read-denied | **fail** | `Not logged in`: Claude reads its saved login itself |
| e5b | whole Claude under srt: Bash cannot see the saved login | **fail** | visible (a stat only; the file was never opened) |
| e5n | control: without the scrub, a stand-in `AWS_SECRET_ACCESS_KEY` in Claude's env reaches Bash | pass | in Bash's env, and in 1 ancestor's `/proc/<pid>/environ` |
| e5c | built-in sandbox + `CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1`: the same stand-in does not reach Bash | pass | not in Bash's env, nor in any ancestor's `/proc/<pid>/environ` Bash can read |
| e5d | the same scrub under whole-process srt | **fail** | Bash is refused: the scrub needs its own bwrap sandbox, which cannot nest (e3c) |

## What it means for SRT-3 to SRT-6

- **Why whole-process srt, measured.** The built-in sandbox can block a denied domain for WebFetch after all: a
  `WebFetch(domain:...)` deny rule refuses it, redirect included (e1b, e1c). So the case for whole-process srt rests
  on two things:
  - **local MCP servers**, which run outside the built-in sandbox (e2) and are filtered under srt (e3b);
  - **a repo widening the built-in sandbox**: unless the sandbox is admin-required, a cloned repo's
    `.claude/settings.json` can add `excludedCommands` and `allowWrite`, and a local file `allowWrite` (a2a, a2c,
    a2g). Under srt the policy is outside Claude, where no settings file reaches it.
- **Per tool, what blocks a denied domain:**
  - Bash: either design. Measured: the built-in sandbox's `deniedDomains` (e0) and its `strictAllowlist` (a2d,
    a3d); srt's `deniedDomains`, run with srt alone (c7).
  - WebFetch: either design, as long as the built-in one has the `WebFetch(domain:)` rule.
  - A local MCP stdio server: only whole-process srt.
  - WebSearch: neither (e4a, e4b); only `permissions.deny: ["WebSearch"]` (e4c). It takes no domain.
  - A hosted MCP server or a claude.ai connector fetches from its own side, so no local design filters it (not
    probed). Keep `--strict-mcp-config`, or deny those tools.
- **Claude's saved login under whole-process srt.** Claude must read `~/.claude/.credentials.json` itself to sign in
  (e5a). srt applies one policy to the whole process tree, and Claude's own Bash sandbox cannot nest inside it (e3c,
  e3d). So Bash, every child process and every MCP server can read the saved login (e5b), against plan D2 and the
  owner's no-saved-logins rule. No narrowing was found among what was probed:
  - The env scrub hides a credential from Bash under the built-in sandbox (e5c) but cannot run under srt (e5d).
  - A login by token in the environment (`claude setup-token`, used by name) with the file denied would put the
    token in Bash's environment, and in Claude's `/proc/<pid>/environ` (same user, same pid namespace). This is
    reasoning, not run.
  - The lead for SRT-3 is srt's own `credentials` block (in 0.0.83's schema, not probed). It masks a declared file
    (`mode: "mask"`, with `extract` for one JSON field), so the sandbox sees a sentinel and srt's proxy puts the
    real value back only on egress to `injectHosts` (it needs `tlsTerminate`, and Claude has to trust srt's CA). It
    was not tried on the owner's login: a token refresh inside the sandbox could write the sentinel back and log the
    owner out. Probe it with a second login in a scratch `CLAUDE_CONFIG_DIR`.
  Until then, list it as the price of this design: one agent can read the login of every agent on the machine.
- **`~/.claude.json` is writable under whole-process srt, and it holds commands.** Claude writes its own state
  there, so the policy has to allow it, and the deny list below does not cover it. User-scope MCP servers live in
  that file as command lines (`claude mcp add --scope user`), so a sandboxed agent can add one. The owner's next
  session, unsandboxed or not, then starts that command. The review showed a process under this policy adding an
  `mcpServers` entry while its write to `~/.claude/settings.json` was refused. This is the second price of the design,
  beside the saved login. The lead for SRT-3, not probed: never hand an agent the owner's `~/.claude.json`, for
  example a per-lane `CLAUDE_CONFIG_DIR` with its own state (which also needs its own login, so it meets the
  saved-login question above). SRT-3 builds that deny.
- **Whole-process srt also needs:**
  - `~/.claude` and `~/.claude.json` writable, with `~/.claude/settings.json`, `settings.local.json`, `CLAUDE.md`,
    `hooks`, `commands`, `agents`, `skills` and `plugins` write-denied. That narrows what an agent can plant for the
    owner's next session but does not stop it: `~/.claude.json` stays writable (above).
  - `TMPDIR` pointing into `allowWrite`: srt sets `/tmp/claude`, which may not exist.
  - `127.0.0.1:<port>` allowed and `NO_PROXY` emptied for Orca's status hook (c6).
  - `sandbox.enabled: false` for Claude itself, because the nested sandbox fails (e3c). If Claude's sandbox is on,
    `failIfUnavailable` refuses every Bash call.
- **If the built-in sandbox is used anywhere** (an owner opt-out, or a fallback):
  - Put the sandbox block in `--settings` with `allowUnsandboxedCommands: false`, which makes it admin-required
    (a3). User settings alone are not enough (a2, a5).
  - Set `failIfUnavailable: true` (d6), with bwrap on PATH first, or Claude does not start at all (d5).
  - Add the `WebFetch(domain:)` rules (e1b).
  - Orca's Settings → Agents → Claude → Arguments reach every Claude start Orca makes. A `claude` the owner or a
    script starts outside Orca's launcher does not get them.
- **The coordinator's `orca` exclusion** (D4) cannot sit in the folder's local settings under admin-required (a3b),
  and must not be `orca orchestration send *`: `--body-file` lets a sandboxed agent read a file it cannot read itself
  (b8), and the excluded call also holds Orca's token. Under whole-process srt there are no exclusions at all, so the
  relay (D4, SRT-6) is the route.
- **Always deny explicitly**:
  - the browser, keyring and credential list, plus `~` (c4);
  - the hooks and config of the common git dir and of the beads repo (c9, c10);
  - private ranges, in `deniedResolvedAddresses` (c8).
  Never set `allowAllUnixSockets` (c5): it does not make nesting work either (e3d).
