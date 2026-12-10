import { NEXUS_API_PREFIX_ROUTE, type NexusResearchProjectsResponse } from '@nexus/dsh-host-nexus-bridge/shared'
import { fetchResearchProjects, readJson, type Fetcher } from './api.ts'

export const planWorkflows = [
  'manual', 'paper_deep_read', 'repro_bench', 'experiment_report', 'literature_map',
  'method_contrast', 'citation_audit', 'paper_ingest', 'daily_paper_digest', 'research_proposal',
] as const

export interface PlanStep {
  readonly title: string
  readonly instructions: string
  readonly output: string
  readonly acceptance: string
  readonly workflow: typeof planWorkflows[number]
}

export interface PlanContent {
  readonly rationale: string
  readonly steps: readonly PlanStep[]
}

export interface PlanTarget {
  readonly projectId: string
  readonly planId?: string | undefined
}

export type PilotDecision = 'advance' | 'stop' | 'inconclusive'
export type TaskStatus = 'pending' | 'in_progress' | 'completed'

export interface ProjectPlan {
  readonly id: string
  readonly project_id: string
  readonly revision: number
  readonly project_revision: number
  readonly project_status: 'active' | 'archived'
  readonly state: 'generating' | 'draft' | 'approved' | 'failed' | 'cancelled' | 'interrupted'
  readonly stale: boolean
  readonly body: PlanContent | null
  readonly project: { readonly title: string; readonly objective: string }
  readonly current_project?: { readonly title: string; readonly objective: string }
  readonly origin: {
    readonly exploration?: {
      readonly id: string
      readonly direction_index: number | null
      readonly phase: 'pilot' | 'survey'
      readonly title: string
    }
  }
  readonly outcome?: { readonly decision: PilotDecision; readonly observations: string; readonly updated_at: number } | null
  readonly tasks: readonly {
    readonly task_id: string
    readonly state: 'available' | 'missing' | 'unavailable'
    readonly task: { readonly title: string; readonly task_status: TaskStatus; readonly due_at: number } | null
    readonly run_state: 'not_checked' | 'unavailable' | 'ok'
    readonly latest_run: { readonly run_id: string; readonly status: string } | null
  }[]
}

function planPath(projectId: string, planId?: string): string {
  const root = `/research-projects/${encodeURIComponent(projectId)}/plans`
  return planId === undefined ? root : `${root}/${encodeURIComponent(planId)}`
}

async function request<T>(
  fetcher: Fetcher, path: string, options?: { readonly signal?: AbortSignal; readonly method?: 'POST' | 'PATCH' | 'PUT'; readonly json?: object },
): Promise<T> {
  const { json, ...init } = options ?? {}
  return readJson<T>(await fetcher(`${NEXUS_API_PREFIX_ROUTE}${path}`, json ? {
    ...init, headers: { 'content-type': 'application/json' }, body: JSON.stringify(json),
  } : init))
}

export async function loadResearchProjects(fetcher: Fetcher, includeArchived: boolean): Promise<NexusResearchProjectsResponse> {
  return includeArchived ? request(fetcher, '/research-projects?include_archived=true') : fetchResearchProjects(fetcher)
}

export const loadProjectPlans = async (fetcher: Fetcher, projectId: string, signal: AbortSignal): Promise<readonly ProjectPlan[]> =>
  (await request<{ plans: ProjectPlan[] }>(fetcher, planPath(projectId), { signal })).plans

async function changePlan(
  fetcher: Fetcher, projectId: string, planId: string, method: 'POST' | 'PATCH' | 'PUT', action: string, json: object,
): Promise<ProjectPlan> {
  return (await request<{ plan: ProjectPlan }>(fetcher, planPath(projectId, planId) + action, { method, json })).plan
}

export function saveProjectPlan(fetcher: Fetcher, plan: ProjectPlan, content: PlanContent): Promise<ProjectPlan> {
  return changePlan(fetcher, plan.project_id, plan.id, 'PATCH', '', {
    revision: plan.revision, project_revision: plan.project_revision, content,
  })
}

export function approveProjectPlan(fetcher: Fetcher, plan: ProjectPlan, dueAt: string): Promise<ProjectPlan> {
  return changePlan(fetcher, plan.project_id, plan.id, 'POST', '/approve', {
    revision: plan.revision, project_revision: plan.project_revision, due_at: dueAt,
  })
}

export function stopProjectPlan(fetcher: Fetcher, plan: ProjectPlan): Promise<ProjectPlan> {
  return changePlan(fetcher, plan.project_id, plan.id, 'POST', '/stop', { revision: plan.revision })
}

export function setPlanTaskStatus(fetcher: Fetcher, plan: ProjectPlan, taskId: string, status: TaskStatus): Promise<ProjectPlan> {
  return changePlan(fetcher, plan.project_id, plan.id, 'PATCH', `/tasks/${encodeURIComponent(taskId)}`, { status })
}

export function savePilotOutcome(
  fetcher: Fetcher, plan: ProjectPlan, decision: PilotDecision, observations: string,
): Promise<ProjectPlan> {
  return changePlan(fetcher, plan.project_id, plan.id, 'PUT', '/outcome', { revision: plan.revision, decision, observations })
}
