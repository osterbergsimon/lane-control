"""orchestrators/native-orca/adapter.py: the one marked section project-setup writes, from its template, with one
pointer line in AGENTS.md."""
import testhome  # noqa: F401,I001  first: temp HOME and XDG_*, and the watch on the real ones
import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ADAPTER = ROOT / "orchestrators" / "native-orca" / "adapter.py"
TEMPLATE = ROOT / "orchestrators" / "native-orca" / "templates" / "agents-section.md"
BEGIN = "<!-- orchestrator: native-orca -->"
END = "<!-- /orchestrator: native-orca -->"
RULES = "# Example project\n\n## Checks\n- `make test`.\n"


def load():
    spec = importlib.util.spec_from_file_location("native_orca_adapter", ADAPTER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TemplateTests(unittest.TestCase):
    def test_template_is_short_marked_and_generic(self):
        text = TEMPLATE.read_text()
        lines = text.splitlines()
        self.assertLess(len(lines), 40)
        self.assertEqual(lines[0], BEGIN)
        self.assertEqual(lines[-1], END)
        flat = " ".join(text.split())
        for needle in ("orchestration", "worker-start", "own worktree", "lane-heavy", "handover-latest", "check"):
            self.assertIn(needle, flat, needle)
        for private in ("/home/", "/mnt/", "cotal", "~/code/"):
            self.assertNotIn(private, text.lower(), private)


class SectionTests(unittest.TestCase):
    def setUp(self):
        self.a = load()
        self.d = self.a.DOC

    def test_a_new_generated_file_gets_the_header_and_the_section_once(self):
        gen = self.a.section_text("")
        self.assertEqual(gen, self.d.HEADER + "\n" + TEMPLATE.read_text())
        self.assertEqual(self.a.section_text(gen), gen)

    def test_agents_md_gets_one_pointer_line_and_nothing_else(self):
        once = self.a.pointer_text(RULES)
        self.assertEqual(once, RULES + "\n" + self.d.POINTER + "\n")
        self.assertEqual(self.a.pointer_text(once), once)
        self.assertEqual(self.a.pointer_text(""), self.d.POINTER + "\n")

    def test_a_section_left_in_agents_md_is_moved_out(self):
        out = self.a.pointer_text(RULES + "\n" + BEGIN + "\nold text\n" + END + "\n\n## After\nkept\n")
        self.assertEqual(out, RULES + "\n## After\nkept\n\n" + self.d.POINTER + "\n")

    def test_an_older_section_in_the_generated_file_is_refreshed_in_place(self):
        gen = self.a.section_text("").replace("Coordinator:", "OLD WORDING") + "\n## Kept\nhand text\n"
        new = self.a.section_text(gen)
        self.assertNotIn("OLD WORDING", new)
        self.assertEqual(new.count(BEGIN), 1)
        self.assertTrue(new.endswith("## Kept\nhand text\n"))

    def test_unpaired_markers_refused(self):
        for rewrite in (self.a.section_text, self.a.pointer_text):
            with self.assertRaises(ValueError) as cm:
                rewrite(RULES + BEGIN + "\n")
            self.assertIn("fix it by hand", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
