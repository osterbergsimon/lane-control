"""The one front door: `lane-control project|coordinator|lane|machine|ratchet ...` and the scripts each form runs (owner 2026-11-26,
lc-35h). A form only names a script and the arguments it puts first; every other argument goes through unchanged, so
the script decides everything as before. The old names keep working; run by hand in a terminal, each says its new form
once on stderr (`hint`), and nothing when the front door, another script or an automation runs it.

`lane-control coordinator ...` and `lane-control lane ...` (owner 2026-11-26, lc-wja: "commands to spawn new lanes,
especially coordinators") run lane-spawn, which has no old name.

`lane-control project extras ...`, `lane-control machine extras ...` and `lane-control lane prepare ...` (owner
2026-11-26, lc-7c6: "centralize and improve these things") run lane-extras, which has no old name either.
`lane-control project gate ...` and `lane-control project hook ...` (lc-76o: lifecycle hooks) run it too.

`lane-control box ...` (owner 2026-12-03, lc-a0jb.10: "it must be easy to use lane-control") runs project-setup with a
host: a project set up on an SSH host, driven from this machine's Orca. Its options (--tunnel-*, the pairing, --orca-*)
moved there from `lane-control project setup`, where they keep working and say the box form (BOX_FLAGS).
`lane-control project remove-host` is `lane-control box remove` now (FORM_ALIASES).

The commands only a person runs are one list, PERSON_ONLY: `lane-control person-only` prints it, docs/getting-started.md
holds it as its table (tests/test_content.py checks they match), and project-setup prints the ones a run needs together
(owner_block).

The ratchet is unattended improvement (owner 2026-11-26: "only moves forward"), the mode lane-improve switches; its
docs and its skill still call it away-improve mode in places. `lane-control improve ...` is kept as an alias.

Read by core/scripts/lane-control (the dispatch and its help) and by each old script (the hint)."""
import os
import shlex
import sys

ENV = "LANE_CONTROL_FRONT_DOOR"  # set for the script a form runs and for everything it starts: no hint there

PAUSE_VERBS = ("rest", "wake", "stop", "start", "status")
RATCHET_VERBS = ("on", "off", "drained", "status", "rest", "pr", "cycle")
WIDTH = 62  # the usage column of the help: with the text after it, a line fits in 100 columns
MODES = ("--check", "--refresh", "--show", "--remove-host")  # project-setup's flags that have a form of their own
# project-setup's options for a box (lane-control box setup): with one of them, or a host after the repo, an old
# project-setup or `lane-control project setup|check` is a box form, and says so
BOX_FLAGS = ("--host", "--no-desktop-lanes", "--pair-by-hand", "--no-machine-setup", "--orca-from", "--orca-bundle",
             "--orca-version", "--orca-port", "--tunnel-auth-sock", "--tunnel-ssh", "--tunnel-no-enable",
             "--tunnel-remote-port")
# project-setup's options that take a value, so its positionals (the repo, the host) can be told apart; the same set as
# its parser's (tests/test_front_door.py checks it)
SETUP_VALUE_FLAGS = frozenset({
    "--orchestrator", "--host", "--desktop-environment", "--remove-host", "--orca-from", "--orca-bundle",
    "--orca-version", "--tunnel-auth-sock", "--tunnel-ssh", "--tunnel-remote-port", "--orca-port", "--name", "--dest",
    "--coordinator", "--design-lead", "--reviewer", "--permission-mode", "--port", "--tiers", "--suggest-tiers",
    "--gateway", "--gateway-key-env", "--beads-repo", "--with", "--private", "--adapter", "--adapt-reviewer"})

# (group, verb): (script in core/scripts/, the arguments it puts before the rest, usage, one line for the help)
ROUTES = {
    ("project", "setup"): ("project-setup", [], "[<repo>]", "set one up (default: this folder)"),
    ("project", "check"): ("project-setup", ["--check"], "[<repo>]", "what setup needs; changes nothing"),
    ("project", "refresh"): ("project-setup", ["--refresh"], "<repo> [<host>] [--dry-run]",
                             "settings.md, skill links again"),
    ("project", "show"): ("project-setup", ["--show"], "<repo> [<host>]", "print the project's settings"),
    ("project", "rest"): ("project-pause", ["rest"], "<project>", "leave it alone; no agent stops"),
    ("project", "wake"): ("project-pause", ["wake"], "<project>", "undo rest"),
    ("project", "stop"): ("project-pause", ["stop"], "<project> [--wait S] [--no-handover]",
                          "rest; close its coordinator"),
    ("project", "start"): ("project-pause", ["start"], "<project>", "start its missing agents"),
    ("project", "status"): ("project-pause", ["status"], "<project>", "running, resting or paused"),
    ("project", "extras"): ("lane-extras", ["project"], "add|list|remove <project> ...",
                            "skills, MCP, personas, plugins"),
    ("project", "gate"): ("lane-extras", ["gate"], "<project> <PR> [--head <sha>]", "lifecycle gate: green or not"),
    ("project", "hook"): ("lane-extras", ["hook"], "<project> <event> [--pr N] ...", "run an event's hooks now"),
    ("box", "setup"): ("project-setup", ["--box"], "<repo> <host> [options]", "set a project up there"),
    ("box", "check"): ("project-setup", ["--box", "--check"], "<repo> <host>", "what box setup needs; reads only"),
    ("box", "remove"): ("project-setup", ["--box", "--remove-host"], "<host>", "undo its desktop lanes"),
    ("box", "container"): ("box-container", [], "up|pair|start|check|status|down <p>", "one rootless container per project"),
    ("coordinator", "start"): ("lane-spawn", ["coordinator", "start"], "<project>|machine [--force]",
                               "start it unless it runs"),
    ("coordinator", "restart"): ("lane-spawn", ["coordinator", "restart"], "<project> [--wait S]",
                                 "stop, start on its own ready reply"),
    ("coordinator", "status"): ("lane-spawn", ["coordinator", "status"], "<project>|machine",
                                "running, dead or cannot tell"),
    ("coordinator", "reread"): ("lane-spawn", ["coordinator", "reread"], "<project>|machine",
                                "tell it to reread its persona files"),
    ("lane", "new"): ("lane-spawn", ["lane", "new"], "<project> <issue> [--tier T] [--note N]",
                      "send its coordinator a request"),
    ("lane", "list"): ("lane-spawn", ["lane", "list"], "<project>", "lane, issue, PR, CI, idle time"),
    ("lane", "status"): ("lane-spawn", ["lane", "status"], "<project>", "each lane in full"),
    ("lane", "brief"): ("lane-spawn", ["lane", "brief"], "<file>", "invisible characters to U+XXXX"),
    ("lane", "wait"): ("lane-wait", [], "<dispatch|worktree> [--idle-min N]", "moving, waiting on CI or stalled"),
    ("lane", "prepare"): ("lane-extras", ["prepare"], "<project> <worktree> --role R",
                          "a lane's extras, before it starts"),
    ("lane", "started"): ("lane-sandbox", ["started"], "<worktree> --nonce N --dispatch D", "sandboxed, or stopped"),
    ("lane", "approve-ci"): ("lane-sandbox", ["approve-ci"], "<lane> <sha>", "a person: let a CI change through"),
    ("machine", "setup"): ("machine-setup", [], "[--host <host>] [--check]", "set it up once; --check reads only"),
    ("machine", "refresh"): ("machine-setup", ["--refresh"], "[--folder <dir>] [--dry-run]",
                             "persona; adopts its automations"),
    ("machine", "report"): ("machine-check", ["--peek"], "[--last]", "budget, memory, runners; read only"),
    ("machine", "extras"): ("lane-extras", ["machine"], "add|list|remove ...", "extras for every project here"),
    ("sandbox", "selftest"): ("lane-sandbox", ["selftest"], "", "the adversarial suite; a skip fails"),
    ("sandbox", "inspect"): ("lane-sandbox", ["inspect"], "<lane>", "its clone: dirty, unpushed"),
    ("sandbox", "close"): ("lane-sandbox", ["close"], "<lane> [--discard|--done]", "end a sandboxed lane"),
    ("sandbox", "check"): ("lane-sandbox", ["check"], "[<lane> --sha S -- <cmd>]",
                           "srt readiness; a lane: rerun check"),
    ("sandbox", "allow"): ("sandbox-policy", ["allow"], "<item> [--write] [--project p]",
                           "agents may reach it (srt)"),
    ("sandbox", "deny"): ("sandbox-policy", ["deny"], "<item> [--write] [--project p]",
                          "deny beats allow (srt)"),
    ("sandbox", "blocked"): ("sandbox-policy", ["blocked"], "[--project p]", "what srt refused: allow lines"),
    ("sandbox", "off"): ("sandbox-policy", ["off"], "[--project p]", "the owner's opt-out (a person)"),
    ("sandbox", "on"): ("sandbox-policy", ["on"], "[--project p]", "undo off"),
    ("sandbox", "show"): ("sandbox-policy", ["show"], "[--project p] [--json]", "the srt policy in force"),
    ("sandbox", "mask"): ("sandbox-policy", ["mask"], "on|off", "logins as srt's sentinels"),
    ("sandbox", "walk"): ("sandbox-policy", ["walk"], "<seconds>|default [--project p]", "a start's look for repos"),
    ("sandbox", "mcp"): ("sandbox-policy", ["mcp"], "allow|deny|drop <name> [--project p]",
                         "an MCP server (allow: a person)"),
    ("sandbox", "relay"): ("lane-relay", [], "[stop|status]", "relays sandboxed agents' Orca verbs"),
    ("lessons", "search"): ("lane-lessons", ["search"], "<words...>", "notes in the lessons store"),
    ("lessons", "read"): ("lane-lessons", ["read"], "<path>", "one note a search found"),
    ("lessons", "add"): ("lane-lessons", ["add"], "--topic F --title T ...", "a coordinator: one new note"),
    ("budget", "state"): ("budget-state", [], "[--project <name>]", "each budget's step now"),
    ("budget", "steps"): ("budget-state", ["--steps"], "[--project <name>]", "the thresholds the margins give"),
    ("budget", "ceiling"): ("budget-ceiling", [], "<pct> [--project P] [--note T]", "only on the owner's word"),
    ("ratchet", "on"): ("lane-improve", ["on"], "[--hours N] [--project <name>]...", "only on the owner's word"),
    ("ratchet", "off"): ("lane-improve", ["off"], "", "end it; what runs drains"),
    ("ratchet", "status"): ("lane-improve", ["status"], "[--json]", "off, on or draining, per project"),
    ("ratchet", "drained"): ("lane-improve", ["drained"], "<project>... | --all", "a wrap-up is done"),
    ("ratchet", "rest"): ("lane-improve", ["rest"], "<project>", "nothing left within the limits"),
    ("ratchet", "pr"): ("lane-improve", ["pr"], "<project> [--summary-file <f>]", "the draft summary PR"),
    ("ratchet", "cycle"): ("lane-improve", ["cycle"], "<project> [options]", "a cycle's recorded state"),
}

GROUPS = {"project": "a project and its coordinator",
          "box": "a box: a project on an SSH host, driven from this machine's Orca",
          "coordinator": "coordinators: start one (live check), restart it, or see whether it runs",
          "lane": "lanes: ask a project's coordinator for one, or list them", "machine": "this machine (or a box)",
          "lessons": "the lessons store, where this machine names one (LESSONS_STORE)",
          "budget": "the budget: each step now, the thresholds, the one way to set a ceiling",
          "ratchet": "the ratchet, unattended improvement (presence is lane-away)",
          "sandbox": "srt for every agent (lane-srt); with a lane: the old bwrap one"}
ALIASES = {"improve": "ratchet"}  # the name before the owner's rename (2026-11-26): works, and says the new one
FORM_ALIASES = {("project", "remove-host"): ("box", "remove")}  # an old form: works, and says the new one (lc-a0jb.10)
OLD = ("project-setup", "project-pause", "machine-setup", "machine-check", "lane-improve")
# scripts only their forms run (lc-wja, lc-7c6, lc-3lm0, lc-vlt6): no old name to hint at (budget-state is run by
# scripts and personas by its own name, as always)
NEW = ("lane-spawn", "lane-extras", "lane-sandbox", "budget-state", "budget-ceiling", "lane-wait", "lane-lessons",
       "sandbox-policy", "lane-relay", "box-container")
INTERNAL = ("--via-host", "--box-pairing")  # project-setup run by another project-setup: never a person

# `<verb> --help` for the forms whose script has no help of its own for that verb (review M1); the others pass it on.
# <project> is the project's folder or its name; lane-control project --help lists the other verbs.
VERB_HELP = {
    ("project", "rest"): """Leaves the project alone for a while: the night manager skips it, and no agent stops.
Refuses, naming them, while a lane or reviewer runs. Runs project-pause rest <project>.""",
    ("project", "wake"): """Undoes rest: the project gets check-ins again. Runs project-pause wake <project>.""",
    ("project", "stop"): """Rests the project and closes its coordinator, after asking the session for its handover
and waiting for it. Refuses, naming them, while a lane or reviewer runs. Runs project-pause stop.

  --wait SECONDS   how long to wait for the handover (default 600)
  --no-handover    close the terminals without asking for one""",
    ("project", "start"): """Starts the project's missing standing agents, each resuming its recorded session.
Runs project-pause start <project>.

  --force   start it although the live check cannot tell (asks once; a person at a terminal only)
  --yes     with --force: do not ask""",
    ("project", "status"): """Says whether its coordinator runs, rests or is paused, and what else runs.
Runs project-pause status <project>.""",
    ("box", "remove"): """Undoes a box's desktop lanes (direction 2): the box forgets this machine's Orca
environment, lane-tunnel@<host> here is stopped and removed, and it says where in Orca to revoke the
link. Runs project-setup --remove-host <host>. (lane-control project remove-host is its old name.)""",
    ("budget", "state"): """Each metered budget's step now, from its usage feed and ceiling (`lane-control budget` alone does
the same). --project <name> reads that project's own ceiling; --mark also writes the budget-stopped marker.
Runs budget-state.""",
    ("budget", "steps"): """The thresholds, not the readings: each metered budget's ceiling, the machine's margins (its
config's PRESSURE_MARGIN, STEP_NO_NEW, STEP_WIP_STOP, STEP_STOP_ALL; default 15/7/4/2) and the weekly percent
each step starts at. Needs no usage feed. Runs budget-state --steps.""",
    ("budget", "ceiling"): """Sets the weekly ceiling in the ceiling file budget-state reads (the config's
BUDGET_CEILING=file:<path>), keeps its other fields, notes the change dated, and prints budget-state after.
Run it only on the owner's own word, typed in your terminal. Runs budget-ceiling.

  <pct>             a whole number, 1 to 100
  --project <name>  that project's own ceiling, not the budget's
  --note <text>     why, for the file's dated note
  --budget <name>   which budget, when the config names more than one ceiling file""",
    ("sandbox", "check"): """With no lane: srt readiness, read only (SRT-2, docs/sandbox.md): bwrap, socat and rg on
PATH, user namespaces, the pinned srt, a real srt launch and the srt probe suite; it prints what to do
for each step that is not ready, and turns nothing on. Runs sandbox-probe check [--json] [--log FILE].
Exit 0 ready, 1 not ready.

With a lane (the OpenCode lane sandbox): reruns a check command in that lane's sandbox at a sha.
Runs lane-sandbox check <lane> --sha <sha> -- <command>.""",
    ("machine", "report"): """What the machine check automation would find now (budget steps, memory, runners, a
coordinator Orca cannot find), read only: nothing is recorded, so the automation still finds those
changes and passes them on to the machine coordinator. Runs machine-check --peek.
Exit 0 when something changed, 1 when nothing did.

  --last   what the automation's last check found and passed on (machine-check --last)""",
}


# The top help screen stays one screen (62 lines): these verbs share a line there; `lane-control <group> --help`
# lists each one (SRT-3 r1 n1).
SCREEN = {"lane": ((("list", "status"), "<project>", "lane, PR, CI, idle; status: in full"),),
          "project": ((("rest", "wake"), "<project>", "leave it alone; wake: undo"),
                      (("start", "status"), "<project>", "start missing agents; status: say"),),
          "box": ((("setup", "check"), "<repo> <host> [options]", "set one up there; check: read only"),
                  (("remove", "container"), "<host> | <verb> <p>", "undo; container: --help")),
          "lessons": ((("search", "read"), "<words...>|<path>", "notes in the store; one note"),),
          "budget": ((("state", "steps"), "[--project <name>]", "each step now; the thresholds"),),
          "sandbox": ((("selftest", "inspect", "close"), "[<lane>]", "the bwrap lanes: suite, clone, end"),
                      (("allow", "deny"), "<item> [--write] [--project p]", "srt: deny wins"),
                      (("blocked", "show", "off", "on", "mask", "walk", "mcp", "relay"), "...",
                       "srt: refused, policy, opt-out"))}


def screen_rows(group: str) -> list:
    """(usage, line) for the top help screen: a route alone, or verbs that share a line (SCREEN)."""
    rows, done = [], set()
    merged = {v: m for m in SCREEN.get(group, ()) for v in m[0]}
    for (g, v), (_, _, _, line) in ROUTES.items():
        if g != group or v in done:
            continue
        if v in merged:
            verbs, args, what = merged[v]
            done.update(verbs)
            rows.append((f"lane-control {g} {'|'.join(verbs)} {args}".rstrip(), what))
        else:
            rows.append((usage(g, v), line))
    return rows


def canonical(group: str) -> str:
    return ALIASES.get(group, group)


def form_alias(argv: list):
    """The new form of an old form (FORM_ALIASES) as `lane-control <group> <verb>`, or None."""
    new = FORM_ALIASES.get((canonical(argv[0]), argv[1])) if len(argv) > 1 else None
    return shlex.join(["lane-control", *new]) if new else None


def route(argv: list):
    """`<group> <verb> rest...` -> (script, arguments), or None when no form matches."""
    if len(argv) > 1 and (canonical(argv[0]), argv[1]) in FORM_ALIASES:
        argv = [*FORM_ALIASES[(canonical(argv[0]), argv[1])], *argv[2:]]
    if len(argv) < 2 or (canonical(argv[0]), argv[1]) not in ROUTES:
        return None
    script, first = ROUTES[(canonical(argv[0]), argv[1])][:2]
    rest = argv[2:]
    if (canonical(argv[0]), argv[1]) == ("sandbox", "check") and (rest[:1] == [] or (
            rest[0].startswith("-") and "--sha" not in rest and "--" not in rest)):
        return "sandbox-probe", ["check", *rest]  # no lane: srt readiness (SRT-2); a lane: the bwrap sandbox's check
    if script == "machine-check" and rest == ["--last"]:
        return script, rest  # what the last check found: --last alone (machine-check takes one of the two)
    return script, [*first, *rest]


def shared_first(group: str) -> list:
    """The first arguments every form of the group puts first (lane-spawn's group word; none for the ratchet)."""
    firsts = [first for (g, _), (_, first, *_) in ROUTES.items() if g == group]
    out = []
    for words in zip(*firsts):
        if len(set(words)) != 1:
            break
        out.append(words[0])
    return out


def usage(group: str, verb: str) -> str:
    return f"lane-control {group} {verb} {ROUTES[(group, verb)][2]}".rstrip()


def verb_help(argv: list):
    """The front door's own help text for `<group> <verb> ... --help`, or None to pass --help to the script."""
    key = (canonical(argv[0]), argv[1]) if len(argv) > 1 else None
    key = FORM_ALIASES.get(key, key)
    if key not in VERB_HELP or not any(x in ("-h", "--help") for x in argv[2:]):
        return None
    return f"usage: {usage(*key)}\n\n{VERB_HELP[key]}"


def group_help(group: str) -> str:
    group = canonical(group)
    out = [f"lane-control {group}: {GROUPS[group]}"]
    for (g, v), (script, first, _, what) in ROUTES.items():
        if g == group:
            out.append(f"  {usage(g, v):<{WIDTH}} {what}")
            out.append(f"      runs {' '.join([script, *first])} with the rest of the arguments")
    out.append(f"lane-control {group} <verb> --help: that verb's options.")
    return "\n".join(out)


def new_form(old: str, argv: list) -> str:
    """The front-door form of `old argv`: the same script, the same arguments (machine-check alone: its read-only
    form, since the automation's own check records what it finds)."""
    a = list(argv)
    if old == "project-setup":
        group, verb, first = "project", "setup", []
        box = "--box" in a
        a = [x for x in a if x != "--box"]
        for i, x in enumerate(a):
            name, eq, val = x.partition("=")
            if name in MODES:
                verb = name[2:]
                if name == "--remove-host":  # its value stays right after it (review m2)
                    group, verb = "box", "remove"
                    first = [val] if eq else a[i + 1:i + 2]
                    del a[i:i + (1 if eq else 2)]
                else:
                    del a[i]
                break
        if verb in ("setup", "check") and (box or for_a_box(a)):
            group = "box"
        return shlex.join(["lane-control", group, verb, *first, *a])
    if old == "project-pause":
        return shlex.join(["lane-control", "project", *a]) if a[:1] and a[0] in PAUSE_VERBS else \
            "lane-control project rest|wake|stop|start|status <project>"
    if old == "machine-setup":
        return shlex.join(["lane-control", "machine", "setup", *a])
    if old == "machine-check":
        return shlex.join(["lane-control", "machine", "report", *a])
    if old == "lane-improve":
        return shlex.join(["lane-control", "ratchet", *a]) if a[:1] and a[0] in RATCHET_VERBS else \
            "lane-control ratchet " + "|".join(RATCHET_VERBS)
    raise KeyError(old)


def for_a_box(argv: list) -> bool:
    """project-setup's arguments name a box: a host, after the repo or as --host. A box option (BOX_FLAGS) alone names
    none: without a host project-setup sets the project up here (review m5), and says the option does nothing."""
    positionals, i = 0, 0
    while i < len(argv):
        x = argv[i]
        name = x.split("=", 1)[0]
        if name == "--host":
            return True
        if x.startswith("-"):
            i += 2 if name in SETUP_VALUE_FLAGS and "=" not in x else 1
            continue
        positionals += 1
        i += 1
    return positionals >= 2


def box_note(argv: list) -> str:
    """The one line an old box form says (lane-control project setup|check with a host, --remove-host without box)."""
    return f"project-setup: note: this is `{new_form('project-setup', argv)}` now; this form keeps working"


def for_a_person(stream=None) -> bool:
    """True when a person runs this in a terminal: not under the front door or a script it started, and with a terminal
    on stderr (not an automation, a script reading the output, ssh without -t)."""
    return not os.environ.get(ENV) and (stream or sys.stderr).isatty()


def hint(old: str, argv: list, stream=None) -> None:
    """One line on stderr with the new form, only for a person (for_a_person), never for project-setup's own runs on a
    box. Never fails the command. True when it said it."""
    try:
        stream = stream or sys.stderr
        person = for_a_person(stream) and not (old == "project-setup" and any(x in INTERNAL for x in argv))
        os.environ[ENV] = "1"  # what this script starts is not a person
        if not person:
            return False
        if old == "machine-check" and not argv:  # the automation's own check: it records what it finds
            text = ("this is the machine check automation's own check, and it records what it finds; to look by hand "
                    "without using that up: `lane-control machine report`")
        else:
            text = f"this is now `{new_form(old, argv)}` (the old name keeps working)"
        print(f"{old}: note: {text}", file=stream, flush=True)
        return True
    except Exception:  # a hint is never worth a failed command
        pass
    return False


# The commands only a person runs (EASE-1, lc-85bq, lc-a0jb.10): the one list. `lane-control person-only` prints it,
# docs/getting-started.md "Commands only you run" holds it as its table (tests/test_content.py checks they match), and
# project-setup prints the ones a run needs together (owner_block). (the commands of one row, why it is yours)
PERSON_ONLY = (
    (("lane-control project setup [<repo>]",),
     "asks you: the remote, beads, Claude's folder question, the commit of the adapted files, the push. It does not "
     "refuse an agent session, so agents print it for you and never run it"),
    (("lane-control box setup <repo> <host>",),
     "asks you what project setup asks, and whether this machine's Orca may pair with the box; like project setup, "
     "agents print it for you"),
    (("lane-control box container up|pair|start|check|status|down <project>",),
     "runs Podman, which works only outside an agent sandbox, and never hands an agent its socket (that would let it "
     "mount your home); it refuses an agent session"),
    (("lane-control box container runner install|uninstall",),
     "the trial runner: once installed, a request the coordinator writes (`runner request`) runs a fixed plan of the "
     "verbs above for two scratch boxes, from a pushed branch head, as you, with Podman; it refuses an agent session"),
    (("lane-control machine setup",),
     "asks you for the machine coordinator's model and Claude's folder question; like project setup, agents print it "
     "for you"),
    (("lane-control project extras add|remove ...", "lane-control machine extras add|remove ..."),
     "refuses an agent; then restart each coordinator, since a coordinator reads its extras when it starts"),
    (("lane-control coordinator restart <project>",),
     "refuses an agent, in one line naming this command; asks the coordinator to stop, then starts it again. A changed "
     "persona needs none: `lane-control coordinator reread <project>`"),
    (("lane-control coordinator start <project> --force",),
     "refuses an agent; only when the live check cannot tell, and asks you once"),
    (("lane-control lane new <project> <issue>",), "refuses an agent; the coordinator confirms with you"),
    (("lane-control lane approve-ci <lane> <sha>",), "lets a sandboxed lane's CI change through"),
    (("lane-control project gate|hook ... --skip-hook <name> --reason <why>",),
     "refuses an agent; skips one failing hook once, recorded with the reason"),
    (("lane-control sandbox off", "lane-control sandbox mask off", "lane-control sandbox allow <private address>",
      "lane-control sandbox mcp allow <name>", "lane-control sandbox mcp drop <a denied name>"),
     "refuses an agent (it is typed in your terminal): each widens what sandboxed agents reach (the opt-out from srt, "
     "the mask, a private address, an MCP server, a deny taken away)"),
    (("lane-control budget ceiling <pct>",), "only on your word"),
    (("lane-control ratchet on",), "only on your word"),
)
PERSON_ONLY_HEAD = ("Some commands refuse an agent session or ask you yes or no, so they need your own terminal (in Orca, "
                    "a terminal tab). Agents print them for you to paste; never run them for you.")


def person_only_markdown() -> str:
    """PERSON_ONLY as docs/getting-started.md's table."""
    rows = ["| Command | Why it is yours |", "|---|---|"]
    for cmds, why in PERSON_ONLY:
        rows.append("| " + ", ".join("`" + c.replace("|", "\\|") + "`" for c in cmds) + f" | {why} |")
    return "\n".join(rows)


def person_only_text() -> str:
    """PERSON_ONLY for a terminal: each command, then why it is yours, within 100 columns."""
    import textwrap
    out = ["Commands only you run", *textwrap.wrap(PERSON_ONLY_HEAD, 100), ""]
    for cmds, why in PERSON_ONLY:
        out += [f"  {c}" for c in cmds]
        out += textwrap.wrap(why, 100, initial_indent="      ", subsequent_indent="      ")
    out += ["", "Each is in docs/getting-started.md, \"Commands only you run\"."]
    return "\n".join(out)


def owner_block(lines: list) -> str:
    """The commands a run needs from the person, together, ready to paste; "" for none."""
    lines = list(dict.fromkeys(lines))
    if not lines:
        return ""
    return "\n".join(["commands only you run: paste them in your own terminal (an agent prints them, never runs them; "
                      "lane-control person-only lists them all)", *(f"  {ln}" for ln in lines)])
