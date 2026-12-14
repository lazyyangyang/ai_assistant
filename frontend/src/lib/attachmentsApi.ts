import { http } from './http'

export interface Capabilities {
  enabled: boolean
  formats: { extension: string; enabled: boolean; reason: string | null }[]
  limits: { document_bytes: number; files_per_tab: number; chunks_per_file: number; files_per_message: number; message_bytes: number }
}
export interface AttachmentMeta {
  allowed_actions?: string[]
  id: string
  upload_status: Upload['state']
  parse_status: 'pending' | 'queued' | 'processing' | 'ready' | 'partial' | 'failed' | 'needs_ocr' | 'unsupported'
  result_version: number
  warnings: string[]
  pages: number | null
  failure_reason: string | null
}
export interface Upload {
  upload_id: string
  attachment_id: string
  state: 'uploading' | 'verifying' | 'uploaded' | 'failed' | 'expired' | 'canceled'
  filename: string
  sha256: string
  size_bytes: number
  chunk_size: number
  chunk_count: number
  confirmed_indices: number[]
  confirmed_bytes: number
}
const base = '/attachments/uploads'
export const attachmentApi = {
  interviewCapabilities: (signal: AbortSignal) => http.get<Capabilities>('/interviews/upload-capabilities', { signal }).then(r => r.data),
  download: (id: string, signal: AbortSignal) => http.get<Blob>('/attachments/' + id + '/download',
    { signal, responseType: 'blob' }).then(r => r.data),
  retryParse: (id: string, signal: AbortSignal) => http.post('/attachments/' + id + '/retry', null, { signal }),
  remove: (id: string, signal: AbortSignal) => http.delete('/attachments/' + id, { signal }),
  metadata: (id: string, signal: AbortSignal) => http.get<AttachmentMeta>('/attachments/' + id, { signal }).then(r => r.data),
  preview: (id: string, cursor: number, signal: AbortSignal) => http.get<{
    result_version: number; next_cursor: number | null; segments: { ordinal: number; section: string; text: string }[]
  }>('/attachments/' + id + '/preview', { params: { cursor }, signal }).then(r => r.data),
  capabilities: (signal: AbortSignal) => http.get<Capabilities>('/attachments/capabilities', { signal }).then(r => r.data),
  resumable: (signal: AbortSignal) => http.get<Upload[]>(base, { signal }).then(r => r.data),
  init: (file: File, hash: string, key: string, signal: AbortSignal) => http.post<Upload>(base, {
    client_upload_id: key, filename: file.name, size_bytes: file.size, sha256: hash, declared_media_type: file.type,
  }, { signal }).then(r => r.data),
  status: (id: string, signal: AbortSignal) => http.get<Upload>(base + '/' + id, { signal }).then(r => r.data),
  put: (id: string, i: number, part: Blob, hash: string, signal: AbortSignal) =>
    http.put<Upload>(base + '/' + id + '/chunks/' + i, part, { signal,
      headers: { 'Content-Type': 'application/octet-stream', 'X-Chunk-SHA256': hash },
    }).then(r => r.data),
  complete: (id: string, signal: AbortSignal) =>
    http.post<Upload>(base + '/' + id + '/complete', null, { signal }).then(r => r.data),
  cancel: (id: string, signal: AbortSignal) => http.delete(base + '/' + id, { signal }),
}
