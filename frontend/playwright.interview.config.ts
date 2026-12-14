import { defineConfig, devices } from '@playwright/test'
import { randomUUID } from 'node:crypto'
import path from 'node:path'
import net from 'node:net'

async function freePort(): Promise<number> {
  const server = net.createServer()
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve))
  const value = (server.address() as net.AddressInfo).port
  await new Promise<void>((resolve, reject) => server.close(e => e ? reject(e) : resolve()))
  return value
}
const front = Number(process.env.E2E_FRONT_PORT ??= String(await freePort()))
const back = Number(process.env.E2E_BACK_PORT ??= String(await freePort()))
const directory = path.resolve('test-results', process.env.E2E_INTERVIEW_RUN_ID ??= `interview-${randomUUID()}`)
const live = process.env.AI_CAREER_INTERVIEW_LIVE === '1'
export default defineConfig({
  testDir: './e2e', testMatch: 'interview-acceptance.spec.ts', outputDir: `${directory}/artifacts`,
  timeout: live ? 900000 : 180000, workers: 1, retries: 0,
  grep: live ? /real browser, Redis/ : undefined,
  expect: { timeout: live ? 15000 : 5000 },
  globalTeardown: './e2e/fixtures/interview-teardown.ts',
  reporter: [['list'], ['json', { outputFile: `${directory}/results.json` }]],
  use: { baseURL: `http://127.0.0.1:${front}`, screenshot: 'only-on-failure', trace: 'off', actionTimeout: 15000 },
  projects: [{ name: 'edge', use: { ...devices['Desktop Edge'], channel: 'msedge' } }],
  webServer: [
    { command: `..\\backend\\.venv\\Scripts\\python.exe -m uvicorn tests.e2e_interview_app:app --app-dir ../backend --host 127.0.0.1 --port ${back} --no-access-log`,
      url: `http://127.0.0.1:${back}/api/e2e/interview`, reuseExistingServer: false, timeout: 90000,
      env: { AI_CAREER_INTERVIEW_E2E_DIR: path.join(directory, 'runtime'), E2E_FRONT_PORT: String(front) } },
    { command: `pnpm exec vite --host 127.0.0.1 --port ${front} --strictPort`, url: `http://127.0.0.1:${front}`,
      reuseExistingServer: false, env: { AI_CAREER_API_PROXY: `http://127.0.0.1:${back}` } },
  ],
})
