import { useEffect, useRef, useState } from 'react'
import type { PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import type { NexusResearchProjectItem } from '@nexus/dsh-host-nexus-bridge/shared'
import { fetchResearchProjects, type Fetcher } from '../api.ts'
import { createExperiment } from '../experiment-api.ts'
import css from '../NexusWorkbenchPage.module.css'

interface Props extends PropsLocale<'nexus.workbench'> {
  readonly fetcher: Fetcher
  readonly explorationId: string
}

export function TopicPilotHandoff({ fetcher, explorationId, t }: Props) {
  const [projects, setProjects] = useState<readonly NexusResearchProjectItem[]>()
  const [projectId, setProjectId] = useState('')
  const [state, setState] = useState<'idle' | 'loading' | 'saving' | 'saved' | 'failed'>('idle')
  const request = useRef<{ readonly projectId: string; readonly id: string } | undefined>(undefined)

  useEffect(() => {
    if (state !== 'loading') return
    let active = true
    void fetchResearchProjects(fetcher).then(result => {
      if (!active) return
      setProjects(result.projects.filter(project => project.status === 'active'))
      setState('idle')
    }).catch(() => { if (active) setState('failed') })
    return () => { active = false }
  }, [fetcher, state])

  async function save() {
    if (!projectId) return
    if (request.current?.projectId !== projectId) {
      request.current = { projectId, id: crypto.randomUUID().replaceAll('-', '') }
    }
    setState('saving')
    try {
      await createExperiment(fetcher, projectId, explorationId, request.current.id)
      setState('saved')
    } catch {
      setState('failed')
    }
  }

  if (!projects) return (
    <div className={css.cardActions}>
      <button type="button" className={css.btn} disabled={state === 'loading'} onClick={() => setState('loading')}>
        {t('experiment.createFromTopic')}
      </button>
      {state === 'failed' && <p role="alert">{t('experiment.loadProjectsFailed')}</p>}
    </div>
  )
  if (projects.length === 0) return <p>{t('experiment.noActiveProjects')}</p>

  return (
    <form className={css.cardActions} onSubmit={event => { event.preventDefault(); void save() }}>
      <label>{t('experiment.project')}
        <select className={css.formInput} value={projectId} required
          disabled={state === 'saving'} onChange={event => {
            setProjectId(event.target.value)
            setState('idle')
          }}>
          <option value="">{t('experiment.chooseProject')}</option>
          {projects.map(project => <option value={project.id} key={project.id}>{project.title}</option>)}
        </select>
      </label>
      <button className={css.btn} type="submit" disabled={!projectId || state === 'saving' || state === 'saved'}>
        {t('experiment.createFromTopic')}
      </button>
      {state === 'saved' && <p role="status">{t('experiment.created')}</p>}
      {state === 'failed' && <p role="alert">{t('experiment.saveFailed')}</p>}
    </form>
  )
}
