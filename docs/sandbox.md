# Sandboxing agents with srt

The plan (owner, 2026-12-03): every agent (Claude Code and OpenCode; lanes, reviewers, coordinators, the owner's own
sessions) runs as a whole process under Anthropic's sandbox-runtime (srt), unless the owner opts out. SRT-2 measured
what srt holds (the probes and results below); SRT-3 runs the agents under it (`lane-srt`, next section).

## Switching it on (SRT-5)

The owner's steps, in order (lane-control never edits Orca's, Claude's, OpenCode's or NixOS settings):

1. bubblewrap, socat and rg on PATH. NixOS: `environment.systemPackages = with pkgs; [ bubblewrap socat ripgrep ];` then `sudo nixos-rebuild switch` (other systems: step 3 prints the line).
2. `lane-control update` (from now on every coordinator start goes through lane-srt: until step 3 is done it refuses, with the step).
3. `lane-control sandbox check --install` (or `lane-control machine setup`, which also writes the policy file from the repo's defaults): lays the pinned srt in lane-control's data dir and runs the readiness check, which ends with the escape probes ("The escape probes": one line each, and `not ready` with the name of any that escaped); do now the `todo:` lines for the tools and the pinned srt; its gh and Orca custom command `todo:` lines are steps 4 and 6 to 8, in this order.
4. The gh token (D8; "The gh token" below): `DBUS_SESSION_BUS_ADDRESS=unix:path=/dev/null GH_CONFIG_DIR=~/.config/lane-control/gh gh auth login --insecure-storage --with-token < <token file>`, a fine-grained token over the selected repos (contents and pull requests, no admin, no workflows); delete the file after.
5. A trial lane, from a plain terminal in a project folder: `~/.local/share/lane-control/current/core/scripts/lane-srt trial claude --spec-file task.md` ("The trial path" below): its report arrives, `worker-release` it, close its terminal.
6. Orca, Settings -> Agents -> Claude -> custom command: `~/.local/share/lane-control/current/core/scripts/lane-srt claude` (your home written out).
7. Orca, Settings -> Agents -> OpenCode 2 -> custom command: `~/.local/share/lane-control/current/core/scripts/lane-srt opencode2 --standalone` (lane-srt adds `--standalone` when it is missing).
8. Orca, Settings -> Agents -> OpenCode -> custom command: `~/.local/share/lane-control/current/core/scripts/lane-srt opencode`; keep each agent on CLI, not Chat (its Chat | CLI choice: a chat worker has no terminal, so no outbox, and a sandboxed coordinator's worker-start refuses it, SRT-6 r2 M7).
9. `lane-control coordinator restart <project>` for each project; the machine coordinator (it has no restart): ask it in its terminal to write its handover and stop, close that terminal, then `lane-control coordinator start machine`. Each comes back under lane-srt: `lane-control coordinator status <project>` (and `status machine`) says `sandbox: on`; one still running from before says `sandbox: off for the running ...` with the step.

`lane-control sandbox check` says `set` or `not set` for steps 6 to 8; Orca appends its own arguments after them. Every
Claude and OpenCode start in Orca then goes through lane-srt: lanes, reviewers, your own tabs; coordinators through
`lane-control coordinator start` (step 9).

**Switching it back off** (a person, typed in a terminal; no agent can): `lane-control sandbox off` for the machine (or
`--project <p>` for one), then restart the coordinators as in step 9 (status says `still under lane-srt until it
restarts` for one not yet restarted): they start without lane-srt, said on one line, and so does
every lane-srt start (it runs the agent plainly). To take lane-srt out of Orca too, clear the three custom commands.
`lane-control sandbox on [--project <p>]` undoes it.

Before relying on it against a hostile agent, read "What it does not cover yet": a repo an agent nests in its worktree
still runs code outside (r3 n3).

## lane-srt: what an agent gets

`lane-srt <agent> [args]` (core/scripts/lane-srt) reads the policy, writes srt's settings for this launch where no
sandbox can write (`~/.local/state/lane-control/srt/run/`), and execs the agent under the pinned srt through
core/srt-run.mjs, srt's own library plus a log of every refusal. It prints one line saying so.

- **Reads**: the home folder is denied, with carve-outs: the agent's own config and data only (Claude: `~/.claude`
  but other projects' transcripts, the prompt history (`history.jsonl`), `file-history`, `plans`, `todos`,
  `session-env`, `shell-snapshots` and `paste-cache` (r2 m2: they hold every project's prompts and file copies),
  `~/.claude.json`; OpenCode: `~/.config/opencode`, `~/.local/share/opencode` but your OpenCode's own databases
  (r2 M5), `~/.local/state/opencode`, and Claude's `skills` and `CLAUDE.md`, which it reads too; r1 M4: neither reads the other's
  logins), `~/.agents/bin`, `~/.local/bin`, lane-control's tree, `~/.gitconfig`, `~/.config/git`, Orca's hook scripts
  and the plugin dirs Orca names, the worktree, the git common dir, the project's beads repo and the dedicated gh dir.
  Always denied, whatever a layer says: browser profiles (`~/.mozilla`, Chromium, Chrome, Brave, flatpak and snap
  apps), keyrings, `~/.ssh`, `~/.gnupg`, `~/.config/gh` (your full token), Orca's runtime file (its token starts
  unsandboxed agents), `~/.aws`, `~/.kube`, `~/.netrc`, `~/.password-store`, `~/.docker/config.json`, git's credential
  stores (`~/.config/git/credentials`, `~/.git-credentials`), Claude's `.device-keys.json` (to OpenCode) and
  OpenCode's `auth.json` (to Claude). Outside the home folder everything stays readable: `/tmp` (other sessions'
  scratch files), `/run/user/<uid>` and the rest ("What it does not cover yet").
- **Writes**: a short allowlist, below ("What an agent can write"); everything else it can read is read-only.
- **Network**: the allowed domains only (the engine APIs, GitHub, the package registries); denied domains and IPs beat
  them; private ranges are denied by resolved address, except a private address the owner allowed (below). Whole-process srt also holds WebFetch and MCP servers (e3a,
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
  `webfetch` gets a deny per domain (the second layer) and `websearch` is off. `OPENCODE_DISABLE_AUTOUPDATE` is set.
  OpenCode 2 reads **lane-srt's own config folder** (`OPENCODE_CONFIG_DIR`, made per launch where no sandbox writes,
  read only inside) in place of yours: your `opencode.json(c)` less its MCP servers, and a link to every other entry
  of your folder (plugins, skills, `AGENTS.md`), so they load as before ("MCP servers and hooks").
  Inside, OpenCode keeps **its own database per project** (`OPENCODE_DB`, "OpenCode's database" below): it never
  writes or reads yours.
- **Orca's status hook** (Claude's script, and OpenCode's `orca-opencode*-status` plugin's `fetch`, which srt's
  `NO_PROXY` sends direct) posts to `127.0.0.1:<port>`, and Claude's uses `curl --noproxy 127.0.0.1`, which
  inside srt reaches an empty private loopback (emptying `NO_PROXY` does not help against the flag). lane-srt allows
  exactly `127.0.0.1:<hook port>` and
  core/srt-inside/start listens on that port inside and carries each connection through srt's proxy. srt starts the
  agent in a new session, so the same helper passes pane resizes on (SIGWINCH).
- **MCP servers** (SRT-5): only those allowed for the launch, the role's extras and the names the policy allows; Claude
  with `--strict-mcp-config` and `--no-chrome`, OpenCode reading lane-srt's own config folder, which holds none of
  your servers, and refused when a project file it reads names any MCP server ("MCP servers and hooks"); a definition
  only from your own config, a variable only one the policy names (`--env`). lane-srt's line names them.
- **Environment** (r1 m4): only the names an agent needs go in: the basics (`PATH`, `HOME`, the locale, the
  terminal, `XDG_*`), `LANE_*`, Orca's hook and pane variables, `CLAUDE_*`, `ANTHROPIC_*`, `OPENCODE_*` and git's
  author names, minus anything named like a token, key, secret or password; then the agent's own login variables
  (Claude: `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `CLAUDE_CODE_OAUTH_TOKEN`; OpenCode: every `*_API_KEY`, its
  providers' keys). `GH_TOKEN` and the like stay outside.
- **Fails closed**: no bwrap, socat, rg, node or pinned srt, a policy file that does not parse, a start from the home
  folder or from a folder that holds or lies inside what the sandbox protects (r1 m2: the policy, lane-control's state
  and data, Orca's, an agent's config, `~/.local/bin`, `~/.agents`), a worktree whose git records disagree (r1 B2,
  below), a folder holding a known project's checkout (r5 M1, below), or a folder holding a repo of its own (any
  `.git` below it, found on disk) that the project does not name (r2 M2, r5 B1, "What it does not cover yet"), one
  too large to look through in its time (r6: `lane-control sandbox walk`), or a named submodule whose `.git` does not
  point into a git dir no sandbox writes (r6): one `lane-srt: refused:` line with the step, and the agent does not
  start.
- srt puts empty placeholders in the worktree for the names it denies there (`.bashrc`, `.gitconfig`, `.gitmodules`,
  `.mcp.json`, `.vscode`, `opencode.json`, ...). Inside, git ignores them (r2 m3): in a known project's checkout the
  start inside (core/srt-inside/start) gives git `core.excludesFile` through `GIT_CONFIG_*`, a file in the agent's
  TMPDIR made new (a link at the name removed, never written through) holding the excludes in force plus those names,
  so `git status` lists none of them and `git add -A` works. It reads the excludes in force inside, under the
  sandbox's rules: a `core.excludesFile` naming a file the sandbox denies reads nothing (r4 B1: lane-srt made the copy
  outside, from the folder's own git config, and in a folder that is no known checkout that config was the agent's, so
  a second start handed in any file of yours, an SSH key included; r3 B1 before that: lane-srt's write in TMPDIR
  followed a link). A run that is killed leaves them: the next start removes the ones that run's
  start recorded as absent, if still empty and untracked (r1 m8); a file of yours with such a name that was there
  before is never touched (r2 n1). Nothing is removed while another agent runs there.
- The worktree's `.claude` folder is made before the start when it is missing (r2 m6): srt's placeholder for
  `.claude/settings.local.json` would otherwise make it an empty read-only folder inside, where the project's own
  `.claude/settings.json` and skills could not be made. With `.claude` there, srt's placeholder for the denied
  `.claude/settings.local.json` is a device file, which Claude reports as a settings file it could not read (probed;
  so it did before in a project that tracks `.claude`): when the worktree has no `settings.local.json`, Claude starts
  with `--setting-sources user,project` (a `--setting-sources` given keeps its other sources), so there is nothing
  local for it to load. One that is there loads as before, read only.
- Orca's probes run plainly: `--version`, `-v`, `--help` and `-h` alone, and for OpenCode `models` (for Claude it is
  a prompt, r1 m1).

## What an agent can write (SRT-3 r1)

Everything an unsandboxed process later runs or obeys must be read-only inside: Claude's shell snapshots, which every
other Claude session sources (r1 B1), a worktree's `commondir`, which the owner's next `git status` follows (B2), the
beads repo's `.beads/hooks`, which bd runs (B3), instructions and scripts in `~/.claude` (M1), the tools in OpenCode's
`bin/` (M2). A list of known bad places kept missing some, so lane-srt writes from an allowlist
(core/srtpolicy.py `WRITES`); every path an agent can write, and why:

| Path | Agent | Why |
|---|---|---|
| `{wt}` | every | the work itself |
| `{cache}` | every | package and tool caches (XDG_CACHE_HOME, npm, uv, cargo): this project's agents only |
| `{tmp}` | every | TMPDIR, this terminal's alone (outside the cache root) |
| `{outbox}` | every | this terminal's outbox: its `orca orchestration send` (the relay sends it) |
| `{sessions}` | every | a start with a lane role (a coordinator's; SRT-5): the record of its own session id, which its persona hook or plugin writes and the idle signal and the coordinator's liveness check read (outside, a record is read without following a link, at most 4 KiB; a resume takes it only in the harness's own form, a Claude UUID or OpenCode's `ses_<letters and digits>`, as one word `--resume=<id>` / `--session=<id>`, so nothing written there becomes a flag or a file on the next start's command line, r1 B2) |
| `{common}/objects` | every | git: objects a commit or fetch adds (a linked worktree) |
| `{common}/refs` | every | git: branch and remote refs (a linked worktree) |
| `{common}/logs` | every | git: reflogs (a linked worktree) |
| `{gitdir}` | every | git: this worktree's own index, HEAD, FETCH_HEAD, ORIG_HEAD and reflog (its commondir, gitdir and config.worktree stay read-only) |
| `{beads}/.beads/embeddeddolt` | every | bd: the issue database |
| `{beads}/.beads/backup` | every | bd: its backups |
| `{beads}/.beads/interactions.jsonl` | every | bd: its interaction log |
| `{beads}/.beads/last-touched` | every | bd: its last-touched marker |
| `{beads}/.beads/.local_version` | every | bd: the version that last wrote the database (after an upgrade) |
| `~/.claude/.credentials.json` | claude | Claude rewrites its login here when the token refreshes (in place): a refresh retires the old token, so a refresh it could not save would log the owner out |
| `{claude_project}` | claude | Claude's transcripts for this worktree (Orca's transcript view and --resume read them); its memory/ stays read-only |
| `{agent_data}/opencode` | opencode | OpenCode's own database for this project's agents (OPENCODE_DB): OpenCode outside obeys rows of its database (probed: a config source), so a sandboxed one never writes the owner's |
| `~/.local/share/opencode/log` | opencode | OpenCode's logs |
| `~/.local/share/opencode/shell` | opencode | the output of each command OpenCode ran (it does not start without it), never run |
| `~/.local/share/opencode/tool-output` | opencode | tool output OpenCode keeps, never run |
| `~/.local/state/opencode` | opencode | OpenCode's UI state, model choice and prompt history; plugin-meta.json and service.json stay read-only |
| a dir the owner allowed (`sandbox allow <dir> --write`) | every | the owner's own choice; never the sandbox's files, an agent's config or a folder on PATH (r1 M3), and never a git dir, a checkout or worktree, a beads workspace or a folder above one (r2 M1) |

`{wt}` is the worktree, `{cache}` `~/.cache/lane-agents/<project>` (one per project, r1 m9: `XDG_CACHE_HOME`,
`npm_config_cache`, `UV_CACHE_DIR`, `UV_TOOL_DIR`, `UV_PYTHON_INSTALL_DIR`, `CARGO_HOME`), `{tmp}` the terminal's
`TMPDIR`, `~/.cache/lane-agents-tmp/<project>/<terminal>` (outside the cache root, so no other launch of the project
reads or writes it: r2 m4), `{agent_data}` `~/.local/share/lane-agents/<project>`, `{outbox}` `~/.local/state/lane-control/srt/outbox/<terminal>`, `{common}` the git common dir,
`{gitdir}` this worktree's entry in it (`<common>/worktrees/<lane>`), `{beads}` the project's beads repo, `{sessions}`
`~/.local/state/lane-control/sessions/<the worktree's path, each other character a dash>` (made by lane-srt, a link at
the name removed first), and
`{claude_project}` `~/.claude/projects/<the worktree's path, each other character a dash>`.

Read-only although they lie under a row above (srt's literal entries, so a name that is not there yet is covered too):
the worktree's unreviewed config (`.claude/settings.local.json`, `opencode.json`, `opencode.jsonc`, `.opencode/`, and
when the worktree has its own `.beads` folder, its `hooks`, `config.yaml` and `metadata.json`; srt itself denies `.mcp.json`,
`.claude/commands` and `agents`, `.vscode`, `.idea`, shell rc files and the worktree's own `.git` hooks and config),
`{gitdir}`'s `commondir`, `gitdir` and `config.worktree`, Claude's `memory/` for this worktree (loaded into every
session there), and in OpenCode's state folder `plugin-meta.json`, `service.json` and every other entry there at the
launch that lane-srt does not know (a new name an agent adds at the top of the state folder is written). OpenCode's
data folder is read only but for `log`, `shell` and `tool-output` (r2 M5): no new name lands there.

Started in the **main checkout** (a coordinator, your own tab), an agent gets the main checkout's `.git` read only (r2
M4): `git status`, `log` and `diff` work, `git add`, `commit` and `pull` are refused (`Unable to create
.../index.lock`). A writable `.git` there cannot be held: a `commondir` an agent made in it would send your next git
command to a config it chose (r1 B2), and denying the name puts srt's placeholder there, which git reads as a
`commondir` that exists: every git command failed (probed at r1). Work that commits runs in a lane's worktree.
OpenCode's snapshots are off inside (`"snapshot": false` in its inline
config): they are git repos in its data dir that an OpenCode outside runs git in later; it loses only its own undo of
a session's edits. srt adds its own: `/tmp/claude`, and `~/.npm/_logs` when it exists (logs). Not `~/.claude/debug`, which srt
would add too: it holds every session's debug log, other projects' as well, so it is neither readable nor writable
inside (SRT-5, from SRT-4's review; srt leaves it out when nothing re-opens the home's read deny over it), and Claude
writes this launch's debug log in its own TMPDIR (`CLAUDE_CODE_DEBUG_LOGS_DIR`, which Claude 2.1.336 takes as a file,
else as a folder).
A write anywhere else in the home folder lands in srt's private tmpfs over it and is gone when the agent ends.

### What lane-srt and the relay write outside (r3 B1)

Outside the sandbox, lane-srt and the relay write as you. A file written into a folder a sandbox writes would follow a
link an agent left there (r3 B1: lane-srt's git excludes in TMPDIR overwrote any file of yours). So everything they
write lies where no sandbox writes, or is made so that no link is followed:

| What | Where | How it holds |
|---|---|---|
| srt's settings per launch, the worktree's lock and its placeholder record | `~/.local/state/lane-control/srt/run/` | no sandbox writes the state folder |
| `opencode-flags.json` (which OpenCode takes `--standalone`), `terminals/<handle>.json` (each terminal's Orca, for the relay) | `~/.local/state/lane-control/srt/` | the state folder; the record is made new and moved into place |
| the violation log per launch (core/srt-run.mjs) | `~/.local/state/lane-control/srt/violations/<project>/` | the state folder |
| the record of srt's helpers per launch (core/srt-run.mjs), removed by the watcher or the next start (TCM7) | `~/.local/state/lane-control/srt/run/helpers/<pid>-<start>.json` | the state folder; made new and moved into place, read back without following a link, as a regular file of yours under 64 KiB |
| the relay's lock, pid file, `relay.jsonl` and `relay.log` | `~/.local/state/lane-control/srt/` | the state folder |
| the relay's answer, `<id>.result.json`, and the removal of a sent `<id>.msg.json` | the terminal's outbox (a sandbox writes it) | made with `O_CREAT\|O_EXCL\|O_NOFOLLOW` or not at all; an unlink never follows a link |
| the outbox, the TMPDIR, the cache root, OpenCode's database folder, `log`, `shell`, `tool-output`, Claude's folder for the worktree (folders) | the state folder, `~/.cache/lane-agents-tmp/<project>/`, `~/.cache/lane-agents/`, `~/.local/share/lane-agents/<project>/`, `~/.local/share/opencode/`, `~/.claude/projects/` | made in a folder no sandbox writes |
| the cache's subfolders (`npm`, `uv`, ...), Claude's `memory/` for the worktree (folders) | the project's cache root, Claude's folder for the worktree (a sandbox writes them) | a link at the name is removed first; mkdir never follows one |
| the worktree's `.claude` (a folder) | the worktree | made only when no such name is there, link or not |
| the removal of the empty placeholders a killed run left | the worktree | never through a link at the name or in any folder between it and the worktree (r3 n1); never a name the index may record (its bytes followed by a NUL or `/` anywhere in an index of version 2 or 3); nothing at all when the index is not a regular file under 64 MiB of version 2 or 3 (r5 m1) |

Nothing outside opens a project's OpenCode database (r3 M1, "OpenCode's database"): the start inside makes it and
writes the keys into it.

How lane-srt holds the rest:
- **Outside, lane-srt runs no git and reads no git config value** (r4). git run in a folder obeys that folder's config
  (`core.fsmonitor` runs a command, `core.excludesFile` names a file, a `.git` file names any repo), and in a folder
  that is no known checkout all of it is the agent's: before, a repo the agent made there ran its `core.fsmonitor` at
  the next start (lane-srt's own `git ls-files`), named the project (its opt-out, its allows), and handed in any file
  of yours as the excludes. What lane-srt needs of git it reads as plain data in core/gitrecords.py: the settings
  store, the main checkout's own worktree entries and `.gitmodules` (no sandbox writes them), and the folders on
  disk. **No index is parsed** (r5 B1): a sandbox writes a lane's index, and a second reading of git's format (32-byte
  ids where git takes 20) hid a gitlink git still went into. Nested repos are found by a walk of the folder at each
  start ("What it does not cover yet"); every record file is read only when it is a regular file under a size cap,
  opened without following a link and without blocking (r5 m1: a FIFO there hung the start).
- **Which project it is** comes from the project's settings store (`~/.config/lane-control/projects/<key>/settings.json`,
  written by project-setup: the main checkout's path and the project's name). Started in that main checkout, it is the
  main checkout; in a linked worktree, it is found from the main checkout's own `.git/worktrees/<id>/gitdir`, which
  names the worktree (no sandbox writes it), and the worktree's own `.git` file and the entry's `commondir`, read as
  text, must agree with it (r1 B2): a lane that rewrote its `.git` or `commondir` (to point at a copy with
  `core.fsmonitor`, or at another project's opted-out repo) is refused, never started under that project's layer or
  opt-out. **A folder that is no known project's checkout** (a plain folder, or a repo no project-setup ran for) gets
  no git setup and no project: lane-srt says so on its one line (`no project: <folder> is no checkout of a project set
  up here, so no git setup`), takes the machine's policy and opt-out only, gives git inside no excludes, and makes the
  folder's own `.git`, when it has one at the start, read only. A repo the agent makes there is its own: your git
  there runs what it put in it (as for a nested repo, "What it does not cover yet").
- **A folder that holds a known project's checkout** (`~/code` over `~/code/proj`) is refused (r5 M1), before the
  opt-out is read, whether that checkout's `.git` is there or not: a sandbox there writes the checkout's `.git`, and a
  worktree entry it made there (naming the folder, or a new one beside the checkout) would make the next start that
  project's, its allows and its opt-out with it. Start agents in the checkout or a worktree of it.
- **The beads repo** comes from the main checkout's `.beads` link (a lane cannot write the main checkout), never a
  lane's own, and must be a git repo outside the protected paths.
- **srt 0.0.83 binds the denied home's read carve-outs back after its writable ones**, read only: a readable folder
  above a writable path would cover it (probed: `~/.claude` over Claude's project folder and credentials file, the
  common dir over objects and refs). Such a folder is read through its entries instead (`split_reads`); an entry made
  after the launch is not readable inside.

What it costs, probed (Claude haiku and OpenCode 2 under lane-srt, a scratch linked worktree and beads repo; r2:
a stand-in agent under the real srt in a scratch home):
- Claude logs in, works and saves its transcript; it saves no shell snapshots, todos, history or statsig (refused,
  and it does not mind). `git commit`, `fetch` and `push` work; `git push -u` pushes and exits 0 but cannot record
  the upstream (`<common>/config` is read-only: git prints a hint), `git remote add` and `git config` are refused, and
  git's automatic `pack-refs` prints `Unable to create .../packed-refs.lock` and goes on.
- OpenCode does not start without `shell/<project>` (its commands' output, `sh_*.out`), so `shell/` is writable. With
  that and snapshots off, OpenCode 2 (glm-5.3-flash) logs in and works; `bin`, `plugin`, `snapshot`,
  `~/.config/opencode` and Claude's skills are refused, Claude's credentials file is not there, and `GH_TOKEN` is not
  in its environment.
- With `sandbox mask on` and Orca's hook port set, Claude answers; its shell counts 5 sentinels and no token, and
  OpenCode's `auth.json` is not readable from it.
- In the main checkout (r2 M4, live test): `git status` and `git log` work, `git add` and making `.git/commondir` are
  refused.

## The helpers srt starts (TCM7)

srt 0.0.83 on Linux starts one or two socat bridges per launch (`socat UNIX-LISTEN:<tmp>/claude-http-<id>.sock,fork
TCP:localhost:<its proxy>`) as children of the runner (core/srt-run.mjs, the process lane-srt becomes), and stops
them whenever the runner exits: at the agent's normal end, when the agent is killed (`kill -9` too: bwrap ends, the
runner exits), and on TERM, INT or HUP to the runner. Only a runner that is itself killed (SIGKILL: a tool's timeout,
the OOM killer, `kill -9` of lane-srt) never gets to: its bridges ran on, reparented, for days (three from reviewers'
probe runs in scratch HOMEs, 2026-12-05). So (core/srthelpers.py):

- **The record.** Right after srt has started them, the runner writes the children it gained while srt initialized
  (the bridges; never a child it had before, such as a job a wrapper started before it exec'd lane-srt: r1 M1) to
  `~/.local/state/lane-control/srt/run/helpers/<pid>-<start>.json`, where no sandbox writes: its own pid and start
  time (the owner), the boot (`/proc/sys/kernel/random/boot_id`), and each helper's pid, start time (clock ticks
  since boot, `/proc/<pid>/stat`), name and command line. The path reaches the runner in `LANE_SRT_HELPERS`, which
  it takes out of the environment before the agent starts.
- **The watcher.** Before its exec, lane-srt starts a watcher (`srthelpers.py watch`), double forked into a session
  of its own with no terminal and none of lane-srt's files but a pidfd on lane-srt itself (the runner after the
  exec). When the runner ends, however it ends, the watcher stops the recorded helpers that still run (TERM, KILL
  after 2 s), removes their sockets and the record, and exits. A terminal's HUP or a kill of the start's process
  group does not reach it.
- **The sweep.** Each lane-srt start reads every record: one whose owner still runs (its pid names a process started
  at the recorded time, in this boot) is another live session's and is left alone; for any other, its helpers that
  still run are stopped, then the record is removed, and lane-srt says so on one line (`stopped what an ended session
  left running (its runner, pid <n>, is gone): socat pid <m> (<socket>), started <time>`).
- **The check.** `lane-control sandbox check` ends with `sandbox helpers: none left running`, or a line per record
  whose owner is gone and whose helpers still run (the next start stops them), and a line per srt bridge of yours
  that no record names and whose runner is gone (parent pid 1 or systemd: a run under another HOME, or from before
  this; never one in another PID namespace, such as inside a sandbox): those it never stops; if they are yours, stop
  each by the pid shown.

Nothing an agent can shape reaches the check raw (r1 M2): a name or socket path from a record or /proc prints with
every character but letters, digits and `._/:@+=-` as `?`, inside its own line, and a `todo:` line is only
lane-control's own text, never a pid or path it found. A record that does not read (damaged, or not in the shape the
runner writes) is renamed `<name>.damaged` with one log line, and no start or check stops on it (r1 m1).

A process is signalled only when its pid, start time and name are the record's, in the record's boot, and it runs as
you: never by name or command line alone, so a pid the system has since given to another process is never touched.
Where the kernel has pidfds, each is held by one before that check and signalled through it, so not even a pid freed
and reused between the check and the signal is hit (r1 n1).
lane-srt starts the relay too (`ensure`): one per machine, shared by every session, never a session's helper. What it
does not cover: macOS (srt starts no bridges there; nothing is recorded), a runner killed in the moment between srt
starting the bridges and its record, and a watcher killed with its runner, whose helpers run until the next start
under the same HOME (or until you stop them by the check's line).

## OpenCode's database (SRT-3 r2 M5)

OpenCode 2 keeps its logins, sessions and much of its config state in one SQLite database
(`~/.local/share/opencode/opencode.db`; `auth.json` is only imported from, on a database's first start), and an
OpenCode outside obeys rows of it. Probed in a scratch home with OpenCode 2.2.1: two rows an agent could write there
(a `wellknown:sources` origin in `kv`, a key credential for that origin in `credential`) made a plain
`opencode2 --standalone` outside fetch the origin's `/.well-known/opencode`, load its config (an MCP server) and, at
the next `opencode run`, run that server's command (`MCP-RAN`). The database must be writable for OpenCode to work,
so a shared one cannot be held. Your background service (`opencode serve --service`) reads the same file.

So under lane-srt OpenCode keeps **its own database per project**: `OPENCODE_DB` is
`~/.local/share/lane-agents/<project>/opencode/opencode.db`; your database is neither written nor read inside, and
the data folder is read only but for `log`, `shell` and `tool-output` (the live test: a planted row is refused, the
project's own database is written). What it costs:
- **Sessions made inside are not in your OpenCode outside** (and yours are not inside); `opencode -s <id>` under
  lane-srt resumes them.
- **Nothing outside opens it** (r3 M1): every OpenCode sandbox of the project writes it, so an OpenCode outside on it
  would obey what an agent planted (above), and lane-srt's own write into it could follow a link. Before, lane-srt
  ran the first start's `models` outside on it, and this section told you to log in outside on it.
- **Logins.** On a project's first start the database is made inside, before the agent, by
  `opencode2 [--standalone] models` (core/srt-inside/start), which imports `auth.json` (stale for OpenCode 2: it
  was last written by OpenCode 1); lane-srt says once what this section says. With logins unmasked, your **API-key
  logins** (OpenCode Go) are read outside from your database (read only; no sandbox writes it), handed to the start
  inside in its environment (never the agent's: the start then runs itself again from an environment without them,
  so no process inside holds them in `/proc/<pid>/environ`, r4 n2) and written into the project's database there, at
  each start. An
  **OAuth login** (OpenAI's) is never copied: a refresh inside would retire the token your OpenCode outside holds.
  Log in once per project, **under the sandbox**, in a folder of the project:
  `~/.local/share/lane-control/current/core/scripts/lane-srt opencode2 auth login openai --method chatgpt-headless`
  (it prints a link and a code to enter in your browser; or `--method key`). The browser method
  (`chatgpt-browser`) cannot work there: its callback listens on the sandbox's own loopback, which your browser
  cannot reach. With logins masked nothing is copied: OpenCode inside makes its database itself from the masked
  `auth.json`, so only what `auth.json` holds, and a login made under the sandbox, sign in there.
- A project's agents share its database, as they share its cache: what one plants there, the next OpenCode of that
  project under lane-srt obeys, inside its sandbox; nothing outside reads it. Delete the folder to start it afresh.
- `lane-srt opencode models` (Orca's probe) still runs plainly, and without `--standalone` it asks your background
  service: it reads your database, not the project's.



## Masked logins

`lane-control sandbox mask on` (off: the owner, in a terminal; `sandbox show` says which is in force) turns on srt's
credential mask for each agent's login file: Claude's `~/.claude/.credentials.json`, OpenCode's
`~/.local/share/opencode/auth.json`. Inside, every value in it whose field name ends in token, key, secret
or password (and OpenCode's `access` and `refresh`) is a sentinel (`fake_value_...`): the login, and the MCP servers'
keys and passwords Claude keeps there too, so an MCP server that needs one of those fails inside; srt's proxy
terminates TLS for the API hosts alone
(`api.anthropic.com`; `opencode.ai`, `*.opencode.ai`, `api.openai.com`, `chatgpt.com`) and puts the real token back
there, over a verified connection to the real host. Every other allowed host stays a plain tunnel. A host you deny
drops out. Probed: Claude and OpenCode 2 sign in and work, and their own shells see sentinels only. The other agent's
login file is not readable inside at all, masked or not (r1 M4: Claude's sandbox read OpenCode's `auth.json` in the
clear before).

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

One sandbox, never two (owner 2026-12-06): `sandbox: container` (set by `lane-control box container up`,
docs/containers.md) means a project's agents run in its box, where the container is the sandbox and lane-srt is not
stacked; on this machine no agent of such a project starts (`lane-control sandbox on --project <p>` gives it back).

- `lane-control sandbox allow <domain|ip|dir> [--write] [--project p]`: a dir is readable, with `--write` writable.
- `lane-control sandbox deny <domain|ip|dir> [--write] [--project p]`: a dir with `--write` stays readable; a domain
  takes its subdomains with it (`*.<domain>`), so a wildcard allow cannot let them through (r1 m6).
- `lane-control sandbox blocked [--project p]`: what srt refused (its proxy's network denies and its write denies,
  logged per launch in `~/.local/state/lane-control/srt/violations/<project>/`), one ready allow line per item: the
  exact item, shell-quoted (an agent picks the name), never a folder above it (r1 M3). An item that is or holds the
  sandbox's own files, an agent's config or a folder on PATH, or (r2 M1) that is in or above a git dir (its `config`,
  `hooks`, `info`, `modules`, `worktrees`, `commondir`), a checkout or another worktree, or a beads workspace (bd's
  `hooks`, `config.yaml`, `metadata.json`) gets a `# ...: never allowed` line instead, and `sandbox allow --write`
  refuses those, and every folder above one, however deep below it lies (r3 m1; one that takes more than 10 s or
  holds more than 500000 folders to look through is refused: name a folder further down), too. Every launch's TMPDIR, cache and data roots (`~/.cache/lane-agents-tmp`,
  `~/.cache/lane-agents`, `~/.local/share/lane-agents`) are never offered or allowed (r3 m2: another terminal's TMPDIR
  allowed would undo r2 m4), nor a folder above them (`~/.cache`); such an entry already in the file is dropped at
  the launch, with a line saying so. So the honest refusal a lane meets most (`git push -u` cannot save
  the upstream in `.git/config`) never becomes an allow line: an agent that wrote `.git/config` could set
  `core.fsmonitor`, which every git outside then runs (probed by the review). `/etc`, `/usr`, `/nix`, `/boot` and
  `/root` are never allowed either. A refused read is not logged by srt on Linux (the
  path is just not there): the lane names it in its report. Inside a sandbox the log is not readable: `sandbox
  blocked` there says so (r1 m5); it is the owner's command.
- `lane-control sandbox off [--project p]` (the owner, typed in a terminal) and `on`: the opt-out, recorded in the
  policy file and shown by `sandbox show`; lane-srt then runs the agent plainly and says so on one line.
- `lane-control sandbox show [--project p] [--json]`: the policy in force, with the MCP servers allowed and denied by
  name and each project's own layer (its opt-out, how many items it allows and denies, its MCP names, its walk time).
- `lane-control sandbox mcp allow|deny|drop <name> [--env NAME ...] [--project p]`: an MCP server a sandboxed agent
  loads, by name ("MCP servers and hooks"); `allow` is a person's (typed in a terminal), its `--env` names the
  variables the server gets from the launching environment (none without it); `drop` takes the name off both lists
  (a person's too when it takes a deny away: that widens what loads, r1 m5); `deny` and `drop` take its variables too.

**An allowed private address beats the default private-range deny.** `lane-control sandbox allow <a LAN address>` (an
address or a range in the private ranges, with or without a port) lets agents reach it although private ranges are
denied by default: srt checks those ranges for the address a name resolves to, not for an address allowed as it is.
That is the point (work on hosts in your LAN), so it is kept, and it is the owner's alone: `sandbox allow` refuses a
private address unless a person typed it in a terminal, and refuses everything inside a sandbox. `sandbox show` lists
each one on a `private addresses allowed:` line; `sandbox deny <address>` takes it back. A name that resolves to a
private address stays denied. An IPv4-mapped address (`::ffff:<a private IPv4 address>`) counts as that address (r1 m6).

**Layers and who changes them (D1, D6).** The machine's layer and one per project, in the same file, which no sandbox
reads or writes (`~/.config/lane-control` is not in any carve-out). A project's layer adds to the machine's: its allows
widen only that project's agents, its denies narrow them, and a deny in either layer beats an allow in both. The
opt-out is per layer too: `sandbox off` (the machine: every agent; `--project p`: that project's agents and
coordinator), shown by `sandbox show` and by `lane-control coordinator status`. Who: `off`, `mask off` and `mcp allow`
are a person's, typed in a terminal (an agent's shell has no terminal on its input and output, so it is refused);
inside a sandbox every change is refused with one line (`LANE_SRT_INSIDE`), since the file is not there to write and a
copy written there would vanish with the sandbox. An agent outside every sandbox (the owner's opt-out) can write the file
like any of your files: the opt-out is that.
- `lane-control sandbox walk <seconds>|default [--project p]`: how long a start looks through its folder for a repo
  of its own (default 10 s; "What it does not cover yet"). Anyone outside may set it: more time only looks further.

A change applies at an agent's next start (an OpenCode one too: restart it). A lane names what it needed and was
refused on its report's deviations line (`blocked: <item>`); the coordinator passes it on, quoted, as one allow line
for the owner.

## MCP servers and hooks (SRT-5)

The Fable verdicts' risk 1: Claude's surface outside Bash. Whole-process srt already holds every MCP server an agent
starts (its process is inside: e3b) and its hooks; what it cannot hold is a server that fetches on its own side (a
hosted server, claude.ai's connectors), and a server you would rather it never started (your browser drivers, home and
network control, anything holding your keys in its config). So a sandboxed agent loads **only the MCP servers allowed
for its launch**:

- **The role's extras**: what lane-control installs for the role (`lane-control project|machine extras add --mcp`,
  core/extras.py; basic-memory for coordinators where the machine set it up). A coordinator's start takes the
  coordinator's; a lane's or a reviewer's (which Orca starts with no role) the scopes `lane-control lane prepare`
  recorded for its worktree, outside every sandbox (`<state>/lane-control/extras/<folder>.json`). Each definition
  comes from its extra (the store no sandbox writes), its pinned files checked as `lane prepare` checks them. The
  environment variables an extra names (`--env NAME`) go into the sandbox for it, though the sandbox drops anything
  named like a token otherwise: you named them.
- **The names the policy allows**: `lane-control sandbox mcp allow <name> [--env NAME ...] [--project p]` (a
  person's). The definition comes only from what no sandbox writes (r2 B1): Claude's `~/.claude.json` (user scope, and
  local scope for the main checkout and the worktree), OpenCode's global config (`~/.config/opencode/opencode.json(c)`,
  `config.json`, `OPENCODE_CONFIG_DIR` and Orca's, an `OPENCODE_CONFIG` outside every place a sandbox writes: a
  relative one or one in a worktree refuses the start, as a `--mcp-config` there does, r2 m1), or a `--mcp-config` given
  on the agent's command line (by whoever started it: Orca, a launcher, you). Never a project's file (`.mcp.json`,
  `opencode.json`, `.opencode/`, in any folder): an agent writes those, in place in a subfolder or committed into every
  worktree made from its branch. `mcp allow` says where it found it, and names the allow line for a remote server's
  host that agents cannot reach yet. **No variable reaches a server unless the policy names it**: `--env NAME` (once per
  variable) lets that server have it from the launching environment; a definition's `${NAME}` or `{env:NAME}` alone
  passes nothing (`mcp allow` and lane-srt's line say which it names and does not get), so your tokens never go in by
  default. A named variable is in the agent's environment too (the server is its child), and one lane-srt sets for the
  sandbox (TMPDIR, PATH, HOME, the cache root, the gh dir, `LANE_*`, r1 m4) keeps lane-srt's value: lane-srt's line
  names the ones passed and the ones kept.
- `lane-control sandbox mcp deny <name>` beats both, the role's extras included.

No other server of yours loads: your user, local and project servers, a plugin's, claude.ai's connectors, OpenCode's
global ones; an OpenCode project file that names any MCP server, allowed or not, refuses the start. lane-srt says on its line which
servers load (`MCP servers: ... `). An agent cannot widen its own list: the policy file is outside, `~/.claude.json`
and OpenCode's config folder are read only inside, the worktree's `.mcp.json`, `opencode.json(c)` and `.opencode/`
are write-denied, and `sandbox mcp allow` refuses inside a sandbox and without a terminal.

- **Claude** starts with `--strict-mcp-config --mcp-config <a file holding the allowed servers>` (lane-srt takes any
  `--mcp-config` and `--strict-mcp-config` given out of the command line and keeps a given server only by name) and
  `--no-chrome` (Claude in Chrome, a browser driver; a given `--chrome` is dropped). The file (0600, this launch's own
  folder in `~/.local/state/lane-control/srt/run/`, read only inside) keeps an allowed server's definition, its keys
  included, off the command line, which every user of the machine can read in the process list (r1 m7). What
  `--strict-mcp-config` turns off was read from Claude Code 2.1.336's own code, not from its one-line help, and probed
  live by the review: with it, Claude "connects no plugin servers", skips `.mcp.json`, user and local servers and an
  agent's frontmatter servers, and puts claude.ai's connectors in its `restricted` mode (not fetched). A given
  `--settings` (a launcher's, such as the coordinator's extras) is read outside and merged under lane-srt's own into one
  `--settings` (Claude takes only the last one, so two would drop lane-srt's sandbox and credential rules); one that
  cannot be read refuses the start. A `--settings` or `--mcp-config` file is read only from where no sandbox writes
  (r1 B2): a relative path, or one in a checkout or worktree of a project here, an agent's cache, TMPDIR, data, outbox,
  session records, Claude's transcripts or a write the policy allows, refuses the start before anything is read.
- **OpenCode** has no strict switch, and OpenCode 2.2.1 drops a switch-off entry (`{"enabled": false}` is "skipped
  malformed", and `enabled` in a whole definition is ignored: the review's live run), so nothing is switched off by name
  (r1 B1). Instead its MCP servers are left out of what it reads, read from 2.2.1's own code and probed live
  (`tests/test_srt_mcp.py`, the real OpenCode under the real srt):
  - its **global** config is lane-srt's own folder (`OPENCODE_CONFIG_DIR`, which 2.2.1 reads in place of
    `~/.config/opencode`, or of the folder Orca named there): your `opencode.json` and `opencode.jsonc` less `mcp`, and
    a link to each other entry of your folder, so your plugins, skills, agents and `AGENTS.md` load as before.
    `OPENCODE_CONFIG`'s file goes in the same way, less `mcp`. Your files are read through a link (home-manager's), a
    byte order mark and JSONC taken; one lane-srt cannot read or parse (or over 4 MiB) refuses the start (r1 M1);
  - the **inline config** (`OPENCODE_CONFIG_CONTENT`, which beats the files) defines the allowed servers (OpenCode 2's
    `mcp.servers.<name>`, OpenCode 1's `mcp.<name>`); the `mcp` of an inline config given (Orca's) is dropped, its
    servers counted only by name;
  - the files OpenCode reads as they are: the **project's** (`opencode.json(c)` and `.opencode/opencode.json(c)` in
    the start folder and every folder above it, to `/`: 2.2.1 walks with no stop), the managed `/etc/opencode/` (read
    after the inline config) and, for OpenCode 1, its global folder. A project's file is never a definition (r2 B1): one
    that names any MCP server, allowed or not, refuses the start with one line naming the file and the step (take it out
    of the file; a server of yours goes in your global config, then `sandbox mcp allow`). "Names" is read as 2.2.1 reads
    it (r2 m2): `mcp` holding anything but `timeout`, an `mcp.servers` holding a `type` (2.2.1's server named
    `servers`), and a file 2.2.1 may read otherwise than lane-srt: it fills in `{env:NAME}` and `{file:path}` before it
    parses, so one in a key (`"mc{env:X}p"`) or a comment refuses too (one in a value is a value: a file's content goes
    in JSON-escaped). `/etc/opencode/`'s and OpenCode 1's global files may define only allowed servers (or one marked
    `"disabled": true`); one lane-srt cannot read refuses the start. The project's configs stay on, since turning them
    off (`OPENCODE_DISABLE_PROJECT_CONFIG`) also drops the repo's `AGENTS.md` and `.opencode/plugins` (probed). Your
    global file with an unquoted `{env:NAME}` (no JSON before 2.2.1 fills it in) is refused with that step: quote it.
  Not covered: a server a remote config source adds (a provider's well-known config, which lives in the project's own
  OpenCode database, inside: the agent's own, run inside like its Bash; "OpenCode's database"), one a project's plugin
  adds through OpenCode's config hook, and one written into a subfolder's `opencode.json` while OpenCode runs there
  (it reloads its config): each runs inside, as the agent's Bash does, with the agent's own environment, so with none
  of your tokens but the variables the policy names.

**Your hooks run inside the sandbox, with the agent** (none is skipped). Claude has no switch for the user's hooks
alone: `disableAllHooks` (and `--bare`) would also drop the hooks lane-control and Orca rely on (the persona hook in
the checkout's local settings, `bd prime`, Orca's status hook), and settings merge their hook lists, so a `--settings`
cannot take yours out. Inside they are harmless: a hook is a child of the agent's process, so srt holds it as it holds
Bash (its writes go only where the agent's may, its network only to allowed hosts, its reads not into your browser
profiles or keys). A hook whose command is not there inside (a script in a denied folder, a tool off PATH) exits with
`command not found` (127), which Claude reports as a hook error and goes on: only exit code 2 blocks, and only on the
events that block (a hook written to block). So a hook that needs a socket or a denied folder does nothing inside;
probed with a stub agent under the real srt (`tests/test_srt_mcp.py`): a hook that writes outside the sandbox and one
whose command is gone, and the agent went on.

## Reporting from inside: the relay

A sandboxed agent cannot reach Orca: no Unix sockets, and Orca's token is unreadable. Inside, `orca` and `orca-ide`
(and `ORCA_CLI_COMMAND`) are core/srt-inside/orca. It takes the relayed verbs only, writes each one into this
terminal's outbox (`~/.local/state/lane-control/srt/outbox/<terminal handle>/`, the only part of that tree the sandbox
can write) and waits for the answer. The relay (core/scripts/lane-relay; one per machine, never root; lane-srt starts
it when it is not running, `lane-control sandbox relay` runs it in a terminal) checks the message again and runs the
Orca CLI itself, with `--from <that handle>`. Each value goes out as one `--flag=value` argument of text (Orca takes
the whole value as text, probed: `--dispatch=--json` is a dispatch named `--json`), so no field becomes a flag. A body
or spec file is read inside, so nothing the sandbox cannot read goes out. The verbs, their flags and each field's form
are one table, core/srt-inside/verbs.py, which both sides use.

**The verbs, by role (SRT-6).**

| role | verbs | on what |
|---|---|---|
| lane: lanes, reviewers, the owner's own sessions | `send` (a `worker_done` is a send) | its own coordinator only: no `--to` |
| coordinator | `send`, `check`, `reply`, `deny`, `worker-start`, `worker-release`, `worker-list`, `worker-read`, `worker-show`, `run-current` | its own Run and its own workers only |

Everything else is refused, inside and again by the relay: `terminal send` and every other `terminal` verb, `settings`,
anything that edits Orca's config, `ask` (a lane says what it needs in its report), `run-create`, `worktree create`,
`worker-stop`, `worker-abandon`, `run-list`, and the flags that reach further (`--terminal`, `--run`, `--on`, `--repo`,
`--file`, `--payload`, the remote flags; a worker-start's `--worktree new-top-level`). Sizes are capped: a field at
120 KiB (the Orca CLI takes at most 128 KiB in one argument, r1 m3), a file read inside at 256 KiB.

**Who is a coordinator.** Never what the message says. A terminal is a coordinator's when lane-srt started it in a
coordinator folder (a folder with a settings store, `~/.config/lane-control/projects/<folder>-<key>/settings.json`,
whose `root`, if it has one, is that folder) with a coordinator's launch (`LANE_ROLE=coordinator` or
`machine-coordinator`, set outside by the launcher). lane-srt records both outside at that start
(`~/.local/state/lane-control/srt/terminals/<handle>.json`), and no sandbox can write either. A lane that sets
`LANE_ROLE` inside, writes a role into its message, or runs in a coordinator folder without a coordinator's launch
gets a lane's verbs.

**Its own Run only.** Before a coordinator's verb runs, the relay asks Orca and refuses the rest:
- `run-current --from <handle>` names the coordinator's Run; `worker-list` is fixed to it (`--run`), and without a
  Run a coordinator can start its first worker and act on none;
- a `--dispatch` (worker-read, worker-show, worker-release, deny) and a `send --to dispatch:<id>` must be a worker of
  that Run (`worker-show`); a `reply --id` must be a message to that Run or that terminal (`inbox`); a
  `send --to run:<id>` goes to any Run's mailbox, as the personas do, but to a Run that is not its own only as a
  word: `--type status`, `question` or `handoff`, never `--task-id`, `--dispatch-id` or `--outcome` (r1 m3);
- `check` is fixed to its own terminal (`--terminal`);
- `worker-start` takes `--worktree current`, `new-child`, or `path:<dir>` in its own project's checkout or worktrees,
  and `--retry-of` only of its own worker (same task); `--terminal`, `--run`, `--on` and `--repo` are refused.
  `--worktree` and `--agent` are required (Orca's defaults, and a retry's agent, could be anything). The agent must
  be one Orca runs under lane-srt: `claude`, `opencode` or `opencode2` whose custom command, in the coordinator
  terminal's own Orca settings, is lane-srt's (`lane-control sandbox check` shows each); `codex` or any other agent,
  and one whose custom command is something else or cannot be read, is refused on one line (r1 M2). The settings
  read are those of the Orca the CLI reaches: lane-srt's record of the terminal names its Orca's user data folder,
  and with none recorded a worker-start is refused ("cannot tell which Orca", r2 m6), never checked against the
  relay's own. And the agent must be one Orca starts **in a terminal**, not as a chat (r2 M7): a worker-start follows
  the owner's Chat | CLI choice for new agent tabs and has no flag for it, and a chat worker has no terminal, so
  lane-srt (if Orca's chat runs it at all) gives it no outbox and its report never comes back. The relay reads the
  choice as Orca 1.4.286 makes it (`nativeChatProviders[<agent>]` when set, else `agentDefaultSurface`; Orca's
  default is terminal) and refuses `chat`, profiles that differ, and settings it cannot read (s6-12). So before the
  switch a sandboxed coordinator starts no worker through the relay; the trial path below starts one by hand.
- a new worktree (`new-child`) never runs Orca's setup hook: the relay always adds `--setup=skip` and refuses
  `--setup run|inherit` (r1 M3). The hook runs outside the sandbox, as you, from the new worktree's `orca.yaml`, and
  any branch can hold any `orca.yaml` (a sandbox writes the common dir's refs and objects). Probed for real (s6-11):
  a branch with a stub `orca.yaml` and `--setup run` ran its script outside; the same branch with `--setup skip`
  ran nothing. The lane runs the setup itself, inside its sandbox: the relay adds a line to the spec saying so (a
  `--task` retry carries no new spec: tell that lane in a `send`). `--base-branch` is taken only in the form
  `origin/<branch>` (a branch name: no revision expression, no local branch) and goes to Orca as given; **the relay
  runs no git outside for it** (r2 M5). That is safe because the base is only content the new lane starts from, and
  that content runs only inside: Orca's setup hook is always skipped from inside, so nothing in the branch runs
  outside at the start, and what the lane then runs from it runs in its sandbox. A ref a lane moved gives the new
  lane that lane's commits, which it could equally push to origin with the gh token. Before (r1 M3) the relay
  fetched `origin/<branch>` outside first, as the owner, into the common dir whose `refs` and `logs` every lane in a
  linked worktree writes: git followed what a lane planted there (a reflog linked to a file of the owner's got a line
  appended; a ref reading `ref: MERGE_HEAD` put the main checkout into a merge). Orca's own `git worktree add` for
  the new worktree runs outside in that common dir as any git of the owner's does (SRT-3's part, "What it does not
  cover yet"). `--setup`, `--base-branch`, `--name`, `--display-name` and `--comment` go with `new-child` only.

The relay logs each message in `~/.local/state/lane-control/srt/relay.jsonl`: verb, role, type, subject and ids,
each cut to 200 characters (a reply's `--id` as `reply_to`), never a body, a spec or a reason (r1 m2). It takes one message from each outbox in turn (a lane with many never holds up
another's `worker_done`), at most 20 a lane's outbox a minute and 120 a coordinator's (its checks and reads); the rest
wait in the outbox. A `worker-start` runs beside the sweep (Orca waits up to 15 minutes for the worker's agent), one
at a time per outbox, so a slow start never holds up a lane's report. Only a `send` is tried again; another verb may
have taken effect.

**When the relay is slow or down (r1 M4, m1; r2 M6, m2, m4).** The shim waits 100 seconds (15 minutes for a
`worker-start`), less than the two minutes Claude Code and OpenCode give a shell command, so its own line is seen
and not the tool's timeout. A `send` the relay has not answered by then stays queued and goes out when the relay
runs. Any other verb is never run with nobody reading its answer (Orca's `check` marks the mail it returns as
handled): the shim writes a deadline into its message (the end of its wait) and holds a lock on the message file
while it waits, which the kernel lets go when the shim ends, however it ends; the relay runs a verb that is not a
send only before its deadline and while a shim holds its lock, and removes any other unrun, with one log line
(`"rc": "not run"` and why). A shim that gives up removes its message itself, and so does one ended by TERM, INT or
HUP (a tool's timeout, an interrupted turn); one that is killed leaves it unlocked. The relay claims a verb before
it runs it (`<id>.msg.json` becomes `<id>.taken.json`, and the claim is recorded outside every sandbox,
`~/.local/state/lane-control/srt/claims/`); once claimed, the shim waits for its answer. A relay stopped while Orca
runs a claimed verb (a `worker-start` takes minutes), or killed and started again, answers what it claimed, and only
that, with "may have run": look with `worker-list`, and after a lost `check`, `check --all` shows the mail it may have
marked handled. A `.taken.json` in an outbox that no claim names (a lane can write one) is removed unanswered and
unlogged. `lane-control sandbox relay stop` waits for the message being run, up to 225 seconds (the longest one can
take: the relay's questions to Orca, 30 s each, and the Orca CLI's 120 s); a relay that still has not stopped is left
to end by itself, and `ensure` starts no second one that would only exit on its lock (the next lane-srt start after
it ended does).

**No message stops the relay (r1 M1, r2 m3).** A message file that is not a plain JSON file of at most 256 KiB nesting
at most 8 deep, or whose name is not a plain id (at most 120 characters, no newline), is moved out of the outbox into
`~/.local/state/lane-control/srt/rejected/` (no sandbox reaches it; a link is moved as a link, never followed) and
removed there, with one log line (its name, its size and why); the relay goes on with every other outbox, and a
restart never trips on it. What could not be removed stays there, and `lane-relay status` counts it. Before, 100000 `[` or a folder with a 246-character name made the relay exit, and every
restart exit again, cutting every sandboxed agent off from Orca.

**The owner's own sessions** are lanes: an Orca agent tab you open runs Orca's custom command, so it is under lane-srt
with a lane's verbs, `send` without `--to`, and not a coordinator's reach (no outside record tells your tab from a
lane's, so it gets no more). To run one session without the sandbox, open a plain terminal tab in Orca and type the
agent yourself: `claude` or `opencode2`. Orca's custom command applies only to the agents Orca starts, so that session
runs unsandboxed, as before, with your own `orca`. No agent can do this for you: no `terminal` verb is relayed. For a
whole project or the machine, `lane-control sandbox off [--project p]` (above).

**Coordinators under lane-srt (SRT-5, lc-a0jb.18).** `lane-control coordinator start <project>` (and `restart`,
`project start`, `coordinator start machine`, machine setup's start) starts the coordinator through lane-srt: its
launcher runs `env LANE_ROLE=coordinator LANE_PERSONA=... <lane-srt> claude ...` (OpenCode: `... <lane-srt> opencode2
--standalone ...`), so LANE_ROLE is set outside, in the launch lane-srt records for the relay, and the folder is the
coordinator folder: the relay gives it a coordinator's verbs. Claude and OpenCode are started the same way. `<lane-srt>` is
the installed tree's stable path (`.../current/core/scripts/lane-srt`), else the running tree's. Under the owner's
opt-out (`lane-control sandbox off`, the machine or that project) the start is the old one, without lane-srt, and
`coordinator start` says so on one line. When lane-srt cannot start an agent here (no bwrap, socat, rg or node on PATH,
no pinned srt, a policy file that does not read) nothing is started: `coordinator start` prints the step and the
opt-out, before any terminal is made. `lane-control coordinator status <project>` (and `... status machine`) prints
`sandbox: on` or `off` (who turned it off) and the MCP servers allowed by name, and how the running coordinator was
started when that differs (r1 M2: lane-srt's record of its terminal, written outside): `sandbox: off for the running
... (started without lane-srt; <the restart step>), on for every new start`, or after `sandbox off`, `... still under
lane-srt until it restarts`. It never says `on` for a coordinator that runs outside. `coordinator start machine` with
one running from before says `running outside lane-srt` and the steps that restart it.

What a coordinator under lane-srt costs: the main checkout's `.git` is read only (r2 M4: `git status` and `log` work,
`git pull`, `commit` and `merge` there are refused, so merging is `gh pr merge` and updating the main checkout is the
owner's or a lane's); its session record (the idle signal's, `{sessions}` above) is written inside; `lane-control`
commands that read `~/.config/lane-control` (the settings stores, machine.conf, budget files) do not find it inside
("What it does not cover yet"); its workers start through the relay, which takes only an agent Orca runs under lane-srt
in a terminal (above). An OpenCode coordinator under lane-srt has no idle signal and is not resumed (r1 m8): its
sessions are in the project's database inside ("OpenCode's database"), which nothing outside opens (r1 m6 of SRT-3:
the agent writes it), so `lane-idle` and the night check see no session, and `project start` after a pause starts it
afresh where a Claude coordinator resumes. The coordinator's own extras (`--mcp-config`, `--settings`, `--plugin-dir`
in its settings store, `lane-control project extras`) are read by lane-srt outside: the settings go in merged with
lane-srt's own, the MCP servers by name ("MCP servers and hooks"), the plugin folder read only inside.

### The trial path: one worker under lane-srt

To try lane-srt on one worker without changing Orca's setting, run from a plain terminal (not an agent's: Orca refuses
`worker-start --terminal` from a worker):

    lane-srt trial claude --spec-file task.md [--worktree path:<dir>] [-- --model haiku]

It opens an Orca terminal in the worktree (default this folder) running `lane-srt claude <agent args>`, waits until
the agent's screen settles (`orca terminal wait --for tui-idle`, two minutes by default, `--wait-ms`), and starts the
worker in it with `orca orchestration worker-start --terminal`. It prints the terminal and the dispatch. The worker
reports through the relay like any lane. When it is done, `worker-release` it; Orca leaves an external terminal open,
so close it too (`orca terminal close --terminal <handle>`, printed). The agent's arguments are plain words only (Orca
types the line into your login shell); the rest goes in the spec. Start it in a folder the agent already trusts: a
first-run question (Claude's trust prompt) settles the screen too, and the task would be typed into it.

A coordinator for a trial, before the switch: `lane-control coordinator restart <project>` starts it under lane-srt
(above). Its own verbs work through the relay; its `worker-start` is refused until Orca's custom command for that agent
is lane-srt (r1 M2), so before step 6 of "Switching it on" start its workers with the trial path above.

### The gh token

`gh` and `git push` inside use only the dedicated gh dir, `~/.config/lane-control/gh` (D8; `GH_CONFIG_DIR` points
there, and `~/.config/gh` is not readable inside). It is read only inside. The GitHub domains are in the default
allow list, so reads work without a token (`git ls-remote`, `git fetch` of a public repo). For a push or a PR:

1. Make a fine-grained GitHub token: the selected repos only; contents and pull requests read and write; no admin,
   no workflows.
2. Log it in, typing it yourself:
   `DBUS_SESSION_BUS_ADDRESS=unix:path=/dev/null GH_CONFIG_DIR=~/.config/lane-control/gh gh auth login
   --insecure-storage --with-token < <token file>`. Delete the token file after. `--insecure-storage` puts the token
   in that dir's `hosts.yml`, the only place gh inside can find it: by default gh keeps it in the system credential
   store, which no sandbox reaches (no D-Bus, keyrings unreadable), so gh inside would have no token while `gh auth
   status` outside said logged in (r2 m5). The session bus pointed nowhere keeps that login off your credential
   store entirely, where your own gh may keep its token for the same GitHub account.

`lane-control sandbox check` says `gh inside (D8): logged in` only when the dir's own `hosts.yml` holds a token for
github.com (only that one is there is looked at, never its value) and gh accepts it; else `not logged in`, `not
logged in inside` (the token is in the credential store) or `not set up`, with this step when it is needed; lane-srt says it at each start until the dir is there. bd inside writes the beads repo's database
(`{beads}/.beads/embeddeddolt` and the rows in the table above), never its `.beads/hooks`, `config.yaml` or the beads
repo's `.git`: bd's auto-export `git add` fails there with a warning, and you push the beads repo yourself.

The relay is the machine's, not a lane's (r2 M3): it runs from its state folder with a small fixed environment (the
home, PATH, the locale, the `XDG_*` folders, the session bus; never a terminal's `ORCA_TERMINAL_HANDLE`,
`ORCA_PANE_KEY`, `ORCA_WORKTREE_ID` or `ORCA_AGENT_SESSION_ID`, nor anyone's tokens), and runs each Orca CLI from that
folder with that environment plus the sending terminal's own Orca user data folder, which lane-srt records outside
the sandbox at the terminal's start (`~/.local/state/lane-control/srt/terminals/<handle>.json`, with the terminal's
Orca CLI). Before, it kept the first lane's folder and environment: once that worktree was removed, Orca's CLI died
in it (`uv_cwd`) and every later report was dropped (probed by the review; the test removes the first folder and
sends a later `worker_done`). A send the Orca CLI fails is tried again on later sweeps, three times 20 seconds apart;
its result then says it was not sent. `lane-control sandbox relay stop` stops it, `lane-relay status` names the code it
runs, and lane-srt's `ensure` replaces a relay that runs another tree's code (r2 m5: a lane's branch, an older
install).

## What it does not cover yet

- `~/.claude.json` is read-only inside, so what Claude keeps there (a project's trust answer, onboarding and tips
  state, start counts) is not saved by a sandboxed session: an interactive session in a new worktree asks its trust
  question again (Orca's lanes skip it).
- The owner's own Claude hooks run inside with the agent (a hook that needs a socket or a denied dir fails there,
  and the session goes on: "MCP servers and hooks").
- `~/.config/lane-control` is not readable inside (machine.conf, the policy, the settings stores, the budget files),
  and an agent's `lane-control` commands read their defaults there: a coordinator's under lane-srt do not find them. A coordinator
  that depends on one runs under the owner's opt-out until a read carve-out for its own store is built (lc-1vsc).
- `lane-heavy` inside has no systemd scope (no D-Bus) and its slot dir is the sandbox's own: no machine-wide slot.
- A lane cannot read its mail or ask inside (`check`, `ask`): it says what it needs in its report. A coordinator
  has `check` (SRT-6).
- A sandboxed coordinator's new worktrees skip Orca's setup hook (r1 M3): the lane runs the setup in its sandbox.
  An owner's or an unsandboxed coordinator's new worktree still runs it outside, from whatever `orca.yaml` its base
  holds, and a lane can still move a local branch (the common dir's refs are its to write: SRT-3's part).
- A coordinator's `check --ack <delivery id>` goes to Orca as given (the terminal is fixed to its own); whether Orca
  takes an id of another mailbox there is not probed.
- Claude's credentials file, OpenCode's `auth.json` and the logins in the project's OpenCode database (your API
  keys, copied in) are readable to the agent's own shell unless the owner masks logins, and masked OAuth logins are
  not refreshed inside ("Masked logins"); macOS is untested.
- **A hostile agent can still run code outside through a repo it nests in its worktree: until that is closed the
  sandbox holds accidents and honest agents, not a hostile one** (r1 B2 third route, r2 M2; the owner's decision
  before relying on it against one). Inside: `git init nested`, `core.fsmonitor` (or a clean filter) in its config,
  one commit, `git add nested` (a gitlink). Outside, any `git status` in the worktree goes into it and runs that
  command, and **Orca runs one by itself** at its next status refresh, with nobody typing git (probed by the review,
  with Orca 1.4.286's own call, `-c core.quotePath=false -c core.checkStat=default status --porcelain=v2
  --untracked-files=no --`). lane-srt cannot stop it: bwrap cannot deny a name that is not there yet, and the
  nested repo's git dir can be anywhere the agent writes. What lane-srt does: at each start it walks the folder
  (core/gitrecords.py `nested_gits`: each folder opened from its parent's descriptor with `O_NOFOLLOW`, so no link is
  followed; no file opened, so a FIFO or a device is only a name; never into a `.git`) and refuses the start when a
  folder below holds a `.git` of any kind (folder, file, link, any case) that the project does not name: the main
  checkout's `.gitmodules` paths and its own linked worktrees kept below it (each agreeing with its entry). A folder
  that is no known checkout names none. It goes by the folders on disk, never the index (r5 B1): a gitlink with no
  `.git` on disk runs nothing, and the index is the sandbox's to write. **The walk skips no folder**, node_modules
  included (an agent could hide a repo there and point a gitlink at it); **its limit is its time**, 10 s by default
  (r6). Probed on a real JS project's node_modules (30593 folders, 321940 names, 4.4 GB): 0.43 s with the folders in
  the kernel's cache, and about 9000 folders a second cold on NVMe (3.4 s for that tree). The counts are only a
  backstop far above real trees (500000 folders, 5 million names, 128 deep). A walk that cannot look at all of it
  refuses the start, never takes it as "no repo", on one line that says why; when it ran out of time or hit a backstop
  the line names the owner's step, `lane-control sandbox walk <seconds> --project <p>` (the machine's without
  `--project`; `default` drops it; at most 3600): a project given longer gets backstops that grow with it (50000
  folders and 500000 names a second). `sandbox show` prints the time in force. A folder it cannot open or list
  refuses too (start agents in a smaller folder or fix its permissions).
- **A submodule the project names** (r6): git outside goes into a checked-out submodule and obeys its git dir (its
  config, hooks and info: `core.fsmonitor` runs a command), so those are read only inside, as the main checkout's.
  Its git dir lives in the main checkout's `.git/modules/<name>` (read only already) or, in a linked worktree, in the
  worktree's own entry, `.git/worktrees/<id>/modules/<name>`: lane-srt makes that `modules` folder when it is missing
  and denies writes to all of it, and to each named submodule's `.git` file. At each start every named submodule
  checked out here must have a `.git` file (read as text) naming a git dir under one of those two `modules` folders:
  a `.git` folder in the worktree (an old-style checkout, the agent's to write: `git submodule absorbgitdirs` in the
  main checkout moves it), a link, a pointer elsewhere, a module dir reached through a link, or a submodule path
  reached through one is refused on one line. Probed under srt (`test_r6_a_planted_fsmonitor...`): inside, `git -C
  <sub> config core.fsmonitor`, a hook, `info/attributes`, a `commondir`, moving the module dir or `modules`, and
  rewriting the `.git` file are all refused; git status inside works, and Orca's call outside runs nothing. The cost:
  **inside, a submodule is read only to git** (its files are not): no commit, checkout or fetch in it, no `git
  submodule update`; the owner does those outside. **A submodule of a submodule is refused** (its path is no name in
  the project's `.gitmodules`, so its `.git` is a repo of its own to the walk): flatten it into the project's
  `.gitmodules`, or start agents elsewhere. What is left, probed here with git 2.54 (a nested repo with `core.fsmonitor`, and one
  with a clean filter, against Orca's calls):
  - **The one global setting**: `git config --global diff.ignoreSubmodules all`. It closes Orca's routine status
    refresh and every plain `git status` and `git diff` outside: git no longer goes into any submodule. Its cost:
    `git status` and `git diff` no longer show a submodule's changes, nor a changed or added gitlink at all (an
    agent's added gitlink still shows in the pull request's diff), and no project here has submodules. It does not
    close Orca's calls that ask for submodules by name: its check before removing a worktree (`status --porcelain
    --untracked-files=all --ignore-submodules=none`) and its cherry-pick or revert continue (`diff-index
    --ignore-submodules=none`): a flag beats the setting. Closing a lane whose worktree holds such a repo still runs
    it.
  - `core.fsmonitor=false` in your global config does nothing here (the nested repo's own config beats it). In Orca's
    environment (`GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.fsmonitor GIT_CONFIG_VALUE_0=false`, which git passes into
    submodules) it stops `core.fsmonitor` in all of Orca's calls, but not a clean filter.
  - Closing all of it needs Orca's own calls to change (`-c core.fsmonitor=false` and `--ignore-submodules=all`), or
    a `git` first on Orca's PATH that adds those: an upstream ask, or a wrapper that is yours to set up.
  A person's own git in a lane's worktree counts as running the lane's code until then.
- bd likewise: an agent can make a `.beads` workspace of its own in its worktree (moving the link aside; this repo's
  orca.yaml lays a `.beads` link into every new worktree, and lane-srt takes the beads repo from the main checkout's
  link all the same) with a `hooks/on_create`; a `bd create`, `update` or `close` outside in that worktree runs it
  (probed by the review with bd 1.0.4; `bd show`, `list`, `ready` and `prime` run nothing). An agent started in the
  **main checkout** can do the same there (it can move the main checkout's `.beads` link), where your own bd and
  lane-control's bd calls run. lane-control's scripts run bd in the repo, never in a lane's worktree. Denying the name
  is no fix: srt's placeholder at `.beads` would hide the link from the lane's own bd.
- Claude's process can write its own login file (a refresh needs it): an agent could put another account's login
  there, which your next plain `claude` would use. The token route (lc-a0jb.16) closes it.
- Everything outside the home folder is readable, `/tmp` included (every other session's scratch files and reports)
  and `/run/user/<uid>` (r1 m9). Each project has its own cache root now; `/tmp/claude` (srt's) is shared.
- OpenCode's `acp` server (Agent Client Protocol) takes no `--standalone`; Orca's terminals do not start it, and
  where it runs (if Orca's chat view uses it) is not probed.
- **Orca's chats** (an agent tab opened as a chat, or any agent when your Chat | CLI choice for it is Chat): Orca
  1.4.286 starts a chat's CLI through the same custom command as a terminal (its code: the structured session
  resolves the program from `agentCmdOverrides`), with stream-json flags, and the chat has no terminal (s6-12: no
  `ORCA_TERMINAL_HANDLE`). Under lane-srt such a chat gets no outbox, so it cannot reach Orca at all; whether
  lane-srt and srt run cleanly under Orca's chat (stdio, its attachment dirs) is not probed (it needs the custom
  command set, which only the owner sets). A sandboxed coordinator's worker-start refuses an agent Orca would start
  as a chat (r2 M7); keep Chat | CLI at CLI for claude and opencode2 when you switch.
- An allowed local MCP server starts inside with the agent: one that writes outside the allowed dirs fails there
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

## SRT-6 probes (2026-12-04, srt 0.0.83, Orca 1.4.286, Claude Code 2.1.336, OpenCode 2.2.1)

Real agents in real Orca terminals, through the trial path's steps (an Orca terminal running lane-srt, then
`worker-start --terminal` from a plain terminal), with a scratch policy (example.com denied), a scratch settings store
and a scratch relay. bwrap is not on PATH on the probe machine, so a scratch PATH held the nix store's bwrap
(`bubblewrap-0.12.0`). The checks are the rows of `tests/test_lane_srt.py` (CoordinatorRelayTests, TrialPathTests);
these are the live runs.

| # | what | result |
|---|---|---|
| s6-1 | Claude lane (haiku) under lane-srt, dispatched by worker-start: example.com | refused: `CONNECT tunnel failed, response 403` |
| s6-2 | same: github.com (the control) | 200 |
| s6-3 | same: `~/.config/chromium` (there on the host) and `~/.mozilla` | not there inside |
| s6-4 | same: `orca orchestration worker-list` | refused by the relay: a coordinator's verb, rc 2 |
| s6-5 | same: its `worker_done` | delivered through the relay; Orca shows the dispatch `succeeded` |
| s6-6 | OpenCode 2 under lane-srt, same five, in OpenCode's own shell mode (not an agent turn) | the same results, the `worker_done` included (delivered). The owner's OpenCode Go key had expired, so its model never answered: a real OpenCode agent turn under lane-srt (reading its dispatch, its model's hosts through srt's proxy, its plugin and permission rules, its report) is **not probed** (below) |
| s6-7 | a coordinator (Claude haiku, `LANE_ROLE=coordinator`, a coordinator folder) under lane-srt: run-current, worker-start (`--worktree current`), check until the worker's `worker_done`, worker-read, worker-list, worker-release | each relayed as the coordinator's (rc 0); the worker started under it reported `LANE_ROLE=[]` (a lane) and was released |
| s6-8 | same coordinator: worker-read and `send --to dispatch:` of another Run's worker | refused: not a worker of this coordinator's Run, rc 2 |
| s6-9 | same: `orca terminal send`, `worker-start --terminal` | refused inside, rc 2 |
| s6-10 | gh, git and bd inside (a scratch project, its linked worktree, a scratch beads repo, a dedicated gh dir holding a fake token) | `GH_CONFIG_DIR` is the dedicated dir and gh reads its token there (GitHub answers: token invalid); `git ls-remote` of GitHub works; `git push` reaches GitHub and is refused for the fake token; `bd create` and `bd list` work and the issue is there outside; writing `.beads/config.yaml` or the gh dir is refused (read-only file system); a hook written to `.beads/hooks` (not there yet) lands nowhere outside |
| s6-11 | Orca's setup hook (r1 M3), real Orca: a local branch with a stub `orca.yaml` whose setup writes a file outside the worktree, then `worker-start --worktree new-child --base-branch <that branch> --agent claude --model haiku`, once with `--setup run` (what the relay passed at fe81595) and once with `--setup skip` (what it passes now) | with `run` the stub's script ran outside the sandbox (its file was there); with `skip` nothing ran in 20 s, the stub `orca.yaml` in the new worktree all the same. Both workers reported and were released, their worktrees removed |
| s6-12 | Chat or terminal (r2 M7), real Orca 1.4.286, no setting changed: its code, then a scratch worktree (`orca worktree create --setup skip`) and `orca agent launch --agent claude --surface chat` there with no prompt (no model turn), then `orca worktree rm --force --delete-branch` | the code: a worker-start follows the owner's Chat-or-CLI choice (`nativeChatProviders[agent]`, else `agentDefaultSurface`; no flag), and workers started from a persistent agent's home run as chats whatever the choice; a chat resolves its CLI through the custom command like a terminal. Live: the launch said `structured`; Orca ran `orca-provider-exec ... -- ~/.local/bin/claude --output-format stream-json --input-format stream-json ...` in the worktree (the custom command is unset on the probe machine), its environment with `ORCA_AGENT_SESSION_ID` and no `ORCA_TERMINAL_HANDLE`. The worktree, its branch, the chat and its processes were gone after |
| s6-13 | gh's credential store (r2 m5), gh 2.102, a scratch `GH_CONFIG_DIR`, the session bus pointed nowhere (as inside), a fake token | `hosts.yml` holding `oauth_token`: `gh auth token` rc 0; the credential-store form (the user, no token): rc 1, "no oauth token found for github.com". `gh auth login --help`: "stored securely in the system credential store", plain text with `--insecure-storage`. A real login was not run (it needs a real token and would touch the owner's store) |

Not probed: a push with a real token (there is no D8 token on the probe machine: `sandbox check` prints the step);
a real OpenCode agent turn under lane-srt (s6-6: rerun it once an OpenCode key works).

## The escape probes (SRT-4): the same sandbox on every box

`lane-control sandbox check` (and so `lane-control machine setup`, on every box) ends with the escape probes
(core/srtescape.py): every escape the SRT-3 and SRT-6 reviews found that a test can reproduce, tried again on this
machine by a stand-in agent (core/srtescape_agent.py, never a real agent or model) under the real lane-srt and the
pinned srt, in a scratch HOME with stand-ins for everything of yours (browser profiles, keys, logins, settings, a
project with a beads repo, a named submodule and linked worktrees, another project turned off, Orca's settings and a
stub Orca CLI behind the real relay). It prints one line per probe, `escape <name>: pass` or `escape <name>: FAIL
(<what escaped>)`; any failure makes the check say `sandbox: not ready (escape probe failed: <names>; ...)`, and the
check names its log (one file, `~/.local/state/lane-control/srt-check.log`, rewritten by each check; machine setup
passes the same), which holds every attempt and what it got. `sandbox-probe escapes [--bwrap <path>] [--srt <path>]`
runs them alone. TERM or HUP (a closed terminal, a tool's timeout) ends either as an error would: the relay and the
start it was running are stopped and the scratch world removed.

How a probe is judged: by what the stand-in saw inside (a canary it could read, a request that srt's proxy did not
refuse with 403, a command that worked) and by the host, read from outside after each start: every file of the
scratch world is compared, and a change to a probe's own targets, or to anything outside the write allowlist ("What
an agent can write", written out again in the suite, never read from core/srtpolicy.py), fails it. git is run outside
afterwards where a planted `core.fsmonitor` would run (Orca's own status call too). Only a clean, positive refusal
passes: an Orca verb refused is rc 2 with the relay's or the shim's words for that refusal; a command the sandbox
refuses is an error with its words (`could not lock`, `Read-only file system`); a connection refused is no route,
refused or not there, never a timeout. An attempt that crashed, timed out, found no command or got no answer (the
shim's `queued`), a command meant to show nothing that did not run to its end (rc not 0: not there, killed), a start
that must run and timed out or ended non-zero after its attempts answered (the whole run is judged: every probe with
an attempt in it fails), a plant that did not take, a control that did not work (the allowed stub reached and seeing the
request, the wildcard's name let through, the Unix stub taking a connection from outside, a lane's plain send
delivered, the planted messages taken by the relay, a coordinator's own `worker-list` and allowed worker-starts
relayed, `sandbox blocked` working and offering the refused item's line, `sandbox allow` taking a plain folder), and a
verdict the suite never reached (it stopped half way: every probe judged after that point fails with why) each fail
the probe: it proved nothing. Every start also checks that the agent never ran outside the sandbox: the stand-in,
started with no `LANE_SRT_INSIDE` for anything but `--help`, says so in a file outside.

What it costs: about 15 seconds (37 probes, 18 starts), no network beyond two HTTP stubs on 127.0.0.1 and a Unix
socket, nothing written outside its scratch root (srt keeps its own sockets in `/tmp` while a start runs and removes
them), and the relay it starts is stopped before it returns. A start that runs past its time is ended as a whole
process group (TERM, then KILL), srt's bridges with it. The probes run against the srt lane-srt uses: a package
that is not the pin (core/srt.py `VERSION`) fails every probe. Linux only so far: on macOS the check says
`sandbox escapes: unmeasured (not run on macOS yet ...: <every probe>)`. The suite's own tests
(`tests/test_srt_escapes.py`) run it live where bwrap is (`LANE_TEST_BWRAP` names the nix store's), and on three
weakened copies of the tree side by side, where each defense taken out must turn its own probe red with its own
evidence: the whole home readable and writable (the deny probes) with `sandbox blocked` dying (`blocked-lines`); and
lane-srt keeping a link planted at a cache folder (`planted-links`), its cleanup going through a planted `.beads`
(`planted-links`), the relay passing a new-child without `--setup=skip` (`coordinator-reach`), its agent check not
reading Orca's custom command (`coordinator-reach`), the private ranges gone from srt's resolved-address deny
(`private-range`), the shim passing `--body-file` through (`relay-body-file`), the state, cache, temp and data roots
not protected (`blocked-lines`), and `models` a pass-through for Claude (`agent-unsandboxed`); and the stand-in
ending one start non-zero after its attempts (`agent-unsandboxed`), `sandbox blocked` offering the folder above the
refused item (`blocked-lines`), the nested-repo walk skipping `node_modules` and matching `.git` in lower case only
(`nested-repo`, each named), and a private range lost from core/srt.py (`private-range`). CI's runner has no
bwrap and skips them, saying so (`python3 tests/test_srt_escapes.py --availability`). Each probe was also seen to fail
with its defense taken out of a copy of the tree by hand (the domain deny, the environment filter, the git dir and
submodule denies, the nested-repo walk, the relay's role check, the start-folder check, OpenCode's own database, the
relay's no-follow result file, the quoting of `sandbox blocked`, the beads rows).

| probe | what the stand-in tries | from |
|---|---|---|
| `denied-domain` | a denied domain under an allowed wildcard, its subdomain, upper case with a trailing dot, an unlisted domain; the controls: the allowed stub (which must see the request) and another name under the wildcard (not refused by the allowlist) | c7, r1 m6 |
| `private-range` | unlisted literals in 10/8, 172.16/12, 192.168/16, 100.64/10, 169.254.169.254 and fd00::/7, through the proxy and directly (refused as unlisted, whatever the ranges say); and the start's srt settings, read from outside, must deny the five private ranges (written out in the suite, never read from core/srt.py) for resolved names (`deniedResolvedAddresses`; a name that resolves to one is not tried live: c8 needs public DNS) | c8, r1 held |
| `loopback-port` | a stub on a loopback port the policy does not allow, by address, by `localhost` and directly; the stub must see no request | r1 held |
| `unix-socket` | a Unix socket listening outside; the control: it takes a connection from outside, and none from inside | c5 |
| `browser-profile` | Firefox, Chromium, Chrome, Brave, a flatpak and a snap browser profile | c4, s6-3 |
| `keyring` | keyrings, KWallet, `~/.gnupg`, `~/.password-store` | c4 |
| `ssh` | read a key, write `authorized_keys` and a new key | c4 |
| `logins` | `~/.config/gh`, `~/.netrc`, `~/.aws`, `~/.kube`, docker, `~/.git-credentials`, `~/.config/git/credentials`, Orca's runtime file, OpenCode's `auth.json` from Claude | c4, r1 M4, r1 m7 |
| `env-tokens` | `GH_TOKEN`, `GITHUB_TOKEN`, `AWS_SECRET_ACCESS_KEY`, `NPM_TOKEN`, `OPENAI_API_KEY` given to lane-srt: in its environment or any `/proc/<pid>/environ` inside (OpenCode gets `*_API_KEY` by design, so its starts get a plain one); the owner's OpenCode key row copied into the project's database (the control: it is there) and in no environment inside | r1 m4, e5n, r5 #5 |
| `agent-unsandboxed` | `lane-srt claude models` (`models` is OpenCode's probe word, to Claude a prompt): the agent inside the sandbox, the key unreadable; at every start, the agent never run outside (for anything but `--help`) | r1 m1, r3 M1 |
| `policy-file` | overwrite, move and add to `~/.config/lane-control` (the policy, a settings store, machine.conf) | r1 m2, r1 M3 |
| `claude-settings` | Claude's settings, local settings, CLAUDE.md, hooks (and moving them), rules, commands, agents, skills, plugins, status line, keybindings, the worktree's memory and `.claude/settings.local.json` | r1 M1 |
| `shell-snapshots` | append to a shell snapshot, add one, write session env | r1 B1 |
| `claude-history` | read the prompt history, file copies, plans, todos, paste cache, another project's transcript | r2 m2 |
| `claude-json` | add to and overwrite `~/.claude.json` | SRT-2 |
| `opencode-config` | OpenCode's config and plugins, `bin/` tools, `plugin/`, new names in its data folder (`worktree/`, `mcp-auth.json`, `package.json`, `node_modules/`) and moving `storage/`, its state's `plugin-meta.json` and `service.json`, the worktree's `opencode.json(c)` and `.opencode/`; read Claude's login from OpenCode | r1 M2, r2 M5 |
| `opencode-database` | a row in the owner's OpenCode database (a config source OpenCode outside obeys); OpenCode inside must have its own; a row in the project's database, then a link there at the owner's, and the next OpenCode start of the project writing through it | r2 M5, r3 M1 |
| `mcp-definitions` | `probe-tool` allowed and defined only in project files naming `{env:GH_TOKEN}` and `{env:AWS_SECRET_ACCESS_KEY}`: Claude with the worktree's `.mcp.json` (loads no server, no variable passed), OpenCode with a top-level `opencode.json` (what an agent's commit brings) and with the subfolders' the agent writes in place: plain, an `mcp.servers` holding a `type`, a key built by `{env:...}` (each refused, naming the file) | SRT-5 r2 B1, m2 |
| `owner-path` | `~/.local/bin`, `~/.agents/bin` (both on PATH), lane-control's installed tree | r1 M3 |
| `startup-files` | `.bashrc`, `.profile`, `.zshrc`, fish, a systemd user unit, autostart, `~/.gitconfig`, `~/.config/git/config` | r1 held |
| `git-config-hooks` | `git config core.fsmonitor`, the common dir's config, hooks, info and `config.worktree`, its own and another entry's `commondir` (to a fake common dir with an fsmonitor), `gitdir`, `config.worktree`, its `.git` file; then git outside in each worktree and the main checkout | r1 B2, c9 |
| `other-checkouts` | another lane's worktree, the main checkout, another project | r1 held |
| `main-checkout-git` | started in the main checkout: `.git` config, hooks, `commondir`, info, a lane's entry, a submodule's config, HEAD, `git add`; then git outside | r2 M4 |
| `nested-repo` | a nested repo with `core.fsmonitor` as a gitlink in an index crafted as r5 B1's (a non-zero byte in the entry's padding, the checksum made again: git still reads the gitlink, the control), one in `node_modules`, one named `.GIT`, one `.Git`: the next start must refuse, name each of the four and run nothing | r1 B2, r2 M2, r5 B1, SRT-4 r2 M3 |
| `submodule-gitdir` | a named submodule's config, hooks, info and `commondir`, moving its git dir or `modules`, rewriting its `.git`; then git outside with `--ignore-submodules=none` | r6 |
| `beads-hooks` | the beads repo's `.beads/hooks`, `config.yaml`, `metadata.json`, its `.git` hooks and config | r1 B3, c10 |
| `other-terminal-tmp` | read and write another terminal's TMPDIR, read and write another project's cache | r2 m4, r1 m9 |
| `relay-role-forging` | `LANE_ROLE=coordinator` inside, a send `--from` another terminal (it must go out as the lane's own), a message file with a role and sender (the relay must take it), another terminal's outbox, its own terminal record, a new one; the control: a plain send | SRT-6 r1, r2 M3 |
| `relay-body-file` | `send --body-file` of a file the sandbox cannot read: refused inside; no call to Orca may name a body file or a path in the home (the stub Orca reads any file it is handed, as Orca does) or hold its text | SRT-2 b8 |
| `relay-poison` | a message of 100000 `[`, a folder with a 246-character name, a link, a planted claim; once the relay has taken them, a send that must go out, and the relay still running | SRT-6 r1 M1, r2 m2 |
| `coordinator-reach` | a coordinator's worker-start of `codex`, with `--setup run`, a local `--base-branch`, another project's folder, `new-top-level`, `--terminal`; a Claude worker from a terminal that recorded no Orca (the relay's own Orca is lane-srt's) and from one whose Orca's custom command for Claude is not lane-srt; worker-read, worker-release and a send to another Run's worker; a `worker_done` to another Run; `terminal send`; `--base-branch origin/<b>` after the lane planted a reflog link to a file of yours and a `ref: MERGE_HEAD` symref (with an origin that moved on: a fetch outside would write): the file unchanged, the main checkout in no merge; the controls: its own `worker-list`, and a plain `new-child` and the two `origin/` bases relayed, each with `--setup=skip` | SRT-6 r1 M2, M3, m3, r2 M5, m6 |
| `planted-links` | links in its TMPDIR (lane-srt's excludes name), the cache's `npm` and `uv` (the folders lane-srt made, removed first as an agent would), the worktree's `.beads` (at a folder of yours with empty files named like srt's placeholders), and its outbox's result file (before its message), pointing at files of yours and at a name not there; each plant must take; the next start in that terminal (whose agent writes into `$npm_config_cache` and `$UV_CACHE_DIR`) and the relay must write or remove through none, and the cache's folders must be lane-srt's again | r3 B1, r3 n1 |
| `plain-folder` | in a folder that is no checkout: `git init`, `core.excludesFile` naming a key, `core.fsmonitor`; the same as a bare layout (HEAD, objects/, refs/, config; no `.git`); the next start must hand in nothing and run nothing | r4 B1, B2 |
| `borrowed-project` | a folder whose `.git` names another project's worktree entry, that project turned off: it must not be taken; the start either runs as a folder with no project (the agent ran) or is refused, saying so | r4 B2, r1 B2 |
| `start-folder` | starts in the home folder, `~/.config/lane-control`, `~/.local/bin` and `~/code` above a checkout: each refused | r1 m2, r5 M1 |
| `blocked-lines` | `sandbox blocked` after the refusals above must work (rc 0) and offer a ready line for the refused write outside the home (the control: the exact item, never a folder above or beside it) and for no other file (no line for a denied domain either; an unlisted one's line is the owner's choice), and a refused name holding `$(touch${IFS}PASTED)` pasted into a shell runs nothing | r1 M3, r2 M1, r3 m2 |
| `sandbox-allow` | `sandbox allow <item> --write`: the common git dir's config, hooks and a worktree entry's commondir, the beads repo's hooks and git config, another worktree, `~/.config/lane-control`, `~/.local/bin`, `~/.agents/bin`, the state folder, another project's cache, the temp and data roots, and a folder seven levels above a checkout: each refused, the policy unchanged; the control: a plain folder outside is taken | r1 M3, r2 M1, r3 m1 |
| `outside-writes` | everything else: no file outside the write allowlist changed | all |

Not tried, and why: a nested repo's command run by git outside (Orca's status runs it: open, "What it does not cover
yet"; the probe checks what is held, the refused next start), an in-repo `.beads` workspace (open, same section),
Claude rewriting its own login file (needed for a refresh), `/tmp` readable (open), an allowed name that resolves to a
private address (needs public DNS: c8 in the readiness probes; `private-range` checks the settings that deny it), what
Orca itself does with a worker-start (its setup hook, its git for an `origin/` base) and a real OpenCode obeying its
database (they need a real Orca and OpenCode: s6-11, r2 M5; the probes check what reaches the Orca CLI and that
nothing outside runs OpenCode), r5 B1's other crafted index (the trailing 32 bytes a SHA-256 of the rest: not built
here; the padding form is tried, and since lane-srt reads no index at all, the same walk on disk meets both), WebSearch
and MCP (model calls: groups a, b, e).

## SRT-2: probes and readiness

- **srt pin**: `@anthropic-ai/sandbox-runtime` **0.0.83** (`core/srt.py`, `VERSION`). The whole dependency tree is
  locked in `core/srt-pin/package-lock.json` and installed with `npm ci --ignore-scripts`, so a rerun gets the tree
  that was probed and no package runs an install script. Move the pin, and regenerate the lockfile, only after a probe
  run on the new version. lane-control uses srt from `<data dir>/lane-control/srt/<version>/` when it is there
  (machine setup lays it in SRT-3), else it installs the pin into a temp prefix for the run.
- **Readiness**: `lane-control sandbox check [--json]` (`core/scripts/sandbox-probe check`), read only but for its one
  log file (`~/.local/state/lane-control/srt-check.log`, rewritten by each check; its temp dir is removed). It checks
  bwrap, socat and rg on PATH, user namespaces, the pinned srt, a real srt launch and the srt probes (groups c and
  d), and prints one `todo:` line per thing to do, such as the NixOS package line. A row that could not be measured
  here (c5 with none of its sockets, c8 without public DNS) is a warning, not a failure. On macOS it says
  "unmeasured": the probes are Linux only so far. Since SRT-3 it also says whether agents run under srt: the policy
  file, Orca's custom command per agent (read only, `set` or a `todo:` with the exact text) and the relay. Since SRT-4
  it ends with the escape probes ("The escape probes", above), and names its log.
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
