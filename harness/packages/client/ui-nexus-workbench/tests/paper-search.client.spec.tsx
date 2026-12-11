import { describe, expect, it, vi } from 'vitest'
import { type Fetcher, fetchPapers } from '../src/client/api.ts'

const scopeOf = (input: string | URL): string | null =>
  new URL(input, 'http://localhost/').searchParams.get('scope')

const response = (...ids: string[]): Response =>
  Response.json({ status: 'ok', papers: ids.map(id => ({ id, title: id })) })

describe('workbench paper search', () => {
  it('combines metadata and full-text hits without duplicates', async () => {
    const fetcher: Fetcher = async input => scopeOf(input) === 'metadata'
      ? response('title-only', 'both')
      : response('both', 'body-only')

    const result = await fetchPapers(fetcher, 'Evidence Fidelity', 3)

    expect(result.papers.map(paper => paper.id)).toEqual(['title-only', 'both', 'body-only'])
  })

  it('preserves body evidence for a duplicate selected from the metadata results', async () => {
    const hit = { text: 'Matched evaluation passage', section: 'Evaluation' }
    const fetcher: Fetcher = async input => Response.json({ status: 'ok', papers: scopeOf(input) === 'metadata'
      ? [{ id: 'both', title: 'Metadata title' }, { id: 'title-only', title: 'Title only' }]
      : [{ id: 'body-only', title: 'Body only' }, { id: 'both', title: 'Other title', hit }],
    })
    const result = await fetchPapers(fetcher, 'evidence fidelity', 2)
    expect(result.papers).toEqual([
      { id: 'both', title: 'Metadata title', hit },
      { id: 'body-only', title: 'Body only' },
    ])
  })

  it.each(['metadata', 'body', 'both'])('preserves English expansion reported by %s search', async (source) => {
    const fetcher: Fetcher = async (input) => {
      const metadata = scopeOf(input) === 'metadata'
      const expanded = source === 'both' || source === (metadata ? 'metadata' : 'body')
      return Response.json({
        status: 'ok',
        papers: [{ id: metadata ? 'title-only' : 'body-only', title: 'Data leakage' }],
        zh_bridge: expanded ? '数据泄漏' : null,
      })
    }

    const result = await fetchPapers(fetcher, '数据泄漏')

    expect(result.zh_bridge).toBe('数据泄漏')
  })

  it('requests only the original list for a blank query', async () => {
    const fetcher = vi.fn<Fetcher>(async () => response('latest'))

    const result = await fetchPapers(fetcher, '  ')

    expect(result.papers.map(paper => paper.id)).toEqual(['latest'])
    expect(fetcher).toHaveBeenCalledTimes(1)
    expect(fetcher.mock.calls[0]?.[0]).toBe('nexus/api/papers?limit=20')
  })

  it('shows surviving hits but does not turn an incomplete search into an empty result', async () => {
    const fetcher = (id?: string): Fetcher => async input => scopeOf(input) === 'metadata'
      ? new Response(null, { status: 503 })
      : id ? response(id) : response()

    const partial = await fetchPapers(fetcher('body-only'), 'queries')

    expect(partial.papers.map(paper => paper.id)).toEqual(['body-only'])
    expect(partial.degraded).toBe(true)
    await expect(fetchPapers(fetcher(), 'queries')).rejects.toMatchObject({ code: 'paper-search-incomplete' })
  })
})
