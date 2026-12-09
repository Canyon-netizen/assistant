import { useEffect, useState } from 'react'
import type { PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import type { Fetcher } from '../api.ts'
import type { ReadingNoteVersion } from '../evidence-api.ts'
import { fetchProjectPaperShelf, type ProjectShelfItem } from '../project-papers-api.ts'
import { loadReadingNotes } from '../reading-api.ts'
import css from '../NexusWorkbenchPage.module.css'

export interface PinnedReadingNote extends ReadingNoteVersion {
  readonly title: string
}

interface Props extends PropsLocale<'nexus.workbench'> {
  readonly fetcher: Fetcher
  readonly projectId: string
  readonly selected: readonly PinnedReadingNote[]
  readonly onChange: (notes: readonly PinnedReadingNote[]) => void
}

const NOTE_LIMIT = 24

export function readingNoteKey(note: ReadingNoteVersion) {
  return JSON.stringify([note.paper_id, note.kind, note.version])
}

export function readingNoteLabel(note: ReadingNoteVersion, t: Props['t']) {
  const kind = t(note.kind === 'four-part' ? 'reading.fourPart' : 'reading.deepDive')
  return kind + ' · ' + t('evidence.version', { version: String(note.version) })
}

export function ProjectEvidenceNotes(props: Props) {
  const { selected, t } = props
  const [open, setOpen] = useState(false)
  return (
    <details onToggle={event => setOpen(event.currentTarget.open)}>
      <summary>
        {t('evidence.notes.title')}
        {selected.length > 0 && <> · {t('evidence.notes.selected', { count: String(selected.length) })}</>}
      </summary>
      {open && <NoteChoices {...props} />}
    </details>
  )
}

function NoteChoices({ fetcher, projectId, selected, onChange, t }: Props) {
  const [shelf, setShelf] = useState<readonly ProjectShelfItem[] | 'failed'>()
  const [paperId, setPaperId] = useState('')
  const [notes, setNotes] = useState<readonly ReadingNoteVersion[] | 'failed'>()
  const [shelfRetry, setShelfRetry] = useState(0)
  const [notesRetry, setNotesRetry] = useState(0)

  useEffect(() => {
    const request = new AbortController()
    void fetchProjectPaperShelf(projectId, fetcher, request.signal).then(result => {
      if (!request.signal.aborted) setShelf(result.items.filter(item => item.state === 'active'))
    }).catch(() => {
      if (!request.signal.aborted) setShelf('failed')
    })
    return () => request.abort()
  }, [fetcher, projectId, shelfRetry])

  useEffect(() => {
    if (!paperId) return
    const request = new AbortController()
    void loadReadingNotes(fetcher, paperId, projectId, request.signal).then(result => {
      if (request.signal.aborted) return
      setNotes(result.status === 'ok' ? result.notes.flatMap(note => note.version === undefined ? [] : [{
        paper_id: paperId, kind: note.kind, version: note.version,
      }]) : 'failed')
    }).catch(() => {
      if (!request.signal.aborted) setNotes('failed')
    })
    return () => request.abort()
  }, [fetcher, paperId, projectId, notesRetry])

  const paper = shelf && shelf !== 'failed' ? shelf.find(item => item.paper_id === paperId) : undefined
  const title = paper?.title || paper?.title_at_add || paperId
  const pinned = selected.filter(note => !paper || !notes || notes === 'failed'
    || !notes.some(item => readingNoteKey(item) === readingNoteKey(note)))

  function remove(note: ReadingNoteVersion) {
    onChange(selected.filter(item => readingNoteKey(item) !== readingNoteKey(note)))
  }

  return (
    <div className={css.cardList}>
      {shelf === undefined && <p role="status">{t('evidence.notes.loading')}</p>}
      {shelf === 'failed' && (
        <div className={css.cardActions}>
          <span role="alert">{t('evidence.notes.shelfFailed')}</span>
          <button type="button" className={css.btn} onClick={() => {
            setShelf(undefined)
            setShelfRetry(value => value + 1)
          }}>{t('action.refresh')}</button>
        </div>
      )}
      {shelf && shelf !== 'failed' && (shelf.length > 0 ? (
        <label>{t('evidence.notes.paper')}
          <select className={css.formInput} value={paperId} onChange={event => {
            setNotes(undefined)
            setPaperId(event.target.value)
          }}>
            <option value="">{t('evidence.notes.paper')}</option>
            {shelf.map(item => (
              <option key={item.paper_id} value={item.paper_id}>{item.title || item.title_at_add || item.paper_id}</option>
            ))}
          </select>
        </label>
      ) : <p>{t('evidence.notes.emptyShelf')}</p>)}
      {paper && notes === undefined && <p role="status">{t('evidence.notes.loading')}</p>}
      {paper && notes === 'failed' && (
        <div className={css.cardActions}>
          <span role="alert">{t('evidence.notes.loadFailed')}</span>
          <button type="button" className={css.btn} onClick={() => {
            setNotes(undefined)
            setNotesRetry(value => value + 1)
          }}>{t('action.refresh')}</button>
        </div>
      )}
      {paper && notes && notes !== 'failed' && (notes.length > 0 ? notes.map(note => {
        const key = readingNoteKey(note)
        const included = selected.some(item => readingNoteKey(item) === key)
        return (
          <label key={key}>
            <input type="checkbox" checked={included} disabled={selected.length >= NOTE_LIMIT && !included}
              onChange={event => event.target.checked ? onChange([...selected, { ...note, title }]) : remove(note)} />
            {readingNoteLabel(note, t)}
          </label>
        )
      }) : <p>{t('evidence.notes.emptyPaper')}</p>)}
      {selected.length >= NOTE_LIMIT && <p>{t('evidence.notes.limit')}</p>}
      {pinned.length > 0 && (
        <div className={css.cardActions}>
          {pinned.map(note => (
            <button type="button" className={css.btn} key={readingNoteKey(note)} onClick={() => remove(note)}>
              {t('evidence.notes.remove', { note: note.title + ' · ' + readingNoteLabel(note, t) })}
            </button>
          ))}
        </div>
      )}
    </div>
  )
}
