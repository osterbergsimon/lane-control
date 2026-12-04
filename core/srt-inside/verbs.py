"""The Orca verbs an agent under lane-srt can have relayed, per role (SRT-6, lc-a0jb.14; docs/sandbox.md, 'Reporting
from inside: the relay').

One table for both sides: the shim inside (core/srt-inside/orca) parses a command line with it, and the relay outside
(core/scripts/lane-relay) checks every field again with it before it runs the Orca CLI. Nothing the shim says is
trusted: the relay takes the role from the settings store and lane-srt's record of the terminal, never from the
message, and builds the command itself, each value as one `--flag=value` argument (Orca's parser takes the whole
value as text, probed: `--dispatch=--json` is a dispatch named `--json`).

Roles:
- lane: every agent that is not a coordinator (lanes, reviewers, the owner's own sessions): `send` only (its
  `worker_done` is a send), from its own terminal, to its own coordinator (no --to).
- coordinator: the verbs below. Each acts on the coordinator's own Run and its own workers only (the relay checks
  that with Orca before it runs anything), and never `terminal send`, settings, or anything that edits Orca's config:
  only the verbs here are relayed."""
import re

FIELD_MAX = 120 * 1024  # one argument to the Orca CLI holds at most 128 KiB (Linux's MAX_ARG_STRLEN, r1 m3)
ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}\Z")
TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.,:/@+=\[\]-]{0,199}\Z")
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}\Z")
REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_./-]{0,199}\Z")
NUM = re.compile(r"^[0-9]{1,9}\Z")  # \Z, never $: $ also matches before a last newline (r2 n1)
TYPES = ("status", "dispatch", "worker_done", "merge_ready", "escalation", "handoff", "decision_gate", "question")

# kinds of a field: "text" (any text but NUL, at most FIELD_MAX), "id", "token", "name", "ref", "num", "bool"
# (no value), ("enum", values), ("file", field) (the shim reads the file inside, into field; the relay never takes a
# path). Each verb: its flags (flag -> (field, kind)), the roles that have it, the fields it needs.
OUT = {"--json": ("json", "bool"), "--full": ("full", "bool")}
SEND = {"--type": ("type", ("enum", TYPES)), "--subject": ("subject", "text"), "--body": ("body", "text"),
        "--body-file": ("body", ("file", "body")), "--task-id": ("task_id", "id"),
        "--dispatch-id": ("dispatch_id", "id"), "--outcome": ("outcome", ("enum", ("succeeded", "failed"))),
        "--files-modified": ("files_modified", "text"), "--report-path": ("report_path", "text"),
        "--phase": ("phase", "text"), "--priority": ("priority", "token"), "--thread-id": ("thread_id", "id"),
        "--to": ("to", "id"), **OUT}
VERBS = {
    "send": {"roles": ("lane", "coordinator"), "flags": SEND, "needs": ("subject",)},
    "check": {"roles": ("coordinator",), "needs": (),
              "flags": {"--unread": ("unread", "bool"), "--peek": ("peek", "bool"), "--all": ("all", "bool"),
                        "--types": ("types", "token"), "--format": ("format", "bool"), "--ack": ("ack", "id"),
                        **OUT}},
    "reply": {"roles": ("coordinator",), "needs": ("id", "body"),
              "flags": {"--id": ("id", "id"), "--body": ("body", "text"), "--body-file": ("body", ("file", "body")),
                        **OUT}},
    "deny": {"roles": ("coordinator",), "needs": ("dispatch", "prompt", "reason"),
             "flags": {"--dispatch": ("dispatch", "id"), "--prompt": ("prompt", "id"), "--reason": ("reason", "text"),
                       **OUT}},
    "worker-release": {"roles": ("coordinator",), "needs": ("dispatch",),
                       "flags": {"--dispatch": ("dispatch", "id"), **OUT}},
    "worker-show": {"roles": ("coordinator",), "needs": ("dispatch",),
                    "flags": {"--dispatch": ("dispatch", "id"), **OUT}},
    "worker-read": {"roles": ("coordinator",), "needs": ("dispatch",),
                    "flags": {"--dispatch": ("dispatch", "id"),
                              "--source": ("source", ("enum", ("auto", "transcript", "terminal"))),
                              "--cursor": ("cursor", "token"), "--limit": ("limit", "num"), **OUT}},
    "worker-list": {"roles": ("coordinator",), "needs": (),
                    "flags": {"--terminal-state": ("terminal_state", ("enum", (
                        "active", "reclaimable", "retained", "release_pending", "release_unknown", "released"))),
                        "--cursor": ("cursor", "token"), "--limit": ("limit", "num"), **OUT}},
    "run-current": {"roles": ("coordinator",), "needs": (), "flags": dict(OUT)},
    "worker-start": {"roles": ("coordinator",), "needs": (),
                     "flags": {"--spec": ("spec", "text"), "--spec-file": ("spec", ("file", "spec")),
                               "--task": ("task", "id"), "--retry-of": ("retry_of", "id"),
                               "--worktree": ("worktree", "text"), "--name": ("name", "name"),
                               "--agent": ("agent", "name"), "--model": ("model", "token"),
                               "--effort": ("effort", "name"), "--task-title": ("task_title", "text"),
                               "--keep-open": ("keep_open", "bool"), "--display-name": ("display_name", "text"),
                               "--comment": ("comment", "text"), "--base-branch": ("base_branch", "ref"),
                               "--setup": ("setup", ("enum", ("run", "skip", "inherit"))),
                               "--timeout-ms": ("timeout_ms", "num"), **OUT}},
}
# Flags the shim drops (the relay fixes the sender) and the Orca CLI's own --help.
IGNORED = ("--from",)
# Mailboxes a `send --to` may name: a coordinator mails its own workers (dispatch:<id>, checked) or a Run (run:<id>:
# another session's address, as the personas do); never a group, a bot, a terminal or a remote agent.
TO = re.compile(r"^(dispatch:ctx_[A-Za-z0-9_-]{1,80}|run:run_[A-Za-z0-9_-]{1,80})\Z")


def flag_of(verb: str, field: str) -> str:
    """The flag the relay writes for a field (the first flag that names it and takes no file)."""
    for flag, (f, kind) in VERBS[verb]["flags"].items():
        if f == field and not (isinstance(kind, tuple) and kind[0] == "file"):
            return flag
    raise KeyError(field)


def check_value(field: str, kind, value) -> None:
    """ValueError when value is not what kind allows."""
    if kind == "bool":
        if value is not True:
            raise ValueError(f"{field}: a switch, no value")
        return
    if not isinstance(value, str) or "\0" in value:
        raise ValueError(f"{field}: text only")
    if isinstance(kind, tuple) and kind[0] == "file":
        kind = "text"
    if kind == "text":
        if len(value.encode()) > FIELD_MAX:
            raise ValueError(f"{field} is {len(value.encode()) // 1024} KiB: the Orca CLI takes at most "
                             f"{FIELD_MAX // 1024} KiB in one field; shorten it")
        return
    if isinstance(kind, tuple) and kind[0] == "enum":
        if value not in kind[1]:
            raise ValueError(f"{field} {value!r} is not one of {', '.join(kind[1])}")
        return
    rx = {"id": ID, "token": TOKEN, "name": NAME, "ref": REF, "num": NUM}[kind]
    if not rx.match(value):
        raise ValueError(f"{field} {value[:60]!r} is not a plain {kind}")
