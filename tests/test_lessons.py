"""BM-1 (lc-vlt6): `lane-control lessons search|read|add` (core/scripts/lane-lessons) wraps the pinned Basic Memory CLI
for a machine whose machine.conf names a lessons store, and scans a note for private data before it is written. A
scratch HOME and a stubbed uvx only: never the real CLI, never real notes."""
import testhome  # noqa: F401,I001  first: temp HOME and XDG_*, and the watch on the real ones
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "core" / "scripts"
STUB = ROOT / "tests" / "stubs" / "uvx"
PIN = "basic-memory@1.0.0"
NOTE = ("add", "--topic", "tooling/orca", "--title", "Release a worker after its merge", "--project", "app",
        "--rule", "Release the worker before the worktree cleanup.", "--why", "A running agent keeps the worktree.",
        "--apply", "Run worker-release right after the merge.")
# Private shapes, built in pieces so this file stays clean for the repo's own public-text checks.
HOME_PATH = "/ho" + "me/somebody/code/shop"
BARE_HOME = "/Us" + "ers/somebody"
PRIVATE_IP = ".".join(("192", "168", "7", "20"))
PUBLIC_IP = ".".join(("203", "0", "113", "9"))
IPV6 = "2001:db8" + "::17"
TOKEN = "gh" + "p_" + "a1" * 18
KEY_BLOCK = "-----BEGIN " + "OPENSSH PRIVATE KEY-----"


class LessonsCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        shutil.copy(STUB, self.bin / "uvx")
        (self.bin / "uvx").chmod(0o755)
        self.log = self.tmp / "uvx.log"
        self.names = self.tmp / "private-names.txt"
        self.names.write_text("secretbox\n")
        self.cwd = self.tmp / "checkout"  # not this repo's: a lane's worktree is refused (below)
        self.cwd.mkdir()
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("LANE_", "LESSONS_", "STUB_", "GIT_", "BASIC_MEMORY_"))}
        self.env.update({**testhome.env_for(self.home), **testhome.git_env()},
                        PATH=f"{self.bin}{os.pathsep}{os.environ['PATH']}", STUB_LOG=str(self.log),
                        LANE_PRIVATE_NAMES=str(self.names), USER="madeupowner", LOGNAME="madeupowner")
        self.store("basic-memory:lessons")

    def store(self, value):
        conf = self.home / ".config" / "lane-control" / "machine.conf"
        conf.parent.mkdir(parents=True, exist_ok=True)
        conf.write_text(f'COORDINATORS=""\nLESSONS_STORE="{value}"\n')

    def conf(self):
        return self.home / ".config" / "lane-control" / "machine.conf"

    def run_(self, *argv, tool="lane-lessons", cwd=None):
        return subprocess.run([sys.executable, str(SCRIPTS / tool), *argv], capture_output=True, text=True,
                              cwd=cwd or self.cwd, env=self.env, stdin=subprocess.DEVNULL, timeout=60)

    def git(self, *argv, cwd):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *argv], cwd=cwd, env=self.env,
                       check=True, capture_output=True, timeout=60)

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def note(self, **change):
        argv = list(NOTE)
        for flag, value in change.items():
            if f"--{flag}" in argv:
                argv[argv.index(f"--{flag}") + 1] = value
            else:
                argv += [f"--{flag}", value]
        return self.run_(*argv)


class StoreOff(LessonsCase):
    def assert_off(self):
        for argv in (("search", "orca"), ("read", "lessons/ci/x.md"), NOTE):
            r = self.run_(*argv)
            self.assertEqual(r.returncode, 3, (argv, r.stderr))
            self.assertIn("no lessons store", r.stderr)
            self.assertIn("machine coordinator", r.stderr)
        self.assertEqual(self.calls(), [])

    def test_an_empty_setting_is_off(self):
        self.store("")
        self.assert_off()

    def test_no_machine_config_is_off(self):
        self.conf().unlink()
        self.assert_off()

    def test_the_file_decides_never_the_shell(self):
        self.conf().write_text('COORDINATORS=""\n')
        self.env["LESSONS_STORE"] = "basic-memory:lessons"
        self.assert_off()

    def test_a_setting_it_cannot_read_is_an_error_not_off(self):
        for value in ("lessons", "other:lessons", "basic-memory:", "basic-memory:a b"):
            self.store(value)
            r = self.run_("search", "orca")
            self.assertEqual(r.returncode, 1, (value, r.stderr))
            self.assertIn("basic-memory:<project>", r.stderr)
        self.assertEqual(self.calls(), [])


class SearchAndRead(LessonsCase):
    def test_search_covers_the_configured_project_only_with_the_pinned_cli(self):
        self.env["STUB_OUT"] = "- lessons/tooling/orca/x.md | X"
        r = self.run_("search", "orca", "worktree cleanup")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "- lessons/tooling/orca/x.md | X\n")
        # --projects with the one project: its hits come back as <project>/<path>, which read can check
        self.assertEqual([c["argv"] for c in self.calls()],
                         [[PIN, "tool", "search", "--projects=lessons", "--page-size", "5", "--",
                           "orca worktree cleanup"]])
        self.assertNotIn("--all-projects", self.calls()[0]["argv"])

    def test_search_words_that_look_like_options_stay_words(self):
        self.run_("search", "--all-projects")
        self.assertEqual(self.calls()[0]["argv"][-2:], ["--", "--all-projects"])

    def test_read_takes_a_path_as_search_prints_it(self):
        r = self.run_("read", "lessons/tooling/orca/x.md")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.calls()[0]["argv"],
                         [PIN, "tool", "read", "--project=lessons", "--", "lessons/tooling/orca/x.md"])

    def test_read_knows_the_project_as_search_spells_it(self):
        self.store("basic-memory:My_Lessons.v2")
        r = self.run_("read", "my-lessons.v2/ci/A note.md")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.calls()[0]["argv"][3], "--project=My_Lessons.v2")

    def test_read_outside_the_store_is_refused(self):
        for path in ("personal/journal/2026.md", "tooling/orca/x.md", "x.md", "lessons", "lessons/",
                     "lessons/../personal/x.md", "lessons//x.md", "/lessons/ci/x.md", "memory://personal/x.md",
                     "memory://lessons/ci/x.md", "lessons/personal::x.md", "--json/x.md"):
            r = self.run_("read", path)
            self.assertEqual(r.returncode, 1, (path, r.stderr))
            self.assertIn("only the lessons store", r.stderr)
        self.assertEqual(self.calls(), [])

    def test_every_call_pins_the_cli_to_the_configured_project(self):
        self.env["BASIC_MEMORY_MCP_PROJECT"] = "personal"  # the constraint outranks --project: ours replaces it
        for argv in (("search", "orca"), ("read", "lessons/ci/x.md"), NOTE):
            self.assertEqual(self.run_(*argv).returncode, 0, argv)
        self.assertEqual([c["env"].get("BASIC_MEMORY_MCP_PROJECT") for c in self.calls()], ["lessons"] * 3)

    def test_usage(self):
        for argv in ((), ("search",), ("read",), ("read", "lessons/a.md", "lessons/b.md"), ("delete", "x")):
            r = self.run_(*argv)
            self.assertEqual(r.returncode, 2, (argv, r.stderr))
            self.assertIn("usage: lane-control lessons", r.stderr)
        self.assertEqual(self.calls(), [])

    def test_help(self):
        for argv in (("--help",), ("search", "--help"), ("read", "-h"), ("add", "--help")):
            r = self.run_(*argv)
            self.assertEqual(r.returncode, 0, (argv, r.stderr))
            self.assertIn("lane-control lessons add", r.stdout)
        self.assertEqual(self.calls(), [])

    def test_a_failing_cli_is_exit_1_never_the_off_code(self):
        self.env["STUB_EXIT"] = "3"
        r = self.run_("search", "orca")
        self.assertEqual(r.returncode, 1)
        self.assertIn("the Basic Memory CLI failed (exit 3)", r.stderr)

    def test_no_uvx_says_so(self):
        (self.bin / "uvx").unlink()
        (self.bin / "bash").symlink_to(shutil.which("bash"))  # machine.conf is read by sourcing it
        self.env["PATH"] = str(self.bin)
        r = self.run_("search", "orca")
        self.assertEqual(r.returncode, 1)
        self.assertIn("uvx", r.stderr)

    def test_the_front_door_runs_it(self):
        r = self.run_("lessons", "search", "orca", tool="lane-control")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.calls()[0]["argv"][-1], "orca")


class Add(LessonsCase):
    def test_it_writes_one_note_into_the_configured_project(self):
        self.store("basic-memory:my-lessons")
        r = self.run_(*NOTE)
        self.assertEqual(r.returncode, 0, r.stderr)
        argv = self.calls()[0]["argv"]
        self.assertEqual(argv[:-1], [PIN, "tool", "write", "--project=my-lessons",
                                     "--title=Release a worker after its merge", "--directory=tooling/orca",
                                     "--note-type=lesson", "--tags=project:app"])
        self.assertRegex(argv[-1], r'^--metadata=\{"date": "\d{4}-\d\d-\d\d"\}$')
        self.assertNotIn("--overwrite", argv)  # an existing note is refused by the CLI, never replaced
        self.assertEqual(self.calls()[0]["stdin"],
                         "Release the worker before the worktree cleanup.\n\n## Why\n\nA running agent keeps the "
                         "worktree.\n\n## How to apply\n\nRun worker-release right after the merge.\n")

    def test_a_pr_link_goes_into_the_note(self):
        r = self.note(link="https://github.com/madeupowner/lane-control/pull/7")  # the owner's name in a PR link is fine
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(self.calls()[0]["stdin"].endswith("\n\nPR: https://github.com/madeupowner/lane-control/pull/7\n"))

    def test_only_a_pr_link_is_taken(self):
        for bad in ("http://buildbox/pr/1", "https://github.com/o/r", "https://github.com/o/r/pull/7?x=1"):
            r = self.note(link=bad)
            self.assertEqual(r.returncode, 2, (bad, r.stderr))
        self.assertEqual(self.calls(), [])

    def test_every_part_is_required(self):
        for flag in ("--topic", "--title", "--project", "--rule", "--why", "--apply"):
            i = NOTE.index(flag)
            r = self.run_(*NOTE[:i], *NOTE[i + 2:])
            self.assertEqual(r.returncode, 2, (flag, r.stderr))
            self.assertIn(flag, r.stderr)
            r = self.note(**{flag[2:]: "  "})
            self.assertEqual(r.returncode, 2, (flag, r.stderr))
        self.assertEqual(self.calls(), [])

    def test_the_title_and_the_rule_are_one_line(self):
        for flag in ("title", "rule"):
            r = self.note(**{flag: "one\ntwo"})
            self.assertEqual(r.returncode, 2, (flag, r.stderr))
            self.assertIn("one line", r.stderr)
        self.assertEqual(self.calls(), [])

    def test_the_topic_is_a_folder_and_the_project_a_name(self):
        for topic in ("../x", "/abs", "tooling//orca", "Tooling", "tooling/..", "a b"):
            r = self.note(topic=topic)
            self.assertEqual(r.returncode, 2, (topic, r.stderr))
        for project in ("a b", "x/y", "-x"):
            r = self.note(project=project)
            self.assertEqual(r.returncode, 2, (project, r.stderr))
        self.assertEqual(self.calls(), [])
        for topic in ("ci", "nixos", "tooling/opencode"):
            self.assertEqual(self.note(topic=topic).returncode, 0, topic)

    def test_private_data_stops_the_write_and_is_never_shown(self):
        cases = ((PRIVATE_IP, "an IP address"), (PUBLIC_IP, "an IP address"), (IPV6, "an IP address"),
                 ("ssh deploy@buildbox first", "a user@host"), ("mail some.one@example.org", "a user@host"),
                 ("ssh://deploy@trial-vps", "a user@host"), (HOME_PATH, "a private path"),
                 (BARE_HOME, "a private path"), ("copy it from /mnt/tank/notes", "a private path"),
                 ("reach nas.lan first", "a host name"), ("the box.tail1234.ts.net node", "a host name"),
                 (TOKEN, "a GitHub token"), (KEY_BLOCK, "a private key"),
                 ("it only fails on SecretBox", "a listed name"), ("run as madeupowner", "a username"))
        for text, kind in cases:
            for flag in ("title", "rule", "why", "apply"):
                r = self.note(**{flag: f"see {text} now"})
                self.assertEqual(r.returncode, 1, (text, flag, r.stderr))
                self.assertIn(f"{kind} in --{flag}", r.stderr)
                self.assertIn("not written", r.stderr)
                self.assertNotIn(text, r.stderr + r.stdout)
        r = self.note(topic="tooling/secretbox")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("a listed name in --topic", r.stderr)
        self.assertEqual(self.calls(), [])

    def test_ordinary_technical_text_is_written(self):
        for text in ("pin basic-memory@1.0.0 and actions/checkout@v4", "image@sha256:abc and repo@main",
                     "settings.local.json and CLAUDE.local.md under ~/.local/share", "bind 127.0.0.1 or ::1, not 0.0.0.0",
                     "run ~/.agents/bin/lane-heavy at 12:30:45", "pytest test_x.py::test_case on user@host",
                     "git@github.com:o/r.git, Orca 1.4.274", "examples use ~/code/<project> and trial-vps",
                     "never copy auth.json by hand: name it, never open it"):
            r = self.note(why=text)
            self.assertEqual(r.returncode, 0, (text, r.stderr))
        self.assertEqual(len(self.calls()), 9)  # every one of them

    def test_a_name_list_that_cannot_be_read_stops_the_write(self):
        self.env["LANE_PRIVATE_NAMES"] = str(self.tmp / "missing.txt")
        r = self.run_(*NOTE)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("not written", r.stderr)
        self.assertEqual(self.calls(), [])


class NeverReplacedNeverFromALane(LessonsCase):
    def test_the_owners_overwrite_setting_cannot_replace_a_note(self):
        self.env["BASIC_MEMORY_WRITE_NOTE_OVERWRITE_DEFAULT"] = "true"
        r = self.run_(*NOTE)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.calls()[0]["env"].get("BASIC_MEMORY_WRITE_NOTE_OVERWRITE_DEFAULT"), "false")

    def test_a_sandboxed_lane_never_adds(self):
        self.env["LANE_SANDBOX"] = "1"
        r = self.run_(*NOTE)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("lanes never write", r.stderr)
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.run_("search", "orca").returncode, 0)  # reading is no write

    def test_a_linked_worktree_never_adds_and_the_main_checkout_does(self):
        main, lane = self.tmp / "main", self.tmp / "lane"
        main.mkdir()
        self.git("init", "-q", cwd=main)
        self.git("commit", "-q", "--allow-empty", "-m", "start", cwd=main)
        self.git("worktree", "add", "-q", "-b", "lane", str(lane), cwd=main)
        (lane / "sub").mkdir()
        (main / "sub").mkdir()
        for where in (lane, lane / "sub"):
            r = self.run_(*NOTE, cwd=where)
            self.assertEqual(r.returncode, 1, (where, r.stderr))
            self.assertIn("lanes never write", r.stderr)
        self.assertEqual(self.calls(), [])
        for where in (main, main / "sub", self.cwd):  # the coordinator's checkout, and a folder that is no repo
            r = self.run_(*NOTE, cwd=where)
            self.assertEqual(r.returncode, 0, (where, r.stderr))
        self.assertEqual(len(self.calls()), 3)


class SecretsAndPaths(LessonsCase):
    def refused(self, kind, texts):
        for text in texts:
            r = self.note(why=f"see {text} now")
            self.assertEqual(r.returncode, 1, (text, r.stderr))
            self.assertIn(f"{kind} in --why", r.stderr, text)
            self.assertNotIn(text, r.stderr + r.stdout)
        self.assertEqual(self.calls(), [])

    def test_a_secret_named_key_with_a_value(self):
        value = "Tr0ub4dor" + "-and-3"
        self.refused("a secret value", (f"password={value}", f"export DB_PASSWORD={value}", f"DB_PASS={value}",
                                        "GITHUB_TOKEN=" + "abcdefgh", "SIGNING_KEY='abc def'", f"--api-key={value}",
                                        f"passwd = {value}", f"client_secret: {value}", f'"apiKey": "{value}"',
                                        "Authorization: Bearer " + "abc123def456"))

    def test_a_bare_key_or_pass_with_a_value_that_looks_like_a_secret(self):
        value = "Tr0ub4dor" + "-and-3"
        self.refused("a secret value", (f"key={value}", f"the deploy_key: {value}", "STRIPE_KEY=" + "abcdefgh" + "1234",
                                        "DB_PWD=" + "x9k2m4q8z1", "key='abc def'", 'ssh_key: "' + 'id_ed25519"',
                                        "PASSWORD=" + "hunter", "password: " + "hunter2", f"access_key={value}",
                                        "secret_key=" + "abc", "the token=" + "`abcdefgh`"))

    def test_private_paths(self):
        self.refused("a private path", ("~/code/shop", "~/code/shop/src/a.py", "~/code/shop-beads", "~/notes/plan.md",
                                        "/srv/data/shop", "/data/shop/db", "/mnt/tank", "file:///mnt/tank/x",
                                        "/Volumes/Backup/x", "/media/usb", "/var/ho" + "me/somebody/x"))

    def test_placeholders_references_and_tool_folders_are_written(self):
        texts = ("PASSWORD=<password> and TOKEN=${GITHUB_TOKEN}", "GITHUB_TOKEN=$GITHUB_TOKEN or API_KEY={env:API_KEY}",
                 "pass key=value pairs, max_tokens=4000", "the token: never print it, the Authorization header",
                 "TOKEN= is left empty, password=*** in the log", "under ~/code and ~/code/<project>-beads",
                 "~/code/<project>/src and ~/<folder>", "~/.config/lane-control/limits.sh",
                 "a Basic Python3.12-slim image", "Authorization: Basic <base64 of user and password>",
                 "https://github.com/o/r/blob/main/data/x.json and <repo>/srv/x", "/etc/nixos, /nix/store, /usr/bin",
                 # review round 2: ordinary lesson sentences are no secret and no private path
                 "the cache key=sha256 of the lockfile", "Set sort_key=created_at to order rows",
                 "key=1 means enabled in the feature flag", "pass=3 retries before failing", "run pytest -k test_key=1",
                 "partition key: user_id2 for sharding", "the key: 3 is the shard", "token: 2 hours is the TTL",
                 "the ssh key: id_ed25519 must not be in the repo", "the ssh key: `id_ed25519`.",
                 'api_key = os.environ["X"]', "token = getenv('X') and password=process.env.DB_PASSWORD",
                 "secret = load_secret() then token=$TOKEN", "set `password=<password>`",
                 "/srv/www is nginx's root", "mount the volume at /data/db in the container")
        for text in texts:
            r = self.note(why=text)
            self.assertEqual(r.returncode, 0, (text, r.stderr))
        self.assertEqual(len(self.calls()), len(texts))

    def test_the_help_still_says_a_scan_is_no_proof(self):
        self.assertIn("A scan is no proof", self.run_("--help").stdout)


class Settings(unittest.TestCase):
    def test_the_example_config_has_the_setting_off(self):
        text = (ROOT / "core" / "templates" / "machine.conf.example").read_text()
        self.assertIn('\nLESSONS_STORE=""\n', text)
        self.assertTrue(re.search(r"#.*basic-memory:<project>", text))


if __name__ == "__main__":
    unittest.main()
