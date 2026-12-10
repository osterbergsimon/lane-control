// The words of the budget status bar item, from the lines `lane-control budget state --project <name>` prints
// (core/scripts/budget-state; it has no machine-readable form). Anything else those lines say is `unknown`, never a step.
import type { PluginStatusBarUpdate } from './protocol.ts'

export const BUDGET_ITEM = 'budget'
/** How often the budget is read: each read runs the usage feed of the person's own config. */
export const EVERY_MS = 5 * 60_000
/** A reading this old is not shown as current: two intervals passed without a new one (sleep, or a read that hangs). */
export const STALE_MS = 2 * EVERY_MS

const READING = /^(\S+) weekly=(\d+) window=\d+ ceiling=\d+ step=([0-4]) (\S+) window_step=([0-2])$/
const NO_READING = /^(\S+) (unknown|unmetered) \(/
const NO_METER = /^budget-state: no metered budget/
const WINDOW = ['', ' · window: no new work', ' · window: push now']
const TONES = ['neutral', 'warning', 'danger'] as const

export const clock = (at: number): string => new Date(at).toTimeString().slice(0, 5)
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
/** For the status bar item, which stays up when the worker is gone: a time alone would read as today's. */
export const when = (at: number): string => `${new Date(at).getDate()} ${MONTHS[new Date(at).getMonth()]} ${clock(at)}`

export function budgetItem(project: string, lines: string[], readAt: number): PluginStatusBarUpdate {
  let worst = lines.length ? 0 : 1
  const parts = lines.map((line) => {
    const m = READING.exec(line)
    if (m) {
      const [, budget, weekly, step, name, window] = m as unknown as string[]
      worst = Math.max(worst, Number(step) >= 3 ? 2 : Number(step) ? 1 : 0, Number(window))
      return `${budget} ${weekly}% · step ${step}${step === '0' ? '' : ` ${name}`}${WINDOW[Number(window)]}`
    }
    if (NO_METER.test(line)) return 'no budget steps'
    const none = NO_READING.exec(line)
    if (none?.[2] === 'unmetered') return `${none[1]} unmetered`
    worst = Math.max(worst, 1)
    return none ? `${none[1]} unknown` : 'budget unknown'
  })
  const text = `${project} · ${parts.join('; ') || 'budget unknown'} · ${when(readAt)}`
  const tooltip = [...lines, `Read at ${when(readAt)} for ${project}; read again every ${EVERY_MS / 60_000} min.`].join('\n')
  return { id: BUDGET_ITEM, text, tone: TONES[worst]!, tooltip: tooltip.slice(0, 1000), visible: true }
}
