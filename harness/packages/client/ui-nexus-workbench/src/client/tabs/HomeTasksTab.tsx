import { useCallback, useEffect, useState, type FormEvent } from 'react'
import clsx from 'clsx'
import type {
  NexusDailyTodoItem,
  NexusDailyTodoRecommendation,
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
  updateScheduledTask,
  type Fetcher,
} from '../api.ts'
import { WorkbenchMarkdown } from '../WorkbenchMarkdown.tsx'
import { TabLoadNotice } from '../TabLoadNotice.tsx'
import css from '../NexusWorkbenchPage.module.css'

export interface HomeTasksTabProps {
  readonly fetcher: Fetcher
  readonly onOpenProject?: (projectId: string, taskId: string) => void
  readonly t: PropsLocale<'nexus.workbench'>['t']
}

export function HomeTasksTab({ fetcher, onOpenProject, t }: HomeTasksTabProps) {
  const [todos, setTodos] = useState<readonly NexusDailyTodoItem[]>([])
  const [recs, setRecs] = useState<readonly NexusDailyTodoRecommendation[]>([])
  const [briefing, setBriefing] = useState<string | null>(null)
  const [projectLinksAvailable, setProjectLinksAvailable] = useState(true)
  const [todoTitle, setTodoTitle] = useState('')
  const [todoDue, setTodoDue] = useState('18:00')
  const [briefingBusy, setBriefingBusy] = useState(false)

  const [jobs, setJobs] = useState<readonly NexusScheduledJobItem[]>([])
  const [catalog, setCatalog] = useState<readonly NexusScheduledActionSpec[]>([])
  const [jobName, setJobName] = useState('')
  const [jobAction, setJobAction] = useState('')
  const [jobCron, setJobCron] = useState('0 9 * * *')
  const [sources, setSources] = useState({ loading: true, todos: false, jobs: false })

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
      const actions = schedRes.value.action_catalog ?? []
      setCatalog(actions)
      setJobAction(previous => previous || actions[0]?.id || '')
    }
    setSources({ loading: false, todos: todosRes.status === 'fulfilled', jobs: schedRes.status === 'fulfilled' })
  }, [fetcher])

  useEffect(() => {
    void loadAll()
  }, [loadAll])

  const handleAddTodo = async (e: FormEvent): Promise<void> => {
    e.preventDefault()
    const title = todoTitle.trim()
    if (!title) return
    await createDailyTodo(title, todoDue.trim() || undefined, fetcher)
    setTodoTitle('')
    await loadAll()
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

  const handleCreateJob = async (e: FormEvent): Promise<void> => {
    e.preventDefault()
    const name = jobName.trim()
    const actionId = jobAction || catalog[0]?.id || ''
    if (!name || !actionId) return
    await createScheduledTask({
      name,
      action_id: actionId,
      cron: jobCron.trim() || '0 9 * * *',
      enabled: true,
    }, fetcher)
    setJobName('')
    await loadAll()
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
          : todos.map((item, idx) => (
            <div key={item.id ?? `${item.title}-${idx}`} className={css.badgeRow}>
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
            </div>
          ))}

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
        <form className={css.searchBar} onSubmit={(e) => { void handleCreateJob(e) }}>
          <input
            className={css.searchInput}
            type="text"
            value={jobName}
            onChange={e => setJobName(e.target.value)}
            placeholder={t('home.jobNamePlaceholder')}
          />
          {catalog.length > 0 && (
            <select
              className={css.searchInput}
              style={{ flex: '0 0 180px' }}
              value={jobAction}
              onChange={e => setJobAction(e.target.value)}
            >
              {catalog.map(spec => (
                <option key={spec.id} value={spec.id}>{spec.label}</option>
              ))}
            </select>
          )}
          <input
            className={css.searchInput}
            style={{ flex: '0 0 130px' }}
            type="text"
            value={jobCron}
            onChange={e => setJobCron(e.target.value)}
            placeholder={t('home.jobCronPlaceholder')}
          />
          <button type="submit" className={clsx(css.btn, css.btnPrimary)} disabled={!jobName.trim()}>
            {t('home.jobCreate')}
          </button>
        </form>

        {jobs.length === 0
          ? !sources.loading && sources.jobs && <span className={css.meta}>{t('home.jobsEmpty')}</span>
          : jobs.map(job => (
            <div key={job.id} className={css.cardHeader}>
              <div className={css.cardMain}>
                <strong>{job.name}</strong>
                <span className={css.meta}>
                  {job.action_id} · {job.schedule_text || job.cron || ''}
                  {job.last_status ? ` · ${job.last_status}` : ''}
                </span>
              </div>
              <div className={css.cardActions}>
                <button type="button" className={css.btn} onClick={() => { void runScheduledTaskNow(job.id, fetcher).then(() => loadAll()) }}>
                  {t('home.jobRunNow')}
                </button>
                <button
                  type="button"
                  className={css.btn}
                  onClick={() => { void updateScheduledTask(job.id, { enabled: !job.enabled }, fetcher).then(() => loadAll()) }}
                >
                  {job.enabled ? t('home.jobPause') : t('home.jobResume')}
                </button>
                <button type="button" className={css.btn} onClick={() => { void deleteScheduledTask(job.id, fetcher).then(() => loadAll()) }}>
                  {t('home.jobDelete')}
                </button>
              </div>
            </div>
          ))}
      </article>
    </section>
  )
}
