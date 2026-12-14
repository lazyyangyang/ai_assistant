import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { ChatInput } from './ChatInput'
import { useAttachments, type Transfer } from '@/hooks/useAttachments'
import { attachmentApi } from '@/lib/attachmentsApi'
import { authSession } from '@/lib/authSession'

vi.mock('@/hooks/useAttachments', () => ({ useAttachments: vi.fn() }))
vi.mock('@/contexts/ToastContext', () => ({ useToast: () => ({ toast: vi.fn() }) }))
const begin = () => ({ signal: new AbortController().signal, current: () => true, release: () => {} })
vi.mock('@/hooks/useOperationGuard', () => ({ useOperationGuard: () => begin }))
function setup(items: Transfer[] = []) {
  const model = { items, start: vi.fn(), resume: vi.fn(), remove: vi.fn(), pause: vi.fn(), cancel: vi.fn(),
    recoverable: [], loadError: '', capabilities: { enabled: true, formats: [], limits: {
      files_per_message: 5, message_bytes: 100, document_bytes: 100, chunks_per_file: 2, files_per_tab: 2 } } }
  vi.mocked(useAttachments).mockReturnValue(model)
  return model
}
const file = new File(['test'], 'test.txt')
beforeEach(() => vi.spyOn(authSession, 'canRequest').mockReturnValue(true))
afterEach(() => { cleanup(); vi.restoreAllMocks() })

it('blocks text with a failed attachment, and offers explicit removal', () => {
  const model = setup([{ key: 'k', phase: 'failed', file, error: '格式不支持' }])
  const send = vi.fn()
  render(<ChatInput value="问题" onChange={vi.fn()} onSend={send} />)
  expect(screen.getByRole('button', { name: '发送' })).toBeDisabled()
  fireEvent.keyDown(screen.getByRole('textbox'), { key: 'Enter' })
  expect(send).not.toHaveBeenCalled()
  fireEvent.click(screen.getByText('从草稿移除'))
  expect(model.remove).toHaveBeenCalledWith('k')
})

it('keeps IME confirmation separate from sending and accepts dropped files', () => {
  const model = setup()
  const send = vi.fn()
  render(<ChatInput value="问题" onChange={vi.fn()} onSend={send} />)
  const input = screen.getByRole('textbox')
  fireEvent.keyDown(input, { key: 'Enter', isComposing: true })
  expect(send).not.toHaveBeenCalled()
  fireEvent.keyDown(input, { key: 'Enter' })
  expect(send).toHaveBeenCalledTimes(1)
  fireEvent.drop(input, { dataTransfer: { files: [file] } })
  expect(model.start).toHaveBeenCalledWith(file, undefined)
})

it('requires preview and version acceptance before sending a partial attachment alone', async () => {
  setup([{ key: 'k', phase: 'submitted', file, upload: {
    upload_id: 'u', attachment_id: 'a', state: 'uploaded', filename: file.name, sha256: '', size_bytes: 4,
    chunk_size: 4, chunk_count: 1, confirmed_indices: [0], confirmed_bytes: 4 } }])
  vi.spyOn(attachmentApi, 'metadata').mockResolvedValue({ id: 'a', upload_status: 'uploaded',
    parse_status: 'partial', result_version: 2, warnings: ['图片未提取'], pages: 1, failure_reason: null })
  vi.spyOn(attachmentApi, 'preview').mockResolvedValue({ result_version: 2, next_cursor: null,
    segments: [{ ordinal: 0, section: '第一页', text: '<script>example</script>' }] })
  const send = vi.fn().mockResolvedValue(undefined)
  render(<ChatInput value="" onChange={vi.fn()} onSend={vi.fn()} onSendAttachments={send} />)
  const button = screen.getByRole('button', { name: '发送' })
  expect(button).toBeDisabled()
  fireEvent.click(await screen.findByText('预览文本'))
  fireEvent.click(await screen.findByRole('checkbox'))
  fireEvent.click(button)
  await waitFor(() => expect(send).toHaveBeenCalledWith([{ id: 'a', version: 2, acceptedPartial: true }]))
})
