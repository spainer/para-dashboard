/**
 * Browser journey for the entity browse milestone (issue #22), through the
 * real development stack: the Vite server on 5173 proxies exact /api paths
 * to Litestar on 8000, so the browser and the API share one origin.
 *
 * The stack runs the sample Provider plugin (playwright.config.ts): two
 * Providers whose normalized entity names overlap, so the rendered tree must
 * be merged — "Travel"/"travel" and "Gym Membership"/"gym  membership" each
 * collapse to one row with two contributor dots, spelled by the lowest
 * Provider ID.
 */

import { expect, test } from '@playwright/test'

test('browses the merged PARA category tree from configured Providers', async ({
  page,
}) => {
  await page.goto('/')

  await expect(
    page.getByRole('heading', { name: 'PARA Dashboard' }),
  ).toBeVisible()

  // The Provider legend explains the contributor dots.
  await expect(page.getByText('Alpha', { exact: true })).toBeVisible()
  await expect(page.getByText('Beta', { exact: true })).toBeVisible()

  // Projects: alpha's "Travel" and beta's "travel" merge into one row,
  // sorted by display name, spelled by the lowest Provider ID (alpha).
  await expect(
    page.getByRole('button', { name: /Projects \(3\)/ }),
  ).toBeVisible()
  const projects = page.locator('#category-projects')
  await expect(projects.locator('li')).toHaveText([
    'Home Server',
    'Travel',
    'Website Redesign',
  ])

  const travel = projects.locator('li', { hasText: 'Travel' })
  await expect(travel.getByRole('img')).toHaveCount(2)
  await expect(travel.getByRole('img').first()).toHaveAttribute(
    'aria-label',
    'Contributed by Alpha',
  )
  await expect(travel.getByRole('img').nth(1)).toHaveAttribute(
    'aria-label',
    'Contributed by Beta',
  )
  // An entity only beta reports carries one contributor dot.
  await expect(
    projects.locator('li', { hasText: 'Home Server' }).getByRole('img'),
  ).toHaveCount(1)

  // Areas: the doubled-space spelling merges onto alpha's "Gym Membership".
  const areas = page.locator('#category-areas')
  await expect(areas.locator('li')).toHaveText(['Gym Membership', 'Health'])
  await expect(
    areas.locator('li', { hasText: 'Gym Membership' }).getByRole('img'),
  ).toHaveCount(2)

  await expect(page.locator('#category-resources').locator('li')).toHaveText([
    'Reading List',
    'Recipe Index',
  ])
  await expect(page.locator('#category-archives').locator('li')).toHaveText([
    '2024 Backups',
  ])

  // Every Provider answered: no partial or failed warning on the page.
  await expect(page.getByText(/Stream ended/)).toHaveCount(0)

  // Categories collapse and expand.
  const projectsToggle = page.getByRole('button', {
    name: /Projects \(3\)/,
  })
  await expect(projectsToggle).toHaveAttribute('aria-expanded', 'true')
  await projectsToggle.click()
  await expect(projectsToggle).toHaveAttribute('aria-expanded', 'false')
  await expect(projects).toBeHidden()
  await projectsToggle.click()
  await expect(projects).toBeVisible()
})

/**
 * ADR-0001 requires unknown API paths to answer with the documented
 * problem shape instead of the SPA page. The browse journey replaced the
 * old smoke spec, so the assertion lives here, at the same browser
 * boundary the ADR names.
 */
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

/**
 * A Source App renaming and moving entities shows up on the next read:
 * the browse tree is a full re-read, so a replaced stream replaces the
 * whole tree. The second stream intercepts the entity route and reports
 * alpha only, with "Travel" renamed to "Travel Plan" and "Recipe Index"
 * moved from resources to areas — beta's rows and the Archives category
 * must disappear with beta's contribution.
 */
test('a re-read reflects renamed and moved entities', async ({ page }) => {
  await page.goto('/')
  const projects = page.locator('#category-projects')
  await expect(projects.locator('li')).toHaveText([
    'Home Server',
    'Travel',
    'Website Redesign',
  ])

  const entity = (
    category: string,
    name: string,
    entityRef: string,
  ): Record<string, unknown> => ({
    category,
    entityRef,
    name,
    contentsUrl: `/api/v1/${category}/${entityRef}`,
  })
  const renamedStream = [
    {
      type: 'start',
      providers: [
        { id: 'alpha', displayName: 'Alpha', sourceAppName: 'Sample Source' },
      ],
    },
    {
      type: 'provider',
      providerId: 'alpha',
      status: 'success',
      entities: [
        // "Travel" renamed; "Website Redesign" unchanged.
        entity('projects', 'Travel Plan', '~VHJhdmVsIFBsYW4'),
        entity('projects', 'Website Redesign', '~V2Vic2l0ZSBSZWRlc2lnbg'),
        // "Recipe Index" moved from resources to areas.
        entity('areas', 'Gym Membership', '~R3ltIE1lbWJlcnNoaXA'),
        entity('areas', 'Health', 'Health'),
        entity('areas', 'Recipe Index', '~UmVjaXBlIEluZGV4'),
      ],
      errors: [],
    },
    { type: 'end', status: 'success' },
  ]
  await page.route('**/api/v1/entities', (route) =>
    route.fulfill({
      status: 200,
      headers: {
        'content-type': 'application/x-ndjson',
        'cache-control': 'no-store',
      },
      body: renamedStream.map((line) => JSON.stringify(line)).join('\n') + '\n',
    }),
  )

  await page.reload()

  // The rename: the old row is gone, the new spelling in its place.
  await expect(projects.locator('li')).toHaveText([
    'Travel Plan',
    'Website Redesign',
  ])
  // The move: the entity now sits under areas, sorted by display name.
  await expect(page.locator('#category-areas').locator('li')).toHaveText([
    'Gym Membership',
    'Health',
    'Recipe Index',
  ])
  // The old home of the moved entity is empty, and so is the category
  // only the dropped Provider reported.
  await expect(
    page.getByRole('button', { name: /Resources \(0\)/ }),
  ).toBeVisible()
  await expect(page.locator('#category-resources')).toContainText(
    'No entities in this category.',
  )
  await expect(
    page.getByRole('button', { name: /Archives \(0\)/ }),
  ).toBeVisible()
  // The replaced stream dropped beta's contribution entirely.
  await expect(page.getByText('Beta', { exact: true })).toHaveCount(0)
})
