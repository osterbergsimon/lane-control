// The plugin's own worker: the palette command and what the panel asks. Orca starts it on the first of either and
// transpiles it when it loads: no build step. It keeps nothing on disk.
import type { OrcaWorkerApi } from 'orca/worker'

import { budget, detect, find, isLocal, projectState, startCoordinator, waiting, type Target } from './lanecontrol.ts'
import type { PluginStatusBarUpdate, ProjectState, StartResult } from './protocol.ts'
import { BUDGET_ITEM, budgetItem, EVERY_MS, STALE_MS, when } from './statusbar.ts'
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
  orca.panels.handle('project.waiting', async ({ workspaceId }) => {
    const t = await target(orca, workspaceId)
    if (!('missing' in t)) return waiting(system, t)
    return { lanes: [], notes: [], error: t.missing === 'cut' ? CUT : 'This workspace is no longer open.', readAt: Date.now() }
  })
  orca.panels.handle('coordinator.start', async ({ workspaceId }) => within(waits.panel, workspaceId))
  orca.commands.register('start-coordinator', async () => (await within(waits.command)).message)
}

/** How often the watcher looks whether a read is due: short, so a computer waking from sleep is noticed soon. */
const TICK_MS = 30_000

/** Keeps the budget status bar item: the focused project's, read every EVERY_MS and when another project is focused. The
 * caller drives `tick`. It never leaves a step up that it cannot stand behind: another project, a failed read or an old
 * one replaces the words. */
export function watchBudget(orca: OrcaWorkerApi, system: System, now: () => number = Date.now) {
  /** Only the newest call of `read` learns what is in focus, and only the newest read that went on changes the item. */
  let asked = 0
  let newest = 0
  /** A due read that no read has gone on for yet: a focus move that overtakes it takes it over. */
  let owed = false
  let startedAt = -Infinity
  /** The project the item speaks of, and when its reading was taken (null while there is none). */
  let shown: { key: string; readAt: number | null } | null = null
  let focused: string | null | undefined
  const names = new Map<string, string>()

  async function put(mine: number, item: PluginStatusBarUpdate | { id: string; visible: false }): Promise<void> {
    if (mine !== newest) return
    await orca.host.call('statusBar.update', item)
  }
  const plain = (text: string, tone: 'neutral' | 'warning', tooltip: string): PluginStatusBarUpdate =>
    ({ id: BUDGET_ITEM, text, tone, tooltip: tooltip.slice(0, 1000), visible: true })

  /** `due`: the interval has passed; otherwise the focus moved, and a fresh reading of the same project stays. */
  async function read(due: boolean): Promise<void> {
    const turn = ++asked
    let mine = 0
    owed ||= due
    /** From here on this read, and no earlier one, may change the item. */
    const goOn = (): void => {
      owed = false
      mine = ++newest
    }
    let label = ''
    const unknown = (why: string) => put(mine, budgetItem(label || 'lane-control', [`budget unknown: ${why}`], now()))
    try {
      const t = await target(orca)
      if (turn !== asked) return
      if ('missing' in t) {
        goOn()
        shown = null
        return t.missing === 'cut' ? await unknown(CUT) : await put(mine, { id: BUDGET_ITEM, visible: false })
      }
      const key = `${t.hostId} ${t.root}`
      const same = shown?.key === key ? shown : null
      // before `goOn`: a read of this project that is under way still writes
      if (!owed && same?.readAt != null && now() - same.readAt < EVERY_MS) return
      goOn()
      startedAt = now()
      const laneControl = find(system, 'lane-control')
      if (!isLocal(t.hostId) || !laneControl || !system.isDir(`${t.root}/.lane-control`)) {
        shown = null
        names.delete(key)
        return await put(mine, { id: BUDGET_ITEM, visible: false })
      }
      let name = names.get(key)
      label = name ?? t.name
      if (!same) {
        shown = { key, readAt: null }
        await put(mine, plain(`${label} · reading the budget…`, 'neutral', 'lane-control budget state is being read.'))
      }
      if (!name) {
        const found = await detect(system, t)
        if (mine !== newest) return
        if (found.kind === 'onboard') return await put(mine, { id: BUDGET_ITEM, visible: false })
        if (found.kind === 'error') return await unknown(found.message)
        name = label = found.name
        names.set(key, name)
      }
      const lines = await budget(system, laneControl, name)
      if (mine !== newest) return
      shown = { key, readAt: now() }
      await put(mine, budgetItem(name, lines, now()))
    } catch (error) {
      if (!mine) {
        if (turn !== asked) return
        goOn()
      }
      if (mine === newest) shown = null // so that coming back to the last project reads it again
      await unknown(error instanceof Error ? error.message : String(error)).catch((e) => orca.log(`status bar: ${e}`))
    }
  }

  async function tick(): Promise<void> {
    const since = now() - startedAt
    if (since >= 0 && since < EVERY_MS) return
    startedAt = now()
    const old = shown?.readAt
    if (old != null && now() - old >= STALE_MS) {
      const label = names.get(shown!.key) ?? 'lane-control'
      await orca.host
        .call('statusBar.update', plain(`${label} · budget stale (read ${when(old)})`, 'warning', 'The last reading is old; reading again.'))
        .catch((e) => orca.log(`status bar: ${e}`))
    }
    await read(true)
  }

  orca.events.on('workspace.changed', ({ context }) => {
    const id = context?.workspaceId ?? null
    if (id === focused) return // terminals open, close and are retitled all the time
    focused = id
    void read(false) // not awaited: Orca does not wait for lane-control
  })
  return { tick }
}

export default function activate(orca: OrcaWorkerApi): void {
  const system = realSystem()
  register(orca, system)
  const watcher = watchBudget(orca, system)
  void watcher.tick()
  setInterval(() => void watcher.tick(), TICK_MS)
}
