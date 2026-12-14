import { renderHook, waitFor } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import { useInterviewEndPage } from './useInterviewEndPage'
import { apiGetChatSessions } from '@/lib/api'
import { readInterviewReport } from '@/lib/interviewApi'

vi.mock('react-router-dom', () => ({ useParams: () => ({ sessionId: 's' }), useNavigate: () => vi.fn() }))
vi.mock('@/hooks/useOperationGuard', () => ({ useOperationGuard: () => begin }))
const begin = () => ({ signal: new AbortController().signal, current: () => true, release: () => {} })
vi.mock('@/lib/api', () => ({ apiGetChatSessions: vi.fn() }))
vi.mock('@/lib/interviewApi', () => ({ readInterviewReport: vi.fn() }))
beforeEach(() => { vi.resetAllMocks() })

it('retains the legacy report when there is no project snapshot', async () => {
  vi.mocked(readInterviewReport).mockRejectedValue({ isAxiosError: true, response: { status: 404 } })
  vi.mocked(apiGetChatSessions).mockResolvedValue([{ id: 's', feedback: '{"overallScore":7}' }] as Awaited<ReturnType<typeof apiGetChatSessions>>)
  const { result } = renderHook(useInterviewEndPage)
  await waitFor(() => expect(result.current.loading).toBe(false))
  expect(result.current.overallScore).toBe(7)
  expect(result.current.projectReport).toBeNull()
})

it('shows project failure without falling back to a legacy score', async () => {
  vi.mocked(readInterviewReport).mockResolvedValue({ status: 'failed', run_id: 'r', error_code: 'INTERVIEW_INVALID_REPORT', result: null, invalid_material_ids: [] })
  const { result } = renderHook(useInterviewEndPage)
  await waitFor(() => expect(result.current.loading).toBe(false))
  expect(result.current.projectReport?.status).toBe('failed')
  expect(result.current.overallScore).toBeNull()
  expect(apiGetChatSessions).not.toHaveBeenCalled()
})

it('exposes transport errors without substituting a legacy score', async () => {
  vi.mocked(readInterviewReport).mockRejectedValue(new Error('network unavailable'))
  const { result } = renderHook(useInterviewEndPage)
  await waitFor(() => expect(result.current.loading).toBe(false))
  expect(result.current.error).toContain('network unavailable')
  expect(apiGetChatSessions).not.toHaveBeenCalled()
})
