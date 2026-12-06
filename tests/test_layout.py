"""The repo layout: the root marker, the root lookup (Python and bash), and the old script paths kept for machines."""
import testhome  # noqa: F401,I001  first: temp HOME and XDG_*, and the watch on the real ones
import importlib.util
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Every file under scripts/ before the orchestrator split: machines, units and docs still call them by these paths.
OLD_SCRIPT_PATHS = ("lane-heavy", "lane-limits.sh", "lane-room", "lane-tier", "lib.sh", "orca-host-install",
                    "project-pause", "project-setup")
# Root files a live machine reads by path (core/README.md, "Paths kept for live machines").
OLD_DOC_PATHS = ("roles.md", "model-routing.md", "reliability.md", "lane-ledger.tsv")
SOURCED_ONLY = ("lane-limits.sh", "lib.sh")  # read, not run (as on main)


def load_lcroot():
    spec = importlib.util.spec_from_file_location("lcroot", ROOT / "core" / "lcroot.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class RootLookupTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.t = Path(self.tmp.name)

    def test_find_root_from_nested_dir(self):
        lcroot = load_lcroot()
        self.assertEqual(lcroot.find_root(ROOT / "tests" / "stubs"), ROOT)

    def test_find_root_through_symlink(self):
        lcroot = load_lcroot()
        link = self.t / "link"
        link.symlink_to(ROOT / "tests" / "stubs" / "fake.py")
        self.assertEqual(lcroot.find_root(link), ROOT)

    def test_find_root_missing_marker_raises(self):
        lcroot = load_lcroot()
        (self.t / "a" / "b").mkdir(parents=True)
        with self.assertRaises(FileNotFoundError):
            lcroot.find_root(self.t / "a" / "b")

    def test_lc_root_in_bash_through_symlink(self):
        conf = self.t / "conf.sh"
        conf.write_text("")
        fake = self.t / "fake-root"
        (fake / "deep" / "er").mkdir(parents=True)
        (fake / ".lane-control-root").write_text("")
        script = fake / "deep" / "er" / "probe"
        script.write_text(f'#!/usr/bin/env bash\n. "{ROOT}/scripts/lib.sh"\nlc_root\n')
        script.chmod(0o755)
        link = self.t / "probe-link"
        link.symlink_to(script)
        r = subprocess.run([str(link)], capture_output=True, text=True, cwd=self.t,
                           env={**os.environ, "PLAYBOOK_CONFIG": str(conf)})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), str(fake.resolve()))

    def test_lc_root_in_bash_without_marker_fails(self):
        conf = self.t / "conf.sh"
        conf.write_text("")
        script = self.t / "probe"
        script.write_text(f'#!/usr/bin/env bash\n. "{ROOT}/scripts/lib.sh"\nlc_root\n')
        script.chmod(0o755)
        r = subprocess.run([str(script)], capture_output=True, text=True, cwd=self.t,
                           env={**os.environ, "PLAYBOOK_CONFIG": str(conf)})
        self.assertEqual(r.returncode, 1)
        self.assertIn("lane-control root not found", r.stderr)


class OldPathsTest(unittest.TestCase):
    def test_old_script_paths_resolve(self):
        for name in OLD_SCRIPT_PATHS:
            p = ROOT / "scripts" / name
            self.assertTrue(p.is_file(), name)  # follows a symlink to its new home
            if name not in SOURCED_ONLY:
                self.assertTrue(os.access(p, os.X_OK), name)

    def test_old_doc_paths_resolve_to_core(self):
        for name in OLD_DOC_PATHS:
            self.assertEqual((ROOT / name).resolve(), (ROOT / "core" / name).resolve(), name)

    def test_live_paths_are_listed_in_core_readme(self):
        text = (ROOT / "core" / "README.md").read_text()
        for name in (*OLD_SCRIPT_PATHS, *OLD_DOC_PATHS):
            self.assertIn(name, text, name)

# The cotal and rove guard scripts, retired (lc-a0jb.17): nothing on native Orca ran them.
RETIRED_FILES = (*(f"{d}/{n}" for d in ("scripts", "core/scripts")
                   for n in ("window-guard.sh", "window-guard-install", "park-check.sh", "stale-claims.sh")),
                 "scripts/machine-watch.sh", "core/templates/window-guard.service")
RETIRED_MENTION = re.compile(r"window[- ]guard|park-check|parked-lane check|stale-claim|machine-watch", re.I)
# What only they read, from the config and lib.sh
RETIRED_NAMES = re.compile(r"\b(COORD_(SPACE|TASK|TAB|REPO)|BUDGET_RESET|MEM_LOW_GB|SWAP_HIGH_GB|HANDOVER_HINT|POLL_SECS|"
                           r"WINDOW_WATCH_PCT|GUARD_(STATE_FILE|MEMINFO|POLLS|SEND_TIMEOUT|RETRY_SECS)|MEMINFO|budget_usage|budget_tiers|mem_avail_gb|swap_used_gb)\b")


def live_texts():
    """Every file that steers or runs something today; docs/superpowers and docs/research are dated history."""
    files = [*ROOT.glob("*.md"), *(ROOT / "docs").glob("*.md")]
    for top in ("core", "orchestrators", "scripts"):
        files += (ROOT / top).rglob("*")
    for p in files:
        if p.is_file() and "__pycache__" not in p.parts and "node_modules" not in p.parts:
            yield p.relative_to(ROOT).as_posix(), p.read_text(errors="ignore")


class RetiredGuardTest(unittest.TestCase):
    def test_the_scripts_and_their_links_are_gone(self):
        for rel in RETIRED_FILES:
            p = ROOT / rel
            self.assertFalse(p.exists() or p.is_symlink(), rel)

    def test_nothing_live_names_them_or_their_settings(self):
        found = [f"{rel}: {m.group(0)}" for rel, text in live_texts()
                 for pattern in (RETIRED_MENTION, RETIRED_NAMES) for m in pattern.finditer(text)]
        self.assertEqual(found, [])

    def test_the_example_config_still_gives_the_budget_steps(self):
        with tempfile.TemporaryDirectory() as d:
            env = {**testhome.env_for(Path(d)), "PATH": os.environ["PATH"],
                   "PLAYBOOK_CONFIG": str(ROOT / "core" / "config.example.sh")}
            r = subprocess.run(["bash", str(ROOT / "core" / "scripts" / "budget-state"), "--steps"], env=env,
                               capture_output=True, text=True, timeout=60)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertIn("main ceiling=40 margins=15/7/4/2", r.stdout)


if __name__ == "__main__":
    unittest.main()
