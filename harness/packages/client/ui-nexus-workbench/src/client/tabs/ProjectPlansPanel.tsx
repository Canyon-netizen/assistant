import { useEffect, useState } from 'react'
import clsx from 'clsx'
import type { PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import { NexusApiError, type Fetcher } from '../api.ts'
import {
  approveProjectPlan, loadProjectPlans, planWorkflows, savePilotOutcome, saveProjectPlan,
  setPlanTaskStatus, stopProjectPlan, type PilotDecision, type PlanContent, type PlanStep, type ProjectPlan, type TaskStatus,
} from '../project-plan-api.ts'
import { loadTopicReport, type TopicEntry, type TopicReport } from '../topic-api.ts'
import { ProjectExperimentPanel } from './ProjectExperimentPanel.tsx'
import { PilotProtocol } from './PilotProtocol.tsx'
import { isReviewTaskId, type OpenTaskReview } from '../task-review-api.ts'
import css from '../NexusWorkbenchPage.module.css'

type Labels = PropsLocale<'nexus.workbench'>
type Explore = (entry: TopicEntry) => void
type Change = (operation: () => Promise<ProjectPlan>, notice?: 'saved' | 'approved' | 'outcomeSaved') => void
type ExplorationSource = NonNullable<ProjectPlan['origin']['exploration']>

const stepFields = { title: 300, instructions: 1200, output: 400, acceptance: 600 } as const
const blankStep: PlanStep = { title: '', instructions: '', output: '', acceptance: '', workflow: 'manual' }
const taskStates: readonly TaskStatus[] = ['pending', 'in_progress', 'completed']
const decisions: readonly PilotDecision[] = ['advance', 'stop', 'inconclusive']

function SourcePreview({ source, fetcher, t }: Labels & { readonly source: ExplorationSource; readonly fetcher: Fetcher }) {
  const { id, direction_index: index, phase } = source
  const [report, setReport] = useState<TopicReport>()
  const [failed, setFailed] = useState(false)
  const [retry, setRetry] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    setFailed(false)
    void loadTopicReport(fetcher, id, controller.signal).then(value => {
      if (!controller.signal.aborted) setReport(value)
    }).catch(() => {
      if (!controller.signal.aborted) setFailed(true)
    })
    return () => { controller.abort() }
  }, [fetcher, id, retry])
  if (failed) return <div className={css.cardActions}>
    <span role="alert">{t('plan.sourceError')}</span>
    <button type="button" className={css.btn} onClick={() => setRetry(value => value + 1)}>{t('plan.refresh')}</button>
  </div>
  if (!report) return <span role="status">{t('plan.loading')}</span>
  const references = index === null ? [] : report.directions[index]?.evidence_ids ?? []
  const findings = report.findings.filter(item => references.includes(item.evidence_id))
  return <div className={css.cardList}>
    {findings.length > 0 && <section className={css.card} aria-label={t('topic.references')}>
      {findings.map(item => <div key={`${item.evidence_id}-${item.quote}`}>
        <strong>{item.evidence_id} · {report.papers.find(paper => paper.evidence_id === item.evidence_id)?.title}</strong>
        <p>{item.observation}</p>
        <blockquote>{item.quote}</blockquote>
        <span className={css.meta}>{t(`topic.${item.excerpt_type}`)} {item.section}</span>
      </div>)}
    </section>}
    {phase === 'pilot' && report.experiment ? <PilotProtocol pilot={report.experiment} t={t} /> : <ul>
      {report.gaps.length ? report.gaps.map(gap => <li key={gap}>{gap}</li>) : <li>{t('topic.moreEvidence')}</li>}
    </ul>}
  </div>
}

function DraftFields({ content, onChange, disabled, t }: Labels & {
  readonly content: PlanContent
  readonly onChange: (value: PlanContent) => void
  readonly disabled: boolean
}) {
  function updateStep(index: number, patch: Partial<PlanStep>): void {
    onChange({ ...content, steps: content.steps.map((step, position) => position === index ? { ...step, ...patch } : step) })
  }
  return <>
    <label>{t('plan.rationale')}
      <textarea className={css.textarea} value={content.rationale} required maxLength={1200} rows={3} disabled={disabled}
        onChange={event => onChange({ ...content, rationale: event.target.value })} />
    </label>
    {content.steps.map((step, index) => <fieldset className={css.card} key={index} disabled={disabled}>
      <legend>{t('plan.step', { number: String(index + 1) })}</legend>
      {(Object.keys(stepFields) as Array<keyof typeof stepFields>).map(field => <label key={field}>{t(`plan.field.${field}`)}
        <textarea className={css.textarea} value={step[field]} required maxLength={stepFields[field]}
          rows={field === 'title' ? 1 : 2} onChange={event => updateStep(index, { [field]: event.target.value })} />
      </label>)}
      <div className={css.cardActions}>
        <label>{t('plan.field.workflow')}
          <select className={css.formInput} value={step.workflow} onChange={event => {
            const workflow = planWorkflows.find(value => value === event.target.value)
            if (workflow) updateStep(index, { workflow })
          }}>
            {planWorkflows.map(workflow => <option key={workflow} value={workflow}>{workflow === 'manual' ? t('plan.manual') : workflow}</option>)}
          </select>
        </label>
        <button type="button" className={css.btn} disabled={content.steps.length === 1}
          onClick={() => onChange({ ...content, steps: content.steps.filter((_, position) => position !== index) })}>{t('plan.removeStep')}</button>
      </div>
    </fieldset>)}
    <div className={css.cardActions}>
      <button type="button" className={css.btn} disabled={disabled || content.steps.length >= 7}
        onClick={() => onChange({ ...content, steps: [...content.steps, blankStep] })}>{t('plan.addStep')}</button>
    </div>
  </>
}

function PlanTasks({ plan, fetcher, busy, change, onReviewTask, t }: Labels & {
  readonly plan: ProjectPlan
  readonly fetcher: Fetcher
  readonly busy: boolean
  readonly change: Change
  readonly onReviewTask?: OpenTaskReview | undefined
}) {
  return <section className={css.cardList} aria-label={t('plan.tasks')}>
    <h5 className={css.cardTitle}>{t('plan.tasks')}</h5>
    {plan.tasks.map((item, index) => <div key={item.task_id} className={css.card}>
      <span>{item.task?.title ?? plan.body?.steps[index]?.title ?? item.task_id}</span>
      {item.task ? <>
        <label>{t('plan.taskStatus')}
          <select className={css.formInput} aria-label={t('plan.taskStatus')} value={item.task.task_status}
            disabled={busy || plan.project_status !== 'active'} onChange={event => {
              const status = taskStates.find(value => value === event.target.value)
              if (status) change(() => setPlanTaskStatus(fetcher, plan, item.task_id, status))
            }}>
            {taskStates.map(status => <option key={status} value={status}>{t(`plan.task.${status}`)}</option>)}
          </select>
        </label>
        <span className={css.meta}>{t('plan.taskDue', {
          date: new Date(item.task.due_at * 1000).toLocaleString(undefined, { dateStyle: 'short', timeStyle: 'short' }),
        })}</span>
        {item.latest_run && <span className={css.meta}>{t('plan.latestRun', { status: item.latest_run.status })}</span>}
        {onReviewTask && isReviewTaskId(item.task_id) && <div className={css.cardActions}>
          <button type="button" className={css.btn} onClick={() => onReviewTask(item.task_id)}>{t('review.open')}</button>
        </div>}
        {item.run_state === 'unavailable' && <span className={css.meta}>{t('plan.runUnavailable')}</span>}
      </> : <span className={css.meta}>{t(item.state === 'missing' ? 'plan.taskMissing' : 'plan.taskUnavailable')}</span>}
    </div>)}
  </section>
}

function PilotOutcome({ plan, fetcher, busy, change, onExplore, t }: Labels & {
  readonly plan: ProjectPlan
  readonly fetcher: Fetcher
  readonly busy: boolean
  readonly change: Change
  readonly onExplore: Explore
}) {
  const [editing, setEditing] = useState(!plan.outcome)
  const [decision, setDecision] = useState<PilotDecision | ''>(plan.outcome?.decision ?? '')
  const [notes, setNotes] = useState(plan.outcome?.observations ?? '')
  const [observedRevision, setObservedRevision] = useState(plan.revision)
  const source = plan.origin.exploration
  const available = plan.project_status === 'active'
  if (source?.phase !== 'pilot' || plan.state !== 'approved') return null
  return <section className={css.card} aria-label={t('plan.outcome')}>
    <h5 className={css.cardTitle}>{t('plan.outcome')}</h5>
    {plan.outcome && <>
      <span><strong>{t(`plan.outcomeDecision.${plan.outcome.decision}`)}</strong></span>
      <span>{plan.outcome.observations}</span>
      <div className={css.cardActions}>
        <button type="button" className={css.btn} disabled={!available || busy} onClick={() => {
          if (plan.outcome) onExplore({ kind: 'report', id: source.id, continuation: {
            projectId: plan.project_id, directionIndex: source.direction_index,
            observations: plan.outcome.observations, decision: plan.outcome.decision,
          } })
        }}>{t('plan.followOutcome')}</button>
        {!editing && <button type="button" className={css.btn} disabled={!available || busy}
          onClick={() => {
            setEditing(true)
            setObservedRevision(plan.revision)
            setDecision(plan.outcome?.decision ?? '')
            setNotes(plan.outcome?.observations ?? '')
          }}>{t('plan.editOutcome')}</button>}
      </div>
    </>}
    {available && editing && <form className={css.cardList} onSubmit={event => {
      event.preventDefault()
      if (!notes.trim() || !decision || busy || observedRevision !== plan.revision) return
      change(async () => {
        const next = await savePilotOutcome(fetcher, plan, decision, notes.trim())
        setEditing(false)
        return next
      }, 'outcomeSaved')
    }}>
      <label>{t('plan.decision')}
        <select className={css.formInput} aria-label={t('plan.decision')} value={decision} disabled={busy} onChange={event => {
          const value = decisions.find(item => item === event.target.value)
          if (value) setDecision(value)
        }}>
          <option value="" disabled>{t('plan.chooseDecision')}</option>
          {decisions.map(value => <option key={value} value={value}>{t(`plan.outcomeDecision.${value}`)}</option>)}
        </select>
      </label>
      <label>{t('plan.observations')}
        <textarea className={css.textarea} rows={3} required maxLength={2000} value={notes} disabled={busy}
          onChange={event => setNotes(event.target.value)} placeholder={t('plan.outcomeHint')} />
      </label>
      <div className={css.cardActions}>
        {observedRevision !== plan.revision && <button type="button" className={css.btn} disabled={busy}
          onClick={() => setObservedRevision(plan.revision)}>{t('plan.rebaseEdit')}</button>}
        <button type="submit" className={clsx(css.btn, css.btnPrimary)}
          disabled={busy || !notes.trim() || !decision || observedRevision !== plan.revision}>{t('plan.saveOutcome')}</button>
      </div>
    </form>}
  </section>
}

function PlanDetails({ plan, fetcher, busy, onBusy, onExplore, onRefresh, onChange, onReviewTask, t }: Labels & {
  readonly plan: ProjectPlan
  readonly fetcher: Fetcher
  readonly busy: boolean
  readonly onBusy: (busy: boolean) => void
  readonly onExplore: Explore
  readonly onRefresh: () => void
  readonly onChange: (plan: ProjectPlan) => void
  readonly onReviewTask?: OpenTaskReview | undefined
}) {
  const [editing, setEditing] = useState<{ readonly content: PlanContent; readonly revision: number }>()
  const [failure, setFailure] = useState<'conflict' | 'save'>()
  const [notice, setNotice] = useState<'saved' | 'approved' | 'outcomeSaved'>()
  const [dueAt, setDueAt] = useState('')
  const [showSource, setShowSource] = useState(false)
  const source = plan.origin.exploration
  const editable = plan.project_status === 'active' && plan.state !== 'approved' && plan.state !== 'generating'
  const staleDraft = editing !== undefined && editing.revision !== plan.revision
  const canSave = editing && editing.content.rationale.trim() && editing.content.steps.every(step =>
    step.title.trim() && step.instructions.trim() && step.output.trim() && step.acceptance.trim())
  const planBody = plan.body && <>
    <p className={css.planText}>{plan.body.rationale}</p>
    <ol>{plan.body.steps.map((step, index) => <li key={index}>
      <strong>{step.title}</strong>
      <p className={css.planText}>{step.instructions}</p>
      <p><strong>{t('plan.field.output')}</strong> {step.output}</p>
      <p><strong>{t('plan.field.acceptance')}</strong> {step.acceptance}</p>
    </li>)}</ol>
  </>

  const change: Change = (operation, success) => {
    onBusy(true)
    setFailure(undefined)
    setNotice(undefined)
    void operation().then(result => {
      onChange(result)
      setNotice(success)
    }).catch(error => {
      setFailure(error instanceof NexusApiError && error.status === 409 ? 'conflict' : 'save')
    }).finally(() => onBusy(false))
  }

  return <article className={css.card} aria-label={t('plan.details')}>
    <div className={css.cardHeader}>
      <h4 className={css.cardTitle}>{source?.title ?? plan.project.title}</h4>
      <span className={css.pill}>{t(`plan.state.${plan.state}`)}</span>
    </div>
    {plan.project.objective && <span className={css.meta}>{plan.project.objective}</span>}
    {source && <>
      <div className={css.cardActions}>
        <button type="button" className={css.btn} aria-expanded={showSource}
          onClick={() => setShowSource(show => !show)}>{t('plan.sourceProtocol')}</button>
        <button type="button" className={css.btn}
          onClick={() => onExplore({ kind: 'report', id: source.id, directionIndex: source.direction_index })}>
          {t('plan.openSource')}
        </button>
      </div>
      {showSource && <SourcePreview source={source} fetcher={fetcher} t={t} />}
    </>}
    {plan.stale && plan.state === 'draft' && <div role="status">
      <p>{t('plan.stale')}</p>
      {plan.current_project && <p><strong>{t('plan.currentGoal')}</strong> {plan.current_project.objective || plan.current_project.title}</p>}
    </div>}
    {plan.project_status === 'archived' && <p className={css.meta}>{t('plan.archived')}</p>}
    {busy && <span role="status">{t('plan.saving')}</span>}
    {notice && <span role="status">{t(`plan.${notice}`)}</span>}
    {failure && <div className={css.cardActions}>
      <span role="alert">{t(`plan.error.${failure}`)}</span>
      <button type="button" className={css.btn} disabled={busy} onClick={onRefresh}>{t('plan.refresh')}</button>
    </div>}

    {editing && editable ? <form className={css.cardList} onSubmit={event => {
      event.preventDefault()
      if (!canSave || staleDraft || busy) return
      change(async () => {
        const updated = await saveProjectPlan(fetcher, plan, editing.content)
        setEditing(undefined)
        return updated
      }, 'saved')
    }}>
      <DraftFields content={editing.content} disabled={busy} t={t}
        onChange={content => setEditing({ ...editing, content })} />
      {staleDraft && <div className={css.cardActions}>
        <span role="status">{t('plan.staleEdit')}</span>
        <button type="button" className={css.btn} disabled={busy}
          onClick={() => setEditing({ ...editing, revision: plan.revision })}>{t('plan.rebaseEdit')}</button>
      </div>}
      <div className={css.cardActions}>
        <button type="submit" className={clsx(css.btn, css.btnPrimary)} disabled={busy || !canSave || staleDraft}>{t('plan.save')}</button>
        <button type="button" className={css.btn} disabled={busy} onClick={() => setEditing(undefined)}>{t('plan.closeEditor')}</button>
      </div>
    </form> : plan.state === 'approved' ? <details>
      <summary>{t('plan.confirmedSteps')}</summary>
      {planBody}
    </details> : planBody}
    {editable && !editing && <div className={css.cardActions}>
      <button type="button" className={css.btn} disabled={busy}
        onClick={() => setEditing({ revision: plan.revision, content: plan.body ?? { rationale: '', steps: [blankStep] } })}>
        {t('plan.edit')}
      </button>
    </div>}
    {plan.state === 'generating' && <div className={css.cardActions}>
      <button type="button" className={css.btn} disabled={busy}
        onClick={() => change(() => stopProjectPlan(fetcher, plan))}>{t('plan.stopGenerating')}</button>
    </div>}
    {plan.state === 'draft' && plan.project_status === 'active' && !editing && <form className={css.cardList} onSubmit={event => {
      event.preventDefault()
      const due = new Date(dueAt)
      if (Number.isNaN(due.getTime()) || busy || plan.stale) return
      change(() => approveProjectPlan(fetcher, plan, due.toISOString()), 'approved')
    }}>
      <label>{t('plan.due')}
        <input className={css.formInput} type="datetime-local" value={dueAt} required disabled={busy}
          onChange={event => setDueAt(event.target.value)} />
      </label>
      <div className={css.cardActions}>
        <button type="submit" className={clsx(css.btn, css.btnPrimary)} disabled={busy || plan.stale || !dueAt}>
          {t('plan.approve')}
        </button>
      </div>
    </form>}
    {plan.state === 'approved' && <>
      <PlanTasks plan={plan} fetcher={fetcher} busy={busy} change={change} onReviewTask={onReviewTask} t={t} />
      {source?.phase === 'pilot' && <ProjectExperimentPanel key={plan.id} projectId={plan.project_id} planId={plan.id}
        readOnly={plan.project_status !== 'active'} fetcher={fetcher} t={t} />}
      <PilotOutcome plan={plan} fetcher={fetcher} busy={busy} change={change} onExplore={onExplore} t={t} />
    </>}
  </article>
}

interface PanelProps extends Labels {
  readonly fetcher: Fetcher
  readonly projectId: string
  readonly onReviewTask?: OpenTaskReview | undefined
  readonly reviewRefresh?: number | undefined
  readonly initialPlanId?: string | undefined
  readonly onExplore: Explore
  readonly onProjectRevision: (revision: number) => void
}

export function ProjectPlansPanel({ fetcher, projectId, initialPlanId, onExplore, onProjectRevision, onReviewTask, reviewRefresh, t }: PanelProps) {
  const [plans, setPlans] = useState<readonly ProjectPlan[]>([])
  const [selected, setSelected] = useState(initialPlanId)
  const [status, setStatus] = useState<'loading' | 'ready' | 'failed'>('loading')
  const [saving, setSaving] = useState(false)
  const [refresh, setRefresh] = useState(0)
  const first = plans[0]
  const current = selected ? plans.find(plan => plan.id === selected) : first

  useEffect(() => {
    const controller = new AbortController()
    setStatus('loading')
    void loadProjectPlans(fetcher, projectId, controller.signal).then(items => {
      if (controller.signal.aborted) return
      setPlans(items)
      setStatus('ready')
    }).catch(() => {
      if (!controller.signal.aborted) setStatus('failed')
    })
    return () => { controller.abort() }
  }, [fetcher, projectId, refresh, reviewRefresh])

  const reload = (): void => setRefresh(value => value + 1)
  return <section className={css.cardList} aria-label={t('plan.title')}>
    <div className={css.cardHeader}>
      <h3 className={css.cardTitle}>{t('plan.title')}</h3>
      <button type="button" className={css.btn} onClick={reload} disabled={status === 'loading' || saving}>{t('plan.refresh')}</button>
    </div>
    {status === 'loading' && <span role="status">{t('plan.loading')}</span>}
    {status === 'failed' && <p role="alert">{t('plan.loadError')}</p>}
    {status === 'ready' && plans.length === 0 && <p className={css.meta}>{t('plan.empty')}</p>}
    {plans.length > 1 && <label>{t('plan.select')}
      <select className={css.formInput} value={current?.id ?? ''} disabled={saving || status === 'loading'}
        onChange={event => setSelected(event.target.value)}>
        {!current && <option value="" disabled>{t('plan.missing')}</option>}
        {plans.map((plan, index) => <option key={plan.id} value={plan.id}>
          {t('plan.choice', { number: String(index + 1), title: plan.origin.exploration?.title ?? plan.project.title, status: t(`plan.state.${plan.state}`) })}
        </option>)}
      </select>
    </label>}
    {status === 'ready' && selected && !current && <>
      <p role="alert">{t('plan.missing')}</p>
      {first && plans.length === 1 && <button type="button" className={css.btn} onClick={() => setSelected(first.id)}>
        {t('plan.openAvailable')}
      </button>}
    </>}
    {current && <PlanDetails key={current.id} plan={current} fetcher={fetcher} onRefresh={reload} onExplore={onExplore}
      busy={saving || status === 'loading'} onBusy={setSaving} onReviewTask={onReviewTask}
      onChange={plan => {
        setPlans(previous => previous.map(item => item.id === plan.id ? plan : item))
        onProjectRevision(plan.project_revision)
      }} t={t} />}
  </section>
}
