// Runs the plugin's worker over a mock Orca host and a fake machine: no real lane-control, Orca or agent is run.
// The last tests run the real system layer against stub scripts in a temp folder of their own.
import { spawnSync } from 'node:child_process'
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { pathToFileURL } from 'node:url'

import { assert, mockHost, mountWorker, test } from 'orca/testing'

import { FALLBACK_PROMPT, findOrcaCli } from './lanecontrol.ts'
import { realSystem, type Ran, type System } from './system.ts'
import { register, type Waits } from './worker.ts'

const ROOT = '/fake/code/demo'
const HOME = '/fake/home'
const LC = `${HOME}/.agents/bin/lane-control`
const MAIN = { id: `repo1::${ROOT}`, kind: 'worktree', name: 'demo', projectId: 'repo1', path: ROOT, branch: 'main', hostId: 'local' }
const LANE = { ...MAIN, id: 'repo1::/fake/ws/demo/ab-1', name: 'AB-1', path: '/fake/ws/demo/ab-1', branch: 'user/ab-1' }
const QUIET = { ...MAIN, id: 'repo1::/fake/ws/demo/notes', name: 'notes', path: '/fake/ws/demo/notes', branch: 'user/notes' }

const ok = (stdout: string): Ran => ({ code: 0, stdout, stderr: '' })
const failed = (stderr: string, code = 1): Ran => ({ code, stdout: '', stderr })
const status = (state: string, sessions = 'none') => ok(`demo: ${state} (sessions running: ${sessions})\n`)
const NOT_SET_UP = failed(`project-pause: ${ROOT} is not set up on native Orca yet (its settings store has no models): run project-setup on it first`)
const OB_PATH = `${HOME}/.local/share/lane-control/current/ONBOARDING.md`
const OB_PROMPT = `Read ${OB_PATH} and follow it.`
/** What OB-1's `lane-control onboard --json` prints, and its plain form: the prompt and two more lines. */
const OB_JSON = `${JSON.stringify({ prompt: OB_PROMPT, path: OB_PATH })}\n`
const OB_PLAIN = `${OB_PROMPT}\n(paste the line above into a Claude Code or OpenCode session opened in the new project's folder: it installs what is missing)\npath: ${OB_PATH}\n`

function row(dispatch: string, workspace: string, origin = dispatch, more: Record<string, unknown> = {}) {
  return {
    dispatchId: dispatch,
    workerState: 'ready',
    resource: { originDispatchId: origin, worktreeId: `repo1::${workspace}` },
    projection: { outcome: 'in_progress', liveness: { verdict: 'live' } },
    ...more
  }
}

type Machine = {
  installed?: boolean
  setUp?: boolean
  /** The only `orca-ide` is the Orca app's own binary. */
  appOnly?: boolean
  agents?: string[]
  status?: Ran | Promise<Ran>
  /** Orca cut its workspace list short. */
  cut?: boolean
  start?: Ran | Promise<Ran>
  onboard?: Ran | Promise<Ran>
  capabilities?: string[]
  budget?: Ran
  workers?: Ran[]
  workspaces?: unknown[]
  focused?: string | null
}

async function world(machine: Machine = {}, waits?: Waits) {
  const calls: { file: string; args: string[]; env: Record<string, string | undefined>; timeoutMs: number; outlive?: boolean }[] = []
  const executables = new Set(['/fake/path/orca-ide', ...(machine.agents ?? ['claude']).map((a) => `/fake/path/${a}`)])
  if (machine.installed !== false) executables.add(LC)
  const pages = [...(machine.workers ?? [ok(JSON.stringify({ result: { workers: [] } }))])]
  const system: System = {
    env: { PATH: '/fake/path', ORCA_TERMINAL_HANDLE: 'term_of_someone' },
    home: HOME,
    isDir: (path) => machine.setUp !== false && path === `${ROOT}/.lane-control`,
    isExecutable: (path) => executables.has(path),
    realPath: (path) => path,
    exists: (path) => machine.appOnly === true && path === '/fake/path/resources/app.asar',
    head: () => '',
    run: async (file, args, options) => {
      calls.push({ file, args, ...options })
      const what = args.slice(0, 2).join(' ')
      if (what === 'coordinator status') return machine.status ?? status('stopped')
      if (what === 'coordinator start') return machine.start ?? ok('session coordinator: started demo coordinator\n')
      if (what === 'budget state') return machine.budget ?? ok('claude weekly=10 window=3 ceiling=80 step=0 none window_step=0\n')
      if (what === 'onboard --json') return machine.onboard ?? ok(OB_JSON)
      if (what === 'orchestration worker-list') return pages.shift() ?? failed('no more pages')
      return failed(`unexpected: ${file} ${args.join(' ')}`)
    }
  }
  const focused = machine.focused === undefined ? MAIN.id : machine.focused
  const host = mockHost({
    capabilities: machine.capabilities ?? ['workspace:read', 'agent:launch'],
    results: {
      'workspace.readContext': focused === null ? null : { workspaceId: focused, branch: 'main', displayName: 'demo', terminals: [] },
      'workspace.list': { workspaces: machine.workspaces ?? [MAIN, LANE, QUIET], truncated: machine.cut === true },
      'project.list': { projects: [{ id: 'repo1', name: 'demo', kind: 'git', hostId: 'local', path: ROOT }], truncated: false },
      'agent.launch': { terminalId: 'term_new' }
    }
  })
  const worker = await mountWorker({ default: (orca) => register(orca, system, waits) }, { host })
  const ran = (what: string) => calls.filter((c) => c.args.join(' ').startsWith(what))
  const launches = () => worker.host.callsOf('agent.launch') as { workspaceId: string; agent: string; prompt: string }[]
  return { worker, calls, ran, launches }
}

const command = async (w: Awaited<ReturnType<typeof world>>) => String(await w.worker.command('start-coordinator'))

test('without lane-control the command launches an agent with the public onboarding prompt', async () => {
  const w = await world({ installed: false })
  const state = await w.worker.request('project.state')
  assert.equal(state.kind, 'onboard')
  assert.match(await command(w), /Started claude/)
  assert.deepEqual(w.launches(), [{ workspaceId: MAIN.id, agent: 'claude', prompt: FALLBACK_PROMPT }])
  assert.equal(FALLBACK_PROMPT, 'Read https://github.com/osterbergsimon/lane-control/blob/main/ONBOARDING.md and follow it.')
  assert.deepEqual(w.calls, [])
  assert.deepEqual(w.worker.refusals, [])
})

test('a project without .lane-control/ gets the prompt `lane-control onboard --json` gives', async () => {
  const w = await world({ setUp: false })
  assert.equal((await w.worker.request('project.state')).kind, 'onboard')
  assert.equal(w.ran('coordinator').length, 0)
  assert.ok(!/public/.test(await command(w)))
  assert.deepEqual(w.launches(), [{ workspaceId: MAIN.id, agent: 'claude', prompt: OB_PROMPT }])
  assert.deepEqual(w.ran('onboard').map((c) => [c.file, ...c.args]), [[LC, 'onboard', '--json']])
  assert.deepEqual(w.worker.refusals, [])
})

test('an installed lane-control that gives no usable prompt falls back to the public one and says so', async () => {
  const useless = [
    failed("lane-control: unknown command 'onboard'", 2),
    { code: 1, stdout: OB_JSON, stderr: '' },
    ok(''),
    ok(OB_PLAIN), // not JSON: never guessed at
    ok('null'),
    ok(JSON.stringify({ path: OB_PATH })),
    ok(JSON.stringify({ prompt: 7 })),
    ok(JSON.stringify({ prompt: 'Read the manual.' }))
  ]
  for (const onboard of useless) {
    const w = await world({ setUp: false, onboard })
    assert.match(await command(w), /public ONBOARDING\.md/, onboard.stdout)
    assert.equal(w.launches()[0]?.prompt, FALLBACK_PROMPT, onboard.stdout)
  }
})

test('.lane-control/ without this computer’s record is onboarded, not started', async () => {
  const w = await world({ status: NOT_SET_UP })
  const state = await w.worker.request('project.state')
  assert.equal(state.kind, 'onboard')
  await command(w)
  assert.equal(w.ran('coordinator start').length, 0)
  assert.equal(w.launches().length, 1)
})

test('OpenCode is used only when Claude is not there', async () => {
  for (const [agents, agent] of [[['claude', 'opencode2'], 'claude'], [['opencode2'], 'opencode2'], [['opencode'], 'opencode'], [[], 'claude']] as const) {
    const w = await world({ setUp: false, agents: [...agents] })
    await command(w)
    assert.equal(w.launches()[0]?.agent, agent, agents.join(','))
  }
})

test('a set-up project with a stopped coordinator is started with `coordinator start`', async () => {
  const w = await world()
  assert.match(await command(w), /started demo coordinator/)
  assert.deepEqual(w.ran('coordinator start').map((c) => [c.file, ...c.args]), [[LC, 'coordinator', 'start', ROOT]])
  assert.equal(w.launches().length, 0)
  assert.deepEqual(w.worker.posts, [{ event: 'project.changed', payload: { workspaceId: MAIN.id } }])
  assert.deepEqual(w.worker.refusals, [])
})

test('it never passes --force or --yes', async () => {
  const w = await world({ status: status('cannot tell'), start: failed('project-pause: start could not tell whether the coordinator runs') })
  assert.match(await command(w), /could not tell[\s\S]*lane-control coordinator start/)
  assert.deepEqual(w.ran('coordinator start')[0]?.args, ['coordinator', 'start', ROOT])
})

test('a running coordinator is left alone', async () => {
  for (const s of [status('running', 'demo coordinator'), status('resting', 'demo coordinator')]) {
    const w = await world({ status: s })
    assert.match(await command(w), /already running/)
    assert.equal(w.ran('coordinator start').length, 0)
    assert.equal(w.launches().length, 0)
  }
})

test('the status words become running, stopped or unknown', async () => {
  const cases: [Ran, string][] = [
    [status('running', 'demo coordinator'), 'running'],
    [status('resting', 'demo coordinator'), 'running'],
    [status('stopped'), 'stopped'],
    [status('paused'), 'stopped'],
    [ok('demo: paused (sessions running: none proven)\n  demo coordinator: cannot tell if it runs: x. Nothing is started while that is so\n'), 'unknown'],
    [ok('demo: cannot tell (sessions running: none proven)\n  demo coordinator: cannot tell if it runs: x\n'), 'unknown']
  ]
  for (const [answer, expected] of cases) {
    const w = await world({ status: answer })
    const state = await w.worker.request('project.state')
    assert.equal(state.kind === 'set-up' ? state.coordinator.state : state.kind, expected, answer.stdout)
  }
})

test('a status that cannot be read starts nothing and launches nothing', async () => {
  for (const answer of [failed('project-pause: orca runtime not reachable'), ok('something else entirely\n')]) {
    const w = await world({ status: answer })
    assert.equal((await w.worker.request('project.state')).kind, 'error')
    const result = await w.worker.request('coordinator.start', { workspaceId: MAIN.id })
    assert.equal(result.ok, false)
    assert.equal(w.ran('coordinator start').length, 0)
    assert.equal(w.launches().length, 0)
  }
})

test('the panel state lists the project’s lanes from every page of Orca’s worker list, and the budget', async () => {
  const w = await world({
    workers: [
      ok(JSON.stringify({ result: { workers: [row('ctx_review', LANE.path), row('ctx_other', '/fake/ws/other/x'), row('ctx_root', ROOT)], page: { nextCursor: 'two' } } })),
      ok(JSON.stringify({ result: { workers: [row('ctx_again', LANE.path, 'ctx_first', { workerState: 'working' }), row('ctx_first', LANE.path)], page: { nextCursor: null } } }))
    ]
  })
  const state = await w.worker.request('project.state')
  assert.equal(state.kind, 'set-up')
  if (state.kind !== 'set-up') return
  assert.deepEqual(state.lanes, [{ name: 'AB-1', branch: 'user/ab-1', worker: 'working/live', outcome: 'in_progress', others: 1 }])
  assert.equal(state.lanesNote, null)
  assert.deepEqual(state.budget, ['claude weekly=10 window=3 ceiling=80 step=0 none window_step=0'])
  const lists = w.ran('orchestration worker-list')
  assert.deepEqual(lists.map((c) => c.args), [
    ['orchestration', 'worker-list', '--full', '--limit', '100', '--json'],
    ['orchestration', 'worker-list', '--full', '--limit', '100', '--cursor', 'two', '--json']
  ])
  assert.equal(lists[0]?.file, '/fake/path/orca-ide')
  assert.equal(lists[0]?.env.ORCA_TERMINAL_HANDLE, undefined) // bound, Orca would list one Run's workers only
  assert.deepEqual(w.ran('budget state')[0]?.args, ['budget', 'state', '--project', 'demo'])
})

test('reading the state only reads', async () => {
  const w = await world()
  await w.worker.request('project.state')
  assert.deepEqual([...new Set(w.calls.map((c) => c.args.slice(0, 2).join(' ')))].sort(), ['budget state', 'coordinator status', 'orchestration worker-list'])
  assert.equal(w.launches().length, 0)
})

test('a worker list or budget that fails says so and keeps the rest', async () => {
  const w = await world({ workers: [failed('runtime down')], budget: failed('budget-state: no config', 2) })
  const state = await w.worker.request('project.state')
  assert.equal(state.kind, 'set-up')
  if (state.kind !== 'set-up') return
  assert.match(state.lanesNote ?? '', /runtime down/)
  assert.deepEqual(state.budget, ['budget unknown: budget-state: no config'])
})

test('a lane worktree acts on the project’s main checkout; the agent starts where you are', async () => {
  const w = await world({ focused: LANE.id })
  await command(w)
  assert.deepEqual(w.ran('coordinator start')[0]?.args, ['coordinator', 'start', ROOT])
  const fresh = await world({ focused: LANE.id, setUp: false })
  await command(fresh)
  assert.equal(fresh.launches()[0]?.workspaceId, LANE.id)
})

test('the start button acts on the workspace the panel showed, not the one now focused', async () => {
  const w = await world({ setUp: false, focused: null })
  const result = await w.worker.request('coordinator.start', { workspaceId: LANE.id })
  assert.equal(result.ok, true)
  assert.equal(w.launches()[0]?.workspaceId, LANE.id)
})

test('another host, and no workspace, run nothing', async () => {
  const far = await world({ workspaces: [{ ...MAIN, hostId: 'ssh:box' }] })
  assert.equal((await far.worker.request('project.state')).kind, 'remote')
  assert.match(await command(far), /another host/)
  const none = await world({ focused: null })
  assert.equal((await none.worker.request('project.state')).kind, 'no-workspace')
  assert.match(await command(none), /Open a project/)
  for (const w of [far, none]) {
    assert.deepEqual(w.calls, [])
    assert.equal(w.launches().length, 0)
  }
})

test('a second press while a start is under way starts nothing more', async () => {
  let finish: (r: Ran) => void = () => {}
  const w = await world({ start: new Promise<Ran>((resolve) => (finish = resolve)) }, { panel: 20, command: 20 })
  const first = await w.worker.request('coordinator.start', { workspaceId: MAIN.id })
  assert.match(first.message, /still under way/)
  const second = await w.worker.request('coordinator.start', { workspaceId: MAIN.id })
  assert.equal(second.ok, false)
  assert.match(second.message, /already under way/)
  assert.equal(w.ran('coordinator start').length, 1)
  assert.equal(w.ran('coordinator start')[0]?.timeoutMs, 0) // a slow start is left to finish, never killed
  assert.equal(w.ran('coordinator start')[0]?.outlive, true) // nor by Orca stopping the idle worker
  assert.deepEqual(w.calls.filter((c) => c.outlive).length, 1) // reads end with the worker
  finish(ok('done\n'))
  await new Promise((resolve) => setTimeout(resolve, 20))
  const third = await w.worker.request('coordinator.start', { workspaceId: MAIN.id })
  assert.ok(!/already under way/.test(third.message))
})

test('two presses at once launch one onboarding agent', async () => {
  const w = await world({ setUp: false })
  const both = await Promise.all([1, 2].map(() => w.worker.request('coordinator.start', { workspaceId: MAIN.id })))
  assert.deepEqual(both.map((r) => r.ok).sort(), [false, true])
  assert.equal(w.launches().length, 1)
})

test('the command answers inside its own time even while lane-control is slow to say anything', async () => {
  // Orca gives a palette command 30 s; reading the status alone may take longer
  let answer: (r: Ran) => void = () => {}
  const w = await world({ status: new Promise<Ran>((resolve) => (answer = resolve)) }, { panel: 20, command: 20 })
  assert.match(await command(w), /still under way[\s\S]*lane-control coordinator status/)
  assert.match(await command(w), /already under way/)
  answer(status('stopped'))
  await new Promise((resolve) => setTimeout(resolve, 20))
  assert.equal(w.ran('coordinator start').length, 1) // and what was under way carried on
})

test('a start that fails after the command has answered does not take the worker down', async () => {
  let say: (r: Ran) => void = () => {}
  // no agent:launch: the launch is refused, late, with nobody left waiting for it
  const w = await world({ setUp: false, onboard: new Promise<Ran>((resolve) => (say = resolve)), capabilities: ['workspace:read'] }, { panel: 20, command: 20 })
  assert.match(await command(w), /still under way/)
  say(ok(OB_JSON))
  await new Promise((resolve) => setTimeout(resolve, 20)) // an unhandled rejection here would fail the run
  assert.ok(w.worker.logs.some((line) => /agent\.launch|capability/i.test(line)), w.worker.logs.join('\n'))
})

test('a workspace Orca’s cut-short list leaves out is said, not called closed', async () => {
  const w = await world({ cut: true, workspaces: [LANE] })
  const state = await w.worker.request('project.state')
  assert.equal(state.kind, 'error')
  assert.match(state.kind === 'error' ? state.message : '', /cut its workspace list short/)
  for (const said of [await command(w), (await w.worker.request('coordinator.start', { workspaceId: MAIN.id })).message]) {
    assert.match(said, /cut its workspace list short/)
    assert.ok(!/Open a project/.test(said))
  }
  assert.deepEqual(w.calls, [])
  assert.equal(w.launches().length, 0)
})

test('a cut-short workspace list is noted beside the lanes', async () => {
  const cut = await world({ cut: true })
  const state = await cut.worker.request('project.state')
  assert.match((state.kind === 'set-up' && state.lanesNote) || '', /cut its workspace list short, so lanes may be missing/)
  const both = await world({ cut: true, workers: [failed('runtime down')] })
  const worse = await both.worker.request('project.state')
  assert.match((worse.kind === 'set-up' && worse.lanesNote) || '', /runtime down[\s\S]*cut its workspace list short/)
})

function script(path: string, body: string): void {
  mkdirSync(dirname(path), { recursive: true })
  writeFileSync(path, `#!/bin/sh\n${body}\n`)
  chmodSync(path, 0o755)
}

test('lanes are not listed through the app’s own binary, and the path is said', async () => {
  const w = await world({ appOnly: true })
  const state = await w.worker.request('project.state')
  assert.ok(String(state.lanesNote).includes('/fake/path/orca-ide is the Orca app itself, not its CLI'), String(state.lanesNote))
  assert.equal(w.ran('orchestration').length, 0)
})

test('the Orca CLI is never the app’s own binary, nor another program called orca', () => {
  const tmp = mkdtempSync(join(tmpdir(), 'lc-plugin-'))
  try {
    // a packaged Orca whose AppRun puts the app folder first on PATH
    const app = join(tmp, 'app')
    const raw = join(app, 'orca-ide')
    const wrapper = join(app, 'resources', 'bin', 'orca-ide')
    const linked = join(tmp, 'profile', 'orca-ide')
    const reader = join(tmp, 'gnome', 'orca')
    const own = join(tmp, 'own', 'orca')
    script(raw, 'exit 0')
    script(wrapper, 'exit 0')
    writeFileSync(join(app, 'resources', 'app.asar'), 'asar')
    mkdirSync(dirname(linked))
    symlinkSync(wrapper, linked)
    script(reader, 'exec -a "$0" /x "$@"')
    script(own, `exec '/x/node' '/x/cli.js' "$@"`)
    const on = (path: string[], env: Record<string, string> = {}) =>
      findOrcaCli(realSystem({ PATH: path.map((p) => dirname(p)).join(':'), ...env }, join(tmp, 'home')))
    assert.equal(on([raw, linked]).cli, linked)
    assert.equal(on([linked], { ORCA_CLI: raw }).cli, linked)
    assert.equal(on([raw], { ORCA_CLI: own }).cli, own)
    const none = on([raw], { ORCA_CLI: reader })
    assert.equal(none.cli, null)
    assert.ok(none.why?.includes(`${raw} is the Orca app itself, not its CLI`), String(none.why))
    assert.ok(none.why?.includes(`${reader} is another program called orca`), String(none.why))
    // only the app folder on PATH: the desktop shim
    const shim = join(tmp, 'home', '.config', 'orca', 'linux-orca-cli-shim', 'orca')
    script(shim, `exec '${wrapper}' "$@"`)
    assert.equal(on([raw]).cli, shim)
  } finally {
    rmSync(tmp, { recursive: true, force: true })
  }
})

test('the real system layer finds lane-control under HOME and runs it without a shell', async () => {
  const tmp = mkdtempSync(join(tmpdir(), 'lc-plugin-'))
  try {
    const root = join(tmp, 'code', 'a b; $(false)')
    mkdirSync(join(root, '.lane-control'), { recursive: true })
    const log = join(tmp, 'ran.log')
    script(join(tmp, '.agents', 'bin', 'lane-control'), `printf '%s|' "$@" >>'${log}'; echo >>'${log}'
case "$1 $2" in
  "coordinator status") echo "demo: stopped (sessions running: none)" ;;
  "coordinator start") echo "handle=\${ORCA_TERMINAL_HANDLE:-none}" ;;
esac`)
    const system = realSystem({ PATH: '/usr/bin:/bin', ORCA_TERMINAL_HANDLE: 'term_x' }, tmp)
    const host = mockHost({
      capabilities: ['workspace:read', 'agent:launch'],
      results: {
        'workspace.readContext': { workspaceId: 'w', branch: 'main', displayName: 'demo', terminals: [] },
        'workspace.list': { workspaces: [{ ...MAIN, id: 'w', path: root }], truncated: false },
        'project.list': { projects: [{ id: 'repo1', name: 'demo', kind: 'git', hostId: 'local', path: root }], truncated: false }
      }
    })
    const worker = await mountWorker({ default: (orca) => register(orca, system) }, { host })
    assert.match(String(await worker.command('start-coordinator')), /handle=none/)
    assert.deepEqual(readFileSync(log, 'utf8').trim().split('\n'), [`coordinator|status|${root}|`, `coordinator|start|${root}|`])
  } finally {
    rmSync(tmp, { recursive: true, force: true })
  }
})

test('the real system layer reports a failure, a time limit and a missing program', async () => {
  const tmp = mkdtempSync(join(tmpdir(), 'lc-plugin-'))
  try {
    const system = realSystem({ PATH: '/usr/bin:/bin' }, tmp)
    script(join(tmp, 'fails'), 'echo out; echo why >&2; exit 3')
    script(join(tmp, 'sleeps'), 'exec sleep 30')
    assert.deepEqual(await system.run(join(tmp, 'fails'), [], { env: system.env, timeoutMs: 5000 }), { code: 3, stdout: 'out\n', stderr: 'why\n' })
    const slow = await system.run(join(tmp, 'sleeps'), [], { env: system.env, timeoutMs: 200 })
    assert.equal(slow.code, null)
    assert.match(slow.stderr, /no answer in/)
    const missing = await system.run(join(tmp, 'nothing'), [], { env: system.env, timeoutMs: 5000 })
    assert.equal(missing.code, null)
    assert.match(missing.stderr, /ENOENT/)
    assert.equal(system.isExecutable(join(tmp, 'fails')), true)
    assert.equal(system.isExecutable(tmp), false)
    assert.equal(system.isDir(tmp), true)
    assert.equal(system.isDir(join(tmp, 'fails')), false)
  } finally {
    rmSync(tmp, { recursive: true, force: true })
  }
})

test('a start run to outlive the worker gives the same answer, and takes arguments as they are', async () => {
  const tmp = mkdtempSync(join(tmpdir(), 'lc-plugin-'))
  try {
    const system = realSystem({ PATH: '/usr/bin:/bin' }, tmp)
    script(join(tmp, 'says'), 'printf "%s|" "$@"; echo; echo why >&2; exit 3')
    const r = await system.run(join(tmp, 'says'), ['a b', '$(false)', "'"], { env: system.env, timeoutMs: 0, outlive: true })
    assert.deepEqual(r, { code: 3, stdout: "a b|$(false)|'|\nwhy\n", stderr: '' })
  } finally {
    rmSync(tmp, { recursive: true, force: true })
  }
})

test('a start still talking when its worker is gone runs to its end', async () => {
  const tmp = mkdtempSync(join(tmpdir(), 'lc-plugin-'))
  try {
    const end = join(tmp, 'ended')
    script(join(tmp, 'slow'), 'sleep 1; echo one; sleep 0.2; echo two >&2; echo yes >"$1"')
    // a process of its own stands for the worker: it starts the program and exits before the program says anything
    const here = pathToFileURL(join(import.meta.dirname, 'system.ts')).href
    writeFileSync(join(tmp, 'worker.mjs'), `import { realSystem } from ${JSON.stringify(here)}
const system = realSystem({ PATH: '/usr/bin:/bin' }, ${JSON.stringify(tmp)})
system.run(${JSON.stringify(join(tmp, 'slow'))}, [${JSON.stringify(end)}], { env: system.env, timeoutMs: 0, outlive: true })
setTimeout(() => process.exit(0), 300)
`)
    const gone = spawnSync(process.execPath, ['--experimental-strip-types', '--no-warnings', join(tmp, 'worker.mjs')], { encoding: 'utf8', timeout: 20_000 })
    assert.equal(gone.status, 0, gone.stderr)
    assert.equal(existsSync(end), false) // it was still running when its worker went
    for (let i = 0; i < 100 && !existsSync(end); i++) await new Promise((resolve) => setTimeout(resolve, 100))
    assert.equal(existsSync(end), true)
  } finally {
    rmSync(tmp, { recursive: true, force: true })
  }
})
