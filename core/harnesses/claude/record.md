# Claude Code

Status: in use

Adapter: `adapter.py`. Orca agent id `claude`; Orca passes `--model` and `--effort`.
- Start: `env LANE_ROLE=<role> LANE_PERSONA=<persona> claude --model <model> [--permission-mode <mode>]` in an Orca
  terminal. Orca recognises a Claude started this way (SPIKE-2, 2026-11-19).
- Persona after compaction: a `SessionStart` hook (matchers `startup|resume|clear|compact`) in the checkout's
  uncommitted `.claude/settings.local.json` runs `../persona-hook.sh`, which prints `$LANE_PERSONA`. Workers
  started in the same checkout do not have the markers, so they get nothing (core/reliability.md 11). The hook is its
  own entry; other entries and hooks, under the same matcher too, are left as they are.
- Beads session hook: `install_beads_hook` adds `bd prime` as its own `SessionStart` entry (same matchers) to the same
  uncommitted file, once; `bd prime --hook-json` does not exist in bd 1.0.4, and `--memories-only` is for hooks that
  fire at compaction only, so the plain command is used. Not added when bd is missing or `bd prime` fails, nor when
  a settings layer already runs `bd prime` as a `SessionStart` hook whose matcher covers `startup` (`core/beads.py`
  `prime_hooks`: the user's `settings.json`, where `bd setup claude --global` puts it, the committed
  `.claude/settings.json` and the uncommitted `settings.local.json`; a plain command or a shell line such as
  `bd prime 2>/dev/null || true`; `bd prime` quoted inside other text, such as `echo "tip: bd prime"`, does not
  count): two would run it twice. A `bd prime` on another event (`Stop`) or for other matchers only (`compact`,
  `resume`) is noted and does not stop ours, since a new session would start with no beads context; bd's own
  `PreCompact` one is not noted. Overlapping entries on one event are reported as a duplicate, naming each. The advice
  points at ours (by its matcher) only while another entry still covers the start; an overlap with one that does not
  is not a duplicate.
  A `bd prime` hook that fails is named with the fix; no settings file but the uncommitted one is ever written.
  What is not scanned, and said in the setup output: managed settings, plugin hooks and hook scripts (one of those
  running `bd prime` too runs it twice), and the user's file is the one under project-setup's `CLAUDE_CONFIG_DIR`
  (else `~/.claude`), so a session started with another folder, such as an Orca profile, reads that folder instead.
  A settings file that is not valid JSON is named and not checked. Note that `bd init` itself writes a `bd prime`
  hook into the `.claude/settings.json` of the folder it runs in.
- Size: Claude keeps at most 10,000 characters of a hook's output (over that it shows a 2,000-character preview and
  does not ask the session to read the rest). A persona over about 9,800 bytes is printed as a first line telling
  the session to read the whole file now, by path, then as much of it as fits, cut at a line end.
- Idle signal: the coordinator's own session only. The hook, in a marked session, records the session id from its
  JSON input in `${XDG_STATE_HOME:-~/.local/state}/lane-control/sessions/<checkout>/<role>.claude`; idle is the age
  of the newest turn (a top-level `user` or `assistant` record's `timestamp`) in that transcript
  (`~/.claude/projects/<checkout path, every non-alphanumeric as ->/<id>.jsonl`) and in its sub-agents' transcripts
  (`<id>/subagents/`). Not the mtime: Claude Code appends records without a `timestamp` (`last-prompt`, `mode`,
  `permission-mode`, `ai-title` and others) to a session that takes no turn, and some timestamped ones that are no
  turn (`system`, `attachment`, `pr-link`, `queue-operation`). Only the end of each file is read: 64 KiB, grown while
  it holds no turn, at most 16 MiB (one line can be megabytes). With no turn found in any of them, the newest mtime
  stands in. A tool call or a request that is still running adds no turn, so it counts as idle until its record is
  written. Other sessions in the checkout do not count; no record means
  no marked session (`None`). The folder is under `$CLAUDE_CONFIG_DIR` when the caller has it set; a coordinator
  started with a config folder the caller does not know (an Orca-managed profile) reads as `None`. Anything the
  coordinator starts from its own shell inherits the markers (a `claude -p` one-shot, for example) and records
  itself instead, until the coordinator's next start, resume, clear or compaction.
- If lane-control is moved or removed, every Claude session in a set-up checkout shows a (non-blocking) hook error
  at start until `install_persona_hook` runs again and moves the entry to the new path.
- Not verified: how Claude names the transcript folder of a very long path (it may shorten it); the adapter does
  not shorten.
- Wake: Orca types worker reports into a Claude coordinator (native-orca record, ORCH-1).

## History
- 2026-11-19 adapter (NO-1): start command, persona hook, idle signal.
- 2026-11-19 review 1: the 10,000-character cap, other hooks kept, idle from the recorded session only.
- 2026-11-29 idle from the last turn, not the transcript's mtime (lc-pol): on one machine, 164 of 1,245 transcripts
  had an mtime over an hour past their last turn (the worst 173 hours). The session record is unchanged.

- 2026-11-23 away-improve (lc-yzb): while the mode is on, `permissions.deny` in the checkout's
  `.claude/settings.local.json` gets `Bash(gh pr merge:*)` and the push rules for the integration branch
  (`install_away_denies`), taken out again on `lane-improve drained` (`remove_away_denies`, only what was added, noted
  in the state folder). **They are a backstop, not a wall.** A rule matches the command text, not the repository or
  what the command does, so these get past it: `git -C <checkout> push origin main`, `git push origin feature:main`,
  `git push -f origin main`, a bare `git push` whose upstream is main, and `gh api .../merge`. A lane's worktree has
  no `settings.local.json`, so it has no rules at all. The real guards are `away-merge` (the only route the skill
  gives), the persona rule and branch protection where the repo has it. The rules are shaped so that the coordinator's
  own beads backup is never blocked: it runs `git -C <beads-repo> push` (the `-C` form matches none of them), and a
  rule cannot tell the beads repo from the project's. `away-merge` needs no allow rule under `bypassPermissions`;
  under `auto` or `default` a prompt for it may stall a cycle while the owner is away.
- 2026-11-30 queued work merges on its own target (lc-ljsz): `Bash(gh pr merge:*)` is gone, so a lane running or
  queued when the ratchet started merges into main as usual; every `lane-improve on --continue` brings an older
  install up to date (the blanket rule out, the hook in, for each project still running). In its place a PreToolUse
  hook on Bash runs `core/harnesses/away-merge-guard.py` (OpenCode's plugin runs the same file), installed and removed
  with the push rules, which stay as above. The entry is `{"matcher": "Bash", "onFailure": "block", "hooks": [{...,
  "timeout": 120}]}`: `onFailure: "block"` makes a hook that fails or times out block (in 2.1.332; an older Claude Code
  ignores the field), the guard's own 90 s deadline refuses before the timeout either way, and the command is
  `<path> || exit 2`, so a guard that cannot start blocks every Bash call, loudly. It reads only commands that name a
  merge (after quotes are taken out). A merge goes through only as one plain `gh pr merge <n> --match-head-commit
  <full sha> [known flags]`, optionally after `cd <literal> &&`, and only when `gh pr view` and GitHub's compare API
  say: base and head are not `away/*`, the head is the pinned commit, the body does not carry the away entry ("Existing
  work checked", "How to drop it": a ratchet item, maintenance ones included), and for every away branch the merge base
  of its tip and the PR's head is on the base (a build lane cut from the away branch fails this whatever its base says;
  after an adoption queued work passes). `--admin` and `--auto` are refused. Fails closed when it cannot tell: a PR by
  branch or URL, an option it does not know, wrappers or `VAR=` before gh, `$`, braces or globs in a gh call, a merge
  in a substitution, heredoc, `$'...'`, a runner (shell, eval, xargs, watch, ssh, python...), `gh api`, alias or
  extension naming a merge, gh failing or giving no answer, an unreadable hook call, an error of its own. A hook, not a
  rule: a rule matches only text and cannot tell a PR into main from ratchet work. **Still a backstop, not a wall**;
  open: a gh call reading its query from a file (`-F query=@q.graphql`), another tool's merge (a script, an MCP tool),
  a deliberate spelling the reader misses, a ratchet item PR with its entry taken out and cut from main, a base changed
  by someone else between the check and the merge, and a lane's own shell.

## Retest when
- Claude Code changes its hook events or its transcript folder layout.

## Trials

### 2026-11-19 live check (Claude Code 2.1.328)
`LANE_LIVE_CLAUDE=1 python3 -m unittest tests.test_harnesses.ClaudeLiveTests` (opt-in, one `claude -p --model haiku`
run, about 10 s, on the owner's own sign-in; it leaves that one transcript in `~/.claude/projects/`): a temp checkout
with the hook installed by the adapter, started with the markers.
- Persona at start: pass — asked to quote its persona's first line, the session did, word for word (the hook's
  output reached its context).
- Session record: pass — the hook recorded the session id from its JSON input, and that id's transcript exists.
- Idle: pass — `idle_minutes` read that transcript (0 minutes).
- Not checked live: `/compact` and `/clear` (an interactive session). They fire the same `SessionStart` hook with
  another `source`, which the hook does not look at; the matcher lists both.
