import { useEffect, useState, type FormEvent } from 'react'
import type { PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import type { Fetcher } from './api.ts'
import {
  checkNexusUpdate,
  confirmNexusIssue,
  fetchNexusVersion,
  previewNexusIssue,
  type IssueDelivery,
  type IssueDraft,
  type IssuePreview,
  type NexusUpdateInfo,
  type NexusVersionInfo,
} from './support-api.ts'
import css from './NexusWorkbenchPage.module.css'
import support from './SupportPanel.module.css'

interface Props extends PropsLocale<'nexus.workbench'> {
  readonly fetcher: Fetcher
  readonly open: boolean
}

const categories = ['bug', 'feature', 'ux', 'question'] as const
const emptyDraft: IssueDraft = { title: '', description: '', category: 'bug', include_diagnostics: false }

function httpsLink(url: string | null | undefined, githubOnly = false): string | undefined {
  if (!url) return undefined
  try {
    const parsed = new URL(url)
    if (parsed.protocol === 'https:' && (!githubOnly || parsed.hostname === 'github.com')) {
      return parsed.href
    }
  } catch {
    return undefined
  }
  return undefined
}

function UpdateCard({ fetcher, t, open }: Props) {
  const [version, setVersion] = useState<NexusVersionInfo>()
  const [versionFailed, setVersionFailed] = useState(false)
  const [result, setResult] = useState<NexusUpdateInfo>()
  const [checking, setChecking] = useState(false)
  const [checkFailed, setCheckFailed] = useState(false)

  useEffect(() => {
    if (!open) return
    let active = true
    void fetchNexusVersion(fetcher).then(current => {
      if (active) {
        setVersion(current)
        setVersionFailed(false)
      }
    }, () => {
      if (active) setVersionFailed(true)
    })
    return () => { active = false }
  }, [fetcher, open])

  async function check(): Promise<void> {
    setChecking(true)
    setResult(undefined)
    setCheckFailed(false)
    try {
      const current = await checkNexusUpdate(fetcher)
      setResult(current)
      setCheckFailed(Boolean(current.error))
    } catch {
      setCheckFailed(true)
    } finally {
      setChecking(false)
    }
  }

  const latest = result?.has_update ? result.latest : undefined
  const releaseUrl = latest && httpsLink(result?.download_url)
  const unconfigured = result?.check_url_configured === false || version?.check_url_configured === false
  return (
    <section className={css.card}>
      <div className={css.cardHeader}>
        <h2 className={css.cardTitle}>{t('support.update')}</h2>
        <button type="button" className={css.btn} disabled={checking || unconfigured} onClick={() => { void check() }}>
          {checking ? t('support.checking') : t('support.check')}
        </button>
      </div>
      {(result?.current || version?.version) && <span className={css.meta}>{t('support.version', { version: result?.current || version?.version || '' })}</span>}
      {versionFailed && !result && <p role="status" className={css.meta}>{t('support.versionError')}</p>}
      {checkFailed && <p role="alert" className={css.meta}>{t('support.checkError')}</p>}
      {unconfigured && <p role="status" className={css.meta}>{t('support.unconfigured')}</p>}
      {result && !checkFailed && !unconfigured && (
        <div className={css.cardActions} role="status">
          <span>{latest ? t('support.available', { version: latest }) : t('support.current')}</span>
          {releaseUrl && <a href={releaseUrl} target="_blank" rel="noreferrer">{t('support.releaseNotes')}</a>}
        </div>
      )}
    </section>
  )
}

function FeedbackCard({ fetcher, t }: Pick<Props, 'fetcher' | 't'>) {
  const [draft, setDraft] = useState<IssueDraft>(emptyDraft)
  const [preview, setPreview] = useState<IssuePreview>()
  const [delivery, setDelivery] = useState<IssueDelivery>()
  const [working, setWorking] = useState(false)
  const [error, setError] = useState<'preview' | 'confirm'>()

  async function prepare(event: FormEvent<HTMLFormElement>): Promise<void> {
    event.preventDefault()
    setError(undefined)
    setWorking(true)
    try {
      setPreview(await previewNexusIssue(fetcher, draft))
    } catch {
      setError('preview')
    } finally {
      setWorking(false)
    }
  }

  async function confirm(reviewId: string): Promise<void> {
    setError(undefined)
    setWorking(true)
    try {
      setDelivery(await confirmNexusIssue(fetcher, reviewId))
      setPreview(undefined)
      setDraft(emptyDraft)
    } catch {
      setError('confirm')
    } finally {
      setWorking(false)
    }
  }

  const issueUrl = httpsLink(delivery?.issue_url, true)
  const draftUrl = !delivery?.submission_uncertain && httpsLink(delivery?.fallback_url, true)
  let deliveryStatus: 'support.created' | 'support.uncertain' | 'support.fallback' = 'support.fallback'
  if (delivery?.status === 'created') deliveryStatus = 'support.created'
  else if (delivery?.submission_uncertain) deliveryStatus = 'support.uncertain'

  return (
    <section className={css.card} aria-busy={working}>
      <h2 className={css.cardTitle}>{t('support.feedback')}</h2>
      {delivery ? (
        <>
          <p role="status" className={css.meta}>{t(deliveryStatus)}</p>
          <div className={css.cardActions}>
            {delivery.status === 'created' && issueUrl && <a href={issueUrl} target="_blank" rel="noreferrer">{t('support.openIssue')}</a>}
            {delivery.status === 'fallback' && draftUrl && <a href={draftUrl} target="_blank" rel="noreferrer">{t('support.openDraft')}</a>}
            <button type="button" className={css.btn} onClick={() => setDelivery(undefined)}>{t('support.newIssue')}</button>
          </div>
        </>
      ) : preview ? (
        <>
          <p className={css.meta}>{t('support.reviewDestination', { repo: preview.repo })}</p>
          <strong>{preview.title}</strong>
          <pre className={support.preview} tabIndex={0}>{preview.body}</pre>
          <div className={css.cardActions}>
            <button type="button" className={css.btn} disabled={working} onClick={() => { setPreview(undefined); setError(undefined) }}>{t('support.edit')}</button>
            <button type="button" className={css.btnPrimary} disabled={working} onClick={() => { void confirm(preview.review_id) }}>
              {working ? t('support.confirming') : t('support.confirm')}
            </button>
          </div>
        </>
      ) : (
        <form className={css.cardList} onSubmit={event => { void prepare(event) }}>
          <label>
            {t('support.issueCategory')}
            <select className={css.formInput} value={draft.category} disabled={working} onChange={event => {
              const category = categories.find(value => value === event.target.value)
              if (category) setDraft(current => ({ ...current, category }))
            }}>
              {categories.map(category => <option key={category} value={category}>{t(`support.category.${category}`)}</option>)}
            </select>
          </label>
          <label>
            {t('support.issueTitle')}
            <input className={css.formInput} required minLength={2} maxLength={160} value={draft.title} disabled={working}
              onChange={event => setDraft(current => ({ ...current, title: event.target.value }))} />
          </label>
          <label>
            {t('support.issueDescription')}
            <textarea className={css.textarea} required minLength={4} maxLength={8000} rows={4} value={draft.description} disabled={working}
              onChange={event => setDraft(current => ({ ...current, description: event.target.value }))} />
          </label>
          <label className={css.cardActions}>
            <input type="checkbox" checked={draft.include_diagnostics} disabled={working}
              onChange={event => setDraft(current => ({ ...current, include_diagnostics: event.target.checked }))} />
            {t('support.includeDiagnostics')}
          </label>
          <div className={css.cardActions}>
            <button type="submit" className={css.btnPrimary} disabled={working || draft.title.trim().length < 2 || draft.description.trim().length < 4}>
              {working ? t('support.previewing') : t('support.preview')}
            </button>
          </div>
        </form>
      )}
      {error && <p role="alert" className={css.meta}>{t(error === 'preview' ? 'support.previewError' : 'support.confirmError')}</p>}
    </section>
  )
}

/** Render the installed version, update check and explicit issue review. */
export function SupportPanel({ fetcher, t, open }: Props) {
  return (
    <div className={css.cardList}>
      <UpdateCard fetcher={fetcher} t={t} open={open} />
      <FeedbackCard fetcher={fetcher} t={t} />
    </div>
  )
}
