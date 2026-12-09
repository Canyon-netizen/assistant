import { NEXUS_API_PREFIX_ROUTE } from '@nexus/dsh-host-nexus-bridge/shared'
import { readJson, type Fetcher } from './api.ts'

const endpoint = `${NEXUS_API_PREFIX_ROUTE}/paper-reading`

export const readingFields = ['tldr', 'motivation', 'method', 'result', 'conclusion'] as const
export type NoteKind = 'four-part' | 'deep-dive'

export interface ReadingNote {
  readonly kind: NoteKind
  readonly created_at: string
  readonly content: string
  readonly content_json?: Readonly<Record<string, unknown>> | null
}

export interface FulltextView {
  readonly status: 'ok' | 'unavailable'
  readonly text: string
  readonly sections: readonly string[]
  readonly source?: 'dpr_txt' | 'chunks'
  readonly section_missing?: boolean
  readonly truncated?: boolean
}

export type PdfView =
  | { readonly status: 'unavailable'; readonly reason: string }
  | { readonly status: 'ok'; readonly page: number; readonly pages: number; readonly total_pages: number
    readonly text: string; readonly truncated: boolean }

export interface ClaimResult {
  readonly location: 'located' | 'ambiguous' | 'unavailable' | 'not_found'
  readonly verdict: 'supported' | 'contradicted' | 'insufficient' | 'non_claim' | 'unknown'
  readonly quotation?: string
  readonly reason?: string
  readonly truncated?: boolean
  readonly evidence?: ReadonlyArray<{ readonly quote: string; readonly quote_span: readonly number[] }>
}

async function get<T>(fetcher: Fetcher, path: string, params: Record<string, string>): Promise<T> {
  return readJson<T>(await fetcher(`${endpoint}/${path}?${new URLSearchParams(params).toString()}`))
}

async function post<T>(fetcher: Fetcher, path: string, body: object): Promise<T> {
  return readJson<T>(await fetcher(`${endpoint}/${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  }))
}

export function loadReadingFulltext(fetcher: Fetcher, paperId: string, section: string) {
  return get<FulltextView>(fetcher, 'fulltext', section ? { paper_id: paperId, section } : { paper_id: paperId })
}

export function loadReadingPdf(fetcher: Fetcher, paperId: string, page: number) {
  return get<PdfView>(fetcher, 'pdf-page', { paper_id: paperId, page: String(page) })
}

export function loadReadingNotes(fetcher: Fetcher, paperId: string) {
  return get<{ readonly notes: readonly ReadingNote[]; readonly status: 'ok' | 'unavailable' }>(
    fetcher, 'notes', { paper_id: paperId },
  )
}

export function saveReadingNote(fetcher: Fetcher, paperId: string, kind: NoteKind, content: string, version: string | null) {
  return post<{ readonly created_at: string }>(fetcher, 'notes', {
    paper_id: paperId, kind, content, base_created_at: version,
  })
}

export function generateReadingNote(fetcher: Fetcher, paperId: string) {
  return post<{ readonly content: Readonly<Record<string, unknown>>; readonly source: 'abstract' | 'fulltext' }>(
    fetcher, 'notes/generate', { paper_id: paperId },
  )
}

export function checkReadingClaim(fetcher: Fetcher, paperId: string, request: {
  readonly claim: string; readonly quotation: string; readonly review_support: boolean
  readonly page?: number; readonly section?: string
}) {
  return post<ClaimResult>(fetcher, 'claims/check', { paper_id: paperId, ...request })
}
