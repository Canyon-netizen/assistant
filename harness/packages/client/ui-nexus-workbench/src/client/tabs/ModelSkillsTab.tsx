import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import clsx from 'clsx'
import type { PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import type { Fetcher } from '../api.ts'
import {
  cancelModelScopeTask,
  cancelOllamaPull,
  checkLocalAgents,
  checkModelScopeStatus,
  checkOllamaStatus,
  installModelScopeModel,
  loadFeatureModules,
  loadModelScopeTasks,
  loadOllamaModels,
  loadOllamaPullSuggestions,
  loadOllamaPulls,
  loadResearchSkills,
  pullOllamaModel,
  searchModelScope,
  setFeatureModule,
  type AgentStatus,
  type FeatureModule,
  type ModelScopeEntry,
  type ModelScopeStatus,
  type ModelTask,
  type OllamaPullSuggestions,
  type OllamaStatus,
  type ResearchSkill,
} from '../model-api.ts'
import { modelZh } from '../model-locales.ts'
import { WorkbenchMarkdown } from '../WorkbenchMarkdown.tsx'
import css from '../NexusWorkbenchPage.module.css'

type Translator = PropsLocale<'nexus.workbench'>['t']
type Props = { readonly fetcher: Fetcher; readonly t: Translator }
type TaskRow = ModelTask & { readonly label: string }
type Pane = 'ollama' | 'scope' | 'cli' | 'skills'

function isActiveTask(task: ModelTask): boolean {
  return task.status === 'queued' || task.status === 'running'
}

function useModelRequest() {
  const current = useRef<AbortController | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(false)

  useEffect(() => () => {
    current.current?.abort()
    current.current = null
  }, [])

  const run = useCallback(async (operation: (signal: AbortSignal) => Promise<void>) => {
    if (current.current) return
    const controller = new AbortController()
    current.current = controller
    setBusy(true)
    setError(false)
    try {
      await operation(controller.signal)
    } catch {
      if (!controller.signal.aborted) setError(true)
    } finally {
      if (current.current === controller) {
        current.current = null
        setBusy(false)
      }
    }
  }, [])

  return { busy, error, run }
}

function OperationStatus({ busy, error, t }: { readonly busy: boolean; readonly error: boolean; readonly t: Translator }) {
  if (error) return <p className={css.meta} role="alert">{t('models.requestFailed')}</p>
  if (busy) return <p className={css.meta} role="status">{t('models.loading')}</p>
  return null
}

function TaskList({ tasks, busy, onCancel, t }: {
  readonly tasks: readonly TaskRow[] | null
  readonly busy: boolean
  readonly onCancel: (taskId: string) => void
  readonly t: Translator
}) {
  if (tasks === null) return null
  return (
    <article className={css.card}>
      <h3 className={css.cardTitle}>{t('models.tasks')}</h3>
      {tasks.length === 0 && <p className={css.meta}>{t('models.tasksEmpty')}</p>}
      {tasks.map(task => (
        <div key={task.id} className={css.cardActions}>
          <span>{task.label}</span>
          <span className={css.meta}>{t(`models.task.${task.status}`)}</span>
          {task.status === 'running' && (
            <progress aria-label={t('models.progress')} max={100} value={Math.min(100, Math.max(0, task.percent || 0))} />
          )}
          {isActiveTask(task) && (
            <button className={css.btn} type="button" disabled={busy} onClick={() => onCancel(task.id)}>
              {t('models.cancel')}
            </button>
          )}
        </div>
      ))}
    </article>
  )
}

function OllamaSuggestions({ fetcher, t, onSelect, pullBusy }: Props & {
  readonly onSelect: (model: string) => void
  readonly pullBusy: boolean
}) {
  const { run, busy, error } = useModelRequest()
  const [suggestions, setSuggestions] = useState<OllamaPullSuggestions | null>(null)
  const load = useCallback(async (signal: AbortSignal) => {
    const result = await loadOllamaPullSuggestions(fetcher, signal)
    if (!signal.aborted) setSuggestions(result)
  }, [fetcher])

  useEffect(() => { void run(load) }, [run, load])

  return (
    <article className={css.card}>
      <h3 className={css.cardTitle}>{t('models.ollama.suggestions')}</h3>
      {busy && <p className={css.meta} role="status">{t('models.loading')}</p>}
      {error && (
        <div className={css.cardActions}>
          <span className={css.meta} role="alert">{t('models.ollama.suggestionsUnavailable')}</span>
          <button className={css.btn} type="button" onClick={() => { void run(load) }}>{t('models.ollama.suggestionsRetry')}</button>
        </div>
      )}
      {suggestions?.ramBudgetGb != null && <div className={css.meta}>{t('models.ollama.ramBudget', { size: String(suggestions.ramBudgetGb) })}</div>}
      {suggestions?.unifiedMemoryNote && <div className={css.meta}>{suggestions.unifiedMemoryNote}</div>}
      {suggestions?.models.length === 0 && <p className={css.meta}>{t('models.ollama.suggestionsEmpty')}</p>}
      {suggestions?.models.map(model => (
        <div key={model.tag} className={css.badgeRow}>
          <button className={css.btn} type="button" disabled={pullBusy} aria-label={t('models.ollama.suggestionSelect', { model: model.tag })} onClick={() => onSelect(model.tag)}>{model.tag}</button>
          <span className={clsx(css.pill, model.fit === 'fits' && css.pillOk, model.fit === 'overBudget' && css.pillWarn)}>
            {t(`models.ollama.fit.${model.fit}`)}
          </span>
          {model.estimatedRamGb !== null && <span className={css.meta}>{t('models.ollama.ramEstimate', { size: String(model.estimatedRamGb) })}</span>}
        </div>
      ))}
    </article>
  )
}

function OllamaPane({ fetcher, t }: Props) {
  const { run, busy, error } = useModelRequest()
  const [models, setModels] = useState<readonly string[] | null>(null)
  const [tasks, setTasks] = useState<readonly TaskRow[] | null>(null)
  const [status, setStatus] = useState<OllamaStatus | null>(null)
  const [name, setName] = useState('')
  const modelName = name.trim()
  const canPull = !!modelName && !tasks?.some(task => task.label === modelName && isActiveTask(task))
  const refresh = useCallback((signal: AbortSignal) => Promise.all([
    loadOllamaModels(fetcher, signal).then(result => { if (!signal.aborted) setModels(result.models) }),
    loadOllamaPulls(fetcher, signal).then(result => {
      if (!signal.aborted) setTasks(result.tasks.map(task => ({ ...task, label: task.model })))
    }),
  ]).then(() => undefined), [fetcher])

  useEffect(() => { void run(refresh) }, [run, refresh])

  function pull(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!canPull) return
    void run(async signal => {
      const task = await pullOllamaModel(fetcher, signal, modelName)
      if (signal.aborted) return
      setName('')
      setTasks(previous => [{ ...task, label: task.model }, ...(previous ?? []).filter(item => item.id !== task.id)])
    })
  }

  return (
    <div className={css.cardList}>
      <article className={css.card}>
        <div className={css.cardHeader}>
          <h3 className={css.cardTitle}>{t('models.ollama.title')}</h3>
          <button className={css.btn} type="button" disabled={busy} onClick={() => {
            void run(async signal => {
              const result = await checkOllamaStatus(fetcher, signal)
              if (!signal.aborted) setStatus(result)
            })
          }}>{t('models.ollama.check')}</button>
        </div>
        {status && <p className={css.meta} role="status">{t(status.running ? 'models.ollama.available' : status.installed ? 'models.ollama.stopped' : 'models.ollama.missing')} {status.version}</p>}
        <form className={css.searchBar} onSubmit={pull}>
          <input className={css.searchInput} value={name} maxLength={256} disabled={busy} onChange={event => setName(event.currentTarget.value)} aria-label={t('models.ollama.model')} placeholder={t('models.ollama.model')} />
          <button className={clsx(css.btn, css.btnPrimary)} type="submit" disabled={busy || !canPull}>{t('models.ollama.pull')}</button>
        </form>
      </article>
      <OperationStatus busy={busy} error={error} t={t} />
      <OllamaSuggestions fetcher={fetcher} t={t} onSelect={setName} pullBusy={busy} />
      <article className={css.card}>
        <div className={css.cardHeader}>
          <h3 className={css.cardTitle}>{t('models.installed')}</h3>
          <button className={css.btn} type="button" disabled={busy} onClick={() => { void run(refresh) }}>{t('models.refresh')}</button>
        </div>
        {models?.length === 0 && <p className={css.meta}>{t('models.installedEmpty')}</p>}
        {!!models?.length && <ul>{models.map(model => <li key={model}>{model}</li>)}</ul>}
      </article>
      <TaskList tasks={tasks} busy={busy} t={t} onCancel={taskId => {
        void run(async signal => {
          await cancelOllamaPull(fetcher, signal, taskId)
          if (!signal.aborted) setTasks(previous => previous?.map(task => task.id === taskId ? { ...task, status: 'cancelled' } : task) ?? null)
        })
      }} />
    </div>
  )
}

function ModelScopePane({ fetcher, t }: Props) {
  const { run, busy, error } = useModelRequest()
  const [query, setQuery] = useState('')
  const [status, setStatus] = useState<ModelScopeStatus | null>(null)
  const [models, setModels] = useState<readonly ModelScopeEntry[] | null>(null)
  const [tasks, setTasks] = useState<readonly TaskRow[] | null>(null)
  const activeModels = new Set(tasks?.filter(isActiveTask).map(task => task.label))
  const refresh = useCallback(async (signal: AbortSignal) => {
    const result = await loadModelScopeTasks(fetcher, signal)
    if (!signal.aborted) setTasks(result.tasks.map(task => ({ ...task, label: task.model_id })))
  }, [fetcher])

  useEffect(() => { void run(refresh) }, [run, refresh])

  function search(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!query.trim()) return
    void run(async signal => {
      const result = await searchModelScope(fetcher, signal, query.trim())
      if (signal.aborted) return
      setStatus(result)
      setModels(result.available ? result.models : null)
    })
  }

  return (
    <div className={css.cardList}>
      <article className={css.card}>
        <form className={css.searchBar} onSubmit={search}>
          <input type="search" className={css.searchInput} value={query} maxLength={120} disabled={busy} onChange={event => setQuery(event.currentTarget.value)} aria-label={t('models.scope.query')} placeholder={t('models.scope.query')} />
          <button className={clsx(css.btn, css.btnPrimary)} type="submit" disabled={busy || !query.trim()}>{t('models.scope.search')}</button>
        </form>
        <div className={css.cardActions}>
          <button className={css.btn} type="button" disabled={busy} onClick={() => {
            void run(async signal => {
              const result = await checkModelScopeStatus(fetcher, signal)
              if (!signal.aborted) setStatus(result)
            })
          }}>{t('models.scope.check')}</button>
          <button className={css.btn} type="button" disabled={busy} onClick={() => { void run(refresh) }}>{t('models.refresh')}</button>
        </div>
        {status && <p className={css.meta} role="status">{status.available && status.mode ? t('models.scope.connected', { mode: status.mode }) : t('models.scope.offline')}</p>}
      </article>
      <OperationStatus busy={busy} error={error} t={t} />
      {models?.length === 0 && <p className={css.meta}>{t('models.scope.noResults')}</p>}
      {models?.map(model => (
        <article key={model.model_id} className={css.card}>
          <h3 className={css.cardTitle}>{model.name}</h3>
          <div className={css.cardActions}>
            <span className={css.meta}>{model.model_id}</span>
            {model.size_gb !== null && <span className={css.meta}>{t('models.scope.size', { size: String(model.size_gb) })}</span>}
            <span className={css.pill}>{model.is_gguf ? 'GGUF' : t('models.scope.conversion')}</span>
          </div>
          {model.description && <WorkbenchMarkdown text={model.description} t={t} />}
          <div className={css.cardActions}>
            <button className={css.btn} type="button" disabled={busy || !status?.available || activeModels.has(model.model_id)} onClick={() => {
              void run(async signal => {
                const task = await installModelScopeModel(fetcher, signal, model.model_id)
                if (!signal.aborted) setTasks(previous => [{ ...task, label: task.model_id }, ...(previous ?? []).filter(item => item.id !== task.id)])
              })
            }}>{t('models.scope.install')}</button>
          </div>
        </article>
      ))}
      <TaskList tasks={tasks} busy={busy} t={t} onCancel={taskId => {
        void run(async signal => {
          await cancelModelScopeTask(fetcher, signal, taskId)
          if (!signal.aborted) setTasks(previous => previous?.map(task => task.id === taskId ? { ...task, status: 'cancelled' } : task) ?? null)
        })
      }} />
    </div>
  )
}

function LocalCliPane({ fetcher, t }: Props) {
  const { run, busy, error } = useModelRequest()
  const [agents, setAgents] = useState<readonly AgentStatus[] | null>(null)

  return (
    <article className={css.card}>
      <p className={css.meta}>{t('models.cli.hint')}</p>
      <div className={css.cardActions}>
        <button className={css.btn} type="button" disabled={busy} onClick={() => {
          void run(async signal => {
            const result = await checkLocalAgents(fetcher, signal)
            if (!signal.aborted) setAgents(result.agents)
          })
        }}>{t('models.cli.check')}</button>
      </div>
      <OperationStatus busy={busy} error={error} t={t} />
      {agents?.length === 0 && <p className={css.meta}>{t('models.cli.empty')}</p>}
      {agents?.map(agent => (
        <div key={agent.provider} className={css.badgeRow}>
          <span className={css.cardTitle}>{agent.label}</span>
          <span className={css.pill}>{t(agent.status === 'warn' ? 'models.cli.warning' : agent.installed ? 'models.cli.installed' : 'models.cli.missing')}</span>
          {agent.version && <span className={css.meta}>{agent.version}</span>}
        </div>
      ))}
    </article>
  )
}

function ResearchSkillsPane({ fetcher, t }: Props) {
  const { run, busy, error } = useModelRequest()
  const [modules, setModules] = useState<readonly FeatureModule[] | null>(null)
  const [skills, setSkills] = useState<readonly ResearchSkill[] | null>(null)
  const [filter, setFilter] = useState('')
  const refresh = useCallback((signal: AbortSignal) => Promise.all([
    loadFeatureModules(fetcher, signal).then(result => { if (!signal.aborted) setModules(result.modules) }),
    loadResearchSkills(fetcher, signal).then(result => { if (!signal.aborted) setSkills(result.skills) }),
  ]).then(() => undefined), [fetcher])

  useEffect(() => { void run(refresh) }, [run, refresh])

  const visibleSkills = skills?.filter(skill => `${skill.name} ${skill.category}`.toLowerCase().includes(filter.trim().toLowerCase()))
  return (
    <div className={css.cardList}>
      <OperationStatus busy={busy} error={error} t={t} />
      <article className={css.card}>
        <div className={css.cardHeader}>
          <h3 className={css.cardTitle}>{t('models.modules')}</h3>
          <button className={css.btn} type="button" disabled={busy} onClick={() => { void run(refresh) }}>{t('models.refresh')}</button>
        </div>
        {modules?.length === 0 && <p className={css.meta}>{t('models.modulesEmpty')}</p>}
        {modules?.map(module => {
          const key = `models.module.${module.id}`
          const label = Object.hasOwn(modelZh, key) ? t(key as keyof typeof modelZh) : module.name
          return (
            <label key={module.id} className={css.meta}>
              <input type="checkbox" checked={module.enabled} disabled={busy} onChange={event => {
                const enabled = event.currentTarget.checked
                void run(async signal => {
                  const result = await setFeatureModule(fetcher, signal, module.id, enabled)
                  if (!signal.aborted) setModules(result.modules)
                })
              }} /> {label}
            </label>
          )
        })}
      </article>
      <article className={css.card}>
        <h3 className={css.cardTitle}>{t('models.skills')}</h3>
        <input type="search" className={css.formInput} value={filter} onChange={event => setFilter(event.currentTarget.value)} aria-label={t('models.skillsFilter')} placeholder={t('models.skillsFilter')} />
        {visibleSkills?.length === 0 && <p className={css.meta}>{t('models.skillsEmpty')}</p>}
        {visibleSkills?.map(skill => (
          <details key={skill.name}>
            <summary>{skill.name} <span className={css.pill}>{skill.category}</span></summary>
            {skill.description && <WorkbenchMarkdown text={skill.description} t={t} />}
          </details>
        ))}
      </article>
    </div>
  )
}

/** Model management, explicit CLI verification, and research feature settings. */
export function ModelSkillsTab({ fetcher, t }: Props) {
  const [pane, setPane] = useState<Pane>('ollama')
  return (
    <section className={css.cardList} aria-label={t('tab.models')}>
      <div className={clsx(css.searchBar, css.subSwitch)}>
        {(['ollama', 'scope', 'cli', 'skills'] as const).map(id => (
          <button key={id} type="button" aria-pressed={pane === id} className={clsx(css.subSwitchBtn, pane === id && css.subSwitchBtnActive)} onClick={() => setPane(id)}>
            {t(`models.sub.${id}`)}
          </button>
        ))}
      </div>
      {pane === 'ollama' && <OllamaPane fetcher={fetcher} t={t} />}
      {pane === 'scope' && <ModelScopePane fetcher={fetcher} t={t} />}
      {pane === 'cli' && <LocalCliPane fetcher={fetcher} t={t} />}
      {pane === 'skills' && <ResearchSkillsPane fetcher={fetcher} t={t} />}
    </section>
  )
}
