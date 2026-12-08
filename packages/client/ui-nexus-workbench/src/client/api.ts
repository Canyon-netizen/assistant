/** Typed HTTP client helpers over `@nexus/dsh-host-nexus-bridge` document-relative routes. */
import {
  NEXUS_API_PREFIX_ROUTE,
  NEXUS_MCP_RECONNECT_ROUTE,
  NEXUS_PAPERS_TRANSLATE_ROUTE,
  NEXUS_PAPERS_ZH_CACHE_ROUTE,
  NEXUS_STATUS_ROUTE,
  type NexusBridgeStatus,
  type NexusGpuClusterOverviewResponse,
  type NexusGpuNodesResponse,
  type NexusGpuWatchdogResponse,
  type NexusGroupMeetingPacketsResponse,
  type NexusImConnectorsStatusResponse,
  type NexusManuscriptAuditResponse,
  type NexusManuscriptsResponse,
  type NexusMcpStatus,
  type NexusMeetingDecksResponse,
  type NexusPaperAlertsResponse,
  type NexusPaperDigestResponse,
  type NexusPaperItem,
  type NexusPapersResponse,
  type NexusPaperStatsResponse,
  type NexusPaperTranslateItem,
  type NexusPaperZhCacheResponse,
  type NexusProactiveReportsResponse,
  type NexusQuotaOverviewResponse,
} from '@nexus/dsh-host-nexus-bridge/shared'

export type Fetcher = (input: string | URL, init?: RequestInit) => Promise<Response>

export class NexusApiError extends Error {
  constructor(
    public readonly status: number,
    public readonly code: string,
    message: string,
  ) {
    super(message)
    this.name = 'NexusApiError'
  }
}

async function readJson<T>(response: Response): Promise<T> {
  const text = await response.text()
  let parsed: unknown
  try {
    parsed = text ? JSON.parse(text) : {}
  } catch {
    throw new NexusApiError(response.status, 'invalid-json', `HTTP ${String(response.status)}`)
  }
  if (!response.ok) {
    const obj = typeof parsed === 'object' && parsed !== null ? parsed as { code?: unknown; message?: unknown; detail?: unknown } : {}
    const code = typeof obj.code === 'string' ? obj.code : `http-${String(response.status)}`
    const msg = typeof obj.message === 'string'
      ? obj.message
      : typeof obj.detail === 'string'
        ? obj.detail
        : `HTTP ${String(response.status)}`
    throw new NexusApiError(response.status, code, msg)
  }
  return parsed as T
}

export async function fetchBridgeStatus(fetcher: Fetcher = fetch): Promise<NexusBridgeStatus> {
  const res = await fetcher(NEXUS_STATUS_ROUTE, { headers: { accept: 'application/json' } })
  return readJson<NexusBridgeStatus>(res)
}

export async function fetchPapers(
  fetcher: Fetcher = fetch,
  query = '',
  limit = 20,
): Promise<NexusPapersResponse> {
  const params = new URLSearchParams({ limit: String(limit) })
  if (query.trim().length > 0) params.set('q', query.trim())
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/papers?${params.toString()}`, {
    headers: { accept: 'application/json' },
  })
  return readJson<NexusPapersResponse>(res)
}

export async function fetchPaperStats(fetcher: Fetcher = fetch): Promise<NexusPaperStatsResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/papers/stats`, {
    headers: { accept: 'application/json' },
  })
  return readJson<NexusPaperStatsResponse>(res)
}

export async function fetchPaperDetail(paperId: string, fetcher: Fetcher = fetch): Promise<NexusPaperItem> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/papers/${encodeURIComponent(paperId)}`, {
    headers: { accept: 'application/json' },
  })
  return readJson<NexusPaperItem>(res)
}

export async function fetchPaperDigest(
  paperId: string,
  fetcher: Fetcher = fetch,
): Promise<NexusPaperDigestResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/papers/${encodeURIComponent(paperId)}/digest`, {
    headers: { accept: 'application/json' },
  })
  return readJson<NexusPaperDigestResponse>(res)
}

export async function fetchPaperAlerts(fetcher: Fetcher = fetch): Promise<NexusPaperAlertsResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/proactive/paper-alerts`, {
    headers: { accept: 'application/json' },
  })
  return readJson<NexusPaperAlertsResponse>(res)
}

export async function fetchManuscripts(fetcher: Fetcher = fetch): Promise<NexusManuscriptsResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/paper-studio/manuscripts`, {
    headers: { accept: 'application/json' },
  })
  return readJson<NexusManuscriptsResponse>(res)
}

export async function auditManuscript(
  msId: string,
  fetcher: Fetcher = fetch,
): Promise<NexusManuscriptAuditResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/paper-studio/manuscripts/${encodeURIComponent(msId)}/audit`, {
    method: 'POST',
    headers: {
      accept: 'application/json',
      'content-type': 'application/json',
    },
    body: JSON.stringify({}),
  })
  return readJson<NexusManuscriptAuditResponse>(res)
}

export async function fetchGroupMeetingPackets(fetcher: Fetcher = fetch): Promise<NexusGroupMeetingPacketsResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/group-meeting/packets`, {
    headers: { accept: 'application/json' },
  })
  return readJson<NexusGroupMeetingPacketsResponse>(res)
}

export async function fetchMeetingDecks(fetcher: Fetcher = fetch): Promise<NexusMeetingDecksResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/group-meeting/pptx`, {
    headers: { accept: 'application/json' },
  })
  return readJson<NexusMeetingDecksResponse>(res)
}

export async function fetchProactiveReports(fetcher: Fetcher = fetch): Promise<NexusProactiveReportsResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/proactive/reports`, {
    headers: { accept: 'application/json' },
  })
  return readJson<NexusProactiveReportsResponse>(res)
}

export async function fetchImConnectorsStatus(fetcher: Fetcher = fetch): Promise<NexusImConnectorsStatusResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/im-bot/connectors/status`, {
    headers: { accept: 'application/json' },
  })
  return readJson<NexusImConnectorsStatusResponse>(res)
}

export async function fetchGpuNodes(fetcher: Fetcher = fetch): Promise<NexusGpuNodesResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/gpu-cluster/nodes`, {
    headers: { accept: 'application/json' },
  })
  return readJson<NexusGpuNodesResponse>(res)
}

export async function fetchGpuWatchdog(fetcher: Fetcher = fetch): Promise<NexusGpuWatchdogResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/gpu-cluster/watchdog`, {
    headers: { accept: 'application/json' },
  })
  return readJson<NexusGpuWatchdogResponse>(res)
}

export async function probeGpuClusterOnce(fetcher: Fetcher = fetch): Promise<NexusGpuClusterOverviewResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/gpu-cluster/cluster-overview`, {
    method: 'POST',
    headers: {
      accept: 'application/json',
      'content-type': 'application/json',
    },
    body: JSON.stringify({}),
  })
  return readJson<NexusGpuClusterOverviewResponse>(res)
}

export async function fetchQuotaOverview(fetcher: Fetcher = fetch): Promise<NexusQuotaOverviewResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/quota-center/overview`, {
    headers: { accept: 'application/json' },
  })
  return readJson<NexusQuotaOverviewResponse>(res)
}

export async function reconnectMcp(fetcher: Fetcher = fetch): Promise<NexusMcpStatus> {
  const res = await fetcher(NEXUS_MCP_RECONNECT_ROUTE, {
    method: 'POST',
    headers: { accept: 'application/json' },
  })
  return readJson<NexusMcpStatus>(res)
}

export async function fetchPaperZhCache(
  ids: readonly string[],
  fetcher: Fetcher = fetch,
): Promise<NexusPaperZhCacheResponse> {
  if (ids.length === 0) return { translations: {} }
  const params = new URLSearchParams({ ids: ids.join(',') })
  const res = await fetcher(`${NEXUS_PAPERS_ZH_CACHE_ROUTE}?${params.toString()}`, {
    headers: { accept: 'application/json' },
  })
  return readJson<NexusPaperZhCacheResponse>(res)
}

export async function translatePapersToZh(
  items: readonly NexusPaperTranslateItem[],
  fetcher: Fetcher = fetch,
): Promise<NexusPaperZhCacheResponse> {
  if (items.length === 0) return { translations: {} }
  const res = await fetcher(NEXUS_PAPERS_TRANSLATE_ROUTE, {
    method: 'POST',
    headers: {
      accept: 'application/json',
      'content-type': 'application/json',
    },
    body: JSON.stringify({ items }),
  })
  return readJson<NexusPaperZhCacheResponse>(res)
}

export async function generatePaperDigest(
  paperId: string,
  fetcher: Fetcher = fetch,
): Promise<NexusPaperDigestResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/papers/${encodeURIComponent(paperId)}/digest`, {
    method: 'POST',
    headers: {
      accept: 'application/json',
      'content-type': 'application/json',
    },
    body: JSON.stringify({}),
  })
  return readJson<NexusPaperDigestResponse>(res)
}
