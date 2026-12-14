import { useEffect, useRef, useState, useSyncExternalStore } from 'react'
import { authSession } from '@/lib/authSession'
import { attachmentApi } from '@/lib/attachmentsApi'
import { rememberChatSession, rememberedChatSession } from '@/lib/chatRuns'
import { getInterviewCapabilities, listInterviewMaterials, prepareInterview, readInterviewSnapshot, findInterviewPreparation, buildInterviewIndex,
  type InterviewMaterial, type InterviewPreparationRequest, type InterviewSnapshot } from '@/lib/interviewApi'
import { draftKey, loadInterviewDraft, saveInterviewDraft } from '@/lib/interviewDraft'
import { InterviewUploads } from './InterviewUploads'
import { InterviewRunPanel } from './InterviewRunPanel'

interface Props {
  resume: { id: string; version: number; title: string } | undefined
  jd: Record<string, unknown> | null
  onResumeRestore?: (id: string) => void
}
const parseLabels: Record<string, string> = { ready: '文本已就绪', partial: '仅提取部分内容',
  pending: '等待解析', queued: '等待解析', processing: '解析中', failed: '解析失败',
  needs_ocr: '需要文字识别（暂不支持）', unsupported: '不支持此格式' }
const indexLabels: Record<string, string> = { not_built: '索引未建立', queued: '等待建立索引', building: '正在建立索引',
  ready: '索引已就绪', failed: '索引建立失败', stale: '索引版本已失效' }
export function InterviewPreparation(props: Props) {
  const { epoch, requestGeneration, phase } = useSyncExternalStore(authSession.subscribe, authSession.getSnapshot)
  if (phase !== 'authenticated') return <p role="status">正在确认登录状态…</p>
  return <Preparation key={`${epoch}:${requestGeneration}`} {...props} />
}

function Preparation({ resume, jd: currentJd, onResumeRestore }: Props) {
  const [storageKey] = useState(() => draftKey(authSession.captureIdentity().sessionId))
  const [draft] = useState(() => loadInterviewDraft(storageKey))
  const recoveryRequest = useRef(draft?.pending ?? null)
  const [items, setItems] = useState<InterviewMaterial[]>([])
  const [selected, setSelected] = useState<Record<string, number>>(draft?.selected ?? {})
  const [accepted, setAccepted] = useState<Record<string, number>>(draft?.accepted ?? {})
  const [previews, setPreviews] = useState<Record<string, { version: number; text: string; next: number | null }>>({})
  const [useJd, setUseJd] = useState(Boolean(draft?.jd))
  const [jd] = useState(draft?.jd ?? currentJd)
  const [pending, setPending] = useState<InterviewPreparationRequest | null>(draft?.pending ?? null)
  const [finding, setFinding] = useState(Boolean(draft?.pending))
  const [snapshot, setSnapshot] = useState<InterviewSnapshot | null>(null)
  const [enabled, setEnabled] = useState(false)
  const [reason, setReason] = useState('正在查询准备状态…')
  const [error, setError] = useState('')
  const [storageWarning, setStorageWarning] = useState('')
  const [busy, setBusy] = useState(false)
  const [refresh, setRefresh] = useState(0)
  const controller = useRef<AbortController | null>(null)
  const identity = useRef(authSession.captureIdentity())
  const request = useRef<InterviewPreparationRequest | null>(null)
  const current = () => authSession.isCurrent(identity.current) && !controller.current?.signal.aborted
  useEffect(() => { if (draft?.resumeId) onResumeRestore?.(draft.resumeId) }, [draft, onResumeRestore])
  useEffect(() => {
    if (authSession.isCurrent(identity.current)) saveInterviewDraft(storageKey, snapshot ? null : {
      schema: 1, resumeId: resume?.id ?? draft?.resumeId ?? null, selected,
      accepted: Object.fromEntries(Object.entries(accepted).filter(([, version]) => version > 0)),
      jd: useJd ? jd : null, pending,
    })
  }, [storageKey, snapshot, resume?.id, draft, selected, accepted, useJd, jd, pending])

  useEffect(() => {
    const abort = new AbortController()
    controller.current = abort
    const identityAtStart = identity.current
    const unsubscribe = authSession.subscribe(() => { if (!authSession.isCurrent(identityAtStart)) {
      abort.abort()
      const next = authSession.captureIdentity()
      if (next.epoch !== identityAtStart.epoch || next.sessionId !== identityAtStart.sessionId) saveInterviewDraft(storageKey, null)
    } })
    let timer: ReturnType<typeof setTimeout> | undefined
    async function pollMaterials() {
      try {
        let offset: number | null = 0
        const all: InterviewMaterial[] = []
        while (offset !== null && !abort.signal.aborted) {
          const page = await listInterviewMaterials(abort.signal, offset)
          all.push(...page.items); offset = page.next_offset
        }
        if (!abort.signal.aborted) {
          setItems(all)
          setAccepted(old => Object.fromEntries(Object.entries(old).filter(([id, version]) =>
            all.some(item => item.id === id && item.result_version === version && item.parse_status === 'partial'))))
          setPreviews(old => Object.fromEntries(Object.entries(old).filter(([id, preview]) =>
            all.some(item => item.id === id && item.result_version === preview.version && item.can_prepare))))
        }
      } catch (err) { if (!abort.signal.aborted) setError(String(err)) }
      finally { if (!abort.signal.aborted) timer = setTimeout(() => void pollMaterials(), 3000) }
    }
    void (async () => {
      try {
        const caps = await getInterviewCapabilities(abort.signal)
        if (abort.signal.aborted) return
        setEnabled(Boolean(caps.preparation_enabled)); setReason(caps.reason)
        const saved = rememberedChatSession('interview-project')
        if (saved) {
          const restored = await readInterviewSnapshot(saved, abort.signal)
          if (!abort.signal.aborted) setSnapshot(restored)
        } else if (recoveryRequest.current) {
          const restored = await findInterviewPreparation(recoveryRequest.current.client_request_id, abort.signal)
          if (!abort.signal.aborted) {
            if (restored) { setSnapshot(restored); setPending(null); recoveryRequest.current = null; rememberChatSession('interview-project', restored.session_id) }
            setFinding(false)
          }
        }
        if (!caps.preparation_enabled) return
        await pollMaterials()
      } catch (err) { if (!abort.signal.aborted) setError(String(err)) }
    })()
    return () => { unsubscribe(); abort.abort(); clearTimeout(timer) }
  }, [refresh, draft, storageKey])

  async function preview(item: InterviewMaterial, cursor = 0) {
    if (!controller.current) return
    const signal = controller.current.signal
    try {
      const data = await attachmentApi.preview(item.id, cursor, signal)
      if (data.result_version !== item.result_version) throw new Error('资料版本已改变，请刷新后重新预览')
      if (current() && !signal.aborted) setPreviews(old => ({ ...old, [item.id]: { version: data.result_version,
        text: data.segments.map(s => s.text).join('\n'), next: data.next_cursor } }))
    } catch (err) { if (current() && !signal.aborted) setError(String(err)) }
  }
  async function retryParse(item: InterviewMaterial) {
    if (!controller.current) return
    const signal = controller.current.signal
    try { await attachmentApi.retryParse(item.id, signal) }
    catch (err) { if (current() && !signal.aborted) setError(String(err)) }
  }
  async function buildIndex(item: InterviewMaterial) {
    if (!controller.current) return
    const signal = controller.current.signal
    try { await buildInterviewIndex(item.id, item.result_version, signal, accepted[item.id]) }
    catch (err) { if (current() && !signal.aborted) setError(String(err)) }
  }
  const valid = Boolean(resume) && Object.keys(selected).length > 0 && Object.keys(selected).length <= 5
    && Object.entries(selected).every(([id, version]) => {
      const item = items.find(i => i.id === id)
      return item?.can_prepare && item.result_version === version
        && (item.parse_status !== 'partial' || accepted[id] === version)
    })
  async function confirm() {
    if ((!pending && (!valid || !resume)) || !controller.current || busy || finding) return
    const signal = controller.current.signal
    const body: InterviewPreparationRequest = pending ?? { client_request_id: '', mode: 'project', resume_id: resume!.id,
      resume_version: resume!.version, jd_context: useJd ? jd : null,
      materials: Object.entries(selected).map(([attachment_id, result_version]) => ({ attachment_id, result_version,
        accepted_partial_version: accepted[attachment_id] || null })) }
    const previous = request.current
    // Preserve the request ID when a committed response is lost; changed inputs use a new ID.
    if (pending) request.current = pending
    else if (!previous || JSON.stringify({ ...previous, client_request_id: '' }) !== JSON.stringify(body)) {
      request.current = { ...body, client_request_id: crypto.randomUUID() }
    }
    setPending(request.current)
    if (!saveInterviewDraft(storageKey, { schema: 1, resumeId: request.current!.resume_id, selected,
      accepted: Object.fromEntries(Object.entries(accepted).filter(([, version]) => version > 0)),
      jd: request.current!.jd_context, pending: request.current })) setStorageWarning('浏览器存储不可用；刷新后无法恢复本次确认，请留在本页重试。')
    setBusy(true)
    try {
      const result = await prepareInterview(request.current!, signal)
      if (current() && !signal.aborted) { rememberChatSession('interview-project', result.session_id); setSnapshot(result); setPending(null); setError(''); saveInterviewDraft(storageKey, null) }
    } catch (err) { if (current() && !signal.aborted) setError(String(err)) }
    finally { if (current() && !signal.aborted) setBusy(false) }
  }
  return <section className="space-y-3 rounded-xl border p-4" aria-label="项目资料面试准备">
    <p role="status">{reason}</p>
    {storageWarning && <p role="status">{storageWarning}</p>}
    {error && <p role="alert">{error} <button disabled={busy} onClick={() => setRefresh(n => n + 1)}>重试读取</button>
      <button disabled={busy} onClick={() => { rememberChatSession('interview-project', null); recoveryRequest.current = null;
        setFinding(false); setPending(null); request.current = null; setSnapshot(null); setRefresh(n => n + 1) }}>放弃本页恢复</button></p>}
    {snapshot ? <>
      <h2>已确认的资料清单</h2>
      <p>{snapshot.payload.resume.title} · v{snapshot.payload.resume.version}</p>
      <p>{snapshot.payload.jd_context ? '已保存本次 JD' : '按简历进行项目面试（未选择 JD）'}</p>
      <ul>{snapshot.payload.materials.map(m => <li key={m.attachment_id}>{m.filename} · v{m.result_version}</li>)}</ul>
      <p>{snapshot.state === 'invalidated' ? '资料版本已失效，请新建准备。' : '资料清单已保存；开始前将校验索引及任务服务。'}</p>
      <InterviewRunPanel snapshot={snapshot} />
      <button onClick={() => { rememberChatSession('interview-project', null); setSnapshot(null); request.current = null; setPending(null); setSelected({}); setAccepted({}); setPreviews({}) }}>新建准备</button>
    </> : <>
      <p>确认简历：{resume ? `${resume.title} · v${resume.version}` : '请先选择简历'}</p>
      {pending && <p>上次确认结果待核对，将重试原清单。放弃后编辑不会删除已经保存的快照。
        <button disabled={busy || finding} onClick={() => { setPending(null); recoveryRequest.current = null; request.current = null }}>放弃此次确认并编辑</button></p>}
      <label><input type="checkbox" checked={useJd} disabled={!jd || busy || Boolean(pending)} onChange={e => setUseJd(e.target.checked)} />使用当前 JD</label>
      {useJd && jd ? <div>
        <p>{typeof jd.summary === 'string' ? jd.summary : '已选择当前 JD'}</p>
        {([['skills', '技能'], ['responsibilities', '职责'], ['hard_requirements', '硬性要求']] as const).map(([key, label]) =>
          Array.isArray(jd[key]) && <p key={key}>{label}：{(jd[key] as unknown[]).filter(v => typeof v === 'string').join('；')}</p>)}
      </div> : <p>按简历进行项目面试（未选择 JD）</p>}
      <p>选择本人已上传的项目资料（最多 5 份）。确认只保存清单，不会生成题目。</p>
      {enabled && <InterviewUploads disabled={busy || Boolean(pending)} />}
      <button disabled={busy} onClick={() => setRefresh(n => n + 1)}>刷新资料</button>
      {enabled && items.length === 0 && <p>暂无资料，请上传 TXT、MD、文字 PDF 或 DOCX。</p>}
      {items.map(item => <div key={item.id} className="rounded border p-2">
        <label><input type="checkbox" disabled={!item.can_prepare || busy || Boolean(pending)} checked={selected[item.id] !== undefined}
          onChange={e => { const checked = e.target.checked; setSelected(old => { const next = { ...old }; if (checked) next[item.id] = item.result_version; else delete next[item.id]; return next }) }} />
          {item.filename} · v{item.result_version} · {parseLabels[item.parse_status] ?? '状态待确认'} · {indexLabels[item.index_status] ?? '索引状态待确认'}</label>
        {item.index_error && <p>索引错误：{item.index_error}</p>}
        {item.can_build_index && ['not_built', 'failed', 'stale'].includes(item.index_status) &&
          <button disabled={busy || (item.parse_status === 'partial' && accepted[item.id] !== item.result_version)}
            onClick={() => void buildIndex(item)}>建立或重试索引 {item.filename}</button>}
        {selected[item.id] !== undefined && selected[item.id] !== item.result_version && <p role="alert">资料版本已变化，请取消勾选后重新选择并预览。</p>}
        <p>{item.warnings.join('；')}</p>
        {typeof item.coverage.characters === 'number' && <p>已提取 {item.coverage.characters} 个字符</p>}
        {typeof item.coverage.pages === 'number' && <p>共 {item.coverage.pages} 页，已检查 {typeof item.coverage.inspected_pages === 'number' ? item.coverage.inspected_pages : 0} 页</p>}
        {item.can_prepare && <button onClick={() => void preview(item)}>预览 {item.filename}</button>}
        {item.parse_status === 'failed' && <button disabled={busy} onClick={() => void retryParse(item)}>重试解析 {item.filename}</button>}
        {previews[item.id] && <pre className="max-h-48 overflow-auto whitespace-pre-wrap">{previews[item.id].text}</pre>}
        {previews[item.id]?.next != null && <button onClick={() => void preview(item, previews[item.id].next!)}>下一页 {item.filename}</button>}
        {item.parse_status === 'partial' && <label><input type="checkbox" checked={accepted[item.id] === item.result_version}
          disabled={busy || Boolean(pending) || previews[item.id]?.version !== item.result_version}
          onChange={e => setAccepted(old => ({ ...old, [item.id]: e.target.checked ? item.result_version : 0 }))} />接受此版本的部分解析结果</label>}
      </div>)}
      <button disabled={!enabled || (!valid && !pending) || busy || finding} onClick={() => void confirm()}>{busy ? '正在保存…' : '确认并保存资料快照'}</button>
    </>}
  </section>
}
