"""Which program lane-control takes for Orca's CLI (lc-09m6): never the Orca app's own binary, which under Electron's
env is plain Node and without it a second Orca, and never another program called `orca`. Every program here is a stub
in a temp folder; the stand-in app binary only writes a marker, which no test may find. orca-host-install is never run:
only its lookup function, cut out of the script."""
import testhome  # noqa: F401,I001  first: temp HOME and XDG_*, and the watch on the real ones
import importlib.machinery
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "core"))
import machineconf  # noqa: E402

HOST_INSTALL = ROOT / "orchestrators" / "native-orca" / "scripts" / "orca-host-install"


def load(name: str):
    path = ROOT / "core" / "scripts" / name
    loader = importlib.machinery.SourceFileLoader(f"{name.replace('-', '_')}_cli_t", str(path))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(mod)
    return mod


def program(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)
    return path


class Case(unittest.TestCase):
    """The layout of a packaged Orca on Linux whose AppRun puts the app folder first on PATH."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.home = self.tmp / "home"
        self.marker = self.tmp / "app-ran"
        self.app = self.tmp / "app"
        self.raw = program(self.app / "orca-ide", f'#!/bin/sh\necho ran >> "{self.marker}"\n')
        (self.app / "resources").mkdir()
        (self.app / "resources" / "app.asar").write_text("asar")
        self.wrapper = program(self.app / "resources" / "bin" / "orca-ide", "#!/bin/sh\nexit 0\n")
        self.profile = self.tmp / "profile"
        self.profile.mkdir()
        (self.profile / "orca-ide").symlink_to(self.wrapper)
        self.reader = program(self.tmp / "gnome" / "orca", '#!/bin/sh\n# the screen reader\nexec -a "$0" /x "$@"\n')
        self.addCleanup(lambda: self.assertFalse(self.marker.exists(), "the Orca app binary was run"))

    def env(self, *path: Path, **more):
        env = {"HOME": str(self.home), "PATH": os.pathsep.join(map(str, path)), **more}
        return mock.patch.dict(os.environ, env, clear=True)


class MachineLookupTests(Case):
    def test_the_wrapper_later_on_path_wins_over_the_app_binary(self):
        with self.env(self.app, self.profile):
            self.assertEqual(machineconf.orca_cli(), str(self.profile / "orca-ide"))

    def test_orca_cli_naming_the_app_binary_is_passed_over(self):
        link = self.tmp / "link" / "orca-ide"
        link.parent.mkdir()
        link.symlink_to(self.raw)
        for given in (self.raw, link):
            with self.env(self.profile, ORCA_CLI=str(given)):
                self.assertEqual(machineconf.orca_cli(), str(self.profile / "orca-ide"), given)

    def test_the_mac_app_binary_is_refused(self):
        raw = program(self.tmp / "Orca.app" / "Contents" / "MacOS" / "Orca", "#!/bin/sh\n")
        program(self.tmp / "Orca.app" / "Contents" / "Resources" / "app.asar", "asar")
        with self.env(ORCA_CLI=str(raw)), self.assertRaises(machineconf.NoOrcaCli):
            machineconf.orca_cli()

    def test_the_mac_wrapper_on_path_is_taken(self):
        contents = self.tmp / "Orca.app" / "Contents"
        program(contents / "MacOS" / "Orca", "#!/bin/sh\n")
        program(contents / "Resources" / "app.asar", "asar")
        wrapper = program(contents / "Resources" / "bin" / "orca-ide", "#!/bin/sh\nexit 0\n")
        with self.env(wrapper.parent):
            self.assertEqual(machineconf.orca_cli(), str(wrapper))

    def test_the_desktop_shim_when_path_has_only_the_app_binary(self):
        shim = program(self.home / ".config" / "orca" / "linux-orca-cli-shim" / "orca",
                       f"#!/usr/bin/env bash\nexec '{self.wrapper}' \"$@\"\n")
        with self.env(self.app, self.reader.parent):
            self.assertEqual(machineconf.orca_cli(), str(shim))

    def test_nothing_fits_names_each_path_refused(self):
        with self.env(self.app, ORCA_CLI=str(self.reader)), self.assertRaises(machineconf.NoOrcaCli) as cm:
            machineconf.orca_cli()
        said = str(cm.exception)
        self.assertIn(f"{self.raw} is the Orca app itself, not its CLI", said)
        self.assertIn(f"{self.reader} is another program called orca", said)
        self.assertNotIn("\n", said)

    def test_a_program_called_orca_must_be_orcas(self):
        for text in ("exec '/x/node' '/x/cli.js' \"$@\"", "exec '/x/resources/bin/orca-ide' \"$@\"",
                     'ELECTRON_RUN_AS_NODE=1 exec "$ELECTRON" "$CLI" "$@"'):
            cli = program(self.tmp / "given" / "orca", f"#!/bin/sh\n{text}\n")
            with self.env(ORCA_CLI=str(cli)):
                self.assertEqual(machineconf.orca_cli(), str(cli), text)

    def test_agent_terminals_says_which_path_was_refused(self):
        with self.env(self.app), self.assertRaises(machineconf.OrcaError) as cm:
            machineconf.agent_terminals()
        self.assertIn(str(self.raw), str(cm.exception))


class SetupLookupTests(Case):
    def setUp(self):
        super().setUp()
        self.ps = load("project-setup")

    def test_the_wrapper_later_on_path_wins_over_the_app_binary(self):
        with self.env(self.app, self.profile):
            self.assertEqual(self.ps.orca_cli(), str(self.profile / "orca-ide"))

    def test_never_the_screen_reader_nor_the_app(self):
        with self.env(self.app, self.reader.parent):
            self.assertEqual(self.ps.orca_cli(), "")
            self.ps.ORCA = self.ps.orca_cli()
            self.assertFalse(self.ps.Place().found())
            with self.assertRaises(self.ps.Fail) as cm:
                self.ps.Place().argv("status")
        self.assertIn(str(self.raw), str(cm.exception))
        self.assertIn(str(self.reader), str(cm.exception))

    def test_orcas_own_orca_on_path_is_still_taken(self):
        own = program(self.tmp / "own" / "orca", "#!/bin/sh\nexec '/x/node' '/x/cli.js' \"$@\"\n")
        with self.env(self.reader.parent, own.parent):
            self.assertEqual(self.ps.orca_cli(), str(own))

    def probe(self, *path: Path):
        """The probe --check sends to a box, run here with a stub PATH."""
        env = {"HOME": str(self.home), "PATH": os.pathsep.join(map(str, path)), "XDG_DATA_HOME": str(self.tmp / "d")}
        r = subprocess.run([sys.executable, "-c", self.ps.box_probe(), "me", "", "", str(self.tmp)], env=env, input="",
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout.splitlines()[-1])

    def test_the_box_probe_never_runs_the_app_binary(self):
        self.assertFalse(self.probe(self.app)["orca_cli"])
        self.assertTrue(self.probe(self.app, self.profile)["orca_cli"])


class HostInstallLookupTests(Case):
    """orca-host-install's need_cli, run with the script's die() and the script's path as $0. Nothing else of the script
    runs: it can wipe a real host's Orca."""

    def setUp(self):
        super().setUp()
        self.tools = self.tmp / "tools"  # what need_cli runs, and no folder that could hold a real orca-ide
        self.tools.mkdir()
        (self.tools / "python3").symlink_to(sys.executable)
        for tool in ("dirname", "readlink"):
            (self.tools / tool).symlink_to(shutil.which(tool))

    def lookup(self, *path: Path, **more):
        text = HOST_INSTALL.read_text()
        die = re.search(r"^die\(\) .*$", text, re.M)
        fn = re.search(r"^need_cli\(\) \{$.*?^\}$", text, re.M | re.S)
        self.assertIsNotNone(fn, "orca-host-install has no need_cli")
        run = f"set -eu\n{die[0]}\n{fn[0]}\nneed_cli\nprintf '%s\\n' \"$orca\"\n"
        env = {"HOME": str(self.home), "PATH": os.pathsep.join(map(str, [*path, self.tools])), **more}
        return subprocess.run([shutil.which("sh"), "-c", run, str(HOST_INSTALL)], env=env, capture_output=True,
                              text=True, timeout=60)

    def test_it_passes_over_the_app_binary_on_path_and_in_orca_cli(self):
        for more in ({}, {"ORCA_CLI": str(self.raw)}):
            r = self.lookup(self.app, self.profile, **more)
            self.assertEqual((r.returncode, r.stdout), (0, f"{self.profile / 'orca-ide'}\n"), r.stderr)

    def test_it_falls_back_to_the_desktop_shim(self):
        shim = program(self.home / ".config" / "orca" / "linux-orca-cli-shim" / "orca",
                       f"#!/usr/bin/env bash\nexec '{self.wrapper}' \"$@\"\n")
        r = self.lookup(self.app)
        self.assertEqual((r.returncode, r.stdout), (0, f"{shim}\n"), r.stderr)

    def test_with_nothing_else_it_stops_and_names_the_refused_path(self):
        for more in ({}, {"ORCA_CLI": str(self.raw)}):
            r = self.lookup(self.app, **more)
            self.assertEqual((r.returncode, r.stdout), (1, ""), r.stderr)
            self.assertIn("orca-host-install: ", r.stderr)
            self.assertIn(f"{self.raw} is the Orca app itself, not its CLI", r.stderr)

    def test_both_paths_that_run_orca_look_it_up_first(self):
        text = HOST_INSTALL.read_text()
        self.assertEqual(len(re.findall(r"^\s*orca=", text, re.M)), 1, "$orca is set in need_cli only")
        self.assertNotRegex(text, r'(?m)^\s*"\$pkg_cli"')
        for start in ('if [ "$tunnel_only" = 1 ]; then', "# --- pair ---"):
            part = text.split(start)[1]
            self.assertLess(part.index("need_cli"), part.index("saved_here"), start)


class CallerTests(Case):
    """The scripts that fell back to the bare name `orca-ide`, which PATH resolves to the app binary."""

    def test_the_relay_takes_neither_the_recorded_app_binary_nor_a_bare_name(self):
        relay = load("lane-relay")
        with self.env(self.app, self.profile):
            self.assertEqual(relay.orca_cli({"orca_cli": str(self.raw)}), str(self.profile / "orca-ide"))
        with self.env(self.app), self.assertRaises(machineconf.NoOrcaCli):
            relay.orca_cli({"orca_cli": str(self.raw)})

    def test_the_broker_has_no_bare_name_fallback(self):
        broker = load("lane-broker")
        with self.env(self.app), self.assertRaises(broker.Refused) as cm:
            broker.orca_cli()
        self.assertIn(str(self.raw), str(cm.exception))

    def test_callers_report_the_refused_path_instead_of_a_traceback(self):
        sweep, wait, watchdog = load("lane-sweep"), load("lane-wait"), load("away-watchdog")
        with self.env(self.app):
            with self.assertRaises(sweep.SweepError) as cm:
                sweep.orca("status")
            self.assertIn(str(self.raw), str(cm.exception))
            with self.assertRaises(RuntimeError) as cm:
                wait.worker_rows()
            self.assertIn(str(self.raw), str(cm.exception))
            result, why = watchdog.orca_json("status")
            self.assertIsNone(result)
            self.assertIn(str(self.raw), why)

    def test_doctor_without_a_cli_leaves_orcas_part_unchecked(self):
        path = ROOT / "core" / "scripts" / "lane-control"
        loader = importlib.machinery.SourceFileLoader("lane_control_cli_t", str(path))
        lc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(lc)
        out = {"todo": []}
        with self.env(self.app):
            lc.automations(out)
            lc.idle_workers(out)
            lc.cleanup_rules(out)
        self.assertEqual((out["automations"], out["idle_workers"], out["todo"]), (None, None, []))


if __name__ == "__main__":
    unittest.main()
