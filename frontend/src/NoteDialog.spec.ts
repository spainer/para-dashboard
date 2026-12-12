/**
 * Behavior tests for the note overlay (NoteDialog.vue, issue #25) at its
 * observable boundary: the rendered dialog and the fetch of the note body.
 * The outcomes stay distinct — loaded, confirmed absent, failed with
 * retry — and every mount reads the body fresh.
 */

import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  flushPromises,
  mount,
  type DOMWrapper,
  type VueWrapper,
} from '@vue/test-utils'

import NoteDialog from './NoteDialog.vue'
import type { ContentsNote } from './stream'

const NOTE: ContentsNote = {
  title: 'Travel Index',
  relativePath: 'Notes/Index.md',
  bodyUrl: '/api/v1/projects/travel/notes/alpha/Notes/Index.md',
}

const NOTE_BODY = JSON.stringify({
  markdown: '# Travel\n\nDeterministic sample body for Notes/Index.md.\n',
})

/** One documented Problem document, as the backend returns it. */
function problem(status: number, code: string, detail: string): string {
  return JSON.stringify({
    type: 'about:blank',
    title: 'Not Found',
    status,
    code,
    detail,
  })
}

interface StubbedResponse {
  status: number
  body: string
}

/**
 * Stub fetch with a queue of responses; the last one repeats, so retry
 * tests queue a failure and a success. Returns the mock for call
 * assertions.
 */
function stubNoteFetch(responses: StubbedResponse[]) {
  const fetchMock = vi.fn(async () => {
    const index = Math.min(fetchMock.mock.calls.length - 1, responses.length - 1)
    const response = responses[index]!
    return {
      ok: response.status >= 200 && response.status < 300,
      status: response.status,
      text: async () => response.body,
    }
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

function dialog(wrapper: VueWrapper): DOMWrapper<Element> {
  return wrapper.find('[role="dialog"]')
}

function retryButton(
  wrapper: VueWrapper,
): DOMWrapper<HTMLButtonElement> | undefined {
  return wrapper
    .findAll('button')
    .find((button) => button.text() === 'Retry')
}

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('note overlay body read', () => {
  it('shows a loading state until the body lands, then renders it', async () => {
    let resolve!: (value: {
      ok: boolean
      status: number
      text: () => Promise<string>
    }) => void
    vi.stubGlobal(
      'fetch',
      vi.fn(() => new Promise((resolvePromise) => (resolve = resolvePromise))),
    )
    const wrapper = mount(NoteDialog, { props: { note: NOTE } })

    expect(wrapper.text()).toContain('Loading note…')
    expect(wrapper.find('h1').exists()).toBe(false)

    resolve({ ok: true, status: 200, text: async () => NOTE_BODY })
    await flushPromises()

    expect(wrapper.text()).not.toContain('Loading note…')
    expect(wrapper.get('h1').text()).toBe('Travel')
    expect(wrapper.text()).toContain('Deterministic sample body')
  })

  it('fetches the note body over the documented route once per mount', async () => {
    const fetchMock = stubNoteFetch([{ status: 200, body: NOTE_BODY }])
    const first = mount(NoteDialog, { props: { note: NOTE } })
    await flushPromises()
    expect(fetchMock).toHaveBeenCalledWith(NOTE.bodyUrl)
    first.unmount()

    const second = mount(NoteDialog, { props: { note: NOTE } })
    await flushPromises()
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })

  it('renders an empty Markdown string as explicit emptiness', async () => {
    stubNoteFetch([{ status: 200, body: JSON.stringify({ markdown: '' }) }])
    const wrapper = mount(NoteDialog, { props: { note: NOTE } })
    await flushPromises()

    expect(wrapper.text()).toContain('This note is empty.')
    expect(wrapper.find('h1').exists()).toBe(false)
    expect(retryButton(wrapper)).toBeUndefined()
  })

  it('keeps confirmed absence distinct from failure, without retry', async () => {
    stubNoteFetch([
      {
        status: 404,
        body: problem(
          404,
          'note_not_found',
          'The owning Provider confirmed the note does not exist.',
        ),
      },
    ])
    const wrapper = mount(NoteDialog, { props: { note: NOTE } })
    await flushPromises()

    expect(wrapper.text()).toContain(
      'The owning Provider confirmed the note does not exist.',
    )
    expect(wrapper.find('h1').exists()).toBe(false)
    // Absence cannot be retried into existence.
    expect(retryButton(wrapper)).toBeUndefined()
  })

  it('fails a broken read with retry, and recovers on Retry', async () => {
    const fetchMock = stubNoteFetch([
      {
        status: 502,
        body: problem(
          502,
          'provider_read_failed',
          'The owning Provider could not be read.',
        ),
      },
      { status: 200, body: NOTE_BODY },
    ])
    const wrapper = mount(NoteDialog, { props: { note: NOTE } })
    await flushPromises()

    expect(wrapper.text()).toContain('The owning Provider could not be read.')
    const retry = retryButton(wrapper)
    expect(retry).toBeDefined()

    await retry!.trigger('click')
    await flushPromises()

    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(wrapper.get('h1').text()).toBe('Travel')
    expect(retryButton(wrapper)).toBeUndefined()
  })

  it('falls back to the status line when an error body is not a Problem', async () => {
    stubNoteFetch([{ status: 502, body: 'gateway boom' }])
    const wrapper = mount(NoteDialog, { props: { note: NOTE } })
    await flushPromises()

    expect(wrapper.text()).toContain('Request failed with HTTP 502.')
    expect(retryButton(wrapper)).toBeDefined()
  })

  it('fails a 200 whose body violates the NoteBody contract', async () => {
    stubNoteFetch([{ status: 200, body: '{}' }])
    const wrapper = mount(NoteDialog, { props: { note: NOTE } })
    await flushPromises()

    expect(wrapper.text()).toContain('Response body is not a valid note body.')
    expect(retryButton(wrapper)).toBeDefined()
  })

  it('fails a network error with retry', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => Promise.reject(new Error('network down'))))
    const wrapper = mount(NoteDialog, { props: { note: NOTE } })
    await flushPromises()

    expect(wrapper.text()).toContain('network down')
    expect(retryButton(wrapper)).toBeDefined()
  })
})

describe('note overlay chrome', () => {
  it('labels the dialog with its note title', async () => {
    stubNoteFetch([{ status: 200, body: NOTE_BODY }])
    const wrapper = mount(NoteDialog, { props: { note: NOTE } })
    await flushPromises()

    const panel = dialog(wrapper)
    expect(panel.attributes('aria-modal')).toBe('true')
    const heading = panel.get('h2')
    expect(heading.text()).toBe('Travel Index')
    expect(heading.attributes('id')).toBe(panel.attributes('aria-labelledby'))
    expect(wrapper.text()).toContain('Notes/Index.md')
  })

  it('closes on Escape, the Close button, and a backdrop click', async () => {
    stubNoteFetch([{ status: 200, body: NOTE_BODY }])
    const wrapper = mount(NoteDialog, { props: { note: NOTE } })
    await flushPromises()

    // The dialog listens for Escape on the document, wherever focus
    // sits; dispatch it there (a detached mount never bubbles to it).
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    expect(wrapper.emitted('close')).toHaveLength(1)

    const close = wrapper
      .findAll('button')
      .find((button) => button.text() === 'Close')
    expect(close).toBeDefined()
    await close!.trigger('click')
    expect(wrapper.emitted('close')).toHaveLength(2)

    // The backdrop itself closes; a click inside the dialog does not.
    await wrapper.trigger('click')
    expect(wrapper.emitted('close')).toHaveLength(3)
    await dialog(wrapper).trigger('click')
    expect(wrapper.emitted('close')).toHaveLength(3)
  })

  it('closes on Escape even when focus fell outside the dialog', async () => {
    // Regression: Retry unmounts with the failed view, so focus leaves
    // the panel mid-interaction. Escape must still close the dialog —
    // the listener lives on the document, not the panel.
    stubNoteFetch([
      { status: 502, body: 'gateway boom' },
      { status: 200, body: NOTE_BODY },
    ])
    const wrapper = mount(NoteDialog, { props: { note: NOTE } })
    await flushPromises()

    await retryButton(wrapper)!.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('Travel')

    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    expect(wrapper.emitted('close')).toHaveLength(1)
  })

  it('moves focus into the dialog and restores it on close', async () => {
    stubNoteFetch([{ status: 200, body: NOTE_BODY }])
    const trigger = document.createElement('button')
    document.body.appendChild(trigger)
    trigger.focus()
    expect(document.activeElement).toBe(trigger)

    const wrapper = mount(NoteDialog, {
      props: { note: NOTE },
      attachTo: document.body,
    })
    expect(document.activeElement).toBe(dialog(wrapper).element)

    wrapper.unmount()
    expect(document.activeElement).toBe(trigger)
    trigger.remove()
  })

  it('shows the source link only when the note carries one', async () => {
    stubNoteFetch([{ status: 200, body: NOTE_BODY }])
    const without = mount(NoteDialog, { props: { note: NOTE } })
    await flushPromises()
    expect(without.find('a').exists()).toBe(false)
    without.unmount()

    const withSource = mount(NoteDialog, {
      props: { note: { ...NOTE, sourceUrl: 'obsidian://open?vault=para' } },
    })
    await flushPromises()
    const link = withSource.get('a')
    expect(link.attributes('href')).toBe('obsidian://open?vault=para')
    expect(link.attributes('target')).toBe('_blank')
    expect(link.text()).toBe('Open in source')
  })
})