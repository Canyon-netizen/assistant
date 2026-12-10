import { useEffect, useState } from 'react'
import clsx from 'clsx'
import type { PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import type { NexusWorkflowRunItem, NexusWorkflowRunStep } from '@nexus/dsh-host-nexus-bridge/shared'
import { fetchWorkflowRun, stopWorkflowRun, type Fetcher } from '../api.ts'
import type { NexusWorkbenchKey } from '../locales.ts'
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
  if (step.warning) return { label: 'orch.wfCompletedWithWarning', tone: 'warn' }
  if (step.accept === 'passed') return { label: 'orch.wfAcceptancePassed', tone: 'ok' }
  if (step.accept_declared && !step.accept) return { label: 'orch.wfAcceptanceUnknown', tone: 'warn' }
  return statusBadge(step.status)
}

interface WorkflowRunCardProps {
  readonly run: NexusWorkflowRunItem
  readonly fetcher: Fetcher
  readonly t: Translate
}

export function WorkflowRunCard({ run, fetcher, t }: WorkflowRunCardProps) {
  const [snapshot, setSnapshot] = useState<NexusWorkflowRunItem>()
  const [pollError, setPollError] = useState(false)
  const [retry, setRetry] = useState(0)
  const [stopping, setStopping] = useState(false)
  const [stopRequested, setStopRequested] = useState(false)
  const [stopError, setStopError] = useState<string>()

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

    async function readStatus() {
      let keepPolling = true
      try {
        const result = await fetchWorkflowRun(runId, fetcher, controller.signal)
        if (controller.signal.aborted) return
        setSnapshot(result)
        setPollError(false)
        keepPolling = isActive(result.status)
      } catch {
        if (controller.signal.aborted) return
        setPollError(true)
      }
      if (keepPolling) timer = setTimeout(() => { void readStatus() }, 1500)
    }

    void readStatus()
    return () => {
      controller.abort()
      clearTimeout(timer)
    }
  }, [fetcher, poll, retry, runId])

  async function requestStop() {
    setStopping(true)
    setStopError(undefined)
    try {
      const result = await stopWorkflowRun(runId, fetcher)
      setStopRequested(result.status === 'stop_requested')
    } catch (error) {
      setStopError(error instanceof Error ? error.message : t('orch.wfStopFailed'))
    } finally {
      setStopping(false)
    }
  }

  const steps = current.steps ?? []
  const warnings = steps.filter(step => step.warning).length
  const failures = current.acceptance?.failed ?? steps.filter(step => step.accept === 'failed').length
  const stoppingRun = active && (current.stop_requested || stopRequested)
  let state = statusBadge(current.status)
  if (stoppingRun) state = { label: 'orch.wfStopping', tone: 'warn' }
  else if (current.status === 'interrupted' && current.stop_reason === 'user') state = { label: 'orch.wfStopped', tone: 'warn' }
  else if (current.status === 'ok' && failures > 0) state = { label: 'orch.wfAcceptanceFailed', tone: 'warn' }
  else if (current.status === 'ok' && warnings > 0) state = { label: 'orch.wfCompletedWithWarning', tone: 'warn' }

  return (
    <article className={css.card}>
      <div className={css.cardHeader}>
        <span className={css.cardTitle}>{current.name || run.name || run.workflow || runId}</span>
        <RunBadge state={state} t={t} />
      </div>
      {warnings > 0 && <span className={css.meta}>{t('orch.wfWarningCount', { count: warnings })}</span>}
      {failures > 0 && <span className={css.meta}>{t('orch.wfAcceptanceFailedCount', { count: failures })}</span>}
      {current.error && <p role="alert" className={css.meta}>{current.error}</p>}
      {current.reason && <p role="status" className={css.meta}>{current.reason}</p>}
      {current.history_status?.state === 'unavailable' && (
        <p role="status" className={css.meta}>{current.history_status.reason || t('orch.wfHistoryUnavailable')}</p>
      )}
      {poll && pollError && <p role="alert" className={css.meta}>{t('orch.wfProgressUnavailable')}</p>}
      {steps.length > 0 && (
        <details open={active || warnings > 0 || failures > 0 || steps.some(step => step.status === 'failed')}>
          <summary className={css.workflowStepSummary}>{t('orch.wfSteps')}</summary>
          <ul className={css.workflowStepList}>
            {steps.map(step => (
              <li key={step.id} className={css.workflowStep}>
                <div className={css.cardHeader}>
                  <span>{step.id}</span>
                  <RunBadge state={stepBadge(step)} t={t} />
                </div>
                {step.warning && <p className={css.meta}>{step.warning}</p>}
                {step.error && <p className={css.meta}>{step.error}</p>}
                {step.accept === 'failed' && step.accept_detail && !step.warning?.includes(step.accept_detail) && (
                  <p className={css.meta}>{step.accept_detail}</p>
                )}
              </li>
            ))}
          </ul>
        </details>
      )}
      {active && (
        <div className={css.cardActions}>
          <button type="button" className={css.btn} disabled={stopping || stoppingRun}
            onClick={() => { void requestStop() }}>
            {t('orch.wfStopBtn')}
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
      {stopError && <p role="alert" className={css.meta}>{stopError}</p>}
    </article>
  )
}
