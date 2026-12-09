import { useCallback, useEffect, useRef, useState } from 'react'
import clsx from 'clsx'
import type { PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import { NexusApiError, type Fetcher } from '../api.ts'
import {
  cancelTopicJob, loadActiveTopicExploration, loadTopicHistory, loadTopicJob, loadTopicReport,
  startTopicExploration, type TopicJob, type TopicReport, type TopicSummary,
} from '../topic-api.ts'
import { TopicPilotHandoff } from './TopicPilotHandoff.tsx'
import css from '../NexusWorkbenchPage.module.css'

interface Props extends PropsLocale<'nexus.workbench'> {
  readonly fetcher: Fetcher
}

const pilotFields = ['data_and_split', 'baseline_and_controls', 'primary_metric', 'budget'] as const
const decisionFields = ['advance', 'stop', 'inconclusive', 'follow_up'] as const

function ExplorationReport({ report, busy, onRefine, fetcher, t }: PropsLocale<'nexus.workbench'> & {
  readonly report: TopicReport
  readonly fetcher: Fetcher
  readonly busy: boolean
  readonly onRefine: (question: string) => void
}) {
  const pilot = report.experiment
  return (
    <article className={css.card} aria-label={t('topic.report')}>
      <div className={css.cardHeader}>
        <h4 className={css.cardTitle}>{report.topic}</h4>
        <span className={css.pill}>{t(`topic.${report.status}`)}</span>
      </div>
      {report.constraints && <span className={css.meta}>{report.constraints}</span>}
      {report.analysis !== 'complete' && <p>{t(`topic.${report.analysis}`)}</p>}
      {report.analysis === 'complete' && !pilot && <p>{t('topic.moreEvidence')}</p>}
      {report.gaps.length > 0 && <section>
        <h5 className={css.cardTitle}>{t('topic.gaps')}</h5>
        <ul>{report.gaps.map((gap, index) => <li key={index}>{gap}</li>)}</ul>
      </section>}
      {report.directions.length > 0 && <section>
        <h5 className={css.cardTitle}>{t('topic.directions')}</h5>
        <ol>{report.directions.map((direction, index) => <li key={index}>
          <strong>{direction.question}</strong>
          {direction.evidence_ids.length > 0 && <span className={css.meta}> · {direction.evidence_ids.join(', ')}</span>}
          <p>{direction.why_now}</p>
          <p><strong>{t('topic.hypothesis')}</strong> {direction.hypothesis}</p>
          <p><strong>{t('topic.competing')}</strong> {direction.competing_explanation}</p>
          <button type="button" className={css.btn} disabled={busy}
            aria-label={t('topic.refineQuestion', { question: direction.question })}
            onClick={() => onRefine(direction.question)}>{t('topic.refine')}</button>
        </li>)}</ol>
      </section>}
      {pilot && <section>
        <h5 className={css.cardTitle}>{t('topic.firstPilot')}</h5>
        {pilotFields.map(key => <p key={key}><strong>{t(`topic.${key}`)}</strong> {pilot[key]}</p>)}
        <h6 className={css.cardTitle}>{t('topic.steps')}</h6>
        <ol>{pilot.steps.map((step, index) => <li key={index}>{step}</li>)}</ol>
        {decisionFields.map(key => <p key={key}><strong>{t(`topic.${key}`)}</strong> {pilot[key]}</p>)}
        <TopicPilotHandoff fetcher={fetcher} explorationId={report.exploration_id} t={t} />
      </section>}
      <details open={report.status === 'survey'}>
        <summary>{t('topic.sources', { count: String(report.papers.length) })}</summary>
        <p className={css.meta}>{t(report.online_search ? 'topic.publicScope' : 'topic.localScope')}</p>
        {report.queries.length > 0
          ? <ul>{report.queries.map(query => <li key={query}>{query}</li>)}</ul>
          : report.online_search && <p>{t('topic.noQueries')}</p>}
        {report.source_warnings.length > 0 && <ul>{report.source_warnings.map(note => <li key={note}>{note}</li>)}</ul>}
        {report.papers.map(paper => <div key={paper.evidence_id}>
          <h5 className={css.cardTitle}>
            {paper.evidence_id} · {paper.url && /^https?:\/\//i.test(paper.url)
              ? <a href={paper.url} target="_blank" rel="noreferrer">{paper.title}</a> : paper.title}
          </h5>
          <span className={css.meta}>{[paper.year, ...paper.sources].filter(Boolean).join(' · ')}</span>
          {report.findings.filter(item => item.evidence_id === paper.evidence_id).map((item, index) => (
            <div key={index}>
              <p><strong>{t(`topic.${item.scope}`)}</strong> {item.observation}</p>
              <blockquote>{item.quote}</blockquote>
              <span className={css.meta}>{t(`topic.${item.excerpt_type}`)} {item.section}</span>
            </div>
          ))}
          {report.findings.every(item => item.evidence_id !== paper.evidence_id) && paper.abstract && <p>{paper.abstract}</p>}
        </div>)}
      </details>
    </article>
  )
}

type Action = 'start' | 'open' | 'cancel'
type Failure = Action | 'restore' | 'poll' | 'interrupted'

export function TopicExplorationPanel({ fetcher, t }: Props) {
  const topicField = useRef<HTMLTextAreaElement>(null)
  const [topic, setTopic] = useState('')
  const [constraints, setConstraints] = useState('')
  const [online, setOnline] = useState(true)
  const [useModel, setUseModel] = useState(true)
  const [history, setHistory] = useState<readonly TopicSummary[]>([])
  const [report, setReport] = useState<TopicReport>()
  const [job, setJob] = useState<TopicJob>()
  const [action, setAction] = useState<Action>()
  const [failure, setFailure] = useState<Failure>()
  const [restoring, setRestoring] = useState(true)
  const [refresh, setRefresh] = useState(0)
  const [retryPoll, setRetryPoll] = useState(0)
  const runningId = job?.status === 'running' ? job.job_id : undefined
  const cancelling = action === 'cancel'
  const busy = restoring || action !== undefined || runningId !== undefined

  const updateJob = useCallback((next: TopicJob) => {
    setJob(next)
    if (next.status === 'done') {
      setFailure(undefined)
      setReport(next.report)
      setHistory(previous => [next.report, ...previous.filter(item => item.exploration_id !== next.report.exploration_id)].slice(0, 20))
    }
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    setRestoring(true)
    setFailure(undefined)
    async function restore(): Promise<void> {
      try {
        const active = await loadActiveTopicExploration(fetcher, signal)
        const saved = await loadTopicHistory(fetcher, signal)
        if (signal.aborted) return
        setJob(active)
        setHistory(saved)
      } catch {
        if (!signal.aborted) setFailure('restore')
      } finally {
        if (!signal.aborted) setRestoring(false)
      }
    }
    void restore()
    return () => { controller.abort() }
  }, [fetcher, refresh])

  useEffect(() => {
    const id = runningId
    if (!id || cancelling) return
    const controller = new AbortController()
    const { signal } = controller
    let timer: ReturnType<typeof setTimeout>
    const poll = async (): Promise<void> => {
      try {
        const next = await loadTopicJob(fetcher, id, signal)
        if (signal.aborted) return
        updateJob(next)
        if (next.status === 'running') timer = setTimeout(poll, 1000)
      } catch (error) {
        if (signal.aborted) return
        if (error instanceof NexusApiError && error.status === 404) {
          setJob(undefined)
          setFailure('interrupted')
        } else {
          setFailure('poll')
        }
      }
    }
    timer = setTimeout(poll, 650)
    return () => {
      clearTimeout(timer)
      controller.abort()
    }
  }, [fetcher, runningId, cancelling, retryPoll, updateJob])

  async function run(kind: Action, operation: () => Promise<void>): Promise<void> {
    setAction(kind)
    setFailure(undefined)
    try {
      await operation()
    } catch {
      setFailure(kind)
    } finally {
      setAction(undefined)
    }
  }

  return (
    <section className={css.card} aria-label={t('topic.title')}>
      <h3 className={css.cardTitle}>{t('topic.title')}</h3>
      <form className={css.cardList} onSubmit={event => {
        event.preventDefault()
        if (busy || !topic.trim()) return
        void run('start', async () => updateJob(await startTopicExploration(fetcher, {
          topic: topic.trim(), constraints: constraints.trim(), online_search: online, use_llm: useModel,
        })))
      }}>
        <label>{t('topic.input')}
          <textarea ref={topicField} className={css.textarea} rows={2} required maxLength={1000} disabled={busy}
            value={topic} onChange={event => setTopic(event.target.value)} placeholder={t('topic.example')} />
        </label>
        <label>{t('topic.constraints')}
          <input className={css.formInput} maxLength={2000} disabled={busy}
            value={constraints} onChange={event => setConstraints(event.target.value)} placeholder={t('topic.constraintsHint')} />
        </label>
        <div className={css.cardActions}>
          <label className={css.toggleRow}>
            <input type="checkbox" checked={online} disabled={busy} onChange={event => setOnline(event.target.checked)} />
            {t('topic.online')}
          </label>
          <label className={css.toggleRow}>
            <input type="checkbox" checked={useModel} disabled={busy} onChange={event => setUseModel(event.target.checked)} />
            {t('topic.model')}
          </label>
          <button type="submit" className={clsx(css.btn, css.btnPrimary)}
            disabled={busy || !topic.trim() || failure === 'start' || failure === 'restore'}>{t('topic.start')}</button>
        </div>
      </form>
      {(restoring || action === 'open') && <span role="status" className={css.meta}>{t('topic.loading')}</span>}
      {action === 'start' && <span role="status" className={css.meta}>{t('topic.stage.queued')}</span>}
      {job?.status === 'running' && <div className={css.cardActions}>
        <span role="status">{t(`topic.stage.${job.stage}`)} · {job.title} · {job.progress}%</span>
        <button type="button" className={css.btn} disabled={cancelling}
          onClick={() => { void run('cancel', async () => updateJob(await cancelTopicJob(fetcher, job.job_id))) }}>
          {t('topic.cancel')}
        </button>
      </div>}
      {job?.status === 'failed' && <p role="alert">{t('topic.failed')}</p>}
      {job?.status === 'cancelled' && <span role="status" className={css.meta}>{t('topic.cancelled')}</span>}
      {failure && <div className={css.cardActions}>
        <span role="alert">{t(`topic.error.${failure}`)}</span>
        {(failure === 'start' || failure === 'restore' || failure === 'interrupted') &&
          <button type="button" className={css.btn} disabled={busy} onClick={() => setRefresh(value => value + 1)}>
            {t('topic.refresh')}
          </button>}
        {failure === 'poll' && <button type="button" className={css.btn} disabled={cancelling} onClick={() => {
          setFailure(undefined)
          setRetryPoll(value => value + 1)
        }}>{t('topic.retryPoll')}</button>}
      </div>}
      {report && <ExplorationReport key={report.exploration_id} report={report} busy={busy} fetcher={fetcher}
        onRefine={question => {
          setTopic(question)
          topicField.current?.focus()
        }} t={t} />}
      {history.length > 0 && <details>
        <summary>{t('topic.history')}</summary>
        <ul>{history.map(item => <li key={item.exploration_id}>
          <button type="button" className={css.btn} disabled={busy} aria-pressed={report?.exploration_id === item.exploration_id}
            onClick={() => { void run('open', async () => setReport(await loadTopicReport(fetcher, item.exploration_id))) }}>
            {item.title}
          </button>
        </li>)}</ul>
      </details>}
    </section>
  )
}
