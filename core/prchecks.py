"""What the two merge scripts of the ratchet share (core/scripts/away-merge, core/scripts/queued-merge): the project's
checkout from machine.conf, the review comment, CI on the head, marking a draft ready and a merge pinned to the head that
was checked. gh runs in the project's checkout, so the repo is the checkout's, never one named on a command line."""
import json
import re
from pathlib import Path

import machineconf
from textscan import Refuse, gh

MARKER = re.compile(r"^\s*Review: passed ([0-9a-f]{40})\s*$", re.M)
GREEN = {"SUCCESS", "NEUTRAL", "SKIPPED"}
SHA = re.compile(r"[0-9a-f]{40}")


def checkout_of(project: str) -> "tuple[Path, dict]":
    """(the project's checkout, {name: Coordinator} of machine.conf). Refuse says why not: no readable machine.conf, or the
    project is not one of its coordinators."""
    try:
        cos = {c.name: c for c in machineconf.coordinators(machineconf.load())}
    except machineconf.ConfError as e:
        raise Refuse(str(e)) from None
    if project not in cos:
        raise Refuse(f"{project} is not a coordinator in machine.conf ({', '.join(cos) or 'none'})")
    return cos[project].checkout, cos


def ci_green(rollup: list) -> "str | None":
    """None when every check passed; else why not."""
    if not rollup:
        return "no checks are reported on the PR"
    if all(str(c.get("conclusion") or c.get("state") or "").upper() == "SKIPPED" for c in rollup):
        return "every check was skipped, none passed"
    bad = []
    for c in rollup:
        verdict = c.get("conclusion") or c.get("state") or c.get("status") or ""
        if str(verdict).upper() not in GREEN:
            bad.append(f"{c.get('name') or c.get('context') or 'a check'}: {str(verdict).lower() or 'not finished'}")
    return "; ".join(bad) or None


def gh_login(checkout: Path) -> str:
    """The gh login the script runs as ("" when it cannot be read)."""
    try:
        return gh(["api", "user", "-q", ".login"], checkout).strip()
    except Refuse:
        return ""


def reviewed(comments: list, login: str, head: str) -> bool:
    """Whether a comment by `login` says `Review: passed <head>` on a line of its own (the coordinator writes it after the
    reviewer's clean round; the PR body never counts)."""
    return bool(login) and any((c.get("author") or {}).get("login") == login and head in MARKER.findall(c.get("body") or "")
                               for c in comments or [])


def review_missing(login: str, number: int, head: str) -> str:
    return (f"no comment by {login or '(the gh login could not be read)'} says `Review: passed {head}` for PR {number}'s "
            "current head (the coordinator writes it after the reviewer's clean round; the PR body never counts; a push "
            "after the review needs a new one)")


def mark_ready(checkout: Path, number: int) -> None:
    """A draft PR marked ready (GitHub refuses to merge a draft). Refuse when gh cannot."""
    gh(["pr", "ready", str(number)], checkout)


def merge_pinned(checkout: Path, number: int, head: str, extra: "list | None" = None) -> "tuple[str | None, str, bool]":
    """Merge PR `number` with a merge commit, pinned to `head` (`--match-head-commit`: a push since the check is refused
    by GitHub). (sha, problem, gh_failed): sha None means nothing merged and problem is gh's error; a sha means merged,
    "" when the merge commit could not be read (problem says why). gh can fail after GitHub merged (a timeout, a 5xx):
    then the PR is read once, and a merged one counts (gh_failed True, problem the error gh gave). gh_failed None (with
    sha None): that read failed too, so whether the PR merged is not known (lc-pxz)."""
    try:
        gh(["pr", "merge", str(number), "--merge", *(extra or []), "--match-head-commit", head], checkout)
    except Refuse as e:
        try:
            seen = json.loads(gh(["pr", "view", str(number), "--json", "state,mergeCommit"], checkout))
            state = str(seen.get("state") or "").upper()
            if not state:
                return None, str(e), None
            sha = ((seen.get("mergeCommit") or {}).get("oid") or "") if state == "MERGED" else None
        except (Refuse, ValueError, AttributeError):
            return None, str(e), None
        return sha, str(e), True
    try:
        return gh(["pr", "view", str(number), "--json", "mergeCommit", "-q", ".mergeCommit.oid"], checkout).strip(), "", False
    except Refuse as e:  # merged; only its commit is unknown
        return "", f"the merge commit could not be read ({e})", False
