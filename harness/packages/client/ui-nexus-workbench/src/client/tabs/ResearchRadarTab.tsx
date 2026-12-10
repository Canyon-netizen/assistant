import { useCallback, useEffect, useState, type ReactNode } from 'react'
import type { PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import type { Fetcher } from '../api.ts'
import type { PlanTarget } from '../project-plan-api.ts'
import type { TopicEntry } from '../topic-api.ts'
import { decideRadarProposal, loadResearchRadar, type RadarDecision, type RadarProposal, type RadarSnapshot } from '../radar-api.ts'
import { WorkbenchMarkdown } from '../WorkbenchMarkdown.tsx'
import { TopicExplorationPanel } from './TopicExplorationPanel.tsx'
import css from '../NexusWorkbenchPage.module.css'

interface Props extends PropsLocale<'nexus.workbench'> {
  readonly fetcher: Fetcher
  readonly entry?: TopicEntry | undefined
  readonly entryKey?: number | undefined
  readonly onOpenPlan?: ((target: PlanTarget) => void) | undefined
  readonly onExplore?: ((entry: TopicEntry) => void) | undefined
}

function RadarList({ title, entries, empty }: { title: string; entries: ReactNode[]; empty: string }) {
  return (
    <section className={css.cardList} aria-label={title}>
      <h3 className={css.cardTitle}>{title}</h3>
      {entries.length ? entries : <p className={css.meta}>{empty}</p>}
    </section>
  )
}

const decisions = [
  { status: 'accepted', label: 'radar.approve' },
  { status: 'deferred', label: 'radar.defer' },
  { status: 'rejected', label: 'radar.reject' },
] as const

const explorationOperators = new Set(['problem_discovery', 'method_hypothesis', 'experiment_plan', 'plan_redteam_finalize'])

function ProposalCard({ proposal, fetcher, onDecision, onExplore, t }: Props & {
  readonly proposal: RadarProposal & { readonly operator_id?: string }
  readonly onDecision: (updated: RadarProposal) => void
}) {
  const [note, setNote] = useState('')
  const [pending, setPending] = useState(false)
  const [failed, setFailed] = useState(false)
  const isExplorationLead = explorationOperators.has(proposal.operator_id ?? '')

  async function decide(status: RadarDecision): Promise<void> {
    setPending(true)
    setFailed(false)
    try {
      onDecision(await decideRadarProposal(fetcher, proposal, status, note))
    } catch {
      setFailed(true)
    } finally {
      setPending(false)
    }
  }

  return (
    <article className={css.card}>
      <div className={css.cardHeader}>
        <h4 className={css.cardTitle}>{proposal.title}</h4>
        <span className={css.pill}>{t(`radar.${proposal.status}`)}</span>
      </div>
      <WorkbenchMarkdown text={proposal.summary} t={t} />
      {onExplore && <div className={css.cardActions}>
        <button type="button" className={css.btn}
          onClick={() => onExplore({ kind: 'start', topic: proposal.title, constraints: proposal.summary })}>
          {t('topic.exploreFromItem')}
        </button>
      </div>}
      {proposal.status === 'pending' ? (
        <>
          <label>
            {t('radar.decisionNote')}
            <input className={css.searchInput} value={note} onChange={event => setNote(event.target.value)} maxLength={500} />
          </label>
          <div className={css.cardActions}>
            {decisions.map(({ status, label }) => (
              <button key={status} type="button" className={css.btn} disabled={pending} onClick={() => { void decide(status) }}>
                {t(status === 'accepted' && isExplorationLead ? 'radar.approveLead' : label)}
              </button>
            ))}
          </div>
        </>
      ) : proposal.decision_note && <p className={css.meta}>{proposal.decision_note}</p>}
      {failed && <p role="alert">{t('radar.decisionError')}</p>}
    </article>
  )
}

/** Present saved activity and explicit approval controls for the local research radar. */
export function ResearchRadarTab({ fetcher, entry, entryKey, onOpenPlan, onExplore, t }: Props) {
  const [snapshot, setSnapshot] = useState<RadarSnapshot>()
  const [revision, setRevision] = useState(0)
  const [loading, setLoading] = useState(true)
  const [failed, setFailed] = useState(false)
  const refresh = useCallback(() => setRevision(value => value + 1), [])

  useEffect(() => {
    let current = true
    setLoading(true)
    setFailed(false)
    void loadResearchRadar(fetcher).then(data => {
      if (current) setSnapshot(data)
    }).catch(() => {
      if (current) setFailed(true)
    }).finally(() => {
      if (current) setLoading(false)
    })
    return () => { current = false }
  }, [fetcher, revision])

  const empty = t('radar.empty')
  return (
    <section className={css.cardList} aria-busy={loading}>
      <div className={css.cardHeader}>
        <h2 className={css.cardTitle}>{t('tab.radar')}</h2>
        <button type="button" className={css.btn} onClick={refresh} disabled={loading}>{t('radar.refresh')}</button>
      </div>
      <TopicExplorationPanel key={entryKey} fetcher={fetcher} entry={entry} onOpenPlan={onOpenPlan} t={t} />
      {loading && <p role="status">{t('radar.loading')}</p>}
      {failed && <p role="alert">{t('radar.error')}</p>}
      {snapshot && (
        <>
          <RadarList title={t('radar.directions')} empty={empty} entries={snapshot.directions.map(direction => (
            <details className={css.card} key={direction.id}>
              <summary>{direction.title} · {t('radar.directionProgress', {
                round: String(direction.current_round),
                status: direction.status,
              })}</summary>
              <WorkbenchMarkdown text={direction.thesis} t={t} />
              {direction.rounds.length > 0 && (
                <ul>
                  {direction.rounds.slice(-10).reverse().map(round => (
                    <li key={`${round.round}:${round.stage}`}>{t('radar.roundStage', { round: String(round.round), stage: round.stage })}</li>
                  ))}
                </ul>
              )}
            </details>
          ))} />
          <RadarList title={t('radar.proposals')} empty={empty} entries={snapshot.proposals.map(proposal => (
            <ProposalCard key={proposal.id} proposal={proposal} fetcher={fetcher} onExplore={onExplore} t={t} onDecision={updated => {
              setSnapshot(current => current && { ...current, proposals: current.proposals.map(item => item.id === updated.id ? updated : item) })
            }} />
          ))} />
          <RadarList title={t('radar.evolution')} empty={empty} entries={snapshot.versions.map(version => (
            <article key={version.version_id} className={css.card}>
              <h4 className={css.cardTitle}>{version.title}</h4>
              <p className={css.meta}>{version.status} {version.created_at}</p>
            </article>
          ))} />
          <RadarList title={t('radar.discoveries')} empty={empty} entries={snapshot.discoveries.map((entry, index) => (
            <article key={entry.id ?? entry.snapshot_id ?? index} className={css.card}>
              <h4 className={css.cardTitle}>{entry.title || entry.paper_title || entry.idea || t('radar.discoveryRecord', {
                id: String(entry.id ?? entry.snapshot_id ?? index + 1),
              })}</h4>
            </article>
          ))} />
          <RadarList title={t('radar.blogs')} empty={empty} entries={snapshot.blogs.map(post => (
            <article key={post.url} className={css.card}>
              <h4 className={css.cardTitle}>
                {/^https?:\/\//i.test(post.url) ? <a href={post.url} target="_blank" rel="noreferrer">{post.title}</a> : post.title}
              </h4>
              <p className={css.meta}>{post.published} {post.matched_direction}</p>
              {post.summary && <WorkbenchMarkdown text={post.summary} t={t} />}
            </article>
          ))} />
        </>
      )}
    </section>
  )
}
