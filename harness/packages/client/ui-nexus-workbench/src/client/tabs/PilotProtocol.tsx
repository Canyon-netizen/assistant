import type { PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import type { PilotDraft } from '../topic-api.ts'
import css from '../NexusWorkbenchPage.module.css'

const setupFields = ['data_and_split', 'baseline_and_controls', 'primary_metric', 'budget'] as const
const decisionFields = ['advance', 'stop', 'inconclusive', 'follow_up'] as const

export function PilotProtocol({ pilot, t }: PropsLocale<'nexus.workbench'> & { readonly pilot: PilotDraft }) {
  return (
    <section aria-label={t('topic.firstPilot')}>
      <h5 className={css.cardTitle}>{t('topic.firstPilot')}</h5>
      {setupFields.map(key => <p key={key}><strong>{t(`topic.${key}`)}</strong> {pilot[key]}</p>)}
      <h6 className={css.cardTitle}>{t('topic.steps')}</h6>
      <ol>{pilot.steps.map((step, index) => <li key={index}>{step}</li>)}</ol>
      {decisionFields.map(key => <p key={key}><strong>{t(`topic.${key}`)}</strong> {pilot[key]}</p>)}
    </section>
  )
}
