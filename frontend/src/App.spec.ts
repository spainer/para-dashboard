/**
 * Behavior tests for the browse page (App.vue) at the component's observable
 * boundary: the rendered category tree. The network boundary (fetch) is
 * stubbed with the NDJSON stream text the REST contract documents — the same
 * shapes the backend streams for the sample Provider datasets — so stream
 * parsing, merging, and the rendered result are exercised for real.
 */

import { afterEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import App from './App.vue'

/** The sample alpha dataset as the backend streams it (canonical refs). */
const ALPHA_ENTITIES = [
  { category: 'projects', entityRef: 'travel', name: 'Travel' },
  {
    category: 'projects',
    entityRef: '~d2Vic2l0ZSByZWRlc2lnbg',
    name: 'Website Redesign',
  },
  {
    category: 'areas',
    entityRef: '~Z3ltIG1lbWJlcnNoaXA',
    name: 'Gym Membership',
  },
  { category: 'areas', entityRef: 'health', name: 'Health' },
  {
    category: 'resources',
    entityRef: '~cmVjaXBlIGluZGV4',
    name: 'Recipe Index',
  },
]

/** The sample beta dataset: normalized names overlap with alpha's. */
const BETA_ENTITIES = [
  { category: 'projects', entityRef: 'travel', name: 'travel' },
  {
    category: 'projects',
    entityRef: '~aG9tZSBzZXJ2ZXI',
    name: 'Home Server',
  },
  {
    category: 'areas',
    entityRef: '~Z3ltIG1lbWJlcnNoaXA',
    name: 'gym  membership',
  },
  {
    category: 'resources',
    entityRef: '~cmVhZGluZyBsaXN0',
    name: 'Reading List',
  },
  {
    category: 'archives',
    entityRef: '~MjAyNCBiYWNrdXBz',
    name: '2024 Backups',
  },
]

const ALPHA_SUMMARY = {
  id: 'alpha',
  displayName: 'Alpha',
  sourceAppName: 'PARA Sample',
}
const BETA_SUMMARY = {
  id: 'beta',
  displayName: 'Beta',
  sourceAppName: 'PARA Sample',
}

interface ResultFixture {
  providerId: string
  entities: { category: string; entityRef: string; name: string }[]
  errors?: Record<string, unknown>[]
  status?: string
}

/** One documented NDJSON stream: start, results, end. */
function streamText(
  providers: Record<string, unknown>[],
  results: ResultFixture[],
  endStatus: string,
): string {
  const lines = [
    { type: 'start', providers },
    ...results.map((result) => ({
      type: 'provider',
      providerId: result.providerId,
      status: result.status ?? 'success',
      entities: result.entities.map((entity) => ({
        ...entity,
        contentsUrl: `/api/v1/${entity.category}/${entity.entityRef}`,
      })),
      errors: result.errors ?? [],
    })),
    { type: 'end', status: endStatus },
  ]
  return lines.map((line) => JSON.stringify(line)).join('\n') + '\n'
}

function stubFetch(status: number, body: string): void {
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => ({
      ok: status >= 200 && status < 300,
      status,
      text: async () => body,
    })),
  )
}

/** The rendered entity rows of one category, as display names. */
function rows(wrapper: VueWrapper, category: string): string[] {
  return wrapper
    .findAll(`#category-${category} li`)
    .map((row) => row.text().trim())
}

/** The contributor aria-labels of one entity row. */
function dots(wrapper: VueWrapper, category: string, name: string): string[] {
  const row = wrapper
    .findAll(`#category-${category} li`)
    .find((candidate) => candidate.text().trim() === name)
  expect(row, `row ${name} in ${category}`).toBeDefined()
  return row!
    .findAll('[role="img"]')
    .map((dot) => dot.attributes('aria-label') ?? '')
}

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('entity browse page', () => {
  it('renders the merged category tree from the configured Providers', async () => {
    // beta's result line arrives first: merging must not depend on order.
    stubFetch(
      200,
      streamText(
        [ALPHA_SUMMARY, BETA_SUMMARY],
        [
          { providerId: 'beta', entities: BETA_ENTITIES },
          { providerId: 'alpha', entities: ALPHA_ENTITIES },
        ],
        'success',
      ),
    )
    const wrapper = mount(App)
    await flushPromises()

    expect(wrapper.get('h1').text()).toBe('PARA Dashboard')
    // The Provider legend explains the contributor dots.
    expect(wrapper.text()).toContain('Alpha')
    expect(wrapper.text()).toContain('Beta')

    // Merged by (category, entityRef): Travel appears once, from both.
    expect(rows(wrapper, 'projects')).toEqual([
      'Home Server',
      'Travel',
      'Website Redesign',
    ])
    expect(wrapper.get('button[aria-controls="category-projects"]').text()).toContain(
      'Projects (3)',
    )
    expect(dots(wrapper, 'projects', 'Travel')).toEqual([
      'Contributed by Alpha',
      'Contributed by Beta',
    ])
    expect(dots(wrapper, 'projects', 'Home Server')).toEqual([
      'Contributed by Beta',
    ])

    // "gym  membership" normalizes onto "Gym Membership"; the lowest
    // Provider ID (alpha) supplies the display spelling.
    expect(rows(wrapper, 'areas')).toEqual(['Gym Membership', 'Health'])
    expect(dots(wrapper, 'areas', 'Gym Membership')).toEqual([
      'Contributed by Alpha',
      'Contributed by Beta',
    ])

    expect(rows(wrapper, 'resources')).toEqual(['Reading List', 'Recipe Index'])
    expect(rows(wrapper, 'archives')).toEqual(['2024 Backups'])
  })

  it('collapses and expands a category', async () => {
    stubFetch(
      200,
      streamText(
        [ALPHA_SUMMARY],
        [{ providerId: 'alpha', entities: ALPHA_ENTITIES }],
        'success',
      ),
    )
    const wrapper = mount(App)
    await flushPromises()

    const toggle = wrapper.get('button[aria-controls="category-projects"]')
    expect(toggle.attributes('aria-expanded')).toBe('true')

    await toggle.trigger('click')
    expect(toggle.attributes('aria-expanded')).toBe('false')
    expect(
      (wrapper.get('#category-projects').element as HTMLElement).style.display,
    ).toBe('none')

    await toggle.trigger('click')
    expect(toggle.attributes('aria-expanded')).toBe('true')
    expect(
      (wrapper.get('#category-projects').element as HTMLElement).style.display,
    ).toBe('')
  })

  it('reports the zero-Provider configuration', async () => {
    stubFetch(200, streamText([], [], 'success'))
    const wrapper = mount(App)
    await flushPromises()

    expect(wrapper.text()).toContain('No Providers are configured.')
    expect(rows(wrapper, 'projects')).toEqual(['No entities in this category.'])
  })

  it('warns when the stream ends partial and names each failed Provider', async () => {
    stubFetch(
      200,
      streamText(
        [ALPHA_SUMMARY, { id: 'ghost', displayName: 'Ghost' }],
        [
          { providerId: 'alpha', entities: ALPHA_ENTITIES },
          {
            providerId: 'ghost',
            entities: [],
            status: 'failed',
            errors: [
              {
                code: 'provider_unavailable',
                message: 'The Provider could not be loaded or initialized.',
              },
            ],
          },
        ],
        'partial',
      ),
    )
    const wrapper = mount(App)
    await flushPromises()

    expect(wrapper.text()).toContain('partial')
    expect(wrapper.text()).toContain(
      'ghost: The Provider could not be loaded or initialized.',
    )
    // The healthy Provider's entities still render.
    expect(rows(wrapper, 'projects')).toContain('Travel')
  })

  it('reports a failed request and retries on demand', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce({
        ok: false,
        status: 500,
        text: async () => '',
      })
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        text: async () =>
          streamText(
            [ALPHA_SUMMARY],
            [{ providerId: 'alpha', entities: ALPHA_ENTITIES }],
            'success',
          ),
      })
    vi.stubGlobal('fetch', fetchMock)

    const wrapper = mount(App)
    await flushPromises()

    expect(wrapper.text()).toContain('Could not load entities')
    expect(wrapper.text()).toContain('Request failed with HTTP 500.')

    const retry = wrapper
      .findAll('button')
      .find((button) => button.text() === 'Retry')
    expect(retry).toBeDefined()
    await retry!.trigger('click')
    await flushPromises()

    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(rows(wrapper, 'projects')).toContain('Travel')
  })

  it('reports a stream that violates the contract', async () => {
    stubFetch(200, 'not json\n')
    const wrapper = mount(App)
    await flushPromises()

    expect(wrapper.text()).toContain('Could not load entities')
    expect(wrapper.text()).toContain('not valid JSON')
  })
})
