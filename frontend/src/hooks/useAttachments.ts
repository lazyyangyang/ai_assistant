import { useEffect, useRef, useState, useSyncExternalStore } from 'react'
import { attachmentApi, type Capabilities, type Upload } from '@/lib/attachmentsApi'
import { hashFile, retry, sendMissing } from '@/lib/attachmentTransfer'
import { authSession } from '@/lib/authSession'
import { useOperationGuard } from './useOperationGuard'

export interface Transfer {
  key: string
  file: File
  phase: 'hashing' | 'uploading' | 'paused' | 'submitted' | 'failed' | 'canceling'
  upload?: Upload
  error?: string
}

/** Owned by one chat input. Recovery after reload uses the authenticated server list. */
export function useAttachments(purpose: 'chat' | 'interview' = 'chat') {
  const begin = useOperationGuard()
  const { epoch, requestGeneration, phase } = useSyncExternalStore(authSession.subscribe, authSession.getSnapshot)
  const [capabilities, setCapabilities] = useState<Capabilities | null>(null)
  const [recoverable, setRecoverable] = useState<Upload[]>([])
  const [loadError, setLoadError] = useState('')
  const [items, setItems] = useState<Transfer[]>([])
  const active = useRef(new Map<string, AbortController>())
  const initialized = useRef(new Map<string, string>())

  useEffect(() => {
    if (phase !== 'authenticated') return
    const guard = begin()
    const requests = active.current
    const hashes = initialized.current
    const getCapabilities = purpose === 'interview' ? attachmentApi.interviewCapabilities : attachmentApi.capabilities
    getCapabilities(guard.signal)
      .then(async caps => {
        if (!guard.current()) return
        setCapabilities(caps)
        if (caps.enabled) {
          const list = await attachmentApi.resumable(guard.signal)
          if (guard.current()) setRecoverable(list)
        }
      })
      .catch(error => { if (guard.current()) setLoadError(String(error)) })
    const identity = authSession.captureIdentity()
    const unsubscribe = authSession.subscribe(() => {
      if (!authSession.isCurrent(identity)) {
        requests.forEach(c => c.abort()); requests.clear(); hashes.clear()
        setItems([]); setRecoverable([]); setCapabilities(null); setLoadError('')
      }
    })
    return () => { unsubscribe(); requests.forEach(c => c.abort()); requests.clear(); hashes.clear(); guard.release() }
  }, [begin, epoch, requestGeneration, phase, purpose])

  function update(key: string, change: Partial<Transfer>) {
    setItems(old => old.map(item => item.key === key ? { ...item, ...change } : item))
  }

  async function start(file: File, previous?: Upload, key: string = crypto.randomUUID()) {
    const format = capabilities?.formats.find(f => file.name.toLowerCase().endsWith('.' + f.extension))
    if (active.current.has(key)) return
    const invalid = !capabilities?.enabled || !format?.enabled ? format?.reason || '附件功能不可用'
      : !file.size || file.size > capabilities.limits.document_bytes ? '文件大小超出范围'
      : active.current.size >= Math.min(2, capabilities.limits.files_per_tab) ? '请等待当前上传完成后重试' : ''
    if (invalid || !capabilities) {
      setItems(old => [...old.filter(i => i.key !== key), { key, file, phase: 'failed', error: invalid, upload: previous }])
      return
    }
    const guard = begin()
    const control = new AbortController()
    const signal = AbortSignal.any([guard.signal, control.signal])
    active.current.set(key, control)
    setItems(old => [...old.filter(item => item.key !== key), { key, file, phase: 'hashing', upload: previous }])
    try {
      const hash = await hashFile(file, signal)
      if (previous && (previous.sha256 !== hash || previous.size_bytes !== file.size)) throw new Error('文件与原上传不匹配')
      if (!guard.current()) return
      if (!previous) initialized.current.set(key, hash)
      const upload = await retry(() => previous ? attachmentApi.status(previous.upload_id, signal)
        : attachmentApi.init(file, hash, key, signal), signal)
      signal.throwIfAborted()
      update(key, { phase: 'uploading', upload })
      const result = await sendMissing(file, upload, capabilities.limits.chunks_per_file, signal,
        progress => { if (guard.current()) update(key, { upload: progress }) })
      if (guard.current() && !signal.aborted) {
        if (!['verifying', 'uploaded'].includes(result.state)) throw new Error('上传已结束，请查看服务器状态')
        update(key, { phase: 'submitted', upload: result })
        setRecoverable(old => old.filter(u => u.upload_id !== result.upload_id))
      }
    } catch (error) {
      if (guard.current() && !signal.aborted) update(key, { phase: 'failed', error: String(error) })
    } finally {
      if (active.current.get(key) === control) active.current.delete(key)
      guard.release()
    }
  }

  function pause(key: string) {
    active.current.get(key)?.abort()
    active.current.delete(key)
    update(key, { phase: 'paused' })
  }

  function remove(key: string) {
    active.current.get(key)?.abort()
    active.current.delete(key)
    initialized.current.delete(key)
    setItems(old => old.filter(item => item.key !== key))
  }

  async function cancel(item: Transfer) {
    pause(item.key)
    const guard = begin()
    update(item.key, { phase: 'canceling' })
    try {
      let id = item.upload?.upload_id
      const hash = initialized.current.get(item.key)
      if (!id && hash) id = (await attachmentApi.init(item.file, hash, item.key, guard.signal)).upload_id
      if (id) await retry(() => attachmentApi.cancel(id!, guard.signal), guard.signal)
      if (guard.current()) {
        initialized.current.delete(item.key)
        setRecoverable(old => old.filter(u => u.upload_id !== id))
        setItems(old => old.filter(i => i.key !== item.key))
      }
    } catch (error) {
      if (guard.current()) update(item.key, { phase: 'failed', error: String(error) })
    } finally { guard.release() }
  }
  return { capabilities, recoverable, loadError, items, start, pause, cancel, remove,
    resume: (item: Transfer) => start(item.file, item.upload, item.key) }
}
