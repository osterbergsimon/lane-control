"""Lane cleanup: leave the removal of a merged lane's worktree to Orca's own workspace cleanup ("Delete merged
workspaces"), and let GitHub delete a merged branch (design: lc-a6d, docs/orca-cleanup.md).

Report only, for Orca: `orca-ide workspace cleanup preview --json` removes nothing, and lane-control never edits
Orca's settings or files; it says where the owner turns the rules on: "Delete merged workspaces" and the
recommended "Delete released orchestration worker workspaces". GitHub's "Automatically delete head
branches" is set only when handed the owner's yes (`yes` is a function that asks; None means no terminal).
Cleanup rules are per Orca server (docs/orca-cleanup.md, "Rules are per server"). For a project on a box (`box`, that
machine's name) the report names the server the preview read and the project's own rule there, never the global
Settings paths: those are for the Orca of the machine you sit at.
Every function returns `say` triples `(step, what, detail)` (project-setup's message shape); `what` in PROBLEMS
means the owner should read it. A missing or failing CLI is a `skipped` line, never an exception.
"""
import json
import os
import shutil
import subprocess
from pathlib import Path

ORCA_STEP = "orca cleanup"
WORKERS_STEP = "orca cleanup workers"
GITHUB_STEP = "github"
PROBLEMS = frozenset({"off", "check", "missing", "warning"})
TIMEOUT = 60

# The labels are Orca 1.4.268's own (Settings -> Workspace Cleanup).
WHERE_RULE = "Settings -> Workspace Cleanup -> Cleanup rules -> 'Delete merged workspaces'"
WHERE_WORKERS = "Settings -> Workspace Cleanup -> Cleanup rules -> 'Delete released orchestration worker workspaces'"
WHERE_PROJECT = ("the project's own page in Settings, its 'Workspace cleanup' section: 'Use global' follows "
                 "Settings -> Workspace Cleanup, 'Custom' sets rules for the project alone, 'Off' stops cleanup there")
NOT_CHANGED = "lane-control does not change Orca's settings"
# A project on a box: its own setting is the one to name. The section's labels are Orca 1.4.274's.
BOX_PROJECT = "the project's own page in Settings, its 'Workspace cleanup' section -> 'Custom'"
BOX_GLOBAL = "'Use global' follows that server's own global rules, not the ones you set for the Orca on the machine you sit at"
MERGED_RULE = "'Delete merged workspaces'"
WORKERS_RULE = "'Delete released orchestration worker workspaces'"


def _server(box: str) -> str:
    return f"the Orca server on the box {box}"


def _read_on(box) -> str:
    """Names the server the preview read; nothing for the Orca of the machine you sit at."""
    return f" in the preview read from {_server(box)}" if box else ""


def _own(box_rule: str) -> str:
    return f"{BOX_PROJECT}, with {box_rule} on"


def _run(cmd, cwd=None, timeout=TIMEOUT) -> subprocess.CompletedProcess:
    """A subprocess that never raises: a missing tool or a timeout is a non-zero result with the reason on stderr."""
    try:
        return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, errors="surrogateescape",
                              stdin=subprocess.DEVNULL, timeout=timeout)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, 124, "", f"timed out after {timeout}s")
    except OSError as e:
        return subprocess.CompletedProcess(cmd, 127, "", f"could not start: {e.strerror or e}")


def _failure(p: subprocess.CompletedProcess) -> str:
    """One line on why a call failed: the CLI's own error message, else the last line it printed."""
    try:
        err = (json.loads(p.stdout).get("error") or {}).get("message")
    except (ValueError, AttributeError):
        err = None
    lines = (p.stderr.strip() or p.stdout.strip()).splitlines()
    return str(err or (lines[-1] if lines else f"exit {p.returncode}"))[:200]


def _rows(orca: str, timeout: float):
    """(rows, None) from the preview, or (None, why it could not be read)."""
    p = _run([orca, "workspace", "cleanup", "preview", "--json"], timeout=timeout)
    if p.returncode != 0:
        return None, _failure(p)
    try:
        data = json.loads(p.stdout)
        rows = data["result"]["rows"]
        if data.get("ok") is False or not isinstance(rows, list):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        return None, "unreadable output" if not p.stdout.strip() else _failure(p)
    return rows, None


def _evaluation(row) -> dict:
    ev = row.get("evaluation") if isinstance(row, dict) else None
    return ev if isinstance(ev, dict) else {}


NOT_TAKEN = frozenset({"rules-off", "project-off", "no-rule-matched"})


def left_to_orca(orca: str, path: str, timeout: float = TIMEOUT) -> str:
    """'' when the worktree's own preview row shows that no rule of Orca's took it, so `lane-sweep --apply` may remove
    a merged lane; else why it stays. A row with a reason is a rule's; of the causes without one only NOT_TAKEN say
    that no rule did (a pin, ignored files and the like keep a workspace for the owner)."""
    rows, why = _rows(orca, timeout)
    if rows is None:
        return f"cannot tell: Orca's cleanup preview could not be read ({why})"
    want = os.path.realpath(path)
    row = next((r for r in rows if isinstance(r, dict) and r.get("path") and os.path.realpath(str(r["path"])) == want),
               None)
    if row is None:
        return "cannot tell: Orca's cleanup preview has no row for it"
    ev = _evaluation(row)
    reason, cause = ev.get("reason"), ev.get("cause")
    if not reason and cause in NOT_TAKEN:
        return ""
    return f"left to Orca's cleanup: reason {reason or 'none'}, cause {cause or 'none'}"


def _status(rows) -> str:
    """One project's state from its rows: project-off, rules-off, merged (a row the merged rule matched), on (a rule
    is on, which one the preview does not say), or unknown (only a main workspace, which Orca keeps before it looks
    at any rule, so nothing shows the rules)."""
    watched = [ev for ev in map(_evaluation, rows) if ev and ev.get("cause") != "not-removable"]
    if not watched:
        return "unknown"
    if any(ev.get("reason") == "merged" for ev in watched):
        return "merged"
    causes = {ev.get("cause") for ev in watched}
    if "project-off" in causes:
        return "project-off"
    if causes == {"rules-off"}:
        return "rules-off"
    return "on"


def _off_detail(status: str, names: str, box=None) -> str:
    """The one line that tells the owner to turn Orca's cleanup rules on, and where."""
    head = "cleanup is off for this project" if status == "project-off" else "no cleanup rule is on"
    head += f"{names}{_read_on(box)}, so merged lanes stay: turn on"
    if box:
        where = (f"the project's own rule in Orca: {_own(MERGED_RULE)}, recommended beside it {WORKERS_RULE} "
                 f"({BOX_GLOBAL})")
    elif status == "project-off":
        where = (f"{MERGED_RULE}, recommended beside it {WORKERS_RULE}, in Orca: the project's own page in Settings, "
                 "'Workspace cleanup' ('Use global' follows Settings -> Workspace Cleanup -> Cleanup rules)")
    else:
        where = f"in Orca: {WHERE_RULE}, recommended beside it {WORKERS_RULE}"
    return f"({head} {where}; {NOT_CHANGED})"


ON_DETAIL = ("(a cleanup rule is on, but the preview does not say which; 'Delete merged workspaces' must be one of "
             f"them, and a lane's row shows `reason: merged` once one has merged: {WHERE_RULE})")
MERGED_DETAIL = "(the merged rule is on: Orca removes a merged lane's worktree itself)"
UNKNOWN_DETAIL = ("(no lane worktree yet, and the preview shows no rule for a main workspace: run project-setup again "
                  f"once a lane exists, or look in Orca: {WHERE_RULE})")


def _box_detail(status: str, box: str) -> str:
    """The merged rule's line for a box project that is not off."""
    if status == "merged":
        return f"(the merged rule is on{_read_on(box)}: Orca removes a merged lane's worktree itself)"
    if status == "on":
        return (f"(a cleanup rule is on{_read_on(box)}, but the preview does not say which; {MERGED_RULE} must be one of "
                "them, and a lane's row shows `reason: merged` once one has merged. To be sure, set the project's own "
                f"rule in Orca: {_own(MERGED_RULE)})")
    return (f"(no lane worktree yet, and no rule shows for a main workspace{_read_on(box)}: set the project's own rule "
            f"now, if it is not set yet, in Orca: {_own(MERGED_RULE)} ({BOX_GLOBAL}); run project-setup again once a "
            "lane exists)")


WORKERS_WHY = ("lane-control lanes run as supervised workers, and Orca removes a released worker's workspace once its "
               "HEAD has landed (in the workspace's own base, a merged pull request or the coordinator's branch), so a "
               "merged lane's can go without a cached pull request; that is not 'merged into the main branch': never "
               "count on an unmerged lane's worktree, push everything first, the branch on origin is the lane")
WORKERS_ON = "(the released-workers rule is on: a released worker's row matched it)"


def _workers_rows(rs) -> bool:
    """True when a row of these shows `reason: orchestration-worker`, the only sign the preview gives that the rule is on
    (Orca names a row's first matching rule, merged before released workers, and a project with no released worker shows
    nothing either way)."""
    return any(_evaluation(r).get("reason") == "orchestration-worker" for r in rs)


def _workers_unsure(names: str, box=None) -> str:
    where = _own(WORKERS_RULE) if box else WHERE_WORKERS
    return (f"(cannot tell whether the recommended rule {WORKERS_RULE} is on{names}{_read_on(box)}: "
            f"the preview shows it only on a released worker's row; {WORKERS_WHY}. Turn it on at {where} if it "
            f"is not on already. {NOT_CHANGED})")


def _workers_lines(projects, repo_ids=None, box=None) -> list:
    """The released-workers rule, per project (`projects`: repoId -> (name, rows)); `repo_ids` limits it to those. A
    project with every rule off says nothing here: `_off_detail`'s line names this rule too."""
    on, unsure = [], []
    for rid, (name, rs) in projects.items():
        if repo_ids is not None and rid not in repo_ids:
            continue
        if _workers_rows(rs):
            on.append(name)
        elif _status(rs) not in ("rules-off", "project-off"):
            unsure.append(name)
    one = repo_ids is not None  # one project: no names, as the merged line has none
    nm = lambda names: "" if one else f" for {', '.join(sorted(names))}"  # noqa: E731
    lines = []
    if on:
        said = WORKERS_ON[:-1] + (f"; read from {_server(box)}" if box else "")
        lines.append((WORKERS_STEP, "exists", said + ("" if one else f"; projects: {', '.join(sorted(on))}") + ")"))
    if unsure:
        lines.append((WORKERS_STEP, "check", _workers_unsure(nm(unsure), box)))
    return lines


def orca_report(orca: str, repo=None, timeout: float = TIMEOUT, box: str = None) -> list:
    """What Orca's cleanup rules would do for lane worktrees: the merged rule (`ORCA_STEP`) and the recommended
    released-workers rule (`WORKERS_STEP`); rules that are off are one `ORCA_STEP` line for both. With `repo` (a
    project's checkout) only that project; without it, every project Orca lists (the machine-wide part, for
    machine-setup and doctor). `box`: this machine is that box, whose own Orca server `orca` reads."""
    rows, why = _rows(orca, timeout)
    if rows is None:
        if box:
            return [(ORCA_STEP, "skipped", f"(`orca-ide workspace cleanup preview` could not be read from "
                                           f"{_server(box)}: {why}; neither the merged rule nor the released-workers "
                                           f"rule is checked. Set the project's own rules in Orca: {_own(MERGED_RULE)}; "
                                           f"recommended there too: {WORKERS_RULE} ({BOX_GLOBAL}))")]
        return [(ORCA_STEP, "skipped", f"(`orca-ide workspace cleanup preview` could not be read: {why}; neither the "
                                       f"merged rule nor the released-workers rule is checked. {WHERE_RULE}; "
                                       f"recommended too: {WHERE_WORKERS})")]
    projects = {}  # repoId -> (name, rows)
    for r in rows:
        if isinstance(r, dict):
            projects.setdefault(r.get("repoId"), (r.get("repoName") or "?", []))[1].append(r)
    if repo is not None:
        want = Path(repo).resolve()
        mine = [rid for rid, (_, rs) in projects.items()
                if any(Path(str(r.get("path"))).resolve() == want for r in rs)]
        if not mine:
            listed = f"the project list of {_server(box)}" if box else "Orca's project list"
            return [(ORCA_STEP, "unknown", f"({want} is not in {listed} yet, so its cleanup rules cannot "
                                           f"be read; add it in Orca, then run again)")]
        status = _status(projects[mine[0]][1])
        if status in ("project-off", "rules-off"):
            merged = [(ORCA_STEP, "off", _off_detail(status, "", box))]
        else:
            what = {"unknown": "unknown", "merged": "exists", "on": "check"}[status]
            detail = _box_detail(status, box) if box else \
                {"unknown": UNKNOWN_DETAIL, "merged": MERGED_DETAIL, "on": ON_DETAIL}[status]
            merged = [(ORCA_STEP, what, detail)]
        return merged + _workers_lines(projects, {mine[0]}, box)
    by = {}
    for name, rs in projects.values():
        by.setdefault(_status(rs), []).append(name)
    lines = []
    off, project_off = (", ".join(sorted(by.get(s, []))) for s in ("rules-off", "project-off"))
    if off and project_off:  # told once, however many projects
        line = _off_detail("rules-off", f" for {off} and {project_off} (cleanup off for the project)", box)
        if not box:
            line = line[:-1] + "; a project with cleanup off: its own page in Settings, 'Workspace cleanup', 'Use global')"
        lines.append((ORCA_STEP, "off", line))
    elif off or project_off:
        lines.append((ORCA_STEP, "off", _off_detail("rules-off" if off else "project-off", f" for {off or project_off}",
                                                    box)))
    if by.get("on"):
        lines.append((ORCA_STEP, "check", ON_DETAIL[:-1] + f"; projects: {', '.join(sorted(by['on']))})"))
    if by.get("merged"):
        lines.append((ORCA_STEP, "exists", MERGED_DETAIL))
    if by.get("unknown"):
        lines.append((ORCA_STEP, "unknown", f"({', '.join(sorted(by['unknown']))}: " + UNKNOWN_DETAIL[1:]))
    if not lines:
        lines.append((ORCA_STEP, "unknown", UNKNOWN_DETAIL))
    workers = _workers_lines(projects)
    if not projects:
        workers = [(WORKERS_STEP, "check", _workers_unsure(""))]
    return lines + workers


def github_report(repo, yes=None, gh: str = None) -> list:
    """GitHub's "Automatically delete head branches" (deleteBranchOnMerge) for the repo at `repo`: already on is
    `exists`; off is turned on unless `yes(question)` answers False (`created`; the question marks it recommended
    and defaults to yes: Enter, y or yes turns it on, anything else leaves it off), and without `yes` (no terminal) it
    is `missing` with the command to run. gh missing, not signed in, offline or unclear is `skipped`."""
    gh = gh or shutil.which("gh") or "gh"
    p = _run([gh, "repo", "view", "--json", "deleteBranchOnMerge", "-q", ".deleteBranchOnMerge"], cwd=repo, timeout=30)
    seen = p.stdout.strip().lower() if p.returncode == 0 else ""
    if seen not in ("true", "false"):
        why = _failure(p) if p.returncode != 0 else f"gh answered {seen[:40]!r}"
        return [(GITHUB_STEP, "skipped", f"(delete-branch-on-merge could not be read: {why}; set it yourself in "
                                         "the repo's GitHub settings, General -> 'Automatically delete head "
                                         "branches')")]
    if seen == "true":
        return [(GITHUB_STEP, "exists", "(automatically delete head branches is on)")]
    command = "gh repo edit --delete-branch-on-merge"
    if yes is None:
        return [(GITHUB_STEP, "missing", "(automatically delete head branches is off; recommended on, since "
                                         f"otherwise a merged lane's remote branch stays; to turn it on run "
                                         f"`{command}` in the repo, or set it in the repo's GitHub settings, "
                                         "General; needs admin rights)")]
    if not yes("Turn on GitHub's 'Automatically delete head branches' for this repo (recommended: a merged lane's "
               "branch is deleted at merge)? Enter = yes [Y/n] "):
        return [(GITHUB_STEP, "skipped", "(left off at the owner's no)")]
    e = _run([gh, "repo", "edit", "--delete-branch-on-merge"], cwd=repo, timeout=60)
    if e.returncode != 0:
        return [(GITHUB_STEP, "warning", f"(`{command}` failed: {_failure(e)}; it needs admin rights on the repo)")]
    return [(GITHUB_STEP, "created", "(automatically delete head branches is on)")]
