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