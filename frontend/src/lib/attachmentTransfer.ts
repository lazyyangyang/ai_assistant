import axios from 'axios'
import { attachmentApi, type Upload } from './attachmentsApi'

export function hashFile(file: File, signal: AbortSignal): Promise<string> {
  signal.throwIfAborted()
  return new Promise((resolve, reject) => {
    const worker = new Worker(new URL('../workers/fileHash.worker.ts', import.meta.url), { type: 'module' })
    const close = () => { worker.terminate(); signal.removeEventListener('abort', abort) }
    const abort = () => { close(); reject(signal.reason) }
    worker.onmessage = ({ data }) => { close(); if (data.error) reject(new Error(data.error)); else resolve(data.hash) }
    worker.onerror = () => { close(); reject(new Error('文件校验失败')) }
    signal.addEventListener('abort', abort, { once: true })
    worker.postMessage(file)
  })
}

function transient(error: unknown) {
  if (!axios.isAxiosError(error) || axios.isCancel(error)) return false
  const status = error.response?.status
  return status === undefined || status === 408 || status === 429 || status >= 500
}

export async function retry<T>(send: () => Promise<T>, signal: AbortSignal): Promise<T> {
  for (let attempt = 0; ; attempt++) {
    signal.throwIfAborted()
    try { return await send() } catch (error) {
      if (attempt >= 3 || !transient(error)) throw error
      signal.throwIfAborted()
      const header = axios.isAxiosError(error) ? error.response?.headers['retry-after'] : undefined
      const serverDelay = Number.isFinite(Number(header)) ? Number(header) * 1000 : Date.parse(header) - Date.now()
      const delay = Math.max(serverDelay || 0, 300 * 2 ** attempt + Math.random() * 200)
      await new Promise<void>((resolve, reject) => {
        const timer = setTimeout(() => { signal.removeEventListener('abort', abort); resolve() }, delay)
        const abort = () => { clearTimeout(timer); reject(signal.reason) }
        signal.addEventListener('abort', abort, { once: true })
      })
    }
  }
}

export async function sendMissing(file: File, upload: Upload, concurrency: number, signal: AbortSignal,
                                  progress: (upload: Upload) => void) {
  if (upload.state !== 'uploading') return upload
  const confirmed = new Set(upload.confirmed_indices)
  const group = new AbortController()
  const active = AbortSignal.any([signal, group.signal])
  let cursor = 0
  let bytes = upload.confirmed_bytes
  async function send() {
    while (cursor < upload.chunk_count) {
      active.throwIfAborted()
      const index = cursor++
      if (confirmed.has(index)) continue
      const start = index * upload.chunk_size
      const part = file.slice(start, start + upload.chunk_size)
      const digest = await crypto.subtle.digest('SHA-256', await part.arrayBuffer())
      const hash = Array.from(new Uint8Array(digest), n => n.toString(16).padStart(2, '0')).join('')
      const result = await retry(() => attachmentApi.put(upload.upload_id, index, part, hash, active), active)
      active.throwIfAborted()
      if (result.confirmed_bytes >= bytes) { bytes = result.confirmed_bytes; progress(result) }
    }
  }
  try { await Promise.all(Array.from({ length: Math.max(1, Math.min(2, concurrency)) }, send)) }
  finally { group.abort() }
  let uncertain = false
  return retry(async () => {
    if (uncertain) {
      const current = await attachmentApi.status(upload.upload_id, signal)
      if (current.state !== 'uploading') return current
    }
    uncertain = true
    return attachmentApi.complete(upload.upload_id, signal)
  }, signal)
}
