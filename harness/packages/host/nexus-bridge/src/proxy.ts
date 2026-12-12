import http from 'node:http'

const LOOPBACK_HOSTS = new Set(['127.0.0.1', 'localhost', '::1', '[::1]'])
const MAX_RESPONSE_BYTES = 25 * 1024 * 1024

const ALLOWED_GET_EXACT = new Set([
  '/health',
  '/update/version',
  '/update/check',
  '/home/today',
  '/daily-todos',
  '/scheduled-tasks',
  '/papers',
  '/papers/stats',
  '/papers/duplicates',
  '/papers/export.bib',
  '/papers/compare-matrix',
  '/paper-reading/fulltext',
  '/paper-reading/pdf-page',
  '/paper-reading/project-note-version',
  '/paper-reading/notes',
  '/paper-reading/project-notes',
  '/proposals/presets',
  '/proposals/history',
  '/proactive/paper-alerts',
  '/proactive/daily-report',
  '/proactive/reports',
  '/proactive/paper-subscriptions',
  '/proactive/paper-scans',
  '/arxiv/pull/status',
  '/research-projects',
  '/gpu-cluster/nodes',
  '/gpu-cluster/watchdog',
  '/quota-center/overview',
  '/quota-center/iterative-directions',
  '/quota-center/proposals',
  '/harness/versions',
  '/discovery/seed-expansions',
  '/discovery/idea-validations',
  '/discovery/topic-explore/jobs',
  '/discovery/topic-explorations',
  '/proactive/blog-recommendations',
  '/quota-center/harvester/status',
  '/paper-studio/manuscripts',
  '/group-meeting/packets',
  '/group-meeting/pptx',
  '/brainstorm/maps',
  '/latex/citation-audit',
  '/im-bot/config',
  '/im-bot/connectors/status',
  '/im-bot/events',
  '/settings/export',
  '/llm/models/local',
  '/llm/ollama/status',
  '/llm/pull/suggestions',
  '/llm/pulls',
  '/modelscope/status',
  '/modelscope/models',
  '/modelscope/tasks',
  '/cli-agents/status',
  '/feature-modules',
  '/skills/list',
  // Phase 3: Orchestration, Knowledge Assets, Budget & Efficiency
  '/superagent/overview',
  '/superagent/tasks',
  '/superagent/approvals',
  '/superagent/watchdog/status',
  '/permissions/policy',
  '/permissions/approvals',
  '/subagents/overview',
  '/subagents/agents',
  '/subagents/squads',
  '/subagents/runs',
  '/workflows',
  '/workflows/runs',
  '/workflows/output',
  '/workflows/output/download',
  '/research-artifacts',
  '/academic/prompts',
  '/format-templates',
  '/personal-memory',
  '/runtime/relay-policy',
  '/runtime/budget/policy',
  '/runtime/budget/status',
  '/efficiency/summary',
  '/efficiency/recommendations',
])

const ALLOWED_POST_EXACT = new Set([
  '/discovery/topic-explore/jobs',
  '/github-issues/preview',
  '/github-issues/confirm',
  '/paper-reading/notes',
  '/paper-reading/project-notes',
  '/paper-reading/project-session',
  '/paper-reading/notes/generate',
  '/paper-reading/claims/check',
  '/proposals/generate',
  '/gpu-cluster/cluster-overview',
  '/im-bot/feishu/qr-setup/start',
  '/im-bot/feishu/qr-setup/cancel',
  '/im-bot/connectors/feishu/catchup',
  '/im-bot/push-test',
  '/daily-todos',
  '/daily-todos/briefing/generate',
  '/scheduled-tasks',
  '/research-projects',
  '/research-projects/objective-draft',
  '/paper-studio/manuscripts',
  '/paper-studio/figures/advise',
  '/paper-studio/figures/render',
  '/group-meeting/packet',
  '/group-meeting/pptx/inspect',
  '/group-meeting/pptx/generate',
  '/brainstorm/maps',
  '/latex/citation-audit',
  '/arxiv/pull/start',
  '/arxiv/pull/cancel',
  '/proactive/paper-scans',
  '/export/document',
  '/llm/pull',
  '/modelscope/install',
  // Phase 3
  '/superagent/dispatch',
  '/superagent/watchdog/sweep',
  '/permissions/policy/reset',
  '/permissions/evaluate',
  '/permissions/approve',
  '/subagents/agents',
  '/subagents/squads',
  '/subagents/recommend-organization',
  '/subagents/apply-merge',
  '/subagents/apply-squad',
  '/subagents/probe-custom-cli',
  '/workflows/definitions/validate',
  '/academic/prompts/install-mcode-skills',
  '/runtime/budget/evaluate',
  '/runtime/relay/simulate',
  '/runtime/relay/sync-telemetry',
  '/efficiency/feedback',
])

const ALLOWED_PUT_EXACT = new Set([
  '/im-bot/config',
  '/feature-modules',
  '/permissions/policy',
  '/personal-memory/settings',
  '/personal-memory/facts',
  '/runtime/relay-policy',
  '/runtime/budget/policy',
])

const ALLOWED_DELETE_EXACT = new Set([
  '/personal-memory/facts',
])

const SAFE_PAPER_ID_PATH = /^\/papers\/(?:[A-Za-z0-9._:-]{1,300}|(?:arxiv:)?[A-Za-z][A-Za-z0-9.-]{0,31}\/[0-9]{7}(?:v[1-9][0-9]*)?)$/
const SAFE_PAPER_DIGEST_PATH = /^\/papers\/(?:[A-Za-z0-9._:-]{1,300}|(?:arxiv:)?[A-Za-z][A-Za-z0-9.-]{0,31}\/[0-9]{7}(?:v[1-9][0-9]*)?)\/digest$/
const SAFE_MANUSCRIPT_ID_PATH = /^\/paper-studio\/manuscripts\/([A-Za-z0-9_-]{1,64})$/
const SAFE_MANUSCRIPT_EXPORT_PATH = /^\/paper-studio\/manuscripts\/([A-Za-z0-9_-]{1,64})\/export$/
const SAFE_MANUSCRIPT_ACTION_PATH = /^\/paper-studio\/manuscripts\/([A-Za-z0-9_-]{1,64})\/(audit|redteam|apply-diff|undo)$/
const SAFE_PACKET_ID_PATH = /^\/group-meeting\/packets\/([A-Za-z0-9_-]{1,64})$/
const SAFE_PACKET_EXPORT_PATH = /^\/group-meeting\/packets\/([A-Za-z0-9_-]{1,64})\/export$/
const SAFE_DECK_ID_PATH = /^\/group-meeting\/pptx\/([A-Za-z0-9_-]{1,64})$/
const SAFE_DECK_DOWNLOAD_PATH = /^\/group-meeting\/pptx\/([A-Za-z0-9_-]{1,64})\/download$/
const SAFE_DECK_REVISE_PATH = /^\/group-meeting\/pptx\/([A-Za-z0-9_-]{1,64})\/revise$/
const SAFE_BRAINSTORM_MAP_PATH = /^\/brainstorm\/maps\/([A-Za-z0-9_-]{1,64})$/
const SAFE_BRAINSTORM_MAP_ACTION_PATH = /^\/brainstorm\/maps\/([A-Za-z0-9_-]{1,64})\/(nodes|expand|critique|layout)$/
const SAFE_BRAINSTORM_NODE_PATH = /^\/brainstorm\/maps\/([A-Za-z0-9_-]{1,64})\/nodes\/([A-Za-z0-9_-]{1,64})$/
const SAFE_BRAINSTORM_NODE_PROMOTE_PATH = /^\/brainstorm\/maps\/([A-Za-z0-9_-]{1,64})\/nodes\/([A-Za-z0-9_-]{1,64})\/promote$/
const SAFE_PROPOSAL_PATH = /^\/proposals\/[a-f0-9]{16}$/
const SAFE_PROPOSAL_ACTION_PATH = /^\/proposals\/[a-f0-9]{16}\/(select|synthesize)$/
const SAFE_MATRIX_ID_PATH = /^\/papers\/compare-matrix\/([A-Za-z0-9_-]{1,64})$/
const SAFE_MATRIX_EXPORT_PATH = /^\/papers\/compare-matrix\/([A-Za-z0-9_-]{1,64})\/export$/
const SAFE_LATEX_AUDIT_ID_PATH = /^\/latex\/citation-audit\/([A-Za-z0-9_-]{1,64})$/
const SAFE_LATEX_AUDIT_EXPORT_PATH = /^\/latex\/citation-audit\/([A-Za-z0-9_-]{1,64})\/export$/
const SAFE_TOPIC_JOB_PATH = /^\/discovery\/topic-explore\/jobs\/[a-f0-9]{32}$/
const SAFE_TOPIC_CANCEL_PATH = /^\/discovery\/topic-explore\/jobs\/[a-f0-9]{32}\/cancel$/
const SAFE_TOPIC_REPORT_PATH = /^\/discovery\/topic-explorations\/[a-f0-9]{32}(?:\/export)?$/
const SAFE_TOPIC_HANDOFF_PATH = /^\/discovery\/topic-explorations\/[a-f0-9]{32}\/project-plan$/
const SAFE_FEISHU_QR_POLL_PATH = /^\/im-bot\/feishu\/qr-setup\/poll\/([A-Za-z0-9_-]{6,128})$/
const SAFE_IM_CONNECTOR_CTRL_PATH = /^\/im-bot\/connectors\/(feishu|telegram|wecom)\/(start|stop)$/
const SAFE_RESEARCH_TASK_PATH = /^\/proactive\/task-reminders\/[a-f0-9]{32}$/
const SAFE_RESEARCH_TASK_RUNS_PATH = /^\/proactive\/task-reminders\/[a-f0-9]{32}\/runs$/
const SAFE_RESEARCH_TASK_REVIEWS_PATH = /^\/proactive\/task-reminders\/[a-f0-9]{32}\/reviews$/
const SAFE_RESEARCH_TASK_REVIEW_PREPARE_PATH = /^\/proactive\/task-reminders\/[a-f0-9]{32}\/reviews\/prepare$/
const SAFE_RESEARCH_TASK_REVIEW_RECEIPT_PATH = /^\/proactive\/task-reminders\/[a-f0-9]{32}\/reviews\/requests\/[a-f0-9]{32}$/
const SAFE_TODO_REC_ACTION_PATH = /^\/daily-todos\/recommendations\/([A-Za-z0-9_.:-]{1,128})\/(accept|dismiss)$/
const SAFE_SCHEDULED_ID_PATH = /^\/scheduled-tasks\/([A-Za-z0-9_.:-]{1,128})$/
const SAFE_SCHEDULED_RUN_PATH = /^\/scheduled-tasks\/([A-Za-z0-9_.:-]{1,128})\/run$/
const SAFE_PROJECT_EVIDENCE_EXPORTS_PATH = /^\/research-projects\/[a-f0-9]{32}\/evidence-exports$/
const SAFE_PROJECT_EVIDENCE_PREVIEW_PATH = /^\/research-projects\/[a-f0-9]{32}\/evidence-exports\/preview$/
const SAFE_PROJECT_EVIDENCE_MEETING_TEMPLATE_PATH = /^\/research-projects\/[a-f0-9]{32}\/evidence-exports\/[a-f0-9]{32}\/meeting-template$/
const SAFE_PROJECT_EVIDENCE_DOWNLOAD_PATH = /^\/research-projects\/[a-f0-9]{32}\/evidence-exports\/[a-f0-9]{32}\/(meeting|writing|progress)$/
const SAFE_PROJECT_ID_PATH = /^\/research-projects\/(?!objective-draft$)([A-Za-z0-9_-]{1,64})$/
const SAFE_PROJECT_SHELF_READ_PATH = /^\/research-projects\/[A-Za-z0-9_-]{1,64}\/papers(?:\/(?:search|excerpts))?$/
const SAFE_PROJECT_SHELF_WRITE_PATH = /^\/research-projects\/[A-Za-z0-9_-]{1,64}\/papers\/changes$/
const SAFE_PLAN_LIST_PATH = /^\/research-projects\/[a-f0-9]{32}\/plans$/
const SAFE_PLAN_PATH = /^\/research-projects\/[a-f0-9]{32}\/plans\/[a-f0-9]{32}$/
const SAFE_PLAN_ACTION_PATH = /^\/research-projects\/[a-f0-9]{32}\/plans\/[a-f0-9]{32}\/(approve|stop)$/
const SAFE_PLAN_EXPERIMENT_PATH = /^\/research-projects\/[a-f0-9]{32}\/plans\/[a-f0-9]{32}\/experiment$/
const SAFE_PLAN_EXPERIMENT_RUNS_PATH = /^\/research-projects\/[a-f0-9]{32}\/plans\/[a-f0-9]{32}\/experiment\/runs$/
const SAFE_PLAN_OUTCOME_PATH = /^\/research-projects\/[a-f0-9]{32}\/plans\/[a-f0-9]{32}\/outcome$/
const SAFE_PLAN_TASK_PATH = /^\/research-projects\/[a-f0-9]{32}\/plans\/[a-f0-9]{32}\/tasks\/[a-f0-9]{32}$/
const SAFE_PROJECT_SUBMISSION_CHECKS_PATH = /^\/research-projects\/([A-Za-z0-9_-]{1,64})\/submission-checks$/
const SAFE_PROJECT_REBUTTALS_PATH = /^\/research-projects\/([A-Za-z0-9_-]{1,64})\/rebuttals$/
const SAFE_PROJECT_REBUTTAL_ITEM_PATH = /^\/research-projects\/([A-Za-z0-9_-]{1,64})\/rebuttals\/([A-Za-z0-9_-]{1,64})\/items\/([A-Za-z0-9_-]{1,64})$/
const SAFE_PROJECT_REBUTTAL_CREATE_TASK_PATH = /^\/research-projects\/([A-Za-z0-9_-]{1,64})\/rebuttals\/([A-Za-z0-9_-]{1,64})\/items\/([A-Za-z0-9_-]{1,64})\/create-task$/
const SAFE_FIGURE_DOWNLOAD_PATH = /^\/paper-studio\/figures\/([A-Za-z0-9_-]{1,64})\.(svg|pdf|py)$/
const SAFE_PROJECT_RUNTIME_PATH = /^\/superagent\/project-runtime\/[a-f0-9]{32}$/
const SAFE_SUPERAGENT_TASK_PATH = /^\/superagent\/tasks\/([A-Za-z0-9_.:-]{1,128})$/
const SAFE_SUPERAGENT_TASK_CANCEL_PATH = /^\/superagent\/tasks\/([A-Za-z0-9_.:-]{1,128})\/cancel$/
const SAFE_SUPERAGENT_THREAD_MSG_PATH = /^\/superagent\/threads\/([A-Za-z0-9_.:-]{1,128})\/message$/
const SAFE_SUPERAGENT_APPROVAL_DECIDE_PATH = /^\/superagent\/approvals\/([A-Za-z0-9_.:-]{1,128})\/decide$/
const SAFE_SUBAGENT_ID_PATH = /^\/subagents\/agents\/([A-Za-z0-9_.:-]{1,128})$/
const SAFE_SUBAGENT_RUN_PATH = /^\/subagents\/agents\/([A-Za-z0-9_.:-]{1,128})\/run$/
const SAFE_SQUAD_ID_PATH = /^\/subagents\/squads\/([A-Za-z0-9_.:-]{1,128})$/
const SAFE_SQUAD_RUN_PATH = /^\/subagents\/squads\/([A-Za-z0-9_.:-]{1,128})\/run$/
const SAFE_SUBAGENT_RUN_STATUS_PATH = /^\/subagents\/runs\/([A-Za-z0-9_.:-]{1,128})$/
const SAFE_SUBAGENT_RUN_CANCEL_PATH = /^\/subagents\/runs\/([A-Za-z0-9_.:-]{1,128})\/cancel$/
const SAFE_WORKFLOW_NAME_PATH = /^\/workflows\/(?!runs$|output$|definitions$|confirm$|ai-distill$|ai-generate$)([A-Za-z0-9_.-]{1,128})$/
const SAFE_WORKFLOW_RUN_TRIGGER_PATH = /^\/workflows\/([A-Za-z0-9_.-]{1,128})\/run$/
const SAFE_WORKFLOW_DEF_PATH = /^\/workflows\/definitions\/([A-Za-z0-9_.-]{1,128})$/
const SAFE_WORKFLOW_RUN_ID_PATH = /^\/workflows\/runs\/([A-Za-z0-9_.:-]{1,160})$/
const SAFE_WORKFLOW_RUN_ACTION_PATH = /^\/workflows\/runs\/([A-Za-z0-9_.:-]{1,128})\/(approval|stop)$/
const SAFE_FORMAT_TEMPLATE_ID_PATH = /^\/format-templates\/([A-Za-z0-9_.:-]{1,64})$/
const SAFE_FORMAT_TEMPLATE_ACTION_PATH = /^\/format-templates\/([A-Za-z0-9_.:-]{1,64})\/(preset|reset|preview)$/
const SAFE_MODEL_DOWNLOAD_CANCEL_PATH = /^\/(llm\/pulls|modelscope\/tasks)\/[a-f0-9]{12}\/cancel$/

export class NexusBackendTimeoutError extends Error {
  constructor(message: string) {
    super(message)
    this.name = 'NexusBackendTimeoutError'
  }
}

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
    SAFE_RESEARCH_TASK_PATH.test(normalized) ||
    SAFE_RESEARCH_TASK_RUNS_PATH.test(normalized) ||
    SAFE_RESEARCH_TASK_REVIEWS_PATH.test(normalized) ||
    SAFE_RESEARCH_TASK_REVIEW_RECEIPT_PATH.test(normalized) ||
    SAFE_PAPER_ID_PATH.test(normalized) ||
    SAFE_PAPER_DIGEST_PATH.test(normalized) ||
    SAFE_MANUSCRIPT_ID_PATH.test(normalized) ||
    SAFE_MANUSCRIPT_EXPORT_PATH.test(normalized) ||
    SAFE_PACKET_ID_PATH.test(normalized) ||
    SAFE_PACKET_EXPORT_PATH.test(normalized) ||
    SAFE_DECK_ID_PATH.test(normalized) ||
    SAFE_DECK_DOWNLOAD_PATH.test(normalized) ||
    SAFE_BRAINSTORM_MAP_PATH.test(normalized) ||
    SAFE_PROPOSAL_PATH.test(normalized) ||
    SAFE_MATRIX_ID_PATH.test(normalized) ||
    SAFE_MATRIX_EXPORT_PATH.test(normalized) ||
    SAFE_LATEX_AUDIT_ID_PATH.test(normalized) ||
    SAFE_LATEX_AUDIT_EXPORT_PATH.test(normalized) ||
    SAFE_TOPIC_JOB_PATH.test(normalized) ||
    SAFE_TOPIC_REPORT_PATH.test(normalized) ||
    SAFE_FEISHU_QR_POLL_PATH.test(normalized) ||
    SAFE_PROJECT_ID_PATH.test(normalized) ||
    SAFE_PLAN_LIST_PATH.test(normalized) ||
    SAFE_PLAN_PATH.test(normalized) ||
    SAFE_PLAN_EXPERIMENT_PATH.test(normalized) ||
    SAFE_PLAN_EXPERIMENT_RUNS_PATH.test(normalized) ||
    SAFE_PROJECT_EVIDENCE_EXPORTS_PATH.test(normalized) ||
    SAFE_PROJECT_EVIDENCE_DOWNLOAD_PATH.test(normalized) ||
    SAFE_PROJECT_SUBMISSION_CHECKS_PATH.test(normalized) ||
    SAFE_PROJECT_SHELF_READ_PATH.test(normalized) ||
    SAFE_PROJECT_REBUTTALS_PATH.test(normalized) ||
    SAFE_FIGURE_DOWNLOAD_PATH.test(normalized) ||
    SAFE_PROJECT_RUNTIME_PATH.test(normalized) ||
    SAFE_SUPERAGENT_TASK_PATH.test(normalized) ||
    SAFE_SUBAGENT_RUN_STATUS_PATH.test(normalized) ||
    SAFE_WORKFLOW_DEF_PATH.test(normalized) ||
    SAFE_WORKFLOW_RUN_ID_PATH.test(normalized) ||
    SAFE_WORKFLOW_NAME_PATH.test(normalized) ||
    SAFE_FORMAT_TEMPLATE_ID_PATH.test(normalized)
  const isKnownPost =
    ALLOWED_POST_EXACT.has(normalized) ||
    SAFE_RESEARCH_TASK_REVIEWS_PATH.test(normalized) ||
    SAFE_RESEARCH_TASK_REVIEW_PREPARE_PATH.test(normalized) ||
    SAFE_TOPIC_CANCEL_PATH.test(normalized) ||
    SAFE_TOPIC_HANDOFF_PATH.test(normalized) ||
    SAFE_PLAN_LIST_PATH.test(normalized) ||
    SAFE_PLAN_ACTION_PATH.test(normalized) ||
    SAFE_PLAN_EXPERIMENT_PATH.test(normalized) ||
    SAFE_PLAN_EXPERIMENT_RUNS_PATH.test(normalized) ||
    SAFE_MODEL_DOWNLOAD_CANCEL_PATH.test(normalized) ||
    SAFE_MANUSCRIPT_ACTION_PATH.test(normalized) ||
    SAFE_PAPER_DIGEST_PATH.test(normalized) ||
    SAFE_DECK_REVISE_PATH.test(normalized) ||
    SAFE_BRAINSTORM_MAP_ACTION_PATH.test(normalized) ||
    SAFE_PROPOSAL_ACTION_PATH.test(normalized) ||
    SAFE_BRAINSTORM_NODE_PROMOTE_PATH.test(normalized) ||
    SAFE_IM_CONNECTOR_CTRL_PATH.test(normalized) ||
    SAFE_TODO_REC_ACTION_PATH.test(normalized) ||
    SAFE_SCHEDULED_RUN_PATH.test(normalized) ||
    SAFE_PROJECT_EVIDENCE_EXPORTS_PATH.test(normalized) ||
    SAFE_PROJECT_EVIDENCE_PREVIEW_PATH.test(normalized) ||
    SAFE_PROJECT_EVIDENCE_MEETING_TEMPLATE_PATH.test(normalized) ||
    SAFE_PROJECT_SUBMISSION_CHECKS_PATH.test(normalized) ||
    SAFE_PROJECT_REBUTTALS_PATH.test(normalized) ||
    SAFE_PROJECT_REBUTTAL_CREATE_TASK_PATH.test(normalized) ||
    SAFE_PROJECT_SHELF_WRITE_PATH.test(normalized) ||
    SAFE_SUPERAGENT_TASK_CANCEL_PATH.test(normalized) ||
    SAFE_SUPERAGENT_THREAD_MSG_PATH.test(normalized) ||
    SAFE_SUPERAGENT_APPROVAL_DECIDE_PATH.test(normalized) ||
    SAFE_SUBAGENT_RUN_PATH.test(normalized) ||
    SAFE_SQUAD_RUN_PATH.test(normalized) ||
    SAFE_SUBAGENT_RUN_CANCEL_PATH.test(normalized) ||
    SAFE_WORKFLOW_RUN_TRIGGER_PATH.test(normalized) ||
    SAFE_WORKFLOW_RUN_ACTION_PATH.test(normalized) ||
    SAFE_FORMAT_TEMPLATE_ACTION_PATH.test(normalized)
  const isKnownPut =
    ALLOWED_PUT_EXACT.has(normalized) ||
    SAFE_PLAN_OUTCOME_PATH.test(normalized) ||
    SAFE_MANUSCRIPT_ID_PATH.test(normalized) ||
    SAFE_SUBAGENT_ID_PATH.test(normalized) ||
    SAFE_SQUAD_ID_PATH.test(normalized) ||
    SAFE_WORKFLOW_DEF_PATH.test(normalized) ||
    SAFE_FORMAT_TEMPLATE_ID_PATH.test(normalized)
  const isKnownPatch =
    /^\/quota-center\/proposals\/qp_[a-f0-9]{12}$/.test(normalized) ||
    SAFE_PROJECT_ID_PATH.test(normalized) ||
    SAFE_PLAN_PATH.test(normalized) ||
    SAFE_PLAN_TASK_PATH.test(normalized) ||
    SAFE_PLAN_EXPERIMENT_PATH.test(normalized) ||
    SAFE_PROJECT_REBUTTAL_ITEM_PATH.test(normalized) ||
    SAFE_RESEARCH_TASK_PATH.test(normalized) ||
    SAFE_SCHEDULED_ID_PATH.test(normalized) ||
    SAFE_BRAINSTORM_NODE_PATH.test(normalized)
  const isKnownDelete =
    ALLOWED_DELETE_EXACT.has(normalized) ||
    SAFE_PROJECT_ID_PATH.test(normalized) ||
    SAFE_SCHEDULED_ID_PATH.test(normalized) ||
    SAFE_MANUSCRIPT_ID_PATH.test(normalized) ||
    SAFE_BRAINSTORM_MAP_PATH.test(normalized) ||
    SAFE_BRAINSTORM_NODE_PATH.test(normalized) ||
    SAFE_SUBAGENT_ID_PATH.test(normalized) ||
    SAFE_SQUAD_ID_PATH.test(normalized)

  if (upperMethod === 'GET') {
    if (isKnownGet) return { ok: true, targetPath: `/api${normalized}` }
    if (isKnownPost || isKnownPut || isKnownPatch || isKnownDelete) {
      return { ok: false, status: 405, reason: `GET is not allowed on ${normalized}` }
    }
    return { ok: false, status: 403, reason: `path ${normalized} is not in the Nexus proxy allowlist` }
  }
  if (upperMethod === 'POST') {
    if (isKnownPost) return { ok: true, targetPath: `/api${normalized}` }
    if (isKnownGet || isKnownPut || isKnownPatch || isKnownDelete) {
      return { ok: false, status: 405, reason: `POST is not allowed on ${normalized}` }
    }
    return { ok: false, status: 403, reason: `POST ${normalized} is not in the Nexus proxy allowlist` }
  }
  if (upperMethod === 'PUT') {
    if (isKnownPut) return { ok: true, targetPath: `/api${normalized}` }
    if (isKnownGet || isKnownPost || isKnownPatch || isKnownDelete) {
      return { ok: false, status: 405, reason: `PUT is not allowed on ${normalized}` }
    }
    return { ok: false, status: 403, reason: `PUT ${normalized} is not in the Nexus proxy allowlist` }
  }
  if (upperMethod === 'PATCH') {
    if (isKnownPatch) return { ok: true, targetPath: `/api${normalized}` }
    if (isKnownGet || isKnownPost || isKnownPut || isKnownDelete) {
      return { ok: false, status: 405, reason: `PATCH is not allowed on ${normalized}` }
    }
    return { ok: false, status: 403, reason: `PATCH ${normalized} is not in the Nexus proxy allowlist` }
  }
  if (upperMethod === 'DELETE') {
    if (isKnownDelete) return { ok: true, targetPath: `/api${normalized}` }
    if (isKnownGet || isKnownPost || isKnownPut || isKnownPatch) {
      return { ok: false, status: 405, reason: `DELETE is not allowed on ${normalized}` }
    }
    return { ok: false, status: 403, reason: `DELETE ${normalized} is not in the Nexus proxy allowlist` }
  }
  return { ok: false, status: 405, reason: `method ${upperMethod} is not allowed` }
}

export interface LoopbackForwardResult {
  readonly status: number
  readonly contentType: string
  readonly contentDisposition?: string | undefined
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
    if ((method === 'POST' || method === 'PUT' || method === 'PATCH' || method === 'DELETE') && bodyText !== undefined && bodyText.length > 0) {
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
          req.destroy(new Error('nexus-bridge: backend response exceeded 25 MiB limit'))
          return
        }
        chunks.push(chunk)
      })
      res.on('end', () => {
        const rawType = res.headers['content-type']
        const contentType = typeof rawType === 'string' && rawType.length > 0
          ? rawType
          : 'application/json; charset=utf-8'
        const rawDisp = res.headers['content-disposition']
        const contentDisposition = typeof rawDisp === 'string' && rawDisp.length > 0 ? rawDisp : undefined
        resolve({
          status: res.statusCode ?? 502,
          contentType,
          contentDisposition,
          body: Buffer.concat(chunks, totalBytes),
        })
      })
    })
    req.on('timeout', () => {
      req.destroy(new NexusBackendTimeoutError(`backend request timed out after ${String(timeoutMs)}ms`))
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
