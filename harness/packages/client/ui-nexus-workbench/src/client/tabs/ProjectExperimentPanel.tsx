import { useEffect, useState, type FormEvent } from 'react'
import type { PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import { NexusApiError, type Fetcher } from '../api.ts'
import { confirmationFields, experimentFields, listExperiments, updateExperiment, type ExperimentCard } from '../experiment-api.ts'
import { ExperimentRunPanel } from './ExperimentRunPanel.tsx'
import css from '../NexusWorkbenchPage.module.css'

interface Props extends PropsLocale<'nexus.workbench'> {
  readonly fetcher: Fetcher
  readonly projectId: string
}

export function ProjectExperimentPanel({ fetcher, projectId, t }: Props) {
  const [result, setResult] = useState<Awaited<ReturnType<typeof listExperiments>>>()
  const [failed, setFailed] = useState(false)
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    const request = new AbortController()
    void listExperiments(fetcher, projectId, request.signal).then(value => {
      if (!request.signal.aborted) setResult(value)
    }).catch(() => {
      if (!request.signal.aborted) setFailed(true)
    })
    return () => request.abort()
  }, [fetcher, projectId, attempt])

  return (
    <section className={css.cardList} aria-label={t('experiment.title')}>
      {!result && !failed && <p role="status">{t('experiment.loading')}</p>}
      {failed && <div className={css.cardActions}>
        <p role="alert">{t('experiment.loadFailed')}</p>
        <button type="button" className={css.btn} onClick={() => {
          setFailed(false)
          setAttempt(value => value + 1)
        }}>{t('action.refresh')}</button>
      </div>}
      {result?.cards.length === 0 && <p>{t('experiment.empty')}</p>}
      {result?.cards.map(card => (
        <ExperimentEditor key={card.id} initial={card} readOnly={result.read_only} fetcher={fetcher} t={t} />
      ))}
    </section>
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
      setMessage(error instanceof NexusApiError && error.status === 409 ? 'conflict'
        : error instanceof NexusApiError && error.status === 422 ? 'incomplete' : 'saveFailed')
    } finally {
      setBusy(false)
    }
  }

  return (
    <details className={css.card}>
      <summary>{card.protocol.question} · {t(`experiment.${card.state}`)}</summary>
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
                readOnly={!editable} maxLength={field.endsWith('_command') ? 1200 : field === 'metric_name' ? 100 : field === 'metric_unit' ? 80 : 300}
                onChange={event => setDraft(previous => ({ ...previous, [field]: event.target.value }))} />
            </label>
          ))}
          <label>{t('experiment.repetitions')}
            <input type="number" className={css.formInput} min={1} step={1} readOnly={!editable} value={draft.repetitions ?? ''}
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
    </details>
  )
}
