"""The native-orca section that project-setup writes: one marked section, from templates/agents-section.md, in the
project's AGENTS.lane-control.md, with one pointer line to that file in AGENTS.md (core/agentsdoc.py, the policy).

The markers are the comment pair around that section. section_text adds it, or replaces an older copy in place;
pointer_text moves a copy still in AGENTS.md out and leaves the pointer line.
"""
import importlib.util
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
