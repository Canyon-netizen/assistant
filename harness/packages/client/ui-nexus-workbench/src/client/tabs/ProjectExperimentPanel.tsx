import { useEffect, useState, type FormEvent } from 'react'
import type { PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import { NexusApiError, type Fetcher } from '../api.ts'
import {
  confirmationFields, createExperiment, experimentFields, loadExperiment, updateExperiment,
  type ExperimentCard, type PlanExperiment,
} from '../experiment-api.ts'
import { ExperimentRunPanel } from './ExperimentRunPanel.tsx'
import css from '../NexusWorkbenchPage.module.css'

interface Props extends PropsLocale<'nexus.workbench'> {
  readonly fetcher: Fetcher
  readonly projectId: string
  readonly planId: string
  readonly readOnly: boolean
}

type LoadState =
  | { readonly kind: 'loading' | 'failed' }
  | { readonly kind: 'ready'; readonly result: PlanExperiment }

const confirmationLimits: Record<typeof confirmationFields[number], number> = {
  data_version: 300, code_version: 300, baseline_command: 1200, variant_command: 1200, metric_name: 120, metric_unit: 80,
}

/** Open the execution card beside the selected plan's tasks and outcome. */
export function ProjectExperimentPanel({ fetcher, projectId, planId, readOnly, t }: Props) {
  const [didOpen, setDidOpen] = useState(false)
  const [view, setView] = useState<LoadState>({ kind: 'loading' })
  const [attempt, setAttempt] = useState(0)
  const [creating, setCreating] = useState(false)
  const [createFailed, setCreateFailed] = useState(false)
  const result = view.kind === 'ready' ? view.result : undefined
  const card = result?.card
  const locked = readOnly || result?.read_only === true

  useEffect(() => {
    if (!didOpen) return
    const request = new AbortController()
    void loadExperiment(fetcher, projectId, planId, request.signal).then(result => {
      if (!request.signal.aborted) setView({ kind: 'ready', result })
    }).catch(() => {
      if (!request.signal.aborted) setView({ kind: 'failed' })
    })
    return () => request.abort()
  }, [fetcher, projectId, planId, didOpen, attempt])

  async function create() {
    setCreating(true)
    setCreateFailed(false)
    try {
      const created = await createExperiment(fetcher, projectId, planId)
      setView({ kind: 'ready', result: { card: created, read_only: false } })
    } catch {
      setCreateFailed(true)
    } finally {
      setCreating(false)
    }
  }

  return (
    <details className={css.card} onToggle={event => {
      if (event.currentTarget.open) setDidOpen(true)
    }}>
      <summary>{t('experiment.title')}</summary>
      {didOpen && <div className={css.cardList}>
        {view.kind === 'loading' && <p role="status">{t('experiment.loading')}</p>}
        {view.kind === 'failed' && <div className={css.cardActions}>
          <p role="alert">{t('experiment.loadFailed')}</p>
          <button type="button" className={css.btn} onClick={() => {
            setView({ kind: 'loading' })
            setAttempt(value => value + 1)
          }}>{t('action.refresh')}</button>
        </div>}
        {card && <ExperimentEditor key={card.id} initial={card} readOnly={locked} fetcher={fetcher} t={t} />}
        {result && !card && locked && <p>{t('experiment.empty')}</p>}
        {result && !card && !locked && <div className={css.cardActions}>
          <button type="button" className={css.btn} disabled={creating}
            onClick={() => { void create() }}>{t('experiment.create')}</button>
          {createFailed && <p role="alert">{t('experiment.createFailed')}</p>}
        </div>}
      </div>}
    </details>
  )
}

interface EditorProps extends PropsLocale<'nexus.workbench'> {
  readonly fetcher: Fetcher
  readonly initial: ExperimentCard
  readonly readOnly: boolean
}

function ExperimentEditor({ fetcher, initial, readOnly, t }: EditorProps) {
  const [card, setCard] = useState(initial)
  const [draft, setDraft] = useState(initial.protocol)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState<'saved' | 'incomplete' | 'conflict' | 'saveFailed'>()
  const editable = !readOnly && card.state === 'draft'
  const required = [...experimentFields, ...confirmationFields]
  const confirmable = required.every(field => draft[field].trim()) && draft.repetitions !== null

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!editable) return
    const submitter = (event.nativeEvent as SubmitEvent).submitter
    const confirm = submitter?.getAttribute('value') === 'confirmed'
    setBusy(true)
    setMessage(undefined)
    try {
      const saved = await updateExperiment(fetcher, card, draft, confirm ? 'confirmed' : 'draft')
      setCard(saved)
      setDraft(saved.protocol)
      setMessage('saved')
    } catch (error) {
      if (error instanceof NexusApiError && error.status === 409) setMessage('conflict')
      else if (error instanceof NexusApiError && error.status === 422) setMessage('incomplete')
      else setMessage('saveFailed')
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className={css.cardList}>
      <p><strong>{card.protocol.question}</strong> · {t(`experiment.${card.state}`)}</p>
      <form className={css.cardList} onSubmit={event => { void save(event) }}>
        <fieldset className={css.cardList} disabled={busy}>
          {experimentFields.map(field => (
            <label key={field}>{t(`experiment.${field}`)}
              <textarea className={css.textarea} rows={2} maxLength={1400} required readOnly={!editable} value={draft[field]}
                onChange={event => setDraft(previous => ({ ...previous, [field]: event.target.value }))} />
            </label>
          ))}
          {draft.steps.map((step, index) => (
            <label key={index}>{t('experiment.step', { index: String(index + 1) })}
              <textarea className={css.textarea} rows={2} maxLength={1400} required readOnly={!editable} value={step}
                onChange={event => {
                  const text = event.target.value
                  setDraft(previous => ({ ...previous, steps: previous.steps.map((item, i) => i === index ? text : item) }))
                }} />
            </label>
          ))}
          {confirmationFields.map(field => (
            <label key={field}>{t(`experiment.${field}`)}
              <input className={css.formInput} value={draft[field]}
                readOnly={!editable} maxLength={confirmationLimits[field]}
                onChange={event => setDraft(previous => ({ ...previous, [field]: event.target.value }))} />
            </label>
          ))}
          <label>{t('experiment.repetitions')}
            <input type="number" className={css.formInput} min={1} max={2147483647} step={1} readOnly={!editable} value={draft.repetitions ?? ''}
              onChange={event => {
                const value = event.target.valueAsNumber
                setDraft(previous => ({ ...previous, repetitions: Number.isNaN(value) ? null : value }))
              }} />
          </label>
        </fieldset>
        <details>
          <summary>{t('experiment.evidence')}</summary>
          {card.evidence.map((source, index) => {
            const url = source.paper.url
            return (
              <div key={source.evidence_id + '-' + String(index)}>
                <strong>{url && /^https?:\/\//i.test(url)
                  ? <a href={url} target="_blank" rel="noreferrer">{source.paper.title}</a>
                  : source.paper.title}</strong>
                {source.section && <p className={css.meta}>{source.section}</p>}
                <blockquote>{source.quote}</blockquote>
              </div>
            )
          })}
        </details>
        <div className={css.cardActions}>
          {editable && <>
            <button type="submit" className={css.btn} disabled={busy}>{t('experiment.save')}</button>
            <button type="submit" className={css.btn} value="confirmed" disabled={busy || !confirmable}>
              {t('experiment.confirm')}
            </button>
          </>}
          {card.state === 'confirmed' && <p className={css.meta}>{t('experiment.confirmedVersion', { version: String(card.revision) })}</p>}
        </div>
        {editable && !confirmable && <p className={css.meta}>{t('experiment.confirmFields')}</p>}
        {message && <p role={message === 'saved' ? 'status' : 'alert'}>{t(`experiment.${message}`)}</p>}
      </form>
      {card.state === 'confirmed' && <ExperimentRunPanel fetcher={fetcher} card={card} readOnly={readOnly} t={t} />}
    </section>
  )
}
