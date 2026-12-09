import { NEXUS_API_PREFIX_ROUTE, type NexusBrainstormMapDetail } from '@nexus/dsh-host-nexus-bridge/shared'
import { readJson, type Fetcher } from './api.ts'

export const proposalPresets = ['general', 'experiment', 'writing', 'rebuttal', 'architecture'] as const
type ProposalPreset = typeof proposalPresets[number]

export interface ProposalOption {
  readonly option_id: string
  readonly title: string
  readonly angle: string
  readonly summary: string
  readonly steps: readonly string[]
  readonly pros: readonly string[]
  readonly cons: readonly string[]
  readonly effort_level: 'low' | 'medium' | 'high'
  readonly best_for: string
  readonly draft_content: string
  readonly model_name: string
  readonly error: string
}

export interface Synthesis {
  readonly title: string
  readonly summary: string
  readonly merged_content: string
  readonly rationale: string
}

export interface ProposalSet {
  readonly proposal_id: string
  readonly prompt: string
  readonly project_id: string
  readonly options: readonly ProposalOption[]
  readonly created_at: string
  readonly selected_option_id?: string | null
  readonly synthesized_result?: Synthesis | null
}

async function request<T>(fetcher: Fetcher, path: string, body?: object, method = 'POST'): Promise<T> {
  return readJson<T>(await fetcher(`${NEXUS_API_PREFIX_ROUTE}/${path}`, body === undefined ? undefined : {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  }))
}

export function loadProposalPresets(fetcher: Fetcher) {
  return request<{ readonly presets: Partial<Record<ProposalPreset, readonly string[]>> }>(fetcher, 'proposals/presets')
}

export function loadProposalHistory(fetcher: Fetcher) {
  return request<readonly ProposalSet[]>(fetcher, 'proposals/history?limit=20')
}

export function generateProposals(fetcher: Fetcher, input: {
  readonly prompt: string
  readonly preset: ProposalPreset
  readonly num_options: number
  readonly context: string
  readonly project_id: string
}) {
  return request<ProposalSet>(fetcher, 'proposals/generate', input)
}

export function loadProposal(fetcher: Fetcher, id: string) {
  return request<ProposalSet>(fetcher, `proposals/${encodeURIComponent(id)}`)
}

export function adoptProposalOption(fetcher: Fetcher, id: string, optionId: string) {
  return request<{ readonly proposal: ProposalSet; readonly adopted_prompt: string }>(
    fetcher, `proposals/${encodeURIComponent(id)}/select`, { option_id: optionId },
  )
}

export function synthesizeProposalOptions(fetcher: Fetcher, id: string, optionIds: readonly string[], instruction: string) {
  return request<{ readonly synthesis: Synthesis }>(
    fetcher, `proposals/${encodeURIComponent(id)}/synthesize`, { option_ids: optionIds, instruction },
  )
}

export function developBrainstormNode(fetcher: Fetcher, mapId: string, nodeId: string, operation: 'expand' | 'critique', useModel: boolean) {
  return request<{ readonly map: NexusBrainstormMapDetail }>(
    fetcher, `brainstorm/maps/${encodeURIComponent(mapId)}/${operation}`, { node_id: nodeId, use_llm: useModel },
  )
}

export function updateBrainstormCollapsed(fetcher: Fetcher, mapId: string, nodeId: string, collapsed: boolean) {
  return request<{ readonly map: NexusBrainstormMapDetail }>(
    fetcher, `brainstorm/maps/${encodeURIComponent(mapId)}/nodes/${encodeURIComponent(nodeId)}`, { collapsed }, 'PATCH',
  )
}
