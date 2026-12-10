// The sidebar panel: this project's coordinator, lanes, PRs waiting and budget. Read only, apart from the start button.
// No build step: Orca strips the types and compiles the JSX when the panel loads.
import {
  atom,
  Badge,
  Button,
  Callout,
  Code,
  EmptyState,
  Heading,
  IconButton,
  List,
  ListItem,
  on,
  plugin,
  read,
  Row,
  set,
  Spinner,
  Stack,
  Text,
  type PanelContext
} from 'orca'

import type { LaneRow, ProjectState, StartResult, Waiting } from './protocol.ts'
import { clock } from './statusbar.ts'

/** null until the worker first answers for the focused workspace. */
const project = atom<ProjectState | null>(null)
const failure = atom<string | null>(null)
const reading = atom(false)
const starting = atom(false)
const outcome = atom<StartResult | null>(null)
/** The waiting list comes apart from the rest: null until `lane list` has answered. */
const prs = atom<Waiting | null>(null)

let asked = 0
let listAsked = 0
/** The workspace whose list was asked for: a terminal opening or closing never asks again. */
let listedFor: string | null = null
let focused: string | null | undefined
let terminals = ''

async function loadWaiting(workspaceId: string): Promise<void> {
  const mine = ++listAsked
  listedFor = workspaceId
  let answer: Waiting
  try {
    answer = await plugin.request('project.waiting', { workspaceId }, { timeoutMs: 120_000 })
  } catch (error) {
    const why = error instanceof Error ? error.message : String(error)
    answer = { lanes: [], notes: [], error: `The lane list could not be read: ${why}`, readAt: Date.now() }
  }
  if (mine === listAsked) set(prs, answer)
}

function forgetWaiting(): void {
  listAsked++ // an answer still on its way is for what was in focus before
  listedFor = null
  set(prs, null)
}

async function load(): Promise<void> {
  const mine = ++asked
  set(reading, true)
  try {
    const answer = await plugin.request('project.state', undefined, { timeoutMs: 120_000 })
    if (mine !== asked) return // a later read answers for what is in focus now
    set(project, answer)
    set(failure, null)
    if (answer.kind === 'set-up' && answer.workspaceId !== listedFor) void loadWaiting(answer.workspaceId)
  } catch (error) {
    if (mine === asked) set(failure, error instanceof Error ? error.message : String(error))
  }
  if (mine === asked) set(reading, false)
}

function again(): void {
  set(outcome, null)
  forgetWaiting()
  void load()
}

function otherProject(): void {
  set(project, null)
  set(failure, null)
  again()
}

async function start(workspaceId: string): Promise<void> {
  set(starting, true)
  set(outcome, null)
  let result: StartResult
  try {
    result = await plugin.request('coordinator.start', { workspaceId }, { timeoutMs: 120_000 })
  } catch (error) {
    result = { ok: false, did: 'nothing', message: error instanceof Error ? error.message : String(error) }
  }
  set(starting, false)
  if (focused !== undefined && focused !== workspaceId) return
  set(outcome, result)
  await load()
}

/** Runs once before the first render. Nothing polls: the panel reads when the focus moves, when terminals open or
 * close in it, after a start, and when asked. The waiting list is read only when the focus moves and when asked. */
export function setup(ctx: PanelContext): void {
  focused = undefined
  terminals = ''
  forgetWaiting()
  ctx.subscriptions.push(
    plugin.on('project.changed', () => {
      if (!read(starting)) void load() // a start from here reads again when it is answered
    }),
    on('workspace.changed', ({ context }) => {
      const now = context?.workspaceId ?? null
      const open = (context?.terminals ?? []).map((t) => t.id).join(' ') // titles change with every spinner
      const [before, were] = [focused, terminals]
      focused = now
      terminals = open
      if (before === undefined) return // what is in focus as the panel opens: already being read
      if (now !== before) otherProject()
      else if (open !== were) void load()
    })
  )
  void load()
}

function Refresh() {
  return <IconButton icon="refresh" label="Read the project again" variant="ghost" size="sm" disabled={read(reading)} onPress={again} />
}

function Outcome() {
  const result = read(outcome)
  if (!result) return null
  return (
    <Callout tone={result.ok ? 'success' : 'warning'} title={result.ok ? 'Done' : 'Nothing was started'}>
      <Text size="xs">{result.message}</Text>
    </Callout>
  )
}

const COORDINATOR = {
  running: { tone: 'success', word: 'running' },
  stopped: { tone: 'neutral', word: 'not running' },
  unknown: { tone: 'warning', word: 'cannot tell' }
} as const

const CI = { passing: 'CI passing', failing: 'CI failing', pending: 'CI pending', none: 'no CI checks', unknown: 'CI unknown' } as const

/** lane-control has no command that says which PRs wait for the owner, so this shows what it does give. */
function WaitingList() {
  const waiting = read(prs)
  if (!waiting)
    return (
      <Stack gap="xs">
        <Heading level={3}>Open PRs, CI passing</Heading>
        <Spinner label="Reading the lanes’ PRs" />
      </Stack>
    )
  const open = waiting.lanes.filter((l) => l.state === 'open')
  const ready = open.filter((l) => l.ci === 'passing')
  const others = open.filter((l) => l.ci !== 'passing')
  const unchecked = waiting.lanes.filter((l) => l.state === 'unchecked')
  const named = (l: LaneRow) => `#${l.pr} ${l.lane} (${CI[l.ci]})`
  return (
    <Stack gap="xs">
      <Heading level={3}>Open PRs, CI passing</Heading>
      {waiting.error ? (
        <Text tone="warning" size="xs">{waiting.error}</Text>
      ) : (
        <Text muted size="xs">
          Of the lanes still in Orca's worker list. lane-control cannot say which of them wait for your yes.
        </Text>
      )}
      {ready.length ? (
        <List label="Open PRs with passing CI">
          {ready.map((l) => (
            <ListItem key={`${l.pr} ${l.lane}`} icon="branch" title={`#${l.pr} ${l.lane}`} description={[l.issue, CI[l.ci], `idle ${l.idle}`].filter(Boolean).join(' · ')} />
          ))}
        </List>
      ) : waiting.error || unchecked.length || waiting.notes.length ? null : (
        <Text muted size="xs">No open PR with passing CI.</Text>
      )}
      {others.length ? <Text size="xs">{`Also open: ${others.map(named).join(', ')}`}</Text> : null}
      {unchecked.length ? <Text tone="warning" size="xs">{`Could not check with GitHub: ${unchecked.map((l) => l.lane).join(', ')}`}</Text> : null}
      {waiting.notes.length ? <Text tone="warning" size="xs">{waiting.notes.join(' ')}</Text> : null}
      <Text muted size="xs">{`Read at ${clock(waiting.readAt)}; refresh to read again.`}</Text>
    </Stack>
  )
}

function SetUp({ state }: { state: Extract<ProjectState, { kind: 'set-up' }> }) {
  const { state: how, detail } = state.coordinator
  return (
    <Stack gap="md">
      <Row justify="between">
        <Heading level={2}>{state.name}</Heading>
        <Refresh />
      </Row>
      <Row justify="between">
        <Row gap="xs">
          <Text>Coordinator</Text>
          <Badge tone={COORDINATOR[how].tone}>{COORDINATOR[how].word}</Badge>
        </Row>
        <Button size="sm" icon="play" disabled={how === 'running' || read(starting)} onPress={() => start(state.workspaceId)}>
          Start coordinator
        </Button>
      </Row>
      {detail ? <Text muted size="xs">{detail}</Text> : null}
      {read(starting) ? <Spinner label="Starting" /> : null}
      <Outcome />
      <Heading level={3}>Lanes</Heading>
      {state.lanes.length ? (
        <List label="Lanes">
          {state.lanes.map((lane) => (
            <ListItem
              key={`${lane.name} ${lane.branch}`}
              icon="branch"
              title={lane.name}
              description={[
                lane.worker,
                lane.outcome,
                lane.others ? `${lane.others} more worker${lane.others > 1 ? 's' : ''}` : null
              ]
                .filter(Boolean)
                .join(' · ')}
            />
          ))}
        </List>
      ) : state.lanesNote ? null : (
        <Text muted size="xs">No lanes in Orca's worker list.</Text>
      )}
      {state.lanesNote ? <Text tone="warning" size="xs">{state.lanesNote}</Text> : null}
      <WaitingList />
      <Heading level={3}>Budget</Heading>
      <Code block>{state.budget.join('\n')}</Code>
    </Stack>
  )
}

export default function Panel() {
  const state = read(project)
  const wrong = read(failure)
  if (wrong)
    return (
      <Stack gap="md">
        <Callout tone="danger" title="The panel could not read the project">
          <Text size="xs">{wrong}</Text>
        </Callout>
        <Outcome />
        <Row><Refresh /></Row>
      </Stack>
    )
  if (!state) return <Spinner label="Reading the project" />
  if (state.kind === 'set-up') return <SetUp state={state} />
  if (state.kind === 'no-workspace') return <EmptyState icon="folder" title="No workspace open" description="Open a project to see its coordinator." />
  if (state.kind === 'remote')
    return (
      <EmptyState
        icon="globe"
        title={`${state.name} is on another host`}
        description={`This panel handles projects on this computer. For ${state.hostId}: lane-control coordinator status <project> --on <host>.`}
      />
    )
  if (state.kind === 'error')
    return (
      <Stack gap="md">
        <Callout tone="danger" title={`${state.name} could not be read`}>
          <Text size="xs">{state.message}</Text>
        </Callout>
        <Outcome />
        <Row><Refresh /></Row>
      </Stack>
    )
  const launched = read(outcome)?.did === 'onboarding'
  return (
    <Stack gap="md">
      <Row justify="between">
        <Heading level={2}>{state.name}</Heading>
        <Refresh />
      </Row>
      <EmptyState icon="rocket" title="lane-control is not set up here" description={`${state.why} Starting a coordinator opens an agent in this workspace that walks you through the setup.`}>
        <Button icon="play" disabled={launched || read(starting)} onPress={() => start(state.workspaceId)}>
          Start a coordinator
        </Button>
      </EmptyState>
      {read(starting) ? <Spinner label="Starting" /> : null}
      <Outcome />
    </Stack>
  )
}
