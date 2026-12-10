import { NEXUS_API_PREFIX_ROUTE } from '@nexus/dsh-host-nexus-bridge/shared'
import { readJson, type Fetcher } from './api.ts'
import type { ExperimentRunReceipt } from './experiment-api.ts'
import type { NoteKind, ReadingSource } from './reading-api.ts'

interface Version {
  readonly id: string
  readonly revision: number
}

/** The title and revision shown for one manuscript in the current project. */
export interface EvidenceManuscript extends Version {
  readonly title: string
}

/** An exact version of a note attached to a paper on the project shelf. */
export interface ReadingNoteVersion {
  readonly paper_id: string
  readonly kind: NoteKind
  readonly version: number
}

/** The confirmed experiment and source revisions selected for review. */
export interface EvidenceSelection {
  readonly card_id: string
  readonly card_revision: number
  readonly run_ids: readonly string[]
  readonly manuscript: Version | null
  readonly reading_notes?: readonly ReadingNoteVersion[]
}

type EvidenceIssue =
  | { readonly kind: 'run'; readonly source: string; readonly state: ExperimentRunReceipt['state'] }
  | { readonly kind: 'no_measurements' | 'no_comparable_pair' }
  | { readonly kind: 'artifact' | 'missing_keys' | 'duplicate_keys' | 'note_missing' | 'note_unlinked' | 'note_stale'; readonly source: string }
  | { readonly kind: 'unsupported_claims' | 'placeholders' | 'numerical_conflicts'
      | 'unpaired_measurements'; readonly count: number }

interface EvidenceRun extends Omit<ExperimentRunReceipt, 'workflow_status' | 'artifact_path'> {
  readonly started_at: string | null
  readonly completed_at: string | null
  readonly created_at: string
}

type EvidenceReadingNote = ReadingNoteVersion & (
  | { readonly state: 'missing' }
  | {
    readonly state: 'verified' | 'unlinked' | 'stale'
    readonly created_at: string
    readonly excerpt: string
    readonly source: ReadingSource | null
  }
)

/** The evidence and outstanding issues shown before saving a snapshot. */
export interface EvidencePreview {
  readonly digest: string
  readonly manifest: {
    readonly experiment: Version
    readonly manuscript: (Version & { readonly title: string }) | null
    readonly runs: readonly EvidenceRun[]
    readonly reading_notes?: readonly EvidenceReadingNote[]
    readonly issues: readonly EvidenceIssue[]
  }
}

/** The saved snapshot identifier and source revision used by each download. */
export interface SavedEvidence {
  readonly id: string
  readonly card_id: string
  readonly card_revision: number
  readonly created_at: string
  readonly digest: string
}

/** Formats available for download from a saved evidence snapshot. */
export const evidenceDownloadKinds = ['meeting', 'writing', 'progress'] as const

function evidencePath(projectId: string): string {
  return NEXUS_API_PREFIX_ROUTE + '/research-projects/' + encodeURIComponent(projectId) + '/evidence-exports'
}

/**
 * List saved evidence snapshots for the current project.
 * @param fetcher The workbench request client.
 * @param projectId The project whose snapshots to read.
 * @param signal Cancels the request when leaving the panel.
 * @returns The snapshot list and the project's read-only state.
 */
export async function listEvidenceExports(
  fetcher: Fetcher, projectId: string, signal: AbortSignal,
): Promise<{ readonly exports: readonly SavedEvidence[]; readonly read_only: boolean }> {
  return readJson<{ readonly exports: readonly SavedEvidence[]; readonly read_only: boolean }>(
    await fetcher(evidencePath(projectId), { signal }),
  )
}

/**
 * List the manuscripts available in the current project.
 * @param fetcher The workbench request client.
 * @param projectId The project whose manuscripts to read.
 * @param signal Cancels the request when leaving the panel.
 * @returns The available manuscripts and their current revisions.
 */
export async function listEvidenceManuscripts(
  fetcher: Fetcher, projectId: string, signal: AbortSignal,
): Promise<{ readonly manuscripts: readonly EvidenceManuscript[] }> {
  const query = new URLSearchParams({ project_id: projectId })
  return readJson<{ readonly manuscripts: readonly EvidenceManuscript[] }>(
    await fetcher(NEXUS_API_PREFIX_ROUTE + '/paper-studio/manuscripts?' + query, { signal }),
  )
}

/**
 * Resolve evidence for a selection before it is saved.
 * @param fetcher The workbench request client.
 * @param projectId The project containing the selected sources.
 * @param selection The selected experiment revision, runs and optional manuscript.
 * @returns The source digest and the manifest displayed for review.
 */
export async function previewEvidence(
  fetcher: Fetcher, projectId: string, selection: EvidenceSelection,
): Promise<EvidencePreview> {
  return readJson<EvidencePreview>(await fetcher(evidencePath(projectId) + '/preview', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(selection),
  }))
}

/**
 * Save a reviewed selection while its source digest still matches.
 * @param fetcher The workbench request client.
 * @param projectId The project in which to store the snapshot.
 * @param id The snapshot identifier used for retries.
 * @param selection The same sources selected in the reviewed preview.
 * @param digest The source digest returned by the preview.
 * @returns The saved snapshot and its source revision.
 */
export async function saveEvidence(
  fetcher: Fetcher, projectId: string, id: string, selection: EvidenceSelection, digest: string,
): Promise<SavedEvidence> {
  return readJson<SavedEvidence>(await fetcher(evidencePath(projectId), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ id, selection, expected_digest: digest }),
  }))
}

/**
 * Build the workbench URL for one saved download.
 * @param projectId The project containing the snapshot.
 * @param id The snapshot identifier.
 * @param kind The requested report format.
 * @returns The download URL relative to the workbench.
 */
export function evidenceDownloadUrl(projectId: string, id: string, kind: typeof evidenceDownloadKinds[number]): string {
  return evidencePath(projectId) + '/' + encodeURIComponent(id) + '/' + kind
}

/**
 * Render saved evidence using a local PPTX template.
 * @param fetcher The workbench request client.
 * @param projectId The project containing the snapshot.
 * @param id The snapshot identifier.
 * @param templatePath The selected template path on the local backend.
 * @returns The PPTX ready to download.
 */
export async function downloadTemplateMeeting(
  fetcher: Fetcher, projectId: string, id: string, templatePath: string,
): Promise<Blob> {
  const path = evidencePath(projectId) + '/' + encodeURIComponent(id) + '/meeting-template'
  const response = await fetcher(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ template_path: templatePath }),
  })
  if (!response.ok) await readJson(response)
  return response.blob()
}
