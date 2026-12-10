// `orca plugin test .` runs this in Node with the same runtime and checks Orca uses. The worker is stubbed.
import { afterEach, assert, hostError, mockHost, mount, test, type TestPanel } from 'orca/testing'
import * as panel from './panel.tsx'
import type { LaneRow, ProjectState, StartResult, Waiting } from './protocol.ts'

const CAPABILITIES = ['workspace:read', 'agent:launch']
const ONBOARD: ProjectState = { kind: 'onboard', workspaceId: 'w1', name: 'demo', why: 'This project has no .lane-control/ folder.' }
const setUp = (state: 'running' | 'stopped' | 'unknown'): ProjectState => ({
  kind: 'set-up',
  workspaceId: 'w1',
  name: 'demo',
  coordinator: { state, detail: '' },
  lanes: [{ name: 'AB-1', branch: 'user/ab-1', worker: 'ready/live', outcome: 'in_progress', others: 1 }],
  lanesNote: null,
  budget: ['claude weekly=10 window=3 ceiling=80 step=0 none window_step=0']
})
const READ_AT = new Date(2026, 11, 10, 14, 5).getTime()
const lane = (name: string, pr: number | null, state: LaneRow['state'], ci: LaneRow['ci']): LaneRow => ({ lane: name, issue: 'lc-1', pr, state, ci, idle: '5m' })
const waiting = (over: Partial<Waiting> = {}): Waiting => ({ lanes: [], notes: [], error: null, readAt: READ_AT, ...over })
const items = (v: TestPanel) => JSON.stringify(v.find({ type: 'List', label: 'Open PRs with passing CI' }))
const context = (workspaceId: string, title = 'a') => ({ context: { workspaceId, branch: 'main', displayName: 'demo', terminals: [{ id: 't1', title }] } })

let view: TestPanel | undefined
afterEach(() => view?.unmount())

type Options = { answer?: StartResult; list?: (n: number) => Waiting | Promise<Waiting> }

async function show(states: ProjectState[], { answer = { ok: true, did: 'onboarding', message: 'Started claude.' }, list = () => waiting() }: Options = {}) {
  const asked: string[] = []
  /** The workspaces the waiting list was asked for, one per ask. */
  const listed: string[] = []
  const host = mockHost({
    capabilities: CAPABILITIES,
    requests: {
      'project.state': () => {
        asked.push('state')
        return states.length > 1 ? states.shift()! : states[0]!
      },
      'coordinator.start': ({ workspaceId }: { workspaceId: string }) => {
        asked.push(`start ${workspaceId}`)
        return answer
      },
      'project.waiting': ({ workspaceId }: { workspaceId: string }) => {
        listed.push(workspaceId)
        return list(listed.length)
      }
    }
  })
  view = await mount(panel, { host })
  return { view, asked, listed }
}

const startButton = (v: TestPanel) => v.find({ type: 'Button', text: /Start/ })
const text = (v: TestPanel) => JSON.stringify(v.tree())
const clean = (v: TestPanel) => {
  assert.deepEqual(v.errors, [])
  assert.deepEqual(v.warnings, [])
  assert.deepEqual(v.refusals, [])
}

test('opening the panel only reads', async () => {
  const { view, asked } = await show([setUp('stopped')])
  assert.deepEqual(asked, ['state'])
  clean(view)
})

test('a project without lane-control gets an empty state with the start button', async () => {
  const { view, asked } = await show([ONBOARD])
  assert.match(text(view), /lane-control is not set up here/)
  assert.match(text(view), /no \.lane-control\/ folder/)
  await view.press({ text: 'Start a coordinator' })
  assert.deepEqual(asked, ['state', 'start w1', 'state'])
  assert.match(text(view), /Started claude\./)
  assert.equal(startButton(view)?.props.disabled, true) // not twice by two presses
  await view.press({ label: 'Read the project again' })
  assert.equal(startButton(view)?.props.disabled, false)
  clean(view)
})

test('a set-up project shows its coordinator, lanes and budget', async () => {
  const { view } = await show([setUp('stopped')])
  const drawn = text(view)
  for (const part of [/demo/, /not running/, /AB-1/, /ready\/live/, /1 more worker/, /weekly=10/]) assert.match(drawn, part)
  assert.equal(startButton(view)?.props.disabled, false)
  clean(view)
})

test('the start button is off while the coordinator runs', async () => {
  const { view } = await show([setUp('running')])
  assert.equal(startButton(view)?.props.disabled, true)
  clean(view)
})

test('starting reads the project again and shows what was said', async () => {
  const { view, asked } = await show([setUp('stopped'), setUp('running')], { answer: { ok: true, did: 'start', message: 'started demo coordinator' } })
  await view.press({ text: 'Start coordinator' })
  assert.deepEqual(asked, ['state', 'start w1', 'state'])
  assert.match(text(view), /started demo coordinator/)
  clean(view)
})

test('a start that fails says why and leaves the button on', async () => {
  const { view } = await show([setUp('unknown')], { answer: { ok: false, did: 'nothing', message: 'cannot tell if it runs' } })
  await view.press({ text: 'Start coordinator' })
  assert.match(text(view), /Nothing was started/)
  assert.match(text(view), /cannot tell if it runs/)
  assert.equal(startButton(view)?.props.disabled, false)
})

test('another project in focus is read again; a retitled terminal is not', async () => {
  const { view, asked } = await show([ONBOARD, ONBOARD, setUp('running')])
  await view.emit('workspace.changed', context('w1'))
  await view.emit('workspace.changed', context('w1', 'b'))
  assert.deepEqual(asked, ['state'])
  await view.press({ text: 'Start a coordinator' })
  await view.emit('workspace.changed', context('w2'))
  assert.deepEqual(asked, ['state', 'start w1', 'state', 'state'])
  assert.ok(!/Started claude\./.test(text(view))) // that was said of the other project
  clean(view)
})

test('the palette command’s start is read again', async () => {
  const { view, asked } = await show([setUp('stopped'), setUp('running')])
  await view.post('project.changed', { workspaceId: 'w1' })
  assert.deepEqual(asked, ['state', 'state'])
})

test('no workspace, another host and an unreadable status have no start button', async () => {
  const states: ProjectState[] = [
    { kind: 'no-workspace' },
    { kind: 'remote', name: 'demo', hostId: 'ssh:box' },
    { kind: 'error', workspaceId: 'w1', name: 'demo', message: 'orca runtime not reachable' }
  ]
  for (const state of states) {
    await view?.unmount()
    const shown = await show([state])
    assert.equal(startButton(shown.view), null, state.kind)
    clean(shown.view)
  }
})

test('a worker that does not answer is said, with a way to ask again', async () => {
  const host = mockHost({
    capabilities: CAPABILITIES,
    requests: {
      'project.state': () => {
        throw hostError('timeout', 'no answer')
      }
    }
  })
  view = await mount(panel, { host })
  assert.match(text(view), /no answer/)
  assert.ok(view.find({ label: 'Read the project again' }))
})

test('open PRs with passing CI are the waiting list; the others are named below it', async () => {
  const { view } = await show([setUp('running')], { list: () => waiting({ lanes: [lane('AB-1', 11, 'open', 'passing'), lane('AB-2', 12, 'open', 'pending'), lane('AB-3', 13, 'merged', 'passing'), lane('AB-4', 14, 'open', 'none')] }) })
  assert.match(items(view), /#11 AB-1/)
  assert.ok(!/#12|#13|#14/.test(items(view)))
  const drawn = text(view)
  assert.match(drawn, /#12 AB-2 \(CI pending\)/)
  assert.match(drawn, /#14 AB-4 \(no CI checks\)/)
  assert.ok(!/#13/.test(drawn)) // merged: nothing to wait for
  assert.match(drawn, /lane-control cannot say which of them wait for your yes/)
  assert.match(drawn, /Read at 14:05/)
  clean(view)
})

test('nothing ready is said, with the lanes GitHub could not be asked about', async () => {
  const { view } = await show([setUp('running')], { list: () => waiting({ lanes: [lane('AB-1', null, 'unchecked', 'unknown')], notes: ['GitHub could not be asked'] }) })
  const drawn = text(view)
  assert.match(drawn, /Could not check with GitHub: AB-1/)
  assert.match(drawn, /GitHub could not be asked/)
  assert.ok(!/No open PR with passing CI/.test(drawn)) // not known: a lane could not be checked
  clean(view)
})

test('no open PR with passing CI is said so', async () => {
  const { view } = await show([setUp('running')])
  assert.match(text(view), /No open PR with passing CI/)
  clean(view)
})

test('a lane list that failed is said, never shown as nothing waiting', async () => {
  const { view } = await show([setUp('running')], { list: () => waiting({ error: 'lane-control lane list failed: orca runtime not reachable' }) })
  const drawn = text(view)
  assert.match(drawn, /lane list failed/)
  assert.ok(!/No open PR with passing CI/.test(drawn))
  clean(view)
})

/** A lane list that answers only when told to. The harness's calls wait for it too, so they are awaited after. */
function held() {
  let answer: (w: Waiting) => void = () => {}
  const promise = new Promise<Waiting>((resolve) => (answer = resolve))
  return { promise, answer }
}
const soon = () => new Promise((resolve) => setTimeout(resolve, 10))

test('the coordinator, lanes and budget show while the lane list is still being read', async () => {
  const slow = held()
  const { view, listed } = await show([setUp('stopped')], { list: (n) => (n === 1 ? waiting() : slow.promise) })
  const pressed = view.press({ label: 'Read the project again' })
  await soon()
  assert.equal(listed.length, 2)
  for (const part of [/not running/, /AB-1/, /weekly=10/, /Reading the lanes’ PRs/]) assert.match(text(view), part)
  assert.ok(!/No open PR with passing CI/.test(text(view)))
  slow.answer(waiting({ lanes: [lane('AB-9', 19, 'open', 'passing')] }))
  await pressed
  assert.match(items(view), /#19 AB-9/)
  clean(view)
})

test('a terminal opening or closing reads the project, not the lane list again', async () => {
  const { view, asked, listed } = await show([setUp('running')])
  await view.emit('workspace.changed', context('w1'))
  await view.emit('workspace.changed', { context: { workspaceId: 'w1', branch: 'main', displayName: 'demo', terminals: [] } })
  await view.post('project.changed', { workspaceId: 'w1' })
  assert.deepEqual(asked, ['state', 'state', 'state'])
  assert.deepEqual(listed, ['w1'])
  clean(view)
})

test('another workspace in focus, and refresh, read the lane list again', async () => {
  const { view, listed } = await show([setUp('running')], { list: (n) => waiting({ lanes: [lane(`AB-${n}`, n, 'open', 'passing')] }) })
  await view.emit('workspace.changed', context('w1'))
  await view.emit('workspace.changed', context('w2'))
  assert.equal(listed.length, 2)
  await view.press({ label: 'Read the project again' })
  assert.equal(listed.length, 3)
  assert.match(items(view), /#3 AB-3/)
  clean(view)
})

test('a lane list asked for before the focus moved is never shown', async () => {
  const slow = held()
  const { view, listed } = await show([setUp('running')], {
    list: (n) => (n === 2 ? slow.promise : waiting({ lanes: [lane(`NEW-${n}`, n, 'open', 'passing')] }))
  })
  await view.emit('workspace.changed', context('w1'))
  const pressed = view.press({ label: 'Read the project again' })
  await soon()
  const moved = view.emit('workspace.changed', context('w2'))
  await soon()
  slow.answer(waiting({ lanes: [lane('OLD-1', 1, 'open', 'passing')] }))
  await pressed
  await moved
  assert.equal(listed.length, 3)
  assert.match(items(view), /NEW-3/)
  assert.ok(!/OLD-1/.test(text(view)))
})

test('a lane list the worker does not answer is said, never shown as nothing waiting', async () => {
  const { view } = await show([setUp('running')], {
    list: () => {
      throw hostError('timeout', 'no answer')
    }
  })
  assert.match(text(view), /no answer/)
  assert.ok(!/No open PR with passing CI/.test(text(view)))
})
