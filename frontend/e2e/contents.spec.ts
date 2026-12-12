/**
 * Browser journey for opening a PARA entity's contents (issue #23), through
 * the real development stack: the Vite server on 5173 proxies exact /api
 * paths to Litestar on 8000, so the browser and the API share one origin.
 *
 * The stack runs the sample Provider plugin (playwright.config.ts): both
 * Providers know the Travel project, so one open reads fresh contents from
 * every configured Provider — files as download links, notes as metadata,
 * task lists as trees. The contents view itself never fetches bodies; a
 * note title opens the read-only overlay, which reads that one body on
 * open (issue #25).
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

  // Notes are listed as metadata — title, path, and contributing
  // Provider — and each title opens the read-only overlay.
  await expect(page.getByText('Notes (4)')).toBeVisible()
  await expect(page.getByText('Notes/Index.md')).toHaveCount(2)

  // Opening a note reads its body over the note route and renders it:
  // the overlay shows the sample's deterministic Markdown, read-only.
  await page
    .getByRole('button', { name: 'Travel Index', exact: true })
    .click()
  const overlay = page.getByRole('dialog')
  await expect(
    overlay.getByRole('heading', { level: 1, name: 'Travel' }),
  ).toBeVisible()
  await expect(overlay).toContainText(
    'Deterministic sample body for Notes/Index.md.',
  )
  // The optional source link shows when the contributing Provider supplies
  // one; the sample does, deterministically.
  await expect(
    overlay.getByRole('link', { name: 'Open in source' }),
  ).toHaveAttribute('href', 'sample://notes/index')

  // An empty Markdown body is explicit emptiness, not absence.
  await page.keyboard.press('Escape')
  await expect(overlay).toHaveCount(0)
  await page.getByRole('button', { name: 'Travel Empty', exact: true }).click()
  await expect(page.getByRole('dialog')).toContainText('This note is empty.')
  await page.keyboard.press('Escape')

  // Reopening reads the body again — every open fetches fresh.
  await page
    .getByRole('button', { name: 'Travel Index', exact: true })
    .click()
  await expect(
    page
      .getByRole('dialog')
      .getByRole('heading', { level: 1, name: 'Travel' }),
  ).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(overlay).toHaveCount(0)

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

/**
 * The note overlay keeps a failed read and confirmed absence distinct:
 * the failure offers retry and recovers when the read succeeds; the
 * absence says the owning Provider confirmed the note does not exist,
 * with no retry — reading cannot bring it back. The note-body route is
 * intercepted so one test flips the answer between the three shapes.
 */
test('recovers a failed note read with retry and keeps absence distinct', async ({
  page,
}) => {
  // The handler reads this at request time, so flipping it between
  // attempts changes what the next read answers.
  let mode: 'fail' | 'absent' | 'ok' = 'fail'
  await page.route(
    '**/api/v1/projects/travel/notes/alpha/Notes/Index.md',
    (route) => {
      if (mode === 'fail') {
        return route.fulfill({
          status: 502,
          headers: { 'content-type': 'application/problem+json' },
          body: JSON.stringify({
            type: 'about:blank',
            title: 'Bad Gateway',
            status: 502,
            code: 'provider_read_failed',
            detail: 'The Provider could not complete the read.',
          }),
        })
      }
      if (mode === 'absent') {
        return route.fulfill({
          status: 404,
          headers: { 'content-type': 'application/problem+json' },
          body: JSON.stringify({
            type: 'about:blank',
            title: 'Not Found',
            status: 404,
            code: 'note_not_found',
            detail: 'The owning Provider confirmed the note does not exist.',
          }),
        })
      }
      return route.fulfill({
        status: 200,
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({
          markdown: '# Travel\n\nIntercepted body after recovery.\n',
        }),
      })
    },
  )

  await page.goto('/')
  await page
    .locator('#category-projects li', { hasText: 'Travel' })
    .getByRole('button')
    .click()

  // A failed read reports the failure and offers retry.
  await page
    .getByRole('button', { name: 'Travel Index', exact: true })
    .click()
  const overlay = page.getByRole('dialog')
  await expect(overlay).toContainText('The Provider could not complete the read.')
  await expect(overlay.getByRole('button', { name: 'Retry' })).toBeVisible()

  // Retry with the read now confirmed absent: absence, and no retry —
  // a failed read cannot be retried into a note that does not exist.
  mode = 'absent'
  await overlay.getByRole('button', { name: 'Retry' }).click()
  await expect(overlay).toContainText(
    'The owning Provider confirmed the note does not exist.',
  )
  await expect(
    overlay.getByRole('button', { name: 'Retry' }),
  ).toHaveCount(0)

  // Close, flip the read to succeed, and reopen: the fresh read renders
  // the body — reopening fetches again rather than replaying the failure.
  await page.keyboard.press('Escape')
  await expect(overlay).toHaveCount(0)
  mode = 'ok'
  await page
    .getByRole('button', { name: 'Travel Index', exact: true })
    .click()
  await expect(page.getByRole('dialog')).toContainText(
    'Intercepted body after recovery.',
  )
})