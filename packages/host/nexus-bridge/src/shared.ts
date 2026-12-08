/**
 * Browser-safe route paths and wire payload types shared between
 * `@nexus/dsh-host-nexus-bridge` and `@nexus/dsh-client-ui-nexus-workbench`.
 * Contains constants and TypeScript interfaces only — zero Node imports.
 *
 * @module @nexus/dsh-host-nexus-bridge/shared
 */

/** GET route path serving live backend & MCP bridge status. */
export const NEXUS_STATUS_PATH = '/nexus/status'
/** Browser-relative form of {@link NEXUS_STATUS_PATH}. */
export const NEXUS_STATUS_ROUTE = NEXUS_STATUS_PATH.slice(1)

/** Prefix route path proxying allowlisted requests to the local assistant backend. */
export const NEXUS_API_PREFIX_PATH = '/nexus/api'
/** Browser-relative form of {@link NEXUS_API_PREFIX_PATH}. */
export const NEXUS_API_PREFIX_ROUTE = NEXUS_API_PREFIX_PATH.slice(1)

/** POST route path triggering a clean reconnect of the managed MCP research server. */
export const NEXUS_MCP_RECONNECT_PATH = '/nexus/mcp/reconnect'
/** Browser-relative form of {@link NEXUS_MCP_RECONNECT_PATH}. */
export const NEXUS_MCP_RECONNECT_ROUTE = NEXUS_MCP_RECONNECT_PATH.slice(1)

/** GET route path returning cached Chinese paper title/abstract translations. */
export const NEXUS_PAPERS_ZH_CACHE_PATH = '/nexus/papers/zh-cache'
/** Browser-relative form of {@link NEXUS_PAPERS_ZH_CACHE_PATH}. */
export const NEXUS_PAPERS_ZH_CACHE_ROUTE = NEXUS_PAPERS_ZH_CACHE_PATH.slice(1)

/** POST route path translating a bounded batch of paper abstracts into Chinese. */
export const NEXUS_PAPERS_TRANSLATE_PATH = '/nexus/papers/translate'
/** Browser-relative form of {@link NEXUS_PAPERS_TRANSLATE_PATH}. */
export const NEXUS_PAPERS_TRANSLATE_ROUTE = NEXUS_PAPERS_TRANSLATE_PATH.slice(1)

/** Known tools registered by `assistant/mcp_server/server.py`. */
export const NEXUS_MCP_KNOWN_TOOLS = [
  'papers_search',
  'papers_get',
  'papers_recommend',
  'papers_compare_matrix',
  'group_meeting_packet',
  'meeting_pptx_generate',
  'meeting_pptx_revise',
  'latex_citation_audit',
  'seed_paper_expand',
  'idea_feasibility_validate',
  'papers_mark',
  'notes_get',
  'notes_write',
  'memory_search',
  'memory_write',
  'directions_get',
  'papers_add',
] as const

export interface NexusBackendHealth {
  readonly reachable: boolean
  readonly url: string
  readonly summary?: string | undefined
  readonly papersCount?: number | undefined
  readonly chunksCount?: number | undefined
  readonly fulltextCount?: number | undefined
  readonly modelSummary?: string | undefined
  readonly error?: string | undefined
}

export type NexusMcpState =
  | 'connected'
  | 'connecting'
  | 'reconnecting'
  | 'failed'
  | 'unavailable'
  | 'disabled'

export interface NexusMcpStatus {
  readonly serverName: string
  readonly state: NexusMcpState
  readonly toolsCount: number
  readonly toolNames: readonly string[]
  readonly assistantDir?: string | undefined
  readonly port?: number | undefined
  readonly detail?: string | undefined
}

export interface NexusCliProviderInfo {
  readonly id: string
  readonly displayName: string
  readonly installed: boolean
  readonly binary?: string | undefined
  readonly ready: boolean
  readonly accountSummary?: string | undefined
  readonly modelsCount: number
  readonly defaultModel: string
  readonly note?: string | undefined
}

export interface NexusBridgeStatus {
  readonly backend: NexusBackendHealth
  readonly mcp: NexusMcpStatus
  readonly cliProviders?: readonly NexusCliProviderInfo[] | undefined
  readonly checkedAt: string
}

export interface NexusPaperItem {
  readonly id: string
  readonly title: string
  readonly title_zh?: string
  readonly authors?: readonly string[]
  readonly year?: number | string | null
  readonly abstract?: string
  readonly url?: string
  readonly source?: string
  readonly score?: number | null
  readonly categories?: readonly string[]
  readonly has_fulltext?: boolean
  readonly body_grade?: string
  readonly chunk_count?: number
  readonly added_at?: string
}

export interface NexusPapersResponse {
  readonly status: string
  readonly degraded?: boolean
  readonly degraded_reason?: string | null
  readonly papers: readonly NexusPaperItem[]
  readonly count?: number
  readonly total?: number
}

export interface NexusPaperStatsResponse {
  readonly status: string
  readonly papers: number
  readonly chunks: number
  readonly embedded?: number
  readonly with_fulltext?: number
  readonly body_grades?: Readonly<Record<string, number>>
}

export interface NexusPaperAlertItem {
  readonly id: string
  readonly title: string
  readonly url?: string
  readonly authors?: readonly string[]
  readonly categories?: readonly string[]
  readonly published?: string
  readonly sub?: string
  readonly reading_depth?: string
  readonly analysis?: {
    readonly note?: string
    readonly relevance?: string
    readonly why?: string
  }
}

export interface NexusPaperAlertsResponse {
  readonly status: string
  readonly reason?: string
  readonly alerts: readonly NexusPaperAlertItem[]
}

export interface NexusGpuNodeItem {
  readonly alias: string
  readonly label?: string
  readonly banned?: boolean
  readonly ban_reason?: string
  readonly notes?: string
  readonly role_hint?: string
}

export interface NexusGpuNodesResponse {
  readonly status: string
  readonly nodes: readonly NexusGpuNodeItem[]
  readonly rules_summary?: {
    readonly cluster_fast_cap?: number
    readonly occupied_memory_mib?: number
    readonly coshare_margin_mib?: number
    readonly zero_util_memory_mib?: number
    readonly zero_util_threshold?: number
    readonly default_workspace?: string
  }
}

export interface NexusGpuWatchdogResponse {
  readonly status: string
  readonly config?: {
    readonly enabled?: boolean
    readonly interval_seconds?: number
  }
  readonly runtime?: {
    readonly running?: boolean
    readonly last_check_at?: string | null
    readonly last_error?: string | null
    readonly tracked_idle_count?: number
    readonly telemetry_degraded?: boolean
  }
}

export interface NexusGpuClusterOverviewResponse {
  readonly status?: string
  readonly generated_at?: string
  readonly nodes?: readonly Readonly<Record<string, unknown>>[]
  readonly summary?: Readonly<Record<string, unknown>>
  readonly error?: string
}

export interface NexusQuotaPoolItem {
  readonly id?: string
  readonly pool_id?: string
  readonly name: string
  readonly model_hint?: string
  readonly cycle_label?: string
  readonly priority_label?: string
  readonly role_label?: string
  readonly role_description?: string
  readonly mode?: string
  readonly live?: {
    readonly available?: boolean | null
    readonly phase?: string | null
    readonly running?: boolean | null
    readonly used_pct?: number | null
    readonly remaining_pct?: number | null
    readonly pid_alive?: boolean | null
    readonly cache_hit_rate_pct?: number | null
    readonly window_total_tokens?: number | null
    readonly window_deliverables?: number | null
    readonly next_reset_at?: string | null
    readonly calls_7d?: number | null
    readonly tokens_7d?: number | null
    readonly plan_type?: string | null
  }
}

export interface NexusQuotaOverviewResponse {
  readonly status: string
  readonly generated_at?: string
  readonly pools: readonly NexusQuotaPoolItem[]
}

export interface NexusResearchProjectItem {
  readonly id: string
  readonly title: string
  readonly stage?: string
  readonly objective?: string
}

export interface NexusResearchProjectsResponse {
  readonly status: string
  readonly projects: readonly NexusResearchProjectItem[]
}

export interface NexusPaperZhTranslation {
  readonly id: string
  readonly titleZh: string
  readonly abstractZh: string
  readonly translatedAt: string
}

export interface NexusPaperZhCacheResponse {
  readonly translations: Readonly<Record<string, NexusPaperZhTranslation>>
}

export interface NexusPaperTranslateItem {
  readonly id: string
  readonly title: string
  readonly abstract: string
}

export interface NexusPaperDigestContent {
  readonly tldr?: string
  readonly problem?: string
  readonly method?: string
  readonly findings?: ReadonlyArray<{
    readonly claim?: string
    readonly quote?: string
    readonly section?: string
    readonly verified?: boolean
  }>
  readonly contributions?: readonly string[]
  readonly limitations?: readonly string[]
}

export interface NexusPaperDigestRecord {
  readonly paper_id?: string
  readonly title?: string
  readonly created_at?: string
  readonly model?: string
  readonly state?: string
  readonly digest?: NexusPaperDigestContent
}

export interface NexusPaperDigestResponse {
  readonly status: string
  readonly paper_id: string
  readonly record: NexusPaperDigestRecord | null
  readonly stale?: boolean
  readonly reason?: string
}

export interface NexusManuscriptItem {
  readonly id: string
  readonly title: string
  readonly venue?: string
  readonly project_id?: string
  readonly updated_at?: string
  readonly revision?: number
  readonly sections?: Readonly<Record<string, string>>
}

export interface NexusManuscriptsResponse {
  readonly status: string
  readonly manuscripts: readonly NexusManuscriptItem[]
}

export interface NexusManuscriptAuditResult {
  readonly citations: {
    readonly defined_keys: readonly string[]
    readonly used_keys: readonly string[]
    readonly missing_keys: readonly string[]
    readonly unused_keys: readonly string[]
    readonly duplicate_keys: readonly string[]
  }
  readonly placeholders: readonly unknown[]
  readonly numerical_consistency: readonly unknown[]
  readonly unsupported_claims: readonly unknown[]
  readonly section_summary?: Readonly<Record<string, unknown>>
}

export interface NexusManuscriptAuditResponse {
  readonly status: string
  readonly audit: NexusManuscriptAuditResult
}

export interface NexusGroupMeetingPacketItem {
  readonly packet_id: string
  readonly title?: string
  readonly created_at?: string
  readonly paper_count?: number
}

export interface NexusGroupMeetingPacketsResponse {
  readonly items: readonly NexusGroupMeetingPacketItem[]
}

export interface NexusMeetingDeckItem {
  readonly deck_id: string
  readonly title?: string
  readonly created_at?: string
  readonly slide_count?: number
}

export interface NexusMeetingDecksResponse {
  readonly items: readonly NexusMeetingDeckItem[]
}

export interface NexusProactiveReportItem {
  readonly id: string
  readonly date?: string
  readonly period_end?: string
  readonly status?: string
  readonly finalized?: boolean
  readonly summary?: string
}

export interface NexusProactiveReportsResponse {
  readonly status: string
  readonly reports: readonly NexusProactiveReportItem[]
}

export interface NexusImConnectorState {
  readonly state: string
  readonly mode?: string
  readonly active?: boolean
  readonly messages_handled?: number
  readonly last_error?: string | null
}

export interface NexusImConnectorsStatusResponse {
  readonly status: string
  readonly connectors: Readonly<Record<string, NexusImConnectorState>>
}
