import { useEffect, useState } from 'react'
import type { PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import type { NexusGpuWatchdogResponse, NexusImConnectorsStatusResponse } from '@nexus/dsh-host-nexus-bridge/shared'
import { fetchGpuWatchdog, fetchImConnectorsStatus, type Fetcher } from '../api.ts'
import css from '../NexusWorkbenchPage.module.css'

interface Props extends PropsLocale<'nexus.workbench'> {
  readonly fetcher: Fetcher
  readonly showGpu?: boolean | undefined
}

function watchdogTime(value: number | string | null | undefined): number {
  if (typeof value === 'number') return value * 1000
  if (typeof value === 'string') return Date.parse(value)
  return NaN
}

export function ProjectTaskResources({ fetcher, showGpu, t }: Props) {
  const [im, setIm] = useState<NexusImConnectorsStatusResponse | null>()
  const [gpu, setGpu] = useState<NexusGpuWatchdogResponse | null>()
  const [reload, setReload] = useState(0)
  const [now, setNow] = useState(Date.now)

  useEffect(() => {
    const request = new AbortController()
    void fetchImConnectorsStatus(fetcher, request.signal).then(result => {
      if (!request.signal.aborted) setIm(result)
    }).catch(() => {
      if (!request.signal.aborted) setIm(null)
    })
    if (showGpu) {
      void fetchGpuWatchdog(fetcher, request.signal).then(result => {
        if (!request.signal.aborted) {
          setNow(Date.now())
          setGpu(result)
        }
      }).catch(() => {
        if (!request.signal.aborted) setGpu(null)
      })
    }
    return () => request.abort()
  }, [fetcher, showGpu, reload])

  const observed = watchdogTime(gpu?.runtime?.last_check_at)
  const checkedAt = observed > 0 && observed <= now ? new Date(observed) : null
  const intervalSeconds = gpu?.config?.interval_seconds ?? 60
  const maxAgeSeconds = Number.isFinite(intervalSeconds) ? Math.max(60, intervalSeconds * 2) : 120
  const expiresAt = observed + maxAgeSeconds * 1000

  useEffect(() => {
    if (!showGpu || !Number.isFinite(expiresAt) || expiresAt <= now) return
    const timeout = window.setTimeout(() => setNow(Date.now()), Math.max(0, Math.ceil(expiresAt - Date.now())))
    return () => window.clearTimeout(timeout)
  }, [expiresAt, now, showGpu])

  const channels = (['feishu', 'telegram'] as const).filter(channel => {
    const connector = im?.connectors?.[channel]
    return connector?.active && connector.state === 'running' && !connector.last_error
  })
  const imStatus = im === undefined ? t('projectTasks.im.loading')
    : im?.status !== 'ok' ? t('projectTasks.im.unavailable')
    : channels.length > 0 ? t('projectTasks.im.connected', { channels: channels.map(channel => t(`projectTasks.im.${channel}`)).join(' / ') })
    : t('projectTasks.im.disconnected')

  const gpuStatus = gpu === undefined ? 'loading'
    : gpu?.status !== 'ok' ? 'unavailable'
    : checkedAt === null ? 'noSample'
    : now >= expiresAt ? 'stale'
    : gpu.runtime?.last_error || gpu.runtime?.telemetry_degraded ? 'degraded'
    : 'recent'

  return (
    <div className={css.card}>
      <p className={css.meta}><strong>{t('projectTasks.imLabel')}</strong> · {imStatus}</p>
      {showGpu && <p className={css.meta}>
        <strong>{t('projectTasks.gpuLabel')}</strong> · {t(`projectTasks.gpu.${gpuStatus}`)}
        {checkedAt !== null && <> · {t('projectTasks.gpu.lastCheck')} <time dateTime={checkedAt.toISOString()}>{checkedAt.toLocaleString()}</time></>}
      </p>}
      <button type="button" className={css.btn} onClick={() => {
        setIm(undefined)
        setGpu(undefined)
        setReload(value => value + 1)
      }}>
        {t('projectTasks.refreshResources')}
      </button>
    </div>
  )
}
