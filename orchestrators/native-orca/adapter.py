"""The generated sections of a project: lane-control's own and the native-orca one (from templates/agents-section.md),
in the project's AGENTS.lane-control.md, with one pointer line to that file in AGENTS.md (core/agentsdoc.py, the
policy).

The markers are the comment pair around each section. section_text adds the native-orca one, or replaces an older copy
in place; pointer_text moves a copy still in AGENTS.md out and leaves the pointer line. generated_text and agents_text
do both sections. Run as a command, it writes them into a checkout (the onboarding lane) or checks them (its reviewer):

  python3 adapter.py sections [--check] [<repo>]

<repo> defaults to the current folder. Each file is written whole, and only when it changes; an AGENTS.md that is a
link is written at its target. --check writes nothing and exits 1 when a file is not as this writes it, naming it.
Markers it cannot pair are refused (exit 2) with nothing written.
"""
import importlib.util
import sys
from pathlib import Path

BEGIN = "<!-- orchestrator: native-orca -->"
END = "<!-- /orchestrator: native-orca -->"
TEMPLATE = Path(__file__).resolve().parent / "templates" / "agents-section.md"


def _agentsdoc():
    spec = importlib.util.spec_from_file_location("lc_agentsdoc", Path(__file__).resolve().parents[2] / "core" /
                                                  "agentsdoc.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


DOC = _agentsdoc()
GENERATED = DOC.GENERATED
LC_BEGIN = "<!-- lane-control:begin -->"
LC_END = "<!-- lane-control:end -->"
LC_SECTION = (f"{LC_BEGIN}\n## lane-control\n\nThis project is run with lane-control. Its adapted files are in "
              f"`.lane-control/`: read them before you start work.\n{LC_END}")


def split(text: str):
    """(head, section, rest) or (text, None, None); refuses markers it cannot pair."""
    try:
        return DOC.split_block(text, BEGIN, END)
    except ValueError:
        raise ValueError(f"unpaired or repeated {BEGIN} markers in AGENTS.md or {GENERATED}; fix it by hand and "
                         "run again")


def section_text(text: str) -> str:
    """The generated file's text with the native-orca section: an older copy replaced in place, else added at the end
    (a new file starts with its header)."""
    split(text)
    return DOC.put_block(DOC.generated_base(text), TEMPLATE.read_text().rstrip("\n"), BEGIN, END)


def pointer_text(text: str) -> str:
    """AGENTS.md's text with the section moved out and the one pointer line in."""
    split(text)
    return DOC.with_pointer(DOC.drop_block(text, BEGIN, END))


def lc_split(text: str):
    """lane-control's own section, as split() does the native-orca one."""
    try:
        return DOC.split_block(text, LC_BEGIN, LC_END)
    except ValueError:
        raise ValueError(f"unpaired or repeated {LC_BEGIN} markers in AGENTS.md or {GENERATED}; fix it by hand and "
                         "run again")


def generated_text(text: str) -> str:
    """AGENTS.lane-control.md's text with both sections, each replaced in place when present, else added (a new file
    starts with its header). Anything else in the file is kept."""
    lc_split(text)
    return section_text(DOC.put_block(DOC.generated_base(text), LC_SECTION, LC_BEGIN, LC_END))


def agents_text(text: str) -> str:
    """AGENTS.md's text with both sections moved out and exactly one pointer line. Nothing else changes."""
    lc_split(text)
    return pointer_text(DOC.drop_block(text, LC_BEGIN, LC_END))


def agents_path(repo: Path) -> Path:
    """AGENTS.md, or the file it links to, which must be inside the repo."""
    f = repo / "AGENTS.md"
    if not f.is_symlink():
        return f
    target = f.resolve()
    if not target.is_relative_to(repo.resolve()):
        raise ValueError("AGENTS.md links outside the repo; fix it by hand and run again")
    return target


def _read(f: Path) -> str:
    return f.read_bytes().decode(errors="surrogateescape") if f.exists() else ""


def sections(argv: list) -> int:
    check = "--check" in argv
    rest = [x for x in argv if x != "--check"]
    if len(rest) > 1 or any(x.startswith("-") for x in rest):
        print("usage: adapter.py sections [--check] [<repo>]", file=sys.stderr)
        return 2
    repo = Path(rest[0] if rest else ".").resolve()
    where = DOC.ignored(repo)
    if where:  # its commit would fail: git add by explicit path refuses an ignored file (EASE-5 review m3)
        print(f"adapter.py: {DOC.ignored_message(where)}", file=sys.stderr)
        return 2
    try:
        plan = [(f, _read(f), make(_read(f))) for f, make in ((repo / GENERATED, generated_text),
                                                              (agents_path(repo), agents_text))]
    except ValueError as e:
        print(f"adapter.py: {e}", file=sys.stderr)
        return 2
    stale = [f for f, old, new in plan if old != new]
    if check:
        for f in stale:
            print(f"{f.relative_to(repo)}: not as lane-control writes it (run adapter.py sections)")
        return 1 if stale else 0
    for f in stale:
        DOC.write_atomic(f, dict((g, n) for g, _, n in plan)[f])
        print(f"{f.relative_to(repo)}: written")
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] != ["sections"]:
        print("usage: adapter.py sections [--check] [<repo>]", file=sys.stderr)
        sys.exit(2)
    sys.exit(sections(sys.argv[2:]))
