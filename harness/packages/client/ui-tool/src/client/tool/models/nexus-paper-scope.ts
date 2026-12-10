import type { TranslateNS } from '@deepseek-ai/dsh-client-ui-slots/client'

const NEXUS_PAPERS_SEARCH = 'mcp__nexus_research__papers_search'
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

/**
 * Localize scope facts from the recorded Nexus MCP result.
 * @param toolName - The dispatched wire name.
 * @param output - The recorded result text, which stays visible below the summary.
 * @param t - Conversation locale.
 * @returns The scoped summary, or undefined for unscoped or unreadable results.
 */
export function presentNexusPaperScope(toolName: string, output: string | null, t: TranslateNS<'conversation'>) {
  if (toolName !== NEXUS_PAPERS_SEARCH || !output) return
  let parsed: unknown
  try {
    parsed = JSON.parse(output)
  } catch {
    return
  }
  const papers = record(record(parsed)?.scope)?.papers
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
    output: details.join('\n') + '\n\n' + output,
  }
}
