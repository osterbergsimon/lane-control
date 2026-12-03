// The only code that touches the machine: looks for programs and runs them by their path, never through a shell.
// It writes nothing. Everything else gets a `System`, so tests use a fake one.
import { execFile } from 'node:child_process'
import { accessSync, constants, statSync } from 'node:fs'
import { homedir } from 'node:os'

export type Env = Record<string, string | undefined>
/** `code` is null when the program did not run to an end of its own. */
export type Ran = { code: number | null; stdout: string; stderr: string }

export type System = {
  env: Env
  home: string
  isDir(path: string): boolean
  isExecutable(path: string): boolean
  /** `timeoutMs` 0: no time limit. */
  run(file: string, args: string[], options: { env: Env; timeoutMs: number }): Promise<Ran>
}

const MOST_OUTPUT = 32 * 1024 * 1024

function stat(path: string) {
  try {
    return statSync(path)
  } catch {
    return null
  }
}

export function realSystem(env: Env = process.env, home: string = homedir()): System {
  return {
    env,
    home,
    isDir: (path) => stat(path)?.isDirectory() === true,
    isExecutable: (path) => {
      if (stat(path)?.isFile() !== true) return false
      try {
        accessSync(path, constants.X_OK)
        return true
      } catch {
        return false
      }
    },
    run: (file, args, options) =>
      new Promise((resolve) => {
        const done = (error: (Error & { code?: unknown; killed?: boolean }) | null, stdout: string, stderr: string) => {
          if (!error) return resolve({ code: 0, stdout, stderr })
          if (typeof error.code === 'number') return resolve({ code: error.code, stdout, stderr })
          const why = error.killed ? `no answer in ${Math.round(options.timeoutMs / 1000)}s` : error.message
          resolve({ code: null, stdout, stderr: `${stderr}${why}\n` })
        }
        try {
          const child = execFile(file, args, { env: options.env as NodeJS.ProcessEnv, timeout: options.timeoutMs, killSignal: 'SIGKILL', maxBuffer: MOST_OUTPUT, encoding: 'utf8' }, done)
          child.stdin?.end() // nothing here ever answers a question
        } catch (error) {
          done(error as Error, '', '')
        }
      })
  }
}
