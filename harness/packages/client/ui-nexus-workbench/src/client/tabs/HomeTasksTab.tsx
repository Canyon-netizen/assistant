import { useCallback, useEffect, useState, type FormEvent } from 'react'
import clsx from 'clsx'
import type {
  NexusDailyTodoItem,
  NexusDailyTodoRecommendation,
  NexusDailyTodoUpdate,
  NexusScheduledActionSpec,
  NexusScheduledJobItem,
} from '@nexus/dsh-host-nexus-bridge/shared'
import type { PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import {
  actOnTodoRecommendation,
  createDailyTodo,
  createScheduledTask,
  deleteScheduledTask,
  fetchDailyTodos,
  fetchScheduledTasks,
  generateDailyBriefing,
  runScheduledTaskNow,
  updateDailyTodo,
  updateScheduledTask,
  type Fetcher,
} from '../api.ts'
import { WorkbenchMarkdown } from '../WorkbenchMarkdown.tsx'
import { TabLoadNotice } from '../TabLoadNotice.tsx'
import { ResearchArtifactsPanel } from './ResearchArtifactsPanel.tsx'
import type { OpenTaskReview } from '../task-review-api.ts'
import css from '../NexusWorkbenchPage.module.css'

export interface HomeTasksTabProps {
  readonly fetcher: Fetcher
  readonly onReviewTask?: OpenTaskReview | undefined
  readonly reviewRefresh?: number | undefined
  readonly onOpenProject?: (projectId: string, taskId: string) => void
  readonly t: PropsLocale<'nexus.workbench'>['t']
}

function deadlineInputValue(date: Date): string {
  const localTime = date.getTime() - date.getTimezoneOffset() * 60_000
  return Number.isFinite(localTime) ? new Date(localTime).toISOString().slice(0, 16) : ''
}

export function HomeTasksTab({ fetcher, onOpenProject, onReviewTask, reviewRefresh, t }: HomeTasksTabProps) {
  const [todos, setTodos] = useState<readonly NexusDailyTodoItem[]>([])
  const [recs, setRecs] = useState<readonly NexusDailyTodoRecommendation[]>([])
  const [briefing, setBriefing] = useState<string | null>(null)
  const [projectLinksAvailable, setProjectLinksAvailable] = useState(true)
  const [todoTitle, setTodoTitle] = useState('')
  const [todoDue, setTodoDue] = useState('18:00')
  const [editingDeadline, setEditingDeadline] = useState<{ id: string; value: string }>()
  const [todoUpdating, setTodoUpdating] = useState(false)
  const [todoNotice, setTodoNotice] = useState<'completed' | 'rescheduled' | 'updateFailed' | 'invalidDeadline'>()
  const [briefingBusy, setBriefingBusy] = useState(false)

  const [jobs, setJobs] = useState<readonly NexusScheduledJobItem[]>([])
  const [catalog, setCatalog] = useState<readonly NexusScheduledActionSpec[]>([])
  const [jobName, setJobName] = useState('')
  const [jobAction, setJobAction] = useState('')
  const [jobTime, setJobTime] = useState('09:00')
  const [jobDetail, setJobDetail] = useState('')
  const [jobBusy, setJobBusy] = useState(false)
  const [jobNotice, setJobNotice] = useState<'created' | 'createFailed' | 'actionFailed'>()
  const [sources, setSources] = useState({ loading: true, todos: false, jobs: false })
  const actionId = (catalog.find(action => action.id === jobAction) ?? catalog[0])?.id
  const detailField = actionId === 'enqueue_quota_task' ? 'task_title' : actionId === 'broadcast_reminder' ? 'message' : undefined
  const canCreateJob = !!(jobName.trim() && actionId && jobTime && (!detailField || jobDetail.trim()))

  const loadAll = useCallback(async () => {
    setSources(previous => ({ ...previous, loading: true }))
    const [todosRes, schedRes] = await Promise.allSettled([
      fetchDailyTodos(fetcher),
      fetchScheduledTasks(fetcher),
    ])
    if (todosRes.status === 'fulfilled') {
      setTodos(todosRes.value.today_todos ?? [])
      setRecs(todosRes.value.pending_recommendations ?? todosRes.value.recommendations ?? [])
      const latest = todosRes.value.latest_briefing
      setBriefing(typeof latest === 'string' ? latest : latest?.markdown ?? null)
      setProjectLinksAvailable(todosRes.value.project_links_available !== false)
    }
    if (schedRes.status === 'fulfilled') {
      setJobs(schedRes.value.jobs ?? [])
      setCatalog(schedRes.value.action_catalog ?? [])
    }
    setSources({ loading: false, todos: todosRes.status === 'fulfilled', jobs: schedRes.status === 'fulfilled' })
  }, [fetcher])

  useEffect(() => {
    void loadAll()
  }, [loadAll, reviewRefresh])

  const handleAddTodo = async (e: FormEvent): Promise<void> => {
    e.preventDefault()
    const title = todoTitle.trim()
    if (!title) return
    await createDailyTodo(title, todoDue.trim() || undefined, fetcher)
    setTodoTitle('')
    await loadAll()
  }

  const changeTodo = async (id: string, patch: NexusDailyTodoUpdate): Promise<void> => {
    if (todoUpdating) return
    setTodoUpdating(true)
    setTodoNotice(undefined)
    try {
      await updateDailyTodo(id, patch, fetcher)
      setEditingDeadline(previous => previous?.id === id ? undefined : previous)
      setTodoNotice('status' in patch ? 'completed' : 'rescheduled')
    } catch {
      setTodoNotice('updateFailed')
    } finally {
      await loadAll()
      setTodoUpdating(false)
    }
  }

  const saveDeadline = (event: FormEvent): void => {
    event.preventDefault()
    if (!editingDeadline) return
    const due = new Date(editingDeadline.value)
    if (!editingDeadline.value || deadlineInputValue(due) !== editingDeadline.value) {
      setTodoNotice('invalidDeadline')
      return
    }
    void changeTodo(editingDeadline.id, { due_at: due.toISOString() })
  }

  const handleGenerateBriefing = async (): Promise<void> => {
    if (briefingBusy) return
    setBriefingBusy(true)
    try {
      const res = await generateDailyBriefing(fetcher)
      if (typeof res.briefing === 'string') setBriefing(res.briefing)
      await loadAll()
    } finally {
      setBriefingBusy(false)
    }
  }

  const changeJob = async (operation: () => Promise<unknown>, creating = false): Promise<void> => {
    if (jobBusy) return
    setJobBusy(true)
    setJobNotice(undefined)
    try {
      await operation()
      if (creating) {
        setJobName('')
        setJobDetail('')
        setJobNotice('created')
      }
    } catch {
      setJobNotice(creating ? 'createFailed' : 'actionFailed')
    } finally {
      await loadAll()
      setJobBusy(false)
    }
  }

  const handleCreateJob = (e: FormEvent): void => {
    e.preventDefault()
    if (!canCreateJob || !actionId) return
    void changeJob(() => createScheduledTask({
      name: jobName.trim(),
      action_kind: actionId,
      schedule_kind: 'daily',
      time_of_day: jobTime,
      ...(detailField ? { action_params: { [detailField]: jobDetail.trim() } } : {}),
    }, fetcher), true)
  }

  return (
    <section className={css.cardList}>
      <TabLoadNotice loading={sources.loading} failed={!sources.todos || !sources.jobs} onRetry={loadAll} t={t} />
      <article className={css.card}>
        <div className={css.cardHeader}>
          <h3 className={css.cardTitle}>{t('home.todosTitle')}</h3>
          <button
            type="button"
            className={css.btn}
            disabled={briefingBusy}
            onClick={() => { void handleGenerateBriefing() }}
          >
            {briefingBusy ? t('home.briefingGenerating') : t('home.briefingBtn')}
          </button>
        </div>
        <form className={css.searchBar} onSubmit={(e) => { void handleAddTodo(e) }}>
          <input
            className={css.searchInput}
            type="text"
            value={todoTitle}
            onChange={e => setTodoTitle(e.target.value)}
            placeholder={t('home.todoPlaceholder')}
          />
          <input
            className={css.searchInput}
            style={{ flex: '0 0 130px' }}
            type="text"
            value={todoDue}
            onChange={e => setTodoDue(e.target.value)}
            placeholder={t('home.todoDuePlaceholder')}
          />
          <button type="submit" className={clsx(css.btn, css.btnPrimary)} disabled={!todoTitle.trim()}>
            {t('home.todoAdd')}
          </button>
        </form>

        {todos.length === 0
          ? !sources.loading && sources.todos && <span className={css.meta}>{t('home.todosEmpty')}</span>
          : todos.map((item, idx) => {
            const taskId = item.id && /^[a-f0-9]{32}$/.test(item.id) ? item.id : undefined
            const editable = taskId && (item.task_status ?? item.status) !== 'completed'
            return <div key={item.id ?? `${item.title}-${idx}`} className={css.badgeRow}>
              <span className={css.toolTag}>{item.due_display_local || item.due_time || t('home.today')}</span>
              <span>{item.title}</span>
              {item.task_status && <span className={css.meta}>{t(`projectTasks.state.${item.task_status}`)}</span>}
              {!item.task_status && item.status && <span className={css.meta}>{item.status}</span>}
              {item.status === 'overdue' && item.task_status && <span className={css.meta}>{t('home.overdue')}</span>}
              {item.mobile_reminder && <span className={css.meta}>
                {t(`home.mobileReminder.${item.mobile_reminder.state}`)} · {t(`home.mobileReminder.${item.mobile_reminder.stage}`)}
                {' · '}{new Date((item.mobile_reminder.finished_at ?? item.mobile_reminder.started_at) * 1000).toLocaleString()}
              </span>}
              {item.projects?.map(project => (
                <button key={project.id} type="button" className={css.btn} disabled={!item.id || !onOpenProject}
                  onClick={() => { if (item.id) onOpenProject?.(project.id, item.id) }}>
                  {project.title}
                </button>
              ))}
              {taskId && onReviewTask && <button type="button" className={css.btn}
                onClick={() => onReviewTask(taskId)}>{t('review.open')}</button>}
              {editable && editingDeadline?.id !== taskId && <>
                <button type="button" className={css.btn} disabled={todoUpdating}
                  aria-label={`${t('home.todoComplete')} ${item.title}`}
                  onClick={() => { void changeTodo(taskId, { status: 'completed' }) }}>
                  {t('home.todoComplete')}
                </button>
                <button type="button" className={css.btn} disabled={todoUpdating || editingDeadline !== undefined}
                  aria-label={`${t('home.todoReschedule')} ${item.title}`}
                  onClick={() => {
                    setTodoNotice(undefined)
                    setEditingDeadline({
                      id: taskId,
                      value: typeof item.due_at === 'number' ? deadlineInputValue(new Date(item.due_at * 1000)) : '',
                    })
                  }}>
                  {t('home.todoReschedule')}
                </button>
              </>}
              {editable && editingDeadline?.id === taskId && <form className={css.badgeRow} onSubmit={saveDeadline}>
                <label className={clsx(css.meta, css.badgeRow)}>
                  {t('home.todoDeadline')}
                  <input className={css.searchInput} type="datetime-local" autoFocus required disabled={todoUpdating}
                    value={editingDeadline.value}
                    onChange={event => setEditingDeadline({ id: taskId, value: event.target.value })} />
                </label>
                <button type="submit" className={css.btn} disabled={todoUpdating || !editingDeadline.value}>
                  {t('home.todoSaveDeadline')}
                </button>
                <button type="button" className={css.btn} disabled={todoUpdating}
                  onClick={() => { setEditingDeadline(undefined); setTodoNotice(undefined) }}>
                  {t('home.todoCancelDeadline')}
                </button>
              </form>}
            </div>
          })}
        {todoUpdating && <p role="status">{t('home.todoUpdating')}</p>}
        {todoNotice === 'completed' && <p role="status">{t('home.todoCompleted')}</p>}
        {todoNotice === 'rescheduled' && <p role="status">{t('home.todoRescheduled')}</p>}
        {todoNotice === 'updateFailed' && <p role="alert">{t('home.todoUpdateFailed')}</p>}
        {todoNotice === 'invalidDeadline' && <p role="alert">{t('home.todoInvalidDeadline')}</p>}

        {!projectLinksAvailable && <p role="status">{t('home.projectLinksUnavailable')}</p>}

        {recs.length > 0 && (
          <>
            <strong className={css.meta}>{t('home.recsTitle')}</strong>
            {recs.map(rec => (
              <div key={rec.id} className={css.cardHeader}>
                <div className={css.cardMain}>
                  <span>{rec.title}</span>
                  {rec.reason && <span className={css.meta}>{rec.reason}</span>}
                </div>
                <div className={css.cardActions}>
                  <button
                    type="button"
                    className={clsx(css.btn, css.btnPrimary)}
                    onClick={() => { void actOnTodoRecommendation(rec.id, 'accept', fetcher).then(() => loadAll()) }}
                  >
                    {t('home.recAccept')}
                  </button>
                  <button
                    type="button"
                    className={css.btn}
                    onClick={() => { void actOnTodoRecommendation(rec.id, 'dismiss', fetcher).then(() => loadAll()) }}
                  >
                    {t('home.recDismiss')}
                  </button>
                </div>
              </div>
            ))}
          </>
        )}

        {briefing && (
          <WorkbenchMarkdown text={briefing} t={t} />
        )}
      </article>

      <article className={css.card}>
        <h3 className={css.cardTitle}>{t('home.scheduledTitle')}</h3>
        <form className={css.searchBar} onSubmit={handleCreateJob}>
          <input
            className={css.searchInput}
            type="text"
            value={jobName}
            disabled={jobBusy}
            onChange={e => setJobName(e.target.value)}
            placeholder={t('home.jobNamePlaceholder')}
          />
          {catalog.length > 0 && (
            <select
              className={css.searchInput}
              style={{ flex: '0 0 180px' }}
              aria-label={t('home.jobAction')}
              value={actionId}
              disabled={jobBusy}
              onChange={e => {
                setJobAction(e.target.value)
                setJobDetail('')
              }}
            >
              {catalog.map(spec => (
                <option key={spec.id} value={spec.id}>{spec.label}</option>
              ))}
            </select>
          )}
          {detailField && <input
            className={css.searchInput}
            type="text"
            placeholder={t(detailField === 'task_title' ? 'home.jobTaskTitle' : 'home.jobMessage')}
            value={jobDetail}
            maxLength={detailField === 'task_title' ? 200 : 1000}
            disabled={jobBusy}
            onChange={e => setJobDetail(e.target.value)}
          />}
          <label className={clsx(css.meta, css.badgeRow)}>
            {t('home.jobDailyAt')}
            <input
              className={css.searchInput}
              type="time"
              value={jobTime}
              disabled={jobBusy}
              required
              onChange={e => setJobTime(e.target.value)}
            />
          </label>
          <button type="submit" className={clsx(css.btn, css.btnPrimary)} disabled={jobBusy || !sources.jobs || !canCreateJob}>
            {t('home.jobCreate')}
          </button>
        </form>
        {jobBusy && <p role="status">{t('home.jobWorking')}</p>}
        {jobNotice === 'created' && <p role="status">{t('home.jobCreated')}</p>}
        {jobNotice === 'createFailed' && <p role="alert">{t('home.jobCreateFailed')}</p>}
        {jobNotice === 'actionFailed' && <p role="alert">{t('home.jobActionFailed')}</p>}

        {jobs.length === 0
          ? !sources.loading && sources.jobs && <span className={css.meta}>{t('home.jobsEmpty')}</span>
          : jobs.map(job => (
            <div key={job.id} className={css.cardHeader}>
              <div className={css.cardMain}>
                <strong>{job.name}</strong>
                <span className={css.meta}>
                  {job.action_label ?? job.action_kind ?? job.action_id} · {job.schedule_summary ?? job.schedule_text ?? job.cron}
                  {job.last_status ? ` · ${job.last_status}` : ''}
                  {job.next_run_at && <>{' · '}{t('home.jobNextRun', { time: new Date(job.next_run_at).toLocaleString() })}</>}
                </span>
              </div>
              <div className={css.cardActions}>
                <button type="button" className={css.btn} disabled={jobBusy}
                  onClick={() => { void changeJob(() => runScheduledTaskNow(job.id, fetcher)) }}>
                  {t('home.jobRunNow')}
                </button>
                <button
                  type="button"
                  className={css.btn}
                  disabled={jobBusy}
                  onClick={() => { void changeJob(() => updateScheduledTask(job.id, { enabled: !job.enabled }, fetcher)) }}
                >
                  {job.enabled ? t('home.jobPause') : t('home.jobResume')}
                </button>
                <button type="button" className={css.btn} disabled={jobBusy}
                  onClick={() => { void changeJob(() => deleteScheduledTask(job.id, fetcher)) }}>
                  {t('home.jobDelete')}
                </button>
              </div>
            </div>
          ))}
      </article>
      <ResearchArtifactsPanel fetcher={fetcher} t={t} />
    </section>
  )
}
