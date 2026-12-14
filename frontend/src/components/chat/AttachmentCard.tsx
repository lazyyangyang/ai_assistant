import { useEffect, useState } from 'react'
import { attachmentApi, type AttachmentMeta } from '@/lib/attachmentsApi'
import type { Transfer } from '@/hooks/useAttachments'
import { useOperationGuard } from '@/hooks/useOperationGuard'

export interface SelectedAttachment { id: string; version: number; acceptedPartial: boolean }
const phases = { hashing: '正在校验本地文件', uploading: '正在上传', paused: '已暂停',
  submitted: '服务器校验中', failed: '上传失败', canceling: '正在取消' }
const parsed = { pending: '等待解析', queued: '等待解析', processing: '解析中', ready: '文本已就绪',
  partial: '仅提取部分内容', needs_ocr: '需要文字识别', failed: '解析失败', unsupported: '不支持此格式' }

export function AttachmentCard({ item, pause, resume, cancel, remove, select, locked }: {
  item: Transfer; pause: () => void; resume: () => void; cancel: () => void; remove: () => void
  select: (key: string, selected?: SelectedAttachment) => void; locked: boolean
}) {
  const begin = useOperationGuard()
  const id = item.upload?.attachment_id
  const [meta, setMeta] = useState<AttachmentMeta>()
  const [error, setError] = useState('')
  const [preview, setPreview] = useState('')
  const [cursor, setCursor] = useState<number | null>(0)
  const [reading, setReading] = useState(false)
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    if (item.phase !== 'submitted' || !id) return
    const guard = begin()
    let live = true
    let timer: ReturnType<typeof setTimeout>
    async function poll() {
      try {
        const data = await attachmentApi.metadata(id!, guard.signal)
        if (!live || !guard.current()) return
        setMeta(data); setError('')
        if (data.upload_status === 'uploaded' && data.parse_status === 'ready') {
          select(item.key, { id: data.id, version: data.result_version, acceptedPartial: false })
        } else if (!['failed', 'expired', 'canceled'].includes(data.upload_status) &&
                   ['pending', 'queued', 'processing'].includes(data.parse_status)) timer = setTimeout(poll, 1200)
      } catch (err) { if (live && guard.current()) setError(String(err)) }
    }
    void poll()
    return () => { live = false; clearTimeout(timer); guard.release() }
  }, [id, item.phase, item.key, begin, select, attempt])

  async function read() {
    if (!id || cursor === null || reading) return
    const guard = begin()
    setReading(true)
    try {
      const page = await attachmentApi.preview(id, cursor, guard.signal)
      if (!guard.current()) return
      if (page.result_version !== meta?.result_version) throw new Error('附件版本已改变，请移除后重新选择')
      setPreview(page.segments.map(s => s.section + '\n' + s.text).join('\n\n'))
      setCursor(page.next_cursor); setError('')
    } catch (err) { if (guard.current()) setError(String(err)) }
    finally { if (guard.current()) setReading(false); guard.release() }
  }

  async function act(action: 'download' | 'retry' | 'delete') {
    if (!id || reading) return
    if (action === 'delete' && !window.confirm('永久删除这个附件及其原件？')) return
    const guard = begin()
    setReading(true)
    try {
      if (action === 'download') {
        const blob = await attachmentApi.download(id, guard.signal)
        if (!guard.current()) return
        const url = URL.createObjectURL(blob)
        const link = document.createElement('a')
        link.href = url
        link.download = item.file.name
        link.click()
        setTimeout(() => URL.revokeObjectURL(url), 1000)
      } else if (action === 'retry') {
        await attachmentApi.retryParse(id, guard.signal)
        if (guard.current()) setAttempt(n => n + 1)
      } else {
        await attachmentApi.remove(id, guard.signal)
        if (guard.current()) remove()
      }
    } catch (err) { if (guard.current()) setError(String(err)) }
    finally { if (guard.current()) setReading(false); guard.release() }
  }

  const label = meta?.upload_status === 'uploaded' ? parsed[meta.parse_status] : meta?.upload_status === 'failed' ? '文件校验失败' : phases[item.phase]
  return <fieldset disabled={locked} className="min-w-0 rounded border p-2 text-sm">
    <legend className="max-w-full break-all">{item.file.name} · {item.file.size} B</legend>
    <span role="status">{label}</span>
    {item.upload && <span> · 服务器已确认 {item.upload.confirmed_bytes} / {item.file.size} B</span>}
    {meta?.pages != null && <span> · {meta.pages} 页</span>}
    <p className="break-words">{item.error || error || meta?.failure_reason}</p>
    {meta?.warnings.map(w => <p key={w}>{w}</p>)}
    {preview && <pre className="max-h-48 overflow-auto whitespace-pre-wrap break-words">{preview}</pre>}
    <div className="flex flex-wrap gap-3">
      {['ready', 'partial'].includes(meta?.parse_status ?? '') && cursor !== null &&
        <button type="button" disabled={reading} onClick={read}>{preview ? '预览下一页' : '预览文本'}</button>}
      {meta?.parse_status === 'partial' && preview && <label><input type="checkbox" onChange={e =>
        select(item.key, e.target.checked ? { id: meta.id, version: meta.result_version, acceptedPartial: true } : undefined)}/>接受此版本已提取的部分</label>}
      {error && item.phase === 'submitted' && <button type="button" onClick={() => setAttempt(n => n+1)}>刷新状态</button>}
      {['uploading','hashing'].includes(item.phase) && <button type="button" onClick={pause}>暂停</button>}
      {['failed','paused'].includes(item.phase) && <button type="button" onClick={resume}>重试或续传</button>}
      {!['submitted','canceling'].includes(item.phase) && <button type="button" onClick={cancel}>取消上传</button>}
      {meta?.allowed_actions?.includes('download') && <button type="button" disabled={reading} onClick={() => void act('download')}>下载原件</button>}
      {meta?.allowed_actions?.includes('retry') && <button type="button" disabled={reading} onClick={() => void act('retry')}>重试解析</button>}
      {meta?.allowed_actions?.includes('delete') && <button type="button" disabled={reading} onClick={() => void act('delete')}>永久删除附件</button>}
      <button type="button" disabled={item.phase === 'canceling'} onClick={remove}>从草稿移除</button>
    </div>
  </fieldset>
}
