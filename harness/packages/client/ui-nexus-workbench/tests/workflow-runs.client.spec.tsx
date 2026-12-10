// @vitest-environment jsdom
import { cleanup, fireEvent, render, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { OrchestrationTab } from '../src/client/tabs/OrchestrationTab.tsx'
import { zh } from '../src/client/locales.ts'
import type { Fetcher } from '../src/client/api.ts'

afterEach(cleanup)

const translate = (key: string, params?: Record<string, unknown>): string =>
  Object.entries(params ?? {}).reduce(
    (value, [name, replacement]) => value.replaceAll('{' + name + '}', String(replacement)),
    (zh as Record<string, string>)[key] ?? key,
  )

function openWorkflows(fetcher: Fetcher) {
  const view = render(<OrchestrationTab fetcher={fetcher} t={translate} />)
  fireEvent.click(view.getByRole('button', { name: /^科研工作流$/u }))
  return view
}

const template = { name: 'citation_audit', title: '引用核查', steps: 4 }

it('shows saved step warnings, acceptance failures and execution errors separately', async () => {
  const fetcher: Fetcher = async input => {
    if (String(input) === 'nexus/api/workflows/runs') {
      return Response.json({ runs: [{
        run_id: 'run-evidence',
        name: '证据核查',
        status: 'partial',
        acceptance: { failed: 1 },
        steps: [
          { id: 'clean', status: 'ok', accept: 'passed' },
          { id: 'report', status: 'ok', warning: '有输入证据没有解析。' },
          { id: 'verify', status: 'ok', accept: 'failed', accept_detail: '输出只有 120 字符。' },
          { id: 'network', status: 'failed', error: '文献服务不可用。' },
        ],
      }, {
        run_id: 'run-clean', name: '干净运行', status: 'ok', steps: [{ id: 'check', status: 'ok', accept: 'passed' }],
      }] })
    }
    return Response.json({ templates: [template] })
  }

  const view = openWorkflows(fetcher)
  const run = (await view.findByText('证据核查', { exact: true })).closest('article')!
  const audit = within(run)
  expect(audit.getByText('部分完成', { exact: true })).toBeTruthy()
  expect(audit.getByText('1 个步骤有警告')).toBeTruthy()
  expect(audit.getByText('1 个步骤未通过验收')).toBeTruthy()
  expect(run.querySelector('details')?.open).toBe(true)

  const warning = within(audit.getByText('report', { exact: true }).closest('li')!)
  expect(warning.getByText('完成，有警告')).toBeTruthy()
  expect(warning.getByText('有输入证据没有解析。')).toBeTruthy()
  const acceptance = within(audit.getByText('verify', { exact: true }).closest('li')!)
  expect(acceptance.getByText('未通过验收', { exact: true })).toBeTruthy()
  expect(acceptance.getByText('输出只有 120 字符。')).toBeTruthy()
  const failed = within(audit.getByText('network', { exact: true }).closest('li')!)
  expect(failed.getByText('执行失败', { exact: true })).toBeTruthy()
  expect(failed.getByText('文献服务不可用。')).toBeTruthy()
  const clean = within(audit.getByText('clean', { exact: true }).closest('li')!)
  expect(clean.getByText('通过验收', { exact: true })).toBeTruthy()
  expect(within(view.getByText('干净运行').closest('article')!).queryByText(/警告/)).toBeNull()
})

it('displays an acceptance reason only once when it is already in a step warning', async () => {
  const acceptDetail = 'output_min_chars：输出 21 字符 < 要求 140'
  const fetcher: Fetcher = async input => String(input) === 'nexus/api/workflows/runs'
    ? Response.json({ runs: [{
      run_id: 'run-warning',
      name: '短报告核查',
      status: 'partial',
      steps: [{
        id: 'report',
        status: 'ok',
        accept: 'failed',
        warning: `模板变量未解析：source.note；验收未通过：${acceptDetail}`,
        accept_detail: acceptDetail,
      }],
    }] })
    : Response.json({ workflows: [template] })

  const view = openWorkflows(fetcher)
  const run = (await view.findByText('短报告核查')).closest('article')!
  const card = within(run)
  expect(card.getByText('未通过验收', { exact: true })).toBeTruthy()
  expect(card.getAllByText(/output_min_chars/u)).toHaveLength(1)
  expect(card.getByText(/模板变量未解析/u)).toBeTruthy()
})

it('follows an accepted run even when it has no saved history row', async () => {
  let detailRequests = 0
  const fetcher = vi.fn<Fetcher>(async input => {
    switch (String(input)) {
      case 'nexus/api/workflows':
        return Response.json({ workflows: [template] })
      case 'nexus/api/workflows/runs':
        return Response.json({ runs: [] })
      case 'nexus/api/workflows/citation_audit/run':
        return Response.json({ status: 'accepted', run_id: 'volatile-run', name: template.name,
          history_status: { state: 'unavailable', reason: '运行历史不可写。' } })
      case 'nexus/api/workflows/runs/volatile-run':
        detailRequests += 1
        return Response.json({ run_id: 'volatile-run', name: template.name,
          status: detailRequests === 1 ? 'running' : 'ok',
          history_status: { state: 'unavailable', reason: '运行历史不可写。' },
          steps: detailRequests === 1 ? [] : [{ id: 'report', status: 'ok', warning: '报告只收录了部分证据。' }] })
      default:
        return Response.json({})
    }
  })
  const view = openWorkflows(fetcher)
  fireEvent.click(await view.findByRole('button', { name: '启动工作流' }))
  const run = (await view.findByText(template.name, { exact: true })).closest('article')!
  expect(within(run).getByText('运行历史不可写。')).toBeTruthy()
  expect(await within(run).findByText('运行中')).toBeTruthy()
  expect(await within(run).findByText('报告只收录了部分证据。', undefined, { timeout: 4000 })).toBeTruthy()
  expect(within(run).getByText('1 个步骤有警告')).toBeTruthy()
  expect(detailRequests).toBe(2)
})

it.each(['unknown', 'unavailable'])('recovers a %s run through the detail retry', async (status) => {
  let reads = 0
  const fetcher = vi.fn<Fetcher>(async input => {
    switch (String(input)) {
      case 'nexus/api/workflows/runs':
        return Response.json({ runs: [{ run_id: 'retry-run', name: '待恢复的运行', status }] })
      case 'nexus/api/workflows/runs/retry-run':
        reads += 1
        return Response.json({
          run_id: 'retry-run',
          status: reads === 1 ? 'running' : 'ok',
          steps: [{ id: 'recovered-step', status: reads === 1 ? 'running' : 'ok' }],
        })
      default:
        return Response.json({ workflows: [template] })
    }
  })
  const view = openWorkflows(fetcher)
  const card = within((await view.findByText('待恢复的运行')).closest('article')!)
  expect(reads).toBe(0)
  fireEvent.click(card.getByRole('button', { name: '重试读取明细' }))

  expect(await card.findByText('recovered-step')).toBeTruthy()
  expect(card.getByRole('button', { name: '停止运行' })).toBeTruthy()
  expect(card.queryByRole('button', { name: '重试读取明细' })).toBeNull()
  await card.findAllByText('已完成', { exact: true }, { timeout: 4000 })
  expect(card.queryByRole('button', { name: '停止运行' })).toBeNull()
  expect(reads).toBe(2)
})

it('shows a read error when retrying details of an unavailable run', async () => {
  const fetcher: Fetcher = async input => {
    switch (String(input)) {
      case 'nexus/api/workflows/runs':
        return Response.json({ runs: [{ run_id: 'offline-run', status: 'unavailable' }] })
      case 'nexus/api/workflows/runs/offline-run':
        return Response.json({ detail: '模拟读失败' }, { status: 503 })
      default:
        return Response.json({ workflows: [template] })
    }
  }
  const view = openWorkflows(fetcher)
  fireEvent.click(await view.findByRole('button', { name: '重试读取明细' }))
  expect((await view.findByRole('alert')).textContent).toBe('暂时无法读取工作流进度，正在重试。')
})

it('shows an application-level refusal even when the start response is HTTP 200', async () => {
  const fetcher: Fetcher = async input => {
    if (String(input) === 'nexus/api/workflows/citation_audit/run') {
      return Response.json({ status: 'degraded', error: '工作流引擎不可用。', run_id: 'not-started' })
    }
    return Response.json({ templates: [template], runs: [] })
  }

  const view = openWorkflows(fetcher)
  fireEvent.click(await view.findByRole('button', { name: '启动工作流' }))
  const alert = await view.findByRole('alert')
  expect(alert.textContent).toContain('工作流引擎不可用。')
  expect(view.queryByText('not-started')).toBeNull()
})

it('shows a stop request separately from actual termination', async () => {
  let stopRequested = false
  let statusReads = 0
  const fetcher: Fetcher = async input => {
    switch (String(input)) {
      case 'nexus/api/workflows/runs':
        return Response.json({ runs: [{ name: '正在核查', run_id: 'running', status: 'running' }] })
      case 'nexus/api/workflows/runs/running/stop':
        stopRequested = true
        return Response.json({ status: 'stop_requested' })
      case 'nexus/api/workflows/runs/running': {
        statusReads += 1
        const interrupted = stopRequested && statusReads > 1
        return Response.json({ name: '正在核查', run_id: 'running',
          status: interrupted ? 'interrupted' : 'running',
          stop_reason: interrupted ? 'user' : '', stop_requested: stopRequested })
      }
      default:
        return Response.json({})
    }
  }
  const view = openWorkflows(fetcher)
  const button = await view.findByRole('button', { name: /^停止运行$/u })
  fireEvent.click(button)
  await view.findByText('已请求停止', { exact: true })
  expect((button as HTMLButtonElement).disabled).toBe(true)
  expect(view.queryByText('已停止', { exact: true })).toBeNull()
  await view.findByText('已停止', { exact: true }, { timeout: 4000 })
  expect(view.queryByRole('button', { name: /^停止运行$/u })).toBeNull()
})
