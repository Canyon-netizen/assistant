/** Typed HTTP client helpers over `@nexus/dsh-host-nexus-bridge` document-relative routes. */
import {
  NEXUS_API_PREFIX_ROUTE,
  NEXUS_BACKEND_RESTART_ROUTE,
  NEXUS_MCP_RECONNECT_ROUTE,
  NEXUS_PAPERS_TRANSLATE_ROUTE,
  NEXUS_PAPERS_ZH_CACHE_ROUTE,
  NEXUS_STATUS_ROUTE,
  type NexusArxivPullStatusResponse,
  type NexusBackendSupervisorStatus,
  type NexusBrainstormMapDetailResponse,
  type NexusBrainstormMapsResponse,
  type NexusBridgeStatus,
  type NexusCompareMatrixItem,
  type NexusCompareMatrixListResponse,
  type NexusDailyTodoUpdate,
  type NexusDailyTodosResponse,
  type NexusFeishuQrPollResponse,
  type NexusFeishuQrStartResponse,
  type NexusGpuClusterOverviewResponse,
  type NexusGpuNodesResponse,
  type NexusGpuWatchdogResponse,
  type NexusGroupMeetingPacketsResponse,
  type NexusImChannelConfig,
  type NexusImConfigResponse,
  type NexusImConnectorsStatusResponse,
  type NexusImEventsResponse,
  type NexusLatexAuditListResponse,
  type NexusManuscriptAuditResponse,
  type NexusManuscriptItem,
  type NexusManuscriptsResponse,
  type NexusMcpStatus,
  type NexusMeetingDecksResponse,
  type NexusPaperAlertsResponse,
  type NexusPaperBodyGrade,
  type NexusPaperDigestResponse,
  type NexusPaperItem,
  type NexusPapersResponse,
  type NexusPaperStatsResponse,
  type NexusPaperSubscriptionsResponse,
  type NexusPaperTranslateItem,
  type NexusPaperZhCacheResponse,
  type NexusProactiveReportsResponse,
  type NexusQuotaOverviewResponse,
  type NexusResearchProjectItem,
  type NexusResearchProjectsResponse,
  type NexusScheduledTasksResponse,
  type NexusAcademicPromptsResponse,
  type NexusBudgetStatusResponse,
  type NexusEfficiencySummaryResponse,
  type NexusFigureAdviseResponse,
  type NexusFigureRenderResponse,
  type NexusFormatTemplateItem,
  type NexusPaperDuplicatesResponse,
  type NexusPermissionsPolicyResponse,
  type NexusPersonalMemoryResponse,
  type NexusRebuttalDocItem,
  type NexusSubagentsOverviewResponse,
  type NexusSubmissionCheckItem,
  type NexusSuperAgentOverviewResponse,
  type NexusWorkflowApproval,
  type NexusWorkflowRunItem,
  type NexusWorkflowSummaryItem,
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

export async function readJson<T>(response: Response): Promise<T> {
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

export async function fetchBridgeStatus(fetcher: Fetcher = fetch, signal?: AbortSignal): Promise<NexusBridgeStatus> {
  const res = await fetcher(NEXUS_STATUS_ROUTE, { headers: { accept: 'application/json' }, signal: signal ?? null })
  const status = await readJson<NexusBridgeStatus>(res)
  if (typeof status?.backend?.reachable !== 'boolean' || typeof status.mcp?.state !== 'string') {
    throw new NexusApiError(res.status, 'invalid-bridge-status', 'Invalid research bridge status')
  }
  return status
}

/** Restart the owned backend, or report the state of the configured port. */
export async function restartResearchBackend(fetcher: Fetcher = fetch): Promise<NexusBackendSupervisorStatus> {
  const res = await fetcher(NEXUS_BACKEND_RESTART_ROUTE, { method: 'POST', headers: { accept: 'application/json' } })
  return readJson<NexusBackendSupervisorStatus>(res)
}

/** Article selection sent to the library list API. */
export interface PaperListFilters {
  readonly bodyGrade?: NexusPaperBodyGrade | undefined
  readonly added?: string | undefined
  readonly sort?: 'research' | undefined
}

/**
 * Search the local paper library and obtain counts for the available filters.
 * @param fetcher The workbench request client.
 * @param query The user's keyword query.
 * @param limit The maximum number of papers to return.
 * @param filters Exact body grade and backend-local intake day.
 * @returns The matching papers, available filter counts, and reported English query expansion.
 */
export async function fetchPapers(
  fetcher: Fetcher = fetch,
  query = '',
  limit = 20,
  filters: PaperListFilters = {},
): Promise<NexusPapersResponse> {
  const text = query.trim()
  async function fetchScope(scope?: 'metadata' | 'combined'): Promise<NexusPapersResponse> {
    const params = new URLSearchParams({ limit: String(limit) })
    if (text) params.set('q', text)
    if (scope) params.set('scope', scope)
    if (filters.sort) params.set('sort', filters.sort)
    if (filters.bodyGrade) params.set('body_grade', filters.bodyGrade)
    if (filters.added) params.set('added', filters.added)
    const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/papers?${params.toString()}`, {
      headers: { accept: 'application/json' },
    })
    return readJson<NexusPapersResponse>(res)
  }

  if (filters.sort === 'research') {
    const ranked = await fetchScope('combined')
    if (!ranked.research_rank || (ranked.degraded && ranked.papers.length === 0)) {
      throw new NexusApiError(503, 'research-ranking-unavailable', 'The library did not return a research ranking')
    }
    return ranked
  }
  if (!text) {
    const list = await fetchScope()
    if (list.degraded && !list.papers?.length) {
      throw new NexusApiError(503, 'paper-library-unavailable', 'The local paper library could not be read')
    }
    return list
  }

  const results = await Promise.allSettled([fetchScope('metadata'), fetchScope()])
  const groups = results.map(result => result.status === 'fulfilled' ? result.value.papers ?? [] : [])
  const matched = new Map<string, NexusPaperItem>()
  // Read the body evidence before interleaving results, which may stop at the display limit.
  const fullTextHits = new Map((groups[1] ?? []).flatMap(paper => paper.hit ? [[paper.id, paper.hit] as const] : []))
  // Leave room for both title/abstract matches and independently ranked full-text matches.
  for (let index = 0; index < limit && matched.size < limit; index++) {
    for (const group of groups) {
      const paper = group[index]
      if (paper && matched.size < limit && !matched.has(paper.id)) {
        const hit = fullTextHits.get(paper.id)
        matched.set(paper.id, hit && !paper.hit ? { ...paper, hit } : paper)
      }
    }
  }

  const degraded = results.some(result => result.status === 'rejected' || result.value.degraded)
  if (degraded && matched.size === 0) {
    throw new NexusApiError(503, 'paper-search-incomplete', 'Local paper search could not finish')
  }
  const fullText = results[1].status === 'fulfilled' ? results[1].value : undefined
  const facets = fullText?.facets
  const hitSummary = fullText?.degraded ? undefined : fullText?.hit_summary
  const bridgeNotes = new Set(results.flatMap(result =>
    result.status === 'fulfilled' && result.value.zh_bridge ? [result.value.zh_bridge] : []))
  return {
    status: 'ok',
    degraded,
    papers: [...matched.values()],
    count: matched.size,
    ...(facets ? { facets } : {}),
    ...(hitSummary ? { hit_summary: hitSummary } : {}),
    ...(bridgeNotes.size > 0 ? { zh_bridge: [...bridgeNotes].join('、') } : {}),
  }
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

export async function fetchImConnectorsStatus(fetcher: Fetcher = fetch, signal?: AbortSignal): Promise<NexusImConnectorsStatusResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/im-bot/connectors/status`, {
    headers: { accept: 'application/json' },
    ...(signal ? { signal } : {}),
  })
  return readJson<NexusImConnectorsStatusResponse>(res)
}

export async function fetchGpuNodes(fetcher: Fetcher = fetch): Promise<NexusGpuNodesResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/gpu-cluster/nodes`, {
    headers: { accept: 'application/json' },
  })
  return readJson<NexusGpuNodesResponse>(res)
}

export async function fetchGpuWatchdog(fetcher: Fetcher = fetch, signal?: AbortSignal): Promise<NexusGpuWatchdogResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/gpu-cluster/watchdog`, {
    headers: { accept: 'application/json' },
    ...(signal ? { signal } : {}),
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

export async function fetchImConfig(fetcher: Fetcher = fetch): Promise<NexusImConfigResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/im-bot/config`, {
    headers: { accept: 'application/json' },
  })
  return readJson<NexusImConfigResponse>(res)
}

export async function saveImConfig(
  channels: Readonly<Record<string, NexusImChannelConfig>>,
  fetcher: Fetcher = fetch,
): Promise<NexusImConfigResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/im-bot/config`, {
    method: 'PUT',
    headers: {
      accept: 'application/json',
      'content-type': 'application/json',
    },
    body: JSON.stringify({ channels }),
  })
  return readJson<NexusImConfigResponse>(res)
}

export async function startFeishuQrSetup(
  brand: 'feishu' | 'lark',
  autoStart = true,
  fetcher: Fetcher = fetch,
): Promise<NexusFeishuQrStartResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/im-bot/feishu/qr-setup/start`, {
    method: 'POST',
    headers: {
      accept: 'application/json',
      'content-type': 'application/json',
    },
    body: JSON.stringify({ brand, auto_start: autoStart }),
  })
  return readJson<NexusFeishuQrStartResponse>(res)
}

export async function pollFeishuQrSetup(
  sessionId: string,
  fetcher: Fetcher = fetch,
): Promise<NexusFeishuQrPollResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/im-bot/feishu/qr-setup/poll/${encodeURIComponent(sessionId)}`, {
    headers: { accept: 'application/json' },
  })
  return readJson<NexusFeishuQrPollResponse>(res)
}

export async function cancelFeishuQrSetup(
  sessionId: string,
  fetcher: Fetcher = fetch,
): Promise<Record<string, unknown>> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/im-bot/feishu/qr-setup/cancel`, {
    method: 'POST',
    headers: {
      accept: 'application/json',
      'content-type': 'application/json',
    },
    body: JSON.stringify({ session_id: sessionId }),
  })
  return readJson<Record<string, unknown>>(res)
}

export async function controlImConnector(
  channel: 'feishu' | 'telegram' | 'wecom',
  action: 'start' | 'stop',
  fetcher: Fetcher = fetch,
): Promise<Record<string, unknown>> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/im-bot/connectors/${channel}/${action}`, {
    method: 'POST',
    headers: { accept: 'application/json' },
  })
  return readJson<Record<string, unknown>>(res)
}

export async function catchupFeishuMessages(fetcher: Fetcher = fetch): Promise<Record<string, unknown>> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/im-bot/connectors/feishu/catchup`, {
    method: 'POST',
    headers: { accept: 'application/json' },
  })
  return readJson<Record<string, unknown>>(res)
}

export async function sendImPushTest(
  channel: 'feishu' | 'telegram',
  fetcher: Fetcher = fetch,
): Promise<Record<string, unknown>> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/im-bot/push-test`, {
    method: 'POST',
    headers: {
      accept: 'application/json',
      'content-type': 'application/json',
    },
    body: JSON.stringify({ channel }),
  })
  return readJson<Record<string, unknown>>(res)
}

export async function fetchImEvents(fetcher: Fetcher = fetch): Promise<NexusImEventsResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/im-bot/events`, {
    headers: { accept: 'application/json' },
  })
  return readJson<NexusImEventsResponse>(res)
}

export async function fetchDailyTodos(fetcher: Fetcher = fetch): Promise<NexusDailyTodosResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/daily-todos`, {
    headers: { accept: 'application/json' },
  })
  return readJson<NexusDailyTodosResponse>(res)
}

export async function createDailyTodo(
  title: string,
  dueTime?: string,
  fetcher: Fetcher = fetch,
): Promise<Record<string, unknown>> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/daily-todos`, {
    method: 'POST',
    headers: {
      accept: 'application/json',
      'content-type': 'application/json',
    },
    body: JSON.stringify(dueTime ? { title, due_time: dueTime } : { title }),
  })
  return readJson<Record<string, unknown>>(res)
}

export async function updateDailyTodo(
  taskId: string,
  patch: NexusDailyTodoUpdate,
  fetcher: Fetcher = fetch,
): Promise<void> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/proactive/task-reminders/${encodeURIComponent(taskId)}`, {
    method: 'PATCH',
    headers: { accept: 'application/json', 'content-type': 'application/json' },
    body: JSON.stringify(patch),
  })
  await readJson<unknown>(res)
}

export async function actOnTodoRecommendation(
  recId: string,
  action: 'accept' | 'dismiss',
  fetcher: Fetcher = fetch,
): Promise<Record<string, unknown>> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/daily-todos/recommendations/${encodeURIComponent(recId)}/${action}`, {
    method: 'POST',
    headers: {
      accept: 'application/json',
      'content-type': 'application/json',
    },
    body: JSON.stringify({}),
  })
  return readJson<Record<string, unknown>>(res)
}

export async function generateDailyBriefing(fetcher: Fetcher = fetch): Promise<Record<string, unknown>> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/daily-todos/briefing/generate`, {
    method: 'POST',
    headers: {
      accept: 'application/json',
      'content-type': 'application/json',
    },
    body: JSON.stringify({}),
  })
  return readJson<Record<string, unknown>>(res)
}

export async function fetchScheduledTasks(fetcher: Fetcher = fetch): Promise<NexusScheduledTasksResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/scheduled-tasks`, {
    headers: { accept: 'application/json' },
  })
  return readJson<NexusScheduledTasksResponse>(res)
}

export async function createScheduledTask(
  payload: {
    name: string
    action_kind: string
    schedule_kind: 'daily'
    time_of_day: string
    action_params?: { task_title?: string; message?: string }
  },
  fetcher: Fetcher = fetch,
): Promise<Record<string, unknown>> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/scheduled-tasks`, {
    method: 'POST',
    headers: {
      accept: 'application/json',
      'content-type': 'application/json',
    },
    body: JSON.stringify(payload),
  })
  return readJson<Record<string, unknown>>(res)
}

export async function updateScheduledTask(
  jobId: string,
  patch: { enabled?: boolean },
  fetcher: Fetcher = fetch,
): Promise<Record<string, unknown>> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/scheduled-tasks/${encodeURIComponent(jobId)}`, {
    method: 'PATCH',
    headers: {
      accept: 'application/json',
      'content-type': 'application/json',
    },
    body: JSON.stringify(patch),
  })
  return readJson<Record<string, unknown>>(res)
}

export async function deleteScheduledTask(
  jobId: string,
  fetcher: Fetcher = fetch,
): Promise<Record<string, unknown>> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/scheduled-tasks/${encodeURIComponent(jobId)}`, {
    method: 'DELETE',
    headers: { accept: 'application/json' },
  })
  return readJson<Record<string, unknown>>(res)
}

export async function runScheduledTaskNow(
  jobId: string,
  fetcher: Fetcher = fetch,
): Promise<Record<string, unknown>> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/scheduled-tasks/${encodeURIComponent(jobId)}/run`, {
    method: 'POST',
    headers: { accept: 'application/json' },
  })
  return readJson<Record<string, unknown>>(res)
}

export async function fetchResearchProjects(fetcher: Fetcher = fetch): Promise<NexusResearchProjectsResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/research-projects`, {
    headers: { accept: 'application/json' },
  })
  return readJson<NexusResearchProjectsResponse>(res)
}

export async function createResearchProject(
  payload: { title: string; stage: string; objective?: string },
  fetcher: Fetcher = fetch,
): Promise<{ project: NexusResearchProjectItem }> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/research-projects`, {
    method: 'POST',
    headers: {
      accept: 'application/json',
      'content-type': 'application/json',
    },
    body: JSON.stringify(payload),
  })
  return readJson<{ project: NexusResearchProjectItem }>(res)
}

export interface ProjectObjectiveDraft {
  readonly status: 'ok'
  readonly objective: string
  readonly highlights: readonly string[]
  readonly provider: string
  readonly model: string
}

export async function generateProjectObjective(
  payload: { draft_text: string; title: string; stage: string; project_id?: string },
  fetcher: Fetcher,
  signal: AbortSignal,
): Promise<ProjectObjectiveDraft> {
  const response = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/research-projects/objective-draft`, {
    method: 'POST',
    headers: { accept: 'application/json', 'content-type': 'application/json' },
    body: JSON.stringify(payload),
    signal,
  })
  const draft = await readJson<ProjectObjectiveDraft>(response)
  if (draft?.status !== 'ok' || typeof draft.objective !== 'string' || !draft.objective.trim()
    || draft.objective.length > 3000 || !Array.isArray(draft.highlights)
    || draft.highlights.some(item => typeof item !== 'string')
    || typeof draft.provider !== 'string' || typeof draft.model !== 'string') {
    throw new NexusApiError(502, 'invalid-objective-draft', 'Invalid objective draft')
  }
  return draft
}

export async function updateResearchProject(
  projectId: string,
  patch: { stage?: string; status?: string; objective?: string; revision?: number },
  fetcher: Fetcher = fetch,
): Promise<Record<string, unknown>> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/research-projects/${encodeURIComponent(projectId)}`, {
    method: 'PATCH',
    headers: {
      accept: 'application/json',
      'content-type': 'application/json',
    },
    body: JSON.stringify(patch),
  })
  return readJson<Record<string, unknown>>(res)
}

export async function deleteResearchProject(
  projectId: string,
  fetcher: Fetcher = fetch,
): Promise<Record<string, unknown>> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/research-projects/${encodeURIComponent(projectId)}`, {
    method: 'DELETE',
    headers: { accept: 'application/json' },
  })
  return readJson<Record<string, unknown>>(res)
}

export async function createManuscript(
  payload: { title: string; venue?: string },
  fetcher: Fetcher = fetch,
): Promise<{ manuscript: NexusManuscriptItem }> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/paper-studio/manuscripts`, {
    method: 'POST',
    headers: {
      accept: 'application/json',
      'content-type': 'application/json',
    },
    body: JSON.stringify(payload),
  })
  return readJson<{ manuscript: NexusManuscriptItem }>(res)
}

export async function fetchManuscriptDetail(
  msId: string,
  fetcher: Fetcher = fetch,
): Promise<{ manuscript: NexusManuscriptItem }> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/paper-studio/manuscripts/${encodeURIComponent(msId)}`, {
    headers: { accept: 'application/json' },
  })
  return readJson<{ manuscript: NexusManuscriptItem }>(res)
}

export async function updateManuscript(
  msId: string,
  payload: {
    expected_revision: number
    title?: string
    venue?: string
    sections?: Readonly<Record<string, string>>
    bibtex?: string
  },
  fetcher: Fetcher = fetch,
): Promise<{ manuscript: NexusManuscriptItem }> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/paper-studio/manuscripts/${encodeURIComponent(msId)}`, {
    method: 'PUT',
    headers: {
      accept: 'application/json',
      'content-type': 'application/json',
    },
    body: JSON.stringify(payload),
  })
  return readJson<{ manuscript: NexusManuscriptItem }>(res)
}

export async function deleteManuscript(
  msId: string,
  expectedRevision: number,
  fetcher: Fetcher = fetch,
): Promise<{ deleted: string }> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/paper-studio/manuscripts/${encodeURIComponent(msId)}?expected_revision=${String(expectedRevision)}`, {
    method: 'DELETE',
    headers: { accept: 'application/json' },
  })
  return readJson<{ deleted: string }>(res)
}

export async function redteamManuscript(
  msId: string,
  section: string,
  persona: 'strict_geometry' | 'benchmark_auditor' | 'method_novelty',
  fetcher: Fetcher = fetch,
): Promise<{ critiques: readonly unknown[] }> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/paper-studio/manuscripts/${encodeURIComponent(msId)}/redteam`, {
    method: 'POST',
    headers: {
      accept: 'application/json',
      'content-type': 'application/json',
    },
    body: JSON.stringify({ section, reviewer_persona: persona, use_llm: false }),
  })
  return readJson<{ critiques: readonly unknown[] }>(res)
}

export async function undoManuscript(
  msId: string,
  expectedRevision: number,
  fetcher: Fetcher = fetch,
): Promise<{ manuscript: NexusManuscriptItem }> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/paper-studio/manuscripts/${encodeURIComponent(msId)}/undo`, {
    method: 'POST',
    headers: {
      accept: 'application/json',
      'content-type': 'application/json',
    },
    body: JSON.stringify({ expected_revision: expectedRevision }),
  })
  return readJson<{ manuscript: NexusManuscriptItem }>(res)
}

export function manuscriptExportUrl(msId: string): string {
  return `${NEXUS_API_PREFIX_ROUTE}/paper-studio/manuscripts/${encodeURIComponent(msId)}/export?format=zip`
}

export function packetExportUrl(packetId: string, format: 'md' | 'slides' = 'md'): string {
  return `${NEXUS_API_PREFIX_ROUTE}/group-meeting/packets/${encodeURIComponent(packetId)}/export?format=${format}`
}

export function deckDownloadUrl(deckId: string): string {
  return `${NEXUS_API_PREFIX_ROUTE}/group-meeting/pptx/${encodeURIComponent(deckId)}/download`
}

export async function fetchLatexAudits(fetcher: Fetcher = fetch): Promise<NexusLatexAuditListResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/latex/citation-audit`, {
    headers: { accept: 'application/json' },
  })
  return readJson<NexusLatexAuditListResponse>(res)
}

export async function runLatexCitationAudit(
  payload: { tex_content: string; bib_content?: string; title?: string },
  fetcher: Fetcher = fetch,
): Promise<Record<string, unknown>> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/latex/citation-audit`, {
    method: 'POST',
    headers: {
      accept: 'application/json',
      'content-type': 'application/json',
    },
    body: JSON.stringify(payload),
  })
  return readJson<Record<string, unknown>>(res)
}

export function latexAuditExportUrl(auditId: string): string {
  return `${NEXUS_API_PREFIX_ROUTE}/latex/citation-audit/${encodeURIComponent(auditId)}/export`
}

export async function fetchBrainstormMaps(fetcher: Fetcher = fetch): Promise<NexusBrainstormMapsResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/brainstorm/maps`, {
    headers: { accept: 'application/json' },
  })
  return readJson<NexusBrainstormMapsResponse>(res)
}

export async function createBrainstormMap(
  payload: { title: string; topic?: string },
  fetcher: Fetcher = fetch,
): Promise<NexusBrainstormMapDetailResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/brainstorm/maps`, {
    method: 'POST',
    headers: {
      accept: 'application/json',
      'content-type': 'application/json',
    },
    body: JSON.stringify(payload),
  })
  return readJson<NexusBrainstormMapDetailResponse>(res)
}

export async function fetchBrainstormMapDetail(
  mapId: string,
  fetcher: Fetcher = fetch,
): Promise<NexusBrainstormMapDetailResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/brainstorm/maps/${encodeURIComponent(mapId)}`, {
    headers: { accept: 'application/json' },
  })
  return readJson<NexusBrainstormMapDetailResponse>(res)
}

export async function addBrainstormNode(
  mapId: string,
  payload: { parent_id: string; title: string; summary?: string; kind?: string },
  fetcher: Fetcher = fetch,
): Promise<Record<string, unknown>> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/brainstorm/maps/${encodeURIComponent(mapId)}/nodes`, {
    method: 'POST',
    headers: {
      accept: 'application/json',
      'content-type': 'application/json',
    },
    body: JSON.stringify(payload),
  })
  return readJson<Record<string, unknown>>(res)
}

export async function deleteBrainstormNode(
  mapId: string,
  nodeId: string,
  fetcher: Fetcher = fetch,
): Promise<Record<string, unknown>> {
  const res = await fetcher(
    `${NEXUS_API_PREFIX_ROUTE}/brainstorm/maps/${encodeURIComponent(mapId)}/nodes/${encodeURIComponent(nodeId)}`,
    { method: 'DELETE', headers: { accept: 'application/json' } },
  )
  return readJson<Record<string, unknown>>(res)
}

export async function promoteBrainstormNode(
  mapId: string,
  nodeId: string,
  stage = 'framing',
  fetcher: Fetcher = fetch,
): Promise<Record<string, unknown>> {
  const res = await fetcher(
    `${NEXUS_API_PREFIX_ROUTE}/brainstorm/maps/${encodeURIComponent(mapId)}/nodes/${encodeURIComponent(nodeId)}/promote`,
    {
      method: 'POST',
      headers: {
        accept: 'application/json',
        'content-type': 'application/json',
      },
      body: JSON.stringify({ stage }),
    },
  )
  return readJson<Record<string, unknown>>(res)
}

export async function fetchCompareMatrices(fetcher: Fetcher = fetch): Promise<NexusCompareMatrixListResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/papers/compare-matrix`, {
    headers: { accept: 'application/json' },
  })
  return readJson<NexusCompareMatrixListResponse>(res)
}

export async function fetchCompareMatrixDetail(
  matrixId: string,
  fetcher: Fetcher = fetch,
): Promise<NexusCompareMatrixItem> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/papers/compare-matrix/${encodeURIComponent(matrixId)}`, {
    headers: { accept: 'application/json' },
  })
  return readJson<NexusCompareMatrixItem>(res)
}

export function compareMatrixExportUrl(matrixId: string): string {
  return `${NEXUS_API_PREFIX_ROUTE}/papers/compare-matrix/${encodeURIComponent(matrixId)}/export`
}

export async function fetchArxivPullStatus(fetcher: Fetcher = fetch): Promise<NexusArxivPullStatusResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/arxiv/pull/status`, {
    headers: { accept: 'application/json' },
  })
  return readJson<NexusArxivPullStatusResponse>(res)
}

export async function startArxivPull(fetcher: Fetcher = fetch): Promise<Record<string, unknown>> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/arxiv/pull/start`, {
    method: 'POST',
    headers: { accept: 'application/json', 'content-type': 'application/json' },
    body: JSON.stringify({}),
  })
  return readJson<Record<string, unknown>>(res)
}

export async function cancelArxivPull(fetcher: Fetcher = fetch): Promise<Record<string, unknown>> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/arxiv/pull/cancel`, {
    method: 'POST',
    headers: { accept: 'application/json', 'content-type': 'application/json' },
    body: JSON.stringify({}),
  })
  return readJson<Record<string, unknown>>(res)
}

export async function fetchPaperSubscriptions(fetcher: Fetcher = fetch): Promise<NexusPaperSubscriptionsResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/proactive/paper-subscriptions`, {
    headers: { accept: 'application/json' },
  })
  return readJson<NexusPaperSubscriptionsResponse>(res)
}

// ── Phase 3: Orchestration, Knowledge Assets, Budget/Efficiency & Writing Extras ──

export async function fetchSuperAgentOverview(fetcher: Fetcher = fetch): Promise<NexusSuperAgentOverviewResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/superagent/overview`, { headers: { accept: 'application/json' } })
  return readJson<NexusSuperAgentOverviewResponse>(res)
}

export async function dispatchSuperAgentTask(text: string, fetcher: Fetcher = fetch): Promise<Record<string, unknown>> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/superagent/dispatch`, {
    method: 'POST',
    headers: { accept: 'application/json', 'content-type': 'application/json' },
    body: JSON.stringify({ text, channel: 'web_ui' }),
  })
  return readJson<Record<string, unknown>>(res)
}

export async function cancelSuperAgentTask(taskId: string, fetcher: Fetcher = fetch): Promise<Record<string, unknown>> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/superagent/tasks/${encodeURIComponent(taskId)}/cancel`, {
    method: 'POST',
    headers: { accept: 'application/json', 'content-type': 'application/json' },
    body: JSON.stringify({}),
  })
  return readJson<Record<string, unknown>>(res)
}

export async function decideSuperAgentApproval(
  approvalId: string,
  decision: 'approve' | 'reject' | 'request_revision',
  note = '',
  fetcher: Fetcher = fetch,
): Promise<Record<string, unknown>> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/superagent/approvals/${encodeURIComponent(approvalId)}/decide`, {
    method: 'POST',
    headers: { accept: 'application/json', 'content-type': 'application/json' },
    body: JSON.stringify({ decision, note }),
  })
  return readJson<Record<string, unknown>>(res)
}

export async function sweepSuperAgentWatchdog(fetcher: Fetcher = fetch): Promise<Record<string, unknown>> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/superagent/watchdog/sweep`, {
    method: 'POST',
    headers: { accept: 'application/json', 'content-type': 'application/json' },
    body: JSON.stringify({}),
  })
  return readJson<Record<string, unknown>>(res)
}

export async function fetchPermissionsPolicy(fetcher: Fetcher = fetch): Promise<NexusPermissionsPolicyResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/permissions/policy`, { headers: { accept: 'application/json' } })
  return readJson<NexusPermissionsPolicyResponse>(res)
}

export async function updatePermissionsPolicy(
  patch: Partial<{ default_mode: string; enforce_workspace_boundary: boolean; background_readonly: boolean }>,
  fetcher: Fetcher = fetch,
): Promise<NexusPermissionsPolicyResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/permissions/policy`, {
    method: 'PUT',
    headers: { accept: 'application/json', 'content-type': 'application/json' },
    body: JSON.stringify(patch),
  })
  return readJson<NexusPermissionsPolicyResponse>(res)
}

export async function resetPermissionsPolicy(fetcher: Fetcher = fetch): Promise<NexusPermissionsPolicyResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/permissions/policy/reset`, {
    method: 'POST',
    headers: { accept: 'application/json', 'content-type': 'application/json' },
    body: JSON.stringify({}),
  })
  return readJson<NexusPermissionsPolicyResponse>(res)
}

export async function evaluatePermissionCommand(
  command: string,
  mode?: string,
  fetcher: Fetcher = fetch,
): Promise<Record<string, unknown>> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/permissions/evaluate`, {
    method: 'POST',
    headers: { accept: 'application/json', 'content-type': 'application/json' },
    body: JSON.stringify({ command, ...(mode ? { mode } : {}) }),
  })
  return readJson<Record<string, unknown>>(res)
}

export async function fetchSubagentsOverview(fetcher: Fetcher = fetch): Promise<NexusSubagentsOverviewResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/subagents/overview`, { headers: { accept: 'application/json' } })
  return readJson<NexusSubagentsOverviewResponse>(res)
}

export async function createSubagent(
  payload: { name: string; role: string; provider?: string; model?: string },
  fetcher: Fetcher = fetch,
): Promise<Record<string, unknown>> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/subagents/agents`, {
    method: 'POST',
    headers: { accept: 'application/json', 'content-type': 'application/json' },
    body: JSON.stringify(payload),
  })
  return readJson<Record<string, unknown>>(res)
}

export async function runSubagent(agentId: string, task: string, fetcher: Fetcher = fetch): Promise<Record<string, unknown>> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/subagents/agents/${encodeURIComponent(agentId)}/run`, {
    method: 'POST',
    headers: { accept: 'application/json', 'content-type': 'application/json' },
    body: JSON.stringify({ task }),
  })
  return readJson<Record<string, unknown>>(res)
}

export async function createSubagentSquad(
  payload: { name: string; member_agent_ids: string[]; description?: string },
  fetcher: Fetcher = fetch,
): Promise<Record<string, unknown>> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/subagents/squads`, {
    method: 'POST',
    headers: { accept: 'application/json', 'content-type': 'application/json' },
    body: JSON.stringify(payload),
  })
  return readJson<Record<string, unknown>>(res)
}

export async function runSubagentSquad(squadId: string, task: string, fetcher: Fetcher = fetch): Promise<Record<string, unknown>> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/subagents/squads/${encodeURIComponent(squadId)}/run`, {
    method: 'POST',
    headers: { accept: 'application/json', 'content-type': 'application/json' },
    body: JSON.stringify({ task }),
  })
  return readJson<Record<string, unknown>>(res)
}

export async function cancelSubagentRun(runId: string, fetcher: Fetcher = fetch): Promise<Record<string, unknown>> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/subagents/runs/${encodeURIComponent(runId)}/cancel`, {
    method: 'POST',
    headers: { accept: 'application/json', 'content-type': 'application/json' },
    body: JSON.stringify({}),
  })
  return readJson<Record<string, unknown>>(res)
}

export async function fetchWorkflows(
  fetcher: Fetcher = fetch,
): Promise<{ templates?: readonly NexusWorkflowSummaryItem[]; workflows?: readonly NexusWorkflowSummaryItem[] }> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/workflows`, { headers: { accept: 'application/json' } })
  return readJson<{ templates?: readonly NexusWorkflowSummaryItem[]; workflows?: readonly NexusWorkflowSummaryItem[] }>(res)
}

export async function fetchWorkflowRuns(
  fetcher: Fetcher = fetch, status?: 'pending' | 'running',
): Promise<{ runs: readonly NexusWorkflowRunItem[] }> {
  const query = status === undefined ? '' : `?status=${status}&limit=100`
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/workflows/runs${query}`, { headers: { accept: 'application/json' } })
  return readJson<{ runs: readonly NexusWorkflowRunItem[] }>(res)
}

export async function fetchWorkflowRun(
  runId: string,
  fetcher: Fetcher = fetch,
  signal?: AbortSignal,
): Promise<NexusWorkflowRunItem> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/workflows/runs/${encodeURIComponent(runId)}`, {
    headers: { accept: 'application/json' }, signal: signal ?? null,
  })
  const run = await readJson<NexusWorkflowRunItem>(res)
  if (run?.run_id !== runId || typeof run.status !== 'string') {
    throw new NexusApiError(502, 'invalid-workflow-run', 'Invalid workflow run status')
  }
  return run
}

export async function decideWorkflowApproval(
  runId: string, approval: NexusWorkflowApproval, approved: boolean, fetcher: Fetcher,
): Promise<void> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/workflows/runs/${encodeURIComponent(runId)}/approval`, {
    method: 'POST',
    headers: { accept: 'application/json', 'content-type': 'application/json' },
    body: JSON.stringify({ step_id: approval.step_id, request_id: approval.request_id, approved }),
  })
  const receipt = await readJson<{ status: string; run_id: string }>(res)
  if (receipt?.status !== 'decision_received' || receipt.run_id !== runId) {
    throw new NexusApiError(res.status, 'invalid-workflow-decision', 'Invalid workflow approval receipt.')
  }
}

export async function runWorkflowByName(
  name: string,
  params: Record<string, unknown>,
  fetcher: Fetcher = fetch,
): Promise<NexusWorkflowRunItem> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/workflows/${encodeURIComponent(name)}/run`, {
    method: 'POST',
    headers: { accept: 'application/json', 'content-type': 'application/json' },
    body: JSON.stringify({ params, async: true, interactive_human: true }),
  })
  return readJson<NexusWorkflowRunItem>(res)
}

export async function stopWorkflowRun(runId: string, fetcher: Fetcher = fetch): Promise<Record<string, unknown>> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/workflows/runs/${encodeURIComponent(runId)}/stop`, {
    method: 'POST',
    headers: { accept: 'application/json', 'content-type': 'application/json' },
    body: JSON.stringify({}),
  })
  return readJson<Record<string, unknown>>(res)
}

export async function fetchAcademicPrompts(fetcher: Fetcher = fetch): Promise<NexusAcademicPromptsResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/academic/prompts`, { headers: { accept: 'application/json' } })
  return readJson<NexusAcademicPromptsResponse>(res)
}

export async function installMcodeAcademicSkills(fetcher: Fetcher = fetch): Promise<Record<string, unknown>> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/academic/prompts/install-mcode-skills`, {
    method: 'POST',
    headers: { accept: 'application/json', 'content-type': 'application/json' },
    body: JSON.stringify({}),
  })
  return readJson<Record<string, unknown>>(res)
}

export async function fetchFormatTemplates(fetcher: Fetcher = fetch): Promise<{ templates: readonly NexusFormatTemplateItem[] }> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/format-templates`, { headers: { accept: 'application/json' } })
  return readJson<{ templates: readonly NexusFormatTemplateItem[] }>(res)
}

export async function previewFormatTemplate(
  templateId: string,
  fetcher: Fetcher = fetch,
): Promise<{ markdown: string; template: NexusFormatTemplateItem }> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/format-templates/${encodeURIComponent(templateId)}/preview`, {
    method: 'POST',
    headers: { accept: 'application/json', 'content-type': 'application/json' },
    body: JSON.stringify({}),
  })
  return readJson<{ markdown: string; template: NexusFormatTemplateItem }>(res)
}

export async function applyFormatTemplatePreset(
  templateId: string,
  presetId: string,
  fetcher: Fetcher = fetch,
): Promise<{ markdown: string; template: NexusFormatTemplateItem }> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/format-templates/${encodeURIComponent(templateId)}/preset`, {
    method: 'POST',
    headers: { accept: 'application/json', 'content-type': 'application/json' },
    body: JSON.stringify({ preset_id: presetId }),
  })
  return readJson<{ markdown: string; template: NexusFormatTemplateItem }>(res)
}

export async function resetFormatTemplate(
  templateId: string,
  fetcher: Fetcher = fetch,
): Promise<{ markdown: string; template: NexusFormatTemplateItem }> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/format-templates/${encodeURIComponent(templateId)}/reset`, {
    method: 'POST',
    headers: { accept: 'application/json', 'content-type': 'application/json' },
    body: JSON.stringify({}),
  })
  return readJson<{ markdown: string; template: NexusFormatTemplateItem }>(res)
}

export async function fetchPersonalMemory(fetcher: Fetcher = fetch): Promise<NexusPersonalMemoryResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/personal-memory`, { headers: { accept: 'application/json' } })
  return readJson<NexusPersonalMemoryResponse>(res)
}

export async function updatePersonalMemorySettings(
  settings: { enabled?: boolean; auto_record?: boolean },
  fetcher: Fetcher = fetch,
): Promise<NexusPersonalMemoryResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/personal-memory/settings`, {
    method: 'PUT',
    headers: { accept: 'application/json', 'content-type': 'application/json' },
    body: JSON.stringify(settings),
  })
  return readJson<NexusPersonalMemoryResponse>(res)
}

export async function savePersonalMemoryFact(
  key: string,
  value: string,
  fetcher: Fetcher = fetch,
): Promise<NexusPersonalMemoryResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/personal-memory/facts`, {
    method: 'PUT',
    headers: { accept: 'application/json', 'content-type': 'application/json' },
    body: JSON.stringify({ key, value }),
  })
  return readJson<NexusPersonalMemoryResponse>(res)
}

export async function deletePersonalMemoryFact(key: string, fetcher: Fetcher = fetch): Promise<NexusPersonalMemoryResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/personal-memory/facts`, {
    method: 'DELETE',
    headers: { accept: 'application/json', 'content-type': 'application/json' },
    body: JSON.stringify({ key }),
  })
  return readJson<NexusPersonalMemoryResponse>(res)
}

export async function fetchBudgetStatus(fetcher: Fetcher = fetch): Promise<NexusBudgetStatusResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/runtime/budget/status`, { headers: { accept: 'application/json' } })
  return readJson<NexusBudgetStatusResponse>(res)
}

export async function simulateRelayChain(fetcher: Fetcher = fetch): Promise<Record<string, unknown>> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/runtime/relay/simulate`, {
    method: 'POST',
    headers: { accept: 'application/json', 'content-type': 'application/json' },
    body: JSON.stringify({}),
  })
  return readJson<Record<string, unknown>>(res)
}

export async function fetchEfficiencySummary(days = 30, fetcher: Fetcher = fetch): Promise<NexusEfficiencySummaryResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/efficiency/summary?days=${String(days)}`, {
    headers: { accept: 'application/json' },
  })
  return readJson<NexusEfficiencySummaryResponse>(res)
}

export async function fetchSubmissionChecks(projectId: string, fetcher: Fetcher = fetch): Promise<{ items: readonly NexusSubmissionCheckItem[] }> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/research-projects/${encodeURIComponent(projectId)}/submission-checks`, {
    headers: { accept: 'application/json' },
  })
  return readJson<{ items: readonly NexusSubmissionCheckItem[] }>(res)
}

export async function createSubmissionCheck(
  projectId: string,
  venue: string,
  fetcher: Fetcher = fetch,
): Promise<Record<string, unknown>> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/research-projects/${encodeURIComponent(projectId)}/submission-checks`, {
    method: 'POST',
    headers: { accept: 'application/json', 'content-type': 'application/json' },
    body: JSON.stringify({ venue }),
  })
  return readJson<Record<string, unknown>>(res)
}

export async function fetchProjectRebuttals(projectId: string, fetcher: Fetcher = fetch): Promise<{ items: readonly NexusRebuttalDocItem[] }> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/research-projects/${encodeURIComponent(projectId)}/rebuttals`, {
    headers: { accept: 'application/json' },
  })
  return readJson<{ items: readonly NexusRebuttalDocItem[] }>(res)
}

export async function createProjectRebuttal(
  projectId: string,
  title: string,
  reviewerComments: string,
  venue = '',
  useLlm = false,
  fetcher: Fetcher = fetch,
): Promise<Record<string, unknown>> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/research-projects/${encodeURIComponent(projectId)}/rebuttals`, {
    method: 'POST',
    headers: { accept: 'application/json', 'content-type': 'application/json' },
    body: JSON.stringify({ title, venue, reviewer_comments: reviewerComments, use_llm: useLlm }),
  })
  return readJson<Record<string, unknown>>(res)
}

export async function patchRebuttalItem(
  projectId: string,
  rebuttalId: string,
  itemId: string,
  patch: { status?: string; response_draft?: string; evidence_note?: string },
  fetcher: Fetcher = fetch,
): Promise<Record<string, unknown>> {
  const res = await fetcher(
    `${NEXUS_API_PREFIX_ROUTE}/research-projects/${encodeURIComponent(projectId)}/rebuttals/${encodeURIComponent(rebuttalId)}/items/${encodeURIComponent(itemId)}`,
    {
      method: 'PATCH',
      headers: { accept: 'application/json', 'content-type': 'application/json' },
      body: JSON.stringify(patch),
    },
  )
  return readJson<Record<string, unknown>>(res)
}

export async function createRebuttalItemTask(
  projectId: string,
  rebuttalId: string,
  itemId: string,
  fetcher: Fetcher = fetch,
): Promise<Record<string, unknown>> {
  const res = await fetcher(
    `${NEXUS_API_PREFIX_ROUTE}/research-projects/${encodeURIComponent(projectId)}/rebuttals/${encodeURIComponent(rebuttalId)}/items/${encodeURIComponent(itemId)}/create-task`,
    {
      method: 'POST',
      headers: { accept: 'application/json', 'content-type': 'application/json' },
      body: JSON.stringify({}),
    },
  )
  return readJson<Record<string, unknown>>(res)
}

export async function advisePaperFigure(
  payload: { raw_text: string; goal: string; venue: string; column: string },
  fetcher: Fetcher = fetch,
): Promise<NexusFigureAdviseResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/paper-studio/figures/advise`, {
    method: 'POST',
    headers: { accept: 'application/json', 'content-type': 'application/json' },
    body: JSON.stringify(payload),
  })
  return readJson<NexusFigureAdviseResponse>(res)
}

export async function renderPaperFigure(
  payload: { raw_text: string; goal: string; venue: string; column: string; title?: string },
  fetcher: Fetcher = fetch,
): Promise<NexusFigureRenderResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/paper-studio/figures/render`, {
    method: 'POST',
    headers: { accept: 'application/json', 'content-type': 'application/json' },
    body: JSON.stringify(payload),
  })
  return readJson<NexusFigureRenderResponse>(res)
}

export async function fetchPaperDuplicates(fetcher: Fetcher = fetch): Promise<NexusPaperDuplicatesResponse> {
  const res = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/papers/duplicates`, { headers: { accept: 'application/json' } })
  return readJson<NexusPaperDuplicatesResponse>(res)
}

export function papersBibExportUrl(): string {
  return `${NEXUS_API_PREFIX_ROUTE}/papers/export.bib`
}

export function settingsExportUrl(): string {
  return `${NEXUS_API_PREFIX_ROUTE}/settings/export`
}

export function figureDownloadUrl(figureId: string, ext: 'svg' | 'pdf' | 'py'): string {
  return `${NEXUS_API_PREFIX_ROUTE}/paper-studio/figures/${encodeURIComponent(figureId)}.${ext}`
}
