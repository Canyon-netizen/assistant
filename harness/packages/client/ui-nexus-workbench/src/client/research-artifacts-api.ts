import { NEXUS_API_PREFIX_ROUTE } from '@nexus/dsh-host-nexus-bridge/shared'
import { readJson, type Fetcher } from './api.ts'

const runStates = ['ok', 'partial', 'failed', 'interrupted'] as const
const stepStates = ['pending', 'running', 'ok', 'failed', 'skipped'] as const
const fileStates = ['available', 'empty', 'missing', 'unavailable'] as const
const reviewStates = ['none', 'recorded', 'unavailable'] as const
const artifactKinds = ['output_path', 'bundle_path'] as const

export interface ArtifactProjectScope {
  readonly id: string
  readonly revision?: number | undefined
}

export interface ResearchArtifact {
  readonly run_id: string
  readonly workflow: string
  readonly run_status: typeof runStates[number]
  readonly started_ts: number
  readonly step_id: string
  readonly step_status: typeof stepStates[number]
  readonly accept?: string | null
  readonly accept_declared?: boolean
  readonly warning?: string | null
  readonly path: string
  readonly kind: typeof artifactKinds[number]
  readonly filename: string
  readonly task_id: string | null
  readonly task_title: string | null
  readonly file: { readonly state: typeof fileStates[number]; readonly reason: string }
  readonly review: {
    readonly state: typeof reviewStates[number]
    readonly reason: string
    readonly summary: { readonly label: string; readonly run_id: string } | null
  }
}

export interface ResearchArtifactPage {
  readonly status: 'ok'
  readonly scope: 'registered_terminal_artifacts_current_files'
  readonly project: { readonly id: string; readonly revision: number } | null
  readonly items: readonly ResearchArtifact[]
  readonly next_cursor: string | null
}

export interface ArtifactRun {
  readonly run_id: string
  readonly name: string
  readonly status: typeof runStates[number]
  readonly steps: readonly {
    readonly id: string
    readonly status: typeof stepStates[number]
    readonly accept?: string | null
    readonly accept_declared?: boolean
  }[]
}

export function artifactKey(item: ResearchArtifact): string {
  return JSON.stringify([item.run_id, item.step_id, item.kind])
}

function isRunId(value: unknown): boolean {
  return typeof value === 'string' && /^[A-Za-z0-9_.-]{1,160}$/.test(value)
}

function validArtifact(item: ResearchArtifact): boolean {
  if (!item || !isRunId(item.run_id) || typeof item.workflow !== 'string' || !runStates.includes(item.run_status)
    || !Number.isFinite(item.started_ts) || item.started_ts <= 0 || typeof item.step_id !== 'string' || !item.step_id
    || !stepStates.includes(item.step_status) || !artifactKinds.includes(item.kind)
    || typeof item.path !== 'string' || !item.path || typeof item.filename !== 'string' || !item.filename
    || (item.task_id !== null && (typeof item.task_id !== 'string' || typeof item.task_title !== 'string'))
    || !fileStates.includes(item.file?.state) || typeof item.file.reason !== 'string'
    || !reviewStates.includes(item.review?.state) || typeof item.review.reason !== 'string'
    || (item.warning != null && typeof item.warning !== 'string')) return false
  return item.review.state !== 'recorded'
    || (typeof item.review.summary?.label === 'string' && isRunId(item.review.summary.run_id))
}

export async function fetchResearchArtifacts(
  fetcher: Fetcher, project: ArtifactProjectScope | undefined, cursor: string | null, signal: AbortSignal,
): Promise<ResearchArtifactPage> {
  const limit = project ? 12 : 5
  const params = new URLSearchParams({ limit: String(limit) })
  if (project) params.set('project_id', project.id)
  if (cursor) params.set('cursor', cursor)
  const response = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/research-artifacts?${params}`, { signal })
  const page = await readJson<ResearchArtifactPage>(response)
  if (page?.status !== 'ok' || page.scope !== 'registered_terminal_artifacts_current_files'
    || !Array.isArray(page.items) || page.items.length > limit || !page.items.every(validArtifact)
    || !(page.next_cursor === null || (typeof page.next_cursor === 'string'
      && page.items.length > 0 && page.next_cursor.length > 0
      && page.next_cursor.length <= 1024 && page.next_cursor !== cursor))) {
    throw new Error('Invalid research artifact catalog')
  }
  if (project
    ? page.project?.id !== project.id || !Number.isInteger(page.project.revision)
      || (project.revision !== undefined && page.project.revision !== project.revision)
    : page.project !== null) throw new Error('Research artifact catalog scope changed')
  if (new Set(page.items.map(artifactKey)).size !== page.items.length) throw new Error('Duplicate research artifacts')
  return page
}

export async function fetchArtifactRun(fetcher: Fetcher, runId: string, signal: AbortSignal): Promise<ArtifactRun> {
  const response = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/workflows/runs/${encodeURIComponent(runId)}`, { signal })
  const run = await readJson<ArtifactRun>(response)
  if (run?.run_id !== runId || typeof run.name !== 'string' || !runStates.includes(run.status)
    || !Array.isArray(run.steps) || !run.steps.every(step =>
      step && typeof step.id === 'string' && stepStates.includes(step.status))) {
    throw new Error('Original workflow run unavailable')
  }
  return run
}

export function artifactDownloadHref(path: string): string {
  const query = new URLSearchParams({ path })
  return `${NEXUS_API_PREFIX_ROUTE}/workflows/output/download?${query}`
}
