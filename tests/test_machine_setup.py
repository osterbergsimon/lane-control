"""Machine setup for native Orca (plan phase 4; spec section 8): lane-away, night-precheck, lane-sweep, ci-presence,
budget-state, machine-check and machine-setup. Every outside tool is a stub on a temp PATH and HOME is a temp dir: no
test reaches the live machine, Orca's automations or a real systemd."""
import testhome  # noqa: F401,I001  first: temp HOME and XDG_*, and the watch on the real ones
import fcntl
import json
import os
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "core" / "scripts"
sys.path.insert(0, str(ROOT / "core"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import harnesses  # noqa: E402
from stubs.orca_rows import automation  # noqa: E402

MEMINFO_46G = "MemTotal:       48234496 kB\nMemAvailable:   30000000 kB\nSwapTotal: 0 kB\nSwapFree: 0 kB\n"


def write_exec(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text).lstrip())
    path.chmod(0o755)


def age(path: Path, minutes: float):
    t = time.time() - minutes * 60
    os.utime(path, (t, t))


GH_STUB = """
#!/usr/bin/env python3
# gh stand-in: answers `gh api repos/<r>/actions/runners`, `gh pr list --head <b> --state <s>` and
# `gh api repos/{owner}/{repo}/commits/<sha>/pulls` from $GH_STUB_STATE.
import json, os, sys
a = sys.argv[1:]
with open(os.environ["GH_STUB_LOG"], "a") as f:
    f.write(" ".join(a) + "\\n")
state = json.load(open(os.environ["GH_STUB_STATE"])) if os.path.exists(os.environ["GH_STUB_STATE"]) else {}
def opt(n, d=None):
    return a[a.index(n) + 1] if n in a else d
if a[:1] == ["api"] and "/commits/" in a[1]:
    sha = a[1].split("/commits/")[1].split("/")[0]
    if state.get("offline"):
        print("error connecting to api.github.com", file=sys.stderr); sys.exit(1)
    if sha in state.get("unknown_commits", []):  # as gh 2.102 says it for a commit GitHub does not have
        print(json.dumps({"message": "No commit found for SHA: " + sha, "status": "422"}))
        print("gh: No commit found for SHA: %s (HTTP 422)" % sha, file=sys.stderr); sys.exit(1)
    print(json.dumps(state.get("commit_prs", {}).get(sha, []))); sys.exit(0)
if a[:1] == ["api"]:
    repo = a[1].split("/actions/")[0].removeprefix("repos/")
    if repo not in state.get("runners", {}):
        print("HTTP 404: Not Found", file=sys.stderr); sys.exit(1)
    print(json.dumps({"total_count": len(state["runners"][repo]), "runners": state["runners"][repo]})); sys.exit(0)
if a[:2] == ["pr", "list"]:
    mk = state.get("make_agent")
    if mk and not os.path.exists(mk["dir"]):
        os.makedirs(mk["dir"]); open(os.path.join(mk["dir"], "cmdline"), "wb").write(b"claude\\0")
        os.symlink(mk["cwd"], os.path.join(mk["dir"], "cwd"))
    if state.get("list_offline"):
        print("error connecting to api.github.com", file=sys.stderr); sys.exit(1)
    want = opt("--state", "open")
    rows = [p for p in state.get("prs", []) if p["head"] == opt("--head") and want in ("all", p["state"])]
    print(json.dumps([{"number": p["number"], "headRefOid": p["headRefOid"], "url": "u", "state": p["state"].upper()}
                      for p in sorted(rows, key=lambda p: -p["number"])][:int(opt("--limit", "30"))])); sys.exit(0)
print("gh stub: not modelled: " + " ".join(a), file=sys.stderr); sys.exit(1)
"""

ORCA_STUB = """
#!/usr/bin/env python3
# orca-ide stand-in: answers from $ORCA_STUB_STATE (JSON) and logs every call, one argv per line as JSON, to
# $ORCA_STUB_LOG. Only the calls the machine scripts make are modelled.
import json, os, sys
a = sys.argv[1:]
with open(os.environ["ORCA_STUB_LOG"], "a") as f:
    f.write(json.dumps(a) + "\\n")
sp = os.environ["ORCA_STUB_STATE"]
state = json.load(open(sp)) if os.path.exists(sp) else {}
for k in ("worktrees", "terminals", "automations", "repos"):
    state.setdefault(k, [])
def opt(n, d=None):
    return a[a.index(n) + 1] if n in a else d
def out(result, code=0):
    json.dump(state, open(sp, "w"))
    print(json.dumps({"ok": code == 0, "result": result})); sys.exit(code)
if state.get("down"):
    print(json.dumps({"ok": False, "error": {"message": "runtime not reachable"}})); sys.exit(1)
cmd = " ".join(a[:2])
if cmd == "worktree list": out({"worktrees": state["worktrees"]})
if cmd == "terminal list":
    out({"terminals": state["terminals"], "totalCount": len(state["terminals"]), "truncated": bool(state.get("truncated"))})
if cmd == "terminal close": out({"closed": opt("--terminal")})
if cmd == "worktree rm":
    if state.get("rm_fails"): out({}, 1)
    out({"removed": opt("--worktree")})
if cmd == "terminal create":
    t = {"handle": "term_%d" % (len(state["terminals"]) + 1), "title": opt("--title"),
         "worktreePath": opt("--worktree", "").split(":", 1)[-1], "connected": True, "lastOutputAt": 0}
    state["terminals"].append(t); out({"terminal": t})
if cmd == "automations list": out({"automations": state["automations"]})
if cmd == "automations create":
    if opt("--provider") in state.get("unknown_providers", []):  # Orca checks it before anything is sent
        print(json.dumps({"ok": False, "error": {"message": "Unknown provider: " + opt("--provider")}})); sys.exit(1)
    x = {"id": "auto-%d" % (len(state["automations"]) + 1), "name": opt("--name"), "prompt": opt("--prompt"),
         "agentId": opt("--provider"),  # as Orca 1.4.268 stores it, extraAgentArgs only when there are any
         "rrule": opt("--trigger"),  # Orca keeps a cron as given
         "precheck": {"command": opt("--precheck"), "timeoutSeconds": int(opt("--precheck-timeout", "60"))}}
    w = opt("--workspace", "")
    if w.startswith("path:"):  # where Orca 1.4.286 says an automation runs (tests/stubs/orca_rows.py)
        x["runContext"] = {"kind": "workspace-run", "path": w[5:]}; x["workspaceId"] = "repo-1::" + w[5:]
    for v in a:
        if v.startswith("--extra-agent-args="): x["extraAgentArgs"] = v.split("=", 1)[1]
    state["automations"].append(x); out({"automation": x})
if cmd == "automations edit":
    x = [x for x in state["automations"] if x["id"] == a[2]][0]
    if "--prompt" in a: x["prompt"] = opt("--prompt")
    if "--enabled" in a: x["enabled"] = True
    if "--trigger" in a: x["rrule"] = opt("--trigger")
    if "--precheck" in a: x["precheck"] = {"command": opt("--precheck"), "timeoutSeconds": int(opt("--precheck-timeout", "60"))}
    for v in a:
        if v.startswith("--extra-agent-args="): x["extraAgentArgs"] = v.split("=", 1)[1]
    out({"automation": x})
if cmd == "workspace cleanup":  # the preview only: `run` removes worktrees and is never modelled
    if a[2:3] != ["preview"] or "cleanup_rows" not in state: print("orca stub: not modelled", file=sys.stderr); sys.exit(1)
    out({"evaluatedAt": 1, "rows": state["cleanup_rows"]})
if cmd == "status --json": out({"runtime": {"appVersion": state.get("app_version", "1.4.286")}})
if cmd == "orchestration worker-list":  # Orca's rows, newest first, paged by --cursor
    if state.get("workers_fail"): out({}, 1)
    size = state.get("worker_page", 100)
    start = int(opt("--cursor", "0"))
    rows = state.get("workers", [])
    out({"workers": rows[start:start + size], "nextCursor": str(start + size) if start + size < len(rows) else None,
         "scope": {"source": state.get("worker_scope", "all")}})
if cmd == "repo list": out({"repos": state["repos"]})
if cmd == "repo add":
    r = {"id": "repo-%d" % (len(state["repos"]) + 1), "path": opt("--path"), "kind": opt("--kind", "git")}
    state["repos"].append(r); out({"repo": r})
print("orca stub: not modelled: " + " ".join(a), file=sys.stderr); sys.exit(1)
"""

SYSTEMCTL_STUB = """
#!/usr/bin/env python3
# systemctl stand-in (--user only): logs argv as JSON lines to $SYSTEMCTL_LOG; `show` answers from $SYSTEMCTL_STATE.
import json, os, sys
a = sys.argv[1:]
with open(os.environ["SYSTEMCTL_LOG"], "a") as f:
    f.write(json.dumps(a) + "\\n")
sp = os.environ["SYSTEMCTL_STATE"]
state = json.load(open(sp)) if os.path.exists(sp) else {}
if state.get("down") or a[:1] != ["--user"]:
    print("Failed to connect to bus: No medium found", file=sys.stderr); sys.exit(1)
if a[1:2] == ["show"]:
    s = {"CPUQuotaPerSecUSec": "infinity", "MemoryMax": "infinity", "LoadState": "not-found",
         **state.get("slices", {}).get(a[2], {})}
    props = [a[i + 1] for i, x in enumerate(a) if x == "-p"]
    print("\\n".join(s.get(k, "") for k in props)); sys.exit(0)
sys.exit(0)
"""

TRANSCRIPT_SID = "11111111-2222-3333-4444-555555555555"
OPENCODE_SCHEMA = ("CREATE TABLE session_v2 (id TEXT PRIMARY KEY, parent_id TEXT, directory TEXT NOT NULL,"
                   " time_updated INTEGER NOT NULL);"
                   "CREATE TABLE session_message (id TEXT PRIMARY KEY, session_id TEXT NOT NULL,"
                   " time_updated INTEGER NOT NULL);")

PLAYBOOK = """
declare -A BUDGET_USAGE=( [main]="cat {feed}" [cheap]="" )
declare -A BUDGET_RESET=( )
declare -A BUDGET_CEILING=( [main]={ceiling} )
DEFAULT_CEILING=40
TIERS="swift standard"
declare -A TIER_ENGINE=( [swift]=none [standard]=claude )
declare -A TIER_BUDGET=( [swift]=cheap [standard]=main )
STEP_NO_NEW=7
STEP_WIP_STOP=4
STEP_STOP_ALL=2
PRESSURE_MARGIN=15
WINDOW_STOP_PCT=98
{extra}
"""


class MachineTest(unittest.TestCase):
    """A temp HOME, a stub bin first on PATH, a fake /proc and a fixed hour (LANE_HOUR)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="machine-setup-"))
        self.addCleanup(subprocess.run, f'chmod -R u+rwx "{self.tmp}"; rm -rf "{self.tmp}"', shell=True)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.proc = self.tmp / "proc"
        self.proc.mkdir()
        (self.proc / "meminfo").write_text(MEMINFO_46G)
        self.conf_dir = self.home / ".config" / "lane-control"
        self.conf_dir.mkdir(parents=True)
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("LANE_", "XDG_", "CLAUDE_CONFIG", "GITHUB_ACTIONS", "PLAYBOOK", "ORCA_",
                                         "ANTHROPIC_", "OPENCODE_"))}
        self.env.update(testhome.env_for(self.home), PATH=f"{self.bin}:{os.environ['PATH']}",
                        LANE_PROC_DIR=str(self.proc), LANE_STATE_DIR=str(self.tmp / "slots"), LANE_HOUR="12", PYTHONDONTWRITEBYTECODE="1",
                        LANE_CONTROL_SWITCH="1")  # INST-1 M1

    def run_script(self, name, *args, env=None, input=None):
        e = dict(self.env, **(env or {}))
        return subprocess.run([str(SCRIPTS / name), *map(str, args)], env=e, capture_output=True, text=True,
                              input=input, timeout=60)

    def machine_conf(self, text: str) -> Path:
        p = self.conf_dir / "machine.conf"
        p.write_text(textwrap.dedent(text).lstrip())
        return p

    def lane_limits(self, *names, env=None):
        """The values lane-limits.sh computes in this test's environment."""
        e = dict(self.env, **(env or {}))
        echo = "; ".join(f'printf "%s\\n" "${{{n}-}}"' for n in names)
        out = subprocess.run(["bash", "-c", f'. "{SCRIPTS}/lane-limits.sh"; {echo}'], env=e, capture_output=True,
                             text=True, check=True).stdout.splitlines()
        return dict(zip(names, out))

    def gh(self, state: dict):
        write_exec(self.bin / "gh", GH_STUB)
        self.env.update(GH_STUB_STATE=str(self.tmp / "gh.json"), GH_STUB_LOG=str(self.tmp / "gh.log"))
        (self.tmp / "gh.json").write_text(json.dumps(state))

    def record_session(self, checkout: Path, harness: str, sid: str, role: str = "coordinator"):
        """What the persona hook or plugin writes for a session started with the markers."""
        from unittest import mock
        with mock.patch.dict(os.environ, testhome.env_for(self.home)):
            rec = harnesses.session_record(checkout, role, harness)
        rec.parent.mkdir(parents=True, exist_ok=True)
        rec.write_text(sid + "\n")

    def claude_coordinator(self, name: str, idle_min: float, marked: bool = True) -> Path:
        checkout = self.home / "code" / name
        checkout.mkdir(parents=True)
        d = self.home / ".claude" / "projects" / harnesses.encode_path(checkout.resolve())
        d.mkdir(parents=True)
        f = d / f"{TRANSCRIPT_SID}.jsonl"
        f.write_text("{}\n")
        age(f, idle_min)
        if marked:
            self.record_session(checkout, "claude", TRANSCRIPT_SID)
        return checkout

    def opencode_coordinator(self, name: str, idle_min: float) -> Path:
        checkout = self.home / "code" / name
        checkout.mkdir(parents=True)
        db = self.home / ".local" / "share" / "opencode" / "opencode.db"
        db.parent.mkdir(parents=True, exist_ok=True)
        c = sqlite3.connect(db)
        c.executescript(OPENCODE_SCHEMA)
        ms = int((time.time() - idle_min * 60) * 1000)
        c.execute("INSERT INTO session_v2 VALUES (?, ?, ?, ?)", ("ses_oc1", None, str(checkout), ms))
        c.commit()
        c.close()
        self.record_session(checkout, "opencode", "ses_oc1")
        return checkout


    def orca(self, state: dict = None):
        write_exec(self.bin / "orca-ide", ORCA_STUB)
        self.env.update(ORCA_STUB_STATE=str(self.tmp / "orca.json"), ORCA_STUB_LOG=str(self.tmp / "orca.log"))
        (self.tmp / "orca.json").write_text(json.dumps(state or {}))

    def orca_calls(self) -> list:
        f = self.tmp / "orca.log"
        calls = [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []
        return [[a for a in c if a != "--json"] for c in calls]


    def systemctl(self, state: dict = None):
        write_exec(self.bin / "systemctl", SYSTEMCTL_STUB)
        self.env.update(SYSTEMCTL_STATE=str(self.tmp / "systemctl.json"), SYSTEMCTL_LOG=str(self.tmp / "systemctl.log"))
        (self.tmp / "systemctl.json").write_text(json.dumps(state or {}))

    def systemctl_calls(self) -> list:
        f = self.tmp / "systemctl.log"
        return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []

    def playbook(self, weekly, window, ceiling=93, extra=""):
        feed = self.tmp / "feed"
        if weekly is None:
            feed.unlink(missing_ok=True)
        else:
            feed.write_text(f"{weekly} {window}\n")
        conf = self.tmp / "playbook.conf.sh"
        conf.write_text(PLAYBOOK.format(feed=feed, ceiling=ceiling, extra=extra))
        self.env["PLAYBOOK_CONFIG"] = str(conf)

    def marker(self) -> Path:
        return self.conf_dir / "budget-stopped"


BudgetTest = MachineTest


# --- Task 4.1: lane-away and the night hours -----------------------------------------------------------------------

class LaneAwayTests(MachineTest):
    def away(self) -> Path:
        return self.conf_dir / "away"

    def test_on_writes_away_file(self):
        r = self.run_script("lane-away", "on")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(self.away().is_file())
        s = self.run_script("lane-away", "status")
        self.assertEqual(s.returncode, 0, s.stderr)
        self.assertIn("owner away: yes", s.stdout)
        self.assertIn("away file", s.stdout)

    def test_off_removes_and_is_idempotent(self):
        self.run_script("lane-away", "on")
        r = self.run_script("lane-away", "off")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(self.away().exists())
        self.assertEqual(self.run_script("lane-away", "off").returncode, 0)
        s = self.run_script("lane-away", "status")
        self.assertIn("owner away: no", s.stdout)
        self.assertIn("presence: day", s.stdout)

    def test_expires_after_away_hours(self):
        self.away().touch()
        age(self.away(), 15 * 60)
        s = self.run_script("lane-away", "status")
        self.assertIn("owner away: no", s.stdout)
        self.assertIn("expired", s.stdout)
        self.machine_conf("AWAY_HOURS=2\n")
        age(self.away(), 3 * 60)
        self.assertIn("owner away: no", self.run_script("lane-away", "status").stdout)
        age(self.away(), 60)
        self.assertIn("owner away: yes", self.run_script("lane-away", "status").stdout)

    def test_status_at_night(self):
        s = self.run_script("lane-away", "status", env={"LANE_HOUR": "23"})
        self.assertIn("owner away: yes", s.stdout)
        self.assertIn("night", s.stdout)

    def test_budget_stopped_is_not_owner_away(self):
        (self.conf_dir / "budget-stopped").touch()
        s = self.run_script("lane-away", "status")
        self.assertIn("presence: away (budget stopped)", s.stdout)
        self.assertIn("owner away: no", s.stdout)

    def test_lane_limits_night_hours_from_machine_conf(self):
        self.machine_conf("NIGHT_START=22\nNIGHT_END=6\n")
        self.assertEqual(self.lane_limits("LANE_PRESENCE_WHY", env={"LANE_HOUR": "22"})["LANE_PRESENCE_WHY"], "night")
        self.assertEqual(self.lane_limits("LANE_OWNER_AWAY", env={"LANE_HOUR": "6"})["LANE_OWNER_AWAY"], "")
        self.assertEqual(self.lane_limits("LANE_OWNER_AWAY", env={"LANE_HOUR": "5"})["LANE_OWNER_AWAY"], "1")
        self.machine_conf("NIGHT_START=junk\nNIGHT_END=99\n")
        self.assertEqual(self.lane_limits("LANE_OWNER_AWAY", env={"LANE_HOUR": "22"})["LANE_OWNER_AWAY"], "")
        self.assertEqual(self.lane_limits("LANE_OWNER_AWAY", env={"LANE_HOUR": "23"})["LANE_OWNER_AWAY"], "1")
        self.machine_conf("AWAY_HOURS=2\n")
        (self.conf_dir / "away").touch()
        age(self.conf_dir / "away", 3 * 60)
        self.assertEqual(self.lane_limits("LANE_OWNER_AWAY")["LANE_OWNER_AWAY"], "")
        age(self.conf_dir / "away", 60)
        self.assertEqual(self.lane_limits("LANE_OWNER_AWAY")["LANE_OWNER_AWAY"], "1")

    def test_usage(self):
        self.assertEqual(self.run_script("lane-away").returncode, 2)
        self.assertEqual(self.run_script("lane-away", "maybe").returncode, 2)
        self.assertEqual(subprocess.run(["bash", "-n", str(SCRIPTS / "lane-away")]).returncode, 0)



# --- Task 4.2: night-precheck --------------------------------------------------------------------------------------

class NightPrecheckTests(MachineTest):
    def setUp(self):
        super().setUp()
        self.playbook(20, 10)  # step 0: check-ins allowed

    def conf(self, coordinators: str, extra: str = ""):
        self.machine_conf(f'COORDINATORS="\n{coordinators}\n"\nRUNNER_REPOS=""\n{extra}')

    def test_no_machine_conf_exits_nonzero_with_reason(self):
        r = self.run_script("night-precheck", env={"LANE_HOUR": "2"})
        self.assertEqual(r.returncode, 2)
        self.assertIn("machine.conf", r.stderr)
        self.assertEqual(r.stdout, "")

    def test_day_with_owner_present_skips(self):
        co = self.claude_coordinator("proj", 90)
        self.conf(f"proj {co} claude proj coordinator")
        r = self.run_script("night-precheck")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(r.stdout, "")

    def test_budget_stopped_does_not_count_as_away(self):
        co = self.claude_coordinator("proj", 90)
        self.conf(f"proj {co} claude proj coordinator")
        (self.conf_dir / "budget-stopped").touch()
        self.assertEqual(self.lane_limits("LANE_PRESENCE")["LANE_PRESENCE"], "away")  # limits see it ...
        self.assertEqual(self.run_script("night-precheck").returncode, 1)  # ... the night manager does not

    def test_due_claude_coordinator_at_night(self):
        co = self.claude_coordinator("proj", 60)
        self.conf(f"proj {co} claude proj coordinator")
        r = self.run_script("night-precheck", env={"LANE_HOUR": "2"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "DUE proj idle=60min\n")

    def test_due_opencode_coordinator(self):
        co = self.opencode_coordinator("oc", 50)
        self.conf(f"oc {co} opencode oc coordinator")
        r = self.run_script("night-precheck", env={"LANE_HOUR": "2"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "DUE oc idle=50min\n")

    def test_away_file_by_day_counts(self):
        co = self.claude_coordinator("proj", 60)
        self.conf(f"proj {co} claude proj coordinator")
        (self.conf_dir / "away").touch()
        self.assertEqual(self.run_script("night-precheck").stdout, "DUE proj idle=60min\n")

    def test_recently_idle_not_due(self):
        co = self.claude_coordinator("proj", 10)
        self.conf(f"proj {co} claude proj coordinator")
        self.assertEqual(self.run_script("night-precheck", env={"LANE_HOUR": "2"}).returncode, 1)
        self.conf(f"proj {co} claude proj coordinator", "IDLE_MIN=5\n")
        self.assertEqual(self.run_script("night-precheck", env={"LANE_HOUR": "2"}).stdout, "DUE proj idle=10min\n")

    def test_checked_in_stamp(self):
        co = self.claude_coordinator("proj", 60)
        self.conf(f"proj {co} claude proj coordinator")
        r = self.run_script("night-precheck", "--checked", "proj")
        self.assertEqual(r.returncode, 0, r.stderr)
        stamp = self.home / ".cache" / "lane-control" / "night" / "proj"
        self.assertTrue(stamp.is_file())
        self.assertEqual(self.run_script("night-precheck", env={"LANE_HOUR": "2"}).returncode, 1)
        age(stamp, 121)
        self.assertEqual(self.run_script("night-precheck", env={"LANE_HOUR": "2"}).returncode, 0)
        self.assertEqual(self.run_script("night-precheck", "--checked", "../x").returncode, 2)

    def test_unmarked_coordinator_named_on_stderr(self):
        co = self.claude_coordinator("proj", 90, marked=False)
        self.conf(f"proj {co} claude proj coordinator")
        r = self.run_script("night-precheck", env={"LANE_HOUR": "2"})
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stdout, "")
        self.assertIn("proj", r.stderr)
        self.assertIn("LANE_ROLE", r.stderr)

    def test_unreadable_session_folder_exits_nonzero(self):
        if os.geteuid() == 0:
            self.skipTest("root reads any folder")
        co = self.claude_coordinator("proj", 90)
        oc = self.opencode_coordinator("oc", 90)
        self.conf(f"proj {co} claude proj coordinator\noc {oc} opencode oc coordinator")
        d = self.home / ".claude" / "projects" / harnesses.encode_path(co.resolve())
        (d / TRANSCRIPT_SID).mkdir()  # a sub-agent folder it must walk
        (d / TRANSCRIPT_SID).chmod(0)
        r = self.run_script("night-precheck", env={"LANE_HOUR": "2"})
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("proj", r.stderr)
        self.assertIn("ermission", r.stderr)

    def test_push_and_handover_check_ins_from_no_new_work(self):
        co = self.claude_coordinator("proj", 90)
        self.conf(f"proj {co} claude proj coordinator")
        for weekly, window in ((86, 10), (89, 10), (20, 95), (20, 98)):
            with self.subTest(weekly=weekly, window=window):
                self.playbook(weekly, window, extra="WINDOW_WARN_PCT=95")
                r = self.run_script("night-precheck", env={"LANE_HOUR": "2"})
                self.assertEqual(r.returncode, 0, r.stderr)
                lines = r.stdout.splitlines()
                self.assertRegex(lines[0], r"^BUDGET push-and-handover \(")
                self.assertEqual(lines[1:], ["DUE proj idle=90min"])
        self.playbook(80, 10)
        self.assertEqual(self.run_script("night-precheck", env={"LANE_HOUR": "2"}).stdout, "DUE proj idle=90min\n")

    def test_no_check_ins_at_the_stop_step(self):
        co = self.claude_coordinator("proj", 90)
        self.conf(f"proj {co} claude proj coordinator")
        for weekly in (91, 92):
            with self.subTest(weekly=weekly):
                self.playbook(weekly, 10)
                r = self.run_script("night-precheck", env={"LANE_HOUR": "2"})
                self.assertEqual((r.returncode, r.stdout), (1, ""), r.stderr)
                self.assertIn("no check-ins", r.stderr)
        self.gh({"runners": {"o/r": [{"name": "r1", "status": "offline"}]}})
        self.conf(f"proj {co} claude proj coordinator", 'RUNNER_REPOS="o/r"\n')
        r = self.run_script("night-precheck", env={"LANE_HOUR": "2"})
        self.assertEqual(r.stdout, "OFFLINE r1 repo=o/r\n")  # a runner down still counts

    def test_a_machine_with_only_unmetered_budgets_is_never_unknown(self):
        # lc-48m: no usage feed at all (e.g. only a self-hosted gateway): caps are the limit, check-ins go on
        co = self.claude_coordinator("proj", 90)
        self.conf(f"proj {co} claude proj coordinator")
        self.playbook(None, None, extra='BUDGET_USAGE=( [main]="" [cheap]="" )')
        s = self.run_script("budget-state", "--project", "proj")
        self.assertEqual((s.returncode, s.stdout), (0, ""), s.stderr)
        self.assertIn("no metered budget", s.stderr)
        self.assertNotIn("unknown", s.stderr)
        r = self.run_script("night-precheck", env={"LANE_HOUR": "2"})
        self.assertEqual((r.returncode, r.stdout), (0, "DUE proj idle=90min\n"), r.stderr)
        self.assertNotIn("unknown", r.stdout + r.stderr)
        self.assertFalse((self.home / ".cache" / "lane-control" / "night" / ".budget-unknown").exists())
        m = self.run_script("machine-check")
        self.assertNotIn("unknown", m.stdout + m.stderr)
        self.assertFalse(self.marker().exists())

    def test_unknown_budget_said_once_per_night(self):
        co = self.claude_coordinator("proj", 90)
        self.conf(f"proj {co} claude proj coordinator")
        self.playbook(None, None)
        r = self.run_script("night-precheck", env={"LANE_HOUR": "2"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stdout, r"^BUDGET unknown .*no check-ins")
        self.assertNotIn("DUE", r.stdout)
        r = self.run_script("night-precheck", env={"LANE_HOUR": "3"})
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertIn("unknown", r.stderr)
        age(self.home / ".cache" / "lane-control" / "night" / ".budget-unknown", 17 * 60)
        self.assertIn("BUDGET unknown", self.run_script("night-precheck", env={"LANE_HOUR": "2"}).stdout)
        self.env["PLAYBOOK_CONFIG"] = str(self.tmp / "none.sh")  # no budget config at all: the same
        age(self.home / ".cache" / "lane-control" / "night" / ".budget-unknown", 17 * 60)
        self.assertIn("BUDGET unknown", self.run_script("night-precheck", env={"LANE_HOUR": "2"}).stdout)

    def test_unknown_budget_wakes_only_when_someone_is_due(self):
        co = self.claude_coordinator("proj", 5)
        self.conf(f"proj {co} claude proj coordinator")
        self.playbook(None, None)
        r = self.run_script("night-precheck", env={"LANE_HOUR": "2"})
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertIn("unknown", r.stderr)
        self.assertFalse((self.home / ".cache" / "lane-control" / "night" / ".budget-unknown").exists())

    def test_no_coordinators_named_on_stderr(self):
        self.machine_conf((ROOT / "core" / "templates" / "machine.conf.example").read_text())
        r = self.run_script("night-precheck", env={"LANE_HOUR": "2"})
        self.assertEqual(r.returncode, 1)
        self.assertIn("no coordinators", r.stderr)

    def test_paused_project_skipped(self):
        import hashlib
        co = self.claude_coordinator("proj", 90)
        self.conf(f"proj {co} claude proj coordinator")
        real = co.resolve()
        store = self.home / ".config" / "lane-control" / "projects" / \
            f"{real.name}-{hashlib.sha256(str(real).encode()).hexdigest()[:10]}"
        store.mkdir(parents=True)
        (store / "settings.json").write_text(json.dumps({"paused": True, "coordinator": "claude/opus"}))
        r = self.run_script("night-precheck", env={"LANE_HOUR": "2"})
        self.assertEqual((r.returncode, r.stdout), (1, ""), r.stderr)
        self.assertIn("proj: paused", r.stderr)
        (store / "settings.json").write_text(json.dumps({"paused": False}))
        self.assertEqual(self.run_script("night-precheck", env={"LANE_HOUR": "2"}).stdout, "DUE proj idle=90min\n")
        (store / "settings.json").write_text("{not json")
        r = self.run_script("night-precheck", env={"LANE_HOUR": "2"})
        self.assertEqual(r.stdout, "")  # cannot tell: no check-in (it would spend budget)
        self.assertIn("settings", r.stderr)

    def test_offline_runner_due(self):
        self.gh({"runners": {"o/r": [{"name": "r1", "status": "offline"}, {"name": "r2", "status": "online"}]}})
        self.machine_conf('COORDINATORS=""\nRUNNER_REPOS="o/r o/gone"\n')
        r = self.run_script("night-precheck", env={"LANE_HOUR": "2"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "OFFLINE r1 repo=o/r\n")
        self.assertIn("o/gone", r.stderr)
        self.gh({"runners": {"o/r": [{"name": "r2", "status": "online"}]}})
        self.assertEqual(self.run_script("night-precheck", env={"LANE_HOUR": "2"}).returncode, 1)


# --- Task 4.3: lane-sweep ------------------------------------------------------------------------------------------

def ms(hours_ago: float) -> int:
    return int((time.time() - hours_ago * 3600) * 1000)


class LaneSweepTests(MachineTest):
    def setUp(self):
        super().setUp()
        self.env.update(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com", GIT_COMMITTER_NAME="t",
                        GIT_COMMITTER_EMAIL="t@example.com", GIT_CONFIG_GLOBAL="/dev/null")
        self.origin = self.tmp / "origin.git"
        self.git(self.tmp, "init", "-q", "--bare", "-b", "main", str(self.origin))
        self.main = self.tmp / "main"
        self.git(self.tmp, "clone", "-q", str(self.origin), str(self.main))
        self.commit(self.main, "base")
        self.git(self.main, "push", "-q", "origin", "HEAD:main")
        self.state = {"worktrees": [{"id": f"repo1::{self.main}", "path": str(self.main), "branch": "refs/heads/main",
                                     "isMainWorktree": True, "isArchived": False, "lastActivityAt": ms(0)}],
                      "terminals": []}
        self.prs = []
        self.orca(self.state)
        self.gh({"prs": self.prs})

    def git(self, cwd, *args, hours_ago=None) -> str:
        env = dict(self.env)
        if hours_ago is not None:
            d = f"@{int(time.time() - hours_ago * 3600)} +0000"
            env.update(GIT_AUTHOR_DATE=d, GIT_COMMITTER_DATE=d)
        return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True,
                              text=True).stdout.strip()

    def commit(self, cwd, name, hours_ago=0) -> str:
        (Path(cwd) / f"{name}.txt").write_text(name)
        self.git(cwd, "add", f"{name}.txt")
        self.git(cwd, "commit", "-q", "-m", name, hours_ago=hours_ago)
        return self.git(cwd, "rev-parse", "HEAD")

    def lane(self, name, branch=None, push_as=None, hours_ago=0, activity_h=0, track=None):
        """A lane worktree with one commit; pushed (with upstream) unless push_as is False."""
        branch = branch or name
        path = self.tmp / "wt" / name
        if track:
            self.git(self.main, "fetch", "-q", "origin")
            self.git(self.main, "worktree", "add", "-q", "--track", "-b", branch, str(path), f"origin/{track}")
            head = self.git(path, "rev-parse", "HEAD")
        else:
            self.git(self.main, "worktree", "add", "-q", "-b", branch, str(path))
            head = self.commit(path, name, hours_ago)
            if push_as is not False:
                self.git(path, "push", "-q", "-u", "origin", f"{branch}:{push_as or branch}")
        self.state["worktrees"].append({"id": f"repo1::{path}", "path": str(path), "branch": f"refs/heads/{branch}",
                                        "isMainWorktree": False, "isArchived": False,
                                        "lastActivityAt": ms(activity_h)})
        self.preview(path)
        return path, head

    def preview(self, path, **evaluation):
        """The lane's row in Orca's cleanup preview; by default no rule took it."""
        rows = [r for r in self.state.get("cleanup_rows", []) if r["path"] != str(path)]
        ev = evaluation or {"cause": "no-rule-matched"}
        rows.append({"repoId": "repo1", "path": str(path), "evaluation": {"action": "keep", **ev}})
        self.state["cleanup_rows"] = rows
        self.orca(self.state)

    def worker(self, path, state="ready", liveness="live", terminal="active", host="local"):
        n = len(self.state.setdefault("workers", [])) + 1
        self.state["workers"].append({"dispatchId": f"ctx_{n}", "state": state, "liveness": liveness,
                                      "terminalState": terminal, "host": host, "workspace": f"repo1::{path}"})
        self.orca(self.state)

    def pr(self, head_branch, state, oid, number=7):
        self.prs.append({"head": head_branch, "state": state, "number": number, "headRefOid": oid})
        self.gh({"prs": self.prs})

    def gh_state(self, **more):
        self.gh({"prs": self.prs, **more})

    @staticmethod
    def commit_pr(sha, state="open", number=8, ref="user/x", fork=False):
        """A row of `gh api repos/{owner}/{repo}/commits/<sha>/pulls`: `sha` is the PR's head commit."""
        return {"number": number, "state": "open" if state == "open" else "closed",
                "merged_at": "2026-11-27T05:00:00Z" if state == "merged" else None, "html_url": "u",
                "head": {"sha": sha, "ref": ref, "repo": {"full_name": "someone/app" if fork else "o/app"}},
                "base": {"ref": "main", "repo": {"full_name": "o/app", "default_branch": "main"}}}

    def recreated_lane(self, hours_ago=0, activity_h=0):
        """A lane Orca recreated: local `user/x-2` with no upstream, its commit pushed to origin's `user/x`."""
        path, head = self.lane("x", branch="user/x-2", push_as=False, hours_ago=hours_ago, activity_h=activity_h)
        self.git(path, "push", "-q", "origin", "HEAD:refs/heads/user/x")
        return path, head

    def lane_at(self, name, start) -> Path:
        """A new lane `name` cut at `start` with no commit and no upstream, as Orca creates one."""
        path = self.tmp / "wt" / name
        self.git(self.main, "worktree", "add", "-q", "--no-track", "-b", name, str(path), start)
        self.state["worktrees"].append({"id": f"repo1::{path}", "path": str(path), "branch": f"refs/heads/{name}",
                                        "isMainWorktree": False, "isArchived": False, "lastActivityAt": ms(9)})
        self.preview(path)
        return path

    def not_the_lanes(self, path, branch, head):
        """lane-sweep --apply removes nothing and says it found no PR for the lane."""
        r = self.sweep("--apply")
        self.assertEqual(self.removed(), [], r.stdout)
        self.assertRegex(r.stdout, rf"STUCK +{path} \(branch {branch}, [^\n]*no PR found for {branch} @{head[:7]}\)",
                         r.stdout + r.stderr)
        self.assertNotIn("#8", r.stdout)

    def api_calls(self) -> list:
        log = self.tmp / "gh.log"
        return [x for x in (log.read_text().splitlines() if log.exists() else []) if "/commits/" in x]

    def terminal(self, path, out_h=2, connected=True, handle="term_9"):
        self.state["terminals"].append({"handle": handle, "worktreePath": str(path), "lastOutputAt": ms(out_h),
                                        "connected": connected, "title": "lane"})
        self.orca(self.state)

    def agent(self, path, argv=("claude", "--model", "sonnet"), pid=4242):
        d = self.proc / str(pid)
        d.mkdir()
        (d / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + b"\0")
        (d / "cwd").symlink_to(path)

    def sweep(self, *args):
        return self.run_script("lane-sweep", *args)

    def removed(self) -> list:
        return [c for c in self.orca_calls() if c[:2] == ["worktree", "rm"]]

    def test_nothing_found(self):
        self.lane("busy")
        r = self.sweep()
        self.assertEqual((r.returncode, r.stdout), (0, "nothing found\n"), r.stderr)

    def test_merged_clean_lane_reported(self):
        path, head = self.lane("done")
        self.pr("done", "merged", head)
        self.terminal(path)
        r = self.sweep()
        self.assertEqual(r.returncode, 10, r.stderr)
        self.assertRegex(r.stdout, rf"^MERGED {path} \(#7 merged; would close 1 terminal")
        self.assertEqual(self.removed(), [])

    def test_merged_clean_lane_removed_with_apply(self):
        path, head = self.lane("done")
        self.pr("done", "merged", head)
        self.terminal(path)
        r = self.sweep("--apply")
        self.assertEqual(r.returncode, 10, r.stderr)
        self.assertIn(f"REMOVED {path}", r.stdout)
        self.assertIn(["terminal", "close", "--terminal", "term_9"], self.orca_calls())
        self.assertEqual(self.removed(), [["worktree", "rm", "--worktree", f"id:repo1::{path}", "--delete-branch"]])

    def test_merged_kept_untracked(self):
        path, head = self.lane("done")
        self.pr("done", "merged", head)
        (path / "notes.txt").write_text("x")
        r = self.sweep("--apply")
        self.assertIn(f"MERGED-KEEP {path}", r.stdout)
        self.assertIn("uncommitted or untracked", r.stdout)
        self.assertEqual(self.removed(), [])

    def test_merged_kept_commits_after_pr_head(self):
        path, head = self.lane("done")
        self.pr("done", "merged", head)
        self.commit(path, "later")
        r = self.sweep("--apply")
        self.assertIn("commits after the merged PR head", r.stdout)
        self.assertEqual(self.removed(), [])

    def test_merged_behind_pr_head_is_removed(self):
        path, head = self.lane("done")
        self.commit(path, "later")
        self.git(path, "push", "-q")
        self.pr("done", "merged", self.git(path, "rev-parse", "HEAD"))
        self.git(path, "reset", "-q", "--hard", head)
        self.assertIn(f"REMOVED {path}", self.sweep("--apply").stdout)

    def test_merged_kept_recent_terminal_output(self):
        path, head = self.lane("done")
        self.pr("done", "merged", head)
        self.terminal(path, out_h=0.1)
        r = self.sweep("--apply")
        self.assertIn("a terminal printed output in the last 30 min", r.stdout)
        self.assertEqual(self.removed(), [])

    def test_live_agent_keeps_lane(self):
        for i, argv in enumerate((["claude"], ["node", "/x/bin/opencode", "--auto"], ["codex", "exec"])):
            with self.subTest(argv=argv):
                path, head = self.lane(f"done{i}")
                self.pr(f"done{i}", "merged", head, number=10 + i)
                self.agent(path / "sub" if i == 1 else path, argv, pid=100 + i)
                (path / "sub").mkdir(exist_ok=True)
                r = self.sweep("--apply")
                self.assertIn(f"MERGED-KEEP {path}", r.stdout)
                self.assertIn("an agent is still running in it", r.stdout)
                self.assertNotIn(f"id:repo1::{path}", json.dumps(self.removed()))
                (self.proc / str(100 + i) / "cwd").unlink()
                (self.proc / str(100 + i) / "cmdline").write_bytes(b"")
        path, head = self.lane("open")
        self.pr("open", "open", head)
        self.agent(path, ["claude"], pid=200)
        r = self.sweep("--apply")
        self.assertNotIn(f"PR-REMOVED {path}", r.stdout)
        self.assertNotIn(f"id:repo1::{path}", json.dumps(self.removed()))

    def test_open_pr_pushed_clean_is_parked(self):
        path, head = self.lane("open")
        self.pr("open", "open", head)
        self.terminal(path, connected=True)
        r = self.sweep()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"PR-PARKED {path} (#7 open", r.stdout)
        r = self.sweep("--precheck")
        self.assertEqual(r.returncode, 1)
        r = self.sweep("--apply")
        self.assertIn(f"PR-REMOVED {path}", r.stdout)
        self.assertEqual(self.removed(), [["worktree", "rm", "--worktree", f"id:repo1::{path}", "--delete-branch"]])
        self.assertIn("refs/heads/open", self.git(self.tmp, "ls-remote", str(self.origin)))  # remote branch kept
        self.assertNotIn("close", (self.tmp / "gh.log").read_text())

    def test_open_pr_with_local_commit_not_removed(self):
        path, head = self.lane("open")
        self.pr("open", "open", head)
        self.commit(path, "unpushed")
        r = self.sweep("--apply")
        self.assertNotIn("PR-", r.stdout)
        self.assertEqual(self.removed(), [])

    def test_base_branch_upstream_is_not_used(self):
        main_head = self.git(self.main, "rev-parse", "HEAD")
        self.pr("main", "merged", main_head, number=3)  # the base branch's old merged PR
        path, _ = self.lane("feat", track="main")
        r = self.sweep("--apply")
        self.assertNotIn("MERGED", r.stdout)
        self.assertEqual(self.removed(), [])

    def test_same_branch_upstream_is_used(self):
        path, head = self.lane("x", branch="user/x", push_as="x")
        self.pr("x", "merged", head)
        self.assertIn(f"MERGED {path}", self.sweep().stdout)

    # lc-38y3: the branch name misses a lane Orca recreated; the PR whose head commit is HEAD is the lane's

    def test_recreated_branch_with_no_upstream_finds_the_open_pr_by_its_head_commit(self):
        path, head = self.recreated_lane()
        self.gh_state(commit_prs={head: [self.commit_pr(head)]})
        r = self.sweep()
        self.assertIn(f"PR-PARKED {path} (#8 open", r.stdout, r.stderr)
        self.assertIn(f"api repos/{{owner}}/{{repo}}/commits/{head}/pulls", self.api_calls()[0])
        self.assertIn(f"PR-REMOVED {path} (#8 open", self.sweep("--apply").stdout)

    def test_recreated_branch_finds_the_merged_pr_by_its_head_commit(self):
        path, head = self.recreated_lane()
        self.gh_state(commit_prs={head: [self.commit_pr(head, "merged")]})
        self.assertIn(f"REMOVED {path} (#8 merged", self.sweep("--apply").stdout)

    def test_old_recreated_lane_with_an_open_pr_is_parked_not_stuck(self):
        path, head = self.recreated_lane(hours_ago=9, activity_h=9)
        self.terminal(path, out_h=9, connected=True)
        self.agent(path)
        self.gh_state(commit_prs={head: [self.commit_pr(head)]})
        r = self.sweep()
        self.assertEqual((r.returncode, r.stdout), (0, "nothing found\n"), r.stderr)

    def test_a_pr_that_holds_head_but_has_another_head_commit_is_not_the_lanes(self):
        path, head = self.recreated_lane(hours_ago=9, activity_h=9)
        self.gh_state(commit_prs={head: [self.commit_pr("f" * 40), self.commit_pr("e" * 40, "merged", number=9)]})
        r = self.sweep("--apply")
        self.assertIn(f"STUCK  {path} (branch user/x-2, ", r.stdout)
        self.assertIn(f"no PR found for user/x-2 @{head[:7]})", r.stdout)
        self.assertNotIn("#8", r.stdout)
        self.assertNotIn("#9", r.stdout)
        self.assertEqual(self.removed(), [])

    def test_a_commit_github_does_not_have_is_no_pr_found_never_never_pushed(self):
        path, head = self.lane("old", push_as=False, hours_ago=9, activity_h=9)
        self.gh_state(unknown_commits=[head])
        r = self.sweep()
        self.assertIn(f"no PR found for old @{head[:7]}", r.stdout, r.stderr)
        self.assertNotIn("never pushed", r.stdout)
        self.assertNotIn("CHECK", r.stdout)

    def test_a_network_failure_is_could_not_check_never_no_pr(self):
        for how in ("offline", "list_offline"):
            with self.subTest(how=how):
                path, head = self.lane(f"old-{how}", push_as=False, hours_ago=9, activity_h=9)
                self.gh_state(**{how: True})
                r = self.sweep("--apply")
                line = next(x for x in r.stdout.splitlines() if str(path) + " " in x)
                self.assertTrue(line.startswith("CHECK "), line)
                self.assertIn("could not check", line)
                self.assertIn("error connecting to api.github.com", line)
                self.assertNotIn("no PR", r.stdout)
                self.assertEqual(self.removed(), [])

    def test_the_branch_name_is_asked_first(self):
        path, head = self.lane("done")
        self.pr("done", "merged", head)
        self.gh_state(commit_prs={head: [self.commit_pr(head, "open", number=9)]})
        self.assertIn(f"MERGED {path} (#7 merged", self.sweep().stdout)
        self.assertEqual(self.api_calls(), [])

    # the by-HEAD PR must be able to be this lane's: our repo's, from the lane's own name without Orca's -<n>

    def test_a_new_lane_stacked_at_another_lanes_pr_head_is_not_that_pr(self):
        _, head = self.lane("a", branch="user/a", push_as="user/a", hours_ago=9, activity_h=9)
        self.state["worktrees"].pop()  # only the new lane is swept
        stacked = self.lane_at("user/b", head)
        for state in ("open", "merged"):
            with self.subTest(state=state):
                self.gh_state(commit_prs={head: [self.commit_pr(head, state, ref="user/a")]})
                self.not_the_lanes(stacked, "user/b", head)

    def test_a_forks_pr_with_the_same_head_is_not_the_lanes(self):
        path, head = self.recreated_lane(hours_ago=9, activity_h=9)
        for state in ("open", "merged"):
            with self.subTest(state=state):  # even under the very name the lane would match
                self.gh_state(commit_prs={head: [self.commit_pr(head, state, fork=True)]})
                self.not_the_lanes(path, "user/x-2", head)

    def test_a_new_lane_at_a_base_branchs_tip_is_not_that_branchs_pr(self):
        _, head = self.lane("seed", push_as="release-1", hours_ago=9, activity_h=9)
        self.state["worktrees"].pop()
        path = self.lane_at("feat", head)
        for ref in ("release-1", "develop", "main"):  # a base with no merges, one with them, the default branch
            for state in ("open", "merged"):
                with self.subTest(ref=ref, state=state):
                    self.gh_state(commit_prs={head: [self.commit_pr(head, state, ref=ref)]})
                    self.not_the_lanes(path, "feat", head)

    def test_only_orcas_suffix_and_the_same_prefix_make_a_match(self):
        path, head = self.recreated_lane(hours_ago=9, activity_h=9)
        for ref in ("x", "other/x", "user/x-3", "user/x-2-old", "user/xx", "user"):
            with self.subTest(ref=ref):
                self.gh_state(commit_prs={head: [self.commit_pr(head, ref=ref)]})
                self.not_the_lanes(path, "user/x-2", head)

    def test_a_later_suffix_and_a_branch_with_no_prefix_are_found(self):
        path, head = self.lane("y", branch="y-13", push_as=False)
        self.git(path, "push", "-q", "origin", "HEAD:refs/heads/y")
        self.gh_state(commit_prs={head: [self.commit_pr(head, ref="y")]})
        self.assertIn(f"PR-PARKED {path} (#8 open", self.sweep().stdout)

    def test_the_lanes_own_pr_is_picked_among_others_with_its_head(self):
        path, head = self.recreated_lane()
        self.gh_state(commit_prs={head: [self.commit_pr(head, number=9, ref="user/stacked"),
                                         self.commit_pr(head, number=10, fork=True),
                                         self.commit_pr(head, "merged")]})
        self.assertIn(f"MERGED {path} (#8 merged", self.sweep().stdout)

    def test_a_reused_branch_does_not_take_another_names_pr(self):
        path, first = self.lane("done")
        self.pr("done", "merged", first)
        head = self.commit(path, "again")
        self.gh_state(commit_prs={head: [self.commit_pr(head, number=9, ref="done-again")]})
        r = self.sweep("--apply")
        self.assertIn(f"MERGED-KEEP {path} (#7 merged; kept: commits after the merged PR head)", r.stdout)
        self.assertEqual(self.removed(), [])

    def test_a_closed_pr_is_named_and_removes_nothing(self):
        path, head = self.recreated_lane(hours_ago=9, activity_h=9)
        self.gh_state(commit_prs={head: [self.commit_pr(head, "closed")]})
        r = self.sweep("--apply")
        self.assertIn(f"STUCK  {path} ", r.stdout)
        self.assertIn("#8 closed without a merge", r.stdout)
        self.assertNotIn("no PR found", r.stdout)
        self.assertEqual(self.removed(), [])

    def test_stuck_lane(self):
        path, _ = self.lane("old", hours_ago=7, activity_h=7)
        r = self.sweep()
        self.assertEqual(r.returncode, 10, r.stderr)
        self.assertRegex(r.stdout, rf"STUCK +{path} \(branch old, .*7 h")
        self.assertEqual(self.sweep("--stuck-hours", "8").returncode, 0)
        self.assertEqual(self.sweep("--precheck").returncode, 0)

    def test_recent_commit_is_activity(self):
        path, _ = self.lane("old", hours_ago=1, activity_h=30)
        self.assertEqual(self.sweep().returncode, 0)

    def test_recent_terminal_output_is_activity(self):
        path, _ = self.lane("old", hours_ago=9, activity_h=9)
        self.terminal(path, out_h=1)
        self.assertEqual(self.sweep().returncode, 0)

    def test_parked_lane_not_stuck(self):
        path, _ = self.lane("waiting", hours_ago=9, activity_h=9)
        self.pr("waiting", "open", "f" * 40)
        r = self.sweep()
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_hold_file_skips(self):
        path, head = self.lane("done")
        self.pr("done", "merged", head)
        (self.conf_dir / "lane-sweep.hold").write_text(f"# kept for the owner\n{path}   # until Friday\n")
        r = self.sweep("--apply")
        self.assertEqual((r.returncode, r.stdout), (0, "nothing found\n"))
        self.assertEqual(self.removed(), [])

    def test_gone_and_detached(self):
        self.state["worktrees"] += [
            {"id": "repo1::/nope", "path": str(self.tmp / "nope"), "branch": "refs/heads/x", "isMainWorktree": False,
             "isArchived": False, "lastActivityAt": ms(1)},
            {"id": "repo1::det", "path": str(self.main), "branch": None, "isMainWorktree": False,
             "isArchived": False, "lastActivityAt": ms(1)},
            {"id": "repo1::arch", "path": str(self.tmp / "arch"), "branch": "refs/heads/y", "isMainWorktree": False,
             "isArchived": True, "lastActivityAt": ms(1)}]
        self.orca(self.state)
        r = self.sweep()
        self.assertEqual(r.returncode, 10)
        self.assertIn(f"GONE   {self.tmp / 'nope'}", r.stdout)
        self.assertIn(f"DETACH {self.main}", r.stdout)
        self.assertNotIn("arch", r.stdout)

    def test_owner_named_from_machine_conf(self):
        path, head = self.lane("done")
        self.pr("done", "merged", head)
        self.machine_conf(f'COORDINATORS="\nproj {self.main} claude proj coordinator\n"\n')
        self.assertRegex(self.sweep().stdout, rf"MERGED {path} .* owner=proj\n")

    def test_other_host_worktrees_skipped(self):
        self.state["worktrees"].append({"id": "box::/srv/x", "path": "/srv/box-only/x", "branch": "refs/heads/x",
                                        "isMainWorktree": False, "isArchived": False, "lastActivityAt": ms(30),
                                        "hostId": "ssh:box"})
        self.orca(self.state)
        r = self.sweep()
        self.assertEqual((r.returncode, r.stdout), (0, "nothing found\n"))

    # --- review of PR #38: fail closed, re-read before acting, findings once ---

    def test_unreadable_proc_dir_exits_2(self):
        path, head = self.lane("open")
        self.pr("open", "open", head)
        self.env["LANE_PROC_DIR"] = str(self.tmp / "no-proc")
        r = self.sweep("--apply")
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("cannot tell", r.stderr)
        self.assertEqual(self.removed(), [])

    def test_agent_cwd_unreadable_keeps_every_lane(self):
        path, head = self.lane("open")
        self.pr("open", "open", head)
        d = self.proc / "300"
        d.mkdir()
        (d / "cmdline").write_bytes(b"claude\0")
        (d / "cwd").mkdir()  # readlink fails: where it runs cannot be told
        r = self.sweep("--apply")
        self.assertIn("cannot tell", r.stderr)
        self.assertIn("pid 300 (claude)", r.stderr)  # names what blocks the sweep
        self.assertEqual(self.removed(), [])

    def test_unreadable_cwd_of_a_non_agent_does_not_block(self):
        path, head = self.lane("done")
        self.pr("done", "merged", head)
        for pid, argv in ((301, [b"/usr/lib/claude-panel-applet", b"--tray"]), (302, [b"python3", b"-m", b"tray"]),
                          (303, [b"bash", b"-c", b"echo claude"])):
            d = self.proc / str(pid)
            d.mkdir()
            (d / "cmdline").write_bytes(b"\0".join(argv) + b"\0")
            (d / "cwd").mkdir()  # its cwd cannot be read
        r = self.sweep("--apply")
        self.assertIn(f"REMOVED {path}", r.stdout)
        self.assertNotIn("cannot tell", r.stderr)

    def test_agent_run_by_an_interpreter_with_unreadable_cwd_blocks(self):
        path, head = self.lane("done")
        self.pr("done", "merged", head)
        d = self.proc / "310"
        d.mkdir()
        (d / "cmdline").write_bytes(b"node\0--no-warnings\0/opt/x/bin/opencode\0--auto\0")
        (d / "cwd").mkdir()
        r = self.sweep("--apply")
        self.assertEqual(self.removed(), [])
        self.assertIn("pid 310", r.stderr)

    def test_agent_tool_shell_keeps_lane(self):
        path, head = self.lane("open")
        self.pr("open", "open", head)
        self.agent(path, ["bash", "-c", "source ~/.claude/shell-snapshots/s.sh && make test"])
        self.sweep("--apply")
        self.assertEqual(self.removed(), [])

    def test_untracked_counts_whatever_git_config_says(self):
        for state in ("open", "merged"):
            with self.subTest(state=state):
                path, head = self.lane(f"u-{state}")
                self.pr(f"u-{state}", state, head)
                self.git(path, "config", "status.showUntrackedFiles", "no")
                (path / "scratch.txt").write_text("x")
                self.sweep("--apply")
                self.assertNotIn(f"id:repo1::{path}", json.dumps(self.removed()))

    def test_unknown_last_output_counts_active(self):
        path, head = self.lane("open")
        self.pr("open", "open", head)
        self.terminal(path)
        self.state["terminals"][-1]["lastOutputAt"] = None
        self.orca(self.state)
        self.sweep("--apply")
        self.assertEqual(self.removed(), [])

    def test_local_upstream_is_not_the_same_branch(self):
        self.git(self.main, "branch", "x")
        x_head = self.git(self.main, "rev-parse", "x")
        self.pr("x", "merged", x_head, number=5)
        path = self.tmp / "wt" / "user-x"
        self.git(self.main, "worktree", "add", "-q", "--track", "-b", "user/x", str(path), "x")
        self.state["worktrees"].append({"id": f"repo1::{path}", "path": str(path), "branch": "refs/heads/user/x",
                                        "isMainWorktree": False, "isArchived": False, "lastActivityAt": ms(0)})
        self.orca(self.state)
        r = self.sweep("--apply")
        self.assertNotIn("MERGED", r.stdout)
        self.assertEqual(self.removed(), [])

    def test_hold_entry_with_tilde_and_unknown_entry(self):
        path, head = self.lane("done")
        self.pr("done", "merged", head)
        rel = os.path.relpath(path, self.home)
        (self.conf_dir / "lane-sweep.hold").write_text(f"~/{rel}\n~/nowhere/lane\n")
        r = self.sweep("--apply")
        self.assertEqual(self.removed(), [])
        self.assertIn("~/nowhere/lane", r.stderr)
        self.assertNotIn(rel, r.stderr)

    def test_unreadable_hold_file_exits_2(self):
        if os.geteuid() == 0:
            self.skipTest("root reads any file")
        hold = self.conf_dir / "lane-sweep.hold"
        hold.write_text("x\n")
        hold.chmod(0)
        self.assertEqual(self.sweep("--apply").returncode, 2)
        self.assertEqual(self.sweep("--precheck").returncode, 2)

    def test_truncated_terminal_list_exits_2(self):
        path, head = self.lane("open")
        self.pr("open", "open", head)
        self.state["truncated"] = True
        self.orca(self.state)
        r = self.sweep("--apply")
        self.assertEqual(r.returncode, 2)
        self.assertIn("truncated", r.stderr)
        self.assertEqual(self.removed(), [])
        self.assertIn(["terminal", "list", "--limit", "100000"], self.orca_calls())

    def test_reads_the_lane_again_before_removing(self):
        path, head = self.lane("open")
        self.pr("open", "open", head)
        state = json.loads((self.tmp / "gh.json").read_text())
        state["make_agent"] = {"dir": str(self.proc / "500"), "cwd": str(path)}
        (self.tmp / "gh.json").write_text(json.dumps(state))
        r = self.sweep("--apply")
        self.assertIn("PR-KEEP", r.stdout)
        self.assertIn("an agent is still running in it", r.stdout)
        self.assertEqual(self.removed(), [])

    def test_open_pr_untracked_output_or_hold_keeps(self):
        path, head = self.lane("a")
        self.pr("a", "open", head, number=1)
        (path / "new.txt").write_text("x")
        path2, head2 = self.lane("b")
        self.pr("b", "open", head2, number=2)
        self.terminal(path2, out_h=0.1)
        path3, head3 = self.lane("c")
        self.pr("c", "open", head3, number=3)
        (self.conf_dir / "lane-sweep.hold").write_text(f"{path3}\n")
        r = self.sweep("--apply")
        self.assertEqual(self.removed(), [], r.stdout)

    # --- lc-s834: a clean lane behind its open PR's head was carried on by a later worker: superseded, not stuck ---

    def behind(self, name="old", hours_ago=9):
        """A quiet lane whose open PR has moved one commit past its HEAD (pushed from it, then reset): (path, head,
        the PR's head)."""
        path, head = self.lane(name, hours_ago=hours_ago, activity_h=hours_ago)
        newer = self.commit(path, f"{name}-fix", hours_ago=hours_ago)
        self.git(path, "push", "-q")
        self.git(path, "reset", "-q", "--hard", head)
        self.pr(name, "open", newer)
        return path, head, newer

    def fixed_elsewhere(self, name, push_to):
        """A quiet lane whose fix was pushed from another clone to origin's `push_to`: this repo has not fetched it."""
        path, head = self.lane(name, hours_ago=9, activity_h=9)
        other = self.tmp / f"other-{name}"
        self.git(self.tmp, "clone", "-q", "-b", name, str(self.origin), str(other))
        newer = self.commit(other, f"{name}-fix", hours_ago=9)
        self.git(other, "push", "-q", "origin", f"HEAD:refs/heads/{push_to}")
        self.pr(name, "open", newer)
        return path, head, newer

    def has_commit(self, sha) -> bool:
        return subprocess.run(["git", "cat-file", "-e", f"{sha}^{{commit}}"], cwd=self.main, env=self.env,
                              capture_output=True).returncode == 0

    def test_a_clean_lane_behind_its_open_pr_head_is_superseded_not_stuck(self):
        path, head, newer = self.behind()
        self.terminal(path, out_h=9, connected=True)  # the idle terminal that made it STUCK every night
        self.machine_conf(f'COORDINATORS="\nproj {self.main} claude proj coordinator\n"\n')
        r = self.sweep()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)  # information: nothing found
        self.assertNotIn("STUCK", r.stdout)
        self.assertRegex(r.stdout, rf"^Superseded lanes \(not stuck; information only\):\nSUPERSEDED {path} \(#7 open; "
                         rf"clean, and HEAD {head[:7]} is behind its head {newer[:7]}\) owner=proj\nnothing found\n$")
        r = self.sweep("--apply")
        self.assertIn(f"SUPERSEDED {path} ", r.stdout)
        self.assertEqual(self.removed(), [])

    def test_superseded_lanes_follow_the_findings_and_wake_nobody(self):
        path, _, _ = self.behind("carried")
        self.terminal(path, out_h=9, connected=True)
        quiet, _ = self.lane("quiet", hours_ago=9, activity_h=9)
        r = self.sweep()
        self.assertEqual(r.returncode, 10, r.stderr)
        lines = r.stdout.splitlines()
        self.assertEqual([x.split()[0] for x in lines], ["STUCK", "Superseded", "SUPERSEDED"], r.stdout)
        r = self.sweep("--precheck")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"STUCK  {quiet}", r.stdout)
        self.assertNotIn(str(path), r.stdout)
        self.assertNotIn(str(path), self.sweep("--changes").stdout)

    def test_a_superseded_lane_with_no_terminal_is_listed_too(self):
        path, _, _ = self.behind()
        self.assertIn(f"SUPERSEDED {path} ", self.sweep().stdout)

    def test_a_fix_the_sweeps_own_fetch_of_the_lanes_branch_brought_counts_at_once(self):
        path, _, newer = self.fixed_elsewhere("old", push_to="old")
        self.terminal(path, out_h=9, connected=True)
        self.assertFalse(self.has_commit(newer))
        r = self.sweep()
        self.assertIn(f"SUPERSEDED {path} ", r.stdout, r.stdout + r.stderr)
        self.assertNotIn("STUCK", r.stdout)

    def test_a_pr_head_not_fetched_is_never_fetched_for_this(self):
        path, _, newer = self.fixed_elsewhere("old", push_to="elsewhere")  # not the lane's branch
        self.terminal(path, out_h=9, connected=True)
        r = self.sweep()
        self.assertIn(f"STUCK  {path} ", r.stdout, r.stderr)  # git here cannot tell
        self.assertNotIn("SUPERSEDED", r.stdout)
        self.assertFalse(self.has_commit(newer))

    def test_a_dirty_or_diverged_lane_behind_a_pr_is_not_superseded(self):
        dirty, _, _ = self.behind("dirty")
        (dirty / "notes.txt").write_text("x")
        forked, _, _ = self.behind("forked")
        self.commit(forked, "own-work", hours_ago=9)  # a commit the PR's head lacks
        for path in (dirty, forked):
            self.terminal(path, out_h=9, connected=True, handle=f"term_{path.name}")
        r = self.sweep()
        for path in (dirty, forked):
            self.assertIn(f"STUCK  {path} ", r.stdout, r.stderr)
        self.assertNotIn("SUPERSEDED", r.stdout)

    def test_a_lane_behind_its_pr_with_recent_activity_or_a_live_worker_is_not_listed(self):
        self.behind("fresh", hours_ago=1)
        run, _, _ = self.behind("run")
        self.worker(run)
        r = self.sweep()
        self.assertEqual((r.returncode, r.stdout), (0, "nothing found\n"), r.stderr)

    # --- lc-cnm: a lane Orca supervises is Orca's to report ---

    def stale(self, name="old"):
        path, _ = self.lane(name, hours_ago=9, activity_h=9)
        return path

    def test_a_lane_with_a_live_worker_is_not_stuck(self):
        for terminal in ("active", "retained"):
            with self.subTest(terminal=terminal):
                path = self.stale(f"run-{terminal}")
                self.worker(path, terminal=terminal)
                r = self.sweep()
                self.assertEqual((r.returncode, r.stdout), (0, "nothing found\n"), r.stderr)
        self.assertEqual(self.sweep("--precheck").returncode, 1)  # nobody is woken for it

    def test_a_lane_with_no_live_worker_is_still_stuck(self):
        cases = {"none": None, "reported": {"state": "succeeded", "terminal": "retained"},
                 "released": {"terminal": "released"}, "exited": {"liveness": "exited"},
                 "unverifiable": {"liveness": "unverifiable"}, "elsewhere": {"host": "ssh:box"}}
        paths = {}
        for name, row in cases.items():
            paths[name] = self.stale(name)
            if row is not None:
                self.worker(paths[name], **row)
        self.worker(self.tmp / "wt" / "another")  # a live worker of some other worktree
        r = self.sweep()
        for name, path in paths.items():
            self.assertIn(f"STUCK  {path} ", r.stdout, (name, r.stderr))

    def test_a_live_worker_on_a_later_page_counts(self):
        path = self.stale()
        self.state["worker_page"] = 1
        self.worker(self.tmp / "wt" / "another")
        self.worker(path)
        self.assertEqual(self.sweep().stdout, "nothing found\n")

    def test_a_cut_or_run_scoped_worker_list_is_said(self):
        self.stale()
        r = self.sweep()
        self.assertNotIn("worker list", r.stderr)
        self.state["worker_scope"] = "bound"
        self.orca(self.state)
        self.assertIn("only the Run bound to this terminal", self.sweep().stderr)
        self.state.update(worker_scope="all", worker_page=1)
        for _ in range(101):
            self.worker(self.tmp / "wt" / "another")
        self.assertIn("cut at 100 pages", self.sweep().stderr)

    def test_when_orcas_workers_cannot_be_read_the_lane_is_reported(self):
        path = self.stale()
        self.worker(path)
        self.state["workers_fail"] = True
        self.orca(self.state)
        r = self.sweep()
        self.assertIn(f"STUCK  {path} ", r.stdout, r.stderr)
        self.assertIn("workers cannot be read", r.stderr)

    def test_an_orca_older_than_its_worker_notices_keeps_stuck(self):
        path = self.stale()
        self.worker(path)
        for version, stuck in (("1.4.271", True), ("1.3.900", True), ("", True), ("1.4.272", False),
                               ("1.5.0", False)):
            with self.subTest(version=version):
                self.state["app_version"] = version
                self.orca(self.state)
                self.assertEqual(f"STUCK  {path} " in self.sweep().stdout, stuck)

    # --- lc-93i: a merged lane is removed only when Orca's rules did not take it ---

    def merged(self, name="done"):
        path, head = self.lane(name)
        self.pr(name, "merged", head)
        return path

    def test_apply_removes_a_merged_lane_no_rule_took(self):
        for cause in ("rules-off", "project-off", "no-rule-matched"):
            with self.subTest(cause=cause):
                path = self.merged(f"d-{cause}")
                self.preview(path, cause=cause)
                self.assertIn(f"REMOVED {path} (#7 merged", self.sweep("--apply").stdout)

    def test_a_merged_lane_orca_will_remove_is_left_to_it_and_wakes_nobody(self):
        path = self.merged()
        for ev in ({"reason": "merged", "cause": "recently-active"}, {"reason": "merged", "action": "delete"},
                   {"reason": "orchestration-worker", "cause": "agent-running"},
                   {"reason": "unchanged", "action": "delete"}):
            with self.subTest(ev=ev):
                self.preview(path, **ev)
                for args in ((), ("--apply",)):
                    r = self.sweep(*args)
                    self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                    self.assertRegex(r.stdout, rf"^MERGED-KEEP {path} \(#7 merged; kept: left to Orca's cleanup: "
                                     rf"reason {ev['reason']}, cause {ev.get('cause', 'none')}\)\nnothing found\n")
                self.assertEqual(self.sweep("--precheck").returncode, 1)
        self.assertEqual(self.removed(), [])
        self.assertNotIn(["terminal", "close"], [c[:2] for c in self.orca_calls()])

    def test_a_merged_lane_orca_keeps_for_the_owner_is_a_finding(self):
        path = self.merged()
        for ev in ({"reason": "merged", "cause": "ignored-files"}, {"cause": "pinned"}, {"cause": "waiting"}):
            with self.subTest(ev=ev):
                self.preview(path, **ev)
                r = self.sweep("--apply")
                self.assertEqual(r.returncode, 10, r.stderr)
                self.assertIn(f"MERGED-KEEP {path} (#7 merged; kept: left to Orca's cleanup: reason "
                              f"{ev.get('reason', 'none')}, cause {ev['cause']})", r.stdout)
        self.assertEqual(self.removed(), [])

    def test_a_merged_lane_is_kept_when_the_preview_cannot_say(self):
        path = self.merged()
        self.state["cleanup_rows"] = [{"path": "/w/other", "evaluation": {"action": "keep", "cause": "rules-off"}}]
        self.orca(self.state)
        r = self.sweep("--apply")
        self.assertIn(f"MERGED-KEEP {path} (#7 merged; kept: cannot tell: Orca's cleanup preview has no row for it)",
                      r.stdout)
        del self.state["cleanup_rows"]  # the stub fails the preview
        self.orca(self.state)
        r = self.sweep("--apply")
        self.assertIn(f"MERGED-KEEP {path} (#7 merged; kept: cannot tell: Orca's cleanup preview could not be read",
                      r.stdout)
        self.assertEqual(self.removed(), [])

    def test_the_preview_is_read_once_a_sweep_and_nothing_else_of_cleanup_runs(self):
        self.merged("one")
        self.merged("two")
        path, head = self.lane("open")
        self.pr("open", "open", head, number=9)
        self.sweep("--apply")
        calls = [c for c in self.orca_calls() if "cleanup" in c]
        self.assertEqual(calls, [["workspace", "cleanup", "preview"]])
        self.assertEqual(len(self.removed()), 3)

    def test_an_open_pr_lane_orcas_preview_keeps_is_not_removed(self):
        path, head = self.lane("open")
        self.pr("open", "open", head)
        for ev in ({"cause": "pinned"}, {"reason": "unchanged", "cause": "ignored-files"},
                   {"reason": "orchestration-worker", "action": "delete"}):
            with self.subTest(ev=ev):
                self.preview(path, **ev)
                for args in ((), ("--apply",)):
                    r = self.sweep(*args)
                    self.assertEqual(r.returncode, 0, r.stdout + r.stderr)  # it waits on the owner: information
                    self.assertIn(f"PR-KEEP {path} (#7 open; kept: left to Orca's cleanup: ", r.stdout)
        del self.state["cleanup_rows"]
        self.orca(self.state)
        self.assertIn("kept: cannot tell", self.sweep("--apply").stdout)
        self.assertEqual(self.removed(), [])

    def test_a_pinned_worktree_is_never_removed_even_with_cleanup_off(self):
        for state in ("open", "merged"):
            with self.subTest(state=state):
                path, head = self.lane(f"pin-{state}")
                self.pr(f"pin-{state}", state, head)
                self.preview(path, cause="rules-off")  # Orca's preview names no pin then
                self.state["worktrees"][-1]["isPinned"] = True
                self.orca(self.state)
                self.assertIn(f"kept: pinned in Orca", self.sweep("--apply").stdout)
        self.assertEqual(self.removed(), [])

    def test_precheck_wakes_only_on_new_findings(self):
        path, _ = self.lane("old", hours_ago=7, activity_h=7)
        r = self.sweep("--precheck")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("STUCK", r.stdout)
        self.assertEqual(self.sweep("--precheck").returncode, 1)  # the same finding: nobody woken again
        self.assertIn(f"STUCK  {path}", self.sweep("--changes").stdout)
        done, head = self.lane("done")
        self.pr("done", "merged", head)
        r = self.sweep("--precheck")
        self.assertEqual(r.returncode, 0)
        self.assertIn(f"MERGED {done}", r.stdout)
        self.assertNotIn("STUCK", r.stdout)
        changes = self.sweep("--changes").stdout
        self.assertIn(f"MERGED {done}", changes)
        self.assertNotIn("STUCK", changes)
        self.assertIn("no new findings", self.sweep("--changes").stdout)  # read once: a manual run resends nothing
        self.assertEqual(self.sweep("--precheck").returncode, 1)

    def test_a_passing_gh_failure_does_not_wake_again(self):
        done, head = self.lane("done")
        self.pr("done", "merged", head)
        self.assertEqual(self.sweep("--precheck").returncode, 0)
        gh = json.loads((self.tmp / "gh.json").read_text())
        write_exec(self.bin / "gh", "#!/bin/sh\nexit 1\n")
        r = self.sweep("--precheck")
        self.assertEqual(r.returncode, 1, r.stdout)  # CHECK for a lane already reported: not new
        self.gh(gh)
        self.assertEqual(self.sweep("--precheck").returncode, 1)  # MERGED again: still not new

    def test_folder_workspace_skipped(self):
        folder = self.tmp / "folder-ws"
        folder.mkdir()
        self.state["worktrees"].append({"id": "f::x", "path": str(folder), "branch": "", "isMainWorktree": False,
                                        "isArchived": False, "lastActivityAt": ms(30)})
        self.orca(self.state)
        self.assertEqual(self.sweep().stdout, "nothing found\n")

    def test_branch_reused_after_merge_uses_its_open_pr(self):
        path, old = self.lane("reuse")
        self.pr("reuse", "merged", old, number=4)
        new = self.commit(path, "second")
        self.git(path, "push", "-q")
        self.pr("reuse", "open", new, number=9)
        r = self.sweep()
        self.assertIn(f"PR-PARKED {path} (#9 open", r.stdout)
        self.assertNotIn("MERGED-KEEP", r.stdout)

    def test_orca_down_exits_2(self):
        self.state["down"] = True
        self.orca(self.state)
        self.assertEqual(self.sweep().returncode, 2)
        self.assertEqual(self.sweep("--precheck").returncode, 2)


# --- Task 4.4: ci-presence -----------------------------------------------------------------------------------------

class CiPresenceTests(MachineTest):
    def setUp(self):
        super().setUp()
        self.systemctl()

    def expected(self, env=None):
        v = self.lane_limits("LANE_CI_CPU_PCT", "LANE_CI_MEM_GB", "LANE_CI_SLICE", env=env)
        return v["LANE_CI_SLICE"], int(v["LANE_CI_CPU_PCT"]), int(v["LANE_CI_MEM_GB"])

    def sets(self):
        return [c for c in self.systemctl_calls() if c[1:2] == ["set-property"]]

    def test_day_limits_from_lane_limits(self):
        r = self.run_script("ci-presence")
        self.assertEqual(r.returncode, 0, r.stderr)
        slice_, cpu, mem = self.expected()
        self.assertEqual(slice_, "ci.slice")
        self.assertEqual(mem, 8)  # 46G, day: CI's 10G less the light slot (owner 2026-12-04)
        self.assertEqual(self.sets(), [["--user", "set-property", "--runtime", "ci.slice", f"CPUQuota={cpu}%",
                                        f"MemoryMax={mem}G"]])
        self.assertIn("day", r.stdout)

    def test_night_and_away_limits(self):
        night = {"LANE_HOUR": "2"}
        self.run_script("ci-presence", env=night)
        _, cpu, mem = self.expected(night)
        self.assertEqual(mem, 12)
        self.assertEqual(self.sets()[-1][-2:], [f"CPUQuota={cpu}%", "MemoryMax=12G"])
        self.assertGreater(cpu, self.expected()[1])
        (self.conf_dir / "away").touch()
        self.run_script("ci-presence")
        self.assertEqual(self.sets()[-1][-1], "MemoryMax=12G")

    def test_budget_stopped_gives_away_limits(self):
        (self.conf_dir / "budget-stopped").touch()
        r = self.run_script("ci-presence")
        self.assertEqual(self.sets()[-1][-1], "MemoryMax=12G")
        self.assertIn("budget stopped", r.stdout)

    def test_limits_file_override(self):
        (self.conf_dir / "limits.sh").write_text("LANE_CI_CPU_PCT=300\nLANE_CI_SLICE=ci-other.slice\n")
        self.run_script("ci-presence")
        self.assertEqual(self.sets()[-1][3:5], ["ci-other.slice", "CPUQuota=300%"])

    def test_no_change_no_call(self):
        slice_, cpu, mem = self.expected()
        whole, rest = divmod(cpu, 100)
        shown = f"{whole}s" + (f" {rest * 10}ms" if rest else "")
        self.systemctl({"slices": {slice_: {"CPUQuotaPerSecUSec": shown, "MemoryMax": str(mem << 30)}}})
        r = self.run_script("ci-presence")
        self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr)
        self.assertEqual(self.sets(), [])

    def test_zero_memory_is_infinity(self):
        (self.conf_dir / "limits.sh").write_text("LANE_CI_MEM_GB=0\n")
        self.run_script("ci-presence")
        self.assertEqual(self.sets()[-1][-1], "MemoryMax=infinity")

    def test_no_systemd_says_so(self):
        self.systemctl({"down": True})
        r = self.run_script("ci-presence")
        self.assertEqual(r.returncode, 1)
        self.assertIn("systemd user manager", r.stderr)

    def test_dry_run_and_usage(self):
        r = self.run_script("ci-presence", "--dry-run")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("would set", r.stdout)
        self.assertEqual(self.sets(), [])
        self.assertEqual(self.run_script("ci-presence", "--nope").returncode, 2)
        self.assertEqual(subprocess.run(["bash", "-n", str(SCRIPTS / "ci-presence")]).returncode, 0)

    def test_timer_templates(self):
        svc = (ROOT / "core" / "templates" / "ci-presence.service").read_text()
        timer = (ROOT / "core" / "templates" / "ci-presence.timer").read_text()
        self.assertIn("Type=oneshot", svc)
        self.assertIn('ExecStart=/usr/bin/env bash "@REPO@/core/scripts/ci-presence"', svc)
        self.assertIn('Environment="PATH=@PATH@"', svc)
        self.assertIn("OnCalendar=*:0/15", timer)
        self.assertIn("OnBootSec=", timer)
        self.assertIn("WantedBy=timers.target", timer)


# --- Task 4.5: budget-state, machine-check, machine-setup ----------------------------------------------------------

class BudgetStateTests(BudgetTest):
    def test_steps_from_ceiling(self):
        for weekly, step in ((70, "step=0 none"), (78, "step=1 pressure"), (86, "step=2 no-new-work"),
                             (89, "step=3 push-and-handover"), (91, "step=4 stop")):
            with self.subTest(weekly=weekly):
                self.playbook(weekly, 10)
                r = self.run_script("budget-state")
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(r.stdout, f"main weekly={weekly} window=10 ceiling=93 {step} window_step=0\n")
        self.assertFalse(self.marker().exists())  # only --mark writes it

    def test_mark_when_stopped_and_clear(self):
        self.playbook(92, 10)
        self.assertEqual(self.run_script("budget-state", "--mark").returncode, 0)
        self.assertTrue(self.marker().is_file())
        self.assertEqual(self.lane_limits("LANE_PRESENCE_WHY")["LANE_PRESENCE_WHY"], "budget stopped")
        self.playbook(10, 10)
        self.run_script("budget-state", "--mark")
        self.assertFalse(self.marker().exists())

    def test_window_steps(self):
        for window, ws in ((94, 0), (95, 1), (98, 2)):
            self.playbook(20, window, extra="WINDOW_WARN_PCT=95")
            self.assertTrue(self.run_script("budget-state").stdout.endswith(f" window_step={ws}\n"))

    def test_window_stop_marks(self):
        self.playbook(20, 98)
        self.run_script("budget-state", "--mark")
        self.assertTrue(self.marker().is_file())

    def test_failed_feed_is_unknown_not_stopped(self):
        self.marker().touch()
        self.playbook(None, None)
        r = self.run_script("budget-state", "--mark")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "main unknown (the usage feed gave no reading)\n")
        self.assertFalse(self.marker().exists())

    def test_ceiling_add_keeps_running(self):
        self.playbook(92, 10, extra='declare -A COORD_CEILING_ADD=( [p]=10 )')
        self.run_script("budget-state", "--mark")
        self.assertFalse(self.marker().exists())

    def ceiling_file(self, text, weekly=59, extra=""):
        """A ceiling file the main budget reads (BUDGET_CEILING=file:...), and the config around it."""
        f = self.tmp / "ceiling.json"
        f.write_text(text)
        self.playbook(weekly, 10, ceiling=f"file:{f}", extra=extra)

    def test_project_ceiling_read(self):
        self.ceiling_file('{"ceiling": 60, "projects": {"lane-control": {"ceiling": 80}}}')
        r = self.run_script("budget-state", "--project", "lane-control")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "main weekly=59 window=10 ceiling=80 step=0 none window_step=0\n")

    def test_project_ceiling_steps_follow_it(self):
        self.ceiling_file('{"ceiling": 60, "projects": {"lane-control": {"ceiling": 80}}}', weekly=76)
        r = self.run_script("budget-state", "--project", "lane-control")
        self.assertIn("ceiling=80 step=3 push-and-handover", r.stdout)

    def test_project_without_entry_uses_budget_ceiling(self):
        self.ceiling_file('{"ceiling": 60, "projects": {"lane-control": {"ceiling": 80}}}', weekly=57)
        r = self.run_script("budget-state", "--project", "other")
        self.assertIn("ceiling=60 step=3 push-and-handover", r.stdout)

    def test_no_project_unchanged(self):
        self.ceiling_file('{"ceiling": 60, "projects": {"lane-control": {"ceiling": 80}}}', weekly=57)
        r = self.run_script("budget-state")
        self.assertIn("ceiling=60 step=3 push-and-handover", r.stdout)

    def test_a_budget_on_another_ceiling_keeps_it_under_project(self):
        # review M4: only a budget whose ceiling is this file takes the project's ceiling
        f = self.tmp / "ceiling.json"
        f.write_text('{"ceiling": 60, "projects": {"lane-control": {"ceiling": 80}}}')
        feed2 = self.tmp / "feed2"
        feed2.write_text("25 10\n")
        self.playbook(20, 10, ceiling=f"file:{f}", extra=(
            f'BUDGET_USAGE[other]="cat {feed2}"\nBUDGET_CEILING[other]=30\n'))
        with_project = self.run_script("budget-state", "--project", "lane-control").stdout.splitlines()
        without = self.run_script("budget-state").stdout.splitlines()
        self.assertIn("main weekly=20 window=10 ceiling=80 step=0 none window_step=0", with_project)
        self.assertIn("other weekly=25 window=10 ceiling=30 step=2 no-new-work window_step=0", with_project)
        self.assertIn("main weekly=20 window=10 ceiling=60 step=0 none window_step=0", without)
        self.assertEqual([l for l in with_project if l.startswith("other")], [l for l in without if l.startswith("other")])

    def test_malformed_json_falls_back_and_says_so_once(self):
        f = self.tmp / "ceiling.json"
        f.write_text("{not json")
        feed2 = self.tmp / "feed2"
        feed2.write_text("5 5\n")
        self.playbook(57, 10, ceiling=f"file:{f}", extra=f'BUDGET_USAGE[other]="cat {feed2}"\nBUDGET_CEILING[other]=file:{f}\n')
        r = self.run_script("budget-state", "--project", "lane-control")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(r.stderr.strip().splitlines()), 1, r.stderr)  # once in all, not once per budget
        self.assertIn("ceiling", r.stderr)

    def test_a_float_ceiling_is_read(self):
        self.ceiling_file('{"ceiling": 60, "projects": {"lane-control": {"ceiling": 80.0}}}')
        r = self.run_script("budget-state", "--project", "lane-control")
        self.assertIn("ceiling=80 step=0", r.stdout)

    def test_the_projects_own_raise_applies_when_the_json_has_no_entry(self):
        self.ceiling_file('{"ceiling": 60}', weekly=60, extra='declare -A COORD_CEILING_ADD=( [lane-control]=10 )')
        r = self.run_script("budget-state", "--project", "lane-control")
        self.assertIn("ceiling=70 step=1 pressure", r.stdout)  # 60 + the project's COORD_CEILING_ADD of 10

    def test_project_needs_a_name(self):
        self.playbook(20, 10)
        self.assertEqual(self.run_script("budget-state", "--project").returncode, 2)

    def improve_file(self, unmetered=True, projects="all", end="until-back"):
        (self.conf_dir / "improve.json").write_text(json.dumps({
            "started": "2026-11-23T10:00:00+00:00", "end": end, "limits": "", "deny_paths": [], "projects": projects,
            "unmetered": unmetered, "branches": {}, "integration": {}}))

    def test_unmetered_improve_is_reported_not_unknown(self):
        # lc-4nr: with no reading from the feed, a project in unmetered improve mode is `unmetered`, never `unknown`
        self.playbook(None, None)
        self.improve_file()
        r = self.run_script("budget-state", "--project", "lane-control")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stdout, r"^main unmetered \(improve mode: no usage limits on this machine\)\n$")

    def test_unmetered_needs_the_project_and_the_mode(self):
        self.playbook(None, None)
        want = "main unknown (the usage feed gave no reading)\n"
        self.assertEqual(self.run_script("budget-state", "--project", "lane-control").stdout, want)   # no improve file
        self.improve_file(unmetered=False)
        self.assertEqual(self.run_script("budget-state", "--project", "lane-control").stdout, want)   # metered
        self.improve_file(projects=["other"])
        self.assertEqual(self.run_script("budget-state", "--project", "lane-control").stdout, want)   # not this project
        self.improve_file(end="2020-01-01T00:00:00+00:00")
        self.assertEqual(self.run_script("budget-state", "--project", "lane-control").stdout, want)   # ended
        self.improve_file()
        self.assertEqual(self.run_script("budget-state").stdout, want)                                 # no --project

    def test_a_real_reading_still_wins_when_unmetered(self):
        self.playbook(20, 10)
        self.improve_file()
        r = self.run_script("budget-state", "--project", "lane-control")
        self.assertEqual(r.stdout, "main weekly=20 window=10 ceiling=93 step=0 none window_step=0\n")

    def test_no_config(self):
        self.marker().touch()
        self.env["PLAYBOOK_CONFIG"] = str(self.tmp / "none.sh")
        r = self.run_script("budget-state", "--mark")
        self.assertEqual(r.returncode, 2)
        self.assertIn("none.sh", r.stderr)
        self.assertFalse(self.marker().exists())
        self.assertEqual(subprocess.run(["bash", "-n", str(SCRIPTS / "budget-state")]).returncode, 0)


class MachineCheckTests(BudgetTest):
    def setUp(self):
        super().setUp()
        self.playbook(20, 10)
        self.gh({"runners": {}})

    def check(self, *args):
        return self.run_script("machine-check", *args)

    def test_first_run_quiet(self):
        r = self.check()
        self.assertEqual((r.returncode, r.stdout), (1, ""), r.stderr)
        self.assertEqual(self.check().returncode, 1)

    def test_peek_reads_and_records_nothing(self):
        # CLI-1 review M2: a hand-run (`lane-control machine report`) must not use up what the automation reports
        self.check()
        state = self.home / ".cache" / "lane-control" / "machine-check.json"
        before = state.read_text()
        self.playbook(92, 10)
        for _ in range(2):
            r = self.check("--peek")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("CHANGED budget main: step 4 stop", r.stdout)
        self.assertEqual(state.read_text(), before)  # nothing recorded
        self.assertFalse(self.marker().exists())  # the marker is the automation's check's to write
        r = self.check()  # the automation's check still finds it, and passes it on
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("CHANGED budget main: step 4 stop", r.stdout)
        self.assertTrue(self.marker().exists())
        self.assertEqual(self.check("--peek").returncode, 1)
        self.assertEqual(self.check("--peek", "--last").returncode, 2)

    def test_step_change_wakes_once(self):
        self.check()
        self.playbook(86, 10)
        r = self.check()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("CHANGED budget main: step 2 no-new-work (weekly 86%, ceiling 93; was step 0 none)", r.stdout)
        self.assertEqual(self.check().returncode, 1)
        self.playbook(None, None)
        self.assertIn("CHANGED budget main: unknown", self.check().stdout)

    def test_a_coordinator_orca_cannot_find_is_a_warning_line_once(self):
        # lc-5w1 M2: the owner sees which project and why, not only the night manager's stderr
        from test_night_precheck import agent_terminal
        co = self.home / "code" / "proj"
        co.mkdir(parents=True)
        self.machine_conf(f'COORDINATORS="\nproj {co}\n"\n')
        self.orca({"terminals": []})
        first = self.check()
        self.assertIn("WARN coordinator proj: not found in Orca (no agent terminal in", first.stdout)
        r = self.check()
        self.assertEqual(r.returncode, 1, r.stdout)  # already said by the first run
        self.orca({"terminals": [agent_terminal(co, handle="t1"), agent_terminal(co, handle="t2")]})
        r = self.check()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stdout, r"WARN coordinator proj: not found in Orca \(2 agent terminals in .*proj")
        self.assertEqual(self.check().returncode, 1)  # not said again while it stays so
        self.orca({"terminals": [agent_terminal(co)]})
        self.assertEqual(self.check().stdout, "CHANGED coordinator proj: found in Orca again\n")

    def test_the_warning_names_the_project_when_orca_is_down(self):
        co = self.home / "code" / "proj"
        co.mkdir(parents=True)
        self.machine_conf(f'COORDINATORS="\nproj {co}\n"\n')
        self.orca({"down": True})
        r = self.check()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("WARN coordinator proj: not found in Orca (Orca could not be asked (runtime not reachable))", r.stdout)

    def test_a_complete_line_and_a_paused_project_are_not_looked_up(self):
        co = self.home / "code" / "proj"
        co.mkdir(parents=True)
        self.machine_conf(f'COORDINATORS="\nproj {co} claude proj coordinator\n"\n')
        self.orca({"down": True})
        self.assertEqual(self.check().returncode, 1)
        self.assertEqual(self.orca_calls(), [])

    def test_memory_low_wakes(self):
        self.check()
        (self.proc / "meminfo").write_text(MEMINFO_46G.replace("30000000", "2000000"))
        r = self.check()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stdout, r"CHANGED memory: low, 1G available \(lane-room holds new lanes under \d+G\)")
        self.assertEqual(self.check().returncode, 1)
        (self.proc / "meminfo").write_text(MEMINFO_46G)
        self.assertIn("CHANGED memory: ok again", self.check().stdout)

    def stalled_holder(self):
        """A live process in a heavy slot since an hour ago, with no cpu in the fake /proc, as lane-heavy records it."""
        slots = self.tmp / "slots"
        slots.mkdir(mode=0o700, exist_ok=True)
        p = subprocess.Popen(["sleep", "60"])
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        f = open(slots / "heavy.0", "w")
        self.addCleanup(f.close)
        fcntl.flock(f, fcntl.LOCK_EX)
        started = Path(f"/proc/{p.pid}/stat").read_text().rpartition(") ")[2].split()[19]
        (slots / "heavy.0.holder").write_text(
            f"pid={p.pid}\nstart={started}\nsince={int(time.time()) - 3600}\nname=proj/probe\n")
        return p, f

    def test_a_slot_holder_with_no_cpu_wakes_once_and_is_not_killed(self):
        self.check()
        p, f = self.stalled_holder()
        peek = self.check("--peek")
        self.assertIn("CHANGED heavy:", peek.stdout, peek.stderr)
        r = self.check()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"CHANGED heavy: heavy.0 proj/probe pid {p.pid} shows no CPU in its tree; look at "
                      "`~/.agents/bin/lane-heavy --status` first; nothing is killed", r.stdout)
        self.assertEqual(self.check().returncode, 1)   # said once while it stays so
        self.assertIsNone(p.poll())
        f.close()                                      # the slot is given back
        self.assertEqual(self.check().returncode, 1)

    def test_runner_offline_wakes(self):
        self.machine_conf('COORDINATORS=""\nRUNNER_REPOS="o/r"\n')
        self.gh({"runners": {"o/r": [{"name": "r1", "status": "online"}]}})
        self.assertEqual(self.check().returncode, 1)
        self.gh({"runners": {"o/r": [{"name": "r1", "status": "offline"}]}})
        r = self.check()
        self.assertIn("CHANGED runners o/r: offline r1 (was none)", r.stdout)
        self.gh({})  # gh fails: the last known state stands, no flapping
        self.assertEqual(self.check().returncode, 1)

    def test_marks_budget_stopped(self):
        self.playbook(92, 10)
        self.check()
        self.assertTrue(self.marker().is_file())

    def test_failed_budget_state_reported_once(self):
        self.check()
        self.env["PLAYBOOK_CONFIG"] = str(self.tmp / "none.sh")
        r = self.check()
        self.assertIn("CHANGED budget every budget: unknown", r.stdout)
        self.assertNotIn("no longer metered", r.stdout)
        self.playbook(20, 10)
        r = self.check()
        self.assertEqual((r.returncode, r.stdout), (1, ""))

    def test_bad_machine_conf_is_an_error(self):
        import machineconf
        bad = self.conf_dir / 'odd "$name.conf'
        bad.write_text('COORDINATORS="\nunterminated\n')
        with self.assertRaises(machineconf.ConfError):
            machineconf.load(bad)
        bad.write_text("IDLE_MIN=30\n")
        self.assertEqual(machineconf.load(bad)["IDLE_MIN"], 30)

    def test_last_prints_changes(self):
        self.check()
        self.playbook(86, 10)
        changed = self.check().stdout
        r = self.check("--last")
        self.assertEqual(r.returncode, 0)
        self.assertIn(changed.strip(), r.stdout)


SANDBOX_READY = {"ready": True, "steps": [{"step": "bwrap", "state": "ok", "detail": "/usr/bin/bwrap", "fix": ""}]}


class MachineSetupBase(BudgetTest):
    def setUp(self):
        super().setUp()
        self.orca()
        self.systemctl()
        self.gh({"runners": {}})
        self.sandbox_probe(SANDBOX_READY)  # SRT-2: the srt readiness check is a stub here, never a real srt or npm
        self.folder = self.home / "machine"
        self.feed = self.home / ".claude" / "usage-history.jsonl"
        self.feed.parent.mkdir(parents=True)
        self.feed.write_text("{}\n")

    MODELS = ("--machine-coordinator", "claude/sonnet", "--automation-model", "sonnet")

    def owner_opted_out(self):
        """The coordinator starts plainly: `lane-control sandbox off` in this home (SRT-5; a scratch home cannot run
        lane-srt, whose starts are tested in tests/test_srt_mcp.py)."""
        policy = json.loads((ROOT / "core" / "templates" / "sandbox-policy.json").read_text())
        (self.conf_dir / "sandbox-policy.json").write_text(json.dumps({**policy, "sandbox": "off"}) + "\n")

    def sandbox_probe(self, answer):
        """LANE_SANDBOX_PROBE: a stub `sandbox-probe` that logs its arguments and prints `answer` (JSON, or text)."""
        (self.tmp / "sandbox.json").write_text(answer if isinstance(answer, str) else json.dumps(answer))
        write_exec(self.bin / "sandbox-probe-stub", f"""#!/bin/sh
            echo "$@" >> "{self.tmp / 'sandbox.log'}"
            cat "{self.tmp / 'sandbox.json'}"
            """)
        self.env["LANE_SANDBOX_PROBE"] = str(self.bin / "sandbox-probe-stub")

    def setup_machine(self, *args):
        """machine-setup with both models named (there is no default, E1); a flag in args wins over them."""
        return self.bare_setup(*self.MODELS, *args)

    def bare_setup(self, *args, env=None):
        return self.run_script("machine-setup", "--folder", self.folder, "--trust-folder", *args, env=env)

    def creates(self, what) -> list:
        return [c for c in self.orca_calls() if c[:2] == what]

    def automations(self) -> dict:
        out = {}
        for c in self.creates(["automations", "create"]):
            out[c[c.index("--name") + 1]] = c
        return out

class MachineSetupTests(MachineSetupBase):
    def test_writes_machine_conf_from_example(self):
        r = self.setup_machine("--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        conf = self.conf_dir / "machine.conf"
        self.assertEqual(conf.read_text(), (ROOT / "core" / "templates" / "machine.conf.example").read_text())
        self.assertEqual(stat.S_IMODE(conf.stat().st_mode), 0o600)
        self.assertIn("machine.conf: created", r.stdout)
        conf.write_text('COORDINATORS=""\nIDLE_MIN=50\n')
        self.assertIn("machine.conf: exists", self.setup_machine("--no-start").stdout)
        self.assertIn("IDLE_MIN=50", conf.read_text())

    def test_example_conf_has_the_fixed_keys(self):
        import machineconf
        text = (ROOT / "core" / "templates" / "machine.conf.example").read_text()
        for k in ("COORDINATORS", "RUNNER_REPOS", "NIGHT_START=23", "NIGHT_END=7", "IDLE_MIN=45", "RECHECK_MIN=120",
                  "AWAY_HOURS=14"):
            self.assertIn(k, text)
        conf = machineconf.load(ROOT / "core" / "templates" / "machine.conf.example")
        self.assertEqual(machineconf.coordinators(conf), [])
        self.assertEqual((conf["IDLE_MIN"], conf["warnings"]), (45, []))

    def cleanup_rows(self, *rows):
        """Orca's cleanup preview rows: (project, cause) pairs, each a main workspace plus a lane worktree."""
        out = []
        for project, cause in rows:
            ev = lambda c: {"action": "keep", "cause": c}
            out.append({"repoId": f"id-{project}", "repoName": project, "displayName": "main", "path": f"/src/{project}",
                        "evaluation": ev("not-removable")})
            if cause:
                out.append({"repoId": f"id-{project}", "repoName": project, "displayName": "lane",
                            "path": f"/w/{project}/lane", "evaluation": ev(cause)})
        f = self.tmp / "orca.json"
        f.write_text(json.dumps({**json.loads(f.read_text() or "{}"), "cleanup_rows": out}))

    def test_cleanup_rules_off_machine_wide_says_where_to_turn_the_merged_rule_on(self):
        self.cleanup_rows(("alpha", "rules-off"), ("beta", "rules-off"))
        r = self.setup_machine("--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        line = next(l for l in r.stdout.splitlines() if l.startswith("orca cleanup: off"))
        self.assertIn("Settings -> Workspace Cleanup -> Cleanup rules -> 'Delete merged workspaces'", line)
        self.assertIn("alpha", line)
        self.assertIn("beta", line)

    def test_rules_off_is_told_once_machine_wide_naming_both_rules(self):
        self.cleanup_rows(("alpha", "rules-off"), ("beta", "no-rule-matched"))
        out = self.setup_machine("--no-start").stdout
        (off,) = [l for l in out.splitlines() if l.startswith("orca cleanup") and ": off" in l]
        self.assertIn("alpha", off)
        self.assertIn("recommended", off)
        self.assertIn("'Delete released orchestration worker workspaces'", off)
        check = next(l for l in out.splitlines() if l.startswith("orca cleanup workers: check"))
        self.assertIn("beta", check)
        self.assertIn("cannot tell", check)

    def test_a_project_with_cleanup_off_is_named(self):
        self.cleanup_rows(("alpha", "no-rule-matched"), ("beta", "project-off"))
        out = self.setup_machine("--no-start").stdout
        self.assertIn("orca cleanup: off", out)
        self.assertIn("beta", next(l for l in out.splitlines() if l.startswith("orca cleanup: off")))
        self.assertIn("orca cleanup: check", out)

    def test_cleanup_with_some_rule_on_is_check_and_nothing_is_run_or_changed(self):
        self.cleanup_rows(("alpha", "no-rule-matched"))
        out = self.setup_machine("--no-start").stdout
        self.assertIn("orca cleanup: check", out)  # some rule is on; the preview does not say it is the merged one
        self.assertNotIn("orca cleanup: exists", out)
        self.assertEqual([c for c in self.orca_calls() if c[:2] == ["workspace", "cleanup"]],
                         [["workspace", "cleanup", "preview"]])

    def test_on_a_box_the_cleanup_lines_point_at_that_servers_project_rules(self):  # lc-l78.34
        (self.home / ".orca-remote").mkdir()  # the box's marker: its Orca server runs from there
        self.cleanup_rows(("alpha", "rules-off"), ("beta", "no-rule-matched"))
        r = self.setup_machine("--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        lines = [l for l in r.stdout.splitlines() if l.startswith("orca cleanup")]
        self.assertEqual(len(lines), 3, r.stdout)  # off, check, workers check
        for line in lines:
            self.assertIn(f"the Orca server on the box {socket.gethostname()}", line)
            self.assertIn("'Workspace cleanup' section -> 'Custom'", line)
            self.assertNotIn("Settings -> Workspace Cleanup", line)

    def test_an_orca_without_the_cleanup_command_is_skipped_not_a_failure(self):
        r = self.setup_machine("--no-start")  # the stub models no cleanup state: it exits 1
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("orca cleanup: skipped", r.stdout)

    def bd_stub(self, version: str):
        write_exec(self.bin / "bd", f"#!/bin/sh\n[ \"$1\" = version ] && echo 'bd version {version} (ce242a8: HEAD@ce242a8)'\n")

    def path_without_bd(self):
        dirs = [d for d in os.environ["PATH"].split(os.pathsep) if d and not (Path(d) / "bd").exists()]
        return os.pathsep.join([str(self.bin), *dirs])

    def test_bd_missing_says_install(self):
        r = self.bare_setup(*self.MODELS, "--no-start", env={"PATH": self.path_without_bd()})
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("bd: missing", r.stdout)
        self.assertIn("1.0.4", r.stdout)
        self.assertIn("install", r.stdout)

    def test_sandbox_readiness_is_reported_and_changes_nothing(self):
        # SRT-2: machine setup runs the srt readiness check (read only) and says its verdict
        r = self.setup_machine("--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("sandbox (srt): ready (srt works here)", r.stdout)
        args = (self.tmp / "sandbox.log").read_text().split()
        self.assertEqual(args[:4], ["check", "--install", "--json", "--log"])
        self.assertTrue(args[4].endswith("/lane-control/srt-check.log"), args)  # one log, never a temp dir per run
        self.assertTrue(Path(args[4]).is_relative_to(self.home), args)

    def test_sandbox_not_ready_names_each_thing_to_do_and_setup_still_succeeds(self):
        fix = ("add to your NixOS configuration: environment.systemPackages = with pkgs; [ bubblewrap ]; then sudo "
               "nixos-rebuild switch")
        self.sandbox_probe({"ready": False, "log": "/tmp/lc-srt-check-x/probe.log", "steps": [
            {"step": "bwrap", "state": "missing", "detail": "not on PATH", "fix": fix},
            {"step": "socat", "state": "ok", "detail": "/usr/bin/socat", "fix": ""},
            {"step": "launch", "state": "skipped", "detail": "needs the steps above", "fix": ""}]})
        r = self.setup_machine("--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("sandbox (srt): not ready (bwrap missing; launch skipped: agents cannot run under srt until "
                      "this is ready; nothing was changed)", r.stdout)
        self.assertIn(f"sandbox (srt): todo {fix}", r.stdout)
        self.assertIn("sandbox (srt): log /tmp/lc-srt-check-x/probe.log", r.stdout)  # n1: where to look

    def test_an_escape_probe_that_fails_is_named(self):
        # SRT-4: the escape probes run in the check machine setup runs; one that escapes is named, with the log
        self.sandbox_probe({"ready": False, "log": "/tmp/lc-srt-check-x/probe.log", "steps": [
            {"step": "launch", "state": "ok", "detail": "ran", "fix": ""},
            {"step": "escapes", "state": "fail", "detail": "34 of 35 escape probes held; escaped: nested-repo",
             "fix": "an escape probe that fails means the sandbox does not hold that here: do not rely on it for "
                    "agents on this machine; report it with the log /tmp/lc-srt-check-x/probe.log"}]})
        r = self.setup_machine("--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("sandbox (srt): not ready (escapes fail: agents cannot run", r.stdout)
        self.assertIn("sandbox (srt) escape probes: failed (34 of 35 escape probes held; escaped: nested-repo)",
                      r.stdout)
        self.assertIn("sandbox (srt): log /tmp/lc-srt-check-x/probe.log", r.stdout)

    def test_sandbox_policy_is_written_once_and_orcas_custom_command_is_the_owners_step(self):
        # SRT-3: the policy file from the repo's defaults; the custom command per agent printed, Orca never edited
        lsrt = f"{self.home}/.local/share/lane-control/current/core/scripts/lane-srt"
        self.sandbox_probe({"ready": True, "steps": [], "agents": {"orca": [
            {"agent": "claude", "label": "Claude", "custom_command": f"{lsrt} claude", "state": "not set"},
            {"agent": "opencode2", "label": "OpenCode 2", "custom_command": f"{lsrt} opencode2 --standalone",
             "state": "set"}]}})
        r = self.setup_machine("--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        policy = self.conf_dir / "sandbox-policy.json"
        self.assertEqual(json.loads(policy.read_text()), json.loads(
            (ROOT / "core" / "templates" / "sandbox-policy.json").read_text()))
        self.assertIn("sandbox policy: created (~/.config/lane-control/sandbox-policy.json", r.stdout)
        self.assertIn(f"sandbox (orca, Claude): todo (Settings -> Agents -> Claude -> custom command: {lsrt} claude; "
                      "not set. The owner sets it; lane-control never edits Orca's settings)", r.stdout)
        self.assertIn("sandbox (orca, OpenCode 2): exists", r.stdout)
        policy.write_text('{"sandbox": "off"}\n')
        r = self.setup_machine("--no-start")
        self.assertIn("sandbox policy: exists", r.stdout)
        self.assertEqual(policy.read_text(), '{"sandbox": "off"}\n')  # never rewritten

    def test_sandbox_check_that_does_not_answer_is_unknown_not_a_failure(self):
        self.sandbox_probe("Traceback: boom")
        r = self.setup_machine("--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("sandbox (srt): unknown (the readiness check did not answer: JSONDecodeError; run lane-control "
                      "sandbox check)", r.stdout)

    def test_bd_too_old(self):
        self.bd_stub("1.0.3")
        r = self.setup_machine("--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("bd: too old", r.stdout)
        self.assertIn("1.0.4", r.stdout)
        self.assertIn("1.0.3", r.stdout)

    def test_bd_ok(self):
        self.bd_stub("1.0.4")
        self.assertIn("bd: exists", self.setup_machine("--no-start").stdout)
        self.bd_stub("1.2.0")
        self.assertIn("bd: exists", self.setup_machine("--no-start").stdout)

    def test_usage_feed_check(self):
        self.assertIn("usage feed: ok", self.setup_machine("--no-start").stdout)
        age(self.feed, 90)
        r = self.setup_machine("--no-start")
        self.assertIn("usage feed: stale", r.stdout)
        self.assertIn("unknown", r.stdout)
        self.feed.unlink()
        r = self.setup_machine("--no-start")
        self.assertIn("usage feed: missing", r.stdout)
        self.assertIn("status line", r.stdout)
        self.assertIn("night check-ins stay off", r.stdout)
        self.assertIn("a machine with no metered budget needs none", r.stdout)

    def sandbox_ready(self):
        """lane-srt can start an agent here (srtpolicy.ready): a stub of the pinned srt package and stub bwrap, socat,
        rg and node on PATH. Nothing runs them: the test reads the command the terminal would run."""
        import srt
        pkg = self.tmp / "srt-pkg"
        pkg.mkdir()
        (pkg / "package.json").write_text(json.dumps({"version": srt.VERSION}))
        for t in ("bwrap", "socat", "rg", "node"):
            write_exec(self.bin / t, "#!/bin/sh\nexit 0\n")
        self.env["LANE_SRT_PKG"] = str(pkg)

    def test_with_the_sandbox_on_the_machine_coordinator_starts_under_lane_srt(self):
        # r1 m9: no opt-out here: the created terminal's command runs lane-srt before the agent, LANE_ROLE set outside
        self.sandbox_ready()
        r = self.setup_machine()
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("claude under lane-srt", r.stdout)
        (create,) = self.creates(["terminal", "create"])
        import shlex
        cmd = shlex.split(create[create.index("--command") + 1])
        i = cmd.index("claude")
        self.assertEqual(Path(cmd[i - 1]).name, "lane-srt")
        self.assertEqual(cmd[:2], ["env", "LANE_ROLE=machine-coordinator"])
        self.assertEqual(cmd[i:i + 3], ["claude", "--model", "sonnet"])

    def test_with_the_sandbox_on_and_lane_srt_unable_to_run_nothing_starts(self):
        # r1 m9: the refusal: no terminal, and the owner's step and the opt-out are printed
        r = self.setup_machine()
        out = r.stdout + r.stderr
        self.assertIn("lane-srt cannot start an agent here", out)
        self.assertIn("lane-control sandbox off", out)
        self.assertEqual(self.creates(["terminal", "create"]), [])

    def test_starts_claude_machine_coordinator(self):
        self.owner_opted_out()
        r = self.setup_machine()
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        settings = self.folder / ".lane-control" / "settings.md"
        text = settings.read_text()
        self.assertIn(str(self.folder / "notes.md"), text)
        self.assertIn(str(self.home / ".local" / "share" / "lane-control" / "current"), text)  # INST-1
        self.assertNotIn(str(ROOT), text)
        cur = self.home / ".local" / "share" / "lane-control" / "current"
        persona = ":".join([str(cur / "orchestrators" / "native-orca" / "personas" / "machine-coordinator.md"),
                            str(self.folder.resolve() / ".lane-control" / "settings.md"),
                            str(self.folder.resolve() / ".lane-control" / "additions" / "machine-coordinator.md")])
        self.assertTrue((self.folder / "notes.md").is_file())
        settings = json.loads((self.folder / ".claude" / "settings.local.json").read_text())
        self.assertIn("persona-hook.sh", json.dumps(settings["hooks"]["SessionStart"]))
        self.assertEqual(self.creates(["repo", "add"]), [["repo", "add", "--path", str(self.folder), "--kind", "folder"]])
        (create,) = self.creates(["terminal", "create"])
        self.assertEqual(create[2:6], ["--worktree", f"path:{self.folder}", "--title", "machine coordinator"])
        import shlex
        cmd = shlex.split(create[create.index("--command") + 1])
        self.assertEqual(cmd[:3], ["env", "LANE_ROLE=machine-coordinator", f"LANE_PERSONA={persona}"])
        self.assertEqual(cmd[3:6], ["claude", "--model", "sonnet"])
        self.assertEqual(cmd[-2:], ["--name", "machine coordinator"])
        trust = json.loads((self.home / ".claude.json").read_text())
        self.assertTrue(trust["projects"][str(self.folder.resolve())]["hasTrustDialogAccepted"])

    def test_additions_are_read_after_the_persona_never_copied(self):
        add = self.folder / ".lane-control" / "additions" / "machine-coordinator.md"
        add.parent.mkdir(parents=True)
        add.write_text("## This machine\n- Runner box: trial-vps.\n")
        self.setup_machine("--no-start")
        text = (self.folder / ".lane-control" / "settings.md").read_text()
        self.assertIn(f"`{self.folder.resolve() / '.lane-control' / 'additions' / 'machine-coordinator.md'}` when it exists",
                      text)
        self.assertNotIn("trial-vps", text)
        self.assertFalse((self.folder / ".lane-control" / "machine-coordinator.md").exists())

    def test_opencode_machine_coordinator(self):
        self.owner_opted_out()
        r = self.setup_machine("--machine-coordinator", "opencode/anthropic/claude-sonnet-4-5")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        (create,) = self.creates(["terminal", "create"])
        self.assertIn("opencode2 --standalone --auto", create[create.index("--command") + 1])
        self.assertTrue((self.home / ".config" / "opencode" / "plugins" / "lane-persona.js").is_file())
        for bad in ("pi/x", "claude/", "nosuch/x"):
            with self.subTest(bad=bad):
                r = self.setup_machine("--machine-coordinator", bad)
                self.assertEqual(r.returncode, 2, r.stdout)

    def test_any_opencode_provider_is_taken_for_the_machine_coordinator(self):
        # owner 2026-11-24: no refusal by model or provider, OpenCode's hosted ones included
        for spec in ("opencode/opencode-go/deepseek-v4.1-flash", "opencode/opencode/big-pickle", "opencode/litellm/chat"):
            with self.subTest(spec=spec):
                r = self.setup_machine("--machine-coordinator", spec, "--no-start")
                self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
                self.assertNotIn("refused", r.stderr)

    def shell_terminal(self):
        self.orca({"terminals": [{"handle": "term_1", "title": "machine coordinator", "worktreePath": str(self.folder),
                                  "agentIdentity": "claude"}]})

    def agent_process(self, pid, argv, env):
        d = self.proc / str(pid)
        d.mkdir()
        (d / "cmdline").write_bytes(b"".join(a.encode() + b"\0" for a in argv))
        (d / "environ").write_bytes(b"".join(f"{k}={v}".encode() + b"\0" for k, v in env.items()))
        self.folder.mkdir(exist_ok=True)
        (d / "cwd").symlink_to(self.folder)

    def test_a_titled_terminal_with_no_agent_is_not_a_running_coordinator(self):  # lc-l78.32
        self.owner_opted_out()
        self.shell_terminal()
        r = self.setup_machine()
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        line = next(l for l in r.stdout.splitlines() if l.startswith("machine coordinator: recorded but dead"))
        self.assertIn("orca-ide terminal close --terminal term_1", line)
        self.assertEqual(len(self.creates(["terminal", "create"])), 1)
        self.assertEqual(self.creates(["terminal", "close"]), [])

    @unittest.skipIf(os.geteuid() == 0, "root reads every file")
    def test_a_restored_machine_coordinator_that_cannot_be_read_is_never_doubled(self):  # lc-l78.32, review B1
        self.shell_terminal()
        self.agent_process(4101, ["claude", "--plugin-dir", "/x", "--resume",
                                     "aaaa0000-1111-4222-8333-444455556666"], {})
        (self.proc / "4101" / "environ").chmod(0)
        r = self.setup_machine()
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("machine coordinator: cannot tell", r.stdout)
        self.assertEqual(self.creates(["terminal", "create"]), [])

    def test_running_coordinator_not_restarted(self):
        self.shell_terminal()
        self.agent_process(4001, ["claude"], {"LANE_ROLE": "machine-coordinator"})
        r = self.setup_machine()
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(self.creates(["terminal", "create"]), [])
        self.assertIn("machine coordinator: exists", r.stdout)

    def test_the_folder_gets_a_persona_anchor_that_automations_ignore(self):  # lc-l78.2
        r = self.setup_machine("--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("persona anchor: created", r.stdout)
        self.assertFalse((self.folder / "CLAUDE.md").exists())
        text = " ".join((self.folder / "CLAUDE.local.md").read_text().split())
        persona = self.home / ".local" / "share" / "lane-control" / "current" / "orchestrators" / "native-orca" / \
            "personas" / "machine-coordinator.md"
        settings = self.folder.resolve() / ".lane-control" / "settings.md"
        for needed in (str(persona), str(settings), "in full and in that order before anything else", "machine coordinator", "automation",
                       "night manager", "lane sweep", "machine check", "Task", "ignore this note"):
            self.assertIn(needed, text)
        self.assertIn("persona anchor: exists", self.setup_machine("--no-start").stdout)

    def test_the_owners_own_instruction_files_in_the_machine_folder_are_kept(self):
        self.folder.mkdir()
        (self.folder / "CLAUDE.md").write_text("My caps: two lanes.\n")
        (self.folder / "CLAUDE.local.md").write_text("Local: two lanes.\n")
        self.assertIn("persona anchor: updated", self.setup_machine("--no-start").stdout)
        self.assertEqual((self.folder / "CLAUDE.md").read_text(), "My caps: two lanes.\n")
        text = (self.folder / "CLAUDE.local.md").read_text()
        self.assertTrue(text.startswith("<!-- lane-control:persona-anchor begin"))
        self.assertTrue(text.endswith("Local: two lanes.\n"), text)

    def machine_git(self, *args):
        return subprocess.run(["git", "-C", str(self.folder), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                              check=True, capture_output=True, text=True).stdout

    def own_repo(self, root=None):
        root = root or self.folder
        root.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(root)], check=True)

    def test_in_the_owners_git_repo_the_anchor_never_shows(self):  # review m2
        self.own_repo()
        for _ in range(2):
            r = self.setup_machine("--no-start")
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertTrue((self.folder / "CLAUDE.local.md").is_file())
        self.assertNotIn("CLAUDE", self.machine_git("status", "--porcelain", "--untracked-files=all"))
        exclude = (self.folder / ".git" / "info" / "exclude").read_text()
        self.assertEqual(exclude.count("/CLAUDE.local.md\n"), 1)
        self.assertIn(".git/info/exclude", r.stdout)

    def test_a_folder_inside_a_repo_and_one_that_already_ignores_it(self):
        self.own_repo(self.folder.parent / "outer")
        self.folder = self.folder.parent / "outer" / "mc"
        self.assertEqual(self.setup_machine("--no-start").returncode, 0)
        self.assertNotIn("CLAUDE", self.machine_git("status", "--porcelain", "--untracked-files=all"))
        self.assertIn("/mc/CLAUDE.local.md\n", (self.folder.parent / ".git" / "info" / "exclude").read_text())
        (self.folder.parent / ".git" / "info" / "exclude").write_text("")
        (self.folder / ".gitignore").write_text("CLAUDE.local.md\n")
        self.assertEqual(self.setup_machine("--no-start").returncode, 0)
        self.assertNotIn("CLAUDE", (self.folder.parent / ".git" / "info" / "exclude").read_text())

    def test_a_committed_or_unhideable_anchor_file_is_not_written(self):
        self.own_repo()
        (self.folder / "CLAUDE.local.md").write_text("theirs\n")
        self.machine_git("add", "-f", "CLAUDE.local.md")
        self.machine_git("commit", "-q", "-m", "theirs")
        r = self.setup_machine("--no-start")
        self.assertIn("persona anchor: skipped", r.stdout)
        self.assertIn("committed", r.stdout)
        self.assertEqual((self.folder / "CLAUDE.local.md").read_text(), "theirs\n")
        self.machine_git("rm", "-q", "CLAUDE.local.md")
        self.machine_git("commit", "-q", "-m", "gone")
        (self.folder / ".gitignore").write_text("!CLAUDE.local.md\n")  # wins over .git/info/exclude
        r = self.setup_machine("--no-start")
        self.assertIn("persona anchor: skipped", r.stdout)
        self.assertFalse((self.folder / "CLAUDE.local.md").exists())

    def test_check_reports_the_machine_anchor_and_changes_nothing(self):
        def tree():
            return {str(p): p.read_bytes() for p in self.home.rglob("*") if p.is_file() and not p.is_symlink()}
        before = tree()
        r = self.setup_machine("--check")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("check persona: missing", r.stdout)
        self.assertIn("check persona anchor: missing", r.stdout)
        self.assertEqual(tree(), before)  # nothing installed, written or created
        self.assertFalse(self.folder.exists())
        self.assertEqual(self.orca_calls(), [])
        self.assertEqual(self.systemctl_calls(), [])
        self.assertEqual(self.setup_machine("--no-start").returncode, 0)
        r = self.setup_machine("--check")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("check persona anchor: ok", r.stdout)
        f = self.folder / "CLAUDE.local.md"
        f.write_text(f.read_text().replace("in full", "partly"))
        r = self.setup_machine("--check")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("check persona anchor: stale", r.stdout)

    def test_check_reads_this_machine_only(self):
        r = self.setup_machine("--check", "--host", "trial-vps")
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("project-setup --check", r.stderr)

    def test_creates_four_automations(self):
        r = self.setup_machine("--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        a = self.automations()
        self.assertEqual(set(a), {"night manager", "lane sweep", "machine check", "away watchdog"})
        triggers = {"night manager": "37 * * * *", "lane sweep": "17 */3 * * *", "machine check": "*/30 * * * *",
                    "away watchdog": "*/15 * * * *"}
        import shlex
        s = self.home / ".local" / "share" / "lane-control" / "current" / "core" / "scripts"  # INST-1: the install
        prechecks = {"night manager": shlex.quote(f"{s}/night-precheck"),
                     "lane sweep": shlex.quote(f"{s}/lane-sweep") + " --precheck",
                     "machine check": shlex.quote(f"{s}/machine-check"),
                     "away watchdog": shlex.quote(f"{s}/away-watchdog")}
        for name, c in a.items():
            with self.subTest(name=name):
                def opt(k):
                    return c[c.index(k) + 1]
                self.assertEqual(opt("--trigger"), triggers[name])
                self.assertEqual(opt("--precheck"), prechecks[name])
                self.assertEqual(opt("--provider"), "claude")
                self.assertIn("--extra-agent-args=--model sonnet", c)
                self.assertEqual(opt("--workspace"), f"path:{self.folder}")
                self.assertEqual(opt("--workspace-mode"), "existing")
                self.assertGreaterEqual(int(opt("--precheck-timeout")), 120)
                self.assertIn("--enabled", c)
                self.assertNotIn("--apply", opt("--prompt"))
        self.assertIn("night-manager.md", a["night manager"][a["night manager"].index("--prompt") + 1])
        watch = a["away watchdog"][a["away watchdog"].index("--prompt") + 1]
        self.assertIn("away-watchdog", watch)
        self.assertIn("--send once", watch)
        self.assertIn("--last", watch)
        self.assertIn("by a name or a title", watch)

    def test_automations_take_the_opencode_form_on_a_machine_without_claude(self):
        # lc-mrz: Orca takes no extra agent args for OpenCode, so the model is OpenCode's own default (and no
        # automation model is asked for: Claude never runs them here)
        for args in (["--automation-provider", "opencode"], ["--machine-coordinator", "opencode/litellm/chat"]):
            with self.subTest(args=args):
                self.orca({})
                r = self.setup_machine("--no-start", *args)
                self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
                a = self.automations()
                self.assertEqual(set(a), {"night manager", "lane sweep", "machine check", "away watchdog"})
                for name, c in a.items():
                    self.assertEqual(c[c.index("--provider") + 1], "opencode2", name)
                    self.assertFalse([x for x in c if x.startswith("--extra-agent-args")], name)
                self.assertIn("OpenCode's own default model", r.stdout)
                if "--machine-coordinator" in args:
                    self.assertIn("litellm/chat", r.stdout)  # named, so the owner can make it OpenCode's default

    def test_an_automation_id_orca_does_not_know_creates_nothing_and_the_rest_still_runs(self):
        # review m5: opencode2 is read from Orca 1.4.268's own code, not from a live create; a wrong id must not leave
        # machine-setup half done
        self.orca({"unknown_providers": ["opencode2"]})
        r = self.setup_machine("--no-start", "--automation-provider", "opencode")
        self.assertEqual(r.returncode, 1, r.stderr + r.stdout)
        self.assertEqual(json.loads((self.tmp / "orca.json").read_text())["automations"], [])  # none was created
        self.assertIn("automations: failed", r.stdout)
        self.assertIn("Unknown provider: opencode2", r.stdout)
        self.assertIn("unverified", r.stdout)
        self.assertIn("ci-presence timer:", r.stdout)  # the step after the automations still ran
        self.assertEqual(len([c for c in self.orca_calls() if c[:2] == ["automations", "create"]]), 1)

    def test_the_opencode_model_note_comes_only_with_a_new_automation_and_says_what_to_set(self):
        # review n2
        self.orca({})
        r = self.setup_machine("--no-start", "--automation-provider", "opencode")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn('set "model" in OpenCode\'s config to a <provider>/<model>', r.stdout)
        again = self.setup_machine("--no-start", "--automation-provider", "opencode")
        self.assertEqual(again.returncode, 0, again.stderr + again.stdout)
        self.assertNotIn("OpenCode's own default model", again.stdout)

    def test_the_automation_provider_flag_wins_and_is_checked(self):
        r = self.setup_machine("--no-start", "--machine-coordinator", "opencode/litellm/chat",
                               "--automation-provider", "claude")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        for c in self.automations().values():
            self.assertEqual(c[c.index("--provider") + 1], "claude")
            self.assertIn("--extra-agent-args=--model sonnet", c)
        r = self.setup_machine("--automation-provider", "pi")
        self.assertEqual(r.returncode, 2)

    def test_rerun_is_idempotent(self):
        self.owner_opted_out()
        self.setup_machine()
        self.agent_process(4001, ["claude", "--name", "machine coordinator"],  # the one it started runs
                           {"LANE_ROLE": "machine-coordinator"})
        n = len(self.orca_calls())
        self.assertEqual(len(self.automations()), 4)
        r = self.setup_machine()
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        later = self.orca_calls()[n:]
        self.assertEqual([c for c in later if c[1:2] in (["create"], ["add"])], [])
        for line in ("night manager: exists", "lane sweep: exists", "machine check: exists", "away watchdog: exists",
                     "machine coordinator: exists", "ci-presence timer: exists"):
            self.assertIn(line, r.stdout)

    def test_installs_ci_presence_timer(self):
        r = self.setup_machine("--no-start")
        units = self.home / ".config" / "systemd" / "user"
        svc = (units / "ci-presence.service").read_text()
        lc = self.home / ".local" / "share" / "lane-control" / "current"  # INST-1: the install, not the checkout
        self.assertIn(f'ExecStart=/usr/bin/env bash "{lc}/core/scripts/ci-presence"', svc)
        self.assertNotIn("@REPO@", svc)
        self.assertNotIn("@PATH@", svc)
        self.assertTrue((units / "ci-presence.timer").is_file())
        calls = self.systemctl_calls()
        self.assertIn(["--user", "daemon-reload"], calls)
        self.assertIn(["--user", "enable", "--now", "ci-presence.timer"], calls)
        self.assertIn("ci-presence timer: created", r.stdout)

    def test_no_systemd_warns_and_continues(self):
        self.systemctl({"down": True})
        r = self.setup_machine("--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("ci-presence timer: skipped", r.stdout)
        self.assertEqual(len(self.automations()), 4)
        self.assertFalse((self.home / ".config" / "systemd" / "user" / "ci-presence.timer").exists())

    def test_no_start(self):
        r = self.setup_machine("--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(self.creates(["terminal", "create"]), [])
        self.assertIn("machine coordinator: skipped", r.stdout)
        self.assertTrue((self.folder / ".lane-control" / "settings.md").is_file())

    def test_warns_when_run_from_a_lane_worktree(self):
        import importlib.machinery
        import importlib.util
        loader = importlib.machinery.SourceFileLoader("machine_setup", str(SCRIPTS / "machine-setup"))
        spec = importlib.util.spec_from_loader("machine_setup", loader)
        ms_ = importlib.util.module_from_spec(spec)
        loader.exec_module(ms_)
        git = dict(self.env, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@e", GIT_COMMITTER_NAME="t",
                   GIT_COMMITTER_EMAIL="t@e", GIT_CONFIG_GLOBAL="/dev/null")
        main = self.tmp / "lc"
        subprocess.run(["git", "init", "-q", str(main)], check=True, env=git)
        subprocess.run(["git", "-C", str(main), "commit", "-q", "--allow-empty", "-m", "x"], check=True, env=git)
        subprocess.run(["git", "-C", str(main), "worktree", "add", "-q", str(self.tmp / "lane"), "-b", "l"],
                       check=True, env=git)
        self.assertIsNone(ms_.lane_worktree_warning(main))
        self.assertIn(str(main), ms_.lane_worktree_warning(self.tmp / "lane"))
        self.assertIsNone(ms_.lane_worktree_warning(self.tmp))  # not git at all (a copy on a host)

    def lane_control_copy(self, dest: Path) -> Path:
        """A copy of what machine-setup needs, outside any git repo (or inside one the caller makes)."""
        import shutil
        ignore = shutil.ignore_patterns("__pycache__")
        dest.mkdir(parents=True)
        (dest / ".lane-control-root").write_text((ROOT / ".lane-control-root").read_text())
        shutil.copytree(ROOT / "core", dest / "core", ignore=ignore, symlinks=True)
        shutil.copytree(ROOT / "orchestrators", dest / "orchestrators", ignore=ignore, symlinks=True)
        return dest

    def setup_from(self, root: Path, *args):
        e = dict(self.env)
        return subprocess.run([str(root / "core" / "scripts" / "machine-setup"), "--folder", str(self.folder),
                               "--trust-folder", *self.MODELS, *args], env=e, capture_output=True, text=True,
                              timeout=60)

    def test_existing_automation_with_an_old_path_is_repaired(self):
        copy = self.lane_control_copy(self.tmp / "lc")
        old = ("Run /gone/core/scripts/lane-sweep --changes: the lane findings that are new since the last sweep (it "
               "removes nothing). Send each line to the coordinator its owner= names, the way the Messages section of "
               "/gone/orchestrators/native-orca/night-manager.md says; a line without an owner goes to the machine "
               "coordinator. Then end.")  # an earlier lane-control's own prompt, from a checkout since moved
        self.orca({"automations": [{"id": "a1", "name": "lane sweep", "prompt": old,
                                    "precheck": {"command": "/gone/core/scripts/lane-sweep --precheck",
                                                 "timeoutSeconds": 60}}]})
        r = self.setup_from(copy, "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        (edit,) = self.creates(["automations", "edit"])
        self.assertEqual(edit[2], "a1")
        import shlex
        scripts = copy.resolve() / "core" / "scripts"
        self.assertEqual(edit[edit.index("--precheck") + 1], shlex.quote(f"{scripts}/lane-sweep") + " --precheck")
        self.assertEqual(edit[edit.index("--precheck-timeout") + 1], "600")
        self.assertEqual(edit[edit.index("--prompt") + 1], old.replace("/gone", str(copy.resolve())))
        self.assertIn("lane sweep: repaired", r.stdout)
        self.assertNotIn("lane sweep", self.automations())
        n = len(self.orca_calls())
        self.assertIn("lane sweep: exists", self.setup_from(copy, "--no-start").stdout)
        self.assertEqual([c for c in self.orca_calls()[n:] if c[1:2] in (["edit"], ["create"])], [])

    def test_a_disabled_machine_check_is_switched_back_on_and_the_others_are_left(self):
        # lc-0hb: the budget step watcher runs whatever the owner's presence; one switched off when they came back is
        # put back by machine-setup. A disabled night manager is the owner's own choice and stays as it is.
        self.assertEqual(self.setup_machine("--no-start").returncode, 0)
        f = self.tmp / "orca.json"
        st = json.loads(f.read_text())
        for x in st["automations"]:
            x["enabled"] = x["name"] not in ("machine check", "night manager")
        f.write_text(json.dumps(st))
        n = len(self.orca_calls())
        r = self.setup_machine("--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        edits = [c for c in self.orca_calls()[n:] if c[:2] == ["automations", "edit"]]
        (edit,) = edits
        check = next(x for x in json.loads(f.read_text())["automations"] if x["name"] == "machine check")
        self.assertEqual(edit[2], check["id"])
        self.assertIn("--enabled", edit)
        self.assertNotIn("--prompt", edit)  # nothing else about it changes
        self.assertIn("machine check: restored", r.stdout)
        self.assertNotIn("--trigger", edit)  # the schedule was fine
        got = {x["name"]: x["enabled"] for x in json.loads(f.read_text())["automations"]}
        self.assertEqual(got, {"night manager": False, "lane sweep": True, "machine check": True, "away watchdog": True})
        n = len(self.orca_calls())
        self.assertIn("machine check: exists", self.setup_machine("--no-start").stdout)
        self.assertEqual([c for c in self.orca_calls()[n:] if c[1:2] in (["edit"], ["create"])], [])

    def test_a_machine_check_whose_schedule_was_edited_gets_it_back(self):
        # review m5: the 2026-11-20 miss was a night-only check; Orca's record keeps the cron as given in `rrule`
        self.assertEqual(self.setup_machine("--no-start").returncode, 0)
        f = self.tmp / "orca.json"
        for bad in ("17 3 * * *", "*/30 0-6 * * *", "*/30 * * * 1-5", "FREQ=DAILY;BYHOUR=3", "0 */6 * * *"):
            st = json.loads(f.read_text())
            check = next(x for x in st["automations"] if x["name"] == "machine check")
            check["rrule"] = bad
            f.write_text(json.dumps(st))
            n = len(self.orca_calls())
            r = self.setup_machine("--no-start")
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
            (edit,) = [c for c in self.orca_calls()[n:] if c[:2] == ["automations", "edit"]]
            self.assertEqual(edit[edit.index("--trigger") + 1], "*/30 * * * *", bad)
            self.assertNotIn("--enabled", edit)  # it was on
            self.assertIn("machine check: restored", r.stdout, bad)
            self.assertEqual(next(x for x in json.loads(f.read_text())["automations"]
                                  if x["name"] == "machine check")["rrule"], "*/30 * * * *")
        for fine in ("*/15 * * * *", "5 * * * *", "0,30 * * * *", "*/30 * * * *", None):  # hourly or more often: the owner's
            st = json.loads(f.read_text())
            check = next(x for x in st["automations"] if x["name"] == "machine check")
            check.pop("rrule", None) if fine is None else check.update(rrule=fine)
            f.write_text(json.dumps(st))
            n = len(self.orca_calls())
            self.assertIn("machine check: exists", self.setup_machine("--no-start").stdout, fine)
            self.assertEqual([c for c in self.orca_calls()[n:] if c[1:2] == ["edit"]], [], fine)
        st = json.loads(f.read_text())  # another automation's schedule is not ours to restore
        next(x for x in st["automations"] if x["name"] == "lane sweep")["rrule"] = "0 4 * * *"
        f.write_text(json.dumps(st))
        n = len(self.orca_calls())
        self.setup_machine("--no-start")
        self.assertEqual([c for c in self.orca_calls()[n:] if c[1:2] == ["edit"]], [])

    def test_no_repair_from_a_lane_worktree(self):
        git = dict(self.env, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@e", GIT_COMMITTER_NAME="t",
                   GIT_COMMITTER_EMAIL="t@e", GIT_CONFIG_GLOBAL="/dev/null")
        main = self.lane_control_copy(self.tmp / "lc-main")
        for cmd in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "x"],
                    ["worktree", "add", "-q", str(self.tmp / "lc-lane"), "-b", "lane"]):
            subprocess.run(["git", "-C", str(main), *cmd], check=True, env=git, capture_output=True)
        self.orca({"automations": [{"id": "a1", "name": "lane sweep", "prompt": "old prompt",
                                    "precheck": {"command": "/main/lane-sweep --precheck", "timeoutSeconds": 600}}]})
        r = self.setup_from(self.tmp / "lc-lane", "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(self.creates(["automations", "edit"]), [])
        self.assertIn("lane sweep: left as it is", r.stdout)
        self.assertIn("lane worktree", r.stdout)

    def old_machine_coordinator(self, folder):
        """An existing machine coordinator, in a folder of its own, set up by an older version or by hand."""
        own = folder / ".lane-control"
        (own / "additions").mkdir(parents=True)
        (own / "machine-coordinator.md").write_text("---\nname: machine-coordinator\nrole: machine-coordinator\n"
                                                    "agent: claude\nmodel: opus\n---\nold text\n")
        (own / "additions" / "machine-coordinator.md").write_text("## This machine\n- Two lanes at most.\n")
        (folder / "notes.md").write_text("owner: caps\n")
        return own

    def test_refresh_in_any_folder_moves_an_older_render_keeps_its_files_and_adopts_its_automations(self):
        # EASE-2 (lc-kljk): a persona-only render for an existing machine coordinator, wherever it lives
        folder = self.tmp / "elsewhere" / "mc"
        own = self.old_machine_coordinator(folder)
        self.orca({"automations": [automation("nm", "Night-Manager", folder), automation("ou", "orca-update", folder)]})
        copy = self.lane_control_copy(self.tmp / "lc")  # not a lane worktree, so records are repaired
        r = subprocess.run([str(copy / "core" / "scripts" / "machine-setup"), "--refresh", "--folder", str(folder)],
                           env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("agent: claude\nmodel: opus\n", (own / "settings.md").read_text())  # its own pin, kept
        moved = (own / "machine-coordinator.md").read_text()
        self.assertTrue(moved.startswith("<!-- lane-control: moved -->\n"), moved)
        self.assertIn(str(own / "settings.md"), moved)
        self.assertEqual((own / "additions" / "machine-coordinator.md").read_text(), "## This machine\n- Two lanes at most.\n")
        self.assertEqual((folder / "notes.md").read_text(), "owner: caps\n")
        self.assertIn("<!-- lane-control:persona-anchor begin", (folder / "CLAUDE.local.md").read_text())
        noted = json.loads((self.conf_dir / "machine.json").read_text())
        self.assertEqual(noted["folder"], str(folder.resolve()))
        self.assertEqual(self.creates(["automations", "create"]), [])  # none made, the night manager adopted
        self.assertEqual(self.creates(["automations", "edit"]), [])  # its prompt is the owner's own: kept
        self.assertIn("night manager: adopted (automation 'Night-Manager', nm", r.stdout)
        self.assertIn("night manager: left as it is (automation nm: its precheck and prompt are the owner's own, kept",
                      r.stdout)
        self.assertIn("machine check: missing", r.stdout)
        self.assertIn("left as they are (not lane-control's: orca-update)", r.stdout)
        self.assertEqual(self.creates(["terminal", "create"]), [])

    def test_refresh_dry_run_says_what_would_change_and_writes_nothing(self):
        folder = self.tmp / "elsewhere" / "mc"
        self.old_machine_coordinator(folder)
        self.orca({})

        def tree():
            return {str(p): p.read_bytes() for p in [*self.tmp.rglob("*")] if p.is_file() and not p.is_symlink()
                    and p.name not in ("orca.json", "orca.log")}  # the stub's own state, rewritten when it is read
        before = tree()
        r = self.run_script("machine-setup", "--refresh", "--dry-run", "--folder", folder)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        for needle in ("would create", "would be moved", "machine check: missing", "dry-run: done"):
            self.assertIn(needle, r.stdout, needle)
        self.assertEqual(tree(), before)
        self.assertEqual(self.orca_calls(), [["automations", "list"]])  # read only
        r = self.run_script("machine-setup", "--dry-run", "--folder", folder)
        self.assertEqual(r.returncode, 2, r.stdout)

    def test_automations_of_the_same_name_are_adopted_not_doubled(self):
        # EASE-2 (lc-kljk): an existing machine coordinator's own automations are taken by name (case, '-' and '_'
        # aside) and repaired in place; one that is not lane-control's is named and left as it is
        self.orca({"automations": [automation("old-nm", "night-manager", self.folder),
                                   automation("old-ls", "Lane_Sweep", self.folder),
                                   automation("ou", "orca-update", self.folder)]})
        r = self.setup_from(self.lane_control_copy(self.tmp / "lc"), "--no-start")  # not a lane: records repaired
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(set(self.automations()), {"machine check", "away watchdog"})  # the two made new
        self.assertEqual(self.creates(["automations", "edit"]), [])  # hand-made prompts are the owner's: kept
        self.assertIn("night manager: adopted (automation 'night-manager', old-nm", r.stdout)
        self.assertIn("lane sweep: adopted (automation 'Lane_Sweep', old-ls", r.stdout)
        self.assertIn("automations: left as they are (not lane-control's: orca-update)", r.stdout)
        self.assertNotIn("automations remove", r.stdout)

    def test_refresh_never_overwrites_a_hand_edited_prompt_and_the_dry_run_names_each_change(self):
        # review r1 M3: an automation's prompt is replaced only when it is exactly an earlier lane-control's own; the
        # precheck is repaired when it runs our script from another tree; another folder's automation is not ours
        folder = self.tmp / "elsewhere" / "mc"
        self.old_machine_coordinator(folder)
        copy = self.lane_control_copy(self.tmp / "lc")
        old_watch = ("Run /old/core/scripts/away-watchdog --last. Its UNADDRESSED lines are away-improve problems that "
                     "reached nobody who can act (the watchdog sends everything else itself). Add them, dated, to "
                     "notes.md in this folder and end your answer with them unchanged, so the owner sees them in this "
                     "run. Send nothing to anyone by a name or a title; merge, start or stop nothing. Then end.")
        self.orca({"automations": [
            automation("h1", "night-manager", folder, "hand made",
                       {"command": "/old/core/scripts/night-precheck", "timeoutSeconds": 120}),
            automation("w1", "away watchdog", folder, old_watch,
                       {"command": "/old/core/scripts/away-watchdog", "timeoutSeconds": 300}),
            automation("c1", "machine check", folder, "mine", {"command": "my-own-check", "timeoutSeconds": 5}),
            automation("x1", "Lane_Sweep", self.tmp / "other", "another workspace's")]})

        def refresh(*more):
            return subprocess.run([str(copy / "core" / "scripts" / "machine-setup"), "--refresh", "--folder",
                                   str(folder), *more], env=self.env, capture_output=True, text=True, timeout=60)
        r = refresh("--dry-run")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(self.creates(["automations", "edit"]), [])
        out = r.stdout
        self.assertIn("night manager: would be repaired (automation h1: precheck", out)
        self.assertIn("night manager: left as it is (automation h1: its prompt is the owner's own", out)
        self.assertIn("away watchdog: would be repaired (automation w1: precheck, prompt", out)
        self.assertIn("machine check: left as it is (automation c1: its precheck and prompt are the owner's own", out)
        self.assertIn("lane sweep: missing", out)
        self.assertIn("Lane_Sweep", out)  # named, in its own folder, not adopted
        r = refresh()
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        edits = {e[2]: e for e in self.creates(["automations", "edit"])}
        self.assertEqual(set(edits), {"h1", "w1"}, r.stdout)
        self.assertNotIn("--prompt", edits["h1"])
        self.assertIn("night-precheck", edits["h1"][edits["h1"].index("--precheck") + 1])
        self.assertIn("away-watchdog --send once", edits["w1"][edits["w1"].index("--prompt") + 1])
        got = {a["id"]: a["prompt"] for a in json.loads((self.tmp / "orca.json").read_text())["automations"]}
        self.assertEqual((got["h1"], got["c1"], got["x1"]), ("hand made", "mine", "another workspace's"))

    def machine_setup_module(self):
        import importlib.machinery
        import importlib.util
        loader = importlib.machinery.SourceFileLoader("machine_setup", str(SCRIPTS / "machine-setup"))
        mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("machine_setup", loader))
        loader.exec_module(mod)
        return mod

    def test_this_folders_automation_wins_over_another_folders_and_the_folder_is_read_as_real_orca_gives_it(self):
        # review r2 M1: Orca 1.4.286 names the folder in runContext.path and workspaceId, never workspace.path; a
        # same-named row of another folder listed first must not hide this folder's own, nor be adopted when it is not
        # lane-control's; this folder's other automations (orca-update) are named
        folder = self.tmp / "elsewhere" / "mc"
        self.old_machine_coordinator(folder)
        other = self.tmp / "other"
        theirs = self.machine_setup_module().automation_specs(Path("/old/lc"))[0]  # night manager, lane-control's own
        self.orca({"automations": [
            automation("x1", "night manager", other, theirs[4], {"command": theirs[2], "timeoutSeconds": 120}),
            automation("aw", "away watchdog", other, "someone else's watchdog"),
            automation("h1", "Night-Manager", folder, "hand made"),
            automation("ou", "orca-update", folder)]})
        r = self.run_script("machine-setup", "--refresh", "--dry-run", "--folder", folder)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        out = r.stdout
        self.assertIn("night manager: would be adopted (automation 'Night-Manager', h1", out)
        self.assertNotIn("automation x1", out)  # not adopted: this folder has its own
        self.assertIn(f"night manager (x1, {other})", out)
        self.assertIn(f"away watchdog (aw, {other})", out)  # another folder's, not lane-control's: named, not adopted
        self.assertIn("away watchdog: missing", out)
        self.assertIn("left as they are (not lane-control's: orca-update)", out)

    def test_an_owners_guard_or_sentence_inside_lane_controls_text_is_kept_with_the_diff_to_apply_by_hand(self):
        # review r2 M2: a text that is not exactly one lane-control wrote (for some tree) is the owner's: never edited,
        # said in one line with the change lane-control would make, to apply by hand
        folder = self.tmp / "elsewhere" / "mc"
        self.old_machine_coordinator(folder)
        ms_ = self.machine_setup_module()
        night, sweep = ms_.automation_specs(Path("/opt/lc/current"))[:2]
        added = "Never push after midnight and page me on red CI. "
        own_prompt = night[4].replace("lane-control is /opt/lc/current. ", "lane-control is /opt/lc/current. " + added)
        spaced = ms_.automation_specs(Path("/srv/a b/lc"))[1]  # lane-control's own, quoted for its space
        self.orca({"automations": [
            automation("n1", "night manager", folder, own_prompt,
                       {"command": "/usr/bin/test ! -e /tmp/hold && /opt/lc/current/core/scripts/night-precheck",
                        "timeoutSeconds": 120}),
            automation("s1", "lane sweep", folder, spaced[4], {"command": spaced[2], "timeoutSeconds": 600})]})
        copy = self.lane_control_copy(self.tmp / "lc")
        r = subprocess.run([str(copy / "core" / "scripts" / "machine-setup"), "--refresh", "--folder", str(folder)],
                           env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        edits = {e[2]: e for e in self.creates(["automations", "edit"])}
        self.assertEqual(set(edits), {"s1"}, r.stdout)  # lane-control's own, from a tree with a space: repaired
        self.assertIn("--prompt", edits["s1"])
        line = [x for x in r.stdout.splitlines() if x.startswith("night manager: left as it is")]
        self.assertEqual(len(line), 1, r.stdout)
        line = line[0]
        self.assertIn("its precheck and prompt are the owner's own, kept", line)
        self.assertIn("by hand", line)
        self.assertIn("[-/usr/bin/test ! -e /tmp/hold && /opt/lc/current/core/scripts/night-precheck-]", line)
        self.assertIn(f"{{+{copy}/core/scripts/night-precheck+}}", line)
        self.assertIn("[-/opt/lc/current. Never push after midnight and page me on red CI.-]", line)
        got = {a["id"]: a for a in json.loads((self.tmp / "orca.json").read_text())["automations"]}
        self.assertEqual(got["n1"]["prompt"], own_prompt)
        self.assertIn("/tmp/hold", got["n1"]["precheck"]["command"])
        repaired = [x for x in r.stdout.splitlines() if x.startswith("lane sweep: repaired")]
        self.assertTrue(repaired and "[-'/srv/a b/lc/core/scripts/lane-sweep'" in repaired[0], r.stdout)

    def test_refresh_dry_run_names_the_persona_hook_and_the_install_the_real_run_makes(self):
        # review r2 m1: from a main checkout the real run installs it and moves current, and writes the persona hook
        folder = self.tmp / "elsewhere" / "mc"
        self.old_machine_coordinator(folder)
        git = dict(self.env, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@e", GIT_COMMITTER_NAME="t",
                   GIT_COMMITTER_EMAIL="t@e", GIT_CONFIG_GLOBAL="/dev/null")
        main = self.lane_control_copy(self.tmp / "lc-main")
        for cmd in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "x"]):
            subprocess.run(["git", "-C", str(main), *cmd], check=True, env=git, capture_output=True)
        head = subprocess.run(["git", "-C", str(main), "rev-parse", "HEAD"], capture_output=True, text=True,
                              env=git).stdout.strip()
        r = subprocess.run([str(main / "core" / "scripts" / "machine-setup"), "--refresh", "--dry-run", "--folder",
                            str(folder)], env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn(f"lane-control: would be installed ({head[:12]} from {main}", r.stdout)
        self.assertIn("current moves", r.stdout)
        self.assertIn(f"persona hook: would be written ({folder / '.claude' / 'settings.local.json'}", r.stdout)
        self.assertFalse((folder / ".claude").exists())
        self.assertFalse((self.home / ".local" / "share" / "lane-control").exists())

    def test_older_ci_timer_is_reported_not_fought(self):
        self.systemctl({"slices": {"ci-cpu.timer": {"LoadState": "loaded"}}})
        r = self.setup_machine("--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("ci-presence timer: found older", r.stdout)
        self.assertIn("systemctl --user disable --now ci-cpu.timer", r.stdout)
        self.assertFalse((self.home / ".config" / "systemd" / "user" / "ci-presence.timer").exists())
        self.assertNotIn(["--user", "enable", "--now", "ci-presence.timer"], self.systemctl_calls())

    def test_unfilled_machine_conf_is_named(self):
        r = self.setup_machine("--no-start")
        self.assertIn("lists no coordinators", r.stdout)

    def test_path_change_does_not_rewrite_the_unit(self):
        self.setup_machine("--no-start")
        n = len(self.systemctl_calls())
        self.env["PATH"] = f"{self.tmp / 'other'}:{self.env['PATH']}"
        r = self.setup_machine("--no-start")
        self.assertIn("ci-presence timer: exists", r.stdout)
        self.assertNotIn(["--user", "daemon-reload"], self.systemctl_calls()[n:])

    def test_host_runs_there_over_ssh(self):
        write_exec(self.bin / "ssh", """
            #!/usr/bin/env python3
            import json, os, sys
            log = os.environ["SSH_STUB_LOG"]
            data = sys.stdin.buffer.read() if not sys.stdin.isatty() else b""
            n = len([x for x in os.listdir(os.path.dirname(log)) if x.startswith("ssh-in")])
            open(os.path.join(os.path.dirname(log), f"ssh-in{n}"), "wb").write(data)
            open(log, "a").write(json.dumps(sys.argv[1:]) + "\\n")
            """)
        self.env["SSH_STUB_LOG"] = str(self.tmp / "ssh.log")
        rec = self.conf_dir / "boxes" / "user-host.json"  # project-setup's record of the box: its projects are kept
        rec.parent.mkdir(parents=True)
        rec.write_text(json.dumps({"host": "user@host", "lane_control": "0" * 40, "repos": ["~/app"],
                                   "refreshed": {"~/app": "0" * 40}}))
        r = self.run_script("machine-setup", "--host", "user@host", "--folder", "~/machine", "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        kept = json.loads(rec.read_text())  # review r2 m2: only the tree's sha changes
        self.assertEqual((kept["repos"], kept["refreshed"]), (["~/app"], {"~/app": "0" * 40}))
        self.assertNotEqual(kept["lane_control"], "0" * 40)
        calls = [json.loads(x) for x in (self.tmp / "ssh.log").read_text().splitlines()]
        self.assertEqual(calls[0][0], "user@host")
        self.assertIn('tar -C "$t" -xf -', calls[0][1])  # INST-1: the whole installed tree, at one sha
        listing = subprocess.run(["tar", "-tf", str(self.tmp / "ssh-in0")], capture_output=True, text=True).stdout
        for f in ("core/scripts/machine-setup", "core/harnesses/persona-hook.sh", ".lane-control-root",
                  "orchestrators/native-orca/personas/machine-coordinator.md"):
            self.assertIn(f, listing)
        self.assertIn("core/install.py", listing)
        self.assertTrue(calls[1][-1].startswith("sh -c '"), calls[1][-1])  # INST-1 review M3: any login shell
        import shlex
        inner = shlex.split(calls[1][-1])[2]
        self.assertIn('p="$d/current/core/scripts/machine-setup"', inner)
        self.assertTrue(inner.endswith('exec "$p" --folder ~/machine --no-start'), inner)
        self.assertEqual(self.orca_calls(), [])  # nothing ran here


# --- E1: no model is hardcoded, and a record's model is never overwritten unless asked (lc-l78.18) ----------------

class MachineModelTests(MachineSetupBase):
    def persona(self) -> str:  # the pins: settings.md's front matter (EASE-2: the persona itself is read in place)
        return (self.folder / ".lane-control" / "settings.md").read_text()

    def records(self) -> dict:
        state = json.loads((self.tmp / "orca.json").read_text())
        return {a["name"]: a for a in state.get("automations", [])}

    def edit_record(self, name: str, **changes):
        state = json.loads((self.tmp / "orca.json").read_text())
        next(a for a in state["automations"] if a["name"] == name).update(changes)
        (self.tmp / "orca.json").write_text(json.dumps(state))

    def edits(self) -> list:
        return self.creates(["automations", "edit"])

    def conf(self, text: str):
        return self.machine_conf('COORDINATORS=""\n' + text)

    def test_no_coordinator_model_and_no_terminal_says_how_and_changes_nothing_in_orca(self):
        r = self.bare_setup("--no-start", "--automation-model", "m-auto")
        self.assertEqual(r.returncode, 2, r.stdout)
        for needle in ("--machine-coordinator", "MACHINE_COORDINATOR", "no default"):
            self.assertIn(needle, r.stderr)
        self.assertEqual(self.orca_calls(), [])
        self.assertFalse(self.folder.exists())

    def test_a_fresh_machine_without_a_terminal_gets_the_machine_conf_to_fill_in(self):  # review m2
        r = self.bare_setup("--no-start")
        self.assertEqual(r.returncode, 2, r.stdout)
        conf = self.conf_dir / "machine.conf"
        self.assertEqual(conf.read_text(), (ROOT / "core" / "templates" / "machine.conf.example").read_text())
        for needle in (str(conf), 'MACHINE_COORDINATOR="claude/<model>"', 'AUTOMATION_MODEL="<model>"'):
            self.assertIn(needle, r.stderr)
        self.assertEqual(self.orca_calls(), [])

    # review m3: a machine whose automations already name a model is not asked again for a new one (AWY-2 adds one)

    def drop_record(self, name: str):
        state = json.loads((self.tmp / "orca.json").read_text())
        state["automations"] = [a for a in state["automations"] if a["name"] != name]
        (self.tmp / "orca.json").write_text(json.dumps(state))

    def test_a_new_automation_takes_the_model_the_existing_records_agree_on(self):
        self.assertEqual(self.setup_machine("--no-start").returncode, 0)
        for name in ("night manager", "lane sweep", "away watchdog"):
            self.edit_record(name, extraAgentArgs="--model m-agreed")
        self.drop_record("machine check")
        r = self.bare_setup("--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(self.records()["machine check"]["extraAgentArgs"], "--model m-agreed")
        line = next(l for l in r.stdout.splitlines() if l.startswith("automation model:"))
        self.assertIn("m-agreed", line)
        self.assertIn("existing", line)
        self.assertEqual(self.edits(), [])

    def test_records_that_disagree_give_a_new_automation_no_model(self):
        self.assertEqual(self.setup_machine("--no-start").returncode, 0)
        self.edit_record("night manager", extraAgentArgs="--model m-one")
        self.edit_record("lane sweep", extraAgentArgs="--model m-two")
        self.drop_record("machine check")
        r = self.bare_setup("--no-start")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertNotIn("machine check", self.records())
        for needle in ("m-one", "m-two", "--automation-model"):
            self.assertIn(needle, r.stdout + r.stderr)

    def test_a_given_model_wins_over_what_the_records_agree_on(self):
        self.assertEqual(self.setup_machine("--no-start").returncode, 0)
        self.drop_record("machine check")
        r = self.bare_setup("--no-start", "--automation-model", "m-given")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(self.records()["machine check"]["extraAgentArgs"], "--model m-given")
        self.assertEqual(self.records()["lane sweep"]["extraAgentArgs"], "--model sonnet")

    # review M1: nothing is written on a model the gateway did not confirm, without a yes

    def down_gateway(self):
        (self.home / ".claude" / "settings.json").write_text(
            json.dumps({"env": {"ANTHROPIC_BASE_URL": "http://127.0.0.1:9"}}))

    def test_a_gateway_that_is_down_writes_no_coordinator_without_a_terminal(self):
        self.down_gateway()
        r = self.bare_setup("--machine-coordinator", "claude/m-x", "--automation-model", "m-x")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("--no-model-check", r.stderr)
        self.assertEqual(self.orca_calls(), [])
        self.assertFalse(self.folder.exists())
        r = self.bare_setup("--no-start", "--machine-coordinator", "claude/m-x", "--automation-model", "m-x",
                            "--no-model-check")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)

    def test_an_alias_nothing_maps_is_not_written_without_a_terminal(self):
        self.gateway("m-live")  # the getting-started example, claude/sonnet, on a gateway with no mapping
        r = self.bare_setup("--no-start", "--machine-coordinator", "claude/sonnet", "--automation-model", "sonnet")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("ANTHROPIC_DEFAULT_SONNET_MODEL", r.stderr)
        self.assertFalse(self.folder.exists())

    def test_an_unconfirmed_automation_model_creates_no_automation(self):
        self.gateway("m-live")
        r = self.bare_setup("--no-start", "--machine-coordinator", "claude/m-live", "--automation-model", "haiku")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertEqual(self.creates(["automations", "create"]), [])

    def test_in_a_terminal_one_question_covers_the_same_doubt(self):
        from test_remote_native import run_pty
        self.gateway("m-live")
        argv = [sys.executable, str(SCRIPTS / "machine-setup"), "--folder", str(self.folder), "--trust-folder",
                "--no-start", "--machine-coordinator", "claude/sonnet", "--automation-model", "sonnet"]
        rc, out = run_pty(argv, self.env, answer="n", prompt="anyway? [y/N]")
        self.assertEqual(rc, 1, out)
        self.assertFalse(self.folder.exists())
        rc, out = run_pty(argv, self.env, answer="y", prompt="anyway? [y/N]")
        self.assertEqual(rc, 0, out)
        self.assertEqual(out.count("anyway? [y/N]"), 1, out)
        self.assertEqual(len(self.records()), 4)

    def test_no_automation_model_creates_no_automation_and_the_rest_still_runs(self):
        r = self.bare_setup("--no-start", "--machine-coordinator", "claude/m-coord")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertEqual(self.creates(["automations", "create"]), [])
        for needle in ("--automation-model", "AUTOMATION_MODEL"):
            self.assertIn(needle, r.stdout + r.stderr)
        self.assertIn("ci-presence timer:", r.stdout)
        self.assertIn("model: m-coord", self.persona())

    def test_the_flags_name_both_models(self):
        self.owner_opted_out()
        r = self.bare_setup("--machine-coordinator", "claude/m-coord", "--automation-model", "m-auto")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("model: m-coord", self.persona())
        (create,) = self.creates(["terminal", "create"])
        self.assertIn("claude --model m-coord", create[create.index("--command") + 1])
        self.assertEqual({a["extraAgentArgs"] for a in self.records().values()}, {"--model m-auto"})

    def test_machine_conf_gives_both_models_and_a_flag_wins(self):
        self.conf('MACHINE_COORDINATOR="claude/c-conf"\nAUTOMATION_MODEL="a-conf"\n')
        r = self.bare_setup("--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("model: c-conf", self.persona())
        self.assertEqual({a["extraAgentArgs"] for a in self.records().values()}, {"--model a-conf"})
        r = self.bare_setup("--no-start", "--machine-coordinator", "claude/c-flag")
        self.assertIn("model: c-flag", self.persona(), r.stderr)

    def test_a_conf_that_cannot_be_read_is_said_when_no_model_is_found(self):
        self.machine_conf('MACHINE_COORDINATOR="claude/c-conf\n')  # an open quote
        r = self.bare_setup("--no-start")
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("could not be read", r.stdout + r.stderr)

    def test_a_model_in_the_callers_environment_is_not_a_setting(self):
        r = self.bare_setup("--no-start", env={"MACHINE_COORDINATOR": "claude/x", "AUTOMATION_MODEL": "y"})
        self.assertEqual(r.returncode, 2, r.stdout)

    def test_the_example_conf_names_both_keys_and_sets_neither(self):
        import machineconf
        conf = machineconf.load(ROOT / "core" / "templates" / "machine.conf.example")
        self.assertEqual((conf["MACHINE_COORDINATOR"], conf["AUTOMATION_MODEL"]), ("", ""))

    def test_a_rerun_without_flags_keeps_the_coordinator_model_the_last_run_used(self):
        self.assertEqual(self.setup_machine("--no-start", "--machine-coordinator", "claude/m-chosen").returncode, 0)
        r = self.bare_setup("--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("model: m-chosen", self.persona())
        self.assertIn("claude/m-chosen", r.stdout)

    def test_existing_automations_need_no_model_and_a_hand_corrected_one_survives(self):
        self.assertEqual(self.setup_machine("--no-start").returncode, 0)
        self.edit_record("lane sweep", extraAgentArgs="--model m-by-hand")
        r = self.bare_setup("--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(self.records()["lane sweep"]["extraAgentArgs"], "--model m-by-hand")
        self.assertEqual(self.edits(), [])
        self.assertIn("m-by-hand", r.stdout)

    def test_another_automation_model_changes_no_record_and_says_how_to(self):
        self.assertEqual(self.setup_machine("--no-start").returncode, 0)
        self.edit_record("lane sweep", extraAgentArgs="--model m-by-hand")
        self.conf('AUTOMATION_MODEL="m-conf"\n')
        for args in ((), ("--automation-model", "m-new")):
            with self.subTest(args=args):
                r = self.bare_setup("--no-start", *args)
                self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
                self.assertEqual(self.records()["lane sweep"]["extraAgentArgs"], "--model m-by-hand")
                self.assertEqual(self.edits(), [])
                self.assertIn("--replace-automation-model", r.stdout)

    lane_control_copy = MachineSetupTests.lane_control_copy
    setup_from = MachineSetupTests.setup_from

    def test_a_repair_of_a_record_never_touches_its_model(self):
        copy = self.lane_control_copy(self.tmp / "lc")  # not a lane worktree, so records are repaired
        self.assertEqual(self.setup_from(copy, "--no-start").returncode, 0)
        self.edit_record("lane sweep", extraAgentArgs="--model m-by-hand",  # a precheck from a moved tree: repaired
                         precheck={"command": "/gone/core/scripts/lane-sweep --precheck", "timeoutSeconds": 600})
        r = self.setup_from(copy, "--no-start", "--automation-model", "m-new")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        (edit,) = self.edits()
        self.assertFalse([x for x in edit if "model" in x or x.startswith("--extra-agent-args")], edit)
        self.assertEqual(self.records()["lane sweep"]["extraAgentArgs"], "--model m-by-hand")

    def test_asked_for_it_replaces_only_the_model_and_keeps_the_other_arguments(self):
        self.assertEqual(self.setup_machine("--no-start").returncode, 0)
        self.edit_record("lane sweep", extraAgentArgs="--model m-by-hand --verbose --name 'a b'")
        self.edit_record("night manager", extraAgentArgs="--model=m-old")
        self.edit_record("machine check", extraAgentArgs="")
        r = self.bare_setup("--no-start", "--automation-model", "m-new", "--replace-automation-model")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        got = {n: a["extraAgentArgs"] for n, a in self.records().items()}
        self.assertEqual(got, {"lane sweep": "--model m-new --verbose --name 'a b'", "night manager": "--model m-new",
                               "machine check": "--model m-new", "away watchdog": "--model m-new"})
        self.assertIn("was", r.stdout)
        n = len(self.edits())
        r = self.bare_setup("--no-start", "--automation-model", "m-new", "--replace-automation-model")
        self.assertEqual(len(self.edits()), n, r.stdout)

    def test_replace_leaves_an_opencode_automation_alone(self):
        self.assertEqual(self.setup_machine("--no-start", "--automation-provider", "opencode").returncode, 0)
        r = self.bare_setup("--no-start", "--automation-model", "m-new", "--replace-automation-model")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(self.edits(), [])
        self.assertIn("opencode2", r.stdout)

    def test_replace_needs_a_model(self):
        r = self.bare_setup("--no-start", "--machine-coordinator", "claude/x", "--replace-automation-model")
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertEqual(self.orca_calls(), [])

    def test_a_model_name_that_would_break_the_arguments_is_refused(self):
        for bad in ("two words", "x --dangerously-skip-permissions", "$(id)", "-p"):
            with self.subTest(bad=bad):
                r = self.bare_setup("--no-start", "--machine-coordinator", "claude/x", f"--automation-model={bad}")
                self.assertEqual(r.returncode, 2, r.stdout)
                r = self.bare_setup("--no-start", f"--machine-coordinator=claude/{bad}", "--automation-model", "m")
                self.assertEqual(r.returncode, 2, r.stdout)

    def test_in_a_terminal_it_asks_for_both(self):
        from test_remote_native import run_pty
        argv = [sys.executable, str(SCRIPTS / "machine-setup"), "--folder", str(self.folder), "--trust-folder",
                "--no-start"]
        rc, out = run_pty(argv, self.env, answers=[("Machine coordinator model", "claude/m-asked"),
                                                   ("Model for the automations", "m-auto-asked")])
        self.assertEqual(rc, 0, out)
        self.assertIn("model: m-asked", self.persona())
        self.assertEqual({a["extraAgentArgs"] for a in self.records().values()}, {"--model m-auto-asked"})

    # E2: the served-model check before a model id is written

    def gateway(self, *models):
        from test_tier_suggest import start_gateway
        base = start_gateway(self, self.tmp, list(models), None, None, self.tmp / "gateway.log")
        f = self.home / ".claude" / "settings.json"
        f.write_text(json.dumps({"env": {"ANTHROPIC_BASE_URL": base}}))

    def test_a_coordinator_model_the_gateway_does_not_serve_writes_nothing(self):
        self.gateway("m-live")
        r = self.bare_setup("--machine-coordinator", "claude/m-dead", "--automation-model", "m-live")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("m-dead", r.stderr)
        self.assertIn("--no-model-check", r.stderr)
        self.assertEqual(self.orca_calls(), [])
        self.assertFalse(self.folder.exists())

    def test_an_automation_model_the_gateway_does_not_serve_creates_no_automation(self):
        self.gateway("m-live")
        r = self.bare_setup("--no-start", "--machine-coordinator", "claude/m-live", "--automation-model", "m-dead")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertEqual(self.creates(["automations", "create"]), [])
        self.assertIn("m-dead", r.stdout + r.stderr)

    def test_nor_does_it_replace_a_records_model_with_one(self):
        self.assertEqual(self.setup_machine("--no-start").returncode, 0)
        self.gateway("sonnet")
        r = self.bare_setup("--no-start", "--automation-model", "m-dead", "--replace-automation-model")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertEqual(self.edits(), [])

    def test_served_models_are_said_and_no_model_check_skips(self):
        self.gateway("m-live")
        r = self.bare_setup("--no-start", "--machine-coordinator", "claude/m-live", "--automation-model", "m-live")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("model check: ok", r.stdout)
        r = self.bare_setup("--no-start", "--machine-coordinator", "claude/m-dead", "--no-model-check")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertNotIn("model check:", r.stdout)

    def test_a_rerun_that_writes_no_model_asks_the_gateway_nothing(self):
        self.assertEqual(self.setup_machine("--no-start").returncode, 0)
        self.gateway("other")
        r = self.bare_setup("--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertFalse((self.tmp / "gateway.log").exists())

    # E4: machine-setup points at model-env when a gateway has no explicit classifier model

    def test_a_gateway_without_the_one_source_is_pointed_at_model_env(self):
        self.gateway("m-live")
        r = self.bare_setup("--no-start", "--machine-coordinator", "claude/m-live", "--automation-model", "m-live")
        line = next(l for l in r.stdout.splitlines() if l.startswith("model env:"))
        for needle in ("model-env", "CLAUDE_CODE_AUTO_MODE_MODEL"):
            self.assertIn(needle, line)
        source = self.home / ".config" / "lane-control" / "model-env.conf"
        source.write_text("CLAUDE_CODE_AUTO_MODE_MODEL=m-live\n")
        line = next(l for l in self.bare_setup("--no-start").stdout.splitlines() if l.startswith("model env:"))
        self.assertIn("model-env --check", line)

    def test_without_a_gateway_nothing_is_said_about_the_model_environment(self):
        self.assertNotIn("model env:", self.setup_machine("--no-start").stdout)


class NightManagerDocTests(unittest.TestCase):
    def test_night_manager_doc(self):
        text = (ROOT / "orchestrators" / "native-orca" / "night-manager.md").read_text()
        for needle in ("night-precheck", "--checked", "lane-sweep --stuck-hours 2", "SendMessage",
                       "orchestration send --to run:", "no-new-work", "machine.conf", "nothing", "BUDGET unknown",
                       "stand down", "BUDGET push-and-handover"):
            self.assertIn(needle, text)
        self.assertNotIn("--apply", text.replace("never `--apply`", "").replace("never --apply", ""))
        for private in ("/home/", "10.10.", "alice", "shop-vps"):  # made-up names, so this runs in CI; the real ones: test_content.PrivateNamesTests
            self.assertNotIn(private, text.lower())


class SandboxSetupTests(unittest.TestCase):
    """SBX-2 task 7 (lc-35qn): `machine setup --sandbox` pins store paths with GC roots and refuses setuid binaries,
    a failed probe or selftest; `machine setup --check --sandbox` reads only and says the exact custom command to set in
    Orca, whether it is set (Orca's settings opened read-only), the PATH detector and the user manager."""

    def setUp(self):
        import importlib.machinery
        import importlib.util
        from unittest import mock
        self.mock = mock
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.t = Path(tmp.name).resolve()
        self.home = self.t / "home"
        self.home.mkdir()
        p = mock.patch.dict(os.environ, {**testhome.env_for(self.home), "PATH": os.environ.get("PATH", "")})
        p.start()
        self.addCleanup(p.stop)
        for k in ("LANE_SANDBOX_CONF", "LANE_MACHINE_CONF", "ORCA_USER_DATA_PATH"):
            os.environ.pop(k, None)
        path = Path(__file__).resolve().parent.parent / "core" / "scripts" / "lane-sandbox"
        loader = importlib.machinery.SourceFileLoader("lc_lane_sandbox_setup_t", str(path))
        spec = importlib.util.spec_from_loader("lc_lane_sandbox_setup_t", loader)
        self.LS = importlib.util.module_from_spec(spec)
        loader.exec_module(self.LS)
        self.pinned = []

        def nix_pin(pkg, roots):
            self.pinned.append((pkg, roots))
            return f"/nix/store/fake-{pkg}"
        for name, val in (("nix_pin", nix_pin), ("chain_probe", lambda conf: None), ("selftest", lambda: 0),
                          ("setuid", lambda p: False), ("ask", lambda q: None)):
            p = mock.patch.object(self.LS, name, val)
            p.start()
            self.addCleanup(p.stop)
        real_access = os.access
        p = mock.patch.object(self.LS.os, "access",
                              lambda f, m: True if str(f).startswith("/nix/store/fake-") else real_access(f, m))
        p.start()
        self.addCleanup(p.stop)

    def run_ls(self, fn, *a):
        import contextlib
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            rc = fn(*a)
        return rc, out.getvalue()

    def conf(self):
        return self.LS.SP.read_conf()

    def test_setup_pins_store_paths(self):
        with self.mock.patch.object(self.LS.Path, "is_dir", lambda self: True):
            rc, out = self.run_ls(self.LS.setup)
        self.assertEqual(rc, 0, out)
        c = self.conf()
        self.assertEqual(c["SANDBOX_BWRAP"], "/nix/store/fake-bubblewrap/bin/bwrap")
        self.assertEqual(c["SANDBOX_PASTA"], "/nix/store/fake-passt/bin/pasta")
        self.assertEqual(c["SANDBOX_NSENTER"], "/nix/store/fake-util-linux.bin/bin/nsenter")
        self.assertEqual(c["SANDBOX_NFT"], "/nix/store/fake-nftables/bin/nft")
        self.assertIn("/nix/store/fake-git/bin", c["SANDBOX_TOOL_PATH"].split(":"))
        roots = {r for _, r in self.pinned}
        self.assertEqual(len(roots), 1)
        self.assertTrue(str(next(iter(roots))).startswith(str(self.home / ".local" / "share" / "lane-control")))
        self.assertEqual(os.stat(self.LS.SP.conf_file()).st_mode & 0o777, 0o600)
        self.assertIn("custom command", out)
        self.assertIn("PATH detector: not linked (no terminal to ask)", out)
        self.assertNotIn("/nix/var", self.LS.SP.conf_file().read_text())

    def test_setup_refuses_setuid(self):
        with self.mock.patch.object(self.LS, "setuid", lambda p: p.endswith("bwrap")):
            rc, out = self.run_ls(self.LS.setup)
        self.assertEqual(rc, 1)
        self.assertIn("setuid", out)
        self.assertFalse(self.LS.SP.conf_file().exists())

    def test_setup_refuses_without_selftest(self):
        with self.mock.patch.object(self.LS, "selftest", lambda: 1), \
                self.mock.patch.object(self.LS.Path, "is_dir", lambda self: True):
            rc, out = self.run_ls(self.LS.setup)
        self.assertEqual(rc, 1)
        self.assertIn("selftest failed", out)
        with self.mock.patch.object(self.LS, "chain_probe", lambda conf: "unprivileged user namespaces refused"), \
                self.mock.patch.object(self.LS.Path, "is_dir", lambda self: True):
            rc, out = self.run_ls(self.LS.setup)
        self.assertEqual(rc, 1)
        self.assertIn("chain probe failed", out)

    def setup_ok(self):
        with self.mock.patch.object(self.LS.Path, "is_dir", lambda self: True):
            self.assertEqual(self.run_ls(self.LS.setup)[0], 0)
        conf = self.conf()
        f = self.LS.SB.selftest_file()
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"ok": True, "lane_control": self.LS.SP.lc_version(),
                                 "pins": {k: conf[k] for k in self.LS.SP.PIN_KEYS}}))
        store = "/nix/store/x-opencode/bin"
        self.LS.SP.conf_file().write_text(self.LS.SP.conf_file().read_text().split("SANDBOX_REAL_")[0] +
                                          f"SANDBOX_REAL_OPENCODE={store}/opencode\n"
                                          f"SANDBOX_REAL_OPENCODE2={store}/opencode2\n")

    def check(self, **over):
        stack = [self.mock.patch.object(self.LS, k, v) for k, v in {
            "user_manager": lambda: None, "login_shell_finds": lambda a: f"/nix/store/x-opencode/bin/{a}",
            "orca_overrides": lambda: {}, "projects": lambda conf: [], **over}.items()]
        for p in stack:
            p.start()
        try:
            return self.run_ls(self.LS.check)
        finally:
            for p in stack:
                p.stop()

    def test_check_names_the_custom_command(self):
        self.setup_ok()
        want = f"{self.home}/.local/share/lane-control/current/core/scripts/lane-sandbox-shim opencode2 --standalone"
        rc, out = self.check()
        self.assertIn(f"custom command to exactly: {want} [not set]", out)
        self.assertIn("Settings -> Agents -> OpenCode 2", out)
        self.assertEqual(rc, 1)
        self.assertIn("sandbox: off (not ready for opencode, opencode2", out)
        rc, out = self.check(orca_overrides=lambda: {"opencode2": want})
        self.assertIn(f"{want} [set]", out)
        self.assertEqual(out.splitlines()[-1], "sandbox: off (not ready for opencode: the lines above name what to set)")
        both = {"opencode2": want, "opencode": want.replace("opencode2 --standalone", "opencode")}
        rc, out = self.check(orca_overrides=lambda: both)
        self.assertEqual(out.splitlines()[-1], "sandbox: on")  # r1 B3: only both set is on
        self.assertEqual(rc, 0)
        rc, out = self.check(orca_overrides=lambda: {"opencode2": "opencode2 --standalone"})
        self.assertIn("[set to something else]", out)
        rc, out = self.check(orca_overrides=lambda: None)
        self.assertIn("[cannot tell", out)

    def test_check_reports_shim_not_first(self):
        self.setup_ok()
        rc, out = self.check()
        self.assertIn("PATH detector (opencode2): not first", out)
        shim = self.LS.launcher()
        rc, out = self.check(login_shell_finds=lambda a: str(shim))
        self.assertIn("PATH detector (opencode2): first on the login shell's PATH", out)

    def test_check_reports_no_user_manager(self):
        self.setup_ok()
        rc, out = self.check(user_manager=lambda: "no user session bus here")
        self.assertIn("user manager: none: lanes have no memory cap", out)

    def test_check_off_when_not_set_up(self):
        rc, out = self.check()
        self.assertEqual(rc, 1)
        self.assertEqual(out.strip().splitlines()[-1], "sandbox: off (not set up: lane-control machine setup --sandbox)")

    def test_check_reports_ci(self):
        self.setup_ok()
        with self.mock.patch.object(self.LS.SP, "ci_verdict", lambda root, st, base=None: [
                (False, "default workflow token: write")]):
            rc, out = self.check(project_settings=lambda conf: [("app", self.t, {})])
        self.assertIn("CI app: default workflow token: write: refuses --sandbox", out)
        self.assertIn("sandbox: broken (CI of app)", out)

    def ci_repo(self, workflow=None):
        repo = self.t / "app"
        origin = self.t / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
        if workflow:
            (repo / ".github" / "workflows").mkdir(parents=True)
            (repo / ".github" / "workflows" / "ci.yml").write_text(workflow)
        (repo / "f").write_text("x\n")
        g = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-C", str(repo)]
        subprocess.run([*g, "add", "-A"], check=True)
        subprocess.run([*g, "commit", "-q", "-m", "x"], check=True)
        subprocess.run([*g, "remote", "add", "origin", str(origin)], check=True)
        subprocess.run([*g, "push", "-q", "origin", "main"], check=True)
        subprocess.run([*g, "fetch", "-q", "origin"], check=True)
        return repo

    def test_check_and_prepare_judge_ci_alike(self):
        """r2 M2: a project with sandbox_no_ci is not broken in the check; a base workflow asking for a write token
        is, as prepare refuses it."""
        self.setup_ok()
        repo = self.ci_repo()
        rc, out = self.check(project_settings=lambda conf: [("app", repo, {"sandbox_no_ci": True})])
        self.assertIn("CI app: no GitHub repository; the owner recorded that this project has no CI: ok", out)
        self.assertNotIn("CI of app", out)
        repo2 = self.t / "two"
        repo2.mkdir()
        self.t, old = repo2, self.t
        repo2 = self.ci_repo("on: push\npermissions: {contents: write}\n")
        self.t = old
        rc, out = self.check(project_settings=lambda conf: [("app", repo2, {"sandbox_no_ci": True})])
        self.assertIn("base workflows ask for a write token: .github/workflows/ci.yml", out)
        self.assertIn("CI of app", out.splitlines()[-1])

    def test_check_reports_unmatched_projects(self):
        """r2 M1: a SANDBOX_PROJECTS entry that matches no project is broken, not silently on."""
        self.setup_ok()
        (self.home / ".config" / "lane-control" / "machine.conf").write_text("SANDBOX_PROJECTS=app,pub\n")
        rc, out = self.check()
        self.assertIn("SANDBOX_PROJECTS entry 'app,pub' matches no project", out)
        self.assertEqual(rc, 1)

    def test_check_names_agent_dirs(self):
        self.setup_ok()
        npm = self.t / "npm" / "lib" / "node_modules" / "@opencode" / "cli" / "bin"
        npm.mkdir(parents=True)
        (npm / "opencode").write_text("#!/bin/sh\n")
        self.LS.SP.conf_file().write_text(self.LS.SP.conf_file().read_text() + f"SANDBOX_REAL_OPENCODE2={npm}/opencode\n")
        rc, out = self.check()
        # r1 n2: the package's scope folder, not every global module
        self.assertIn(f"add SANDBOX_AGENT_DIRS={self.t / 'npm' / 'lib' / 'node_modules' / '@opencode'} to machine.conf",
                      out)

    def test_orca_settings_read_only(self):
        db = self.home / ".config" / "orca" / "profiles" / "local-default" / "profile-state.db"
        db.parent.mkdir(parents=True)
        con = sqlite3.connect(db)
        con.execute("CREATE TABLE profile_state_documents (domain TEXT, payload TEXT)")
        con.execute("INSERT INTO profile_state_documents VALUES ('settings', ?)",
                    (json.dumps({"agentCmdOverrides": {"opencode2": "/x/lane-sandbox-shim opencode2 --standalone"},
                                 "other": "kept"}),))
        con.commit()
        con.close()
        before = (db.read_bytes(), db.stat().st_mtime_ns, sorted(p.name for p in db.parent.iterdir()))
        self.assertEqual(self.LS.orca_overrides(), {"opencode2": "/x/lane-sandbox-shim opencode2 --standalone"})
        self.assertEqual((db.read_bytes(), db.stat().st_mtime_ns, sorted(p.name for p in db.parent.iterdir())),
                         before)

    def test_orca_settings_seen_through_the_wal(self):
        """r1 M8: a change Orca committed that is still in the WAL is seen; Orca's files are not changed."""
        db = self.home / ".config" / "orca" / "profiles" / "local-default" / "profile-state.db"
        db.parent.mkdir(parents=True)
        con = sqlite3.connect(db)
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA wal_autocheckpoint=0")
        con.execute("CREATE TABLE profile_state_documents (domain TEXT, payload TEXT)")
        con.execute("INSERT INTO profile_state_documents VALUES ('settings', ?)",
                    (json.dumps({"agentCmdOverrides": {"opencode2": "/x/lane-sandbox-shim opencode2"}}),))
        con.commit()
        self.assertEqual(self.LS.orca_overrides(), {"opencode2": "/x/lane-sandbox-shim opencode2"})
        con.execute("UPDATE profile_state_documents SET payload = ? WHERE domain = 'settings'",
                    (json.dumps({"agentCmdOverrides": {}}),))
        con.commit()  # the removal sits in the WAL while Orca (this connection) keeps it open
        self.assertTrue(Path(str(db) + "-wal").stat().st_size > 0)
        before = {p.name: p.read_bytes() for p in db.parent.iterdir()}
        self.assertEqual(self.LS.orca_overrides(), {})
        self.assertEqual({p.name: p.read_bytes() for p in db.parent.iterdir()}, before)
        con.close()

    def test_orca_profiles_must_agree(self):
        """r2 m3: a custom command in one profile and none in another is 'cannot tell', never 'set'."""
        for prof, o in (("a", {"opencode2": "/x/lane-sandbox-shim opencode2 --standalone"}), ("b", {})):
            db = self.home / ".config" / "orca" / "profiles" / prof / "profile-state.db"
            db.parent.mkdir(parents=True)
            con = sqlite3.connect(db)
            con.execute("CREATE TABLE profile_state_documents (domain TEXT, payload TEXT)")
            con.execute("INSERT INTO profile_state_documents VALUES ('settings', ?)",
                        (json.dumps({"agentCmdOverrides": o}),))
            con.commit()
            con.close()
        self.assertEqual(self.LS.orca_overrides()["opencode2"], self.LS.DIFFER)
        self.setup_ok()
        with self.mock.patch.object(self.LS, "orca_overrides", lambda: {"opencode2": self.LS.DIFFER,
                                                                       "opencode": self.LS.DIFFER}):
            rc, out = self.run_ls(self.LS.check)
        self.assertIn("[cannot tell (Orca's profiles differ", out)
        self.assertNotIn("sandbox: on", out)

    def test_front_door(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("lc_fd_sbx_t", Path(__file__).resolve().parent.parent / "core"
                                                      / "frontdoor.py")
        F = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(F)
        self.assertEqual(F.route(["machine", "setup", "--check", "--sandbox"]),
                         ("machine-setup", ["--check", "--sandbox"]))
        self.assertIsNone(F.route(["machine", "check", "--sandbox"]))  # review m1: `machine check` is the automation
        self.assertEqual(F.route(["machine", "setup", "--sandbox"]), ("machine-setup", ["--sandbox"]))
        self.assertEqual(F.route(["sandbox", "selftest"]), ("lane-sandbox", ["selftest"]))
        self.assertEqual(F.route(["lane", "started", "/w", "--nonce", "n", "--dispatch", "d"]),
                         ("lane-sandbox", ["started", "/w", "--nonce", "n", "--dispatch", "d"]))


if __name__ == "__main__":
    unittest.main()
