import { useEffect, useRef, useState, useSyncExternalStore } from 'react'
import { authSession } from '@/lib/authSession'
import { cancelChatRun, observeChatRun, type ChatRun } from '@/lib/chatRuns'
import { findInterviewRun, readInterviewExecution, submitInterviewRun,
  type InterviewExecution, type InterviewSnapshot, type ProjectRunRequest } from '@/lib/interviewApi'
import { InterviewHistory } from './InterviewHistory'
import { ProjectInterviewReport } from './ProjectInterviewReport'

const active = (run: ChatRun | null | undefined) => Boolean(run && ['queued', 'running'].includes(run.status))
const stages: Record<string, string> = { validating: '校验资料', retrieving: '检索资料', evidence_ready: '证据已准备', generating: '生成问题', feedback: '评价实际回答', feedback_context: '生成资料背景建议' }
const labels: Record<string, string> = { queued: '等待执行', succeeded: '问题已完成', failed: '本轮失败', cancelled: '本轮已取消', interrupted: '本轮已中断' }
function load(key: string): ProjectRunRequest | null {
  try {
    const value = JSON.parse(sessionStorage.getItem(key) ?? 'null') as ProjectRunRequest | null
    return value && typeof value.client_request_id === 'string' && typeof value.snapshot_id === 'string' ? value : null
  } catch { return null }
}

export function InterviewRunPanel({ snapshot }: { snapshot: InterviewSnapshot }) {
  const identity = useSyncExternalStore(authSession.subscribe, authSession.getSnapshot)
  if (identity.phase !== 'authenticated') return null
  return <Panel key={`${identity.epoch}:${identity.requestGeneration}:${snapshot.id}`} snapshot={snapshot} />
}

function Panel({ snapshot }: { snapshot: InterviewSnapshot }) {
  const [identity] = useState(() => authSession.captureIdentity())
  const [storageKey] = useState(() => `interview-pending:${identity.sessionId}:${snapshot.id}`)
  const [pending, setPending] = useState(() => load(storageKey))
  const pendingRef = useRef(pending)
  const [state, setState] = useState<InterviewExecution | null>(null)
  const [error, setError] = useState('')
  const [warning, setWarning] = useState('')
  const [reading, setReading] = useState(true)
  const [sending, setSending] = useState(false)
  const lock = useRef(false)
  const [refresh, setRefresh] = useState(0)
  const [project, setProject] = useState('')
  const [files, setFiles] = useState<string[]>([])
  const [content, setContent] = useState('')
  const restored = useRef(false)
  const controller = useRef<AbortController | null>(null)

  function remember(value: ProjectRunRequest | null) {
    pendingRef.current = value; setPending(value)
    try {
      if (value) sessionStorage.setItem(storageKey, JSON.stringify(value))
      else sessionStorage.removeItem(storageKey)
    } catch { setWarning('浏览器存储不可用，请留在本页核对提交结果；刷新后需先恢复历史，不能重新发送回答。') }
  }

  useEffect(() => {
    const abort = new AbortController()
    controller.current = abort
    const current = () => !abort.signal.aborted && authSession.isCurrent(identity)
    const unsubscribe = authSession.subscribe(() => {
      if (!authSession.isCurrent(identity)) {
        abort.abort()
        const next = authSession.captureIdentity()
        if (next.sessionId !== identity.sessionId || next.epoch !== identity.epoch) {
          try { sessionStorage.removeItem(storageKey) } catch { /* memory only */ }
        }
      }
    })
    void (async () => {
      try {
        const saved = pendingRef.current
        if (saved) {
          const found = await findInterviewRun(snapshot.session_id, saved.client_request_id, abort.signal)
          if (!current()) return
          if (found) {
            pendingRef.current = null; setPending(null)
            try { sessionStorage.removeItem(storageKey) } catch { /* memory only */ }
            setContent('')
          }
        }
        const value = await readInterviewExecution(snapshot.session_id, abort.signal)
        if (!current()) return
        setState(value); setError(''); setReading(false)
        if (!restored.current) {
          setProject(value.project ?? ''); setFiles(value.project_attachment_ids); restored.current = true
        }
        if (active(value.latest_run)) {
          await observeChatRun(value.latest_run!.id, abort.signal, run => {
            if (current()) setState(old => old ? { ...old, latest_run: run } : old)
          })
          if (current()) { setReading(true); setRefresh(n => n + 1) }
        }
      } catch (err) { if (current()) { setError(String(err)); setReading(false) } }
    })()
    return () => { unsubscribe(); abort.abort() }
  }, [snapshot.session_id, storageKey, identity, refresh])

  async function send(retry = false, fallback = false, report = false) {
    const signal = controller.current?.signal
    const reporting = pendingRef.current?.action === 'report' || report || (retry && state?.action === 'report')
    if (!state || !signal || lock.current || !(reporting ? state.report_enabled : state.enabled) || active(state.latest_run) || reading) return
    lock.current = true; setSending(true)
    const current = () => !signal.aborted && authSession.isCurrent(identity)
    const body: ProjectRunRequest = pendingRef.current ?? {
      client_request_id: crypto.randomUUID(), snapshot_id: snapshot.id,
      ...(reporting ? { action: 'report' as const } : {}),
      ...(retry ? { retry_of_run_id: state.latest_run!.id, retrieval_fallback: fallback ? 'ordinary_once' as const : 'none' as const }
        : reporting ? { content, previous_question_id: state.last_question_id ?? null }
        : { content: state.latest_run ? content : '', previous_question_id: state.latest_run?.assistant_message_id ?? null,
          project: project.trim() || null, project_attachment_ids: files }),
    }
    remember(body)
    try {
      // Explicit recovery checks first, then replays exactly the same ID and body.
      const found = await findInterviewRun(snapshot.session_id, body.client_request_id, signal)
      if (!current()) return
      if (!found) await submitInterviewRun(snapshot.session_id, body, signal)
      if (!current()) return
      remember(null); setContent(''); setError(''); setReading(true); setRefresh(n => n + 1)
    } catch (err) { if (current()) setError(String(err)) }
    finally { lock.current = false; if (current()) setSending(false) }
  }

  async function stop() {
    const run = state?.latest_run
    if (!run || lock.current) return
    lock.current = true; setSending(true)
    const signal = controller.current?.signal
    try {
      const result = await cancelChatRun(run.id)
      if (!signal?.aborted && authSession.isCurrent(identity)) {
        setState(old => old ? { ...old, latest_run: result } : old)
        setReading(true); setRefresh(n => n + 1)
      }
    } catch (err) { if (!signal?.aborted && authSession.isCurrent(identity)) setError(String(err)) }
    finally { lock.current = false; if (!signal?.aborted && authSession.isCurrent(identity)) setSending(false) }
  }
  async function discardPending() {
    const body = pendingRef.current
    const signal = controller.current?.signal
    if (!body || !signal || lock.current) return
    lock.current = true; setSending(true)
    const current = () => !signal.aborted && authSession.isCurrent(identity)
    try {
      const found = await findInterviewRun(snapshot.session_id, body.client_request_id, signal)
      if (!current()) return
      // A late original commit is still protected by the server's question cursor
      // and latest-attempt checks. This action never submits a replacement request.
      remember(null)
      setContent(!found && body.previous_question_id === state?.latest_run?.assistant_message_id ? body.content ?? '' : '')
      setError(''); setReading(true); setRefresh(n => n + 1)
    } catch (err) { if (current()) setError(String(err)) }
    finally { lock.current = false; if (current()) setSending(false) }
  }
  const run = state?.latest_run
  const locked = reading || sending || Boolean(pending) || active(run) || !state?.enabled
  return <section className="min-w-0 space-y-3" aria-label="资料面试任务">
    <p role="status">{reading ? '正在恢复面试状态…' : state?.reason}</p>
    {warning && <p role="status">{warning}</p>}
    {error && <p role="alert">{error}</p>}
    <button disabled={sending} onClick={() => { setReading(true); setRefresh(n => n + 1) }}>恢复观察</button>
    {pending && <div><p>上次提交结果待核对，输入已锁定；不会自动重发回答。</p>
      <button disabled={sending || reading || active(run) || !(pending.action === 'report' ? state?.report_enabled : state?.enabled)} onClick={() => void send()}>核对并重试原请求</button>
      <button disabled={sending || reading} onClick={() => void discardPending()}>核对后放弃本次提交</button></div>}
    {run && <p role="status">{run.cancel_requested && active(run) ? '正在确认停止' : run.status === 'running' ? stages[run.phase] ?? '正在执行' : state?.action === 'report' && run.status === 'succeeded' ? '报告已完成' : labels[run.status] ?? '状态待确认'}</p>}
    {run?.status === 'succeeded' && <p className="whitespace-pre-wrap break-words">{run.result_text}</p>}
    {active(run) && <button disabled={sending || run?.cancel_requested} onClick={() => void stop()}>停止本轮</button>}
    {state?.action !== 'report' && (!run || run.status === 'succeeded') && <>
      <label className="block">当前项目<input className="block w-full rounded border p-2" maxLength={200}
        disabled={locked} value={project} onChange={e => setProject(e.target.value)} /></label>
      <fieldset disabled={locked}><legend>本项目对应的资料（不明确时将先澄清）</legend>
        {snapshot.payload.materials.map(file => <label key={file.attachment_id} className="block break-words">
          <input type="checkbox" checked={files.includes(file.attachment_id)} onChange={e => setFiles(old =>
            e.target.checked ? [...old, file.attachment_id] : old.filter(id => id !== file.attachment_id))} />{file.filename}
        </label>)}
      </fieldset>
      {run && <label className="block">本题回答<textarea className="block min-h-32 w-full rounded border p-2"
        maxLength={50000} value={content} disabled={locked} onChange={e => setContent(e.target.value)} /></label>}
      <button disabled={locked || Boolean(run && !content.trim())} onClick={() => void send()}>{run ? '提交回答并继续' : '开始资料面试'}</button>
    </>}
    {run && ['failed', 'cancelled', 'interrupted'].includes(run.status) && <div className="space-y-2">
      <p>本轮未形成有效题目；重试复用原回答。剩余尝试次数：{state?.attempts_remaining ?? 0}。</p>
      <button disabled={locked || !state?.can_retry} onClick={() => void send(true)}>{state?.action === 'report' ? '重试报告' : '重试本轮'}</button>
      {state?.can_fallback && <button disabled={locked} onClick={() => void send(true, true)}>仅本轮使用普通提问</button>}
    </div>}
    {state?.action !== 'report' && <div>
      <p>生成报告后本次问答将锁定；报告失败可重试，成功后结束会话。</p>
      <button disabled={!state?.report_enabled || reading || sending || Boolean(pending) || active(run)} onClick={() => void send(false, false, true)}>
        {content.trim() ? '提交当前回答并生成报告' : '结束并生成报告（未回答题保留空分）'}</button>
    </div>}
    <p>切换页面只断开观察，点击停止才会取消任务。</p>
    {state?.action === 'report' && <ProjectInterviewReport key={`report:${run?.id}:${run?.status}`} sessionId={snapshot.session_id} />}
    <InterviewHistory key={`history:${run?.id}:${run?.status}`} sessionId={snapshot.session_id} />
  </section>
}
