import { useEffect, useRef, useState } from 'react'
import clsx from 'clsx'
import type { PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import { NexusApiError, type Fetcher } from './api.ts'
import {
  clearReviewPreparation, emptyReviewDraft, fetchReviewHistory, fetchReviewRuns, fetchReviewTask, prepareReview,
  resolveReviewSubmission, reviewDecisions, reviewDownloadUrl,
  type ReviewDraft, type ReviewEvidence, type ReviewHistory, type ReviewRunPage, type ReviewSubmission, type ReviewTask,
} from './task-review-api.ts'
import css from './NexusWorkbenchPage.module.css'

type Labels = PropsLocale<'nexus.workbench'>

interface Props extends Labels {
  readonly taskId: string
  readonly fetcher: Fetcher
  readonly draft: ReviewDraft
  readonly onChange: (patch: Partial<ReviewDraft>) => void
  readonly onClose: () => void
  readonly onSaved: () => void
  readonly onBusy: (busy: boolean) => void
}

function domainMessage(error: unknown): string | undefined {
  if (error instanceof NexusApiError && (error.status === 409 || error.status === 422)
    && !error.code.startsWith('invalid-') && error.message !== 'HTTP ' + String(error.status)) {
    return error.message
  }
  return undefined
}

function EvidenceName({ item, t }: Labels & { readonly item: ReviewEvidence }) {
  const name = typeof item.path === 'string' ? item.path.split(/[\\/]/).at(-1) : undefined
  return <>{item.step_id} · {t(`review.${item.kind}`)}{name && <> · {name}</>}</>
}

function EvidenceIdentity({ item }: { readonly item: ReviewEvidence }) {
  return item.sha256 && <p className={css.fullAbstract}><code>SHA-256 {item.sha256}</code></p>
}

function Warnings({ warnings, t }: Labels & { readonly warnings: readonly string[] }) {
  if (warnings.length === 0) return null
  return <div className={css.detailDrawer}>
    <strong>{t('review.warnings')}</strong>
    <ul>{warnings.map((warning, index) => <li key={index}>{warning}</li>)}</ul>
  </div>
}

function History({ history, t }: Labels & { readonly history: ReviewHistory }) {
  if (!history.reviews.length) return <p className={css.meta}>{t('review.emptyHistory')}</p>
  const current = history.current
  return <>
    {history.total > history.reviews.length && <p className={css.meta}>{t('review.historyCount', {
      shown: String(history.reviews.length), total: String(history.total),
    })}</p>}
    {history.reviews.map((receipt, index) => <details key={receipt.request_id} className={css.card} open={index === 0 || undefined}>
      <summary>
        {t(`review.decision.${receipt.decision}`)} · <time>{new Date(receipt.created_at * 1000).toLocaleString()}</time>
      </summary>
      <div className={css.detailDrawer}>
        <span>{receipt.run.name} · {t(`review.status.${receipt.run.status}`)}</span>
        <code>{receipt.run.run_id}</code>
        <p className={css.fullAbstract}>{receipt.criteria}</p>
        <p className={css.fullAbstract}>{receipt.notes}</p>
        {receipt.complete_task && <span className={css.meta}>{t('review.completed')}</span>}
        <Warnings warnings={receipt.warnings} t={t} />
        {receipt.evidence.length > 0 && <ul>
          {receipt.evidence.map(item => <li key={item.key}>
            <EvidenceName item={item} t={t} />
            <EvidenceIdentity item={item} />
          </li>)}
        </ul>}
        {index === 0 && current && <div className={css.detailDrawer}>
          {current.newer_run && <span>{t('review.newerRun')}</span>}
          {current.run_state !== 'unchanged' && <span>{t('review.runChanged', {
            state: t(`review.state.${current.run_state}`),
          })}</span>}
          {current.task_state !== 'unchanged' && <span>{t('review.taskChanged', {
            state: t(`review.state.${current.task_state}`),
          })}</span>}
          {current.evidence.length > 0 && <div>
            <strong>{t('review.currentEvidence')}</strong>
            <ul>{current.evidence.map(item => <li key={item.key}>{item.key} · {t(`review.state.${item.state}`)}</li>)}</ul>
          </div>}
        </div>}
        <code className={css.meta}>{receipt.request_id}</code>
      </div>
    </details>)}
  </>
}

export function TaskReviewPanel({ taskId, fetcher, draft, onChange, onClose, onSaved, onBusy, t }: Props) {
  const heading = useRef<HTMLHeadingElement>(null)
  const preparationRequest = useRef<AbortController>(null)
  const submitting = useRef(false)
  const [task, setTask] = useState<ReviewTask>()
  const [runPage, setRunPage] = useState<ReviewRunPage>()
  const [loadingRuns, setLoadingRuns] = useState(true)
  const [sourceError, setSourceError] = useState(false)
  const [offset, setOffset] = useState(0)
  const [sourceRevision, setSourceRevision] = useState(0)
  const [history, setHistory] = useState<ReviewHistory>()
  const [historyError, setHistoryError] = useState(false)
  const [historyRevision, setHistoryRevision] = useState(0)
  const [checking, setChecking] = useState(false)
  const [saving, setSaving] = useState(false)
  const [saved, setSaved] = useState(false)
  const [message, setMessage] = useState<string>()

  useEffect(() => {
    heading.current?.focus()
    return () => preparationRequest.current?.abort()
  }, [])

  useEffect(() => {
    const request = new AbortController()
    void Promise.all([
      fetchReviewTask(fetcher, taskId, request.signal),
      fetchReviewRuns(fetcher, taskId, offset, request.signal),
    ]).then(([nextTask, page]) => {
      if (request.signal.aborted) return
      setTask(nextTask)
      setRunPage(current => {
        if (offset === 0 || !current) return page
        const known = new Set(current.runs.map(run => run.run_id))
        return { runs: [...current.runs, ...page.runs.filter(run => !known.has(run.run_id))], nextOffset: page.nextOffset }
      })
      setLoadingRuns(false)
    }).catch(() => {
      if (request.signal.aborted) return
      setSourceError(true)
      setLoadingRuns(false)
    })
    return () => request.abort()
  }, [fetcher, taskId, offset, sourceRevision])

  useEffect(() => {
    const request = new AbortController()
    void fetchReviewHistory(fetcher, taskId, request.signal).then(result => {
      if (!request.signal.aborted) setHistory(result)
    }).catch(() => {
      if (!request.signal.aborted) setHistoryError(true)
    })
    return () => request.abort()
  }, [fetcher, taskId, historyRevision])

  const criteria = (task?.plan_context?.step.acceptance ?? draft.criteria).trim()
  const prepared = draft.prepared?.criteria === criteria ? draft.prepared : undefined
  const accepted = draft.decision === 'accepted'
  const missingEvidence = accepted && draft.evidenceKeys.length === 0
  const missingAcknowledgement = accepted && Boolean(prepared?.warnings.length) && !draft.acknowledgeLimits
  const loadedRuns = runPage?.runs ?? []
  const visibleRuns = prepared && !loadedRuns.some(run => run.run_id === prepared.run.run_id)
    ? [...loadedRuns, prepared.run] : loadedRuns
  const available = !sourceError && !loadingRuns && visibleRuns.some(run => run.run_id === draft.runId)
  const canPrepare = available && criteria.length > 0
  const canSave = available && prepared && draft.decision && draft.notes.trim() && !missingEvidence && !missingAcknowledgement

  async function prepare(): Promise<void> {
    if (!canPrepare || preparationRequest.current || draft.pending) return
    const request = new AbortController()
    preparationRequest.current = request
    setChecking(true)
    setSaved(false)
    setMessage(undefined)
    onChange(clearReviewPreparation)
    try {
      const result = await prepareReview(fetcher, taskId, draft.runId, criteria, request.signal)
      if (!request.signal.aborted) onChange({ prepared: result })
    } catch (error) {
      if (!request.signal.aborted) setMessage(domainMessage(error) ?? t('review.prepareError'))
    } finally {
      preparationRequest.current = null
      if (!request.signal.aborted) setChecking(false)
    }
  }

  async function resolve(submission: ReviewSubmission, checkReceipt = false): Promise<void> {
    if (submitting.current) return
    submitting.current = true
    onBusy(true)
    setSaving(true)
    setMessage(undefined)
    onChange({ pending: submission })
    try {
      const receipt = await resolveReviewSubmission(fetcher, taskId, submission, checkReceipt)
      onChange({ ...emptyReviewDraft, runId: receipt.run.run_id, prepared: undefined, pending: undefined })
      if (receipt.complete_task) setTask(current => current && { ...current, task_status: 'completed' })
      setSaved(true)
      setHistoryError(false)
      setHistoryRevision(value => value + 1)
      onSaved()
    } catch (error) {
      if (!checkReceipt && error instanceof NexusApiError && [409, 422].includes(error.status)
        && error.code !== 'invalid-json') {
        onChange({ ...clearReviewPreparation, pending: undefined })
        setMessage(domainMessage(error) ?? t('review.rejected'))
      }
    } finally {
      submitting.current = false
      onBusy(false)
      setSaving(false)
    }
  }

  function save(): void {
    if (!canSave || !prepared || !draft.decision || draft.pending) return
    // Keep this exact body while the backend outcome is uncertain.
    void resolve({
      request_id: crypto.randomUUID().replaceAll('-', ''),
      task_version: prepared.task_version,
      review_revision: prepared.review_revision,
      context_digest: prepared.context_digest,
      run_id: prepared.run.run_id,
      criteria: prepared.criteria,
      evidence_keys: draft.evidenceKeys,
      decision: draft.decision,
      notes: draft.notes.trim(),
      acknowledge_limits: draft.acknowledgeLimits,
      complete_task: draft.completeTask,
    })
  }

  return <section className={css.card} aria-labelledby="task-review-title">
    <div className={css.cardHeader}>
      <h3 id="task-review-title" className={css.cardTitle} ref={heading} tabIndex={-1}>{t('review.open')}{task && <> · {task.title}</>}</h3>
      <button type="button" className={css.btn} onClick={onClose} disabled={saving}>{t('review.close')}</button>
    </div>
    {loadingRuns && <p role="status" className={css.meta}>{t('review.load')}</p>}
    {sourceError && <div className={css.cardActions}>
      <span role="alert">{t('review.sourceError')}</span>
      <button type="button" className={css.btn} onClick={() => {
        setLoadingRuns(true)
        setSourceError(false)
        setSourceRevision(value => value + 1)
      }}>{t('review.retry')}</button>
    </div>}
    {task && runPage && <fieldset className={css.card} disabled={checking || saving || Boolean(draft.pending)}>
      {task.plan_context && <p className={css.fullAbstract}>{task.plan_context.objective}</p>}
      <label>{t('review.run')}
        <select className={css.formInput} value={draft.runId} onChange={event => {
          onChange({ ...clearReviewPreparation, runId: event.target.value })
          setMessage(undefined)
          setSaved(false)
        }}>
          <option value="">{t('review.run')}</option>
          {draft.runId && !visibleRuns.some(run => run.run_id === draft.runId) && <option value={draft.runId} disabled>{draft.runId}</option>}
          {visibleRuns.map(run => <option key={run.run_id} value={run.run_id}>
            {run.name} · {t(`review.status.${run.status}`)} · {new Date(run.started_ts * 1000).toLocaleString()} · {run.run_id}
          </option>)}
        </select>
      </label>
      {!loadingRuns && !sourceError && visibleRuns.length === 0 && <p className={css.meta}>{t('review.noRuns')}</p>}
      <div className={css.cardActions}>
        {runPage.nextOffset !== null && <button type="button" className={css.btn} disabled={loadingRuns || sourceError}
          onClick={() => {
            if (runPage.nextOffset === null) return
            setLoadingRuns(true)
            setOffset(runPage.nextOffset)
          }}>{t('review.moreRuns')}</button>}
        <button type="button" className={css.btn} disabled={loadingRuns || sourceError} onClick={() => {
          setLoadingRuns(true)
          setSourceError(false)
          setOffset(0)
          setSourceRevision(value => value + 1)
        }}>{t('review.retry')}</button>
      </div>
      <label>{t(task.plan_context ? 'review.planCriteria' : 'review.criteria')}
        <textarea className={css.textarea} rows={2} maxLength={600} value={task.plan_context ? criteria : draft.criteria}
          readOnly={Boolean(task.plan_context)} onChange={event => {
            onChange({ ...clearReviewPreparation, criteria: event.target.value })
            setMessage(undefined)
            setSaved(false)
          }} />
      </label>
      <div className={css.cardActions}>
        <button type="button" className={css.btn} disabled={!canPrepare} onClick={() => { void prepare() }}>
          {t('review.prepare')}
        </button>
      </div>
      {prepared && <div className={css.detailDrawer}>
        <p className={css.meta}>{t('review.limit')}</p>
        {prepared.evidence.length > 0 && <section className={css.cardList} aria-label={t('review.evidence')}>
          <strong>{t('review.evidence')}</strong>
          {prepared.evidence.map(item => <div key={item.key} className={css.card}>
            <label>
              <input type="checkbox" checked={draft.evidenceKeys.includes(item.key)} disabled={item.state !== 'ready'}
                onChange={event => onChange({ evidenceKeys: event.target.checked
                  ? [...draft.evidenceKeys, item.key] : draft.evidenceKeys.filter(key => key !== item.key) })} />
              <EvidenceName item={item} t={t} />
            </label>
            <span className={css.meta}>{t(`review.state.${item.state}`)}{item.reason && <> · {item.reason}</>}</span>
            <EvidenceIdentity item={item} />
            {item.state === 'ready' && typeof item.path === 'string' &&
              <a href={reviewDownloadUrl(item.path)} download>{t('review.download')}</a>}
          </div>)}
        </section>}
        <Warnings warnings={prepared.warnings} t={t} />
        {prepared.warnings.length > 0 && <label>
          <input type="checkbox" checked={draft.acknowledgeLimits}
            onChange={event => onChange({ acknowledgeLimits: event.target.checked })} />
          {t('review.acknowledge')}
        </label>}
        <label>{t('review.decision')}
          <select className={css.formInput} value={draft.decision} onChange={event => {
            const decision = reviewDecisions.find(value => value === event.target.value) ?? ''
            onChange({ decision, completeTask: decision === 'accepted' && draft.completeTask })
          }}>
            <option value="">{t('review.decision')}</option>
            {reviewDecisions.map(decision => <option key={decision} value={decision}>{t(`review.decision.${decision}`)}</option>)}
          </select>
        </label>
        <label>{t('review.notes')}
          <textarea className={css.textarea} rows={3} maxLength={2000} value={draft.notes}
            onChange={event => onChange({ notes: event.target.value })} />
        </label>
        {accepted && task.task_status !== 'completed' && <label>
          <input type="checkbox" checked={draft.completeTask} onChange={event => onChange({ completeTask: event.target.checked })} />
          {t('review.complete')}
        </label>}
        {missingEvidence && <p className={css.meta}>{t('review.requireEvidence')}</p>}
        {missingAcknowledgement && <p className={css.meta}>{t('review.requireAcknowledgement')}</p>}
        <div className={css.cardActions}>
          <button type="button" className={clsx(css.btn, css.btnPrimary)} disabled={!canSave} onClick={save}>
            {t('review.save')}
          </button>
        </div>
      </div>}
    </fieldset>}
    {checking && <p role="status">{t('review.checking')}</p>}
    {saving && <p role="status">{t('review.saving')}</p>}
    {saved && <p role="status">{t('review.saved')}</p>}
    {message && <p role="alert">{message}</p>}
    {draft.pending && !saving && <div className={css.card}>
      <p role="alert">{t('review.unknown')}</p>
      <code>{draft.pending.request_id}</code>
      <div className={css.cardActions}>
        <button type="button" className={css.btn} onClick={() => {
          if (draft.pending) void resolve(draft.pending, true)
        }}>{t('review.checkReceipt')}</button>
        <button type="button" className={css.btn} onClick={() => {
          if (draft.pending) void resolve(draft.pending)
        }}>{t('review.retrySubmission')}</button>
      </div>
    </div>}
    <section aria-label={t('review.history')} className={css.detailDrawer}>
      <h4 className={css.sectionHeading}>{t('review.history')}</h4>
      {historyError && <div className={css.cardActions}>
        <span role="alert">{t('review.historyError')}</span>
        <button type="button" className={css.btn} onClick={() => {
          setHistoryError(false)
          setHistoryRevision(value => value + 1)
        }}>{t('review.retry')}</button>
      </div>}
      {!historyError && (history ? <History history={history} t={t} /> : <p role="status">{t('review.historyLoad')}</p>)}
    </section>
  </section>
}
