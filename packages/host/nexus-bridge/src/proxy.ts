import http from 'node:http'

const LOOPBACK_HOSTS = new Set(['127.0.0.1', 'localhost', '::1', '[::1]'])
const MAX_RESPONSE_BYTES = 2 * 1024 * 1024

const ALLOWED_GET_EXACT = new Set([
  '/health',
  '/home/today',
  '/daily-todos',
  '/scheduled-tasks',
  '/papers',
  '/papers/stats',
  '/proactive/paper-alerts',
  '/proactive/daily-report',
  '/proactive/reports',
  '/research-projects',
  '/gpu-cluster/nodes',
  '/gpu-cluster/watchdog',
  '/quota-center/overview',
  '/quota-center/harvester/status',
  '/paper-studio/manuscripts',
  '/group-meeting/packets',
  '/group-meeting/pptx',
  '/im-bot/config',
  '/im-bot/connectors/status',
  '/im-bot/events',
])

const ALLOWED_POST_EXACT = new Set([
  '/gpu-cluster/cluster-overview',
  '/im-bot/feishu/qr-setup/start',
  '/im-bot/feishu/qr-setup/cancel',
  '/im-bot/connectors/feishu/catchup',
  '/im-bot/push-test',
  '/daily-todos',
  '/daily-todos/briefing/generate',
  '/scheduled-tasks',
  '/research-projects',
])

const ALLOWED_PUT_EXACT = new Set([
  '/im-bot/config',
])

const SAFE_PAPER_ID_PATH = /^\/papers\/([A-Za-z0-9._:-]+)$/
const SAFE_PAPER_DIGEST_PATH = /^\/papers\/([A-Za-z0-9._:-]+)\/digest$/
const SAFE_MANUSCRIPT_AUDIT_PATH = /^\/paper-studio\/manuscripts\/([A-Za-z0-9_-]{1,64})\/audit$/
const SAFE_FEISHU_QR_POLL_PATH = /^\/im-bot\/feishu\/qr-setup\/poll\/([A-Za-z0-9_-]{6,128})$/
const SAFE_IM_CONNECTOR_CTRL_PATH = /^\/im-bot\/connectors\/(feishu|telegram|wecom)\/(start|stop)$/
const SAFE_TODO_REC_ACTION_PATH = /^\/daily-todos\/recommendations\/([A-Za-z0-9_.:-]{1,128})\/(accept|dismiss)$/
const SAFE_SCHEDULED_ID_PATH = /^\/scheduled-tasks\/([A-Za-z0-9_.:-]{1,128})$/
const SAFE_SCHEDULED_RUN_PATH = /^\/scheduled-tasks\/([A-Za-z0-9_.:-]{1,128})\/run$/
const SAFE_PROJECT_ID_PATH = /^\/research-projects\/([A-Za-z0-9_-]{1,64})$/

/** Typed error thrown when the local Python backend cannot be reached. */
export class NexusBackendOfflineError extends Error {
  constructor(message: string) {
    super(message)
    this.name = 'NexusBackendOfflineError'
  }
}

/**
 * Validate that the configured backend URL points strictly to local loopback HTTP
 * with no embedded credentials, preventing SSRF to external or LAN targets.
 */
export function validateLoopbackBackendUrl(rawUrl: string): URL {
  let parsed: URL
  try {
    parsed = new URL(rawUrl)
  } catch {
    throw new Error(`nexus-bridge: invalid backendUrl "${rawUrl}"`)
  }
  if (parsed.protocol !== 'http:') {
    throw new Error(`nexus-bridge: backendUrl must use http://, got ${parsed.protocol}`)
  }
  if (parsed.username !== '' || parsed.password !== '') {
    throw new Error('nexus-bridge: backendUrl must not embed credentials')
  }
  const host = parsed.hostname.toLowerCase()
  if (!LOOPBACK_HOSTS.has(host)) {
    throw new Error(`nexus-bridge: backendUrl host "${parsed.hostname}" is not loopback (127.0.0.1 / localhost / ::1)`)
  }
  return parsed
}

export type PathResolution =
  | { readonly ok: true; readonly targetPath: string }
  | { readonly ok: false; readonly status: 403 | 405; readonly reason: string }

/**
 * Enforce an explicit method + path allowlist before proxying to the local
 * assistant backend (`/api/*`). Rejects traversal, control chars, and non-listed routes.
 */
export function resolveAllowedBackendPath(method: string, subPath: string): PathResolution {
  const upperMethod = method.toUpperCase()
  if (subPath.includes('\\') || subPath.includes('\0') || /[\r\n]/.test(subPath)) {
    return { ok: false, status: 403, reason: 'invalid characters in proxy path' }
  }
  let decoded: string
  try {
    decoded = decodeURIComponent(subPath)
  } catch {
    return { ok: false, status: 403, reason: 'malformed percent-encoding in proxy path' }
  }
  if (decoded.includes('..') || decoded.includes('\\') || decoded.includes('//')) {
    return { ok: false, status: 403, reason: 'path traversal is not allowed' }
  }
  const normalized = decoded.startsWith('/') ? decoded : `/${decoded}`
  const isKnownGet =
    ALLOWED_GET_EXACT.has(normalized) ||
    SAFE_PAPER_ID_PATH.test(normalized) ||
    SAFE_PAPER_DIGEST_PATH.test(normalized) ||
    SAFE_FEISHU_QR_POLL_PATH.test(normalized) ||
    SAFE_PROJECT_ID_PATH.test(normalized)
  const isKnownPost =
    ALLOWED_POST_EXACT.has(normalized) ||
    SAFE_MANUSCRIPT_AUDIT_PATH.test(normalized) ||
    SAFE_PAPER_DIGEST_PATH.test(normalized) ||
    SAFE_IM_CONNECTOR_CTRL_PATH.test(normalized) ||
    SAFE_TODO_REC_ACTION_PATH.test(normalized) ||
    SAFE_SCHEDULED_RUN_PATH.test(normalized)
  const isKnownPut = ALLOWED_PUT_EXACT.has(normalized)
  const isKnownPatchOrDelete =
    SAFE_PROJECT_ID_PATH.test(normalized) ||
    SAFE_SCHEDULED_ID_PATH.test(normalized)

  if (upperMethod === 'GET') {
    if (isKnownGet) return { ok: true, targetPath: `/api${normalized}` }
    if (isKnownPost || isKnownPut || isKnownPatchOrDelete) {
      return { ok: false, status: 405, reason: `GET is not allowed on ${normalized}` }
    }
    return { ok: false, status: 403, reason: `path ${normalized} is not in the Nexus proxy allowlist` }
  }
  if (upperMethod === 'POST') {
    if (isKnownPost) return { ok: true, targetPath: `/api${normalized}` }
    if (isKnownGet || isKnownPut || isKnownPatchOrDelete) {
      return { ok: false, status: 405, reason: `POST is not allowed on ${normalized}` }
    }
    return { ok: false, status: 403, reason: `POST ${normalized} is not in the Nexus proxy allowlist` }
  }
  if (upperMethod === 'PUT') {
    if (isKnownPut) return { ok: true, targetPath: `/api${normalized}` }
    if (isKnownGet || isKnownPost || isKnownPatchOrDelete) {
      return { ok: false, status: 405, reason: `PUT is not allowed on ${normalized}` }
    }
    return { ok: false, status: 403, reason: `PUT ${normalized} is not in the Nexus proxy allowlist` }
  }
  if (upperMethod === 'PATCH' || upperMethod === 'DELETE') {
    if (isKnownPatchOrDelete) return { ok: true, targetPath: `/api${normalized}` }
    if (isKnownGet || isKnownPost || isKnownPut) {
      return { ok: false, status: 405, reason: `${upperMethod} is not allowed on ${normalized}` }
    }
    return { ok: false, status: 403, reason: `${upperMethod} ${normalized} is not in the Nexus proxy allowlist` }
  }
  return { ok: false, status: 405, reason: `method ${upperMethod} is not allowed` }
}

export interface LoopbackForwardResult {
  readonly status: number
  readonly contentType: string
  readonly body: Buffer
}

export type ProxyHttpMethod = 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE'

/**
 * Forward one request directly to the local loopback backend using `node:http`
 * (bypassing any ambient `HTTP_PROXY` / `HTTPS_PROXY` environment variables)
 * and omitting browser cross-origin headers.
 */
export function forwardLoopbackRequest(
  backendUrl: URL,
  targetPathWithQuery: string,
  method: ProxyHttpMethod,
  bodyText: string | undefined,
  timeoutMs: number,
): Promise<LoopbackForwardResult> {
  return new Promise((resolve, reject) => {
    const port = backendUrl.port ? Number(backendUrl.port) : 80
    const hostname = backendUrl.hostname.replace(/^\[|\]$/g, '')
    const headers: Record<string, string> = {
      accept: 'application/json',
      host: backendUrl.host,
    }
    let payload: Buffer | undefined
    if ((method === 'POST' || method === 'PUT' || method === 'PATCH') && bodyText !== undefined && bodyText.length > 0) {
      payload = Buffer.from(bodyText, 'utf8')
      headers['content-type'] = 'application/json; charset=utf-8'
      headers['content-length'] = String(payload.byteLength)
    }
    const req = http.request({
      hostname,
      port,
      path: targetPathWithQuery,
      method,
      headers,
      timeout: timeoutMs,
    }, (res) => {
      const chunks: Buffer[] = []
      let totalBytes = 0
      res.on('data', (chunk: Buffer) => {
        totalBytes += chunk.byteLength
        if (totalBytes > MAX_RESPONSE_BYTES) {
          req.destroy(new Error('nexus-bridge: backend response exceeded 2 MiB limit'))
          return
        }
        chunks.push(chunk)
      })
      res.on('end', () => {
        const rawType = res.headers['content-type']
        const contentType = typeof rawType === 'string' && rawType.length > 0
          ? rawType
          : 'application/json; charset=utf-8'
        resolve({
          status: res.statusCode ?? 502,
          contentType,
          body: Buffer.concat(chunks, totalBytes),
        })
      })
    })
    req.on('timeout', () => {
      req.destroy(new NexusBackendOfflineError(`backend request timed out after ${String(timeoutMs)}ms`))
    })
    req.on('error', (error: NodeJS.ErrnoException) => {
      if (error instanceof NexusBackendOfflineError) {
        reject(error)
        return
      }
      const code = error.code ?? 'ERR'
      if (code === 'ECONNREFUSED' || code === 'ECONNRESET' || code === 'ETIMEDOUT' || code === 'EHOSTUNREACH') {
        reject(new NexusBackendOfflineError(`local assistant backend unreachable (${code})`))
        return
      }
      reject(error)
    })
    if (payload !== undefined) req.write(payload)
    req.end()
  })
}
