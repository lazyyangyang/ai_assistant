import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import { InterviewPreparation } from './InterviewPreparation'
import { getInterviewCapabilities, listInterviewMaterials, prepareInterview, readInterviewSnapshot, findInterviewPreparation, buildInterviewIndex, type InterviewSnapshot } from '@/lib/interviewApi'
import { draftKey, saveInterviewDraft } from '@/lib/interviewDraft'
import { rememberedChatSession } from '@/lib/chatRuns'
import { attachmentApi } from '@/lib/attachmentsApi'

const auth = vi.hoisted(() => ({ snapshot: { epoch: 1, sessionId: 'auth-session', phase: 'authenticated', requestGeneration: 1 } }))
vi.mock('@/lib/authSession', () => ({ authSession: {
  subscribe: () => () => {}, getSnapshot: () => auth.snapshot,
  captureIdentity: () => auth.snapshot, isCurrent: (s: unknown) => s === auth.snapshot,
} }))
vi.mock('@/lib/interviewApi', () => ({ getInterviewCapabilities: vi.fn(), listInterviewMaterials: vi.fn(),
  prepareInterview: vi.fn(), readInterviewSnapshot: vi.fn(), findInterviewPreparation: vi.fn(), buildInterviewIndex: vi.fn() }))
vi.mock('./InterviewUploads', () => ({ InterviewUploads: () => <div>上传入口</div> }))
vi.mock('./InterviewRunPanel', () => ({ InterviewRunPanel: () => <div>任务与历史入口<button disabled>开始资料面试</button></div> }))
vi.mock('@/lib/chatRuns', () => ({ rememberChatSession: vi.fn(), rememberedChatSession: vi.fn() }))
vi.mock('@/lib/attachmentsApi', () => ({ attachmentApi: { preview: vi.fn() } }))

const snapshot: InterviewSnapshot = { id: 'i', session_id: 's', state: 'awaiting_index', can_start: false,
  invalid_material_ids: [], payload: { resume: { id: 'r', title: 'R1', version: 1, content: 'full', sha256: 'hash' },
    jd_context: null, materials: [{ attachment_id: 'a', filename: 'project.md', result_version: 1 }] } }
const props = { resume: { id: 'r', title: 'R1', version: 1 }, jd: null }
beforeEach(() => {
  vi.clearAllMocks()
  sessionStorage.clear()
  vi.mocked(rememberedChatSession).mockReturnValue(null)
  vi.mocked(getInterviewCapabilities).mockResolvedValue({ enabled: false, preparation_enabled: true,
    schema_version: 'interview-v1', code: 'INTERVIEW_DEPENDENCY_UNAVAILABLE', reason: '索引尚未就绪', formats: [] })
  vi.mocked(listInterviewMaterials).mockResolvedValue({ next_offset: null, items: [{ id: 'a', filename: 'project.md',
    result_version: 1, parse_status: 'ready', warnings: [], coverage: {}, can_prepare: true,
    index_status: 'not_built', can_start: false }] })
  vi.mocked(prepareInterview).mockResolvedValue(snapshot)
})

it('recovers a committed request after refresh without posting again', async () => {
  saveInterviewDraft(draftKey('auth-session'), { schema: 1, resumeId: 'r', selected: { a: 1 }, accepted: {}, jd: null,
    pending: { client_request_id: 'lost', mode: 'project', resume_id: 'r', resume_version: 1,
      jd_context: null, materials: [{ attachment_id: 'a', result_version: 1 }] } })
  vi.mocked(findInterviewPreparation).mockResolvedValue(snapshot)
  render(<InterviewPreparation {...props} />)
  await screen.findByText('已确认的资料清单')
  expect(findInterviewPreparation).toHaveBeenCalledWith('lost', expect.any(AbortSignal))
  expect(prepareInterview).not.toHaveBeenCalled()
})

it('requires an explicit retry with the original ID when recovery finds no committed snapshot', async () => {
  saveInterviewDraft(draftKey('auth-session'), { schema: 1, resumeId: 'r', selected: { a: 1 }, accepted: {}, jd: null,
    pending: { client_request_id: 'lost', mode: 'project', resume_id: 'r', resume_version: 1,
      jd_context: null, materials: [{ attachment_id: 'a', result_version: 1 }] } })
  vi.mocked(findInterviewPreparation).mockResolvedValue(null)
  render(<InterviewPreparation {...props} />)
  await screen.findByRole('checkbox', { name: /project.md/ })
  expect(prepareInterview).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: '确认并保存资料快照' }))
  await screen.findByText('已确认的资料清单')
  expect(vi.mocked(prepareInterview).mock.calls[0][0].client_request_id).toBe('lost')
})

it('restores an unconfirmed selection and reads subsequent preview pages', async () => {
  saveInterviewDraft(draftKey('auth-session'), { schema: 1, resumeId: 'r', selected: { a: 1 }, accepted: {}, jd: null, pending: null })
  vi.mocked(attachmentApi.preview).mockResolvedValueOnce({ result_version: 1, next_cursor: 10,
    segments: [{ ordinal: 0, section: '', text: 'first page' }] }).mockResolvedValueOnce({ result_version: 1,
    next_cursor: null, segments: [{ ordinal: 10, section: '', text: 'last page' }] })
  const restore = vi.fn()
  render(<InterviewPreparation {...props} onResumeRestore={restore} />)
  expect((await screen.findByRole('checkbox', { name: /project.md/ }) as HTMLInputElement).checked).toBe(true)
  expect(restore).toHaveBeenCalledWith('r')
  fireEvent.click(screen.getByRole('button', { name: '预览 project.md' }))
  fireEvent.click(await screen.findByRole('button', { name: '下一页 project.md' }))
  await screen.findByText('last page')
  expect(attachmentApi.preview).toHaveBeenLastCalledWith('a', 10, expect.any(AbortSignal))
  expect(screen.queryByRole('button', { name: '下一页 project.md' })).toBeNull()
})

it('confirms immutable inputs but never starts generation', async () => {
  render(<InterviewPreparation {...props} />)
  const file = await screen.findByRole('checkbox', { name: /project.md/ })
  fireEvent.click(file)
  fireEvent.click(screen.getByRole('button', { name: '确认并保存资料快照' }))
  await screen.findByText('已确认的资料清单')
  expect(vi.mocked(prepareInterview).mock.calls[0][0]).toMatchObject({ resume_id: 'r', jd_context: null,
    materials: [{ attachment_id: 'a', result_version: 1 }] })
  expect((screen.getByRole('button', { name: '开始资料面试' }) as HTMLButtonElement).disabled).toBe(true)
})

it('shows an independent index failure and submits an explicit rebuild', async () => {
  const page = await listInterviewMaterials(new AbortController().signal)
  page.items[0] = { ...page.items[0], index_status: 'failed', index_error: 'INDEX_BUILD_FAILED', can_build_index: true }
  vi.mocked(listInterviewMaterials).mockResolvedValue(page)
  vi.mocked(buildInterviewIndex).mockResolvedValue({ status: 'queued' })
  render(<InterviewPreparation {...props} />)
  fireEvent.click(await screen.findByRole('button', { name: '建立或重试索引 project.md' }))
  expect(buildInterviewIndex).toHaveBeenCalledWith('a', 1, expect.any(AbortSignal), undefined)
  expect(screen.getByText('索引错误：INDEX_BUILD_FAILED')).toBeTruthy()
})

it('reuses the same request ID after losing a response', async () => {
  vi.mocked(prepareInterview).mockRejectedValueOnce(new Error('response lost')).mockResolvedValueOnce(snapshot)
  render(<InterviewPreparation {...props} />)
  fireEvent.click(await screen.findByRole('checkbox', { name: /project.md/ }))
  fireEvent.click(screen.getByRole('button', { name: '确认并保存资料快照' }))
  await screen.findByRole('alert')
  fireEvent.click(screen.getByRole('button', { name: '确认并保存资料快照' }))
  await screen.findByText('已确认的资料清单')
  expect(vi.mocked(prepareInterview).mock.calls[0][0]).toEqual(vi.mocked(prepareInterview).mock.calls[1][0])
})

it('restores history without submitting a preparation again', async () => {
  vi.mocked(rememberedChatSession).mockReturnValue('s')
  vi.mocked(readInterviewSnapshot).mockResolvedValue(snapshot)
  render(<InterviewPreparation {...props} />)
  await screen.findByText('已确认的资料清单')
  expect(prepareInterview).not.toHaveBeenCalled()
})

it('requires preview and acceptance of the current partial version', async () => {
  const page = await listInterviewMaterials(new AbortController().signal)
  page.items[0].parse_status = 'partial'
  vi.mocked(listInterviewMaterials).mockResolvedValue(page)
  vi.mocked(attachmentApi.preview).mockResolvedValue({ result_version: 1, next_cursor: null,
    segments: [{ ordinal: 0, section: 'intro', text: 'partial content' }] })
  render(<InterviewPreparation {...props} />)
  fireEvent.click(await screen.findByRole('checkbox', { name: /project.md/ }))
  const accept = screen.getByRole('checkbox', { name: '接受此版本的部分解析结果' }) as HTMLInputElement
  expect(accept.disabled).toBe(true)
  fireEvent.click(screen.getByRole('button', { name: '预览 project.md' }))
  await waitFor(() => expect(accept.disabled).toBe(false))
  fireEvent.click(accept)
  fireEvent.click(screen.getByRole('button', { name: '确认并保存资料快照' }))
  await screen.findByText('已确认的资料清单')
  expect(vi.mocked(prepareInterview).mock.calls[0][0].materials[0].accepted_partial_version).toBe(1)
})
