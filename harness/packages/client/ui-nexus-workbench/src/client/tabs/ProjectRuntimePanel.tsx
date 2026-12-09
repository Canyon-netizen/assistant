import { useEffect, useState } from 'react'
import type { PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import type { Fetcher } from '../api.ts'
import { fetchProjectRuntime, type ProjectRuntimeTask } from '../project-runtime-api.ts'
import { TabLoadNotice } from '../TabLoadNotice.tsx'
import css from '../NexusWorkbenchPage.module.css'

interface Props extends PropsLocale<'nexus.workbench'> {
  readonly projectId: string
  readonly fetcher: Fetcher
}

export function ProjectRuntimePanel({ projectId, fetcher, t }: Props) {
  const [tasks, setTasks] = useState<readonly ProjectRuntimeTask[]>()
  const [status, setStatus] = useState<'loading' | 'loaded' | 'failed'>('loading')
  const [revision, setRevision] = useState(0)

  function refresh() {
    setStatus('loading')
    setRevision(value => value + 1)
  }

  useEffect(() => {
    const request = new AbortController()
    void fetchProjectRuntime(fetcher, projectId, request.signal).then(result => {
      if (request.signal.aborted) return
      setTasks(result.tasks)
      setStatus('loaded')
    }).catch(() => {
      if (!request.signal.aborted) setStatus('failed')
    })
    return () => request.abort()
  }, [fetcher, projectId, revision])

  useEffect(() => {
    if (status !== 'loaded' || !tasks?.some(task => task.status === 'queued' && task.pause_reason === 'foreground_chat')) return
    const timeout = window.setTimeout(() => setRevision(value => value + 1), 2500)
    return () => window.clearTimeout(timeout)
  }, [tasks, status])

  return (
    <section className={css.cardList} id={'project-runtime-' + projectId} aria-label={t('runtime.title')}>
      <div className={css.cardActions}>
        <button className={css.btn} type="button" disabled={status === 'loading'} onClick={refresh}>
          {t('action.refresh')}
        </button>
      </div>
      <TabLoadNotice loading={status === 'loading'} failed={status === 'failed'} t={t} />
      {status === 'loaded' && tasks?.length === 0 && <span className={css.meta}>{t('runtime.empty')}</span>}
      {tasks?.map(task => <RuntimeTask key={task.task_id} task={task} t={t} />)}
    </section>
  )
}

function RuntimeTask({ task, t }: PropsLocale<'nexus.workbench'> & { readonly task: ProjectRuntimeTask }) {
  const waitingForChat = task.status === 'queued' && task.pause_reason === 'foreground_chat'
  return (
    <article className={css.card}>
      <div className={css.cardHeader}>
        <strong>{task.title}</strong>
        <span className={css.pill}>{waitingForChat ? t('runtime.paused') : t(`runtime.status.${task.status}`)}</span>
      </div>
      <p className={css.meta}>{t('runtime.channel', { channel: t(`runtime.channel.${task.channel}`) })}</p>
      {waitingForChat && <p>{t('runtime.foregroundPause')}</p>}
      {task.status === 'running' && task.current_step && <p>{task.current_step} · {task.progress_pct}%</p>}
      {task.approval && <p>{t('runtime.approval', { status: t(`runtime.approval.${task.approval.status}`) })}</p>}
      {task.error_message && <p>{task.error_message}</p>}
      {task.runs.length === 0 ? <p className={css.meta}>{t('runtime.noRuns')}</p> : (
        <details>
          <summary>{t('runtime.runs')}</summary>
          <ul className={css.cardList}>
            {task.runs.map(run => {
              const when = new Date(run.started_ts * 1000)
              const errorLabels: Readonly<Record<string, string>> = {
                quota_exhausted: t('runtime.quotaExhausted'),
                connection_failed: t('runtime.connectionFailed'),
                rate_limited: t('runtime.rateLimited'),
              }
              const errorLabel = errorLabels[run.error_kind]
              const requested = [run.requested_provider, run.requested_model].filter(Boolean).join(' · ')
              const actual = [run.actual_provider, run.actual_model].filter(Boolean).join(' · ')
              return (
                <li key={run.run_id}>
                  <p><time dateTime={when.toISOString()}>{when.toLocaleString()}</time> · {t(`runtime.status.${run.status}`)}</p>
                  <p className={css.meta}>{run.run_id} · {t(`runtime.source.${run.source}`)}</p>
                  <p>{t('runtime.requested', { provider: requested })}</p>
                  {actual && <p>{t('runtime.actual', { provider: actual })}</p>}
                  {(errorLabel || run.reason) && <p>{[errorLabel, run.reason].filter(Boolean).join(' · ')}</p>}
                </li>
              )
            })}
          </ul>
        </details>
      )}
    </article>
  )
}
