import { NEXUS_API_PREFIX_ROUTE } from '@nexus/dsh-host-nexus-bridge/shared'
import { readJson, type Fetcher } from './api.ts'

export const experimentFields = [
  'question', 'hypothesis', 'data_and_split', 'baseline_and_controls', 'primary_metric',
  'budget', 'advance', 'stop', 'inconclusive', 'follow_up',
] as const
export const confirmationFields = [
  'data_version', 'code_version', 'baseline_command', 'variant_command', 'metric_name', 'metric_unit',
] as const
type TextField = typeof experimentFields[number] | typeof confirmationFields[number]
export type ExperimentProtocol = Record<TextField, string> & {
  readonly steps: readonly string[]
  readonly repetitions: number | null
}

export interface ExperimentCard {
  readonly id: string
  readonly project_id: string
  readonly exploration_id: string
  readonly state: 'draft' | 'confirmed'
  readonly revision: number
  readonly protocol: ExperimentProtocol
  readonly evidence: readonly {
    readonly evidence_id: string
    readonly quote: string
    readonly section: string
    readonly scope: 'direct' | 'adjacent'
    readonly paper: { readonly title: string; readonly url?: string | null }
  }[]
}

function projectPath(projectId: string): string {
  return NEXUS_API_PREFIX_ROUTE + '/research-projects/' + encodeURIComponent(projectId) + '/experiments'
}

export async function createExperiment(
  fetcher: Fetcher, projectId: string, explorationId: string, requestId: string,
): Promise<ExperimentCard> {
  const response = await fetcher(projectPath(projectId), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ exploration_id: explorationId, request_id: requestId }),
  })
  return readJson(response)
}

export async function listExperiments(fetcher: Fetcher, projectId: string, signal: AbortSignal) {
  return readJson<{ readonly cards: readonly ExperimentCard[]; readonly read_only: boolean }>(
    await fetcher(projectPath(projectId), { signal }),
  )
}

export async function updateExperiment(
  fetcher: Fetcher, current: ExperimentCard, protocol: ExperimentProtocol, state: ExperimentCard['state'],
): Promise<ExperimentCard> {
  const response = await fetcher(projectPath(current.project_id) + '/' + encodeURIComponent(current.id), {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ revision: current.revision, protocol, state }),
  })
  return readJson(response)
}

export interface ExperimentRunReceipt {
  readonly run_id: string
  readonly arm: 'baseline' | 'variant'
  readonly repetition: number
  readonly state: 'pending' | 'running' | 'interrupted' | 'failed' | 'missing' | 'measured'
    | 'unverified' | 'unavailable' | 'dry_run'
  readonly workflow_status: string | null
  readonly metric?: { readonly name: string; readonly unit: string; readonly value: number }
  readonly conditions?: { readonly dataset: string; readonly split: string }
  readonly artifact_path?: string | null
  readonly execution_environment?: string | null
  readonly code_commit?: string | null
}

function runsPath(card: ExperimentCard): string {
  return projectPath(card.project_id) + '/' + encodeURIComponent(card.id) + '/runs'
}

export async function listExperimentRuns(fetcher: Fetcher, card: ExperimentCard, signal: AbortSignal) {
  return readJson<{ readonly runs: readonly ExperimentRunReceipt[]; readonly read_only: boolean }>(
    await fetcher(runsPath(card), { signal }),
  )
}

export async function linkExperimentRun(
  fetcher: Fetcher, card: ExperimentCard, runId: string, arm: ExperimentRunReceipt['arm'], repetition: number,
): Promise<void> {
  await readJson(await fetcher(runsPath(card), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ run_id: runId, revision: card.revision, arm, repetition }),
  }))
}
