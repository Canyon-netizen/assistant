import { useEffect, useId, useRef, useState, type FormEvent } from 'react'
import type { PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import type { NexusResearchProjectItem } from '@nexus/dsh-host-nexus-bridge/shared'
import { NexusApiError, type Fetcher } from './api.ts'
import { collectProjectPaper, fetchProjectPaperShelf, type CollectProjectPaperRequest } from './project-papers-api.ts'
import { loadResearchProjects } from './project-plan-api.ts'
import css from './NexusWorkbenchPage.module.css'

interface Props extends PropsLocale<'nexus.workbench'> {
  readonly paperId: string
  readonly fetcher: Fetcher
  readonly onCollected: (projectId: string) => void
}

type Feedback = 'idle' | 'saving' | 'saved' | 'conflict' | 'missing' | 'failed'

export function PaperProjectCollector({ paperId, fetcher, onCollected, t }: Props) {
  const formId = useId()
  const lifetime = useRef<AbortController>(undefined)
  const pending = useRef<{ projectId: string; body: CollectProjectPaperRequest }>(undefined)
  const [open, setOpen] = useState(false)
  const [projects, setProjects] = useState<readonly NexusResearchProjectItem[]>()
  const [projectId, setProjectId] = useState('')
  const [loadIssue, setLoadIssue] = useState(false)
  const [feedback, setFeedback] = useState<Feedback>('idle')

  useEffect(() => {
    const controller = new AbortController()
    lifetime.current = controller
    return () => controller.abort()
  }, [])

  async function loadProjects(): Promise<void> {
    const signal = lifetime.current?.signal
    setLoadIssue(false)
    try {
      const result = await loadResearchProjects(fetcher, false)
      if (!signal?.aborted) setProjects(result.projects.filter(project => project.status !== 'archived'))
    } catch {
      if (!signal?.aborted) setLoadIssue(true)
    }
  }

  async function save(event: FormEvent): Promise<void> {
    event.preventDefault()
    const signal = lifetime.current?.signal
    if (!signal || !projectId || feedback === 'saving') return
    setFeedback('saving')
    try {
      const shelf = await fetchProjectPaperShelf(projectId, fetcher, signal)
      if (signal.aborted) return
      if (shelf.project_status !== 'active') {
        setFeedback('conflict')
        return
      }
      const existing = shelf.items.find(item => item.paper_id === paperId)
      if (existing?.state !== 'active') {
        const action = existing?.state === 'removed' ? 'restore' : 'add'
        const previous = pending.current
        const body: CollectProjectPaperRequest = previous?.projectId === projectId && previous.body.revision === shelf.revision && previous.body.action === action
          ? previous.body : { request_id: crypto.randomUUID().replaceAll('-', ''), paper_id: paperId, revision: shelf.revision, action }
        pending.current = { projectId, body }
        await collectProjectPaper(projectId, body, fetcher, signal)
      }
      pending.current = undefined
      if (!signal.aborted) {
        setFeedback('saved')
        onCollected(projectId)
      }
    } catch (error) {
      if (signal.aborted) return
      const status = error instanceof NexusApiError ? error.status : undefined
      setFeedback(status === 409 ? 'conflict' : status === 404 ? 'missing' : 'failed')
    }
  }

  const showError = feedback === 'conflict' || feedback === 'missing' || feedback === 'failed'
  return <div>
    <button className={css.btn} type="button" aria-expanded={open} aria-controls={formId}
      onClick={() => {
        setOpen(!open)
        if (!open && !projects) void loadProjects()
      }}>
      {t('shelf.add')}
    </button>
    <div id={formId} hidden={!open}>
      {loadIssue ? <p role="alert">{t('shelf.collectProjectsFailed')}{' '}
        <button type="button" className={css.btn} onClick={() => { void loadProjects() }}>{t('action.refresh')}</button>
      </p> : projects === undefined ? <p className={css.meta} role="status">{t('tabLoad.loading')}</p>
        : projects.length === 0 ? <p className={css.meta}>{t('shelf.collectNoProjects')}</p>
          : <form className={css.searchBar} onSubmit={event => { void save(event) }}>
            <select aria-label={t('shelf.collectProject')} className={css.searchInput} value={projectId}
              disabled={feedback === 'saving'} onChange={event => {
                setProjectId(event.target.value)
                setFeedback('idle')
              }}>
              <option value="">{t('shelf.collectProject')}</option>
              {projects.map(project => <option key={project.id} value={project.id}>{project.title}</option>)}
            </select>
            <button type="submit" className={css.btn} disabled={!projectId || feedback === 'saving' || feedback === 'saved'}>
              {feedback === 'saving' ? t('shelf.save.saving') : t('shelf.collectConfirm')}
            </button>
          </form>}
      {feedback === 'saved' && <p className={css.meta} role="status">
        {t('shelf.collectedToProject', { title: projects?.find(project => project.id === projectId)?.title ?? '' })}
      </p>}
      {showError && <p role="alert">{t(`shelf.save.${feedback}`)}</p>}
    </div>
  </div>
}
