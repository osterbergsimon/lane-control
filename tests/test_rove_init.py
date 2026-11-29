"""The Rove worktree setup template (orchestrators/rove/templates/rove-init.sh) fails closed (lc-mo5y): it links the
main checkout's private data only when `rove api get-task` succeeded and the one vendor it names is on the project's
first-party list. `rove` is a stub, and PATH holds only it and the tools the script needs, so no real rove can run."""
import testhome  # noqa: F401,I001  first: temp HOME and XDG_*, and the watch on the real ones
import re
import shlex
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

TEMPLATE = Path(__file__).resolve().parent.parent / "orchestrators" / "rove" / "templates" / "rove-init.sh"
TOOLS = ("bash", "cat", "git", "grep", "ln", "sed", "sort")
FIRST = '{"task":{"id":"t1","vendor":"firstco"}}'


class RoveInitTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        for tool in TOOLS:
            (self.bin / tool).symlink_to(shutil.which(tool))
        self.env = {**testhome.env_for(self.tmp / "home"), "PATH": str(self.bin), "GIT_CONFIG_NOSYSTEM": "1"}
        self.main = self.tmp / "main"
        self.work = self.tmp / "work"
        self.git("init", "-q", str(self.main))
        self.git("-C", str(self.main), "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q",
                 "--allow-empty", "-m", "init")
        self.git("-C", str(self.main), "worktree", "add", "-q", "--detach", str(self.work))
        (self.main / "private data").mkdir()
        (self.main / "data").mkdir()

    def git(self, *args):
        subprocess.run([str(self.bin / "git"), *args], env=self.env, check=True, capture_output=True)

    def rove(self, reply="", code=0):
        """A stub that answers only the lookup the script is meant to make, for task t1."""
        (self.tmp / "reply").write_text(reply)
        stub = self.bin / "rove"
        stub.write_text(f'#!{self.bin / "bash"}\n[ "$*" = "api get-task --task-id t1" ] || exit 64\n'
                        f'cat {shlex.quote(str(self.tmp / "reply"))}\nexit {code}\n')
        stub.chmod(0o755)

    def run_init(self, first_party='("firstco" "otherfirstco")', task="t1", cwd=None):
        """The template, filled in as a project fills it; first_party=None leaves that line as shipped."""
        text, n = re.subn(r"(?m)^PRIVATE_DIRS=\(.*?\)", 'PRIVATE_DIRS=("private data" "data" "absent")',
                          TEMPLATE.read_text())
        self.assertEqual(n, 1)
        if first_party is not None:
            text = re.sub(r"(?m)^FIRST_PARTY_VENDORS=\(.*?\)", f"FIRST_PARTY_VENDORS={first_party}", text)
        script = self.tmp / "init.sh"
        script.write_text(text)
        env = {**self.env, **({"ROVE_TASK_ID": task} if task is not None else {})}
        return subprocess.run([str(self.bin / "bash"), str(script)], cwd=cwd or self.work, env=env,
                              capture_output=True, text=True, timeout=60)

    def linked(self):
        return sorted(p.name for p in self.work.iterdir() if p.is_symlink())

    def assert_refused(self, result, why):
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.linked(), [], result.stdout)
        self.assertIn("init.sh: private data not linked: ", result.stdout)
        self.assertIn(why, result.stdout)

    def assert_linked(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.linked(), ["data", "private data"], result.stdout)
        self.assertEqual((self.work / "data").resolve(), (self.main / "data").resolve())
        self.assertNotIn("not linked", result.stdout)

    def test_a_first_party_task_gets_the_links(self):
        self.rove(FIRST)
        self.assert_linked(self.run_init())

    def test_every_listed_vendor_counts(self):
        self.rove('{"task":{"vendor":"otherfirstco"}}')
        self.assert_linked(self.run_init())

    def test_the_same_vendor_named_twice_is_one_vendor(self):
        self.rove('{"task":{"vendor":"firstco"},"tabs":[{"vendor":"firstco"}]}')
        self.assert_linked(self.run_init())

    def test_a_third_party_task_gets_none(self):
        self.rove('{"task":{"vendor":"thirdco"}}')
        self.assert_refused(self.run_init(), "vendor 'thirdco' is not in FIRST_PARTY_VENDORS")

    def test_a_vendor_must_match_a_listed_one_exactly(self):
        for vendor in ("first", "firstco2", "FirstCo", "*", "firstco otherfirstco"):
            with self.subTest(vendor=vendor):
                self.rove(f'{{"task":{{"vendor":"{vendor}"}}}}')
                self.assert_refused(self.run_init(), "is not in FIRST_PARTY_VENDORS")

    def test_no_task_id(self):
        self.rove(FIRST)
        for task in (None, ""):
            with self.subTest(task=task):
                self.assert_refused(self.run_init(task=task), "ROVE_TASK_ID is not set")

    def test_no_rove(self):
        self.assert_refused(self.run_init(), "rove is not on PATH")

    def test_a_rove_error_counts_even_after_a_first_party_reply(self):
        for reply in ("", FIRST):
            with self.subTest(reply=reply):
                self.rove(reply, code=1)
                self.assert_refused(self.run_init(), "'rove api get-task' failed")

    def test_an_empty_reply(self):
        for reply in ("", "\n"):
            with self.subTest(reply=reply):
                self.rove(reply)
                self.assert_refused(self.run_init(), "empty reply")

    def test_a_reply_that_names_no_vendor(self):
        for reply in ('{"error":"no such task"}', "not json", '{"task":{"engineVendor":"firstco"}}',
                      r'{"task":{"title":"set \"vendor\":\"firstco\""}}'):
            with self.subTest(reply=reply):
                self.rove(reply)
                self.assert_refused(self.run_init(), "names no vendor")

    def test_a_vendor_in_an_unexpected_format(self):
        for reply in ('{"task": {"vendor": "firstco"}}', '{"task":{"vendor":null}}', '{"task":{"vendor":""}}',
                      '{"task":{"vendor":{"name":"firstco"}}}', '{"task":{"vendor":"firstco'):
            with self.subTest(reply=reply):
                self.rove(reply)
                self.assert_refused(self.run_init(), "unexpected format")

    def test_a_reply_with_two_vendors_links_nothing_whatever_their_order(self):
        for reply in ('{"task":{"vendor":"thirdco"},"tabs":[{"vendor":"firstco"}]}',
                      '{"task":{"vendor":"firstco"},"tabs":[{"vendor":"thirdco"}]}',
                      '{"task":{"vendor":"thirdco"},\n"tabs":[{"vendor":"firstco"}]}',
                      '{"task":{"vendor": "thirdco"},"tabs":[{"vendor":"firstco"}]}',
                      '{"task":{"vendor":null},"tabs":[{"vendor":"firstco"}]}',
                      '{"task":{"vendor":"firstco"},"tabs":[{"vendor":"otherfirstco"}]}'):
            with self.subTest(reply=reply):
                self.rove(reply)
                self.assert_refused(self.run_init(), "more than one vendor")

    def test_a_very_large_reply_is_read_whole(self):  # AWY-4: a reader that stops early can SIGPIPE the writer
        line = '{"vendor":"firstco"}\n'
        self.rove(line * 100_000)
        self.assert_linked(self.run_init())
        for name in self.linked():
            (self.work / name).unlink()
        self.rove(line * 100_000 + '{"vendor":"thirdco"}\n')
        self.assert_refused(self.run_init(), "more than one vendor")

    def test_the_template_as_shipped_links_nothing(self):
        self.rove(FIRST)
        self.assert_refused(self.run_init(first_party=None), "is not in FIRST_PARTY_VENDORS")

    def test_an_empty_first_party_list_links_nothing(self):
        self.rove(FIRST)
        self.assert_refused(self.run_init(first_party="()"), "is not in FIRST_PARTY_VENDORS")

    def test_the_main_checkout_is_left_alone_and_says_so(self):
        self.rove(FIRST)
        result = self.run_init(cwd=self.main)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.main / "data").is_symlink())
        self.assertEqual(list((self.main / "data").iterdir()), [])
        self.assertIn("init.sh: private data not linked: this is the main checkout", result.stdout)

    def test_what_the_worktree_already_has_is_kept(self):
        (self.work / "data").mkdir()
        self.rove(FIRST)
        result = self.run_init()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.linked(), ["private data"])
        self.assertEqual(list((self.work / "data").iterdir()), [])

    def test_strict_mode_stays_on(self):
        self.assertRegex(TEMPLATE.read_text(), r"(?m)^set -euo pipefail$")


if __name__ == "__main__":
    unittest.main()
