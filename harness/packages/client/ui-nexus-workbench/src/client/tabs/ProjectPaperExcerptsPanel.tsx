import { useEffect, useState } from 'react'
import type { PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import { NexusApiError, type Fetcher } from '../api.ts'
import { fetchProjectPaperExcerpts, type ProjectPaperExcerpts } from '../project-papers-api.ts'
import css from '../NexusWorkbenchPage.module.css'

interface Props extends PropsLocale<'nexus.workbench'> {
  readonly id: string
  readonly projectId: string
  readonly paperId: string
  readonly fetcher: Fetcher
}

type ExcerptsState =
  | { readonly state: 'loading' | 'stale' | 'failed' }
  | { readonly state: 'ready'; readonly page: ProjectPaperExcerpts }

export function ProjectPaperExcerptsPanel({ id, projectId, paperId, fetcher, t }: Props) {
  const [input, setInput] = useState('')
  const [request, setRequest] = useState({ query: '', offset: 0 })
  const [result, setResult] = useState<ExcerptsState>({ state: 'loading' })

  useEffect(() => {
    const controller = new AbortController()
    void fetchProjectPaperExcerpts(projectId, paperId, request.query, request.offset, fetcher, controller.signal)
      .then(page => {
        if (!controller.signal.aborted) setResult({ state: 'ready', page })
      })
      .catch(err => {
        if (controller.signal.aborted) return
        const stale = err instanceof NexusApiError && (err.status === 409 || err.status === 404)
        setResult({ state: stale ? 'stale' : 'failed' })
      })
    return () => { controller.abort() }
  }, [projectId, paperId, fetcher, request])

  function load(query: string, offset: number): void {
    setResult({ state: 'loading' })
    setRequest({ query, offset })
  }

  const page = result.state === 'ready' ? result.page : null
  const nextOffset = page ? page.offset + page.limit : 0

  return (
    <section id={id} className={css.projectPaperEvidence} aria-label={t('excerpts.title')}>
      <h5 className={css.cardTitle}>{t('excerpts.title')}</h5>
      <form className={css.searchBar} onSubmit={event => {
        event.preventDefault()
        load(input.trim(), 0)
      }}>
        <input
          className={css.searchInput}
          type="search"
          aria-label={t('excerpts.filter')}
          placeholder={t('excerpts.filter')}
          maxLength={160}
          value={input}
          onChange={event => setInput(event.target.value)}
        />
        <button className={css.btn} type="submit">{t('shelf.search')}</button>
      </form>
      {result.state === 'loading' && <p className={css.meta} role="status">{t('tabLoad.loading')}</p>}
      {result.state === 'stale' && <p className={css.meta} role="alert">{t('excerpts.stale')}</p>}
      {result.state === 'failed' && (
        <div className={css.cardActions}>
          <p className={css.meta} role="alert">{t('excerpts.failed')}</p>
          <button className={css.btn} type="button" onClick={() => load(request.query, request.offset)}>
            {t('action.refresh')}
          </button>
        </div>
      )}
      {page && page.state !== 'available' && <p className={css.meta} role="status">{t(`excerpts.${page.state}`)}</p>}
      {page && page.items.length > 0 && (
        <ul className={css.projectPaperList}>
          {page.items.map(item => (
            <li key={`${String(item.selection.chunk_id)}-${String(item.selection.start)}`}>
              {item.section && <h6 className={css.cardTitle}>{item.section}</h6>}
              <p className={css.meta}>
                {t('excerpts.position', {
                  chunk: item.selection.chunk_id,
                  start: item.selection.start + 1,
                  end: item.selection.end,
                })}
                {item.windowed && <> · {t('excerpts.partial')}</>}
              </p>
              <pre className={css.projectPaperQuote}>{item.text}</pre>
            </li>
          ))}
        </ul>
      )}
      {page && (page.offset > 0 || nextOffset < page.total) && (
        <div className={css.cardActions}>
          <button className={css.btn} type="button" disabled={page.offset === 0}
            onClick={() => load(page.query, Math.max(0, page.offset - page.limit))}>
            {t('shelf.previous')}
          </button>
          <button className={css.btn} type="button" disabled={nextOffset >= page.total || nextOffset > 200_000}
            onClick={() => load(page.query, nextOffset)}>
            {t('shelf.next')}
          </button>
        </div>
      )}
    </section>
  )
}
