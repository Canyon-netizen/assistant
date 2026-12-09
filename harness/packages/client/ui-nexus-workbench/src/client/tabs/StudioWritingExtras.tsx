import { useCallback, useEffect, useState, type FormEvent } from 'react'
import clsx from 'clsx'
import type { PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import type {
  NexusFigureAdviseResponse,
  NexusFigureRenderResponse,
  NexusPaperDuplicatesResponse,
  NexusRebuttalDocItem,
  NexusResearchProjectItem,
  NexusSubmissionCheckItem,
} from '@nexus/dsh-host-nexus-bridge/shared'
import {
  advisePaperFigure,
  createProjectRebuttal,
  createRebuttalItemTask,
  createSubmissionCheck,
  fetchPaperDuplicates,
  fetchProjectRebuttals,
  fetchResearchProjects,
  fetchSubmissionChecks,
  figureDownloadUrl,
  papersBibExportUrl,
  patchRebuttalItem,
  renderPaperFigure,
  settingsExportUrl,
  type Fetcher,
} from '../api.ts'
import css from '../NexusWorkbenchPage.module.css'

export interface StudioWritingExtrasProps {
  readonly fetcher: Fetcher
  readonly t: PropsLocale<'nexus.workbench'>['t']
}

export function StudioWritingExtras({ fetcher, t }: StudioWritingExtrasProps) {
  const [projects, setProjects] = useState<readonly NexusResearchProjectItem[]>([])
  const [selectedPid, setSelectedPid] = useState('')
  const [checks, setChecks] = useState<readonly NexusSubmissionCheckItem[]>([])
  const [rebuttals, setRebuttals] = useState<readonly NexusRebuttalDocItem[]>([])
  const [rebTitle, setRebTitle] = useState('')
  const [rebComments, setRebComments] = useState('')

  const [figData, setFigData] = useState('method,accuracy\nBaseline,78.4\nNexus,86.9')
  const [figGoal, setFigGoal] = useState('compare_groups')
  const [figVenue, setFigVenue] = useState('neurips')
  const [figAdvice, setFigAdvice] = useState<NexusFigureAdviseResponse | null>(null)
  const [figRender, setFigRender] = useState<NexusFigureRenderResponse | null>(null)

  const [dups, setDups] = useState<NexusPaperDuplicatesResponse | null>(null)

  const loadProjectItems = useCallback(async (pid: string) => {
    if (!pid) return
    const [chkRes, rebRes] = await Promise.allSettled([
      fetchSubmissionChecks(pid, fetcher),
      fetchProjectRebuttals(pid, fetcher),
    ])
    if (chkRes.status === 'fulfilled') setChecks(chkRes.value.items ?? [])
    if (rebRes.status === 'fulfilled') setRebuttals(rebRes.value.items ?? [])
  }, [fetcher])

  useEffect(() => {
    void fetchResearchProjects(fetcher).then(res => {
      const list = res.projects ?? []
      setProjects(list)
      const first = list[0]
      if (first && !selectedPid) {
        setSelectedPid(first.id)
        void loadProjectItems(first.id)
      }
    }).catch(() => undefined)
  }, [fetcher, loadProjectItems, selectedPid])

  const handleCreateRebuttal = async (e: FormEvent): Promise<void> => {
    e.preventDefault()
    if (!selectedPid || !rebComments.trim()) return
    await createProjectRebuttal(selectedPid, rebTitle.trim() || 'Rebuttal', rebComments.trim(), '', false, fetcher)
    setRebTitle('')
    setRebComments('')
    await loadProjectItems(selectedPid)
  }

  return (
    <div className={css.cardList}>
      <div className={css.sectionHeading}>{t('studio.extras.title')}</div>

      {projects.length > 0 && (
        <article className={css.card}>
          <div className={css.formStack}>
            <label className={css.meta}>
              {t('studio.extras.projectLabel')}:{' '}
              <select
                className={css.formInput}
                value={selectedPid}
                onChange={e => {
                  setSelectedPid(e.target.value)
                  void loadProjectItems(e.target.value)
                }}
              >
                {projects.map(p => (
                  <option key={p.id} value={p.id}>{p.title}</option>
                ))}
              </select>
            </label>
            <div className={css.cardActions}>
              <button
                type="button"
                className={css.btn}
                onClick={() => {
                  if (!selectedPid) return
                  void createSubmissionCheck(selectedPid, 'NeurIPS 2026', fetcher).then(() => loadProjectItems(selectedPid))
                }}
              >
                {t('studio.extras.subcheckBtn')}
              </button>
              <span className={css.meta}>{checks.length} checks · {rebuttals.length} rebuttals</span>
            </div>
          </div>

          <form className={css.formStack} onSubmit={e => { void handleCreateRebuttal(e) }}>
            <input
              className={css.formInput}
              type="text"
              value={rebTitle}
              onChange={e => setRebTitle(e.target.value)}
              placeholder={t('studio.extras.rebuttalTitlePlaceholder')}
            />
            <textarea
              className={css.formInput}
              rows={3}
              value={rebComments}
              onChange={e => setRebComments(e.target.value)}
              placeholder={t('studio.extras.rebuttalCommentsPlaceholder')}
            />
            <button type="submit" className={clsx(css.btn, css.btnPrimary)}>
              {t('studio.extras.createRebuttalBtn')}
            </button>
          </form>

          {rebuttals.slice(0, 2).map(doc => (
            <div key={doc.id} className={css.cardList}>
              <div className={css.cardTitle}>{doc.title || doc.id}</div>
              {(doc.items ?? []).slice(0, 4).map(item => (
                <div key={item.id} className={css.meta}>
                  [{item.status ?? 'todo'}] {item.reviewer ?? 'Reviewer'}: {item.comment ?? ''}
                  <div className={css.cardActions}>
                    <button
                      type="button"
                      className={css.btn}
                      onClick={() => {
                        void patchRebuttalItem(selectedPid, doc.id, item.id, { status: 'done' }, fetcher)
                          .then(() => loadProjectItems(selectedPid))
                      }}
                    >
                      done
                    </button>
                    <button
                      type="button"
                      className={css.btn}
                      onClick={() => {
                        void createRebuttalItemTask(selectedPid, doc.id, item.id, fetcher)
                          .then(() => loadProjectItems(selectedPid))
                      }}
                    >
                      {t('studio.extras.createTaskBtn')}
                    </button>
                  </div>
                </div>
              ))}
            </div>
          ))}
        </article>
      )}

      <article className={css.card}>
        <div className={css.cardTitle}>{t('studio.extras.figTitle')}</div>
        <div className={css.formStack}>
          <textarea
            className={css.formInput}
            rows={3}
            value={figData}
            onChange={e => setFigData(e.target.value)}
            placeholder={t('studio.extras.figDataPlaceholder')}
          />
          <div className={css.cardActions}>
            <select className={css.formInput} value={figGoal} onChange={e => setFigGoal(e.target.value)}>
              <option value="compare_groups">compare_groups</option>
              <option value="trend_over_steps">trend_over_steps</option>
              <option value="ablation">ablation</option>
              <option value="correlation">correlation</option>
            </select>
            <select className={css.formInput} value={figVenue} onChange={e => setFigVenue(e.target.value)}>
              <option value="neurips">neurips</option>
              <option value="icml">icml</option>
              <option value="ieee">ieee</option>
              <option value="nature">nature</option>
            </select>
            <button
              type="button"
              className={css.btn}
              onClick={() => {
                void advisePaperFigure({ raw_text: figData, goal: figGoal, venue: figVenue, column: 'single' }, fetcher)
                  .then(setFigAdvice)
              }}
            >
              {t('studio.extras.figAdviseBtn')}
            </button>
            <button
              type="button"
              className={clsx(css.btn, css.btnPrimary)}
              onClick={() => {
                void renderPaperFigure({ raw_text: figData, goal: figGoal, venue: figVenue, column: 'single' }, fetcher)
                  .then(setFigRender)
              }}
            >
              {t('studio.extras.figRenderBtn')}
            </button>
          </div>
          {figAdvice && (
            <div className={css.meta}>
              {figAdvice.recommended_chart ?? ''} {figAdvice.rationale ?? ''}
            </div>
          )}
          {figRender && (
            <div className={css.cardActions}>
              <a className={css.btn} href={figureDownloadUrl(figRender.figure_id, 'svg')} target="_blank" rel="noreferrer">SVG</a>
              <a className={css.btn} href={figureDownloadUrl(figRender.figure_id, 'pdf')} target="_blank" rel="noreferrer">PDF</a>
              <a className={css.btn} href={figureDownloadUrl(figRender.figure_id, 'py')} target="_blank" rel="noreferrer">Python</a>
            </div>
          )}
        </div>
      </article>

      <article className={css.card}>
        <div className={css.cardHeaderRow}>
          <span className={css.cardTitle}>{t('studio.extras.dedupTitle')}</span>
          <div className={css.cardActions}>
            <button
              type="button"
              className={css.btn}
              onClick={() => { void fetchPaperDuplicates(fetcher).then(setDups) }}
            >
              {t('studio.extras.dedupScanBtn')}
            </button>
            <a className={css.btn} href={papersBibExportUrl()} target="_blank" rel="noreferrer">
              {t('studio.extras.exportBibBtn')}
            </a>
            <a className={css.btn} href={settingsExportUrl()} target="_blank" rel="noreferrer">
              {t('studio.extras.exportSettingsBtn')}
            </a>
          </div>
        </div>
        {dups && (
          <div className={css.meta}>
            {dups.scanned_papers} papers scanned · {dups.total_groups} duplicate groups
          </div>
        )}
      </article>
    </div>
  )
}
