/**
 * Pure parsing tests for the /api/v1/entities NDJSON stream
 * (docs/openapi.yaml). The parser is the frontend's boundary with the REST
 * contract: it turns the documented stream text into typed lines and rejects
 * anything the contract does not document, with a message naming the line.
 */

import { describe, expect, it } from 'vitest'

import {
  StreamParseError,
  parseEntityStream,
  type EntityStream,
} from './stream'

function line(type: string, rest: Record<string, unknown>): string {
  return JSON.stringify({ type, ...rest })
}

const ALPHA_SUMMARY = {
  id: 'alpha',
  displayName: 'Alpha',
  sourceAppName: 'PARA Sample',
}
const GHOST_SUMMARY = { id: 'ghost', displayName: 'Ghost' }

const TRAVEL_ENTITY = {
  category: 'projects',
  entityRef: 'travel',
  name: 'Travel',
  contentsUrl: '/api/v1/projects/travel',
}

function stream(...lines: string[]): string {
  return lines.join('\n') + '\n'
}

describe('parseEntityStream', () => {
  it('parses the documented stream into typed lines', () => {
    const text = stream(
      line('start', { providers: [ALPHA_SUMMARY, GHOST_SUMMARY] }),
      line('provider', {
        providerId: 'alpha',
        status: 'success',
        entities: [TRAVEL_ENTITY],
        errors: [],
      }),
      line('end', { status: 'success' }),
    )

    const parsed: EntityStream = parseEntityStream(text)
    expect(parsed.providers).toEqual([ALPHA_SUMMARY, GHOST_SUMMARY])
    expect(parsed.results).toEqual([
      {
        providerId: 'alpha',
        status: 'success',
        entities: [TRAVEL_ENTITY],
        errors: [],
      },
    ])
    expect(parsed.end).toEqual({ status: 'success' })
  })

  it('keeps result lines in stream order (completion order)', () => {
    const text = stream(
      line('start', { providers: [ALPHA_SUMMARY] }),
      line('provider', {
        providerId: 'beta',
        status: 'failed',
        entities: [],
        errors: [
          {
            code: 'provider_unavailable',
            message: 'The Provider could not be loaded or initialized.',
          },
        ],
      }),
      line('provider', {
        providerId: 'alpha',
        status: 'success',
        entities: [],
        errors: [],
      }),
      line('end', { status: 'partial' }),
    )

    const parsed = parseEntityStream(text)
    expect(parsed.results.map((result) => result.providerId)).toEqual([
      'beta',
      'alpha',
    ])
    expect(parsed.results[0].errors[0]).toEqual({
      code: 'provider_unavailable',
      message: 'The Provider could not be loaded or initialized.',
    })
  })

  it('parses a scoped error entity', () => {
    const text = stream(
      line('start', { providers: [ALPHA_SUMMARY] }),
      line('provider', {
        providerId: 'alpha',
        status: 'partial',
        entities: [],
        errors: [
          {
            code: 'provider_contract_error',
            message: 'collision',
            entity: { category: 'projects', entityRef: 'twin' },
          },
        ],
      }),
      line('end', { status: 'partial' }),
    )

    const parsed = parseEntityStream(text)
    expect(parsed.results[0].errors[0].entity).toEqual({
      category: 'projects',
      entityRef: 'twin',
    })
  })

  it('ignores blank lines around the documented ones', () => {
    const text =
      '\n' +
      line('start', { providers: [] }) +
      '\n\n' +
      line('end', { status: 'success' }) +
      '\n'
    expect(parseEntityStream(text)).toEqual({
      providers: [],
      results: [],
      end: { status: 'success' },
    })
  })

  it('parses the zero-Provider stream', () => {
    expect(parseEntityStream(stream(line('start', { providers: [] }), line('end', { status: 'success' })))).toEqual({
      providers: [],
      results: [],
      end: { status: 'success' },
    })
  })

  it('rejects text that is not valid JSON, naming the line', () => {
    expect(() =>
      parseEntityStream(stream(line('start', { providers: [] }), 'not json\n', line('end', { status: 'success' }))),
    ).toThrow(StreamParseError)
    expect(() => parseEntityStream('not json')).toThrow('line 1 is not valid JSON')
  })

  it('rejects a stream without a start line', () => {
    expect(() => parseEntityStream(stream(line('end', { status: 'success' })))).toThrow(
      'stream ended without a start line',
    )
  })

  it('rejects a stream without an end line', () => {
    expect(() =>
      parseEntityStream(stream(line('start', { providers: [] }))),
    ).toThrow('stream ended without an end line')
  })

  it('rejects an unknown line type', () => {
    expect(() =>
      parseEntityStream(
        stream(
          line('start', { providers: [] }),
          line('bogus', {}),
          line('end', { status: 'success' }),
        ),
      ),
    ).toThrow('unknown line type')
  })

  it('rejects a start line without a providers array', () => {
    expect(() => parseEntityStream(stream('{"type":"start"}'))).toThrow(
      'missing required field "providers"',
    )
  })

  it('rejects a provider summary without an id', () => {
    expect(() =>
      parseEntityStream(
        stream(
          line('start', { providers: [{ displayName: 'Alpha' }] }),
          line('end', { status: 'success' }),
        ),
      ),
    ).toThrow('missing required field "id"')
  })

  it('rejects a result line with an undocumented status', () => {
    expect(() =>
      parseEntityStream(
        stream(
          line('start', { providers: [] }),
          line('provider', {
            providerId: 'alpha',
            status: 'absent',
            entities: [],
            errors: [],
          }),
          line('end', { status: 'success' }),
        ),
      ),
    ).toThrow('invalid status')
  })

  it('rejects an entity without a contentsUrl', () => {
    expect(() =>
      parseEntityStream(
        stream(
          line('start', { providers: [] }),
          line('provider', {
            providerId: 'alpha',
            status: 'success',
            entities: [{ category: 'projects', entityRef: 'travel', name: 'Travel' }],
            errors: [],
          }),
          line('end', { status: 'success' }),
        ),
      ),
    ).toThrow('missing required field "contentsUrl"')
  })

  it('rejects an entity in an undocumented category', () => {
    expect(() =>
      parseEntityStream(
        stream(
          line('start', { providers: [] }),
          line('provider', {
            providerId: 'alpha',
            status: 'success',
            entities: [
              {
                category: 'misc',
                entityRef: 'x',
                name: 'X',
                contentsUrl: '/api/v1/misc/x',
              },
            ],
            errors: [],
          }),
          line('end', { status: 'success' }),
        ),
      ),
    ).toThrow('invalid category')
  })

  it("rejects an end line with the list route's absent status", () => {
    expect(() =>
      parseEntityStream(stream(line('start', { providers: [] }), line('end', { status: 'absent' }))),
    ).toThrow('invalid status')
  })
})
