/** Main panel for the Nexus Research Workbench sidebar entry. */
import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import clsx from 'clsx'
import type { InjectFace, PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import type {
  NexusArxivPullStatusResponse,
  NexusBridgeStatus,
  NexusGpuClusterOverviewResponse,
  NexusGpuNodeItem,
  NexusGpuWatchdogResponse,
  NexusPaperAlertsResponse,
  NexusPaperDigestResponse,
  NexusPaperItem,
  NexusPapersResponse,
  NexusPaperStatsResponse,
  NexusPaperSubscriptionItem,
  NexusPaperZhCacheResponse,
  NexusPaperZhTranslation,
  NexusQuotaPoolItem,
} from '@nexus/dsh-host-nexus-bridge/shared'
import {
  cancelArxivPull,
  fetchArxivPullStatus,
  fetchBridgeStatus,
  fetchGpuNodes,
  fetchGpuWatchdog,
  fetchPaperAlerts,
  fetchPaperDetail,
  fetchPaperDigest,
  fetchPapers,
  fetchPaperStats,
  fetchPaperSubscriptions,
  fetchPaperZhCache,
  fetchQuotaOverview,
  generatePaperDigest,
  probeGpuClusterOnce,
  reconnectMcp,
  startArxivPull,
  translatePapersToZh,
  type Fetcher,
  type PaperListFilters,
} from './api.ts'
import { BackendSupervisorCard } from './BackendSupervisorCard.tsx'
import { PaperLibraryBadges, PaperLibraryFilters } from './PaperLibraryFilters.tsx'
import { PaperProjectCollector } from './PaperProjectCollector.tsx'
import { PaperResearchRank, PaperResearchRankSummary } from './PaperResearchRanking.tsx'
import { PaperSearchEvidence } from './PaperSearchEvidence.tsx'
import { SupportPanel } from './SupportPanel.tsx'
import type { PlanTarget } from './project-plan-api.ts'
import type { TopicEntry } from './topic-api.ts'
import { AssetsTab } from './tabs/AssetsTab.tsx'
import { BudgetEfficiencySection } from './tabs/BudgetEfficiencySection.tsx'
import type { ProjectTaskFocus } from './project-tasks-api.ts'
import { HomeTasksTab } from './tabs/HomeTasksTab.tsx'
import { IdeasTab } from './tabs/IdeasTab.tsx'
import { ImBotTab } from './tabs/ImBotTab.tsx'
import { ModelSkillsTab } from './tabs/ModelSkillsTab.tsx'
import { OrchestrationTab } from './tabs/OrchestrationTab.tsx'
import { PaperReadingPanel } from './tabs/PaperReadingPanel.tsx'
import type { OpenProjectReadingSession } from './project-reading-session.ts'
import { ProjectsTab } from './tabs/ProjectsTab.tsx'
import { ResearchRadarTab } from './tabs/ResearchRadarTab.tsx'
import { StudioTab } from './tabs/StudioTab.tsx'
import type { ManuscriptDraft } from './tabs/manuscript-draft.ts'
import { TaskReviewPanel } from './TaskReviewPanel.tsx'
import { clearReviewPreparation, emptyReviewDraft, isReviewTaskId, type ReviewDraft } from './task-review-api.ts'
import css from './NexusWorkbenchPage.module.css'

export interface NexusWorkbenchInjected {
  readonly onStartChat: (prompt: string) => void
  readonly onOpenReadingSession?: OpenProjectReadingSession | undefined
  readonly fetcher?: Fetcher
  readonly manuscriptDrafts?: Map<string, ManuscriptDraft>
}

export type NexusWorkbenchPageProps = InjectFace<NexusWorkbenchInjected>
  & PropsLocale<'nexus.workbench'>

const PRIMARY_TABS = ['home', 'projects', 'papers'] as const
const TAB_GROUPS = [
  { id: 'research', tabs: ['radar', 'ideas', 'studio', 'assets'] },
  { id: 'tools', tabs: ['orchestration', 'models', 'im', 'gpu', 'quota', 'bridge'] },
] as const
type WorkbenchTabGroup = typeof TAB_GROUPS[number]
type WorkbenchTab = typeof PRIMARY_TABS[number] | WorkbenchTabGroup['tabs'][number]
type PapersSubView = 'library' | 'alerts' | 'subscriptions'

const BACKEND_STATUS_RETRY_DELAYS_MS = [1000, 2000, 4000, 8000, 16_000] as const

type ProjectNavigation = { readonly version: number } & (
  | { readonly kind: 'plan'; readonly target: PlanTarget }
  | { readonly kind: 'task'; readonly focus: ProjectTaskFocus }
)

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

type PaperAlertLoad =
  | { readonly kind: 'loading' | 'failed' | 'unknown' }
  | { readonly kind: 'loaded'; readonly response: NexusPaperAlertsResponse }

const paperAlertStatuses = new Set(['ok', 'never_scanned', 'degraded', 'error'])

function degradedAlertNotice(scanStatus?: string) {
  switch (scanStatus) {
    case 'paused': return 'papers.alertsPaused'
    case 'no_subscription': return 'papers.alertsNoSubscriptions'
    case 'stopped': return 'papers.alertsStopped'
    default: return 'papers.alertsIncomplete'
  }
}

export function NexusWorkbenchPage({ onStartChat, onOpenReadingSession, fetcher = fetch, manuscriptDrafts, t }: NexusWorkbenchPageProps) {
  const [tab, setTab] = useState<WorkbenchTab>('home')
  const [openTabGroup, setOpenTabGroup] = useState<WorkbenchTabGroup['id']>()
  const localManuscriptDrafts = useRef(new Map<string, ManuscriptDraft>())
  const page = useRef<HTMLDivElement>(null)
  const [radarMounted, setRadarMounted] = useState(false)
  const [projectsMounted, setProjectsMounted] = useState(false)
  const [exploration, setExploration] = useState<{ readonly entry: TopicEntry; readonly version: number }>()
  const [projectNavigation, setProjectNavigation] = useState<ProjectNavigation>()
  const [reviewTaskId, setReviewTaskId] = useState<string>()
  const [reviewDrafts, setReviewDrafts] = useState<Readonly<Record<string, ReviewDraft>>>({})
  const [reviewRefresh, setReviewRefresh] = useState(0)
  const reviewBusy = useRef(false)
  const reviewOpener = useRef<HTMLElement>(null)

  function updateReview(taskId: string, patch: Partial<ReviewDraft>): void {
    setReviewDrafts(current => ({ ...current, [taskId]: { ...(current[taskId] ?? emptyReviewDraft), ...patch } }))
  }

  function openReview(taskId: string, runId?: string): void {
    if (reviewBusy.current || !isReviewTaskId(taskId)) return
    if (document.activeElement instanceof HTMLElement) reviewOpener.current = document.activeElement
    if (runId) {
      setReviewDrafts(current => {
        const draft = current[taskId] ?? emptyReviewDraft
        if (draft.pending || draft.runId === runId) return current
        return { ...current, [taskId]: { ...draft, ...clearReviewPreparation, runId } }
      })
    }
    setReviewTaskId(taskId)
  }
  const [shelfChanges, setShelfChanges] = useState<Readonly<Record<string, number>>>({})
  const [supportOpen, setSupportOpen] = useState(false)
  const [bridgeStatus, setBridgeStatus] = useState<NexusBridgeStatus | null>(null)
  const [statusLoading, setStatusLoading] = useState(true)
  const [statusFailed, setStatusFailed] = useState(false)
  const statusRequest = useRef<AbortController | undefined>(undefined)
  const statusRetryTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const backendReachable = bridgeStatus?.backend.reachable

  // Papers state
  const [papersSub, setPapersSub] = useState<PapersSubView>('library')
  const [paperQuery, setPaperQuery] = useState('')
  const [paperFilters, setPaperFilters] = useState<PaperListFilters>({})
  const [paperFacets, setPaperFacets] = useState<NexusPapersResponse['facets']>()
  const [paperQueryBridge, setPaperQueryBridge] = useState<NexusPapersResponse['zh_bridge']>()
  const [paperHitSummary, setPaperHitSummary] = useState<NexusPapersResponse['hit_summary']>()
  const [paperRanking, setPaperRanking] = useState<Pick<NexusPapersResponse, 'research_rank' | 'research_focus'>>()
  const [arxivImport, setArxivImport] = useState('')
  const [papers, setPapers] = useState<readonly NexusPaperItem[]>([])
  const [paperStats, setPaperStats] = useState<NexusPaperStatsResponse | null>()
  const [alertLoad, setAlertLoad] = useState<PaperAlertLoad>()
  const alertRequestId = useRef(0)
  const [papersLoading, setPapersLoading] = useState(false)
  const [papersFailed, setPapersFailed] = useState(false)
  const [papersDegraded, setPapersDegraded] = useState(false)
  const paperRequestId = useRef(0)
  const lastPaperQuery = useRef('')
  const lastPaperFilters = useRef<PaperListFilters>({})
  const retryPapersAfterRecovery = useRef(false)
  const [expandedPaperId, setExpandedPaperId] = useState<string | null>(null)
  const [paperDetailsById, setPaperDetailsById] = useState<Readonly<Record<string, PaperDetailState>>>({})
  const [zhById, setZhById] = useState<Readonly<Record<string, NexusPaperZhTranslation>>>({})
  const [showOriginalById, setShowOriginalById] = useState<Readonly<Record<string, boolean>>>({})
  const [translatingBatch, setTranslatingBatch] = useState(false)
  const [translationFailed, setTranslationFailed] = useState(false)
  const loadedLibrary = useRef<Fetcher>(undefined)

  // Subscriptions & arXiv pull state
  const [pullStatus, setPullStatus] = useState<NexusArxivPullStatusResponse | null>(null)
  const [subscriptions, setSubscriptions] = useState<readonly NexusPaperSubscriptionItem[]>([])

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

  const refreshStatus = useCallback(async function refresh(attempt = 0): Promise<void> {
    clearTimeout(statusRetryTimer.current)
    statusRequest.current?.abort()
    const request = new AbortController()
    statusRequest.current = request
    setStatusLoading(true)

    let retry = true
    try {
      const next = await fetchBridgeStatus(fetcher, request.signal)
      if (request.signal.aborted) return
      setBridgeStatus(next)
      setStatusFailed(false)
      retry = !next.backend.reachable
    } catch {
      if (!request.signal.aborted) setStatusFailed(true)
    } finally {
      if (!request.signal.aborted) {
        statusRequest.current = undefined
        setStatusLoading(false)
        const delay = BACKEND_STATUS_RETRY_DELAYS_MS[attempt]
        if (retry && delay !== undefined) {
          statusRetryTimer.current = setTimeout(() => { void refresh(attempt + 1) }, delay)
        }
      }
    }
  }, [fetcher])

  const translateBatch = useCallback(async (items: readonly NexusPaperItem[]) => {
    const candidates = items
      .filter(p => Boolean(p.abstract || p.title) && !hasCjkText(p.abstract))
      .slice(0, 6)
    if (candidates.length === 0) return
    setTranslationFailed(false)
    setTranslatingBatch(true)
    try {
      const res = await translatePapersToZh(
        candidates.map(p => ({ id: p.id, title: p.title, abstract: p.abstract ?? '' })),
        fetcher,
      )
      if (Object.keys(res.translations).length > 0) {
        setZhById(prev => ({ ...prev, ...res.translations }))
      } else setTranslationFailed(true)
    } catch {
      setTranslationFailed(true)
    } finally {
      setTranslatingBatch(false)
    }
  }, [fetcher])

  const loadPapers = useCallback(async (queryText: string, filters: PaperListFilters = {}) => {
    const requestId = ++paperRequestId.current
    lastPaperQuery.current = queryText
    lastPaperFilters.current = filters
    setPapersLoading(true)
    setPapersFailed(false)
    setPapersDegraded(false)
    setPaperQueryBridge(undefined)
    setPaperHitSummary(undefined)
    setPaperRanking(undefined)
    setTranslationFailed(false)
    void fetchPaperStats(fetcher).catch(() => null).then(stats => {
      if (requestId === paperRequestId.current) setPaperStats(stats)
    })
    try {
      const listRes = await fetchPapers(fetcher, queryText, 24, filters)
      if (requestId !== paperRequestId.current) return
      const loadedPapers = listRes.papers ?? []
      setPapers(loadedPapers)
      setPaperFacets(listRes.facets)
      setPaperQueryBridge(listRes.zh_bridge)
      setPaperHitSummary(listRes.hit_summary)
      if (listRes.research_rank) setPaperRanking(listRes)
      setPapersDegraded(Boolean(listRes.degraded))
      setPapersLoading(false)

      if (loadedPapers.length > 0) {
        const ids = loadedPapers.map(p => p.id)
        const cached = await fetchPaperZhCache(ids, fetcher)
          .catch((): NexusPaperZhCacheResponse => ({ translations: {} }))
        if (requestId !== paperRequestId.current) return
        const translations = cached?.translations
        if (translations && Object.keys(translations).length > 0) {
          setZhById(prev => ({ ...prev, ...translations }))
        }
      }
    } catch {
      if (requestId === paperRequestId.current) {
        setPapers([])
        setPaperFacets(undefined)
        setPapersFailed(true)
      }
    } finally {
      if (requestId === paperRequestId.current) setPapersLoading(false)
    }
  }, [fetcher])

  const loadAlerts = useCallback(async () => {
    const requestId = ++alertRequestId.current
    setAlertLoad({ kind: 'loading' })
    try {
      const response = await fetchPaperAlerts(fetcher)
      if (requestId !== alertRequestId.current) return
      if (!response || !Array.isArray(response.alerts) || !paperAlertStatuses.has(response.status)) {
        setAlertLoad({ kind: 'unknown' })
      } else {
        setAlertLoad({ kind: 'loaded', response })
      }
    } catch {
      if (requestId === alertRequestId.current) setAlertLoad({ kind: 'failed' })
    }
  }, [fetcher])

  const loadSubscriptions = useCallback(async () => {
    const [pullRes, subRes] = await Promise.allSettled([
      fetchArxivPullStatus(fetcher),
      fetchPaperSubscriptions(fetcher),
    ])
    if (pullRes.status === 'fulfilled') setPullStatus(pullRes.value)
    if (subRes.status === 'fulfilled') setSubscriptions(subRes.value.subscriptions ?? [])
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
    return () => {
      clearTimeout(statusRetryTimer.current)
      statusRequest.current?.abort()
    }
  }, [refreshStatus])

  useEffect(() => {
    if (tab !== 'papers' || papersSub !== 'library' || loadedLibrary.current === fetcher) return
    loadedLibrary.current = fetcher
    void loadPapers('')
  }, [tab, papersSub, fetcher, loadPapers])

  useEffect(() => {
    if (statusFailed) return
    if (backendReachable === false) {
      retryPapersAfterRecovery.current = true
    } else if (backendReachable === true && retryPapersAfterRecovery.current && !papersLoading) {
      retryPapersAfterRecovery.current = false
      if (papersFailed) void loadPapers(lastPaperQuery.current, lastPaperFilters.current)
    }
  }, [backendReachable, loadPapers, papersFailed, papersLoading, statusFailed])

  useEffect(() => {
    if (tab === 'papers' && papersSub === 'alerts' && alertLoad === undefined) {
      void loadAlerts()
    } else if (tab === 'papers' && papersSub === 'subscriptions' && pullStatus === null) {
      void loadSubscriptions()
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
    alertLoad,
    pullStatus,
    gpuNodes.length,
    quotaPools.length,
    fetcher,
    loadAlerts,
    loadSubscriptions,
    loadQuota,
  ])

  const handlePaperSearch = (e: FormEvent): void => {
    e.preventDefault()
    void loadPapers(paperQuery, paperFilters)
  }

  const applyPaperFilters = (filters: PaperListFilters): void => {
    setPaperFilters(filters)
    void loadPapers(paperQuery, filters)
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

  function groupOf(next: WorkbenchTab): WorkbenchTabGroup['id'] | undefined {
    return TAB_GROUPS.find(group => group.tabs.some(id => id === next))?.id
  }

  function selectTab(next: WorkbenchTab): void {
    if (next === 'radar') setRadarMounted(true)
    if (next === 'projects') setProjectsMounted(true)
    setOpenTabGroup(groupOf(next))
    setTab(next)
  }

  function renderTab(id: WorkbenchTab) {
    return <button key={id} type="button" className={clsx(css.tab, tab === id && css.tabActive)}
      aria-pressed={tab === id} onClick={() => selectTab(id)}>{t(`tab.${id}`)}</button>
  }

  function openExploration(entry: TopicEntry): void {
    setExploration(previous => ({ entry, version: (previous?.version ?? 0) + 1 }))
    selectTab('radar')
    if (page.current) page.current.scrollTop = 0
  }

  function openProjectPlans(target?: PlanTarget): void {
    if (target) setProjectNavigation(previous => ({ kind: 'plan', target, version: (previous?.version ?? 0) + 1 }))
    selectTab('projects')
    if (page.current) page.current.scrollTop = 0
  }

  const backendStatusLabel = statusFailed
    ? 'status.backendUnknown'
    : backendReachable === undefined
      ? 'status.backendChecking'
      : backendReachable ? 'status.backendOnline' : 'status.backendOffline'
  const backendPill = backendStatusLabel === 'status.backendOnline'
    ? css.pillOk
    : backendStatusLabel === 'status.backendOffline' ? css.pillOff : css.pillWarn
  const mcpState = bridgeStatus?.mcp.state ?? 'unavailable'
  const mcpLabel = mcpState === 'connected'
    ? t('status.mcpConnected', { count: String(bridgeStatus?.mcp.toolsCount ?? 0) })
    : (mcpState === 'connecting' || mcpState === 'reconnecting')
      ? t('status.mcpConnecting')
      : t('status.mcpUnavailable')
  const bjWindow = getBeijingWindowInfo()
  const indexedFulltext = paperStats?.body_grades?.body
  const statsUnavailable = paperStats === null || paperStats?.degraded === true
  const alertResponse = alertLoad?.kind === 'loaded' ? alertLoad.response : undefined
  const alertsLoading = alertLoad?.kind === 'loading'
  const alertsFailed = alertLoad?.kind === 'failed' || alertResponse?.status === 'error'
  const alertsPartial = alertResponse?.status === 'ok' && alertResponse.partial === true
  const visibleAlerts = alertResponse?.status === 'ok' || alertResponse?.status === 'degraded' ? alertResponse.alerts : []
  const activeGroup = groupOf(tab)
  const unlocalizedPapers = papers.filter(paper => !zhById[paper.id]?.abstractZh && !hasCjkText(paper.abstract))

  return (
    <div className={css.page} ref={page}>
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
              aria-expanded={supportOpen}
              aria-controls="nexus-support-panel"
              onClick={() => setSupportOpen(open => !open)}
            >
              {t('support.title')}
            </button>
            <button
              type="button"
              className={css.btn}
              onClick={() => {
                void refreshStatus()
                if (tab === 'papers' && papersSub === 'library') {
                  void loadPapers(lastPaperQuery.current, lastPaperFilters.current)
                }
              }}
              disabled={statusLoading}
            >
              {t('action.refresh')}
            </button>
          </div>
        </header>

        <div id="nexus-support-panel" hidden={!supportOpen}>
          <SupportPanel fetcher={fetcher} t={t} open={supportOpen} />
        </div>

        <div className={css.statusStrip}>
          <span className={clsx(css.pill, backendPill)} role="status">
            {t(backendStatusLabel)}
          </span>
          {bridgeStatus && !statusFailed && (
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
          )}
          {statsUnavailable ? (
            <span className={css.meta} role="status">
              {t(paperStats?.degraded_kind === 'no_db' ? 'papers.libraryMissing' : 'papers.statsUnavailable')}
            </span>
          ) : paperStats && (
            <span className={css.meta}>
              {t(typeof indexedFulltext === 'number' ? 'papers.stats' : 'papers.statsWithoutBodyCount', {
                papers: String(paperStats.papers),
                chunks: String(paperStats.chunks),
                fulltext: String(indexedFulltext),
              })}
            </span>
          )}
        </div>

        {backendStatusLabel === 'status.backendOffline' && (
          <div className={css.banner}>
            <span className={css.bannerTitle}>{t('offline.title')}</span>
            <span className={css.bannerBody}>{t('offline.desc')}</span>
          </div>
        )}
        {statusFailed && <p className={css.banner} role="status">{t('status.refreshFailed')}</p>}

        <nav aria-label={t('title')}>
          <div className={css.tabs}>
            {PRIMARY_TABS.map(renderTab)}
            {TAB_GROUPS.map(group => (
              <button key={group.id} type="button" className={clsx(css.tab, activeGroup === group.id && css.tabActive)}
                aria-expanded={openTabGroup === group.id} aria-controls={`nexus-tabs-${group.id}`}
                onClick={() => setOpenTabGroup(current => current === group.id ? undefined : group.id)}>
                {t(`navigation.${group.id}`)} <span aria-hidden="true">{openTabGroup === group.id ? '▴' : '▾'}</span>
              </button>
            ))}
          </div>
          {TAB_GROUPS.map(group => (
            <div key={group.id} id={`nexus-tabs-${group.id}`} hidden={openTabGroup !== group.id}>
              <div className={css.tabs}>{group.tabs.map(renderTab)}</div>
            </div>
          ))}
        </nav>

        {reviewTaskId && <TaskReviewPanel key={reviewTaskId} taskId={reviewTaskId} fetcher={fetcher} t={t}
          draft={reviewDrafts[reviewTaskId] ?? emptyReviewDraft}
          onChange={patch => updateReview(reviewTaskId, patch)}
          onBusy={busy => { reviewBusy.current = busy }}
          onClose={() => {
            setReviewTaskId(undefined)
            reviewOpener.current?.focus()
          }}
          onSaved={() => setReviewRefresh(value => value + 1)} />}

        {tab === 'home' && <HomeTasksTab fetcher={fetcher} t={t}
          onReviewTask={openReview} reviewRefresh={reviewRefresh} onOpenProject={(projectId, taskId) => {
          setProjectNavigation(previous => ({
            kind: 'task', focus: { projectId, taskId }, version: (previous?.version ?? 0) + 1,
          }))
          selectTab('projects')
        }} />}

        {projectsMounted && <div hidden={tab !== 'projects'}>
          <ProjectsTab key={projectNavigation?.version}
            fetcher={fetcher} onStartChat={onStartChat} onOpenReadingSession={onOpenReadingSession}
            onExplore={openExploration}
            target={projectNavigation?.kind === 'plan' ? projectNavigation.target : undefined}
            taskFocus={projectNavigation?.kind === 'task' ? projectNavigation.focus : null}
            shelfChanges={shelfChanges} onReviewTask={openReview} reviewRefresh={reviewRefresh} t={t} />
        </div>}

        {tab === 'ideas' && <IdeasTab fetcher={fetcher} onStartChat={onStartChat} onExplore={openExploration} t={t} />}

        {radarMounted && <div hidden={tab !== 'radar'}>
          <ResearchRadarTab fetcher={fetcher} entry={exploration?.entry} entryKey={exploration?.version}
            onOpenPlan={openProjectPlans} onExplore={openExploration} t={t} />
        </div>}

        {tab === 'studio' && (
          <StudioTab
            fetcher={fetcher}
            onStartChat={onStartChat}
            onOpenImTab={() => selectTab('im')}
            manuscriptDrafts={manuscriptDrafts ?? localManuscriptDrafts.current}
            onOpenPlans={openProjectPlans}
            t={t}
          />
        )}

        {tab === 'orchestration' && <OrchestrationTab fetcher={fetcher} onReviewTask={openReview} t={t} />}

        {tab === 'assets' && <AssetsTab fetcher={fetcher} onStartChat={onStartChat} t={t} />}

        {tab === 'models' && <ModelSkillsTab fetcher={fetcher} t={t} />}

        {tab === 'im' && <ImBotTab fetcher={fetcher} t={t} />}

        {tab === 'papers' && (
          <section className={css.cardList} aria-busy={papersSub === 'library' ? papersLoading : alertsLoading}>
            <div className={css.searchBar}>
              <div className={css.subSwitch}>
                <button
                  type="button"
                  className={clsx(css.subSwitchBtn, papersSub === 'library' && css.subSwitchBtnActive)}
                  aria-pressed={papersSub === 'library'}
                  onClick={() => setPapersSub('library')}
                >
                  {t('papers.sub.library')}
                </button>
                <button
                  type="button"
                  className={clsx(css.subSwitchBtn, papersSub === 'alerts' && css.subSwitchBtnActive)}
                  aria-pressed={papersSub === 'alerts'}
                  onClick={() => setPapersSub('alerts')}
                >
                  {t('papers.sub.alerts')}
                </button>
                <button
                  type="button"
                  className={clsx(css.subSwitchBtn, papersSub === 'subscriptions' && css.subSwitchBtnActive)}
                  aria-pressed={papersSub === 'subscriptions'}
                  onClick={() => setPapersSub('subscriptions')}
                >
                  {t('papers.sub.subscriptions')}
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
                    aria-label={t('papers.searchPlaceholder')}
                  />
                  <button type="submit" className={clsx(css.btn, css.btnPrimary)} disabled={papersLoading}>
                    {t('papers.searchButton')}
                  </button>
                </form>
              )}
              {papersSub === 'alerts' && (
                <button
                  type="button"
                  className={css.btn}
                  disabled={alertsLoading}
                  onClick={() => { void loadAlerts() }}
                >
                  {t('papers.alertsRefresh')}
                </button>
              )}
            </div>

            {papersSub === 'library' && (
              <PaperLibraryFilters filters={paperFilters} facets={paperFacets} countsPending={papersLoading}
                onChange={applyPaperFilters} t={t} />
            )}
            {papersSub === 'library' && papersLoading && <p role="status">{t('papers.loading')}</p>}
            {papersSub === 'library' && papersFailed && (
              <p role="alert">{t(paperFilters.sort === 'research' ? 'papers.rank.unavailable' : 'papers.loadFailed')}</p>
            )}
            {papersSub === 'library' && paperRanking?.research_rank && (
              <PaperResearchRankSummary summary={paperRanking.research_rank} focus={paperRanking.research_focus} t={t} />
            )}
            {papersSub === 'library' && papersDegraded && <p role="status">{t('papers.partialResults')}</p>}
            {papersSub === 'library' && paperQueryBridge && (
              <p role="status">{t('papers.englishQueryExpansion', { terms: paperQueryBridge })}</p>
            )}
            {papersSub === 'library' && paperHitSummary && (
              paperHitSummary.body_filter === 'on'
                ? paperHitSummary.refs_only > 0 && (
                    <p role="status">{t('papers.filteredReferences', { count: String(paperHitSummary.refs_only) })}</p>
                  )
                : <p role="status">{t('papers.referenceFilterUnavailable')}</p>
            )}
            {papersSub === 'alerts' && alertsLoading && <p role="status">{t('papers.alertsLoading')}</p>}
            {papersSub === 'alerts' && alertsFailed && <p role="alert">{t('papers.alertsFailed')}</p>}
            {papersSub === 'alerts' && alertLoad?.kind === 'unknown' && <p role="alert">{t('papers.alertsUnknown')}</p>}
            {papersSub === 'alerts' && alertResponse?.status === 'never_scanned' && <p role="status">{t('papers.alertsNeverScanned')}</p>}
            {papersSub === 'alerts' && alertResponse?.status === 'degraded' && (
              <p role="status">{t(degradedAlertNotice(alertResponse.scan_status))}</p>
            )}
            {papersSub === 'alerts' && alertsPartial && <p role="status">{t('papers.alertsPartial')}</p>}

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
                  disabled={translatingBatch || unlocalizedPapers.length === 0}
                  aria-describedby="nexus-translation-scope"
                  onClick={() => { void translateBatch(unlocalizedPapers) }}
                >
                  {translatingBatch ? t('papers.translating') : t('papers.translatePage')}
                </button>
              </form>
            )}

            {papersSub === 'library' && <p className={css.meta} id="nexus-translation-scope">{t('papers.translateScope')}</p>}
            {papersSub === 'library' && translationFailed && <p role="alert">{t('papers.translateFailed')}</p>}

            {papersSub === 'library' && !papersLoading && !papersFailed && (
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
                  const hit = paper.hit
                  const hasHit = typeof hit?.text === 'string' && hit.text.trim().length > 0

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
                          <PaperLibraryBadges body={paper.body_grade} vector={paper.vector} t={t} />
                          {paperRanking && paper.research && <PaperResearchRank rank={paper.research} t={t} />}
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
                      {hasHit && <PaperSearchEvidence hit={hit} expanded={isOpen} t={t} />}
                      {!hasHit && displayAbstract && !isOpen && <p className={css.excerpt}>{displayAbstract}</p>}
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
                                disabled={translatingBatch || hasCjkText(detailPaper.abstract)}
                                aria-describedby="nexus-translation-scope"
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
                            <button type="button" className={css.btn} onClick={() => openExploration({
                              kind: 'start', topic: paper.title,
                            })}>{t('topic.exploreFromItem')}</button>
                            {detailPaper.categories?.slice(0, 5).map(cat => (
                              <span key={cat} className={css.toolTag}>{cat}</span>
                            ))}
                            {detailPaper.url && (
                              <a className={css.btn} href={detailPaper.url} target="_blank" rel="noreferrer">
                                {t('papers.openArxiv')}
                              </a>
                            )}
                          </div>
                          <PaperProjectCollector paperId={paper.id} fetcher={fetcher} t={t}
                            onCollected={projectId => setShelfChanges(changes => ({ ...changes, [projectId]: (changes[projectId] ?? 0) + 1 }))} />
                          <PaperReadingPanel fetcher={fetcher} paperId={paper.id} t={t} />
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

            {papersSub === 'alerts' && alertResponse?.status === 'ok' && !alertsPartial && visibleAlerts.length === 0 && (
              <div className={css.card}><span className={css.meta}>{t('papers.alertsEmpty')}</span></div>
            )}
            {papersSub === 'alerts' && visibleAlerts.map(alert => (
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
            ))}

            {papersSub === 'subscriptions' && (
              <div className={css.cardList}>
                <article className={css.card}>
                  <div className={css.cardHeader}>
                    <span className={css.meta}>
                      {t('papers.pullStatusLabel', {
                        status: pullStatus?.status ?? 'idle',
                        done: String(pullStatus?.done ?? 0),
                        ingested: String(pullStatus?.ingested ?? 0),
                      })}
                    </span>
                    <div className={css.cardActions}>
                      <button
                        type="button"
                        className={clsx(css.btn, css.btnPrimary)}
                        onClick={() => { void startArxivPull(fetcher).then(() => loadSubscriptions()) }}
                      >
                        {t('papers.pullStart')}
                      </button>
                      <button
                        type="button"
                        className={css.btn}
                        onClick={() => { void cancelArxivPull(fetcher).then(() => loadSubscriptions()) }}
                      >
                        {t('papers.pullCancel')}
                      </button>
                    </div>
                  </div>
                </article>
                {subscriptions.length === 0
                  ? <div className={css.card}><span className={css.meta}>{t('papers.subsEmpty')}</span></div>
                  : subscriptions.map(sub => (
                    <article key={sub.name} className={css.card}>
                      <div className={css.cardHeader}>
                        <div className={css.cardMain}>
                          <h3 className={css.cardTitle}>{sub.name}</h3>
                          <span className={css.meta}>
                            {(sub.keywords ?? []).slice(0, 3).join(' · ')}
                          </span>
                        </div>
                        <span className={clsx(css.pill, sub.enabled ? css.pillOk : '')}>
                          {sub.enabled ? 'enabled' : 'disabled'}
                        </span>
                      </div>
                    </article>
                  ))}
              </div>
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
            <BudgetEfficiencySection fetcher={fetcher} t={t} />
          </section>
        )}

        {tab === 'bridge' && (
          <section className={css.cardList}>
            <article className={css.card}>
              <h3 className={css.cardTitle}>{t('bridge.tracksTitle')}</h3>
              <p className={css.meta} style={{ margin: 0 }}>{t('bridge.tracksDesc')}</p>
            </article>

            <div className={css.cardGrid}>
              <BackendSupervisorCard backend={bridgeStatus?.backend} fetcher={fetcher} onRefresh={refreshStatus} t={t} />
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
