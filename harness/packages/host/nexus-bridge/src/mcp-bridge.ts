import { spawn, type ChildProcess } from 'node:child_process'
import { randomBytes } from 'node:crypto'
import { accessSync, constants, existsSync } from 'node:fs'
import net from 'node:net'
import os from 'node:os'
import path from 'node:path'
import type McpServerManager from '@deepseek-ai/dsh-mcp-manager'
import {
  NEXUS_MCP_KNOWN_TOOLS,
  type NexusMcpState,
  type NexusMcpStatus,
} from './shared.ts'

export const NEXUS_MCP_SERVER_NAME = 'nexus_research'

const STRIPPED_PROXY_ENV_KEYS = new Set([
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
 * Build a clean host environment for spawned Python / Nexus backend & MCP processes,
 * stripping sandbox proxy/cert variables and enforcing loopback NO_PROXY.
 */
export function buildCleanBackendEnv(
  baseEnv: NodeJS.ProcessEnv = process.env,
  extra: Record<string, string | undefined> = {},
): NodeJS.ProcessEnv {
  const clean: NodeJS.ProcessEnv = {}
  for (const [key, value] of Object.entries(baseEnv)) {
    if (STRIPPED_PROXY_ENV_KEYS.has(key) || value === undefined) continue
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

/**
 * Locate the bundled frozen Nexus backend executable (`Resources/nexus-backend/Nexus(.exe)`)
 * when running inside a packaged Electron Desktop app.
 */
export function resolveBundledBackendBinary(
  env: NodeJS.ProcessEnv = process.env,
  execPath: string = process.execPath,
): string | undefined {
  const binName = process.platform === 'win32' ? 'Nexus.exe' : 'Nexus'
  const candidates: string[] = []
  const envResources = env.NEXUS_RESOURCES_PATH?.trim()
  if (envResources) {
    candidates.push(path.join(envResources, 'nexus-backend', binName))
  }
  const resourcesPath = (process as { resourcesPath?: string }).resourcesPath
  if (resourcesPath) {
    candidates.push(path.join(resourcesPath, 'nexus-backend', binName))
  }
  const execDir = path.dirname(execPath)
  if (process.platform === 'darwin') {
    candidates.push(path.resolve(execDir, '..', 'Resources', 'nexus-backend', binName))
    candidates.push('/Applications/Nexus.app/Contents/Resources/nexus-backend/Nexus')
  } else if (process.platform === 'win32') {
    candidates.push(path.resolve(execDir, 'resources', 'nexus-backend', binName))
  } else {
    candidates.push(path.resolve(execDir, 'resources', 'nexus-backend', binName))
  }

  for (const candidate of candidates) {
    if (isExecutable(candidate)) return candidate
  }
  return undefined
}

export type AssistantEnvironment =
  | {
    readonly ok: true
    readonly assistantDir: string
    readonly dataDir: string
    readonly pythonBin: string
    readonly bundledBinary: boolean
    readonly papersDb: string
    readonly stateDb: string
  }
  | { readonly ok: false; readonly reason: string }

function defaultResearchAssistantDataDir(): string {
  if (process.platform === 'darwin') {
    return path.join(os.homedir(), 'Library', 'Application Support', 'ResearchAssistant')
  }
  if (process.platform === 'win32') {
    const base = process.env.APPDATA || path.join(os.homedir(), 'AppData', 'Roaming')
    return path.join(base, 'ResearchAssistant')
  }
  const base = process.env.XDG_DATA_HOME || path.join(os.homedir(), '.local', 'share')
  return path.join(base, 'ResearchAssistant')
}

/**
 * Resolve the active ResearchAssistant data directory, matching `assistant/core/paths.py`:
 * 1. Explicit `ASSISTANT_DATA_DIR` env override
 * 2. Platform user data dir (`~/Library/Application Support/ResearchAssistant` on macOS) if populated
 * 3. Fallback `<assistantDir>/memory_store`
 */
export function resolveAssistantDataDir(assistantDir: string): string {
  const envDataDir = process.env.ASSISTANT_DATA_DIR?.trim()
  if (envDataDir) return path.resolve(envDataDir)

  const userDataDir = defaultResearchAssistantDataDir()
  if (
    existsSync(path.join(userDataDir, 'papers.db')) ||
    existsSync(path.join(userDataDir, 'im_bot_config.json')) ||
    existsSync(path.join(userDataDir, 'research_projects.db'))
  ) {
    return userDataDir
  }
  return path.join(assistantDir, 'memory_store')
}

function isExecutable(filePath: string): boolean {
  try {
    accessSync(filePath, constants.X_OK)
    return true
  } catch {
    return false
  }
}

export interface AssistantRepoLocation {
  readonly assistantDir: string
  readonly dataDir: string
  readonly pythonBin: string
}

function resolvePythonBin(dir: string): string {
  const envPython = process.env.NEXUS_PYTHON_BIN?.trim()
  if (envPython && isExecutable(envPython)) return envPython
  const venvPython = path.join(dir, '.venv', 'bin', 'python')
  const winPython = path.join(dir, '.venv', 'Scripts', 'python.exe')
  if (isExecutable(venvPython)) return venvPython
  if (existsSync(winPython)) return winPython
  return 'python3'
}

/**
 * Locate the `assistant` repository root (monorepo parent root first, then legacy
 * sibling paths), its Python virtualenv, and active data directory.
 */
export function resolveAssistantRepo(configuredDir?: string): AssistantRepoLocation | undefined {
  const candidates: string[] = []
  if (configuredDir && configuredDir.trim().length > 0) candidates.push(path.resolve(configuredDir.trim()))
  const envDir = process.env.NEXUS_ASSISTANT_DIR?.trim()
  if (envDir) candidates.push(path.resolve(envDir))
  // Monorepo parent root (<assistant>/harness/packages/host/nexus-bridge/src -> <assistant>)
  candidates.push(path.resolve(import.meta.dirname, '../../../../..'))
  candidates.push(path.resolve(process.cwd()))
  candidates.push(path.resolve(process.cwd(), '..'))
  // Legacy sibling layout fallbacks
  candidates.push(path.resolve(process.cwd(), '../assistant'))
  candidates.push(path.resolve(import.meta.dirname, '../../../../../../assistant'))

  const seen = new Set<string>()
  for (const dir of candidates) {
    const resolved = path.resolve(dir)
    if (seen.has(resolved)) continue
    seen.add(resolved)
    const hasServer = existsSync(path.join(resolved, 'app', 'backend', 'server.py'))
    const hasMcp = existsSync(path.join(resolved, 'mcp_server', 'server.py'))
    if (!hasServer && !hasMcp) continue
    return {
      assistantDir: resolved,
      dataDir: resolveAssistantDataDir(resolved),
      pythonBin: resolvePythonBin(resolved),
    }
  }
  return undefined
}

function resolvePapersDb(assistantDir: string, dataDir: string): string {
  const override = process.env.PAPERS_DB
  if (!override) return path.join(dataDir, 'papers.db')
  const expanded = override.startsWith('~/') ? path.join(os.homedir(), override.slice(2)) : override
  return path.resolve(assistantDir, expanded)
}

/** Locate the Nexus backend and the active paper and state databases. */
export function resolveAssistantEnvironment(configuredDir?: string): AssistantEnvironment {
  const bundled = resolveBundledBackendBinary()
  if (bundled) {
    const bundleDir = path.dirname(bundled)
    const dataDir = resolveAssistantDataDir(bundleDir)
    const papersDb = resolvePapersDb(bundleDir, dataDir)
    if (existsSync(papersDb)) {
      return {
        ok: true,
        assistantDir: bundleDir,
        dataDir,
        pythonBin: bundled,
        bundledBinary: true,
        papersDb,
        stateDb: path.join(dataDir, 'assistant_state.db'),
      }
    }
    return { ok: false, reason: 'Active Nexus paper database not found' }
  }

  const candidates: string[] = []
  if (configuredDir && configuredDir.trim().length > 0) candidates.push(path.resolve(configuredDir.trim()))
  const envDir = process.env.NEXUS_ASSISTANT_DIR?.trim()
  if (envDir) candidates.push(path.resolve(envDir))
  const repo = resolveAssistantRepo(configuredDir)
  if (repo) candidates.push(repo.assistantDir)
  candidates.push(path.resolve(import.meta.dirname, '../../../../..'))
  candidates.push(path.resolve(process.cwd()))
  candidates.push(path.resolve(process.cwd(), '..'))
  candidates.push(path.resolve(process.cwd(), '../assistant'))
  candidates.push(path.resolve(import.meta.dirname, '../../../../../../assistant'))

  const seen = new Set<string>()
  for (const rawDir of candidates) {
    const dir = path.resolve(rawDir)
    if (seen.has(dir)) continue
    seen.add(dir)
    const serverPy = path.join(dir, 'mcp_server', 'server.py')
    if (!existsSync(serverPy)) continue
    const dataDir = resolveAssistantDataDir(dir)
    const papersDb = resolvePapersDb(dir, dataDir)
    if (!existsSync(papersDb)) return { ok: false, reason: 'Active Nexus paper database not found' }
    return {
      ok: true,
      assistantDir: dir,
      dataDir,
      pythonBin: resolvePythonBin(dir),
      bundledBinary: false,
      papersDb,
      stateDb: path.join(dataDir, 'assistant_state.db'),
    }
  }
  return {
    ok: false,
    reason: 'assistant/mcp_server/server.py or memory_store/papers.db not found (set NEXUS_ASSISTANT_DIR if located elsewhere)',
  }
}

function allocateLoopbackPort(): Promise<number> {
  return new Promise((resolve, reject) => {
    const server = net.createServer()
    server.unref()
    server.on('error', reject)
    server.listen(0, '127.0.0.1', () => {
      const addr = server.address()
      if (addr === null || typeof addr === 'string') {
        server.close(() => reject(new Error('nexus-bridge: failed to allocate loopback port')))
        return
      }
      const { port } = addr
      server.close((err) => {
        if (err) reject(err)
        else resolve(port)
      })
    })
  })
}

function tryConnectLoopback(port: number): Promise<boolean> {
  return new Promise((resolve) => {
    const socket = net.createConnection({ host: '127.0.0.1', port })
    const done = (ok: boolean): void => {
      socket.removeAllListeners()
      socket.destroy()
      resolve(ok)
    }
    socket.setTimeout(300)
    socket.on('connect', () => done(true))
    socket.on('timeout', () => done(false))
    socket.on('error', () => done(false))
  })
}

async function waitForLoopbackTcp(
  port: number,
  timeoutMs: number,
  signal: AbortSignal,
  hasExited: () => boolean,
): Promise<boolean> {
  const deadline = Date.now() + timeoutMs
  while (!signal.aborted && !hasExited() && Date.now() < deadline) {
    if (await tryConnectLoopback(port)) return true
    await new Promise<void>(resolve => setTimeout(resolve, 150))
  }
  return false
}

/**
 * Owns the lifecycle of the local `assistant` Streamable HTTP MCP subprocess and
 * its registration inside DSH's `ctx.mcpManager`. Keeps an ephemeral Bearer token
 * strictly in memory and tears down cleanly when the plugin unloads.
 */
export class NexusMcpBridge {
  private child: ChildProcess | undefined
  private unregister: (() => void) | undefined
  private port: number | undefined
  private assistantDir: string | undefined
  private lastError: string | undefined
  private unavailableReason: string | undefined
  private starting = false
  private disposed = false
  private abortController = new AbortController()

  constructor(
    private readonly mcpManager: McpServerManager | undefined,
    private readonly configuredDir: string,
    private readonly autoStart: boolean,
  ) {}

  /** Start the managed MCP server if enabled and assistant workspace is present. */
  async start(): Promise<void> {
    if (this.disposed) return
    if (!this.autoStart) {
      this.unavailableReason = 'auto-start disabled (NEXUS_MCP_AUTOSTART=0)'
      return
    }
    if (this.mcpManager === undefined) {
      this.unavailableReason = 'mcpManager service not mounted'
      return
    }
    const resolved = resolveAssistantEnvironment(this.configuredDir)
    if (!resolved.ok) {
      this.unavailableReason = resolved.reason
      return
    }
    this.unavailableReason = undefined
    this.lastError = undefined
    this.assistantDir = resolved.assistantDir
    this.starting = true
    this.abortController.abort()
    this.abortController = new AbortController()
    const { signal } = this.abortController

    try {
      const port = await allocateLoopbackPort()
      if (this.disposed || signal.aborted) return
      const token = randomBytes(32).toString('hex')
      this.port = port

      const spawnArgs = resolved.bundledBinary
        ? [
            '--mcp-server',
            '--host', '127.0.0.1',
            '--port', String(port),
            '--papers-db', resolved.papersDb,
            '--state-db', resolved.stateDb,
          ]
        : [
            '-m', 'mcp_server.server',
            '--host', '127.0.0.1',
            '--port', String(port),
            '--papers-db', resolved.papersDb,
            '--state-db', resolved.stateDb,
          ]
      const child = spawn(
        resolved.pythonBin,
        spawnArgs,
        {
          cwd: resolved.assistantDir,
          env: buildCleanBackendEnv(process.env, {
            ASSISTANT_DATA_DIR: resolved.dataDir,
            RA_MCP_TOKEN: token,
            ...(resolved.bundledBinary ? {} : { PYTHONPATH: resolved.assistantDir }),
          }),
          stdio: ['ignore', 'pipe', 'pipe'],
          windowsHide: true,
        },
      )
      this.child = child

      let exited = false
      const stderrLines: string[] = []
      const recordStderr = (chunk: Buffer): void => {
        const text = chunk.toString('utf8').replaceAll(token, '[REDACTED]')
        for (const line of text.split(/\r?\n/)) {
          const trimmed = line.trim()
          if (trimmed.length > 0) {
            stderrLines.push(trimmed)
            if (stderrLines.length > 8) stderrLines.shift()
          }
        }
      }
      child.stderr?.on('data', recordStderr)
      child.stdout?.on('data', () => undefined)
      child.on('exit', (code, sig) => {
        exited = true
        if (!this.disposed && this.child === child) {
          const tail = stderrLines.slice(-2).join(' | ')
          this.lastError = `mcp_server exited (${String(code ?? sig ?? 'unknown')})${tail ? `: ${tail}` : ''}`
        }
      })
      child.on('error', (err) => {
        exited = true
        if (!this.disposed && this.child === child) {
          this.lastError = `failed to spawn python mcp_server: ${err.message}`
        }
      })

      const ready = await waitForLoopbackTcp(port, 12_000, signal, () => exited)
      if (this.disposed || signal.aborted) {
        this.killChild(child)
        return
      }
      if (!ready) {
        const tail = stderrLines.slice(-2).join(' | ')
        this.lastError = this.lastError ?? `mcp_server did not bind 127.0.0.1:${String(port)} within 12s${tail ? `: ${tail}` : ''}`
        this.killChild(child)
        return
      }

      this.unregister = this.mcpManager.register(NEXUS_MCP_SERVER_NAME, {
        transport: 'streamable-http',
        url: `http://127.0.0.1:${String(port)}/mcp`,
        headers: { Authorization: `Bearer ${token}` },
        toolLoading: 'eager',
      })
    } catch (error) {
      this.lastError = error instanceof Error ? error.message : String(error)
    } finally {
      this.starting = false
    }
  }

  /** Stop any running MCP subprocess and registration, then start fresh. */
  async reconnect(): Promise<NexusMcpStatus> {
    await this.stopRuntime()
    await this.start()
    return this.getStatus()
  }

  /** Read the current observable status without exposing credentials. */
  getStatus(): NexusMcpStatus {
    const base = {
      serverName: NEXUS_MCP_SERVER_NAME,
      assistantDir: this.assistantDir,
      port: this.port,
    }
    if (!this.autoStart) {
      return { ...base, state: 'disabled', toolsCount: 0, toolNames: [], detail: this.unavailableReason }
    }
    if (this.unavailableReason !== undefined) {
      return { ...base, state: 'unavailable', toolsCount: 0, toolNames: [], detail: this.unavailableReason }
    }
    if (this.starting) {
      return { ...base, state: 'connecting', toolsCount: 0, toolNames: [], detail: 'starting local MCP server' }
    }
    const view = this.mcpManager?.list().find(item => item.name === NEXUS_MCP_SERVER_NAME)
    if (view === undefined) {
      return {
        ...base,
        state: this.lastError ? 'failed' : 'unavailable',
        toolsCount: 0,
        toolNames: [],
        detail: this.lastError ?? 'not registered',
      }
    }
    const { status } = view
    let state: NexusMcpState = 'failed'
    let toolsCount = 0
    let toolNames: readonly string[] = []
    let detail = this.lastError

    switch (status.state) {
      case 'connected':
        state = 'connected'
        toolsCount = status.toolCount
        toolNames = NEXUS_MCP_KNOWN_TOOLS
        detail = undefined
        break
      case 'connecting':
        state = 'connecting'
        break
      case 'reconnecting':
        state = 'reconnecting'
        detail = status.lastError
        break
      case 'disabled':
        state = 'disabled'
        break
      case 'failed':
        state = 'failed'
        detail = 'lastError' in status ? status.lastError : status.reason
        break
      default:
        state = 'failed'
        break
    }
    return { ...base, state, toolsCount, toolNames, detail }
  }

  /** Permanently dispose the bridge and terminate any spawned subprocess. */
  async dispose(): Promise<void> {
    this.disposed = true
    await this.stopRuntime()
  }

  private async stopRuntime(): Promise<void> {
    this.abortController.abort()
    const unreg = this.unregister
    this.unregister = undefined
    if (unreg !== undefined) {
      try { unreg() } catch { /* ignore teardown race */ }
    }
    const child = this.child
    this.child = undefined
    if (child !== undefined) await this.killChild(child)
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
      }, 2000)
    })
  }
}
