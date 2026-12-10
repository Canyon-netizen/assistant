import { useCallback, useEffect, useState, type FormEvent } from 'react'
import clsx from 'clsx'
import type { PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import type {
  NexusPermissionsPolicyResponse,
  NexusSubagentsOverviewResponse,
  NexusSuperAgentOverviewResponse,
  NexusWorkflowRunItem,
  NexusWorkflowSummaryItem,
} from '@nexus/dsh-host-nexus-bridge/shared'
import {
  cancelSubagentRun,
  cancelSuperAgentTask,
  createSubagent,
  decideSuperAgentApproval,
  dispatchSuperAgentTask,
  evaluatePermissionCommand,
  fetchPermissionsPolicy,
  fetchSubagentsOverview,
  fetchSuperAgentOverview,
  fetchWorkflowRuns,
  fetchWorkflows,
  resetPermissionsPolicy,
  runSubagent,
  runWorkflowByName,
  stopWorkflowRun,
  sweepSuperAgentWatchdog,
  updatePermissionsPolicy,
  type Fetcher,
} from '../api.ts'
import css from '../NexusWorkbenchPage.module.css'

export interface OrchestrationTabProps {
  readonly fetcher: Fetcher
  readonly t: PropsLocale<'nexus.workbench'>['t']
}

type OrchSubView = 'superagent' | 'permissions' | 'squads' | 'workflows'

function workflowStatusLabel(
  status: string | undefined, t: OrchestrationTabProps['t'],
  { failedAcceptance, hasWarning }: { failedAcceptance: boolean; hasWarning: boolean },
): string {
  if (status === 'ok' && failedAcceptance) return t('orch.wfStatus.acceptanceFailed')
  if (status === 'ok' && hasWarning) return t('orch.wfStatus.warning')
  switch (status) {
    case 'pending':
    case 'running':
    case 'ok':
    case 'partial':
    case 'skipped':
    case 'failed':
    case 'interrupted':
      return t(`orch.wfStatus.${status}`)
    default:
      return t('orch.wfStatus.unknown')
  }
}

export function OrchestrationTab({ fetcher, t }: OrchestrationTabProps) {
  const [sub, setSub] = useState<OrchSubView>('superagent')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const [superOverview, setSuperOverview] = useState<NexusSuperAgentOverviewResponse | null>(null)
  const [dispatchText, setDispatchText] = useState('')

  const [permState, setPermState] = useState<NexusPermissionsPolicyResponse | null>(null)
  const [evalCmd, setEvalCmd] = useState('')
  const [evalResult, setEvalResult] = useState<string | null>(null)

  const [subOverview, setSubOverview] = useState<NexusSubagentsOverviewResponse | null>(null)
  const [agentName, setAgentName] = useState('')
  const [agentRole, setAgentRole] = useState('')
  const [runTaskText, setRunTaskText] = useState('')

  const [workflows, setWorkflows] = useState<readonly NexusWorkflowSummaryItem[]>([])
  const [workflowRuns, setWorkflowRuns] = useState<readonly NexusWorkflowRunItem[]>([])
  const [wfTopic, setWfTopic] = useState('')

  const loadCurrent = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      if (sub === 'superagent') {
        setSuperOverview(await fetchSuperAgentOverview(fetcher))
      } else if (sub === 'permissions') {
        setPermState(await fetchPermissionsPolicy(fetcher))
      } else if (sub === 'squads') {
        setSubOverview(await fetchSubagentsOverview(fetcher))
      } else {
        const [wfRes, runsRes] = await Promise.all([
          fetchWorkflows(fetcher),
          fetchWorkflowRuns(fetcher),
        ])
        setWorkflows(wfRes.templates ?? wfRes.workflows ?? [])
        setWorkflowRuns(runsRes.runs ?? [])
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setLoading(false)
    }
  }, [fetcher, sub])

  useEffect(() => {
    void loadCurrent()
  }, [loadCurrent])

  const handleDispatch = async (e: FormEvent): Promise<void> => {
    e.preventDefault()
    if (!dispatchText.trim()) return
    setError(null)
    try {
      await dispatchSuperAgentTask(dispatchText.trim(), fetcher)
      setDispatchText('')
      await loadCurrent()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    }
  }

  const handleEvaluateCmd = async (e: FormEvent): Promise<void> => {
    e.preventDefault()
    if (!evalCmd.trim()) return
    try {
      const res = await evaluatePermissionCommand(evalCmd.trim(), permState?.policy.default_mode, fetcher)
      setEvalResult(JSON.stringify(res.result ?? res, null, 2))
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    }
  }

  const handleCreateAgent = async (e: FormEvent): Promise<void> => {
    e.preventDefault()
    if (!agentName.trim() || !agentRole.trim()) return
    try {
      await createSubagent({ name: agentName.trim(), role: agentRole.trim() }, fetcher)
      setAgentName('')
      setAgentRole('')
      await loadCurrent()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    }
  }

  return (
    <section className={css.cardList}>
      <div className={css.searchBar}>
        <div className={clsx(css.subSwitch, css.searchBar)}>
          {(['superagent', 'permissions', 'squads', 'workflows'] as const).map(view => (
            <button
              key={view}
              type="button"
              aria-pressed={sub === view}
              className={clsx(css.subSwitchBtn, sub === view && css.subSwitchBtnActive)}
              onClick={() => setSub(view)}
            >
              {t(`orch.sub.${view}`)}
            </button>
          ))}
        </div>
        <button type="button" className={css.btn} onClick={() => { void loadCurrent() }} disabled={loading}>
          {t('action.refresh')}
        </button>
      </div>

      {error && <div className={css.meta}>{error}</div>}

      {sub === 'superagent' && (
        <div className={css.cardList}>
          <form className={css.formStack} onSubmit={e => { void handleDispatch(e) }}>
            <input
              className={css.formInput}
              type="text"
              value={dispatchText}
              onChange={e => setDispatchText(e.target.value)}
              placeholder={t('orch.dispatchPlaceholder')}
            />
            <div className={css.cardActions}>
              <button type="submit" className={clsx(css.btn, css.btnPrimary)}>{t('orch.dispatchBtn')}</button>
              <button
                type="button"
                className={css.btn}
                onClick={() => { void sweepSuperAgentWatchdog(fetcher).then(() => loadCurrent()) }}
              >
                {t('orch.sweepBtn')}
              </button>
            </div>
          </form>

          <div className={css.sectionHeading}>{t('orch.approvalsTitle')}</div>
          {(superOverview?.approvals ?? []).length === 0 ? (
            <div className={css.empty}>{t('orch.approvalsEmpty')}</div>
          ) : (
            (superOverview?.approvals ?? []).map(ap => (
              <article key={ap.id} className={css.card}>
                <div className={css.cardTitle}>{ap.tool || ap.command || ap.id}</div>
                {ap.reason && <div className={css.meta}>{ap.reason}</div>}
                <div className={css.cardActions}>
                  <button
                    type="button"
                    className={clsx(css.btn, css.btnPrimary)}
                    onClick={() => { void decideSuperAgentApproval(ap.id, 'approve', '', fetcher).then(() => loadCurrent()) }}
                  >
                    {t('orch.approveBtn')}
                  </button>
                  <button
                    type="button"
                    className={css.btn}
                    onClick={() => { void decideSuperAgentApproval(ap.id, 'request_revision', '', fetcher).then(() => loadCurrent()) }}
                  >
                    {t('orch.reviseBtn')}
                  </button>
                  <button
                    type="button"
                    className={css.btn}
                    onClick={() => { void decideSuperAgentApproval(ap.id, 'reject', '', fetcher).then(() => loadCurrent()) }}
                  >
                    {t('orch.rejectBtn')}
                  </button>
                </div>
              </article>
            ))
          )}

          <div className={css.sectionHeading}>{t('orch.tasksTitle')}</div>
          {(superOverview?.tasks ?? []).length === 0 ? (
            <div className={css.empty}>{t('orch.tasksEmpty')}</div>
          ) : (
            (superOverview?.tasks ?? []).map(task => (
              <article key={task.id} className={css.card}>
                <div className={css.cardHeaderRow}>
                  <span className={css.cardTitle}>{task.title || task.id}</span>
                  <span className={css.tag}>{task.status ?? 'pending'}</span>
                </div>
                {task.summary && <div className={css.meta}>{task.summary}</div>}
                {task.status && !['completed', 'cancelled', 'failed'].includes(task.status) && (
                  <div className={css.cardActions}>
                    <button
                      type="button"
                      className={css.btn}
                      onClick={() => { void cancelSuperAgentTask(task.id, fetcher).then(() => loadCurrent()) }}
                    >
                      {t('orch.cancelBtn')}
                    </button>
                  </div>
                )}
              </article>
            ))
          )}
        </div>
      )}

      {sub === 'permissions' && permState && (
        <div className={css.cardList}>
          <article className={css.card}>
            <div className={css.formStack}>
              <label className={css.meta}>
                {t('orch.permModeLabel')}:{' '}
                <select
                  className={css.formInput}
                  value={permState.policy.default_mode}
                  onChange={e => {
                    void updatePermissionsPolicy({ default_mode: e.target.value }, fetcher).then(() => loadCurrent())
                  }}
                >
                  {(permState.modes ?? ['ask', 'auto', 'plan']).map(mode => (
                    <option key={mode} value={mode}>{mode}</option>
                  ))}
                </select>
              </label>
              <label className={css.meta}>
                <input
                  type="checkbox"
                  checked={permState.policy.enforce_workspace_boundary}
                  onChange={e => {
                    void updatePermissionsPolicy({ enforce_workspace_boundary: e.target.checked }, fetcher).then(() => loadCurrent())
                  }}
                />{' '}
                {t('orch.permBoundaryLabel')}
              </label>
              <label className={css.meta}>
                <input
                  type="checkbox"
                  checked={permState.policy.background_readonly}
                  onChange={e => {
                    void updatePermissionsPolicy({ background_readonly: e.target.checked }, fetcher).then(() => loadCurrent())
                  }}
                />{' '}
                {t('orch.permBgReadonlyLabel')}
              </label>
            </div>
            <div className={css.cardActions}>
              <button
                type="button"
                className={css.btn}
                onClick={() => { void resetPermissionsPolicy(fetcher).then(() => loadCurrent()) }}
              >
                {t('orch.permResetBtn')}
              </button>
            </div>
          </article>

          <form className={css.searchBar} onSubmit={e => { void handleEvaluateCmd(e) }}>
            <input
              className={css.searchInput}
              type="text"
              value={evalCmd}
              onChange={e => setEvalCmd(e.target.value)}
              placeholder={t('orch.permEvalPlaceholder')}
            />
            <button type="submit" className={clsx(css.btn, css.btnPrimary)}>{t('orch.permEvalBtn')}</button>
          </form>
          {evalResult && <pre className={css.codeBlock}>{evalResult}</pre>}

          <div className={css.sectionHeading}>{t('orch.permAuditTitle')}</div>
          {(permState.recent_audit ?? []).slice(0, 8).map((entry, idx) => (
            <div key={`${entry.ts ?? idx}-${idx}`} className={css.meta}>
              [{entry.decision ?? 'ok'}] {entry.action ?? ''} {entry.detail ?? ''}
            </div>
          ))}
        </div>
      )}

      {sub === 'squads' && (
        <div className={css.cardList}>
          <form className={css.formStack} onSubmit={e => { void handleCreateAgent(e) }}>
            <input
              className={css.formInput}
              type="text"
              value={agentName}
              onChange={e => setAgentName(e.target.value)}
              placeholder={t('orch.agentNamePlaceholder')}
            />
            <input
              className={css.formInput}
              type="text"
              value={agentRole}
              onChange={e => setAgentRole(e.target.value)}
              placeholder={t('orch.agentRolePlaceholder')}
            />
            <button type="submit" className={clsx(css.btn, css.btnPrimary)}>{t('orch.createAgentBtn')}</button>
          </form>

          <input
            className={css.formInput}
            type="text"
            value={runTaskText}
            onChange={e => setRunTaskText(e.target.value)}
            placeholder={t('orch.runTaskPlaceholder')}
          />

          {(subOverview?.agents ?? []).map(agent => (
            <article key={agent.id} className={css.card}>
              <div className={css.cardHeaderRow}>
                <span className={css.cardTitle}>{agent.name}</span>
                <span className={css.tag}>{agent.provider ?? 'active'}</span>
              </div>
              {agent.role && <div className={css.meta}>{agent.role}</div>}
              <div className={css.cardActions}>
                <button
                  type="button"
                  className={css.btn}
                  onClick={() => {
                    const task = runTaskText.trim() || `Execute ${agent.name}`
                    void runSubagent(agent.id, task, fetcher).then(() => loadCurrent())
                  }}
                >
                  {t('orch.runAgentBtn')}
                </button>
              </div>
            </article>
          ))}

          <div className={css.sectionHeading}>{t('orch.runsTitle')}</div>
          {(subOverview?.runs ?? []).slice(0, 6).map(run => (
            <article key={run.id} className={css.card}>
              <div className={css.cardHeaderRow}>
                <span className={css.cardTitle}>{run.target_name || run.id}</span>
                <span className={css.tag}>{run.status ?? 'running'}</span>
              </div>
              {run.status === 'running' && (
                <div className={css.cardActions}>
                  <button
                    type="button"
                    className={css.btn}
                    onClick={() => { void cancelSubagentRun(run.id, fetcher).then(() => loadCurrent()) }}
                  >
                    {t('orch.cancelBtn')}
                  </button>
                </div>
              )}
            </article>
          ))}
        </div>
      )}

      {sub === 'workflows' && (
        <div className={css.cardList}>
          <input
            className={css.formInput}
            type="text"
            value={wfTopic}
            onChange={e => setWfTopic(e.target.value)}
            placeholder={t('orch.wfTopicPlaceholder')}
          />
          {workflows.length === 0 ? (
            <div className={css.empty}>{t('orch.workflowsEmpty')}</div>
          ) : (
            workflows.map(wf => (
              <article key={wf.name} className={css.card}>
                <div className={css.cardHeaderRow}>
                  <span className={css.cardTitle}>{wf.title || wf.name}</span>
                  {typeof wf.steps === 'number' && <span className={css.tag}>{wf.steps} steps</span>}
                </div>
                {wf.description && <div className={css.meta}>{wf.description}</div>}
                <div className={css.cardActions}>
                  <button
                    type="button"
                    className={clsx(css.btn, css.btnPrimary)}
                    onClick={() => {
                      const topic = wfTopic.trim() || wf.title || wf.name
                      void runWorkflowByName(wf.name, { topic }, fetcher).then(() => loadCurrent())
                    }}
                  >
                    {t('orch.wfRunBtn')}
                  </button>
                </div>
              </article>
            ))
          )}

          {workflowRuns.length > 0 && (
            <>
              <div className={css.sectionHeading}>{t('orch.runsTitle')}</div>
              {workflowRuns.slice(0, 6).map(run => {
                const title = run.name || run.workflow || run.run_id
                const steps = run.steps ?? []
                const warnings = steps.filter(step => step.warning?.trim()).length
                const failedAcceptance = steps.some(step => step.accept === 'failed')

                return (
                  <article key={run.run_id} className={css.card} aria-label={title}>
                    <div className={css.cardHeader}>
                      <span className={css.cardTitle}>{title}</span>
                      <span className={css.meta}>
                        {workflowStatusLabel(run.status, t, { failedAcceptance, hasWarning: warnings > 0 })}
                      </span>
                    </div>
                    {steps.length > 0 && (
                      <details open={warnings > 0 || failedAcceptance}>
                        <summary>{warnings > 0
                          ? t('orch.wfStepWarnings', { count: String(warnings) })
                          : t('orch.wfStepDetails')}</summary>
                        <ol className={css.workflowSteps}>
                          {steps.map(step => {
                            const warning = step.warning?.trim()
                            const rejected = step.accept === 'failed'
                            const status = workflowStatusLabel(step.status, t, {
                              failedAcceptance: rejected, hasWarning: Boolean(warning),
                            })
                            return (
                              <li key={step.id}>
                                <strong>{step.id}</strong> <span>{status}</span>
                                {step.error && <div className={css.meta}>{step.error}</div>}
                                {warning && <div className={css.meta}>{warning}</div>}
                                {rejected && step.accept_detail && <div className={css.meta}>{step.accept_detail}</div>}
                              </li>
                            )
                          })}
                        </ol>
                      </details>
                    )}
                    {run.status === 'running' && (
                      <div className={css.cardActions}>
                        <button
                          type="button"
                          className={css.btn}
                          onClick={() => { void stopWorkflowRun(run.run_id, fetcher).then(() => loadCurrent()) }}
                        >
                          {t('orch.wfStopBtn')}
                        </button>
                      </div>
                    )}
                  </article>
                )
              })}
            </>
          )}
        </div>
      )}
    </section>
  )
}
