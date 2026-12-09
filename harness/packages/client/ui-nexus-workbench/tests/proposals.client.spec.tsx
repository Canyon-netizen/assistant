// @vitest-environment jsdom
import { cleanup, fireEvent, render, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { BrainstormTree } from '../src/client/tabs/BrainstormTree.tsx'
import { IdeasProposalsPanel } from '../src/client/tabs/IdeasProposalsPanel.tsx'
import { en } from '../src/client/locales.ts'

afterEach(cleanup)

const t = ((key: keyof typeof en) => en[key]) as React.ComponentProps<typeof IdeasProposalsPanel>['t']

function reply(data: object): Response {
  return new Response(JSON.stringify(data), { headers: { 'content-type': 'application/json' } })
}

describe('research proposals and brainstorm tree', () => {
  it('generates, compares, adopts and synthesizes options with the selected project', async () => {
    const options = ['First option', 'Second option'].map((title, index) => ({
      option_id: `option${String(index)}`, title, angle: 'Feasibility', summary: 'Description', steps: ['Check data'],
      pros: ['Repeatable'], cons: ['Expensive'], effort_level: 'medium', best_for: 'Experiments', draft_content: title,
    }))
    const proposal = { proposal_id: '1234567890abcdef', prompt: 'Evaluate the hypothesis', options }
    const writes: Array<{ path: string; payload: object }> = []
    const fetcher = vi.fn(async (input: string | URL, init?: RequestInit) => {
      const path = new URL(input, 'http://localhost').pathname
      if (init?.method === 'POST') writes.push({ path, payload: JSON.parse(String(init.body)) })
      if (path.endsWith('/presets')) return reply({ presets: { general: ['Feasibility'], experiment: ['Cost'] } })
      if (path.endsWith('/research-projects')) return reply({ projects: [{ id: 'pr1', title: 'Project One' }] })
      if (path.endsWith('/history')) return reply([])
      if (path.endsWith('/select')) return reply({ proposal: { ...proposal, selected_option_id: 'option0' }, adopted_prompt: 'Continue option one' })
      if (path.endsWith('/synthesize')) return reply({ synthesis: {
        title: 'Combined plan', summary: 'Combined summary', merged_content: 'Combined draft', rationale: 'Both feasible',
      } })
      return reply(proposal)
    })
    const handoff = vi.fn()
    const view = render(<IdeasProposalsPanel t={t} fetcher={fetcher} onStartChat={handoff} />)
    fireEvent.click(view.getByRole('button', { name: 'Compare research proposals' }))
    await view.findByRole('option', { name: 'Project One' })
    fireEvent.change(view.getByLabelText('Related project'), { target: { value: 'pr1' } })
    fireEvent.change(view.getByLabelText('Research question'), { target: { value: 'Evaluate the hypothesis' } })
    fireEvent.click(view.getByRole('button', { name: 'Generate proposals' }))
    expect(await view.findByRole('heading', { name: 'Second option' })).toBeTruthy()
    expect(writes[0]?.payload).toMatchObject({ project_id: 'pr1', prompt: 'Evaluate the hypothesis' })
    fireEvent.click(view.getAllByRole('button', { name: 'Adopt proposal' })[0]!)
    fireEvent.click(await view.findByRole('button', { name: 'Open in chat' }))
    expect(handoff).toHaveBeenCalledWith('Continue option one')
    for (const checkbox of view.getAllByRole('checkbox', { name: 'Include in synthesis' })) fireEvent.click(checkbox)
    fireEvent.click(view.getByRole('button', { name: 'Synthesize selected proposals' }))
    expect(await view.findByRole('heading', { name: 'Combined plan' })).toBeTruthy()
    expect(writes[2]?.payload).toMatchObject({ option_ids: ['option0', 'option1'] })
  })

  it('selects nodes and reflects the saved collapsed state of a branch', async () => {
    const root = { id: 'root', title: 'Root idea', collapsed: false }
    const child = { id: 'child', title: 'Child idea', parent_id: 'root' }
    const onCollapse = vi.fn()
    const onSelect = vi.fn()
    const props = { selectedId: 'root', busy: false, t, onCollapse, onSelect }
    const view = render(<BrainstormTree {...props} nodes={[root, child]} />)
    fireEvent.click(view.getByRole('button', { name: 'Child idea' }))
    expect(onSelect).toHaveBeenCalledWith('child')
    fireEvent.click(view.getByRole('button', { name: 'Collapse branch · Root idea' }))
    expect(onCollapse).toHaveBeenCalledWith('root', true)
    view.rerender(<BrainstormTree {...props} nodes={[{ ...root, collapsed: true }, child]} />)
    await waitFor(() => expect(view.queryByRole('button', { name: 'Child idea' })).toBeNull())
    expect(view.getByRole('button', { name: 'Expand branch · Root idea' })).toBeTruthy()
  })
})
