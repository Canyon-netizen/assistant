import { useCallback, useEffect, useRef, useState } from 'react'
import type { PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import { NexusApiError, type Fetcher } from '../api.ts'
import {
  collectProjectPaper, fetchProjectPaperShelf, searchProjectPapers,
  type CollectProjectPaperRequest, type ProjectPaperSearch, type ProjectPaperShelf,
} from '../project-papers-api.ts'
import { TabLoadNotice } from '../TabLoadNotice.tsx'
import type { OpenProjectReadingSession } from '../project-reading-session.ts'
import { PaperReadingPanel } from './PaperReadingPanel.tsx'
import { ProjectPaperExcerptsPanel } from './ProjectPaperExcerptsPanel.tsx'
import css from '../NexusWorkbenchPage.module.css'

interface Props extends PropsLocale<'nexus.workbench'> {
  readonly id: string
  readonly projectId: string
  readonly refreshVersion?: number | undefined
  readonly onOpenReadingSession?: OpenProjectReadingSession | undefined
  readonly fetcher: Fetcher
}

type LoadStatus = 'loading' | 'ready' | 'failed'
type SearchState =
  | { readonly state: 'idle' | 'loading' | 'failed' }
  | { readonly state: 'ready'; readonly result: ProjectPaperSearch }
type SaveState = 'idle' | 'saving' | 'saved' | 'conflict' | 'missing' | 'failed'

export function ProjectPaperShelfPanel({ id, projectId, refreshVersion, fetcher, onOpenReadingSession, t }: Props) {
  const [shelf, setShelf] = useState<ProjectPaperShelf | null>(null)
  const [shelfStatus, setShelfStatus] = useState<LoadStatus>('loading')
  const [query, setQuery] = useState('')
  const [search, setSearch] = useState<SearchState>({ state: 'idle' })
  const [save, setSave] = useState<SaveState>('idle')
  const [openPaper, setOpenPaper] = useState<string | null>(null)
  const [readingPaper, setReadingPaper] = useState<string | null>(null)
  const lifetime = useRef<AbortController | null>(null)
  const searchRequest = useRef<AbortController | null>(null)
  const saving = useRef(false)
  const lastRequest = useRef<CollectProjectPaperRequest | null>(null)

  const loadShelf = useCallback(async (signal: AbortSignal) => {
    setShelfStatus('loading')
    try {
      const data = await fetchProjectPaperShelf(projectId, fetcher, signal)
      if (signal.aborted) return
      setShelf(data)
      setShelfStatus('ready')
    } catch {
      if (!signal.aborted) setShelfStatus('failed')
    }
  }, [projectId, fetcher])

  useEffect(() => {
    const controller = new AbortController()
    lifetime.current = controller
    void loadShelf(controller.signal)
    return () => {
      controller.abort()
      searchRequest.current?.abort()
      lifetime.current = null
    }
  }, [loadShelf, refreshVersion])

  async function reloadShelf(): Promise<void> {
    if (lifetime.current) await loadShelf(lifetime.current.signal)
  }

  async function runSearch(term: string, offset = 0): Promise<void> {
    searchRequest.current?.abort()
    const controller = new AbortController()
    searchRequest.current = controller
    setSearch({ state: 'loading' })
    try {
      const result = await searchProjectPapers(projectId, term, offset, fetcher, controller.signal)
      if (!controller.signal.aborted) setSearch({ state: 'ready', result })
    } catch {
      if (!controller.signal.aborted) setSearch({ state: 'failed' })
    }
  }

  async function collect(paperId: string, action: CollectProjectPaperRequest['action']): Promise<void> {
    const signal = lifetime.current?.signal
    if (!signal || saving.current || shelfStatus !== 'ready' || shelf?.project_status !== 'active') return
    saving.current = true
    setSave('saving')
    try {
      const previous = lastRequest.current
      const body = previous?.paper_id === paperId && previous.action === action && previous.revision === shelf.revision
        ? previous
        : { request_id: crypto.randomUUID().replaceAll('-', ''), paper_id: paperId, revision: shelf.revision, action }
      lastRequest.current = body
      await collectProjectPaper(projectId, body, fetcher, signal)
      lastRequest.current = null
      if (!signal.aborted) setSave('saved')
    } catch (err) {
      if (signal.aborted) return
      if (err instanceof NexusApiError && err.status === 409) {
        setSave('conflict')
      } else if (err instanceof NexusApiError && err.status === 404) {
        setSave('missing')
      } else {
        setSave('failed')
      }
    } finally {
      if (!signal.aborted) await loadShelf(signal)
      saving.current = false
    }
  }

  const saved = shelf?.items.filter(item => item.state === 'active') ?? []
  const shelfItems = new Map(shelf?.items.map(item => [item.paper_id, item]))
  const results = search.state === 'ready' ? search.result : null
  const canCollect = shelfStatus === 'ready' && shelf?.project_status === 'active' && shelf.library_state === 'ok'
  const showSaveError = save === 'conflict' || save === 'missing' || save === 'failed'
  const nextOffset = results ? results.offset + results.limit : 0

  return (
    <section id={id} className={css.projectPaperShelf} aria-label={t('shelf.title')}>
      <h4 className={css.cardTitle}>{t('shelf.savedPapers')}</h4>
      <TabLoadNotice
        loading={shelfStatus === 'loading'}
        failed={shelfStatus === 'failed'}
        onRetry={reloadShelf}
        t={t}
      />
      {shelfStatus === 'ready' && shelf?.library_state === 'unavailable' && (
        <div className={css.cardActions}>
          <p className={css.meta} role="status">{t('shelf.libraryUnavailable')}</p>
          <button type="button" className={css.btn} onClick={() => { void reloadShelf() }}>
            {t('action.refresh')}
          </button>
        </div>
      )}
      {shelfStatus === 'ready' && saved.length === 0 && <p className={css.meta}>{t('shelf.empty')}</p>}
      {saved.length > 0 && (
        <ul className={css.projectPaperList}>
          {saved.map(item => {
            const canRead = shelf?.project_status === 'active' &&
              (item.paper_state === 'available' || item.paper_state === 'changed')
            const open = canRead && openPaper === item.paper_id
            const reading = readingPaper === item.paper_id
            return (
              <li key={item.paper_id}>
                <div className={css.projectPaperResult}>
                  <div className={css.cardMain}>
                    <div className={css.cardTitle}>{item.title || item.title_at_add}</div>
                    <div className={css.meta}>
                      {t(`shelf.reading.${item.reading_status}`)}
                      {item.paper_state !== 'available' && <> · {t(`shelf.source.${item.paper_state}`)}</>}
                    </div>
                  </div>
                  <div className={css.cardActions}>
                    {canRead && (
                      <button className={css.btn} type="button" aria-expanded={open}
                        aria-controls={open ? id + '-excerpts' : undefined}
                        onClick={() => setOpenPaper(open ? null : item.paper_id)}>
                        {t('excerpts.open')}
                      </button>
                    )}
                    <button className={css.btn} type="button" aria-expanded={reading}
                      aria-controls={reading ? id + '-reading' : undefined}
                      onClick={() => setReadingPaper(reading ? null : item.paper_id)}>
                      {t('reading.openProject')}
                    </button>
                  </div>
                </div>
                {item.note && <p className={css.excerpt}>{item.note}</p>}
                {reading && (
                  <PaperReadingPanel key={projectId} id={id + '-reading'} projectId={projectId}
                    paperId={item.paper_id} readOnly={shelf?.project_status !== 'active'}
                    onOpenReadingSession={onOpenReadingSession} fetcher={fetcher} t={t} />
                )}
                {open && (
                  <ProjectPaperExcerptsPanel id={id + '-excerpts'} projectId={projectId}
                    paperId={item.paper_id} fetcher={fetcher} t={t} />
                )}
              </li>
            )
          })}
        </ul>
      )}

      <form className={css.searchBar} onSubmit={(event) => {
        event.preventDefault()
        if (query.trim()) void runSearch(query.trim())
      }}>
        <input
          className={css.searchInput}
          type="search"
          aria-label={t('shelf.searchLabel')}
          placeholder={t('shelf.searchPlaceholder')}
          value={query}
          maxLength={200}
          onChange={event => setQuery(event.target.value)}
        />
        <button type="submit" className={css.btn} disabled={!query.trim()}>{t('shelf.search')}</button>
      </form>
      {search.state === 'loading' && <p className={css.meta} role="status">{t('shelf.searching')}</p>}
      {search.state === 'failed' && <p className={css.meta} role="alert">{t('shelf.searchFailed')}</p>}
      {showSaveError && <p className={css.meta} role="alert">{t(`shelf.save.${save}`)}</p>}
      {(save === 'saving' || save === 'saved') && <p className={css.meta} role="status">{t(`shelf.save.${save}`)}</p>}
      {results && results.papers.length === 0 && <p className={css.meta} role="status">{t('shelf.noMatches')}</p>}
      {results && results.papers.length > 0 && (
        <>
          <ul className={css.projectPaperList}>
            {results.papers.map(paper => {
              const existing = shelfItems.get(paper.id)
              const action = existing?.state === 'removed' ? 'restore' : 'add'
              return (
                <li key={paper.id} className={css.projectPaperResult}>
                  <span>{paper.title_zh || paper.title}</span>
                  {existing?.state === 'active'
                    ? <span className={css.meta}>{t('shelf.collected')}</span>
                    : (
                      <button
                        type="button"
                        className={css.btn}
                        disabled={!canCollect || save === 'saving'}
                        onClick={() => { void collect(paper.id, action) }}
                      >
                        {t(`shelf.${action}`)}
                      </button>
                    )}
                </li>
              )
            })}
          </ul>
          {(results.offset > 0 || nextOffset < results.total) && (
            <div className={css.cardActions}>
              <button type="button" className={css.btn} disabled={results.offset === 0}
                onClick={() => { void runSearch(results.query, Math.max(0, results.offset - results.limit)) }}>
                {t('shelf.previous')}
              </button>
              <button type="button" className={css.btn} disabled={nextOffset >= results.total || nextOffset > 100_000}
                onClick={() => { void runSearch(results.query, nextOffset) }}>
                {t('shelf.next')}
              </button>
            </div>
          )}
        </>
      )}
    </section>
  )
}
