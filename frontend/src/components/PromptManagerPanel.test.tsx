import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { PromptManagerPanel } from './PromptManagerPanel'

const PROMPTS = [
  { role: 'orchestrator', display_name: 'Orchestrator', version: 'v1', content: 'You run the investigation.' },
  { role: 'apk_agent', display_name: 'APK agent', version: 'v1', content: 'You inspect APK packages.' },
]

function stubPrompts(payload: unknown = PROMPTS, status = 200) {
  const fetchMock = vi.fn(
    async () =>
      new Response(JSON.stringify(payload), {
        status,
        headers: { 'Content-Type': 'application/json' },
      }),
  )
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

beforeEach(() => {
  stubPrompts()
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

async function renderLoaded() {
  render(<PromptManagerPanel />)
  await waitFor(() => expect(screen.getByRole('button', { name: /orchestrator/i })).toBeInTheDocument())
}

describe('PromptManagerPanel', () => {
  it('lists every prompt with its role, name and version', async () => {
    await renderLoaded()

    expect(screen.getByRole('button', { name: /orchestrator/i })).toHaveTextContent('Orchestrator')
    expect(screen.getByRole('button', { name: /orchestrator/i })).toHaveTextContent('v1')
    expect(screen.getByRole('button', { name: /apk agent/i })).toHaveTextContent('APK agent')
  })

  it('shows the content read-only until edit is requested', async () => {
    await renderLoaded()

    await userEvent.click(screen.getByRole('button', { name: /orchestrator/i }))

    expect(screen.getByText('You run the investigation.')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^save$/i })).not.toBeInTheDocument()
    expect(screen.queryByRole('textbox', { name: /prompt content/i })).not.toBeInTheDocument()
  })

  it('opens a plain text editor on request', async () => {
    await renderLoaded()
    await userEvent.click(screen.getByRole('button', { name: /orchestrator/i }))

    await userEvent.click(screen.getByRole('button', { name: /^edit$/i }))

    const editor = screen.getByRole('textbox', { name: /prompt content/i })
    expect(editor).toHaveValue('You run the investigation.')
  })

  it('discards local changes when the edit is cancelled', async () => {
    await renderLoaded()
    await userEvent.click(screen.getByRole('button', { name: /orchestrator/i }))
    await userEvent.click(screen.getByRole('button', { name: /^edit$/i }))

    await userEvent.type(screen.getByRole('textbox', { name: /prompt content/i }), ' changed')
    await userEvent.click(screen.getByRole('button', { name: /^cancel$/i }))

    expect(screen.getByText('You run the investigation.')).toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: /^edit$/i }))
    expect(screen.getByRole('textbox', { name: /prompt content/i })).toHaveValue('You run the investigation.')
  })

  it('keeps save disabled with a visible mutation-disabled explanation', async () => {
    await renderLoaded()
    await userEvent.click(screen.getByRole('button', { name: /orchestrator/i }))
    await userEvent.click(screen.getByRole('button', { name: /^edit$/i }))

    const save = screen.getByRole('button', { name: /^save$/i })
    expect(save).toBeDisabled()
    expect(screen.getByText(/saving prompts is disabled/i)).toBeInTheDocument()
  })

  it('collapses without losing the selected prompt', async () => {
    function Harness() {
      const [collapsed, setCollapsed] = useState(false)
      return <PromptManagerPanel collapsed={collapsed} onToggle={() => setCollapsed((value) => !value)} />
    }
    render(<Harness />)

    await waitFor(() => expect(screen.getByRole('button', { name: /orchestrator/i })).toBeInTheDocument())
    await userEvent.click(screen.getByRole('button', { name: /orchestrator/i }))

    await userEvent.click(screen.getByRole('button', { name: /collapse prompt manager/i }))
    expect(screen.getByRole('button', { name: /expand prompt manager/i })).toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: /expand prompt manager/i }))
    expect(screen.getByRole('button', { name: /orchestrator/i })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByText('You run the investigation.')).toBeInTheDocument()
  })

  it('never writes prompt content to the console', async () => {
    const log = vi.spyOn(console, 'log').mockImplementation(() => {})
    const info = vi.spyOn(console, 'info').mockImplementation(() => {})
    const debug = vi.spyOn(console, 'debug').mockImplementation(() => {})

    await renderLoaded()
    await userEvent.click(screen.getByRole('button', { name: /orchestrator/i }))
    await userEvent.click(screen.getByRole('button', { name: /^edit$/i }))

    const logged = [...log.mock.calls, ...info.mock.calls, ...debug.mock.calls].flat().join(' ')
    expect(logged).not.toContain('You run the investigation.')
  })

  it('reports a load failure without showing stale content', async () => {
    vi.unstubAllGlobals()
    stubPrompts({ detail: 'Prompt store unavailable' }, 500)
    render(<PromptManagerPanel />)

    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('Prompt store unavailable'))
    expect(screen.queryByRole('button', { name: /orchestrator/i })).not.toBeInTheDocument()
  })
})
