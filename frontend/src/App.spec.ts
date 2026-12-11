/**
 * Behavior tests for the bootstrap smoke-read page (App.vue) at the
 * component's observable boundary: the rendered smoke-read outcome. The
 * network boundary (fetch) is stubbed with the response the REST contract
 * documents for a zero-Provider instance; everything else — stream parsing,
 * outcome classification, rendered result — is exercised for real.
 */

import { afterEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import App from './App.vue'

/** The documented zero-Provider stream: start line, then end line, both NDJSON. */
const ZERO_PROVIDER_STREAM =
  '{"type":"start","providers":[]}\n{"type":"end","status":"success"}\n'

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

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('smoke read of /api/v1/entities', () => {
  it('reports the documented zero-Provider stream as a successful read', async () => {
    stubFetch(200, ZERO_PROVIDER_STREAM)

    const wrapper = mount(App)
    await flushPromises()

    expect(wrapper.text()).toContain('Smoke read succeeded')
    expect(wrapper.text()).toContain(
      'Stream ended with status "success" and 0 Provider(s) selected.',
    )
    // The raw stream stays visible so the exact contract lines can be checked.
    expect(wrapper.text()).toContain('{"type":"start","providers":[]}')
    expect(wrapper.text()).toContain('{"type":"end","status":"success"}')
  })

  it('reports a failed HTTP response instead of parsing its body', async () => {
    stubFetch(500, 'not the stream')

    const wrapper = mount(App)
    await flushPromises()

    expect(wrapper.text()).toContain('Smoke read failed')
    expect(wrapper.text()).toContain('Request failed with HTTP 500.')
  })

  it('reports a stream that never reaches its end line as a failed read', async () => {
    stubFetch(200, '{"type":"start","providers":[]}\n')

    const wrapper = mount(App)
    await flushPromises()

    expect(wrapper.text()).toContain('Smoke read failed')
    expect(wrapper.text()).toContain('Stream ended without a start or end line.')
  })
})
