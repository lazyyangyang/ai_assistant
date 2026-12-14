import { useAttachments } from '@/hooks/useAttachments'

export function InterviewUploads({ disabled }: { disabled: boolean }) {
  const upload = useAttachments('interview')
  const phases: Record<string, string> = { hashing: '校验中', uploading: '上传中', paused: '已暂停',
    submitted: '已提交，等待解析', failed: '上传失败', canceling: '取消中' }
  return <div className="space-y-2" aria-label="上传项目资料">
    <label>上传项目资料<input type="file" accept=".txt,.md,.pdf,.docx" multiple
      disabled={disabled || !upload.capabilities?.enabled}
      onChange={e => { for (const file of Array.from(e.target.files ?? [])) void upload.start(file); e.target.value = '' }} /></label>
    {!upload.capabilities?.enabled && <p>资料上传暂不可用，请检查功能开关。</p>}
    {upload.loadError && <p role="alert">{upload.loadError}</p>}
    {upload.items.map(item => <div key={item.key}>
      <p>{item.file.name}：{phases[item.phase]} {item.upload && `${item.upload.confirmed_bytes}/${item.file.size} 字节`}</p>
      {item.error && <p role="alert">{item.error}</p>}
      {['hashing', 'uploading'].includes(item.phase) && <button onClick={() => upload.pause(item.key)}>暂停 {item.file.name}</button>}
      {['paused', 'failed'].includes(item.phase) && <button disabled={disabled} onClick={() => void upload.resume(item)}>继续 {item.file.name}</button>}
      {item.phase !== 'submitted' && <button onClick={() => void upload.cancel(item)}>取消上传 {item.file.name}</button>}
    </div>)}
    {upload.recoverable.map(item => <label key={item.upload_id}>续传 {item.filename}（重新选择原文件）
      <input type="file" disabled={disabled} onChange={e => { const file = e.target.files?.[0]; if (file) void upload.start(file, item); e.target.value = '' }} />
    </label>)}
    <p>上传后在下方清单选择资料；不支持扫描件 OCR 和旧 DOC。</p>
  </div>
}
