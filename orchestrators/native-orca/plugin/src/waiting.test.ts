// `lane-control lane list` read for the panel: pure parsing, then through the worker over a fake machine.
import { assert, mockHost, mountWorker, test } from 'orca/testing'

import type { Ran, System } from './system.ts'
import { parseLaneList } from './waiting.ts'
import { register } from './worker.ts'

const ok = (stdout: string, stderr = ''): Ran => ({ code: 0, stdout, stderr })
const HEADER = 'lane      issue            PR                                  CI       idle    worker'
const LIST = [
  HEADER,
  'AB-1      lc-1             PR #11                              passing  5m      ready/live',
  'AB-2      lc-2             PR #12                              pending  1h02m   working/live +ctx_9 ready/live',
  'AB-3      -                no PR found for user/ab-3 @0123abc  -        unknown ready/live',
  'my lane   lc-4             could not check                     ?        3d      ready/dead',
  'AB-5      a-much-longer-issue-id PR #15 merged                       passing  2m      released/exited',
  'AB-6      lc-6             PR #16                              failing  2m      ready/live',
  'AB-7      lc-7             PR #17                              none     2m      ready/live',
  ''
].join('\n')

test('each lane’s PR, its state and its CI are read from the table', () => {
  const read = parseLaneList(ok(LIST), 5)
  assert.equal(read.error, null)
  assert.equal(read.readAt, 5)
  assert.deepEqual(read.notes, [])
  assert.deepEqual(read.lanes.map((l) => [l.lane, l.issue, l.pr, l.state, l.ci, l.idle]), [
    ['AB-1', 'lc-1', 11, 'open', 'passing', '5m'],
    ['AB-2', 'lc-2', 12, 'open', 'pending', '1h02m'],
    ['AB-3', null, null, 'none', 'none', 'unknown'],
    ['my lane', 'lc-4', null, 'unchecked', 'unknown', '3d'],
    ['AB-5', 'a-much-longer-issue-id', 15, 'merged', 'passing', '2m'],
    ['AB-6', 'lc-6', 16, 'open', 'failing', '2m'],
    ['AB-7', 'lc-7', 17, 'open', 'none', '2m']
  ])
})

test('no lane is an empty list, not a failure', () => {
  for (const said of ["demo: no lane in Orca's worker list\n", 'demo: no lane among the workers read\n']) {
    const read = parseLaneList(ok(said), 0)
    assert.equal(read.error, null, said)
    assert.deepEqual(read.lanes, [])
  }
})

test('what lane-control notes beside the list is kept', () => {
  const read = parseLaneList(
    ok(`note: Orca's worker list is cut at 30 pages: a lane whose workers are all older is not listed\n${LIST}`, 'lane-spawn: note: GitHub could not be asked (gh: TimeoutExpired): such a lane\'s PR shows `could not check` and its CI `?`\n'),
    0
  )
  assert.equal(read.error, null)
  assert.equal(read.lanes.length, 7)
  assert.match(read.notes.join('\n'), /cut at 30 pages/)
  assert.match(read.notes.join('\n'), /GitHub could not be asked/)
})

test('a failed or unreadable list is an error, never "no lanes"', () => {
  const failed = parseLaneList({ code: 1, stdout: '', stderr: 'lane-spawn: orca runtime not reachable\n' }, 0)
  assert.match(failed.error ?? '', /orca runtime not reachable/)
  for (const said of ['', 'something else entirely\n']) assert.match(parseLaneList(ok(said), 0).error ?? '', /cannot read/, said)
  assert.match(parseLaneList({ code: null, stdout: LIST, stderr: 'no answer in 60s\n' }, 0).error ?? '', /no answer/)
  assert.deepEqual(parseLaneList({ code: null, stdout: LIST, stderr: '' }, 0).lanes, [])
})

test('a row that cannot be read is said, not dropped', () => {
  const read = parseLaneList(ok(`${HEADER}\nAB-9 something new\n`), 0)
  assert.match(read.notes.join(), /1 line\(s\) of the lane list could not be read/)
})

const ROOT = '/fake/code/demo'
const HOME = '/fake/home'
const LC = `${HOME}/.agents/bin/lane-control`
const MAIN = { id: 'w1', kind: 'worktree', name: 'demo', projectId: 'repo1', path: ROOT, branch: 'main', hostId: 'local' }

async function panelWorker(list: () => Ran | Promise<Ran>, setUp = true) {
  const calls: string[][] = []
  const system: System = {
    env: {},
    home: HOME,
    isDir: () => setUp,
    isExecutable: (path) => path === LC, // no Orca CLI here: nothing but lane-control is run
    run: async (_file, args) => {
      calls.push(args)
      if (args[0] === 'coordinator') return ok('demo: stopped (sessions running: none)\n')
      if (args[0] === 'lane') return list()
      return ok('claude weekly=10 window=3 ceiling=80 step=0 none window_step=0\n')
    }
  } as System
  const host = mockHost({
    capabilities: ['workspace:read', 'agent:launch'],
    results: {
      'workspace.readContext': { workspaceId: 'w1', branch: 'main', displayName: 'demo', terminals: [] },
      'workspace.list': { workspaces: [MAIN], truncated: false },
      'project.list': { projects: [{ id: 'repo1', name: 'demo', kind: 'git', hostId: 'local', path: ROOT }], truncated: false }
    }
  })
  const worker = await mountWorker({ default: (orca) => register(orca, system) }, { host })
  return { worker, calls }
}

test('the project state does not wait for the lane list', async () => {
  const { worker, calls } = await panelWorker(() => new Promise<Ran>(() => {}))
  const slow = new Promise<never>((_, reject) => setTimeout(() => reject(new Error('it waited for the lane list')), 500).unref())
  const state = await Promise.race([worker.request('project.state'), slow])
  assert.equal(state.kind, 'set-up')
  assert.ok(!calls.some((a) => a[0] === 'lane'))
})

test('the waiting list is its own request, over the project’s main checkout', async () => {
  const { worker, calls } = await panelWorker(() => ok(LIST))
  const waiting = await worker.request('project.waiting', { workspaceId: 'w1' })
  assert.equal(waiting.error, null)
  assert.equal(waiting.lanes.length, 7)
  assert.ok(waiting.readAt > 0)
  assert.deepEqual(calls, [['lane', 'list', ROOT]])
})

test('no lane list is run for a workspace that is not set up here', async () => {
  for (const [workspaceId, setUp] of [['gone', true], ['w1', false]] as const) {
    const { worker, calls } = await panelWorker(() => ok(LIST), setUp)
    const waiting = await worker.request('project.waiting', { workspaceId })
    assert.match(waiting.error ?? '', /not set up|no longer/, workspaceId)
    assert.deepEqual(calls, [])
  }
})
