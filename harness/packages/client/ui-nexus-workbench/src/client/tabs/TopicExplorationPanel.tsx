import { useCallback, useEffect, useRef, useState } from 'react'
import clsx from 'clsx'
import type { PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import { NexusApiError, type Fetcher } from '../api.ts'
import type { PilotDecision, PlanTarget } from '../project-plan-api.ts'
import {
  cancelTopicJob, loadActiveTopicExplorations, loadTopicHistory, loadTopicJob, loadTopicReport,
  startTopicExploration, type RunningTopicJob, type TopicEntry, type TopicJob, type TopicReport, type TopicSummary,
} from '../topic-api.ts'
import { TopicReportView } from './TopicReportView.tsx'
import css from '../NexusWorkbenchPage.module.css'

interface Props extends PropsLocale<'nexus.workbench'> {
  readonly fetcher: Fetcher
  readonly entry?: TopicEntry | undefined
  readonly onOpenPlan?: ((target: PlanTarget) => void) | undefined
}

interface Draft {
  readonly topic: string
  readonly constraints: string
  readonly online: boolean
  readonly useModel: boolean
  readonly queries: string
  readonly projectId: string
  readonly source?: { readonly id: string; readonly title: string; readonly index: number | null }
  readonly observations: string
  readonly priorDecision?: PilotDecision | undefined
}

function initialDraft(entry?: TopicEntry): Draft {
  return {
    topic: entry?.kind === 'start' ? (entry.topic ?? '').slice(0, 1000) : '',
    constraints: entry?.kind === 'start' ? (entry.constraints ?? '').slice(0, 2000) : '',
    projectId: entry?.kind === 'start' ? entry.projectId ?? '' : '',
    online: true, useModel: true, queries: '', observations: '',
  }
}

function continueDraft(report: TopicReport, index: number | null, useQueries: boolean, projectId?: string,
  observations?: string, priorDecision?: PilotDecision): Draft {
  return {
    topic: (index === null ? report.topic : report.directions[index]?.question ?? report.topic).slice(0, 1000),
    constraints: report.constraints,
    online: report.online_search,
    useModel: report.use_llm !== false,
    queries: useQueries ? report.queries.join('\n') : '',
    projectId: projectId ?? report.project_id ?? '',
    source: { id: report.exploration_id, title: report.title, index },
    observations: observations ?? report.observations ?? '',
    priorDecision: priorDecision ?? report.prior_decision ?? undefined,
  }
}

type Action = 'start' | 'open' | 'cancel'
type Failure = Action | 'restore' | 'poll' | 'interrupted' | 'input' | 'project'
type ReportEntry = Extract<TopicEntry, { kind: 'report' }>

function dateLabel(date: string): string {
  const parsed = new Date(date)
  return Number.isNaN(parsed.getTime()) ? '' : parsed.toLocaleString(undefined, { dateStyle: 'short', timeStyle: 'short' })
}

export function TopicExplorationPanel({ fetcher, entry, onOpenPlan, t }: Props) {
  const topicField = useRef<HTMLTextAreaElement>(null)
  const viewLatest = useRef(entry?.kind !== 'report')
  const [draft, setDraft] = useState(() => initialDraft(entry))
  const [advanced, setAdvanced] = useState(false)
  const [history, setHistory] = useState<readonly TopicSummary[]>([])
  const [reportView, setReportView] = useState<{ report: TopicReport; directionIndex?: number | null | undefined }>()
  const [activeJobs, setActiveJobs] = useState<readonly RunningTopicJob[]>([])
  const [job, setJob] = useState<TopicJob>()
  const [action, setAction] = useState<Action>()
  const [failure, setFailure] = useState<Failure>()
  const [reportEntry, setReportEntry] = useState<ReportEntry | undefined>(entry?.kind === 'report' ? entry : undefined)
  const [retryReport, setRetryReport] = useState(0)
  const [restoring, setRestoring] = useState(true)
  const [refresh, setRefresh] = useState(0)
  const [retryPoll, setRetryPoll] = useState(0)
  const runningId = job?.status === 'running' ? job.job_id : undefined
  const report = reportView?.report
  const cancelling = action === 'cancel'
  const locked = restoring || action !== undefined || activeJobs.length > 0
  const queryLines = draft.queries.split(/\r?\n/).map(line => line.trim()).filter(Boolean)

  const updateJob = useCallback((next: TopicJob) => {
    setJob(next)
    setActiveJobs(previous => {
      const others = previous.filter(item => item.job_id !== next.job_id)
      return next.status === 'running' ? [next, ...others] : others
    })
    if (next.status === 'done') {
      if (viewLatest.current) {
        setFailure(undefined)
        setReportView({ report: next.report })
      }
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
        const active = await loadActiveTopicExplorations(fetcher, signal)
        const saved = await loadTopicHistory(fetcher, signal)
        if (signal.aborted) return
        setActiveJobs(active)
        setJob(previous => active.find(item => item.job_id === previous?.job_id) ?? active[0])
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
    if (!reportEntry) return
    const controller = new AbortController()
    const { signal } = controller
    viewLatest.current = false
    setAction('open')
    setFailure(undefined)
    void loadTopicReport(fetcher, reportEntry.id, signal).then(result => {
      if (signal.aborted) return
      setReportView({ report: result, directionIndex: reportEntry.continuation?.directionIndex ?? reportEntry.directionIndex })
      if (reportEntry.continuation) {
        const { directionIndex, projectId, observations, decision } = reportEntry.continuation
        setDraft(continueDraft(result, directionIndex, true, projectId, observations, decision))
        setAdvanced(true)
      }
    }).catch(() => {
      if (!signal.aborted) setFailure('open')
    }).finally(() => {
      if (!signal.aborted) setAction(undefined)
    })
    return () => { controller.abort() }
  }, [fetcher, reportEntry, retryReport])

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
          setActiveJobs(previous => previous.filter(item => item.job_id !== id))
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
    } catch (error) {
      if (kind === 'start' && error instanceof NexusApiError && [404, 409, 422].includes(error.status)) {
        setFailure(error.status === 422 ? 'input' : 'project')
      } else {
        setFailure(kind)
      }
    } finally {
      setAction(undefined)
    }
  }

  const openReport = (id: string, directionIndex: number | null = null): void => {
    if (action === undefined) setReportEntry({ kind: 'report', id, directionIndex })
  }

  return (
    <section className={css.card} aria-label={t('topic.title')}>
      <h3 className={css.cardTitle}>{t('topic.title')}</h3>
      <form className={css.cardList} onSubmit={event => {
        event.preventDefault()
        if (locked || !draft.topic.trim() || queryLines.length > 3) return
        viewLatest.current = true
        void run('start', async () => updateJob(await startTopicExploration(fetcher, {
          topic: draft.topic.trim(), constraints: draft.constraints.trim(), online_search: draft.online,
          ...(draft.useModel ? {} : { use_llm: false }),
          ...(queryLines.length ? { search_queries: queryLines } : {}),
          ...(draft.projectId ? { project_id: draft.projectId } : {}),
          ...(draft.source ? { parent_exploration_id: draft.source.id } : {}),
          ...(draft.source?.index != null ? { direction_index: draft.source.index } : {}),
          ...(draft.observations.trim() ? { observations: draft.observations.trim() } : {}),
          ...(draft.priorDecision ? { prior_decision: draft.priorDecision } : {}),
        })))
      }}>
        {(draft.source || draft.projectId) && <div className={css.cardActions}>
          <span className={css.meta}>{draft.source ? t('topic.nextRound', { title: draft.source.title }) : t('topic.projectContext')}</span>
          <button type="button" className={css.btn} disabled={locked} onClick={() => {
            setDraft(initialDraft())
            setFailure(undefined)
            topicField.current?.focus()
          }}>{t('topic.clearContext')}</button>
        </div>}
        <label>{t('topic.input')}
          <textarea ref={topicField} className={css.textarea} rows={2} required maxLength={1000} disabled={locked}
            value={draft.topic} onChange={event => setDraft({ ...draft, topic: event.target.value })} placeholder={t('topic.example')} />
        </label>
        <label>{t('topic.constraints')}
          <textarea className={css.textarea} rows={2} maxLength={2000} disabled={locked}
            value={draft.constraints} onChange={event => setDraft({ ...draft, constraints: event.target.value })}
            placeholder={t('topic.constraintsHint')} />
        </label>
        <details open={advanced} onToggle={event => setAdvanced(event.currentTarget.open)}>
          <summary>{t('topic.searchOptions')}</summary>
          <div className={css.cardList}>
            <label>{t('topic.queryInput')}
              <textarea className={css.textarea} rows={3} maxLength={362} disabled={locked}
                value={draft.queries} onChange={event => setDraft({ ...draft, queries: event.target.value })}
                placeholder={t('topic.queryHint')} />
            </label>
            {queryLines.length > 3 && <span role="alert">{t('topic.tooManyQueries')}</span>}
            <label>{t('topic.observations')}
              <textarea className={css.textarea} rows={2} maxLength={2000} disabled={locked}
                value={draft.observations} onChange={event => setDraft({ ...draft, observations: event.target.value })} />
            </label>
            {draft.priorDecision && <span className={css.meta}>
              {t('topic.priorDecision', { decision: t(`plan.outcomeDecision.${draft.priorDecision}`) })}
            </span>}
            <label className={css.toggleRow}>
              <input type="checkbox" checked={draft.useModel} disabled={locked}
                onChange={event => setDraft({ ...draft, useModel: event.target.checked })} />
              {t('topic.useModel')}
            </label>
          </div>
        </details>
        <div className={css.cardActions}>
          <label className={css.toggleRow}>
            <input type="checkbox" checked={draft.online} disabled={locked}
              onChange={event => setDraft({ ...draft, online: event.target.checked })} />
            {t('topic.online')}
          </label>
          <button type="submit" className={clsx(css.btn, css.btnPrimary)}
            disabled={locked || !draft.topic.trim() || queryLines.length > 3 || failure === 'start' || failure === 'restore'}>
            {t('topic.start')}
          </button>
        </div>
      </form>
      {(restoring || action === 'open') && <span role="status" className={css.meta}>{t('topic.loading')}</span>}
      {action === 'start' && <span role="status" className={css.meta}>{t('topic.stage.queued')}</span>}
      {activeJobs.filter(item => item.job_id !== runningId).map(item => <div key={item.job_id} className={css.cardActions}>
        <button type="button" className={css.btn} disabled={action !== undefined}
          onClick={() => { viewLatest.current = true; setJob(item); setFailure(undefined) }}>
          {t('topic.openRunning', { title: item.title })}
        </button>
      </div>)}
      {job?.status === 'running' && <div className={css.cardActions}>
        <span role="status">{t(`topic.stage.${job.stage}`)} · {job.title} · {job.progress}%
          {job.candidate_count !== undefined && ` · ${t('topic.candidates', { count: String(job.candidate_count) })}`}
        </span>
        <button type="button" className={css.btn} disabled={action !== undefined}
          onClick={() => { void run('cancel', async () => updateJob(await cancelTopicJob(fetcher, job.job_id))) }}>
          {t('topic.cancel')}
        </button>
      </div>}
      {job?.status === 'failed' && <p role="alert">{t('topic.failed')}</p>}
      {job?.status === 'cancelled' && <span role="status" className={css.meta}>{t('topic.cancelled')}</span>}
      {failure && <div className={css.cardActions}>
        <span role="alert">{t(`topic.error.${failure}`)}</span>
        {(failure === 'start' || failure === 'restore' || failure === 'interrupted') &&
          <button type="button" className={css.btn} disabled={restoring || action !== undefined} onClick={() => setRefresh(value => value + 1)}>
            {t('topic.refresh')}
          </button>}
        {failure === 'poll' && <button type="button" className={css.btn} disabled={action !== undefined} onClick={() => {
          setFailure(undefined)
          setRetryPoll(value => value + 1)
        }}>{t('topic.retryPoll')}</button>}
        {failure === 'open' && <button type="button" className={css.btn}
          onClick={() => setRetryReport(value => value + 1)}>{t('topic.retryReport')}</button>}
      </div>}
      {report && <TopicReportView key={`${report.exploration_id}:${reportView?.directionIndex ?? 0}`} report={report} locked={locked}
        initialDirectionIndex={reportView?.directionIndex ?? 0}
        fetcher={fetcher} onOpenPlan={onOpenPlan} onOpenReport={openReport}
        onRefine={(index, useQueries) => {
          setDraft(continueDraft(report, index, useQueries))
          setAdvanced(Boolean(report.observations || report.prior_decision || (useQueries && report.queries.length)))
          topicField.current?.focus()
        }} t={t} />}
      {history.length > 0 && <details>
        <summary>{t('topic.history')}</summary>
        <ul>{history.map(item => <li key={item.exploration_id} className={css.cardActions}>
          <button type="button" className={css.btn} disabled={action !== undefined} aria-pressed={report?.exploration_id === item.exploration_id}
            onClick={() => openReport(item.exploration_id)}>{item.title}</button>
          <span className={css.meta}>{t(`topic.${item.status}`)}</span>
          {item.created_at && <time className={css.meta} dateTime={item.created_at}>{dateLabel(item.created_at)}</time>}
        </li>)}</ul>
      </details>}
    </section>
  )
}
