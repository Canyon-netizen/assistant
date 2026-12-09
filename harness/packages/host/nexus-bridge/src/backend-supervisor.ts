import { spawn, type ChildProcess } from 'node:child_process'
import { accessSync, constants, existsSync, readFileSync } from 'node:fs'
import http from 'node:http'
import os from 'node:os'
import path from 'node:path'
import { resolveAssistantDataDir, resolveAssistantRepo } from './mcp-bridge.ts'
import { validateLoopbackBackendUrl } from './proxy.ts'
import type { NexusBackendSupervisorStatus } from './shared.ts'

export const DEFAULT_BACKEND_URL = 'http://127.0.0.1:7860'

const STRIPPED_ENV_KEYS = new Set([
  'HTTP_PROXY',
  'HTTPS_PROXY',
  'http_proxy',
  'https_proxy',
  'ALL_PROXY',
  'all_proxy',
  'NODE_EXTRA_CA_CERTS',
  'SSL_CERT_FILE',
  'REQUESTS_CA_BUNDLE',
])

/**
 * Build a clean host environment for spawned Python / Nexus backend processes,
 * stripping sandbox proxy/cert variables and enforcing loopback NO_PROXY.
 */
export function buildCleanBackendEnv(
  baseEnv: NodeJS.ProcessEnv = process.env,
  extra: Record<string, string | undefined> = {},
): NodeJS.ProcessEnv {
  const clean: NodeJS.ProcessEnv = {}
  for (const [key, value] of Object.entries(baseEnv)) {
    if (STRIPPED_ENV_KEYS.has(key) || value === undefined) continue
    clean[key] = value
  }
  for (const [key, value] of Object.entries(extra)) {
    if (value === undefined) continue
    clean[key] = value
  }
  clean.NO_PROXY = '127.0.0.1,localhost,::1'
  clean.no_proxy = '127.0.0.1,localhost,::1'
  return clean
}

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

function probeHealthOnce(backendUrl: URL, timeoutMs = 2000): Promise<boolean> {
  return new Promise((resolve) => {
    const port = backendUrl.port ? Number(backendUrl.port) : 80
    const hostname = backendUrl.hostname.replace(/^\[|\]$/g, '')
    const req = http.request(
      { hostname, port, path: '/api/health', method: 'GET', timeout: timeoutMs },
      (res) => {
        res.resume()
        resolve((res.statusCode ?? 500) >= 200 && (res.statusCode ?? 500) < 300)
      },
    )
    req.on('timeout', () => {
      req.destroy()
      resolve(false)
    })
    req.on('error', () => resolve(false))
    req.end()
  })
}

function isExecutable(filePath: string): boolean {
  try {
    accessSync(filePath, constants.X_OK)
    return true
  } catch {
    return false
  }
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
  const resourcesPath = (process as { resourcesPath?: string }).resourcesPath
  if (resourcesPath) {
    const bundled = path.join(
      resourcesPath,
      'nexus-backend',
      process.platform === 'win32' ? 'Nexus.exe' : 'Nexus',
    )
    if (isExecutable(bundled)) {
      const dataDir = resolveAssistantDataDir(resourcesPath)
      return {
        command: bundled,
        args: ['--backend-only', '--port', String(port)],
        cwd: path.dirname(bundled),
        dataDir,
      }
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

  if (process.platform === 'darwin') {
    const appBin = '/Applications/Nexus.app/Contents/MacOS/Nexus'
    if (isExecutable(appBin)) {
      const dataDir = path.join(os.homedir(), 'Library', 'Application Support', 'ResearchAssistant')
      return {
        command: appBin,
        args: ['--backend-only', '--port', String(port)],
        cwd: path.dirname(appBin),
        dataDir,
      }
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

  async ensureStarted(timeoutMs = 25_000): Promise<NexusBackendSupervisorStatus> {
    if (this.disposed) return this.status

    if (await probeHealthOnce(this.backendUrl, 2000)) {
      if (this.child && this.child.exitCode === null && this.child.signalCode === null) {
        this.status = { mode: 'spawned', managedBySupervisor: true, pid: this.child.pid }
      } else {
        this.status = { mode: 'reused', managedBySupervisor: false }
      }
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
      stdio: ['ignore', 'pipe', 'pipe'],
    })
    this.child = child

    let exited = false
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
      if (await probeHealthOnce(this.backendUrl, 1500)) {
        this.status = { mode: 'spawned', managedBySupervisor: true, pid: child.pid }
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

  async dispose(): Promise<void> {
    this.disposed = true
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
      const finish = (): void => {
        if (settled) return
        settled = true
        clearTimeout(forceTimer)
        resolve()
      }
      child.once('exit', finish)
      try { child.kill('SIGTERM') } catch { finish(); return }
      const forceTimer = setTimeout(() => {
        if (child.exitCode === null && child.signalCode === null) {
          try { child.kill('SIGKILL') } catch { /* ignore */ }
        }
        finish()
      }, 3000)
    })
  }
}
