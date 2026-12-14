import { useEffect, useState, useSyncExternalStore } from 'react'
import { authSession } from '@/lib/authSession'
import { useOperationGuard } from '@/hooks/useOperationGuard'
import { readInterviewReport, type ProjectReportResponse } from '@/lib/interviewApi'

export function ProjectInterviewReport({ sessionId }: { sessionId: string }) {
  const identity = useSyncExternalStore(authSession.subscribe, authSession.getSnapshot)
  if (identity.phase !== 'authenticated') return null
  return <ReportLoader key={`${identity.epoch}:${identity.requestGeneration}:${sessionId}`} sessionId={sessionId} />
}

function ReportLoader({ sessionId }: { sessionId: string }) {
  const begin = useOperationGuard()
  const [value, setValue] = useState<ProjectReportResponse | null>(null)
  const [error, setError] = useState('')
  const [refresh, setRefresh] = useState(0)
  useEffect(() => {
    const guard = begin()
    let live = true
    void readInterviewReport(sessionId, guard.signal).then(data => {
      if (live && guard.current()) { setValue(data); setError('') }
    }).catch(err => { if (live && guard.current()) setError(String(err)) }).finally(guard.release)
    return () => { live = false; guard.release() }
  }, [sessionId, begin, refresh])
  return <section aria-label="资料面试报告" className="min-w-0 space-y-3">
    <button onClick={() => setRefresh(n => n + 1)}>刷新报告</button>
    {error ? <p role="alert">报告读取失败：{error}</p> : value ? <ProjectReportView value={value} /> : <p role="status">正在读取报告…</p>}
  </section>
}

const labels: Record<string, string> = { unanswered: '未回答', not_assessed: '未考察', insufficient: '回答依据不足', assessed: '已评价' }
export function ProjectReportView({ value }: { value: ProjectReportResponse }) {
  const report = value.result
  if (value.status !== 'succeeded' || !report) return <p role="status">{
    ['queued', 'running'].includes(value.status) ? '报告正在生成，可恢复观察或停止任务。'
      : value.status === 'not_requested' ? '尚未请求报告。'
        : value.status === 'unavailable' ? '报告服务尚未开放。' : '报告未完成；没有有效分数，请返回面试重试报告。'}</p>
  return <div className="min-w-0 space-y-4">
    <h2>逐题评价与复盘</h2>
    <p>{report.overall_score === null ? '暂无可评总分' : `总分 ${report.overall_score}/10`}</p>
    <p>有效题目 {report.coverage.questions}；已回答 {report.coverage.answered}；可评分 {report.coverage.assessed}；已覆盖维度 {report.coverage.dimensions}/{report.dimensions.length}。</p>
    <p>总分只按已有评分的维度等权汇总；未考察和依据不足不计零分。</p>
    <p>{report.limitation}</p>
    {value.invalid_material_ids.length > 0 && <p role="status">部分资料当前版本已失效；本报告保留生成时的历史依据。</p>}
    <ul>{report.dimensions.map(d => <li key={d.id}>{d.name}：{d.score === null ? d.reason ?? '未考察' : `${d.score}/10`}</li>)}</ul>
    <h3>回答评价（评分依据）</h3>
    {report.items.map(item => <article key={item.question_id} className="min-w-0 space-y-2 rounded border p-3">
      <h4>第 {item.turn_number} 题 · {labels[item.status] ?? '状态待确认'}</h4>
      <p className="whitespace-pre-wrap break-words">{item.question}</p>
      <p>{item.score === null ? '不计分' : `${item.score}/10`} · {item.reason}</p>
      {item.answer !== null && <details><summary>查看本题完整回答</summary>
        <pre className="max-h-64 overflow-auto whitespace-pre-wrap break-words text-sm">{item.answer}</pre></details>}
      {item.spans.map((span, index) => <blockquote key={index} className="break-words border-l-2 pl-3">
        <p>回答字符 {span.start + 1}–{span.end}</p><p className="whitespace-pre-wrap">{span.quote}</p>
      </blockquote>)}
    </article>)}
    <h3>资料背景建议（不参与评分）</h3>
    {!report.suggestions.length && <p>本报告没有资料背景建议；缺少资料不会扣分。</p>}
    {report.suggestions.map((suggestion, index) => <article key={index} className="min-w-0 space-y-2 rounded border p-3">
      <p className="whitespace-pre-wrap break-words">{suggestion.advice}</p>
      {suggestion.evidence_ids.map(id => {
        const evidence = report.evidence.find(e => e.evidence_id === id)
        return evidence && <details key={id}><summary className="break-words">{evidence.filename} · v{evidence.result_version}</summary>
          <p>{evidence.sources.map(s => [s.page == null ? null : `第 ${s.page} 页`, s.section,
            `第 ${s.ordinal + 1} 段 · 字符 ${s.start + 1}–${s.end}`].filter(Boolean).join(' · ')).join('；')}</p>
          <pre className="max-h-64 overflow-auto whitespace-pre-wrap break-words text-sm">{evidence.text}</pre>
        </details>
      })}
    </article>)}
  </div>
}
