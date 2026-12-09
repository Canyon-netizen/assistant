import { NEXUS_API_PREFIX_ROUTE } from '@nexus/dsh-host-nexus-bridge/shared'
import { readJson, type Fetcher } from './api.ts'

export interface ProjectShelfItem {
  readonly paper_id: string
  readonly title: string | null
  readonly title_at_add: string
  readonly note: string
  readonly state: 'active' | 'removed'
  readonly reading_status: 'unread' | 'reading' | 'read'
  readonly paper_state: 'available' | 'missing' | 'unavailable' | 'changed'
}

export interface ProjectPaperShelf {
  readonly project_id: string
  readonly project_status: 'active' | 'archived'
  readonly revision: number
  readonly items: readonly ProjectShelfItem[]
  readonly library_state: 'ok' | 'unavailable'
}

interface SearchPaper {
  readonly id: string
  readonly title: string
  readonly title_zh: string
}

export interface ProjectPaperSearch {
  readonly project_id: string
  readonly query: string
  readonly offset: number
  readonly limit: number
  readonly total: number
  readonly papers: readonly SearchPaper[]
}

export interface CollectProjectPaperRequest {
  readonly request_id: string
  readonly revision: number
  readonly paper_id: string
  readonly action: 'add' | 'restore'
}

type CollectReceipt = Omit<CollectProjectPaperRequest, 'revision'> & {
  readonly project_id: string
}

function shelfPath(projectId: string): string {
  return `${NEXUS_API_PREFIX_ROUTE}/research-projects/${encodeURIComponent(projectId)}/papers`
}

export async function fetchProjectPaperShelf(
  projectId: string, fetcher: Fetcher, signal: AbortSignal,
): Promise<ProjectPaperShelf> {
  const response = await fetcher(`${shelfPath(projectId)}?include_removed=true`, {
    signal, headers: { accept: 'application/json' },
  })
  const { shelf } = await readJson<{ shelf: ProjectPaperShelf }>(response)
  if (shelf?.project_id !== projectId || !Array.isArray(shelf.items)) {
    throw new Error('Invalid project paper shelf')
  }
  return shelf
}

export async function searchProjectPapers(
  projectId: string, query: string, offset: number, fetcher: Fetcher, signal: AbortSignal,
): Promise<ProjectPaperSearch> {
  const params = new URLSearchParams({ q: query, offset: String(offset) })
  const response = await fetcher(`${shelfPath(projectId)}/search?${params}`, {
    signal, headers: { accept: 'application/json' },
  })
  const result = await readJson<ProjectPaperSearch>(response)
  if (result?.project_id !== projectId || !Array.isArray(result.papers)) {
    throw new Error('Invalid project paper search')
  }
  return result
}

export async function collectProjectPaper(
  projectId: string, request: CollectProjectPaperRequest, fetcher: Fetcher, signal: AbortSignal,
): Promise<void> {
  const response = await fetcher(`${shelfPath(projectId)}/changes`, {
    method: 'POST',
    signal,
    headers: { accept: 'application/json', 'content-type': 'application/json' },
    body: JSON.stringify(request),
  })
  const { receipt } = await readJson<{ receipt: CollectReceipt }>(response)
  if (receipt?.project_id !== projectId || receipt.request_id !== request.request_id ||
      receipt.paper_id !== request.paper_id || receipt.action !== request.action) {
    throw new Error('Invalid project paper receipt')
  }
}

export interface ProjectPaperExcerpt {
  readonly selection: {
    readonly chunk_id: number
    readonly start: number
    readonly end: number
  }
  readonly section: string
  readonly text: string
  readonly windowed: boolean
}

export interface ProjectPaperExcerpts {
  readonly project_id: string
  readonly paper_id: string
  readonly query: string
  readonly offset: number
  readonly limit: number
  readonly total: number
  readonly state: 'available' | 'no_chunks' | 'no_match'
  readonly items: readonly ProjectPaperExcerpt[]
}

export async function fetchProjectPaperExcerpts(
  projectId: string, paperId: string, query: string, offset: number, fetcher: Fetcher, signal: AbortSignal,
): Promise<ProjectPaperExcerpts> {
  const params = new URLSearchParams({ paper_id: paperId, q: query, offset: String(offset) })
  const response = await fetcher(`${shelfPath(projectId)}/excerpts?${params}`, {
    signal, headers: { accept: 'application/json' },
  })
  const { excerpts } = await readJson<{ excerpts: ProjectPaperExcerpts }>(response)
  if (excerpts?.project_id !== projectId || excerpts.paper_id !== paperId || !Array.isArray(excerpts.items)) {
    throw new Error('Invalid project paper excerpts')
  }
  return excerpts
}
