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
  readonly status?: string
  readonly created_at?: string
  readonly updated_at?: string
}

export interface NexusResearchProjectsResponse {
  readonly status: string
  readonly projects: readonly NexusResearchProjectItem[]
  readonly stages?: readonly string[]
}

export interface NexusImChannelConfig {
  readonly enabled?: boolean
  readonly verification_token?: string
  readonly allowed_senders?: readonly string[]
  readonly default_project_id?: string
  readonly push_human_gates?: boolean
  readonly push_failover_alerts?: boolean
  readonly push_gpu_alerts?: boolean
  readonly alert_chat_id?: string
  readonly app_id?: string
  readonly app_secret?: string
  readonly brand?: string
  readonly catchup_missed_messages?: boolean
  readonly bot_username?: string
  readonly bot_token?: string
  readonly webhook_secret?: string
  readonly bridge_token?: string
}

export interface NexusImConfigResponse {
  readonly channels: Readonly<Record<string, NexusImChannelConfig>>
}

export interface NexusFeishuQrStartResponse {
  readonly status: string
  readonly session_id: string
  readonly brand?: string
  readonly user_code?: string
  readonly verification_uri?: string
  readonly verification_uri_complete?: string
  readonly qr_svg_data_uri?: string
  readonly interval?: number
  readonly expires_in?: number
  readonly message?: string
}

export interface NexusFeishuQrPollResponse {
  readonly status: string
  readonly session_id: string
  readonly interval?: number
  readonly message?: string
  readonly app_id?: string
  readonly open_id?: string
}

export interface NexusImEventItem {
  readonly id?: string
  readonly channel?: string
  readonly kind?: string
  readonly summary?: string
  readonly text?: string
  readonly created_at?: string
}

export interface NexusImEventsResponse {
  readonly events: readonly NexusImEventItem[]
}

export interface NexusDailyTodoItem {
  readonly id?: string
  readonly title: string
  readonly due_time?: string | null
  readonly status?: string
  readonly source?: string
}

export interface NexusDailyTodoRecommendation {
  readonly id: string
  readonly title: string
  readonly reason?: string
  readonly due_time?: string | null
}

export interface NexusDailyTodosResponse {
  readonly status: string
  readonly date?: string
  readonly latest_briefing?: string | null
  readonly recommendations?: readonly NexusDailyTodoRecommendation[]
  readonly pending_recommendations?: readonly NexusDailyTodoRecommendation[]
  readonly today_todos?: readonly NexusDailyTodoItem[]
}

export interface NexusScheduledJobItem {
  readonly id: string
  readonly name: string
  readonly action_id: string
  readonly enabled: boolean
  readonly cron?: string
  readonly schedule_text?: string
  readonly last_run_at?: string | null
  readonly last_status?: string | null
}

export interface NexusScheduledActionSpec {
  readonly id: string
  readonly label: string
  readonly description?: string
}

export interface NexusScheduledTasksResponse {
  readonly status: string
  readonly jobs: readonly NexusScheduledJobItem[]
  readonly action_catalog?: readonly NexusScheduledActionSpec[]
}

export interface NexusBrainstormNode {
  readonly id: string
  readonly parent_id?: string
  readonly kind?: string
  readonly title: string
  readonly summary?: string
  readonly status?: string
  readonly paper_ids?: readonly string[]
}

export interface NexusBrainstormMapSummary {
  readonly id: string
  readonly title: string
  readonly topic?: string
  readonly project_id?: string
  readonly mode?: string
  readonly node_count?: number
  readonly updated_at?: string
}

export interface NexusBrainstormMapDetail extends NexusBrainstormMapSummary {
  readonly nodes: readonly NexusBrainstormNode[]
}

export interface NexusBrainstormMapsResponse {
  readonly status: string
  readonly maps: readonly NexusBrainstormMapSummary[]
}

export interface NexusBrainstormMapDetailResponse {
  readonly status: string
  readonly map: NexusBrainstormMapDetail
}

export interface NexusCompareMatrixItem {
  readonly matrix_id: string
  readonly title?: string
  readonly project_id?: string
  readonly paper_ids?: readonly string[]
  readonly dimensions?: readonly string[]
  readonly model?: string
  readonly created_at?: string
  readonly markdown?: string
}

export interface NexusCompareMatrixListResponse {
  readonly items: readonly NexusCompareMatrixItem[]
}

export interface NexusLatexAuditSummaryItem {
  readonly audit_id: string
  readonly title?: string
  readonly created_at?: string
  readonly summary?: {
    readonly citations?: number
    readonly cited_keys?: number
    readonly bib_entries?: number
    readonly bib_status_counts?: Readonly<Record<string, number>>
    readonly claim_verdict_counts?: Readonly<Record<string, number>>
  }
}

export interface NexusLatexAuditListResponse {
  readonly items: readonly NexusLatexAuditSummaryItem[]
}

export interface NexusArxivPullStatusResponse {
  readonly status: string
  readonly subscription?: string
  readonly done?: number
  readonly ingested?: number
  readonly errors?: number
  readonly current?: string
  readonly last_run?: {
    readonly status?: string
    readonly ingested?: number
    readonly errors?: number
  }
}

export interface NexusPaperSubscriptionItem {
  readonly name: string
  readonly keywords?: readonly string[]
  readonly categories?: readonly string[]
  readonly max_results?: number
  readonly enabled?: boolean
}

export interface NexusPaperSubscriptionsResponse {
  readonly status: string
  readonly subscriptions: readonly NexusPaperSubscriptionItem[]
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
  readonly bibtex?: string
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
  readonly project_id?: string
  readonly title?: string
  readonly paper_ids?: readonly string[]
  readonly model?: string
  readonly created_at?: string
  readonly paper_count?: number
}

export interface NexusGroupMeetingPacketsResponse {
  readonly items: readonly NexusGroupMeetingPacketItem[]
}

export interface NexusMeetingDeckItem {
  readonly deck_id: string
  readonly title?: string
  readonly presenter?: string
  readonly date_str?: string
  readonly revision?: number
  readonly template_path?: string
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
