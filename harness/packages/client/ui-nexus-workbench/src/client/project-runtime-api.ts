import { NEXUS_API_PREFIX_ROUTE } from '@nexus/dsh-host-nexus-bridge/shared'
import { readJson, type Fetcher } from './api.ts'

export interface ProjectRunReceipt {
  readonly run_id: string
  readonly requested_provider: string
  readonly requested_model: string
  readonly actual_provider: string
  readonly actual_model: string
  readonly source: 'unknown' | 'loopback' | 'api' | 'cli'
  readonly status: 'running' | 'completed' | 'failed' | 'interrupted' | 'cancelled'
  readonly error_kind: string
  readonly reason: string
  readonly started_ts: number
  readonly finished_ts: number | null
}

export interface ProjectRuntimeTask {
  readonly task_id: string
  readonly title: string
  readonly status: 'queued' | 'running' | 'waiting_approval' | 'completed' | 'rejected'
    | 'failed' | 'cancelled' | 'needs_attention'
  readonly channel: 'web_ui' | 'feishu' | 'wecom' | 'telegram' | 'github' | 'api'
  readonly current_step: string
  readonly progress_pct: number
  readonly error_message: string
  readonly pause_reason?: string
  readonly approval: {
    readonly status: 'pending' | 'approved' | 'rejected' | 'revision_requested'
    readonly created_at: number
    readonly decided_at: number | null
  } | null
  readonly runs: readonly ProjectRunReceipt[]
}

export async function fetchProjectRuntime(fetcher: Fetcher, projectId: string, signal: AbortSignal) {
  const path = NEXUS_API_PREFIX_ROUTE + '/superagent/project-runtime/' + encodeURIComponent(projectId)
  return readJson<{ readonly tasks: readonly ProjectRuntimeTask[] }>(await fetcher(path, { signal }))
}
