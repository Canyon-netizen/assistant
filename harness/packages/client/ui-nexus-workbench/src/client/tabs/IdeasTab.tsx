import { useCallback, useEffect, useState, type FormEvent } from 'react'
import clsx from 'clsx'
import type {
  NexusBrainstormMapDetail,
  NexusBrainstormMapSummary,
  NexusCompareMatrixItem,
} from '@nexus/dsh-host-nexus-bridge/shared'
import type { PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import {
  addBrainstormNode,
  compareMatrixExportUrl,
  createBrainstormMap,
  deleteBrainstormNode,
  fetchBrainstormMapDetail,
  fetchBrainstormMaps,
  fetchCompareMatrices,
  fetchCompareMatrixDetail,
  promoteBrainstormNode,
  type Fetcher,
} from '../api.ts'
import { WorkbenchMarkdown } from '../WorkbenchMarkdown.tsx'
import { TabLoadNotice } from '../TabLoadNotice.tsx'
import type { TopicEntry } from '../topic-api.ts'
import { developBrainstormNode, updateBrainstormCollapsed } from '../proposals-api.ts'
import { BrainstormTree } from './BrainstormTree.tsx'
import { IdeasProposalsPanel } from './IdeasProposalsPanel.tsx'
import css from '../NexusWorkbenchPage.module.css'

export interface IdeasTabProps {
  readonly fetcher: Fetcher
  readonly onStartChat: (prompt: string) => void
  readonly onExplore?: ((entry: TopicEntry) => void) | undefined
  readonly t: PropsLocale<'nexus.workbench'>['t']
}

export function IdeasTab({ fetcher, onStartChat, onExplore, t }: IdeasTabProps) {
  const [maps, setMaps] = useState<readonly NexusBrainstormMapSummary[]>([])
  const [activeMap, setActiveMap] = useState<NexusBrainstormMapDetail | null>(null)
  const [newMapTitle, setNewMapTitle] = useState('')
  const [newMapTopic, setNewMapTopic] = useState('')
  const [newNodeTitle, setNewNodeTitle] = useState('')
  const [parentNodeId, setParentNodeId] = useState('')
  const [promoted, setPromoted] = useState(false)
  const [mapBusy, setMapBusy] = useState(false)
  const [mapError, setMapError] = useState(false)
  const [confirmDelete, setConfirmDelete] = useState('')
  const [useModel, setUseModel] = useState(false)

  const [matrices, setMatrices] = useState<readonly NexusCompareMatrixItem[]>([])
  const [previewMatrix, setPreviewMatrix] = useState<NexusCompareMatrixItem | null>(null)
  const [sources, setSources] = useState({ loading: true, maps: false, matrices: false })

  function runMapAction(action: () => Promise<void>): void {
    setMapBusy(true)
    setMapError(false)
    void action().catch(() => setMapError(true)).finally(() => setMapBusy(false))
  }

  const loadAll = useCallback(async () => {
    setSources(previous => ({ ...previous, loading: true }))
    const [mapsRes, matRes] = await Promise.allSettled([
      fetchBrainstormMaps(fetcher),
      fetchCompareMatrices(fetcher),
    ])
    if (mapsRes.status === 'fulfilled') setMaps(mapsRes.value.maps ?? [])
    if (matRes.status === 'fulfilled') setMatrices(matRes.value.items ?? [])
    setSources({ loading: false, maps: mapsRes.status === 'fulfilled', matrices: matRes.status === 'fulfilled' })
  }, [fetcher])

  useEffect(() => {
    void loadAll()
  }, [loadAll])

  const openMap = async (mapId: string): Promise<void> => {
    const res = await fetchBrainstormMapDetail(mapId, fetcher)
    setActiveMap(res.map)
    const rootNode = res.map.nodes[0]
    if (rootNode) setParentNodeId(rootNode.id)
    setPromoted(false)
    setConfirmDelete('')
  }

  const handleCreateMap = async (e: FormEvent): Promise<void> => {
    e.preventDefault()
    const title = newMapTitle.trim()
    if (!title) return
    const res = await createBrainstormMap({
      title,
      ...(newMapTopic.trim() ? { topic: newMapTopic.trim() } : {}),
    }, fetcher)
    setNewMapTitle('')
    setNewMapTopic('')
    setActiveMap(res.map)
    if (res.map.nodes[0]) setParentNodeId(res.map.nodes[0].id)
    await loadAll()
  }

  const handleAddNode = async (e: FormEvent): Promise<void> => {
    e.preventDefault()
    if (!activeMap) return
    const title = newNodeTitle.trim()
    const pid = parentNodeId || activeMap.nodes[0]?.id || ''
    if (!title || !pid) return
    await addBrainstormNode(activeMap.id, { parent_id: pid, title, kind: 'idea' }, fetcher)
    setNewNodeTitle('')
    await openMap(activeMap.id)
    await loadAll()
  }

  const handlePromote = async (mapId: string, nodeId: string): Promise<void> => {
    await promoteBrainstormNode(mapId, nodeId, 'framing', fetcher)
    setPromoted(true)
  }

  const handlePreviewMatrix = async (matrixId: string): Promise<void> => {
    if (previewMatrix?.matrix_id === matrixId) {
      setPreviewMatrix(null)
      return
    }
    const detail = await fetchCompareMatrixDetail(matrixId, fetcher)
    setPreviewMatrix(detail)
  }

  const selected = activeMap?.nodes.find(node => node.id === parentNodeId)

  return (
    <section className={css.cardList}>
      <TabLoadNotice loading={sources.loading} failed={!sources.maps || !sources.matrices} onRetry={loadAll} t={t} />
      {onExplore && <div className={css.cardActions}>
        <button type="button" className={css.btn} onClick={() => onExplore({ kind: 'start' })}>{t('topic.entry')}</button>
      </div>}
      <IdeasProposalsPanel fetcher={fetcher} onStartChat={onStartChat} onExplore={onExplore} t={t} />
      {mapBusy && <p role="status">{t('proposals.loading')}</p>}
      {mapError && <p role="alert">{t('proposals.failed')}</p>}
      <form className={css.card} onSubmit={event => { event.preventDefault(); runMapAction(() => handleCreateMap(event)) }}>
        <h3 className={css.cardTitle}>{t('ideas.brainstormTitle')}</h3>
        <div className={css.searchBar}>
          <input
            className={css.searchInput}
            type="text"
            value={newMapTitle}
            onChange={e => setNewMapTitle(e.target.value)}
            placeholder={t('ideas.newMapTitle')}
          />
          <button type="submit" className={clsx(css.btn, css.btnPrimary)} disabled={mapBusy || !newMapTitle.trim()}>
            {t('ideas.createMapBtn')}
          </button>
        </div>
        <input
          className={css.formInput}
          type="text"
          value={newMapTopic}
          onChange={e => setNewMapTopic(e.target.value)}
          placeholder={t('ideas.newMapTopic')}
        />
      </form>

      {maps.length === 0
        ? !sources.loading && sources.maps && <div className={css.card}><span className={css.meta}>{t('ideas.mapsEmpty')}</span></div>
        : maps.map(item => (
          <article key={item.id} className={css.card}>
            <div className={css.cardHeader}>
              <div className={css.cardMain}>
                <h3 className={css.cardTitle}>{item.title}</h3>
                <span className={css.meta}>
                  {item.node_count !== undefined ? t('ideas.nodesCount', { count: String(item.node_count) }) : ''}
                  {item.topic ? ` · ${item.topic}` : ''}
                </span>
              </div>
              <div className={css.cardActions}>
                <button type="button" className={clsx(css.btn, css.btnPrimary)} disabled={mapBusy}
                  onClick={() => runMapAction(() => openMap(item.id))}>
                  {t('ideas.openMapBtn')}
                </button>
              </div>
            </div>
          </article>
        ))}

      {activeMap && (
        <article className={css.card}>
          <h3 className={css.cardTitle}>{activeMap.title} ({activeMap.nodes.length})</h3>
          {promoted && <span className={css.meta} role="status">{t('ideas.promoted')}</span>}
          <form className={css.searchBar} onSubmit={event => { event.preventDefault(); runMapAction(() => handleAddNode(event)) }}>
            <select
              className={css.searchInput}
              style={{ flex: '0 0 180px' }}
              value={parentNodeId}
              aria-label={t('ideas.brainstormTitle')}
              onChange={event => { setParentNodeId(event.target.value); setConfirmDelete('') }}
            >
              {activeMap.nodes.map(n => <option key={n.id} value={n.id}>{n.title}</option>)}
            </select>
            <input
              className={css.searchInput}
              type="text"
              value={newNodeTitle}
              onChange={e => setNewNodeTitle(e.target.value)}
              placeholder={t('ideas.nodeTitlePlaceholder')}
            />
            <button type="submit" className={clsx(css.btn, css.btnPrimary)} disabled={mapBusy || !newNodeTitle.trim()}>
              {t('ideas.addNodeBtn')}
            </button>
          </form>
          <BrainstormTree nodes={activeMap.nodes} selectedId={parentNodeId} busy={mapBusy} t={t}
            onSelect={id => { setParentNodeId(id); setConfirmDelete('') }}
            onCollapse={(id, collapsed) => runMapAction(async () => {
              const result = await updateBrainstormCollapsed(fetcher, activeMap.id, id, collapsed)
              setActiveMap(result.map)
              if (collapsed) setParentNodeId(id)
            })} />
          {selected && <section className={css.card} aria-label={selected.title}>
            <strong>{selected.title}</strong>
            {selected.summary && <WorkbenchMarkdown t={t} text={selected.summary} />}
            {selected.paper_ids?.map(id => <span key={id} className={css.meta}>{id}</span>)}
            <label className={css.toggleRow}>
              <input type="checkbox" checked={useModel} disabled={mapBusy} onChange={event => setUseModel(event.target.checked)} />
              {t('ideas.useModel')}
            </label>
            <div className={css.cardActions}>
              {(['expand', 'critique'] as const).map(operation => (
                <button type="button" className={css.btn} key={operation} disabled={mapBusy}
                  onClick={() => runMapAction(async () => {
                    const result = await developBrainstormNode(fetcher, activeMap.id, selected.id, operation, useModel)
                    setActiveMap(result.map)
                    await loadAll()
                  })}>{t(operation === 'expand' ? 'ideas.expandIdea' : 'ideas.critiqueIdea')}</button>
              ))}
              {selected.kind !== 'root' && <>
                <button type="button" className={css.btn} disabled={mapBusy}
                  onClick={() => runMapAction(() => handlePromote(activeMap.id, selected.id))}>{t('ideas.promoteBtn')}</button>
                {onExplore && <button type="button" className={css.btn} disabled={mapBusy}
                  onClick={() => onExplore({ kind: 'start', topic: selected.title, constraints: selected.summary ?? '' })}>
                  {t('topic.exploreFromItem')}
                </button>}
                <button type="button" className={css.btn} disabled={mapBusy} onClick={() => {
                  if (confirmDelete !== selected.id) {
                    setConfirmDelete(selected.id)
                    return
                  }
                  runMapAction(async () => {
                    await deleteBrainstormNode(activeMap.id, selected.id, fetcher)
                    await openMap(activeMap.id)
                    await loadAll()
                  })
                }}>{t('ideas.deleteNodeBtn')}</button>
              </>}
            </div>
            {confirmDelete === selected.id && <p role="status">{t('ideas.deleteConfirm')}</p>}
          </section>}
        </article>
      )}

      <div className={css.headerActions}>
        <h2 className={css.sectionHeading} style={{ flex: 1 }}>{t('ideas.matrixTitle')}</h2>
        <button type="button" className={clsx(css.btn, css.btnPrimary)} onClick={() => onStartChat(t('prompt.matrix.body'))}>
          {t('ideas.genMatrixBtn')}
        </button>
      </div>

      {matrices.length === 0
        ? !sources.loading && sources.matrices && <div className={css.card}><span className={css.meta}>{t('ideas.matrixEmpty')}</span></div>
        : matrices.map(mat => (
          <article key={mat.matrix_id} className={css.card}>
            <div className={css.cardHeader}>
              <div className={css.cardMain}>
                <h3 className={css.cardTitle}>{mat.title || mat.matrix_id}</h3>
                <span className={css.meta}>
                  {mat.paper_ids ? `${String(mat.paper_ids.length)} papers` : ''}
                  {mat.dimensions ? ` · ${String(mat.dimensions.length)} dimensions` : ''}
                  {mat.model ? ` · ${mat.model}` : ''}
                </span>
              </div>
              <div className={css.cardActions}>
                <button type="button" className={css.btn} disabled={mapBusy}
                  onClick={() => runMapAction(() => handlePreviewMatrix(mat.matrix_id))}>
                  {t('ideas.matrixPreviewBtn')}
                </button>
                <a className={css.btn} href={compareMatrixExportUrl(mat.matrix_id)} download>
                  {t('ideas.matrixExportBtn')}
                </a>
              </div>
            </div>
            {previewMatrix?.matrix_id === mat.matrix_id && previewMatrix.markdown && (
              <WorkbenchMarkdown text={previewMatrix.markdown} unescapeMathParens showRawToggle t={t} />
            )}
          </article>
        ))}
    </section>
  )
}
