import { NEXUS_API_PREFIX_ROUTE } from '@nexus/dsh-host-nexus-bridge/shared'
import { readJson, type Fetcher } from './api.ts'

export interface TopicSummary {
  readonly exploration_id: string
  readonly title: string
  readonly status: 'survey' | 'pilot'
}

export interface PilotDraft {
  readonly data_and_split: string
  readonly baseline_and_controls: string
  readonly primary_metric: string
  readonly steps: readonly string[]
  readonly budget: string
  readonly advance: string
  readonly stop: string
  readonly inconclusive: string
  readonly follow_up: string
}

export interface TopicReport extends TopicSummary {
  readonly topic: string
  readonly constraints: string
  readonly online_search: boolean
  readonly queries: readonly string[]
  readonly source_warnings: readonly string[]
  readonly analysis: 'complete' | 'model_unavailable' | 'model_disabled' | 'no_excerpts' | 'unverified'
  readonly papers: readonly {
    readonly evidence_id: string
    readonly title: string
    readonly url: string | null
    readonly year: number | null
    readonly sources: readonly string[]
    readonly abstract: string
  }[]
  readonly findings: readonly {
    readonly evidence_id: string
    readonly observation: string
    readonly quote: string
    readonly section: string
    readonly excerpt_type: 'abstract' | 'body'
    readonly scope: 'direct' | 'adjacent'
  }[]
  readonly directions: readonly {
    readonly question: string
    readonly hypothesis: string
    readonly competing_explanation: string
    readonly why_now: string
    readonly evidence_ids: readonly string[]
  }[]
  readonly gaps: readonly string[]
  readonly experiment: PilotDraft | null
}

interface TopicJobInfo {
  readonly job_id: string
  readonly title: string
}

interface RunningTopicJob extends TopicJobInfo {
  readonly status: 'running'
  readonly stage: 'queued' | 'queries' | 'search' | 'synthesis' | 'saving'
  readonly progress: number
}

export type TopicJob = RunningTopicJob
  | (TopicJobInfo & { readonly status: 'done'; readonly report: TopicReport })
  | (TopicJobInfo & { readonly status: 'failed' | 'cancelled' })

const jobs = 'topic-explore/jobs'
const reports = 'topic-explorations'

async function request<T>(fetcher: Fetcher, path: string, init?: RequestInit): Promise<T> {
  return readJson<T>(await fetcher(`${NEXUS_API_PREFIX_ROUTE}/discovery/${path}`, init))
}

export async function startTopicExploration(
  fetcher: Fetcher, body: { topic: string; constraints: string; online_search: boolean; use_llm: boolean },
): Promise<TopicJob> {
  return request(fetcher, jobs, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify(body),
  })
}

export async function loadActiveTopicExploration(fetcher: Fetcher, signal: AbortSignal): Promise<RunningTopicJob | undefined> {
  return (await request<{ items: RunningTopicJob[] }>(fetcher, jobs, { signal })).items[0]
}

export async function loadTopicHistory(fetcher: Fetcher, signal: AbortSignal): Promise<readonly TopicSummary[]> {
  return (await request<{ items: TopicSummary[] }>(fetcher, reports, { signal })).items
}

export async function loadTopicReport(fetcher: Fetcher, id: string): Promise<TopicReport> {
  return request(fetcher, `${reports}/${encodeURIComponent(id)}`)
}

export async function loadTopicJob(fetcher: Fetcher, id: string, signal: AbortSignal): Promise<TopicJob> {
  return request(fetcher, `${jobs}/${encodeURIComponent(id)}`, { signal })
}

export async function cancelTopicJob(fetcher: Fetcher, id: string): Promise<TopicJob> {
  return request(fetcher, `${jobs}/${encodeURIComponent(id)}/cancel`, { method: 'POST' })
}
