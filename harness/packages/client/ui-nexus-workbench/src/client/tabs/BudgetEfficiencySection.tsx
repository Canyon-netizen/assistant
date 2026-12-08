import { useCallback, useEffect, useState } from 'react'
import clsx from 'clsx'
import type { PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import type { NexusBudgetStatusResponse, NexusEfficiencySummaryResponse } from '@nexus/dsh-host-nexus-bridge/shared'
import { fetchBudgetStatus, fetchEfficiencySummary, simulateRelayChain, type Fetcher } from '../api.ts'
import css from '../NexusWorkbenchPage.module.css'

export interface BudgetEfficiencySectionProps {
  readonly fetcher: Fetcher
  readonly t: PropsLocale<'nexus.workbench'>['t']
}

export function BudgetEfficiencySection({ fetcher, t }: BudgetEfficiencySectionProps) {
  const [budget, setBudget] = useState<NexusBudgetStatusResponse | null>(null)
  const [efficiency, setEfficiency] = useState<NexusEfficiencySummaryResponse | null>(null)
  const [simResult, setSimResult] = useState<string | null>(null)

  const load = useCallback(async () => {
    const [bRes, eRes] = await Promise.allSettled([
      fetchBudgetStatus(fetcher),
      fetchEfficiencySummary(30, fetcher),
    ])
    if (bRes.status === 'fulfilled') setBudget(bRes.value)
    if (eRes.status === 'fulfilled') setEfficiency(eRes.value)
  }, [fetcher])

  useEffect(() => {
    void load()
  }, [load])

  return (
    <article className={css.card}>
      <div className={css.cardHeaderRow}>
        <span className={css.cardTitle}>{t('budget.title')}</span>
        <button
          type="button"
          className={clsx(css.btn)}
          onClick={() => {
            void simulateRelayChain(fetcher).then(res => {
              setSimResult(JSON.stringify(res, null, 2))
            })
          }}
        >
          {t('budget.simulateBtn')}
        </button>
      </div>

      {budget && (
        <div className={css.badgeRow}>
          {(budget.provider_chain ?? []).map((entry, idx) => {
            const h = budget.health?.[entry.provider]
            return (
              <span
                key={`${entry.provider}-${idx}`}
                className={clsx(css.pill, h?.circuit_open ? css.pillOff : css.pillOk)}
              >
                {entry.provider}{entry.model ? `/${entry.model}` : ''} · {h?.quota_state ?? 'ok'}
              </span>
            )
          })}
        </div>
      )}

      {efficiency && (
        <div className={css.meta}>
          {t('budget.efficiencyScore', {
            score: String(efficiency.efficiency_score ?? 0),
            tokens: String(efficiency.total_tokens ?? 0),
          })}
        </div>
      )}

      {(efficiency?.recommendations ?? []).length > 0 && (
        <div className={css.cardList}>
          <div className={css.sectionHeading}>{t('budget.recsTitle')}</div>
          {(efficiency?.recommendations ?? []).slice(0, 4).map((rec, idx) => (
            <div key={rec.id ?? idx} className={css.meta}>
              • {rec.title ?? ''}{rec.detail ? `: ${rec.detail}` : ''}
            </div>
          ))}
        </div>
      )}

      {simResult && <pre className={css.codeBlock}>{simResult}</pre>}
    </article>
  )
}
