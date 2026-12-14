import { expect, test } from '@playwright/test'
import { execFileSync, fork } from 'node:child_process'
import { createHash } from 'node:crypto'
import { createWriteStream } from 'node:fs'
import { Readable } from 'node:stream'
import { pipeline } from 'node:stream/promises'
import { account, login } from './fixtures/accounts'

test('five accounts upload two 1 MiB documents each while history reads are measured', async ({ browser, request }, info) => {
  test.skip(process.env.AI_CAREER_E2E_CAPACITY !== '1', 'Explicit isolated capacity run')
  test.setTimeout(600_000)
  const tabs = await Promise.all(Array.from({ length: 5 }, async () => {
    const page = await browser.newPage({ baseURL: info.project.use.baseURL as string })
    const identity = await login(page, await account(request))
    await page.locator('a[href="/resume"]').first().click()
    await expect(page.getByRole('button', { name: '选择附件' })).toBeEnabled()
    return { page, token: identity.access_token }
  }))
  try {
    const topology = await (await request.get('/api/e2e/isolation')).json()
    expect(topology.attachment_worker_pid).toBeGreaterThan(0)
    expect(topology.attachment_worker_pid).not.toBe(topology.api_pid)
    console.log('capacity processes', { api: topology.api_pid, worker: topology.attachment_worker_pid, upload: process.pid })
    type Reading = { client: number, api: number, lag: number, pid: number }
    const measure = (onStart = async () => {}) => new Promise<Reading>((resolve, reject) => {
      const probe = fork('e2e/fixtures/history-probe.mjs', [], { execArgv: [] })
      let reading: Reading | undefined
      let uploads = Promise.resolve()
      probe.on('message', (message: { started?: boolean, result?: Reading }) => {
        if (message.started) {
          uploads = onStart()
          uploads.catch(reject)
        }
        if (message.result) reading = message.result
      })
      probe.on('error', reject)
      probe.on('exit', async code => {
        if (code !== 0 || !reading) return reject(new Error('History probe exited without measurements'))
        try {
          await uploads
          resolve(reading)
        } catch (error) { reject(error) }
      })
      probe.send({ baseURL: info.project.use.baseURL, tokens: tabs.map(tab => tab.token) })
    })
    const observations = []
    const soak = process.env.AI_CAREER_E2E_SOAK === '1'
    const rounds = soak ? 10 : process.env.AI_CAREER_E2E_PAIRED_ROUND === '1' ? 1 : 3
    for (let round = 0; round < rounds; round++) {
      const baseline = await measure()
      const loaded = await measure(async () => { await Promise.all(tabs.map(async ({ page }, i) => {
        const files = [0,1].map(n => ({ name: `load-${round}-${i}-${n}.txt`, mimeType:'text/plain',
          buffer: Buffer.alloc(1024*1024, 65+i+n) }))
        await page.locator('input[type=file][hidden]').setInputFiles(files)
        await expect(page.getByText('文本已就绪', { exact:true })).toHaveCount(2, { timeout: 120000 })
        await page.getByRole('button', { name:'从草稿移除' }).first().click()
        await page.getByRole('button', { name:'从草稿移除' }).click()
      })) })
      observations.push({baseline, loaded})
      console.log('history p95 ms', JSON.stringify({round,baseline,loaded}))
    }
    for (const {baseline, loaded} of observations) {
      expect(loaded.client).toBeLessThan(1000)
      expect(loaded.client / baseline.client).toBeLessThanOrEqual(1.3)
    }
  } finally { await Promise.all(tabs.map(t => t.page.context().close())) }
})

test('100 MiB browser upload, whole-file SHA-256 and bounded extraction, three repetitions', async ({ page, request }, info) => {
  test.skip(process.env.AI_CAREER_E2E_CAPACITY !== '1', 'Explicit isolated capacity run')
  test.setTimeout(600_000)
  await login(page, await account(request))
  await page.locator('a[href="/resume"]').first().click()
  await expect(page.getByRole('button', { name: '选择附件' })).toBeEnabled()
  const { api_pid: pid } = await (await request.get('/api/e2e/isolation')).json()
  const memory = () => JSON.parse(execFileSync('powershell.exe', ['-NoProfile', '-Command',
    `Get-Process -Id ${Number(pid)} | Select-Object WorkingSet64,PeakWorkingSet64 | ConvertTo-Json -Compress`],
    { encoding: 'utf8', windowsHide: true }))
  const baseline = process.platform === 'win32' ? memory().WorkingSet64 : undefined
  const sampleMiB = Number(process.env.AI_CAREER_E2E_SAMPLE_MIB ?? 100)
  expect([8, 32, 100]).toContain(sampleMiB)
  const filename = info.outputPath('capacity.txt')
  const hash = createHash('sha256')
  const block = Buffer.alloc(1024 * 1024, 0x61)
  async function* fixture() {
    for (let i = 0; i < sampleMiB; i++) {
      block.writeUInt32BE(0x41414141 + i % 26)
      hash.update(block)
      yield Buffer.from(block)
    }
  }
  await pipeline(Readable.from(fixture()), createWriteStream(filename))
  const expected = hash.digest('hex')
  for (let i = 0; i < 3; i++) {
    const started = performance.now()
    const complete = page.waitForResponse(r => r.url().endsWith('/complete') && r.request().method() === 'POST', { timeout: 150000 })
    await page.locator('input[type=file][hidden]').setInputFiles(filename)
    const response = await complete
    expect(response.status()).toBe(202)
    const manifest = await response.json()
    expect(manifest.sha256).toBe(expected)
    expect(manifest.confirmed_bytes).toBe(sampleMiB * 1024 * 1024)
    expect(manifest.confirmed_indices).toHaveLength(sampleMiB / 4)
    await expect(page.getByText('仅提取部分内容', { exact: true })).toBeVisible({ timeout: 90000 })
    console.log(sampleMiB, 'MiB upload through partial parse (ms)', Math.round(performance.now() - started))
    if (baseline !== undefined) {
      const peakIncreaseMiB = (memory().PeakWorkingSet64 - baseline) / 1048576
      console.log('API lifetime peak minus pre-upload working set (MiB)', peakIncreaseMiB)
      expect(peakIncreaseMiB).toBeLessThanOrEqual(64)
    }
    await page.getByRole('button', { name: '从草稿移除' }).click()
  }
})

test('100 MiB hash worker isolate memory', async ({ browser, page, browserName }) => {
  test.skip(process.env.AI_CAREER_E2E_CAPACITY !== '1' || browserName !== 'chromium')
  await page.goto('/login')
  const cdp = await browser.newBrowserCDPSession()
  try {
    for (let round = 0; round < 3; round++) {
      const created = page.waitForEvent('worker')
      await page.evaluate(() => {
        const worker = new Worker('/src/workers/fileHash.worker.ts?worker_file&type=module', { type: 'module' })
        Object.assign(window, { hashProbeWorker: worker })
      })
      const worker = await created
      const { targetInfos } = await cdp.send('Target.getTargets')
      const target = targetInfos.find(t => t.type === 'worker' && t.url === worker.url())
      expect(target).toBeDefined()
      const { sessionId } = await cdp.send('Target.attachToTarget', { targetId: target!.targetId })
      let peak = 0, samples = 0, sequence = 0
      cdp.on('Target.receivedMessageFromTarget', record)
      function record(event: { sessionId: string, message: string }) {
        if (event.sessionId !== sessionId) return
        const heap = JSON.parse(event.message).result
        if (heap && Number.isFinite(heap.backingStorageSize)) {
          peak = Math.max(peak, heap.usedSize + heap.backingStorageSize)
          samples++
        }
      }
      const timer = setInterval(() => {
        void cdp.send('Target.sendMessageToTarget', { sessionId,
          message: JSON.stringify({ id: ++sequence, method: 'Runtime.getHeapUsage' }) }).catch(() => {})
      }, 15)
      try {
        const digest = await page.evaluate(async () => {
          const w = (window as Window & {hashProbeWorker: Worker}).hashProbeWorker
          const block = new Blob([new Uint8Array(1048576)])
          const input = new File(Array(100).fill(block), 'hash.bin')
          return await new Promise<string>((resolve, reject) => {
            w.onmessage = e => resolve(e.data.hash)
            w.onerror = () => reject(new Error('hash worker failed'))
            w.postMessage(input)
          })
        })
        const hash = createHash('sha256')
        const block = Buffer.alloc(1048576)
        for (let i = 0; i < 100; i++) hash.update(block)
        expect(digest).toBe(hash.digest('hex'))
        expect(samples).toBeGreaterThan(0)
        console.log('hash isolate sampled heap + backing storage MiB', peak / 1048576, 'samples', samples)
        expect(peak / 1048576).toBeLessThanOrEqual(64)
      } finally {
        clearInterval(timer)
        cdp.off('Target.receivedMessageFromTarget', record)
        await page.evaluate(() => (window as Window & {hashProbeWorker: Worker}).hashProbeWorker.terminate())
      }
    }
  } finally { await cdp.detach() }
})
