"""INST-1 (lc-7gk): one versioned lane-control tree per machine and per box (core/install.py, core/scripts/lane-control).

A scratch HOME and XDG_DATA_HOME, and a small lane-control repo made here (the marker, a lane tool, a persona), so a
test controls its commits."""
import testhome  # noqa: F401,I001  first: temp HOME and XDG_*, and the watch on the real ones
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from stubs.orca_rows import automation

ROOT = Path(__file__).resolve().parent.parent
CLI = ROOT / "core" / "scripts" / "lane-control"


def load_install():
    spec = importlib.util.spec_from_file_location("lc_install_t", ROOT / "core" / "install.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def git(*a, cwd):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


class Scratch(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.data = self.tmp / "data"
        orca = self.tmp / "orca-stub"  # doctor lists Orca's automations: never the real Orca's (BOX-1)
        orca.write_text("#!/bin/sh\necho '{\"ok\": true, \"result\": {\"automations\": []}}'\n")
        orca.chmod(0o755)
        self.env = {**os.environ, **testhome.env_for(self.home), "XDG_DATA_HOME": str(self.data),
                    "ORCA_CLI": str(orca)}
        self.env.pop("LANE_CONTROL_SWITCH", None)  # these tests check when a setup may switch by itself
        self.old_env = dict(os.environ)
        os.environ.update(testhome.env_for(self.home), XDG_DATA_HOME=str(self.data))
        os.environ.pop("LANE_CONTROL_SWITCH", None)
        self.src = self.tmp / "lane-control"
        (self.src / "core" / "scripts").mkdir(parents=True)
        (self.src / ".lane-control-root").write_text("")
        (self.src / "core" / "install.py").write_text("# the install itself: a commit without it is refused\n")
        tool = self.src / "core" / "scripts" / "lane-heavy"
        tool.write_text("#!/bin/sh\necho one\n")
        tool.chmod(0o755)
        (self.src / "scripts").mkdir()
        (self.src / "scripts" / "lane-heavy").symlink_to("../core/scripts/lane-heavy")
        git("init", "-q", "-b", "main", cwd=self.src)
        git("add", "-A", cwd=self.src)
        git("commit", "-qm", "one", cwd=self.src)
        self.one = git("rev-parse", "HEAD", cwd=self.src)
        self.I = load_install()

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.old_env)
        self._tmp.cleanup()

    def commit_two(self):
        (self.src / "core" / "scripts" / "lane-heavy").write_text("#!/bin/sh\necho two\n")
        git("commit", "-qam", "two", cwd=self.src)
        return git("rev-parse", "HEAD", cwd=self.src)

    def cli(self, *args):
        return subprocess.run([sys.executable, str(CLI), *args], env=self.env, capture_output=True, text=True)

    @property
    def root(self):
        return self.data / "lane-control"


class InstallTests(Scratch):
    def test_install_lays_the_whole_tree_and_switches_current(self):
        r = self.cli("install", "--from", str(self.src))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"installed {self.one}", r.stdout)
        tree = self.root / self.one
        self.assertEqual(os.readlink(self.root / "current"), self.one)
        listed = set(git("ls-tree", "-r", "--name-only", self.one, cwd=self.src).split())
        laid = {str(p.relative_to(tree)) for p in tree.rglob("*") if p.is_file() or p.is_symlink()}
        self.assertEqual(laid, listed | {self.I.MARK})
        self.assertTrue((tree / "scripts" / "lane-heavy").is_symlink())  # git archive keeps the links
        self.assertEqual((tree / self.I.MARK).read_text().strip(), self.one)

    def test_install_twice_is_idempotent(self):
        self.cli("install", "--from", str(self.src))
        ino = (self.root / self.one).stat().st_ino
        r = self.cli("install", "--from", str(self.src))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"exists {self.one}", r.stdout)
        self.assertEqual((self.root / self.one).stat().st_ino, ino)
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), sorted([".lock", self.one, "current", "source"]))

    def test_a_new_commit_switches_current_and_keeps_the_old_tree(self):
        self.cli("install", "--from", str(self.src))
        old_tool = self.root / "current" / "core" / "scripts" / "lane-heavy"
        with open(old_tool) as running:  # a running script keeps the file it opened
            two = self.commit_two()
            r = self.cli("install", "--from", str(self.src))
            self.assertIn(f"installed {two}", r.stdout)
            self.assertIn(f"was {self.one[:12]}, now {two[:12]}", r.stdout)
            self.assertEqual(running.read(), "#!/bin/sh\necho one\n")
        self.assertEqual(os.readlink(self.root / "current"), two)
        self.assertTrue((self.root / self.one).is_dir())
        r = self.cli("install", "--from", str(self.src), "--version", self.one)
        self.assertIn(f"exists {self.one}", r.stdout)
        self.assertEqual(os.readlink(self.root / "current"), self.one)

    def test_current_is_switched_by_rename(self):
        seen = []
        real = os.replace
        def spy(a, b):
            seen.append((Path(a).name, Path(b).name))
            return real(a, b)
        self.I.os.replace = spy
        try:
            self.I.install(self.src)
        finally:
            self.I.os.replace = real
        self.assertIn("current", [b for _, b in seen])
        self.assertTrue((self.root / "current").is_symlink())

    def test_an_unknown_version_installs_nothing(self):
        r = self.cli("install", "--from", str(self.src), "--version", "no-such-tag")
        self.assertEqual(r.returncode, 1)
        self.assertIn("not a commit", r.stderr)
        self.assertFalse((self.root / "current").exists())

    def test_the_bin_tools_are_links_into_current(self):
        self.cli("install", "--from", str(self.src))
        tool = self.home / ".agents" / "bin" / "lane-heavy"
        self.assertTrue(tool.is_symlink())
        self.assertEqual(os.readlink(tool), str(self.root / "current" / "core" / "scripts" / "lane-heavy"))
        two = self.commit_two()
        self.cli("install", "--from", str(self.src))
        self.assertEqual(subprocess.run([str(tool)], capture_output=True, text=True).stdout, "two\n")
        self.assertEqual(os.readlink(self.root / "current"), two)

    def test_install_puts_lane_control_on_the_path(self):
        # EASE-1 (lc-y098): ~/.local/bin/lane-control, a link into current; the one line per shell when that folder
        # is not on PATH
        r = self.cli("install", "--from", str(self.src))
        self.assertEqual(r.returncode, 0, r.stderr)
        f = self.home / ".local" / "bin" / "lane-control"
        self.assertTrue(f.is_symlink())
        self.assertEqual(os.readlink(f), str(self.root / "current" / "core" / "scripts" / "lane-control"))
        self.assertIn("fish_add_path ~/.local/bin", r.stdout)
        self.assertIn("export PATH=\"$HOME/.local/bin:$PATH\"", r.stdout)
        self.env["PATH"] = f"{self.home / '.local' / 'bin'}:{self.env['PATH']}"
        r = self.cli("install", "--from", str(self.src))
        self.assertNotIn("fish_add_path", r.stdout)
        self.assertIn(f"{f}: exists", r.stdout)

    def test_a_file_of_its_own_at_that_path_is_never_replaced(self):
        f = self.home / ".local" / "bin" / "lane-control"
        f.parent.mkdir(parents=True)
        f.write_text("#!/bin/sh\necho mine\n")
        r = self.cli("install", "--from", str(self.src))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(f.is_symlink())
        self.assertEqual(f.read_text(), "#!/bin/sh\necho mine\n")
        self.assertIn("not a link", r.stdout)

    def test_an_old_copy_in_bin_becomes_a_link(self):
        bin_dir = self.home / ".agents" / "bin"
        bin_dir.mkdir(parents=True)
        (bin_dir / "lane-heavy").write_text("#!/bin/sh\necho copy\n")
        r = self.cli("install", "--from", str(self.src))
        self.assertIn("updated lane-heavy", r.stdout)
        self.assertTrue((bin_dir / "lane-heavy").is_symlink())

    def test_the_last_source_is_remembered_for_an_installed_cli(self):
        self.cli("install", "--from", str(self.src))
        self.assertEqual(self.I.source(), self.src.resolve())

    def test_status_says_whether_current_and_the_checkout_differ(self):
        r = self.cli("status", "--from", str(self.src))
        self.assertIn("not installed", r.stdout)
        self.cli("install", "--from", str(self.src))
        r = self.cli("status", "--from", str(self.src))
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn(f"current: {self.one}", r.stdout)
        self.assertIn("state: same", r.stdout)
        self.commit_two()
        r = self.cli("status", "--from", str(self.src))
        self.assertEqual(r.returncode, 1)
        self.assertIn("state: differ", r.stdout)


class UseTests(Scratch):
    def test_from_a_checkout_the_stable_path_is_current(self):
        u = self.I.use(self.src)
        self.assertEqual(u.stable, self.root / "current")
        self.assertEqual(u.sha, self.one)
        self.assertEqual(u.state, "installed")
        self.assertEqual(self.I.use(self.src).state, "exists")

    def test_from_an_installed_tree_it_is_used_as_it_is(self):
        self.I.install(self.src)
        u = self.I.use(self.root / self.one)
        self.assertEqual((u.state, u.sha, u.stable), ("used", self.one, self.root / "current"))

    def test_a_dirty_checkout_is_named(self):
        (self.src / "core" / "scripts" / "lane-heavy").write_text("changed\n")
        u = self.I.use(self.src)
        self.assertTrue(any("uncommitted" in n for n in u.notes), u.notes)

    def test_an_old_machine_is_told_it_moves_to_the_install(self):
        bin_dir = self.home / ".agents" / "bin"
        bin_dir.mkdir(parents=True)
        (bin_dir / "lane-heavy").write_text("#!/bin/sh\necho copy\n")
        u = self.I.use(self.src)
        self.assertTrue(any("moves to the install" in n for n in u.notes), u.notes)

    def test_a_plain_copy_is_used_as_before(self):
        copy = self.tmp / "copy"
        copy.mkdir()
        (copy / ".lane-control-root").write_text("")
        u = self.I.use(copy)
        self.assertEqual((u.sha, u.stable), (None, copy.resolve()))


class BoxScriptTests(Scratch):
    def box(self):
        box = self.tmp / "box"
        box.mkdir(exist_ok=True)
        env = dict(os.environ, **testhome.env_for(box))
        del env["XDG_DATA_HOME"]  # a box with none set (fish makes its folder under XDG_CONFIG_HOME, n3)
        return box, env, box / ".local" / "share" / "lane-control"

    def send(self, shell, data=None, count=None):
        tree = self.root / self.one
        box, env, broot = self.box()
        if data is None:
            data = subprocess.run(self.I.tar_tree(tree), capture_output=True, check=True).stdout
        script = self.I.box_script(self.one, count or self.I.tree_count(tree))
        return subprocess.run([shell, "-c", script], input=data, env=env, capture_output=True), broot

    def shells(self):
        return ["sh"] + (["fish"] if shutil.which("fish") else [])  # M3: a fish login shell runs it too

    def test_the_box_gets_the_whole_tree_at_the_same_sha(self):
        self.I.install(self.src)
        for shell in self.shells():
            shutil.rmtree(self.tmp / "box", ignore_errors=True)
            for want in ("installed", "exists"):
                r, broot = self.send(shell)
                self.assertEqual(r.returncode, 0, (shell, r.stderr))
                self.assertEqual(r.stdout.decode().strip(), f"{want} {self.one}")
            self.assertEqual(os.readlink(broot / "current"), self.one)
            local = {str(p.relative_to(self.root / self.one)) for p in (self.root / self.one).rglob("*")}
            remote = {str(p.relative_to(broot / self.one)) for p in (broot / self.one).rglob("*")}
            self.assertEqual(local, remote)
            self.assertEqual(self.I.tree_sha(broot / self.one), self.one)

    def test_every_box_command_is_sh_c(self):
        self.assertTrue(self.I.box_script(self.one, 3).startswith("sh -c '"))
        self.assertTrue(self.I.box_run("scripts/project-setup", "--show").startswith("sh -c '"))
        with self.assertRaises(ValueError):
            self.I.sh("echo a\\b")

    def test_a_cut_stream_lays_nothing_and_a_resend_repairs_it(self):
        self.I.install(self.src)  # M6: a short stream must never become a tree that says `exists`
        full = subprocess.run(self.I.tar_tree(self.root / self.one), capture_output=True, check=True).stdout
        short = subprocess.run(["tar", "-C", str(self.root / self.one), f"--exclude=./{self.I.MARK}",
                                "--exclude=./core", "-cf", "-", "."], capture_output=True, check=True).stdout
        r, broot = self.send("sh", short)
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertIn(b"entries arrived", r.stderr)
        self.assertFalse((broot / "current").exists())
        self.assertFalse((broot / self.one).exists())
        r, broot = self.send("sh", full)
        self.assertEqual(r.stdout.decode().strip(), f"installed {self.one}")

    def test_box_run_falls_back_to_a_copy_from_before_the_install(self):
        box, env, broot = self.box()  # M2: a flat copy and no `current`
        (broot / "scripts").mkdir(parents=True)
        tool = broot / "scripts" / "project-setup"
        tool.write_text("#!/bin/sh\necho flat \"$@\"\n")
        tool.chmod(0o755)
        for shell in self.shells():
            r = subprocess.run([shell, "-c", self.I.box_run("scripts/project-setup", "--remove-host x")], env=env,
                               capture_output=True, text=True)
            self.assertEqual(r.stdout.strip(), "flat --remove-host x", (shell, r.stderr))


class PolicyTests(Scratch):
    """M5: a setup moves the machine's `current` by itself only from the main checkout on its default branch, at a
    commit not older than the installed one."""

    def test_a_linked_worktree_keeps_the_installed_tree(self):
        self.I.use(self.src)
        lane = self.tmp / "lane"
        git("worktree", "add", "-q", "-b", "lane", str(lane), cwd=self.src)
        (lane / "core" / "scripts" / "lane-heavy").write_text("#!/bin/sh\necho lane\n")
        git("commit", "-qam", "lane", cwd=lane)
        u = self.I.use(lane)
        self.assertEqual((u.state, u.sha), ("kept", self.one))
        self.assertTrue(any("linked worktree" in n for n in u.notes), u.notes)
        self.assertEqual(self.I.installed(), self.one)
        self.assertEqual(self.I.use(lane, ask=lambda q: True).state, "installed")  # the owner's yes
        self.assertEqual(self.I.source(), self.src.resolve())  # a lane is never remembered as the source

    def test_an_older_commit_and_another_branch_keep_it(self):
        two = self.commit_two()
        self.I.use(self.src)
        self.assertEqual(self.I.installed(), two)
        git("checkout", "-q", self.one, cwd=self.src)
        self.assertEqual(self.I.use(self.src).state, "kept")
        git("checkout", "-q", "-b", "other", cwd=self.src)
        u = self.I.use(self.src)
        self.assertEqual(u.state, "kept")
        self.assertTrue(any("not its default branch" in n for n in u.notes), u.notes)
        os.environ["LANE_CONTROL_SWITCH"] = "1"
        self.assertEqual(self.I.use(self.src).sha, self.one)

    def test_a_clone_that_lacks_the_installed_commit_never_moves_it(self):
        old = self.tmp / "old-clone"  # M8: cloned before the newer commit, never fetched since
        subprocess.run(["git", "clone", "-q", str(self.src), str(old)], check=True)
        two = self.commit_two()
        self.I.use(self.src)
        self.assertEqual(self.I.installed(), two)
        u = self.I.use(old)
        self.assertEqual((u.state, u.sha), ("kept", two))
        self.assertTrue(any("not shown to be newer" in n for n in u.notes), u.notes)
        self.assertEqual(self.I.installed(), two)
        self.assertEqual(self.I.source(), self.src.resolve())

    def test_a_newer_commit_from_the_main_checkout_still_moves_it(self):
        self.I.use(self.src)
        two = self.commit_two()
        self.assertEqual(self.I.use(self.src).state, "installed")
        self.assertEqual(self.I.installed(), two)

    def test_nothing_installed_and_no_yes_is_an_error(self):
        git("checkout", "-q", "-b", "other", cwd=self.src)
        with self.assertRaises(self.I.InstallError):
            self.I.use(self.src)
        self.assertIsNone(self.I.installed())

    def test_a_commit_without_the_install_is_refused(self):
        (self.src / "core" / "install.py").unlink()
        git("commit", "-qam", "old", cwd=self.src)
        with self.assertRaises(self.I.InstallError):
            self.I.install(self.src)

    def test_a_disk_error_is_an_install_error_and_current_stays(self):
        self.I.install(self.src)
        two = self.commit_two()
        self.root.chmod(0o500)
        try:
            with self.assertRaises(self.I.InstallError):
                self.I.install(self.src)
        finally:
            self.root.chmod(0o700)
        self.assertEqual(self.I.installed(), self.one)
        self.assertNotEqual(two, self.one)


STUB = """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
name = Path(sys.argv[0]).name
with open(os.environ["UPDATE_LOG"], "a") as f:
    f.write(json.dumps([name, str(Path(sys.argv[0]).resolve().parent.parent.parent), sys.argv[1:]]) + "\\n")
print(f"{name}: did {' '.join(sys.argv[1:])}")
sys.exit(1 if any(a in os.environ.get("UPDATE_FAIL", "-") for a in sys.argv[1:]) else 0)
"""


class UpdateTests(Scratch):
    """EASE-2: `lane-control update` installs, refreshes every project and the machine coordinator with the new tree's
    own scripts, and tells the running coordinators to reread; --dry-run writes nothing. The tree's scripts are stubs
    here that record how they were run (the real refresh has its own tests, and a scratch-HOME run proves the move)."""

    def setUp(self):
        super().setUp()
        for name in ("project-setup", "machine-setup", "lane-spawn"):
            f = self.src / "core" / "scripts" / name
            f.write_text(STUB)
            f.chmod(0o755)
        git("add", "-A", cwd=self.src)
        git("commit", "-qm", "scripts", cwd=self.src)
        self.sha = git("rev-parse", "HEAD", cwd=self.src)
        self.log = self.tmp / "update.log"
        self.env["UPDATE_LOG"] = str(self.log)
        self.a, self.b = self.tmp / "code" / "a", self.tmp / "code" / "b"
        self.a.mkdir(parents=True)
        self.b.mkdir()
        for key, root in (("a-1", self.a), ("b-2", self.b), ("gone-3", self.tmp / "gone")):
            d = self.home / ".config" / "lane-control" / "projects" / key
            d.mkdir(parents=True)
            (d / "settings.json").write_text(json.dumps({"root": str(root), "lane_control": self.one}))
        self.mc = self.home / "machine-coordinator"
        (self.mc / ".lane-control").mkdir(parents=True)
        (self.mc / ".lane-control" / "settings.md").write_text("---\nagent: claude\nmodel: opus\n---\n")

    def calls(self):
        return [json.loads(l) for l in self.log.read_text().splitlines()] if self.log.exists() else []

    def test_update_installs_refreshes_every_project_and_the_machine_and_tells_the_coordinators(self):
        r = self.cli("update", "--from", str(self.src))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(os.readlink(self.root / "current"), self.sha)
        current = str((self.root / "current").resolve())
        calls = self.calls()
        self.assertTrue(all(tree == current for _, tree, _ in calls), calls)  # the new tree's own scripts
        self.assertEqual([c[0::2] for c in calls], [
            ["project-setup", [str(self.a), "--refresh"]], ["project-setup", [str(self.b), "--refresh"]],
            ["machine-setup", ["--refresh", "--folder", str(self.mc.resolve())]],
            ["lane-spawn", ["coordinator", "reread", str(self.a)]], ["lane-spawn", ["coordinator", "reread", str(self.b)]],
            ["lane-spawn", ["coordinator", "reread", "machine", "--folder", str(self.mc.resolve())]]])
        out = r.stdout
        self.assertIn(f"install: installed {self.sha}", out)
        self.assertIn(f"project {self.a}:\n  project-setup: did {self.a} --refresh", out)
        self.assertIn(f"project {self.tmp / 'gone'}:\n  skipped: not on this machine", out)
        self.assertIn(f"update: did {self.sha[:12]}; 2 project(s) refreshed", out.splitlines()[-1])

    def test_dry_run_installs_nothing_and_asks_each_script_for_its_plan(self):
        r = self.cli("update", "--from", str(self.src), "--dry-run")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse((self.root / "current").exists())
        self.assertIn(f"install: would install {self.sha[:12]}", r.stdout)
        self.assertIn(f"plan: made by the scripts in {self.src} as they are on disk (", r.stdout)  # review r1 n1
        r1 = self.cli("update", "--from", str(self.src), "--dry-run", "--version", self.one)
        self.assertIn(f"as they are on disk, not by {self.one}'s", r1.stdout)
        calls = self.calls()[:3]
        self.assertEqual([c[0] for c in calls], ["project-setup", "project-setup", "machine-setup"])  # no reread
        self.assertTrue(all("--dry-run" in c[2] for c in calls), calls)
        self.assertIn("would tell each running coordinator", r.stdout)
        self.assertTrue(r.stdout.rstrip().endswith("nothing was written"), r.stdout)

    def test_a_failed_refresh_is_named_exits_1_and_that_coordinator_is_not_told(self):
        self.env["UPDATE_FAIL"] = str(self.b)
        r = self.cli("update", "--from", str(self.src))
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn(f"failed: {self.b}", r.stdout.splitlines()[-1])
        rereads = [c[2] for c in self.calls() if c[2][:2] == ["coordinator", "reread"]]
        self.assertIn(["coordinator", "reread", str(self.a)], rereads)
        self.assertNotIn(["coordinator", "reread", str(self.b)], rereads)

    def test_no_machine_coordinator_is_named_with_the_one_command_that_adopts_one(self):
        shutil.rmtree(self.mc)
        r = self.cli("update", "--from", str(self.src))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("lane-control machine refresh --folder <its folder>", r.stdout)
        self.assertNotIn("machine-setup", [c[0] for c in self.calls()])


    def test_the_documented_first_move_works_from_an_install_that_has_no_update(self):
        # review r1 M2: on a machine set up before, `lane-control` on PATH is the old tree's, which has no `update`; the
        # doc's first move runs the checkout's own command, so it works there. The lines are the doc's, as written.
        doc = (ROOT / "docs" / "getting-started.md").read_text()
        block = doc.split("cd ~/code/lane-control && git pull\n", 1)[1].split("```", 1)[0]
        lines = [l.split("#", 1)[0].strip() for l in block.splitlines() if l.strip()]
        self.assertEqual(lines, ["scripts/lane-control update --dry-run", "scripts/lane-control update"])
        for rel in ("core/scripts/lane-control", *(f"core/{f.name}" for f in (ROOT / "core").glob("*.py"))):
            shutil.copyfile(ROOT / rel, self.src / rel)
        (self.src / "core" / "scripts" / "lane-control").chmod(0o755)
        (self.src / "scripts" / "lane-control").symlink_to("../core/scripts/lane-control")
        git("add", "-A", cwd=self.src)
        git("commit", "-qm", "the front door", cwd=self.src)
        new = git("rev-parse", "HEAD", cwd=self.src)
        self.assertEqual(self.cli("install", "--from", str(self.src), "--version", self.one).returncode, 0)
        old = self.home / ".local" / "bin"  # the old tree's front door, first on PATH: it knows no `update`
        old.mkdir(parents=True, exist_ok=True)
        (old / "lane-control").write_text("#!/bin/sh\necho 'lane-control: no command `update`.' >&2\nexit 2\n")
        (old / "lane-control").chmod(0o755)
        env = {**self.env, "PATH": f"{old}:{self.env['PATH']}"}
        for line in lines:
            r = subprocess.run(line.split(), cwd=self.src, env=env, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, line + "\n" + r.stdout + r.stderr)
        self.assertEqual(os.readlink(self.root / "current"), new)
        self.assertIn(["project-setup", [str(self.a), "--refresh"]], [c[0::2] for c in self.calls()])

    def test_a_coordinator_that_could_not_be_told_is_named_and_update_exits_1(self):
        # review r1 m1: a reread that sent nothing leaves that coordinator on its old persona: said in the last line
        self.env["UPDATE_FAIL"] = "reread"
        r = self.cli("update", "--from", str(self.src))
        self.assertEqual(r.returncode, 1, r.stdout)
        last = r.stdout.splitlines()[-1]
        self.assertIn(f"not told to reread: {self.a}, {self.b}, machine coordinator", last)
        self.assertIn("lane-control coordinator reread <project>|machine", last)
        self.assertIn("in an Orca terminal", last)

    def test_a_machine_coordinator_in_a_folder_of_its_own_is_found_from_its_automations(self):
        # review r1 m2: an older setup never noted the folder; its automations name it
        shutil.rmtree(self.mc)
        mc = self.tmp / "code" / "mc"
        (mc / ".lane-control").mkdir(parents=True)
        (mc / ".lane-control" / "machine-coordinator.md").write_text("---\nname: machine-coordinator\n---\nold\n")
        rows = [automation("o1", "orca-update", self.tmp / "elsewhere"),  # as real Orca 1.4.286 lists them (r2 M1)
                automation("s1", "lane sweep", self.tmp / "no-coordinator-here"),
                automation("n1", "night-manager", mc)]
        (self.tmp / "orca-stub").write_text(
            f"#!/bin/sh\necho '{json.dumps({'ok': True, 'result': {'automations': rows}})}'\n")
        r = self.cli("update", "--from", str(self.src))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(["machine-setup", ["--refresh", "--folder", str(mc.resolve())]], [c[0::2] for c in self.calls()])
        self.assertIn(f"machine coordinator {mc.resolve()} (found from its automations):", r.stdout)

    def test_a_machine_coordinator_not_found_is_named_in_the_last_line(self):
        # review r2 M1: a skipped machine coordinator is said where the owner looks, not only in its own block
        shutil.rmtree(self.mc)
        r = self.cli("update", "--from", str(self.src))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        last = r.stdout.splitlines()[-1]
        self.assertIn(f"machine coordinator not found (not in {self.mc}", last)
        self.assertIn("lane-control machine refresh --folder <its folder>", last)

    def test_a_box_names_each_project_not_refreshed_at_the_new_sha(self):
        # review r2 m2: the box's tree is at the new sha after one project's refresh; the other project there is not
        b = self.home / ".config" / "lane-control" / "boxes"
        b.mkdir(parents=True)
        (b / "box.json").write_text(json.dumps({"host": "box", "lane_control": self.sha, "repos": ["~/a", "~/b"],
                                                "refreshed": {"~/a": self.sha, "~/b": "0" * 40}}))
        r = self.cli("update", "--from", str(self.src))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"box box: ~/a at {self.sha[:12]} already", r.stdout)
        self.assertIn("box box: not moved by update (~/b has 000000000000): lane-control project refresh ~/b box",
                      r.stdout)
        self.assertNotIn("refresh ~/a box", r.stdout)
        self.assertIn("boxes not moved: box", r.stdout.splitlines()[-1])

    def test_a_box_is_named_as_not_moved_with_the_command_for_each_of_its_projects(self):
        # review r1 m7: update moves this machine only; each box behind is said plainly, with what to run
        b = self.home / ".config" / "lane-control" / "boxes"
        b.mkdir(parents=True)
        (b / "box.json").write_text(json.dumps({"host": "user@box", "lane_control": "0" * 40,
                                                "repos": ["~/code/app"]}))
        (b / "two.json").write_text(json.dumps({"host": "two", "lane_control": "1" * 40}))
        r = self.cli("update", "--from", str(self.src))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("box user@box: not moved by update (~/code/app has 000000000000): lane-control project refresh "
                      "~/code/app user@box", r.stdout)
        self.assertIn("box two: not moved by update (it has 111111111111): lane-control project refresh "
                      "<repo on the host> two", r.stdout)
        self.assertIn("boxes not moved: user@box, two", r.stdout.splitlines()[-1])


class DoctorPruneTests(Scratch):
    def store(self, name, **st):
        d = self.home / ".config" / "lane-control" / "projects" / name
        d.mkdir(parents=True)
        import json
        (d / "settings.json").write_text(json.dumps(st))

    def test_doctor_names_a_project_set_up_with_another_sha(self):
        self.cli("install", "--from", str(self.src))
        self.store("a-1", root="/p/a", lane_control=self.one)
        self.store("b-2", root="/p/b")
        r = self.cli("doctor", "--no-ssh")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("todo: /p/b: lane-control", r.stdout)
        self.assertIn("run lane-control update (or project-setup /p/b --refresh)", r.stdout)
        self.assertNotIn("todo: /p/a", r.stdout)
        self.assertIn("lane-heavy link", r.stdout)
        import json
        d = json.loads(self.cli("doctor", "--json", "--no-ssh").stdout)
        self.assertEqual(d["current"], self.one)
        self.assertEqual(d["links"]["lane-heavy"], "link")

    def test_doctor_names_a_hook_outside_current_and_dirty_text(self):
        self.cli("install", "--from", str(self.src))
        proj = self.tmp / "proj"
        (proj / ".claude").mkdir(parents=True)
        (proj / ".claude" / "settings.local.json").write_text(
            '{"hooks": {"SessionStart": [{"hooks": [{"command": "/old/checkout/core/harnesses/persona-hook.sh"}]}]}}')
        self.store("p-1", root=str(proj), lane_control=self.one, lane_control_dirty=True)
        r = self.cli("doctor", "--no-ssh")
        self.assertIn("its persona hook is /old/checkout/core/harnesses/persona-hook.sh", r.stdout)
        self.assertIn("not the installed tree", r.stdout)

    def test_doctor_wants_each_skill_as_a_link_into_current(self):
        # EASE-2: a skill is read in place; a copy (an older setup's) or a link elsewhere is named with the fix
        self.cli("install", "--from", str(self.src))
        skills = self.home / ".agents" / "skills"
        skills.mkdir(parents=True)
        lanes = self.root / "current" / "orchestrators" / "native-orca" / "skills" / "native-orca-lanes"
        lanes.mkdir(parents=True)
        (lanes / "SKILL.md").write_text("x\n")
        (skills / "native-orca-lanes").symlink_to(lanes)
        (skills / "away-improve").mkdir()
        (skills / "component-gallery").symlink_to("/old/checkout/core/skills/component-gallery")
        import json
        d = json.loads(self.cli("doctor", "--json", "--no-ssh").stdout)
        self.assertEqual(d["skills"], {"native-orca-lanes": "ok", "away-improve": "copy",
                                       "component-gallery": "link elsewhere"})
        r = self.cli("doctor", "--no-ssh")
        self.assertIn("skill away-improve is a copy, not a link into the installed tree: run lane-control update",
                      r.stdout)
        self.assertIn("skill component-gallery links to /old/checkout/core/skills/component-gallery", r.stdout)

    def test_doctor_names_a_skill_link_whose_target_is_gone(self):
        # review r1 m3: a link into current that points at nothing is not "ok"
        self.cli("install", "--from", str(self.src))
        skills = self.home / ".agents" / "skills"
        skills.mkdir(parents=True)
        (skills / "native-orca-lanes").symlink_to(self.root / "current" / "orchestrators" / "native-orca" / "skills" /
                                                  "native-orca-lanes")  # this scratch tree has no such folder
        d = json.loads(self.cli("doctor", "--json", "--no-ssh").stdout)
        self.assertEqual(d["skills"]["native-orca-lanes"], "dangling")
        self.assertIn("skill native-orca-lanes links into the installed tree, where it is missing",
                      self.cli("doctor", "--no-ssh").stdout)

    def test_doctor_names_idle_workers_whose_report_is_in(self):
        # lc-sqpx (review r1 n3): a worker that reported and still runs holds memory: release it
        self.cli("install", "--from", str(self.src))
        workers = [{"dispatchId": "d-idle", "state": "succeeded", "liveness": "live", "terminalState": "open"},
                   {"dispatchId": "d-gone", "state": "succeeded", "liveness": "live", "terminalState": "released"},
                   {"dispatchId": "d-busy", "state": "running", "liveness": "live"},
                   {"dispatchId": "d-box", "state": "failed", "liveness": "live", "host": "box"}]
        (self.tmp / "orca-stub").write_text(
            "#!/bin/sh\ncase \"$1 $2\" in\n"
            f"  'orchestration worker-list') echo '{json.dumps({'ok': True, 'result': {'workers': workers}})}';;\n"
            "  *) echo '{\"ok\": true, \"result\": {\"automations\": []}}';;\nesac\n")
        r = self.cli("doctor", "--no-ssh")
        todo = [l for l in r.stdout.splitlines() if "reported and still run" in l]
        self.assertEqual(len(todo), 1, r.stdout)
        self.assertIn("d-idle", todo[0])
        self.assertIn("orca-ide orchestration worker-release --dispatch <id>", todo[0])
        for other in ("d-gone", "d-busy", "d-box"):
            self.assertNotIn(other, todo[0])
        self.assertNotIn("workers: ", r.stdout)  # a whole list: nothing to say
        self.assertEqual(json.loads(self.cli("doctor", "--json", "--no-ssh").stdout)["idle_workers"], ["d-idle"])

    def test_doctor_says_when_the_worker_list_is_cut(self):
        # review r1 m2: an idle worker among the rows not read was silently not named
        self.cli("install", "--from", str(self.src))
        page = json.dumps({"ok": True, "result": {"workers": [], "nextCursor": "more"}})
        (self.tmp / "orca-stub").write_text(
            f"#!/bin/sh\ncase \"$1 $2\" in\n  'orchestration worker-list') echo '{page}';;\n"
            "  *) echo '{\"ok\": true, \"result\": {\"automations\": []}}';;\nesac\n")
        r = self.cli("doctor", "--no-ssh")
        self.assertIn("workers: Orca's worker list is cut at 100 pages", r.stdout)
        d = json.loads(self.cli("doctor", "--json", "--no-ssh").stdout)
        self.assertIn("cut at 100 pages", d["worker_list_gaps"][0])

    def test_doctor_on_a_desktop_that_only_drives_boxes_names_no_skills(self):
        self.cli("install", "--from", str(self.src))  # m8: no project and no lane skill here
        r = self.cli("doctor", "--no-ssh")
        self.assertNotIn("skill ", r.stdout)

    def test_prune_removes_nothing_without_a_valid_current(self):
        self.cli("install", "--from", str(self.src))
        (self.root / "current").unlink()
        r = self.cli("prune", "--apply")
        self.assertIn("no valid current", r.stdout)
        self.assertTrue((self.root / self.one).is_dir())

    def preview(self, cause):
        """The Orca stub answers the cleanup preview with one lane row of this cause."""
        rows = [{"repoId": "r", "repoName": "app", "path": "/w/lane", "evaluation": {"action": "keep", "cause": cause}}]
        (self.tmp / "orca-stub").write_text(
            "#!/bin/sh\ncase \"$1 $2\" in\n"
            f"  'workspace cleanup') echo '{json.dumps({'ok': True, 'result': {'rows': rows}})}';;\n"
            "  *) echo '{\"ok\": true, \"result\": {\"automations\": []}}';;\nesac\n")

    def cleanup_todos(self):
        r = self.cli("doctor", "--no-ssh")
        return [l for l in r.stdout.splitlines() if l.startswith("todo: ") and "cleanup" in l]

    def test_doctor_tells_once_to_turn_on_orcas_cleanup_rules(self):
        self.cli("install", "--from", str(self.src))
        self.preview("rules-off")
        (line,) = self.cleanup_todos()
        for needle in ("turn", "Settings -> Workspace Cleanup -> Cleanup rules -> 'Delete merged workspaces'",
                       "'Delete released orchestration worker workspaces'"):
            self.assertIn(needle, line, needle)
        self.preview("no-rule-matched")  # a rule is on: nothing to turn on
        self.assertEqual(self.cleanup_todos(), [])

    def test_doctor_on_a_box_names_the_projects_own_page(self):
        self.cli("install", "--from", str(self.src))
        (self.home / ".orca-remote").mkdir(parents=True, exist_ok=True)
        self.preview("rules-off")
        (line,) = self.cleanup_todos()
        self.assertIn("'Workspace cleanup' section -> 'Custom'", line)
        self.assertNotIn("Settings -> Workspace Cleanup", line)

    def test_doctor_names_a_box_behind(self):
        self.cli("install", "--from", str(self.src))
        b = self.home / ".config" / "lane-control" / "boxes"
        b.mkdir(parents=True)
        (b / "box.json").write_text('{"host": "user@box", "lane_control": "' + "0" * 40 + '"}')
        r = self.cli("doctor", "--no-ssh")
        self.assertIn("todo: box user@box: has 000000000000", r.stdout)

    def test_prune_is_a_dry_run_and_keeps_current(self):
        self.cli("install", "--from", str(self.src))
        two = self.commit_two()
        self.cli("install", "--from", str(self.src))
        r = self.cli("prune")
        self.assertIn(f"would remove {self.one}", r.stdout)
        self.assertIn(f"keep {two} (current)", r.stdout)
        self.assertTrue((self.root / self.one).is_dir())
        with open(self.root / self.one / "core" / "scripts" / "lane-heavy"):  # a process using the old tree
            held = subprocess.Popen(["sleep", "30"], cwd=self.root / self.one)
            try:
                r = self.cli("prune", "--apply")
                self.assertRegex(r.stdout, rf"keep {self.one} \(in use by pid [0-9, ]*\b{held.pid}\b")
            finally:
                held.kill()
                held.wait()
        proj = self.tmp / "proj"  # B1: a hook in a project names the old tree, and no process holds it
        (proj / ".claude").mkdir(parents=True)
        (proj / ".claude" / "settings.local.json").write_text(json.dumps(
            {"hooks": {"SessionStart": [{"hooks": [{"command": str(self.root / self.one / "core" / "x.sh")}]}]}}))
        self.store("p-1", root=str(proj))
        r = self.cli("prune", "--apply")
        self.assertIn(f"keep {self.one} (named by {proj / '.claude' / 'settings.local.json'})", r.stdout)
        (proj / ".claude" / "settings.local.json").write_text("{}")
        r = self.cli("prune", "--apply")
        self.assertIn(f"removed {self.one}", r.stdout)
        self.assertFalse((self.root / self.one).exists())
        self.assertTrue((self.root / two).is_dir())


if __name__ == "__main__":
    unittest.main()
