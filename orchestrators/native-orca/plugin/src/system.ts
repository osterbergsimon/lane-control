// The only code that touches the machine: looks for programs and runs them by their path, their arguments never read
// by a shell. It writes nothing. Everything else gets a `System`, so tests use a fake one.
import { execFile, spawn } from 'node:child_process'
import { accessSync, closeSync, constants, openSync, readSync, realpathSync, statSync } from 'node:fs'
import { homedir } from 'node:os'

export type Env = Record<string, string | undefined>
/** `code` is null when the program did not run to an end of its own. */
export type Ran = { code: number | null; stdout: string; stderr: string }

export type System = {
  env: Env
  home: string
  isDir(path: string): boolean
  isExecutable(path: string): boolean
  exists(path: string): boolean
  /** The file a path leads to, links followed; the path itself when that cannot be told. */
  realPath(path: string): string
  /** The first 64 KiB of a file, '' when it cannot be read. */
  head(path: string): string
  /** `timeoutMs` 0: no time limit. `outlive` (with no time limit): the program runs to its end even when this process
   * is gone; its two outputs then come back as one, in `stdout`. */
  run(file: string, args: string[], options: RunOptions): Promise<Ran>
}

export type RunOptions = { env: Env; timeoutMs: number; outlive?: boolean }

const MOST_OUTPUT = 32 * 1024 * 1024
/** A fixed script: what to run comes as its arguments. The program writes to this shell, never to us, so closing our
 * end (Orca stopping an idle worker) cannot cut it off with a broken pipe. */
const HOLD = 'out=$("$@" 2>&1); code=$?; printf "%s\\n" "$out"; exit "$code"'

function outliving(file: string, args: string[], env: Env): Promise<Ran> {
  return new Promise((resolve) => {
    let stdout = ''
    let stderr = ''
    const failed = (why: string) => resolve({ code: null, stdout, stderr: `${stderr}${why}\n` })
    try {
      // detached: a session of its own, so nothing sent to the worker's process group reaches it
      const child = spawn('/bin/sh', ['-c', HOLD, 'sh', file, ...args], { env: env as NodeJS.ProcessEnv, detached: true, stdio: ['ignore', 'pipe', 'pipe'] })
      child.stdout.setEncoding('utf8').on('data', (text: string) => (stdout = (stdout + text).slice(-MOST_OUTPUT)))
      child.stderr.setEncoding('utf8').on('data', (text: string) => (stderr = (stderr + text).slice(-MOST_OUTPUT)))
      child.on('error', (error) => failed(error.message))
      child.on('close', (code, signal) => (code === null ? failed(`stopped by ${signal}`) : resolve({ code, stdout, stderr })))
    } catch (error) {
      failed((error as Error).message)
    }
  })
}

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
    exists: (path) => stat(path) !== null,
    realPath: (path) => {
      try {
        return realpathSync(path)
      } catch {
        return path
      }
    },
    head: (path) => {
      try {
        const file = openSync(path, 'r')
        try {
          const bytes = Buffer.alloc(65536)
          return bytes.toString('utf8', 0, readSync(file, bytes, 0, bytes.length, 0))
        } finally {
          closeSync(file)
        }
      } catch {
        return ''
      }
    },
    run: (file, args, options) =>
      options.outlive ? outliving(file, args, options.env) : new Promise((resolve) => {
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
