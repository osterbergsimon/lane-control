// The panel <-> worker contract, declared once: src/panel.tsx and src/worker.ts both read it.
export type Coordinator = { state: 'running' | 'stopped' | 'unknown'; detail: string }

export type Lane = {
  name: string
  branch: string | null
  /** The lane's own worker, as Orca's worker list says it: `<state>/<liveness>`. */
  worker: string
  outcome: string | null
  /** Other workers on the same workspace: a reviewer, or one that replaced the first. */
  others: number
}

export type ProjectState =
  | { kind: 'no-workspace' }
  | { kind: 'remote'; name: string; hostId: string }
  | { kind: 'onboard'; workspaceId: string; name: string; why: string }
  | {
      kind: 'set-up'
      workspaceId: string
      name: string
      coordinator: Coordinator
      lanes: Lane[]
      lanesNote: string | null
      budget: string[]
    }
  | { kind: 'error'; workspaceId: string | null; name: string; message: string }

export type StartResult = {
  ok: boolean
  message: string
  /** What was done, so the panel knows not to offer the same start again at once. */
  did: 'onboarding' | 'start' | 'nothing'
}

declare module 'orca' {
  interface PluginRequests {
    /** The focused workspace's project: its coordinator, lanes and budget. Reads only. */
    'project.state': { output: ProjectState }
    /** The start button: `coordinator start` for a set-up project, else an agent with the onboarding prompt. */
    'coordinator.start': { input: { workspaceId: string }; output: StartResult }
  }
  interface PluginPanelEvents {
    /** The palette command started something: open panels read the project again. */
    'project.changed': { workspaceId: string }
  }
}
