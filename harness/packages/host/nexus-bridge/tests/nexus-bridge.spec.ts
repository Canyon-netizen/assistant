import { mkdtempSync, rmSync } from 'node:fs'
import http, { type IncomingMessage, type ServerResponse } from 'node:http'
import os from 'node:os'
import path from 'node:path'
import { Context } from '@deepseek-ai/cordis'
import { afterEach, describe, expect, it } from 'vitest'
import {
  apply,
  buildCleanBackendEnv,
  Config,
  NexusBackendSupervisor,
  readZhCacheEntries,
  resolveAllowedBackendPath,
  resolveAssistantDataDir,
  resolveAssistantRepo,
  resolveEffectiveBackendUrl,
  translatePapersToZh,
  validateLoopbackBackendUrl,
  type HostLlmLike,
} from '../src/index.ts'
import {
  NEXUS_API_PREFIX_PATH,
  NEXUS_STATUS_PATH,
  type NexusBridgeStatus,
} from '../src/shared.ts'

interface RegisteredRoute {
  readonly kind: 'exact' | 'prefix'
  readonly auth?: string
  readonly path: string
  readonly handler: (
    req: IncomingMessage,
    res: ServerResponse,
    peer?: { principal: { kind: string } },
  ) => Promise<void> | void
}

function startMockBackend(healthStatus = 200, slowRouteDelayMs = 0): Promise<{
  port: number
  close: () => Promise<void>
}> {
  return new Promise((resolve) => {
    const server = http.createServer((req, res) => {
      res.setHeader('content-type', 'application/json; charset=utf-8')
      if (req.url === '/') {
        res.end(JSON.stringify({ service: 'Nexus Research API', mode: 'api-only' }))
        return
      }
      if (req.url === '/api/health') {
        res.statusCode = healthStatus
        res.end(JSON.stringify({ summary: 'all ok', checks: [{ name: 'LLM 服务', message: 'codex_cli · gpt-6.2-sol' }] }))
        return
      }
      if (req.url === '/api/papers/stats') {
        const timer = setTimeout(() => {
          res.end(JSON.stringify({ status: 'ok', papers: 200, chunks: 14493, with_fulltext: 12 }))
        }, slowRouteDelayMs)
        res.once('close', () => clearTimeout(timer))
        return
      }
      if (req.url === '/api/research-projects/objective-draft' && req.method === 'POST') {
        const timer = setTimeout(() => {
          res.end(JSON.stringify({ status: 'ok', objective: 'Outline the evaluation.' }))
        }, slowRouteDelayMs)
        res.once('close', () => clearTimeout(timer))
        return
      }
      if (req.url?.startsWith('/api/papers')) {
        res.end(JSON.stringify({ status: 'ok', papers: [{ id: '2612.06726v1', title: 'AWE-bench' }] }))
        return
      }
      res.statusCode = 404
      res.end(JSON.stringify({ error: 'not found' }))
    })
    server.listen(0, '127.0.0.1', () => {
      const addr = server.address()
      const port = typeof addr === 'object' && addr !== null ? addr.port : 0
      resolve({
        port,
        close: () => new Promise<void>(done => server.close(() => done())),
      })
    })
  })
}

async function mountTestBridge(
  backendUrl: string,
  assistantDir: string,
  timeouts: Partial<Pick<Config, 'requestTimeoutMs' | 'paperStatsTimeoutMs'>> = {},
) {
  const routes: RegisteredRoute[] = []
  const ctx = new Context()
  ctx.provide('webServer', {
    register(route: RegisteredRoute) {
      routes.push(route)
      return () => {
        const idx = routes.indexOf(route)
        if (idx >= 0) routes.splice(idx, 1)
      }
    },
  })
  const plugin = ctx.plugin({ apply, inject: ['webServer'] }, Config({
    backendUrl,
    assistantDir,
    mcpAutoStart: false,
    backendAutoStart: false,
    requestTimeoutMs: 3000,
    ...timeouts,
  }))
  await plugin.await()
  return { ctx, routes, plugin }
}

async function invokeRoute(
  route: RegisteredRoute,
  url: string,
  method: string,
  principalKind: 'owner' | 'guest',
  bodyText?: string,
): Promise<{ status: number; body: string }> {
  return new Promise((resolve) => {
    const server = http.createServer((req, res) => {
      void Promise.resolve(route.handler(req, res, { principal: { kind: principalKind } }))
    })
    server.listen(0, '127.0.0.1', () => {
      const addr = server.address()
      const port = typeof addr === 'object' && addr !== null ? addr.port : 0
      const headers: Record<string, string> = {}
      if (bodyText !== undefined) {
        headers['content-type'] = 'application/json'
        headers['content-length'] = String(Buffer.byteLength(bodyText))
      }
      const req = http.request({ hostname: '127.0.0.1', port, path: url, method, headers }, (res) => {
        const chunks: Buffer[] = []
        res.on('data', (c: Buffer) => chunks.push(c))
        res.on('end', () => {
          const status = res.statusCode ?? 500
          const body = Buffer.concat(chunks).toString('utf8')
          server.close(() => resolve({ status, body }))
        })
      })
      if (bodyText !== undefined) req.write(bodyText)
      req.end()
    })
  })
}

const cleanups: Array<() => Promise<void>> = []

afterEach(async () => {
  while (cleanups.length > 0) {
    const fn = cleanups.pop()
    if (fn) await fn()
  }
})

describe('nexus-bridge security and proxy routes', () => {
  it('accepts loopback URLs and rejects remote or credentialed URLs', () => {
    expect(validateLoopbackBackendUrl('http://127.0.0.1:7860').origin).toBe('http://127.0.0.1:7860')
    expect(validateLoopbackBackendUrl('http://localhost:7860').hostname).toBe('localhost')
    expect(() => validateLoopbackBackendUrl('https://example.com')).toThrow()
    expect(() => validateLoopbackBackendUrl('http://10.0.0.5:7860')).toThrow()
    expect(() => validateLoopbackBackendUrl('http://user:pass@127.0.0.1:7860')).toThrow()
  })

  it('enforces strict method and path allowlists', () => {
    expect(resolveAllowedBackendPath('GET', '/research-artifacts')).toEqual({
      ok: true, targetPath: '/api/research-artifacts',
    })
    expect(resolveAllowedBackendPath('POST', '/research-artifacts').ok).toBe(false)
    const longestRun = '/workflows/runs/' + 'r'.repeat(160)
    expect(resolveAllowedBackendPath('GET', longestRun)).toEqual({
      ok: true, targetPath: '/api' + longestRun,
    })
    expect(resolveAllowedBackendPath('GET', longestRun + 'r').ok).toBe(false)
    expect(resolveAllowedBackendPath('GET', '/papers')).toEqual({ ok: true, targetPath: '/api/papers' })
    expect(resolveAllowedBackendPath('GET', '/papers/2612.06726v1')).toEqual({
      ok: true,
      targetPath: '/api/papers/2612.06726v1',
    })
    expect(resolveAllowedBackendPath('GET', '/papers/2612.06726v1/digest')).toEqual({
      ok: true,
      targetPath: '/api/papers/2612.06726v1/digest',
    })
    expect(resolveAllowedBackendPath('POST', '/papers/2612.06726v1/digest')).toEqual({
      ok: true,
      targetPath: '/api/papers/2612.06726v1/digest',
    })
    expect(resolveAllowedBackendPath('GET', '/paper-studio/manuscripts')).toEqual({
      ok: true,
      targetPath: '/api/paper-studio/manuscripts',
    })
    expect(resolveAllowedBackendPath('POST', '/paper-studio/manuscripts/ms_abc123/audit')).toEqual({
      ok: true,
      targetPath: '/api/paper-studio/manuscripts/ms_abc123/audit',
    })
    expect(resolveAllowedBackendPath('GET', '/group-meeting/packets')).toEqual({
      ok: true,
      targetPath: '/api/group-meeting/packets',
    })
    expect(resolveAllowedBackendPath('GET', '/group-meeting/pptx')).toEqual({
      ok: true,
      targetPath: '/api/group-meeting/pptx',
    })
    expect(resolveAllowedBackendPath('GET', '/proactive/reports')).toEqual({
      ok: true,
      targetPath: '/api/proactive/reports',
    })
    expect(resolveAllowedBackendPath('GET', '/im-bot/connectors/status')).toEqual({
      ok: true,
      targetPath: '/api/im-bot/connectors/status',
    })
    expect(resolveAllowedBackendPath('GET', '/im-bot/config')).toEqual({
      ok: true,
      targetPath: '/api/im-bot/config',
    })
    expect(resolveAllowedBackendPath('PUT', '/im-bot/config')).toEqual({
      ok: true,
      targetPath: '/api/im-bot/config',
    })
    expect(resolveAllowedBackendPath('POST', '/im-bot/feishu/qr-setup/start')).toEqual({
      ok: true,
      targetPath: '/api/im-bot/feishu/qr-setup/start',
    })
    expect(resolveAllowedBackendPath('GET', '/im-bot/feishu/qr-setup/poll/sess_123456')).toEqual({
      ok: true,
      targetPath: '/api/im-bot/feishu/qr-setup/poll/sess_123456',
    })
    expect(resolveAllowedBackendPath('POST', '/im-bot/connectors/feishu/start')).toEqual({
      ok: true,
      targetPath: '/api/im-bot/connectors/feishu/start',
    })
    expect(resolveAllowedBackendPath('POST', '/im-bot/push-test')).toEqual({
      ok: true,
      targetPath: '/api/im-bot/push-test',
    })
    expect(resolveAllowedBackendPath('GET', '/daily-todos')).toEqual({
      ok: true,
      targetPath: '/api/daily-todos',
    })
    expect(resolveAllowedBackendPath('POST', '/daily-todos')).toEqual({
      ok: true,
      targetPath: '/api/daily-todos',
    })
    expect(resolveAllowedBackendPath('GET', '/scheduled-tasks')).toEqual({
      ok: true,
      targetPath: '/api/scheduled-tasks',
    })
    expect(resolveAllowedBackendPath('PATCH', '/scheduled-tasks/job_1')).toEqual({
      ok: true,
      targetPath: '/api/scheduled-tasks/job_1',
    })
    expect(resolveAllowedBackendPath('DELETE', '/research-projects/proj_1')).toEqual({
      ok: true,
      targetPath: '/api/research-projects/proj_1',
    })
    expect(resolveAllowedBackendPath('POST', '/gpu-cluster/cluster-overview')).toEqual({
      ok: true,
      targetPath: '/api/gpu-cluster/cluster-overview',
    })
    expect(resolveAllowedBackendPath('PUT', '/paper-studio/manuscripts/ms_1')).toEqual({
      ok: true,
      targetPath: '/api/paper-studio/manuscripts/ms_1',
    })
    expect(resolveAllowedBackendPath('GET', '/paper-studio/manuscripts/ms_1/export')).toEqual({
      ok: true,
      targetPath: '/api/paper-studio/manuscripts/ms_1/export',
    })
    expect(resolveAllowedBackendPath('GET', '/group-meeting/pptx/deck_1/download')).toEqual({
      ok: true,
      targetPath: '/api/group-meeting/pptx/deck_1/download',
    })
    expect(resolveAllowedBackendPath('POST', '/brainstorm/maps/map_1/nodes/nd_1/promote')).toEqual({
      ok: true,
      targetPath: '/api/brainstorm/maps/map_1/nodes/nd_1/promote',
    })
    expect(resolveAllowedBackendPath('GET', '/papers/compare-matrix')).toEqual({
      ok: true,
      targetPath: '/api/papers/compare-matrix',
    })
    expect(resolveAllowedBackendPath('POST', '/latex/citation-audit')).toEqual({
      ok: true,
      targetPath: '/api/latex/citation-audit',
    })
    expect(resolveAllowedBackendPath('GET', '/arxiv/pull/status')).toEqual({
      ok: true,
      targetPath: '/api/arxiv/pull/status',
    })
    expect(resolveAllowedBackendPath('GET', '/proactive/paper-subscriptions')).toEqual({
      ok: true,
      targetPath: '/api/proactive/paper-subscriptions',
    })

    expect(resolveAllowedBackendPath('GET', '/im-bots/config').ok).toBe(false)
    expect(resolveAllowedBackendPath('POST', '/im-bot/connectors/evil/start').ok).toBe(false)
    expect(resolveAllowedBackendPath('GET', '/paper-studio/manuscripts/ms_1/audit').ok).toBe(false)
    expect(resolveAllowedBackendPath('DELETE', '/app/quit').ok).toBe(false)
    expect(resolveAllowedBackendPath('GET', '/app/quit').ok).toBe(false)
    expect(resolveAllowedBackendPath('GET', '/settings').ok).toBe(false)
    expect(resolveAllowedBackendPath('POST', '/papers').ok).toBe(false)
    expect(resolveAllowedBackendPath('GET', '/../etc/passwd').ok).toBe(false)
    expect(resolveAllowedBackendPath('GET', '/%2e%2e/secrets').ok).toBe(false)
  })

  it('requires owner access, proxies allowlisted routes, and degrades cleanly when backend is offline', async () => {
    const backend = await startMockBackend()
    cleanups.push(backend.close)

    const { plugin, routes } = await mountTestBridge(`http://127.0.0.1:${String(backend.port)}`, '/nonexistent-nexus-dir')
    cleanups.push(async () => { await plugin.dispose() })

    const statusRoute = routes.find(r => r.path === NEXUS_STATUS_PATH)!
    const proxyRoute = routes.find(r => r.path === NEXUS_API_PREFIX_PATH)!
    expect(statusRoute).toBeDefined()
    expect(proxyRoute).toBeDefined()

    const forbidden = await invokeRoute(statusRoute, NEXUS_STATUS_PATH, 'GET', 'guest')
    expect(forbidden.status).toBe(403)

    const statusRes = await invokeRoute(statusRoute, NEXUS_STATUS_PATH, 'GET', 'owner')
    expect(statusRes.status).toBe(200)
    const statusJson = JSON.parse(statusRes.body) as NexusBridgeStatus
    expect(statusJson.backend.reachable).toBe(true)
    expect(statusJson.backend.papersCount).toBe(200)
    expect(statusJson.mcp.state).toBe('disabled')

    const papersRes = await invokeRoute(proxyRoute, `${NEXUS_API_PREFIX_PATH}/papers?limit=1`, 'GET', 'owner')
    expect(papersRes.status).toBe(200)
    expect(JSON.parse(papersRes.body)).toEqual({
      status: 'ok',
      papers: [{ id: '2612.06726v1', title: 'AWE-bench' }],
    })

    const blockedRes = await invokeRoute(proxyRoute, `${NEXUS_API_PREFIX_PATH}/app/quit`, 'POST', 'owner')
    expect(blockedRes.status).toBe(403)

    await backend.close()
    const offlineStatus = await invokeRoute(statusRoute, NEXUS_STATUS_PATH, 'GET', 'owner')
    expect(JSON.parse(offlineStatus.body)).toMatchObject({
      backend: { reachable: false, error: 'backend-unavailable' },
    })

    const offlineProxy = await invokeRoute(proxyRoute, `${NEXUS_API_PREFIX_PATH}/papers`, 'GET', 'owner')
    expect(offlineProxy.status).toBe(503)
    expect(JSON.parse(offlineProxy.body)).toMatchObject({ code: 'backend-offline' })
  })

  it('allows the default paper stats request to outlast the backend embedding probe', () => {
    const config = Config({})
    // The backend can spend 5s detecting the embedder and 15s on the actual request.
    expect(config.paperStatsTimeoutMs).toBeGreaterThan(20_000)
    expect(config.paperStatsTimeoutMs).toBeLessThanOrEqual(60_000)
    expect(config.requestTimeoutMs).toBe(10_000)
  })

  it('returns paper stats after the general proxy timeout has elapsed', async () => {
    const backend = await startMockBackend(200, 900)
    cleanups.push(backend.close)
    const { plugin, routes } = await mountTestBridge(`http://127.0.0.1:${String(backend.port)}`, '', {
      requestTimeoutMs: 500,
      paperStatsTimeoutMs: 2000,
    })
    cleanups.push(async () => { await plugin.dispose() })

    const proxyRoute = routes.find(route => route.path === NEXUS_API_PREFIX_PATH)!
    const stats = await invokeRoute(proxyRoute, `${NEXUS_API_PREFIX_PATH}/papers/stats`, 'GET', 'owner')
    expect(stats.status).toBe(200)
    expect(JSON.parse(stats.body)).toMatchObject({ papers: 200, chunks: 14493 })
  })

  it('lets only the owner post an objective draft and allows generation to outlast the general timeout', async () => {
    const route = '/research-projects/objective-draft'
    for (const method of ['GET', 'PATCH', 'DELETE']) {
      expect(resolveAllowedBackendPath(method, route)).toMatchObject({ ok: false, status: 405 })
    }
    const backend = await startMockBackend(200, 900)
    cleanups.push(backend.close)
    const { plugin, routes } = await mountTestBridge(`http://127.0.0.1:${String(backend.port)}`, '', {
      requestTimeoutMs: 500,
    })
    cleanups.push(async () => { await plugin.dispose() })

    const proxyRoute = routes.find(item => item.path === NEXUS_API_PREFIX_PATH)!
    const url = NEXUS_API_PREFIX_PATH + route
    const payload = JSON.stringify({ draft_text: 'Evaluate the method.' })
    const guest = await invokeRoute(proxyRoute, url, 'POST', 'guest', payload)
    expect(guest.status).toBe(403)
    const owner = await invokeRoute(proxyRoute, url, 'POST', 'owner', payload)
    expect(owner.status).toBe(200)
    expect(JSON.parse(owner.body)).toMatchObject({ objective: 'Outline the evaluation.' })
  })

  it('reports a paper stats timeout while the same backend still serves other requests', async () => {
    const backend = await startMockBackend(200, 2000)
    cleanups.push(backend.close)
    const { plugin, routes } = await mountTestBridge(`http://127.0.0.1:${String(backend.port)}`, '', {
      requestTimeoutMs: 500,
      paperStatsTimeoutMs: 900,
    })
    cleanups.push(async () => { await plugin.dispose() })

    const proxyRoute = routes.find(route => route.path === NEXUS_API_PREFIX_PATH)!
    const stats = await invokeRoute(proxyRoute, `${NEXUS_API_PREFIX_PATH}/papers/stats`, 'GET', 'owner')
    expect(stats.status).toBe(504)
    expect(JSON.parse(stats.body)).toMatchObject({ code: 'backend-timeout' })
    const papers = await invokeRoute(proxyRoute, `${NEXUS_API_PREFIX_PATH}/papers`, 'GET', 'owner')
    expect(papers.status).toBe(200)
  })

  it('preserves backend reachability and paper counts when diagnostics return an error', async () => {
    const backend = await startMockBackend(503)
    cleanups.push(backend.close)
    const { plugin, routes } = await mountTestBridge(`http://127.0.0.1:${String(backend.port)}`, '/nonexistent-nexus-dir')
    cleanups.push(async () => { await plugin.dispose() })

    const status = await invokeRoute(routes.find(r => r.path === NEXUS_STATUS_PATH)!, NEXUS_STATUS_PATH, 'GET', 'owner')
    expect(status.status).toBe(200)
    expect(JSON.parse(status.body)).toMatchObject({
      backend: {
        reachable: true,
        error: 'HTTP 503',
        papersCount: 200,
        chunksCount: 14493,
        fulltextCount: 12,
      },
    })
  })

  it('translates English abstracts once, persists to disk cache, and skips already-Chinese entries', async () => {
    const dir = mkdtempSync(path.join(os.tmpdir(), 'nexus-zh-cache-test-'))
    cleanups.push(async () => rmSync(dir, { recursive: true, force: true }))
    const cacheFile = path.join(dir, 'zh-cache.json')

    let llmCalls = 0
    const mockLlm: HostLlmLike = {
      async *stream() {
        llmCalls += 1
        yield {
          type: 'text-delta',
          text: JSON.stringify([
            {
              id: '2612.06788v1',
              title_zh: 'RESPOND：基于大语言模型智能体的人口与自然灾害仿真平台',
              abstract_zh: '气候变化正在引发更频繁且更严重的灾害，使人口与基础设施面临风险。',
            },
          ]),
        }
        yield { type: 'finish', reason: { kind: 'stop' } }
      },
    }

    const items = [
      { id: '2612.06788v1', title: 'RESPOND', abstract: 'Climate change is driving more frequent and severe disasters.' },
      { id: 'zh-native', title: '中文论文', abstract: '本文提出一种面向科研场景的高效多智能体推理与知识检索方法。' },
    ]
    const first = await translatePapersToZh(mockLlm, { provider: 'codex-cli', model: 'gpt-6.2-sol' }, items, cacheFile)
    expect(llmCalls).toBe(1)
    expect(first['2612.06788v1']?.abstractZh).toContain('气候变化正在引发')
    expect(first['zh-native']?.abstractZh).toContain('本文提出一种')

    const second = await translatePapersToZh(mockLlm, { provider: 'codex-cli', model: 'gpt-6.2-sol' }, items.slice(0, 1), cacheFile)
    expect(llmCalls).toBe(1)
    expect(second['2612.06788v1']?.titleZh).toContain('RESPOND')

    const diskRead = readZhCacheEntries(['2612.06788v1'], cacheFile)
    expect(diskRead['2612.06788v1']?.abstractZh).toContain('气候变化正在引发')
  })

  it('honors ASSISTANT_DATA_DIR override when resolving assistant data dir', () => {
    const prev = process.env.ASSISTANT_DATA_DIR
    process.env.ASSISTANT_DATA_DIR = '/tmp/custom-ra-data'
    try {
      expect(resolveAssistantDataDir('/tmp/assistant-repo')).toBe('/tmp/custom-ra-data')
    } finally {
      if (prev === undefined) delete process.env.ASSISTANT_DATA_DIR
      else process.env.ASSISTANT_DATA_DIR = prev
    }
  })

  it('resolves the monorepo parent assistant root directly without cross-folder config', () => {
    const prevDir = process.env.NEXUS_ASSISTANT_DIR
    delete process.env.NEXUS_ASSISTANT_DIR
    try {
      const repo = resolveAssistantRepo()
      expect(repo).toBeDefined()
      expect(repo?.assistantDir).toBe(path.resolve(import.meta.dirname, '../../../../..'))
    } finally {
      if (prevDir !== undefined) process.env.NEXUS_ASSISTANT_DIR = prevDir
    }
  })

  it('allows Phase 3 orchestration, assets, budget, and figure routes while forwarding DELETE JSON body', async () => {
    const allowed: Array<[string, string, string]> = [
      ['GET', '/superagent/overview', '/api/superagent/overview'],
      ['POST', '/superagent/dispatch', '/api/superagent/dispatch'],
      ['POST', '/superagent/approvals/ap-1/decide', '/api/superagent/approvals/ap-1/decide'],
      ['GET', '/permissions/policy', '/api/permissions/policy'],
      ['PUT', '/permissions/policy', '/api/permissions/policy'],
      ['POST', '/permissions/evaluate', '/api/permissions/evaluate'],
      ['GET', '/subagents/overview', '/api/subagents/overview'],
      ['POST', '/subagents/agents/ag-1/run', '/api/subagents/agents/ag-1/run'],
      ['DELETE', '/subagents/agents/ag-1', '/api/subagents/agents/ag-1'],
      ['GET', '/workflows', '/api/workflows'],
      ['GET', '/workflows/runs/run-1', '/api/workflows/runs/run-1'],
      ['POST', '/workflows/runs/run-1/approval', '/api/workflows/runs/run-1/approval'],
      ['POST', '/workflows/literature_review/run', '/api/workflows/literature_review/run'],
      ['GET', '/academic/prompts', '/api/academic/prompts'],
      ['GET', '/format-templates', '/api/format-templates'],
      ['POST', '/format-templates/neurips/preview', '/api/format-templates/neurips/preview'],
      ['GET', '/personal-memory', '/api/personal-memory'],
      ['PUT', '/personal-memory/facts', '/api/personal-memory/facts'],
      ['DELETE', '/personal-memory/facts', '/api/personal-memory/facts'],
      ['GET', '/runtime/budget/status', '/api/runtime/budget/status'],
      ['POST', '/runtime/relay/simulate', '/api/runtime/relay/simulate'],
      ['GET', '/efficiency/summary', '/api/efficiency/summary'],
      ['GET', '/research-projects/p1/submission-checks', '/api/research-projects/p1/submission-checks'],
      ['PATCH', '/research-projects/p1/rebuttals/r1/items/i1', '/api/research-projects/p1/rebuttals/r1/items/i1'],
      ['POST', '/paper-studio/figures/render', '/api/paper-studio/figures/render'],
      ['GET', '/paper-studio/figures/fig123.svg', '/api/paper-studio/figures/fig123.svg'],
      ['GET', '/papers/duplicates', '/api/papers/duplicates'],
      ['GET', '/papers/export.bib', '/api/papers/export.bib'],
    ]
    for (const [method, subPath, expected] of allowed) {
      expect(resolveAllowedBackendPath(method, subPath)).toEqual({ ok: true, targetPath: expected })
    }
    expect(resolveAllowedBackendPath('DELETE', '/papers/stats').ok).toBe(false)
    expect(resolveAllowedBackendPath('GET', '/paper-studio/figures/fig123.exe').ok).toBe(false)

    // Verify DELETE JSON body forwarding through mounted proxy route
    let receivedDeleteBody = ''
    const deleteServer = http.createServer((req, res) => {
      const chunks: Buffer[] = []
      req.on('data', (c: Buffer) => chunks.push(c))
      req.on('end', () => {
        receivedDeleteBody = Buffer.concat(chunks).toString('utf8')
        res.setHeader('content-type', 'application/json; charset=utf-8')
        res.end(JSON.stringify({ status: 'ok', facts: {} }))
      })
    })
    await new Promise<void>(resolve => deleteServer.listen(0, '127.0.0.1', () => resolve()))
    cleanups.push(async () => new Promise<void>(resolve => deleteServer.close(() => resolve())))
    const addr = deleteServer.address()
    const port = typeof addr === 'object' && addr !== null ? addr.port : 0
    const { routes, plugin } = await mountTestBridge(`http://127.0.0.1:${String(port)}`, '')
    cleanups.push(async () => { await plugin.dispose() })
    const proxyRoute = routes.find(r => r.path === NEXUS_API_PREFIX_PATH)!
    const delRes = await invokeRoute(
      proxyRoute,
      `${NEXUS_API_PREFIX_PATH}/personal-memory/facts`,
      'DELETE',
      'owner',
      JSON.stringify({ key: 'target_venue' }),
    )
    expect(delRes.status).toBe(200)
    expect(JSON.parse(receivedDeleteBody)).toEqual({ key: 'target_venue' })
  })

  it('strips proxy/cert env vars, resolves port precedence, and reuses running backend without killing it', async () => {
    const clean = buildCleanBackendEnv(
      {
        PATH: '/usr/bin',
        HTTP_PROXY: 'http://127.0.0.1:7890',
        HTTPS_PROXY: 'http://127.0.0.1:7890',
        NODE_EXTRA_CA_CERTS: '/tmp/ca.pem',
        SSL_CERT_FILE: '/tmp/cert.pem',
      },
      { APP_PORT: '7860' },
    )
    expect(clean.HTTP_PROXY).toBeUndefined()
    expect(clean.HTTPS_PROXY).toBeUndefined()
    expect(clean.NODE_EXTRA_CA_CERTS).toBeUndefined()
    expect(clean.SSL_CERT_FILE).toBeUndefined()
    expect(clean.NO_PROXY).toBe('127.0.0.1,localhost,::1')
    expect(clean.APP_PORT).toBe('7860')

    const tmpCfgDir = mkdtempSync(path.join(os.tmpdir(), 'nexus-port-cfg-'))
    cleanups.push(async () => rmSync(tmpCfgDir, { recursive: true, force: true }))
    const { writeFileSync } = await import('node:fs')
    writeFileSync(path.join(tmpCfgDir, 'config.json'), JSON.stringify({ general: { server_port: 7865 } }))
    const fromCfg = resolveEffectiveBackendUrl('http://127.0.0.1:7860', '', {
      ASSISTANT_DATA_DIR: tmpCfgDir,
    })
    expect(fromCfg.port).toBe('7865')
    const fromAppPort = resolveEffectiveBackendUrl('http://127.0.0.1:7860', '', {
      ASSISTANT_DATA_DIR: tmpCfgDir,
      APP_PORT: '7869',
    })
    expect(fromAppPort.port).toBe('7869')

    // Reusing an existing backend must never terminate it on dispose()
    const existing = await startMockBackend()
    let stillAlive = true
    cleanups.push(async () => {
      if (stillAlive) await existing.close()
    })
    const supervisor = new NexusBackendSupervisor(
      new URL(`http://127.0.0.1:${String(existing.port)}`),
      '',
      true,
    )
    const st = await supervisor.ensureStarted(3000)
    expect(st.mode).toBe('reused')
    expect(st.managedBySupervisor).toBe(false)
    await supervisor.dispose()

    // Existing backend must still answer 200 after supervisor.dispose()
    const probeRes = await new Promise<number>((resolve) => {
      http.get(`http://127.0.0.1:${String(existing.port)}/api/health`, (r) => {
        r.resume()
        resolve(r.statusCode ?? 0)
      })
    })
    expect(probeRes).toBe(200)
    stillAlive = false
    await existing.close()
  })

  it('discovers bundled frozen Nexus binary from NEXUS_RESOURCES_PATH for backend and MCP', async () => {
    const { chmodSync, mkdirSync, writeFileSync } = await import('node:fs')
    const { resolveAssistantEnvironment, resolveBackendLaunchSpec } = await import('../src/index.ts')
    const tmpRes = mkdtempSync(path.join(os.tmpdir(), 'nexus-bundle-'))
    cleanups.push(async () => rmSync(tmpRes, { recursive: true, force: true }))

    const binDir = path.join(tmpRes, 'nexus-backend')
    const dataDir = path.join(tmpRes, 'data')
    mkdirSync(binDir, { recursive: true })
    mkdirSync(dataDir, { recursive: true })
    const binName = process.platform === 'win32' ? 'Nexus.exe' : 'Nexus'
    const binPath = path.join(binDir, binName)
    writeFileSync(binPath, '#!/bin/sh\nexit 0\n')
    chmodSync(binPath, 0o755)
    writeFileSync(path.join(dataDir, 'papers.db'), '')

    const prevRes = process.env.NEXUS_RESOURCES_PATH
    const prevPapers = process.env.PAPERS_DB
    delete process.env.PAPERS_DB
    const prevData = process.env.ASSISTANT_DATA_DIR
    process.env.NEXUS_RESOURCES_PATH = tmpRes
    process.env.ASSISTANT_DATA_DIR = dataDir
    cleanups.push(async () => {
      if (prevPapers === undefined) delete process.env.PAPERS_DB
      else process.env.PAPERS_DB = prevPapers
      if (prevRes === undefined) delete process.env.NEXUS_RESOURCES_PATH
      else process.env.NEXUS_RESOURCES_PATH = prevRes
      if (prevData === undefined) delete process.env.ASSISTANT_DATA_DIR
      else process.env.ASSISTANT_DATA_DIR = prevData
    })

    const launchSpec = resolveBackendLaunchSpec('/nonexistent', 7860)
    expect(launchSpec?.command).toBe(binPath)
    expect(launchSpec?.args).toEqual(['--backend-only', '--port', '7860'])

    const mcpEnv = resolveAssistantEnvironment('/nonexistent')
    expect(mcpEnv.ok).toBe(true)
    if (mcpEnv.ok) {
      expect(mcpEnv.pythonBin).toBe(binPath)
      expect(mcpEnv.bundledBinary).toBe(true)
      expect(mcpEnv.papersDb).toBe(path.join(dataDir, 'papers.db'))
    }
    process.env.PAPERS_DB = 'configured.db'
    expect(resolveAssistantEnvironment('/nonexistent')).toMatchObject({ ok: false })
    const activeDb = path.join(binDir, 'configured.db')
    writeFileSync(activeDb, '')
    expect(resolveAssistantEnvironment('/nonexistent')).toMatchObject({ ok: true, papersDb: activeDb, dataDir })

  })
})
