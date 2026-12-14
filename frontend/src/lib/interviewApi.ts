import { http } from './http'
import type { ChatRun } from './chatRuns'

export interface InterviewCapabilities {
  schema_version: 'interview-v1'
  enabled: boolean
  preparation_enabled?: boolean
  code: 'INTERVIEW_PROJECT_DISABLED' | 'INTERVIEW_DEPENDENCY_UNAVAILABLE' | 'INTERVIEW_READY'
  reason: string
  formats: string[]
}

export interface InterviewPreparationRequest {
  client_request_id: string
  mode: 'project'
  resume_id: string
  resume_version: number
  jd_context: Record<string, unknown> | null
  materials: Array<{
    attachment_id: string
    result_version: number
    accepted_partial_version?: number | null
  }>
}

export const getInterviewCapabilities = async (signal: AbortSignal) =>
  (await http.get<InterviewCapabilities>('/interviews/capabilities', { signal })).data

export interface InterviewMaterial {
  id: string; filename: string; result_version: number; parse_status: string
  warnings: string[]; coverage: Record<string, unknown>; can_prepare: boolean
  index_status: string; can_start: boolean
  can_build_index?: boolean; index_error?: string | null
}
export interface InterviewSnapshot {
  id: string; session_id: string; state: 'awaiting_index' | 'invalidated'; can_start: boolean
  invalid_material_ids: string[]
  payload: {
    resume: { id: string; version: number; title: string; content: string; sha256: string }
    jd_context: Record<string, unknown> | null
    materials: Array<{ attachment_id: string; filename: string; result_version: number }>
  }
}
export const listInterviewMaterials = async (signal: AbortSignal, offset = 0) =>
  (await http.get<{ items: InterviewMaterial[]; next_offset: number | null }>('/interviews/materials', { signal, params: { offset } })).data
export const prepareInterview = async (body: InterviewPreparationRequest, signal: AbortSignal) =>
  (await http.post<InterviewSnapshot>('/interviews/preparations', body, { signal })).data
export const readInterviewSnapshot = async (session: string, signal: AbortSignal) =>
  (await http.get<InterviewSnapshot>(`/interviews/${session}/snapshot`, { signal })).data
export const findInterviewPreparation = async (requestId: string, signal: AbortSignal) =>
  (await http.get<InterviewSnapshot | null>(`/interviews/preparations/by-request/${encodeURIComponent(requestId)}`, { signal })).data
export const buildInterviewIndex = async (id: string, version: number, signal: AbortSignal, acceptedPartial?: number) =>
  (await http.post(`/interviews/materials/${id}/index/retry`, { result_version: version, accepted_partial_version: acceptedPartial || null }, { signal })).data

export interface EvidenceSource {
  evidence_id: string; attachment_id: string; filename: string; result_version: number
  state: string; cited?: boolean
  sources: Array<{ segment_id: string; ordinal: number; page: number | null; section: string | null; start: number; end: number }>
}
export interface InterviewTurn {
  id: string; run_id: string; attempt: number; status: string; turn_number: number; question_id: string
  error_code: string | null; retrieval_state: string | null; invalid_material_ids: string[]
  result: { question: string; kind: string; evidence_ids: string[] } | null
  sources: EvidenceSource[]
}
export interface InterviewEvidence {
  id: string; status: string; error_code: string | null; invalid_material_ids: string[]
  payload: { evidence: Array<EvidenceSource & { text: string; text_hash: string }>; cited_evidence_ids?: string[] }
}
export const listInterviewTurns = async (session: string, signal: AbortSignal, offset = 0) =>
  (await http.get<{ items: InterviewTurn[]; next_offset: number | null }>(`/interviews/${encodeURIComponent(session)}/turns`, { signal, params: { offset } })).data
export const readInterviewEvidence = async (session: string, turn: string, signal: AbortSignal) =>
  (await http.get<InterviewEvidence>(`/interviews/${encodeURIComponent(session)}/turns/${encodeURIComponent(turn)}/evidence`, { signal })).data

export interface ProjectRunRequest {
  action?: 'question' | 'report'
  client_request_id: string; snapshot_id: string
  previous_question_id?: string | null; content?: string
  project?: string | null; project_attachment_ids?: string[]
  retry_of_run_id?: string; retrieval_fallback?: 'none' | 'ordinary_once'
}
export interface InterviewExecution {
  action?: 'question' | 'report'; report_enabled?: boolean; last_question_id?: string | null
  enabled: boolean; reason: string; latest_run: ChatRun | null
  can_retry: boolean; can_fallback: boolean; attempts_remaining: number
  project: string | null; project_attachment_ids: string[]
}
export const readInterviewExecution = async (session: string, signal: AbortSignal) =>
  (await http.get<InterviewExecution>(`/interviews/${encodeURIComponent(session)}/execution`, { signal })).data
export const submitInterviewRun = async (session: string, body: ProjectRunRequest, signal: AbortSignal) =>
  (await http.post<ChatRun>(`/interviews/${encodeURIComponent(session)}/runs`, body, { signal })).data
export const findInterviewRun = async (session: string, request: string, signal: AbortSignal) =>
  (await http.get<ChatRun | null>(`/interviews/${encodeURIComponent(session)}/runs/by-request/${encodeURIComponent(request)}`, { signal })).data

export interface ProjectReportResult {
  schema_version: string; overall_score: number | null; limitation: string
  coverage: { questions: number; answered: number; assessed: number; dimensions: number }
  dimensions: Array<{ id: string; name: string; score: number | null; reason: string | null }>
  items: Array<{ question_id: string; answer_id: string | null; turn_number: number; question: string; answer: string | null;
    dimension: string | null; status: string; score: number | null; reason: string;
    spans: Array<{ start: number; end: number; quote: string }> }>
  suggestions: Array<{ question_id: string; evidence_ids: string[]; advice: string }>
  evidence: Array<EvidenceSource & { question_id: string; text: string }>
}
export interface ProjectReportResponse {
  status: string; run_id: string | null; error_code: string | null; result: ProjectReportResult | null
  invalid_material_ids: string[]
}
export const readInterviewReport = async (session: string, signal: AbortSignal) =>
  (await http.get<ProjectReportResponse>(`/interviews/${encodeURIComponent(session)}/report`, { signal })).data
