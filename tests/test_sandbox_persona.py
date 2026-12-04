"""EASE-2 review r1 M1 (lc-ydsa): a sandboxed reviewer's /run/lane/persona.md is the shared reviewer persona of the
tree that prepares it, then the project's reviewer additions; an older version's render in .lane-control/ is never
read (it is gone or a few "moved" lines after an update)."""
import testhome  # noqa: F401,I001  first: temp HOME and XDG_*, and the watch on the real ones
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import sandbox_fixture as FX

ROOT = Path(__file__).resolve().parent.parent
SHARED = ROOT / "orchestrators" / "native-orca" / "personas" / "reviewer.md"


class ReviewerPersonaTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.fx = FX.Fixture(Path(tmp.name).resolve())
        self.fx.prepare("lanes")
        FX.git("update-ref", "refs/lanes/app-1", self.fx.base, cwd=self.fx.repo)  # the lane's pushed work
        self.rwt = self.fx.wt.parent / "review-1"
        FX.git("worktree", "add", "-q", "--detach", self.rwt, self.fx.base, cwd=self.fx.repo)

    def persona(self) -> str:
        nonce = self.fx.prepare("reviewer", sha=self.fx.base, wt=self.rwt)
        with mock.patch.dict(os.environ, self.fx.env, clear=True):
            tickets = [json.loads(f.read_text()) for f in FX.SB.tickets_dir(self.rwt.resolve()).glob("*.json")]
        (t,) = [t for t in tickets if t["nonce"] == nonce]
        return Path(t["persona"]).read_text()

    def test_the_shared_persona_then_the_projects_additions(self):
        own = self.fx.repo / ".lane-control"
        (own / "additions").mkdir(parents=True)
        (own / "additions" / "reviewer.md").write_text("---\nname: x\n---\nPROJECT ADDITION: run make check.\n")
        (own / "reviewer.md").write_text("<!-- lane-control: moved -->\nYour persona is no longer this file.\n")
        text = self.persona()
        self.assertTrue(text.startswith(SHARED.read_text().rstrip()), text[:200])
        self.assertIn("PROJECT ADDITION: run make check.", text)
        self.assertLess(text.index(SHARED.read_text().splitlines()[0]), text.index("PROJECT ADDITION"))
        self.assertNotIn("name: x", text)  # the additions' front matter is not persona text
        self.assertNotIn("no longer this file", text)

    def test_without_additions_the_shared_persona_alone(self):
        self.assertEqual(self.persona().rstrip(), SHARED.read_text().rstrip())


if __name__ == "__main__":
    unittest.main()
