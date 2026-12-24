import { request } from './http'

/** One prompt as the read-only listing endpoint reports it. */
export interface AgentPrompt {
  role: string
  display_name: string
  version: string
  content: string
}

/** Reads the active prompt for every agent role. Mutation is intentionally absent. */
export function listAgentPrompts(): Promise<AgentPrompt[]> {
  return request<AgentPrompt[]>('/v1/dev/agents/prompts')
}
