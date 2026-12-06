# Box containers: one rootless container per project (trial)

A trial (CTR-1, owner 2026-12-06), not the default: lanes still run under srt ([sandbox.md](sandbox.md)) until the
trial's results say otherwise. The idea, from the sandbox research: move the host, not the command. Instead of
wrapping each agent, put a project's Orca server, its coordinator, its lanes, its clones and its agent logins together
inside one boundary, and let the desktop's Orca drive it as a paired server. Inside the box Orca's CLI, hooks, MCP
servers and both agents work as designed, so nothing has to be relayed out.

```
desktop Orca ──ws 127.0.0.1:<port>──▶ lc-box-edge ──▶ lc-box-<project> (Orca server, coordinator, lanes)
                                         │   ▲                 │ only route out: the edge's proxy
                      allowlisted https ◀┘   └─────────────────┘
lc-box-A ──Orca peer mail (route 1, A saved B)──▶ lc-box-B        all on lc-box-net, an internal network
```

## What it is

`lane-control box container ...` runs `core/scripts/box-container`, which only you run, in a plain terminal: Podman
does not work inside an agent sandbox, and an agent must never get Podman's socket (with it, any agent could mount
your home into a container). It refuses an agent session. Docker is never used.

- **Two images**, from `core/containers/Containerfile` (plain OCI, Debian base, every version pinned and every
  download checked by sha256; no secret in either). `box`: Orca's official server-only build at the desktop's version
  (a pairing needs one version on both sides), Claude Code, OpenCode, gh, bd, git, Python. `edge`: Python only.
- **`lc-box-net`**, an internal Podman network: the boxes on it have no route out and no outside DNS.
- **`lc-box-edge`**, the only container on both that network and Podman's default one. It runs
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

Each line in your own terminal, in this order. `up` says the per-project ones again at its end.

```
lane-control box container check                                    # Podman's facts: rootless, cgroup v2, subuid
lane-control box container up <project> --repo <checkout> --beads <beads folder>   # or --scratch
podman exec -it lc-box-<project> claude                             # then /login: the box's own Claude login
podman exec -it lc-box-<project> gh auth login                      # a token for this repo only
podman exec lc-box-<project> gh auth setup-git
lane-control box container pair <project>                           # this desktop's Orca saves the box
podman exec -it -w /agent/code/<project> lc-box-<project> lane-control project setup   # its coordinator
lane-control box container pair <A> --to <B>                        # route 1: A's agents may mail B's
lane-control box container check <A> --peer <B> [--label "one lane"] [--restart] [--revoke]
lane-control box container down <project> | --all [--purge] [--images]
```

Use a terminal outside Orca. Orca's own terminals sit in a slice of their own that has only the memory and pids
controllers (`check` reads the cgroup podman reports and names it), and may run with `no_new_privs`, which stops
`newuidmap`. `check` gives each failed row's evidence and fix: the cgroup it read with its controllers and your
user@ manager's, the uid map with your `/etc/subuid` line. A uid map of one line while `/etc/subuid` has your range
means a Podman pause process from before the range: `podman system migrate` (it stops running containers), then
`check` again. With no cpu controller delegated at all, `check` warns and `up` gives the box memory and pids caps
only.

`up` builds the images when missing (a few minutes once), copies this lane-control tree into the box's home, and runs
`bd init` in an empty beads folder. `pair` hands each pairing code from one Orca to the other on a pipe; it is never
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
`--revoke` (A forgets B, then pairs again). It appends one section to `/tmp/container-trial-results.md`
(`--out`): one row per check, pass, FAIL, skipped or recorded, with its evidence. Rows:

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

## If the trial holds: what goes

The box replaces the wrapper. These would be deleted: `core/scripts/lane-srt`, `core/scripts/lane-relay`,
`core/srt.py`, `core/srtclaude.py`, `core/srtescape.py` and `core/srtescape_agent.py`, `core/srthelpers.py`,
`core/srt-run.mjs`, `core/srt-inside/`, `core/scripts/sandbox-probe` (about 6,600 lines), most of `core/srtpolicy.py`
(only the domain lists and `sandbox allow|deny|show` stay, feeding the edge), and the older OpenCode lane sandbox
(`lane-sandbox`, its shim and broker, `core/sandbox.py`, `core/sandboxprep.py`: about 3,300 lines). The escape probes'
intent stays, as `check`'s probes.

## Fedora (SELinux enforcing), lc-vld

Not run on Fedora yet. This machine (NixOS) has no SELinux, so `:z` does nothing here and nothing about labels was
seen. On a Fedora box with SELinux enforcing, as a user with no Orca desktop (the desktop steps are skipped):

```
sudo dnf install -y podman git python3
getenforce                                    # Enforcing
grep "^$USER:" /etc/subuid /etc/subgid        # one line each
podman info --format '{{.Host.Security.Rootless}} {{.Host.CgroupVersion}} {{.Host.CgroupManager}} {{.Host.NetworkBackend}}'
                                              # true v2 systemd netavark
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

- Revoking one paired client on a headless server came in Orca 1.4.288; on 1.4.286 the box can only forget a saved
  server (`environment rm`), and a desktop revoke is in the window.
- One edge for every box: it uses the machine layer of the sandbox policy, not a project's own layer.
- Inside a box, `lane-limits` reads the host's memory and core count, not the container's caps, and `lane-heavy`
  needs a systemd user manager that a box does not have.
