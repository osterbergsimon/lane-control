// `lane-control lane list <project>` read for the panel (core/scripts/lane-spawn lane_list). lane-control has no
// machine-readable form of it, so this reads its table, and says so for whatever it cannot read.
import type { LaneRow, Waiting } from './protocol.ts'
import type { Ran } from './system.ts'

const HEADER = /^lane\s+issue\s+PR\s+CI\s+idle\s+worker$/
const NO_LANE = /^.+: no lane (in Orca's worker list|among the workers read)$/
/** lane, issue, PR, CI, idle, worker(s). A lane's name may hold spaces; the PR column is one of three wordings. */
const ROW = /^(.+?)\s{2,}(\S+)\s+(PR #(\d+)(?: (merged|closed))?|could not check|no PR found for .+? @\S+)\s+(passing|failing|pending|none|-|\?)\s+(\S+)\s+\S+\/\S+/
const NOTE = /^(?:lane-spawn: )?note: (.+)$/

const lines = (text: string): string[] => text.split('\n').map((l) => l.trimEnd()).filter(Boolean)

function row(m: RegExpExecArray): LaneRow {
  const [, lane, issue, pr, number, closed, ci, idle] = m as unknown as string[]
  const state = number ? ((closed ?? 'open') as LaneRow['state']) : pr === 'could not check' ? 'unchecked' : 'none'
  return {
    lane: lane!,
    issue: issue === '-' ? null : issue!,
    pr: number ? Number(number) : null,
    state,
    ci: ci === '?' ? 'unknown' : ci === '-' ? 'none' : (ci as LaneRow['ci']),
    idle: idle!
  }
}

export function parseLaneList(r: Ran, readAt: number): Waiting {
  const failed = (error: string): Waiting => ({ lanes: [], notes: [], error: error.slice(0, 600), readAt })
  const said = lines(r.stderr).slice(-2).join('\n')
  if (r.code !== 0) return failed(`lane-control lane list failed: ${said || (r.code === null ? 'it did not run' : `exit ${r.code}`)}`)
  const notes: string[] = []
  const table: string[] = []
  for (const line of lines(r.stdout)) {
    const note = NOTE.exec(line)
    if (note) notes.push(note[1]!)
    else table.push(line)
  }
  for (const line of lines(r.stderr)) {
    const note = NOTE.exec(line)
    if (note) notes.push(note[1]!)
  }
  const [first = '', ...rest] = table
  const empty = NO_LANE.test(first)
  if (!empty && !HEADER.test(first)) return failed(`lane-control lane list gave a list this plugin cannot read: ${first || 'nothing'}`)
  const lanes: LaneRow[] = []
  let unread = 0
  for (const line of rest) {
    const m = ROW.exec(line)
    if (m) lanes.push(row(m))
    else unread++
  }
  if (unread) notes.push(`${unread} line(s) of the lane list could not be read, so a PR may be missing here.`)
  return { lanes, notes: notes.map((n) => n.slice(0, 300)), error: null, readAt }
}
