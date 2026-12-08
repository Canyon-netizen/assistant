/** Main panel for the Nexus Research Workbench sidebar entry. */
import { useCallback, useEffect, useState, type FormEvent } from 'react'
import clsx from 'clsx'
import type { InjectFace, PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import type {
  NexusBridgeStatus,
  NexusGpuClusterOverviewResponse,
  NexusGpuNodeItem,
  NexusGpuWatchdogResponse,
  NexusPaperAlertItem,
  NexusPaperItem,
  NexusPaperStatsResponse,
  NexusQuotaPoolItem,
} from '@nexus/dsh-host-nexus-bridge/shared'
import {
  fetchBridgeStatus,
  fetchGpuNodes,
  fetchGpuWatchdog,
  fetchPaperAlerts,
  fetchPapers,
  fetchPaperStats,
  fetchQuotaOverview,
  probeGpuClusterOnce,
  reconnectMcp,
  type Fetcher,
} from './api.ts'
import css from './NexusWorkbenchPage.module.css'

export interface NexusWorkbenchInjected {
  readonly onStartChat: (prompt: string) => void
  readonly fetcher?: Fetcher
}

export type NexusWorkbenchPageProps = InjectFace<NexusWorkbenchInjected>
  & PropsLocale<'nexus.workbench'>

type WorkbenchTab = 'papers' | 'gpu' | 'quota' | 'bridge'
type PapersSubView = 'library' | 'alerts'

function getBeijingWindowInfo(): { time: string; kind: 'offpeak' | 'avoid' | 'daytime' } {
  const now = new Date()
  const utcMinutes = now.getUTCHours() * 60 + now.getUTCMinutes()
  const bjMinutes = (utcMinutes + 8 * 60) % (24 * 60)
  const hour = Math.floor(bjMinutes / 60)
  const minute = bjMinutes % 60
  const time = `${String(hour).padStart(2, '0')}:${String(minute).padStart(2, '0')}`
  if (hour >= 23 || hour < 9) return { time, kind: 'offpeak' }
  if (hour >= 20 && hour < 23) return { time, kind: 'avoid' }
  return { time, kind: 'daytime' }
}

export function NexusWorkbenchPage({ onStartChat, fetcher = fetch, t }: NexusWorkbenchPageProps) {
  const [tab, setTab] = useState<WorkbenchTab>('papers')
  const [bridgeStatus, setBridgeStatus] = useState<NexusBridgeStatus | null>(null)
  const [statusLoading, setStatusLoading] = useState(false)

  // Papers state
  const [papersSub, setPapersSub] = useState<PapersSubView>('library')
  const [paperQuery, setPaperQuery] = useState('')
  const [papers, setPapers] = useState<readonly NexusPaperItem[]>([])
  const [paperStats, setPaperStats] = useState<NexusPaperStatsResponse | null>(null)
  const [alerts, setAlerts] = useState<readonly NexusPaperAlertItem[]>([])
  const [papersLoading, setPapersLoading] = useState(false)

  // GPU state (strictly read-only on open; probe only on explicit button click)
  const [gpuNodes, setGpuNodes] = useState<readonly NexusGpuNodeItem[]>([])
  const [gpuWatchdog, setGpuWatchdog] = useState<NexusGpuWatchdogResponse | null>(null)
  const [gpuProbeResult, setGpuProbeResult] = useState<NexusGpuClusterOverviewResponse | null>(null)
  const [gpuProbing, setGpuProbing] = useState(false)
  const [gpuError, setGpuError] = useState<string | null>(null)

  // Quota state
  const [quotaPools, setQuotaPools] = useState<readonly NexusQuotaPoolItem[]>([])
  const [quotaError, setQuotaError] = useState<string | null>(null)

  // MCP reconnect state
  const [reconnecting, setReconnecting] = useState(false)

  const refreshStatus = useCallback(async () => {
    setStatusLoading(true)
    try {
      const next = await fetchBridgeStatus(fetcher)
      setBridgeStatus(next)
    } catch {
      // Keep previous status if host request momentarily fails
    } finally {
      setStatusLoading(false)
    }
  }, [fetcher])

  const loadPapers = useCallback(async (queryText: string) => {
    setPapersLoading(true)
    try {
      const [listRes, statsRes] = await Promise.all([
        fetchPapers(fetcher, queryText, 24),
        fetchPaperStats(fetcher).catch(() => null),
      ])
      setPapers(listRes.papers ?? [])
      if (statsRes) setPaperStats(statsRes)
    } catch {
      setPapers([])
    } finally {
      setPapersLoading(false)
    }
  }, [fetcher])

  const loadAlerts = useCallback(async () => {
    setPapersLoading(true)
    try {
      const res = await fetchPaperAlerts(fetcher)
      setAlerts(res.alerts ?? [])
    } catch {
      setAlerts([])
    } finally {
      setPapersLoading(false)
    }
  }, [fetcher])

  useEffect(() => {
    void refreshStatus()
    void loadPapers('')
  }, [refreshStatus, loadPapers])

  useEffect(() => {
    if (tab === 'papers' && papersSub === 'alerts' && alerts.length === 0) {
      void loadAlerts()
    } else if (tab === 'gpu' && gpuNodes.length === 0) {
      void Promise.all([
        fetchGpuNodes(fetcher).then(res => setGpuNodes(res.nodes ?? [])),
        fetchGpuWatchdog(fetcher).then(res => setGpuWatchdog(res)),
      ]).catch((err: unknown) => {
        setGpuError(err instanceof Error ? err.message : String(err))
      })
    } else if (tab === 'quota' && quotaPools.length === 0) {
      void fetchQuotaOverview(fetcher)
        .then((res) => {
          setQuotaPools(res.pools ?? [])
          setQuotaError(null)
        })
        .catch((err: unknown) => {
          setQuotaError(err instanceof Error ? err.message : String(err))
        })
    }
  }, [tab, papersSub, alerts.length, gpuNodes.length, quotaPools.length, fetcher, loadAlerts])

  const handlePaperSearch = (e: FormEvent): void => {
    e.preventDefault()
    void loadPapers(paperQuery)
  }

  const handleManualGpuProbe = async (): Promise<void> => {
    if (gpuProbing) return
    setGpuProbing(true)
    setGpuError(null)
    try {
      const overview = await probeGpuClusterOnce(fetcher)
      setGpuProbeResult(overview)
    } catch (err) {
      setGpuError(err instanceof Error ? err.message : String(err))
    } finally {
      setGpuProbing(false)
    }
  }

  const handleReconnectMcp = async (): Promise<void> => {
    if (reconnecting) return
    setReconnecting(true)
    try {
      const nextMcp = await reconnectMcp(fetcher)
      setBridgeStatus(prev => prev === null ? prev : { ...prev, mcp: nextMcp })
    } finally {
      setReconnecting(false)
    }
  }

  const backendReachable = bridgeStatus?.backend.reachable ?? false
  const mcpState = bridgeStatus?.mcp.state ?? 'unavailable'
  const mcpLabel = mcpState === 'connected'
    ? t('status.mcpConnected', { count: String(bridgeStatus?.mcp.toolsCount ?? 0) })
    : mcpState === 'connecting' || mcpState === 'reconnecting'
      ? t('status.mcpConnecting')
      : t('status.mcpUnavailable')
  const bjWindow = getBeijingWindowInfo()
  const backendUrl = bridgeStatus?.backend.url ?? 'http://127.0.0.1:7860'

  return (
    <div className={css.page}>
      <div className={css.content}>
        <header className={css.header}>
          <div className={css.titleGroup}>
            <h1>{t('title')}</h1>
            <p className={css.subtitle}>{t('subtitle')}</p>
          </div>
          <div className={css.headerActions}>
            <button
              type="button"
              className={css.btn}
              onClick={() => { void refreshStatus() }}
              disabled={statusLoading}
            >
              {t('action.refresh')}
            </button>
            <a
              className={css.btn}
              href={backendUrl}
              target="_blank"
              rel="noreferrer"
            >
              {t('action.openClassic')}
            </a>
          </div>
        </header>

        <div className={css.statusStrip}>
          <span className={clsx(css.pill, backendReachable ? css.pillOk : css.pillOff)}>
            {backendReachable ? t('status.backendOnline') : t('status.backendOffline')}
          </span>
          <span
            className={clsx(
              css.pill,
              mcpState === 'connected'
                ? css.pillOk
                : (mcpState === 'connecting' || mcpState === 'reconnecting')
                  ? css.pillWarn
                  : css.pillOff,
            )}
          >
            {mcpLabel}
          </span>
          {paperStats && (
            <span className={css.meta}>
              {t('papers.stats', {
                papers: String(paperStats.papers),
                chunks: String(paperStats.chunks),
                fulltext: String(paperStats.with_fulltext ?? 0),
              })}
            </span>
          )}
        </div>

        {bridgeStatus !== null && !backendReachable && (
          <div className={css.banner} role="status">
            <span className={css.bannerTitle}>{t('offline.title')}</span>
            <span className={css.bannerBody}>{t('offline.desc')}</span>
          </div>
        )}

        <nav className={css.tabs} aria-label={t('title')}>
          {(['papers', 'gpu', 'quota', 'bridge'] as const).map(id => (
            <button
              key={id}
              type="button"
              className={clsx(css.tab, tab === id && css.tabActive)}
              onClick={() => setTab(id)}
            >
              {t(`tab.${id}`)}
            </button>
          ))}
        </nav>

        {tab === 'papers' && (
          <section className={css.cardList}>
            <div className={css.searchBar}>
              <div className={css.subSwitch}>
                <button
                  type="button"
                  className={clsx(css.subSwitchBtn, papersSub === 'library' && css.subSwitchBtnActive)}
                  onClick={() => setPapersSub('library')}
                >
                  {t('papers.sub.library')}
                </button>
                <button
                  type="button"
                  className={clsx(css.subSwitchBtn, papersSub === 'alerts' && css.subSwitchBtnActive)}
                  onClick={() => setPapersSub('alerts')}
                >
                  {t('papers.sub.alerts')}
                </button>
              </div>
              {papersSub === 'library' && (
                <form className={css.searchBar} onSubmit={handlePaperSearch} style={{ flex: 1 }}>
                  <input
                    className={css.searchInput}
                    type="search"
                    value={paperQuery}
                    onChange={e => setPaperQuery(e.target.value)}
                    placeholder={t('papers.searchPlaceholder')}
                  />
                  <button type="submit" className={clsx(css.btn, css.btnPrimary)} disabled={papersLoading}>
                    {t('papers.searchButton')}
                  </button>
                </form>
              )}
            </div>

            {papersSub === 'library' && (
              papers.length === 0
                ? <div className={css.card}><span className={css.meta}>{t('papers.empty')}</span></div>
                : papers.map(paper => (
                  <article key={paper.id} className={css.card}>
                    <div className={css.cardHeader}>
                      <div>
                        <h3 className={css.cardTitle}>{paper.title}</h3>
                        <div className={css.meta}>
                          {paper.id}
                          {paper.year ? ` · ${String(paper.year)}` : ''}
                          {paper.authors?.length ? ` · ${paper.authors.slice(0, 3).join(', ')}` : ''}
                        </div>
                      </div>
                      <button
                        type="button"
                        className={clsx(css.btn, css.btnPrimary)}
                        onClick={() => onStartChat(t('papers.promptTemplate', { title: paper.title, id: paper.id }))}
                      >
                        {t('papers.askInChat')}
                      </button>
                    </div>
                    {paper.abstract && <p className={css.excerpt}>{paper.abstract}</p>}
                  </article>
                ))
            )}

            {papersSub === 'alerts' && (
              alerts.length === 0
                ? <div className={css.card}><span className={css.meta}>{t('papers.alertsEmpty')}</span></div>
                : alerts.map(alert => (
                  <article key={alert.id} className={css.card}>
                    <div className={css.cardHeader}>
                      <div>
                        <h3 className={css.cardTitle}>{alert.title}</h3>
                        <div className={css.meta}>
                          {alert.id}
                          {alert.published ? ` · ${alert.published}` : ''}
                          {alert.analysis?.relevance ? ` · ${alert.analysis.relevance}` : ''}
                        </div>
                      </div>
                      <button
                        type="button"
                        className={clsx(css.btn, css.btnPrimary)}
                        onClick={() => onStartChat(t('papers.promptTemplate', { title: alert.title, id: alert.id }))}
                      >
                        {t('papers.askInChat')}
                      </button>
                    </div>
                    {alert.analysis?.note && <p className={css.excerpt}>{alert.analysis.note}</p>}
                  </article>
                ))
            )}
          </section>
        )}

        {tab === 'gpu' && (
          <section className={css.cardList}>
            <div className={css.banner}>
              <span className={css.bannerTitle}>{t('gpu.antibanTitle')}</span>
              <span className={css.bannerBody}>{t('gpu.antibanDesc')}</span>
            </div>
            <div className={css.headerActions}>
              <button
                type="button"
                className={clsx(css.btn, css.btnPrimary)}
                disabled={gpuProbing}
                onClick={() => { void handleManualGpuProbe() }}
              >
                {gpuProbing ? t('gpu.probing') : t('gpu.probeOnce')}
              </button>
              {gpuWatchdog?.runtime && (
                <span className={css.meta}>
                  {t('gpu.watchdogStatus', {
                    status: gpuWatchdog.config?.enabled ? 'enabled' : 'standby',
                  })}
                </span>
              )}
            </div>
            {gpuError && <div className={css.card}><span className={css.meta}>{gpuError}</span></div>}
            {gpuProbeResult === null && (
              <div className={css.card}><span className={css.meta}>{t('gpu.probeEmpty')}</span></div>
            )}
            {gpuProbeResult !== null && (
              <div className={css.card}>
                <pre style={{ margin: 0, fontSize: 12, overflowX: 'auto' }}>
                  {JSON.stringify(gpuProbeResult, null, 2)}
                </pre>
              </div>
            )}
            <div className={css.cardGrid}>
              {gpuNodes.map(node => (
                <article key={node.alias} className={css.card}>
                  <div className={css.cardHeader}>
                    <h3 className={css.cardTitle}>{node.label || node.alias}</h3>
                    <span className={clsx(css.pill, node.banned ? css.pillOff : css.pillOk)}>
                      {node.banned ? t('gpu.banned') : t('gpu.ready')}
                    </span>
                  </div>
                  <span className={css.meta}>{node.notes || node.alias}</span>
                </article>
              ))}
            </div>
          </section>
        )}

        {tab === 'quota' && (
          <section className={css.cardList}>
            <div className={css.banner}>
              <span className={css.bannerTitle}>
                {t(`quota.window${bjWindow.kind === 'offpeak' ? 'Offpeak' : bjWindow.kind === 'avoid' ? 'Avoid' : 'Daytime'}`, {
                  time: bjWindow.time,
                })}
              </span>
            </div>
            {quotaError && <div className={css.card}><span className={css.meta}>{quotaError}</span></div>}
            <div className={css.cardGrid}>
              {quotaPools.map((pool) => {
                const used = pool.live?.used_pct
                const remaining = pool.live?.remaining_pct
                const hasPct = typeof used === 'number' && typeof remaining === 'number'
                return (
                  <article key={pool.id} className={css.card}>
                    <div className={css.cardHeader}>
                      <div>
                        <h3 className={css.cardTitle}>{pool.name}</h3>
                        <span className={css.meta}>
                          {pool.priority_label ? `${pool.priority_label} · ` : ''}
                          {pool.role_label || pool.model_hint || pool.id}
                        </span>
                      </div>
                      {pool.mode && <span className={css.pill}>{pool.mode}</span>}
                    </div>
                    {pool.role_description && <p className={css.excerpt}>{pool.role_description}</p>}
                    {hasPct ? (
                      <>
                        <div className={css.progressTrack}>
                          <div className={css.progressFill} style={{ width: `${Math.min(100, Math.max(0, used))}%` }} />
                        </div>
                        <span className={css.meta}>
                          {t('quota.usedPct', { used: String(used), remaining: String(remaining) })}
                        </span>
                      </>
                    ) : (
                      <span className={css.meta}>{t('quota.noLive')}</span>
                    )}
                  </article>
                )
              })}
            </div>
          </section>
        )}

        {tab === 'bridge' && (
          <section className={css.cardList}>
            <div className={css.cardGrid}>
              <article className={css.card}>
                <h3 className={css.cardTitle}>{t('bridge.backendCard')}</h3>
                <span className={css.meta}>{bridgeStatus?.backend.summary || bridgeStatus?.backend.error || backendUrl}</span>
                {bridgeStatus?.backend.modelSummary && (
                  <span className={css.meta}>{bridgeStatus.backend.modelSummary}</span>
                )}
              </article>
              <article className={css.card}>
                <div className={css.cardHeader}>
                  <h3 className={css.cardTitle}>{t('bridge.mcpCard')}</h3>
                  <button
                    type="button"
                    className={css.btn}
                    disabled={reconnecting}
                    onClick={() => { void handleReconnectMcp() }}
                  >
                    {reconnecting ? t('bridge.reconnecting') : t('bridge.reconnect')}
                  </button>
                </div>
                <span className={css.meta}>
                  {mcpLabel}
                  {bridgeStatus?.mcp.port ? ` · 127.0.0.1:${String(bridgeStatus.mcp.port)}` : ''}
                </span>
                {bridgeStatus?.mcp.detail && <span className={css.meta}>{bridgeStatus.mcp.detail}</span>}
              </article>
            </div>

            <article className={css.card}>
              <h3 className={css.cardTitle}>{t('cli.title')}</h3>
              <p className={css.meta} style={{ margin: 0 }}>{t('cli.desc')}</p>
              <div className={css.cardGrid}>
                {(bridgeStatus?.cliProviders ?? []).map(item => (
                  <div key={item.id} className={css.card}>
                    <div className={css.cardHeader}>
                      <strong className={css.cardTitle}>{item.displayName}</strong>
                      <span className={clsx(css.pill, item.ready ? css.pillOk : css.pillOff)}>
                        {item.ready
                          ? t('cli.ready', { count: String(item.modelsCount) })
                          : t('cli.notInstalled')}
                      </span>
                    </div>
                    {item.accountSummary && <span className={css.meta}>{item.accountSummary}</span>}
                    {item.note && <span className={css.meta}>{item.note}</span>}
                  </div>
                ))}
              </div>
            </article>

            <article className={css.card}>
              <h3 className={css.cardTitle}>{t('bridge.toolsTitle')}</h3>
              <div className={css.toolTags}>
                {(bridgeStatus?.mcp.toolNames ?? []).map(tool => (
                  <span key={tool} className={css.toolTag}>{tool}</span>
                ))}
              </div>
            </article>

            <h3 className={css.cardTitle}>{t('bridge.quickPrompts')}</h3>
            <div className={css.cardGrid}>
              {(['search', 'matrix', 'audit', 'idea'] as const).map(kind => (
                <article key={kind} className={css.card}>
                  <div className={css.cardHeader}>
                    <h4 className={css.cardTitle}>{t(`prompt.${kind}.title`)}</h4>
                    <button
                      type="button"
                      className={clsx(css.btn, css.btnPrimary)}
                      onClick={() => onStartChat(t(`prompt.${kind}.body`))}
                    >
                      {t('papers.askInChat')}
                    </button>
                  </div>
                  <p className={css.excerpt}>{t(`prompt.${kind}.body`)}</p>
                </article>
              ))}
            </div>
          </section>
        )}
      </div>
    </div>
  )
}
