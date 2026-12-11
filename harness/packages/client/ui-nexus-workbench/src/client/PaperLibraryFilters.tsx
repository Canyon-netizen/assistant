import clsx from 'clsx'
import type { PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import type { NexusPaperBodyGrade, NexusPaperFacets, NexusPaperVectorCoverage } from '@nexus/dsh-host-nexus-bridge/shared'
import type { PaperListFilters } from './api.ts'
import css from './NexusWorkbenchPage.module.css'

const bodyGrades = ['body', 'abstract_only', 'none'] as const
const gradeStyles = {
  body: css.pillOk,
  abstract_only: css.pillWarn,
  none: undefined,
}

function bodyGrade(value: string | null | undefined): NexusPaperBodyGrade | undefined {
  return bodyGrades.find(grade => grade === value)
}

function optionLabel(label: string, count: number | undefined): string {
  return count === undefined ? label : label + ' (' + String(count) + ')'
}

interface FiltersProps extends PropsLocale<'nexus.workbench'> {
  readonly filters: PaperListFilters
  readonly facets: NexusPaperFacets | undefined
  readonly countsPending: boolean
  readonly onChange: (filters: PaperListFilters) => void
}

export function PaperLibraryFilters({ filters, facets, countsPending, onChange, t }: FiltersProps) {
  const gradeCounts = facets?.body_grade
  const showGrades = Boolean(filters.bodyGrade) || bodyGrades.some(grade => gradeCounts?.[grade] !== undefined)
  const dateCounts = facets?.added
  const dates = Object.keys(dateCounts ?? {})
  if (filters.added && !dates.includes(filters.added)) dates.push(filters.added)
  dates.sort().reverse()

  return (
    <div className={css.paperFilters}>
      <label>{t('papers.rank.order')}
        <select className={css.formInput} value={filters.sort ?? ''}
          onChange={event => onChange({ ...filters, sort: event.target.value === 'research' ? 'research' : undefined })}>
          <option value="">{t('papers.rank.default')}</option>
          <option value="research">{t('papers.rank.research')}</option>
        </select>
      </label>
      {showGrades && (
        <label>{t('papers.filter.bodyGrade')}
          <select className={css.formInput} value={filters.bodyGrade ?? ''}
            onChange={event => onChange({ ...filters, bodyGrade: bodyGrade(event.target.value) })}>
            <option value="">{t('papers.filter.allGrades')}</option>
            {bodyGrades.map(grade => (
              <option key={grade} value={grade}>
                {optionLabel(t(`papers.grade.${grade}`), countsPending ? undefined : gradeCounts?.[grade])}
              </option>
            ))}
          </select>
        </label>
      )}
      {dates.length > 0 && (
        <label>{t('papers.filter.added')}
          <select className={css.formInput} value={filters.added ?? ''}
            onChange={event => onChange({ ...filters, added: event.target.value || undefined })}>
            <option value="">{t('papers.filter.allDates')}</option>
            {dates.map(date => <option key={date} value={date}>{optionLabel(date, countsPending ? undefined : dateCounts?.[date])}</option>)}
          </select>
        </label>
      )}
      {(filters.bodyGrade || filters.added) && (
        <button type="button" className={css.btn} onClick={() => onChange({ sort: filters.sort })}>{t('papers.filter.clear')}</button>
      )}
    </div>
  )
}

const vectorStyles = {
  ok: css.pillOk,
  partial: css.pillWarn,
  none: css.pillWarn,
  empty: undefined,
  missing: undefined,
}

export function PaperLibraryBadges({ body, vector, t }: PropsLocale<'nexus.workbench'> & {
  readonly body?: string | null | undefined
  readonly vector?: NexusPaperVectorCoverage | undefined
}) {
  const grade = bodyGrade(body)
  const state = vector?.state
  const vectorState = state === 'partial' && vector?.semantic_ok === true ? 'ok' : state
  const showVector = vectorState !== undefined && Object.hasOwn(vectorStyles, vectorState)
  if (!grade && body !== null && !showVector) return null
  return (
    <div className={css.badgeRow}>
      {grade && <span className={clsx(css.pill, gradeStyles[grade])}>{t(`papers.grade.${grade}`)}</span>}
      {body === null && <span className={css.pill}>{t('papers.gradeUnknown')}</span>}
      {showVector && (
        <span className={clsx(css.pill, vectorStyles[vectorState])} title={vector?.what}>
          {t(`papers.vector.${vectorState}`)}
        </span>
      )}
    </div>
  )
}
