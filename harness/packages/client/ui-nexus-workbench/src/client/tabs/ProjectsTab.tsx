import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import clsx from 'clsx'
import type { NexusResearchProjectItem } from '@nexus/dsh-host-nexus-bridge/shared'
import type { PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import {
  createResearchProject,
  NexusApiError,
  updateResearchProject,
  type Fetcher,
} from '../api.ts'
import { TabLoadNotice } from '../TabLoadNotice.tsx'
import type { OpenProjectReadingSession } from '../project-reading-session.ts'
import type { ProjectTaskFocus } from '../project-tasks-api.ts'
import { ProjectObjectiveEditor } from './ProjectObjectiveEditor.tsx'
import { ResearchArtifactsPanel } from './ResearchArtifactsPanel.tsx'
import { ProjectRuntimePanel } from './ProjectRuntimePanel.tsx'
import { ProjectTasksPanel } from './ProjectTasksPanel.tsx'
import { ProjectPaperShelfPanel } from './ProjectPaperShelfPanel.tsx'
import { loadResearchProjects, type PlanTarget } from '../project-plan-api.ts'
import type { TopicEntry } from '../topic-api.ts'
import { ProjectPlansPanel } from './ProjectPlansPanel.tsx'
import type { OpenTaskReview } from '../task-review-api.ts'
import css from '../NexusWorkbenchPage.module.css'

export interface ProjectsTabProps {
  readonly fetcher: Fetcher
  readonly onReviewTask?: OpenTaskReview | undefined
  readonly reviewRefresh?: number | undefined
  readonly taskFocus?: ProjectTaskFocus | null
  readonly onStartChat: (prompt: string) => void
  readonly onOpenReadingSession?: OpenProjectReadingSession | undefined
  readonly onExplore: (entry: TopicEntry) => void
  readonly target?: PlanTarget | undefined
  readonly shelfChanges?: Readonly<Record<string, number>>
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

export function ProjectsTab({ fetcher, onStartChat, onOpenReadingSession, onExplore, target, taskFocus, shelfChanges, onReviewTask, reviewRefresh, t }: ProjectsTabProps) {
  const [projects, setProjects] = useState<readonly NexusResearchProjectItem[]>([])
  const [stages, setStages] = useState<readonly string[]>(DEFAULT_STAGES)
  const [title, setTitle] = useState('')
  const [stage, setStage] = useState('literature')
  const [objective, setObjective] = useState('')
  const [objectiveEdit, setObjectiveEdit] = useState<{ id: string; revision: number; objective: string }>()
  const [loadStatus, setLoadStatus] = useState<'loading' | 'loaded' | 'failed'>('loading')
  const [showArchived, setShowArchived] = useState(Boolean(target))
  const [selected, setSelected] = useState(target?.projectId)
  const [changing, setChanging] = useState(false)
  const [failure, setFailure] = useState<'error' | 'conflict'>()
  const creation = useRef<{ readonly id: string; readonly signature: string }>(undefined)
  const loadSequence = useRef(0)
  const [openShelf, setOpenShelf] = useState<string | null>(null)
  const [openTasks, setOpenTasks] = useState<string | null>(taskFocus?.projectId ?? null)
  const [openRuntime, setOpenRuntime] = useState<string | null>(null)
  const [openArtifacts, setOpenArtifacts] = useState<string | null>(null)

  const loadAll = useCallback(async () => {
    const sequence = ++loadSequence.current
    setLoadStatus('loading')
    try {
      const res = await loadResearchProjects(fetcher, showArchived)
      if (loadSequence.current !== sequence) return
      setProjects(res.projects ?? [])
      if (res.stages && res.stages.length > 0) setStages(res.stages)
      setLoadStatus('loaded')
    } catch {
      if (loadSequence.current === sequence) setLoadStatus('failed')
    }
  }, [fetcher, showArchived])

  useEffect(() => {
    void loadAll()
    return () => { loadSequence.current++ }
  }, [loadAll, shelfChanges])

  async function change(operation: () => Promise<void>): Promise<void> {
    setChanging(true)
    setFailure(undefined)
    try {
      await operation()
      await loadAll()
    } catch (error) {
      if (error instanceof NexusApiError && error.status === 409) {
        setFailure('conflict')
        await loadAll()
      } else setFailure('error')
    } finally {
      setChanging(false)
    }
  }

  const handleCreate = async (e: FormEvent): Promise<void> => {
    e.preventDefault()
    const cleanTitle = title.trim()
    if (!cleanTitle || changing) return
    const payload = {
      title: cleanTitle,
      stage,
      ...(objective.trim() ? { objective: objective.trim() } : {}),
    }
    const signature = JSON.stringify(payload)
    if (creation.current?.signature !== signature) {
      creation.current = { signature, id: crypto.randomUUID().replaceAll('-', '') }
    }
    const request = { ...payload, request_id: creation.current.id }
    await change(async () => {
      const saved = await createResearchProject(request, fetcher)
      setTitle('')
      setObjective('')
      setSelected(saved.project.id)
      creation.current = undefined
    })
  }

  function update(project: NexusResearchProjectItem, patch: { stage?: string; status?: string }): void {
    const revision = project.revision
    if (revision === undefined || changing) return
    const request = { ...patch, revision }
    void change(async () => { await updateResearchProject(project.id, request, fetcher) })
  }

  function openObjectiveEditor(project: NexusResearchProjectItem): void {
    if (project.revision === undefined || changing || project.status === 'archived') return
    setObjectiveEdit({ id: project.id, revision: project.revision, objective: project.objective ?? '' })
  }

  async function saveObjective(e: FormEvent, project: NexusResearchProjectItem): Promise<void> {
    e.preventDefault()
    const edit = objectiveEdit
    if (changing || !edit || edit.id !== project.id || edit.revision !== project.revision || project.status === 'archived') return
    await change(async () => {
      await updateResearchProject(project.id, { objective: edit.objective.trim(), revision: edit.revision }, fetcher)
      setObjectiveEdit(undefined)
    })
  }

  function stageName(value: string): string {
    const known = DEFAULT_STAGES.find(item => item === value)
    return known ? t(`projects.stage.${known}`) : value
  }

  return (
    <section className={css.cardList}>
      <TabLoadNotice loading={loadStatus === 'loading'} failed={loadStatus === 'failed'} onRetry={loadAll} t={t} />
      {failure && <p role="alert">{t(failure === 'conflict' ? 'projects.conflict' : 'projects.mutationError')}</p>}
      <form className={css.card} onSubmit={(e) => { void handleCreate(e) }}>
        <div className={css.cardHeader}>
          <h3 className={css.cardTitle}>{t('projects.title')}</h3>
          <button type="button" className={css.btn} onClick={() => onExplore({ kind: 'start' })}>
            {t('topic.entry')}
          </button>
        </div>
        <div className={css.searchBar}>
          <input
            className={css.searchInput}
            type="text"
            value={title}
            required maxLength={120} disabled={changing}
            aria-label={t('projects.newTitlePlaceholder')}
            onChange={e => setTitle(e.target.value)}
            placeholder={t('projects.newTitlePlaceholder')}
          />
          <select
            className={css.searchInput}
            style={{ flex: '0 0 150px' }}
            value={stage}
            aria-label={t('projects.stageLabel')} disabled={changing}
            onChange={e => setStage(e.target.value)}
          >
            {stages.map(s => <option key={s} value={s}>{stageName(s)}</option>)}
          </select>
          <button type="submit" className={clsx(css.btn, css.btnPrimary)} disabled={changing || !title.trim()}>
            {t('projects.createBtn')}
          </button>
        </div>
        <ProjectObjectiveEditor key={JSON.stringify([title, stage])} title={title} stage={stage}
          objective={objective} onChange={setObjective} disabled={changing} fetcher={fetcher} t={t} />
      </form>
      <label className={css.toggleRow}>
        <input type="checkbox" checked={showArchived} disabled={changing}
          onChange={event => setShowArchived(event.target.checked)} />
        {t('projects.archivedToggle')}
      </label>
      {target && loadStatus === 'loaded' && !projects.some(project => project.id === target.projectId) &&
        <p role="alert">{t('projects.targetMissing')}</p>}

      {projects.length === 0
        ? loadStatus === 'loaded' && <div className={css.card}><span className={css.meta}>{t('projects.empty')}</span></div>
        : projects.map(proj => (
          <article key={proj.id} className={css.card}>
            <div className={clsx(css.cardHeader, css.projectCardHeader)}>
              <div className={css.cardMain}>
                <h3 className={css.cardTitle}>{proj.title}</h3>
                <div className={css.badgeRow}>
                  <select
                    className={css.toolTag}
                    aria-label={t('projects.stageLabel')}
                    value={proj.stage || 'literature'}
                    disabled={changing || proj.revision === undefined || proj.status === 'archived'}
                    onChange={event => update(proj, { stage: event.target.value })}
                  >
                    {stages.map(s => <option key={s} value={s}>{stageName(s)}</option>)}
                  </select>
                  {proj.status && <span className={css.meta}>{t(proj.status === 'archived' ? 'projects.status.archived' : 'projects.status.active')}</span>}
                </div>
                {proj.objective && <p className={css.excerpt}>{proj.objective}</p>}
              </div>
              <div className={css.cardActions}>
                {proj.status !== 'archived' && proj.revision !== undefined && objectiveEdit?.id !== proj.id && (
                  <button type="button" className={css.btn} disabled={changing} onClick={() => openObjectiveEditor(proj)}>
                    {t('projects.objectiveEdit')}
                  </button>
                )}
                <button type="button" className={clsx(css.btn, css.btnPrimary)} aria-expanded={selected === proj.id}
                  onClick={() => setSelected(previous => previous === proj.id ? undefined : proj.id)}>
                  {t('projects.planEntry')}
                </button>
                {proj.status !== 'archived' && <button type="button" className={css.btn} onClick={() =>
                  onExplore({ kind: 'start', topic: proj.title, constraints: proj.objective ?? '', projectId: proj.id })}>
                  {t('topic.entry')}
                </button>}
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
                <button type="button" className={css.btn} aria-expanded={openArtifacts === proj.id}
                  onClick={() => setOpenArtifacts(current => current === proj.id ? null : proj.id)}>
                  {t('artifacts.project')}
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
                  className={css.btn}
                  onClick={() => onStartChat(t('projects.searchPapersPrompt', { title: proj.title }))}
                >
                  {t('projects.searchPapersBtn')}
                </button>
                <button
                  type="button"
                  className={css.btn}
                  disabled={changing || proj.revision === undefined}
                  onClick={() => update(proj, { status: proj.status === 'archived' ? 'active' : 'archived' })}
                >
                  {t(proj.status === 'archived' ? 'projects.restore' : 'projects.archive')}
                </button>
              </div>
            </div>
            {openTasks === proj.id && (
              <ProjectTasksPanel projectId={proj.id} fetcher={fetcher} showGpu={proj.stage === 'experiment'}
                targetTaskId={taskFocus?.projectId === proj.id ? taskFocus.taskId : undefined}
                onReviewTask={onReviewTask} reviewRefresh={reviewRefresh} t={t} />
            )}
            {openRuntime === proj.id && (
              <ProjectRuntimePanel key={proj.id} projectId={proj.id} fetcher={fetcher} t={t} />
            )}
            {objectiveEdit?.id === proj.id && (
              <form className={css.detailDrawer} onSubmit={e => { void saveObjective(e, proj) }}>
                <ProjectObjectiveEditor key={JSON.stringify([proj.id, proj.title, proj.stage, proj.revision])}
                  projectId={proj.id} title={proj.title} stage={proj.stage || 'literature'}
                  objective={objectiveEdit.objective} disabled={changing || proj.status === 'archived'}
                  onChange={value => setObjectiveEdit({ ...objectiveEdit, objective: value })} fetcher={fetcher} t={t} />
                {objectiveEdit.revision !== proj.revision && <p role="status">{t('projects.objectiveRevisionChanged')}</p>}
                <div className={css.cardActions}>
                  <button type="submit" className={clsx(css.btn, css.btnPrimary)}
                    disabled={changing || objectiveEdit.revision !== proj.revision || proj.status === 'archived'}>
                    {t('projects.objectiveSave')}
                  </button>
                  <button type="button" className={css.btn} disabled={changing} onClick={() => setObjectiveEdit(undefined)}>
                    {t('projects.objectiveClose')}
                  </button>
                </div>
              </form>
            )}
            {openShelf === proj.id && (
              <ProjectPaperShelfPanel
                id={'project-paper-shelf-' + proj.id}
                projectId={proj.id}
                refreshVersion={shelfChanges?.[proj.id]}
                onOpenReadingSession={onOpenReadingSession}
                fetcher={fetcher}
                t={t}
              />
            )}
            {openArtifacts === proj.id && (
              <ResearchArtifactsPanel project={{ id: proj.id, revision: proj.revision }} fetcher={fetcher} t={t} />
            )}
            {selected === proj.id && <ProjectPlansPanel projectId={proj.id}
              initialPlanId={target?.projectId === proj.id ? target.planId : undefined}
              fetcher={fetcher} onExplore={onExplore} onReviewTask={onReviewTask} reviewRefresh={reviewRefresh} onProjectRevision={revision => {
                setProjects(current => current.map(project => project.id === proj.id ? { ...project, revision } : project))
              }} t={t} />}
          </article>
        ))}
    </section>
  )
}
