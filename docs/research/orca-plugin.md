# lane-control as an Orca plugin (PLUG-1)

Date: 2026-12-09. Beads: lc-3hs7. Research only: no plugin was loaded, approved, enabled or installed, and nothing
in lane-control changed. Orca 1.4.300 (host API 1.10), Claude Code 2.1.340. This updates the first look,
[RES-2](2026-11-19-orca-plugin.md) (Orca 1.4.250), and builds on the plugin that already exists in this repo:
[OB-2](../../orchestrators/native-orca/plugin/README.md), which has a palette command and a panel that start a
project's coordinator. Its tests pass, but nobody has loaded it into a running Orca yet.

## Answer

**Do it, but keep it small.** The plugin is the person's view and the person's buttons. Every button runs a
`lane-control` command, so lane-control stays the only engine. The bigger ideas (start and resume coordinators
through Orca's agent API, inject personas through launch and prompt hooks, keep the ceiling in plugin settings) would
build a second engine inside Orca. Each one has a hole where lane-control needs it most: after a reboot (restores are
not hooked), on a box (plugins live per host, and the box's server may not run them), for OpenCode (tool hooks only
report), and with a sandbox (Orca's launch API takes no wrapper). Guards belong in the agents' own hooks and in the
sandbox, which already run everywhere lane-control runs. One Orca-only guard is worth a trial: an `agent.prompt.before`
guard that refuses `driving` prompts, the ones `orca terminal send` submits into an agent's terminal.

## How claims are marked

- **[doc]**: Orca's version-matched plugin guide (`orca-ide skills get orca-plugin-authoring --full`, host API 1.10)
  or a `--help`, on 1.4.300. The section is named.
- **[ran]**: run here, offline, on a throwaway plugin in a scratch folder outside the repo (`plugin create`,
  `validate`, `inspect`), or `plugin list` (read only).
- **[source]**: read in the 1.4.300 app bundle's minified code (`app.asar`). The function or constant is named.
- **[upstream]**: github.com/stablyai/orca, read 2026-12-09 (main at 2d7395b7; newest release 1.4.301).
- **[repo]**: lane-control's own code or docs.
- **unverified**: inferred, not read or run.

## What changed since RES-2 (1.4.250 to 1.4.300)

| Then | Now | Mark |
|---|---|---|
| Host API 1.3; automations, `workspace.create`, `agent.resume`, `terminal.close` upstream only | Host API 1.10, all of them in 1.4.300 | [doc] host-api |
| `plugin types` failed on this machine | works (`plugin create` writes `.orca/types`) | [ran] |
| MCP servers reserved | `contributes.mcpServers` is live since 1.4.276 (at most 16). Orca passes them to Claude as `--mcp-config`, and to OpenCode through `OPENCODE_CONFIG_CONTENT` | [ran] validate; [source] |
| skills, sidebar cards, task sources, harnesses reserved | still reserved: `validate` says "contributes.skills: is reserved for agent skills and must be empty for now" (the same for `sidebarCards`) | [ran] |
| no install/update CLI | `plugin install` and `plugin update` (catalog, Git, folder); `--environment` targets a paired server | [doc] `--help` |

Note: Orca's own authoring guide still says "MCP servers and skills are reserved and not buildable yet", while its
manifest reference and `validate` accept `mcpServers`. Trust the manifest reference: `validate` passed a manifest
with one MCP server and `engines.orca >=1.4.276`, and refused it with `>=1.4.248`.

## (a) What a plugin can do today, idea by idea

### Coordinator lifecycle

| Idea | What Orca gives | Verdict |
|---|---|---|
| `agent.launch` starts the coordinator | `{ workspaceId, agent, prompt? }` only: no model, no `--name`, no flags, no wrapper [doc] host-api `agent.launch`; [source] | **No.** A coordinator needs `--model`, `--name`, the coordinator's extras (`--mcp-config`, `--settings`, `--plugin-dir`), the sandbox wrapper and the `LANE_ROLE`/`LANE_PERSONA` markers [repo] `project-setup` `launcher`. Adding them means an `agent.launch.before` rewrite that has to recognise our launch among all launches, and the hook event carries no prompt or title to recognise it by [doc] Hooks |
| `agent.launch.before` rewrites the command | the whole command line and `env` (at most 64 vars, `ORCA_*` refused) [source] | Possible, but brittle. The hook is skipped for restores, for Orca's own Resume and for resumes by session [source] `J_o` skips `user-resume`, `automatic-restore`, `resumeOrigin`, `resumeProviderSession`; [doc] "Restores of saved sessions are not hooked"; open upstream issue [#43379](https://github.com/stablyai/orca/issues/43379). So after a reboot, Orca's restore brings the coordinator back without the sandbox, persona or markers the hook would add |
| `agent.resume` for restart and after a reboot | resumes by `sessionId` "as Orca's own Resume does" [doc] `agent.resume` | **No.** It runs Orca's resume command, not our launcher, and the launch hook is skipped for it (above). Today `project-pause start` resumes through the launcher (`claude --resume`, `opencode --session`) [repo] |
| The coordinator's Run | Orca binds a Run to the terminal that makes it. The host API has no orchestration methods [doc] method list | The Run has to be made inside the coordinator's terminal, before the agent starts, as the launcher does today (`orchestration run-create`, then `exec` the agent) [repo] `launcher`. With `agent.launch` that step needs a command rewrite back to our launcher, which is today's design rebuilt through a hook |
| `terminal.close` of its own terminals | only terminals the plugin opened, or ones in the focused workspace [doc] `terminal.close` | Too narrow. `project-pause stop` closes the recorded terminal after the handover. It stays in the CLI [repo] |
| `agent:read` / `terminal:read` for status | `agents.list` (state, session id, task), `agent.status.changed`, `terminal.read` (2000 lines) [doc] | Good for the panel. The authority stays `lane-control coordinator status` (processes, not titles) [repo] `session_state`, which OB-2 already calls |
| A palette command or panel button as the person's own click | a palette command runs only from Orca's palette or a key. No `orca` CLI command runs it [doc] `orca --help` | **Not proof.** `orca plugin shot <key> --act '[{"press":…}]'` presses a panel's buttons from the CLI [doc] workflow "Seeing and showing the panel", and `orca computer` can drive Orca's window. A plugin's worker also has no terminal on stdin, so lane-spawn's person check refuses `restart` and `--force` from it [repo] lane-spawn "A person only" (read from its help, not run) |

What this means for the scripts:
- `core/scripts/lane-spawn`, `project-setup`'s launcher and `project-pause` stay as they are: they are the engine.
- A button starts `lane-control coordinator start <project>` as OB-2 does.
- For a person-only form (restart, `--force`, a merge yes), the button opens and focuses an Orca terminal that runs
  the command (`terminal.create` with `command`, then `terminal.focus`). The person reads the command and answers it
  there. lane-spawn's person check passes, because it is a person's terminal, and still catches an agent. This needs
  `terminal:send`, which also grants typing into any terminal [doc] Capabilities, so it is a separate approval
  step (Phase 2).

### Persona injection

| Idea | Finding | Verdict |
|---|---|---|
| `agent.launch.before` adds `--append-system-prompt-file <persona>` for Claude | The file flags work in interactive mode ("All five work in both interactive and non-interactive modes", code.claude.com/docs/en/cli-reference, System prompt flags). The system prompt survives compaction ("System prompt and output style: Both still apply", docs/en/context-window). But Claude records the system prompt on a conversation's first request and reuses it on `--resume` "until the conversation is compacted" (`claude --help`, `--system-prompt-snapshot`), so a persona edit reaches a resumed coordinator only after its next compaction | **No.** It adds nothing the SessionStart hook lacks. The hook runs on `startup\|resume\|clear\|compact` and prints the persona fresh each time [repo] `core/harnesses/claude/adapter.py`. It also breaks lane-control's liveness check: a prompt file outside the checkout marks a session as "surely not ours" [repo] `project-setup` `PROMPT_FILES`, `elsewhere`. And restores are not hooked (above) |
| `agent.prompt.before` swaps a role marker in a brief (`[persona: debugger]`) for the persona and its additions | It covers orchestration dispatches and `orca terminal send` prompts, never what a person types. The event carries `agent`, `terminalId`, `prompt` and `inputKind`, but no workspace yet ([#59504](https://github.com/stablyai/orca/issues/59504) and PR [#59640](https://github.com/stablyai/orca/pull/59640) are open) [doc] Hooks | **Not now.** It works only where the plugin is installed and on. A lane started on a box's server, or with the plugin off, would get a bare marker. The coordinator already pastes the persona in [repo] native-orca-lanes skill, section 2, and OpenCode lanes read `/run/lane/persona.md` in the sandbox |
| Compaction | Orca has no compaction or session-start event, and nobody upstream has asked for one [upstream] | What survives today: Claude's system prompt, the SessionStart hook's output on `compact`, and OpenCode's `lane-persona.js` [repo]. A persona that came in a prompt is just a user message, and compaction summarises it |

### Guards with `agent.tool.before`

What the hook is [source]: Orca's managed Claude Code `PreToolUse` script POSTs each call to a loopback port. Orca
races the plugin chain against 6 s (each plugin 2 s), and on a timeout the call passes. Only Claude Code blocks.
Other agents report only, so their results are ignored [doc] Hooks. Agents on SSH or WSL are not hooked yet [doc].
For Claude, blocking works on macOS and Linux and not on Windows ([PR #37303](https://github.com/stablyai/orca/pull/37303)).
`onError: "deny"` fails closed, but not while the plugin is disabled, changed or unapproved [source] `R5c`, `z5c`.

| Rule (prompt-only today) | Could a plugin guard it? | Better as |
|---|---|---|
| `gh pr merge` only with `--match-head-commit <sha>` (coordinator persona, merge rule) | Claude only; it means parsing shell text in `input.command` | a Claude Code `PreToolUse` hook in the checkout's `.claude/settings.local.json`, next to the persona hook lane-control already installs. It runs on a box too, without Orca, and has Claude's own hook timeout instead of 2 s. Merges also go through `queued-merge` and `away-merge` [repo] |
| no force-push, no `git pull --rebase` | Claude only | already refused in the lane sandbox for OpenCode lanes [repo] native-orca-lanes skill; for Claude, the same `PreToolUse` hook |
| no `git stash` | Claude only | the same `PreToolUse` hook |
| never type into agent terminals (`orca terminal send` into an agent's tab) | **yes, and only Orca can, but through `agent.prompt.before`, not `terminal.send`.** `orca terminal send --text … --enter` without `--interrupt` asks for a prompt delivery [source] `out/cli/terminals/terminal-send.js` (`agentPrompt`). When the terminal's foreground process is a recognised agent, Orca submits it with `sendTerminalAgentPrompt`, which runs only `agent.prompt.before` with `inputKind: "driving"` and never `terminal.send`; otherwise it falls back to `sendTerminal` [source] `isTerminalRunningSettledPromptAgent`, `I6e`; [doc] Hooks ("prompts Orca submits to an agent take `agent.prompt.before` instead"). So `terminal.send` sees only text sent without Enter, with `--interrupt`, or into a terminal with no recognised agent, and everything a plugin types with `terminal.sendText`, even with Enter into an idle agent [upstream] v1.4.300 `plugin-host-service-bindings.ts` `sendTerminalText` (`sendTerminal`, `inputKind: "driving"`), read 2026-12-10. A person typing is never hooked by either [doc] Hooks | an `agent.prompt.before` guard that refuses `inputKind: "driving"`. The event carries `agent`, so it needs no `agents.list` lookup and no capability [doc] Hooks; [ran] `inspect` shows only "adds hooks: agent.prompt.before". It must use `onError: "pass"`: orchestration mail goes through the same hook (`inputKind: "orchestration"`), so with `deny` a crashed worker would block it. A `terminal.send` guard for raw text (no Enter) is optional: that event has only `terminalId`, and `agents.list` answers per workspace [doc] `agents.list`, so it would need `workspace.list` plus `agents.list` inside the 2 s budget. Unverified: whether an agent under the sandbox wrapper still counts as a recognised foreground agent. If not, its prompts fall back to `terminal.send`, so the trial tests both |
| `budget ceiling` only on the owner's word; person-only forms | a guard on shell text is easy to get round | stays in lane-spawn's person check and the personas |

None of these hooks replaces a rule outright. An agent can get round each one (a script, another agent, a box).
They catch accidents, as lane-spawn's person check does, and the personas keep the rules.

### Status bar, lanes panel, settings

- **Budget step in the status bar: yes.** `statusBarItems` needs only `declarative`. A plugin with `main` and status
  bar items keeps its worker running while it is enabled, so the worker can poll `lane-control budget state` and call
  `statusBar.update` [doc] host-api `statusBar.update`. It is desktop only and resets when Orca restarts. Left or
  right placement is merged on main and not yet released: PR [#61193](https://github.com/stablyai/orca/pull/61193)
  was merged after 1.4.301 and is not in it, and 1.4.300's `StatusBarItemContribution` has no `alignment` field
  [upstream] merge time vs release times, compare; [doc] manifest. 1.4.302 does not have it either. If used, set
  `engines.orca` to the first released Orca that ships the field, not to its 1.4.300 since-label
  (`PLUGIN_STATUS_BAR_ALIGNMENT_SINCE` on main), and leave the field out until such a release exists: Orca refuses
  a manifest with an unknown key [upstream] the field's source file on main and at v1.4.300 to v1.4.302, read
  2026-12-10; [doc] manifest.
- **Lanes panel: yes, extend OB-2.** It already shows the coordinator, the lanes (from `worker-list`) and the budget
  line. Add a list of reviews and PRs waiting for the owner's yes, from `lane-control lane list` (PR, CI, idle).
- **A Merge button: only as the owner's yes to the coordinator.** Merging is the coordinator's job, with its gate,
  issue close, ledger row and beads sync [repo] coordinator persona. A button that runs `gh pr merge` would skip all
  of that. The button should open a focused terminal with a person-only `lane-control` form that sends the
  coordinator the owner's yes pinned to the head sha. That form does not exist yet (see Issues).
- **Plugin settings for the ceiling and tier table: no.** Plugin settings live in one Orca host's own store [doc]
  Storage, settings and secrets. The ceiling is set only by `lane-control budget ceiling` on the owner's word, and
  the budget and tiers are shared core that must survive an orchestrator switch [repo] RES-2, Risks. Two stores
  would drift. The panel shows them read-only; settings hold display choices only (how often to poll, what the
  panel shows).

## Open questions, answered

| Question | Answer | Mark |
|---|---|---|
| Do plugins run on a headless `orca serve`? | The Electron `orca serve` (packaged Linux) starts the plugin service like the desktop. The only gate is the per-host plugin switch, off by default (`orca plugin system on --environment …`). The Node server `orcad` (`ORCA_SERVE_RUNTIME=orcad`; macOS over SSH, boxes that run `orcad.service`) does not run plugins: PR [#54680](https://github.com/stablyai/orca/pull/54680) "host plugins on headless orca serve" is open, as is issue [#35104](https://github.com/stablyai/orca/issues/35104) | [source] startup, no serve branch; [upstream] |
| On a paired box, whose plugins decide? | "A paired client reaching a remote Orca server is decided by that server's plugins" [doc]. Hooks run in the Orca that spawns or sends, so the box's server runs them for its own terminals | [doc]; the end-to-end path is unverified |
| So for a coordinator on a box (direction 2, [remote.md](../../orchestrators/native-orca/remote.md)) | the desktop's plugin never sees its launch, prompts or tool calls. The box would need its own install and approval, and a box on `orcad` cannot run one at all yet. The panel's lanes and status reads also cover this computer's Orca only (OB-2 README, Limits) | inferred from the two rows above |
| Are Orca's restores of saved sessions hooked? | No, and neither is Orca's own Resume or a resume by session | [doc]; [source] `J_o` |
| How does a coordinator's Run get made? | inside its terminal, by the launcher, before the agent starts. A plugin cannot make one: the host API has no orchestration methods | [repo]; [doc] |
| Approval and fingerprints | `--approve` takes an `ap1-…` fingerprint bound to plugin, version, files and access. A catalog or Git update from the same repository that asks for nothing new keeps its approval. More access (a capability, a higher profile, a command, shortcut, panel or event) asks again. A folder install's update re-copies the folder. A dev folder runs later code edits without asking | [doc] `install`/`update`/`enable --help`; [source] `plugin-cli-approval.js` |
| The 2 s limit | per plugin, per hook (`TH=2e3`). Plugins run in turn: installed by key, then dev folders. A timeout passes unless `onError: "deny"`. The tool hook has a 6 s overall cap | [source]; [doc] |
| 8 hooks max | yes: `validate` refuses a ninth ("must be at most 8 items"). Also at most 5 events, 8 status bar items, 16 MCP servers | [ran]; [doc] manifest |
| Linux, macOS, Fedora | no OS check on the plugin host or hooks. Claude tool blocking works on macOS and Linux, not on Windows. Fedora is not named anywhere: nothing in the plugin code depends on the distro, but no one has tried it | [source]; [upstream] PR #37303; Fedora unverified |
| How it ships | from a catalog (`orca-catalog.json`, `release-entry` prints the entry for HEAD, with `source.path` for a plugin in a subfolder), from a Git URL or tag, or from a folder. Catalog and Git installs auto-update every 6 h. Only non-official catalogs hold a release back for 12 h first. Orca's kill list (orca.dev) can disable a plugin | [doc] `release-entry --help`; [source] `Vn`, `Hn`, kill list |
| How lane-control's install and update would carry it | today the README says to install from the folder `~/.local/share/lane-control/current/orchestrators/native-orca/plugin`. Orca copies it, so `lane-control update` leaves the copy behind. A folder install's `orca-ide plugin update local.lane-control` re-copies it, and asks for approval again only when access grew. `update` and `doctor` should say when the copy is older than `current`. Approving stays the owner's job, never an agent's. Keep folder installs: a catalog or Git install would auto-update new code under the old approval | [doc] `update --help`; [repo] |
| Relation to lc-ituz (slim persona, one Claude Code plugin) | separate and complementary. The agents' know-how (skills) goes in the Claude Code plugin, because Orca's `skills` point is reserved [ran]. Orca's `mcpServers` is buildable now, but the owner chose no MCP server (lc-ituz). The Orca plugin is the person's view and buttons | [ran]; [repo] |

## Upstream plans

- **Nothing is published:** no ROADMAP file, no milestones, no roadmap or blog page on orca.dev. Release notes carry a
  generic "Coming soon" list with nothing about plugins [upstream].
- The docs name planned contribution points without dates: `taskSources`, `connections`, `agentHarnesses`,
  `sidebarCards`, `skills`, and agent lifecycle `hooks` ("The intended shapes… may still change";
  `docs/reference/plugin-manifest.md` and `plugin-authoring.md`, "Planned contribution points").
- A team member said of task sources on 2026-08-09: "Coming this week!" ([#8980](https://github.com/stablyai/orca/issues/8980),
  closed as a duplicate of the open [#8376](https://github.com/stablyai/orca/issues/8376)).
  They have still not shipped four months later, so take any timing as soft.
- Open work that would change this plan:

| Upstream item | If it lands |
|---|---|
| [#54680](https://github.com/stablyai/orca/pull/54680) plugins on `orcad` | a box could run a plugin of its own. Recheck direction 2 |
| [#43379](https://github.com/stablyai/orca/issues/43379) launch hook for resumes and restores, [#40889](https://github.com/stablyai/orca/issues/40889) and [#59547](https://github.com/stablyai/orca/issues/59547) agent harnesses | the lifecycle rows above could be reconsidered: a harness contribution is the clean way to own a launch |
| [#57764](https://github.com/stablyai/orca/issues/57764) / [#57882](https://github.com/stablyai/orca/pull/57882) tool events from SSH and WSL | observe only: still no blocking there |
| [#59640](https://github.com/stablyai/orca/pull/59640) workspace in `agent.prompt.before` | the role-marker idea gets easier, but the box and plugin-off holes stay |
| [#42749](https://github.com/stablyai/orca/issues/42749) `sidebarCards` | a lane card per workspace in the left sidebar instead of a right-hand panel |
| [#59897](https://github.com/stablyai/orca/pull/59897) CLI calls plugin handlers | one more way to press a plugin's buttons without a person: a click stays no proof |

## (b) Should we build one?

Yes, as the person's front panel. That is what Orca's plugin system does well: a panel, a status bar item, palette
commands, all on the owner's desktop. The engine stays out of it. Each lifecycle, persona and settings idea above
fails on one of four facts: restores and resumes are not hooked; plugins are per host and absent on `orcad`; tool
hooks block Claude only; the launch API takes no flags or wrapper. Doing those jobs anyway would make a second engine
inside Orca, which the AGENTS.md rule ("a layer on top, never a parallel system") rules out.

## (c) The plan

| Phase | What | Size | Access asked | Undo |
|---|---|---|---|---|
| 1 | The owner tries OB-2 in a real Orca (installed from the folder by the owner, never by an agent). Then: a status bar item with the budget step (worker polls `lane-control budget state`); the panel lists reviews and PRs waiting for the owner's yes (`lane-control lane list`); `lane-control update` and `doctor` say when the Orca copy is older than `current` and print the `plugin update` line for the owner | S (a day) | as now: `trusted-worker`, `workspace:read`, `agent:launch`; the status bar needs none | `orca-ide plugin uninstall local.lane-control` |
| 2 | Person-only buttons through a focused terminal: restart, force start, "yes, merge #n at <sha>". Each opens an Orca terminal that runs the `lane-control` form, and the person answers there. Needs a new person-only form for the owner's merge yes | M | adds `terminal:send` and `workspace:write` (a new approval) | drop the commands; Phase 1 keeps working |
| 3 | Trial, off by default (a plugin setting): an `agent.prompt.before` guard refusing `inputKind: "driving"`, `onError: "pass"`; it notes each refusal. The trial also sends to a sandboxed agent, in case its prompts fall back to `terminal.send` | S | no capability: the hook entry only (a new approval) | turn the setting off |
| — | Not built: lifecycle through `agent.launch`/`agent.resume`, persona hooks, ceiling and tiers in plugin settings, `mcpServers`, plugin skills | | | |

Apart from the plugin, the merge-pin, stash and force-push guards go into a Claude Code `PreToolUse` hook installed
with the persona hook (or into lc-ituz's Claude Code plugin). That is harness work, not Orca work.

**What stays in `lane-control` commands:** starting, restarting, pausing and resuming coordinators (`lane-spawn`,
`project-setup`'s launcher, `project-pause`); the liveness check; Run creation; personas and their SessionStart
re-injection; the sandbox; the budget, its ceiling and steps; lane briefs and the person check; merging. The plugin
only calls them.

## Risks

- **Trust:** a `trusted-worker` runs as the owner, with the owner's SSH agent [doc]. Phase 2's `terminal:send` can
  type into any terminal. Keep folder installs so new code never runs under an old approval via auto-update.
- **Not tried in Orca:** OB-2 has passed its tests, `check` and `validate`, and has never run in a real Orca
  (`plugin list` here shows it is not installed [ran]). Phase 1 starts with that.
- **Alpha API:** the docs call plugins Alpha, and the worker process model is experimental ("workers may be stopped
  at any time") [RES-2]. Orca ships a release most days. Use `orca.host.has` for anything newer than `engines.orca`.
- **A view that lies:** a panel or status item that reads stale data (a stopped worker, a failed `gh`) must say so,
  never show an old step as current.
- **Box coordinators:** the panel covers this computer's Orca. A coordinator on a box shows only as "on another host"
  until a box can run plugins (#54680).
- **Fail-closed hooks:** a `deny`-on-error guard on `agent.prompt.before` would stop Orca's own mail when the worker
  crashes. Phase 3 uses `pass` for that reason.

## Issues I would file (not filed)

1. PLUG-2: try the OB-2 plugin in the owner's Orca (owner installs and approves). Record what worked in its README
   and replace the "untried" lines.
2. PLUG-3: a budget-step status bar item, and the owner's waiting list (reviews, PRs for a yes) in the panel.
3. PLUG-4: `lane-control update` and `doctor` name a stale Orca plugin copy and print the owner's
   `orca-ide plugin update local.lane-control` line.
4. A person-only `lane-control` form that sends the coordinator the owner's merge yes, pinned to the head sha
   (needed before a Merge button).
5. PLUG-5: person-only buttons that open a focused terminal running restart, force start and the merge yes.
6. A Claude Code `PreToolUse` guard (merge without the head pin, force-push, `git stash`) installed with the persona
   hook, or as part of lc-ituz.
7. PLUG-6: a trial `agent.prompt.before` guard that refuses `driving` prompts into agent terminals (off by default,
   `onError: "pass"`), tried on a plain and a sandboxed agent.
8. A recheck of this page when #54680 (plugins on `orcad`) or #43379 (resume and restore hooks) lands, or a
   `skills` or `sidebarCards` point ships.

## Sources

- `orca-ide skills get orca-plugin-authoring --full`: references host-api, manifest, events, recipes, workflow,
  testing and cli, version-matched to 1.4.300. Also `orca-ide plugin --help` and the `--help` of `install`, `update`,
  `release-entry`, `enable`, `list`; `orca-ide serve --help`; `orca-ide --help`; `orca-ide skills get orchestration`.
- Offline checks on a throwaway plugin made with `orca-ide plugin create --template hook`: `validate` on manifests
  with five hooks, one MCP server, a status bar item and settings (valid), with a non-empty `skills` or
  `sidebarCards` (refused), with nine hooks (refused), and with `mcpServers` under `engines.orca >=1.4.248`
  (refused); `inspect` on the valid one (the access list it would show). `orca-ide plugin list` read once.
- The 1.4.300 app bundle's main-process code (`app.asar`, read only): plugin startup in serve mode, the launch-hook
  skip (`J_o`), the prompt path of `orca terminal send` (`isTerminalRunningSettledPromptAgent`,
  `sendTerminalAgentPrompt`, `I6e`), the hook runner's limits and error handling (`TH`, `z5c`, `R5c`), the Claude tool-hook receiver,
  approval fingerprints (`plugin-cli-approval.js`), update timing and the kill list.
- Claude Code: `claude --help` (2.1.340) and code.claude.com/docs/en/cli-reference (System prompt flags),
  docs/en/context-window (What survives compaction), docs/en/hooks (SessionStart matchers).
- github.com/stablyai/orca: `docs/reference/plugin-*.md` on main, releases 1.4.264 to 1.4.301, `examples/plugins`
  (none uses hooks, MCP servers or status bar items), and the issues and PRs linked above.
- This repo: `orchestrators/native-orca/plugin/` (OB-2), `core/scripts/lane-spawn`, `project-setup`
  (`launcher`, `start_session`, `elsewhere`), `project-pause`, `core/harnesses/claude/adapter.py`, the
  coordinator persona and the native-orca-lanes skill, `orchestrators/native-orca/remote.md`, RES-2.
