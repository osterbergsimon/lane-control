#!/usr/bin/env python3
"""away-merge-guard.py: Claude Code PreToolUse hook (matcher Bash) of the ratchet (lc-ljsz). `lane-improve on` puts it in
the coordinator checkout's uncommitted .claude/settings.local.json (adapter.py install_away_denies) and `lane-improve
drained` takes it out; while it is there the mode is on or draining for that project, so it reads no state of its own.

Queued work (lanes running or queued when the ratchet started, the owner's issues) merges into its own target under the
project's usual rules, ratchet on or off. Only ratchet work is refused here: a `gh pr merge` of a PR whose base is an
away/* branch (it merges only through away-merge) or whose head is one (the away branch's summary PR: only the owner
merges it). Everything else runs as usual; pushes to the integration branch stay refused by the deny rules beside it.

It fails closed when it cannot tell: a PR named by branch or URL, an option it does not know, a merge it cannot read
(a command substitution, a `bash -c`, `eval`, `xargs`, a gh alias), a repository it cannot place (a `cd` to a
variable), gh failing or answering with no base and head, input that is not a hook call, or an error of its own. It
reads the command text only for commands that name both gh and a merge, so it costs nothing on any other call. A
refusal is exit 2 with the reason on stderr (Claude Code then blocks the call and shows the reason); the installed
command line adds `|| exit 2`, so a guard that cannot even start blocks too. A backstop, not a wall: away-merge, the
persona rule and branch protection are the real guards (record.md).
"""
import json
import os
import re
import subprocess
import sys

GH_WORD = re.compile(r"(?<![\w.-])gh(?![\w.-])")
MERGE = re.compile(r"merge", re.I)
HIDDEN = ("$(", "`", "<(", ">(")
API_MERGE = re.compile(r"/pulls?/[^/\s]+/merge\b|mergePullRequest|enablePullRequestAutoMerge")
RESERVED = {"{", "}", "!", "if", "then", "do", "else", "elif", "while", "until", "fi", "done", "time"}
WRAPPERS = {"sudo", "doas", "env", "command", "exec", "nohup", "nice", "builtin", "stdbuf", "timeout"}
ASSIGN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
# gh commands that never merge a PR: one of these that names a merge (`gh pr view --json mergeable`) runs as usual
SAFE_TOP = {"issue", "repo", "run", "workflow", "release", "search", "label", "status", "browse", "gist", "cache",
            "auth", "ruleset", "secret", "variable", "project", "help", "version", "completion"}
SAFE_PR = {"list", "view", "create", "edit", "comment", "checks", "diff", "review", "ready", "close", "reopen", "status",
           "checkout", "lock", "unlock", "update-branch"}
# `gh pr merge` options (gh 2.x); any other is odd argv and refused
MERGE_BOOL = {"-m", "--merge", "-s", "--squash", "-r", "--rebase", "-d", "--delete-branch", "--auto", "--admin",
              "--disable-auto"}
MERGE_VALUE = {"-R", "--repo", "-b", "--body", "-F", "--body-file", "-t", "--subject", "-A", "--author-email",
               "--match-head-commit"}
PR_NUMBER = re.compile(r"[1-9][0-9]{0,9}")
GH_TIMEOUT = 30


class Refuse(Exception):
    pass


def scan(text: str) -> list:
    """Split a shell command into items: ("seg", words) and ("open",) / ("close",) for a subshell. Quotes are
    removed, a redirect stays one word (`2>&1`). ValueError on an unterminated quote."""
    items, words, cur = [], [], None

    def end_word():
        nonlocal cur
        if cur is not None:
            words.append(cur)
        cur = None

    def end_seg():
        nonlocal words
        end_word()
        if words:
            items.append(("seg", words))
        words = []

    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == "\\":
            if text[i + 1:i + 2] == "\n":
                i += 2
                continue
            cur = (cur or "") + text[i + 1:i + 2]
            i += 2
        elif c == "'":
            j = text.find("'", i + 1)
            if j < 0:
                raise ValueError("an unterminated quote")
            cur = (cur or "") + text[i + 1:j]
            i = j + 1
        elif c == '"':
            j, buf = i + 1, ""
            while j < n and text[j] != '"':
                if text[j] == "\\" and j + 1 < n:
                    buf += text[j + 1]
                    j += 2
                else:
                    buf += text[j]
                    j += 1
            if j >= n:
                raise ValueError("an unterminated quote")
            cur = (cur or "") + buf
            i = j + 1
        elif c in " \t":
            end_word()
            i += 1
        elif c == "&" and ((cur or "").endswith((">", "<")) or text[i + 1:i + 2] == ">"):
            cur = (cur or "") + c  # a redirect: 2>&1, &>file
            i += 1
        elif c in ";\n|&":
            end_seg()
            i += 1
        elif c in "()":
            end_seg()
            items.append(("open",) if c == "(" else ("close",))
            i += 1
        else:
            cur = (cur or "") + c
            i += 1
    end_seg()
    return items


def drop_redirects(words: list) -> list:
    out, i = [], 0
    while i < len(words):
        w = words[i]
        if re.match(r"(\d*|&)[<>]", w):
            if re.fullmatch(r"(\d*|&)(>>?|<<?|>&|<&)", w):
                i += 1  # the target is the next word
            i += 1
            continue
        out.append(w)
        i += 1
    return out


def strip_prefix(words: list) -> list:
    """Words without reserved words, VAR=x assignments and wrapper commands (`timeout 60`, `env A=1`) in front."""
    while True:
        while words and (words[0] in RESERVED or ASSIGN.match(words[0])):
            words = words[1:]
        if not words or os.path.basename(words[0]) not in WRAPPERS:
            return words
        w = os.path.basename(words[0])
        words = words[1:]
        while words and (words[0].startswith("-") or (w == "env" and ASSIGN.match(words[0]))):
            words = words[1:]
        if w == "timeout" and words:
            words = words[1:]


def cd_to(cwd, arg):
    """The directory after `cd <arg>` from cwd (None: cannot be told)."""
    home = os.environ.get("HOME", "")
    if arg is None:
        return home or None
    if arg == "-" or re.search(r"[$`*?\[\]{}]", arg) or (arg.startswith("~") and not (arg == "~" or arg.startswith("~/"))):
        return None
    if arg == "~" or arg.startswith("~/"):
        arg = home + arg[1:]
    if not os.path.isabs(arg):
        if cwd is None:
            return None
        arg = os.path.join(cwd, arg)
    return os.path.normpath(arg)


def loose_positionals(args: list) -> list:
    pos, i = [], 0
    while i < len(args):
        a = args[i]
        if a in ("-R", "--repo", "--hostname"):
            i += 2
            continue
        if not a.startswith("-"):
            pos.append(a)
        i += 1
    return pos


def check_merge(args: list, cwd, run_gh) -> None:
    """`gh <args>` that merges a PR: refuse unless gh says its base and head are not away/* branches."""
    pos, repo, i = [], None, 0
    while i < len(args):
        a = args[i]
        name, eq, value = a.partition("=")
        if a in MERGE_BOOL:
            pass
        elif a in MERGE_VALUE:
            if i + 1 >= len(args):
                raise Refuse(f"`{a}` has no value")
            if a in ("-R", "--repo"):
                repo = args[i + 1]
            i += 1
        elif a.startswith("--") and eq and name in MERGE_VALUE:
            if name == "--repo":
                repo = value
        elif a.startswith("-"):
            raise Refuse(f"it does not know the option `{a}`")
        else:
            pos.append(a)
        i += 1
    if pos[:2] != ["pr", "merge"]:
        raise Refuse("it cannot read this gh command line")
    sel = pos[2:]
    if len(sel) != 1 or not PR_NUMBER.fullmatch(sel[0]):
        raise Refuse("the PR is not named by its number (`gh pr merge <number> ...`)")
    n = sel[0]
    if repo is None and cwd is None:
        raise Refuse("it cannot tell which repository the command runs in (pass `-R <owner/repo>` or run it from the checkout)")
    base, head = run_gh(n, repo, cwd)
    if base.startswith("away/"):
        raise Refuse(f"PR #{n} goes into {base}, an away branch: it merges only through away-merge "
                     f"(core/scripts/away-merge --project <project> --pr {n} --item \"<title>\"), after the review comment")
    if head.startswith("away/"):
        raise Refuse(f"PR #{n} is the summary PR of {head} (into {base}): only the owner merges it, never an agent")


def check_gh(words: list, cwd, run_gh) -> None:
    args = words[1:]
    pos = loose_positionals(args)
    if pos[:2] == ["pr", "merge"]:
        return check_merge(args, cwd, run_gh)
    if pos[:1] == ["api"]:
        if any(API_MERGE.search(w) for w in args):
            raise Refuse("a gh api call that merges a PR is not read here; use `gh pr merge <number>`")
        return None
    if pos[:1] == ["pr"] and pos[1:2] and pos[1] in SAFE_PR:
        return None
    if pos[:1] and pos[0] in SAFE_TOP:
        return None
    raise Refuse("it cannot read this gh command line")


def analyze(command: str, cwd, run_gh) -> None:
    """Raise Refuse when the command may merge ratchet work, or when it cannot tell."""
    if not (GH_WORD.search(command) and MERGE.search(command)):
        return
    if any(h in command for h in HIDDEN):
        raise Refuse("it cannot read a merge inside a command substitution")
    try:
        items = scan(command)
    except ValueError as e:
        raise Refuse(f"it cannot read the command ({e})") from None
    stack, d = [], cwd
    for item in items:
        if item[0] == "open":
            stack.append(d)
            continue
        if item[0] == "close":
            d = stack.pop() if stack else None
            continue
        words = strip_prefix(drop_redirects(item[1]))
        if not words:
            continue
        name = os.path.basename(words[0])
        if name in ("cd", "pushd"):
            rest = [w for w in words[1:] if not re.fullmatch(r"-[LPe@]+", w)]
            d = cd_to(d, rest[0] if rest else None)
            continue
        if name == "popd":
            d = None
            continue
        joined = " ".join(words)
        if "$" in name and MERGE.search(joined):
            raise Refuse(f"it cannot tell what runs as `{name[:40]}`")
        if not (GH_WORD.search(joined) and MERGE.search(joined)):
            continue
        if name != "gh":
            raise Refuse(f"it cannot read a merge run through `{name[:40]}`")
        check_gh(words, d, run_gh)


def gh_branches(n: str, repo, cwd) -> tuple:
    """(base, head) of PR n from gh; Refuse when gh fails or does not answer with both."""
    argv = ["gh", "pr", "view", n, "--json", "baseRefName,headRefName"] + (["-R", repo] if repo else [])
    try:
        r = subprocess.run(argv, cwd=cwd if cwd and os.path.isdir(cwd) else None, capture_output=True, text=True,
                           timeout=GH_TIMEOUT, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as e:
        raise Refuse(f"it cannot tell where PR #{n} goes: gh did not run ({e})") from None
    if r.returncode != 0:
        why = (r.stderr.strip().splitlines() or [f"exit {r.returncode}"])[0][:200]
        raise Refuse(f"it cannot tell where PR #{n} goes: gh says {why}")
    try:
        data = json.loads(r.stdout)
        base, head = data["baseRefName"], data["headRefName"]
    except (ValueError, KeyError, TypeError):
        raise Refuse(f"it cannot tell where PR #{n} goes: gh gave no base and head") from None
    if not (isinstance(base, str) and base and isinstance(head, str) and head):
        raise Refuse(f"it cannot tell where PR #{n} goes: gh gave no base and head")
    return base, head


def refusal(why: str) -> str:
    return (f"The ratchet is on for this project and this merge is refused: {why}. Queued work (lanes running or queued "
            "when the ratchet started, the owner's issues) merges into its own target as usual: run `gh pr merge <number> "
            "--merge --match-head-commit <full head sha>` as a plain command of its own, in the project's checkout. Ratchet "
            "work merges only through away-merge (into the away branch, or a maintenance item through `away-merge "
            "--maintenance`), and the summary PR only by the owner. Do not go around this.")


RAW = {"text": ""}


def main() -> int:
    try:
        RAW["text"] = sys.stdin.read()
        call = json.loads(RAW["text"])
        if not isinstance(call, dict):
            raise ValueError("not an object")
    except ValueError:
        print(refusal("the guard could not read the hook call"), file=sys.stderr)
        return 2
    if call.get("tool_name") != "Bash":
        return 0
    command = (call.get("tool_input") or {}).get("command") if isinstance(call.get("tool_input"), dict) else None
    if not isinstance(command, str):
        return 0
    cwd = call.get("cwd") if isinstance(call.get("cwd"), str) and os.path.isabs(call.get("cwd")) else None
    try:
        analyze(command, cwd, gh_branches)
    except Refuse as e:
        print(refusal(str(e)), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # noqa: BLE001  an error of its own fails closed for a call that may merge, never for others
        if GH_WORD.search(RAW["text"]) and MERGE.search(RAW["text"]):
            print(refusal(f"the guard failed ({e!r})"), file=sys.stderr)
            sys.exit(2)
        sys.exit(0)
