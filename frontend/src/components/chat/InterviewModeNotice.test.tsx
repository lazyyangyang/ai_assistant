import { act, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import { InterviewModeNotice } from './InterviewModeNotice'
import { getInterviewCapabilities, type InterviewCapabilities } from '@/lib/interviewApi'

const state = vi.hoisted(() => ({
  snapshot: { epoch: 1, requestGeneration: 1, phase: 'authenticated' },
  listeners: new Set<() => void>(),
}))
vi.mock('@/lib/authSession', () => ({ authSession: {
  subscribe: (listener: () => void) => { state.listeners.add(listener); return () => state.listeners.delete(listener) },
  getSnapshot: () => state.snapshot,
  captureIdentity: () => state.snapshot,
  isCurrent: (identity: unknown) => identity === state.snapshot,
} }))
vi.mock('@/lib/interviewApi', () => ({ getInterviewCapabilities: vi.fn() }))
beforeEach(() => {
  vi.clearAllMocks()
  state.snapshot = { epoch: 1, requestGeneration: 1, phase: 'authenticated' }
})
const capability: InterviewCapabilities = { schema_version: 'interview-v1', enabled: false,
  code: 'INTERVIEW_PROJECT_DISABLED', reason: '项目资料面试尚未启用', formats: ['txt'] }

it('shows the ordinary mode and server reason without offering a project start', async () => {
  vi.mocked(getInterviewCapabilities).mockResolvedValue(capability)
  render(<InterviewModeNotice />)
  expect(screen.getByText('当前模式：普通面试')).toBeTruthy()
  await waitFor(() => expect(screen.getByRole('status').textContent).toContain(capability.reason))
  expect(screen.queryByRole('button')).toBeNull()
})

it('ignores a delayed response from the previous identity', async () => {
  let resolve!: (caps: InterviewCapabilities) => void
  vi.mocked(getInterviewCapabilities).mockImplementationOnce(() => new Promise(done => { resolve = done }))
    .mockResolvedValueOnce({ ...capability, reason: '新账号状态' })
  render(<InterviewModeNotice />)
  act(() => {
    state.snapshot = { ...state.snapshot, epoch: 2 }
    state.listeners.forEach(listener => listener())
  })
  await waitFor(() => expect(screen.getByRole('status').textContent).toContain('新账号状态'))
  await act(async () => resolve({ ...capability, reason: '旧账号状态' }))
  expect(screen.getByRole('status').textContent).not.toContain('旧账号状态')
})

it('reports a failed capability query', async () => {
  vi.mocked(getInterviewCapabilities).mockRejectedValue(new Error('offline'))
  render(<InterviewModeNotice />)
  await waitFor(() => expect(screen.getByRole('status').textContent).toContain('暂时无法查询'))
})
