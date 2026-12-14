import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import { InterviewRunPanel } from './InterviewRunPanel'
import { findInterviewRun, readInterviewExecution, submitInterviewRun, type InterviewExecution, type InterviewSnapshot } from '@/lib/interviewApi'
import { cancelChatRun, observeChatRun, type ChatRun } from '@/lib/chatRuns'

const auth = vi.hoisted(() => ({ identity: { epoch: 1, requestGeneration: 1, phase: 'authenticated', sessionId: 'auth1' },
  listeners: new Set<() => void>() }))
vi.mock('@/lib/authSession', () => ({ authSession: {
  subscribe: (fn: () => void) => { auth.listeners.add(fn); return () => auth.listeners.delete(fn) },
  getSnapshot: () => auth.identity, captureIdentity: () => auth.identity,
  isCurrent: (i: unknown) => i === auth.identity,
} }))
vi.mock('@/lib/interviewApi', () => ({ findInterviewRun: vi.fn(), readInterviewExecution: vi.fn(), submitInterviewRun: vi.fn() }))
vi.mock('@/lib/chatRuns', () => ({ observeChatRun: vi.fn(), cancelChatRun: vi.fn() }))
vi.mock('./InterviewHistory', () => ({ InterviewHistory: () => <div>证据历史</div> }))
vi.mock('./ProjectInterviewReport', () => ({ ProjectInterviewReport: () => <div>报告视图</div> }))
const snapshot: InterviewSnapshot = { id: 'snap', session_id: 's', state: 'awaiting_index', can_start: false, invalid_material_ids: [],
  payload: { resume: { id: 'r', title: 'resume', version: 1, content: 'full', sha256: 'hash' }, jd_context: null,
    materials: [{ attachment_id: 'a', filename: '订单.md', result_version: 1 }] } }
const run: ChatRun = { id: 'run', session_id: 's', status: 'queued', phase: 'validating', result_text: '', structured_json: null,
  error_code: null, cancel_requested: false, assistant_message_id: 'question' }
const empty: InterviewExecution = { enabled: true, reason: '可以开始', latest_run: null, can_retry: false, can_fallback: false,
  attempts_remaining: 0, project: null, project_attachment_ids: [] }
beforeEach(() => {
  vi.resetAllMocks(); sessionStorage.clear()
  auth.identity = { epoch: 1, requestGeneration: 1, phase: 'authenticated', sessionId: 'auth1' }
  vi.mocked(findInterviewRun).mockResolvedValue(null)
  vi.mocked(readInterviewExecution).mockResolvedValue(empty)
  vi.mocked(submitInterviewRun).mockResolvedValue(run)
  vi.mocked(observeChatRun).mockImplementation((_, signal) => new Promise((_, reject) => {
    signal.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')), { once: true })
  }))
})

it('keeps the start disabled when the release gate is closed', async () => {
  vi.mocked(readInterviewExecution).mockResolvedValue({ ...empty, enabled: false, reason: '尚未开放' })
  render(<InterviewRunPanel snapshot={snapshot} />)
  await screen.findByText('尚未开放')
  expect((screen.getByRole('button', { name: '开始资料面试' }) as HTMLButtonElement).disabled).toBe(true)
  expect(submitInterviewRun).not.toHaveBeenCalled()
})

it('double clicking submits only once and freezes the previous question with its answer', async () => {
  const completed = { ...run, status: 'succeeded', result_text: '你负责什么？' }
  vi.mocked(readInterviewExecution).mockResolvedValue({ ...empty, latest_run: completed })
  render(<InterviewRunPanel snapshot={snapshot} />)
  await screen.findByText('你负责什么？')
  fireEvent.change(screen.getByRole('textbox', { name: '本题回答' }), { target: { value: '我负责订单缓存。' } })
  fireEvent.change(screen.getByRole('textbox', { name: '当前项目' }), { target: { value: '订单' } })
  fireEvent.click(screen.getByRole('checkbox', { name: '订单.md' }))
  vi.mocked(readInterviewExecution).mockResolvedValue({ ...empty, latest_run: run })
  const button = screen.getByRole('button', { name: '提交回答并继续' })
  fireEvent.click(button); fireEvent.click(button)
  await waitFor(() => expect(submitInterviewRun).toHaveBeenCalledTimes(1))
  expect(vi.mocked(submitInterviewRun).mock.calls[0][1]).toMatchObject({ snapshot_id: 'snap',
    content: '我负责订单缓存。', previous_question_id: 'question', project: '订单', project_attachment_ids: ['a'] })
})

it('lost responses retry the original request only after explicit action', async () => {
  vi.mocked(submitInterviewRun).mockRejectedValueOnce(new Error('response lost')).mockResolvedValueOnce(run)
  render(<InterviewRunPanel snapshot={snapshot} />)
  await screen.findByText('可以开始')
  fireEvent.click(screen.getByRole('button', { name: '开始资料面试' }))
  await screen.findByText(/response lost/)
  expect(submitInterviewRun).toHaveBeenCalledTimes(1)
  vi.mocked(readInterviewExecution).mockResolvedValue({ ...empty, latest_run: run })
  fireEvent.click(screen.getByRole('button', { name: '核对并重试原请求' }))
  await waitFor(() => expect(submitInterviewRun).toHaveBeenCalledTimes(2))
  expect(vi.mocked(submitInterviewRun).mock.calls[0][1]).toEqual(vi.mocked(submitInterviewRun).mock.calls[1][1])
})

it('reload looks up the saved request without submitting it again', async () => {
  sessionStorage.setItem('interview-pending:auth1:snap', JSON.stringify({ client_request_id: 'lost', snapshot_id: 'snap' }))
  vi.mocked(findInterviewRun).mockResolvedValue(run)
  vi.mocked(readInterviewExecution).mockResolvedValue({ ...empty, latest_run: run })
  const view = render(<InterviewRunPanel snapshot={snapshot} />)
  await waitFor(() => expect(observeChatRun).toHaveBeenCalled())
  expect(findInterviewRun).toHaveBeenCalledWith('s', 'lost', expect.any(AbortSignal))
  expect(submitInterviewRun).not.toHaveBeenCalled()
  view.unmount()
  expect(cancelChatRun).not.toHaveBeenCalled()
  expect(vi.mocked(observeChatRun).mock.calls[0][1].aborted).toBe(true)
})

it('sends a cancellation only when stop is clicked', async () => {
  vi.mocked(readInterviewExecution).mockResolvedValue({ ...empty, latest_run: run })
  vi.mocked(cancelChatRun).mockResolvedValue({ ...run, status: 'cancelled', cancel_requested: true })
  render(<InterviewRunPanel snapshot={snapshot} />)
  fireEvent.click(await screen.findByRole('button', { name: '停止本轮' }))
  await waitFor(() => expect(cancelChatRun).toHaveBeenCalledWith('run'))
  expect(submitInterviewRun).not.toHaveBeenCalled()
})

it('fallback explicitly references the failed task and does not resubmit answer text', async () => {
  vi.mocked(readInterviewExecution).mockResolvedValue({ ...empty,
    latest_run: { ...run, status: 'failed', phase: 'retrieving' }, can_retry: true, can_fallback: true, attempts_remaining: 2 })
  render(<InterviewRunPanel snapshot={snapshot} />)
  fireEvent.click(await screen.findByRole('button', { name: '仅本轮使用普通提问' }))
  await waitFor(() => expect(submitInterviewRun).toHaveBeenCalledTimes(1))
  const body = vi.mocked(submitInterviewRun).mock.calls[0][1]
  expect(body).toMatchObject({ retry_of_run_id: 'run', retrieval_fallback: 'ordinary_once' })
  expect(body.content).toBeUndefined()
})

it('discards an old account response and removes its pending request', async () => {
  let resolve!: (value: ChatRun) => void
  vi.mocked(submitInterviewRun).mockReturnValue(new Promise(done => { resolve = done }))
  render(<InterviewRunPanel snapshot={snapshot} />)
  await screen.findByText('可以开始')
  fireEvent.click(screen.getByRole('button', { name: '开始资料面试' }))
  await waitFor(() => expect(submitInterviewRun).toHaveBeenCalled())
  act(() => {
    auth.identity = { epoch: 2, requestGeneration: 2, phase: 'authenticated', sessionId: 'auth2' }
    auth.listeners.forEach(fn => fn())
  })
  await act(async () => resolve({ ...run, status: 'succeeded', result_text: '旧账号问题' }))
  expect(screen.queryByText('旧账号问题')).toBeNull()
  expect(sessionStorage.getItem('interview-pending:auth1:snap')).toBeNull()
})

it('keeps a missing recovered request pending until explicitly discarded without posting', async () => {
  sessionStorage.setItem('interview-pending:auth1:snap', JSON.stringify({ client_request_id: 'lost', snapshot_id: 'snap' }))
  render(<InterviewRunPanel snapshot={snapshot} />)
  await screen.findByText('可以开始')
  expect(submitInterviewRun).not.toHaveBeenCalled()
  expect((screen.getByRole('button', { name: '开始资料面试' }) as HTMLButtonElement).disabled).toBe(true)
  fireEvent.click(screen.getByRole('button', { name: '核对后放弃本次提交' }))
  await waitFor(() => expect(sessionStorage.getItem('interview-pending:auth1:snap')).toBeNull())
  expect(submitInterviewRun).not.toHaveBeenCalled()
})

it('submits the final answer with its valid question to the report action', async () => {
  vi.mocked(readInterviewExecution).mockResolvedValue({ ...empty, report_enabled: true,
    last_question_id: 'q2', latest_run: { ...run, status: 'succeeded' } })
  render(<InterviewRunPanel snapshot={snapshot} />)
  await screen.findByRole('textbox', { name: '本题回答' })
  fireEvent.change(screen.getByRole('textbox', { name: '本题回答' }), { target: { value: '最后的完整回答' } })
  fireEvent.click(screen.getByRole('button', { name: '提交当前回答并生成报告' }))
  await waitFor(() => expect(submitInterviewRun).toHaveBeenCalledTimes(1))
  expect(vi.mocked(submitInterviewRun).mock.calls[0][1]).toMatchObject({ action: 'report',
    previous_question_id: 'q2', content: '最后的完整回答' })
  expect(vi.mocked(submitInterviewRun).mock.calls[0][1].project_attachment_ids).toBeUndefined()
})

it('freezes questions and explicitly retries a failed report without duplicating answers', async () => {
  vi.mocked(readInterviewExecution).mockResolvedValue({ ...empty, action: 'report', report_enabled: true,
    latest_run: { ...run, status: 'failed' }, can_retry: true, attempts_remaining: 2 })
  render(<InterviewRunPanel snapshot={snapshot} />)
  fireEvent.click(await screen.findByRole('button', { name: '重试报告' }))
  await waitFor(() => expect(submitInterviewRun).toHaveBeenCalledTimes(1))
  expect(vi.mocked(submitInterviewRun).mock.calls[0][1]).toMatchObject({ action: 'report', retry_of_run_id: 'run' })
  expect(vi.mocked(submitInterviewRun).mock.calls[0][1].content).toBeUndefined()
  expect(screen.queryByRole('textbox', { name: '本题回答' })).toBeNull()
})

it('keeps exactly one report and history through report status changes without duplicate keys', async () => {
  const errors = vi.spyOn(console, 'error').mockImplementation(() => {})
  try {
    vi.mocked(readInterviewExecution).mockResolvedValueOnce({ ...empty, action: 'report', latest_run: run })
      .mockResolvedValue({ ...empty, action: 'report', latest_run: { ...run, status: 'succeeded' } })
    vi.mocked(observeChatRun).mockResolvedValue({ ...run, status: 'succeeded' })
    render(<InterviewRunPanel snapshot={snapshot} />)
    await waitFor(() => expect(readInterviewExecution).toHaveBeenCalledTimes(2))
    expect(screen.getAllByText('报告视图')).toHaveLength(1)
    expect(screen.getAllByText('证据历史')).toHaveLength(1)
    expect(errors.mock.calls.flat().join(' ')).not.toContain('same key')
  } finally { errors.mockRestore() }
})
