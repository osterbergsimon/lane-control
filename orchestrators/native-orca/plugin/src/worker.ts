// The plugin's own worker: the palette command and what the panel asks. Orca starts it on the first of either and
// transpiles it when it loads: no build step. It keeps nothing on disk.
import type { OrcaWorkerApi } from 'orca/worker'

import { projectState, startCoordinator, type Target } from './lanecontrol.ts'
import type { ProjectState, StartResult } from './protocol.ts'
import { realSystem, type System } from './system.ts'

/** How long an answer waits for a slow `coordinator start` (a panel request may take at most 120 s). */
export type Waits = { panel: number; command: number }
const WAITS: Waits = { panel: 100_000, command: 25_000 }

async function target(orca: OrcaWorkerApi, workspaceId?: string): Promise<Target | null> {
  const id = workspaceId ?? (await orca.host.call('workspace.readContext'))?.workspaceId
  if (!id) return null
  const { workspaces } = await orca.host.call('workspace.list')
  const here = workspaces.find((w) => w.id === id)
  if (!here) return null
  const { projects } = await orca.host.call('project.list')
  const mine = projects.filter((p) => p.id === here.projectId)
  const project = mine.find((p) => p.hostId === here.hostId) ?? mine[0]
  const hostId = here.hostId ?? project?.hostId ?? 'local' // a project-group folder on this machine records none
  const root = project?.path ?? here.path
  const others = workspaces
    .filter((w) => here.projectId && w.projectId === here.projectId && w.path !== root && (w.hostId ?? 'local') === hostId)
    .map((w) => ({ path: w.path, name: w.name, branch: w.branch }))
  return { workspaceId: id, hostId, name: project?.name ?? here.name, root, others }
}

export function register(orca: OrcaWorkerApi, system: System, waits: Waits = WAITS): void {
  /** Projects with a start under way: a second press must never start a second coordinator or agent. */
  const underWay = new Set<string>()

  async function start(waitMs: number, workspaceId?: string): Promise<StartResult> {
    const nothing = (message: string): StartResult => ({ ok: false, did: 'nothing', message })
    const t = await target(orca, workspaceId)
    if (!t) return nothing('Open a project workspace first.')
    const key = `${t.hostId} ${t.root}`
    if (underWay.has(key)) return nothing('A start is already under way for this project.')
    underWay.add(key)
    let finished: Promise<unknown> = Promise.resolve()
    try {
      const done = await startCoordinator(
        system,
        t,
        (agent, prompt) => orca.host.call('agent.launch', { workspaceId: t.workspaceId, agent, prompt }),
        waitMs
      )
      finished = done.finished
      return done.result
    } finally {
      void finished.finally(() => {
        underWay.delete(key)
        orca.panels.post('project.changed', { workspaceId: t.workspaceId })
      })
    }
  }

  orca.panels.handle('project.state', async (): Promise<ProjectState> => {
    const t = await target(orca)
    return t ? projectState(system, t) : { kind: 'no-workspace' }
  })
  orca.panels.handle('coordinator.start', async ({ workspaceId }) => start(waits.panel, workspaceId))
  orca.commands.register('start-coordinator', async () => (await start(waits.command)).message)
}

export default function activate(orca: OrcaWorkerApi): void {
  register(orca, realSystem())
}
