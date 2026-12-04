// The plugin's own worker: the palette command and what the panel asks. Orca starts it on the first of either and
// transpiles it when it loads: no build step. It keeps nothing on disk.
import type { OrcaWorkerApi } from 'orca/worker'

import { projectState, startCoordinator, type Target } from './lanecontrol.ts'
import type { ProjectState, StartResult } from './protocol.ts'
import { realSystem, type System } from './system.ts'

/** How long an answer waits for a start before it says the start is still under way. Orca gives a palette command 30 s
 * and a panel's request at most 120 s. */
export type Waits = { panel: number; command: number }
const WAITS: Waits = { panel: 100_000, command: 25_000 }
const STILL =
  'The start is still under way. Look in a moment: a new terminal in this workspace, the lane-control panel, or lane-control coordinator status <project>.'
const CUT =
  'Orca cut its workspace list short and this workspace is not in it, so nothing can be said or started here. In a terminal: lane-control coordinator status <project>.'

/** The focused (or named) workspace's target; `none` when there is no such workspace, `cut` when Orca's list was cut
 * short before it. */
async function target(orca: OrcaWorkerApi, workspaceId?: string): Promise<Target | { missing: 'none' } | { missing: 'cut'; workspaceId: string }> {
  const id = workspaceId ?? (await orca.host.call('workspace.readContext'))?.workspaceId
  if (!id) return { missing: 'none' }
  const { workspaces, truncated } = await orca.host.call('workspace.list')
  const here = workspaces.find((w) => w.id === id)
  if (!here) return truncated ? { missing: 'cut', workspaceId: id } : { missing: 'none' }
  const { projects } = await orca.host.call('project.list')
  const mine = projects.filter((p) => p.id === here.projectId)
  const project = mine.find((p) => p.hostId === here.hostId) ?? mine[0]
  const hostId = here.hostId ?? project?.hostId ?? 'local' // a project-group folder on this machine records none
  const root = project?.path ?? here.path
  const others = workspaces
    .filter((w) => here.projectId && w.projectId === here.projectId && w.path !== root && (w.hostId ?? 'local') === hostId)
    .map((w) => ({ path: w.path, name: w.name, branch: w.branch }))
  return { workspaceId: id, hostId, name: project?.name ?? here.name, root, others, cut: truncated }
}

export function register(orca: OrcaWorkerApi, system: System, waits: Waits = WAITS): void {
  /** Projects with a start under way: a second press must never start a second coordinator or agent. */
  const underWay = new Set<string>()

  /** The whole start, however long it takes. */
  async function start(workspaceId?: string): Promise<StartResult> {
    const nothing = (message: string): StartResult => ({ ok: false, did: 'nothing', message })
    const t = await target(orca, workspaceId)
    if ('missing' in t) return nothing(t.missing === 'cut' ? CUT : 'Open a project workspace first.')
    const key = `${t.hostId} ${t.root}`
    if (underWay.has(key)) return nothing('A start is already under way for this project.')
    underWay.add(key)
    try {
      return await startCoordinator(system, t, (agent, prompt) =>
        orca.host.call('agent.launch', { workspaceId: t.workspaceId, agent, prompt })
      )
    } finally {
      underWay.delete(key)
      orca.panels.post('project.changed', { workspaceId: t.workspaceId })
    }
  }

  /** Answers within `waitMs`; a start that takes longer goes on. */
  async function within(waitMs: number, workspaceId?: string): Promise<StartResult> {
    const work = start(workspaceId)
    // also when nobody is left waiting: an unhandled rejection would end the worker
    work.catch((error) => orca.log(`start failed: ${error instanceof Error ? error.message : String(error)}`))
    let timer: ReturnType<typeof setTimeout> | undefined
    const late = new Promise<StartResult>((resolve) => (timer = setTimeout(() => resolve({ ok: true, did: 'start', message: STILL }), waitMs)))
    try {
      return await Promise.race([work, late])
    } finally {
      clearTimeout(timer)
    }
  }

  orca.panels.handle('project.state', async (): Promise<ProjectState> => {
    const t = await target(orca)
    if (!('missing' in t)) return projectState(system, t)
    return t.missing === 'cut' ? { kind: 'error', workspaceId: t.workspaceId, name: 'This workspace', message: CUT } : { kind: 'no-workspace' }
  })
  orca.panels.handle('coordinator.start', async ({ workspaceId }) => within(waits.panel, workspaceId))
  orca.commands.register('start-coordinator', async () => (await within(waits.command)).message)
}

export default function activate(orca: OrcaWorkerApi): void {
  register(orca, realSystem())
}
