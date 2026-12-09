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
