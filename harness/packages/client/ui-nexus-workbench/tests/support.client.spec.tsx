// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { SupportPanel } from '../src/client/SupportPanel.tsx'
import { supportEn, supportZh } from '../src/client/support-locales.ts'

afterEach(cleanup)

const t = (key: keyof typeof supportEn, fields?: Record<string, string>): string => {
  let label = supportEn[key]
  for (const [name, value] of Object.entries(fields ?? {})) label = label.replaceAll(`{${name}}`, value)
  return label
}

it('checks for updates only when requested and reports the available release', async () => {
  const fetcher = vi.fn()
    .mockResolvedValueOnce(Response.json({ version: '2.2.0', check_url_configured: true }))
    .mockResolvedValueOnce(Response.json({
      current: '2.2.0', latest: '2.3.0', has_update: true,
      download_url: 'https://github.com/example/repo/releases/tag/v2.3.0',
    }))
  const panel = render(<SupportPanel fetcher={fetcher} t={t as never} open={false} />)
  expect(fetcher).not.toHaveBeenCalled()
  panel.rerender(<SupportPanel fetcher={fetcher} t={t as never} open />)
  await screen.findByText('Installed version 2.2.0')
  expect(fetcher.mock.calls.map(([url]) => url)).toEqual(['nexus/api/update/version'])
  fireEvent.click(screen.getByRole('button', { name: supportEn['support.check'] }))
  await screen.findByText('Version 2.3.0 is available')
  expect(fetcher.mock.calls[1]?.[0]).toBe('nexus/api/update/check?force=true')
  expect(screen.getByRole('link', { name: supportEn['support.releaseNotes'] }).getAttribute('href'))
    .toBe('https://github.com/example/repo/releases/tag/v2.3.0')
})

it('requires a reviewed snapshot and sends only its identifier after confirmation', async () => {
  const reviewId = '0123456789abcdef0123456789abcdef'
  const fetcher = vi.fn()
    .mockResolvedValueOnce(Response.json({
      review_id: reviewId, repo: 'example/repo', title: '[Bug] Some issue', body: 'token=[REDACTED]',
    }))
    .mockResolvedValueOnce(Response.json({ status: 'created', issue_url: 'https://github.com/example/repo/issues/7' }))
  render(<SupportPanel fetcher={fetcher} t={t as never} open={false} />)
  fireEvent.change(screen.getByLabelText(supportEn['support.issueTitle']), { target: { value: 'Some issue' } })
  fireEvent.change(screen.getByLabelText(supportEn['support.issueDescription']), { target: { value: 'token=test-only' } })
  expect(screen.queryByRole('button', { name: supportEn['support.confirm'] })).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: supportEn['support.preview'] }))
  await screen.findByText('token=[REDACTED]')
  expect(fetcher).toHaveBeenCalledTimes(1)
  expect(fetcher).toHaveBeenCalledWith('nexus/api/github-issues/preview', expect.objectContaining({
    method: 'POST',
    body: JSON.stringify({
      title: 'Some issue', description: 'token=test-only', category: 'bug', include_diagnostics: false,
    }),
  }))
  fireEvent.click(screen.getByRole('button', { name: supportEn['support.confirm'] }))
  await waitFor(() => expect(screen.getByText(supportEn['support.created'])).toBeTruthy())
  expect(fetcher).toHaveBeenLastCalledWith('nexus/api/github-issues/confirm', expect.objectContaining({
    method: 'POST', body: JSON.stringify({ review_id: reviewId }),
  }))
})

it('ships matching Chinese and English support copy', () => {
  expect(Object.keys(supportEn).sort()).toEqual(Object.keys(supportZh).sort())
})
