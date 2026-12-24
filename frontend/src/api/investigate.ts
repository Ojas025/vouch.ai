import { ApiError, request } from './http'

export const MAX_ATTACHMENTS = 5
export const MAX_ATTACHMENT_BYTES = 25 * 1024 * 1024

/** Mirrors the mime types the investigate endpoint accepts; DOCX is deliberately absent. */
export const ALLOWED_ATTACHMENT_TYPES = [
  'application/pdf',
  'image/png',
  'image/jpeg',
  'application/vnd.android.package-archive',
] as const

export interface AttachmentCandidate {
  name: string
  type: string
  size: number
}

export interface AttachmentIssue {
  name: string
  reason: string
}

export interface ValidatedAttachments<T extends AttachmentCandidate = AttachmentCandidate> {
  accepted: T[]
  issues: AttachmentIssue[]
}

export interface SubmitInvestigationInput {
  eventId: string
  message: string
  files: readonly AttachmentCandidate[]
}

export interface SubmitInvestigationResult {
  ok: boolean
  submission_id: string
  is_duplicate: boolean
}

function isAllowedType(type: string): boolean {
  return (ALLOWED_ATTACHMENT_TYPES as readonly string[]).includes(type)
}

/** Rejects unsupported and oversized files before any network work happens. */
export function validateAttachments<T extends AttachmentCandidate>(files: readonly T[]): ValidatedAttachments<T> {
  if (files.length > MAX_ATTACHMENTS) {
    return {
      accepted: [],
      issues: [{ name: '', reason: `Attach at most ${MAX_ATTACHMENTS} files.` }],
    }
  }

  const accepted: T[] = []
  const issues: AttachmentIssue[] = []

  for (const file of files) {
    if (!isAllowedType(file.type)) {
      issues.push({
        name: file.name,
        reason: `"${file.name}" is not supported. Use PDF, PNG, JPEG or APK.`,
      })
      continue
    }
    if (file.size > MAX_ATTACHMENT_BYTES) {
      issues.push({ name: file.name, reason: `"${file.name}" is too large (25 MB maximum).` })
      continue
    }
    if (file.size <= 0) {
      issues.push({ name: file.name, reason: `"${file.name}" is empty.` })
      continue
    }
    accepted.push(file)
  }

  return { accepted, issues }
}

export function createEventId(): string {
  const webCrypto = globalThis.crypto as Crypto | undefined
  if (webCrypto && typeof webCrypto.randomUUID === 'function') return webCrypto.randomUUID()
  return `evt-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`
}

export async function submitInvestigation(
  input: SubmitInvestigationInput,
): Promise<SubmitInvestigationResult> {
  const { accepted, issues } = validateAttachments(input.files)
  if (issues.length > 0) {
    throw new ApiError(
      issues.map((issue) => issue.reason).join(' '),
      422,
    )
  }

  const message = input.message.trim()
  if (message.length === 0) {
    throw new ApiError('Add a message before sending.', 422)
  }

  const form = new FormData()
  form.append('event_id', input.eventId)
  form.append('message', message)
  for (const file of accepted) {
    form.append('attachments', file as unknown as Blob, file.name)
  }

  return request<SubmitInvestigationResult>('/v1/investigate', { method: 'POST', body: form })
}
