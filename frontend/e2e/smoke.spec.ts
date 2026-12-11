/**
 * Browser smoke check of the bootstrap milestone, covering the documented
 * smoke verifications (README: "Smoke verifications") through the real
 * development stack: the Vite server on 5173 proxies exact /api paths to
 * Litestar on 8000, so the browser and the API share one origin.
 */

import { expect, test } from '@playwright/test'

test('the page completes the zero-Provider smoke read in a real browser', async ({
  page,
}) => {
  await page.goto('/')

  await expect(
    page.getByRole('heading', { name: 'PARA Dashboard' }),
  ).toBeVisible()
  await expect(page.getByText('Smoke read succeeded')).toBeVisible()
  await expect(
    page.getByText('Stream ended with status "success" and 0 Provider(s) selected.'),
  ).toBeVisible()
  await expect(page.locator('pre')).toContainText('{"type":"start","providers":[]}')
  await expect(page.locator('pre')).toContainText('{"type":"end","status":"success"}')

  // The button re-runs the same read; it must succeed again.
  await page.getByRole('button', { name: 'Run smoke read' }).click()
  await expect(page.getByText('Smoke read succeeded')).toBeVisible()
})

test('the Vite proxy forwards the API stream unchanged on the same origin', async ({
  request,
}) => {
  const response = await request.get('/api/v1/entities')

  expect(response.status()).toBe(200)
  expect(response.headers()['content-type']).toContain('application/x-ndjson')
  expect(response.headers()['cache-control']).toBe('no-store')

  const lines = (await response.text())
    .split('\n')
    .filter((line) => line.length > 0)
    .map((line) => JSON.parse(line) as Record<string, unknown>)
  expect(lines).toEqual([
    { type: 'start', providers: [] },
    { type: 'end', status: 'success' },
  ])
})

test('only exact /api paths reach the API; other paths stay with the SPA', async ({
  request,
}) => {
  // An unknown API path gets the documented problem 404, not the SPA page.
  const apiNotFound = await request.get('/api/nope')
  expect(apiNotFound.status()).toBe(404)
  expect(apiNotFound.headers()['content-type']).toContain(
    'application/problem+json',
  )
  expect(apiNotFound.headers()['cache-control']).toBe('no-store')
  const problem = (await apiNotFound.json()) as Record<string, unknown>
  expect(problem.code).toBe('route_not_found')

  // A same-prefix application path is served by the SPA.
  const spa = await request.get('/apiary')
  expect(spa.status()).toBe(200)
  expect(spa.headers()['content-type']).toContain('text/html')
})
