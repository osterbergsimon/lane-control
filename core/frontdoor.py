"""The one front door: `lane-control project|coordinator|lane|machine|ratchet ...` and the scripts each form runs (owner 2026-11-26,
lc-35h). A form only names a script and the arguments it puts first; every other argument goes through unchanged, so
the script decides everything as before. The old names keep working; run by hand in a terminal, each says its new form
once on stderr (`hint`), and nothing when the front door, another script or an automation runs it.

`lane-control coordinator ...` and `lane-control lane ...` (owner 2026-11-26, lc-wja: "commands to spawn new lanes,
especially coordinators") run lane-spawn, which has no old name.

`lane-control project extras ...`, `lane-control machine extras ...` and `lane-control lane prepare ...` (owner
2026-11-26, lc-7c6: "centralize and improve these things") run lane-extras, which has no old name either.
`lane-control project gate ...` and `lane-control project hook ...` (lc-76o: lifecycle hooks) run it too.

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

# (group, verb): (script in core/scripts/, the arguments it puts before the rest, usage, one line for the help)
ROUTES = {
    ("project", "setup"): ("project-setup", [], "[<repo>] [<host>]", "set one up (default: this folder)"),
    ("project", "check"): ("project-setup", ["--check"], "[<repo>] [<host>]", "what setup needs; changes nothing"),
    ("project", "refresh"): ("project-setup", ["--refresh"], "<repo> [<host>] [--dry-run]",
                             "settings.md, skill links again"),
    ("project", "show"): ("project-setup", ["--show"], "<repo> [<host>]", "print the project's settings"),
    ("project", "remove-host"): ("project-setup", ["--remove-host"], "<host>", "undo a box's desktop lanes"),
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
          "coordinator": "coordinators: start one (live check), restart it, or see whether it runs",
          "lane": "lanes: ask a project's coordinator for one, or list them", "machine": "this machine (or a box)",
          "lessons": "the lessons store, where this machine names one (LESSONS_STORE)",
          "budget": "the budget: each step now, the thresholds, the one way to set a ceiling",
          "ratchet": "the ratchet, unattended improvement (presence is lane-away)",
          "sandbox": "srt for every agent (lane-srt); with a lane: the old bwrap one"}
ALIASES = {"improve": "ratchet"}  # the name before the owner's rename (2026-11-26): works, and says the new one
OLD = ("project-setup", "project-pause", "machine-setup", "machine-check", "lane-improve")
# scripts only their forms run (lc-wja, lc-7c6, lc-3lm0, lc-vlt6): no old name to hint at (budget-state is run by
# scripts and personas by its own name, as always)
NEW = ("lane-spawn", "lane-extras", "lane-sandbox", "budget-state", "budget-ceiling", "lane-wait", "lane-lessons",
       "sandbox-policy", "lane-relay")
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
    ("project", "remove-host"): """Undoes a box's desktop lanes (direction 2): the box forgets this machine's Orca
environment, lane-tunnel@<host> here is stopped and removed, and it says where in Orca to revoke the
link. Runs project-setup --remove-host <host>.""",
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
SCREEN = {"project": ((("rest", "wake"), "<project>", "leave it alone; wake: undo"),),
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


def route(argv: list):
    """`<group> <verb> rest...` -> (script, arguments), or None when no form matches."""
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
        verb, first = "setup", []
        for i, x in enumerate(a):
            name, eq, val = x.partition("=")
            if name in MODES:
                verb = name[2:]
                if name == "--remove-host":  # its value stays right after it (review m2)
                    first = [val] if eq else a[i + 1:i + 2]
                    del a[i:i + (1 if eq else 2)]
                else:
                    del a[i]
                break
        return shlex.join(["lane-control", "project", verb, *first, *a])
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


def for_a_person(stream=None) -> bool:
    """True when a person runs this in a terminal: not under the front door or a script it started, and with a terminal
    on stderr (not an automation, a script reading the output, ssh without -t)."""
    return not os.environ.get(ENV) and (stream or sys.stderr).isatty()


def hint(old: str, argv: list, stream=None) -> None:
    """One line on stderr with the new form, only for a person (for_a_person), never for project-setup's own runs on a
    box. Never fails the command."""
    try:
        stream = stream or sys.stderr
        person = for_a_person(stream) and not (old == "project-setup" and any(x in INTERNAL for x in argv))
        os.environ[ENV] = "1"  # what this script starts is not a person
        if not person:
            return
        if old == "machine-check" and not argv:  # the automation's own check: it records what it finds
            text = ("this is the machine check automation's own check, and it records what it finds; to look by hand "
                    "without using that up: `lane-control machine report`")
        else:
            text = f"this is now `{new_form(old, argv)}` (the old name keeps working)"
        print(f"{old}: note: {text}", file=stream, flush=True)
    except Exception:  # a hint is never worth a failed command
        pass
