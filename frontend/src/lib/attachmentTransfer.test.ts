/// <reference types="node" />
// @vitest-environment node
import { createHash } from 'node:crypto'
import { afterEach, expect, it, vi } from 'vitest'
import { attachmentApi, type Upload } from './attachmentsApi'
import { sendMissing } from './attachmentTransfer'

afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals() })

it('hashes multiple worker blocks identically to Node SHA-256', async () => {
  const input = Buffer.alloc(1024 * 1024 + 73, 0xe3)
  const scope = { postMessage: vi.fn(), onmessage: undefined as unknown as (event: {data: File}) => Promise<void> }
  vi.stubGlobal('self', scope)
  await import('../workers/fileHash.worker')
  await scope.onmessage({ data: new File([input], 'sample.txt') })
  expect(scope.postMessage).toHaveBeenCalledWith({ hash: createHash('sha256').update(input).digest('hex') })
})

const upload: Upload = { upload_id: 'u', attachment_id: 'a', filename: 'sample.txt', sha256: '',
  size_bytes: 5, chunk_size: 2, chunk_count: 3, confirmed_indices: [0], confirmed_bytes: 2, state: 'uploading' }

it('sends only missing bytes with per-part SHA-256 and checks status after a lost complete response', async () => {
  const file = new File(['abcde'], upload.filename)
  const put = vi.spyOn(attachmentApi, 'put').mockImplementation(async (_id, i, part, hash) => {
    const actual = Buffer.from(await part.arrayBuffer())
    expect(actual.toString()).toBe(i === 1 ? 'cd' : 'e')
    expect(hash).toBe(createHash('sha256').update(actual).digest('hex'))
    return { ...upload, confirmed_bytes: i === 1 ? 4 : 5 }
  })
  vi.spyOn(attachmentApi, 'complete').mockRejectedValue({ isAxiosError: true })
  vi.spyOn(attachmentApi, 'status').mockResolvedValue({ ...upload, state: 'verifying' })
  const seen: number[] = []
  const result = await sendMissing(file, upload, 2, new AbortController().signal, u => seen.push(u.confirmed_bytes))
  expect(put.mock.calls.map(c => c[1]).sort()).toEqual([1, 2])
  expect(seen).toEqual([...seen].sort())
  expect(result.state).toBe('verifying')
  expect(attachmentApi.complete).toHaveBeenCalledTimes(1)
})

it('stops a paused transfer before the next part', async () => {
  const controller = new AbortController()
  const put = vi.spyOn(attachmentApi, 'put').mockImplementation(async () => {
    controller.abort()
    return upload
  })
  await expect(sendMissing(new File(['abcde'], 'f'), upload, 1, controller.signal, vi.fn())).rejects.toThrow()
  expect(put).toHaveBeenCalledTimes(1)
})
