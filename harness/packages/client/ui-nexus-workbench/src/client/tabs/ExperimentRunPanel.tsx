import { useEffect, useState } from 'react'
import type { PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import { NEXUS_API_PREFIX_ROUTE } from '@nexus/dsh-host-nexus-bridge/shared'
import type { Fetcher } from '../api.ts'
import { linkExperimentRun, listExperimentRuns, type ExperimentCard, type ExperimentRunReceipt } from '../experiment-api.ts'
import { ProjectEvidencePanel } from './ProjectEvidencePanel.tsx'
import css from '../NexusWorkbenchPage.module.css'

interface Props extends PropsLocale<'nexus.workbench'> {
  readonly fetcher: Fetcher
  readonly card: ExperimentCard
  readonly readOnly: boolean
}

/** Read and attach saved runs for an immutable experiment version. */
export function ExperimentRunPanel({ fetcher, card, readOnly, t }: Props) {
  const [open, setOpen] = useState(false)
  const [result, setResult] = useState<Awaited<ReturnType<typeof listExperimentRuns>>>()
  const [loadFailed, setLoadFailed] = useState(false)
  const [saveFailed, setSaveFailed] = useState(false)
  const [reload, setReload] = useState(0)
  const [saving, setSaving] = useState(false)
  const [arm, setArm] = useState<ExperimentRunReceipt['arm']>('baseline')
  const [runId, setRunId] = useState('')
  const [repetition, setRepetition] = useState('1')

  useEffect(() => {
    if (!open) return
    const request = new AbortController()
    void listExperimentRuns(fetcher, card, request.signal).then(value => {
      if (request.signal.aborted) return
      setResult(value)
      setLoadFailed(false)
    }).catch(() => {
      if (!request.signal.aborted) setLoadFailed(true)
    })
    return () => request.abort()
  }, [card, fetcher, open, reload])

  async function save() {
    setSaving(true)
    setSaveFailed(false)
    try {
      await linkExperimentRun(fetcher, card, runId.trim(), arm, Number(repetition))
      setRunId('')
      setReload(value => value + 1)
    } catch {
      setSaveFailed(true)
    } finally {
      setSaving(false)
    }
  }

  return (
    <details onToggle={event => setOpen(event.currentTarget.open)}>
      <summary>{t('experiment.runs')}</summary>
      {open && <div className={css.cardList}>
        <div className={css.cardActions}>
          <button type="button" className={css.btn} onClick={() => setReload(value => value + 1)}>
            {t('experiment.refreshRuns')}
          </button>
        </div>
        {loadFailed && <p role="alert">{t('experiment.runsLoadFailed')}</p>}
        {!loadFailed && !result && <p role="status">{t('experiment.runsLoading')}</p>}
        {result?.runs.length === 0 && <p>{t('experiment.noRuns')}</p>}
        {result?.runs.map(run => (
          <section key={run.run_id} className={css.card}>
            <div className={css.cardHeader}>
              <strong>{t(`experiment.arm.${run.arm}`)} · {t('experiment.runNumber', { number: String(run.repetition) })}</strong>
              <span className={css.pill}>{t(`experiment.runState.${run.state}`)}</span>
            </div>
            <p className={css.meta}>{run.run_id}</p>
            {run.metric && <p>
              {run.metric.name} · {run.metric.value} {run.metric.unit}
              {run.conditions && <> · {run.conditions.dataset} / {run.conditions.split}</>}
            </p>}
            {run.conditions?.data_sha256 && <p className={css.meta}>
              {t('experiment.dataDigest', { digest: run.conditions.data_sha256 })}
            </p>}
            {(run.execution_environment || run.code_commit) && (
              <p className={css.meta}>{[run.execution_environment, run.code_commit].filter(Boolean).join(' · ')}</p>
            )}
            {run.artifact_path && (
              <a href={NEXUS_API_PREFIX_ROUTE + '/workflows/output?' + new URLSearchParams({ path: run.artifact_path })}
                target="_blank" rel="noreferrer">{t('experiment.openRunArtifact')}</a>
            )}
          </section>
        ))}
        {result && <ProjectEvidencePanel
          fetcher={fetcher} card={card} runs={result.runs} readOnly={result.read_only || readOnly} t={t}
        />}
        {result && !result.read_only && !readOnly && (
          <form className={css.cardList} onSubmit={event => { event.preventDefault(); void save() }}>
            <p className={css.meta}>{t('experiment.runHelp')}</p>
            <label>{t('experiment.runId')}
              <input className={css.formInput} value={runId} maxLength={160} required disabled={saving}
                onChange={event => setRunId(event.target.value)} />
            </label>
            <div className={css.cardActions}>
              <label>{t('experiment.arm')}
                <select className={css.formInput} value={arm} disabled={saving}
                  onChange={event => setArm(event.target.value === 'variant' ? 'variant' : 'baseline')}>
                  <option value="baseline">{t('experiment.arm.baseline')}</option>
                  <option value="variant">{t('experiment.arm.variant')}</option>
                </select>
              </label>
              <label>{t('experiment.runRepetition')}
                <input type="number" className={css.formInput} min={1} max={card.protocol.repetitions ?? 1}
                  value={repetition} required disabled={saving} onChange={event => setRepetition(event.target.value)} />
              </label>
              <button type="submit" className={css.btn} disabled={saving || !runId.trim()}>
                {t('experiment.linkRun')}
              </button>
            </div>
            {saveFailed && <p role="alert">{t('experiment.runLinkFailed')}</p>}
          </form>
        )}
      </div>}
    </details>
  )
}
