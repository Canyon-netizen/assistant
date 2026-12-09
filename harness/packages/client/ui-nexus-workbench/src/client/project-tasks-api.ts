import { NEXUS_API_PREFIX_ROUTE } from '@nexus/dsh-host-nexus-bridge/shared'
import { readJson, type Fetcher } from './api.ts'

export interface ProjectTaskFocus {
  readonly projectId: string
  readonly taskId: string
}

export interface ProjectTaskLink {
  readonly task_id: string
  readonly title_at_link: string
  readonly state: 'available' | 'missing' | 'unavailable'
  readonly latest_run?: {
    readonly steps: readonly { readonly output_path?: string | null }[]
  } | null
  readonly task: {
    readonly title: string
    readonly due_at: number
    readonly task_status: 'pending' | 'in_progress' | 'completed'
    readonly status: string
  } | null
}

export async function listProjectTaskLinks(fetcher: Fetcher, projectId: string, signal: AbortSignal) {
  const response = await fetcher(NEXUS_API_PREFIX_ROUTE + '/research-projects/' + encodeURIComponent(projectId), { signal })
  const result = await readJson<{ readonly project: { readonly tasks: readonly ProjectTaskLink[] } }>(response)
  return result.project.tasks
}

export interface ProjectTaskOutput {
  readonly name: string
  readonly content: string
}

export async function fetchProjectTaskOutput(fetcher: Fetcher, outputPath: string, signal: AbortSignal) {
  const query = new URLSearchParams({ path: outputPath })
  const response = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/workflows/output?${query}`, { signal })
  const result = await readJson<Partial<ProjectTaskOutput> & { readonly status?: string }>(response)
  if (result.status !== 'ok' || typeof result.name !== 'string' || typeof result.content !== 'string') {
    throw new Error('Workflow output unavailable')
  }
  return { name: result.name, content: result.content }
}
