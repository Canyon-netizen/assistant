/**
 * Persistent Chinese translation cache for paper titles & abstracts.
 * Uses atomic JSON writes under `~/.dsh/nexus-paper-zh-cache.json` and
 * single-flight deduplication so each paper is translated at most once.
 */
import { createHash } from 'node:crypto'
import { mkdirSync, readFileSync, renameSync, writeFileSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import type { NexusPaperTranslateItem, NexusPaperZhTranslation } from './shared.ts'

export const DEFAULT_ZH_CACHE_PATH = path.join(os.homedir(), '.dsh', 'nexus-paper-zh-cache.json')
const MAX_CACHE_ENTRIES = 1500
const MAX_BATCH_ITEMS = 8

interface StoredZhEntry extends NexusPaperZhTranslation {
  readonly sourceHash: string
}

interface StoredZhCacheFile {
  readonly version: 1
  readonly entries: Record<string, StoredZhEntry>
}

export interface HostLlmStreamChunk {
  readonly type: string
  readonly text?: string
  readonly reason?: {
    readonly kind?: string
    readonly failure?: { readonly message?: string }
  }
}

export interface HostLlmLike {
  stream(options: Record<string, unknown>): AsyncIterable<HostLlmStreamChunk>
}

export interface ZhTranslateRoute {
  readonly provider: string
  readonly model: string
}

const inFlightTranslations = new Map<string, Promise<NexusPaperZhTranslation | undefined>>()

export function computeSourceHash(title: string, abstract: string): string {
  return createHash('sha256')
    .update(`${title.trim()}\n---\n${abstract.trim()}`)
    .digest('hex')
    .slice(0, 16)
}

export function isAlreadyChinese(text: string): boolean {
  const trimmed = text.trim()
  if (trimmed.length === 0) return false
  const cjkMatches = trimmed.match(/[\u4e00-\u9fff]/g)
  const cjkCount = cjkMatches ? cjkMatches.length : 0
  if (cjkCount < 15) return false
  return cjkCount / trimmed.length >= 0.25
}

function loadRawCache(cachePath: string): Record<string, StoredZhEntry> {
  try {
    const raw = readFileSync(cachePath, 'utf8')
    const parsed = JSON.parse(raw) as Partial<StoredZhCacheFile>
    if (!parsed || typeof parsed !== 'object' || !parsed.entries || typeof parsed.entries !== 'object') {
      return {}
    }
    const entries = new Map<string, StoredZhEntry>()
    for (const [id, item] of Object.entries(parsed.entries)) {
      if (
        item &&
        typeof item === 'object' &&
        typeof item.id === 'string' &&
        typeof item.titleZh === 'string' &&
        typeof item.abstractZh === 'string' &&
        typeof item.sourceHash === 'string'
      ) {
        entries.set(id, item)
      }
    }
    return Object.fromEntries(entries)
  } catch {
    return {}
  }
}

export function readZhCacheEntries(
  ids: readonly string[],
  cachePath = DEFAULT_ZH_CACHE_PATH,
): Record<string, NexusPaperZhTranslation> {
  if (ids.length === 0) return {}
  const all = loadRawCache(cachePath)
  const result = new Map<string, NexusPaperZhTranslation>()
  for (const id of ids) {
    const found = all[id]
    if (found) {
      result.set(id, {
        id: found.id,
        titleZh: found.titleZh,
        abstractZh: found.abstractZh,
        translatedAt: found.translatedAt,
      })
    }
  }
  return Object.fromEntries(result)
}

export function writeZhCacheEntries(
  updates: readonly StoredZhEntry[],
  cachePath = DEFAULT_ZH_CACHE_PATH,
): void {
  if (updates.length === 0) return
  const existing = loadRawCache(cachePath)
  const merged = new Map<string, StoredZhEntry>(Object.entries(existing))
  for (const entry of updates) {
    merged.set(entry.id, entry)
  }

  let list = Array.from(merged.values())
  if (list.length > MAX_CACHE_ENTRIES) {
    list = list
      .sort((a, b) => b.translatedAt.localeCompare(a.translatedAt))
      .slice(0, MAX_CACHE_ENTRIES)
  }
  const bounded = new Map<string, StoredZhEntry>()
  for (const item of list) {
    bounded.set(item.id, item)
  }

  mkdirSync(path.dirname(cachePath), { recursive: true })
  const payload: StoredZhCacheFile = {
    version: 1,
    entries: Object.fromEntries(bounded),
  }
  const tmpPath = `${cachePath}.${process.pid}.${Date.now()}.tmp`
  writeFileSync(tmpPath, JSON.stringify(payload, null, 2), 'utf8')
  renameSync(tmpPath, cachePath)
}

function parseTranslationJsonArray(rawText: string): Array<{
  readonly id: string
  readonly titleZh: string
  readonly abstractZh: string
}> {
  const stripped = rawText
    .replace(/```json\s*/gi, '')
    .replace(/```\s*/g, '')
    .trim()
  const start = stripped.indexOf('[')
  const end = stripped.lastIndexOf(']')
  if (start === -1 || end === -1 || end <= start) return []
  try {
    const parsed = JSON.parse(stripped.slice(start, end + 1)) as unknown
    if (!Array.isArray(parsed)) return []
    const out: Array<{ readonly id: string; readonly titleZh: string; readonly abstractZh: string }> = []
    for (const row of parsed) {
      if (!row || typeof row !== 'object') continue
      const rec = row as { id?: unknown; title_zh?: unknown; abstract_zh?: unknown; titleZh?: unknown; abstractZh?: unknown }
      const id = typeof rec.id === 'string' ? rec.id.trim() : ''
      const titleZh = typeof rec.title_zh === 'string'
        ? rec.title_zh.trim()
        : (typeof rec.titleZh === 'string' ? rec.titleZh.trim() : '')
      const abstractZh = typeof rec.abstract_zh === 'string'
        ? rec.abstract_zh.trim()
        : (typeof rec.abstractZh === 'string' ? rec.abstractZh.trim() : '')
      if (id && (titleZh || abstractZh)) {
        out.push({ id, titleZh, abstractZh })
      }
    }
    return out
  } catch {
    return []
  }
}

export async function translatePapersToZh(
  llm: HostLlmLike,
  route: ZhTranslateRoute,
  rawItems: readonly NexusPaperTranslateItem[],
  cachePath = DEFAULT_ZH_CACHE_PATH,
  signal?: AbortSignal,
): Promise<Record<string, NexusPaperZhTranslation>> {
  const items = rawItems.slice(0, MAX_BATCH_ITEMS)
  if (items.length === 0) return {}

  const existing = loadRawCache(cachePath)
  const resolved = new Map<string, NexusPaperZhTranslation>()
  const pendingPromises: Array<Promise<void>> = []
  const toTranslate: NexusPaperTranslateItem[] = []

  for (const item of items) {
    const hash = computeSourceHash(item.title, item.abstract)
    const cached = existing[item.id]
    if (cached && cached.sourceHash === hash && cached.abstractZh.length > 0) {
      resolved.set(item.id, {
        id: cached.id,
        titleZh: cached.titleZh,
        abstractZh: cached.abstractZh,
        translatedAt: cached.translatedAt,
      })
      continue
    }
    if (isAlreadyChinese(item.abstract)) {
      resolved.set(item.id, {
        id: item.id,
        titleZh: item.title,
        abstractZh: item.abstract,
        translatedAt: new Date().toISOString(),
      })
      continue
    }
    const active = inFlightTranslations.get(item.id)
    if (active) {
      pendingPromises.push(active.then((res) => {
        if (res) resolved.set(item.id, res)
      }))
      continue
    }
    toTranslate.push(item)
  }

  if (toTranslate.length > 0) {
    const batchPromise = (async (): Promise<Record<string, NexusPaperZhTranslation>> => {
      const promptInput = toTranslate.map(item => ({
        id: item.id,
        title: item.title,
        abstract: item.abstract,
      }))
      const prompt = [
        '请将以下学术论文的标题与摘要忠实、流畅地翻译为简体中文。',
        '要求：保留专有名词、模型/数据集名称及英文缩写（如 LLM、AWE-bench、arXiv 等），不要删减信息，不要添加原文没有的结论。',
        '只输出严格合法的 JSON 数组，不要包含任何解释或 Markdown 代码块，格式如下：',
        '[{"id":"论文id","title_zh":"中文标题","abstract_zh":"中文摘要"}]',
        '',
        JSON.stringify(promptInput),
      ].join('\n')

      let output = ''
      let errMessage = ''
      for await (const chunk of llm.stream({
        provider: route.provider,
        model: route.model,
        reasoningEffort: 'low',
        system: '你是严谨的计算机与人工智能科研翻译助手，只返回严格 JSON 数组。',
        messages: [
          {
            id: `zh-${Date.now()}`,
            role: 'user',
            content: [{ type: 'text', text: prompt }],
            source: { kind: 'user' },
            timestamp: Date.now(),
          },
        ],
        ...(signal === undefined ? {} : { signal }),
      })) {
        if (chunk.type === 'text-delta' && typeof chunk.text === 'string') {
          output += chunk.text
        } else if (chunk.type === 'finish' && chunk.reason?.kind === 'error') {
          errMessage = chunk.reason.failure?.message ?? 'translation failed'
        }
      }

      if (errMessage && output.trim().length === 0) {
        throw new Error(errMessage)
      }

      const parsedRows = parseTranslationJsonArray(output)
      const now = new Date().toISOString()
      const storedUpdates: StoredZhEntry[] = []
      const batchMap = new Map<string, NexusPaperZhTranslation>()

      for (const row of parsedRows) {
        const src = toTranslate.find(it => it.id === row.id)
        if (!src) continue
        const entry: StoredZhEntry = {
          id: src.id,
          titleZh: row.titleZh || src.title,
          abstractZh: row.abstractZh || src.abstract,
          translatedAt: now,
          sourceHash: computeSourceHash(src.title, src.abstract),
        }
        storedUpdates.push(entry)
        batchMap.set(src.id, {
          id: entry.id,
          titleZh: entry.titleZh,
          abstractZh: entry.abstractZh,
          translatedAt: entry.translatedAt,
        })
      }
      if (storedUpdates.length > 0) {
        writeZhCacheEntries(storedUpdates, cachePath)
      }
      return Object.fromEntries(batchMap)
    })()

    for (const item of toTranslate) {
      const perItemPromise = batchPromise
        .then(map => map[item.id])
        .catch(() => undefined)
        .finally(() => {
          inFlightTranslations.delete(item.id)
        })
      inFlightTranslations.set(item.id, perItemPromise)
    }

    const batchOut = await batchPromise
    for (const [k, v] of Object.entries(batchOut)) {
      resolved.set(k, v)
    }
  }

  if (pendingPromises.length > 0) {
    await Promise.all(pendingPromises)
  }

  return Object.fromEntries(resolved)
}
