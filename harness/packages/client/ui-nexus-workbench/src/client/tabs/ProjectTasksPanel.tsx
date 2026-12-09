import { useEffect, useRef, useState } from 'react'
import type { PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import type { Fetcher } from '../api.ts'
import { listProjectTaskLinks, type ProjectTaskLink } from '../project-tasks-api.ts'
import { ProjectTaskResources } from './ProjectTaskResources.tsx'
import { TabLoadNotice } from '../TabLoadNotice.tsx'
import css from '../NexusWorkbenchPage.module.css'

interface Props extends PropsLocale<'nexus.workbench'> {
  readonly projectId: string
  readonly targetTaskId?: string | undefined
  readonly showGpu?: boolean | undefined
  readonly fetcher: Fetcher
}

export function ProjectTasksPanel({ projectId, targetTaskId, fetcher, showGpu, t }: Props) {
  const [links, setLinks] = useState<readonly ProjectTaskLink[]>()
  const [error, setError] = useState(false)
  const [reload, setReload] = useState(0)
  const focused = useRef<HTMLLIElement>(null)

  useEffect(() => {
    const request = new AbortController()
    void listProjectTaskLinks(fetcher, projectId, request.signal).then(result => {
      if (request.signal.aborted) return
      setLinks(result)
      setError(false)
    }).catch(() => {
      if (!request.signal.aborted) setError(true)
    })
    return () => request.abort()
  }, [fetcher, projectId, reload])

  useEffect(() => {
    focused.current?.focus()
  }, [links, targetTaskId])

  return (
    <section id={'project-todos-' + projectId} aria-label={t('projectTasks.title')} className={css.cardList}>
      <TabLoadNotice loading={!links && !error} failed={error} onRetry={async () => {
        setError(false)
        setReload(value => value + 1)
      }} t={t} />
      {links?.length === 0 && <p className={css.meta}>{t('projectTasks.empty')}</p>}
      {links && links.length > 0 && <ul className={css.cardList}>
        {links.map(link => {
          const selected = targetTaskId === link.task_id
          return (
            <li key={link.task_id} ref={selected ? focused : undefined} tabIndex={selected ? -1 : undefined}
              className={css.card}>
              <strong>{link.task?.title ?? link.title_at_link}</strong>
              {link.task ? (
                <p className={css.meta}>
                  {t(`projectTasks.state.${link.task.task_status}`)} · <time dateTime={new Date(link.task.due_at * 1000).toISOString()}>
                    {new Date(link.task.due_at * 1000).toLocaleString()}
                  </time>
                  {link.task.status === 'overdue' && <> · {t('home.overdue')}</>}
                </p>
              ) : <p className={css.meta}>{t(link.state === 'missing'
                ? 'projectTasks.sourceMissing' : 'projectTasks.sourceUnavailable')}</p>}
            </li>
          )
        })}
      </ul>}
      {links?.some(link => link.task !== null) && <ProjectTaskResources fetcher={fetcher} showGpu={showGpu} t={t} />}
    </section>
  )
}
