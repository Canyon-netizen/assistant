import { spawn, type ChildProcess } from 'node:child_process'
import { existsSync, readFileSync } from 'node:fs'
import http from 'node:http'
import path from 'node:path'
import {
  buildCleanBackendEnv,
  resolveAssistantDataDir,
  resolveAssistantRepo,
  resolveBundledBackendBinary,
} from './mcp-bridge.ts'
import { validateLoopbackBackendUrl } from './proxy.ts'
import type { NexusBackendSupervisorStatus } from './shared.ts'

export const DEFAULT_BACKEND_URL = 'http://127.0.0.1:7860'
export { buildCleanBackendEnv }

function readConfiguredServerPort(dataDir: string): number | undefined {
  const configPath = path.join(dataDir, 'config.json')
  if (!existsSync(configPath)) return undefined
  try {
    const raw = JSON.parse(readFileSync(configPath, 'utf8')) as { general?: { server_port?: unknown } }
    const port = raw?.general?.server_port
    if (typeof port === 'number' && Number.isInteger(port) && port >= 1 && port <= 65535) {
      return port
    }
  } catch {
    // ignore malformed config.json
  }
  return undefined
}

/**
 * Resolve the effective loopback backend URL:
 * 1. Explicit `NEXUS_BACKEND_URL` env or non-default `config.backendUrl`
 * 2. `APP_PORT` env
 * 3. `general.server_port` from `<dataDir>/config.json`
 * 4. Default `http://127.0.0.1:7860`
 */
export function resolveEffectiveBackendUrl(
  configuredUrl: string,
  assistantDir: string,
  env: NodeJS.ProcessEnv = process.env,
): URL {
  const envUrl = env.NEXUS_BACKEND_URL?.trim()
  if (envUrl) return validateLoopbackBackendUrl(envUrl)
  if (configuredUrl && configuredUrl !== DEFAULT_BACKEND_URL) {
    return validateLoopbackBackendUrl(configuredUrl)
  }

  const envPortRaw = env.APP_PORT?.trim()
  if (envPortRaw) {
    const envPort = Number(envPortRaw)
    if (Number.isInteger(envPort) && envPort >= 1 && envPort <= 65535) {
      return validateLoopbackBackendUrl(`http://127.0.0.1:${String(envPort)}`)
    }
  }

  const dataDir = env.ASSISTANT_DATA_DIR?.trim()
    ? path.resolve(env.ASSISTANT_DATA_DIR.trim())
    : resolveAssistantDataDir(assistantDir || process.cwd())
  const savedPort = readConfiguredServerPort(dataDir)
  if (savedPort !== undefined) {
    return validateLoopbackBackendUrl(`http://127.0.0.1:${String(savedPort)}`)
  }
  return validateLoopbackBackendUrl(DEFAULT_BACKEND_URL)
}

type BackendProbe = 'nexus' | 'occupied' | 'vacant' | 'unavailable'

/** Identify the backend using its side-effect-free loopback root route. */
export function probeNexusBackend(backendUrl: URL, timeoutMs = 2000): Promise<BackendProbe> {
  return new Promise((resolve) => {
    const port = backendUrl.port ? Number(backendUrl.port) : 80
    const hostname = backendUrl.hostname.replace(/^\[|\]$/g, '')
    const req = http.request(
      { hostname, port, path: '/', method: 'GET', signal: AbortSignal.timeout(timeoutMs) },
      (res) => {
        if (res.statusCode !== 200) {
          res.resume()
          resolve('occupied')
          return
        }
        let body = ''
        res.setEncoding('utf8')
        res.on('data', (chunk: string) => {
          body += chunk
          if (body.length > 16_384) {
            resolve('occupied')
            req.destroy()
          }
        })
        res.on('error', () => resolve('unavailable'))
        res.on('end', () => {
          try {
            const data = JSON.parse(body) as { service?: string; mode?: string } | null
            resolve(data?.service === 'Nexus Research API' && data.mode === 'api-only' ? 'nexus' : 'occupied')
          } catch {
            resolve('occupied')
          }
        })
      },
    )
    req.on('error', (error: NodeJS.ErrnoException) => resolve(error.code === 'ECONNREFUSED' ? 'vacant' : 'unavailable'))
    req.end()
  })
}

export interface BackendLaunchSpec {
  readonly command: string
  readonly args: readonly string[]
  readonly cwd: string
  readonly dataDir: string
  readonly pythonPath?: string
}

export function resolveBackendLaunchSpec(
  configuredDir: string,
  port: number,
): BackendLaunchSpec | undefined {
  const bundled = resolveBundledBackendBinary()
  if (bundled) {
    const bundleDir = path.dirname(bundled)
    return {
      command: bundled,
      args: ['--backend-only', '--port', String(port)],
      cwd: bundleDir,
      dataDir: resolveAssistantDataDir(bundleDir),
    }
  }

  const repo = resolveAssistantRepo(configuredDir)
  if (repo && existsSync(path.join(repo.assistantDir, 'app', 'backend', 'server.py'))) {
    return {
      command: repo.pythonBin,
      args: ['-m', 'app.backend.server', '--port', String(port)],
      cwd: repo.assistantDir,
      dataDir: repo.dataDir,
      pythonPath: repo.assistantDir,
    }
  }

  return undefined
}

/**
 * Supervises the local 7860 Python research backend:
 * - Reuses an already-running backend without taking ownership or killing it.
 * - Auto-spawns the backend with a sanitized host environment when offline.
 * - Terminates ONLY the child process it spawned on dispose().
 */
export class NexusBackendSupervisor {
  private child: ChildProcess | undefined
  private status: NexusBackendSupervisorStatus
  private disposed = false
  private operation: Promise<NexusBackendSupervisorStatus> | undefined
  private retryTimer: ReturnType<typeof setTimeout> | undefined
  private recoveryAttempt = 0

  constructor(
    readonly backendUrl: URL,
    private readonly configuredDir: string,
    private readonly autoStart: boolean,
  ) {
    this.status = {
      mode: autoStart ? 'offline' : 'disabled',
      managedBySupervisor: false,
      detail: autoStart ? undefined : 'auto-start disabled (NEXUS_BACKEND_AUTOSTART=0)',
    }
  }

  getStatus(): NexusBackendSupervisorStatus {
    return this.status
  }

  /** Reuse a healthy backend or start one if the configured port is free. */
  ensureStarted(timeoutMs = 25_000): Promise<NexusBackendSupervisorStatus> {
    return this.runOperation(() => this.startOnce(timeoutMs))
  }

  /** Restart the owned process, or reuse any healthy externally managed process. */
  restart(): Promise<NexusBackendSupervisorStatus> {
    return this.runOperation(async () => {
      this.clearRetry()
      this.recoveryAttempt = 0
      const child = this.child
      this.child = undefined
      if (child !== undefined) await this.killChild(child)
      return this.startOnce(25_000)
    })
  }

  private runOperation(action: () => Promise<NexusBackendSupervisorStatus>): Promise<NexusBackendSupervisorStatus> {
    if (this.operation !== undefined) return this.operation
    const operation = action().catch((error: Error) => {
      if (!this.disposed) {
        this.status = { mode: 'offline', managedBySupervisor: false, detail: error.name }
      }
      return this.status
    }).finally(() => { this.operation = undefined })
    this.operation = operation
    return operation
  }

  private async startOnce(timeoutMs: number): Promise<NexusBackendSupervisorStatus> {
    if (this.disposed) return this.status

    const probe = await probeNexusBackend(this.backendUrl)
    if (this.disposed) return this.status
    if (probe === 'nexus') {
      if (this.child && this.child.exitCode === null && this.child.signalCode === null) {
        this.status = { mode: 'spawned', managedBySupervisor: true, pid: this.child.pid }
      } else {
        this.status = { mode: 'reused', managedBySupervisor: false }
      }
      return this.status
    }

    if (probe === 'occupied' || probe === 'unavailable') {
      this.status = { mode: 'occupied', managedBySupervisor: false }
      return this.status
    }

    if (!this.autoStart) {
      this.status = {
        mode: 'disabled',
        managedBySupervisor: false,
        detail: 'auto-start disabled (NEXUS_BACKEND_AUTOSTART=0)',
      }
      return this.status
    }

    const port = this.backendUrl.port ? Number(this.backendUrl.port) : 7860
    const spec = resolveBackendLaunchSpec(this.configuredDir, port)
    if (!spec) {
      this.status = {
        mode: 'offline',
        managedBySupervisor: false,
        detail: 'assistant backend entrypoint not found',
      }
      return this.status
    }

    const cleanEnv = buildCleanBackendEnv(process.env, {
      ASSISTANT_DATA_DIR: spec.dataDir,
      APP_PORT: String(port),
      ...(spec.pythonPath ? { PYTHONPATH: spec.pythonPath } : {}),
    })

    const child = spawn(spec.command, [...spec.args], {
      cwd: spec.cwd,
      env: cleanEnv,
      windowsHide: true,
      stdio: ['ignore', 'pipe', 'pipe'],
    })
    this.child = child
    this.status = { mode: 'recovering', managedBySupervisor: true, pid: child.pid }

    let exited = false
    let readySince: number | undefined
    const stderrTail: string[] = []
    child.stderr?.on('data', (chunk: Buffer) => {
      for (const line of chunk.toString('utf8').split(/\r?\n/)) {
        const trimmed = line.trim()
        if (trimmed) {
          stderrTail.push(trimmed)
          if (stderrTail.length > 6) stderrTail.shift()
        }
      }
    })
    child.stdout?.on('data', () => undefined)
    child.on('exit', (code, sig) => {
      exited = true
      if (!this.disposed && this.child === child) {
        this.child = undefined
        this.status = {
          mode: 'offline',
          managedBySupervisor: false,
          detail: `backend exited (${String(code ?? sig ?? 'unknown')})${stderrTail.length ? `: ${stderrTail.slice(-2).join(' | ')}` : ''}`,
        }
        if (readySince !== undefined) {
          if (Date.now() - readySince >= 60_000) this.recoveryAttempt = 0
          this.scheduleRecovery()
        }
      }
    })
    child.on('error', (err) => {
      exited = true
      if (!this.disposed && this.child === child) {
        this.child = undefined
        this.status = {
          mode: 'offline',
          managedBySupervisor: false,
          detail: `failed to spawn backend: ${err.message}`,
        }
      }
    })

    const deadline = Date.now() + timeoutMs
    while (!this.disposed && !exited && Date.now() < deadline) {
      const startupProbe = await probeNexusBackend(this.backendUrl, 1500)
      if (this.disposed || this.child !== child || exited) return this.status
      if (startupProbe === 'nexus') {
        readySince = Date.now()
        this.status = { mode: 'spawned', managedBySupervisor: true, pid: child.pid }
        return this.status
      }
      if (startupProbe === 'occupied') {
        this.child = undefined
        await this.killChild(child)
        this.status = { mode: 'occupied', managedBySupervisor: false }
        return this.status
      }
      await new Promise<void>(resolve => setTimeout(resolve, 250))
    }

    if (!this.disposed && this.child === child) {
      await this.killChild(child)
      this.child = undefined
      this.status = {
        mode: 'offline',
        managedBySupervisor: false,
        detail: stderrTail.length ? stderrTail.slice(-2).join(' | ') : `backend did not become healthy within ${String(timeoutMs)}ms`,
      }
    }
    return this.status
  }

  private clearRetry(): void {
    clearTimeout(this.retryTimer)
    this.retryTimer = undefined
  }

  private scheduleRecovery(): void {
    if (this.disposed || !this.autoStart || this.retryTimer !== undefined || this.recoveryAttempt >= 3) return
    const delay = 1000 * 2 ** this.recoveryAttempt
    this.recoveryAttempt += 1
    this.status = { mode: 'recovering', managedBySupervisor: false }
    this.retryTimer = setTimeout(() => {
      this.retryTimer = undefined
      void this.ensureStarted().then(status => {
        if (status.mode === 'offline') this.scheduleRecovery()
      })
    }, delay)
    this.retryTimer.unref()
  }

  async dispose(): Promise<void> {
    this.disposed = true
    this.clearRetry()
    const child = this.child
    this.child = undefined
    if (child !== undefined) {
      await this.killChild(child)
    }
  }

  private killChild(child: ChildProcess): Promise<void> {
    if (child.exitCode !== null || child.signalCode !== null) return Promise.resolve()
    return new Promise((resolve) => {
      let settled = false
      let forceTimer: ReturnType<typeof setTimeout> | undefined
      const finish = (): void => {
        if (settled) return
        settled = true
        clearTimeout(forceTimer)
        child.removeListener('exit', finish)
        resolve()
      }
      child.once('exit', finish)
      try { child.kill('SIGTERM') } catch { finish(); return }
      if (settled) return
      forceTimer = setTimeout(() => {
        if (child.exitCode === null && child.signalCode === null) {
          try { child.kill('SIGKILL') } catch { /* ignore */ }
        }
        finish()
      }, 3000)
    })
  }
}
