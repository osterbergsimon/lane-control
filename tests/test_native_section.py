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


class SectionsCommandTests(unittest.TestCase):
    """EASE-5: the onboarding lane writes the generated sections with `adapter.py sections`, and its reviewer checks
    them with `adapter.py sections --check` (once project-setup's own write, after its agents)."""

    def setUp(self):
        import subprocess
        import tempfile
        self.sp = subprocess
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.repo = self.home / "app"
        self.repo.mkdir()
        (self.repo / "AGENTS.md").write_text(RULES)
        self.a = load()

    def cli(self, *args):
        import sys
        return self.sp.run([sys.executable, str(ADAPTER), "sections", *args], cwd=self.repo, capture_output=True,
                           text=True, env=testhome.env_for(self.home))

    def test_it_writes_both_sections_and_the_pointer_line(self):
        r = self.cli()
        self.assertEqual(r.returncode, 0, r.stderr)
        gen = (self.repo / "AGENTS.lane-control.md").read_text()
        self.assertEqual(gen, self.a.generated_text(""))
        self.assertEqual(gen.count(self.a.LC_BEGIN), 1)
        self.assertEqual(gen.count(BEGIN), 1)
        self.assertIn("`.lane-control/`", gen)
        self.assertEqual((self.repo / "AGENTS.md").read_text(), self.a.agents_text(RULES))
        self.assertEqual(self.cli("--check").returncode, 0)
        before = {f.name: f.read_text() for f in self.repo.iterdir()}
        self.assertEqual(self.cli().returncode, 0)  # a second run changes nothing
        self.assertEqual({f.name: f.read_text() for f in self.repo.iterdir()}, before)

    def test_check_names_what_differs_and_writes_nothing(self):
        r = self.cli("--check")
        self.assertEqual(r.returncode, 1)
        self.assertIn("AGENTS.lane-control.md", r.stdout + r.stderr)
        self.assertIn("AGENTS.md", r.stdout + r.stderr)
        self.assertFalse((self.repo / "AGENTS.lane-control.md").exists())
        self.assertEqual((self.repo / "AGENTS.md").read_text(), RULES)

    def test_a_folder_argument_and_a_symlinked_agents_md(self):
        (self.repo / "docs").mkdir()
        (self.repo / "AGENTS.md").rename(self.repo / "docs" / "AGENTS.md")
        (self.repo / "AGENTS.md").symlink_to("docs/AGENTS.md")
        r = self.sp.run([__import__("sys").executable, str(ADAPTER), "sections", str(self.repo)], capture_output=True,
                        text=True, env=testhome.env_for(self.home), cwd=self.home)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue((self.repo / "AGENTS.md").is_symlink())
        self.assertIn(self.a.DOC.POINTER, (self.repo / "docs" / "AGENTS.md").read_text())

    def test_unpaired_markers_are_refused_and_nothing_is_written(self):
        (self.repo / "AGENTS.md").write_text(RULES + self.a.LC_BEGIN + "\n")
        r = self.cli()
        self.assertEqual(r.returncode, 2)
        self.assertIn("marker", r.stderr)
        self.assertFalse((self.repo / "AGENTS.lane-control.md").exists())

    def test_an_ignored_generated_file_is_refused_with_and_without_check(self):
        # EASE-5 r1 m3: the lane adds its files by explicit path, which git refuses for an ignored one
        self.sp.run(["git", "init", "-q"], cwd=self.repo, check=True)
        (self.repo / ".gitignore").write_text("AGENTS.lane-control.md\n")
        import os
        import sys
        for args in ((), ("--check",)):  # with git on PATH (cli() gives none), as the lane's shell has it
            r = self.sp.run([sys.executable, str(ADAPTER), "sections", *args], cwd=self.repo, capture_output=True,
                            text=True, env={**testhome.env_for(self.home), "PATH": os.environ["PATH"]})
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            self.assertIn("gitignored", r.stderr)
        self.assertFalse((self.repo / "AGENTS.lane-control.md").exists())
        self.assertEqual((self.repo / "AGENTS.md").read_text(), RULES)
