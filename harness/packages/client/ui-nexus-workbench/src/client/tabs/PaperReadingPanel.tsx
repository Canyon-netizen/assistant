import { useState } from 'react'
import type { PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import { WorkbenchMarkdown } from '../WorkbenchMarkdown.tsx'
import { NexusApiError, type Fetcher } from '../api.ts'
import {
  checkReadingClaim, generateReadingNote, loadReadingFulltext, loadReadingNotes, loadReadingPdf,
  readingFields, saveReadingNote, type ClaimResult, type FulltextView, type NoteKind, type PdfView,
  type ReadingNote,
} from '../reading-api.ts'
import css from '../NexusWorkbenchPage.module.css'

type ReaderMode = 'text' | 'pdf' | 'notes' | 'claims'
type Source = 'text' | 'pdf'
type ReadingKey = keyof typeof import('../reading-locales.ts').readingZh

interface Props extends PropsLocale<'nexus.workbench'> {
  readonly fetcher: Fetcher
  readonly paperId: string
}

export function PaperReadingPanel({ fetcher, paperId, t }: Props) {
  const [mode, setMode] = useState<ReaderMode | null>(null)
  const [busy, setBusy] = useState(false)
  const [feedback, setFeedback] = useState<ReadingKey | null>(null)
  const [error, setError] = useState<ReadingKey | null>(null)
  const [fulltext, setFulltext] = useState<FulltextView | null>(null)
  const [section, setSection] = useState('')
  const [pdf, setPdf] = useState<PdfView | null>(null)
  const [notes, setNotes] = useState<readonly ReadingNote[] | null>(null)
  const [notesUnavailable, setNotesUnavailable] = useState(false)
  const [kind, setKind] = useState<NoteKind>('four-part')
  const [fields, setFields] = useState<Readonly<Record<string, unknown>>>({})
  const [deepDive, setDeepDive] = useState('')
  const [source, setSource] = useState<Source>('text')
  const [claim, setClaim] = useState('')
  const [quotation, setQuotation] = useState('')
  const [reviewSupport, setReviewSupport] = useState(false)
  const [result, setResult] = useState<ClaimResult | null>(null)

  function run(operation: () => Promise<void>, conflict?: ReadingKey): void {
    setBusy(true)
    setError(null)
    setFeedback(null)
    void operation().catch((failure: unknown) => {
      setError(conflict && failure instanceof NexusApiError && failure.status === 409
        ? conflict
        : 'reading.failed')
    }).finally(() => setBusy(false))
  }

  async function readNotes(): Promise<void> {
    const response = await loadReadingNotes(fetcher, paperId)
    setNotesUnavailable(response.status === 'unavailable')
    if (response.status === 'unavailable') return
    setNotes(response.notes)
    setFields(response.notes.find(note => note.kind === 'four-part')?.content_json ?? {})
    setDeepDive(response.notes.find(note => note.kind === 'deep-dive')?.content ?? '')
  }

  function open(value: ReaderMode): void {
    setMode(value)
    setError(null)
    setFeedback(null)
    if (value === 'text' && !fulltext) run(async () => setFulltext(await loadReadingFulltext(fetcher, paperId, section)))
    if (value === 'pdf' && !pdf) run(async () => setPdf(await loadReadingPdf(fetcher, paperId, 1)))
    if (value === 'notes' && (!notes || notesUnavailable)) run(readNotes)
  }

  function movePdf(page: number): void {
    run(async () => setPdf(await loadReadingPdf(fetcher, paperId, page)))
  }

  async function save(): Promise<void> {
    const current = notes?.find(note => note.kind === kind)
    const content = kind === 'four-part'
      ? JSON.stringify({ ...Object.fromEntries(readingFields.map(field => [field, ''])), ...fields })
      : deepDive
    const saved = await saveReadingNote(fetcher, paperId, kind, content, current?.created_at ?? null)
    setNotes(previous => [...(previous ?? []).filter(note => note.kind !== kind), {
      kind, content, created_at: saved.created_at,
    }])
    setFeedback('reading.saved')
  }

  return (
    <section className={css.cardList} aria-label={t('reading.title')} aria-busy={busy}>
      <h4 className={css.cardTitle}>{t('reading.title')}</h4>
      <div className={css.cardActions}>
        {(['text', 'pdf', 'notes', 'claims'] as const).map(value => (
          <button key={value} type="button" className={css.btn} aria-pressed={mode === value} disabled={busy}
            onClick={() => open(value)}>{t(`reading.${value}`)}</button>
        ))}
      </div>
      {busy && <p role="status">{t('reading.loading')}</p>}
      {error && <p role="alert">{t(error)}</p>}
      {feedback && <p role="status">{t(feedback)}</p>}

      {mode === 'text' && fulltext && (
        <>
          {fulltext.sections.length > 0 && (
            <label>
              {t('reading.section')}
              <select className={css.formInput} value={section} disabled={busy} onChange={event => {
                const value = event.target.value
                run(async () => {
                  setFulltext(await loadReadingFulltext(fetcher, paperId, value))
                  setSection(value)
                })
              }}>
                <option value="">{t('reading.entire')}</option>
                {fulltext.sections.map(value => <option key={value} value={value}>{value}</option>)}
              </select>
            </label>
          )}
          {fulltext.text && !fulltext.section_missing
            ? <WorkbenchMarkdown t={t} text={fulltext.text} showRawToggle />
            : <p>{t('reading.noText')}</p>}
          {fulltext.truncated && <p className={css.meta}>{t('reading.truncated')}</p>}
        </>
      )}

      {mode === 'pdf' && pdf?.status === 'unavailable' && <p>{t('reading.noPdf')}</p>}
      {mode === 'pdf' && pdf?.status === 'ok' && (
        <>
          <div className={css.cardActions}>
            <button type="button" className={css.btn} disabled={busy || pdf.page <= 1}
              onClick={() => movePdf(pdf.page - 1)}>{t('reading.previous')}</button>
            <span>{t('reading.pdfPosition', { page: String(pdf.page), total: String(pdf.total_pages) })}</span>
            <button type="button" className={css.btn} disabled={busy || pdf.page >= pdf.pages}
              onClick={() => movePdf(pdf.page + 1)}>{t('reading.next')}</button>
          </div>
          {pdf.text ? <pre className={css.markdownRaw}>{pdf.text}</pre> : <p>{t('reading.noPageText')}</p>}
          {pdf.total_pages > pdf.pages && <p className={css.meta}>{t('reading.pdfLimit', { pages: String(pdf.pages) })}</p>}
          {pdf.truncated && <p className={css.meta}>{t('reading.truncated')}</p>}
        </>
      )}

      {mode === 'notes' && notesUnavailable && <p role="alert">{t('reading.notesUnavailable')}</p>}
      {mode === 'notes' && (notes !== null || notesUnavailable) && (
        <form className={css.cardList} onSubmit={event => { event.preventDefault(); run(save, 'reading.noteConflict') }}>
          <label>
            {t('reading.kind')}
            <select className={css.formInput} value={kind} disabled={busy} onChange={event => {
              setKind(event.target.value === 'deep-dive' ? 'deep-dive' : 'four-part')
            }}>
              <option value="four-part">{t('reading.fourPart')}</option>
              <option value="deep-dive">{t('reading.deepDive')}</option>
            </select>
          </label>
          {kind === 'four-part' && readingFields.map(field => (
            <label key={field}>
              {t(`reading.${field}`)}
              <textarea rows={2} maxLength={2200} className={css.textarea} disabled={busy}
                value={typeof fields[field] === 'string' ? fields[field] : ''}
                onChange={event => setFields(previous => ({ ...previous, [field]: event.target.value }))} />
            </label>
          ))}
          {kind === 'deep-dive' && (
            <>
              <label>{t('reading.deepDive')}
                <textarea rows={6} maxLength={12000} className={css.textarea} value={deepDive} disabled={busy}
                  onChange={event => setDeepDive(event.target.value)} />
              </label>
              {deepDive && <WorkbenchMarkdown t={t} text={deepDive} />}
            </>
          )}
          <div className={css.cardActions}>
            <button type="submit" className={css.btn} disabled={busy || (kind === 'deep-dive' && !deepDive.trim())}>
              {t('reading.save')}
            </button>
            <button type="button" className={css.btn} disabled={busy} onClick={() => run(readNotes)}>
              {t('reading.reloadNotes')}
            </button>
            {kind === 'four-part' && <button type="button" className={css.btn} disabled={busy} onClick={() => run(async () => {
              const draft = await generateReadingNote(fetcher, paperId)
              setFields(draft.content)
              setFeedback(draft.source === 'abstract' ? 'reading.draftAbstract' : 'reading.draftFulltext')
            }, 'reading.modelPaused')}>{t('reading.generate')}</button>}
          </div>
        </form>
      )}

      {mode === 'claims' && (
        <form className={css.cardList} onSubmit={event => {
          event.preventDefault()
          setResult(null)
          run(async () => setResult(await checkReadingClaim(fetcher, paperId, {
            claim, quotation, review_support: reviewSupport,
            ...(source === 'pdf' ? { page: pdf?.status === 'ok' ? pdf.page : 1 } : { section }),
          })), 'reading.modelPaused')
        }}>
          <label>{t('reading.claim')}
            <textarea required maxLength={2000} rows={2} className={css.textarea} value={claim} disabled={busy}
              onChange={event => setClaim(event.target.value)} />
          </label>
          <label>{t('reading.quotation')}
            <textarea required minLength={8} maxLength={800} rows={3} className={css.textarea} value={quotation}
              disabled={busy} onChange={event => setQuotation(event.target.value)} />
          </label>
          <label>{t('reading.source')}
            <select className={css.formInput} value={source} disabled={busy}
              onChange={event => setSource(event.target.value === 'pdf' ? 'pdf' : 'text')}>
              <option value="text">{section || t('reading.text')}</option>
              <option value="pdf">{t('reading.pdf')}{pdf?.status === 'ok' ? ` · ${String(pdf.page)}` : ''}</option>
            </select>
          </label>
          <label className={css.toggleRow}>
            <input type="checkbox" checked={reviewSupport} disabled={busy}
              onChange={event => setReviewSupport(event.target.checked)} />{t('reading.askModel')}
          </label>
          <button type="submit" className={css.btn} disabled={busy || !claim.trim() || quotation.trim().length < 8}>
            {t('reading.check')}
          </button>
          {result && <div role="status" className={css.card}>
            <p>{t(`reading.${result.location}`)} {t(`reading.${result.verdict}`)}</p>
            {result.quotation && <blockquote>{result.quotation}</blockquote>}
            {result.reason && <p>{result.reason}</p>}
            {result.evidence?.map(item => <blockquote key={`${String(item.quote_span[0])}-${item.quote}`}>{item.quote}</blockquote>)}
            {result.truncated && <p className={css.meta}>{t('reading.truncated')}</p>}
          </div>}
        </form>
      )}
    </section>
  )
}
