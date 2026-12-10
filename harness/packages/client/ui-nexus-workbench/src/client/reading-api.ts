import { NEXUS_API_PREFIX_ROUTE } from '@nexus/dsh-host-nexus-bridge/shared'
import { readJson, type Fetcher } from './api.ts'

const endpoint = `${NEXUS_API_PREFIX_ROUTE}/paper-reading`

export const readingFields = ['tldr', 'motivation', 'method', 'result', 'conclusion'] as const
export type NoteKind = 'four-part' | 'deep-dive'

export type ReadingSource =
  | { readonly kind: 'indexed'; readonly section: string | null; readonly sha256: string }
  | { readonly kind: 'abstract'; readonly sha256: string }
  | { readonly kind: 'pdf'; readonly page: number; readonly sha256: string }

export type IndexedReadingSource = Extract<ReadingSource, { readonly kind: 'indexed' }>

export interface ReadingNote {
  readonly kind: NoteKind
  readonly created_at: string
  readonly content: string
  readonly content_json?: Readonly<Record<string, unknown>> | null
  readonly version?: number
  readonly source?: ReadingSource | null
}

export interface ReadingNotesView {
  readonly notes: readonly ReadingNote[]
  readonly status: 'ok' | 'unavailable'
  readonly read_only?: boolean
}

export interface FulltextView {
  readonly status: 'ok' | 'unavailable'
  readonly text: string
  readonly sections: readonly string[]
  readonly source?: 'dpr_txt' | 'chunks'
  readonly abstract?: string
  readonly abstract_ref?: ReadingSource
  readonly text_ref?: ReadingSource
  readonly section_missing?: boolean
  readonly truncated?: boolean
}

export type PdfView =
  | { readonly status: 'unavailable'; readonly reason: string }
  | { readonly status: 'ok'; readonly page: number; readonly pages: number; readonly total_pages: number
    readonly text: string; readonly truncated: boolean; readonly source_sha256?: string }

export interface ClaimResult {
  readonly location: 'located' | 'ambiguous' | 'unavailable' | 'not_found'
  readonly verdict: 'supported' | 'contradicted' | 'insufficient' | 'non_claim' | 'unknown'
  readonly quotation?: string
  readonly reason?: string
  readonly truncated?: boolean
  readonly evidence?: ReadonlyArray<{ readonly quote: string; readonly quote_span: readonly number[] }>
}

async function get<T>(
  fetcher: Fetcher, path: string, params: Record<string, string>, signal?: AbortSignal,
): Promise<T> {
  return readJson<T>(await fetcher(`${endpoint}/${path}?${new URLSearchParams(params).toString()}`, signal && { signal }))
}

async function post<T>(fetcher: Fetcher, path: string, body: object, signal?: AbortSignal): Promise<T> {
  return readJson<T>(await fetcher(`${endpoint}/${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
    ...(signal === undefined ? {} : { signal }),
  }))
}

function paperParams(paperId: string, projectId?: string): Record<string, string> {
  return projectId === undefined ? { paper_id: paperId } : { paper_id: paperId, project_id: projectId }
}

export function loadReadingFulltext(
  fetcher: Fetcher, paperId: string, section: string, projectId?: string, exactSection = false,
) {
  const params = paperParams(paperId, projectId)
  if (section) {
    params.section = section
    if (exactSection) params.exact_section = 'true'
  }
  return get<FulltextView>(fetcher, 'fulltext', params)
}

export function loadReadingPdf(fetcher: Fetcher, paperId: string, page: number, projectId?: string) {
  return get<PdfView>(fetcher, 'pdf-page', { ...paperParams(paperId, projectId), page: String(page) })
}

export function loadReadingNotes(fetcher: Fetcher, paperId: string, projectId?: string, signal?: AbortSignal) {
  return get<ReadingNotesView>(fetcher, projectId === undefined ? 'notes' : 'project-notes',
    paperParams(paperId, projectId), signal)
}

export async function reserveReadingSession(
  fetcher: Fetcher, projectId: string, paperId: string, signal: AbortSignal, source?: IndexedReadingSource,
) {
  const scope = { paper_id: paperId, project_id: projectId }
  const result = await post<typeof scope & {
    readonly session_id: string; readonly workspace_dir: string; readonly section?: string
  }>(fetcher, 'project-session', source ? { ...scope, source } : scope, signal)
  if (result.project_id !== projectId || result.paper_id !== paperId ||
      result.section !== source?.section || typeof result.workspace_dir !== 'string' ||
      !/^session-[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/.test(result.session_id)) {
    throw new Error('Unexpected project reading session identity')
  }
  return result
}

export function loadProjectReadingVersion(
  fetcher: Fetcher, paperId: string, projectId: string, kind: NoteKind, version: number,
) {
  return get<ReadingNote>(fetcher, 'project-note-version', {
    ...paperParams(paperId, projectId), kind, version: String(version),
  })
}

export function saveProjectReadingNote(
  fetcher: Fetcher, paperId: string, projectId: string,
  note: { readonly kind: NoteKind; readonly content: string; readonly base_version: number | null
    readonly source: ReadingSource | null },
) {
  return post<ReadingNote>(fetcher, 'project-notes', { ...paperParams(paperId, projectId), ...note })
}

export function saveReadingNote(fetcher: Fetcher, paperId: string, kind: NoteKind, content: string, version: string | null) {
  return post<{ readonly created_at: string }>(fetcher, 'notes', {
    paper_id: paperId, kind, content, base_created_at: version,
  })
}

export function generateReadingNote(fetcher: Fetcher, paperId: string, projectId?: string) {
  return post<{ readonly content: Readonly<Record<string, unknown>>; readonly source: 'abstract' | 'fulltext'
    readonly source_ref?: ReadingSource | null }>(fetcher, 'notes/generate', paperParams(paperId, projectId))
}

export function checkReadingClaim(fetcher: Fetcher, paperId: string, request: {
  readonly claim: string; readonly quotation: string; readonly review_support: boolean
  readonly page?: number; readonly section?: string
}, projectId?: string) {
  return post<ClaimResult>(fetcher, 'claims/check', { ...paperParams(paperId, projectId), ...request })
}
