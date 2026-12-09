import { NEXUS_API_PREFIX_ROUTE } from '@nexus/dsh-host-nexus-bridge/shared'
import { readJson, type Fetcher } from './api.ts'
import type { ExperimentRunReceipt } from './experiment-api.ts'
import type { NoteKind, ReadingSource } from './reading-api.ts'

interface Version {
  readonly id: string
  readonly revision: number
}

export interface EvidenceManuscript extends Version {
  readonly title: string
}

export interface ReadingNoteVersion {
  readonly paper_id: string
  readonly kind: NoteKind
  readonly version: number
}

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

interface EvidenceRun extends Omit<ExperimentRunReceipt, 'workflow_status'> {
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

export interface SavedEvidence {
  readonly id: string
  readonly card_id: string
  readonly card_revision: number
  readonly created_at: string
  readonly digest: string
}

export const evidenceDownloadKinds = ['meeting', 'writing', 'progress'] as const

function evidencePath(projectId: string): string {
  return NEXUS_API_PREFIX_ROUTE + '/research-projects/' + encodeURIComponent(projectId) + '/evidence-exports'
}

export async function listEvidenceExports(fetcher: Fetcher, projectId: string, signal: AbortSignal) {
  return readJson<{ readonly exports: readonly SavedEvidence[]; readonly read_only: boolean }>(
    await fetcher(evidencePath(projectId), { signal }),
  )
}

export async function listEvidenceManuscripts(fetcher: Fetcher, projectId: string, signal: AbortSignal) {
  const query = new URLSearchParams({ project_id: projectId })
  return readJson<{ readonly manuscripts: readonly EvidenceManuscript[] }>(
    await fetcher(NEXUS_API_PREFIX_ROUTE + '/paper-studio/manuscripts?' + query, { signal }),
  )
}

export async function previewEvidence(fetcher: Fetcher, projectId: string, selection: EvidenceSelection) {
  return readJson<EvidencePreview>(await fetcher(evidencePath(projectId) + '/preview', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(selection),
  }))
}

export async function saveEvidence(
  fetcher: Fetcher, projectId: string, id: string, selection: EvidenceSelection, digest: string,
) {
  return readJson<SavedEvidence>(await fetcher(evidencePath(projectId), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ id, selection, expected_digest: digest }),
  }))
}

export function evidenceDownloadUrl(projectId: string, id: string, kind: typeof evidenceDownloadKinds[number]): string {
  return evidencePath(projectId) + '/' + encodeURIComponent(id) + '/' + kind
}

export async function downloadTemplateMeeting(fetcher: Fetcher, projectId: string, id: string, templatePath: string) {
  const path = evidencePath(projectId) + '/' + encodeURIComponent(id) + '/meeting-template'
  const response = await fetcher(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ template_path: templatePath }),
  })
  if (!response.ok) await readJson(response)
  return response.blob()
}
