import { fireEvent, render, screen } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { InterviewUploads } from './InterviewUploads'
const start = vi.hoisted(() => vi.fn())
vi.mock('@/hooks/useAttachments', () => ({ useAttachments: () => ({
  start, capabilities: { enabled: true }, loadError: '', items: [],
  recoverable: [{ upload_id: 'u', filename: 'old.md' }],
}) }))
it('passes selected files to upload and reselected originals to resume', () => {
  render(<InterviewUploads disabled={false} />)
  const file = new File(['project'], 'new.md', { type: 'text/markdown' })
  fireEvent.change(screen.getByLabelText('上传项目资料', { selector: 'input' }), { target: { files: [file] } })
  expect(start).toHaveBeenCalledWith(file)
  fireEvent.change(screen.getByLabelText(/续传 old.md/), { target: { files: [file] } })
  expect(start).toHaveBeenLastCalledWith(file, { upload_id: 'u', filename: 'old.md' })
})
