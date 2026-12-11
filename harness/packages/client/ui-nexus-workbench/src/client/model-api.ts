import { NEXUS_API_PREFIX_ROUTE } from '@nexus/dsh-host-nexus-bridge/shared'
import { readJson, type Fetcher } from './api.ts'

export interface OllamaStatus {
  readonly installed: boolean
  readonly running: boolean
  readonly version: string
}

interface OllamaPullSuggestion {
  readonly tag: string
  readonly fit: 'fits' | 'overBudget' | 'unknown'
  readonly estimatedRamGb: number | null
}

export interface OllamaPullSuggestions {
  readonly models: readonly OllamaPullSuggestion[]
  readonly unifiedMemoryNote: string | null
  readonly ramBudgetGb: number | null
}

export type ModelTaskStatus = 'queued' | 'running' | 'success' | 'error' | 'cancelled'

export interface ModelTask {
  readonly id: string
  readonly status: ModelTaskStatus
  readonly percent: number
}

interface ModelScopeTask extends ModelTask {
  readonly model_id: string
  readonly tag: string
}

interface OllamaTask extends ModelTask {
  readonly model: string
}

export interface ModelScopeEntry {
  readonly model_id: string
  readonly name: string
  readonly size_gb: number | null
  readonly is_gguf: boolean
  readonly description: string
}

export interface ModelScopeStatus {
  readonly available: boolean
  readonly mode: 'sdk' | 'http' | null
}

export interface AgentStatus {
  readonly provider: string
  readonly label: string
  readonly installed: boolean
  readonly status: 'ok' | 'warn' | 'error'
  readonly version: string
  readonly model_names?: readonly string[]
}

export interface FeatureModule {
  readonly id: string
  readonly name: string
  readonly enabled: boolean
}

export interface ResearchSkill {
  readonly name: string
  readonly category: string
  readonly description: string
}

async function request<T>(fetcher: Fetcher, signal: AbortSignal, path: string, write?: { method: 'POST' | 'PUT'; body: object }): Promise<T> {
  return readJson<T>(await fetcher(`${NEXUS_API_PREFIX_ROUTE}${path}`, {
    signal,
    headers: { accept: 'application/json', ...(write ? { 'content-type': 'application/json' } : {}) },
    ...(write ? { method: write.method, body: JSON.stringify(write.body) } : {}),
  }))
}

export function loadOllamaModels(fetcher: Fetcher, signal: AbortSignal) {
  return request<{ readonly models: readonly string[] }>(fetcher, signal, '/llm/models/local')
}

export function checkOllamaStatus(fetcher: Fetcher, signal: AbortSignal) {
  return request<OllamaStatus>(fetcher, signal, '/llm/ollama/status')
}

export function loadOllamaPulls(fetcher: Fetcher, signal: AbortSignal) {
  return request<{ readonly tasks: readonly OllamaTask[] }>(fetcher, signal, '/llm/pulls')
}

export async function loadOllamaPullSuggestions(fetcher: Fetcher, signal: AbortSignal): Promise<OllamaPullSuggestions> {
  const result = await request<unknown>(fetcher, signal, '/llm/pull/suggestions')
  if (typeof result !== 'object' || result === null || !('models' in result) || !Array.isArray(result.models)) {
    throw new Error('Invalid Ollama pull suggestions')
  }
  const ramUnknown = 'ram_unknown' in result && result.ram_unknown === true
  const ramBudgetGb = !ramUnknown && 'ram_budget_gb' in result && typeof result.ram_budget_gb === 'number'
    ? result.ram_budget_gb
    : null
  const unifiedMemoryNote = 'memory_model' in result && result.memory_model === 'unified'
    && 'memory_model_note' in result && typeof result.memory_model_note === 'string'
    ? result.memory_model_note.trim()
    : null
  const rows: readonly unknown[] = result.models
  const models = rows.map((row): OllamaPullSuggestion => {
    if (typeof row !== 'object' || row === null || !('tag' in row) || typeof row.tag !== 'string' || !row.tag.trim()) {
      throw new Error('Invalid Ollama model recommendation')
    }
    const fits = !ramUnknown && 'fits' in row ? row.fits : null
    let fit: OllamaPullSuggestion['fit'] = 'unknown'
    if (typeof fits === 'boolean') fit = fits ? 'fits' : 'overBudget'
    const estimatedRamGb = 'ram_gb' in row && typeof row.ram_gb === 'number' ? row.ram_gb : null
    return { tag: row.tag, fit, estimatedRamGb }
  })
  return { models, unifiedMemoryNote, ramBudgetGb }
}

export async function pullOllamaModel(fetcher: Fetcher, signal: AbortSignal, model: string) {
  const result = await request<{ readonly status: string; readonly task?: OllamaTask }>(fetcher, signal, '/llm/pull', {
    method: 'POST', body: { model },
  })
  if (result.status !== 'ok' || !result.task) throw new Error('Ollama pull was not queued')
  return result.task
}

export async function cancelOllamaPull(fetcher: Fetcher, signal: AbortSignal, id: string) {
  const result = await request<{ readonly status: string }>(fetcher, signal, `/llm/pulls/${encodeURIComponent(id)}/cancel`, {
    method: 'POST', body: {},
  })
  if (result.status !== 'ok') throw new Error('Ollama pull was not cancelled')
}

export function checkModelScopeStatus(fetcher: Fetcher, signal: AbortSignal) {
  return request<ModelScopeStatus>(fetcher, signal, '/modelscope/status')
}

export function searchModelScope(fetcher: Fetcher, signal: AbortSignal, query: string) {
  const params = new URLSearchParams({ q: query, max_gb: '0' })
  return request<ModelScopeStatus & { readonly models: readonly ModelScopeEntry[] }>(fetcher, signal, `/modelscope/models?${params}`)
}

export function loadModelScopeTasks(fetcher: Fetcher, signal: AbortSignal) {
  return request<{ readonly tasks: readonly ModelScopeTask[] }>(fetcher, signal, '/modelscope/tasks')
}

export async function installModelScopeModel(fetcher: Fetcher, signal: AbortSignal, modelId: string): Promise<ModelScopeTask> {
  const result = await request<{
    readonly ok: boolean; readonly task_id?: string; readonly model_id: string; readonly tag: string; readonly status: ModelTaskStatus
  }>(fetcher, signal, '/modelscope/install', { method: 'POST', body: { model_id: modelId } })
  if (!result.ok || !result.task_id) throw new Error('ModelScope install was not queued')
  return { id: result.task_id, model_id: result.model_id, tag: result.tag, status: result.status, percent: 0 }
}

export async function cancelModelScopeTask(fetcher: Fetcher, signal: AbortSignal, id: string) {
  const result = await request<{ readonly cancelled: boolean }>(fetcher, signal, `/modelscope/tasks/${encodeURIComponent(id)}/cancel`, {
    method: 'POST', body: {},
  })
  if (!result.cancelled) throw new Error('ModelScope install was not cancelled')
}

export function checkLocalAgents(fetcher: Fetcher, signal: AbortSignal) {
  return request<{ readonly agents: readonly AgentStatus[] }>(fetcher, signal, '/cli-agents/status')
}

export function loadFeatureModules(fetcher: Fetcher, signal: AbortSignal) {
  return request<{ readonly modules: readonly FeatureModule[] }>(fetcher, signal, '/feature-modules')
}

export function setFeatureModule(fetcher: Fetcher, signal: AbortSignal, id: string, enabled: boolean) {
  return request<{ readonly modules: readonly FeatureModule[] }>(fetcher, signal, '/feature-modules', {
    method: 'PUT', body: { modules: { [id]: enabled } },
  })
}

export function loadResearchSkills(fetcher: Fetcher, signal: AbortSignal) {
  return request<{ readonly skills: readonly ResearchSkill[] }>(fetcher, signal, '/skills/list?details=true')
}
