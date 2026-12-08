import http, { type IncomingMessage, type ServerResponse } from 'node:http'
import { Context } from '@deepseek-ai/cordis'
import { afterEach, describe, expect, it } from 'vitest'
import {
  apply,
  Config,
  resolveAllowedBackendPath,
  validateLoopbackBackendUrl,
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

function startMockBackend(): Promise<{
  port: number
  close: () => Promise<void>
}> {
  return new Promise((resolve) => {
    const server = http.createServer((req, res) => {
      res.setHeader('content-type', 'application/json; charset=utf-8')
      if (req.url === '/api/health') {
        res.end(JSON.stringify({ summary: 'all ok', checks: [{ name: 'LLM 服务', message: 'codex_cli · gpt-6.2-sol' }] }))
        return
      }
      if (req.url === '/api/papers/stats') {
        res.end(JSON.stringify({ status: 'ok', papers: 200, chunks: 14493, with_fulltext: 12 }))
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

async function mountTestBridge(backendUrl: string, assistantDir: string) {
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
    requestTimeoutMs: 3000,
  }))
  await plugin.await()
  return { ctx, routes, plugin }
}

async function invokeRoute(
  route: RegisteredRoute,
  url: string,
  method: string,
  principalKind: 'owner' | 'guest',
): Promise<{ status: number; body: string }> {
  return new Promise((resolve) => {
    const server = http.createServer((req, res) => {
      void Promise.resolve(route.handler(req, res, { principal: { kind: principalKind } }))
    })
    server.listen(0, '127.0.0.1', () => {
      const addr = server.address()
      const port = typeof addr === 'object' && addr !== null ? addr.port : 0
      const req = http.request({ hostname: '127.0.0.1', port, path: url, method }, (res) => {
        const chunks: Buffer[] = []
        res.on('data', (c: Buffer) => chunks.push(c))
        res.on('end', () => {
          const status = res.statusCode ?? 500
          const body = Buffer.concat(chunks).toString('utf8')
          server.close(() => resolve({ status, body }))
        })
      })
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
    expect(resolveAllowedBackendPath('GET', '/papers')).toEqual({ ok: true, targetPath: '/api/papers' })
    expect(resolveAllowedBackendPath('GET', '/papers/2612.06726v1')).toEqual({
      ok: true,
      targetPath: '/api/papers/2612.06726v1',
    })
    expect(resolveAllowedBackendPath('GET', '/papers/2612.06726v1/digest')).toEqual({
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
    expect(resolveAllowedBackendPath('POST', '/gpu-cluster/cluster-overview')).toEqual({
      ok: true,
      targetPath: '/api/gpu-cluster/cluster-overview',
    })

    expect(resolveAllowedBackendPath('GET', '/im-bots/config').ok).toBe(false)
    expect(resolveAllowedBackendPath('GET', '/im-bot/config').ok).toBe(false)
    expect(resolveAllowedBackendPath('GET', '/paper-studio/manuscripts/ms_1/audit').ok).toBe(false)
    expect(resolveAllowedBackendPath('DELETE', '/paper-studio/manuscripts/ms_1').ok).toBe(false)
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
    const offlineProxy = await invokeRoute(proxyRoute, `${NEXUS_API_PREFIX_PATH}/papers`, 'GET', 'owner')
    expect(offlineProxy.status).toBe(503)
    expect(JSON.parse(offlineProxy.body)).toMatchObject({ code: 'backend-offline' })
  })
})
