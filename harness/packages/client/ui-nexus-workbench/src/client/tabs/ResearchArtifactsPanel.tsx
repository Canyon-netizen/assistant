import { useCallback, useEffect, useRef, useState } from 'react'
import clsx from 'clsx'
import type { PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import type { Fetcher } from '../api.ts'
import {
  artifactDownloadHref, artifactKey, fetchArtifactRun, fetchResearchArtifacts,
  type ArtifactProjectScope, type ArtifactRun, type ResearchArtifact, type ResearchArtifactPage,
} from '../research-artifacts-api.ts'
import css from '../NexusWorkbenchPage.module.css'

interface PanelProps extends PropsLocale<'nexus.workbench'> {
  readonly fetcher: Fetcher
  readonly project?: ArtifactProjectScope
}

interface CatalogState {
  readonly scope: string
  readonly fetcher: Fetcher
  readonly status: 'loading' | 'loaded' | 'failed'
  readonly page: ResearchArtifactPage | undefined
}

function acceptanceKey(accept: string | null | undefined, declared: boolean | undefined) {
  if (accept === 'passed') return 'artifacts.machinePass'
  if (accept === 'failed') return 'artifacts.machineFail'
  return declared ? 'artifacts.machineUnevaluated' : 'artifacts.machineUndeclared'
}

function OriginalRun({ runId, fetcher, t }: Omit<PanelProps, 'project'> & { readonly runId: string }) {
  const [run, setRun] = useState<ArtifactRun | null>()
  const [reload, setReload] = useState(0)

  useEffect(() => {
    const controller = new AbortController()
    void fetchArtifactRun(fetcher, runId, controller.signal).then(result => {
      if (!controller.signal.aborted) setRun(result)
    }).catch(() => {
      if (!controller.signal.aborted) setRun(null)
    })
    return () => controller.abort()
  }, [fetcher, runId, reload])

  if (run === undefined) return <p role="status">{t('artifacts.loadingRun')}</p>
  if (!run) return (
    <div className={css.detailDrawer}>
      <p role="alert">{t('artifacts.runUnavailable')}</p>
      <div className={css.cardActions}>
        <button type="button" className={css.btn} onClick={() => {
          setRun(undefined)
          setReload(value => value + 1)
        }}>{t('artifacts.retryRun')}</button>
      </div>
    </div>
  )
  return (
    <div className={css.detailDrawer}>
      <strong>{run.name}</strong>
      <span className={css.meta}>{run.run_id} · {t(`artifacts.run.${run.status}`)}</span>
      {run.steps.length > 0 && <ol className={css.fullAbstract}>
        {run.steps.map(step => (
          <li key={step.id}>
            <strong>{step.id}</strong> · {t(`artifacts.step.${step.status}`)} · {t(acceptanceKey(step.accept, step.accept_declared))}
          </li>
        ))}
      </ol>}
    </div>
  )
}

function ArtifactCard({ item, fetcher, t }: Omit<PanelProps, 'project'> & { readonly item: ResearchArtifact }) {
  const [runOpen, setRunOpen] = useState(false)
  const currentReview = item.review.state === 'recorded' && item.review.summary?.run_id === item.run_id
  const review = item.review.state === 'recorded'
    ? currentReview ? item.review.summary?.label : t('artifacts.reviewOther')
    : item.review.state === 'unavailable' ? item.review.reason || t('artifacts.reviewUnavailable') : t('artifacts.reviewMissing')
  const started = new Date(item.started_ts * 1000)
  return (
    <article className={clsx(css.card, css.researchArtifactCard)}>
      <div className={css.cardHeader}>
        <strong className={css.cardTitle}>{item.filename}</strong>
        <span className={css.meta}>{t(`artifacts.${item.kind}`)}</span>
      </div>
      <p className={css.meta}>
        {item.task_title || t('artifacts.noTask')} · {item.workflow}
        {Number.isFinite(started.getTime()) && <> · <time dateTime={started.toISOString()}>{started.toLocaleString()}</time></>}
      </p>
      <div className={css.badgeRow}>
        <span className={css.pill}>{t(`artifacts.run.${item.run_status}`)}</span>
        <span className={css.pill}>{t(`artifacts.step.${item.step_status}`)}</span>
        <span className={css.pill}>{t(acceptanceKey(item.accept, item.accept_declared))}</span>
        <span className={css.pill}>{t(`artifacts.file.${item.file.state}`)}</span>
      </div>
      {item.file.reason && <p className={css.meta}>{item.file.reason}</p>}
      {item.warning && <p className={css.meta}>{item.warning}</p>}
      <p className={css.meta}>{review}{currentReview && <> {t('artifacts.reviewHistorical')}</>}</p>
      <div className={css.cardActions}>
        <button type="button" className={css.btn} aria-expanded={runOpen} onClick={() => setRunOpen(open => !open)}>
          {t(runOpen ? 'artifacts.closeRun' : 'artifacts.viewRun')}
        </button>
        {item.file.state === 'available' && (
          <a className={css.btn} href={artifactDownloadHref(item.path)} download>{t('artifacts.download')}</a>
        )}
      </div>
      {runOpen && <OriginalRun runId={item.run_id} fetcher={fetcher} t={t} />}
    </article>
  )
}

export function ResearchArtifactsPanel({ fetcher, project, t }: PanelProps) {
  const [state, setState] = useState<CatalogState>()
  const request = useRef<AbortController | undefined>(undefined)
  const projectId = project?.id
  const revision = project?.revision
  const scope = JSON.stringify([projectId, revision])
  const current = state?.scope === scope && state.fetcher === fetcher ? state : undefined
  const loading = !current || current.status === 'loading'
  const page = current?.page

  const load = useCallback(async (previous?: ResearchArtifactPage) => {
    request.current?.abort()
    const controller = new AbortController()
    request.current = controller
    setState({ scope, fetcher, status: 'loading', page: previous })
    try {
      const result = await fetchResearchArtifacts(
        fetcher, projectId ? { id: projectId, revision: previous?.project?.revision } : undefined,
        previous?.next_cursor ?? null, controller.signal,
      )
      if (controller.signal.aborted) return
      const items = [...(previous?.items ?? []), ...result.items]
      if (new Set(items.map(artifactKey)).size !== items.length) throw new Error('Duplicate paged research artifacts')
      setState({ scope, fetcher, status: 'loaded', page: { ...result, items } })
    } catch {
      if (!controller.signal.aborted) setState({ scope, fetcher, status: 'failed', page: previous })
    } finally {
      if (request.current === controller) request.current = undefined
    }
  }, [fetcher, projectId, scope])

  useEffect(() => {
    void load()
    return () => request.current?.abort()
  }, [load])

  const heading = t(projectId ? 'artifacts.project' : 'artifacts.recent')
  return (
    <section className={css.card} aria-label={heading} aria-busy={loading}>
      <div className={css.cardHeader}>
        <h3 className={css.cardTitle}>{heading}</h3>
        <button type="button" className={css.btn} disabled={loading} onClick={() => { void load() }}>
          {t('artifacts.refresh')}
        </button>
      </div>
      {loading && <p role="status" className={css.meta}>{t('artifacts.loading')}</p>}
      {current?.status === 'failed' && <p role="alert">{t('artifacts.failed')}</p>}
      {page?.items.length === 0 && <p className={css.meta}>{t('artifacts.empty')}</p>}
      {page && page.items.length > 0 && (
        <>
          <p className={css.meta}>{t('artifacts.notice')}</p>
          <div className={css.cardList}>
            {page.items.map(item => <ArtifactCard key={artifactKey(item)} item={item} fetcher={fetcher} t={t} />)}
          </div>
        </>
      )}
      {page?.next_cursor && (
        <div className={css.cardActions}>
          <button type="button" className={css.btn} disabled={loading} onClick={() => { void load(page) }}>
            {t('artifacts.more')}
          </button>
        </div>
      )}
    </section>
  )
}
