import { act, renderHook, waitFor } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import { useChatRun } from './useChatRun'
import { cancelChatRun, getLatestChatRun, observeChatRun, submitChatRun, type ChatRun } from '@/lib/chatRuns'

vi.mock('@/lib/authSession', () => ({ authSession: { canRequest: () => true,
  captureIdentity: () => ({}), isCurrent: () => true, subscribe: () => () => {} } }))
vi.mock('@/lib/api', () => ({ apiGetChatSessionMessages: vi.fn(async () => [
  { id: 'u', role: 'user', content: 'question', created_at: '2026-01-01' },
  { id: 'a', role: 'assistant', content: '', created_at: '2026-01-01' },
]) }))
vi.mock('@/lib/chatRuns', () => ({ cancelChatRun: vi.fn(), getLatestChatRun: vi.fn(),
  observeChatRun: vi.fn(), submitChatRun: vi.fn(), getSucceededJDResult: vi.fn(() => null) }))
const run: ChatRun = { id: 'r', session_id: 's', assistant_message_id: 'a', status: 'running',
  phase: 'analysis', result_text: '', structured_json: null, error_code: null, cancel_requested: false }
beforeEach(() => { vi.clearAllMocks() })

it.each(['resume', 'interview'] as const)('resumes %s observation; unmount does not cancel the task', async agentType => {
  vi.mocked(getLatestChatRun).mockResolvedValue(run)
  let signal: AbortSignal | undefined
  vi.mocked(observeChatRun).mockImplementation(async (_id, observedSignal) => {
    signal = observedSignal
    return await new Promise<ChatRun>(resolve => observedSignal.addEventListener('abort', () => resolve(run)))
  })
  const { result, unmount } = renderHook(() => useChatRun({ agentType, sessionId: 's', onSession: vi.fn() }))
  await waitFor(() => expect(observeChatRun).toHaveBeenCalledTimes(1))
  await act(() => result.current.stopGeneration())
  expect(cancelChatRun).toHaveBeenCalledWith('r')
  vi.mocked(cancelChatRun).mockClear()
  unmount()
  expect(signal?.aborted).toBe(true)
  expect(cancelChatRun).not.toHaveBeenCalled()
  expect(submitChatRun).not.toHaveBeenCalled()
})

it('retries the same request and carries resume/JD context into a new task', async () => {
  vi.mocked(submitChatRun).mockRejectedValueOnce(new Error('lost response')).mockResolvedValueOnce(run)
  vi.mocked(observeChatRun).mockResolvedValue({ ...run, status: 'succeeded' })
  const onSession = vi.fn()
  const { result } = renderHook(() => useChatRun({ agentType: 'resume', sessionId: null,
    onSession, resumeId: 'resume', jdContext: { summary: 'job' } as never }))
  await act(() => result.current.sendMessage('optimize'))
  const calls = vi.mocked(submitChatRun).mock.calls
  expect(calls).toHaveLength(2)
  expect(calls[0][0]).toEqual(calls[1][0])
  expect(calls[0][0]).toMatchObject({ agent_type: 'resume', resume_id: 'resume', jd_context: { summary: 'job' } })
  expect(onSession).toHaveBeenCalledWith('s')
  expect(result.current.isLoading).toBe(false)
})

it('submits interview evaluation explicitly and returns its durable failure', async () => {
  vi.mocked(submitChatRun).mockResolvedValue(run)
  vi.mocked(observeChatRun).mockResolvedValue({ ...run, status: 'failed' })
  const { result } = renderHook(() => useChatRun({ agentType: 'interview', sessionId: null, onSession: vi.fn() }))
  let status: string | undefined
  await act(async () => { status = (await result.current.sendMessage('结束面试', undefined, true))?.status })
  expect(vi.mocked(submitChatRun).mock.calls[0][0]).toMatchObject({ agent_type: 'interview', end_interview: true })
  expect(status).toBe('failed')
})
