import { useState } from 'react'
import type { NexusResearchProjectItem } from '@nexus/dsh-host-nexus-bridge/shared'
import { fetchResearchProjects } from '../api.ts'
import {
  adoptProposalOption, generateProposals, loadProposal, loadProposalHistory, loadProposalPresets,
  proposalPresets, synthesizeProposalOptions, type ProposalSet,
} from '../proposals-api.ts'
import { WorkbenchMarkdown } from '../WorkbenchMarkdown.tsx'
import type { IdeasTabProps } from './IdeasTab.tsx'
import css from '../NexusWorkbenchPage.module.css'

export function IdeasProposalsPanel({ fetcher, onStartChat, onExplore, t }: IdeasTabProps) {
  const [visible, setVisible] = useState(false)
  const [presets, setPresets] = useState<readonly typeof proposalPresets[number][]>(proposalPresets)
  const [projects, setProjects] = useState<readonly NexusResearchProjectItem[]>([])
  const [history, setHistory] = useState<readonly ProposalSet[]>([])
  const [preset, setPreset] = useState<typeof proposalPresets[number]>('general')
  const [project, setProject] = useState('')
  const [count, setCount] = useState(3)
  const [prompt, setPrompt] = useState('')
  const [context, setContext] = useState('')
  const [instruction, setInstruction] = useState('')
  const [chosen, setChosen] = useState<readonly string[]>([])
  const [current, setCurrent] = useState<ProposalSet | null>(null)
  const [adopted, setAdopted] = useState('')
  const [busy, setBusy] = useState(false)
  const [failed, setFailed] = useState(false)

  function run(operation: () => Promise<void>): void {
    setBusy(true)
    setFailed(false)
    void operation().catch(() => setFailed(true)).finally(() => setBusy(false))
  }

  function show(proposal: ProposalSet): void {
    setCurrent(proposal)
    setAdopted('')
    setChosen([])
    setInstruction('')
  }

  function toggle(): void {
    setVisible(!visible)
    if (visible) return
    run(async () => {
      const [available, saved, availableProjects] = await Promise.all([
        loadProposalPresets(fetcher), loadProposalHistory(fetcher), fetchResearchProjects(fetcher),
      ])
      const supported = proposalPresets.filter(key => Object.hasOwn(available.presets, key))
      if (supported.length > 0) setPresets(supported)
      setHistory(saved)
      setProjects(availableProjects.projects)
    })
  }

  async function generate(): Promise<void> {
    const proposal = await generateProposals(fetcher, {
      prompt: prompt.trim(), context: context.trim(), preset, num_options: count, project_id: project,
    })
    show(proposal)
    setHistory(previous => [proposal, ...previous].slice(0, 20))
  }

  return (
    <section className={css.card} aria-busy={busy} aria-label={t('proposals.title')}>
      <h3 className={css.cardTitle}>{t('proposals.title')}</h3>
      <button type="button" className={css.btn} aria-expanded={visible} disabled={busy} onClick={toggle}>
        {t('proposals.title')}
      </button>
      {visible && <>
        {busy && <p role="status">{t('proposals.loading')}</p>}
        {failed && <p role="alert">{t('proposals.failed')}</p>}
        <form className={css.cardList} onSubmit={event => { event.preventDefault(); run(generate) }}>
          <label>{t('proposals.prompt')}
            <textarea className={css.textarea} disabled={busy} required maxLength={12000}
              value={prompt} onChange={event => setPrompt(event.target.value)} />
          </label>
          <label>{t('proposals.context')}
            <textarea className={css.textarea} disabled={busy} maxLength={20000}
              value={context} onChange={event => setContext(event.target.value)} />
          </label>
          <div className={css.cardActions}>
            <label>{t('proposals.preset')}
              <select className={css.formInput} value={preset} disabled={busy} onChange={event => {
                const selected = presets.find(value => value === event.target.value)
                if (selected) setPreset(selected)
              }}>
                {presets.map(value => <option key={value} value={value}>{t(`proposals.${value}`)}</option>)}
              </select>
            </label>
            <label>{t('proposals.count')}
              <select className={css.formInput} value={count} disabled={busy}
                onChange={event => setCount(Number(event.target.value))}>
                {[2, 3, 4].map(value => <option key={value} value={value}>{value}</option>)}
              </select>
            </label>
            <label>{t('proposals.project')}
              <select className={css.formInput} value={project} disabled={busy} onChange={event => setProject(event.target.value)}>
                <option value="">{t('proposals.noProject')}</option>
                {projects.map(item => <option key={item.id} value={item.id}>{item.title}</option>)}
              </select>
            </label>
          </div>
          <button type="submit" className={css.btn} disabled={busy || !prompt.trim()}>{t('proposals.generate')}</button>
        </form>
        <section aria-label={t('proposals.history')}>
          <h4 className={css.cardTitle}>{t('proposals.history')}</h4>
          {history.length === 0 && <p className={css.meta}>{t('proposals.empty')}</p>}
          <ul>
            {history.map(proposal => <li key={proposal.proposal_id}>
              <button type="button" className={css.btn} disabled={busy} aria-pressed={proposal.proposal_id === current?.proposal_id}
                onClick={() => run(async () => show(await loadProposal(fetcher, proposal.proposal_id)))}>
                {proposal.prompt}
              </button>
            </li>)}
          </ul>
        </section>
        {current && <>
          <h4 className={css.cardTitle}>{current.prompt}</h4>
          <div className={css.cardGrid}>
            {current.options.map(option => <article className={css.card} key={option.option_id}>
              <h5 className={css.cardTitle}>{option.title}</h5>
              <span className={css.meta}>{option.angle} · {t(`proposals.${option.effort_level}`)}</span>
              {option.error ? <p role="alert">{option.error}</p> : <>
                <p>{option.summary}</p>
                {onExplore && <button type="button" className={css.btn}
                  onClick={() => onExplore({ kind: 'start', topic: option.title, constraints: option.summary })}>
                  {t('topic.exploreFromItem')}
                </button>}
                <p><strong>{t('proposals.bestFor')}</strong> {option.best_for}</p>
                {(['steps', 'pros', 'cons'] as const).map(list => <div key={list}>
                  <strong>{t(`proposals.${list}`)}</strong>
                  <ol>{option[list].map((item, index) => <li key={index}>{item}</li>)}</ol>
                </div>)}
                <details><summary>{t('proposals.preview')}</summary><WorkbenchMarkdown t={t} text={option.draft_content} /></details>
                <label className={css.toggleRow}>
                  <input type="checkbox" disabled={busy} checked={chosen.includes(option.option_id)}
                    onChange={event => {
                      const selected = event.target.checked
                      setChosen(previous => selected ? [...previous, option.option_id] : previous.filter(id => id !== option.option_id))
                    }} />{t('proposals.include')}
                </label>
                <button type="button" className={css.btn} disabled={busy} onClick={() => run(async () => {
                  const result = await adoptProposalOption(fetcher, current.proposal_id, option.option_id)
                  setCurrent(result.proposal)
                  setAdopted(result.adopted_prompt)
                })}>{t(current.selected_option_id === option.option_id ? 'proposals.adopted' : 'proposals.adopt')}</button>
              </>}
            </article>)}
          </div>
          {adopted && <button type="button" className={css.btn} onClick={() => onStartChat(adopted)}>{t('proposals.openInChat')}</button>}
          <form className={css.cardList} onSubmit={event => {
            event.preventDefault()
            run(async () => {
              const result = await synthesizeProposalOptions(fetcher, current.proposal_id, chosen, instruction.trim())
              setCurrent({ ...current, synthesized_result: result.synthesis })
            })
          }}>
            <label>{t('proposals.instruction')}
              <input className={css.formInput} value={instruction} disabled={busy} maxLength={2000}
                onChange={event => setInstruction(event.target.value)} />
            </label>
            <button type="submit" className={css.btn} disabled={busy || chosen.length < 2}>
              {t('proposals.synthesize')}
            </button>
          </form>
          {current.synthesized_result && <article className={css.card} aria-label={t('proposals.synthesis')}>
            <h5>{current.synthesized_result.title}</h5>
            <p>{current.synthesized_result.summary}</p>
            <WorkbenchMarkdown t={t} text={current.synthesized_result.merged_content} />
            <p>{current.synthesized_result.rationale}</p>
            <button type="button" className={css.btn} onClick={() => {
              const text = current.synthesized_result?.merged_content
              if (text) onStartChat(text)
            }}>{t('proposals.openInChat')}</button>
          </article>}
        </>}
      </>}
    </section>
  )
}
