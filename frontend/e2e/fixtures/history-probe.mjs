import { request } from '@playwright/test'
import { setTimeout as delay } from 'node:timers/promises'

process.once('message', async ({ baseURL, tokens }) => {
  const client = await request.newContext({ baseURL })
  try {
    const keys = ['connection', 'auth_sql', 'jwt', 'history', 'dispatch', 'sqlite', 'resume']
    const stages = []
    const times = []
    const api = []
    const lag = []
    process.send({ started: true })
    for (let i = 0; i < 50; i++) {
      const start = performance.now()
      const response = await client.get('/api/chat/sessions', {
        headers: { Authorization: 'Bearer ' + tokens[i % tokens.length] },
      })
      times.push(performance.now() - start)
      if (response.status() !== 200) throw new Error('History HTTP ' + response.status())
      const headers = response.headers()
      api.push(Number(headers['x-e2e-api-ms']))
      lag.push(Number(headers['x-e2e-loop-lag-ms']))
      const stage = Object.fromEntries(keys.map(key =>
        [key, Number(headers['x-e2e-' + key + '-ms'])]))
      if (!Object.values(stage).every(Number.isFinite)) throw new Error('Missing history timing header')
      stages.push({ ...stage, api: api.at(-1), client: times.at(-1) })
      await delay(30)
    }
    const p95 = values => values.sort((a, b) => a - b)[47]
    const stageP95 = Object.fromEntries(keys.map(key => [key, p95(stages.map(row => row[key]))]))
    const tail = stages.sort((a, b) => b.client - a.client)[2]
    process.send({ result: { client: p95(times), api: p95(api), lag: p95(lag), pid: process.pid, stageP95, tail } })
  } catch (error) {
    // Playwright's detailed network errors may include the bearer header.
    console.error('History probe failed:', String(error.message).split('\n')[0])
    process.exitCode = 1
  } finally {
    await client.dispose()
    process.disconnect()
  }
})
