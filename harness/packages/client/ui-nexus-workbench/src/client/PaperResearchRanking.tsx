import type { PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import type { NexusPaperResearchRank, NexusResearchRanking } from '@nexus/dsh-host-nexus-bridge/shared'
import { WorkbenchMarkdown } from './WorkbenchMarkdown.tsx'
import css from './NexusWorkbenchPage.module.css'

interface SummaryProps extends PropsLocale<'nexus.workbench'> {
  readonly summary: NexusResearchRanking
  readonly focus?: readonly string[] | null | undefined
}

/** Show ranking coverage and the scoring basis returned by the library. */
export function PaperResearchRankSummary({ summary, focus, t }: SummaryProps) {
  const axis = summary.basis_axis_label
  const weights = summary.weights
  return (
    <div className={css.meta}>
      <div>{t('papers.rank.coverage', {
        total: String(summary.candidates), ranked: String(summary.ranked),
        unranked: String(summary.unranked), ties: String(summary.largest_tie),
      })}</div>
      <div>{weights ? t('papers.rank.formula', {
        tag: String(weights.tag), venue: String(weights.venue), basis: String(weights.basis), axis,
      }) : t('papers.rank.basis', { axis })}</div>
      {focus && focus.length > 0 && <div>{t('papers.rank.focus', { focus: focus.join(' · ') })}</div>}
    </div>
  )
}

/** Show the library's rank, ties and scoring reasons for one paper. */
export function PaperResearchRank({ rank, t }: PropsLocale<'nexus.workbench'> & {
  readonly rank: NexusPaperResearchRank
}) {
  const position = rank.rank === null
    ? t('papers.rank.unranked')
    : t(rank.tied > 1 ? 'papers.rank.tied' : 'papers.rank.position', {
      rank: String(rank.rank), ties: String(rank.tied),
    })
  return (
    <div>
      <span className={css.pill}>{position}</span>
      {rank.reasons.length > 0 && (
        <div className={css.meta}>
          <WorkbenchMarkdown text={rank.reasons.map(reason => '- ' + reason).join('\n')} t={t} />
        </div>
      )}
    </div>
  )
}
