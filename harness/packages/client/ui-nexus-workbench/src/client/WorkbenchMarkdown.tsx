import { useCallback, useMemo, useState } from 'react'
import { MarkdownText, type MarkdownLabels } from '@deepseek-ai/dsh-client-ui-primitives/client'
import type { PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import css from './NexusWorkbenchPage.module.css'

export interface WorkbenchMarkdownProps {
  readonly text: string
  readonly unescapeMathParens?: boolean | undefined
  readonly showRawToggle?: boolean | undefined
  readonly t: PropsLocale<'nexus.workbench'>['t']
}

/**
 * Backend GFM generators (such as `reading/matrix.py`) escape `(` and `)` as `\(` and `\)`.
 * Because `MarkdownText` parses `\(...\)` as KaTeX inline math, normalize standalone escaped
 * parentheses back to literal `(` / `)` while preserving `\\(` / `\\)`.
 */
export function normalizeEscapedMarkdownParens(text: string): string {
  return text.replace(/(\\\\)|\\([()])/g, (match, slash: string | undefined, paren: string | undefined) => (
    slash ? match : (paren ?? match)
  ))
}

export function WorkbenchMarkdown({
  text,
  unescapeMathParens = false,
  showRawToggle = false,
  t,
}: WorkbenchMarkdownProps) {
  const [showRaw, setShowRaw] = useState(false)

  const copyLabel = t('markdown.copy')
  const copiedLabel = t('markdown.copied')
  const codeLabel = t('markdown.code')
  const wrapLabel = t('markdown.wrap')
  const unwrapLabel = t('markdown.unwrap')
  const footnotes = t('markdown.footnotes')

  const labels = useMemo<MarkdownLabels>(() => ({
    code: {
      copyLabel,
      copiedLabel,
      toolbarLabels: {
        codeLabel,
        wrapLabel,
        unwrapLabel,
      },
    },
    footnotes,
  }), [copyLabel, copiedLabel, codeLabel, wrapLabel, unwrapLabel, footnotes])

  const normalized = useMemo(
    () => (unescapeMathParens ? normalizeEscapedMarkdownParens(text) : text),
    [text, unescapeMathParens],
  )

  const toggleRaw = useCallback(() => {
    setShowRaw(prev => !prev)
  }, [])

  return (
    <div className={css.markdownWrap}>
      {showRawToggle && (
        <div className={css.markdownToolbar}>
          <span className={css.meta}>{t('markdown.tableHint')}</span>
          <button type="button" className={css.btn} onClick={toggleRaw}>
            {showRaw ? t('markdown.viewRendered') : t('markdown.viewRaw')}
          </button>
        </div>
      )}
      <div className={css.markdownBox}>
        {showRaw
          ? <pre className={css.markdownRaw}>{text}</pre>
          : <MarkdownText text={normalized} labels={labels} />}
      </div>
    </div>
  )
}
