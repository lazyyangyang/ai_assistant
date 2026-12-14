import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import { InterviewHistory } from './InterviewHistory'
import { listInterviewTurns, readInterviewEvidence, type InterviewEvidence, type InterviewTurn } from '@/lib/interviewApi'
import { attachmentApi } from '@/lib/attachmentsApi'

const auth = vi.hoisted(() => ({ identity: { epoch: 1, requestGeneration: 1, phase: 'authenticated' },
  listeners: new Set<() => void>() }))
vi.mock('@/lib/authSession', () => ({ authSession: {
  subscribe: (listener: () => void) => { auth.listeners.add(listener); return () => auth.listeners.delete(listener) },
  getSnapshot: () => auth.identity, captureIdentity: () => auth.identity,
  isCurrent: (identity: unknown) => identity === auth.identity,
} }))
vi.mock('@/lib/interviewApi', () => ({ listInterviewTurns: vi.fn(), readInterviewEvidence: vi.fn() }))
vi.mock('@/lib/attachmentsApi', () => ({ attachmentApi: { preview: vi.fn(), download: vi.fn() } }))

const source = { evidence_id: 'e', attachment_id: 'a', filename: '项目.docx', result_version: 1,
  state: 'submitted', cited: true, sources: [{ segment_id: 'seg', ordinal: 2, page: null, section: '职责', start: 4, end: 20 }] }
const turn: InterviewTurn = { id: 't', run_id: 'r', attempt: 1, status: 'completed', turn_number: 1, question_id: 'q',
  error_code: null, retrieval_state: 'evidence_ready', invalid_material_ids: [], sources: [source],
  result: { question: '你负责什么？', kind: 'grounded', evidence_ids: ['e'] } }
const detail: InterviewEvidence = { id: 't', status: 'completed', error_code: null, invalid_material_ids: [],
  payload: { evidence: [{ ...source, text: '<script>alert(1)</script> 原始证据', text_hash: 'hash' }] } }

beforeEach(() => {
  vi.resetAllMocks()
  auth.identity = { epoch: 1, requestGeneration: 1, phase: 'authenticated' }
  vi.mocked(listInterviewTurns).mockResolvedValue({ items: [turn], next_offset: null })
  vi.mocked(readInterviewEvidence).mockResolvedValue(detail)
})

it('starts collapsed with real locations and fetches escaped text only on demand', async () => {
  const { container } = render(<InterviewHistory sessionId="s" />)
  await screen.findByText('你负责什么？')
  expect(screen.getByText(/第 3 段 · 字符 5–20/)).toBeTruthy()
  expect(screen.queryByText(/第 \d+ 页/)).toBeNull()
  expect(readInterviewEvidence).not.toHaveBeenCalled()
  const button = screen.getByRole('button', { name: '展开本轮证据' })
  expect(button.getAttribute('aria-expanded')).toBe('false')
  fireEvent.click(button)
  await screen.findByText('<script>alert(1)</script> 原始证据')
  expect(container.querySelector('script')).toBeNull()
  expect(readInterviewEvidence).toHaveBeenCalledWith('s', 't', expect.any(AbortSignal))
  expect(attachmentApi.preview).not.toHaveBeenCalled()
  expect(attachmentApi.download).not.toHaveBeenCalled()
})

it('keeps historical evidence after invalidation and rejects changed full previews', async () => {
  vi.mocked(readInterviewEvidence).mockResolvedValue({ ...detail, invalid_material_ids: ['a'] })
  vi.mocked(attachmentApi.preview).mockResolvedValue({ result_version: 2, next_cursor: null,
    segments: [{ ordinal: 0, section: '', text: 'new version must not replace evidence' }] })
  render(<InterviewHistory sessionId="s" />)
  fireEvent.click(await screen.findByRole('button', { name: '展开本轮证据' }))
  await screen.findByText(/部分资料版本已失效/)
  fireEvent.click(screen.getByRole('button', { name: '单独预览完整文本' }))
  await screen.findByText(/当前解析版本已变化/)
  expect(screen.getByText('<script>alert(1)</script> 原始证据')).toBeTruthy()
  expect(screen.queryByText('new version must not replace evidence')).toBeNull()
})

it('clears old identity content and discards a late evidence response', async () => {
  let resolve!: (value: InterviewEvidence) => void
  vi.mocked(readInterviewEvidence).mockReturnValue(new Promise(done => { resolve = done }))
  render(<InterviewHistory sessionId="s" />)
  fireEvent.click(await screen.findByRole('button', { name: '展开本轮证据' }))
  vi.mocked(listInterviewTurns).mockResolvedValue({ items: [], next_offset: null })
  act(() => {
    auth.identity = { epoch: 2, requestGeneration: 2, phase: 'authenticated' }
    auth.listeners.forEach(listener => listener())
  })
  await screen.findByText(/暂无面试轮次/)
  await act(async () => resolve(detail))
  expect(screen.queryByText('你负责什么？')).toBeNull()
  expect(screen.queryByText('<script>alert(1)</script> 原始证据')).toBeNull()
})

it('reads more pages and shows unfinished attempts without treating them as questions', async () => {
  vi.mocked(listInterviewTurns).mockResolvedValueOnce({ items: [turn], next_offset: 20 })
    .mockResolvedValueOnce({ items: [{ ...turn, id: 't2', status: 'interrupted', result: null,
      retrieval_state: 'retrieval_skipped_clarification', sources: [] }], next_offset: null })
  render(<InterviewHistory sessionId="s" />)
  fireEvent.click(await screen.findByRole('button', { name: '读取更多轮次' }))
  await screen.findByText(/未完成：执行中断/)
  expect(screen.getByText('澄清轮，本轮未检索。')).toBeTruthy()
  expect(listInterviewTurns).toHaveBeenLastCalledWith('s', expect.any(AbortSignal), 20)
  expect(screen.getAllByText('你负责什么？')).toHaveLength(1)
  expect(readInterviewEvidence).not.toHaveBeenCalled()
})

it('retries only evidence reading after a read failure', async () => {
  vi.mocked(readInterviewEvidence).mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce(detail)
  render(<InterviewHistory sessionId="s" />)
  fireEvent.click(await screen.findByRole('button', { name: '展开本轮证据' }))
  fireEvent.click(await screen.findByRole('button', { name: '重试读取证据' }))
  await screen.findByText('<script>alert(1)</script> 原始证据')
  await waitFor(() => expect(readInterviewEvidence).toHaveBeenCalledTimes(2))
})
