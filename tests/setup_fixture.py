"""The stub environment project-setup's tests share: a temporary HOME with the stub orca (tests/stubs/fake.py) and
fake harness binaries first on PATH, and the helpers around it. Not a test file: tests/run.py runs test_*.py only."""
import testhome  # noqa: F401,I001  first: temp HOME and XDG_*, and the watch on the real ones
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "core" / "scripts" / "project-setup"
STUB = ROOT / "tests" / "stubs" / "fake.py"
FAKE_AGENT = ROOT / "tests" / "stubs" / "fake_agent.py"


def load():
    loader = importlib.machinery.SourceFileLoader("project_setup", str(SCRIPT))
    spec = importlib.util.spec_from_loader("project_setup", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def git(*a, cwd):
    # maintenance.auto=false: a commit otherwise starts `git maintenance run --auto --detach`, whose lock file
    # (.git/objects/maintenance.lock) came and went under a test that hashes every file of a repo (lc-at19)
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "maintenance.auto=false",
                           "-c", "gc.auto=0", *a], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def store_key(repo):
    """<folder>-<10 hex of sha256 of the real path>, as scripts/project-setup keys the store."""
    import hashlib
    return f"{Path(repo).name}-{hashlib.sha256(str(Path(repo).resolve()).encode()).hexdigest()[:10]}"


def sandbox_off(config_home) -> None:
    """The owner's opt-out (`lane-control sandbox off`) in a scratch home's lane-control config: a coordinator starts
    there as before SRT-5, without lane-srt, which a scratch home cannot run (no pinned srt, no bwrap). The start
    through lane-srt, and its refusal when lane-srt cannot run, are tested in tests/test_srt_mcp.py."""
    d = Path(config_home) / "lane-control"
    d.mkdir(parents=True, exist_ok=True)
    policy = json.loads((ROOT / "core" / "templates" / "sandbox-policy.json").read_text())
    (d / "sandbox-policy.json").write_text(json.dumps({**policy, "sandbox": "off"}, indent=2) + "\n")


class Env:
    """Temp HOME with the stub orca and fake harness binaries first on PATH."""

    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.bin = self.home / "bin"
        self.bin.mkdir()
        # orca-ide too: packaged installs (NixOS) put the real one in the same dir as git.
        for name in ("orca", "orca-ide"):
            (self.bin / name).symlink_to(STUB)
        for name in ("opencode", "claude"):
            p = self.bin / name
            p.write_text("#!/bin/sh\nexit 0\n")
            p.chmod(0o755)
        self.log = self.home / "stub.log"
        self.state = self.home / "stub.json"
        # gh: prints $STUB_GH (e.g. PRIVATE); fails when it is unset, like a machine with no login or network.
        # direnv: $STUB_DIRENV allowed | notallowed | allowfail (status says allowed, `allow` fails) | fail.
        for name, body in (("gh", 'echo "$@" >> "$STUB_LOG.gh"\n[ -n "$STUB_GH" ] || exit 1\necho "$STUB_GH"\n'),
                           ("direnv", 'case "$STUB_DIRENV:$1" in\n'
                                      '  fail:*) exit 1;;\n  allowfail:allow) exit 1;;\n'
                                      '  allowed:status|allowfail:status) echo "Found RC allowed 0";;\n'
                                      '  *:status) echo "Found RC allowed 1";;\nesac\n')):
            p = self.bin / name
            p.write_text("#!/bin/sh\n" + body)
            p.chmod(0o755)
        # Only the stub bin plus the dirs of git and python, so a real orca/claude/opencode never leaks in.
        tools = {str(Path(shutil.which(t)).parent) for t in ("git", "python3", "env", "sh")}
        self.env = {**os.environ, **testhome.env_for(self.home), "PATH": ":".join([str(self.bin), *sorted(tools)]),
                    "STUB_LOG": str(self.log), "STUB_STATE": str(self.state),
                    "GIT_CONFIG_GLOBAL": str(self.home / ".gitconfig")}
        sandbox_off(self.env["XDG_CONFIG_HOME"])  # a coordinator starts plainly here (SRT-5: tests/test_srt_mcp.py)
        # The store and the install are under the temp HOME (env_for), never a real XDG dir (INST-1 review M1). Tests
        # run from a lane worktree or CI's detached merge, so they say yes to switching the scratch install
        # (LANE_CONTROL_SWITCH).
        self.env["LANE_CONTROL_SWITCH"] = "1"
        self.env.pop("OPENCODE_API_KEY", None)  # a machine with OpenCode set up may have it
        for k in [k for k in self.env if k.startswith("ANTHROPIC_") or k in ("OPENCODE_CONFIG", "CLAUDE_CONFIG_DIR",
                                                                            "CLAUDE_CODE_AUTO_MODE_MODEL",
                                                                            "CLAUDE_CODE_SUBAGENT_MODEL")]:
            del self.env[k]  # a developer's own gateway is never asked by a test (core/modelenv.py)
        (self.home / ".gitconfig").write_text("[user]\n\tname = t\n\temail = t@t\n")
        # The design skills table (core/design-skills.tsv) names upstream repos: tests install none unless they ask.
        (self.home / "design-skills.tsv").write_text("# none\n")
        self.env["LANE_DESIGN_SKILLS"] = str(self.home / "design-skills.tsv")
        # The running agents, as /proc shows them (LANE_PROC_DIR): none, so this machine's own agents never count as
        # a project's coordinator (a run here and in CI then decide alike).
        (self.home / "no-agents").mkdir()  # a subclass may point LANE_PROC_DIR at a proc folder of its own
        self.env["LANE_PROC_DIR"] = str(self.home / "no-agents")
        self.env.pop("LANE_ROLE", None)

    def run(self, *args, adapt=False, env_extra=None):
        """adapt False: only the Orca setup steps; True: the onboarding flow in front of them too."""
        args = [*args, *([] if adapt else ["--skip-adapt"])]
        return subprocess.run([sys.executable, str(SCRIPT), *args], env={**self.env, **(env_extra or {})},
                              capture_output=True, text=True)

    def script_agents(self, **steps):
        """Replace the harness binaries with the agent stub; steps: {model: [step, ...]}, see tests/stubs/fake_agent.py."""
        (self.bin / "claude").unlink()
        (self.bin / "claude").symlink_to(FAKE_AGENT)
        self.set_state(agent_steps=steps)

    def agent_runs(self, sessions=False):
        """The headless agent runs (`claude -p`: the adapting agent and its reviewers), in order. The coordinator a
        run starts also runs the stub agent, in its Orca terminal: with sessions=True those are listed too."""
        f = Path(str(self.log) + ".agents")
        rows = [json.loads(l) for l in f.read_text().splitlines()] if f.exists() else []
        return rows if sessions else [r for r in rows if "-p" in r["argv"]]

    def store(self, repo):
        """The project's settings store: outside the repo, under the temp HOME."""
        return self.home / ".config" / "lane-control" / "projects" / store_key(repo)

    def settings(self, repo):
        return json.loads((self.store(repo) / "settings.json").read_text())

    def calls(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def set_state(self, **kw):
        s = json.loads(self.state.read_text()) if self.state.exists() else {}
        s.update(kw)
        self.state.write_text(json.dumps(s))

    def repo(self, name="app"):
        d = self.home / "src" / name
        d.mkdir(parents=True)
        git("init", "-q", "-b", "main", cwd=d)
        git("commit", "-q", "--allow-empty", "-m", "init", cwd=d)
        self.trust(d)
        return d

    def trust(self, d, accepted=True):
        """Record Claude's folder-trust answer for d, as Claude Code does in ~/.claude.json."""
        f = self.home / ".claude.json"
        cfg = json.loads(f.read_text()) if f.exists() else {}
        cfg.setdefault("projects", {}).setdefault(str(d), {})["hasTrustDialogAccepted"] = accepted
        f.write_text(json.dumps(cfg))

    def close(self):
        self.tmp.cleanup()


def in_order(calls, needles):
    """True when each needle (substring) matches a call, in order."""
    i = 0
    for c in calls:
        if i < len(needles) and needles[i] in c:
            i += 1
    return i == len(needles)


class Tty(io.StringIO):
    def isatty(self):
        return True
