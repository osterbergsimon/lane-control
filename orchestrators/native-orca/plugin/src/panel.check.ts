// `orca plugin check` renders the panel once per scenario. Each stubs what the worker answers, so a check never runs
// lane-control, Orca's CLI or an agent on this machine.
import { defineCheck } from 'orca/testing'

import type { ProjectState, Waiting } from './protocol.ts'

const capabilities = ['workspace:read', 'agent:launch']
const scenario = (state: ProjectState, list?: Waiting) => ({
  capabilities,
  requests: { 'project.state': () => state, ...(list ? { 'project.waiting': () => list } : {}) }
})
const waiting = (lanes: boolean): Waiting => ({
  lanes: lanes ? [{ lane: 'AB-1', issue: 'lc-1', pr: 11, state: 'open', ci: 'passing', idle: '5m' }] : [],
  notes: [],
  error: lanes ? null : 'lane-control lane list failed: orca runtime not reachable',
  readAt: 0
})
const setUp = (coordinator: 'running' | 'stopped' | 'unknown', lanes: boolean): ProjectState => ({
  kind: 'set-up',
  workspaceId: 'w',
  name: 'demo',
  coordinator: { state: coordinator, detail: coordinator === 'unknown' ? 'demo coordinator: cannot tell if it runs' : '' },
  lanes: lanes ? [{ name: 'AB-1', branch: 'user/ab-1', worker: 'ready/live', outcome: 'in_progress', others: 1 }] : [],
  lanesNote: null,
  budget: ['claude weekly=10 window=3 ceiling=80 step=0 none window_step=0']
})

export default defineCheck({
  onboard: scenario({ kind: 'onboard', workspaceId: 'w', name: 'demo', why: 'This project has no .lane-control/ folder.' }),
  running: scenario(setUp('running', true), waiting(true)),
  stopped: scenario(setUp('stopped', false), waiting(false)),
  doubt: scenario(setUp('unknown', true), waiting(true)),
  remote: scenario({ kind: 'remote', name: 'demo', hostId: 'ssh:box' }),
  unreadable: scenario({ kind: 'error', workspaceId: 'w', name: 'demo', message: 'orca runtime not reachable' }),
  closed: scenario({ kind: 'no-workspace' })
})
