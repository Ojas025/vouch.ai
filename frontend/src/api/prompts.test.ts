import { describe, expect, it, vi } from 'vitest'
import { listAgentPrompts } from './prompts'

function json(payload: unknown, status = 200) {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

const PROMPTS = [
  { role: 'orchestrator', display_name: 'Orchestrator', version: 'v1', content: 'You run the investigation.' },
  { role: 'apk_agent', display_name: 'APK agent', version: 'v1', content: 'You inspect APKs.' },
]

describe('listAgentPrompts', () => {
  it('reads the prompt listing from the dev endpoint', async () => {
    const fetchMock = vi.fn(async () => json(PROMPTS))
    vi.stubGlobal('fetch', fetchMock)

    const prompts = await listAgentPrompts()

    expect(prompts).toEqual(PROMPTS)
    expect(fetchMock).toHaveBeenCalledWith('/v1/dev/agents/prompts', {})
    vi.unstubAllGlobals()
  })

  it('keeps the server message when the listing fails', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => json({ detail: 'Not found' }, 404)))

    await expect(listAgentPrompts()).rejects.toThrow('Not found')
    vi.unstubAllGlobals()
  })
})
