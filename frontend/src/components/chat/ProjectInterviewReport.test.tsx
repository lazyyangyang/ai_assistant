import { act, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import { ProjectInterviewReport, ProjectReportView } from './ProjectInterviewReport'
import { readInterviewReport, type ProjectReportResponse } from '@/lib/interviewApi'

const auth = vi.hoisted(() => ({ identity: { epoch: 1, requestGeneration: 1, phase: 'authenticated' }, listeners: new Set<() => void>() }))
vi.mock('@/lib/authSession', () => ({ authSession: {
  subscribe: (fn: () => void) => { auth.listeners.add(fn); return () => auth.listeners.delete(fn) },
  getSnapshot: () => auth.identity, captureIdentity: () => auth.identity, isCurrent: (i: unknown) => i === auth.identity,
} }))
vi.mock('@/lib/interviewApi', () => ({ readInterviewReport: vi.fn() }))
const response = (score: number | null): ProjectReportResponse => ({ status: 'succeeded', run_id: 'r', error_code: null, invalid_material_ids: [],
  result: { schema_version: 'interview-report-v1', overall_score: score, limitation: '不提供权威技术判分',
    coverage: { questions: 1, answered: 1, assessed: score === null ? 0 : 1, dimensions: score === null ? 0 : 1 },
    dimensions: [{ id: 'ownership', name: '个人职责', score, reason: '回答依据不足' }],
    items: [{ question_id: 'q', answer_id: 'a', turn_number: 1, question: '你做了什么？', answer: '<script>secret</script>',
      dimension: 'ownership', status: score === null ? 'insufficient' : 'assessed', score, reason: '回答评价',
      spans: [{ start: 0, end: 8, quote: '<script>' }] }],
    suggestions: [{ question_id: 'q', evidence_ids: ['e'], advice: '对照资料进行复盘' }],
    evidence: [{ evidence_id: 'e', question_id: 'q', attachment_id: 'f', filename: '资料.md', result_version: 1,
      state: 'submitted', text: '<img src=x onerror=alert(1)>', sources: [{ segment_id: 's', ordinal: 0, page: 2, section: null, start: 0, end: 10 }] }],
  } })
beforeEach(() => {
  vi.resetAllMocks()
  auth.identity = { epoch: 1, requestGeneration: 1, phase: 'authenticated' }
})

it('shows missing scores as unassessed and separates background advice from answer evidence', () => {
  const { container } = render(<ProjectReportView value={{ ...response(null), invalid_material_ids: ['f'] }} />)
  expect(screen.getByText('暂无可评总分')).toBeTruthy()
  expect(screen.queryByText('总分 0/10')).toBeNull()
  expect(screen.getByText('资料背景建议（不参与评分）')).toBeTruthy()
  expect(screen.getByText('回答字符 1–8')).toBeTruthy()
  expect(screen.getByText(/当前版本已失效/)).toBeTruthy()
  expect(screen.getByText('<script>secret</script>')).toBeTruthy()
  expect(container.querySelector('script,img')).toBeNull()
})

it('preserves a valid zero score but does not render scores from failed reports', () => {
  const view = render(<ProjectReportView value={response(0)} />)
  expect(screen.getByText('总分 0/10')).toBeTruthy()
  view.rerender(<ProjectReportView value={{ ...response(0), status: 'failed' }} />)
  expect(screen.queryByText('总分 0/10')).toBeNull()
  expect(screen.getByText(/没有有效分数/)).toBeTruthy()
})

it('discards a late report after the authentication identity changes', async () => {
  let resolve!: (data: ProjectReportResponse) => void
  vi.mocked(readInterviewReport).mockReturnValueOnce(new Promise(done => { resolve = done }))
    .mockResolvedValueOnce({ ...response(null), status: 'not_requested', result: null })
  render(<ProjectInterviewReport sessionId="s" />)
  await waitFor(() => expect(readInterviewReport).toHaveBeenCalledTimes(1))
  act(() => { auth.identity = { epoch: 2, requestGeneration: 2, phase: 'authenticated' }; auth.listeners.forEach(fn => fn()) })
  await screen.findByText('尚未请求报告。')
  await act(async () => resolve(response(8)))
  expect(screen.queryByText('总分 8/10')).toBeNull()
  expect(vi.mocked(readInterviewReport).mock.calls[0][1].aborted).toBe(true)
})
