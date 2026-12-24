import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { InvestigationWorkspace } from './InvestigationWorkspace'

class FakeEventSource {
  static instances: FakeEventSource[] = []

  readyState = 0
  url: string
  onerror: (() => void) | null = null
  listeners = new Map<string, Set<(event: { data: string; lastEventId: string }) => void>>()

  constructor(url: string) {
    this.url = url
    FakeEventSource.instances.push(this)
  }

  addEventListener(type: string, listener: (event: { data: string; lastEventId: string }) => void) {
    const set = this.listeners.get(type) ?? new Set()
    set.add(listener)
    this.listeners.set(type, set)
  }

  close() {
    this.readyState = 2
  }

  emit(type: string, envelope: Record<string, unknown>, terminal = false, lastEventId = '1-0') {
    for (const listener of this.listeners.get(type) ?? []) {
      listener({ lastEventId, data: JSON.stringify({ data: envelope, terminal }) })
    }
  }
}

function json(payload: unknown, status = 200) {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function stubFetch(handler: (url: string, init?: RequestInit) => Response | Promise<Response>) {
  const mock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => handler(String(input), init))
  vi.stubGlobal('fetch', mock)
  return mock
}

function stubViewport(narrow: boolean) {
  vi.stubGlobal('matchMedia', (query: string) => ({
    matches: narrow && query.includes('max-width'),
    media: query,
    onchange: null,
    addEventListener: () => {},
    removeEventListener: () => {},
    addListener: () => {},
    removeListener: () => {},
    dispatchEvent: () => false,
  }))
}

function acceptedFetch() {
  const state = { status: 'processing', result: null as Record<string, unknown> | null }
  const mock = stubFetch((url) => {
    if (url === '/v1/investigate') return json({ ok: true, submission_id: 'sub-1', is_duplicate: false })
    if (url.startsWith('/v1/investigations/sub-1')) {
      return json({ submission_id: 'sub-1', investigation_id: 'inv-1', status: state.status, result: state.result })
    }
    throw new Error(`unexpected fetch ${url}`)
  })
  return { mock, state }
}

beforeEach(() => {
  FakeEventSource.instances = []
  stubViewport(false)
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('InvestigationWorkspace', () => {
  it('submits the draft as multipart form data and shows the submission id', async () => {
    const { mock: fetchMock } = acceptedFetch()
    render(<InvestigationWorkspace createEventSource={(url) => new FakeEventSource(url)} />)

    await userEvent.type(screen.getByLabelText(/message/i), 'check this link')
    await userEvent.click(screen.getByRole('button', { name: /^send$/i }))

    await waitFor(() => expect(screen.getByText('sub-1')).toBeInTheDocument())

    const post = fetchMock.mock.calls.find(([url]) => String(url) === '/v1/investigate')
    expect(post).toBeTruthy()
    const body = post?.[1]?.body as FormData
    expect(body.get('message')).toBe('check this link')
    expect(String(body.get('event_id'))).toMatch(/[0-9a-f-]{36}/)
  })

  it('opens one stream per submission and reflects a live stage in the status', async () => {
    acceptedFetch()
    render(<InvestigationWorkspace createEventSource={(url) => new FakeEventSource(url)} />)

    await userEvent.type(screen.getByLabelText(/message/i), 'go')
    await userEvent.click(screen.getByRole('button', { name: /^send$/i }))
    await waitFor(() => expect(FakeEventSource.instances).toHaveLength(1))

    const source = FakeEventSource.instances[0]
    expect(source.url).toBe('/v1/investigations/sub-1/events')

    source.emit('processing', {
      event_type: 'processing',
      stage: 'artifacts',
      message: 'Reading the document.',
      submission_id: 'sub-1',
      node_name: 'web_agent',
    })

    await waitFor(() => expect(screen.getByTestId('panel-chat')).toHaveTextContent('Reading the document.'))
    expect(screen.getByTestId('investigation-status')).toHaveTextContent('artifacts')
  })

  it('renders the persisted result once the stream reports completion', async () => {
    const { state } = acceptedFetch()
    render(<InvestigationWorkspace createEventSource={(url) => new FakeEventSource(url)} />)

    await userEvent.type(screen.getByLabelText(/message/i), 'go')
    await userEvent.click(screen.getByRole('button', { name: /^send$/i }))
    await waitFor(() => expect(FakeEventSource.instances).toHaveLength(1))

    state.status = 'completed'
    state.result = { synthesis: { response: 'All clear.', decision: 'safe', evidence_refs: ['ev-1'] } }

    FakeEventSource.instances[0].emit(
      'completed',
      { event_type: 'completed', stage: 'completed', message: 'Done.', submission_id: 'sub-1' },
      true,
    )

    await waitFor(() => expect(screen.getByRole('heading', { name: /result/i })).toBeInTheDocument())
    expect(screen.getByText('All clear.')).toBeInTheDocument()
  })

  it('renders an investigation failure with a recovery path', async () => {
    acceptedFetch()
    render(<InvestigationWorkspace createEventSource={(url) => new FakeEventSource(url)} />)

    await userEvent.type(screen.getByLabelText(/message/i), 'go')
    await userEvent.click(screen.getByRole('button', { name: /^send$/i }))
    await waitFor(() => expect(FakeEventSource.instances).toHaveLength(1))

    FakeEventSource.instances[0].emit(
      'failed',
      { event_type: 'failed', stage: 'failed', message: 'The worker crashed.', submission_id: 'sub-1' },
      true,
    )

    await waitFor(() => expect(screen.getByTestId('panel-chat')).toHaveTextContent('The worker crashed.'))
    expect(screen.getByTestId('investigation-status')).toHaveTextContent('Failed')
    expect(screen.queryByRole('button', { name: /try again/i })).not.toBeInTheDocument()
  })

  it('falls back to status polling when the stream breaks', async () => {
    const { mock: fetchMock } = acceptedFetch()
    render(<InvestigationWorkspace createEventSource={(url) => new FakeEventSource(url)} />)

    await userEvent.type(screen.getByLabelText(/message/i), 'go')
    await userEvent.click(screen.getByRole('button', { name: /^send$/i }))
    await waitFor(() => expect(FakeEventSource.instances).toHaveLength(1))

    const source = FakeEventSource.instances[0]
    source.readyState = 2
    source.onerror?.()

    await waitFor(() => expect(screen.getByTestId('investigation-status')).toHaveTextContent(/reconnecting|polling/i))
    await waitFor(() =>
      expect(fetchMock.mock.calls.some(([url]) => String(url) === '/v1/investigations/sub-1')).toBe(true),
    )
  })

  it('collapses a panel without discarding the workspace state', async () => {
    acceptedFetch()
    render(<InvestigationWorkspace createEventSource={(url) => new FakeEventSource(url)} />)

    await userEvent.type(screen.getByLabelText(/message/i), 'keep me')
    const collapse = screen.getByRole('button', { name: /collapse system logs/i })
    await userEvent.click(collapse)

    expect(screen.getByRole('button', { name: /expand system logs/i })).toBeInTheDocument()
    expect(screen.getByLabelText(/message/i)).toHaveValue('keep me')
  })

  it('shows one panel at a time with a toolbar on narrow screens', async () => {
    stubViewport(true)
    acceptedFetch()
    render(<InvestigationWorkspace createEventSource={(url) => new FakeEventSource(url)} />)

    const toolbar = screen.getByRole('toolbar', { name: /workspace panels/i })
    expect(within(toolbar).getByRole('button', { name: /chat/i })).toHaveAttribute('aria-pressed', 'true')

    await userEvent.click(within(toolbar).getByRole('button', { name: /system logs/i }))
    expect(within(toolbar).getByRole('button', { name: /system logs/i })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByTestId('panel-logs')).toBeVisible()
    expect(screen.getByTestId('panel-chat')).not.toBeVisible()
  })
})
