import { NEXUS_API_PREFIX_ROUTE } from '@nexus/dsh-host-nexus-bridge/shared'
import { readJson, type Fetcher } from './api.ts'

export const reviewDecisions = ['accepted', 'needs_work', 'insufficient_evidence'] as const
export type ReviewDecision = typeof reviewDecisions[number]
export type OpenTaskReview = (taskId: string, runId?: string) => void
const terminalStatuses = ['ok', 'partial', 'failed', 'interrupted'] as const
type TerminalStatus = typeof terminalStatuses[number]
const evidenceStates = ['ready', 'empty', 'missing', 'oversize', 'unstable', 'unavailable'] as const
type EvidenceState = typeof evidenceStates[number]
type CurrentState = EvidenceState | 'unchanged' | 'changed'

export interface ReviewTask {
  readonly id: string
  readonly title: string
  readonly task_status: string
  readonly plan_context: { readonly objective: string; readonly step: { readonly acceptance: string } } | null
}

export interface ReviewRun {
  readonly run_id: string
  readonly name: string
  readonly status: TerminalStatus
  readonly started_ts: number
}

export interface ReviewEvidence {
  readonly key: string
  readonly step_id: string
  readonly kind: 'output' | 'bundle'
  readonly state: EvidenceState
  readonly path: unknown
  readonly reason: string
  readonly size: number | null
  readonly sha256: string | null
}

export interface PreparedReview {
  readonly task_id: string
  readonly task_version: string
  readonly review_revision: number
  readonly context_digest: string
  readonly run: ReviewRun
  readonly criteria: string
  readonly evidence: readonly ReviewEvidence[]
  readonly warnings: readonly string[]
}

export interface ReviewSubmission {
  readonly request_id: string
  readonly task_version: string
  readonly review_revision: number
  readonly context_digest: string
  readonly run_id: string
  readonly criteria: string
  readonly evidence_keys: readonly string[]
  readonly decision: ReviewDecision
  readonly notes: string
  readonly acknowledge_limits: boolean
  readonly complete_task: boolean
}

export interface ReviewReceipt {
  readonly task_id: string
  readonly author: 'human'
  readonly request_id: string
  readonly created_at: number
  readonly sequence: number
  readonly run: ReviewRun
  readonly criteria: string
  readonly evidence: readonly ReviewEvidence[]
  readonly warnings: readonly string[]
  readonly decision: ReviewDecision
  readonly notes: string
  readonly complete_task: boolean
}

interface ReviewCurrent {
  readonly newer_run: boolean
  readonly run_state: 'unchanged' | 'changed' | 'unavailable'
  readonly task_state: 'unchanged' | 'changed' | 'missing'
  readonly evidence: readonly { readonly key: string; readonly state: CurrentState }[]
}

export interface ReviewHistory {
  readonly total: number
  readonly reviews: readonly ReviewReceipt[]
  readonly current: ReviewCurrent | null
}

export interface ReviewDraft {
  readonly runId: string
  readonly criteria: string
  readonly notes: string
  readonly decision: ReviewDecision | ''
  readonly evidenceKeys: readonly string[]
  readonly acknowledgeLimits: boolean
  readonly completeTask: boolean
  readonly prepared?: PreparedReview | undefined
  readonly pending?: ReviewSubmission | undefined
}

export const emptyReviewDraft: ReviewDraft = {
  runId: '', criteria: '', notes: '', decision: '', evidenceKeys: [], acknowledgeLimits: false, completeTask: false,
}

export const clearReviewPreparation: Partial<ReviewDraft> = {
  prepared: undefined, evidenceKeys: [], acknowledgeLimits: false, completeTask: false,
}

export function isReviewTaskId(value: string): boolean {
  return /^[a-f0-9]{32}$/.test(value)
}

export function isReviewRunStatus(status: string | undefined): status is TerminalStatus {
  return terminalStatuses.some(value => value === status)
}

function validDigest(value: unknown): boolean {
  return typeof value === 'string' && /^[a-f0-9]{64}$/.test(value)
}

function isRun(value: unknown): value is ReviewRun {
  const run = value as ReviewRun | null
  return Boolean(run && typeof run.run_id === 'string' && /^[a-z0-9_.-]{1,160}$/i.test(run.run_id)
    && typeof run.name === 'string' && Number.isFinite(run.started_ts) && isReviewRunStatus(run.status))
}

function validEvidence(items: unknown): boolean {
  return Array.isArray(items) && items.length <= 16 && items.every(item =>
    item && typeof item.key === 'string' && typeof item.step_id === 'string'
    && (item.kind === 'output' || item.kind === 'bundle') && evidenceStates.includes(item.state)
    && typeof item.reason === 'string' && (item.state !== 'ready'
      || (typeof item.path === 'string' && validDigest(item.sha256) && Number.isInteger(item.size) && item.size > 0)))
    && new Set(items.map(item => item.key)).size === items.length
}

function validWarnings(items: unknown): boolean {
  return Array.isArray(items) && items.every(item => typeof item === 'string')
}

function isReceipt(item: ReviewReceipt | null | undefined, taskId: string): item is ReviewReceipt {
  return Boolean(item && item.task_id === taskId && typeof item.request_id === 'string' && isReviewTaskId(item.request_id)
    && item.author === 'human' && Number.isFinite(item.created_at) && Number.isInteger(item.sequence)
    && isRun(item.run) && reviewDecisions.includes(item.decision) && typeof item.criteria === 'string'
    && typeof item.notes === 'string' && typeof item.complete_task === 'boolean'
    && validEvidence(item.evidence) && validWarnings(item.warnings))
}

function taskPath(taskId: string): string {
  if (!isReviewTaskId(taskId)) throw new Error('Invalid research task ID')
  return `${NEXUS_API_PREFIX_ROUTE}/proactive/task-reminders/${taskId}`
}

function jsonPost(body: object, signal?: AbortSignal): RequestInit {
  return { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body), signal: signal ?? null }
}

export async function fetchReviewTask(fetcher: Fetcher, taskId: string, signal: AbortSignal): Promise<ReviewTask> {
  const { task } = await readJson<{ task?: ReviewTask }>(await fetcher(taskPath(taskId), { signal }))
  if (!task || task.id !== taskId || typeof task.title !== 'string' || typeof task.task_status !== 'string'
    || (task.plan_context !== null && (typeof task.plan_context?.objective !== 'string'
      || typeof task.plan_context.step?.acceptance !== 'string'))) {
    throw new Error('Research task response did not match this task')
  }
  return task
}

export interface ReviewRunPage {
  readonly runs: readonly ReviewRun[]
  readonly nextOffset: number | null
}

export async function fetchReviewRuns(
  fetcher: Fetcher, taskId: string, offset: number, signal: AbortSignal,
): Promise<ReviewRunPage> {
  const response = await readJson<{
    task_id: string
    runs: { task_context?: { id: string }; status: string }[]
    next_offset: number | null
  }>(await fetcher(taskPath(taskId) + '/runs?' + new URLSearchParams({ offset: String(offset) }), { signal }))
  if (response?.task_id !== taskId || !Array.isArray(response.runs)
    || response.runs.some(run => run?.task_context?.id !== taskId
      || (!isRun(run) && run.status !== 'pending' && run.status !== 'running'))
    || (response.next_offset !== null && (!Number.isInteger(response.next_offset) || response.next_offset <= offset))) {
    throw new Error('Research run list did not match this task')
  }
  return { runs: response.runs.filter((run): run is ReviewRun & typeof run => isRun(run)), nextOffset: response.next_offset }
}

export async function fetchReviewHistory(fetcher: Fetcher, taskId: string, signal: AbortSignal): Promise<ReviewHistory> {
  const response = await readJson<ReviewHistory & { task_id: string }>(
    await fetcher(taskPath(taskId) + '/reviews', { signal }),
  )
  if (response?.task_id !== taskId || !Array.isArray(response.reviews) || !Number.isInteger(response.total)
    || response.total < response.reviews.length || response.reviews.some(item => !isReceipt(item, taskId))) {
    throw new Error('Research review history did not match this task')
  }
  const current = response.current
  if (response.reviews.length ? (
    !current || typeof current.newer_run !== 'boolean' || !Array.isArray(current.evidence)
    || !['unchanged', 'changed', 'unavailable'].includes(current.run_state)
    || !['unchanged', 'changed', 'missing'].includes(current.task_state)
    || current.evidence.some(item => !item || typeof item.key !== 'string'
      || (!evidenceStates.includes(item.state as EvidenceState) && item.state !== 'unchanged' && item.state !== 'changed'))
  ) : current !== null) {
    throw new Error('Research review history did not include current evidence checks')
  }
  return response
}

export async function prepareReview(
  fetcher: Fetcher, taskId: string, runId: string, criteria: string, signal: AbortSignal,
): Promise<PreparedReview> {
  const response = await readJson<{ prepared?: PreparedReview }>(
    await fetcher(taskPath(taskId) + '/reviews/prepare', jsonPost({ run_id: runId, criteria }, signal)),
  )
  const prepared = response?.prepared
  if (!prepared || prepared.task_id !== taskId || !isRun(prepared.run) || prepared.run.run_id !== runId
    || prepared.criteria !== criteria || !validDigest(prepared.task_version) || !validDigest(prepared.context_digest)
    || !Number.isInteger(prepared.review_revision) || prepared.review_revision < 0
    || !validEvidence(prepared.evidence) || !validWarnings(prepared.warnings)) {
    throw new Error('Research review preparation did not match this task and run')
  }
  return prepared
}

export async function resolveReviewSubmission(
  fetcher: Fetcher, taskId: string, submission: ReviewSubmission, checkReceipt: boolean,
): Promise<ReviewReceipt> {
  const path = taskPath(taskId) + '/reviews'
  const response = await readJson<{ review?: ReviewReceipt }>(checkReceipt
    ? await fetcher(path + '/requests/' + submission.request_id)
    : await fetcher(path, jsonPost(submission)))
  const item = response?.review
  if (!isReceipt(item, taskId) || item.request_id !== submission.request_id || item.run.run_id !== submission.run_id
    || item.criteria !== submission.criteria || item.notes !== submission.notes || item.decision !== submission.decision
    || item.complete_task !== submission.complete_task || item.evidence.length !== submission.evidence_keys.length
    || item.evidence.some((evidence, index) => evidence.key !== submission.evidence_keys[index])) {
    throw new Error('Research review receipt did not match the submission')
  }
  return item
}

export function reviewDownloadUrl(path: string): string {
  return NEXUS_API_PREFIX_ROUTE + '/workflows/output/download?' + new URLSearchParams({ path })
}
