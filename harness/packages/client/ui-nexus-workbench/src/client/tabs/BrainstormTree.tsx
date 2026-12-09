import type { NexusBrainstormNode } from '@nexus/dsh-host-nexus-bridge/shared'
import type { IdeasTabProps } from './IdeasTab.tsx'
import css from '../NexusWorkbenchPage.module.css'
import tree from './BrainstormTree.module.css'

interface Props {
  readonly nodes: readonly NexusBrainstormNode[]
  readonly selectedId: string
  readonly busy: boolean
  readonly onSelect: (id: string) => void
  readonly onCollapse: (id: string, collapsed: boolean) => void
  readonly t: IdeasTabProps['t']
}

export function BrainstormTree({ nodes, selectedId, busy, onSelect, onCollapse, t }: Props) {
  const known = new Set(nodes.map(node => node.id))
  const roots: NexusBrainstormNode[] = []
  const children = new Map<string, NexusBrainstormNode[]>()
  for (const node of nodes) {
    const parentId = node.parent_id
    if (!parentId || !known.has(parentId)) {
      roots.push(node)
      continue
    }
    const siblings = children.get(parentId) ?? []
    siblings.push(node)
    children.set(parentId, siblings)
  }

  function branch(node: NexusBrainstormNode, ancestors: ReadonlySet<string>) {
    if (ancestors.has(node.id)) return null
    const descendants = children.get(node.id) ?? []
    const collapsed = 'collapsed' in node && node.collapsed === true
    const lineage = new Set([...ancestors, node.id])
    return <li key={node.id}>
      <div className={tree.node}>
        {descendants.length > 0 && <button type="button" className={css.btn} disabled={busy} aria-expanded={!collapsed}
          aria-label={`${t(collapsed ? 'ideas.expandTreeNode' : 'ideas.collapseTreeNode')} · ${node.title}`}
          onClick={() => onCollapse(node.id, !collapsed)}>{collapsed ? '+' : '−'}</button>}
        <button className={css.btn} type="button" disabled={busy} aria-pressed={selectedId === node.id}
          onClick={() => onSelect(node.id)}>{node.title}</button>
      </div>
      {!collapsed && descendants.length > 0 && <ul className={tree.branch}>
        {descendants.map(child => branch(child, lineage))}
      </ul>}
    </li>
  }

  return <ul className={tree.tree} aria-label={t('ideas.brainstormTitle')}>
    {roots.map(node => branch(node, new Set()))}
  </ul>
}
