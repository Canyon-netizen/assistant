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

export const NEXUS_BACKEND_RESTART_PATH = '/nexus/backend/restart'
export const NEXUS_BACKEND_RESTART_ROUTE = NEXUS_BACKEND_RESTART_PATH.slice(1)

export type NexusBackendSupervisorMode = 'reused' | 'spawned' | 'recovering' | 'occupied' | 'offline' | 'disabled'

export interface NexusBackendSupervisorStatus {
  readonly mode: NexusBackendSupervisorMode
  readonly managedBySupervisor: boolean
  readonly pid?: number | undefined
  readonly detail?: string | undefined
}

export interface NexusBackendHealth {
  /** Whether the local service answered the Nexus identity probe. */
  readonly reachable: boolean
  readonly url: string
  readonly summary?: string | undefined
  readonly papersCount?: number | undefined
  readonly chunksCount?: number | undefined
  readonly fulltextCount?: number | undefined
  readonly modelSummary?: string | undefined
  /** Failure of the identity probe or the detailed health diagnostics. */
  readonly error?: string | undefined
  readonly supervisor?: NexusBackendSupervisorStatus | undefined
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
  readonly status?: 'ready' | 'checking' | 'sign-in-required' | 'unverified' | undefined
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

export interface NexusPaperVectorCoverage {
  readonly state: 'ok' | 'partial' | 'none' | 'empty' | 'missing'
  readonly semantic_ok?: boolean
  readonly what?: string
}

export interface NexusPaperExcerpt {
  readonly text: string
  readonly section?: string
}

export interface NexusPaperHit extends NexusPaperExcerpt {
  readonly quotable?: boolean
  readonly truncated?: boolean
  readonly context?: NexusPaperExcerpt | null
}

/** Rank and its explanation within the current library selection. */
export interface NexusPaperResearchRank {
  readonly rank: number | null
  readonly tied: number
  readonly reasons: readonly string[]
}

/** Research ranking coverage and the backend's current scoring basis. */
export interface NexusResearchRanking {
  readonly candidates: number
  readonly ranked: number
  readonly unranked: number
  readonly distinct_scores: number
  readonly largest_tie: number
  readonly basis_axis_label: string
  readonly weights?: { readonly tag: number; readonly venue: number; readonly basis: number }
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
  readonly body_grade?: string | null
  readonly vector?: NexusPaperVectorCoverage
  readonly hit?: NexusPaperHit
  readonly research?: NexusPaperResearchRank | null
  readonly chunk_count?: number
  readonly added_at?: string
}

/** Coverage classifications returned by the paper library. */
export type NexusPaperBodyGrade = 'body' | 'abstract_only' | 'none'

/** Counts calculated by the backend for the current library search. */
export interface NexusPaperFacets {
  readonly body_grade?: Readonly<Partial<Record<NexusPaperBodyGrade, number>>>
  readonly added?: Readonly<Record<string, number>>
}

export interface NexusPapersResponse {
  readonly status: string
  readonly degraded?: boolean
  readonly degraded_reason?: string | null
  readonly papers: readonly NexusPaperItem[]
  readonly count?: number
  readonly total?: number
  readonly facets?: NexusPaperFacets
  readonly research_rank?: NexusResearchRanking | null
  readonly research_focus?: readonly string[] | null
  /** Chinese query terms for which the search also used English terms. */
  readonly zh_bridge?: string | null
  /** Full-text filtering measured before merging title and abstract results. */
  readonly hit_summary?: {
    readonly refs_only: number
    readonly body_filter: string
  } | null
}

export interface NexusPaperStatsResponse {
  readonly status: string
  readonly degraded?: boolean
  readonly degraded_kind?: string
  readonly papers: number
  readonly chunks: number
  readonly embedded?: number
  readonly with_fulltext?: number
  readonly body_grades?: Readonly<Record<string, number>> | null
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
  readonly scan_status?: string
  readonly partial?: boolean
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
    readonly last_check_at?: number | string | null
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
  readonly revision?: number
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
  readonly due_at?: number
  readonly task_status?: 'pending' | 'in_progress' | 'completed'
  readonly due_display_local?: string
  readonly projects?: readonly { readonly id: string; readonly title: string }[]
  readonly mobile_reminder?: {
    readonly state: 'sending' | 'delivered' | 'unconfirmed'
    readonly stage: 'upcoming' | 'overdue'
    readonly started_at: number
    readonly finished_at: number | null
    readonly sent: number
  } | null
  readonly title: string
  readonly due_time?: string | null
  readonly status?: string
  readonly source?: string
}

export type NexusDailyTodoUpdate = { readonly status: 'completed' } | { readonly due_at: string }

export interface NexusDailyTodoRecommendation {
  readonly id: string
  readonly title: string
  readonly reason?: string
  readonly due_time?: string | null
}

export interface NexusDailyTodosResponse {
  readonly status: string
  readonly date?: string
  readonly latest_briefing?: string | { readonly markdown: string } | null
  readonly project_links_available?: boolean
  readonly recommendations?: readonly NexusDailyTodoRecommendation[]
  readonly pending_recommendations?: readonly NexusDailyTodoRecommendation[]
  readonly today_todos?: readonly NexusDailyTodoItem[]
}

export interface NexusScheduledJobItem {
  readonly id: string
  readonly name: string
  readonly enabled: boolean
  readonly action_kind?: string
  readonly action_label?: string
  readonly schedule_summary?: string
  readonly next_run_at?: string | null
  readonly action_id?: string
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
  readonly collapsed?: boolean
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

// ── Phase 3: Orchestration, Knowledge Assets, Budget/Efficiency & Writing Extras ──

export interface NexusSuperAgentTaskItem {
  readonly id: string
  readonly title?: string
  readonly status?: string
  readonly channel?: string
  readonly project_id?: string
  readonly thread_id?: string
  readonly created_at?: string
  readonly updated_at?: string
  readonly summary?: string
}

export interface NexusSuperAgentApprovalItem {
  readonly id: string
  readonly task_id?: string
  readonly reason?: string
  readonly status?: string
  readonly created_at?: string
  readonly tool?: string
  readonly command?: string
}

export interface NexusSuperAgentOverviewResponse {
  readonly status: string
  readonly active_tasks?: number
  readonly pending_approvals?: number
  readonly completed_tasks?: number
  readonly tasks?: readonly NexusSuperAgentTaskItem[]
  readonly approvals?: readonly NexusSuperAgentApprovalItem[]
}

export interface NexusPermissionsPolicy {
  readonly default_mode: string
  readonly enforce_workspace_boundary: boolean
  readonly background_readonly: boolean
  readonly allow_commands?: readonly string[]
  readonly deny_commands?: readonly string[]
  readonly always_allowed_tools?: readonly string[]
}

export interface NexusPermissionsPolicyResponse {
  readonly status: string
  readonly policy: NexusPermissionsPolicy
  readonly modes: readonly string[]
  readonly hard_redlines?: readonly { readonly id: string; readonly reason: string }[]
  readonly pending_approvals?: readonly unknown[]
  readonly recent_audit?: readonly { readonly ts?: string; readonly action?: string; readonly decision?: string; readonly detail?: string }[]
}

export interface NexusSubagentItem {
  readonly id: string
  readonly name: string
  readonly role?: string
  readonly provider?: string
  readonly model?: string
  readonly execution_mode?: string
  readonly archived?: boolean
}

export interface NexusSubagentSquadItem {
  readonly id: string
  readonly name: string
  readonly description?: string
  readonly member_ids?: readonly string[]
}

export interface NexusSubagentRunItem {
  readonly id: string
  readonly target_id?: string
  readonly target_name?: string
  readonly kind?: string
  readonly status?: string
  readonly created_at?: string
}

export interface NexusSubagentsOverviewResponse {
  readonly status: string
  readonly agents: readonly NexusSubagentItem[]
  readonly squads: readonly NexusSubagentSquadItem[]
  readonly runs: readonly NexusSubagentRunItem[]
  readonly providers?: readonly string[]
}

export interface NexusWorkflowSummaryItem {
  readonly name: string
  readonly title?: string
  readonly description?: string
  readonly steps?: number
}

export interface NexusWorkflowRunStep {
  readonly id: string
  readonly status: string
  readonly warning?: string | null
  readonly error?: string | null
  readonly accept?: string | null
  readonly accept_declared?: boolean
  readonly accept_detail?: string | null
}

export interface NexusWorkflowApproval {
  readonly request_id: string
  readonly step_id: string
  readonly state: string
  readonly expires_at?: number
  readonly preview?: {
    readonly state: string
    readonly value?: unknown
    readonly redacted?: boolean
    readonly blocked_reason?: string
  }
}

export interface NexusWorkflowRunItem {
  readonly run_id: string
  readonly name?: string
  readonly task_context?: { readonly id: string } | null
  readonly workflow?: string
  readonly status?: string
  readonly approval?: NexusWorkflowApproval | null
  readonly created_at?: string
  readonly awaiting_approval?: boolean
  readonly steps?: readonly NexusWorkflowRunStep[]
  readonly acceptance?: { readonly failed?: number }
  readonly error?: string | null
  readonly reason?: string
  readonly stop_requested?: boolean
  readonly stop_reason?: string
  readonly history_status?: { readonly state: string; readonly reason?: string }
}

export interface NexusAcademicProfileItem {
  readonly id: string
  readonly name?: string
  readonly title?: string
  readonly description?: string
  readonly prompt?: string
  readonly tags?: readonly string[]
}

export interface NexusAcademicPromptsResponse {
  readonly status: string
  readonly profiles: readonly NexusAcademicProfileItem[]
  readonly agent_skills?: readonly {
    readonly name: string
    readonly installed_in_mcode?: boolean
    readonly installed_in_claude?: boolean
    readonly installed_in_codex?: boolean
  }[]
}

export interface NexusFormatTemplateItem {
  readonly id: string
  readonly name?: string
  readonly title?: string
  readonly description?: string
  readonly venue?: string
  readonly presets?: readonly string[]
}

export interface NexusPersonalMemoryResponse {
  readonly status: string
  readonly enabled: boolean
  readonly auto_record: boolean
  readonly facts: Readonly<Record<string, string>>
  readonly count?: number
}

export interface NexusBudgetStatusResponse {
  readonly provider_chain: readonly { readonly provider: string; readonly model?: string }[]
  readonly circuit_states: Readonly<Record<string, { readonly tripped_until_iso?: string; readonly remaining_s?: number; readonly failures?: number }>>
  readonly provider_quotas?: readonly { readonly provider: string; readonly remaining_tokens?: number; readonly reset_due?: boolean }[]
  readonly health?: Readonly<Record<string, { readonly quota_state: string; readonly circuit_open: boolean }>>
  readonly active_budget_policy?: Readonly<Record<string, unknown>>
}

export interface NexusEfficiencySummaryResponse {
  readonly status?: string
  readonly days?: number
  readonly efficiency_score?: number
  readonly total_tokens?: number
  readonly recommendations?: readonly { readonly id?: string; readonly title?: string; readonly detail?: string; readonly savings_hint?: string }[]
}

export interface NexusSubmissionCheckItem {
  readonly id: string
  readonly venue?: string
  readonly created_at?: string
  readonly report?: string
  readonly summary?: string
}

export interface NexusRebuttalEntryItem {
  readonly id: string
  readonly reviewer?: string
  readonly comment?: string
  readonly response?: string
  readonly status?: string
  readonly linked_task_id?: string
}

export interface NexusRebuttalDocItem {
  readonly id: string
  readonly title?: string
  readonly venue?: string
  readonly created_at?: string
  readonly items?: readonly NexusRebuttalEntryItem[]
}

export interface NexusPaperDuplicateGroup {
  readonly kind: string
  readonly key: string
  readonly evidence: string
  readonly papers: readonly {
    readonly paper_id: string
    readonly title: string
    readonly source?: string
    readonly year?: number | string | null
  }[]
}

export interface NexusPaperDuplicatesResponse {
  readonly status: string
  readonly groups: readonly NexusPaperDuplicateGroup[]
  readonly total_groups: number
  readonly scanned_papers: number
  readonly truncated?: boolean
  readonly note?: string
}

export interface NexusFigureAdviseResponse {
  readonly recommended_chart?: string
  readonly chart_options?: readonly string[]
  readonly warnings?: readonly string[]
  readonly rationale?: string
  readonly width_in?: number
}

export interface NexusFigureRenderResponse {
  readonly figure_id: string
  readonly download_urls: { readonly svg?: string; readonly pdf?: string; readonly py?: string }
  readonly svg?: string
  readonly caption?: string
}
