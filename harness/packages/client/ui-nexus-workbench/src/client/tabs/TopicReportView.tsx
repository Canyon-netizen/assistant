import { useEffect, useRef, useState } from 'react'
import clsx from 'clsx'
import type { NexusResearchProjectItem } from '@nexus/dsh-host-nexus-bridge/shared'
import type { PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import { fetchResearchProjects, NexusApiError, type Fetcher } from '../api.ts'
import type { PlanTarget } from '../project-plan-api.ts'
import { adoptTopicReport, topicReportExportUrl, type TopicReport } from '../topic-api.ts'
import { PilotProtocol } from './PilotProtocol.tsx'
import css from '../NexusWorkbenchPage.module.css'

type Labels = PropsLocale<'nexus.workbench'>

interface HandoffProps extends Labels {
  readonly report: TopicReport
  readonly directionIndex: number | null
  readonly pilot: boolean
  readonly fetcher: Fetcher
  readonly onOpenPlan: (target: PlanTarget) => void
}

function TopicHandoff({ report, directionIndex, pilot, fetcher, onOpenPlan, t }: HandoffProps) {
  const [projects, setProjects] = useState<readonly NexusResearchProjectItem[]>([])
  const [selectedProject, setSelectedProject] = useState(report.project_id ?? '')
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [retry, setRetry] = useState(0)
  const [failure, setFailure] = useState<'load' | 'save' | 'conflict'>()

  useEffect(() => {
    let current = true
    setLoading(true)
    setFailure(undefined)
    void fetchResearchProjects(fetcher).then(response => {
      if (!current) return
      const available = response.projects.filter(project => project.status !== 'archived' && project.revision !== undefined)
      setProjects(available)
      setSelectedProject(previous => available.some(project => project.id === previous) ? previous : '')
    }).catch(() => {
      if (current) {
        setProjects([])
        setSelectedProject('')
        setFailure('load')
      }
    }).finally(() => {
      if (current) setLoading(false)
    })
    return () => { current = false }
  }, [fetcher, retry])

  async function save(): Promise<void> {
    if (loading || saving || failure === 'conflict') return
    setSaving(true)
    setFailure(undefined)
    try {
      const project = projects.find(item => item.id === selectedProject)
      const result = await adoptTopicReport(fetcher, report.exploration_id, directionIndex, project)
      onOpenPlan({ projectId: result.project.id, planId: result.plan.id })
    } catch (error) {
      setFailure(error instanceof NexusApiError && error.status === 409 ? 'conflict' : 'save')
    } finally {
      setSaving(false)
    }
  }

  return (
    <form className={css.cardList} onSubmit={event => { event.preventDefault(); void save() }}>
      <label>
        {t('topic.destination')}
        <select className={css.formInput} aria-label={t('topic.destination')} value={selectedProject} disabled={saving || loading}
          onChange={event => setSelectedProject(event.target.value)}>
          <option value="">{t('topic.newProject')}</option>
          {projects.map(project => <option key={project.id} value={project.id}>{project.title}</option>)}
        </select>
      </label>
      <div className={css.cardActions}>
        <button type="submit" className={clsx(css.btn, css.btnPrimary)}
          disabled={loading || saving || failure === 'conflict'}>
          {t(pilot ? 'topic.savePilot' : 'topic.saveSurvey')}
        </button>
        {(failure === 'load' || failure === 'conflict') && <button type="button" className={css.btn} disabled={saving}
          onClick={() => setRetry(count => count + 1)}>{t('topic.reloadProjects')}</button>}
      </div>
      {(loading || saving) && <span role="status" className={css.meta}>
        {t(loading ? 'topic.loadingProjects' : 'topic.savingPlan')}
      </span>}
      {failure && <p role="alert">{t(`topic.handoff.${failure}`)}</p>}
    </form>
  )
}

interface Props extends Labels {
  readonly report: TopicReport
  readonly initialDirectionIndex: number
  readonly locked: boolean
  readonly fetcher: Fetcher
  readonly onRefine: (index: number | null, useQueries: boolean) => void
  readonly onOpenReport: (id: string, directionIndex?: number | null) => void
  readonly onOpenPlan?: ((target: PlanTarget) => void) | undefined
}

export function TopicReportView({ report, initialDirectionIndex, locked, fetcher, onRefine, onOpenReport, onOpenPlan, t }: Props) {
  const [selected, setSelected] = useState(report.directions[initialDirectionIndex] ? initialDirectionIndex : 0)
  const sources = useRef<HTMLElement>(null)
  const [evidenceId, setEvidenceId] = useState<string>()
  const [sourcesOpen, setSourcesOpen] = useState(report.status === 'survey')
  const pilotEvidence = new Set(report.experiment?.supporting_findings?.map(index => report.findings[index - 1]))
  const [handoffOpen, setHandoffOpen] = useState(false)
  const direction = report.directions[selected]
  const pilot = selected === 0 ? report.experiment : null
  const parent = report.parent
  const papers = evidenceId ? report.papers.filter(paper => paper.evidence_id === evidenceId) : report.papers
  const status = report.analysis === 'model_unavailable' && report.use_llm === false ? 'searchOnly' : report.analysis

  useEffect(() => {
    if (sourcesOpen && evidenceId) sources.current?.focus()
  }, [evidenceId, sourcesOpen])

  return (
    <article className={css.card} aria-label={t('topic.report')}>
      <div className={css.cardHeader}>
        <div className={css.cardMain}>
          <h4 className={css.cardTitle}>{report.topic}</h4>
          {report.constraints && <span className={css.meta}>{report.constraints}</span>}
        </div>
        <span className={css.pill}>{t(`topic.${report.status}`)}</span>
      </div>
      {parent && <div className={css.cardActions}>
        <span className={css.meta}>{t('topic.parentReport')}</span>
        <button type="button" className={css.btn} onClick={() => onOpenReport(parent.exploration_id, parent.direction_index)}>
          {parent.title}
        </button>
      </div>}
      {report.prior_decision && <p className={css.meta}>
        {t('topic.priorDecision', { decision: t(`plan.outcomeDecision.${report.prior_decision}`) })}
      </p>}
      {report.observations && <p><strong>{t('topic.recordedObservations')}</strong> {report.observations}</p>}
      {status !== 'complete' && <p>{t(`topic.${status}`)}</p>}
      {report.analysis === 'complete' && !report.experiment && <p>{t('topic.moreEvidence')}</p>}
      {report.directions.length > 0 && <section className={css.cardList} aria-label={t('topic.directions')}>
        <h5 className={css.cardTitle}>{t('topic.directions')}</h5>
        {report.directions.map((candidate, index) => <label className={css.toggleRow} key={candidate.question}>
          <input type="radio" name={`direction-${report.exploration_id}`} checked={selected === index}
            onChange={() => setSelected(index)} />
          {candidate.question}
        </label>)}
        {direction && <div className={css.card}>
          <span>{direction.why_now}</span>
          <span><strong>{t('topic.hypothesis')}</strong> {direction.hypothesis}</span>
          <span><strong>{t('topic.competing')}</strong> {direction.competing_explanation}</span>
          {direction.evidence_ids.length > 0 && <div className={css.cardActions} aria-label={t('topic.references')}>
            {direction.evidence_ids.map(id => <button type="button" className={css.btn} key={id}
              aria-label={t('topic.openEvidence', { id })} onClick={() => { setEvidenceId(id); setSourcesOpen(true) }}>
              {id}
            </button>)}
          </div>}
        </div>}
      </section>}
      {report.gaps.length > 0 && <section>
        <h5 className={css.cardTitle}>{t('topic.gaps')}</h5>
        <ul>{report.gaps.map(gap => <li key={gap}>{gap}</li>)}</ul>
      </section>}
      {pilot && <PilotProtocol pilot={pilot} t={t} />}
      {selected !== 0 && <p className={css.meta}>{t('topic.directionNeedsReview')}</p>}
      <div className={css.cardActions}>
        {direction && <button type="button" className={css.btn} disabled={locked}
          aria-label={t('topic.refineQuestion', { question: direction.question })}
          onClick={() => onRefine(selected, false)}>{t('topic.refine')}</button>}
        <button type="button" className={css.btn} disabled={locked}
          onClick={() => onRefine(null, true)}>{t('topic.rerun')}</button>
        <a className={css.btn} href={topicReportExportUrl(report.exploration_id)} download>{t('topic.export')}</a>
        {onOpenPlan && <button type="button" className={clsx(css.btn, css.btnPrimary)} aria-expanded={handoffOpen}
          onClick={() => setHandoffOpen(open => !open)}>{t('topic.handoff')}</button>}
      </div>
      {handoffOpen && onOpenPlan && <TopicHandoff key={selected} report={report}
        directionIndex={direction ? selected : null} pilot={Boolean(pilot)} fetcher={fetcher} onOpenPlan={onOpenPlan} t={t} />}
      <details open={sourcesOpen} onToggle={event => setSourcesOpen(event.currentTarget.open)}>
        <summary ref={sources}>{t('topic.sources', { count: String(report.papers.length) })}</summary>
        <p className={css.meta}>{t(report.online_search ? 'topic.publicScope' : 'topic.localScope')}</p>
        {report.queries.length > 0
          ? <ul>{report.queries.map(query => <li key={query}>{query}</li>)}</ul>
          : report.online_search && <p>{t('topic.noQueries')}</p>}
        {report.source_warnings.length > 0 && <ul>{report.source_warnings.map(note => <li key={note}>{note}</li>)}</ul>}
        {evidenceId && <button type="button" className={css.btn} onClick={() => setEvidenceId(undefined)}>{t('topic.allSources')}</button>}
        {papers.map(paper => <section className={css.card} key={paper.evidence_id}>
          <h5 className={css.cardTitle}>
            {paper.evidence_id} · {paper.url && /^https?:\/\//i.test(paper.url)
              ? <a href={paper.url} target="_blank" rel="noreferrer">{paper.title}</a> : paper.title}
          </h5>
          <span className={css.meta}>{[paper.year, ...paper.sources].filter(Boolean).join(' · ')}</span>
          {report.findings.filter(item => item.evidence_id === paper.evidence_id).map(item => (
            <div key={item.quote}>
              <p><strong>{t(`topic.${item.scope}`)}</strong></p>
              <blockquote>{item.quote}</blockquote>
              <span className={css.meta}>{t(`topic.${item.excerpt_type}`)} {item.section}</span>
              {pilotEvidence.has(item) && <span className={css.meta}>{t('topic.pilotEvidence')}</span>}
              <p><strong>{t('topic.modelInterpretation')}</strong> {item.observation}</p>
            </div>
          ))}
          {report.findings.every(item => item.evidence_id !== paper.evidence_id) && paper.abstract && <p>{paper.abstract}</p>}
        </section>)}
      </details>
    </article>
  )
}
