// What the plugin knows about lane-control and Orca's worker list. lane-control decides everything: this runs its own
// `coordinator status`, `coordinator start`, `onboard` and `budget state` forms and reads their words.
import type { Coordinator, Lane, ProjectState, StartResult } from './protocol.ts'
import type { Env, Ran, System } from './system.ts'

export const PUBLIC_ONBOARDING = 'https://github.com/osterbergsimon/lane-control/blob/main/ONBOARDING.md'
/** The onboarding prompt where `lane-control onboard` cannot say it: the same line, naming the public copy. */
export const FALLBACK_PROMPT = `Read ${PUBLIC_ONBOARDING} and follow it.`
/** project-setup's words for a project this computer has no record of. */
const NOT_SET_UP = /is not set up on native Orca yet/
/** project-pause status, first line. */
const STATUS = /^(.+?): (running|resting|paused|stopped|cannot tell) \(sessions running: /
const MOST_PAGES = 30

/** The focused (or named) workspace and the project it belongs to. */
export type Target = {
  workspaceId: string
  hostId: string
  name: string
  /** The project's main checkout. */
  root: string
  /** The project's other workspaces: where its lanes are. */
  others: { path: string; name: string; branch: string | null }[]
  /** Orca cut its workspace list short: `others` may be missing some. */
  cut: boolean
}

type Detected =
  | { kind: 'onboard'; why: string; laneControl: string | null }
  | { kind: 'set-up'; laneControl: string; name: string; coordinator: Coordinator }
  | { kind: 'error'; message: string }

/** PATH for what the plugin runs: the lane tools first, and where agents are installed, since a desktop app's own PATH
 * may lack them. */
export function searchPath(system: System): string[] {
  const home = system.home
  const own = (system.env.PATH ?? '').split(':').filter(Boolean)
  const usual = ['.local/bin', '.local/npm/bin', '.claude/local', '.opencode/bin'].map((d) => `${home}/${d}`)
  return [...new Set([`${home}/.agents/bin`, ...own, ...usual, '/opt/homebrew/bin', '/usr/local/bin'])]
}

export function find(system: System, name: string): string | null {
  return searchPath(system).map((dir) => `${dir}/${name}`).find((p) => system.isExecutable(p)) ?? null
}

const folderOf = (path: string): string => path.slice(0, path.lastIndexOf('/'))

/** Why a program must not be run as Orca's CLI, or null: as core/machineconf.py not_orca_cli says it. */
function notOrcaCli(system: System, path: string): string | null {
  const dir = folderOf(system.realPath(path))
  if (system.exists(`${dir}/resources/app.asar`) || (dir.endsWith('/MacOS') && system.exists(`${folderOf(dir)}/Resources/app.asar`)))
    return 'is the Orca app itself, not its CLI'
  const written = [`${system.home}/.orca/cli/bin/orca`, `${system.home}/.config/orca/linux-orca-cli-shim/orca`]
  if (!path.endsWith('/orca') || written.includes(path)) return null
  // what Orca writes: the shim and a host's launcher `exec '<program>' ... "$@"`, the packaged one Electron as Node
  const text = system.head(path)
  const launcher = /^exec '[^'\n]+'( '[^'\n]+')? "\$@"\s*$/m.test(text) || text.includes('ELECTRON_RUN_AS_NODE')
  return text.startsWith('#!') && launcher ? null : 'is another program called orca'
}

/** As lane-control looks for it (core/machineconf.py find_orca_cli): ORCA_CLI, the host CLI, each `orca-ide` on PATH,
 * the desktop shim. A Linux app puts its own folder first on PATH, so the first `orca-ide` there is the app. */
export function findOrcaCli(system: System): { cli: string; why: null } | { cli: null; why: string } {
  const given = [
    system.env.ORCA_CLI,
    `${system.home}/.orca/cli/bin/orca`,
    ...searchPath(system).map((dir) => `${dir}/orca-ide`),
    `${system.home}/.config/orca/linux-orca-cli-shim/orca`
  ]
  const refused = new Map<string, string>()
  for (const path of given) {
    if (!path || !system.isExecutable(path)) continue
    const why = notOrcaCli(system, path)
    if (!why) return { cli: path, why: null }
    refused.set(path, why)
  }
  const said = [...refused].map(([path, why]) => `${path} ${why}`).join('; ')
  return { cli: null, why: `no Orca CLI found (set ORCA_CLI to resources/bin/orca-ide in Orca's own folder)${said ? `: ${said}` : ''}` }
}

function childEnv(system: System): Env {
  // not a terminal of anyone's: bound to a Run, Orca would list only that Run's workers
  return { ...system.env, PATH: searchPath(system).join(':'), ORCA_TERMINAL_HANDLE: undefined }
}

const run = (system: System, file: string, args: string[], timeoutMs: number): Promise<Ran> =>
  system.run(file, args, { env: childEnv(system), timeoutMs })

const lines = (text: string): string[] => text.split('\n').map((l) => l.trimEnd()).filter((l) => l.trim())

/** The last few lines a command said, for a person to read. */
function said(r: Ran, most = 4): string {
  const text = lines(r.code === 0 ? r.stdout : `${r.stdout}\n${r.stderr}`).slice(-most).join('\n')
  return text.slice(-1500) || (r.code === null ? 'it did not run' : `exit ${r.code}`)
}

export const isLocal = (hostId: string): boolean => hostId === 'local'

export function parseStatus(stdout: string): { name: string; coordinator: Coordinator } | null {
  const all = lines(stdout)
  const m = STATUS.exec(all[0] ?? '')
  if (!m) return null
  const [, name, word] = m as unknown as [string, string, string]
  const rest = all.slice(1).map((l) => l.trim())
  const doubt = word === 'cannot tell' || (word === 'paused' && rest.some((l) => l.includes('cannot tell if it runs')))
  const state = doubt ? 'unknown' : word === 'running' || word === 'resting' ? 'running' : 'stopped'
  const detail = [word === 'resting' || word === 'paused' ? `The project is marked ${word}.` : '', ...rest]
  return { name, coordinator: { state, detail: detail.filter(Boolean).join('\n').slice(0, 1500) } }
}

export async function detect(system: System, target: Target): Promise<Detected> {
  const laneControl = find(system, 'lane-control')
  if (!laneControl) return { kind: 'onboard', why: 'lane-control is not installed on this computer.', laneControl }
  if (!system.isDir(`${target.root}/.lane-control`))
    return { kind: 'onboard', why: 'This project has no .lane-control/ folder.', laneControl }
  const r = await run(system, laneControl, ['coordinator', 'status', target.root], 45_000)
  if (r.code !== 0 && NOT_SET_UP.test(r.stderr))
    return { kind: 'onboard', why: 'This computer has no lane-control record of this project.', laneControl }
  const parsed = r.code === 0 ? parseStatus(r.stdout) : null
  if (parsed) return { kind: 'set-up', laneControl, ...parsed }
  const message = r.code === 0 ? `lane-control gave a status this plugin cannot read:\n${said(r)}` : said(r)
  return { kind: 'error', message }
}

type Row = { dispatch: string; origin: string; path: string; worker: string; outcome: string | null }

function workerRow(w: any): Row {
  const dispatch = String(w?.dispatchId ?? '')
  const workspace = String(w?.resource?.worktreeId ?? w?.projection?.workspace?.id ?? w?.workspace ?? '')
  const liveness = w?.liveness ?? w?.projection?.liveness?.verdict ?? '?'
  return {
    dispatch,
    origin: String(w?.resource?.originDispatchId ?? dispatch),
    path: workspace.slice(workspace.indexOf('::') + 2),
    worker: `${w?.workerState ?? w?.state ?? '?'}/${liveness}`,
    outcome: w?.projection?.outcome ?? w?.outcome ?? null
  }
}

/** The project's lanes from Orca's worker list: one per workspace other than the main checkout that has a worker. */
export async function lanes(system: System, target: Target): Promise<{ lanes: Lane[]; lanesNote: string | null }> {
  const { cli, why } = findOrcaCli(system)
  if (!cli) return { lanes: [], lanesNote: `Lanes cannot be listed: ${why}`.slice(0, 600) }
  const rows: Row[] = []
  let cursor: string | null = null
  let note: string | null = null
  for (let page = 0; ; page++) {
    if (page === MOST_PAGES) {
      note = `Only the newest ${MOST_PAGES * 100} workers were read.`
      break
    }
    const r = await run(system, cli, ['orchestration', 'worker-list', '--full', '--limit', '100', ...(cursor ? ['--cursor', cursor] : []), '--json'], 20_000)
    let result: any = null
    try {
      result = JSON.parse(r.stdout)?.result
    } catch {}
    if (r.code !== 0 || !Array.isArray(result?.workers)) {
      note = `Orca's worker list could not be read: ${said(r, 2)}`.slice(0, 600)
      break
    }
    rows.push(...result.workers.map(workerRow))
    cursor = result.page?.nextCursor ?? result.nextCursor ?? null
    if (!cursor) break
  }
  const out: Lane[] = []
  for (const w of target.others) {
    const on = rows.filter((r) => r.path === w.path) // Orca lists the newest first
    const first = on.at(-1)
    if (!first) continue
    // the lane's own worker is the newest of the chain its oldest worker began; others are reviewers or replacements
    const chain = on.filter((r) => r.origin === first.origin || r.dispatch === first.origin)
    const own = chain[0] ?? first
    out.push({ name: w.name, branch: w.branch, worker: own.worker, outcome: own.outcome, others: on.length - chain.length })
  }
  const short = target.cut ? 'Orca cut its workspace list short, so lanes may be missing.' : null
  return { lanes: out.sort((a, b) => a.name.localeCompare(b.name)), lanesNote: [note, short].filter(Boolean).join(' ') || null }
}

export async function budget(system: System, laneControl: string, project: string): Promise<string[]> {
  const r = await run(system, laneControl, ['budget', 'state', '--project', project], 30_000)
  if (r.code !== 0) return [`budget unknown: ${said(r, 1)}`]
  const out = lines(r.stdout).slice(0, 10)
  return out.length ? out : [said({ ...r, stdout: r.stderr }, 1)]
}

export async function projectState(system: System, target: Target): Promise<ProjectState> {
  const { workspaceId, name } = target
  if (!isLocal(target.hostId)) return { kind: 'remote', name, hostId: target.hostId }
  const found = await detect(system, target)
  if (found.kind === 'onboard') return { kind: 'onboard', workspaceId, name, why: found.why }
  if (found.kind === 'error') return { kind: 'error', workspaceId, name, message: found.message }
  const [listed, money] = await Promise.all([lanes(system, target), budget(system, found.laneControl, found.name)])
  return { kind: 'set-up', workspaceId, name: found.name, coordinator: found.coordinator, ...listed, budget: money }
}

/** The prompt `lane-control onboard --json` gives (`{"prompt", "path"}`), else the public one. */
export async function onboardingPrompt(system: System, laneControl: string | null): Promise<{ prompt: string; own: boolean }> {
  if (laneControl) {
    const r = await run(system, laneControl, ['onboard', '--json'], 15_000)
    let prompt: unknown
    try {
      if (r.code === 0) prompt = JSON.parse(r.stdout)?.prompt
    } catch {}
    if (typeof prompt === 'string' && prompt.includes('ONBOARDING.md')) return { prompt: prompt.trim(), own: true }
  }
  return { prompt: FALLBACK_PROMPT, own: false }
}

/** Claude, unless OpenCode is the only engine here. */
export function agentToLaunch(system: System): string {
  if (find(system, 'claude')) return 'claude'
  if (find(system, 'opencode2')) return 'opencode2'
  return find(system, 'opencode') ? 'opencode' : 'claude'
}

export type Launch = (agent: string, prompt: string) => Promise<unknown>

/** What both the palette command and the start button do, however long it takes: a slow `coordinator start` is never
 * killed. */
export async function startCoordinator(system: System, target: Target, launch: Launch): Promise<StartResult> {
  const answer = (ok: boolean, did: StartResult['did'], message: string): StartResult => ({ ok, did, message })
  if (!isLocal(target.hostId))
    return answer(false, 'nothing', `${target.name} is on another host (${target.hostId}), which this plugin does not handle: use lane-control coordinator start <project> --on <host>.`)
  const found = await detect(system, target)
  if (found.kind === 'error') return answer(false, 'nothing', `Nothing was started. ${found.message}`)
  if (found.kind === 'onboard') {
    const agent = agentToLaunch(system)
    const { prompt, own } = await onboardingPrompt(system, found.laneControl)
    await launch(agent, prompt)
    const note = found.laneControl && !own ? ' `lane-control onboard` gave no prompt, so it names the public ONBOARDING.md.' : ''
    return answer(true, 'onboarding', `${found.why} Started ${agent} in a new terminal of this workspace with the onboarding prompt.${note}`)
  }
  if (found.coordinator.state === 'running')
    return answer(true, 'nothing', `The ${found.name} coordinator is already running; nothing was started.`)
  // never --force: under `cannot tell` lane-control starts nothing, and forcing is a person's, in a terminal
  const r = await system.run(found.laneControl, ['coordinator', 'start', target.root], { env: childEnv(system), timeoutMs: 0, outlive: true })
  if (r.code === 0) return answer(true, 'start', said(r))
  return answer(false, 'nothing', `${said(r)}\nTo see more, run in a terminal: lane-control coordinator start ${target.root}`)
}
