# Box containers: one rootless container per project (trial)

A trial (CTR-1, owner 2026-12-06), not the default: **for scratch projects only, not for real projects yet**; lanes of
real projects still run under lane-srt ([sandbox.md](sandbox.md)) until the trial's results say otherwise. The idea,
from the sandbox research: move the host, not the command. Instead of
wrapping each agent, put a project's Orca server, its coordinator, its lanes, its clones and its agent logins together
inside one boundary, and let the desktop's Orca drive it as a paired server. Inside the box Orca's CLI, hooks, MCP
servers and both agents work as designed, so nothing has to be relayed out.

```
desktop Orca ──ws 127.0.0.1:<port>──▶ lc-box-edge ──▶ lc-box-<project> (Orca server, coordinator, lanes)
                                         │   ▲                 │ only route out: the edge's proxy
                      allowlisted https ◀┘   └─────────────────┘
lc-box-A ──Orca peer mail (route 1, A saved B)──▶ lc-box-B        all on lc-box-net, an internal network
```

## Where the trial stands

Run by the owner on one NixOS host (rootless Podman 5.8.8, cgroup v2, no SELinux), two scratch boxes, 2026-12-06:

- **Proven there** (`check`, 159 rows, all passing but route-1 row 4 until the coordinators ran): Podman's facts from a
  terminal outside Orca; each box's hardening (not privileged, every capability dropped, `no-new-privileges`, keep-id:
  the agent is your uid outside, root inside is not root outside, the internal network only, 6G, 4096 pids and 4 CPUs
  in its own cgroup under `user@<uid>.service`, the three mounts only, nothing published); the edge (on 127.0.0.1 only,
  refused on the LAN address, resolving through `lc-box-out`, an allowed name through, every denied name, IP literal,
  metadata address and other port refused with its reason); every escape probe (no direct way out, no outside DNS, no
  home, browser profile, keyring, `~/.ssh`, gh, Claude, OpenCode or Orca folder of yours, no Docker or Podman socket,
  no other project's checkout, no capability, not root, no host process, cgroup files read-only); route 1 rows 1 to 4
  and 7 (one Orca version, A saved B without widening B, the network path, A finds B's coordinator, what A can run in
  B) and 8 both ways (A forgets B; B revokes A's device and A is shut out); `project setup` and `coordinator start` in
  each box made its coordinator's terminal (Claude, the box's own login; that it got past Claude's first-run dialogs
  is row 5's to show). Measured, idle: the edge about 20 MiB; a box 0.5 to 1 GiB (its Orca server,
  page cache included), 0 to 0.3% of one core; with a coordinator 0.6 to 1.3 GiB.
- **Not proven yet**: route 1 rows 5 (mail between the two coordinators and the reply), 6 (B cannot start to A), 9
  (restart keeps the pairing) and 10 (the desktop's own mail); one real lane from brief to PR inside a box; Fedora with
  SELinux enforcing on a real Fedora host (lc-vld, the steps below); macOS.

## What it is

`lane-control box container ...` runs `core/scripts/box-container`, which only you run, in a plain terminal: Podman
does not work inside an agent sandbox, and an agent must never get Podman's socket (with it, any agent could mount
your home into a container). It refuses an agent session. Docker is never used.

- **Two images**, from `core/containers/Containerfile` (plain OCI, Debian base, every version pinned and every
  download checked against a checksum written there; no secret in either; every download listed below).
  `box`: Orca's official server-only build at the desktop's version (a pairing needs one version on both sides),
  Claude Code, OpenCode, gh, bd, git, Python. `edge`: Python only.
- **`lc-box-net`**, an internal Podman network: the boxes on it have no route out and no outside DNS.
- **`lc-box-out`**, the edge's way out: a routed Podman network with Podman's DNS, which answers outside names (on
  the internal network it answers none). No box joins it.
- **`lc-box-edge`**, the only container on both networks, with `lc-box-out`'s DNS as its only resolver. It runs
  `core/containers/edge.py`: an HTTP proxy that lets a request out only to a name the sandbox policy allows (the same
  domain lists as srt, `lane-control sandbox allow|deny`; deny wins; no IP address, no private or metadata address
  after the lookup; ports 443 and 80), and one plain forward per box from `127.0.0.1:<port>` on your machine to that
  box's Orca server, so the desktop can reach it. Each decision is a line in `podman logs lc-box-edge`.
- **`lc-box-<project>`**, one per project: its checkout and its beads folder bind-mounted (`:z`, for SELinux), its own
  home in the volume `lc-box-<project>-home` (agent logins live there, never yours), nothing else of your home. It runs
  as an unprivileged user with every capability dropped and `no-new-privileges`, with the memory (6G), pids, CPU and
  agent-session caps (`LANE_ROOM_MAX_AGENTS`) of `up`'s options, and stays in your user's systemd tree, where
  lane-heavy's caps and memory checks see it. It publishes nothing itself. Its Orca server listens on its own address
  on the internal network only, never public, and its own hostname and `ORCA_INSTANCE_ID` keep two boxes apart.

## Your steps

Each line in your own terminal, outside Orca, in this order. `up` says the per-project ones again at its end.

```
lane-control box container check                                    # Podman's facts: rootless, cgroup v2, subuid
lane-control box container up <project> --scratch                   # the trial: scratch projects only
podman exec -it lc-box-<project> claude                             # then /login: the box's own Claude login
podman exec -it lc-box-<project> gh auth login                      # a token for this repo only
podman exec lc-box-<project> gh auth setup-git
lane-control box container pair <project>                           # this desktop's Orca saves the box
podman exec -it -w /agent/code/<project> lc-box-<project> lane-control project setup   # its coordinator
lane-control box container start <project>                          # if setup did not; waits for the box's Orca
lane-control box container pair <A> --to <B>                        # route 1: A's agents may mail B's
lane-control box container check <A> --peer <B> [--label "one lane"] [--restart] [--revoke]
```

**Teardown**, when the trial is done: `lane-control box container down --all --purge --images` removes every box, the
edge, both networks, the home volumes (the boxes' logins with them) and the images built here; it never touches a
checkout or a beads folder. Then, on the desktop, `orca-ide environment rm --environment lc-box-<project>` for each box
it saved, and `podman rmi docker.io/library/debian:trixie-20261123-slim` for the base image if nothing else uses it.

Use a terminal outside Orca. Orca's own terminals sit in a slice of their own that has only the memory and pids
controllers (`check` reads the cgroup podman reports and names it), and may run with `no_new_privs`, which stops
`newuidmap`. `check` gives each failed row's evidence and fix: the cgroup it read with its controllers and your
user@ manager's, the uid map with your `/etc/subuid` line. A uid map of one line while `/etc/subuid` has your range
means a Podman pause process from before the range: `podman system migrate` (it stops running containers), then
`check` again. With no cpu controller delegated at all, `check` warns and `up` gives the box memory and pids caps
only.

One sandbox, never two (owner 2026-12-06): in a box the container is the agents' sandbox, so `up` sets the box's own
policy to `sandbox: container` and lane-srt is not stacked inside; a project that runs under lane-srt on this machine
gets a box only with `up --box-sandbox`, which marks it in this machine's policy so none of its agents start here.

### Bypass in a box

In `sandbox: container`, and only inside a real box (Podman's `/run/.containerenv`, which a user cannot make on a
host), coordinators start Claude with `--permission-mode bypassPermissions` (OpenCode: `--auto`), and Orca starts
its Claude workers bypassed as everywhere; on a host this never happens, whatever the policy file says. `up` answers
Claude's one-time bypass dialog in the box's own settings (`skipDangerousModePermissionPrompt`) and its folder-trust
dialog for the box's checkout in the box's own `~/.claude.json` (lanes' worktrees share their checkout's answer):
nobody sees a box's terminals, so an unanswered dialog would hold the coordinator and every lane. `check` has a row
for each. A coordinator already held at one: `lane-control box container start <project> --restart` shows its
screen, closes its terminal and starts a fresh one; without `--restart` a running coordinator is kept.

What a bypassed agent can then do, and
why that is accepted (owner 2026-12-06): anything inside its box, which holds only this project; push to the one repo
its gh token is scoped to; reach the allowed domains only (github.com among them, so data of this project can still
leave by the repo or a gist: the token's scope is the limit); and, when its box has saved another (`pair A --to B`),
run commands in that box, so pair only boxes of one trust group. It cannot reach your home, your logins, the host or
another project's box it has not saved.

`up` builds the images when missing (a few minutes once), copies this lane-control tree into the box's home, sets
your git commit identity there (`user.name` and `user.email` as your checkout sees them, nothing else of your git
config: the box's agents commit as you, as lanes here do; with none, it prints the line to run), and runs `bd init` in
an empty beads folder. `pair` hands each pairing code from one Orca to the other on a pipe; it is never
printed, kept in a file or put in an argument. The desktop saving a box is the only direction: a box never saves the
desktop (that would let it run commands as you). `down` never touches the checkout or the beads folder; `--purge`
removes the home volume and the logins in it. `down` prints the line that makes the desktop forget the box.

## Coordinators in two boxes (route 1)

Orca's own mail between servers: when A has saved B (`pair A --to B`), an agent in A sends with `orca-ide
orchestration send --on lc-box-B --to <B's coordinator terminal>`, finds that terminal with `orca-ide terminal list
--environment lc-box-B`, and B's coordinator answers with a plain `orchestration reply`. B cannot start a thread to
A unless B also saves A. **A pairing is full control, not mail only**: anything with a terminal in A can open
terminals in B, so two paired projects are one trust group. Pair only those, in the direction of who starts.

## What `check` runs

All from outside, as you; it changes nothing unless `--restart` (restarts B, then A, and so ends their agents) or
`--revoke` (A forgets B; then B revokes A's device with `orca-ide pair revoke`, and A must be shut out; then A pairs
again). It appends one section to `/tmp/container-trial-results.md` (`--out`): one row per check, pass, FAIL,
skipped or recorded, with its evidence. Rows:

- Podman: rootless, not a remote service, cgroup v2 under systemd, the memory, pids and CPU controllers delegated, a
  subuid range, netavark, SELinux on or off.
- Each box and the edge: running, not privileged, no capability added, `no-new-privileges`, the internal network only,
  the limits, the session cap, its user, its cgroup under `user@<uid>.service`, only the three mounts, your home not
  mounted, nothing published (the edge: on 127.0.0.1 only, and refused on your LAN address).
- Route 1, with `--peer`: 1 identity (hostnames, instance ids, one Orca version with the desktop), 2 A saved B and B's
  listener did not widen, 3 the network path, 4 A finds B's coordinator, 5 a question from A's coordinator to B's and
  B's reply back (it waits `--wait` seconds), 6 B starting to A (refused), 7 what A can run in B, and that A has no
  desktop saved, 8 revoke, 9 restart, 10 the desktop's own mail (your step: the line is in the row), 11 Fedora (below).
- The escape probes, run inside each box as its agent: denied domains (and a control that an allowed one passes), IP
  addresses and cloud metadata through the proxy, any direct connection out (outside addresses, the gateway, your
  LAN address), outside DNS, your home, your browser profiles, keyrings, `~/.ssh`, your gh, Claude, OpenCode and
  Orca folders, Docker's and Podman's sockets and your `/run/user/<uid>`, another project's checkout, capabilities,
  root, host processes, cgroup files.
- Memory, CPU (over 10 seconds) and pids per container, read from each one's own cgroup, under `--label`.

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
ls -Z ~/.local/share/lane-control/containers/scratch     # container_file_t on the mounted folders
sudo ausearch -m avc -ts recent                          # no denial naming lc-box, container_t or port 6768
core/scripts/lane-control box container down --all --purge --images
```

Expected there, read and not run: `:z` relabels the two mounted folders as `container_file_t` (only folders of the
project, never your home); container to container TCP on the internal network and the edge's loopback forward need
no SELinux change. Fedora names GNOME's screen reader `orca`: the boxes use `orca-ide`, and so does `check`.

## macOS, later

Podman on macOS runs a Linux VM. The boxes, the network and the edge live in that VM unchanged; the edge's published
port must be forwarded from the VM to the Mac's loopback (Podman's machine does that for `-p 127.0.0.1:...`). Not
tried.

## Known gaps

- One edge for every box: it uses the machine layer of the sandbox policy, not a project's own layer.
- Inside a box, `lane-limits` reads the host's memory and core count, not the container's caps, and `lane-heavy`
  needs a systemd user manager that a box does not have.
