"""project-pause: how it finds a project, against the stub orca (tests/stubs/fake.py) in a temporary HOME.

What it does to a native coordinator (rest, wake, stop, start, status) is in test_project_setup_native.py, with the
same environment. Orca + Cotal's spaces, markers and spawns are gone (lc-a0jb.8).
"""
import testhome  # noqa: F401,I001  first: temp HOME and XDG_*, and the watch on the real ones
import unittest

import test_project_setup_native as native  # a module, so its test classes are not collected twice here


class FindTest(unittest.TestCase):
    def setUp(self):
        self.e = native.NativeEnv()
        self.addCleanup(self.e.close)
        self.repo = self.e.repo("shop")
        r = self.e.run(str(self.repo), "--name", "Shop", "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)

    def test_the_name_and_its_slug_find_the_project(self):
        for name in ("Shop", "shop", str(self.repo)):
            r = self.e.pause("status", name)
            self.assertEqual(r.returncode, 0, (name, r.stderr))
            self.assertTrue(r.stdout.startswith("Shop: "), (name, r.stdout))

    def test_an_unknown_name_or_an_unset_up_folder_is_refused(self):
        r = self.e.pause("status", "nothing")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no project set up", r.stderr)
        r = self.e.pause("stop", str(self.e.repo("other")))
        self.assertEqual(r.returncode, 1)
        self.assertIn("project-setup", r.stderr)
        self.assertNotIn("Traceback", r.stderr)


class AttachedRepoPauseTest(unittest.TestCase):
    """The attached repo is not a project of its own (ONE-5): it has no session to pause."""
    def setUp(self):
        self.e = native.NativeEnv()
        self.addCleanup(self.e.close)
        self.repo = self.e.repo("shop")
        self.plugins = self.e.repo("shop-plugins")
        r = self.e.run(str(self.repo), "--name", "Shop", "--with", str(self.plugins), "--no-start")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)

    def test_the_attached_repo_is_refused_by_name_and_by_path_and_the_project_is_found(self):
        self.assertEqual(self.e.pause("status", "Shop").returncode, 0)
        by_name = self.e.pause("status", "shop-plugins")
        self.assertEqual(by_name.returncode, 1)
        self.assertIn("is no project set up here", by_name.stderr)
        for cmd in ("status", "rest", "stop"):
            by_path = self.e.pause(cmd, str(self.plugins))
            self.assertEqual(by_path.returncode, 1, cmd)
            self.assertIn(f"attached to the project at {self.repo}", by_path.stderr)
            self.assertIn(f"run project-pause on {self.repo}", by_path.stderr)
        self.assertEqual(self.e.settings(self.repo)["attached"], [str(self.plugins)])


if __name__ == "__main__":
    unittest.main()
