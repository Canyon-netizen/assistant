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

function experimentPath(projectId: string, planId: string): string {
  return NEXUS_API_PREFIX_ROUTE + '/research-projects/' + encodeURIComponent(projectId)
    + '/plans/' + encodeURIComponent(planId) + '/experiment'
}

export interface PlanExperiment {
  readonly card: ExperimentCard | null
  readonly read_only: boolean
}

/** Read the execution card attached to one approved pilot plan. */
export async function loadExperiment(
  fetcher: Fetcher, projectId: string, planId: string, signal: AbortSignal,
): Promise<PlanExperiment> {
  return readJson(await fetcher(experimentPath(projectId, planId), { signal }))
}

/** Create the card or recover it on a retried request for the same plan. */
export async function createExperiment(fetcher: Fetcher, projectId: string, planId: string): Promise<ExperimentCard> {
  return readJson(await fetcher(experimentPath(projectId, planId), { method: 'POST' }))
}

/** Save against the experiment revision the user opened. */
export async function updateExperiment(
  fetcher: Fetcher, current: ExperimentCard, protocol: ExperimentProtocol, state: ExperimentCard['state'],
): Promise<ExperimentCard> {
  return readJson(await fetcher(experimentPath(current.project_id, current.id), {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ revision: current.revision, protocol, state }),
  }))
}

export interface ExperimentRunReceipt {
  readonly run_id: string
  readonly arm: 'baseline' | 'variant'
  readonly repetition: number
  readonly state: 'pending' | 'running' | 'interrupted' | 'failed' | 'missing' | 'measured'
    | 'unverified' | 'unavailable' | 'dry_run'
  readonly workflow_status: string | null
  readonly metric?: { readonly name: string; readonly unit: string; readonly value: number }
  readonly conditions?: { readonly dataset: string; readonly split: string; readonly data_sha256?: string }
  readonly artifact_path?: string | null
  readonly execution_environment?: string | null
  readonly code_commit?: string | null
}

function runsPath(card: ExperimentCard): string {
  return experimentPath(card.project_id, card.id) + '/runs'
}

/** Read saved runs for the confirmed card. */
export async function listExperimentRuns(fetcher: Fetcher, card: ExperimentCard, signal: AbortSignal) {
  return readJson<{ readonly runs: readonly ExperimentRunReceipt[]; readonly read_only: boolean }>(
    await fetcher(runsPath(card), { signal }),
  )
}

/** Link a saved reproduction run to the chosen arm and repetition. */
export async function linkExperimentRun(
  fetcher: Fetcher, card: ExperimentCard, runId: string, arm: ExperimentRunReceipt['arm'], repetition: number,
): Promise<void> {
  await readJson(await fetcher(runsPath(card), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ run_id: runId, revision: card.revision, arm, repetition }),
  }))
}
