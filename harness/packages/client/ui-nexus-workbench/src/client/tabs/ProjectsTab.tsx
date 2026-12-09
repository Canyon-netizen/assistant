import { useCallback, useEffect, useState, type FormEvent } from 'react'
import clsx from 'clsx'
import type { NexusResearchProjectItem } from '@nexus/dsh-host-nexus-bridge/shared'
import type { PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import {
  createResearchProject,
  deleteResearchProject,
  fetchResearchProjects,
  updateResearchProject,
  type Fetcher,
} from '../api.ts'
import { TabLoadNotice } from '../TabLoadNotice.tsx'
import type { OpenProjectReadingSession } from '../project-reading-session.ts'
import type { ProjectTaskFocus } from '../project-tasks-api.ts'
import { ProjectRuntimePanel } from './ProjectRuntimePanel.tsx'
import { ProjectTasksPanel } from './ProjectTasksPanel.tsx'
import { ProjectExperimentPanel } from './ProjectExperimentPanel.tsx'
import { ProjectPaperShelfPanel } from './ProjectPaperShelfPanel.tsx'
import css from '../NexusWorkbenchPage.module.css'

export interface ProjectsTabProps {
  readonly fetcher: Fetcher
  readonly taskFocus?: ProjectTaskFocus | null
  readonly onStartChat: (prompt: string) => void
  readonly onOpenReadingSession?: OpenProjectReadingSession | undefined
  readonly t: PropsLocale<'nexus.workbench'>['t']
}

const DEFAULT_STAGES = [
  'literature',
  'idea',
  'idea_review',
  'experiment',
  'writing',
  'paper_review',
  'rebuttal',
  'framing',
] as const

export function ProjectsTab({ fetcher, onStartChat, taskFocus, onOpenReadingSession, t }: ProjectsTabProps) {
  const [projects, setProjects] = useState<readonly NexusResearchProjectItem[]>([])
  const [stages, setStages] = useState<readonly string[]>(DEFAULT_STAGES)
  const [title, setTitle] = useState('')
  const [stage, setStage] = useState('literature')
  const [objective, setObjective] = useState('')
  const [openExperiments, setOpenExperiments] = useState<string | null>(null)
  const [loadStatus, setLoadStatus] = useState<'loading' | 'loaded' | 'failed'>('loading')
  const [openShelf, setOpenShelf] = useState<string | null>(null)
  const [openTasks, setOpenTasks] = useState<string | null>(taskFocus?.projectId ?? null)
  const [openRuntime, setOpenRuntime] = useState<string | null>(null)

  const loadAll = useCallback(async () => {
    setLoadStatus('loading')
    try {
      const res = await fetchResearchProjects(fetcher)
      setProjects(res.projects ?? [])
      if (res.stages && res.stages.length > 0) setStages(res.stages)
      setLoadStatus('loaded')
    } catch {
      setLoadStatus('failed')
    }
  }, [fetcher])

  useEffect(() => {
    void loadAll()
  }, [loadAll])

  const handleCreate = async (e: FormEvent): Promise<void> => {
    e.preventDefault()
    const cleanTitle = title.trim()
    if (!cleanTitle) return
    await createResearchProject({
      title: cleanTitle,
      stage,
      ...(objective.trim() ? { objective: objective.trim() } : {}),
    }, fetcher)
    setTitle('')
    setObjective('')
    await loadAll()
  }

  return (
    <section className={css.cardList}>
      <TabLoadNotice loading={loadStatus === 'loading'} failed={loadStatus === 'failed'} onRetry={loadAll} t={t} />
      <form className={css.card} onSubmit={(e) => { void handleCreate(e) }}>
        <h3 className={css.cardTitle}>{t('projects.title')}</h3>
        <div className={css.searchBar}>
          <input
            className={css.searchInput}
            type="text"
            value={title}
            onChange={e => setTitle(e.target.value)}
            placeholder={t('projects.newTitlePlaceholder')}
          />
          <select
            className={css.searchInput}
            style={{ flex: '0 0 150px' }}
            value={stage}
            onChange={e => setStage(e.target.value)}
          >
            {stages.map(s => <option key={s} value={s}>{s}</option>)}
          </select>
          <button type="submit" className={clsx(css.btn, css.btnPrimary)} disabled={!title.trim()}>
            {t('projects.createBtn')}
          </button>
        </div>
        <input
          className={css.formInput}
          type="text"
          value={objective}
          onChange={e => setObjective(e.target.value)}
          placeholder={t('projects.newObjectivePlaceholder')}
        />
      </form>

      {projects.length === 0
        ? loadStatus === 'loaded' && <div className={css.card}><span className={css.meta}>{t('projects.empty')}</span></div>
        : projects.map(proj => (
          <article key={proj.id} className={css.card}>
            <div className={css.cardHeader}>
              <div className={css.cardMain}>
                <h3 className={css.cardTitle}>{proj.title}</h3>
                <div className={css.badgeRow}>
                  <select
                    className={css.toolTag}
                    value={proj.stage || 'literature'}
                    onChange={(e) => { void updateResearchProject(proj.id, { stage: e.target.value }, fetcher).then(() => loadAll()) }}
                  >
                    {stages.map(s => <option key={s} value={s}>{s}</option>)}
                  </select>
                  {proj.status && <span className={css.meta}>{proj.status}</span>}
                </div>
                {proj.objective && <p className={css.excerpt}>{proj.objective}</p>}
              </div>
              <div className={css.cardActions}>
                <button type="button" className={css.btn} aria-expanded={openExperiments === proj.id}
                  onClick={() => setOpenExperiments(previous => previous === proj.id ? null : proj.id)}>
                  {t('experiment.title')}
                </button>
                <button
                  type="button"
                  className={css.btn}
                  aria-expanded={openShelf === proj.id}
                  aria-controls={openShelf === proj.id ? 'project-paper-shelf-' + proj.id : undefined}
                  onClick={() => setOpenShelf(openShelf === proj.id ? null : proj.id)}
                >
                  {t('shelf.title')}
                </button>
                <button type="button" className={css.btn}
                  aria-expanded={openTasks === proj.id}
                  aria-controls={openTasks === proj.id ? 'project-todos-' + proj.id : undefined}
                  onClick={() => setOpenTasks(openTasks === proj.id ? null : proj.id)}>
                  {t('projectTasks.title')}
                </button>
                <button type="button" className={css.btn}
                  aria-expanded={openRuntime === proj.id}
                  aria-controls={openRuntime === proj.id ? 'project-runtime-' + proj.id : undefined}
                  onClick={() => setOpenRuntime(openRuntime === proj.id ? null : proj.id)}>
                  {t('runtime.title')}
                </button>
                <button
                  type="button"
                  className={css.btn}
                  onClick={() => onStartChat(t('projects.draftDirectionPrompt', { title: proj.title, id: proj.id }))}
                >
                  {t('projects.draftDirectionBtn')}
                </button>
                <button
                  type="button"
                  className={clsx(css.btn, css.btnPrimary)}
                  onClick={() => onStartChat(t('projects.searchPapersPrompt', { title: proj.title }))}
                >
                  {t('projects.searchPapersBtn')}
                </button>
                <button
                  type="button"
                  className={css.btn}
                  onClick={() => { void deleteResearchProject(proj.id, fetcher).then(() => loadAll()) }}
                >
                  {t('projects.deleteBtn')}
                </button>
              </div>
            </div>
            {openTasks === proj.id && (
              <ProjectTasksPanel projectId={proj.id} fetcher={fetcher} showGpu={proj.stage === 'experiment'}
                targetTaskId={taskFocus?.projectId === proj.id ? taskFocus.taskId : undefined} t={t} />
            )}
            {openRuntime === proj.id && (
              <ProjectRuntimePanel key={proj.id} projectId={proj.id} fetcher={fetcher} t={t} />
            )}
            {openExperiments === proj.id && <ProjectExperimentPanel projectId={proj.id} fetcher={fetcher} t={t} />}
            {openShelf === proj.id && (
              <ProjectPaperShelfPanel
                id={'project-paper-shelf-' + proj.id}
                projectId={proj.id}
                onOpenReadingSession={onOpenReadingSession}
                fetcher={fetcher}
                t={t}
              />
            )}
          </article>
        ))}
    </section>
  )
}
