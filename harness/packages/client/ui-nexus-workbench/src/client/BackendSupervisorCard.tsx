import { useState } from 'react'
import type { PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import type { NexusBackendHealth } from '@nexus/dsh-host-nexus-bridge/shared'
import { restartResearchBackend, type Fetcher } from './api.ts'
import css from './NexusWorkbenchPage.module.css'

interface Props extends PropsLocale<'nexus.workbench'> {
  readonly backend: NexusBackendHealth | undefined
  readonly fetcher: Fetcher
  readonly onRefresh: () => Promise<void>
}

/** Display backend ownership and recovery without offering to stop foreign processes. */
export function BackendSupervisorCard({ backend, fetcher, onRefresh, t }: Props) {
  const [restarting, setRestarting] = useState(false)
  const [restartFailed, setRestartFailed] = useState(false)

  async function restart(): Promise<void> {
    setRestarting(true)
    setRestartFailed(false)
    try {
      await restartResearchBackend(fetcher)
      await onRefresh()
    } catch {
      setRestartFailed(true)
    } finally {
      setRestarting(false)
    }
  }

  const supervisor = backend?.supervisor
  const url = backend?.url ?? 'http://127.0.0.1:7860'
  const mode = backend?.error === 'backend-port-occupied' ? 'occupied' : supervisor?.mode
  let status = supervisor?.detail
  switch (mode) {
    case 'occupied': status = t('bridge.supervisorOccupied', { port: new URL(url).port || '80' }); break
    case 'recovering': status = t('bridge.supervisorRecovering'); break
    case 'spawned': status = t('bridge.supervisorSpawned', { pid: String(supervisor?.pid ?? '?') }); break
    case 'reused': status = t('bridge.supervisorReused'); break
    case 'disabled': status = t('bridge.supervisorDisabled'); break
    case 'offline': status = t('bridge.supervisorOffline'); break
  }

  return (
    <article className={css.card} aria-busy={restarting}>
      <div className={css.cardHeader}>
        <h3 className={css.cardTitle}>{t('bridge.backendCard')}</h3>
        <button
          type="button"
          className={css.btn}
          disabled={restarting || mode === 'recovering' || mode === 'reused' || mode === 'disabled'}
          onClick={() => { void restart() }}
        >
          {restarting ? t('bridge.supervisorRecovering') : t('bridge.backendRestart')}
        </button>
      </div>
      {status && <span className={css.meta} role="status">{status}</span>}
      <span className={css.meta}>{backend?.summary || url}</span>
      {backend?.reachable && backend.error && <span className={css.meta}>{t('bridge.backendDiagnosticsUnavailable')}</span>}
      {backend?.modelSummary && <span className={css.meta}>{backend.modelSummary}</span>}
      {restartFailed && <p role="alert" className={css.meta}>{t('bridge.backendRestartError')}</p>}
    </article>
  )
}
