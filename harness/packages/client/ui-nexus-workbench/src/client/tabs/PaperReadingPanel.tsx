import { useState } from 'react'
import type { PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import { WorkbenchMarkdown } from '../WorkbenchMarkdown.tsx'
import { NexusApiError, type Fetcher } from '../api.ts'
import type { OpenProjectReadingSession } from '../project-reading-session.ts'
import {
  checkReadingClaim, generateReadingNote, loadReadingFulltext, loadReadingNotes, loadReadingPdf,
  loadProjectReadingVersion, readingFields, saveProjectReadingNote, saveReadingNote, type ClaimResult,
  type FulltextView, type NoteKind, type PdfView, type ReadingNote, type ReadingSource,
} from '../reading-api.ts'
import css from '../NexusWorkbenchPage.module.css'

type ReaderMode = 'text' | 'pdf' | 'notes' | 'claims'
type Source = 'text' | 'pdf'
type ReadingKey = keyof typeof import('../reading-locales.ts').readingZh

interface Props extends PropsLocale<'nexus.workbench'> {
  readonly fetcher: Fetcher
  readonly paperId: string
  readonly projectId?: string
  readonly onOpenReadingSession?: OpenProjectReadingSession | undefined
  readonly readOnly?: boolean
  readonly id?: string
}

function pdfSource(view: PdfView | null): ReadingSource | undefined {
  if (view?.status === 'ok' && view.text.trim() && view.source_sha256) {
    return { kind: 'pdf', page: view.page, sha256: view.source_sha256 }
  }
}

export function PaperReadingPanel({ fetcher, paperId, projectId, onOpenReadingSession, readOnly, id, t }: Props) {
  const [mode, setMode] = useState<ReaderMode | null>(null)
  const [busy, setBusy] = useState(false)
  const [feedback, setFeedback] = useState<ReadingKey | null>(null)
  const [error, setError] = useState<ReadingKey | null>(null)
  const [fulltext, setFulltext] = useState<FulltextView | null>(null)
  const [section, setSection] = useState('')
  const [showAbstract, setShowAbstract] = useState(false)
  const [pdf, setPdf] = useState<PdfView | null>(null)
  const [notes, setNotes] = useState<readonly ReadingNote[] | null>(null)
  const [notesUnavailable, setNotesUnavailable] = useState(false)
  const [notesReadOnly, setNotesReadOnly] = useState(false)
  const [preview, setPreview] = useState<ReadingNote | null>(null)
  const [kind, setKind] = useState<NoteKind>('four-part')
  const [fields, setFields] = useState<Readonly<Record<string, unknown>>>({})
  const [deepDive, setDeepDive] = useState('')
  const [draftSources, setDraftSources] = useState<Record<NoteKind, ReadingSource | null>>({
    'four-part': null, 'deep-dive': null,
  })
  const [source, setSource] = useState<Source>('text')
  const [claim, setClaim] = useState('')
  const [quotation, setQuotation] = useState('')
  const [reviewSupport, setReviewSupport] = useState(false)
  const [result, setResult] = useState<ClaimResult | null>(null)

  const canEdit = !readOnly && !notesReadOnly
  const latest = notes?.find(note => note.kind === kind)
  const draftSource = draftSources[kind]
  const sectionMissing = fulltext?.section_missing === true
  const sectionView = mode === 'text' && section !== '' && !showAbstract
  const indexedSource = fulltext?.text_ref
  const sectionSource = sectionView && !sectionMissing && indexedSource?.kind === 'indexed' &&
    indexedSource.section === section ? indexedSource : undefined
  const abstractVisible = showAbstract || (!fulltext?.text && !sectionMissing && Boolean(fulltext?.abstract))

  function run(operation: () => Promise<void>, conflict?: ReadingKey): void {
    setBusy(true)
    setError(null)
    setFeedback(null)
    void operation().catch((failure: unknown) => {
      if (failure instanceof NexusApiError) {
        if (conflict && failure.status === 409) {
          setError(conflict)
          return
        }
        if (failure.status === 412) {
          setError('reading.sourceChanged')
          return
        }
      }
      setError('reading.failed')
    }).finally(() => setBusy(false))
  }

  async function readNotes(keepDrafts = false): Promise<void> {
    const response = await loadReadingNotes(fetcher, paperId, projectId)
    setNotesUnavailable(response.status === 'unavailable')
    if (response.status === 'unavailable') return
    setNotes(response.notes)
    setNotesReadOnly(response.read_only === true)
    const overview = response.notes.find(note => note.kind === 'four-part')
    const detailed = response.notes.find(note => note.kind === 'deep-dive')
    if (keepDrafts) {
      setPreview((kind === 'four-part' ? overview : detailed) ?? null)
      return
    }
    setFields(overview?.content_json ?? {})
    setDeepDive(detailed?.content ?? '')
    setDraftSources({ 'four-part': overview?.source ?? null, 'deep-dive': detailed?.source ?? null })
  }

  function chooseSource(ref: ReadingSource): void {
    run(async () => {
      if (notes === null) await readNotes()
      setDraftSources(previous => ({ ...previous, [kind]: ref }))
      setMode('notes')
    })
  }

  function sourceLabel(ref: ReadingSource): string {
    if (ref.kind === 'abstract') return t('reading.abstract')
    if (ref.kind === 'pdf') return t('reading.sourcePdfPage', { page: String(ref.page) })
    return ref.section || t('reading.text')
  }

  function openSavedSource(ref: ReadingSource): void {
    run(async () => {
      if (ref.kind === 'pdf') {
        const view = await loadReadingPdf(fetcher, paperId, ref.page, projectId)
        if (pdfSource(view)?.sha256 !== ref.sha256) {
          setError('reading.sourceChanged')
          return
        }
        setPdf(view)
        setMode('pdf')
        return
      }
      const selectedSection = ref.kind === 'indexed' ? ref.section ?? '' : ''
      const view = await loadReadingFulltext(fetcher, paperId, selectedSection, projectId)
      const current = ref.kind === 'abstract' ? view.abstract_ref : view.text_ref
      if (current?.sha256 !== ref.sha256) {
        setError('reading.sourceChanged')
        return
      }
      setFulltext(view)
      setSection(selectedSection)
      setShowAbstract(ref.kind === 'abstract')
      setMode('text')
    })
  }

  function showVersion(version: number): void {
    if (projectId === undefined) return
    run(async () => setPreview(await loadProjectReadingVersion(fetcher, paperId, projectId, kind, version)))
  }

  function open(value: ReaderMode): void {
    setMode(value)
    setError(null)
    setFeedback(null)
    if (value === 'text' && !fulltext) {
      run(async () => setFulltext(await loadReadingFulltext(fetcher, paperId, section, projectId)))
    }
    if (value === 'pdf' && !pdf) run(async () => setPdf(await loadReadingPdf(fetcher, paperId, 1, projectId)))
    if (value === 'notes' && (!notes || notesUnavailable)) run(() => readNotes())
  }

  function readSection(value: string): void {
    run(async () => {
      setFulltext(await loadReadingFulltext(fetcher, paperId, value, projectId, true))
      setShowAbstract(false)
      setSection(value)
    })
  }

  function openAgent(): void {
    if (projectId === undefined || !onOpenReadingSession || (sectionView && !sectionSource)) return
    const identity = { project: JSON.stringify(projectId), paper: JSON.stringify(paperId) }
    const prompt = sectionSource
      ? t('reading.agentSectionPrompt', { ...identity, section: JSON.stringify(sectionSource.section) })
      : t('reading.agentPrompt', identity)
    run(async () => {
      try {
        await onOpenReadingSession({
          fetcher, projectId, paperId, prompt, ...(sectionSource ? { source: sectionSource } : {}),
        })
      } catch (failure) {
        if (!sectionSource || !(failure instanceof NexusApiError) || failure.code !== 'reading-section-changed') {
          throw failure
        }
        const refreshed = await loadReadingFulltext(fetcher, paperId, section, projectId, true)
        setFulltext(refreshed)
        if (!refreshed.section_missing) setFeedback('reading.sectionChanged')
      }
    })
  }

  function movePdf(page: number): void {
    run(async () => setPdf(await loadReadingPdf(fetcher, paperId, page, projectId)))
  }

  async function save(): Promise<void> {
    const content = kind === 'four-part'
      ? JSON.stringify({ ...Object.fromEntries(readingFields.map(field => [field, ''])), ...fields })
      : deepDive
    const saved = projectId === undefined
      ? { kind, content, ...await saveReadingNote(fetcher, paperId, kind, content, latest?.created_at ?? null) }
      : await saveProjectReadingNote(fetcher, paperId, projectId, {
        kind, content, base_version: latest?.version ?? null, source: draftSource ?? null,
      })
    setNotes(previous => [...(previous ?? []).filter(note => note.kind !== kind), saved])
    setFeedback('reading.saved')
  }

  return (
    <section id={id} className={css.cardList} aria-label={t('reading.title')} aria-busy={busy}>
      <h4 className={css.cardTitle}>{t('reading.title')}</h4>
      <div className={css.cardActions}>
        {(['text', 'pdf', 'notes', 'claims'] as const).map(value => (
          <button key={value} type="button" className={css.btn} aria-pressed={mode === value} disabled={busy}
            onClick={() => open(value)}>{t(`reading.${value}`)}</button>
        ))}
        {projectId !== undefined && !readOnly && onOpenReadingSession && (
          <button type="button" className={css.btn} disabled={busy || (sectionView && !sectionSource)}
            onClick={openAgent}>{t(sectionView ? 'reading.agentSection' : 'reading.agent')}</button>
        )}
      </div>
      {busy && <p role="status">{t('reading.loading')}</p>}
      {error && <p role="alert">{t(error)}</p>}
      {feedback && <p role="status">{t(feedback)}</p>}

      {mode === 'text' && fulltext && (
        <>
          {fulltext.sections.length > 0 && (
            <label>
              {t('reading.section')}
              <select className={css.formInput} value={section} disabled={busy} aria-label={t('reading.section')}
                onChange={event => readSection(event.target.value)}>
                <option value="">{t('reading.entire')}</option>
                {sectionMissing && section && !fulltext.sections.includes(section) &&
                  <option value={section} disabled>{section}</option>}
                {fulltext.sections.map(value => <option key={value} value={value}>{value}</option>)}
              </select>
            </label>
          )}
          {sectionMissing && section ? (
            <>
              <p role="status">{t('reading.sectionMissing')}</p>
              <button type="button" className={css.btn} disabled={busy}
                onClick={() => readSection('')}>{t('reading.readEntire')}</button>
            </>
          ) : (!fulltext.text || sectionMissing) && <p>{t('reading.noText')}</p>}
          {abstractVisible && fulltext.abstract && (
            <>
              <p className={css.meta}>{t('reading.abstractOnly')}</p>
              <WorkbenchMarkdown t={t} text={fulltext.abstract} showRawToggle />
            </>
          )}
          {!abstractVisible && fulltext.text && !sectionMissing &&
            <WorkbenchMarkdown t={t} text={fulltext.text} showRawToggle />}
          {showAbstract && fulltext.status === 'ok' && (
            <button className={css.btn} type="button" disabled={busy}
              onClick={() => setShowAbstract(false)}>{t('reading.text')}</button>
          )}
          {!abstractVisible && !sectionMissing && fulltext.truncated && <p className={css.meta}>{t('reading.truncated')}</p>}
          {canEdit && (abstractVisible ? fulltext.abstract_ref : fulltext.text_ref) && (
            <button className={css.btn} type="button" disabled={busy} onClick={() => {
              const ref = abstractVisible ? fulltext.abstract_ref : fulltext.text_ref
              if (ref) chooseSource(ref)
            }}>{t('reading.useSource')}</button>
          )}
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
          {projectId !== undefined && canEdit && pdfSource(pdf) && (
            <button className={css.btn} type="button" disabled={busy} onClick={() => {
              const ref = pdfSource(pdf)
              if (ref) chooseSource(ref)
            }}>{t('reading.useSource')}</button>
          )}
          {pdf.total_pages > pdf.pages && <p className={css.meta}>{t('reading.pdfLimit', { pages: String(pdf.pages) })}</p>}
          {pdf.truncated && <p className={css.meta}>{t('reading.truncated')}</p>}
        </>
      )}

      {mode === 'notes' && notesUnavailable && <p role="alert">{t('reading.notesUnavailable')}</p>}
      {mode === 'notes' && (notes !== null || notesUnavailable) && (
        <form className={css.cardList} onSubmit={event => {
          event.preventDefault()
          if (canEdit && !notesUnavailable) {
            run(save, projectId === undefined ? 'reading.noteConflict' : 'reading.projectNoteConflict')
          }
        }}>
          <label>
            {t('reading.kind')}
            <select className={css.formInput} value={kind} disabled={busy} onChange={event => {
              setKind(event.target.value === 'deep-dive' ? 'deep-dive' : 'four-part')
              setPreview(null)
            }}>
              <option value="four-part">{t('reading.fourPart')}</option>
              <option value="deep-dive">{t('reading.deepDive')}</option>
            </select>
          </label>
          {kind === 'four-part' && readingFields.map(field => (
            <label key={field}>
              {t(`reading.${field}`)}
              <textarea rows={2} maxLength={2200} className={css.textarea} disabled={busy || !canEdit}
                value={typeof fields[field] === 'string' ? fields[field] : ''}
                onChange={event => setFields(previous => ({ ...previous, [field]: event.target.value }))} />
            </label>
          ))}
          {kind === 'deep-dive' && (
            <>
              <label>{t('reading.deepDive')}
                <textarea rows={6} maxLength={12000} className={css.textarea} value={deepDive} disabled={busy || !canEdit}
                  onChange={event => setDeepDive(event.target.value)} />
              </label>
              {deepDive && <WorkbenchMarkdown t={t} text={deepDive} />}
            </>
          )}
          {draftSource && (
            <div className={css.cardActions}>
              <button type="button" className={css.btn} disabled={busy}
                onClick={() => openSavedSource(draftSource)}>
                {t('reading.openSource', { source: sourceLabel(draftSource) })}
              </button>
              {canEdit && <button type="button" className={css.btn} disabled={busy}
                onClick={() => setDraftSources(previous => ({ ...previous, [kind]: null }))}>
                {t('reading.detachSource')}
              </button>}
            </div>
          )}
          <div className={css.cardActions}>
            {canEdit && (
              <button type="submit" className={css.btn}
                disabled={busy || notesUnavailable || (kind === 'deep-dive' && !deepDive.trim())}>
                {t('reading.save')}
              </button>
            )}
            <button type="button" className={css.btn} disabled={busy}
              onClick={() => run(() => readNotes(projectId !== undefined && notes !== null))}>
              {t(projectId === undefined || notes === null ? 'reading.reloadNotes' : 'reading.reloadKeepDraft')}
            </button>
            {canEdit && kind === 'four-part' && (
              <button type="button" className={css.btn} disabled={busy} onClick={() => run(async () => {
                const draft = await generateReadingNote(fetcher, paperId, projectId)
                setFields(draft.content)
                setDraftSources(previous => ({ ...previous, 'four-part': draft.source_ref ?? null }))
                setFeedback(draft.source === 'abstract' ? 'reading.draftAbstract' : 'reading.draftFulltext')
              }, 'reading.modelPaused')}>{t('reading.generate')}</button>
            )}
            {latest?.version !== undefined && !preview && (
              <button type="button" className={css.btn} disabled={busy} onClick={() => setPreview(latest)}>
                {t('reading.savedVersions')}
              </button>
            )}
          </div>
          {preview?.version !== undefined && (
            <section className={css.cardList} aria-label={t('reading.savedVersions')}>
              <div className={css.cardActions}>
                <strong>{t('reading.version', { version: String(preview.version) })}</strong>
                <button type="button" className={css.btn} disabled={busy || preview.version <= 1}
                  onClick={() => showVersion((preview.version ?? 1) - 1)}>
                  {t('reading.olderVersion')}
                </button>
                <button type="button" className={css.btn} disabled={busy || preview.version >= (latest?.version ?? 0)}
                  onClick={() => showVersion((preview.version ?? 0) + 1)}>
                  {t('reading.newerVersion')}
                </button>
                <button type="button" className={css.btn} disabled={busy} onClick={() => setPreview(null)}>
                  {t('reading.closeVersions')}
                </button>
              </div>
              {preview.source && <button type="button" className={css.btn} disabled={busy}
                onClick={() => { if (preview.source) openSavedSource(preview.source) }}>
                {t('reading.openSource', { source: sourceLabel(preview.source) })}
              </button>}
              {preview.kind === 'four-part'
                ? readingFields.map(field => (
                  <div key={field}>
                    <strong>{t(`reading.${field}`)}</strong>
                    <p>{String(preview.content_json?.[field] ?? '')}</p>
                  </div>
                ))
                : <WorkbenchMarkdown t={t} text={preview.content} />}
            </section>
          )}
        </form>
      )}

      {mode === 'claims' && (
        <form className={css.cardList} onSubmit={event => {
          event.preventDefault()
          setResult(null)
          run(async () => setResult(await checkReadingClaim(fetcher, paperId, {
            claim, quotation, review_support: reviewSupport,
            ...(source === 'pdf' ? { page: pdf?.status === 'ok' ? pdf.page : 1 } : { section }),
          }, projectId)), 'reading.modelPaused')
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
