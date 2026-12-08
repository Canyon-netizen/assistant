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
import css from '../NexusWorkbenchPage.module.css'

export interface IdeasTabProps {
  readonly fetcher: Fetcher
  readonly onStartChat: (prompt: string) => void
  readonly t: PropsLocale<'nexus.workbench'>['t']
}

export function IdeasTab({ fetcher, onStartChat, t }: IdeasTabProps) {
  const [maps, setMaps] = useState<readonly NexusBrainstormMapSummary[]>([])
  const [activeMap, setActiveMap] = useState<NexusBrainstormMapDetail | null>(null)
  const [newMapTitle, setNewMapTitle] = useState('')
  const [newMapTopic, setNewMapTopic] = useState('')
  const [newNodeTitle, setNewNodeTitle] = useState('')
  const [parentNodeId, setParentNodeId] = useState('')
  const [promoteNote, setPromoteNote] = useState('')

  const [matrices, setMatrices] = useState<readonly NexusCompareMatrixItem[]>([])
  const [previewMatrix, setPreviewMatrix] = useState<NexusCompareMatrixItem | null>(null)

  const loadAll = useCallback(async () => {
    const [mapsRes, matRes] = await Promise.allSettled([
      fetchBrainstormMaps(fetcher),
      fetchCompareMatrices(fetcher),
    ])
    if (mapsRes.status === 'fulfilled') setMaps(mapsRes.value.maps ?? [])
    if (matRes.status === 'fulfilled') setMatrices(matRes.value.items ?? [])
  }, [fetcher])

  useEffect(() => {
    void loadAll()
  }, [loadAll])

  const openMap = async (mapId: string): Promise<void> => {
    const res = await fetchBrainstormMapDetail(mapId, fetcher)
    setActiveMap(res.map)
    const rootNode = res.map.nodes[0]
    if (rootNode) setParentNodeId(rootNode.id)
    setPromoteNote('')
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
    setPromoteNote('已成功立项为正式课题，可前往「课题与方向」标签页查看。')
  }

  const handlePreviewMatrix = async (matrixId: string): Promise<void> => {
    if (previewMatrix?.matrix_id === matrixId) {
      setPreviewMatrix(null)
      return
    }
    const detail = await fetchCompareMatrixDetail(matrixId, fetcher)
    setPreviewMatrix(detail)
  }

  return (
    <section className={css.cardList}>
      <form className={css.card} onSubmit={(e) => { void handleCreateMap(e) }}>
        <h3 className={css.cardTitle}>{t('ideas.brainstormTitle')}</h3>
        <div className={css.searchBar}>
          <input
            className={css.searchInput}
            type="text"
            value={newMapTitle}
            onChange={e => setNewMapTitle(e.target.value)}
            placeholder={t('ideas.newMapTitle')}
          />
          <button type="submit" className={clsx(css.btn, css.btnPrimary)} disabled={!newMapTitle.trim()}>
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
        ? <div className={css.card}><span className={css.meta}>{t('ideas.mapsEmpty')}</span></div>
        : maps.map(item => (
          <article key={item.id} className={css.card}>
            <div className={css.cardHeader}>
              <div className={css.cardMain}>
                <h3 className={css.cardTitle}>{item.title}</h3>
                <span className={css.meta}>
                  {item.node_count !== undefined ? `${String(item.node_count)} nodes` : ''}
                  {item.topic ? ` · ${item.topic}` : ''}
                </span>
              </div>
              <div className={css.cardActions}>
                <button type="button" className={clsx(css.btn, css.btnPrimary)} onClick={() => { void openMap(item.id) }}>
                  {t('ideas.openMapBtn')}
                </button>
              </div>
            </div>
          </article>
        ))}

      {activeMap && (
        <article className={css.card}>
          <h3 className={css.cardTitle}>{activeMap.title} ({activeMap.nodes.length})</h3>
          {promoteNote && <span className={css.meta}>{promoteNote}</span>}
          <form className={css.searchBar} onSubmit={(e) => { void handleAddNode(e) }}>
            <select
              className={css.searchInput}
              style={{ flex: '0 0 180px' }}
              value={parentNodeId}
              onChange={e => setParentNodeId(e.target.value)}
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
            <button type="submit" className={clsx(css.btn, css.btnPrimary)} disabled={!newNodeTitle.trim()}>
              {t('ideas.addNodeBtn')}
            </button>
          </form>
          {activeMap.nodes.map(node => (
            <div key={node.id} className={css.cardHeader}>
              <div className={css.cardMain}>
                <div className={css.badgeRow}>
                  {node.kind && <span className={css.toolTag}>{node.kind}</span>}
                  <strong>{node.title}</strong>
                </div>
                {node.summary && <span className={css.meta}>{node.summary}</span>}
              </div>
              {node.kind !== 'root' && (
                <div className={css.cardActions}>
                  <button type="button" className={css.btn} onClick={() => { void handlePromote(activeMap.id, node.id) }}>
                    {t('ideas.promoteBtn')}
                  </button>
                  <button
                    type="button"
                    className={css.btn}
                    onClick={() => { void deleteBrainstormNode(activeMap.id, node.id, fetcher).then(() => openMap(activeMap.id)) }}
                  >
                    {t('ideas.deleteNodeBtn')}
                  </button>
                </div>
              )}
            </div>
          ))}
        </article>
      )}

      <div className={css.headerActions}>
        <h2 className={css.sectionHeading} style={{ flex: 1 }}>{t('ideas.matrixTitle')}</h2>
        <button type="button" className={clsx(css.btn, css.btnPrimary)} onClick={() => onStartChat(t('prompt.matrix.body'))}>
          {t('ideas.genMatrixBtn')}
        </button>
      </div>

      {matrices.length === 0
        ? <div className={css.card}><span className={css.meta}>{t('ideas.matrixEmpty')}</span></div>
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
                <button type="button" className={css.btn} onClick={() => { void handlePreviewMatrix(mat.matrix_id) }}>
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
