export default async function teardown() {
  const response = await fetch(`http://127.0.0.1:${process.env.E2E_BACK_PORT}/api/e2e/interview/control`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ shutdown: true }),
    signal: AbortSignal.timeout(15000),
  })
  if (!response.ok || !(await response.json()).stopped) throw new Error('Isolated worker cleanup was not acknowledged')
}
