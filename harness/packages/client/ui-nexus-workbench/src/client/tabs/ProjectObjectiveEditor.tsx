import { useEffect, useId, useRef, useState } from 'react'
import clsx from 'clsx'
import type { PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import { generateProjectObjective, NexusApiError, type Fetcher, type ProjectObjectiveDraft } from '../api.ts'
import css from '../NexusWorkbenchPage.module.css'

interface Props extends PropsLocale<'nexus.workbench'> {
  readonly title: string
  readonly stage: string
  readonly projectId?: string
  readonly objective: string
  readonly onChange: (objective: string) => void
  readonly disabled: boolean
  readonly fetcher: Fetcher
}

type DraftState =
  | { readonly kind: 'pending' }
  | { readonly kind: 'ready'; readonly draft: ProjectObjectiveDraft }
  | { readonly kind: 'error'; readonly message: string }

export function ProjectObjectiveEditor({ title, stage, projectId, objective, onChange, disabled, fetcher, t }: Props) {
  const inputId = useId()
  const input = useRef<HTMLTextAreaElement>(null)
  const activeRequest = useRef<AbortController | undefined>(undefined)
  const [state, setState] = useState<DraftState>()
  const draftText = objective.trim() || title.trim()

  useEffect(() => () => activeRequest.current?.abort(), [])

  function updateObjective(text: string): void {
    activeRequest.current?.abort()
    activeRequest.current = undefined
    setState(undefined)
    onChange(text)
  }

  async function generate(): Promise<void> {
    if (!draftText || disabled || activeRequest.current) return
    const controller = new AbortController()
    activeRequest.current = controller
    setState({ kind: 'pending' })
    try {
      const draft = await generateProjectObjective({
        draft_text: draftText, title: title.trim(), stage,
        ...(projectId ? { project_id: projectId } : {}),
      }, fetcher, controller.signal)
      if (!controller.signal.aborted) setState({ kind: 'ready', draft })
    } catch (error) {
      if (controller.signal.aborted) return
      const message = error instanceof NexusApiError && error.status === 503
        ? error.message
        : error instanceof NexusApiError && error.code === 'backend-timeout'
          ? t('projects.objectiveTimeout')
          : t('projects.objectiveFailed')
      setState({ kind: 'error', message })
    } finally {
      if (activeRequest.current === controller) activeRequest.current = undefined
    }
  }

  return (
    <div className={css.cardList}>
      <div className={css.cardActions}>
        <label htmlFor={inputId}>{t('projects.objectiveLabel')}</label>
        <button type="button" className={css.btn} onClick={() => { void generate() }}
          disabled={disabled || !draftText || state?.kind === 'pending'}>
          {t('projects.objectiveGenerate')}
        </button>
      </div>
      <textarea id={inputId} ref={input} className={css.textarea} rows={3} maxLength={3000} disabled={disabled}
        value={objective} placeholder={t('projects.newObjectivePlaceholder')}
        onChange={event => updateObjective(event.target.value)} />
      {state?.kind === 'pending' && <span role="status" className={css.meta}>{t('projects.objectiveGenerating')}</span>}
      {state?.kind === 'error' && <p role="alert" className={css.meta}>{state.message}</p>}
      {state?.kind === 'ready' && (
        <div className={css.detailDrawer}>
          <strong>{t('projects.objectivePreview')}</strong>
          <span className={css.meta}>{[state.draft.provider, state.draft.model].filter(Boolean).join(' · ')}</span>
          <div className={css.fullAbstract}>{state.draft.objective}</div>
          {state.draft.highlights.length > 0 && (
            <ul className={css.fullAbstract}>{state.draft.highlights.map((item, index) => <li key={index}>{item}</li>)}</ul>
          )}
          <div className={css.cardActions}>
            <button type="button" className={clsx(css.btn, css.btnPrimary)} disabled={disabled} onClick={() => {
              updateObjective(state.draft.objective)
              input.current?.focus()
            }}>{t('projects.objectiveApply')}</button>
            <button type="button" className={css.btn} onClick={() => setState(undefined)}>
              {t('projects.objectiveDiscard')}
            </button>
          </div>
        </div>
      )}
    </div>
  )
}
