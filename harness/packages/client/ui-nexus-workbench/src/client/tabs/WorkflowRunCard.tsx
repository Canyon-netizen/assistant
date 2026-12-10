import { useEffect, useRef, useState } from 'react'
import type { PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import type { NexusWorkflowRunItem } from '@nexus/dsh-host-nexus-bridge/shared'
import { decideWorkflowApproval, fetchWorkflowRun, stopWorkflowRun, type Fetcher } from '../api.ts'
import css from '../NexusWorkbenchPage.module.css'

type Translate = PropsLocale<'nexus.workbench'>['t']

function workflowStatusLabel(
  status: string | undefined, t: Translate,
  { failedAcceptance, hasWarning }: { failedAcceptance: boolean; hasWarning: boolean },
): string {
  if (status === 'ok' && failedAcceptance) return t('orch.wfStatus.acceptanceFailed')
  if (status === 'ok' && hasWarning) return t('orch.wfStatus.warning')
  switch (status) {
    case 'pending':
    case 'running':
    case 'ok':
    case 'partial':
    case 'skipped':
    case 'failed':
    case 'interrupted':
      return t(`orch.wfStatus.${status}`)
    default:
      return t('orch.wfStatus.unknown')
  }
}

export function isActiveWorkflowRun(run: NexusWorkflowRunItem): boolean {
  return run.status === 'pending' || run.status === 'running'
}

interface Props {
  readonly run: NexusWorkflowRunItem
  readonly fetcher: Fetcher
  readonly t: Translate
  readonly onFinished: (run: NexusWorkflowRunItem) => void
}

export function WorkflowRunCard({ run, fetcher, t, onFinished }: Props) {
  const [snapshot, setSnapshot] = useState<NexusWorkflowRunItem>()
  const [statusError, setStatusError] = useState<string>()
  const [actionError, setActionError] = useState<string>()
  const [receipt, setReceipt] = useState<'decided' | 'stopped'>()
  const [handledRequest, setHandledRequest] = useState<string>()
  const [busy, setBusy] = useState(false)
  const actionInFlight = useRef(false)
  const refresh = useRef(0)
  const [revision, setRevision] = useState(0)
  const active = isActiveWorkflowRun(run)

  useEffect(() => {
    if (!active) return
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout> | undefined
    const current = () => !controller.signal.aborted && refresh.current === revision

    async function poll(): Promise<void> {
      try {
        const detail = await fetchWorkflowRun(run.run_id, fetcher, controller.signal)
        if (!current()) return
        if (detail.status === 'unknown' || detail.status === 'unavailable') {
          setSnapshot(undefined)
          setStatusError(detail.reason ?? '')
        } else {
          setStatusError(undefined)
          setSnapshot(detail)
          if (!isActiveWorkflowRun(detail)) {
            onFinished(detail)
            return
          }
        }
      } catch {
        if (!current()) return
        setSnapshot(undefined)
        setStatusError('')
      }
      timer = setTimeout(() => { void poll() }, 1250)
    }

    void poll()
    return () => {
      controller.abort()
      clearTimeout(timer)
    }
  }, [active, fetcher, onFinished, revision, run.run_id])

  const detail = active ? snapshot ?? run : run
  const pending = active && snapshot?.status === 'running' && snapshot.approval?.state === 'waiting'
    ? snapshot.approval : undefined
  const approval = pending && pending.request_id !== handledRequest && !snapshot?.stop_requested && receipt !== 'stopped'
    ? pending : undefined
  const preview = approval?.preview
  const previewAvailable = (preview?.state === 'recorded' || preview?.state === 'partial') && 'value' in preview
  const expires = approval?.expires_at
  const expired = typeof expires === 'number' && expires <= Date.now() / 1000
  const steps = detail.steps ?? []
  const warnings = steps.filter(step => step.warning?.trim()).length
  const failedAcceptance = steps.some(step => step.accept === 'failed')
  const title = detail.name || run.name || detail.workflow || run.workflow || run.run_id

  async function act(decision: 'approve' | 'reject' | 'stop'): Promise<void> {
    if (actionInFlight.current || !isActiveWorkflowRun(detail)) return
    if (decision !== 'stop' && !approval) return
    if (decision === 'approve' && (!previewAvailable || !!preview?.blocked_reason || expired)) return

    actionInFlight.current = true
    setBusy(true)
    setActionError(undefined)
    setReceipt(undefined)
    try {
      if (decision === 'stop') {
        const stopped = await stopWorkflowRun(run.run_id, fetcher)
        if (stopped.status === 'stop_requested') setReceipt('stopped')
        else if (stopped.status !== 'already_finished') throw new Error(t('orch.wfActionFailed'))
      } else if (approval) {
        await decideWorkflowApproval(run.run_id, approval, decision === 'approve', fetcher)
        setHandledRequest(approval.request_id)
        setReceipt('decided')
      }
    } catch (err) {
      setActionError(err instanceof Error ? err.message : t('orch.wfActionFailed'))
    } finally {
      refresh.current += 1
      setSnapshot(current => current && { ...current, approval: null })
      setRevision(refresh.current)
      actionInFlight.current = false
      setBusy(false)
    }
  }

  return (
    <article className={css.card} aria-label={title}>
      <div className={css.cardHeader}>
        <span className={css.cardTitle}>{title}</span>
        <span className={css.meta}>{approval
          ? t('orch.wfApprovalTitle')
          : workflowStatusLabel(detail.status, t, { failedAcceptance, hasWarning: warnings > 0 })}</span>
      </div>
      {detail.history_status?.state === 'unavailable' && (
        <p className={css.meta} role="status">{detail.history_status.reason || t('orch.wfHistoryUnavailable')}</p>
      )}
      {active && statusError !== undefined && (
        <p className={css.meta} role="status">{t('orch.wfLiveUnavailable')} {statusError}</p>
      )}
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
      {actionError !== undefined && <p role="alert" className={css.meta}>{actionError}</p>}
      {isActiveWorkflowRun(detail) && receipt && (
        <p role="status" className={css.meta}>{t(receipt === 'decided' ? 'orch.wfDecisionReceived' : 'orch.wfStopRequested')}</p>
      )}
      {steps.length > 0 && (
        <details open={warnings > 0 || failedAcceptance}>
          <summary>{warnings > 0
            ? t('orch.wfStepWarnings', { count: String(warnings) })
            : t('orch.wfStepDetails')}</summary>
          <ol className={css.workflowSteps}>
            {steps.map(step => {
              const warning = step.warning?.trim()
              const rejected = step.accept === 'failed'
              const status = workflowStatusLabel(step.status, t, {
                failedAcceptance: rejected, hasWarning: Boolean(warning),
              })
              return (
                <li key={step.id}>
                  <strong>{step.id}</strong> <span>{status}</span>
                  {step.error && <div className={css.meta}>{step.error}</div>}
                  {warning && <div className={css.meta}>{warning}</div>}
                  {rejected && step.accept_detail && <div className={css.meta}>{step.accept_detail}</div>}
                </li>
              )
            })}
          </ol>
        </details>
      )}
      {isActiveWorkflowRun(detail) && (
        <div className={css.cardActions}>
          <button type="button" className={css.btn}
            disabled={busy || !!detail.stop_requested || receipt === 'stopped'}
            onClick={() => { void act('stop') }}>{t('orch.wfStopBtn')}</button>
        </div>
      )}
    </article>
  )
}
