"""Rows as real Orca gives them, for stubs. automation(): one row of `orca-ide automations list --json` with the keys
Orca 1.4.286 sends (read from a live `automations list --json`, values made up): the folder is in `runContext.path` and
in `workspaceId` ("<projectId>::<path>"); there is no `workspace` or `workspacePath`."""
import zlib


def automation(id: str, name: str, folder, prompt: str = "x", precheck=None, **more) -> dict:
    folder = str(folder)
    project = f"{zlib.crc32(folder.encode()):08x}-0000-4000-8000-000000000000"  # one per folder, as Orca's repo id
    return {"id": id, "name": name, "prompt": prompt, "precheck": precheck, "agentId": "claude",
            "runContext": {"kind": "workspace-run", "projectId": f"repo:{project}", "hostId": "local",
                           "projectHostSetupId": project, "repoId": project, "path": folder},
            "sourceContext": None, "projectId": project, "executionTargetType": "local", "executionTargetId": "local",
            "schedulerOwner": "local_host_service", "workspaceMode": "existing", "workspaceId": f"{project}::{folder}",
            "baseBranch": None, "reuseSession": False, "timezone": "UTC", "rrule": "37 * * * *", "dtstart": 0,
            "enabled": True, "nextRunAt": 0, "missedRunPolicy": "skip", "missedRunGraceMinutes": 0, "createdAt": 0,
            "updatedAt": 0, "lastRunAt": 0, "extraAgentArgs": "",
            "launchSetup": {"extraAgentArgs": ""}, **more}
