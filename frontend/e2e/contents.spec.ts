/**
 * Browser journey for opening a PARA entity's contents (issue #23), through
 * the real development stack: the Vite server on 5173 proxies exact /api
 * paths to Litestar on 8000, so the browser and the API share one origin.
 *
 * The stack runs the sample Provider plugin (playwright.config.ts): both
 * Providers know the Travel project, so one open reads fresh contents from
 * every configured Provider — files as download links, notes as metadata,
 * task lists as trees — and never fetches bodies.
 */

import { expect, test } from '@playwright/test'

test('opens an entity, reads fresh contents, and restores the selection on reload', async ({
  page,
}) => {
  await page.goto('/')
  const projects = page.locator('#category-projects')
  await expect(projects.locator('li')).toHaveText([
    'Home Server',
    'Travel',
    'Website Redesign',
  ])

  await projects
    .locator('li', { hasText: 'Travel' })
    .getByRole('button')
    .click()

  // The contents view replaces the tree; the open selection lives in the
  // URL hash so a reload can restore it.
  await expect(
    page.getByRole('heading', { name: 'Travel', exact: true }),
  ).toBeVisible()
  await expect(page.locator('#category-projects')).toHaveCount(0)
  expect(new URL(page.url()).hash).toBe('#/projects/travel')

  // Files from both Providers arrive as plain download links; the view
  // never fetches bodies. The titles carry each Provider's own spelling.
  await expect(
    page.getByRole('link', { name: 'Travel Checklist', exact: true }),
  ).toHaveAttribute(
    'href',
    '/api/v1/projects/travel/files/alpha/Files/Checklist.pdf',
  )
  await expect(
    page.getByRole('link', { name: 'travel Checklist', exact: true }),
  ).toHaveAttribute(
    'href',
    '/api/v1/projects/travel/files/beta/Files/Checklist.pdf',
  )
  await expect(page.getByText('687 bytes')).toHaveCount(2)

  // The download link is a real route, verified over HTTP through the
  // same-origin proxy: it serves the file as an attachment, not a body
  // read by the contents view.
  const download = await page.request.get(
    '/api/v1/projects/travel/files/alpha/Files/Checklist.pdf',
  )
  expect(download.status()).toBe(200)
  expect(download.headers()['content-type']).toBe('application/pdf')
  expect(download.headers()['content-disposition']).toBe(
    // The download's filename is independent of the item's relative path.
    'attachment; filename="sample-checklist.pdf"',
  )
  const body = await download.body()
  expect(body).toHaveLength(687)
  // A genuinely valid PDF, not placeholder text: it opens in any viewer.
  expect(body.subarray(0, 5).toString()).toBe('%PDF-')

  // Notes are metadata only: title, path, and contributing Provider.
  await expect(page.getByText('Notes (4)')).toBeVisible()
  await expect(page.getByText('Notes/Index.md')).toHaveCount(2)

  // Tasks render as trees: one list per Provider, nested subtasks included.
  await expect(page.getByText('Tasks (6)')).toBeVisible()
  await expect(page.getByText('Travel Tasks · Alpha')).toBeVisible()
  await expect(page.getByText('travel Tasks · Beta')).toBeVisible()
  await expect(page.getByText('First step')).toHaveCount(2)
  await expect(page.getByText('due 2024-03-01')).toHaveCount(2)
  await expect(page.getByText('Nested detail')).toHaveCount(2)
  await expect(page.getByText('Second step')).toHaveCount(2)

  // Reload restores the active selection and reads it fresh.
  await page.reload()
  await expect(
    page.getByRole('heading', { name: 'Travel', exact: true }),
  ).toBeVisible()
  await expect(
    page.getByRole('link', { name: 'Travel Checklist', exact: true }),
  ).toBeVisible()

  // Closing returns to the tree and clears the hash.
  await page.getByRole('button', { name: /All categories/ }).click()
  await expect(projects.locator('li')).toHaveText([
    'Home Server',
    'Travel',
    'Website Redesign',
  ])
  expect(new URL(page.url()).hash).toBe('')
})

/**
 * Confirmed absence and explicit emptiness must stay distinct: the first
 * says every Provider answered that the entity does not exist, the second
 * says presence is confirmed but the contents are none. The contents
 * route is intercepted so one test can flip the stream between the two
 * shapes and prove each open reads fresh: close, then reopen.
 */
test('shows confirmed absence and explicit emptiness distinctly', async ({
  page,
}) => {
  const start = {
    type: 'start',
    providers: [
      { id: 'alpha', displayName: 'Alpha', sourceAppName: 'PARA Sample' },
    ],
  }
  const result = {
    type: 'provider',
    providerId: 'alpha',
    status: 'absent',
    files: [],
    notes: [],
    taskLists: [],
    errors: [],
  }
  // The handler reads this at request time, so flipping it between opens
  // changes what the next read answers.
  let stream: Record<string, unknown>[] = [
    start,
    result,
    { type: 'end', status: 'absent' },
  ]
  await page.route('**/api/v1/projects/travel', (route) =>
    route.fulfill({
      status: 200,
      headers: {
        'content-type': 'application/x-ndjson',
        'cache-control': 'no-store',
      },
      body: stream.map((line) => JSON.stringify(line)).join('\n') + '\n',
    }),
  )

  await page.goto('/')
  await page
    .locator('#category-projects li', { hasText: 'Travel' })
    .getByRole('button')
    .click()

  // Confirmed absence: no Provider reports the entity.
  await expect(
    page.getByText('No Provider reports this entity.'),
  ).toBeVisible()

  // Flip the stream to explicit emptiness; the next open reads it fresh.
  stream = [start, { ...result, status: 'success' }, { type: 'end', status: 'success' }]
  await page.getByRole('button', { name: /All categories/ }).click()
  await page
    .locator('#category-projects li', { hasText: 'Travel' })
    .getByRole('button')
    .click()

  await expect(
    page.getByText('This entity has no files, notes, or tasks.'),
  ).toBeVisible()
  await expect(
    page.getByText('No Provider reports this entity.'),
  ).toHaveCount(0)
})