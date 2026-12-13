/**
 * Behavior tests for the browse page (App.vue) at the component's observable
 * boundary: the rendered category tree and the entity-contents view that
 * opens on selection. The network boundary (fetch) is stubbed with the
 * NDJSON stream text the REST contract documents — the same shapes the
 * backend streams for the sample Provider datasets — so stream parsing,
 * merging, and the rendered result are exercised for real.
 */

import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  flushPromises,
  mount,
  type DOMWrapper,
  type VueWrapper,
} from '@vue/test-utils'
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

interface ContentsResultFixture {
  providerId: string
  status?: string
  files?: Record<string, unknown>[]
  notes?: Record<string, unknown>[]
  taskLists?: Record<string, unknown>[]
  errors?: Record<string, unknown>[]
}

/** One documented contents stream: start, results, end. */
function contentsText(
  providers: Record<string, unknown>[],
  results: ContentsResultFixture[],
  endStatus: string,
): string {
  const lines = [
    { type: 'start', providers },
    ...results.map((result) => ({
      type: 'provider',
      providerId: result.providerId,
      status: result.status ?? 'success',
      files: result.files ?? [],
      notes: result.notes ?? [],
      taskLists: result.taskLists ?? [],
      errors: result.errors ?? [],
    })),
    { type: 'end', status: endStatus },
  ]
  return lines.map((line) => JSON.stringify(line)).join('\n') + '\n'
}

/** The list stream the contents tests share: alpha alone, the sample tree. */
const LIST_STREAM = streamText(
  [ALPHA_SUMMARY],
  [{ providerId: 'alpha', entities: ALPHA_ENTITIES }],
  'success',
)

/** Travel's contents as the backend streams them for the sample dataset. */
const TRAVEL_CONTENTS = contentsText(
  [ALPHA_SUMMARY],
  [
    {
      providerId: 'alpha',
      files: [
        {
          title: 'Travel Checklist',
          relativePath: 'Files/Checklist.pdf',
          downloadUrl: '/api/v1/projects/travel/files/alpha/Files/Checklist.pdf',
          sizeBytes: 687,
          mimeType: 'application/pdf',
        },
      ],
      notes: [
        {
          title: 'Travel Index',
          relativePath: 'Notes/Index.md',
          sourceUrl: 'sample://notes/index',
          bodyUrl: '/api/v1/projects/travel/notes/alpha/Notes/Index.md',
        },
      ],
      taskLists: [
        {
          name: 'Travel Tasks',
          tasks: [
            {
              title: 'First step',
              relativePath: 'Tasks/first-step.md',
              status: 'open',
              dueDate: '2024-03-01',
              children: [],
            },
          ],
        },
      ],
    },
  ],
  'success',
)

/** A second entity's contents, for the discard-stale-view test. */
const HEALTH_CONTENTS = contentsText(
  [ALPHA_SUMMARY],
  [
    {
      providerId: 'alpha',
      files: [
        {
          title: 'Health Plan',
          relativePath: 'Files/Plan.pdf',
          downloadUrl: '/api/v1/areas/health/files/alpha/Files/Plan.pdf',
        },
      ],
    },
  ],
  'success',
)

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

interface RouteStub {
  status?: number
  body: string
}

/**
 * Stub fetch with a response per URL, because opening an entity reads a
 * second route next to the list. An unrouted URL fails loudly instead of
 * answering with the wrong stream. Returns the mock for call assertions.
 */
function stubRoutes(routes: Record<string, string | RouteStub>) {
  const fetchMock = vi.fn(async (url: string) => {
    const route = routes[url]
    if (route === undefined) {
      throw new Error(`unexpected fetch ${url}`)
    }
    const status = typeof route === 'string' ? 200 : (route.status ?? 200)
    const body = typeof route === 'string' ? route : route.body
    return { ok: status >= 200 && status < 300, status, text: async () => body }
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

interface StubResponse {
  ok: boolean
  status: number
  text: () => Promise<string>
}

/** A fetch response whose body lands only when the test resolves it. */
function deferredResponse() {
  let resolve!: (response: StubResponse) => void
  const response = new Promise<StubResponse>((resolvePromise) => {
    resolve = resolvePromise
  })
  return {
    response,
    resolve: (body: string) =>
      resolve({ ok: true, status: 200, text: async () => body }),
  }
}

/** An entity fixture with the contentsUrl the stream contract requires. */
function withContentsUrl(
  entities: { category: string; entityRef: string; name: string }[],
): Record<string, unknown>[] {
  return entities.map((entity) => ({
    ...entity,
    contentsUrl: `/api/v1/${entity.category}/${entity.entityRef}`,
  }))
}

/**
 * A fetch response whose NDJSON body arrives line-by-line on demand — the
 * stream boundary progressive reads render against (issue #27).
 */
function progressiveResponse() {
  const encoder = new TextEncoder()
  let controller!: ReadableStreamDefaultController<Uint8Array>
  const body = new ReadableStream<Uint8Array>({
    start(c) {
      controller = c
    },
  })
  return {
    response: {
      ok: true,
      status: 200,
      body,
      text: async (): Promise<string> => '',
    },
    send(line: Record<string, unknown>): void {
      controller.enqueue(encoder.encode(JSON.stringify(line) + '\n'))
    },
    close(): void {
      controller.close()
    },
  }
}

/** The per-Provider retry button of one Provider, by display name. */
function retryButton(
  wrapper: VueWrapper,
  displayName: string,
): DOMWrapper<Element> {
  const button = wrapper.find(`button[aria-label="Retry ${displayName}"]`)
  expect(button.exists(), `retry button for ${displayName}`).toBe(true)
  return button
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

/** The button of one entity row, by display name. */
function entityButton(
  wrapper: VueWrapper,
  category: string,
  name: string,
): DOMWrapper<Element> {
  const button = wrapper
    .findAll(`#category-${category} li button`)
    .find((candidate) => candidate.text().trim() === name)
  expect(button, `entity ${name} in ${category}`).toBeDefined()
  return button!
}

/** The contents view's back-to-tree button. */
function closeButton(wrapper: VueWrapper): DOMWrapper<Element> {
  const button = wrapper
    .findAll('button')
    .find((candidate) => candidate.text().includes('All categories'))
  expect(button, 'contents close button').toBeDefined()
  return button!
}

afterEach(() => {
  vi.unstubAllGlobals()
  // jsdom keeps the URL across the tests of a file; a leftover selection
  // hash would leak into the next test's restore logic.
  window.history.replaceState(
    null,
    '',
    window.location.pathname + window.location.search,
  )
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

describe('progressive results and Provider retry (issue #27)', () => {
  it('renders each contribution as its result line arrives', async () => {
    const stream = progressiveResponse()
    vi.stubGlobal('fetch', vi.fn(async () => stream.response))
    const wrapper = mount(App)
    await flushPromises()

    // The start line names both Providers; nothing has been reported yet.
    stream.send({ type: 'start', providers: [ALPHA_SUMMARY, BETA_SUMMARY] })
    await flushPromises()
    expect(wrapper.text()).toContain('Loading entities…')
    expect(wrapper.text()).toContain('Alpha')
    expect(rows(wrapper, 'projects')).toEqual(['No entities in this category.'])
    // Retry stays out of the way while the stream is still reading.
    expect(wrapper.find('button[aria-label="Retry Alpha"]').exists()).toBe(
      false,
    )

    // beta's result lands first: its entities render before alpha's,
    // including beta's own spelling of travel.
    stream.send({
      type: 'provider',
      providerId: 'beta',
      status: 'success',
      entities: withContentsUrl(BETA_ENTITIES),
      errors: [],
    })
    await flushPromises()
    expect(rows(wrapper, 'archives')).toEqual(['2024 Backups'])
    expect(rows(wrapper, 'projects')).toEqual(['Home Server', 'travel'])

    // alpha's result lands; the merged tree gains its entities.
    stream.send({
      type: 'provider',
      providerId: 'alpha',
      status: 'success',
      entities: withContentsUrl(ALPHA_ENTITIES),
      errors: [],
    })
    await flushPromises()
    expect(rows(wrapper, 'projects')).toEqual([
      'Home Server',
      'Travel',
      'Website Redesign',
    ])

    // The end line completes the read: no more loading hint.
    stream.send({ type: 'end', status: 'success' })
    stream.close()
    await flushPromises()
    expect(wrapper.text()).not.toContain('Loading entities…')
  })

  it('retains an interrupted stream’s results and retries one Provider', async () => {
    const interrupted = progressiveResponse()
    const retry = progressiveResponse()
    const fetchMock = vi.fn(async (url: string) => {
      if (url === '/api/v1/entities') {
        return interrupted.response
      }
      if (url === '/api/v1/entities?providerId=alpha') {
        return retry.response
      }
      throw new Error(`unexpected fetch ${url}`)
    })
    vi.stubGlobal('fetch', fetchMock)

    const wrapper = mount(App)
    await flushPromises()

    // beta reports, then the connection drops: no end line.
    interrupted.send({
      type: 'start',
      providers: [ALPHA_SUMMARY, BETA_SUMMARY],
    })
    interrupted.send({
      type: 'provider',
      providerId: 'beta',
      status: 'success',
      entities: withContentsUrl(BETA_ENTITIES),
      errors: [],
    })
    interrupted.close()
    await flushPromises()

    // beta's contribution stays visible; the stream is interrupted.
    expect(rows(wrapper, 'archives')).toEqual(['2024 Backups'])
    expect(wrapper.text()).toContain('Stream interrupted')
    // alpha has no result: only alpha is retryable.
    expect(retryButton(wrapper, 'Alpha')).toBeDefined()
    expect(wrapper.find('button[aria-label="Retry Beta"]').exists()).toBe(false)

    await retryButton(wrapper, 'Alpha').trigger('click')
    await flushPromises()
    expect(retryButton(wrapper, 'Alpha').text()).toContain('Retrying…')

    retry.send({ type: 'start', providers: [ALPHA_SUMMARY] })
    retry.send({
      type: 'provider',
      providerId: 'alpha',
      status: 'success',
      entities: withContentsUrl(ALPHA_ENTITIES),
      errors: [],
    })
    retry.send({ type: 'end', status: 'success' })
    retry.close()
    await flushPromises()

    // alpha's entities merged in; beta's stayed; the retry read the one
    // Provider on its own, and the derived end cleared the notice.
    expect(rows(wrapper, 'projects')).toEqual([
      'Home Server',
      'Travel',
      'Website Redesign',
    ])
    expect(rows(wrapper, 'archives')).toEqual(['2024 Backups'])
    expect(wrapper.text()).not.toContain('Stream interrupted')
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/v1/entities?providerId=alpha',
    )
  })

  it('replaces the retried Provider’s contribution without restoring stale data', async () => {
    const first = progressiveResponse()
    const retry = progressiveResponse()
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        if (url === '/api/v1/entities') {
          return first.response
        }
        if (url === '/api/v1/entities?providerId=alpha') {
          return retry.response
        }
        throw new Error(`unexpected fetch ${url}`)
      }),
    )

    const wrapper = mount(App)
    await flushPromises()

    // A complete partial stream: alpha reported Travel with a scoped
    // error, beta failed.
    first.send({ type: 'start', providers: [ALPHA_SUMMARY, BETA_SUMMARY] })
    first.send({
      type: 'provider',
      providerId: 'alpha',
      status: 'partial',
      entities: withContentsUrl([
        { category: 'projects', entityRef: 'travel', name: 'Travel' },
      ]),
      errors: [
        { code: 'provider_contract_error', message: 'collision in travel' },
      ],
    })
    first.send({
      type: 'provider',
      providerId: 'beta',
      status: 'failed',
      entities: [],
      errors: [
        {
          code: 'provider_unavailable',
          message: 'The Provider could not be loaded or initialized.',
        },
      ],
    })
    first.send({ type: 'end', status: 'partial' })
    first.close()
    await flushPromises()

    expect(rows(wrapper, 'projects')).toEqual(['Travel'])
    expect(wrapper.text()).toContain('Stream ended with status "partial"')
    expect(wrapper.text()).toContain('alpha: collision in travel')

    // alpha re-read cleanly: the retry replaces its slot, so the retry
    // outcome stands in for the previous contribution.
    await retryButton(wrapper, 'Alpha').trigger('click')
    retry.send({ type: 'start', providers: [ALPHA_SUMMARY] })
    retry.send({
      type: 'provider',
      providerId: 'alpha',
      status: 'success',
      entities: withContentsUrl([
        { category: 'projects', entityRef: 'travel', name: 'Travel Plan' },
      ]),
      errors: [],
    })
    retry.send({ type: 'end', status: 'success' })
    retry.close()
    await flushPromises()

    // The replacement stands: the old row and alpha's scoped error are
    // gone, not restored. beta's failed result stays visible and
    // retryable, and the derived end is still partial.
    expect(rows(wrapper, 'projects')).toEqual(['Travel Plan'])
    expect(wrapper.text()).not.toContain('alpha: collision in travel')
    expect(wrapper.text()).toContain('Stream ended with status "partial"')
    expect(retryButton(wrapper, 'Beta')).toBeDefined()
    expect(wrapper.find('button[aria-label="Retry Alpha"]').exists()).toBe(
      false,
    )
  })

  it('keeps the previous result and reports a scoped error when a retry fails', async () => {
    const first = progressiveResponse()
    const fetchMock = vi.fn(async (url: string) => {
      if (url === '/api/v1/entities') {
        return first.response
      }
      if (url === '/api/v1/entities?providerId=beta') {
        return {
          ok: false,
          status: 502,
          text: async (): Promise<string> => '',
        }
      }
      throw new Error(`unexpected fetch ${url}`)
    })
    vi.stubGlobal('fetch', fetchMock)

    const wrapper = mount(App)
    await flushPromises()

    first.send({ type: 'start', providers: [ALPHA_SUMMARY, BETA_SUMMARY] })
    first.send({
      type: 'provider',
      providerId: 'alpha',
      status: 'success',
      entities: withContentsUrl(ALPHA_ENTITIES),
      errors: [],
    })
    first.send({
      type: 'provider',
      providerId: 'beta',
      status: 'failed',
      entities: [],
      errors: [
        {
          code: 'provider_unavailable',
          message: 'The Provider could not be loaded or initialized.',
        },
      ],
    })
    first.send({ type: 'end', status: 'partial' })
    first.close()
    await flushPromises()

    await retryButton(wrapper, 'Beta').trigger('click')
    await flushPromises()

    // The failed retry kept every previous result and reported the error
    // scoped to beta; the retry stays offered.
    expect(wrapper.text()).toContain(
      'Retry failed: Request failed with HTTP 502.',
    )
    expect(rows(wrapper, 'projects')).toContain('Travel')
    expect(wrapper.text()).toContain('Stream ended with status "partial"')
    expect(retryButton(wrapper, 'Beta')).toBeDefined()
  })

  it('reports an all-failed stream and offers each Provider for retry', async () => {
    stubFetch(
      200,
      streamText(
        [ALPHA_SUMMARY, BETA_SUMMARY],
        [
          {
            providerId: 'alpha',
            entities: [],
            status: 'failed',
            errors: [
              {
                code: 'provider_unavailable',
                message: 'The Provider could not be loaded or initialized.',
              },
            ],
          },
          {
            providerId: 'beta',
            entities: [],
            status: 'failed',
            errors: [
              {
                code: 'provider_timeout',
                message: 'The Provider did not answer within the read deadline.',
              },
            ],
          },
        ],
        'failed',
      ),
    )
    const wrapper = mount(App)
    await flushPromises()

    expect(wrapper.text()).toContain('Stream ended with status "failed"')
    expect(wrapper.text()).toContain(
      'alpha: The Provider could not be loaded or initialized.',
    )
    expect(wrapper.text()).toContain(
      'beta: The Provider did not answer within the read deadline.',
    )
    // Both Providers are retryable; nothing rendered from either.
    expect(retryButton(wrapper, 'Alpha')).toBeDefined()
    expect(retryButton(wrapper, 'Beta')).toBeDefined()
    expect(rows(wrapper, 'projects')).toEqual(['No entities in this category.'])
  })

  it('retains an interrupted contents stream and retries one Provider', async () => {
    const interrupted = progressiveResponse()
    const retry = progressiveResponse()
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        if (url === '/api/v1/entities') {
          return { ok: true, status: 200, text: async () => LIST_STREAM }
        }
        if (url === '/api/v1/projects/travel') {
          return interrupted.response
        }
        if (url === '/api/v1/projects/travel?providerId=ghost') {
          return retry.response
        }
        throw new Error(`unexpected fetch ${url}`)
      }),
    )
    const wrapper = mount(App)
    await flushPromises()

    await entityButton(wrapper, 'projects', 'Travel').trigger('click')
    await flushPromises()

    // alpha reports, then the connection drops: no end line.
    interrupted.send({
      type: 'start',
      providers: [ALPHA_SUMMARY, { id: 'ghost', displayName: 'Ghost' }],
    })
    interrupted.send({
      type: 'provider',
      providerId: 'alpha',
      status: 'success',
      files: [
        {
          title: 'Travel Checklist',
          relativePath: 'Files/Checklist.pdf',
          downloadUrl:
            '/api/v1/projects/travel/files/alpha/Files/Checklist.pdf',
        },
      ],
      notes: [],
      taskLists: [],
      errors: [],
    })
    interrupted.close()
    await flushPromises()

    // alpha's files stay visible; the stream is interrupted and claims no
    // absence.
    expect(wrapper.text()).toContain('Files (1)')
    expect(wrapper.text()).toContain('Stream interrupted')
    expect(wrapper.text()).not.toContain('No Provider reports this entity.')

    // Retrying Ghost replaces nothing of alpha's and clears the notice.
    await retryButton(wrapper, 'Ghost').trigger('click')
    retry.send({
      type: 'start',
      providers: [{ id: 'ghost', displayName: 'Ghost' }],
    })
    retry.send({
      type: 'provider',
      providerId: 'ghost',
      status: 'absent',
      files: [],
      notes: [],
      taskLists: [],
      errors: [],
    })
    retry.send({ type: 'end', status: 'absent' })
    retry.close()
    await flushPromises()

    expect(wrapper.text()).toContain('Files (1)')
    expect(wrapper.text()).not.toContain('Stream interrupted')
  })
})

describe('entity contents view', () => {
  it('opens an entity and renders its files, notes, and tasks', async () => {
    const fetchMock = stubRoutes({
      '/api/v1/entities': LIST_STREAM,
      '/api/v1/projects/travel': TRAVEL_CONTENTS,
    })
    const wrapper = mount(App)
    await flushPromises()

    await entityButton(wrapper, 'projects', 'Travel').trigger('click')
    await flushPromises()

    // The selection reads the documented contents route fresh.
    expect(fetchMock).toHaveBeenCalledWith('/api/v1/projects/travel')
    expect(wrapper.get('h2').text()).toBe('Travel')
    expect(wrapper.text()).toContain('Files (1)')
    expect(wrapper.get('a').attributes('href')).toBe(
      '/api/v1/projects/travel/files/alpha/Files/Checklist.pdf',
    )
    expect(wrapper.text()).toContain('687 bytes')
    expect(wrapper.text()).toContain('Notes (1)')
    expect(wrapper.text()).toContain('Notes/Index.md')
    expect(wrapper.text()).toContain('Tasks (1)')
    expect(wrapper.text()).toContain('First step')
    expect(wrapper.text()).toContain('due 2024-03-01')
    // The tree is replaced while the view is open.
    expect(wrapper.find('#category-projects').exists()).toBe(false)
  })

  it('shows a loading state until the contents read lands', async () => {
    const travel = deferredResponse()
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        if (url === '/api/v1/entities') {
          return { ok: true, status: 200, text: async () => LIST_STREAM }
        }
        if (url !== '/api/v1/projects/travel') {
          throw new Error(`unexpected fetch ${url}`)
        }
        return travel.response
      }),
    )
    const wrapper = mount(App)
    await flushPromises()

    await entityButton(wrapper, 'projects', 'Travel').trigger('click')
    expect(wrapper.text()).toContain('Loading contents…')

    travel.resolve(TRAVEL_CONTENTS)
    await flushPromises()
    expect(wrapper.text()).toContain('Files (1)')
  })

  it('shows confirmed absence distinctly from empty contents', async () => {
    stubRoutes({
      '/api/v1/entities': LIST_STREAM,
      '/api/v1/projects/travel': contentsText(
        [ALPHA_SUMMARY],
        [{ providerId: 'alpha', status: 'absent' }],
        'absent',
      ),
    })
    const wrapper = mount(App)
    await flushPromises()

    await entityButton(wrapper, 'projects', 'Travel').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('No Provider reports this entity.')
    expect(wrapper.text()).not.toContain('no files, notes, or tasks')
  })

  it('shows explicit emptiness when Providers confirm presence but no contents', async () => {
    stubRoutes({
      '/api/v1/entities': LIST_STREAM,
      '/api/v1/projects/travel': contentsText(
        [ALPHA_SUMMARY],
        [{ providerId: 'alpha' }],
        'success',
      ),
    })
    const wrapper = mount(App)
    await flushPromises()

    await entityButton(wrapper, 'projects', 'Travel').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain(
      'This entity has no files, notes, or tasks.',
    )
    expect(wrapper.text()).not.toContain('No Provider reports this entity.')
  })

  it('warns on a partial contents stream and names each failed Provider', async () => {
    stubRoutes({
      '/api/v1/entities': LIST_STREAM,
      '/api/v1/projects/travel': contentsText(
        [ALPHA_SUMMARY, { id: 'ghost', displayName: 'Ghost' }],
        [
          { providerId: 'alpha' },
          {
            providerId: 'ghost',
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
    })
    const wrapper = mount(App)
    await flushPromises()

    await entityButton(wrapper, 'projects', 'Travel').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('partial')
    expect(wrapper.text()).toContain(
      'ghost: The Provider could not be loaded or initialized.',
    )
  })

  it('retries a failed contents read', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        text: async () => LIST_STREAM,
      })
      .mockResolvedValueOnce({
        ok: false,
        status: 502,
        text: async () => '',
      })
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        text: async () => TRAVEL_CONTENTS,
      })
    vi.stubGlobal('fetch', fetchMock)

    const wrapper = mount(App)
    await flushPromises()

    await entityButton(wrapper, 'projects', 'Travel').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('Could not load contents')
    expect(wrapper.text()).toContain('Request failed with HTTP 502.')

    const retry = wrapper
      .findAll('button')
      .find((button) => button.text() === 'Retry')
    expect(retry).toBeDefined()
    await retry!.trigger('click')
    await flushPromises()

    expect(fetchMock).toHaveBeenCalledTimes(3)
    expect(wrapper.text()).toContain('Files (1)')
  })

  it('reads fresh on every open', async () => {
    const fetchMock = stubRoutes({
      '/api/v1/entities': LIST_STREAM,
      '/api/v1/projects/travel': TRAVEL_CONTENTS,
    })
    const wrapper = mount(App)
    await flushPromises()

    await entityButton(wrapper, 'projects', 'Travel').trigger('click')
    await flushPromises()
    await closeButton(wrapper).trigger('click')
    await flushPromises()
    await entityButton(wrapper, 'projects', 'Travel').trigger('click')
    await flushPromises()

    expect(
      fetchMock.mock.calls.filter(
        (call) => call[0] === '/api/v1/projects/travel',
      ),
    ).toHaveLength(2)
  })

  it('discards a stale contents view when the selection changes', async () => {
    const travel = deferredResponse()
    const health = deferredResponse()
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        if (url === '/api/v1/entities') {
          return { ok: true, status: 200, text: async () => LIST_STREAM }
        }
        if (url === '/api/v1/projects/travel') {
          return travel.response
        }
        if (url === '/api/v1/areas/health') {
          return health.response
        }
        throw new Error(`unexpected fetch ${url}`)
      }),
    )
    const wrapper = mount(App)
    await flushPromises()

    await entityButton(wrapper, 'projects', 'Travel').trigger('click')
    await flushPromises()

    // Close before the read lands, then open another entity.
    await closeButton(wrapper).trigger('click')
    await flushPromises()
    await entityButton(wrapper, 'areas', 'Health').trigger('click')
    await flushPromises()

    health.resolve(HEALTH_CONTENTS)
    await flushPromises()
    expect(wrapper.text()).toContain('Health Plan')

    // The stale Travel read lands late; the new view must not show it.
    travel.resolve(TRAVEL_CONTENTS)
    await flushPromises()
    expect(wrapper.text()).toContain('Health Plan')
    expect(wrapper.text()).not.toContain('Travel Checklist')
  })

  it('restores the open selection from the URL hash after a reload', async () => {
    window.location.hash = '#/projects/travel'
    stubRoutes({
      '/api/v1/entities': LIST_STREAM,
      '/api/v1/projects/travel': TRAVEL_CONTENTS,
    })
    const wrapper = mount(App)
    await flushPromises()

    expect(wrapper.get('h2').text()).toBe('Travel')
    expect(wrapper.text()).toContain('Files (1)')
  })

  it('restores the selection after a Retry that follows a failed first load', async () => {
    // A reload whose list read fails must not lose the hash selection:
    // the Retry re-reads, and the successful load honors the hash again.
    window.location.hash = '#/projects/travel'
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce({ ok: false, status: 500, text: async () => '' })
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        text: async () => LIST_STREAM,
      })
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        text: async () => TRAVEL_CONTENTS,
      })
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(App)
    await flushPromises()

    expect(wrapper.text()).toContain('Could not load entities')

    const retry = wrapper
      .findAll('button')
      .find((button) => button.text() === 'Retry')
    expect(retry).toBeDefined()
    await retry!.trigger('click')
    await flushPromises()

    expect(wrapper.get('h2').text()).toBe('Travel')
    expect(wrapper.text()).toContain('Files (1)')
  })

  it('drops a hash the tree no longer enumerates', async () => {
    window.location.hash = '#/projects/gone'
    const fetchMock = stubRoutes({ '/api/v1/entities': LIST_STREAM })
    const wrapper = mount(App)
    await flushPromises()

    expect(window.location.hash).toBe('')
    expect(rows(wrapper, 'projects')).toContain('Travel')
    expect(
      fetchMock.mock.calls.filter((call) => call[0] !== '/api/v1/entities'),
    ).toHaveLength(0)
  })

  it('returns to the tree and clears the hash on close', async () => {
    stubRoutes({
      '/api/v1/entities': LIST_STREAM,
      '/api/v1/projects/travel': TRAVEL_CONTENTS,
    })
    const wrapper = mount(App)
    await flushPromises()

    await entityButton(wrapper, 'projects', 'Travel').trigger('click')
    await flushPromises()
    expect(window.location.hash).toBe('#/projects/travel')

    await closeButton(wrapper).trigger('click')
    await flushPromises()
    expect(window.location.hash).toBe('')
    expect(rows(wrapper, 'projects')).toContain('Travel')
  })
})

describe('note overlay', () => {
  /** Travel's notes as the sample Provider lists them: an index and an empty. */
  const TRAVEL_NOTES_CONTENTS = contentsText(
    [ALPHA_SUMMARY],
    [
      {
        providerId: 'alpha',
        notes: [
          {
            title: 'Travel Index',
            relativePath: 'Notes/Index.md',
            sourceUrl: 'sample://notes/index',
            bodyUrl: '/api/v1/projects/travel/notes/alpha/Notes/Index.md',
          },
          {
            title: 'Travel Empty',
            relativePath: 'Notes/Empty.md',
            sourceUrl: 'sample://notes/empty',
            bodyUrl: '/api/v1/projects/travel/notes/alpha/Notes/Empty.md',
          },
        ],
      },
    ],
    'success',
  )

  /** The sample bodies the backend streams for those notes. */
  const NOTE_ROUTES: Record<string, string> = {
    '/api/v1/projects/travel/notes/alpha/Notes/Index.md': JSON.stringify({
      markdown: '# Travel\n\nDeterministic sample body for Notes/Index.md.\n',
    }),
    '/api/v1/projects/travel/notes/alpha/Notes/Empty.md': JSON.stringify({
      markdown: '',
    }),
  }

  function travelWithNotes() {
    return stubRoutes({
      '/api/v1/entities': LIST_STREAM,
      '/api/v1/projects/travel': TRAVEL_NOTES_CONTENTS,
      ...NOTE_ROUTES,
    })
  }

  async function openTravelNotes() {
    const wrapper = mount(App)
    await flushPromises()
    await entityButton(wrapper, 'projects', 'Travel').trigger('click')
    await flushPromises()
    return wrapper
  }

  function noteButton(wrapper: VueWrapper, title: string): DOMWrapper<Element> {
    const button = wrapper
      .findAll('button')
      .find((candidate) => candidate.text().trim() === title)
    expect(button, `note ${title}`).toBeDefined()
    return button!
  }

  it('opens a note and renders its Markdown body', async () => {
    const fetchMock = travelWithNotes()
    const wrapper = await openTravelNotes()

    await noteButton(wrapper, 'Travel Index').trigger('click')
    await flushPromises()

    // The overlay reads the owning Provider's body over the note route.
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/v1/projects/travel/notes/alpha/Notes/Index.md',
    )
    const overlay = wrapper.get('[role="dialog"]')
    expect(overlay.get('h2').text()).toBe('Travel Index')
    expect(overlay.get('h1').text()).toBe('Travel')
    expect(wrapper.text()).toContain(
      'Deterministic sample body for Notes/Index.md.',
    )
    // The sample supplies a source URL, so the overlay shows the link.
    const sourceLink = overlay
      .findAll('a')
      .find((link) => link.text() === 'Open in source')
    expect(sourceLink, 'source link').toBeDefined()
    expect(sourceLink!.attributes('href')).toBe('sample://notes/index')
    // The contents view stays behind the overlay.
    expect(wrapper.text()).toContain('Notes (2)')
  })

  it('renders an empty note body as explicit emptiness', async () => {
    travelWithNotes()
    const wrapper = await openTravelNotes()

    await noteButton(wrapper, 'Travel Empty').trigger('click')
    await flushPromises()

    expect(wrapper.get('[role="dialog"]').text()).toContain(
      'This note is empty.',
    )
  })

  it('reads the body again when a closed note is reopened', async () => {
    const fetchMock = travelWithNotes()
    const wrapper = await openTravelNotes()

    await noteButton(wrapper, 'Travel Index').trigger('click')
    await flushPromises()
    // Escape closes the overlay wherever focus sits: the listener lives
    // on the document (a detached mount never bubbles to it).
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await flushPromises()
    expect(wrapper.find('[role="dialog"]').exists()).toBe(false)

    await noteButton(wrapper, 'Travel Index').trigger('click')
    await flushPromises()

    const bodyReads = fetchMock.mock.calls.filter(
      (call) =>
        call[0] === '/api/v1/projects/travel/notes/alpha/Notes/Index.md',
    )
    expect(bodyReads).toHaveLength(2)
    expect(wrapper.get('[role="dialog"]').get('h1').text()).toBe('Travel')
  })

  it('keeps a confirmed-absent note distinct inside the overlay', async () => {
    stubRoutes({
      '/api/v1/entities': LIST_STREAM,
      '/api/v1/projects/travel': TRAVEL_NOTES_CONTENTS,
      '/api/v1/projects/travel/notes/alpha/Notes/Index.md': {
        status: 404,
        body: JSON.stringify({
          type: 'about:blank',
          title: 'Not Found',
          status: 404,
          code: 'note_not_found',
          detail: 'The owning Provider confirmed the note does not exist.',
        }),
      },
    })
    const wrapper = await openTravelNotes()

    await noteButton(wrapper, 'Travel Index').trigger('click')
    await flushPromises()

    expect(wrapper.get('[role="dialog"]').text()).toContain(
      'The owning Provider confirmed the note does not exist.',
    )
  })
})
