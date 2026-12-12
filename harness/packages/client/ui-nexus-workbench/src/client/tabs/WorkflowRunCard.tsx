import { useEffect, useRef, useState } from 'react'
import clsx from 'clsx'
import type { PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import type { NexusWorkflowRunItem, NexusWorkflowRunStep } from '@nexus/dsh-host-nexus-bridge/shared'
import { decideWorkflowApproval, fetchWorkflowRun, stopWorkflowRun, type Fetcher } from '../api.ts'
import type { NexusWorkbenchKey } from '../locales.ts'
import { isReviewRunStatus, isReviewTaskId, type OpenTaskReview } from '../task-review-api.ts'
import css from '../NexusWorkbenchPage.module.css'

type Translate = PropsLocale<'nexus.workbench'>['t']
type Tone = 'neutral' | 'ok' | 'warn' | 'error'
type Badge = { readonly label: NexusWorkbenchKey; readonly tone: Tone }

const workState = {
  pending: { label: 'orch.wfPending', tone: 'neutral' },
  running: { label: 'orch.wfRunning', tone: 'neutral' },
  ok: { label: 'orch.wfCompleted', tone: 'neutral' },
  partial: { label: 'orch.wfPartial', tone: 'warn' },
  failed: { label: 'orch.wfFailed', tone: 'error' },
  interrupted: { label: 'orch.wfInterrupted', tone: 'warn' },
  skipped: { label: 'orch.wfSkipped', tone: 'neutral' },
  unavailable: { label: 'orch.wfUnavailable', tone: 'warn' },
} as const satisfies Record<string, Badge>

function statusBadge(status?: string): Badge {
  if (status && Object.hasOwn(workState, status)) return workState[status as keyof typeof workState]
  return { label: 'orch.wfUnknown', tone: 'warn' }
}

function isActive(status?: string): boolean {
  return status === 'pending' || status === 'running'
}

export function isActiveWorkflowRun(run: NexusWorkflowRunItem): boolean {
  return isActive(run.status)
}

function canRetryDetails(status?: string): boolean {
  return status === 'unknown' || status === 'unavailable'
}

function RunBadge({ state, t }: { readonly state: Badge; readonly t: Translate }) {
  return (
    <span className={clsx(css.pill,
      state.tone === 'ok' && css.pillOk,
      state.tone === 'warn' && css.pillWarn,
      state.tone === 'error' && css.pillOff,
    )}>{t(state.label)}</span>
  )
}

function stepBadge(step: NexusWorkflowRunStep): Badge {
  if (step.status !== 'ok') return statusBadge(step.status)
  if (step.accept === 'failed') return { label: 'orch.wfAcceptanceFailed', tone: 'warn' }
  if (step.warning?.trim()) return { label: 'orch.wfCompletedWithWarning', tone: 'warn' }
  if (step.accept === 'passed') return { label: 'orch.wfAcceptancePassed', tone: 'ok' }
  if (step.accept_declared && !step.accept) return { label: 'orch.wfAcceptanceUnknown', tone: 'warn' }
  return statusBadge(step.status)
}

interface WorkflowRunCardProps {
  readonly run: NexusWorkflowRunItem
  readonly fetcher: Fetcher
  readonly t: Translate
  readonly onReviewTask?: OpenTaskReview | undefined
  readonly onFinished: (run: NexusWorkflowRunItem) => void
}

export function WorkflowRunCard({ run, fetcher, t, onReviewTask, onFinished }: WorkflowRunCardProps) {
  const [snapshot, setSnapshot] = useState<NexusWorkflowRunItem>()
  const [pollError, setPollError] = useState(false)
  const [retry, setRetry] = useState(0)
  const [busy, setBusy] = useState(false)
  const [handledRequest, setHandledRequest] = useState<string>()
  const [decisionReceived, setDecisionReceived] = useState(false)
  const [revision, setRevision] = useState(0)
  const refresh = useRef(0)
  const actionInFlight = useRef(false)
  const [stopRequested, setStopRequested] = useState(false)
  const [actionError, setActionError] = useState<string>()

  const useSnapshot = isActive(run.status) || (retry > 0 && canRetryDetails(run.status))
  const current = useSnapshot ? snapshot ?? run : run
  const active = isActive(current.status)
  const retryable = canRetryDetails(current.status)
  const poll = active || (retry > 0 && retryable)
  const runId = run.run_id
  useEffect(() => {
    if (!poll) return
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout> | undefined
    const isCurrent = () => !controller.signal.aborted && refresh.current === revision

    async function readStatus() {
      let keepPolling = true
      try {
        const result = await fetchWorkflowRun(runId, fetcher, controller.signal)
        if (!isCurrent()) return
        if (canRetryDetails(result.status)) {
          setSnapshot(previous => previous && { ...previous, approval: null })
          setPollError(true)
        } else {
          setSnapshot(result)
          setPollError(false)
          keepPolling = isActiveWorkflowRun(result)
          if (!keepPolling) onFinished(result)
        }
      } catch {
        if (!isCurrent()) return
        setSnapshot(previous => previous && { ...previous, approval: null })
        setPollError(true)
      }
      if (keepPolling) timer = setTimeout(() => { void readStatus() }, 1500)
    }

    void readStatus()
    return () => {
      controller.abort()
      clearTimeout(timer)
    }
  }, [fetcher, onFinished, poll, retry, revision, runId])

  const pending = active && snapshot?.status === 'running' && snapshot.approval?.state === 'waiting'
    ? snapshot.approval : undefined
  const approval = pending && pending.request_id !== handledRequest && !snapshot?.stop_requested && !stopRequested
    ? pending : undefined
  const preview = approval?.preview
  const previewAvailable = (preview?.state === 'recorded' || preview?.state === 'partial') && 'value' in preview
  const expires = approval?.expires_at
  const expired = typeof expires === 'number' && expires <= Date.now() / 1000

  async function act(decision: 'approve' | 'reject' | 'stop'): Promise<void> {
    if (actionInFlight.current || !active) return
    if (decision !== 'stop' && (!approval || (expires !== undefined && expires <= Date.now() / 1000))) return
    if (decision === 'approve' && (!previewAvailable || preview?.blocked_reason)) return

    actionInFlight.current = true
    setBusy(true)
    setActionError(undefined)
    setDecisionReceived(false)
    try {
      if (decision === 'stop') {
        const result = await stopWorkflowRun(runId, fetcher)
        if (result.status === 'stop_requested') setStopRequested(true)
        else if (result.status !== 'already_finished') throw new Error(t('orch.wfStopFailed'))
      } else if (approval) {
        await decideWorkflowApproval(runId, approval, decision === 'approve', fetcher)
        setHandledRequest(approval.request_id)
        setDecisionReceived(true)
      }
    } catch (error) {
      setActionError(error instanceof Error ? error.message : t('orch.wfActionFailed'))
    } finally {
      refresh.current += 1
      setSnapshot(previous => previous && { ...previous, approval: null })
      setRevision(refresh.current)
      actionInFlight.current = false
      setBusy(false)
    }
  }

  const steps = current.steps ?? []
  const warnings = steps.filter(step => step.warning?.trim()).length
  const failures = current.acceptance?.failed ?? steps.filter(step => step.accept === 'failed').length
  const stoppingRun = active && (current.stop_requested || stopRequested)
  let state = statusBadge(current.status)
  if (stoppingRun) state = { label: 'orch.wfStopping', tone: 'warn' }
  else if (current.status === 'interrupted' && current.stop_reason === 'user') state = { label: 'orch.wfStopped', tone: 'warn' }
  else if (current.status === 'ok' && failures > 0) state = { label: 'orch.wfAcceptanceFailed', tone: 'warn' }
  else if (current.status === 'ok' && warnings > 0) state = { label: 'orch.wfCompletedWithWarning', tone: 'warn' }

  const title = current.name || run.name || current.workflow || run.workflow || runId
  const reviewTaskId = current.task_context?.id ?? run.task_context?.id
  return (
    <article className={css.card} aria-label={title}>
      <div className={css.cardHeader}>
        <span className={css.cardTitle}>{title}</span>
        <RunBadge state={state} t={t} />
      </div>
      {warnings > 0 && <span className={css.meta}>{t('orch.wfWarningCount', { count: warnings })}</span>}
      {failures > 0 && <span className={css.meta}>{t('orch.wfAcceptanceFailedCount', { count: failures })}</span>}
      {current.error && <p role="alert" className={css.meta}>{current.error}</p>}
      {current.reason && <p role="status" className={css.meta}>{current.reason}</p>}
      {current.history_status?.state === 'unavailable' && (
        <p role="status" className={css.meta}>{current.history_status.reason || t('orch.wfHistoryUnavailable')}</p>
      )}
      {poll && pollError && active && <p role="status" className={css.meta}>{t('orch.wfLiveUnavailable')}</p>}
      {poll && pollError && !active && <p role="alert" className={css.meta}>{t('orch.wfProgressUnavailable')}</p>}
      {approval && (
        <section className={css.detailDrawer} aria-label={t('orch.wfApprovalTitle')}>
          <strong>{t('orch.wfApprovalStep', { step: approval.step_id })}</strong>
          {typeof expires === 'number' && Number.isFinite(expires) && (
            <div className={css.meta}>{t('orch.wfApprovalExpires', { time: new Date(expires * 1000).toLocaleString() })}</div>
          )}
          {expired && <div role="status">{t('orch.wfApprovalExpired')}</div>}
          {preview?.blocked_reason && <div role="status">{preview.blocked_reason}</div>}
          {previewAvailable ? (
            <>
              {preview.state === 'partial' && <div className={css.meta}>{t('orch.wfApprovalPartial')}</div>}
              {preview.redacted && <div className={css.meta}>{t('orch.wfApprovalRedacted')}</div>}
              <pre className={css.workflowApprovalPreview}>{JSON.stringify(preview.value, null, 2)}</pre>
            </>
          ) : <div role="status">{t('orch.wfApprovalUnavailable')}</div>}
          <div className={css.cardActions}>
            <button type="button" className={css.btn} disabled={busy || expired}
              onClick={() => { void act('reject') }}>{t('orch.wfReject')}</button>
            <button type="button" className={css.btn} disabled={busy || expired || !previewAvailable || !!preview?.blocked_reason}
              onClick={() => { void act('approve') }}>{t('orch.wfApprove')}</button>
          </div>
        </section>
      )}
      {active && decisionReceived && <p role="status" className={css.meta}>{t('orch.wfDecisionReceived')}</p>}
      {steps.length > 0 && (
        <details open={active || warnings > 0 || failures > 0 || steps.some(step => step.status === 'failed')}>
          <summary className={css.workflowStepSummary}>{t('orch.wfSteps')}</summary>
          <ul className={css.workflowStepList}>
            {steps.map(step => {
              const warning = step.warning?.trim()
              return (
                <li key={step.id} className={css.workflowStep}>
                  <div className={css.cardHeader}>
                    <span>{step.id}</span>
                    <RunBadge state={stepBadge(step)} t={t} />
                  </div>
                  {warning && <p className={css.meta}>{warning}</p>}
                  {step.error && <p className={css.meta}>{step.error}</p>}
                  {step.accept === 'failed' && step.accept_detail && !warning?.includes(step.accept_detail) && (
                    <p className={css.meta}>{step.accept_detail}</p>
                  )}
                </li>
              )
            })}
          </ul>
        </details>
      )}
      {active && (
        <div className={css.cardActions}>
          <button type="button" className={css.btn} disabled={busy || stoppingRun}
            onClick={() => { void act('stop') }}>
            {t('orch.wfStopBtn')}
          </button>
        </div>
      )}
      {onReviewTask && reviewTaskId && isReviewTaskId(reviewTaskId) && isReviewRunStatus(current.status) && (
        <div className={css.cardActions}>
          <button type="button" className={css.btn} onClick={() => onReviewTask(reviewTaskId, runId)}>
            {t('review.open')}
          </button>
        </div>
      )}
      {retryable && (
        <div className={css.cardActions}>
          <button type="button" className={css.btn} onClick={() => setRetry(value => value + 1)}>
            {t('orch.wfRetryDetails')}
          </button>
        </div>
      )}
      {actionError && <p role="alert" className={css.meta}>{actionError}</p>}
    </article>
  )
}
