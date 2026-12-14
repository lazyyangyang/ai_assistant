export type MessageRole = 'user' | 'assistant'
export type AgentType = 'jd' | 'resume' | 'interview'
export type ChatSessionStatus = 'active' | 'completed'

export interface ChatMessage {
  attachments?: AttachmentSource[]
  generationStatus?: string | null
  id: string
  role: MessageRole
  content: string
  createdAt: number
}

export interface AttachmentSource {
  attachment_id: string
  result_version: number
  filename: string
  parse_status: string
  characters: number
  segments: { ordinal: number; page: number | null; section: string | null }[]
  warnings: string[]
}

export interface AttachmentTurn {
  client_request_id: string
  attachment_ids?: string[]
  attachment_versions?: Record<string, number>
  accepted_partial_versions?: Record<string, number>
  history_attachment_message_id?: string
  context_mode: 'full_text'
}

export interface ChatSessionSummary {
  id: string
  agentType: AgentType
  title: string
  resumeId?: string | null
  jdContent?: string | null
  status: ChatSessionStatus
  feedback?: string | null
  updatedAt: number
}

export interface JDStructuredResult {
  skills: string[]
  responsibilities: string[]
  hard_requirements: string[]
  summary: string
}

export interface InterviewFeedback {
  overallScore: number
  overallSummary: string
  aspects: Array<{ name: string; score: number; reason: string }>
  improvements: Array<{
    title: string
    detail: string
    priority: 'high' | 'medium' | 'low'
  }>
}
