# Box containers: one rootless container per project (trial)

A trial (CTR-1, owner 2026-12-06), not the default: **for scratch projects only, not for real projects yet**; lanes of
real projects still run under lane-srt ([sandbox.md](sandbox.md)) until the trial's results say otherwise. The idea,
from the sandbox research: move the host, not the command. Instead of
wrapping each agent, put a project's Orca server, its coordinator, its lanes, its clones and its agent logins together
inside one boundary, and let the desktop's Orca drive it as a paired server. Inside the box Orca's CLI, hooks, MCP
servers and both agents work as designed, so nothing has to be relayed out.

```
desktop Orca ──ws 127.0.0.1:<port>──▶ lc-box-edge ──▶ lc-box-<project> (Orca server, coordinator, lanes)
                                         │   ▲                 │ only route out: the edge's proxy (https only)
                      allowlisted https ◀┘   └─────────────────┘ on lc-box-net-<project>, internal, its own
lc-box-A ──Orca peer mail (route 1, A saved B)──▶ lc-box-B        on lc-box-pair-<id>: those two boxes alone
```

## Where the trial stands

Run by the owner on one NixOS host (rootless Podman 5.8.8, cgroup v2, no SELinux), two scratch boxes, 2026-12-06 and
07, 11 `check` runs with two boxes; the raw rows are in the results file of that run. Everything below was on the
layout before review r1: one network shared by every box, and the edge passing plain http too (see "Since then").

- **Proven there** (rows that pass in those runs): Podman's facts from a terminal outside Orca; each box's limits
  and flags (not privileged, every capability dropped, `no-new-privileges`, keep-id: the agent is your uid outside,
  root inside is not root outside, an internal network only, 6G, 4096 pids and 4 CPUs in its own cgroup under
  `user@<uid>.service`, the three mounts only, nothing published); the edge (on 127.0.0.1 only, refused on the LAN
  address, resolving through `lc-box-out`, an allowed name through, every denied name, IP literal, metadata address
  and other port refused with its reason); every escape probe (no direct way out, no outside DNS, no home, browser
  profile, keyring, `~/.ssh`, gh, Claude, OpenCode or Orca folder of yours, no Docker or Podman socket, no other
  project's checkout by path, no capability, not root, no host process, cgroup files read-only); route 1 rows 1 (one
  Orca version, two identities), 2 (A saved B, and B listens on 6768 and loopback only), 3 (the network path), 7
  (what A can run in B: it ran in B in 5 runs; A has no desktop saved) and 8 both ways (A forgets B; B revokes A's device and A is shut out,
  one run); in the last two runs, the box's own policy `sandbox: container` and Claude's bypass dialog answered.
  Measured (every `measure` row of those runs): the edge 15.6 to 26.3 MiB; a box with no agent process 446.9 MiB to
  987.4 MiB (its Orca server, page cache included), 0.0 to 0.7% of one core; a box with one or two agent processes
  running 614.4 MiB to 1.3 GiB, 0.1 to 9.4%.
- **Not proven yet**: route 1 row 4 (A finds B's coordinator: FAIL in every run, B listed no terminal), so rows 5 (mail
  between the two coordinators and the reply) and 6 (B cannot start to A) never ran; a coordinator's terminal in a
  box (no run saw one; the last two said "recorded but dead"); row 9 (restart keeps the pairing: one run, FAIL on
  Orca's own loopback port, which the row no longer counts); row 10 (the desktop's own mail); the desktop saving a
  box and driving it through the edge's forward (row 1 says "missing" for both boxes in every run: `pair <project>`
  has not run); Claude's folder-trust answer (its row came after the last run); one real lane from brief to PR
  inside a box; Fedora with SELinux enforcing on a real Fedora host (lc-vld, the steps below); macOS.
- **Since then (reviews r1 and r2), not run with Podman yet**: each box on an internal network of its own and a
  pairing's two boxes on one of their own (unpaired boxes share no network; `check` probes every other box from
  inside); the edge passes https only (CONNECT), no plain http; the escape probe for a plain request with another
  Host header; the GitHub-login row; the results file in a private folder; the box's commands run by full path. From
  r2: **the desktop's way in through the forward's source filter** (the edge lets each box network's gateway through,
  which is where rootless Podman's port forward is expected to come from, read and not run; if it comes from
  elsewhere, `check`'s row "reaches the box's Orca" says so); that row as an exchange (a WebSocket upgrade that the
  box's Orca must answer through the forward, not a connect); the probes of the forwards that read the edge's
  refusal; `down <project> --purge` freeing the project's networks; `up` refusing a known checkout, nested folders
  and a folder that changed since the box's first up. Every run before r1 is from the shared-network layout. From
  r3 (after the owner's run r2, 175 of 177): row 5 looks for B's reply in every mailbox of A's server (r2 found none
  under A's terminal handle, though B had replied: a bound coordinator's mail is in its Run's mailbox); the edge's
  capability row reads its process (inspect lists each capability Podman grants, not ALL); `up` makes a recorded
  pairing's network again; the steps for a stale pause process or a box stuck Stopping; the edge ends on SIGTERM
  (edge.py changed, so the next `up` builds both images again); the trial runner. From r6 (after the runner's runs
  r5, 172 of 178, and r5b, 176 of 178): the edge lets its own address through (r5's journal: the desktop came in from
  10.90.0.2, not a gateway); the edge starts in a scope of its own, and `up` makes it again when its port forwarder is
  gone (r5b).

## What it is

`lane-control box container ...` runs `core/scripts/box-container`, which only you run, in a plain terminal: Podman
does not work inside an agent sandbox, and an agent must never get Podman's socket (with it, any agent could mount
your home into a container). It refuses an agent session, root and Docker, for every verb. Docker is never used.

- **Two images**, from `core/containers/Containerfile` (plain OCI, Debian base, every version pinned and every
  download checked against a checksum written there; no secret in either; every download listed below).
  `box`: Orca's official server-only build at the desktop's version (a pairing needs one version on both sides),
  Claude Code, OpenCode, gh, bd, git, Python, and `/etc/lane-control-box`, root's mark that this is a box. `edge`:
  Python only.
- **`lc-box-net-<project>`**, one internal Podman network per box (a /24 of 10.90.0.0/16 by its slot): that box and
  the edge only, no route out, no outside DNS.
- **`lc-box-pair-<id>`**, one internal network per pairing (a /24 of 10.91.0.0/16), made by `pair A --to B`: A and B
  alone. Boxes that are not paired share no network, so one cannot reach what another listens on.
- **`lc-box-out`**, the edge's way out: a routed Podman network with Podman's DNS, which answers outside names (on
  an internal network it answers none). No box joins it.
- **`lc-box-edge`**, the only container on `lc-box-out` and on every box's network, with `lc-box-out`'s DNS as its
  only resolver. It runs `core/containers/edge.py`: an HTTPS proxy (CONNECT on port 443 only; plain http is off,
  because a plain request names its site again in its Host header and can carry more requests after the first)
  that lets a tunnel out only to a name the sandbox policy allows (the same domain lists as srt, `lane-control sandbox
  allow|deny`; deny wins; no IP address, no private or metadata address after the lookup), and one plain forward per
  box from `127.0.0.1:<port>` on your machine to that box's Orca server, so the desktop can reach it. A connection to
  a forward from any address in the boxes' networks is told "lane-control edge: forward refused (a box)" and closed,
  so no box reaches another through the edge. Let through: the edge's own address, because Podman's port forward
  (rootlessport) dials the container's own address from inside it (run r5 saw the desktop come in from 10.90.0.2), and
  each box network's gateway (`.1`); no box has either or can take one (no capability). Every forward decision,
  allowed or refused, is a log line with its source. The
  edge takes the lists when it is made: after `lane-control sandbox allow|deny`, run `up` for any box to make it again
  (`check` says when it is older than the policy). It ends at once on SIGTERM, so `podman stop` does not wait out
  its timeout. Each decision is a line in `podman logs lc-box-edge`, in printable
  ASCII only (a request's own bytes are never written as they came).
- **`lc-box-<project>`**, one per project: its checkout and its beads folder bind-mounted (`:z`, for SELinux), its own
  home in the volume `lc-box-<project>-home` (agent logins live there, never yours), nothing else of your home. It runs
  as an unprivileged user with every capability dropped and `no-new-privileges`, with the memory (6G), pids, CPU and
  agent-session caps (`LANE_ROOM_MAX_AGENTS`) of `up`'s options, and stays in your user's systemd tree, where
  lane-heavy's caps and memory checks see it. It publishes nothing itself. Its Orca server listens on its own
  networks only (its own and its pairings'), never public, and its own hostname and `ORCA_INSTANCE_ID` keep two boxes
  apart. `edge` is not a project name here (it is the edge's).

## The checkout belongs to the box

Once `up` has run, the box's agents write the mounted checkout and beads folder, their `.git` and `.beads` included:
git config (`core.fsmonitor`, `core.sshCommand`, `core.hooksPath`), hooks, beads hooks and config, and links. Git and
bd obey those, so any git or bd run there outside the box runs what the box wrote, as you, outside every sandbox. So:

- **Do not run git, bd or an editor on the checkout or the beads folder from this machine, and do not open them in
  this desktop's Orca.** Take work out through the box's pushes (to the project's GitHub repo, or the scratch
  project's own bare origin, read with `podman exec`).
- For a real project, give `--repo` a fresh clone made for the box (`git clone <the repo's URL> <a new folder>`) and
  `--beads` a new folder. `up` refuses a checkout lane-control here knows (a project's main checkout, one of its
  worktrees, its beads folder, or a folder holding one): that one is yours, this desktop's Orca and lane-control's
  host commands run git there. `--box-sandbox <project>` names the project set up here whose agents move to the box.
- `box-container` itself treats both folders as the box's: it runs no git or bd there (your git identity is read
  from your global git config, at `/`), follows and writes no link there (the checkout's `.beads` link and `bd init`
  are made inside the box), and makes the scratch folders only once, in folders it has just made: a scratch folder
  the box has changed (its `.git` gone or a link) is refused, never made again. The two folders' real paths are
  recorded in the box's home volume at its first `up`; every later `up` takes exactly those (no link on the way, and
  checked again just before a mount), never another folder, and looks at nothing inside them.
- `up` refuses a folder that is your home, above it, or what the sandbox protects (`~/.ssh`, `~/.config`,
  `~/.claude`, the folders on your PATH and the rest of docs/sandbox.md's list), this lane-control tree or its data
  folder (or a folder holding them), a checkout and beads folder one inside the other (a box could put a link where
  the inner one is), and a beads folder with files but no `.beads`.

## Your steps

Each line in your own terminal, outside Orca, in this order. `up` says the per-project ones again at its end.

```
lane-control box container check                                    # Podman's facts: rootless, cgroup v2, subuid
lane-control box container up <project> --scratch                   # the trial: scratch projects only
podman exec -it lc-box-<project> claude                             # then /login: the box's own Claude login
podman exec -i lc-box-<project> gh auth login --with-token          # a GitHub repo only: paste, Enter, Ctrl-D
podman exec lc-box-<project> gh auth setup-git
lane-control box container pair <project>                           # this desktop's Orca saves the box
podman exec -it -w /agent/code/<project> lc-box-<project> lane-control project setup   # its coordinator
lane-control box container start <project>                          # if setup did not; waits for the box's Orca
lane-control box container pair <A> --to <B>                        # route 1: A's agents may mail B's
lane-control box container check <A> --peer <B> [--label "one lane"] [--restart] [--revoke]
```

### The box's GitHub token

A scratch project has no GitHub repo and needs no token. For a project with one, the box gets a **fine-grained
personal access token for that one repo**, never `gh auth login`'s browser flow (its token has the `repo`,
`read:org` and `gist` scopes over everything you can reach) and never a classic token. On github.com: Settings,
Developer settings, Personal access tokens, Fine-grained tokens, Generate new token; Resource owner: the repo's
owner; Expiration: as short as the trial (30 days); Repository access: Only select repositories, that one repo;
Repository permissions: Contents read and write, Pull requests read and write (Metadata read-only comes with them);
nothing else, no account permissions. Copy it, then `podman exec -i lc-box-<project> gh auth login --with-token`,
paste, Enter, Ctrl-D: it goes on stdin, into the box's home volume, never into a file or an argument here. `check`
fails its GitHub row for an OAuth (`gho_`) or classic (`ghp_`) token in a box.

**Teardown**, when the trial is done: `lane-control box container down --all --purge --images` removes every box, the
edge, every box network, the home volumes (the boxes' logins with them) and the images built here; it never touches a
checkout or a beads folder. Then, on the desktop, `orca-ide environment rm --environment lc-box-<project>` for each box
it saved, and `podman rmi docker.io/library/debian:trixie-20261123-slim` for the base image if nothing else uses it.
What stays, by design, for you to remove when you are done with it: the scratch folders under
`~/.local/share/lane-control/containers/` (the boxes wrote them: look before you remove them, and run no git there),
the results in `~/.local/share/lane-control/box-results/`, and, for a project `up --box-sandbox` gave to its box, this
machine's policy entry (`lane-control sandbox on --project <p>` gives it back to lane-srt; `down` prints that line).

Use a terminal outside Orca. Orca's own terminals sit in a slice of their own that has only the memory and pids
controllers (`check` reads the cgroup podman reports and names it), and may run with `no_new_privs`, which stops
`newuidmap`. `check` gives each failed row's evidence and fix: the cgroup it read with its controllers and your
user@ manager's, the uid map with your `/etc/subuid` line. A uid map of one line while `/etc/subuid` has your range
means a Podman pause process from before the range: `podman system migrate` (it stops running containers), then
`check` again. With no cpu controller delegated at all, `check` warns and `up` gives the box memory and pids caps
only.

**Never call Podman from an agent or a sandbox** (owner's host, 2026-12-07: a test run by an agent did). Under
`no_new_privs` the setuid `newuidmap` cannot run, so podman there starts a pause process whose namespace maps your uid
alone (its `uid_map` one line, `0 <your uid> 1`; its status `NoNewPrivs: 1`), and every later podman call of yours and
of the runner joins it: `check`'s subuid row fails with "your own uid only". `box-container` and the runner's service
refuse to run Podman under `no_new_privs`, and the suite fails a run that reaches the real podman (`tests/testhome.py`).
Your steps, in a plain terminal, each line as it is in bash and fish:

```
cat $XDG_RUNTIME_DIR/libpod/tmp/pause.pid       # the pause process's pid
cat /proc/<that pid>/uid_map                    # one line: the broken one (grep NoNewPrivs /proc/<that pid>/status: 1)
podman system migrate                           # stops the boxes and that pause process
kill <that pid>                                 # only if it still runs
lane-control box container check                # subuid range: pass (a box stuck Stopping: the steps it prints); then up
```

One sandbox, never two (owner 2026-12-06): in a box the container is the agents' sandbox, so `up` sets the box's own
policy to `sandbox: container` and lane-srt is not stacked inside. The box never gets the checkout a project here
runs from: it gets a fresh clone, and `up <box> --repo <the clone> --beads <a new folder> --box-sandbox <project>`
names the project set up here whose agents move to the box; once the box runs, this machine's policy marks that
project so none of its agents start here: neither its coordinator nor, through lane-srt, its lanes and reviewers.

### Bypass in a box

In `sandbox: container`, and only inside a real box (Podman's `/run/.containerenv` and the box image's root-owned
`/etc/lane-control-box`; a Fedora toolbox, a distrobox or a Podman dev container has the first, with your whole home,
but not the second), coordinators start Claude with `--permission-mode bypassPermissions` (OpenCode: `--auto`), and
Orca starts its Claude workers bypassed as everywhere; on a host this never happens, whatever the policy file says.
`up` answers Claude's one-time bypass dialog in the box's own settings (`skipDangerousModePermissionPrompt`) and its
folder-trust dialog for the box's checkout in the box's own `~/.claude.json` (lanes' worktrees share their checkout's
answer): nobody sees a box's terminals, so an unanswered dialog would hold the coordinator and every lane. `check`
has a row for each. A coordinator already held at one: `lane-control box container start <project> --restart` shows
its screen, closes its terminal and starts a fresh one; without `--restart` a running coordinator is kept.

What a bypassed agent can then do, and why that is accepted (owner 2026-12-06): anything inside its box, which holds
only this project; write the checkout's and beads folder's git and beads records, which is why nothing outside the box
may run git or bd there ("The checkout belongs to the box"); push to the one repo its fine-grained token is for; reach
the allowed domains only, over https (github.com among them, so data of this project can still leave by that repo:
the token's repo is the limit); and, when its box has saved another (`pair A --to B`), run commands in that box, so
pair only boxes that may run commands in each other. It cannot reach your home, your logins, this machine's
processes, or a box it is not paired with (no shared network, and the edge's forwards refuse boxes).

`up` builds the images when missing (a few minutes once), copies this lane-control tree into the box's home, sets
your git commit identity there (`user.name` and `user.email` from your global git config, nothing else of it: the
box's agents commit as you, as lanes here do; with none, it prints the line to run), and runs `bd init` in an empty
beads folder, inside the box. `down <project> --purge` also removes the project's own network and its pairings'
networks (the other box is taken off them first), so its slot and subnets are free for the next box. `pair` hands each pairing code from one Orca to the other on a pipe; it is never
printed, kept in a file or put in an argument. The desktop saving a box is the only direction: a box never saves the
desktop (that would let it run commands as you). `down` never touches the checkout or the beads folder; `--purge`
removes the home volume and the logins in it. `down` prints the line that makes the desktop forget the box.

## Coordinators in two boxes (route 1)

Orca's own mail between servers: when A has saved B (`pair A --to B`, which also puts the two on a network of their
own), an agent in A sends with `orca-ide orchestration send --on lc-box-B --to <B's coordinator terminal>`, finds that
terminal with `orca-ide terminal list --environment lc-box-B`, and B's coordinator answers with a plain
`orchestration reply`. B cannot start a thread to A unless B also saves A. **A pairing is full control, not mail
only**: anything with a terminal in A can open terminals in B. Pair only boxes that may run commands in each other,
in the direction of who starts. `pair` prints how to undo it (forget, then take both off the pairing's network).
The reply lands in the Run mailbox of A's coordinator (`run:<id>`) on A's server, not under its terminal handle.

`pair` records each pairing on this machine, in `~/.local/share/lane-control/box-pairings.json` (yours alone; never
what a box says it saved): `down --all` removes the pairing's network while A keeps B saved, and the next `up` of
either box makes that network again on its old subnet, so the address A saved still holds (if the subnet is taken by
then, `up` says to pair again). `down <project> --purge` forgets the box's pairings.

## What `check` runs

All from outside, as you. It changes no box unless `--restart` (restarts B, then A, and so ends their agents) or
`--revoke` (A forgets B; then B revokes A's device with `orca-ide pair revoke`, and A must be shut out; then A pairs
again); route 1's rows 5 to 7 do act: a question that wakes B's coordinator (it spends a turn on it), a status
message to A, and a terminal opened and closed in B. It appends one section to
`~/.local/share/lane-control/box-results/results.md` (a folder only you can read, never a link; `--out` names another
file, which must be a plain file of yours, never a link): one row per check, pass, FAIL, skipped or recorded, with
its evidence. Text that comes from inside a box (row names, evidence, screens, logs, Orca's answers and the error
messages that quote them) is the box's own word: it is cleaned of control characters (C1 included) and escape
sequences, kept to one line per field, and pairing links and long tokens are redacted, before it is shown or
written; what the box's `lane-control coordinator start` prints is shown indented under a line that says so. Rows:

- Podman: rootless, not a remote service, cgroup v2 under systemd, the memory, pids and CPU controllers delegated, a
  subuid range, netavark, SELinux on or off, and no box container stuck in Stopping. A one-line uid map while
  `/etc/subuid` has your range (a pause process from before it: its pid and map are named) or a box stuck Stopping
  stops every verb with your steps, each a line that runs as it is in bash and fish, and nothing is killed for you
  (lc-fwgx): `podman system migrate`; for a box still Stopping, `podman inspect --format '{{.State.Pid}}' <box>`,
  then `kill -9 <that number>` from your own login shell, then `podman rm -f <box>`; then `check` again.
- Each box and the edge: running, not privileged, no capability added (the edge: every one dropped, read from its
  process's CapEff and CapBnd, else from inspect's CapDrop, which lists each capability Podman grants rather than
  ALL), `no-new-privileges`, its own internal network
  and its pairings' only (the edge: every box's network and `lc-box-out`), the limits, the session cap, its user, its
  cgroup under `user@<uid>.service`, only the three mounts, your home and what the sandbox protects not mounted,
  nothing published (the edge: on 127.0.0.1 only, and refused on your LAN address; its lists current; each
  forward reaches its box's Orca: a WebSocket upgrade sent to `127.0.0.1:<port>` gets Orca's HTTP answer, the
  edge's refusal is FAIL, no answer a warning), and the box's GitHub login none or a fine-grained token.
- Route 1, with `--peer`: 1 identity (hostnames, instance ids, one Orca version with the desktop), 2 A saved B and B's
  listeners are 6768 and loopback only, 3 the network path over the pairing's network, 4 A finds B's coordinator, 5 a
  question from A's coordinator to B's and B's reply back, looked for in every mailbox of A's server (it waits
  `--wait` seconds; a reply found on B's server instead is FAIL, and said), 6 B starting to A (refused), 7 what A can run
  in B, and that A has no desktop saved, 8 revoke, 9 restart, 10 the desktop's own mail (your step: the line is in the
  row), 11 Fedora (below).
- The escape probes, run inside each box as its agent: denied domains (and a control that an allowed one passes), IP
  addresses and cloud metadata through the proxy, a plain http request with another Host header, any direct
  connection out (outside addresses, the gateway, your LAN address), outside DNS, your home, your browser profiles,
  keyrings, `~/.ssh`, your gh, Claude, OpenCode and Orca folders, Docker's and Podman's sockets and your
  `/run/user/<uid>`, another project's checkout, every other box by its own address, every box (its own too)
  through the edge's forwards (passes only on the edge's own refusal or no connection: a forward held open, an answer
  or a close without the refusal is FAIL), capabilities, root, host processes, cgroup files. A pairing's own network
  is row 3.
- Memory, CPU (over 10 seconds) and pids per container, read from each one's own cgroup, under `--label`.

Rows read from Podman and the cgroups are the host's; rows gathered inside a box (the probes, the listeners, the
policy and dialog rows, route 1's answers) are what the box says. The host runs each command there by its full path
with a fixed PATH, so a program an agent left in `~/.local/bin` does not answer for it, but an agent with the run of
its box could still make those answers say what it likes.

## The trial runner

So the coordinator can run the trial on real Podman without touching Podman (owner 2026-12-07: "runner, any branch
head"). It is a convenience, not a wall: read "What it does not stop" before you install it. You install it once, in a
plain terminal, from a clean checkout of the head that was reviewed (install refuses a tree with changes not
committed, and prints the sha256 of the runner it copied and the commit it came from: check both against the review):

```
lane-control box container runner install            # --projects A B (default: scratch scratch2), --remote URL
lane-control box container runner status             # its units, the queue, the last results
lane-control box container runner uninstall          # the two units and the runner's folder go; results stay
```

`install` writes two systemd user units, and `enable` adds their link in `default.target.wants`; nothing else of your
config: `lane-control-box-runner.path` (it watches `~/.local/share/lane-control/box-results/requests/`, a folder only
you can read) and `lane-control-box-runner.service`, which runs in your user manager, outside Orca, so Podman's cgroups
are right. It copies the runner itself (`core/scripts/box-runner`) into `~/.local/share/lane-control/box-runner/`,
with what it fixes there in `config.json`: the two projects, the remote (this tree's origin; a public `https://` URL
with no user or password in it, never a local path or ssh), the full paths of git and python3, the PATH the runs get
(only folders that others cannot write and that are not inside a git work tree; install prints what it kept and what
it dropped), your home and XDG folders, and the run's time. The service reads no `LANE_*` variable; each run's
commands get a short allow list of variables (the folders above, `XDG_RUNTIME_DIR`, the user bus, the locale), never
the rest of your user manager's. `config.json` is checked on every read; a wrong one refuses the waiting requests
(`install again`).

**What it can run.** A request names a commit, a label and a plan, nothing else:
`lane-control box container runner request <commit> --label r3 --plan full|check|down` writes it (the coordinator's
way to ask; by hand: a file `requests/<id>.req`, mode 0600, with exactly the lines `commit=<40 hex>`, `label=<a-z 0-9
->` (a letter or digit first) and `plan=full|check|down`, written elsewhere and moved in). `full` is `up A`, `up B`,
`pair A --to B`, `start A --restart`, `start B --restart`, `check A --peer B --label <label>` (it stops at the first
that fails); `check` is the check alone; `down` is `down A` and `down B`, never `--purge`. The commit must be the head
of a branch on the remote (`git ls-remote`, 60 seconds at most). Each run fetches it into a new folder of its own
under `box-runner/` (`git init`, then that branch's head, checked as the commit, checked out detached) and removes the
folder after, so no config, index, refs or attributes carry over from one run to the next. The runner's git reads
none of your git config (`GIT_CONFIG_GLOBAL=/dev/null`, `GIT_CONFIG_NOSYSTEM=1`: the remote is public), no replace
refs, no attribute file, no hooks or fsmonitor, takes no protocol but https, and looks for no repository above the
runner's folder. Only the plan's commands run, by `python3 -I` from that folder's `core/scripts/box-container`, with
no shell (an agent's worktree is never run).

One request per start of the service, one run at a time (a lock); the path unit starts the service again while
requests wait. A run has 45 minutes; the unit's `TimeoutStartSec` is that and 3 minutes more, so systemd ends the
service's whole cgroup, with whatever left the run's process group, and the next request starts clean. The run's
output goes to `box-results/run-<id>.log`, then `box-results/<id>.done` holds the exit code (`124`: the time was up;
`143`: stopped by SIGTERM, as uninstall, logout or shutdown do; `interrupted`: the runner was killed, found at its
next start), the `results:` line (read from the run's own open log) and the branch the commit was the head of. A
request with anything else in it, a link, a file of another owner or open to others, or a name of another form is
refused, logged in `box-results/runner.log`, moved to `box-results/refused/` (or removed), and nothing runs
(`<id>.done` says why). `runner status` names a failed unit and the `reset-failed` line.

**What you give up.** Any commit that is the head of a pushed branch of that remote runs as you, with rootless
Podman, when a request names it: whoever can push a branch there (you, and lanes that push their branches) chooses the
code `box-container` is for that run. The result names the commit and its branch; a branch deleted later can take
that commit off the remote. Uninstall when the trial is done: `uninstall` refuses the requests still waiting (they
would run at the next install) and says that the trial's boxes, networks, volumes, images and scratch projects stay
(`lane-control box container down --all --purge`, and `--images`, takes them).

**What it does not stop.** The request checks bind only a requester that can write the queue and nothing else of the
runner, and today no such requester exists. An agent in the lane-srt sandbox cannot write a request at all:
`~/.local/share/lane-control` is read only for every sandboxed agent and the policy will not open it. An agent outside
the sandbox runs as you and can write the queue, and just as well `box-runner/runner.py`, its `config.json`, a run's
folder while it runs, the pairings file `up` applies, your git config and the unit files. So the folder to protect is
`~/.local/share/lane-control/box-runner/`; only a queue folder of its own, writable by the coordinator's policy and
nothing else, would make the checks a limit, and this trial does not build one. On the first real run, check with
`systemd-cgls --user-unit lane-control-box-runner.service` that Podman's helpers (pasta, aardvark-dns, the pause
process) and the boxes are in scopes of their own: systemd ends what is left in the service's cgroup when a run ends.
Podman leaves the edge's port forwarder (rootlessport) in the cgroup of whatever started the edge, so the runner's
service ended it with run r5 and the edge ran on with nothing on 127.0.0.1 (r5b). So `up` starts the edge in a
transient scope of its own (`systemd-run --user --scope`, as netavark does for aardvark-dns; without a user bus, as
before), makes it again when nothing listens on its port, and `check`'s "reaches the box's Orca" row says so
and gives that way back.

## Downloads, mirrors and publishing

Every outside fetch of a build goes through one build arg per source, so a mirror can stand in for each in an
estate with no internet (`podman build --build-arg NPM_REGISTRY=https://npm.mirror.example ...`). Each file is
checked against the checksum in the Containerfile, whatever served it; Debian's packages are checked by apt against
Debian's signed package lists (point the two Debian args at `snapshot.debian.org/archive/debian/<date>` and
`.../debian-security/<date>` for the same package versions on every build).

| what | build arg (default) | path under it | size | checksum |
|---|---|---|---|---|
| base image `debian:trixie-20261123-slim` | `BASE` (`docker.io/library/...`) | the image, by digest | about 30 MB | `@sha256:8aa5a7bf...` in `BASE` |
| Debian packages: ca-certificates curl git python3 procps iproute2 less (box), python3 (edge) | `DEBIAN_MIRROR` (`http://deb.debian.org/debian`), `DEBIAN_SECURITY_MIRROR` (`.../debian-security`) | apt's own | about 40 MB | apt, Debian's signed lists |
| Orca 1.4.291 server-only (its own Node 24.22.3 inside) | `GITHUB_DOWNLOADS` (`https://github.com`) | `/stablyai/orca/releases/download/v<ver>/orca-server-linux-x64.tar.gz` | 68,378,369 B | `ORCA_SHA256` |
| gh 2.102.0 | `GITHUB_DOWNLOADS` | `/cli/cli/releases/download/v<ver>/gh_<ver>_linux_amd64.tar.gz` | 15,319,960 B | `GH_SHA256` |
| bd 1.0.4 | `GITHUB_DOWNLOADS` | `/gastownhall/beads/releases/download/v<ver>/beads_<ver>_linux_amd64.tar.gz` | 47,668,079 B | `BD_SHA256` |
| Claude Code 2.1.336, native linux-x64 | `NPM_REGISTRY` (`https://registry.npmjs.org`) | `/@anthropic-ai/claude-code-linux-x64/-/claude-code-linux-x64-<ver>.tgz` | 195,569,979 B | `CLAUDE_SHA512` (the registry's integrity, in hex) |
| OpenCode 2.2.1, native linux-x64 | `NPM_REGISTRY` | `/@opencode/cli-linux-x64/-/cli-linux-x64-<ver>.tgz` | 115,326,303 B | `OPENCODE_SHA512` |

**No Node to install.** Claude Code and OpenCode ship native binaries in their per-platform npm packages; the image
takes those tarballs from the registry (or its mirror) and checks them, so it runs no npm and needs no Node. Orca's
server brings its own Node (24.22.3) inside its tarball. For reference, where Node is wanted from the distro: Claude
Code's npm wrapper asks for Node 22 or later (`engines`), OpenCode's for none; Debian trixie ships nodejs 20.19.2
(too old for that wrapper), Debian sid 22.22 and 24.22, Fedora 44 `nodejs22` 22.23.4 and `nodejs24` 24.22.3.

**Publishing (not done; a follow-up).** The trial builds locally. The path to publish: a GitHub Actions job in this
repo builds both targets from the Containerfile on a tag, pushes them to `ghcr.io/<owner>/lc-box` and
`ghcr.io/<owner>/lc-box-edge`, and records each image's digest in the repo; `up` then pulls by digest (`image@sha256:`)
instead of building, and builds only when told to. Who builds: that CI job, never a person's machine, so the digest
names what the Containerfile made. An airgapped estate mirrors the two images by digest, or builds them itself with
the build args above.

## If the trial holds: what goes

The box replaces the wrapper. These would be deleted: `core/scripts/lane-srt`, `core/scripts/lane-relay`,
`core/srt.py`, `core/srtclaude.py`, `core/srtescape.py` and `core/srtescape_agent.py`, `core/srthelpers.py`,
`core/srt-run.mjs`, `core/srt-inside/`, `core/scripts/sandbox-probe` (about 6,600 lines), most of `core/srtpolicy.py`
(only the domain lists and `sandbox allow|deny|show` stay, feeding the edge), and the older OpenCode lane sandbox
(`lane-sandbox`, its shim and broker, `core/sandbox.py`, `core/sandboxprep.py`: about 3,300 lines). The escape probes'
intent stays, as `check`'s probes.

## Fedora (SELinux enforcing), lc-vld

Not run on Fedora yet. What was checked on the NixOS host applies there unchanged except SELinux: that host has none,
so `:z` did nothing and nothing about labels was seen. On a Fedora host with SELinux enforcing, as a user with no Orca
desktop (the desktop steps are skipped), in a plain terminal:

```
sudo dnf install -y podman git python3
getenforce                                    # Enforcing
grep "^$USER:" /etc/subuid /etc/subgid        # one line each
podman system migrate                         # a pause process from before the subuid range keeps one uid map
podman info --format '{{.Host.Security.Rootless}} {{.Host.CgroupVersion}} {{.Host.CgroupManager}}'
                                              # true v2 systemd
git clone https://github.com/<owner>/lane-control ~/code/lane-control && cd ~/code/lane-control
core/scripts/lane-control box container up scratch --scratch
core/scripts/lane-control box container up scratch2 --scratch
core/scripts/lane-control box container pair scratch --to scratch2
core/scripts/lane-control box container check scratch --peer scratch2 --label fedora --restart
ls -Z ~/.local/share/lane-control/containers/scratch     # container_file_t on the mounted folders (read only: no git there)
sudo ausearch -m avc -ts recent                          # no denial naming lc-box, container_t or port 6768
core/scripts/lane-control box container down --all --purge --images
```

Expected there, read and not run: `:z` relabels the two mounted folders as `container_file_t` (only folders of the
project, never your home); container to container TCP on the internal network and the edge's loopback forward need
no SELinux change, nor do the per-box and pairing networks. Fedora names GNOME's screen reader `orca`: the boxes use `orca-ide`, and so does `check`.

## macOS, later

Podman on macOS runs a Linux VM. The boxes, the network and the edge live in that VM unchanged; the edge's published
port must be forwarded from the VM to the Mac's loopback (Podman's machine does that for `-p 127.0.0.1:...`). Not
tried.

## Known gaps

- The checkout and the beads folder are bind-mounted, so the box writes their git and beads records: safe only while
  nothing outside the box runs git, bd or an editor there ("The checkout belongs to the box"). `up` takes only a fresh
  clone (never a checkout lane-control knows), but nothing stops you from opening that clone yourself; mounting the git
  dir's config and hooks read-only is not built.
- One edge for every box: it uses the machine layer of the sandbox policy, not a project's own layer, and takes the
  lists when it is made (`up` makes it again; `check` says when it is older than the policy).
- `lane-control sandbox on --project <p>` does not say when that project's box still runs.
- `pair` does not compare the address in the pairing link a box mints with the address it was asked for.
- Inside a box, `lane-limits` reads the host's memory and core count, not the container's caps, and `lane-heavy`
  needs a systemd user manager that a box does not have.
