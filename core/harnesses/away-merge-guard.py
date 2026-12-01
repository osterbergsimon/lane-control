#!/usr/bin/env python3
"""away-merge-guard.py: the ratchet's merge guard (lc-ljsz), one reader for both harnesses. Claude Code runs it as a
PreToolUse hook on Bash, put in the coordinator checkout's uncommitted .claude/settings.local.json by `lane-improve on`
and taken out by `lane-improve drained` (claude/adapter.py); OpenCode's lane-away-guard.js plugin runs it the same way
for a shell call that names a merge (opencode/adapter.py records its path). While it is installed the mode is on or
draining for that project, so it reads no state of its own. Input: the hook call as JSON on stdin ({"tool_name": "Bash",
"tool_input": {"command": ...}, "cwd": ...}). Exit 0 lets the call run; exit 2 refuses it, the reason on stderr.

Queued work (lanes running or queued when the ratchet started, the owner's issues) merges into its own target under the
project's usual rules, ratchet on or off. Ratchet work never merges here: it goes through away-merge, which runs gh
itself, and the summary PR is the owner's. So a merge is let through only when all of this holds:
- The whole command is one plain `gh pr merge <number> --match-head-commit <full sha> [known flags]`, optionally after
  `cd <literal path> &&`: no wrapper, no VAR=, no `$`, brace or glob in its words, no `--admin` or `--auto`.
- gh says the PR's base and head are not away/* branches, its head is the pinned commit, and its body does not carry
  the away entry headings ("Existing work checked", "How to drop it": a ratchet item, maintenance ones included).
- Its head carries no commit of an away/* branch that its base does not have: for each away branch, the merge base of
  the away tip and the PR's head must be on the base branch (GitHub's compare API, by sha). A build lane cut from the
  away branch fails this whatever its PR's base says; queued work cut from main passes, before and after an adoption.
Any other command that names a merge (after quotes are taken out, so `mer''ge` counts) is refused when it could merge
in a way this cannot read: a gh call with `$`, braces or globs, `gh api` naming a merge, a gh alias or extension naming
one, a command word that is a variable, a command substitution, `$'...'` or a heredoc, or a runner (a shell, eval,
xargs, watch, ssh, python...) given gh or a merge. A command that only mentions one in text (`git commit -m`) runs.
Anything it cannot tell fails closed: gh failing or giving no answer, an unreadable hook call, its own deadline, an
error of its own. A backstop, not a wall: away-merge, the persona rule and branch protection are the real guards; what
stays open is in claude/record.md.
"""
import json
import os
import re
import signal
import subprocess
import sys
import time
import urllib.parse

MERGE_WORD = re.compile(r"(?<![\w-])merges?(?![\w-])|mergebranch|mergepullrequest|enqueuepullrequest|automerge", re.I)
GH_WORD = re.compile(r"(?<![\w.-])gh(?![\w.-])")
HIDDEN = ("$(", "`", "<(", ">(", "$'", "<<")
SPECIAL = re.compile(r"[$`{}*?\[\]~]")
RESERVED = {"{", "}", "!", "if", "then", "do", "else", "elif", "while", "until", "fi", "done", "time"}
WRAPPERS = {"sudo", "doas", "env", "command", "exec", "nohup", "nice", "builtin", "stdbuf", "timeout", "ionice", "chrt"}
RUNNERS = {"bash", "sh", "zsh", "dash", "ksh", "fish", "csh", "tcsh", "eval", "xargs", "watch", "ssh", "parallel", "su",
           "runuser", "script", "find", "busybox", "node", "perl", "ruby", "make", "nix-shell", "flock", "setsid",
           "unbuffer", "chroot", "systemd-run", "firejail", "bwrap", "source", "."}
ASSIGN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
SAFE_TOP = {"issue", "repo", "run", "workflow", "release", "search", "label", "status", "browse", "gist", "cache",
            "auth", "ruleset", "secret", "variable", "project", "help", "version", "completion"}
SAFE_PR = {"list", "view", "create", "edit", "comment", "checks", "diff", "review", "ready", "close", "reopen", "status",
           "checkout", "lock", "unlock", "update-branch"}
MERGE_BOOL = {"-m", "--merge", "-s", "--squash", "-r", "--rebase", "-d", "--delete-branch", "--disable-auto"}
MERGE_VALUE = {"-R", "--repo", "-b", "--body", "-F", "--body-file", "-t", "--subject", "-A", "--author-email",
               "--match-head-commit"}
REFUSED_FLAGS = {"--admin": "skips branch protection", "--auto": "merges later, after this check"}
PR_NUMBER = re.compile(r"[1-9][0-9]{0,9}")
SHA = re.compile(r"[0-9a-f]{40}")
REPO = re.compile(r"(?:[A-Za-z0-9.-]+/)?[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
PR_URL = re.compile(r"https://([A-Za-z0-9.-]+)/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/pull/([0-9]+)")
# the away entry's headings that only a ratchet item's PR carries (core/improve.py ENTRY_HEADINGS; tests keep them in step)
ENTRY_MARKS = ("Existing work checked", "How to drop it")
MAX_AWAY = 10        # away branches it will check; more is refused (a project has at most one, ever)
DEADLINE_S = 90      # the whole check; the installed hook's timeout is above it (claude/adapter.py)
CALL_S = 20          # one gh call


class Refuse(Exception):
    pass


def normalize(text: str) -> str:
    """The text as the shell would join it: no backslash-newline, no quotes, no backslashes."""
    return re.sub(r"['\"\\]", "", text.replace("\\\n", ""))


def scan(text: str) -> list:
    """Items of a shell command: ("seg", words), ("sep", op) for ; newline && || | &, ("open",) and ("close",) for a
    subshell. Quotes are taken out, a `#` comment at a word's start is dropped (as bash does), a redirect stays one word
    (`2>&1`). ValueError on an unterminated quote."""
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
        elif c == "#" and cur is None:
            while i < n and text[i] != "\n":
                i += 1
        elif c in " \t":
            end_word()
            i += 1
        elif c == "&" and ((cur or "").endswith((">", "<")) or text[i + 1:i + 2] == ">"):
            cur = (cur or "") + c  # a redirect: 2>&1, &>file
            i += 1
        elif c in ";\n|&":
            end_seg()
            op = text[i:i + 2] if text[i:i + 2] in ("&&", "||") else c
            items.append(("sep", op))
            i += len(op)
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
            if re.fullmatch(r"(\d*|&)(>>?|<<?|>&|<&|&>>?)", w):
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


def classify(words: list) -> "str | None":
    """"merge" for a `gh pr merge` segment, None for one that cannot merge; Refuse for one that could merge in a way
    this cannot read. Called only for a command that names a merge somewhere."""
    w = drop_redirects(words)
    s = strip_prefix(w)
    if not s:
        return None
    text = " ".join(s)
    merge, gh = MERGE_WORD.search(text), GH_WORD.search(text)
    name = s[0]
    base = os.path.basename(name)
    if "$" in name or re.search(r"\s", name):
        raise Refuse(f"it cannot tell what runs as `{name[:40]}`")
    if (base in RUNNERS or base.startswith("python")) and (merge or gh):
        raise Refuse(f"it cannot read a merge run through `{base[:40]}`")
    if base != "gh":
        return None
    if any(SPECIAL.search(x) for x in s[1:]):
        raise Refuse("a gh command with `$`, braces or globs in a command that names a merge cannot be read")
    pos = loose_positionals(s[1:])
    if pos[:2] == ["pr", "merge"]:
        return "merge"
    if pos[:1] in (["api"], ["alias"], ["extension"], ["ext"]) and merge:
        raise Refuse(f"`gh {pos[0]}` naming a merge is not read here; use `gh pr merge <number>`")
    if pos[:1] == ["pr"] and pos[1:2] and pos[1] in SAFE_PR:
        return None
    if pos[:1] and pos[0] in SAFE_TOP:
        return None
    if merge:
        raise Refuse("it cannot read this gh command line")
    return None


def cd_to(cwd, arg):
    """The directory after `cd <arg>` from cwd; Refuse when it cannot be told."""
    home = os.environ.get("HOME", "")
    shown = arg[:40]
    if (arg == "~" or arg.startswith("~/")) and os.path.isabs(home):
        arg = home + arg[1:]
    if arg == "-" or SPECIAL.search(arg):
        raise Refuse(f"it cannot tell where `cd {shown}` goes")
    if not os.path.isabs(arg):
        if cwd is None:
            raise Refuse("it cannot tell which directory the command starts in")
        arg = os.path.join(cwd, arg)
    return os.path.normpath(arg)


def plain_merge(items: list, cwd):
    """(merge words, directory) when the command is exactly `gh pr merge ...` or `cd <literal> && gh pr merge ...`."""
    while items and items[-1][0] == "sep" and items[-1][1] in (";", "\n"):
        items = items[:-1]
    while items and items[0][0] == "sep" and items[0][1] == "\n":
        items = items[1:]
    shape = [it[0] for it in items]
    if shape == ["seg"]:
        return drop_redirects(items[0][1]), cwd
    if shape == ["seg", "sep", "seg"] and items[1][1] == "&&":
        cd = items[0][1]
        if cd[0] == "cd" and len(cd) == 2 and not cd[1].startswith("-"):
            return drop_redirects(items[2][1]), cd_to(cwd, cd[1])
    raise Refuse("a merge goes through only as a plain command of its own (`gh pr merge <number> --merge "
                 "--match-head-commit <full head sha>`, optionally after `cd <path> &&`)")


def parse_merge(words: list) -> dict:
    """The strict reading of a plain `gh pr merge`: {n, repo, pin}; Refuse for anything else."""
    if not (words and (words[0] == "gh" or (os.path.isabs(words[0]) and os.path.basename(words[0]) == "gh"))
            and not SPECIAL.search(words[0])):
        raise Refuse("a merge goes through only as gh itself: no wrapper and no VAR= in front")
    pos, repo, pin, i = [], None, None, 1
    args = words
    while i < len(args):
        a = args[i]
        name, eq, value = a.partition("=")
        if SPECIAL.search(a):
            raise Refuse(f"`{a[:40]}` has `$`, braces or globs")
        if a in REFUSED_FLAGS or (eq and name in REFUSED_FLAGS):
            raise Refuse(f"`{name}` {REFUSED_FLAGS[name]}, so it is not used while the ratchet is on")
        if a in MERGE_BOOL:
            pass
        elif a in MERGE_VALUE or (a.startswith("--") and eq and name in MERGE_VALUE):
            if not eq:
                if i + 1 >= len(args):
                    raise Refuse(f"`{a}` has no value")
                name, value = a, args[i + 1]
                if SPECIAL.search(value):
                    raise Refuse(f"`{value[:40]}` has `$`, braces or globs")
                i += 1
            if name in ("-R", "--repo"):
                repo = value
            elif name == "--match-head-commit":
                pin = value
        elif a.startswith("-"):
            raise Refuse(f"it does not know the option `{a[:40]}`")
        else:
            pos.append(a)
        i += 1
    if pos[:2] != ["pr", "merge"]:
        raise Refuse("it cannot read this gh command line")
    sel = pos[2:]
    if len(sel) != 1 or not PR_NUMBER.fullmatch(sel[0]):
        raise Refuse("the PR is not named by its number (`gh pr merge <number> ...`)")
    if repo is not None and not REPO.fullmatch(repo):
        raise Refuse(f"it cannot read the repository `{repo[:60]}`")
    if pin is None or not SHA.fullmatch(pin):
        raise Refuse("the merge does not pin the head (`--match-head-commit <full 40-character head sha>`)")
    return {"n": sel[0], "repo": repo, "pin": pin}


def analyze(command: str, cwd, gh) -> None:
    """Raise Refuse when the command may merge ratchet work, or when it cannot tell. gh(argv, cwd) runs gh."""
    if not MERGE_WORD.search(normalize(command)):
        return
    hidden = [h for h in HIDDEN if h in command]
    if hidden:
        raise Refuse(f"it cannot read a command with `{hidden[0]}` that names a merge (if it only mentions one in text, "
                     "put that text in a file, or split the command)")
    try:
        items = scan(command)
    except ValueError as e:
        raise Refuse(f"it cannot read the command ({e})") from None
    merges = [it for it in items if it[0] == "seg" and classify(it[1]) == "merge"]
    if not merges:
        return
    if len(merges) > 1:
        raise Refuse("one merge per command")
    words, d = plain_merge(items, cwd)
    m = parse_merge(words)
    if m["repo"] is None and d is None:
        raise Refuse("it cannot tell which repository the command runs in (pass `-R <owner/repo>` or run it from the "
                     "checkout)")
    check_pr(m, d, gh)


def _json(gh, argv, cwd, what):
    out = gh(argv, cwd)
    try:
        return json.loads(out)
    except ValueError:
        raise Refuse(f"it cannot tell {what}: gh gave no JSON") from None


def check_pr(m: dict, cwd, gh) -> None:
    n = m["n"]
    view = ["pr", "view", n, "--json", "baseRefName,headRefName,headRefOid,body,url"] + (["-R", m["repo"]] if m["repo"] else [])
    pr = _json(gh, view, cwd, f"where PR #{n} goes")
    try:
        base, head, oid, body, url = (pr[k] for k in ("baseRefName", "headRefName", "headRefOid", "body", "url"))
    except (KeyError, TypeError):
        raise Refuse(f"it cannot tell where PR #{n} goes: gh gave no base and head") from None
    if not all(isinstance(x, str) and x for x in (base, head, oid, url)) or not isinstance(body, str):
        raise Refuse(f"it cannot tell where PR #{n} goes: gh gave no base and head")
    if base.startswith("away/"):
        raise Refuse(f"PR #{n} goes into {base}, an away branch: it merges only through away-merge "
                     f"(core/scripts/away-merge --project <project> --pr {n} --item \"<title>\"), after the review comment")
    if head.startswith("away/"):
        raise Refuse(f"PR #{n} is the summary PR of {head} (into {base}): only the owner merges it, never an agent")
    if oid != m["pin"]:
        raise Refuse(f"PR #{n}'s head is {oid[:12]}, not the pinned {m['pin'][:12]}: read the head again")
    marks = [h for h in ENTRY_MARKS if re.search(rf"(?mi)^\s{{0,3}}#{{1,6}}\s+{re.escape(h)}\s*#*\s*$", body)]
    if len(marks) == len(ENTRY_MARKS):
        raise Refuse(f"PR #{n} carries the away entry in its body, so it is a ratchet item: it merges only through "
                     "away-merge (a maintenance item through `away-merge --maintenance`)")
    u = PR_URL.fullmatch(url)
    if not u or u.group(4) != n:
        raise Refuse(f"it cannot tell which repository PR #{n} is in (gh gave `{url[:80]}`)")
    host, owner, repo = u.group(1), u.group(2), u.group(3)
    api = ["api"] + ([] if host == "github.com" else ["--hostname", host])
    refs = _json(gh, api + [f"repos/{owner}/{repo}/git/matching-refs/heads/away/"], cwd, "which away branches exist")
    if not isinstance(refs, list) or len(refs) > MAX_AWAY:
        raise Refuse("it cannot tell which away branches exist")
    q = urllib.parse.quote(base, safe="")
    for r in refs:
        try:
            ref, tip = r["ref"], r["object"]["sha"]
        except (KeyError, TypeError):
            raise Refuse("it cannot tell which away branches exist") from None
        if not (isinstance(ref, str) and ref.startswith("refs/heads/away/") and isinstance(tip, str) and SHA.fullmatch(tip)):
            raise Refuse("it cannot tell which away branches exist")
        away = ref[len("refs/heads/"):]
        c = _json(gh, api + [f"repos/{owner}/{repo}/compare/{tip}...{oid}"], cwd, f"what PR #{n} shares with {away}")
        mb = (c.get("merge_base_commit") or {}).get("sha") if isinstance(c, dict) else None
        if not (isinstance(mb, str) and SHA.fullmatch(mb)):
            raise Refuse(f"it cannot tell what PR #{n} shares with {away}")
        c = _json(gh, api + [f"repos/{owner}/{repo}/compare/{q}...{mb}"], cwd, f"whether {base} holds {away}'s part")
        status = c.get("status") if isinstance(c, dict) else None
        if status in ("behind", "identical"):
            continue
        if status in ("ahead", "diverged"):
            raise Refuse(f"PR #{n}'s head carries commits of {away} that {base} does not have: it is ratchet work, cut "
                         "from the away branch, and merges only through away-merge")
        raise Refuse(f"it cannot tell whether {base} holds {away}'s part of PR #{n}")


class Gh:
    """Runs gh under one deadline for the whole check; each call is killed with its process group at its timeout."""

    def __init__(self, deadline: float):
        self.deadline = deadline

    def __call__(self, argv: list, cwd) -> str:
        left = self.deadline - time.monotonic()
        if left <= 1:
            raise Refuse("it ran out of time asking gh")
        try:
            p = subprocess.Popen(["gh", *argv], cwd=cwd if cwd and os.path.isdir(cwd) else None, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
        except OSError as e:
            raise Refuse(f"gh did not run ({e})") from None
        try:
            out, err = p.communicate(timeout=min(CALL_S, left))
        except subprocess.TimeoutExpired:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except OSError:
                pass
            raise Refuse("gh did not answer in time") from None
        if p.returncode != 0:
            why = (err.strip().splitlines() or [f"exit {p.returncode}"])[0][:200]
            raise Refuse(f"it cannot tell: gh says {why}")
        return out


def refusal(why: str) -> str:
    return (f"The ratchet is on for this project and this command is refused: {why}. Queued work (lanes running or queued "
            "when the ratchet started, the owner's issues) merges into its own target as usual: `gh pr merge <number> "
            "--merge --match-head-commit <full head sha>` as a plain command of its own, in the project's checkout. "
            "Ratchet work merges only through away-merge (into the away branch, or a maintenance item through "
            "`away-merge --maintenance`), and the summary PR only by the owner. Do not go around this; if a queued "
            "lane's merge is refused, tell the owner.")


RAW = {"text": ""}


def main() -> int:
    deadline = time.monotonic() + DEADLINE_S
    try:
        RAW["text"] = sys.stdin.read()
        call = json.loads(RAW["text"])
    except ValueError:
        call = None
    if not (isinstance(call, dict) and isinstance(call.get("tool_name"), str)):
        print(refusal("the guard could not read the hook call"), file=sys.stderr)
        return 2
    if call["tool_name"] != "Bash":
        return 0
    ti = call.get("tool_input")
    command = ti.get("command") if isinstance(ti, dict) else None
    if not isinstance(command, str):
        return 0
    cwd = call.get("cwd") if isinstance(call.get("cwd"), str) and os.path.isabs(call.get("cwd")) else None
    try:
        analyze(command, cwd, Gh(deadline))
    except Refuse as e:
        print(refusal(str(e)), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # noqa: BLE001  an error of its own fails closed for a call that names a merge
        if MERGE_WORD.search(normalize(RAW["text"])) or not RAW["text"]:
            print(refusal(f"the guard failed ({e!r})"), file=sys.stderr)
            sys.exit(2)
        sys.exit(0)
