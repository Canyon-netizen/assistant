/** Main panel for the Nexus Research Workbench sidebar entry. */
import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import clsx from 'clsx'
import type { InjectFace, PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import type {
  NexusBridgeStatus,
  NexusGpuClusterOverviewResponse,
  NexusGpuNodeItem,
  NexusGpuWatchdogResponse,
  NexusGroupMeetingPacketItem,
  NexusImConnectorState,
  NexusManuscriptAuditResult,
  NexusManuscriptItem,
  NexusMeetingDeckItem,
  NexusPaperAlertItem,
  NexusPaperDigestResponse,
  NexusPaperItem,
  NexusPaperStatsResponse,
  NexusPaperZhCacheResponse,
  NexusPaperZhTranslation,
  NexusProactiveReportItem,
  NexusQuotaPoolItem,
} from '@nexus/dsh-host-nexus-bridge/shared'
import {
  auditManuscript,
  fetchBridgeStatus,
  fetchGpuNodes,
  fetchGpuWatchdog,
  fetchGroupMeetingPackets,
  fetchImConnectorsStatus,
  fetchManuscripts,
  fetchMeetingDecks,
  fetchPaperAlerts,
  fetchPaperDetail,
  fetchPaperDigest,
  fetchPapers,
  fetchPaperStats,
  fetchPaperZhCache,
  fetchProactiveReports,
  fetchQuotaOverview,
  generatePaperDigest,
  probeGpuClusterOnce,
  reconnectMcp,
  translatePapersToZh,
  type Fetcher,
} from './api.ts'
import { HomeTasksTab } from './tabs/HomeTasksTab.tsx'
import { ImBotTab } from './tabs/ImBotTab.tsx'
import { ProjectsTab } from './tabs/ProjectsTab.tsx'
import css from './NexusWorkbenchPage.module.css'

export interface NexusWorkbenchInjected {
  readonly onStartChat: (prompt: string) => void
  readonly fetcher?: Fetcher
}

export type NexusWorkbenchPageProps = InjectFace<NexusWorkbenchInjected>
  & PropsLocale<'nexus.workbench'>

type WorkbenchTab = 'home' | 'projects' | 'papers' | 'studio' | 'im' | 'gpu' | 'quota' | 'bridge'
type PapersSubView = 'library' | 'alerts'

interface PaperDetailState {
  readonly loading: boolean
  readonly generatingDigest?: boolean | undefined
  readonly detail?: NexusPaperItem | undefined
  readonly digest?: NexusPaperDigestResponse | undefined
  readonly error?: string | undefined
}

function hasCjkText(text: string | undefined): boolean {
  if (!text) return false
  const matches = text.match(/[\u4e00-\u9fff]/g)
  return Boolean(matches && matches.length >= 12)
}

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

function formatCompactTokens(tokens: number | null | undefined): string {
  if (typeof tokens !== 'number' || !Number.isFinite(tokens)) return '0'
  if (tokens >= 1_000_000_000) return `${(tokens / 1_000_000_000).toFixed(2)}B`
  if (tokens >= 1_000_000) return `${(tokens / 1_000_000).toFixed(1)}M`
  if (tokens >= 1_000) return `${(tokens / 1_000).toFixed(1)}K`
  return String(tokens)
}

function formatResetTime(iso: string | null | undefined): string {
  if (!iso) return ''
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  return date.toLocaleString('zh-CN', { hour12: false, month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' })
}

export function NexusWorkbenchPage({ onStartChat, fetcher = fetch, t }: NexusWorkbenchPageProps) {
  const [tab, setTab] = useState<WorkbenchTab>('papers')
  const [bridgeStatus, setBridgeStatus] = useState<NexusBridgeStatus | null>(null)
  const [statusLoading, setStatusLoading] = useState(false)

  // Papers state
  const [papersSub, setPapersSub] = useState<PapersSubView>('library')
  const [paperQuery, setPaperQuery] = useState('')
  const [arxivImport, setArxivImport] = useState('')
  const [papers, setPapers] = useState<readonly NexusPaperItem[]>([])
  const [paperStats, setPaperStats] = useState<NexusPaperStatsResponse | null>(null)
  const [alerts, setAlerts] = useState<readonly NexusPaperAlertItem[]>([])
  const [papersLoading, setPapersLoading] = useState(false)
  const [expandedPaperId, setExpandedPaperId] = useState<string | null>(null)
  const [paperDetailsById, setPaperDetailsById] = useState<Readonly<Record<string, PaperDetailState>>>({})
  const [zhById, setZhById] = useState<Readonly<Record<string, NexusPaperZhTranslation>>>({})
  const [showOriginalById, setShowOriginalById] = useState<Readonly<Record<string, boolean>>>({})
  const [translatingBatch, setTranslatingBatch] = useState(false)
  const attemptedTranslateRef = useRef<Set<string>>(new Set())

  // Studio state (Paper Studio + Meeting/Reports + IM Connectors)
  const [studioLoaded, setStudioLoaded] = useState(false)
  const [studioLoading, setStudioLoading] = useState(false)
  const [manuscripts, setManuscripts] = useState<readonly NexusManuscriptItem[]>([])
  const [auditingIds, setAuditingIds] = useState<Readonly<Record<string, boolean>>>({})
  const [auditsById, setAuditsById] = useState<Readonly<Record<string, NexusManuscriptAuditResult>>>({})
  const [packets, setPackets] = useState<readonly NexusGroupMeetingPacketItem[]>([])
  const [decks, setDecks] = useState<readonly NexusMeetingDeckItem[]>([])
  const [reports, setReports] = useState<readonly NexusProactiveReportItem[]>([])
  const [connectors, setConnectors] = useState<Readonly<Record<string, NexusImConnectorState>>>({})

  // GPU state (strictly read-only on open; probe only on explicit button click)
  const [gpuNodes, setGpuNodes] = useState<readonly NexusGpuNodeItem[]>([])
  const [gpuWatchdog, setGpuWatchdog] = useState<NexusGpuWatchdogResponse | null>(null)
  const [gpuProbeResult, setGpuProbeResult] = useState<NexusGpuClusterOverviewResponse | null>(null)
  const [gpuProbing, setGpuProbing] = useState(false)
  const [gpuError, setGpuError] = useState<string | null>(null)

  // Quota state
  const [quotaPools, setQuotaPools] = useState<readonly NexusQuotaPoolItem[]>([])
  const [quotaLoading, setQuotaLoading] = useState(false)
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

  const translateBatch = useCallback(async (items: readonly NexusPaperItem[]) => {
    const candidates = items
      .filter(p => Boolean(p.abstract || p.title) && !hasCjkText(p.abstract))
      .slice(0, 6)
    if (candidates.length === 0) return
    for (const item of candidates) attemptedTranslateRef.current.add(item.id)
    setTranslatingBatch(true)
    try {
      const res = await translatePapersToZh(
        candidates.map(p => ({ id: p.id, title: p.title, abstract: p.abstract ?? '' })),
        fetcher,
      )
      if (Object.keys(res.translations).length > 0) {
        setZhById(prev => ({ ...prev, ...res.translations }))
      }
    } catch {
      // Keep original English abstract if translation fails or backend route unavailable
    } finally {
      setTranslatingBatch(false)
    }
  }, [fetcher])

  const loadPapers = useCallback(async (queryText: string) => {
    setPapersLoading(true)
    try {
      const [listRes, statsRes] = await Promise.all([
        fetchPapers(fetcher, queryText, 24),
        fetchPaperStats(fetcher).catch(() => null),
      ])
      const loadedPapers = listRes.papers ?? []
      setPapers(loadedPapers)
      if (statsRes) setPaperStats(statsRes)

      if (loadedPapers.length > 0) {
        const ids = loadedPapers.map(p => p.id)
        const cached = await fetchPaperZhCache(ids, fetcher)
          .catch((): NexusPaperZhCacheResponse => ({ translations: {} }))
        if (Object.keys(cached.translations).length > 0) {
          setZhById(prev => ({ ...prev, ...cached.translations }))
        }
        const uncached = loadedPapers.filter(
          p => !cached.translations[p.id] && !hasCjkText(p.abstract) && !attemptedTranslateRef.current.has(p.id),
        )
        if (uncached.length > 0) {
          void translateBatch(uncached)
        }
      }
    } catch {
      setPapers([])
    } finally {
      setPapersLoading(false)
    }
  }, [fetcher, translateBatch])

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

  const loadStudio = useCallback(async () => {
    setStudioLoading(true)
    try {
      const [msRes, pktRes, deckRes, repRes, imRes] = await Promise.allSettled([
        fetchManuscripts(fetcher),
        fetchGroupMeetingPackets(fetcher),
        fetchMeetingDecks(fetcher),
        fetchProactiveReports(fetcher),
        fetchImConnectorsStatus(fetcher),
      ])
      if (msRes.status === 'fulfilled') setManuscripts(msRes.value.manuscripts ?? [])
      if (pktRes.status === 'fulfilled') setPackets(pktRes.value.items ?? [])
      if (deckRes.status === 'fulfilled') setDecks(deckRes.value.items ?? [])
      if (repRes.status === 'fulfilled') setReports(repRes.value.reports ?? [])
      if (imRes.status === 'fulfilled') setConnectors(imRes.value.connectors ?? {})
      setStudioLoaded(true)
    } finally {
      setStudioLoading(false)
    }
  }, [fetcher])

  const loadQuota = useCallback(async () => {
    setQuotaLoading(true)
    try {
      const res = await fetchQuotaOverview(fetcher)
      setQuotaPools(res.pools ?? [])
      setQuotaError(null)
    } catch (err) {
      setQuotaError(err instanceof Error ? err.message : String(err))
    } finally {
      setQuotaLoading(false)
    }
  }, [fetcher])

  useEffect(() => {
    void refreshStatus()
    void loadPapers('')
  }, [refreshStatus, loadPapers])

  useEffect(() => {
    if (tab === 'papers' && papersSub === 'alerts' && alerts.length === 0) {
      void loadAlerts()
    } else if (tab === 'studio' && !studioLoaded) {
      void loadStudio()
    } else if (tab === 'gpu' && gpuNodes.length === 0) {
      void Promise.all([
        fetchGpuNodes(fetcher).then(res => setGpuNodes(res.nodes ?? [])),
        fetchGpuWatchdog(fetcher).then(res => setGpuWatchdog(res)),
      ]).catch((err: unknown) => {
        setGpuError(err instanceof Error ? err.message : String(err))
      })
    } else if (tab === 'quota' && quotaPools.length === 0) {
      void loadQuota()
    }
  }, [
    tab,
    papersSub,
    alerts.length,
    studioLoaded,
    gpuNodes.length,
    quotaPools.length,
    fetcher,
    loadAlerts,
    loadStudio,
    loadQuota,
  ])

  const handlePaperSearch = (e: FormEvent): void => {
    e.preventDefault()
    void loadPapers(paperQuery)
  }

  const handleArxivImport = (e: FormEvent): void => {
    e.preventDefault()
    const target = arxivImport.trim()
    if (!target) return
    onStartChat(t('papers.importPromptTemplate', { arxiv: target }))
    setArxivImport('')
  }

  const handleTogglePaperDetail = async (paperId: string): Promise<void> => {
    if (expandedPaperId === paperId) {
      setExpandedPaperId(null)
      return
    }
    setExpandedPaperId(paperId)
    const existing = paperDetailsById[paperId]
    if (existing && (existing.loading || existing.detail !== undefined)) return

    setPaperDetailsById(prev => ({ ...prev, [paperId]: { loading: true } }))
    try {
      const [detail, digest] = await Promise.all([
        fetchPaperDetail(paperId, fetcher),
        fetchPaperDigest(paperId, fetcher).catch(() => undefined),
      ])
      setPaperDetailsById(prev => ({ ...prev, [paperId]: { loading: false, detail, digest } }))
    } catch (err) {
      setPaperDetailsById(prev => ({
        ...prev,
        [paperId]: { loading: false, error: err instanceof Error ? err.message : String(err) },
      }))
    }
  }

  const handleGenerateDigest = async (paperId: string): Promise<void> => {
    const current = paperDetailsById[paperId]
    if (current?.generatingDigest) return
    setPaperDetailsById(prev => ({
      ...prev,
      [paperId]: { ...(prev[paperId] ?? { loading: false }), generatingDigest: true },
    }))
    try {
      const digest = await generatePaperDigest(paperId, fetcher)
      setPaperDetailsById(prev => ({
        ...prev,
        [paperId]: { ...(prev[paperId] ?? { loading: false }), generatingDigest: false, digest },
      }))
    } catch (err) {
      setPaperDetailsById(prev => ({
        ...prev,
        [paperId]: {
          ...(prev[paperId] ?? { loading: false }),
          generatingDigest: false,
          error: err instanceof Error ? err.message : String(err),
        },
      }))
    }
  }

  const handleAuditManuscript = async (msId: string): Promise<void> => {
    if (auditingIds[msId]) return
    setAuditingIds(prev => ({ ...prev, [msId]: true }))
    try {
      const res = await auditManuscript(msId, fetcher)
      setAuditsById(prev => ({ ...prev, [msId]: res.audit }))
    } finally {
      setAuditingIds(prev => ({ ...prev, [msId]: false }))
    }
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
    : (mcpState === 'connecting' || mcpState === 'reconnecting')
      ? t('status.mcpConnecting')
      : t('status.mcpUnavailable')
  const bjWindow = getBeijingWindowInfo()
  const backendUrl = bridgeStatus?.backend.url ?? 'http://127.0.0.1:7860'
  const indexedFulltext = paperStats?.body_grades?.body ?? paperStats?.with_fulltext ?? 0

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
                fulltext: String(indexedFulltext),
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
          {(['home', 'projects', 'papers', 'studio', 'im', 'gpu', 'quota', 'bridge'] as const).map(id => (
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

        {tab === 'home' && <HomeTasksTab fetcher={fetcher} t={t} />}

        {tab === 'projects' && <ProjectsTab fetcher={fetcher} onStartChat={onStartChat} t={t} />}

        {tab === 'im' && <ImBotTab fetcher={fetcher} t={t} />}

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
              {papersSub === 'library' ? (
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
              ) : (
                <button
                  type="button"
                  className={css.btn}
                  disabled={papersLoading}
                  onClick={() => { void loadAlerts() }}
                >
                  {t('papers.alertsRefresh')}
                </button>
              )}
            </div>

            {papersSub === 'library' && (
              <form className={css.searchBar} onSubmit={handleArxivImport}>
                <input
                  className={css.searchInput}
                  type="text"
                  value={arxivImport}
                  onChange={e => setArxivImport(e.target.value)}
                  placeholder={t('papers.importPlaceholder')}
                />
                <button type="submit" className={css.btn} disabled={!arxivImport.trim()}>
                  {t('papers.importButton')}
                </button>
                <button
                  type="button"
                  className={css.btn}
                  disabled={translatingBatch || papers.length === 0}
                  onClick={() => {
                    const next = papers.filter(p => !zhById[p.id] && !hasCjkText(p.abstract))
                    void translateBatch(next)
                  }}
                >
                  {translatingBatch ? t('papers.translating') : t('papers.translatePage')}
                </button>
              </form>
            )}

            {papersSub === 'library' && (
              papers.length === 0
                ? <div className={css.card}><span className={css.meta}>{t('papers.empty')}</span></div>
                : papers.map((paper) => {
                  const isOpen = expandedPaperId === paper.id
                  const detailState = paperDetailsById[paper.id]
                  const detailPaper = detailState?.detail ?? paper
                  const zhEntry = zhById[paper.id]
                  const showOriginal = Boolean(showOriginalById[paper.id])
                  const displayTitle = (!showOriginal && (zhEntry?.titleZh || paper.title_zh)) || paper.title
                  const displayAbstract = (!showOriginal && zhEntry?.abstractZh) || detailPaper.abstract || paper.abstract
                  const hasZh = Boolean(zhEntry?.abstractZh)
                  const digestContent = detailState?.digest?.record?.digest

                  return (
                    <article key={paper.id} className={css.card}>
                      <div className={css.cardHeader}>
                        <div className={css.cardMain}>
                          <h3 className={css.cardTitle}>{displayTitle}</h3>
                          {!showOriginal && (zhEntry?.titleZh || paper.title_zh) && displayTitle !== paper.title && (
                            <div className={css.meta}>{paper.title}</div>
                          )}
                          <div className={css.meta}>
                            {paper.id}
                            {paper.year ? ` · ${String(paper.year)}` : ''}
                            {paper.authors?.length ? ` · ${paper.authors.slice(0, 3).join(', ')}` : ''}
                          </div>
                        </div>
                        <div className={css.cardActions}>
                          <button
                            type="button"
                            className={css.btn}
                            onClick={() => { void handleTogglePaperDetail(paper.id) }}
                          >
                            {isOpen ? t('papers.detailHide') : t('papers.detailShow')}
                          </button>
                          <button
                            type="button"
                            className={clsx(css.btn, css.btnPrimary)}
                            onClick={() => onStartChat(t('papers.promptTemplate', { title: paper.title, id: paper.id }))}
                          >
                            {t('papers.askInChat')}
                          </button>
                        </div>
                      </div>
                      {displayAbstract && !isOpen && <p className={css.excerpt}>{displayAbstract}</p>}
                      {isOpen && (
                        <div className={css.detailDrawer}>
                          {detailState?.loading && <span className={css.meta}>{t('papers.detailLoading')}</span>}
                          {detailState?.error && <span className={css.meta}>{detailState.error}</span>}
                          {displayAbstract && <p className={css.fullAbstract}>{displayAbstract}</p>}
                          <div className={css.badgeRow}>
                            {hasZh && (
                              <span className={clsx(css.pill, css.pillOk)}>{t('papers.zhBadge')}</span>
                            )}
                            {hasZh ? (
                              <button
                                type="button"
                                className={css.btn}
                                onClick={() => setShowOriginalById(prev => ({ ...prev, [paper.id]: !showOriginal }))}
                              >
                                {showOriginal ? t('papers.showChinese') : t('papers.showOriginal')}
                              </button>
                            ) : (
                              <button
                                type="button"
                                className={css.btn}
                                disabled={translatingBatch}
                                onClick={() => { void translateBatch([detailPaper]) }}
                              >
                                {translatingBatch ? t('papers.translating') : t('papers.translateOne')}
                              </button>
                            )}
                            <button
                              type="button"
                              className={css.btn}
                              disabled={Boolean(detailState?.generatingDigest)}
                              onClick={() => { void handleGenerateDigest(paper.id) }}
                            >
                              {detailState?.generatingDigest ? t('papers.genDigestLoading') : t('papers.genDigestBtn')}
                            </button>
                            {detailPaper.categories?.slice(0, 5).map(cat => (
                              <span key={cat} className={css.toolTag}>{cat}</span>
                            ))}
                            {detailPaper.url && (
                              <a className={css.btn} href={detailPaper.url} target="_blank" rel="noreferrer">
                                {t('papers.openArxiv')}
                              </a>
                            )}
                          </div>
                          {digestContent && (
                            <div className={css.digestBox}>
                              {digestContent.tldr && (
                                <p><strong>{t('papers.digestTldr')}：</strong>{digestContent.tldr}</p>
                              )}
                              {digestContent.problem && (
                                <p><strong>{t('papers.digestProblem')}：</strong>{digestContent.problem}</p>
                              )}
                              {digestContent.method && (
                                <p><strong>{t('papers.digestMethod')}：</strong>{digestContent.method}</p>
                              )}
                              {digestContent.findings && digestContent.findings.length > 0 && (
                                <p>
                                  <strong>{t('papers.digestFindings')}：</strong>
                                  {digestContent.findings.slice(0, 3).map(f => f.claim).filter(Boolean).join('；')}
                                </p>
                              )}
                            </div>
                          )}
                        </div>
                      )}
                    </article>
                  )
                })
            )}

            {papersSub === 'alerts' && (
              alerts.length === 0
                ? <div className={css.card}><span className={css.meta}>{t('papers.alertsEmpty')}</span></div>
                : alerts.map(alert => (
                  <article key={alert.id} className={css.card}>
                    <div className={css.cardHeader}>
                      <div className={css.cardMain}>
                        <h3 className={css.cardTitle}>{alert.title}</h3>
                        <div className={css.meta}>
                          {alert.id}
                          {alert.published ? ` · ${alert.published}` : ''}
                          {alert.analysis?.relevance ? ` · ${alert.analysis.relevance}` : ''}
                        </div>
                      </div>
                      <div className={css.cardActions}>
                        <button
                          type="button"
                          className={clsx(css.btn, css.btnPrimary)}
                          onClick={() => onStartChat(t('papers.promptTemplate', { title: alert.title, id: alert.id }))}
                        >
                          {t('papers.askInChat')}
                        </button>
                      </div>
                    </div>
                    {alert.analysis?.note && <p className={css.excerpt}>{alert.analysis.note}</p>}
                  </article>
                ))
            )}
          </section>
        )}

        {tab === 'studio' && (
          <section className={css.cardList}>
            <div className={css.headerActions}>
              <h2 className={css.sectionHeading} style={{ flex: 1 }}>{t('studio.manuscriptsTitle')}</h2>
              <button
                type="button"
                className={css.btn}
                disabled={studioLoading}
                onClick={() => { void loadStudio() }}
              >
                {t('studio.refresh')}
              </button>
            </div>

            {manuscripts.length === 0
              ? <div className={css.card}><span className={css.meta}>{t('studio.manuscriptsEmpty')}</span></div>
              : manuscripts.map((ms) => {
                const audit = auditsById[ms.id]
                const isAuditing = Boolean(auditingIds[ms.id])
                const sectionCount = ms.sections ? Object.keys(ms.sections).length : 0
                const auditSummary = audit
                  ? t('studio.auditSummary', {
                    missing: String(audit.citations.missing_keys.length),
                    unused: String(audit.citations.unused_keys.length),
                    placeholders: String(audit.placeholders.length),
                    numeric: String(audit.numerical_consistency.length),
                    claims: String(audit.unsupported_claims.length),
                  })
                  : ''
                return (
                  <article key={ms.id} className={css.card}>
                    <div className={css.cardHeader}>
                      <div className={css.cardMain}>
                        <h3 className={css.cardTitle}>{ms.title}</h3>
                        <span className={css.meta}>
                          {t('studio.manuscriptMeta', {
                            venue: ms.venue || 'Research Manuscript',
                            revision: String(ms.revision ?? 1),
                            sections: String(sectionCount),
                          })}
                        </span>
                      </div>
                      <div className={css.cardActions}>
                        <button
                          type="button"
                          className={css.btn}
                          disabled={isAuditing}
                          onClick={() => { void handleAuditManuscript(ms.id) }}
                        >
                          {isAuditing ? t('studio.auditing') : t('studio.auditBtn')}
                        </button>
                        <button
                          type="button"
                          className={clsx(css.btn, css.btnPrimary)}
                          onClick={() => onStartChat(t('studio.redteamPrompt', {
                            title: ms.title,
                            venue: ms.venue || 'Manuscript',
                            id: ms.id,
                            auditNote: auditSummary ? `最近体检结果：${auditSummary}` : '',
                          }))}
                        >
                          {t('studio.redteamBtn')}
                        </button>
                      </div>
                    </div>
                    {audit && <span className={css.meta}>{auditSummary}</span>}
                  </article>
                )
              })}

            <h2 className={css.sectionHeading}>{t('studio.meetingTitle')}</h2>
            <article className={css.card}>
              <div className={css.cardHeader}>
                <span className={css.meta}>
                  {t('studio.meetingStats', {
                    packets: String(packets.length),
                    decks: String(decks.length),
                  })}
                </span>
                <div className={css.headerActions}>
                  <button
                    type="button"
                    className={clsx(css.btn, css.btnPrimary)}
                    onClick={() => onStartChat(t('studio.genPacketPrompt'))}
                  >
                    {t('studio.genPacketBtn')}
                  </button>
                  <button
                    type="button"
                    className={css.btn}
                    onClick={() => onStartChat(t('studio.genPptxPrompt'))}
                  >
                    {t('studio.genPptxBtn')}
                  </button>
                </div>
              </div>
              {reports.length === 0
                ? <span className={css.meta}>{t('studio.reportsEmpty')}</span>
                : reports.slice(0, 3).map(rep => (
                  <div key={rep.id} className={css.badgeRow}>
                    <span className={css.toolTag}>{rep.date || rep.id}</span>
                    <span className={css.meta}>{rep.summary || rep.status || ''}</span>
                  </div>
                ))}
            </article>

            <h2 className={css.sectionHeading}>{t('studio.imTitle')}</h2>
            <article className={css.card}>
              <div className={css.headerActions}>
                <button
                  type="button"
                  className={clsx(css.btn, css.btnPrimary)}
                  onClick={() => onStartChat(t('studio.imBriefingPrompt'))}
                >
                  {t('studio.imBriefingBtn')}
                </button>
                <button
                  type="button"
                  className={css.btn}
                  onClick={() => setTab('im')}
                >
                  {t('studio.imOpenTabBtn')}
                </button>
              </div>
              <div className={css.cardGrid}>
                {Object.entries(connectors).map(([channel, info]) => (
                  <div key={channel} className={css.card}>
                    <div className={css.cardHeader}>
                      <strong className={css.cardTitle}>{channel.toUpperCase()}</strong>
                      <span className={clsx(css.pill, info.active ? css.pillOk : '')}>{info.state}</span>
                    </div>
                    <span className={css.meta}>
                      {t('studio.imState', {
                        state: info.state,
                        mode: info.mode || 'default',
                        count: String(info.messages_handled ?? 0),
                      })}
                    </span>
                    {info.last_error && <span className={css.meta}>{info.last_error}</span>}
                  </div>
                ))}
              </div>
            </article>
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
                {gpuProbeResult.generated_at && (
                  <span className={css.meta}>
                    {t('gpu.probeSummary', { time: formatResetTime(gpuProbeResult.generated_at) })}
                  </span>
                )}
                {gpuProbeResult.error && <span className={css.meta}>{gpuProbeResult.error}</span>}
                <details className={css.rawDetails}>
                  <summary>{t('gpu.rawJsonToggle')}</summary>
                  <pre>{JSON.stringify(gpuProbeResult, null, 2)}</pre>
                </details>
              </div>
            )}
            <div className={css.cardGrid}>
              {gpuNodes.map(node => (
                <article key={node.alias} className={css.card}>
                  <div className={css.cardHeader}>
                    <h3 className={css.cardTitle}>{node.label || node.alias}</h3>
                    <div className={css.badgeRow}>
                      {node.role_hint && (
                        <span className={css.toolTag}>
                          {node.role_hint === 'fast' ? t('gpu.roleFast') : t('gpu.roleShared')}
                        </span>
                      )}
                      <span className={clsx(css.pill, node.banned ? css.pillOff : css.pillOk)}>
                        {node.banned ? t('gpu.banned') : t('gpu.ready')}
                      </span>
                    </div>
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
            <div className={css.headerActions}>
              <button
                type="button"
                className={css.btn}
                disabled={quotaLoading}
                onClick={() => { void loadQuota() }}
              >
                {t('quota.refresh')}
              </button>
            </div>
            {quotaError && <div className={css.card}><span className={css.meta}>{quotaError}</span></div>}
            <div className={css.cardGrid}>
              {quotaPools.map((pool) => {
                const poolKey = pool.id ?? pool.pool_id ?? pool.name
                const used = pool.live?.used_pct
                const remaining = pool.live?.remaining_pct
                const hasPct = typeof used === 'number' && typeof remaining === 'number'
                const hasMinimaxStats = typeof pool.live?.cache_hit_rate_pct === 'number' || typeof pool.live?.window_total_tokens === 'number'
                const hasAgStats = typeof pool.live?.calls_7d === 'number' || typeof pool.live?.tokens_7d === 'number'
                return (
                  <article key={poolKey} className={css.card}>
                    <div className={css.cardHeader}>
                      <div>
                        <h3 className={css.cardTitle}>{pool.name}</h3>
                        <span className={css.meta}>
                          {pool.priority_label ? `${pool.priority_label} · ` : ''}
                          {pool.role_label || pool.model_hint || poolKey}
                        </span>
                      </div>
                      {pool.mode && <span className={css.pill}>{pool.mode}</span>}
                    </div>
                    {pool.role_description && <p className={css.excerpt}>{pool.role_description}</p>}
                    {hasPct && (
                      <>
                        <div className={css.progressTrack}>
                          <div className={css.progressFill} style={{ width: `${Math.min(100, Math.max(0, used))}%` }} />
                        </div>
                        <span className={css.meta}>
                          {t('quota.usedPct', { used: String(used), remaining: String(remaining) })}
                        </span>
                      </>
                    )}
                    {hasMinimaxStats && (
                      <span className={css.meta}>
                        {t('quota.minimaxLive', {
                          phase: pool.live?.phase || 'IDLE',
                          cache: String(pool.live?.cache_hit_rate_pct ?? 0),
                          tokens: formatCompactTokens(pool.live?.window_total_tokens),
                          deliverables: String(pool.live?.window_deliverables ?? 0),
                        })}
                      </span>
                    )}
                    {hasAgStats && (
                      <span className={css.meta}>
                        {t('quota.agLive', {
                          calls: String(pool.live?.calls_7d ?? 0),
                          tokens: formatCompactTokens(pool.live?.tokens_7d),
                        })}
                      </span>
                    )}
                    {!hasPct && !hasMinimaxStats && !hasAgStats && (
                      <span className={css.meta}>{t('quota.noLive')}</span>
                    )}
                    {pool.live?.next_reset_at && (
                      <span className={css.meta}>
                        {t('quota.resetAt', { time: formatResetTime(pool.live.next_reset_at) })}
                      </span>
                    )}
                  </article>
                )
              })}
            </div>
          </section>
        )}

        {tab === 'bridge' && (
          <section className={css.cardList}>
            <article className={css.card}>
              <h3 className={css.cardTitle}>{t('bridge.tracksTitle')}</h3>
              <p className={css.meta} style={{ margin: 0 }}>{t('bridge.tracksDesc')}</p>
            </article>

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
                    <span className={css.meta}>{t('cli.defaultModel', { model: item.defaultModel })}</span>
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
