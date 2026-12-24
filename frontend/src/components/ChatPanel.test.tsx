import { fireEvent, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { ChatPanel } from './ChatPanel'
import { initialState, type InvestigationState } from '../state/investigationReducer'

function stateWith(patch: Partial<InvestigationState> = {}): InvestigationState {
  return { ...initialState, ...patch }
}

function file(name: string, type: string, size = 1024) {
  return { name, type, size }
}

function setup(state: InvestigationState = initialState) {
  const onSend = vi.fn()
  const onValidationError = vi.fn()
  const onRetry = vi.fn()

  const view = render(
    <ChatPanel state={state} onSend={onSend} onValidationError={onValidationError} onRetry={onRetry} />,
  )

  return { ...view, onSend, onValidationError, onRetry }
}

describe('ChatPanel', () => {
  it('teaches the interface when nothing has been sent yet', () => {
    setup()

    expect(screen.getByRole('heading', { name: /start an investigation/i })).toBeInTheDocument()
    expect(screen.getByText(/paste a message and attach/i)).toBeInTheDocument()
    expect(screen.queryByRole('list')).not.toBeInTheDocument()
  })

  it('keeps send disabled until there is a message', async () => {
    const { onSend } = setup()
    const send = screen.getByRole('button', { name: /^send$/i })

    expect(send).toBeDisabled()

    await userEvent.type(screen.getByLabelText(/message/i), 'check this link')
    expect(send).toBeEnabled()

    await userEvent.click(send)
    expect(onSend).toHaveBeenCalledWith('check this link', [])
  })

  it('keeps multiline input and sends it intact on Enter', async () => {
    const { onSend } = setup()
    const input = screen.getByLabelText(/message/i) as HTMLTextAreaElement

    fireEvent.change(input, { target: { value: 'first line\nsecond line' } })
    await userEvent.type(input, '{Enter}')

    expect(onSend).toHaveBeenCalledWith('first line\nsecond line', [])
  })

  it('uses Shift+Enter for a newline instead of sending', async () => {
    const { onSend } = setup()

    await userEvent.type(screen.getByLabelText(/message/i), 'draft{Shift>}Enter{/Shift}')

    expect(onSend).not.toHaveBeenCalled()
  })

  it('is disabled while a submission is in flight', () => {
    setup(stateWith({ lifecycle: 'submitting' }))

    expect(screen.getByRole('button', { name: /^send$/i })).toBeDisabled()
    expect(screen.getByText(/sending/i)).toBeInTheDocument()
  })

  it('shows validation failures beside the composer', async () => {
    setup(stateWith({ error: 'Attach at most 5 files.', errorKind: 'validation' }))

    expect(screen.getByRole('alert')).toHaveTextContent('Attach at most 5 files.')

    await userEvent.type(screen.getByLabelText(/message/i), 'still editable')
    expect(screen.getByRole('button', { name: /^send$/i })).toBeEnabled()
  })

  it('rejects an unsupported attachment before sending', () => {
    const { onSend, onValidationError } = setup()
    const chooser = screen.getByLabelText(/attach/i) as HTMLInputElement

    // Bypass the OS picker filter so the component's own validation is what runs.
    const unsupported = new File(['x'], 'notes.docx', { type: 'application/msword' })
    Object.defineProperty(chooser, 'files', { value: [unsupported], configurable: true })
    fireEvent.change(chooser)

    expect(onValidationError).toHaveBeenCalledTimes(1)
    expect(onSend).not.toHaveBeenCalled()
  })

  it('rejects more than five attachments before sending', async () => {
    const { onSend, onValidationError } = setup()
    const chooser = screen.getByLabelText(/attach/i)
    const files = Array.from({ length: 6 }, (_, index) => new File(['x'], `f${index}.pdf`, { type: 'application/pdf' }))

    await userEvent.upload(chooser, files)

    expect(onValidationError).toHaveBeenCalledTimes(1)
    expect(onSend).not.toHaveBeenCalled()
  })

  it('lists attachments as removable chips', async () => {
    const { onSend } = setup()
    const chooser = screen.getByLabelText(/attach/i)

    await userEvent.upload(chooser, new File([new Uint8Array(2048)], 'notice.pdf', { type: 'application/pdf' }))
    const chip = screen.getByText('notice.pdf')
    expect(chip.closest('li')).toHaveTextContent('PDF')
    expect(chip.closest('li')).toHaveTextContent('2 KB')

    await userEvent.click(within(chip.closest('li') as HTMLElement).getByRole('button', { name: /remove/i }))
    expect(screen.queryByText('notice.pdf')).not.toBeInTheDocument()

    await userEvent.type(screen.getByLabelText(/message/i), 'go')
    await userEvent.click(screen.getByRole('button', { name: /^send$/i }))
    expect(onSend).toHaveBeenCalledWith('go', [])
  })

  it('shows the submission id as soon as the API answers', () => {
    setup(stateWith({ lifecycle: 'queued', submissionId: 'sub-42' }))

    expect(screen.getByText(/submission/i)).toHaveTextContent('sub-42')
  })

  it('renders the persisted result as a result card', () => {
    setup(
      stateWith({
        lifecycle: 'completed',
        messages: [
          { id: 'm1', role: 'assistant', kind: 'result', text: 'The link is safe.', createdAt: '', decision: 'safe', evidenceRefs: ['ev-1', 'ev-2'], unresolvedHypotheses: ['h-7'], contradictions: [] },
        ],
      }),
    )

    expect(screen.getByRole('heading', { name: /result/i })).toBeInTheDocument()
    expect(screen.getByText('The link is safe.')).toBeInTheDocument()
    expect(screen.getByText('Safe')).toBeInTheDocument()
    expect(screen.getByText('ev-1')).toBeInTheDocument()
    expect(screen.getByText('h-7')).toBeInTheDocument()
  })

  it('tolerates a result carrying fields it does not recognise', () => {
    setup(
      stateWith({
        messages: [
          { id: 'm1', role: 'assistant', kind: 'result', text: 'ok', createdAt: '', decision: 'inconclusive' },
        ],
      }),
    )

    expect(screen.getByText('ok')).toBeInTheDocument()
  })

  it('renders a submission failure with a retry control', async () => {
    const { onRetry } = setup(
      stateWith({
        lifecycle: 'failed',
        error: 'Could not reach the server.',
        errorKind: 'submission',
        messages: [
          { id: 'm1', role: 'user', kind: 'message', text: 'inspect this', createdAt: '', attachments: [file('a.pdf', 'application/pdf')] },
          { id: 'm2', role: 'assistant', kind: 'failure', text: 'Could not reach the server.', createdAt: '', retryable: true },
        ],
      }),
    )

    const retry = screen.getByRole('button', { name: /try again/i })
    expect(screen.getByRole('alert')).toHaveTextContent('Could not reach the server.')

    await userEvent.click(retry)
    expect(onRetry).toHaveBeenCalledTimes(1)
  })

  it('does not offer retry once a later attempt succeeded', () => {
    setup(
      stateWith({
        lifecycle: 'completed',
        messages: [
          { id: 'm1', role: 'assistant', kind: 'failure', text: 'boom', createdAt: '', retryable: true },
          { id: 'm2', role: 'assistant', kind: 'result', text: 'fine', createdAt: '', decision: 'safe' },
        ],
      }),
    )

    expect(screen.queryByRole('button', { name: /try again/i })).not.toBeInTheDocument()
  })
})
