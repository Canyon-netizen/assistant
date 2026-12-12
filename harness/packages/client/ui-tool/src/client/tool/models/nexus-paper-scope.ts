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

function describeScope(papers: unknown, t: TranslateNS<'conversation'>) {
  if (!Array.isArray(papers) || papers.length < 1 || papers.length > 50) return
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
  return {
    summary: missing === 0 ? summary : summary + ' · ' + t('tool.paperScope.missingCount', { count: missing }),
    details,
  }
}

/**
 * Localize scope, search availability, and English query expansion from the recorded Nexus MCP result.
 * @param toolName - The dispatched wire name.
 * @param output - The recorded result text, which stays visible below the details.
 * @param t - Conversation locale.
 * @returns Available search diagnostics, scope details, and expansion hints.
 */
export function presentNexusPaperSearch(toolName: string, output: string | null, t: TranslateNS<'conversation'>) {
  if (toolName !== NEXUS_PAPERS_SEARCH || !output) return
  let parsed: unknown
  try {
    parsed = JSON.parse(output)
  } catch {
    return
  }
  const result = record(parsed)
  const scope = describeScope(record(result?.scope)?.papers, t)
  const searchStatus = searchStatusLabel(result?.search_status, t)
  const terms = typeof result?.zh_bridge === 'string' ? result.zh_bridge.trim() : ''
  const bridgeHint = terms ? t('tool.paperScope.englishQueryExpansion', { terms }) : undefined
  if (!scope && !searchStatus && !bridgeHint) return
  const details = [...(scope?.details ?? [])]
  if (bridgeHint) details.push(bridgeHint)
  return {
    summary: [scope?.summary, searchStatus, bridgeHint].filter(Boolean).join(' · '),
    output: details.length > 0 ? details.join('\n') + '\n\n' + output : output,
  }
}
