"""git's records read as plain data, never by running git (SRT-3 r4, lc-a0jb.11; docs/sandbox.md, 'Which project it is').

lane-srt runs outside every sandbox, in folders a sandbox writes. git run there obeys the folder's config (core.fsmonitor
runs a command, core.excludesFile names a file, a .git file names any repo), and in a folder that is no known checkout
all of that is the agent's. So outside, lane-srt runs no git and reads no git config value: which checkout a folder is
comes from the settings store (the project's main checkout, kept where no sandbox writes) and from the main checkout's
own `.git/worktrees/<id>/` entries (no sandbox writes those either), and what an index holds is read from its bytes.

- known_checkouts(config_dir): [(main checkout, project name)] from the settings store.
- locate(cwd, checkouts): which known checkout cwd lies in (main or linked worktree), or None.
- index_paths(gitdir): every path an index records, with its mode (a gitlink is 0o160000); never runs git.
- gitmodules_paths(file): the `path` values of a .gitmodules, read as text (a value it cannot read is not named)."""
import hashlib
import json
import os
import struct
from pathlib import Path

GITLINK = 0o160000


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
    """A small record file's text, never through a link."""
    try:
        fd = os.open(str(p), os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return None
    try:
        return os.read(fd, limit).decode(errors="replace")
    except OSError:
        return None
    finally:
        os.close(fd)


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
        try:
            entries = sorted(os.scandir(common / "worktrees"), key=lambda e: e.name)
        except OSError:
            entries = []
        for e in entries:
            if not e.is_dir(follow_symlinks=False):
                continue
            entry = Path(e.path)
            g = _read(entry / "gitdir")
            if not g or not g.strip():
                continue
            g = g.strip()
            wt = Path(os.path.realpath(g if os.path.isabs(g) else entry / g)).parent
            if not _within(cwd, wt):
                continue
            cand = {"worktree": wt, "gitdir": entry, "common": common, "project": name, "main": main,
                    "untrusted": ""}
            dotgit = _read(wt / ".git")
            cd = _read(entry / "commondir")
            back = None
            if dotgit and dotgit.startswith("gitdir:"):
                v = dotgit[len("gitdir:"):].strip()
                back = Path(os.path.realpath(v if os.path.isabs(v) else wt / v))
            if (wt / ".git").is_symlink() or back != entry:
                cand["untrusted"] = f"{wt}/.git does not name {entry}, the main checkout's entry for it"
            elif cd is not None and Path(os.path.realpath(entry / cd.strip())) != common:
                cand["untrusted"] = f"{entry}/commondir does not name {common}"
            cands.append(cand)
        for c in cands:
            if _within(cwd, c["worktree"]) and (best is None or len(str(c["worktree"])) > len(str(best["worktree"]))):
                best = c
    return best


# ---- the index, read as data ----

class IndexError_(ValueError):
    pass


def _varint(data: bytes, off: int) -> "tuple[int, int]":
    """git's offset varint (index v4's prefix length)."""
    c = data[off]
    off += 1
    val = c & 0x7F
    while c & 0x80:
        val += 1
        c = data[off]
        off += 1
        val = (val << 7) + (c & 0x7F)
    return val, off


def _entries(data: bytes, hs: int) -> list:
    if len(data) < 12 + hs or data[:4] != b"DIRC":
        raise IndexError_("not an index")
    ver, n = struct.unpack(">II", data[4:12])
    if ver not in (2, 3, 4):
        raise IndexError_(f"index version {ver}")
    off, prev, out = 12, b"", []
    end = len(data) - hs
    for _ in range(n):
        start = off
        if off + 40 + hs + 2 > end:
            raise IndexError_("truncated entry")
        mode = struct.unpack(">I", data[off + 24:off + 28])[0]
        off += 40 + hs
        flags = struct.unpack(">H", data[off:off + 2])[0]
        off += 2
        if flags & 0x4000:
            if ver < 3:
                raise IndexError_("extended flags in a v2 index")
            off += 2
        if ver == 4:
            strip, off = _varint(data, off)
            nul = data.index(b"\0", off, end)
            if strip > len(prev):
                raise IndexError_("bad prefix")
            name = prev[:len(prev) - strip] + data[off:nul]
            off = nul + 1
        else:
            nul = data.index(b"\0", off, end)
            name = data[off:nul]
            total = nul - start
            off = start + total + (8 - total % 8)
            if off > end or any(data[nul:off]):
                raise IndexError_("bad padding")
        prev = name
        out.append((mode, name.decode(errors="surrogateescape")))
    while off < end:  # extensions: each a 4-byte signature and a 4-byte size
        if off + 8 > end:
            raise IndexError_("truncated extension")
        size = struct.unpack(">I", data[off + 4:off + 8])[0]
        off += 8 + size
    if off != end:
        raise IndexError_("bad extensions")
    return out


def read_index(path: Path) -> list:
    """[(mode, path)] of one index file, read through no link; raises IndexError_ (or OSError) when it is not one.
    The object id is 20 bytes (SHA-1) or 32 (SHA-256): the trailing checksum says which, else (index.skipHash) the
    size that parses whole."""
    fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as f:
        data = f.read()
    sizes = [hs for hs, h in ((20, hashlib.sha1), (32, hashlib.sha256))
             if len(data) > hs and h(data[:-hs]).digest() == data[-hs:]] or [20, 32]
    err = None
    for hs in sizes:
        try:
            return _entries(data, hs)
        except (IndexError_, ValueError, struct.error, IndexError) as e:
            err = e
    raise IndexError_(f"{path}: {err}")


def index_paths(gitdir: Path, common: "Path | None" = None) -> list:
    """[(mode, path)] of a worktree's index (gitdir/index) and any split-index base beside it (sharedindex.*, all of
    them: what it holds may only be more). No index: []. Raises IndexError_ when one cannot be read as an index."""
    out = []
    idx = Path(gitdir) / "index"
    if os.path.lexists(idx):
        out += read_index(idx)
    for d in dict.fromkeys([Path(gitdir), *([Path(common)] if common else [])]):
        try:
            shared = sorted(p for p in d.iterdir() if p.name.startswith("sharedindex."))
        except OSError:
            shared = []
        for p in shared:
            out += read_index(p)
    return out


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
