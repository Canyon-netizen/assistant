import { useEffect, useState, type FormEvent } from 'react'
import type { PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import { NexusApiError, type Fetcher } from '../api.ts'
import {
  downloadTemplateMeeting, evidenceDownloadKinds, evidenceDownloadUrl, listEvidenceExports, listEvidenceManuscripts,
  previewEvidence, saveEvidence, type EvidenceManuscript, type EvidencePreview, type EvidenceSelection, type SavedEvidence,
} from '../evidence-api.ts'
import type { ExperimentCard, ExperimentRunReceipt } from '../experiment-api.ts'
import css from '../NexusWorkbenchPage.module.css'
import { ProjectEvidenceNotes, readingNoteLabel, readingNoteKey, type PinnedReadingNote } from './ProjectEvidenceNotes.tsx'

interface Props extends PropsLocale<'nexus.workbench'> {
  readonly fetcher: Fetcher
  readonly card: ExperimentCard
  readonly runs: readonly ExperimentRunReceipt[]
  readonly readOnly: boolean
}

interface ReviewedSelection extends EvidencePreview {
  readonly id: string
  readonly selection: EvidenceSelection
}

const RUN_LIMIT = 24

export function ProjectEvidencePanel(props: Props) {
  const [open, setOpen] = useState(false)
  return (
    <details onToggle={event => setOpen(event.currentTarget.open)}>
      <summary>{props.t('evidence.title')}</summary>
      {open && <EvidencePanel {...props} />}
    </details>
  )
}

function EvidencePanel({ fetcher, card, runs, readOnly, t }: Props) {
  const projectId = card.project_id
  const [history, setHistory] = useState<readonly SavedEvidence[]>([])
  const [manuscripts, setManuscripts] = useState<readonly EvidenceManuscript[]>([])
  const [historyFailed, setHistoryFailed] = useState(false)
  const [manuscriptsFailed, setManuscriptsFailed] = useState(false)
  const [reload, setReload] = useState(0)
  const [selected, setSelected] = useState<readonly string[]>([])
  const [notes, setNotes] = useState<readonly PinnedReadingNote[]>([])
  const [manuscriptId, setManuscriptId] = useState('')
  const [reviewed, setReviewed] = useState<ReviewedSelection>()
  const [busy, setBusy] = useState<'previewing' | 'saving'>()
  const [message, setMessage] = useState<'saved' | 'saveFailed' | 'previewFailed' | 'sourceChanged'>()

  useEffect(() => {
    const request = new AbortController()
    void listEvidenceExports(fetcher, projectId, request.signal).then(result => {
      if (request.signal.aborted) return
      setHistory(previous => [
        ...previous.filter(item => !result.exports.some(record => record.id === item.id)),
        ...result.exports,
      ])
      setHistoryFailed(false)
    }).catch(() => {
      if (!request.signal.aborted) setHistoryFailed(true)
    })
    if (!readOnly) {
      void listEvidenceManuscripts(fetcher, projectId, request.signal).then(result => {
        if (request.signal.aborted) return
        setManuscripts(result.manuscripts)
        setManuscriptsFailed(false)
      }).catch(() => {
        if (!request.signal.aborted) setManuscriptsFailed(true)
      })
    }
    return () => request.abort()
  }, [fetcher, projectId, readOnly, reload])

  function changed() {
    setReviewed(undefined)
    setMessage(undefined)
  }

  async function preview(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy || readOnly) return
    const manuscript = manuscripts.find(item => item.id === manuscriptId)
    if (manuscriptId && !manuscript) {
      setMessage('sourceChanged')
      return
    }
    const selection: EvidenceSelection = {
      card_id: card.id,
      card_revision: card.revision,
      run_ids: selected,
      manuscript: manuscript ? { id: manuscript.id, revision: manuscript.revision } : null,
      ...(notes.length > 0 && { reading_notes: notes.map(({ paper_id, kind, version }) => ({ paper_id, kind, version })) }),
    }
    changed()
    setBusy('previewing')
    try {
      const previewed = await previewEvidence(fetcher, projectId, selection)
      setReviewed({ ...previewed, id: crypto.randomUUID().replaceAll('-', ''), selection })
    } catch (error) {
      if (error instanceof NexusApiError && error.status === 409) {
        setMessage('sourceChanged')
        setReload(value => value + 1)
      } else {
        setMessage('previewFailed')
      }
    } finally {
      setBusy(undefined)
    }
  }

  async function save() {
    if (busy || readOnly || !reviewed) return
    setBusy('saving')
    setMessage(undefined)
    try {
      const saved = await saveEvidence(fetcher, projectId, reviewed.id, reviewed.selection, reviewed.digest)
      setHistory(previous => [saved, ...previous.filter(item => item.id !== saved.id)])
      setReviewed(undefined)
      setMessage('saved')
    } catch (error) {
      if (error instanceof NexusApiError && error.status === 409) {
        setReviewed(undefined)
        setMessage('sourceChanged')
        setReload(value => value + 1)
      } else {
        setMessage('saveFailed')
      }
    } finally {
      setBusy(undefined)
    }
  }

  const saved = history.filter(item => item.card_id === card.id)

  return (
    <section className={css.cardList} aria-label={t('evidence.title')}>
      {(historyFailed || manuscriptsFailed) && (
        <div className={css.cardActions}>
          {historyFailed && <span role="alert">{t('evidence.loadFailed')}</span>}
          {manuscriptsFailed && <span role="alert">{t('evidence.manuscriptsFailed')}</span>}
          <button type="button" className={css.btn} onClick={() => setReload(value => value + 1)}>
            {t('action.refresh')}
          </button>
        </div>
      )}
      {!readOnly && (
        <form className={css.cardList} onSubmit={event => { void preview(event) }}>
          <fieldset className={css.cardList} disabled={Boolean(busy)}>
            <legend>{t('evidence.runs')}</legend>
            {runs.length === 0 && <p>{t('experiment.noRuns')}</p>}
            {runs.map(run => (
              <label key={run.run_id}>
                <input type="checkbox" checked={selected.includes(run.run_id)}
                  disabled={selected.length >= RUN_LIMIT && !selected.includes(run.run_id)}
                  onChange={event => {
                    const checked = event.target.checked
                    setSelected(previous => checked ? [...previous, run.run_id] : previous.filter(id => id !== run.run_id))
                    changed()
                  }} />
                {t(`experiment.arm.${run.arm}`)} · {t('experiment.runNumber', { number: String(run.repetition) })}
                {' · '}{t(`experiment.runState.${run.state}`)} · {run.run_id}
              </label>
            ))}
            <ProjectEvidenceNotes fetcher={fetcher} projectId={projectId} selected={notes} t={t}
              onChange={next => { setNotes(next); changed() }} />
            <label>{t('evidence.manuscript')}
              <select className={css.formInput} value={manuscriptId} onChange={event => {
                setManuscriptId(event.target.value)
                changed()
              }}>
                <option value="">{t('evidence.noManuscript')}</option>
                {manuscripts.map(manuscript => (
                  <option key={manuscript.id} value={manuscript.id}>
                    {manuscript.title} · {t('evidence.version', { version: String(manuscript.revision) })}
                  </option>
                ))}
              </select>
            </label>
            <button type="submit" className={css.btn}>{t('evidence.preview')}</button>
          </fieldset>
        </form>
      )}
      {busy && <p role="status">{t(`evidence.${busy}`)}</p>}
      {message && <p role={message === 'saved' ? 'status' : 'alert'}>{t(`evidence.${message}`)}</p>}
      {reviewed && (
        <div className={css.cardList}>
          <Preview preview={reviewed} t={t} />
          <button type="button" className={css.btn} disabled={Boolean(busy) || readOnly} onClick={() => { void save() }}>
            {t('evidence.save')}
          </button>
        </div>
      )}
      {saved.length > 0 && (
        <section className={css.cardList} aria-label={t('evidence.history')}>
          <strong>{t('evidence.history')}</strong>
          {saved.map(item => (
            <div key={item.id} className={css.card}>
              <p className={css.meta}>
                <time dateTime={item.created_at}>{new Date(item.created_at).toLocaleString()}</time>
                {' · '}{item.id}
              </p>
              <div className={css.cardActions}>
                {evidenceDownloadKinds.map(kind => (
                  <a key={kind} className={css.btn} href={evidenceDownloadUrl(projectId, item.id, kind)}>
                    {t(`evidence.download.${kind}`)}
                  </a>
                ))}
              </div>
              <TemplateMeetingDownload fetcher={fetcher} projectId={projectId} snapshotId={item.id} t={t} />
            </div>
          ))}
        </section>
      )}
    </section>
  )
}

function Preview({ preview, t }: PropsLocale<'nexus.workbench'> & {
  readonly preview: EvidencePreview
}) {
  const { experiment, manuscript, runs, issues, reading_notes: notes = [] } = preview.manifest
  return (
    <section className={css.card} aria-label={t('evidence.preview')}>
      <p>{t('evidence.selectedCard', { version: String(experiment.revision) })} · {experiment.id}</p>
      {manuscript && <p>{manuscript.title} · {t('evidence.version', { version: String(manuscript.revision) })}</p>}
      {notes.length > 0 && <ul>
        {notes.map(note => (
          <li key={readingNoteKey(note)}>
            {note.paper_id} · {readingNoteLabel(note, t)}
            {note.state === 'verified' && <> · {t('evidence.notes.verified')}</>}
            {note.state !== 'missing' && <blockquote>{note.excerpt}</blockquote>}
          </li>
        ))}
      </ul>}
      {runs.length > 0 && <ul>
        {runs.map(run => (
          <li key={run.run_id}>
            {run.run_id} · {run.completed_at ?? run.started_at ?? run.created_at} · {t(`experiment.runState.${run.state}`)}
            {run.metric && <> · {run.metric.name} {run.metric.value} {run.metric.unit}</>}
            {run.conditions && <> · {run.conditions.dataset} / {run.conditions.split}</>}
          </li>
        ))}
      </ul>}
      {issues.length > 0 ? (
        <>
          <strong>{t('evidence.issues')}</strong>
          <ul>
            {issues.map(issue => (
              <li key={issue.kind + ('source' in issue ? ':' + issue.source : '')}>
                {issue.kind === 'run' ? t(`experiment.runState.${issue.state}`) : t(`evidence.issue.${issue.kind}`)}
                {'source' in issue && <> · {issue.source}</>}
                {'count' in issue && <> · {issue.count}</>}
              </li>
            ))}
          </ul>
        </>
      ) : <p>{t('evidence.noIssues')}</p>}
    </section>
  )
}

function TemplateMeetingDownload({ fetcher, projectId, snapshotId, t }: PropsLocale<'nexus.workbench'> & {
  readonly fetcher: Fetcher
  readonly projectId: string
  readonly snapshotId: string
}) {
  const [path, setPath] = useState('')
  const [busy, setBusy] = useState(false)
  const [failed, setFailed] = useState(false)

  async function download(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy || !path.trim()) return
    setBusy(true)
    setFailed(false)
    try {
      const file = await downloadTemplateMeeting(fetcher, projectId, snapshotId, path.trim())
      const url = URL.createObjectURL(file)
      const link = document.createElement('a')
      link.href = url
      link.download = 'evidence-' + snapshotId + '-meeting.pptx'
      document.body.append(link)
      link.click()
      link.remove()
      setTimeout(() => URL.revokeObjectURL(url), 1000)
    } catch {
      setFailed(true)
    } finally {
      setBusy(false)
    }
  }

  return (
    <details>
      <summary>{t('evidence.template.title')}</summary>
      <form className={css.cardList} onSubmit={event => { void download(event) }}>
        <label>{t('evidence.template.path')}
          <input className={css.formInput} value={path} maxLength={4096} required disabled={busy}
            onChange={event => { setPath(event.target.value); setFailed(false) }} />
        </label>
        <button className={css.btn} type="submit" disabled={busy || !path.trim()}>
          {t('evidence.template.download')}
        </button>
        {busy && <p role="status">{t('evidence.template.loading')}</p>}
        {failed && <p role="alert">{t('evidence.template.failed')}</p>}
      </form>
    </details>
  )
}
