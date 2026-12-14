import type { InterviewPreparationRequest } from './interviewApi'

export interface InterviewDraft {
  schema: 1
  resumeId: string | null
  selected: Record<string, number>
  accepted: Record<string, number>
  jd: Record<string, unknown> | null
  pending: InterviewPreparationRequest | null
}
// Per-authentication-session, per-tab storage. Never includes files, extracted text or tokens.
export function draftKey(sessionId: string) { return `interview-preparation-v1:${sessionId}` }
export function loadInterviewDraft(key: string): InterviewDraft | null {
  try {
    const data = JSON.parse(sessionStorage.getItem(key) ?? 'null') as InterviewDraft | null
    const versions = (value: unknown) => value && typeof value === 'object' && !Array.isArray(value)
      && Object.entries(value).every(([id, version]) => id.length > 0 && Number.isInteger(version) && Number(version) > 0)
    if (!data || data.schema !== 1 || !versions(data.selected) || !versions(data.accepted)
      || (data.resumeId !== null && typeof data.resumeId !== 'string')
      || (data.jd !== null && (typeof data.jd !== 'object' || Array.isArray(data.jd)))) return null
    if (data.pending && (typeof data.pending.client_request_id !== 'string' || !data.pending.client_request_id
      || typeof data.pending.resume_id !== 'string' || data.pending.mode !== 'project'
      || !Number.isInteger(data.pending.resume_version) || !Array.isArray(data.pending.materials))) return null
    return data
  } catch { return null }
}
export function saveInterviewDraft(key: string, draft: InterviewDraft | null): boolean {
  try {
    if (draft) sessionStorage.setItem(key, JSON.stringify(draft))
    else sessionStorage.removeItem(key)
    return true
  } catch { return false }
}
