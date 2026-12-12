import { chromium } from 'playwright'
import { expect, it } from 'vitest'
import { brandString } from '@deepseek-ai/dsh-brand'
import { type ToolCallId, createAssistantMessage, createToolResultMessage, createUserMessage } from '@deepseek-ai/dsh-llm'
import { SESSION_FORMAT_VERSION } from '@deepseek-ai/dsh-session'
import { launchWebScaffold, seedSession } from './scaffold.ts'
import { expandOwningTurnProcess, newEnglishPage } from './support.ts'
import { openSyntheticSession } from './synthetic-session.ts'

const TOOL = 'mcp__nexus_research__papers_search'
const TITLE = 'Scoped paper comparison'
const matched = '2610.00101v1'
const opening = '2610.00102v1'
const missing = '2610.00103v9'

async function scopedSearchSession(indexAvailable: boolean): Promise<string> {
  await using fixture = await openSyntheticSession('nexus-paper-scope-source')
  const { session } = fixture
  const callId = brandString<ToolCallId>('nexus-paper-scope-call')
  const args = JSON.stringify({ query: '实验设置', paper_ids: [matched, opening, missing] })
  session.append('turn/start', { turn: 1 })
  const user = session.append('user/message', createUserMessage({
    content: [{ type: 'text', text: 'Compare the experimental setup for these three papers.' }],
    source: { kind: 'user' },
  }), { surfaceOp: 'append' })
  session.append('session/title', { title: TITLE, messageSeqs: [user.seq], source: { kind: 'fallback' } })
  session.append('step/start', { turn: 1, step: 1 })
  session.append('assistant/message', {
    stream: [], turn: 1, step: 1,
    message: createAssistantMessage({
      content: [{ type: 'tool-call', id: callId, name: TOOL, arguments: args }],
      source: { provider: 'fixture', model: 'fixture' },
    }),
  }, { surfaceOp: 'append' })
  const call = session.append('tool/call', { callId, name: TOOL, arguments: args, turn: 1, step: 1 })
  const result = {
    items: [
      ...(indexAvailable ? [{
        paper_id: matched, title: 'Benchmark evaluation', section: 'Evaluation', why: 'Five trials were run.',
        score: 0.7, year: 2026, user_state: {}, evidence_kind: 'query_match',
      }] : []),
      { paper_id: opening, title: 'Background methods', section: 'Introduction', why: 'The introduction describes prior work.',
        score: 0, year: 2026, user_state: {}, evidence_kind: 'opening_excerpt' },
    ],
    scope: { papers: [
      { paper_id: matched, status: indexAvailable ? 'matched' : 'no_excerpt' },
      { paper_id: opening, status: 'opening_excerpt' },
      { paper_id: missing, status: 'missing' },
    ] },
    ...(indexAvailable ? {
      zh_bridge: '实验设置',
    } : {
      search_status: {
        state: 'no_index',
        message: '正文索引缺失或为空。请检查论文导入和正文索引状态，当前无法确认是否有正文命中。',
      },
    }),
    untrusted_text: true,
  }
  session.append('tool/result', {
    turn: 1, step: 1,
    message: createToolResultMessage({
      callId, isError: false, content: [{ type: 'text', text: JSON.stringify(result) }],
    }),
  }, { surfaceOp: 'append', sourceEventSeqs: [call.seq] })
  session.append('step/end', { turn: 1, step: 1 })
  session.append('step/start', { turn: 1, step: 2 })
  session.append('assistant/message', {
    stream: [], turn: 1, step: 2,
    message: createAssistantMessage({
      content: [{ type: 'text', text: 'Here is the available evidence.' }],
      source: { provider: 'fixture', model: 'fixture' },
    }),
  }, { surfaceOp: 'append' })
  session.append('step/end', { turn: 1, step: 2 })
  session.append('turn/end', { turn: 1, reason: { kind: 'completed' } })
  return [
    JSON.stringify({
      type: 'session', version: SESSION_FORMAT_VERSION, id: '{{sessionId}}',
      createdAt: 0, cwd: '{{cwd}}', isSeeded: false, delegationDepth: 0,
    }),
    ...session.snapshotEvents().map(event => JSON.stringify(event)),
    '',
  ].join('\n')
}

it.each([
  {
    name: 'matched evidence',
    indexAvailable: true,
    summary: 'Selected 3 papers · Matched 1 · Missing 1 · English search terms were added for 实验设置',
  },
  {
    name: 'unavailable index',
    indexAvailable: false,
    summary: 'Selected 3 papers · Matched 0 · Missing 1 · Full-text index unavailable',
  },
])('shows $name and opening excerpts in the original conversation tool card', async ({ indexAvailable, summary }) => {
  const scaffold = await launchWebScaffold({})
  try {
    await seedSession(scaffold, await scopedSearchSession(indexAvailable), 'nexus-paper-scope-e2e')
    const executablePath = process.env.DSH_PLAYWRIGHT_EXECUTABLE_PATH
    const browser = await chromium.launch(executablePath === undefined ? {} : { executablePath })
    try {
      const page = await newEnglishPage(browser)
      await page.goto(scaffold.authenticatedUrl)
      await page.locator('[class*="frame"]').waitFor()
      await page.getByRole('treeitem').first().click()
      await page.getByRole('treeitem').nth(1).click({ timeout: 15_000 })

      const card = page.locator('[data-tool="' + TOOL + '"]')
      await expandOwningTurnProcess(page, card)
      await card.getByText(summary, { exact: true }).waitFor()
      expect(await card.getAttribute('data-state')).toBe('ok')
      await card.getByRole('button', { expanded: false }).first().click()
      await card.getByText('Opening excerpts for ' + opening, { exact: false }).waitFor()
      await card.getByText('Missing from the library ' + missing, { exact: false }).waitFor()
      await page.close()
    } finally {
      await browser.close()
    }
  } finally {
    await scaffold.close()
  }
})
