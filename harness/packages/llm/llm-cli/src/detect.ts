import { accessSync, constants, statSync } from 'node:fs'
import { createConnection } from 'node:net'
import path from 'node:path'

export interface CliProviderSnapshot {
  readonly id: string
  readonly displayName: string
  readonly installed: boolean
  readonly binary?: string | undefined
  readonly ready: boolean
  readonly status?: 'ready' | 'checking' | 'sign-in-required' | 'unverified' | undefined
  readonly accountSummary?: string | undefined
  readonly modelsCount: number
  readonly defaultModel: string
  readonly note?: string | undefined
}

const PROXY_ENV_KEYS: readonly string[] = [
  'HTTP_PROXY',
  'HTTPS_PROXY',
  'ALL_PROXY',
  'http_proxy',
  'https_proxy',
  'all_proxy',
]

const EXISTING_FILE_ENV_KEYS: readonly string[] = [
  'SSL_CERT_FILE',
  'REQUESTS_CA_BUNDLE',
  'CURL_CA_BUNDLE',
  'NODE_EXTRA_CA_CERTS',
  'AWS_CA_BUNDLE',
  'PIP_CERT',
  'GIT_SSL_CAINFO',
  'GRPC_DEFAULT_SSL_ROOTS_FILE_PATH',
  'npm_config_cafile',
]

const LOOPBACK_HOSTS: Readonly<Record<string, string>> = {
  '127.0.0.1': '127.0.0.1',
  localhost: 'localhost',
  '::1': '::1',
}

const DEFAULT_PROXY_PORTS: Readonly<Record<string, number>> = {
  'http:': 80,
  'https:': 443,
  'socks4:': 1080,
  'socks4a:': 1080,
  'socks5:': 1080,
  'socks5h:': 1080,
}

function isExecutable(filePath: string): boolean {
  try {
    accessSync(filePath, constants.X_OK)
    return true
  } catch {
    return false
  }
}

function isExistingFile(filePath: string): boolean {
  const trimmed = filePath.trim()
  if (trimmed.length === 0) return false
  try {
    return statSync(trimmed).isFile()
  } catch {
    return false
  }
}

/**
 * Locate an executable CLI binary across explicit config, environment override,
 * standard Homebrew/local paths, and `PATH`.
 */
export function findCliBinary(
  preferred: string,
  envVar: string,
  names: readonly string[],
): string | undefined {
  const candidates: string[] = []
  if (preferred.trim().length > 0) candidates.push(preferred.trim())
  const envVal = process.env[envVar]?.trim()
  if (envVal) candidates.push(envVal)

  for (const name of names) {
    candidates.push(`/opt/homebrew/bin/${name}`)
    candidates.push(`/usr/local/bin/${name}`)
  }

  const pathDirs = (process.env.PATH ?? '').split(path.delimiter).filter(Boolean)
  for (const dir of pathDirs) {
    for (const name of names) {
      candidates.push(path.join(dir, name))
    }
  }

  for (const candidate of candidates) {
    if (isExecutable(candidate)) return candidate
  }
  return undefined
}

/**
 * Ensure loopback hosts bypass any ambient HTTP proxy while preserving external
 * proxy settings for upstream OAuth/API calls.
 */
export function appendLoopbackNoProxy(existing: string | undefined): string {
  const parts = (existing ?? '')
    .split(',')
    .map(item => item.trim())
    .filter(Boolean)
  for (const host of ['127.0.0.1', 'localhost', '::1']) {
    if (!parts.includes(host)) parts.push(host)
  }
  return parts.join(',')
}

/**
 * Parse a proxy URL only if it points to a loopback address (`127.0.0.1`,
 * `localhost`, `::1`). Non-loopback proxies return `undefined` so external
 * proxies are never probed.
 */
export function parseLoopbackProxyEndpoint(
  rawValue: string,
): { readonly host: string; readonly port: number } | undefined {
  const trimmed = rawValue.trim()
  if (trimmed.length === 0) return undefined
  const normalized = trimmed.includes('://') ? trimmed : `http://${trimmed}`
  let parsed: URL
  try {
    parsed = new URL(normalized)
  } catch {
    return undefined
  }
  const rawHost = parsed.hostname.trim().toLowerCase()
  const bareHost = rawHost.startsWith('[') && rawHost.endsWith(']')
    ? rawHost.slice(1, -1)
    : rawHost
  const canonicalHost = LOOPBACK_HOSTS[bareHost]
  if (canonicalHost === undefined) return undefined

  let port: number | undefined
  if (parsed.port.length > 0) {
    const parsedPort = Number(parsed.port)
    if (Number.isInteger(parsedPort)) port = parsedPort
  } else {
    port = DEFAULT_PROXY_PORTS[parsed.protocol.toLowerCase()]
  }
  if (port === undefined || port < 1 || port > 65_535) return undefined
  return { host: canonicalHost, port }
}

/**
 * Probe whether a loopback TCP port is currently accepting connections.
 */
export function isLoopbackPortReachable(
  host: string,
  port: number,
  timeoutMs = 200,
): Promise<boolean> {
  return new Promise((resolve) => {
    let settled = false
    const socket = createConnection({ host, port })
    const timer = setTimeout(() => {
      finish(false)
    }, timeoutMs)

    const finish = (reachable: boolean): void => {
      if (settled) return
      settled = true
      clearTimeout(timer)
      socket.removeAllListeners()
      socket.destroy()
      resolve(reachable)
    }

    socket.once('connect', () => finish(true))
    socket.once('error', () => finish(false))
    socket.once('timeout', () => finish(false))
  })
}

/**
 * Build a sanitized environment record for CLI subprocesses, removing stale
 * temp CA bundle paths that no longer exist and dead loopback proxy endpoints
 * (e.g. from an exited parent sandbox shell), while preserving live proxies and
 * adding loopback hosts to `NO_PROXY` / `no_proxy`.
 */
export async function sanitizeCliSubprocessEnv(
  baseEnv: NodeJS.ProcessEnv = process.env,
  timeoutMs = 200,
): Promise<Record<string, string>> {
  const cleaned = new Map<string, string>()
  for (const [key, value] of Object.entries(baseEnv)) {
    if (value !== undefined) cleaned.set(key, value)
  }

  for (const key of EXISTING_FILE_ENV_KEYS) {
    const val = cleaned.get(key)
    if (val !== undefined && !isExistingFile(val)) {
      cleaned.delete(key)
    }
  }

  const probeCache = new Map<string, boolean>()
  for (const key of PROXY_ENV_KEYS) {
    const val = cleaned.get(key)
    if (val === undefined) continue
    const endpoint = parseLoopbackProxyEndpoint(val)
    if (endpoint === undefined) continue
    const cacheKey = `${endpoint.host}:${endpoint.port}`
    let reachable = probeCache.get(cacheKey)
    if (reachable === undefined) {
      reachable = await isLoopbackPortReachable(endpoint.host, endpoint.port, timeoutMs)
      probeCache.set(cacheKey, reachable)
    }
    if (!reachable) {
      cleaned.delete(key)
    }
  }

  cleaned.set('NO_PROXY', appendLoopbackNoProxy(cleaned.get('NO_PROXY')))
  cleaned.set('no_proxy', appendLoopbackNoProxy(cleaned.get('no_proxy')))
  return Object.fromEntries(cleaned)
}
