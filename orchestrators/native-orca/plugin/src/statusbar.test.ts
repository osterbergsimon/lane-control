// The budget status bar item: its words, then the poller over a mock Orca host and a fake machine and clock.
import { assert, mockHost, mountWorker, test } from 'orca/testing'

import { budgetItem, EVERY_MS } from './statusbar.ts'
import type { Ran, System } from './system.ts'
import { watchBudget } from './worker.ts'

const ok = (stdout: string): Ran => ({ code: 0, stdout, stderr: '' })
const line = (weekly: number, step = 0, name = 'none', window = 0) => `claude weekly=${weekly} window=3 ceiling=80 step=${step} ${name} window_step=${window}`
const AT = new Date(2026, 11, 10, 14, 5).getTime()

test('the item says the budget, its weekly %, the step and when it was read', () => {
  const item = budgetItem('demo', [line(73, 1, 'pressure')], AT)
  assert.equal(item.text, 'demo · claude 73% · step 1 pressure · 10 Dec 14:05')
  assert.equal(item.tone, 'warning')
  assert.equal(item.visible, true)
  assert.match(item.tooltip, /weekly=73[\s\S]*Read at 10 Dec 14:05/)
})

test('the colour follows the weekly step and the short window', () => {
  assert.deepEqual([budgetItem('d', [line(10)], AT).tone, budgetItem('d', [line(10)], AT).text], ['neutral', 'd · claude 10% · step 0 · 10 Dec 14:05'])
  assert.equal(budgetItem('d', [line(79, 4, 'stop')], AT).tone, 'danger')
  assert.equal(budgetItem('d', [line(78, 3, 'push-and-handover')], AT).tone, 'danger')
  const warned = budgetItem('d', [line(10, 0, 'none', 1)], AT)
  assert.match(warned.text, /window: no new work/)
  assert.equal(warned.tone, 'warning')
  const full = budgetItem('d', [line(10, 0, 'none', 2)], AT)
  assert.match(full.text, /window: push now/)
  assert.equal(full.tone, 'danger')
})

test('a budget that could not be read is said beside one that could', () => {
  const item = budgetItem('d', [line(10), 'codex unknown (the usage feed gave no reading)'], AT)
  assert.equal(item.text, 'd · claude 10% · step 0; codex unknown · 10 Dec 14:05')
  assert.equal(item.tone, 'warning')
})

test('no metered budget and an unmetered one are said as such', () => {
  assert.equal(budgetItem('d', ['claude unmetered (improve mode: no usage limits on this machine)'], AT).text, 'd · claude unmetered · 10 Dec 14:05')
  const none = budgetItem('d', ['budget-state: no metered budget (no usage feed in the config): no budget steps; the caps are the limit'], AT)
  assert.equal(none.text, 'd · no budget steps · 10 Dec 14:05')
  assert.equal(none.tone, 'neutral')
})

test('a failed or unreadable reading is unknown, never a step', () => {
  for (const lines of [['budget unknown: budget-state: no config'], ['claude weekly=lots step=1'], []]) {
    const item = budgetItem('d', lines, AT)
    assert.equal(item.text, 'd · budget unknown · 10 Dec 14:05', lines.join())
    assert.equal(item.tone, 'warning')
    if (lines.length) assert.ok(item.tooltip.includes(lines[0]!), item.tooltip)
  }
})

const HOME = '/fake/home'
const LC = `${HOME}/.agents/bin/lane-control`
const ws = (id: string, project: string, path: string, hostId = 'local') => ({ id, kind: 'worktree', name: id, projectId: project, path, branch: 'main', hostId })
const SPACES = [ws('demo', 'p1', '/code/demo'), ws('demo-lane', 'p1', '/ws/demo/ab-1'), ws('other', 'p2', '/code/other'), ws('plain', 'p3', '/code/plain'), ws('far', 'p4', '/code/far', 'ssh:box')]
const PROJECTS = [['p1', 'demo'], ['p2', 'other'], ['p3', 'plain'], ['p4', 'far']].map(([id, name]) => ({
  id, name, kind: 'git', hostId: id === 'p4' ? 'ssh:box' : 'local', path: `/code/${name}`
}))

async function world() {
  const machine = {
    focused: 'demo' as string | null,
    now: AT,
    budget: ok(line(73, 1, 'pressure')) as Ran | Promise<Ran>,
    status: null as Ran | null,
    broken: false,
    held: null as Promise<void> | null
  }
  const calls: string[] = []
  const system = {
    env: {},
    home: HOME,
    isDir: (path: string) => path !== '/code/plain/.lane-control',
    isExecutable: (path: string) => path === LC,
    run: async (_file: string, args: string[]) => {
      calls.push(args.join(' '))
      if (args[0] === 'coordinator') return machine.status ?? ok(`${args[2]!.split('/').at(-1)}: stopped (sessions running: none)\n`)
      return machine.budget
    }
  } as System
  const host = mockHost({
    capabilities: ['workspace:read', 'agent:launch'],
    results: {
      'workspace.readContext': () => (machine.focused === null ? null : { workspaceId: machine.focused, branch: 'main', displayName: 'x', terminals: [] }),
      'workspace.list': async () => {
        await machine.held
        if (machine.broken) throw new Error('orca is busy')
        return { workspaces: SPACES, truncated: false }
      },
      'project.list': { projects: PROJECTS, truncated: false },
      'statusBar.update': { ok: true }
    }
  })
  let watcher!: ReturnType<typeof watchBudget>
  const worker = await mountWorker({ default: (orca) => void (watcher = watchBudget(orca, system, () => machine.now)) }, { host, events: ['workspace.changed'] })
  const updates = () => worker.host.callsOf('statusBar.update') as { id: string; text: string; tone: string; tooltip: string; visible: boolean }[]
  const shown = () => updates().at(-1)!
  const reads = () => calls.filter((c) => c.startsWith('budget state'))
  const settle = () => new Promise((resolve) => setTimeout(resolve, 10))
  const focus = async (id: string | null) => {
    machine.focused = id
    await worker.emit('workspace.changed', { context: id === null ? null : { workspaceId: id, branch: 'main', displayName: 'x', terminals: [] } })
    await settle()
  }
  return { machine, worker, watcher, calls, reads, updates, shown, focus, settle }
}

test('it reads the focused project’s budget at once, then every interval', async () => {
  const w = await world()
  await w.watcher.tick()
  assert.equal(w.shown().id, 'budget')
  assert.equal(w.shown().text, 'demo · claude 73% · step 1 pressure · 10 Dec 14:05')
  assert.deepEqual(w.reads(), ['budget state --project demo'])
  w.machine.now += EVERY_MS - 1
  await w.watcher.tick()
  assert.equal(w.reads().length, 1)
  w.machine.now += 1
  await w.watcher.tick()
  assert.equal(w.reads().length, 2)
  assert.equal(w.calls.filter((c) => c.startsWith('coordinator')).length, 1) // the project's name is asked once
  assert.deepEqual(w.worker.refusals, [])
})

test('a reading that fails replaces the old step', async () => {
  const w = await world()
  await w.watcher.tick()
  w.machine.now += EVERY_MS
  w.machine.budget = { code: 2, stdout: '', stderr: 'budget-state: no config\n' }
  await w.watcher.tick()
  assert.match(w.shown().text, /^demo · budget unknown/)
  assert.match(w.shown().tooltip, /no config/)
  assert.equal(w.shown().tone, 'warning')
})

test('an old reading is marked stale while a new one has not come', async () => {
  const w = await world()
  await w.watcher.tick()
  w.machine.now += 3 * EVERY_MS // asleep, say
  let answer: (r: Ran) => void = () => {}
  w.machine.budget = new Promise<Ran>((resolve) => (answer = resolve))
  const reading = w.watcher.tick()
  await w.settle()
  assert.equal(w.shown().text, 'demo · budget stale (read 10 Dec 14:05)')
  assert.equal(w.shown().tone, 'warning')
  answer(ok(line(74, 1, 'pressure')))
  await reading
  assert.match(w.shown().text, /74%/)
})

test('another project in focus never shows the first one’s step', async () => {
  const w = await world()
  await w.watcher.tick()
  let answer: (r: Ran) => void = () => {}
  w.machine.budget = new Promise<Ran>((resolve) => (answer = resolve))
  await w.focus('other')
  assert.equal(w.shown().text, 'other · reading the budget…')
  answer(ok(line(5)))
  await w.settle()
  assert.match(w.shown().text, /^other · claude 5%/)
  assert.deepEqual(w.reads().at(-1), 'budget state --project other')
})

test('moving within a project reads nothing again', async () => {
  const w = await world()
  await w.watcher.tick()
  await w.focus('demo-lane')
  await w.focus('demo-lane')
  assert.equal(w.reads().length, 1)
})

/** A first reading that took 20 s, so the next due one comes while it is not yet EVERY_MS old. */
async function afterSlowRead() {
  const w = await world()
  let answer: (r: Ran) => void = () => {}
  w.machine.budget = new Promise<Ran>((resolve) => (answer = resolve))
  const first = w.watcher.tick()
  await w.settle()
  w.machine.now += 20_000
  answer(ok(line(73, 1, 'pressure')))
  await first
  w.machine.now = AT + EVERY_MS
  w.machine.budget = ok(line(75, 1, 'pressure'))
  return w
}

test('a focus move within the project keeps the due read under way', async () => {
  const w = await afterSlowRead()
  let answer: (r: Ran) => void = () => {}
  w.machine.budget = new Promise<Ran>((resolve) => (answer = resolve))
  const due = w.watcher.tick()
  await w.settle()
  await w.focus('demo-lane')
  answer(ok(line(75, 1, 'pressure')))
  await due
  await w.settle()
  assert.match(w.shown().text, /75%/)
  assert.equal(w.reads().length, 2)
})

test('a focus move while the due read still asks Orca does not lose that read', async () => {
  const w = await afterSlowRead()
  let release: () => void = () => {}
  w.machine.held = new Promise<void>((resolve) => (release = resolve))
  const due = w.watcher.tick()
  await w.settle()
  const moved = w.focus('demo-lane') // not awaited yet: its own lookup is held too
  await w.settle()
  release()
  await moved
  await due
  await w.settle()
  assert.match(w.shown().text, /75%/)
  assert.equal(w.reads().length, 2)
})

test('a late answer for a project no longer in focus is dropped', async () => {
  const w = await world()
  let late: (r: Ran) => void = () => {}
  w.machine.budget = new Promise<Ran>((resolve) => (late = resolve))
  const first = w.watcher.tick()
  await w.settle()
  w.machine.budget = ok(line(5))
  await w.focus('other')
  late(ok(line(73, 1, 'pressure')))
  await first
  assert.match(w.shown().text, /^other · claude 5%/)
})

test('without lane-control here, on another host or with no workspace the item is hidden', async () => {
  const w = await world()
  await w.watcher.tick()
  for (const id of ['plain', 'far', null]) {
    await w.focus('demo')
    assert.equal(w.shown().visible, true)
    await w.focus(id)
    assert.equal(w.shown().visible, false, String(id))
  }
})

test('a status or a host that cannot be read is unknown, and the worker goes on', async () => {
  const w = await world()
  w.machine.status = { code: 1, stdout: '', stderr: 'orca runtime not reachable\n' }
  await w.watcher.tick()
  assert.match(w.shown().text, /^demo · budget unknown/)
  assert.match(w.shown().tooltip, /not reachable/)
  assert.equal(w.reads().length, 0)
  w.machine.status = null
  w.machine.budget = Promise.reject(new Error('boom'))
  w.machine.now += EVERY_MS
  await w.watcher.tick()
  assert.match(w.shown().text, /budget unknown/)
  assert.match(w.shown().tooltip, /boom/)
})

test('after a focus change Orca could not answer, the next one reads again', async () => {
  const w = await world()
  await w.watcher.tick()
  w.machine.broken = true
  await w.focus('other')
  assert.match(w.shown().text, /budget unknown/)
  w.machine.broken = false
  await w.focus('demo')
  assert.match(w.shown().text, /^demo · claude 73%/)
})
