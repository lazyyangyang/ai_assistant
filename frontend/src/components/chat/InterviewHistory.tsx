import { useEffect, useId, useRef, useState, useSyncExternalStore } from 'react'
import { authSession } from '@/lib/authSession'
import { attachmentApi } from '@/lib/attachmentsApi'
import { useOperationGuard } from '@/hooks/useOperationGuard'
import { listInterviewTurns, readInterviewEvidence, type EvidenceSource, type InterviewEvidence, type InterviewTurn } from '@/lib/interviewApi'

const statuses: Record<string, string> = { retrieving: '正在检索', prepared: '证据已准备，尚未提交',
  submitted: '已登记生成请求，结果待确认', completed: '已完成', failed: '未完成：执行失败',
  cancelled: '未完成：已取消', interrupted: '未完成：执行中断' }
const retrievalLabels: Record<string, string> = { no_evidence: '未找到足够证据，本轮为开放提问。',
  retrieval_skipped_introduction: '自我介绍轮，本轮未检索。', retrieval_skipped_clarification: '澄清轮，本轮未检索。',
  fallback_ordinary_once: '本轮由用户选择普通提问，未使用资料证据。' }

function location(source: EvidenceSource) {
  return source.sources.map(s => [s.page == null ? null : `第 ${s.page} 页`, s.section,
    `第 ${s.ordinal + 1} 段 · 字符 ${s.start + 1}–${s.end}`].filter(Boolean).join(' · ')).join('；')
}

export function InterviewHistory({ sessionId }: { sessionId: string }) {
  const identity = useSyncExternalStore(authSession.subscribe, authSession.getSnapshot)
  if (identity.phase !== 'authenticated') return null
  return <History key={`${identity.epoch}:${identity.requestGeneration}:${sessionId}`} sessionId={sessionId} />
}

function History({ sessionId }: { sessionId: string }) {
  const [items, setItems] = useState<InterviewTurn[]>([])
  const [next, setNext] = useState<number | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(true)
  const [refresh, setRefresh] = useState(0)
  const [offset, setOffset] = useState(0)
  const begin = useOperationGuard()
  useEffect(() => {
    const guard = begin()
    let live = true
    void listInterviewTurns(sessionId, guard.signal, offset).then(page => {
      if (!live || !guard.current()) return
      setItems(old => offset === 0 ? page.items : [...old, ...page.items.filter(item => !old.some(i => i.id === item.id))])
      setNext(page.next_offset); setError('')
    }).catch(err => { if (live && guard.current()) setError(String(err)) })
      .finally(() => { if (live && guard.current()) setBusy(false); guard.release() })
    return () => { live = false; guard.release() }
  }, [sessionId, begin, offset, refresh])
  return <section className="min-w-0 space-y-3" aria-label="资料面试历史">
    <h2>问题与相关资料</h2>
    <button disabled={busy} onClick={() => { setBusy(true); setItems([]); setOffset(0); setRefresh(n => n + 1) }}>刷新历史</button>
    {busy && <p role="status">正在读取历史…</p>}
    {error && <p role="alert">历史读取失败：{error}</p>}
    {!busy && !error && items.length === 0 && <p>暂无面试轮次。查看历史不会重新生成题目。</p>}
    {items.map(item => <TurnCard key={`${refresh}:${item.id}`} sessionId={sessionId} turn={item} />)}
    {next !== null && <button disabled={busy} onClick={() => { setBusy(true); setOffset(next) }}>读取更多轮次</button>}
  </section>
}

function TurnCard({ sessionId, turn }: { sessionId: string; turn: InterviewTurn }) {
  const [open, setOpen] = useState(false)
  const [evidence, setEvidence] = useState<InterviewEvidence | null>(null)
  const [error, setError] = useState('')
  const [retry, setRetry] = useState(0)
  const id = useId()
  const begin = useOperationGuard()
  useEffect(() => {
    if (!open) return
    const guard = begin()
    let live = true
    void readInterviewEvidence(sessionId, turn.id, guard.signal).then(value => {
      if (live && guard.current()) { setEvidence(value); setError('') }
    }).catch(err => { if (live && guard.current()) setError(String(err)) }).finally(guard.release)
    return () => { live = false; guard.release() }
  }, [open, sessionId, turn.id, begin, retry])
  const invalid = evidence?.invalid_material_ids ?? turn.invalid_material_ids
  return <article className="min-w-0 space-y-2 rounded border p-3">
    <h3>第 {turn.turn_number} 轮 · {statuses[evidence?.status ?? turn.status] ?? '状态待确认'}</h3>
    {turn.status === 'completed' && turn.result && <p className="whitespace-pre-wrap break-words">{turn.result.question}</p>}
    {turn.retrieval_state && retrievalLabels[turn.retrieval_state] && <p>{retrievalLabels[turn.retrieval_state]}</p>}
    {['failed', 'cancelled', 'interrupted'].includes(evidence?.status ?? turn.status) &&
      <p>本次尝试未形成有效题目。保留证据供查看，刷新不会重试生成。</p>}
    {invalid.length > 0 && <p role="status">部分资料版本已失效；以下保留当时的证据，新题需新建准备。</p>}
    <ul>{turn.sources.map(s => <li key={s.evidence_id} className="break-words">
      {s.filename} · v{s.result_version} · {location(s)} · {s.cited ? '问题引用' : s.state === 'prepared' ? '仅已准备' : '已登记提交，未被问题引用'}
    </li>)}</ul>
    <button aria-expanded={open} aria-controls={id} onClick={() => setOpen(value => !value)}>{open ? '收起本轮证据' : '展开本轮证据'}</button>
    {open && <div id={id} className="space-y-3">
      {error ? <p role="alert">证据读取失败：{error} <button onClick={() => setRetry(n => n + 1)}>重试读取证据</button></p> : !evidence ? <p role="status">正在读取证据…</p> : <>
        <p>以下为本轮保存的片段，不代表已经阅读整份文件；登记提交也不保证模型理解或采纳。</p>
        {evidence.payload.evidence.length === 0 && <p>本轮没有保存资料片段。</p>}
        {evidence.payload.evidence.map(item => <div key={item.evidence_id} className="min-w-0 space-y-2">
          <p className="break-words">{item.filename} · v{item.result_version} · {location(item)}</p>
          <pre className="max-h-64 overflow-auto whitespace-pre-wrap break-words text-sm">{item.text}</pre>
          <SourceActions source={item} />
        </div>)}
      </>}
    </div>}
  </article>
}

function SourceActions({ source }: { source: EvidenceSource }) {
  const begin = useOperationGuard()
  const [preview, setPreview] = useState('')
  const [cursor, setCursor] = useState<number | null>(0)
  const [busy, setBusy] = useState(false)
  const locked = useRef(false)
  const [error, setError] = useState('')
  async function act(download: boolean) {
    if (locked.current) return
    locked.current = true; setBusy(true)
    const guard = begin()
    try {
      if (download) {
        const blob = await attachmentApi.download(source.attachment_id, guard.signal)
        if (!guard.current()) return
        const url = URL.createObjectURL(blob)
        const link = document.createElement('a')
        link.href = url; link.download = source.filename; link.click()
        setTimeout(() => URL.revokeObjectURL(url), 1000)
      } else {
        const page = await attachmentApi.preview(source.attachment_id, cursor ?? 0, guard.signal)
        if (!guard.current()) return
        if (page.result_version !== source.result_version) throw new Error('当前解析版本已变化，请以本轮证据原文为准。')
        setPreview(page.segments.map(s => s.text).join('\n')); setCursor(page.next_cursor)
      }
      if (guard.current()) setError('')
    } catch (err) { if (guard.current()) setError(String(err)) }
    finally { if (guard.current()) setBusy(false); locked.current = false; guard.release() }
  }
  return <div className="space-y-2">
    <div className="flex flex-wrap gap-3">
      {cursor !== null && <button disabled={busy} onClick={() => void act(false)}>{preview ? '预览下一页' : '单独预览完整文本'}</button>}
      <button disabled={busy} onClick={() => void act(true)}>下载原件</button>
    </div>
    {error && <p role="alert">{error}</p>}
    {preview && <pre className="max-h-64 overflow-auto whitespace-pre-wrap break-words text-sm">{preview}</pre>}
  </div>
}
