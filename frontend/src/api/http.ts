const FALLBACK_ERROR = 'Request could not be completed.'
const NETWORK_ERROR = 'Could not reach the server.'

/** Base the browser uses for every API call; relative by default so a same-origin proxy works. */
export const API_BASE: string = import.meta.env.VITE_API_BASE_URL ?? ''

/**
 * Carries the server's own words through to the UI. Validation copy is authored
 * in the API and must not be replaced by generic client text.
 */
export class ApiError extends Error {
  readonly status: number

  constructor(message: string, status: number) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

function messageFromDetail(detail: unknown, fallback: string): string {
  if (typeof detail === 'string' && detail.trim().length > 0) return detail
  if (Array.isArray(detail)) {
    const parts = detail
      .map((item) =>
        item && typeof item === 'object' && 'msg' in item
          ? String((item as { msg: unknown }).msg)
          : '',
      )
      .filter((part) => part.length > 0)
    if (parts.length > 0) return parts.join('; ')
  }
  return fallback
}

export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response
  try {
    response = await fetch(`${API_BASE}${path}`, init ?? {})
  } catch {
    throw new ApiError(NETWORK_ERROR, 0)
  }

  if (!response.ok) {
    let payload: unknown = null
    try {
      payload = await response.json()
    } catch {
      payload = null
    }
    const detail =
      payload && typeof payload === 'object' ? (payload as { detail?: unknown }).detail : undefined
    throw new ApiError(messageFromDetail(detail, FALLBACK_ERROR), response.status)
  }

  if (response.status === 204) return undefined as T
  try {
    return (await response.json()) as T
  } catch {
    return undefined as T
  }
}
