import { Mic, Paperclip, SendHorizonal, Square } from 'lucide-react'
import { useCallback, useRef, useState } from 'react'
import { AttachmentCard, type SelectedAttachment } from './AttachmentCard'
import { useAttachments } from '@/hooks/useAttachments'
import { useOperationGuard } from '@/hooks/useOperationGuard'
import type { Upload } from '@/lib/attachmentsApi'
import { Button } from '@/components/ui/button'
import { Textarea } from '@/components/ui/textarea'
import { useChatInput } from '@/hooks/ChatInput/useChatInput'
import { t } from '@/lib/i18n'

interface Props {
  value: string
  onChange: (value: string) => void
  onSend: () => void
  onSendAttachments?: (attachments: SelectedAttachment[]) => Promise<void>
  historyReference?: string
  clearReference?: () => void
  disabled?: boolean
  placeholder?: string
  enableVoiceInput?: boolean
}

export function ChatInput({
  value,
  onChange,
  onSend,
  onSendAttachments,
  historyReference,
  clearReference,
  disabled = false,
  placeholder = t('ChatInput.placeholder'),
  enableVoiceInput = false,
}: Props) {
  const attachments = useAttachments()
  const picker = useRef<HTMLInputElement>(null)
  const recovery = useRef<Upload | undefined>(undefined)
  const [selected, setSelected] = useState<Record<string, SelectedAttachment | undefined>>({})
  const select = useCallback((key: string, item?: SelectedAttachment) => {
    setSelected(old => ({ ...old, [key]: item }))
  }, [])
  const begin = useOperationGuard()
  const [sending, setSending] = useState(false)
  const [sendError, setSendError] = useState('')
  const { items, capabilities } = attachments
  const limits = capabilities?.limits
  const exceeds = limits && (items.length > limits.files_per_message ||
    items.reduce((n, i) => n + i.file.size, 0) > limits.message_bytes)
  const canSend = items.length || historyReference ? Boolean(capabilities?.enabled && !exceeds && onSendAttachments &&
    !(items.length && historyReference) &&
    items.every(i => i.phase === 'submitted' && selected[i.key])) : Boolean(value.trim())
  async function send() {
    if (!canSend || busy || sending) return
    if (!items.length && !historyReference) { onSend(); return }
    const guard = begin()
    setSending(true); setSendError('')
    try {
      await onSendAttachments!(items.map(i => selected[i.key]!))
      if (guard.current()) items.forEach(i => { attachments.remove(i.key); select(i.key) })
    } catch (err) { if (guard.current() && !(err instanceof Error && ['AbortError','CanceledError'].includes(err.name))) setSendError(String(err)) }
    finally { if (guard.current()) setSending(false); guard.release() }
  }
  const {
    textareaRef,
    isRecording,
    isTranscribing,
    busy,
    handleKeyDown,
    handleVoicePointerDown,
    handleVoicePointerUp,
    stopRecording,
  } = useChatInput({ value, onChange, onSend: send, disabled: disabled || sending, enableVoiceInput, canSend })

  function choose(files: File[], previous?: Upload) {
    if (!busy) files.forEach(file => { void attachments.start(file, previous) })
  }
  const reason = attachments.loadError || capabilities?.formats.find(f => f.extension === 'txt')?.reason || t('ChatInput.checkCapabilities')

  return (
    <div className="min-w-0 space-y-2" onDragOver={e => { if (e.dataTransfer.types.includes('Files')) e.preventDefault() }}
      onDrop={e => { if (e.dataTransfer.files.length) { e.preventDefault(); choose(Array.from(e.dataTransfer.files)) } }}>
      {items.map(item => <AttachmentCard key={item.key} item={item} locked={busy} select={select}
        pause={() => attachments.pause(item.key)} resume={() => void attachments.resume(item)}
        cancel={() => void attachments.cancel(item)} remove={() => { attachments.remove(item.key); select(item.key) }} />)}
      {historyReference && <p>引用历史附件：{historyReference} <button type="button" disabled={busy} onClick={clearReference}>移除引用</button></p>}
      {historyReference && items.length > 0 && <p role="alert">请在新附件与历史引用中选择一种。</p>}
      {exceeds && <p role="alert">附件数量或总大小超出单条消息上限，请移除部分附件。</p>}
      {sendError && <p role="alert">{sendError}</p>}
      {attachments.recoverable.filter(u => !items.some(i => i.upload?.upload_id === u.upload_id)).map(u =>
        <button key={u.upload_id} type="button" disabled={busy} onClick={() => { recovery.current = u; picker.current?.click() }}>
          重新选择文件以续传：{u.filename}</button>)}
      <input ref={picker} type="file" multiple hidden accept={capabilities?.formats.filter(f => f.enabled).map(f => '.' + f.extension).join(',')}
        onChange={e => { const files = Array.from(e.target.files ?? []); const target = recovery.current
          recovery.current = undefined; e.target.value = ''; choose(target ? files.slice(0, 1) : files, target) }} />
      <div className="flex items-end gap-2">
      <Button type="button" variant="outline" size="icon" aria-label={t('ChatInput.attach')} title={capabilities?.enabled ? t('ChatInput.attach') : reason}
        disabled={busy || !capabilities?.enabled} onClick={() => { recovery.current = undefined; picker.current?.click() }}>
        <Paperclip className="size-4" /></Button>
      <Textarea
        ref={textareaRef}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        onKeyDown={handleKeyDown}
        onPaste={e => { if (e.clipboardData.files.length) { e.preventDefault(); choose(Array.from(e.clipboardData.files)) } }}
        disabled={busy}
        placeholder={placeholder}
        rows={1}
        className="max-h-40 min-h-10 flex-1 resize-none"
      />

      {enableVoiceInput ? (
        <Button
          type="button"
          size="icon"
          variant={isRecording ? 'destructive' : 'outline'}
          onPointerDown={handleVoicePointerDown}
          onPointerUp={handleVoicePointerUp}
          onPointerCancel={stopRecording}
          disabled={disabled || isTranscribing}
          className="shrink-0"
          title={isRecording ? t('ChatInput.recordingTitle') : t('ChatInput.startRecordTitle')}
        >
          {isRecording ? <Square className="size-4" /> : <Mic className="size-4" />}
        </Button>
      ) : null}

      <Button size="icon" aria-label={t('ChatInput.send')} onClick={send} disabled={busy || !canSend} className="shrink-0">
        <SendHorizonal className="size-4" />
      </Button>
      </div>
    </div>
  )
}
