"""git's records read as plain data, never by running git (SRT-3 r4, r5, lc-a0jb.11; docs/sandbox.md, 'Which project it
is').

lane-srt runs outside every sandbox, in folders a sandbox writes. git run there obeys the folder's config (core.fsmonitor
runs a command, core.excludesFile names a file, a .git file names any repo), and in a folder that is no known checkout
all of that is the agent's. So outside, lane-srt runs no git and reads no git config value: which checkout a folder is
comes from the settings store (the project's main checkout, kept where no sandbox writes) and from the main checkout's
own `.git/worktrees/<id>/` entries (no sandbox writes those either). An index is never parsed (r5: a sandbox writes a
lane's index, and a second reading of git's format let a gitlink hide): nested repos are found on disk.

- known_checkouts(config_dir): [(main checkout, project name)] from the settings store.
- locate(cwd, checkouts): which known checkout cwd lies in (main or linked worktree), or None.
- linked_worktrees(common): the linked worktrees a main checkout's own entries name, and whether each agrees.
- nested_gits(root, folders, allowed): every folder below root that holds a `.git`, from a walk that follows no link.
- tracked_maybe(gitdir, common, names): which names an index may record (for srt's placeholders only).
- gitmodules_paths(file): the `path` values of a .gitmodules, read as text (a value it cannot read is not named)."""
import errno
import hashlib
import json
import os
import stat
import time
from pathlib import Path


def known_checkouts(config_dir: Path) -> list:
    """[(main checkout's real path, project name)]: each project's settings store
    (<config>/lane-control/projects/<key>/settings.json, written by project-setup) whose `root` keys that store (its
    folder name and the first 10 hex of its real path's sha256, as project-setup keys it) and is a folder. The name is
    the store's `name`, else the checkout's folder name, as project-setup names it."""
    out = []
    for f in sorted((Path(config_dir) / "projects").glob("*/settings.json")):
        try:
            st = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        root = st.get("root") if isinstance(st, dict) else None
        if not isinstance(root, str) or not os.path.isabs(root):
            continue
        real = Path(os.path.realpath(root))
        key = f"{real.name}-{hashlib.sha256(str(real).encode()).hexdigest()[:10]}"
        if f.parent.name != key or not real.is_dir():
            continue
        name = st.get("name") if isinstance(st.get("name"), str) and st.get("name") else real.name
        out.append((real, name))
    return out


def _read(p: Path, limit: int = 4096) -> "str | None":
    """A small record file's text, never through a link nor from a FIFO or a device (r5 m1)."""
    data = _read_regular(p, limit)
    return None if data is None else data.decode(errors="replace")


def _within(cwd: Path, top: Path) -> bool:
    return cwd == top or top in cwd.parents


def locate(cwd: Path, checkouts: list) -> "dict | None":
    """The known checkout cwd lies in: {worktree, gitdir, common, project, main, untrusted}, or None when it lies in
    none. A main checkout's `.git` must be a folder (never a link or a file). A linked worktree is found from the main
    checkout's `.git/worktrees/<id>/gitdir` (it names `<worktree>/.git`); its own `.git` file and the entry's
    `commondir` are read as text and must agree (r1 B2), else `untrusted` says why. The deepest match wins (a worktree
    kept inside its main checkout)."""
    cwd = Path(os.path.realpath(cwd))
    best = None
    for main, name in checkouts:
        common = main / ".git"
        if not common.is_dir() or common.is_symlink():
            if _within(cwd, main):
                cand = {"worktree": main, "gitdir": None, "common": None, "project": name, "main": main,
                        "untrusted": f"{main}/.git is not a folder"}
                best = cand if best is None or len(str(main)) > len(str(best["worktree"])) else best
            continue
        cands = [{"worktree": main, "gitdir": common, "common": common, "project": name, "main": main,
                  "untrusted": ""}]
        for wt, entry, why in linked_worktrees(common):
            if _within(cwd, wt):
                cands.append({"worktree": wt, "gitdir": entry, "common": common, "project": name, "main": main,
                              "untrusted": why})
        for c in cands:
            if _within(cwd, c["worktree"]) and (best is None or len(str(c["worktree"])) > len(str(best["worktree"]))):
                best = c
    return best


# ---- nested repos, found on disk (r5 B1: never from an index, whose format a sandbox writes) ----

WALK_SECONDS = 5.0  # a walk that takes longer refuses the start
WALK_ENTRIES = 400000  # names looked at; more refuses the start
WALK_DEPTH = 128  # folders deep; deeper refuses the start


class WalkError(Exception):
    """The walk could not look at every folder below the root: the start is refused, never taken as 'no repo'."""


def nested_gits(root: Path, folders: int, allowed: "set | frozenset" = frozenset()) -> list:
    """Every folder below root (relative paths) that holds a `.git` (a folder, a file, a link or anything else so named,
    any case), but for those in allowed; root's own `.git` is not one. git status outside goes into such a repo when the
    index names it (a gitlink) and obeys its config (core.fsmonitor): a gitlink with no `.git` on disk runs nothing, so
    the folders on disk are what counts, never what an index says (r5 B1: an index is the sandbox's to write, in a
    format git keeps changing). The walk opens each folder from its parent's descriptor with O_NOFOLLOW|O_DIRECTORY
    (a link is never followed, at the root or below, nor raced in between), never opens a file (a FIFO or a device is
    only a name here) and never goes into a `.git`. Raises WalkError when it cannot look at all of it: more than
    `folders` folders, WALK_ENTRIES names, WALK_DEPTH deep or WALK_SECONDS long, or a folder it cannot open or list."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC | getattr(os, "O_NONBLOCK", 0)
    deadline = time.monotonic() + WALK_SECONDS
    count = {"folders": 0, "entries": 0}
    found = []

    def visit(fd: int, rel: str, depth: int) -> None:
        count["folders"] += 1
        if count["folders"] > folders:
            raise WalkError(f"it holds more than {folders} folders")
        if depth > WALK_DEPTH:
            raise WalkError(f"{rel} is more than {WALK_DEPTH} folders deep")
        try:
            with os.scandir(fd) as it:
                entries = [(e.name, e.is_dir(follow_symlinks=False)) for e in it]
        except OSError as e:
            raise WalkError(f"{rel or '.'} cannot be listed ({e.strerror})")
        count["entries"] += len(entries)
        if count["entries"] > WALK_ENTRIES:
            raise WalkError(f"it holds more than {WALK_ENTRIES} names")
        if time.monotonic() > deadline:
            raise WalkError(f"looking took more than {WALK_SECONDS:g} s")
        subs = []
        for name, is_dir in sorted(entries):
            if name.lower() == ".git":
                if rel and rel not in allowed:
                    found.append(rel)
                continue  # never into a git dir (root's own included)
            if is_dir:
                subs.append(name)
        for name in subs:
            sub = f"{rel}/{name}" if rel else name
            try:
                cfd = os.open(name, flags, dir_fd=fd)
            except OSError as e:
                if e.errno == errno.ENOENT:
                    continue  # gone since it was listed
                raise WalkError(f"{sub} cannot be opened ({e.strerror})")
            try:
                visit(cfd, sub, depth + 1)
            finally:
                os.close(cfd)

    try:
        top = os.open(str(root), flags)
    except OSError as e:
        raise WalkError(f"{root} cannot be opened ({e.strerror})")
    try:
        visit(top, "", 0)
    finally:
        os.close(top)
    return found


def linked_worktrees(common: Path) -> list:
    """[(worktree, entry, why)]: each linked worktree the main checkout's `.git/worktrees/<id>/` names (its `gitdir`
    names `<worktree>/.git`); why is "" when the worktree's own `.git` file names that entry back and the entry's
    `commondir` names common (r1 B2), else what disagrees."""
    out = []
    try:
        entries = sorted(os.scandir(common / "worktrees"), key=lambda e: e.name)
    except OSError:
        return out
    for e in entries:
        if not e.is_dir(follow_symlinks=False):
            continue
        entry = Path(e.path)
        g = _read(entry / "gitdir")
        if not g or not g.strip():
            continue
        g = g.strip()
        wt = Path(os.path.realpath(g if os.path.isabs(g) else entry / g)).parent
        dotgit = _read(wt / ".git")
        cd = _read(entry / "commondir")
        back = None
        if dotgit and dotgit.startswith("gitdir:"):
            v = dotgit[len("gitdir:"):].strip()
            back = Path(os.path.realpath(v if os.path.isabs(v) else wt / v))
        why = ""
        if (wt / ".git").is_symlink() or back != entry:
            why = f"{wt}/.git does not name {entry}, the main checkout's entry for it"
        elif cd is not None and Path(os.path.realpath(entry / cd.strip())) != common:
            why = f"{entry}/commondir does not name {common}"
        out.append((wt, entry, why))
    return out


def tracked_maybe(gitdir: Path, common: "Path | None", names: list) -> "set | None":
    """Which of names this worktree's index may record, for the removal of srt's placeholders only (a name it may
    record is kept): a name is taken as recorded when its bytes, followed by a NUL or a '/', are anywhere in the index
    or a split-index base beside it (an index of version 2 or 3 holds every path whole). None, and nothing is removed,
    for anything else: an index that is not a regular file of at most INDEX_MAX bytes (opened O_NONBLOCK|O_NOFOLLOW,
    so a FIFO never hangs), or not version 2 or 3 (v4 shortens paths). No index: nothing recorded. The index is never
    parsed (r5 m1)."""
    files = []
    if os.path.lexists(Path(gitdir) / "index"):
        files.append(Path(gitdir) / "index")
    for d in dict.fromkeys([Path(gitdir), *([Path(common)] if common else [])]):
        try:
            files += sorted(p for p in d.iterdir() if p.name.startswith("sharedindex."))
        except OSError:
            pass
    blobs = []
    for f in files:
        data = _read_regular(f, INDEX_MAX)
        if data is None or len(data) < 12 or data[:4] != b"DIRC" or data[4:8] not in (b"\0\0\0\x02", b"\0\0\0\x03"):
            return None
        blobs.append(data)
    return {n for n in names if any(n.encode() + b"\0" in b or n.encode() + b"/" in b for b in blobs)}


INDEX_MAX = 64 << 20


def _read_regular(p: Path, limit: int) -> "bytes | None":
    """A regular file's bytes, at most limit of them, never through a link nor from a FIFO or a device; None else."""
    try:
        fd = os.open(str(p), os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > limit:
            return None
        chunks, n = [], 0
        while n <= limit:
            b = os.read(fd, min(1 << 20, limit + 1 - n))
            if not b:
                break
            chunks.append(b)
            n += len(b)
        return None if n > limit else b"".join(chunks)
    except OSError:
        return None
    finally:
        os.close(fd)


def gitmodules_paths(path: Path) -> set:
    """The `path` values of a .gitmodules' [submodule "..."] sections, read as text (no git, no includes). A value in
    a form this does not read (a quoted escape, a continued line) is simply not named."""
    text = _read(Path(path), 1 << 20)
    out, section = set(), False
    for line in (text or "").splitlines():
        s = line.strip()
        if not s or s[0] in "#;":
            continue
        if s.startswith("["):
            section = s.startswith("[submodule ") or s.startswith('[submodule"')
            continue
        k, eq, v = s.partition("=")
        if section and eq and k.strip().lower() == "path":
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] == '"':
                v = v[1:-1]
            if "\\" not in v and '"' not in v and v:
                out.add(v)
    return out
