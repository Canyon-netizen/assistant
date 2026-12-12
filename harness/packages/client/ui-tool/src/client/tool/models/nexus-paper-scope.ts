import type { TranslateNS } from '@deepseek-ai/dsh-client-ui-slots/client'

export const NEXUS_PAPERS_SEARCH = 'mcp__nexus_research__papers_search'
const scopeLabels = {
  matched: 'tool.paperScope.matched',
  opening_excerpt: 'tool.paperScope.opening',
  missing: 'tool.paperScope.missing',
  no_excerpt: 'tool.paperScope.noExcerpt',
} as const

type Status = keyof typeof scopeLabels

function record(value: unknown): Record<string, unknown> | undefined {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    ? value as Record<string, unknown> : undefined
}

function searchStatusLabel(status: unknown, t: TranslateNS<'conversation'>): string | undefined {
  const state = typeof status === 'string' ? status : record(status)?.state
  switch (state) {
    case 'no_matches': return t('tool.paperSearch.noMatches')
    case 'empty_library': return t('tool.paperSearch.emptyLibrary')
    case 'no_index': return t('tool.paperSearch.noIndex')
    case 'metadata_unavailable': return t('tool.paperSearch.metadataUnavailable')
    case 'search_unavailable':
    case 'unavailable': return t('tool.paperSearch.unavailable')
    default: return undefined
  }
}

/**
 * Localize scope and search availability from the recorded Nexus MCP result.
 * @param toolName - The dispatched wire name.
 * @param output - The recorded result text, which stays visible below the summary.
 * @param t - Conversation locale.
 * @returns Available search diagnostics and scope details.
 */
export function presentNexusPaperScope(toolName: string, output: string | null, t: TranslateNS<'conversation'>) {
  if (toolName !== NEXUS_PAPERS_SEARCH || !output) return
  let parsed: unknown
  try {
    parsed = JSON.parse(output)
  } catch {
    return
  }
  const result = record(parsed)
  const searchStatus = searchStatusLabel(result?.search_status, t)
  const papers = record(result?.scope)?.papers
  if (!Array.isArray(papers) || papers.length < 1 || papers.length > 50) {
    return searchStatus ? { summary: searchStatus, output } : undefined
  }
  const groups: Record<Status, string[]> = { matched: [], opening_excerpt: [], missing: [], no_excerpt: [] }
  for (const value of papers) {
    const paper = record(value)
    if (!paper || typeof paper.paper_id !== 'string' || typeof paper.status !== 'string' ||
        !Object.hasOwn(scopeLabels, paper.status)) return
    groups[paper.status as Status].push(paper.paper_id)
  }

  const summary = t('tool.paperScope.summary', { selected: papers.length, matched: groups.matched.length })
  const missing = groups.missing.length
  const details = (Object.keys(groups) as Status[]).flatMap(status => {
    const ids = groups[status]
    return ids.length === 0 ? [] : [t(scopeLabels[status], { ids: ids.join(', ') })]
  })
  const summaryParts = [summary]
  if (missing > 0) summaryParts.push(t('tool.paperScope.missingCount', { count: missing }))
  if (searchStatus) summaryParts.push(searchStatus)
  return {
    summary: summaryParts.join(' · '),
    output: details.join('\n') + '\n\n' + output,
  }
}
