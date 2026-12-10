/**
 * Host half of the Nexus Research Bridge:
 * 1. Exposes owner-only, SSRF-safe loopback HTTP routes on `ctx.webServer`
 *    (`/nexus/status`, `/nexus/api/*`, `/nexus/mcp/reconnect`) proxying
 *    allowlisted endpoints to the local `assistant` FastAPI server (`127.0.0.1:7860`).
 * 2. Spawns and registers the local `assistant` Streamable HTTP MCP server
 *    (`nexus_research`) into `ctx.mcpManager` when `mcpManager` is mounted.
 */

import type { IncomingMessage, ServerResponse } from 'node:http'
import type { Context } from '@deepseek-ai/cordis'
import type {} from '@deepseek-ai/dsh-host-webserver'
import type McpServerManager from '@deepseek-ai/dsh-mcp-manager'
import type {} from '@nexus/dsh-llm-cli'
import z from '@deepseek-ai/schemastery'
import {
  DEFAULT_BACKEND_URL,
  NexusBackendSupervisor,
  probeNexusBackend,
  resolveEffectiveBackendUrl,
} from './backend-supervisor.ts'
import { NexusMcpBridge } from './mcp-bridge.ts'
import {
  forwardLoopbackRequest,
  NexusBackendOfflineError,
  NexusBackendTimeoutError,
  resolveAllowedBackendPath,
  type ProxyHttpMethod,
} from './proxy.ts'
import {
  NEXUS_API_PREFIX_PATH,
  NEXUS_BACKEND_RESTART_PATH,
  NEXUS_MCP_RECONNECT_PATH,
  NEXUS_PAPERS_TRANSLATE_PATH,
  NEXUS_PAPERS_ZH_CACHE_PATH,
  NEXUS_STATUS_PATH,
  type NexusBackendHealth,
  type NexusBridgeStatus,
  type NexusPaperStatsResponse,
  type NexusPaperTranslateItem,
} from './shared.ts'
import {
  readZhCacheEntries,
  translatePapersToZh,
  type HostLlmLike,
  type ZhTranslateRoute,
} from './zh-cache.ts'

export * from './shared.ts'
export { validateLoopbackBackendUrl, resolveAllowedBackendPath, forwardLoopbackRequest, NexusBackendOfflineError } from './proxy.ts'
export {
  buildCleanBackendEnv,
  DEFAULT_BACKEND_URL,
  NexusBackendSupervisor,
  resolveBackendLaunchSpec,
  resolveEffectiveBackendUrl,
  type BackendLaunchSpec,
} from './backend-supervisor.ts'
export {
  NexusMcpBridge,
  resolveAssistantDataDir,
  resolveAssistantEnvironment,
  resolveAssistantRepo,
  NEXUS_MCP_SERVER_NAME,
  type AssistantRepoLocation,
} from './mcp-bridge.ts'
export {
  computeSourceHash,
  isAlreadyChinese,
  readZhCacheEntries,
  translatePapersToZh,
  writeZhCacheEntries,
  type HostLlmLike,
  type ZhTranslateRoute,
} from './zh-cache.ts'

/** Cordis function-plugin name. */
export const name = 'nexus-bridge'
/** Require webServer unconditionally; mcpManager is attached optionally when mounted. */
export const inject = ['webServer']

/** Host bridge configuration. */
export interface Config {
  /** Loopback URL of the local assistant Python backend (default `http://127.0.0.1:7860`). */
  readonly backendUrl: string
  /** Optional path to the `assistant` repository directory. */
  readonly assistantDir: string
  /** Whether to auto-spawn and register `assistant/mcp_server` into `ctx.mcpManager`. */
  readonly mcpAutoStart: boolean
  /** Whether to auto-spawn the local Python backend when offline. */
  readonly backendAutoStart: boolean
  /** Timeout in milliseconds for proxied loopback HTTP requests. */
  readonly requestTimeoutMs: number
  /** Minimum timeout in milliseconds for explicit paper statistics requests. */
  readonly paperStatsTimeoutMs: number
}

export const Config: z<Partial<Config>, Config> = z.object({
  backendUrl: z.string().default(process.env.NEXUS_BACKEND_URL || DEFAULT_BACKEND_URL),
  assistantDir: z.string().default(process.env.NEXUS_ASSISTANT_DIR || ''),
  mcpAutoStart: z.boolean().default(process.env.NEXUS_MCP_AUTOSTART !== '0'),
  backendAutoStart: z.boolean().default(process.env.NEXUS_BACKEND_AUTOSTART !== '0'),
  requestTimeoutMs: z.number().step(1).min(500).max(60_000).default(10_000),
  // Cold statistics include the SQLite aggregation and an embedding probe.
  paperStatsTimeoutMs: z.number().step(1).min(500).max(60_000).default(30_000),
})

const MAX_POST_BODY_BYTES = 512 * 1024
// Allow the CLI model's 240-second generation deadline to return a public error.
const OBJECTIVE_DRAFT_TIMEOUT_MS = 245_000

function sendJson(res: ServerResponse, status: number, payload: unknown): void {
  res.statusCode = status
  res.setHeader('content-type', 'application/json; charset=utf-8')
  res.setHeader('cache-control', 'no-store')
  res.end(JSON.stringify(payload))
}

async function readBoundedBody(req: IncomingMessage): Promise<string | null> {
  const chunks: Buffer[] = []
  let size = 0
  for await (const chunk of req as AsyncIterable<Buffer>) {
    size += chunk.byteLength
    if (size > MAX_POST_BODY_BYTES) {
      req.resume()
      return null
    }
    chunks.push(chunk)
  }
  return Buffer.concat(chunks, size).toString('utf8')
}

async function probeBackendHealth(backendUrl: URL): Promise<NexusBackendHealth> {
  const timeout = 2500
  try {
    const identity = await probeNexusBackend(backendUrl, timeout)
    if (identity !== 'nexus') {
      return { reachable: false, url: backendUrl.origin, error: identity === 'occupied' ? 'backend-port-occupied' : 'backend-unavailable' }
    }
    const [healthRes, statsRes] = await Promise.allSettled([
      forwardLoopbackRequest(backendUrl, '/api/health', 'GET', undefined, timeout),
      forwardLoopbackRequest(backendUrl, '/api/papers/stats', 'GET', undefined, timeout),
    ])
    let summary: string | undefined
    let modelSummary: string | undefined
    let error: string | undefined
    if (healthRes.status === 'rejected') {
      error = 'health request failed'
    } else if (healthRes.value.status !== 200) {
      error = `HTTP ${healthRes.value.status}`
    } else {
      try {
        const parsed = JSON.parse(healthRes.value.body.toString('utf8')) as {
          summary?: string
          checks?: Array<{ name?: string; message?: string }>
        }
        summary = typeof parsed.summary === 'string' ? parsed.summary : undefined
        const llmCheck = parsed.checks?.find(c => c.name === 'LLM 服务')
        if (typeof llmCheck?.message === 'string') modelSummary = llmCheck.message
      } catch {
        error = 'invalid health response'
      }
    }

    let papersCount: number | undefined
    let chunksCount: number | undefined
    let fulltextCount: number | undefined
    if (statsRes.status === 'fulfilled' && statsRes.value.status >= 200 && statsRes.value.status < 300) {
      try {
        const stats = JSON.parse(statsRes.value.body.toString('utf8')) as NexusPaperStatsResponse
        if (!stats.degraded) {
          if (typeof stats.papers === 'number') papersCount = stats.papers
          if (typeof stats.chunks === 'number') chunksCount = stats.chunks
          if (typeof stats.body_grades?.body === 'number') {
            fulltextCount = stats.body_grades.body
          } else if (typeof stats.with_fulltext === 'number') {
            fulltextCount = stats.with_fulltext
          }
        }
      } catch { /* ignore */ }
    }
    return {
      reachable: true,
      url: backendUrl.origin,
      summary,
      modelSummary,
      papersCount,
      chunksCount,
      fulltextCount,
      error,
    }
  } catch (error) {
    return {
      reachable: false,
      url: backendUrl.origin,
      error: error instanceof Error ? error.message : String(error),
    }
  }
}

function resolveTranslationRoute(ctx: Context): ZhTranslateRoute | undefined {
  const cliProviders = ctx.get('nexusCliLlm')?.getSnapshot() ?? []
  const codex = cliProviders.find(p => p.id === 'codex-cli' && p.ready)
  if (codex) {
    return { provider: 'codex-cli', model: codex.defaultModel || 'gpt-6.2-sol' }
  }
  const llm = ctx.get('llm') as { hasProvider?: (provider: string) => boolean } | undefined
  if (llm?.hasProvider?.('deepseek-official')) {
    return { provider: 'deepseek-official', model: 'deepseek-chat' }
  }
  if (llm?.hasProvider?.('deepseek-account')) {
    return { provider: 'deepseek-account', model: 'deepseek-chat' }
  }
  return undefined
}

/** Register owner-only loopback proxy routes and optional managed MCP bridge. */
export function apply(ctx: Context, config: Config): void {
  const backendUrl = resolveEffectiveBackendUrl(config.backendUrl, config.assistantDir)
  const supervisor = new NexusBackendSupervisor(backendUrl, config.assistantDir, config.backendAutoStart)
  void supervisor.ensureStarted()
  ctx.effect(() => () => { void supervisor.dispose() }, 'nexus-bridge: backend supervisor lifecycle')

  let mcpBridge = new NexusMcpBridge(undefined, config.assistantDir, config.mcpAutoStart)

  ctx.inject(['mcpManager'], (innerCtx) => {
    const manager = innerCtx.get('mcpManager') as McpServerManager | undefined
    const activeBridge = new NexusMcpBridge(manager, config.assistantDir, config.mcpAutoStart)
    mcpBridge = activeBridge
    void activeBridge.start()
    innerCtx.effect(() => () => { void activeBridge.dispose() }, 'nexus-bridge: mcp lifecycle')
  })

  ctx.effect(() => ctx.webServer.register({
    kind: 'exact',
    auth: 'required',
    path: NEXUS_STATUS_PATH,
    handler: async (req, res, peer) => {
      if (peer?.principal.kind !== 'owner') {
        sendJson(res, 403, { code: 'forbidden', message: 'owner access required' })
        return
      }
      if (req.method !== 'GET') {
        res.statusCode = 405
        res.setHeader('allow', 'GET')
        res.end()
        return
      }
      const backend = {
        ...(await probeBackendHealth(backendUrl)),
        supervisor: supervisor.getStatus(),
      }
      const cli = ctx.get('nexusCliLlm')
      await cli?.refreshCodex()
      const cliProviders = cli?.getSnapshot()
      const payload: NexusBridgeStatus = {
        backend,
        mcp: mcpBridge.getStatus(),
        ...(cliProviders === undefined ? {} : { cliProviders }),
        checkedAt: new Date().toISOString(),
      }
      sendJson(res, 200, payload)
    },
  }), `nexus-bridge: GET ${NEXUS_STATUS_PATH}`)

  ctx.effect(() => ctx.webServer.register({
    kind: 'exact',
    auth: 'required',
    path: NEXUS_BACKEND_RESTART_PATH,
    handler: async (req, res, peer) => {
      if (peer?.principal.kind !== 'owner') {
        sendJson(res, 403, { code: 'forbidden', message: 'owner access required' })
        return
      }
      if (req.method !== 'POST') {
        res.setHeader('allow', 'POST')
        sendJson(res, 405, { code: 'method-not-allowed', message: 'POST required' })
        return
      }
      sendJson(res, 200, await supervisor.restart())
    },
  }), `nexus-bridge: POST ${NEXUS_BACKEND_RESTART_PATH}`)

  ctx.effect(() => ctx.webServer.register({
    kind: 'exact',
    auth: 'required',
    path: NEXUS_MCP_RECONNECT_PATH,
    handler: async (req, res, peer) => {
      if (peer?.principal.kind !== 'owner') {
        sendJson(res, 403, { code: 'forbidden', message: 'owner access required' })
        return
      }
      if (req.method !== 'POST') {
        res.statusCode = 405
        res.setHeader('allow', 'POST')
        res.end()
        return
      }
      const status = await mcpBridge.reconnect()
      sendJson(res, 200, status)
    },
  }), `nexus-bridge: POST ${NEXUS_MCP_RECONNECT_PATH}`)

  ctx.effect(() => ctx.webServer.register({
    kind: 'exact',
    auth: 'required',
    path: NEXUS_PAPERS_ZH_CACHE_PATH,
    handler: (req, res, peer) => {
      if (peer?.principal.kind !== 'owner') {
        sendJson(res, 403, { code: 'forbidden', message: 'owner access required' })
        return
      }
      if (req.method !== 'GET') {
        res.statusCode = 405
        res.setHeader('allow', 'GET')
        res.end()
        return
      }
      const parsedUrl = new URL(String(req.url ?? '/'), 'http://localhost')
      const idsParam = parsedUrl.searchParams.get('ids') ?? ''
      const ids = idsParam.split(',').map(s => s.trim()).filter(Boolean).slice(0, 64)
      sendJson(res, 200, { translations: readZhCacheEntries(ids) })
    },
  }), `nexus-bridge: GET ${NEXUS_PAPERS_ZH_CACHE_PATH}`)

  ctx.effect(() => ctx.webServer.register({
    kind: 'exact',
    auth: 'required',
    path: NEXUS_PAPERS_TRANSLATE_PATH,
    handler: async (req, res, peer) => {
      if (peer?.principal.kind !== 'owner') {
        sendJson(res, 403, { code: 'forbidden', message: 'owner access required' })
        return
      }
      if (req.method !== 'POST') {
        res.statusCode = 405
        res.setHeader('allow', 'POST')
        res.end()
        return
      }
      const bodyText = await readBoundedBody(req)
      if (bodyText === null) {
        sendJson(res, 413, { code: 'payload-too-large', message: 'request body exceeded 64 KiB' })
        return
      }
      let parsed: { items?: unknown }
      try {
        parsed = (bodyText ? JSON.parse(bodyText) : {}) as { items?: unknown }
      } catch {
        sendJson(res, 400, { code: 'invalid-json', message: 'invalid JSON body' })
        return
      }
      const rawItems = Array.isArray(parsed.items) ? parsed.items : []
      const items: NexusPaperTranslateItem[] = []
      for (const entry of rawItems.slice(0, 8)) {
        if (!entry || typeof entry !== 'object') continue
        const rec = entry as { id?: unknown; title?: unknown; abstract?: unknown }
        const id = typeof rec.id === 'string' ? rec.id.trim() : ''
        const title = typeof rec.title === 'string' ? rec.title.trim() : ''
        const abstract = typeof rec.abstract === 'string' ? rec.abstract.trim() : ''
        if (id && (title || abstract)) {
          items.push({ id, title, abstract })
        }
      }
      if (items.length === 0) {
        sendJson(res, 200, { translations: {} })
        return
      }
      const llm = ctx.get('llm') as HostLlmLike | undefined
      const route = resolveTranslationRoute(ctx)
      if (!llm || !route) {
        sendJson(res, 503, { code: 'llm-unavailable', message: 'no translation model route available' })
        return
      }
      try {
        const translations = await translatePapersToZh(llm, route, items)
        sendJson(res, 200, { translations })
      } catch (error) {
        sendJson(res, 502, {
          code: 'translate-failed',
          message: error instanceof Error ? error.message : String(error),
        })
      }
    },
  }), `nexus-bridge: POST ${NEXUS_PAPERS_TRANSLATE_PATH}`)

  ctx.effect(() => ctx.webServer.register({
    kind: 'prefix',
    auth: 'required',
    path: NEXUS_API_PREFIX_PATH,
    handler: async (req, res, peer) => {
      if (peer?.principal.kind !== 'owner') {
        sendJson(res, 403, { code: 'forbidden', message: 'owner access required' })
        return
      }
      const method = (req.method ?? 'GET').toUpperCase()
      const parsedUrl = new URL(String(req.url ?? '/'), 'http://localhost')
      const subPath = parsedUrl.pathname.slice(NEXUS_API_PREFIX_PATH.length) || '/'
      const resolved = resolveAllowedBackendPath(method, subPath)
      if (!resolved.ok) {
        sendJson(res, resolved.status, { code: 'proxy-denied', message: resolved.reason })
        return
      }
      let bodyText: string | undefined
      if (method === 'POST' || method === 'PUT' || method === 'PATCH' || method === 'DELETE') {
        const read = await readBoundedBody(req)
        if (read === null) {
          sendJson(res, 413, { code: 'payload-too-large', message: 'request body exceeded 512 KiB' })
          return
        }
        bodyText = read
      }
      let timeout = config.requestTimeoutMs
      if (resolved.targetPath === '/api/papers/stats') {
        timeout = Math.max(timeout, config.paperStatsTimeoutMs)
      } else if (resolved.targetPath === '/api/research-projects/objective-draft') {
        timeout = OBJECTIVE_DRAFT_TIMEOUT_MS
      }
      try {
        const proxied = await forwardLoopbackRequest(
          backendUrl,
          `${resolved.targetPath}${parsedUrl.search}`,
          method as ProxyHttpMethod,
          bodyText,
          timeout,
        )
        res.statusCode = proxied.status
        res.setHeader('content-type', proxied.contentType)
        if (proxied.contentDisposition) {
          res.setHeader('content-disposition', proxied.contentDisposition)
        }
        res.setHeader('cache-control', 'no-store')
        res.end(proxied.body)
      } catch (error) {
        if (error instanceof NexusBackendTimeoutError) {
          sendJson(res, 504, { code: 'backend-timeout', message: error.message })
          return
        }
        if (error instanceof NexusBackendOfflineError) {
          sendJson(res, 503, { code: 'backend-offline', message: error.message })
          return
        }
        sendJson(res, 502, {
          code: 'proxy-error',
          message: error instanceof Error ? error.message : String(error),
        })
      }
    },
  }), `nexus-bridge: ${NEXUS_API_PREFIX_PATH}/*`)
}
