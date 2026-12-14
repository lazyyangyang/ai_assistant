import { expect, test } from '@playwright/test'
import { account, login } from './fixtures/accounts'

function imageOnlyPdf() {
  const stream = (content: string, attributes = '') =>
    `<< ${attributes} /Length ${content.length} >>\nstream\n${content}\nendstream`
  const objects = ['<< /Type /Catalog /Pages 2 0 R >>', '<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
    '<< /Type /Page /Parent 2 0 R /MediaBox [0 0 100 100] /Resources << /XObject << /Im 5 0 R >> >> /Contents 4 0 R >>',
    stream('q 100 0 0 100 0 0 cm /Im Do Q'), stream('80>', '/Type /XObject /Subtype /Image /Width 1 /Height 1 /ColorSpace /DeviceGray /BitsPerComponent 8 /Filter /ASCIIHexDecode')]
  let pdf = '%PDF-1.4\n'
  const entries = ['0000000000 65535 f ']
  objects.forEach((object, index) => {
    entries.push(String(pdf.length).padStart(10, '0') + ' 00000 n ')
    pdf += `${index+1} 0 obj\n${object}\nendobj\n`
  })
  return Buffer.from(pdf + `xref\n0 6\n${entries.join('\n')}\ntrailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n${pdf.length}\n%%EOF\n`)
}

test('marks an image-only PDF as needing OCR and keeps the draft unsent', async ({ page, request }) => {
  test.setTimeout(60000)
  await login(page, await account(request))
  await page.locator('a[href="/resume"]').first().click()
  await expect(page.getByRole('button', { name: '选择附件' })).toBeEnabled()
  await page.locator('input[type=file][hidden]').setInputFiles({
    name: 'scan.pdf', mimeType: 'application/pdf', buffer: imageOnlyPdf(),
  })
  await expect(page.getByText('需要文字识别', { exact: true })).toBeVisible({ timeout: 45000 })
  await expect(page.getByText(/第 1 页未提取到文字/)).toBeVisible()
  await expect(page.getByRole('button', { name: '发送', exact: true })).toBeDisabled()
})

test('rejects a tampered chunk and a full-text request beyond the budget', async ({ page, request }) => {
  test.setTimeout(120_000)
  await login(page, await account(request))
  await page.locator('a[href="/resume"]').first().click()
  await expect(page.getByRole('button', { name: '选择附件' })).toBeEnabled()
  const picker = page.locator('input[type=file][hidden]')
  const send = page.getByRole('button', { name: '发送', exact: true })
  await expect(page.getByRole('button', { name: '选择附件' })).toBeEnabled()
  await page.route('**/chunks/0', route => route.continue({ headers: {
    ...route.request().headers(), 'x-chunk-sha256': '0'.repeat(64),
  } }))
  const rejected = page.waitForResponse(r => r.url().endsWith('/chunks/0'))
  await picker.setInputFiles({ name: 'integrity.txt', mimeType: 'text/plain', buffer: Buffer.from('small sample') })
  expect((await rejected).status()).toBe(422)
  await expect(page.getByText('上传失败', { exact: true })).toBeVisible()
  await expect(send).toBeDisabled()
  await page.unroute('**/chunks/0')
  await page.getByRole('button', { name: '重试或续传' }).click()
  await expect(send).toBeEnabled({ timeout: 45000 })
  await page.getByRole('textbox', { name: '输入消息…' }).or(page.getByPlaceholder('输入消息…')).fill('长'.repeat(11000))
  const response = page.waitForResponse(r => r.url().endsWith('/chat/stream'))
  await send.click()
  expect((await response).status()).toBe(422)
  await expect(page.getByRole('alert').filter({ hasText: '上下文超限' })).toBeVisible()
  await expect(page.getByText('文本已就绪', { exact: true })).toBeVisible()
})

test('resume confirmed chunks after a connection failure, send and reopen scoped attachment history', async ({ page, context, request }) => {
  test.setTimeout(120_000)
  const owner = await account(request)
  await login(page, owner)
  await page.locator('a[href="/resume"]').first().click()
  const file = { name: 'synthetic.md', mimeType: 'text/markdown',
    buffer: Buffer.from('首段\n' + '测试内容'.repeat(24) + '\nEND-01234567') }
  const choose = page.locator('input[type=file][hidden]')
  await expect(page.getByRole('button', { name: '选择附件' })).toBeEnabled()
  await page.route(/\/chunks\/[1-9]\d*$/, route => route.abort('internetdisconnected'))
  const first = page.waitForResponse(r => r.url().endsWith('/chunks/0'), { timeout: 20000 })
  await choose.setInputFiles(file)
  const response = await first
  expect(response.status()).toBe(200)
  const upload = await response.json()
  await expect(page.getByRole('button', { name: '发送', exact: true })).toBeDisabled()
  await page.unroute(/\/chunks\/[1-9]\d*$/)
  await page.reload()
  const resume = page.getByRole('button', { name: /重新选择文件以续传/ })
  await expect(resume).toBeVisible()
  const other = await context.newPage()
  const identity = await login(other, await account(request))
  expect((await request.get('/api/attachments/' + upload.attachment_id + '/preview',
    { headers: { Authorization: 'Bearer ' + identity.access_token } })).status()).toBe(404)
  const indices: number[] = []
  page.on('request', r => { if (/\/chunks\/\d+$/.test(r.url())) indices.push(Number(r.url().split('/').pop())) })
  const picker = page.waitForEvent('filechooser')
  await resume.click()
  await (await picker).setFiles(file)
  const send = page.getByRole('button', { name: '发送', exact: true })
  await expect(send).toBeEnabled({ timeout: 45000 })
  expect(indices).not.toContain(0)
  expect(indices.length).toBeGreaterThan(0)
  await send.click()
  await expect(page.getByText(/测试模型收到末尾：.*END-01234567/)).toBeVisible()
  await page.reload()
  await page.getByRole('button', { name: /附件对话/ }).first().click()
  await expect(page.locator('summary').filter({ hasText: file.name })).toBeVisible()
  await page.getByRole('button', { name: '引用这些附件追问' }).click()
  await page.getByRole('textbox').last().fill('请再看一次末段')
  await send.click()
  await expect(page.getByText(/测试模型收到末尾：.*END-01234567/)).toHaveCount(2)
  page.once('dialog', dialog => dialog.accept())
  const deleted = page.waitForResponse(r => r.request().method() === 'DELETE' && r.url().includes('/chat/sessions/'))
  await page.getByRole('button', {name:'删除对话'}).click()
  expect((await deleted).status()).toBe(204)
  await expect(page.getByRole('button', {name:'删除对话'})).toHaveCount(0)
  await page.reload()
  await expect(page.getByRole('button', { name: '选择附件' })).toBeEnabled()
  await expect(page.getByRole('button', { name: /附件对话/ })).toHaveCount(0)
})

test('narrow keyboard and mixed pasted files keep unsafe markup as preview text', async ({ page, request }) => {
  await login(page, await account(request))
  await page.locator('a[href="/resume"]').first().click()
  await page.setViewportSize({ width: 390, height: 844 })
  const picker = page.getByRole('button', { name: '选择附件' })
  await expect(picker).toBeEnabled()
  await picker.focus()
  const chooser = page.waitForEvent('filechooser')
  await picker.press('Enter')
  await (await chooser).setFiles([])
  await page.getByRole('textbox').last().evaluate(el => {
    const data = new DataTransfer()
    data.items.add(new File(['<img src=x onerror="window.previewExecuted=true">'], 'sample.md', { type: 'text/markdown' }))
    data.items.add(new File(['unsupported'], 'old.doc'))
    const paste = new ClipboardEvent('paste', { bubbles: true })
    Object.defineProperty(paste, 'clipboardData', { value: data })
    el.dispatchEvent(paste)
  })
  const failed = page.locator('fieldset').filter({ hasText: 'old.doc' })
  await expect(failed.getByRole('status')).toHaveText('上传失败')
  const send = page.getByRole('button', { name: '发送', exact: true })
  await expect(send).toBeDisabled()
  await failed.getByRole('button', { name: '从草稿移除' }).press('Enter')
  await expect(send).toBeEnabled({ timeout: 45000 })
  await page.getByRole('button', { name: '预览文本' }).press('Enter')
  await expect(page.locator('pre').filter({ hasText: 'window.previewExecuted' })).toBeVisible()
  expect(await page.evaluate(() => 'previewExecuted' in window)).toBe(false)
  await send.scrollIntoViewIfNeeded()
  const box = await send.boundingBox()
  expect(box!.x).toBeGreaterThanOrEqual(0)
  expect(box!.x + box!.width).toBeLessThanOrEqual(390)
})

test('slow chunk transfer pauses and retries a lost completion response', async ({ page, request }) => {
  test.setTimeout(120000)
  await login(page, await account(request))
  await page.locator('a[href="/resume"]').first().click()
  await expect(page.getByRole('button', { name: '选择附件' })).toBeEnabled()
  const seen: number[] = []
  const disconnected = new Set<number>()
  await page.route(/\/chunks\/\d+$/, async route => {
    seen.push(Number(route.request().url().split('/').pop()))
    await new Promise(resolve => setTimeout(resolve, 180))
    const index = Number(route.request().url().split('/').pop())
    // Deterministic loss pattern across the 32 chunks, one disconnect per selected index.
    if (index > 2 && (index * 17 + 3) % 11 === 0 && !disconnected.has(index)) {
      disconnected.add(index)
      return route.abort('connectionreset')
    }
    await route.continue()
  })
  let lost = false
  await page.route('**/complete', async route => {
    if (lost) return route.continue()
    const committed = await route.fetch()
    expect(committed.status()).toBe(202)
    lost = true
    await route.abort('connectionreset')
  })
  const first = page.waitForResponse(r => r.url().endsWith('/chunks/0') && r.status() === 200)
  await page.locator('input[type=file][hidden]').setInputFiles({
    name:'slow.txt', mimeType:'text/plain', buffer:Buffer.alloc(2048,65),
  })
  await first
  await page.getByRole('button', {name:'暂停'}).click()
  await expect(page.getByText('已暂停', {exact:true})).toBeVisible()
  await page.waitForTimeout(400)
  const pausedCount = seen.length
  await page.waitForTimeout(400)
  expect(seen).toHaveLength(pausedCount)
  await page.getByRole('button', {name:'重试或续传'}).click()
  await expect(page.getByText('文本已就绪', {exact:true})).toBeVisible({timeout:45000})
  expect(lost).toBe(true)
  expect(disconnected.size).toBeGreaterThan(0)
  expect(seen.slice(pausedCount)).not.toContain(0)
})

test('late upload response cannot cross logout and another tab can recover as the owner', async ({ page, context, request }) => {
  const owner = await account(request)
  await login(page, owner)
  await page.locator('a[href="/resume"]').first().click()
  await expect(page.getByRole('button', { name: '选择附件' })).toBeEnabled()
  let release!: () => void
  const hold = new Promise<void>(resolve => { release = resolve })
  let committed!: () => void
  const initialized = new Promise<void>(resolve => { committed = resolve })
  await page.route('**/attachments/uploads', async route => {
    if (route.request().method() !== 'POST') return route.continue()
    const response = await route.fetch()
    committed()
    await hold
    await route.fulfill({ response }).catch(() => {})
  })
  const file = {name:'owner-only.md', mimeType:'text/markdown', buffer:Buffer.from('owner text')}
  try {
    await page.locator('input[type=file][hidden]').setInputFiles(file)
    await initialized
    await page.getByRole('button', {name:'退出', exact:true}).click()
    await login(page, await account(request))
    await page.locator('a[href="/resume"]').first().click()
    release()
    await expect(page.getByRole('button', {name:'选择附件'})).toBeEnabled()
    await expect(page.getByText(/owner-only/)).toHaveCount(0)
    const other = await context.newPage()
    await login(other, owner)
    await other.locator('a[href="/resume"]').first().click()
    const resume = other.getByRole('button', {name:/重新选择文件以续传/})
    const choose = async (data: typeof file) => {
      const picker = other.waitForEvent('filechooser')
      await resume.click()
      await (await picker).setFiles(data)
    }
    await choose({...file, buffer:Buffer.from('wrong text')})
    await expect(other.getByText(/文件与原上传不匹配/)).toBeVisible()
    await other.getByRole('button', {name:'从草稿移除'}).click()
    await choose(file)
    await expect(other.getByText('文本已就绪', {exact:true})).toBeVisible({timeout:45000})
    await expect(page.getByText(/owner-only/)).toHaveCount(0)
  } finally { release() }
})

test('interview synthetic recording returns text alongside a ready attachment', async ({ page, request }) => {
  test.setTimeout(60000)
  await page.addInitScript(() => {
    navigator.mediaDevices.getUserMedia = async () => {
      const audio = new AudioContext()
      const source = audio.createOscillator()
      const output = audio.createMediaStreamDestination()
      source.connect(output)
      source.start()
      await audio.resume()
      return output.stream
    }
  })
  await login(page, await account(request))
  await page.locator('a[href="/interview"]').first().click()
  await expect(page.getByRole('button', { name: '选择附件' })).toBeEnabled()
  await page.locator('input[type=file][hidden]').setInputFiles({
    name:'voice.txt', mimeType:'text/plain', buffer:Buffer.from('voice context'),
  })
  await expect(page.getByText('文本已就绪', {exact:true})).toBeVisible({timeout:45000})
  const mic = page.getByTitle('按住说话')
  await mic.hover()
  await page.mouse.down()
  await expect(page.getByTitle('松开结束并转写')).toBeVisible()
  await expect(page.getByRole('button', {name:'发送',exact:true})).toBeDisabled()
  const transcribed = page.waitForResponse(r => r.url().endsWith('/stt/transcribe'))
  await page.waitForTimeout(1800)
  await page.mouse.up()
  const response = await transcribed
  expect(response.status(), (await response.text()).slice(0, 200)).toBe(200)
  await expect(page.getByRole('textbox').last()).toHaveValue(/测试录音内容/)
  await expect(page.getByRole('button', {name:'发送',exact:true})).toBeEnabled()
})

test('owner downloads the verified original and explicitly deletes an unlinked attachment', async ({ page, request }) => {
  await login(page, await account(request))
  await page.locator('a[href="/resume"]').first().click()
  await expect(page.getByRole('button', {name:'选择附件'})).toBeEnabled()
  await page.locator('input[type=file][hidden]').setInputFiles({
    name:'求职.txt', mimeType:'text/plain', buffer:Buffer.from('synthetic content'),
  })
  await expect(page.getByText('文本已就绪', {exact:true})).toBeVisible({timeout:45000})
  const downloaded = page.waitForEvent('download')
  await page.getByRole('button', {name:'下载原件'}).click()
  const file = await downloaded
  expect(file.suggestedFilename()).toBe('求职.txt')
  const stream = await file.createReadStream()
  const chunks = []
  for await (const chunk of stream!) chunks.push(chunk)
  expect(Buffer.concat(chunks).toString()).toBe('synthetic content')
  const deletion = page.waitForResponse(r => r.request().method() === 'DELETE' && r.url().includes('/attachments/'))
  page.once('dialog', dialog => dialog.accept())
  await page.getByRole('button', {name:'永久删除附件'}).click()
  expect((await deletion).status()).toBe(204)
  await expect(page.getByText('文本已就绪', {exact:true})).toHaveCount(0)
})
