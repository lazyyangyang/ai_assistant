import { expect, test, type Page, type APIRequestContext } from '@playwright/test'
import { createHash, randomUUID } from 'node:crypto'
import { account, login } from './fixtures/accounts'
const live = process.env.AI_CAREER_INTERVIEW_LIVE === '1'

async function prepared(page: Page, request: APIRequestContext) {
  const owner = await account(request)
  const identity = await login(page, owner)
  const headers = { Authorization: `Bearer ${identity.access_token}` }
  const resume = await request.post('/api/resumes', { headers, data: {
    title: '验收合成简历', content: '合成候选人，负责订单缓存接口和集成测试。RESUME_TAIL', is_active: true,
  } })
  expect(resume.status()).toBe(201)
  await page.locator('a[href="/interview"]').first().click()
  await page.getByLabel('面试模式').selectOption('project')
  await page.locator('select').nth(1).selectOption((await resume.json()).id)
  const files = [
    { name: '订单.md', mimeType: 'text/markdown', buffer: Buffer.from('# 订单\n个人负责缓存接口；数据库写后失效，失败进入团队补偿任务。吞吐 1000。没有分布式锁经历。') },
    { name: '验证.txt', mimeType: 'text/plain', buffer: Buffer.from('订单项目使用集成测试验证缓存更新。个人负责缓存读取，团队负责补偿。TAIL_EVIDENCE') },
  ]
  for (const file of files) {
    await expect(page.locator('input[type=file]')).toBeEnabled()
    await page.locator('input[type=file]').setInputFiles(file)
    await expect.poll(async () => {
      await page.getByRole('button', { name: '刷新资料', exact: true }).click()
      return await page.getByRole('button', { name: `建立或重试索引 ${file.name}`, exact: true }).count()
    }, { timeout: 45000 }).toBe(1)
    await page.getByRole('button', { name: `建立或重试索引 ${file.name}`, exact: true }).click()
  }
  await expect.poll(async () => {
    const response = await request.get('/api/interviews/materials', { headers })
    const data = await response.json()
    return data.items.filter((i: { index_status: string }) => i.index_status === 'ready').length
  }, { timeout: 45000 }).toBe(2)
  await page.getByRole('button', { name: '刷新资料', exact: true }).click()
  for (const file of files) await page.getByRole('checkbox', { name: new RegExp(file.name) }).check()
  const saved = page.waitForResponse(r => r.url().endsWith('/api/interviews/preparations') && r.request().method() === 'POST')
  await page.getByRole('button', { name: '确认并保存资料快照' }).click()
  const result = await saved
  expect(result.status()).toBe(200)
  const snapshot = await result.json()
  await expect(page.getByRole('button', { name: '开始资料面试', exact: true })).toBeEnabled()
  await page.getByRole('textbox', { name: '当前项目' }).fill('订单')
  for (const file of files) await page.getByRole('checkbox', { name: file.name, exact: true }).check()
  return { headers, snapshot, owner }
}

async function send(page: Page, button: string) {
  const response = page.waitForResponse(r => /\/api\/interviews\/[^/]+\/runs$/.test(r.url()) && r.request().method() === 'POST')
  await page.getByRole('button', { name: button, exact: true }).click()
  const value = await response
  expect(value.status()).toBe(200)
  return value.json()
}

async function terminal(request: APIRequestContext, headers: Record<string,string>, id: string) {
  let run: { status: string; id: string; phase: string; error_code: string; assistant_message_id: string }
  await expect.poll(async () => {
    run = await (await request.get(`/api/chat/runs/${id}`, { headers })).json()
    return run.status
  }, { timeout: live ? 240000 : 60000 }).not.toMatch(/^(queued|running)$/)
  return run!
}

async function recover(page: Page) {
  await page.getByRole('button', { name: '恢复观察', exact: true }).click()
}

test('real browser, Redis and independent workers: eight questions, report, reload and owner boundaries', async ({ page, context, request }, info) => {
  const { headers, snapshot } = await prepared(page, request)
  const runs = []
  let current = await send(page, '开始资料面试')
  runs.push(await terminal(request, headers, current.id))
  expect(runs.at(-1)?.status).toBe('succeeded')
  for (let n = 2; n <= 8; n++) {
    await expect(page.getByRole('textbox', { name: '本题回答' })).toBeEnabled()
    await page.getByRole('textbox', { name: '本题回答' }).fill(`第 ${n-1} 题回答：我负责缓存接口，更新数据库后删除缓存，使用集成测试验证读到新值。`)
    current = await send(page, '提交回答并继续')
    runs.push(await terminal(request, headers, current.id))
    expect(runs.at(-1)?.status).toBe('succeeded')
    if (n === 4) {
      await page.reload()
      await page.getByLabel('面试模式').selectOption('project')
      await expect(page.getByRole('textbox', { name: '本题回答' })).toBeEnabled()
      const state = await (await request.get(`/api/interviews/${snapshot.session_id}/execution`, { headers })).json()
      expect(state.latest_run.id).toBe(current.id)
    }
  }
  const history = await (await request.get(`/api/interviews/${snapshot.session_id}/turns`, { headers })).json()
  expect(history.items).toHaveLength(8)
  expect(history.items.every((i: { status: string }) => i.status === 'completed')).toBe(true)
  await page.getByRole('button', { name: '展开本轮证据', exact: true }).nth(1).click()
  await expect(page.getByText('以下为本轮保存的片段', { exact: false })).toBeVisible()
  const before = await (await request.get(`/api/interviews/${snapshot.session_id}/execution`, { headers })).json()
  expect(before.latest_run.id).toBe(current.id)
  const second = await context.newPage()
  const other = await login(second, await account(request))
  const otherHeaders = { Authorization: `Bearer ${other.access_token}` }
  for (const path of ['snapshot','turns','report',`turns/${history.items[1].id}/evidence`]) {
    expect((await request.get(`/api/interviews/${snapshot.session_id}/${path}`, { headers: otherHeaders })).status()).toBe(404)
  }
  await second.close()
  await page.getByRole('textbox', { name: '本题回答' }).fill('最后回答：我用集成测试检查缓存读写，补偿任务由团队负责。FINAL_ANSWER_TAIL')
  const reportRun = await send(page, '提交当前回答并生成报告')
  expect((await terminal(request, headers, reportRun.id)).status).toBe('succeeded')
  await expect(page.getByRole('heading', { name: '逐题评价与复盘' })).toBeVisible()
  const report = await (await request.get(`/api/interviews/${snapshot.session_id}/report`, { headers })).json()
  expect(report.result.coverage).toMatchObject({ questions: 8, answered: 8 })
  if (live) {
    expect(report.result.coverage.assessed).toBeGreaterThan(0)
    expect(report.result.coverage.assessed).toBeLessThanOrEqual(7)
  } else expect(report.result.coverage.assessed).toBe(7)
  expect(report.result.items[7].answer).toContain('FINAL_ANSWER_TAIL')
  await page.screenshot({ path: info.outputPath('eight-round-report.png'), fullPage: true })
  await request.post('/api/e2e/interview/control', { data: { enabled: false } })
  await page.reload()
  await page.getByLabel('面试模式').selectOption('project')
  await expect(page.getByRole('heading', { name: '逐题评价与复盘' })).toBeVisible()
  expect((await (await request.get(`/api/interviews/${snapshot.session_id}/report`, { headers })).json()).result).toEqual(report.result)
  await request.post('/api/e2e/interview/control', { data: { enabled: true } })
  await info.attach('durable-results', { body: JSON.stringify({ runs, report, history }, null, 2), contentType: 'application/json' })
})

test('cancel, worker death, invalid report, Redis outage and explicit recovery', async ({ page, request }, info) => {
  test.setTimeout(240000)
  const { headers, snapshot } = await prepared(page, request)
  let run = await send(page, '开始资料面试')
  expect((await terminal(request, headers, run.id)).status).toBe('succeeded')
  await request.post('/api/e2e/interview/control', { data: { provider: { delay: 20 } } })
  await page.getByRole('textbox', { name: '本题回答' }).fill('取消测试：我负责缓存接口。')
  run = await send(page, '提交回答并继续')
  await expect(page.getByText('生成问题', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: '停止本轮', exact: true }).click()
  expect((await terminal(request, headers, run.id)).status).toBe('cancelled')
  await request.post('/api/e2e/interview/control', { data: { provider: {} } })
  await recover(page)
  run = await send(page, '重试本轮')
  expect((await terminal(request, headers, run.id)).status).toBe('succeeded')
  await request.post('/api/e2e/interview/control', { data: { provider: { delay: 20 } } })
  await expect(page.getByRole('textbox', { name: '本题回答' })).toBeEnabled()
  await page.getByRole('textbox', { name: '本题回答' }).fill('中断测试：我使用集成测试验证缓存更新。')
  run = await send(page, '提交回答并继续')
  await expect(page.getByText('生成问题', { exact: true })).toBeVisible()
  await request.post('/api/e2e/interview/control', { data: { restart: 'runs', provider: {} } })
  expect((await terminal(request, headers, run.id)).status).toBe('interrupted')
  await recover(page)
  run = await send(page, '重试本轮')
  expect((await terminal(request, headers, run.id)).status).toBe('succeeded')
  await request.post('/api/e2e/interview/control', { data: { provider: { invalid: true } } })
  await expect(page.getByRole('textbox', { name: '本题回答' })).toBeEnabled()
  await page.getByRole('textbox', { name: '本题回答' }).fill('我负责缓存接口，用测试验证更新。')
  run = await send(page, '提交当前回答并生成报告')
  expect((await terminal(request, headers, run.id)).status).toBe('failed')
  expect((await (await request.get(`/api/interviews/${snapshot.session_id}/report`, { headers })).json()).result).toBeNull()
  await request.post('/api/e2e/interview/control', { data: { provider: {}, stop: 'redis' } })
  // Use authenticated HTTP for retry while event transport is deliberately unavailable.
  const response = await request.post(`/api/interviews/${snapshot.session_id}/runs`, { headers, data: {
    client_request_id: randomUUID(), snapshot_id: snapshot.id, action: 'report', retry_of_run_id: run.id,
  } })
  expect(response.status()).toBe(200)
  const last = await terminal(request, headers, (await response.json()).id)
  expect(last.status).toBe('succeeded')
  await request.post('/api/e2e/interview/control', { data: { start: 'redis' } })
  await recover(page)
  await expect(page.getByRole('heading', { name: '逐题评价与复盘' })).toBeVisible()
  await page.screenshot({ path: info.outputPath('fault-recovered-report.png'), fullPage: true })
  await info.attach('fault-result', { body: JSON.stringify(last), contentType: 'application/json' })
})

test('1, 5 and 10 simultaneous owners retain scoped evidence and durable completion', async ({ request, baseURL }, info) => {
  test.setTimeout(240000)
  const owners = await Promise.all(Array.from({ length: 10 }, async (_, index) => {
    const user = await account(request)
    const login = await request.post('/api/auth/login', { data: { email: user.email, password: user.password },
      headers: { 'X-CSRF-Protection': '1', Origin: baseURL! } })
    expect(login.status()).toBe(200)
    const headers = { Authorization: `Bearer ${(await login.json()).access_token}` }
    const resume = await (await request.post('/api/resumes', { headers, data: {
      title: `合成并发简历 ${index}`, content: '负责订单缓存接口，使用测试验证。', is_active: true,
    } })).json()
    const bytes = Buffer.from(`OWNER_${index}_ONLY 订单缓存由该候选人接入。数据库写后删除缓存；团队负责补偿。`)
    const hash = createHash('sha256').update(bytes).digest('hex')
    const uploadResponse = await request.post('/api/attachments/uploads', { headers, data: {
      client_upload_id: randomUUID(), filename: '同名资料.md', size_bytes: bytes.length, sha256: hash, declared_media_type: 'text/markdown',
    } })
    expect(uploadResponse.status()).toBe(201)
    const upload = await uploadResponse.json()
    expect((await request.put(`/api/attachments/uploads/${upload.upload_id}/chunks/0`, {
      headers: { ...headers, 'X-Chunk-SHA256': hash, 'Content-Type': 'application/octet-stream' }, data: bytes,
    })).status()).toBe(200)
    expect((await request.post(`/api/attachments/uploads/${upload.upload_id}/complete`, { headers })).status()).toBe(202)
    await expect.poll(async () => (await (await request.get(`/api/attachments/${upload.attachment_id}`, { headers })).json()).parse_status,
      { timeout: 90000 }).toBe('ready')
    expect((await request.post(`/api/interviews/materials/${upload.attachment_id}/index/retry`, {
      headers, data: { result_version: 1 },
    })).status()).toBe(200)
    await expect.poll(async () => (await (await request.get(`/api/interviews/materials/${upload.attachment_id}/index`, { headers })).json()).status,
      { timeout: 60000 }).toBe('ready')
    return { headers, resume, attachment: upload.attachment_id }
  }))
  const observations = []
  for (const count of [1, 5, 10]) {
    const results = await Promise.all(owners.slice(0, count).map(async owner => {
      const prepared = await request.post('/api/interviews/preparations', { headers: owner.headers, data: {
        client_request_id: randomUUID(), mode: 'project', resume_id: owner.resume.id, resume_version: owner.resume.version,
        jd_context: null, materials: [{ attachment_id: owner.attachment, result_version: 1 }],
      } })
      expect(prepared.status()).toBe(200)
      const snapshot = await prepared.json()
      const runResponse = await request.post(`/api/interviews/${snapshot.session_id}/runs`, { headers: owner.headers,
        data: { client_request_id: randomUUID(), snapshot_id: snapshot.id } })
      expect(runResponse.status()).toBe(200)
      const intro = await terminal(request, owner.headers, (await runResponse.json()).id)
      expect(intro.status).toBe('succeeded')
      return { owner, snapshot, intro }
    }))
    const batch = await Promise.all(results.map(async ({ owner, snapshot, intro }) => {
      const start = performance.now()
      const response = await request.post(`/api/interviews/${snapshot.session_id}/runs`, { headers: owner.headers, data: {
        client_request_id: randomUUID(), snapshot_id: snapshot.id, previous_question_id: intro.assistant_message_id,
        content: '我负责缓存接口，使用测试验证。', project: '订单', project_attachment_ids: [owner.attachment],
      } })
      expect(response.status()).toBe(200)
      const run = await terminal(request, owner.headers, (await response.json()).id)
      const observedMs = Math.round(performance.now()-start)
      expect(run.status).toBe('succeeded')
      const turns = await (await request.get(`/api/interviews/${snapshot.session_id}/turns`, { headers: owner.headers })).json()
      expect(turns.items).toHaveLength(2)
      expect(turns.items[1].sources.every((s: { attachment_id: string }) => s.attachment_id === owner.attachment)).toBe(true)
      expect(turns.items[1].sources.length).toBeGreaterThan(0)
      return { run_id: run.id, status: run.status, observed_ms: observedMs }
    }))
    observations.push({ concurrent_owners: count, results: batch })
  }
  await info.attach('concurrency-results', { body: JSON.stringify({
    model: 'HTTP fixture; timings include polling and are not real LLM capacity or persistence latency', observations,
  }, null, 2), contentType: 'application/json' })
})
