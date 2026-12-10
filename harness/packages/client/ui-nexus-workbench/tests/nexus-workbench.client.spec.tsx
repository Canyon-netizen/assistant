// @vitest-environment jsdom
import { Context } from '@deepseek-ai/cordis'
import { cleanup, fireEvent, render, waitFor, within, type RenderResult } from '@testing-library/react'
import { SlotRegistry } from '@deepseek-ai/dsh-client-ui-renderer/client'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { apply, inject, NEXUS_WORKBENCH_PANEL_ID } from '../src/client/index.ts'
import { CliModelsFooter } from '../src/client/CliModelsFooter.tsx'
import { NexusWorkbenchPage } from '../src/client/NexusWorkbenchPage.tsx'
import css from '../src/client/NexusWorkbenchPage.module.css'
import { normalizeEscapedMarkdownParens } from '../src/client/WorkbenchMarkdown.tsx'
import { en, zh } from '../src/client/locales.ts'
import type { ProjectPlan } from '../src/client/project-plan-api.ts'
import type { TopicReport } from '../src/client/topic-api.ts'
import { apply as hostApply } from '../src/index.ts'

afterEach(() => {
  cleanup()
})

function t(key: string, params?: Record<string, unknown>): string {
  const raw = (zh as Record<string, string>)[key] ?? (en as Record<string, string>)[key] ?? key
  if (!params) return raw
  return Object.entries(params).reduce((acc, [k, v]) => acc.replaceAll(`{${k}}`, String(v)), raw)
}

function jsonResponse(payload: unknown, status = 200): Response {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

function openTab(view: RenderResult, label: string, group?: 'research' | 'tools'): void {
  const nav = within(view.getByRole('navigation', { name: t('title') }))
  if (group) {
    const opener = nav.getByRole('button', { name: t(`navigation.${group}`) })
    if (opener.getAttribute('aria-expanded') !== 'true') fireEvent.click(opener)
  }
  fireEvent.click(nav.getByRole('button', { name: label }))
}

describe('ui-nexus-workbench plugin', () => {
  it.each([
    { degradedKind: 'unreadable', status: 200, label: '论文库统计暂不可用' },
    { degradedKind: 'no_db', status: 200, label: '未找到论文库' },
    { degradedKind: undefined, status: 504, label: '论文库统计暂不可用' },
  ])('shows the library stats state and lets the user retry ($degradedKind, $status)', async ({ degradedKind, status, label }) => {
    let statsAvailable = false
    const fetcher = vi.fn(async (input: string | URL) => {
      const url = String(input)
      if (url === 'nexus/status') {
        return jsonResponse({
          backend: { reachable: true, url: 'http://127.0.0.1:7860' },
          mcp: { serverName: 'nexus_research', state: 'disabled' },
        })
      }
      if (url === 'nexus/api/papers/stats') {
        if (statsAvailable) return jsonResponse({ status: 'ok', papers: 0, chunks: 0, body_grades: { body: 0 } })
        if (status === 504) return jsonResponse({ code: 'backend-timeout' }, status)
        return jsonResponse({
          status: 'ok', degraded: true, degraded_kind: degradedKind, papers: 0, chunks: 0, body_grades: null,
        })
      }
      if (url.startsWith('nexus/api/papers?')) {
        const papers = statsAvailable ? [] : [{ id: 'fixture-paper', title: 'Paper list remains available' }]
        return jsonResponse({ status: 'ok', papers })
      }
      if (url.startsWith('nexus/papers/zh-cache')) return jsonResponse({ translations: {} })
      return jsonResponse({ status: 'ok' })
    })
    const view = render(<NexusWorkbenchPage fetcher={fetcher} onStartChat={vi.fn()} t={t} />)
    openTab(view, t('tab.papers'))

    await view.findByText(label, { exact: true })
    await view.findByText('Paper list remains available')
    expect(view.queryByText('共 0 篇文献 · 0 个切片 · 0 篇正文已索引')).toBeNull()

    statsAvailable = true
    fireEvent.click(view.getByRole('button', { name: '刷新状态' }))
    await view.findByText('共 0 篇文献 · 0 个切片 · 0 篇正文已索引')
    expect(view.queryByText(label, { exact: true })).toBeNull()
  })

  it('offers recovery and manuscript creation inside the workbench', async () => {
    let reachable = false
    const fetcher = vi.fn(async (input: string | URL) => {
      const url = String(input)
      if (url === 'nexus/status') return jsonResponse({
        backend: { reachable, url: 'http://127.0.0.1:17900' },
        mcp: { serverName: 'nexus_research', state: 'unavailable', toolsCount: 0, toolNames: [] },
        checkedAt: '2026-12-08T00:00:00Z',
      })
      if (url === 'nexus/api/papers/stats') return jsonResponse({ papers: 0, chunks: 0, with_fulltext: 0 })
      if (url.startsWith('nexus/api/papers?')) return jsonResponse({ papers: [] })
      if (url === 'nexus/api/paper-studio/manuscripts') return jsonResponse({ manuscripts: [] })
      return jsonResponse({ items: [] })
    })
    const view = render(<NexusWorkbenchPage fetcher={fetcher} t={t as never} onStartChat={vi.fn()} />)

    expect(view.queryByRole('link', { name: '打开经典工作台' })).toBeNull()
    await view.findByText('检查本机科研后端是否已启动，再点击「刷新状态」重试。')
    reachable = true
    fireEvent.click(view.getByRole('button', { name: '刷新状态' }))
    await view.findByText('科研后端在线')

    openTab(view, '手稿与组会', 'research')
    await view.findByText('暂无手稿记录。填写上方表单即可新建手稿。')
    expect(view.getByRole('button', { name: '新建手稿' })).toBeTruthy()
  })

  it('shows English query expansion as a neutral library notice and clears it for a new search', async () => {
    const fetcher = vi.fn(async (input: string | URL) => {
      const url = new URL(String(input), 'http://127.0.0.1')
      if (url.pathname === '/nexus/api/papers') {
        const query = url.searchParams.get('q')
        const expanded = query === '数据泄漏' && url.searchParams.get('scope') !== 'metadata'
        return jsonResponse({
          status: 'ok',
          papers: [{ id: query ?? 'initial', title: query === '数据泄漏' ? 'Detection of data leakage' : 'Other papers' }],
          zh_bridge: expanded ? '数据泄漏' : null,
          hit_summary: expanded ? { refs_only: 0, body_filter: 'on', zh_bridge: '数据泄漏' } : null,
        })
      }
      if (url.pathname === '/nexus/api/papers/stats') return jsonResponse({ papers: 1, chunks: 1, with_fulltext: 1 })
      if (url.pathname === '/nexus/papers/zh-cache') return jsonResponse({ translations: {} })
      return jsonResponse({})
    })
    const view = render(<NexusWorkbenchPage fetcher={fetcher} onStartChat={vi.fn()} t={t} />)
    openTab(view, t('tab.papers'))

    const search = view.getByRole('searchbox')
    const submit = view.getByRole('button', { name: t('papers.searchButton') })
    const hint = '已用英文术语扩展检索（数据泄漏）'
    await view.findByRole('heading', { name: 'Other papers' })
    expect(view.queryByText(hint)).toBeNull()

    fireEvent.change(search, { target: { value: '数据泄漏' } })
    fireEvent.click(submit)
    expect((await view.findByText(hint)).getAttribute('role')).toBe('status')
    await view.findByRole('heading', { name: 'Detection of data leakage' })

    fireEvent.change(search, { target: { value: 'data leakage' } })
    fireEvent.click(submit)
    await view.findByRole('heading', { name: 'Other papers' })
    expect(view.queryByText(hint)).toBeNull()
  })

  it('uses the same coverage labels for badges and filters and combines them with local intake days', async () => {
    const papers = [
      { id: 'p-body', title: 'Evaluation with indexed text', body_grade: 'body', added: '2026-12-09' },
      { id: 'p-abstract', title: 'Evaluation abstract', body_grade: 'abstract_only', added: '2026-12-08' },
      { id: 'p-none', title: 'Evaluation without text', body_grade: 'none', added: '2026-12-09' },
      { id: 'p-other', title: 'Another topic', body_grade: 'body', added: '2026-12-08' },
    ]
    const searches: URLSearchParams[] = []
    let libraryUnavailable = false
    const fetcher = vi.fn(async (input: string | URL) => {
      const url = new URL(String(input), 'http://127.0.0.1')
      if (url.pathname === '/nexus/status') return jsonResponse({
        backend: { reachable: true, url: 'http://127.0.0.1:7860' },
        mcp: { serverName: 'nexus_research', state: 'unavailable', toolsCount: 0, toolNames: [] },
      })
      if (url.pathname === '/nexus/papers/zh-cache') return jsonResponse({ translations: {} })
      if (url.pathname !== '/nexus/api/papers') return jsonResponse({})
      const params = url.searchParams
      searches.push(params)
      if (libraryUnavailable) return jsonResponse({ detail: 'Library unavailable' }, 503)
      const query = params.get('q') ?? ''
      const grade = params.get('body_grade')
      const day = params.get('added')
      const matching = papers.filter(paper => paper.title.includes(query))
      const byGrade = matching.filter(paper => !grade || paper.body_grade === grade)
      const byDay = matching.filter(paper => !day || paper.added === day)
      const added: Record<string, number> = {}
      for (const paper of byGrade) added[paper.added] = (added[paper.added] ?? 0) + 1
      return jsonResponse({
        papers: byGrade.filter(paper => !day || paper.added === day).map(paper => ({
          ...paper, abstract: '同一份固定数据用于验证当前论文筛选的准确性。',
        })),
        facets: {
          body_grade: Object.fromEntries(['body', 'abstract_only', 'none'].map(value => [
            value, byDay.filter(paper => paper.body_grade === value).length,
          ])),
          added,
        },
      })
    })

    const view = render(<NexusWorkbenchPage fetcher={fetcher} t={t as never} onStartChat={vi.fn()} />)
    openTab(view, t('tab.papers'))
    const grades = await view.findByRole('combobox', { name: '正文档' })
    const dates = view.getByRole('combobox', { name: '入库日期' })
    expect(within(grades).getAllByRole('option').map(option => option.textContent))
      .toEqual(['全部正文档', '已索引正文 (2)', '只有摘要 (1)', '无正文 (1)'])
    expect(within(dates).getAllByRole('option').map(option => option.textContent))
      .toEqual(['全部日期', '2026-12-09 (2)', '2026-12-08 (2)'])
    expect(view.getAllByText('已索引正文', { exact: true })).toHaveLength(2)
    expect(view.getByText('无正文', { exact: true })).toBeTruthy()
    const abstractCard = view.getByRole('heading', { name: 'Evaluation abstract' }).closest('article')
    if (!abstractCard) throw new Error('Expected a paper card')
    expect(within(abstractCard).getByText('只有摘要', { exact: true }).className.split(' ')).toContain(css.pillWarn)

    fireEvent.change(view.getByRole('searchbox'), { target: { value: 'Evaluation' } })
    fireEvent.click(view.getByRole('button', { name: t('papers.searchButton') }))
    await waitFor(() => expect(view.queryByRole('heading', { name: 'Another topic' })).toBeNull())

    fireEvent.change(dates, { target: { value: '2026-12-09' } })
    await view.findByRole('heading', { name: 'Evaluation without text' })
    expect(view.queryByRole('heading', { name: 'Evaluation abstract' })).toBeNull()
    expect(searches.at(-1)?.get('added')).toBe('2026-12-09')

    fireEvent.change(grades, { target: { value: 'abstract_only' } })
    await view.findByText(t('papers.empty'))
    expect((dates as HTMLSelectElement).value).toBe('2026-12-09')
    fireEvent.change(dates, { target: { value: '2026-12-08' } })
    await view.findByRole('heading', { name: 'Evaluation abstract' })
    expect(view.queryByRole('heading', { name: 'Evaluation with indexed text' })).toBeNull()
    const combined = searches.at(-1)
    expect(combined?.get('body_grade')).toBe('abstract_only')
    expect(combined?.get('added')).toBe('2026-12-08')
    expect(combined?.get('q')).toBe('Evaluation')

    fireEvent.click(view.getByRole('button', { name: '清除筛选' }))
    await view.findByRole('heading', { name: 'Evaluation without text' })
    expect(searches.at(-1)?.get('q')).toBe('Evaluation')
    expect(searches.at(-1)?.has('body_grade')).toBe(false)
    expect(searches.at(-1)?.has('added')).toBe(false)

    libraryUnavailable = true
    fireEvent.change(grades, { target: { value: 'body' } })
    await view.findByText(t('papers.loadFailed'))
    expect(within(grades).getByRole('option', { name: '已索引正文' })).toBeTruthy()
    expect(view.queryByRole('combobox', { name: '入库日期' })).toBeNull()
    expect(view.getByRole('button', { name: '清除筛选' })).toBeTruthy()
  })

  it('keeps the host Loader entry inert and declares required services', () => {
    expect(hostApply).not.toThrow()
    expect(inject).toEqual(['slots', 'locale', 'uiWorkspace'])
  })

  it('registers sidebar.panellist and main panel slots cleanly', async () => {
    const ctx = new Context()
    await ctx.plugin(SlotRegistry).await()
    const slots = ctx.get('slots') as SlotRegistry
    slots.register({
      name: 'root',
      children: {
        main: { kind: 'keyed', scope: 'root' },
        'sidebar.panellist': { kind: 'list', scope: 'root' },
        'settings.models.footer': { kind: 'list', scope: 'root' },
      },
    } as never, () => null)

    const dictStore = new Map<string, Record<string, string>>()
    ctx.provide('locale', {
      register(ns: string, dicts: { zh: Record<string, string> }) {
        dictStore.set(ns, dicts.zh)
        return () => dictStore.delete(ns)
      },
      bind(ns: string) {
        return (key: string) => dictStore.get(ns)?.[key] ?? key
      },
    })
    ctx.provide('uiWorkspace', {
      startSession: vi.fn(),
    })

    const plugin = ctx.plugin({ apply, inject })
    await plugin.await()

    const panelEntries = slots.entries('sidebar.panellist')
    expect(panelEntries).toHaveLength(1)
    expect(panelEntries[0]?.options.id).toBe(NEXUS_WORKBENCH_PANEL_ID)
    expect(panelEntries[0]?.options.order).toBe(-10)

    const mainEntries = slots.entries('main')
    expect(mainEntries).toHaveLength(1)
    expect(mainEntries[0]?.options.key).toBe(NEXUS_WORKBENCH_PANEL_ID)

    const footerEntries = slots.entries('settings.models.footer')
    expect(footerEntries).toHaveLength(1)
    expect(footerEntries[0]?.options.id).toBe('nexus-cli-providers')

    const footerView = render(
      <CliModelsFooter
        fetcher={vi.fn(async () => jsonResponse({
          backend: { reachable: true, url: 'http://127.0.0.1:7860' },
          mcp: { serverName: 'nexus_research', state: 'connected', toolsCount: 17, toolNames: [] },
          cliProviders: [{
            id: 'codex-cli', displayName: 'Codex CLI (本机订阅)', installed: true, ready: false,
            status: 'sign-in-required', modelsCount: 0, defaultModel: 'gpt-6.2-sol',
          }],
          checkedAt: '2026-12-08T00:00:00Z',
        }))}
        t={t as never}
      />,
    )
    await waitFor(() => {
      expect(footerView.getByText('Codex CLI (本机订阅)')).toBeTruthy()
      expect(footerView.getByText('需要登录 Codex')).toBeTruthy()
    })

    await plugin.dispose()
    expect(slots.entries('sidebar.panellist')).toHaveLength(0)
    expect(slots.entries('main')).toHaveLength(0)
    expect(slots.entries('settings.models.footer')).toHaveLength(0)
  })

  it('renders papers, supports chat handoff, and never auto-probes GPU on tab switch', async () => {
    const calls: Array<{ url: string; method: string }> = []
    const fetcher = vi.fn(async (input: string | URL, init?: RequestInit) => {
      const url = String(input)
      const method = init?.method ?? 'GET'
      calls.push({ url, method })
      if (url === 'nexus/status') {
        return jsonResponse({
          backend: { reachable: true, url: 'http://127.0.0.1:7860', papersCount: 200, chunksCount: 14493 },
          mcp: { serverName: 'nexus_research', state: 'connected', toolsCount: 17, toolNames: ['papers_search'] },
          checkedAt: '2026-12-08T00:00:00Z',
        })
      }
      if (url.startsWith('nexus/api/papers/stats')) {
        return jsonResponse({ status: 'ok', papers: 200, chunks: 14493, with_fulltext: 0, body_grades: { body: 199 } })
      }
      if (url.startsWith('nexus/papers/zh-cache')) {
        return jsonResponse({
          translations: {
            '2612.06726v1': {
              id: '2612.06726v1',
              titleZh: 'AWE-bench：评测智能体修改模型权重可靠性',
              abstractZh: '中文摘要：本文提出面向权重编辑的评测基准。',
              translatedAt: '2026-12-08T07:00:00Z',
            },
          },
        })
      }
      if (url === 'nexus/api/papers/2612.06726v1/digest') {
        return jsonResponse({
          status: 'ok',
          paper_id: '2612.06726v1',
          record: {
            digest: {
              tldr: '一句话：验证权重编辑稳定性。',
              problem: '现有评测缺少严格数值门禁。',
              method: '在沙盒内核中进行无梯度权重编辑。',
            },
          },
        })
      }
      if (url === 'nexus/api/papers/2612.06726v1') {
        return jsonResponse({
          id: '2612.06726v1',
          title: 'AWE-bench',
          year: 2026,
          authors: ['Chi Liu'],
          categories: ['cs.AI'],
          abstract: 'Full detailed abstract.',
        })
      }
      if (url === 'nexus/api/papers/compare-matrix') {
        return jsonResponse({ items: [{ matrix_id: 'mat_1', title: '2026 竞品防撞车矩阵', paper_ids: ['p1', 'p2'], dimensions: ['算法'] }] })
      }
      if (url === 'nexus/api/papers/compare-matrix/mat_1') {
        return jsonResponse({
          matrix_id: 'mat_1',
          title: '2026 竞品防撞车矩阵',
          markdown: '# Paper 1 \\+ 对比矩阵\n\n| 论文 | 核心算法 |\n| --- | --- |\n| PartPO \\(2611.29213v1\\) | RL 闭环 |\n',
        })
      }
      if (url.startsWith('nexus/api/papers')) {
        return jsonResponse({
          status: 'ok',
          papers: [{ id: '2612.06726v1', title: 'AWE-bench', year: 2026, authors: ['Chi Liu'], abstract: 'Benchmark abstract.' }],
        })
      }
      if (url === 'nexus/api/paper-studio/manuscripts') {
        return jsonResponse({
          status: 'ok',
          manuscripts: [{ id: 'ms_1', title: 'Paper 3 · FLE → DSP', venue: 'NeurIPS', revision: 21, sections: { abstract: 'x', method: 'y' } }],
        })
      }
      if (url === 'nexus/api/paper-studio/manuscripts/ms_1/audit') {
        return jsonResponse({
          status: 'ok',
          audit: {
            citations: { defined_keys: ['a'], used_keys: ['a'], missing_keys: ['b'], unused_keys: [], duplicate_keys: [] },
            placeholders: ['TBD'],
            numerical_consistency: [],
            unsupported_claims: [],
          },
        })
      }
      if (url === 'nexus/api/group-meeting/packets') {
        return jsonResponse({ items: [{ packet_id: 'pkt_1', title: 'Weekly' }] })
      }
      if (url === 'nexus/api/group-meeting/pptx') {
        return jsonResponse({ items: [{ deck_id: 'deck_1', title: '组会 PPTX', presenter: 'Zhou Rui', revision: 1 }] })
      }
      if (url === 'nexus/api/paper-studio/manuscripts/ms_1') {
        return jsonResponse({
          status: 'ok',
          manuscript: { id: 'ms_1', title: 'Paper 3 · FLE → DSP', venue: 'NeurIPS', revision: 21, sections: { abstract: 'Original abstract' }, bibtex: '@article{a}' },
        })
      }
      if (url === 'nexus/api/latex/citation-audit') {
        return jsonResponse({ items: [{ audit_id: 'aud_1', title: 'DSP-Bench Audit', summary: { citations: 37, bib_entries: 21 } }] })
      }
      if (url === 'nexus/api/brainstorm/maps') {
        return jsonResponse({ status: 'ok', maps: [{ id: 'map_1', title: 'MiniMax 发散脑图', node_count: 2 }] })
      }
      if (url === 'nexus/api/brainstorm/maps/map_1') {
        return jsonResponse({
          status: 'ok',
          map: {
            id: 'map_1',
            title: 'MiniMax 发散脑图',
            nodes: [
              { id: 'nd_root', kind: 'root', title: 'MiniMax 发散脑图' },
              { id: 'nd_1', parent_id: 'nd_root', kind: 'idea', title: '3D 建筑代码闭环', summary: '候选方向' },
            ],
          },
        })
      }
      if (url === 'nexus/api/brainstorm/maps/map_1/nodes/nd_1/promote') {
        return jsonResponse({ status: 'ok' })
      }
      if (url === 'nexus/api/arxiv/pull/status') {
        return jsonResponse({ status: 'idle', done: 0, ingested: 0 })
      }
      if (url === 'nexus/api/proactive/paper-subscriptions') {
        return jsonResponse({ status: 'ok', subscriptions: [{ name: 'aerial-ground-3d-building', keywords: ['3D building'], enabled: true }] })
      }
      if (url === 'nexus/api/proactive/reports') {
        return jsonResponse({ status: 'ok', reports: [{ id: 'daily:2026-12-08', date: '2026-12-08', summary: '已记录对话 2 个' }] })
      }
      if (url === 'nexus/api/im-bot/connectors/status') {
        return jsonResponse({ status: 'ok', connectors: { feishu: { state: 'stopped', mode: 'websocket', active: false, messages_handled: 0 } } })
      }
      if (url === 'nexus/api/im-bot/config') {
        return jsonResponse({
          channels: {
            feishu: { enabled: false, app_id: 'cli_test', app_secret: '***', push_gpu_alerts: true },
            telegram: { enabled: false, bot_token: '***' },
          },
        })
      }
      if (url === 'nexus/api/im-bot/events') {
        return jsonResponse({ events: [] })
      }
      if (url === 'nexus/api/im-bot/feishu/qr-setup/start') {
        return jsonResponse({
          status: 'pending',
          session_id: 'sess_qr_1',
          user_code: 'CODE-123',
          qr_svg_data_uri: 'data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=',
          verification_uri_complete: 'https://open.feishu.cn/verify',
          interval: 60,
          message: '请扫码',
        })
      }
      if (url === 'nexus/api/im-bot/feishu/qr-setup/cancel') {
        return jsonResponse({ status: 'cancelled' })
      }
      if (url === 'nexus/api/im-bot/push-test') {
        const body = JSON.parse(String(init?.body))
        return body.channel === 'feishu'
          ? jsonResponse({ status: 'failed', channel: 'feishu', sent: 0, failed: 1, detail: '请先启用飞书频道。' })
          : jsonResponse({ status: 'ok', channel: 'telegram', sent: 1, failed: 0, detail: '消息平台已接受发送请求。请在接收端确认收件。' })
      }
      if (url === 'nexus/api/im-bot/connectors/feishu/start') {
        return jsonResponse({ status: 'ok', message: 'ok' })
      }
      if (url === 'nexus/api/daily-todos') {
        return jsonResponse({
          status: 'ok',
          today_todos: [{ id: 't1', title: '阅读 AWE-bench', due_time: '18:00' }],
          pending_recommendations: [],
        })
      }
      if (url === 'nexus/api/scheduled-tasks') {
        return jsonResponse({
          status: 'ok',
          jobs: [{ id: 'job_1', name: '每日论文同步', action_id: 'nightly_paper_ingest', enabled: true, cron: '0 9 * * *' }],
          action_catalog: [{ id: 'nightly_paper_ingest', label: '拉取新论文入库' }],
        })
      }
      if (url === 'nexus/api/scheduled-tasks/job_1/run') {
        return jsonResponse({ status: 'ok' })
      }
      if (url === 'nexus/api/research-projects') {
        return jsonResponse({
          status: 'ok',
          projects: [{ id: 'proj_1', title: '3D 世界模型', stage: 'experiment', objective: '提升长时程一致性' }],
          stages: ['literature', 'experiment', 'writing'],
        })
      }
      if (url === 'nexus/api/gpu-cluster/nodes') {
        return jsonResponse({ status: 'ok', nodes: [{ alias: 'zju-18', label: 'ZJU-18', banned: false, notes: 'fast', role_hint: 'fast' }] })
      }
      if (url === 'nexus/api/gpu-cluster/watchdog') {
        return jsonResponse({ status: 'ok', config: { enabled: false }, runtime: { running: false } })
      }
      if (url === 'nexus/api/gpu-cluster/cluster-overview') {
        return jsonResponse({ status: 'ok', generated_at: '2026-12-08T06:00:00Z', nodes: [{ alias: 'zju-18', free_gpus: 2 }] })
      }
      if (url === 'nexus/api/quota-center/overview') {
        return jsonResponse({
          status: 'ok',
          pools: [
            { pool_id: 'minimax_5h', name: 'MiniMax Code', priority_label: 'P0', mode: 'reserve', live: { phase: 'STOPPED', cache_hit_rate_pct: 94.5, window_total_tokens: 230184501, window_deliverables: 1418 } },
            { id: 'codex_weekly', name: 'Codex CLI', priority_label: 'P1', mode: 'reserve', live: { used_pct: 19, remaining_pct: 81 } },
          ],
        })
      }
      return jsonResponse({}, 404)
    })

    const onStartChat = vi.fn()
    const view = render(
      <NexusWorkbenchPage
        onStartChat={onStartChat}
        fetcher={fetcher}
        t={t as never}
      />,
    )

    expect(view.getByRole('button', { name: t('tab.home') }).getAttribute('aria-pressed')).toBe('true')
    openTab(view, t('tab.papers'))
    await waitFor(() => {
      expect(view.getByText('AWE-bench：评测智能体修改模型权重可靠性')).toBeTruthy()
      expect(view.getByText(/199 篇正文已索引/)).toBeTruthy()
      expect(view.getByText('中文摘要：本文提出面向权重编辑的评测基准。')).toBeTruthy()
    })

    // Expand paper detail drawer: shows Chinese digest and allows toggling to English original
    fireEvent.click(view.getByText('展开详情与摘要'))
    await waitFor(() => {
      expect(view.getByText('一句话：验证权重编辑稳定性。')).toBeTruthy()
      expect(view.getByText('查看英文原文')).toBeTruthy()
    })
    fireEvent.click(view.getByText('查看英文原文'))
    await waitFor(() => {
      expect(view.getByText('Full detailed abstract.')).toBeTruthy()
    })

    fireEvent.click(view.getByText('在对话中精读'))
    expect(onStartChat).toHaveBeenCalledTimes(1)
    expect(onStartChat.mock.calls[0]?.[0]).toContain('2612.06726v1')

    // Switch to Subscriptions sub-view
    fireEvent.click(view.getByText('订阅与拉取'))
    await waitFor(() => {
      expect(view.getByText('aerial-ground-3d-building')).toBeTruthy()
    })

    // Switch to Ideas & Matrix tab
    openTab(view, '灵感与矩阵', 'research')
    await waitFor(() => {
      expect(view.getByText('MiniMax 发散脑图')).toBeTruthy()
      expect(view.getByText('2026 竞品防撞车矩阵')).toBeTruthy()
    })
    fireEvent.click(view.getByText('查看节点树'))
    await waitFor(() => {
      expect(view.getAllByText('3D 建筑代码闭环').length).toBeGreaterThan(0)
    })
    fireEvent.click(view.getByText('展开对比表'))
    await waitFor(() => {
      expect(view.container.querySelector('table')).not.toBeNull()
      expect(view.getByRole('heading', { name: 'Paper 1 + 对比矩阵' })).toBeTruthy()
      expect(view.container.querySelector('td')?.textContent).toContain('PartPO (2611.29213v1)')
      expect(view.container.querySelector('.katex')).toBeNull()
    })
    fireEvent.click(view.getByText('查看 Markdown 原文'))
    await waitFor(() => {
      expect(view.container.querySelector('pre')?.textContent).toContain('PartPO \\(2611.29213v1\\)')
    })
    fireEvent.click(view.getByText('查看排版视图'))
    await waitFor(() => {
      expect(view.container.querySelector('table')).not.toBeNull()
    })

    // Switch to Studio tab: manuscripts, editor, PPTX download, LaTeX audit, IM status
    openTab(view, '手稿与组会', 'research')
    await waitFor(() => {
      expect(view.getByText('Paper 3 · FLE → DSP')).toBeTruthy()
      expect(view.getByText('下载 .pptx')).toBeTruthy()
      expect(view.getByText('DSP-Bench Audit')).toBeTruthy()
      expect(view.getByText('FEISHU')).toBeTruthy()
      expect(view.getByText('已记录对话 2 个')).toBeTruthy()
      expect(view.queryByText('前往经典工作台配置 IM')).toBeNull()
    })
    fireEvent.click(view.getByText('打开编辑器'))
    await waitFor(() => {
      expect(view.getByText('保存修订')).toBeTruthy()
    })
    fireEvent.click(view.getByText('确定性体检'))
    await waitFor(() => {
      expect(view.getByText(/缺少引用 1 · 未使用文献 0 · 占位符 1/)).toBeTruthy()
    })

    // Switch to native Feishu & IM Bots tab: QR setup + save config + start connector + push test
    openTab(view, '飞书与 IM 机器人', 'tools')
    await waitFor(() => {
      expect(view.getByText('生成飞书二维码（国内版）')).toBeTruthy()
    })
    fireEvent.click(view.getByText('生成飞书二维码（国内版）'))
    await waitFor(() => {
      expect(view.getByAltText('Feishu QR')).toBeTruthy()
      expect(view.getByText('确认码：CODE-123')).toBeTruthy()
    })
    fireEvent.click(view.getByText('取消扫码'))
    fireEvent.click(view.getByText('保存 IM 配置'))
    await waitFor(() => {
      expect(calls.some(c => c.url === 'nexus/api/im-bot/config' && c.method === 'PUT')).toBe(true)
    })
    fireEvent.click(view.getByText('飞书测试推送'))
    await waitFor(() => {
      expect(view.getByText('请先启用飞书频道。')).toBeTruthy()
    })
    fireEvent.click(view.getByText('Telegram 测试推送'))
    await waitFor(() => {
      expect(view.getByText('消息平台已接受发送请求。请在接收端确认收件。')).toBeTruthy()
    })

    // Switch to Today & Todos tab
    fireEvent.click(view.getByText('今日与待办'))
    await waitFor(() => {
      expect(view.getByText('阅读 AWE-bench')).toBeTruthy()
      expect(view.getByText('每日论文同步')).toBeTruthy()
    })

    // Switch to Projects tab
    fireEvent.click(view.getByText('课题与方向'))
    await waitFor(() => {
      expect(view.getByText('3D 世界模型')).toBeTruthy()
    })

    // Switch to GPU tab: MUST NOT trigger cluster-overview probe automatically
    openTab(view, 'GPU 集群监控', 'tools')
    await waitFor(() => {
      expect(view.getByText('ZJU-18')).toBeTruthy()
    })
    expect(calls.some(c => c.url.includes('cluster-overview'))).toBe(false)

    // Explicit manual button click triggers exactly one POST probe
    fireEvent.click(view.getByText('手动单次刷新集群状态'))
    await waitFor(() => {
      expect(calls.some(c => c.url === 'nexus/api/gpu-cluster/cluster-overview' && c.method === 'POST')).toBe(true)
    })

    // Switch to Quota tab
    openTab(view, '配额指挥中心', 'tools')
    await waitFor(() => {
      expect(view.getByText('Codex CLI')).toBeTruthy()
      expect(view.getByText(/缓存命中 94\.5%/)).toBeTruthy()
    })
  })

  it('carries a reviewed pilot from Ideas through Projects and back to a linked exploration', async () => {
    const id = 'a'.repeat(32)
    const question = 'Does routing improve recall at fixed cost?'
    const quote = 'We evaluate routing at a fixed retrieval budget.'
    const observations = 'Matched-cost recall stayed within baseline variation.'
    const report: TopicReport = {
      exploration_id: id, title: 'Adaptive graph retrieval', topic: 'Adaptive graph retrieval', constraints: 'Two hours',
      status: 'pilot', online_search: true, queries: ['graph retrieval benchmark'], source_warnings: [], analysis: 'complete',
      papers: [{ evidence_id: 'P1', title: 'Retrieval Benchmarks', url: 'https://example.org/paper', year: 2025, sources: ['library'], abstract: quote }],
      findings: [{ evidence_id: 'P1', observation: 'Equal budgets', quote, section: '', scope: 'direct', excerpt_type: 'abstract' }],
      directions: [{ question, hypothesis: 'Adaptive routing improves recall', competing_explanation: 'Tuning effort', why_now: 'Matched budget', evidence_ids: ['P1'] }],
      gaps: ['Check dataset access'], experiment: {
        data_and_split: 'Freeze the holdout.', baseline_and_controls: 'Match tuning and retrieval budgets.',
        primary_metric: 'Recall', steps: ['Run the fixed baseline', 'Repeat with adaptive routing'], budget: 'Two hours',
        advance: 'Exceeds baseline variation', stop: 'Matches baseline', inconclusive: 'High variance', follow_up: 'Test other graph families',
      },
    }
    const project = { id: 'b'.repeat(32), title: 'Retrieval project', objective: 'Compare routing policies', status: 'active', stage: 'experiment', revision: 2 }
    let plan: ProjectPlan = {
      id: 'c'.repeat(32), project_id: project.id, project_revision: 2, project_status: 'active', project, state: 'draft', revision: 1, stale: false,
      origin: { exploration: { id, title: question, direction_index: 0, phase: 'pilot' } },
      body: { rationale: 'A matched-budget comparison', steps: [{
        title: 'Evaluate recall', instructions: 'Replay both approaches on the holdout.', output: 'Raw logs', acceptance: 'Matched budget', workflow: 'manual',
      }] },
      tasks: [],
    }
    const task = { task_id: 'd'.repeat(32), state: 'available', run_state: 'ok', latest_run: null,
      task: { title: 'Evaluate recall', due_at: 2000000000, task_status: 'pending' } } as const
    const jobs = 'nexus/api/discovery/topic-explore/jobs'
    const history = 'nexus/api/discovery/topic-explorations'
    const plans = `nexus/api/research-projects/${project.id}/plans`
    const calls: Array<{ url: string; method: string; body: unknown }> = []
    let reportReadFails = true
    const fetcher = async (input: string | URL, init?: RequestInit) => {
      const url = String(input)
      const method = init?.method ?? 'GET'
      const body = typeof init?.body === 'string' ? JSON.parse(init.body) : undefined
      calls.push({ url, method, body })
      if (url === 'nexus/status') return jsonResponse({
        backend: { reachable: true, url: 'http://127.0.0.1:7860' }, mcp: { state: 'unavailable' },
      })
      if (url === jobs && method === 'POST') return jsonResponse({ job_id: 'e'.repeat(32), status: 'done', report }, 202)
      if (url === `${history}/${id}`) {
        if (reportReadFails) { reportReadFails = false; return jsonResponse({}, 503) }
        return jsonResponse(report)
      }
      if (url === `${history}/${id}/project-plan`) return jsonResponse({ project, plan })
      if (url.startsWith('nexus/api/research-projects?') || url === 'nexus/api/research-projects') return jsonResponse({ projects: [project] })
      if (url === plans) return jsonResponse({ plans: [plan] })
      if (url === `${plans}/${plan.id}` && method === 'PATCH') plan = { ...plan, body: body.content, revision: 2 }
      if (url.endsWith('/approve')) plan = { ...plan, state: 'approved', tasks: [task], revision: 3 }
      if (url.endsWith(`/tasks/${task.task_id}`)) plan = { ...plan, tasks: [{ ...task, task: { ...task.task, task_status: body.status } }] }
      if (url.endsWith('/outcome')) plan = { ...plan, outcome: { ...body, updated_at: 10 }, revision: 4 }
      if (url.startsWith(`${plans}/`)) return jsonResponse({ plan })
      return jsonResponse({ items: [], papers: [], maps: [], projects: [], directions: [], versions: [], proposals: [] })
    }
    const view = render(<NexusWorkbenchPage fetcher={fetcher} onStartChat={vi.fn()} t={t as never} />)
    const nav = within(view.getByRole('navigation', { name: t('title') }))
    const click = (key: string) => fireEvent.click(view.getByRole('button', { name: t(key) }))
    openTab(view, t('tab.ideas'), 'research')
    click('topic.entry')
    await waitFor(() => expect(view.getByLabelText(t('topic.input'))).toHaveProperty('disabled', false))
    fireEvent.change(view.getByLabelText(t('topic.input')), { target: { value: report.topic } })
    fireEvent.click(view.getByText(t('topic.searchOptions')))
    fireEvent.change(view.getByLabelText(t('topic.queryInput')), { target: { value: report.queries[0] } })
    click('topic.start')
    expect(await view.findByRole('link', { name: t('topic.export') })).toHaveProperty('href', expect.stringContaining(`/topic-explorations/${id}/export`))
    fireEvent.click(view.getByRole('button', { name: t('topic.openEvidence', { id: 'P1' }) }))
    expect(view.getByText(quote)).toBeTruthy()
    click('topic.handoff')
    await view.findByRole('option', { name: project.title })
    fireEvent.change(view.getByLabelText(t('topic.destination')), { target: { value: project.id } })
    click('topic.savePilot')
    await view.findByRole('article', { name: t('plan.details') })
    click('plan.edit')
    fireEvent.change(view.getByLabelText(t('plan.rationale')), { target: { value: 'Keep the same holdout.' } })
    click('plan.save')
    await view.findByText(t('plan.saved'))
    expect(view.getByRole('button', { name: t('plan.approve') })).toHaveProperty('disabled', true)
    fireEvent.change(view.getByLabelText(t('plan.due')), { target: { value: '2035-05-01T10:00' } })
    click('plan.approve')
    await view.findByText(t('plan.approved'))
    fireEvent.change(view.getByLabelText(t('plan.taskStatus')), { target: { value: 'completed' } })
    await waitFor(() => expect(view.getByLabelText(t('plan.taskStatus'))).toHaveProperty('value', 'completed'))
    fireEvent.change(view.getByLabelText(t('plan.decision')), { target: { value: 'stop' } })
    fireEvent.change(view.getByLabelText(t('plan.observations')), { target: { value: observations } })
    click('plan.saveOutcome')
    await view.findByText(t('plan.outcomeSaved'))
    click('plan.followOutcome')
    await view.findByText(t('topic.error.open'))
    click('topic.retryReport')
    await waitFor(() => expect(view.getByLabelText(t('topic.input'))).toHaveProperty('value', question))
    expect(view.getByLabelText(t('topic.observations'))).toHaveProperty('value', observations)
    fireEvent.click(nav.getByRole('button', { name: t('tab.projects') }))
    openTab(view, t('tab.radar'), 'research')
    click('topic.start')
    expect(calls.find(call => call.url.endsWith('/project-plan'))?.body).toEqual({ direction_index: 0, project_id: project.id, project_revision: 2 })
    expect(calls.filter(call => call.url === jobs && call.method === 'POST').map(call => call.body)).toEqual([
      { topic: report.topic, constraints: '', online_search: true, search_queries: report.queries },
      { topic: question, constraints: report.constraints, online_search: true, search_queries: report.queries, project_id: project.id,
        parent_exploration_id: id, direction_index: 0, observations, prior_decision: 'stop' },
    ])
  })

  it('normalizes matrix.py escaped parentheses without breaking literal backslashes', () => {
    expect(normalizeEscapedMarkdownParens('PartPO \\(2611.29213v1\\)')).toBe('PartPO (2611.29213v1)')
    expect(normalizeEscapedMarkdownParens('keep \\\\(escaped\\\\) slash')).toBe('keep \\\\(escaped\\\\) slash')
  })

  it('keeps zh and en locale dictionaries in strict 1:1 key parity', () => {
    expect(Object.keys(zh).sort()).toEqual(Object.keys(en).sort())
  })

  it('renders Phase 3 orchestration, knowledge assets, budget/efficiency, and studio extras', async () => {
    const calls: Array<{ url: string; method: string; body?: string | undefined }> = []
    const fetcher = vi.fn(async (input: string | URL, init?: RequestInit) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      calls.push({ url, method, body: typeof init?.body === 'string' ? init.body : undefined })

      if (url === 'nexus/status') {
        return jsonResponse({
          backend: { reachable: true, url: 'http://127.0.0.1:7860', papersCount: 430 },
          mcp: { serverName: 'nexus_research', state: 'connected', toolsCount: 17, toolNames: [] },
          checkedAt: '2026-12-08T12:00:00Z',
        })
      }
      if (url.startsWith('nexus/api/papers/stats')) return jsonResponse({ status: 'ok', papers: 430, chunks: 1000, with_fulltext: 50 })
      if (url.startsWith('nexus/api/papers/duplicates')) return jsonResponse({ status: 'ok', groups: [], total_groups: 0, scanned_papers: 430 })
      if (url.startsWith('nexus/api/papers?')) return jsonResponse({ status: 'ok', papers: [] })
      if (url === 'nexus/api/superagent/overview') {
        return jsonResponse({
          status: 'ok',
          tasks: [{ id: 't1', title: 'Audit World Model', status: 'running' }],
          approvals: [{ id: 'ap1', tool: 'run_command', reason: 'Approve benchmark run' }],
        })
      }
      if (url === 'nexus/api/academic/prompts') {
        return jsonResponse({
          status: 'ok',
          profiles: [{ id: 'neurips_reviewer', title: 'NeurIPS Reviewer', prompt: 'Review this paper critically.' }],
        })
      }
      if (url === 'nexus/api/personal-memory' && method === 'GET') {
        return jsonResponse({ status: 'ok', enabled: true, auto_record: true, facts: { target_venue: 'NeurIPS 2026' } })
      }
      if (url === 'nexus/api/personal-memory/facts' && method === 'DELETE') {
        return jsonResponse({ status: 'ok', enabled: true, auto_record: true, facts: {} })
      }
      if (url === 'nexus/api/runtime/budget/status') {
        return jsonResponse({
          provider_chain: [{ provider: 'codex-cli', model: 'gpt-6.2-sol' }],
          circuit_states: {},
          health: { 'codex-cli': { quota_state: 'available', circuit_open: false } },
        })
      }
      if (url.startsWith('nexus/api/efficiency/summary')) {
        return jsonResponse({ status: 'ok', efficiency_score: 92, total_tokens: 12000, recommendations: [] })
      }
      if (url === 'nexus/api/quota-center/overview') return jsonResponse({ status: 'ok', pools: [] })
      return jsonResponse({ status: 'ok', items: [], templates: [], manuscripts: [], reports: [], connectors: {}, projects: [] })
    })

    const view = render(
      <NexusWorkbenchPage
        onStartChat={vi.fn()}
        fetcher={fetcher}
        t={t as never}
      />,
    )

    // Orchestration tab
    openTab(view, '编排与审批', 'tools')
    await waitFor(() => {
      expect(view.getByText('Audit World Model')).toBeTruthy()
      expect(view.getByText('Approve benchmark run')).toBeTruthy()
    })

    // Knowledge Assets tab + Personal Memory DELETE with JSON body
    openTab(view, '知识资产库', 'research')
    await waitFor(() => {
      expect(view.getByText('NeurIPS Reviewer')).toBeTruthy()
    })
    fireEvent.click(view.getByText('个人长期记忆'))
    await waitFor(() => {
      expect(view.getByText('target_venue')).toBeTruthy()
    })
    fireEvent.click(view.getByText('删除'))
    await waitFor(() => {
      expect(calls.some(c => c.url === 'nexus/api/personal-memory/facts' && c.method === 'DELETE' && c.body === '{"key":"target_venue"}')).toBe(true)
    })

    // Quota tab renders BudgetEfficiencySection
    openTab(view, '配额指挥中心', 'tools')
    await waitFor(() => {
      expect(view.getByText('预算接力链与 Token 效率')).toBeTruthy()
      expect(view.getByText(/Token 效率评分：92/)).toBeTruthy()
    })
  })
})
