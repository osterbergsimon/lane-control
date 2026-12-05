# Onboarding: from a plain session to a running coordinator

You are a Claude Code or OpenCode session opened in a project's folder, and the owner told you to read this file and
follow it. You get lane-control onto this machine, set this folder up as a project and start its coordinator. Then
you stop. The coordinator, not you, makes the project's own decisions (its remote repo, beads, what to build first).

Rules for this session:
- Detect what you can, and ask the owner at most four questions, each with your recommended answer.
- Some commands need the owner's own terminal: they ask yes or no there, or open Claude for its folder question.
  You never run those, even when one would let you: you print them for the owner, as one block to paste, then wait
  until they say it is done. That block is the one below that starts with `# owner: paste in a terminal`.
  `lane-control project setup` and `lane-control machine setup` are such commands. They do not refuse an agent
  session (some others do), so this rule is what keeps them the owner's. Their `--check` forms only read, so you may
  run those. Every such command is listed in `docs/getting-started.md`, "Commands only you run", and
  `lane-control person-only` prints that list.
- Never commit, push or edit files in the project yourself (`git init` on the owner's yes is the one exception). Never
  run `bd init` in the project: bd 1.x commits `.beads` into it. Setup starts beads in a private `<project>-beads` repo
  instead. Never print a secret or open a file that holds one.
- Keep each message to the owner short and plain.

`<folder>` is this session's folder. `<project>` is its name: the folder's name unless the owner gives another, which
then goes to setup as `--name <project>`. Setup names the remote and the beads repo after `<project>`.

## a. lane-control on this machine

1. It is installed when `~/.local/share/lane-control/current` exists (`$XDG_DATA_HOME/lane-control/current` when
   XDG_DATA_HOME is set); `lane-control status` says more. `command -v lane-control` tells whether it is on PATH.
   When it is not, call it as `~/.agents/bin/lane-control`, in your commands and in the owner's block.
2. Not installed: if `~/code/lane-control` is already a checkout, use it. Otherwise clone the public repo. Then install:
   ```sh
   git clone https://github.com/osterbergsimon/lane-control ~/code/lane-control
   ~/code/lane-control/scripts/lane-control install
   ```
   It prints `installed <sha>` and links `lane-control` into `~/.agents/bin` and `~/.local/bin`. When `~/.local/bin` is
   not on PATH it prints the one line for fish or bash: give it to the owner to run once. (For `~/.agents/bin`, the
   same lines are `fish_add_path ~/.agents/bin` and `echo 'export PATH="$HOME/.agents/bin:$PATH"' >> ~/.bashrc`.)
3. The machine: `lane-control machine setup --check` only reads. Exit 0 means this machine is set up. Exit 1 means it
   is not. Then the owner's block gets `lane-control machine setup` first: it asks the owner, in a terminal, for a
   model and Claude's folder question. Say so in your list of findings; the owner drops that line to skip it.

## b. Detect, then ask

Detect these, then tell the owner what you found in one short list:
- git: `git -C <folder> rev-parse --show-toplevel` (a repo or not), `git remote -v` (a remote or none), and
  `git config user.name` and `user.email` (setup refuses without them).
- Already set up: `lane-control project check <folder>` exits 0 when this project has its coordinator (a `stop` it
  lists is for the next setup run, not a missing coordinator). Then go to d.
  It only reads. Before setup it lists every `preflight` item: what setup will ask the owner (`asks`) and what would
  stop it (`stop`), all at once. It ends with `commands only you run`: the setup line for the owner's block.
- Engines: `claude`, `opencode2` and `opencode` on PATH.
- Orca: `orca-ide status` (on Linux; `orca status` elsewhere) shows the app running.
- beads: `bd version` (1.0.4 or newer), and whether the repo has a `.beads` folder. With none, setup offers to start
  them in a private `<project>-beads` repo (it needs `gh auth status` signed in).
- This machine: `~/.config/lane-control/machine.conf`, and the result of `lane-control machine setup --check`.
- The budget feed: `~/.claude/usage-history.jsonl`, written in the last hour (Claude's status line writes it). Without
  it, budget steps are unknown. Say so; it does not block setup.

Some gaps stop the onboarding: Orca is not running, neither `claude` nor `opencode2` is here, or git has no user.name or user.email. For
these, tell the owner what to fix and stop. Do not ask them as questions.

Then ask, in one message, only what you could not detect. That is at most four questions:
1. Only when <folder> is not a git repo: "Make it a git repo (`git init`)?" Recommended: yes. On yes, run
   `git -C <folder> init -b main && git -C <folder> commit --allow-empty -m "Initial commit"`. On no, stop (d).
2. "Claude asks once whether it may work in <folder>. May setup answer yes for you (`--trust-folder`)?"
   Recommended: yes. On yes, add `--trust-folder` to the setup line. On no, setup opens Claude in the owner's terminal
   for them to answer.
3. Only when both Claude and OpenCode are here: "Lanes on Claude with the default tiers, or on OpenCode through your
   gateway?" Recommended: Claude. For OpenCode, add
   `~/.agents/bin/lane-control project setup <folder> --suggest-tiers <provider>` (the provider id from OpenCode's
   config) to the owner's block, before the setup line.
4. "Is there a tracked file or folder the agents must never read (such as `private/**`)?" Recommended: none (they
   never read git-ignored files). Each answer adds `--private '<glob>'` to the setup line.

## c. Set it up, start the coordinator, hand over

1. Write your suggestions for the project's next decisions to the handoff file:
   ```sh
   "$(git -C <folder> rev-parse --path-format=absolute --git-common-dir)/lane-control-handoff.md"
   ```
   Include a remote repo if setup does not make one (lanes branch from origin), beads if setup does not start them, and what to build first (from the folder's README and files, or the owner's words). Each suggestion is one line with your recommendation.
   Setup puts the file into the coordinator's first message, where it is marked as data. The coordinator's first
   message to the owner starts from these suggestions. The file lives in git's own folder and is never committed.
2. Before the block, tell the owner what the setup will ask in their terminal:
   - With no remote: whether to create the private GitHub repo `<account>/<project>` as origin: yes.
   - With no beads: whether to start them in a private `<project>-beads` repo on GitHub: yes. Nothing about beads
     is committed in the project.
   - Without `--trust-folder`, Claude's folder question: setup opens Claude; answer yes, then type /exit.
   - Whether to commit orca.yaml and push to origin: yes.
   No agent runs during setup. It records the project's onboarding in its beads, and the coordinator opens that as
   its first lane: it adapts lane-control's files to the project, and the coordinator asks the owner its questions.
   One run gets to the coordinator: answer yes and nothing needs a second run. Any `stop` that
   `lane-control project check <folder>` listed is fixed first (tell the owner each one, together).
   The setup starts the coordinator at its end. Print the block with only the lines and flags that apply and the real
   folder and globs filled in. Keep the full path `~/.agents/bin/lane-control`: it works when that folder is not on
   the owner's PATH. Then wait:
   ```sh
   # owner: paste in a terminal (in Orca: a new terminal in this project) and answer its questions; I wait for "done"
   ~/.agents/bin/lane-control machine setup
   ~/.agents/bin/lane-control project setup <folder> --name <project> --trust-folder --private '<glob>'
   ```
3. On "done", run `lane-control coordinator start <project>`. It starts the coordinator only when it is not running,
   and says so when it is. Then `lane-control coordinator status <project>` must say it is running. If it does not,
   show the owner those lines, ask them for the end of the setup's output, and stop.
4. Your last message says where the coordinator's tab is: in Orca, the project <project>, its main checkout, the
   terminal titled `<project> coordinator`. It also repeats your suggestions in short (the coordinator has them too).
   Then end. Do nothing more in this project.

## d. Already set up, or not a git repo

- When `lane-control project check <folder>` exits 0, tell the owner the project is set up already. Offer two choices:
  - refresh: `lane-control project refresh <folder>` renders its personas and skills again after a lane-control
    update. You may run it.
  - start: `lane-control coordinator start <project>` starts the coordinator only when it is not running.
  Run what they choose, then do c.4.
- When <folder> is not a git repo, `git init` is the owner's call (question 1). On no, stop and say that lane-control
  needs a git repo.
