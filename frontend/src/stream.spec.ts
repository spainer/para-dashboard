/**
 * Pure parsing tests for the /api/v1/entities and
 * /api/v1/{category}/{entityRef} NDJSON streams (docs/openapi.yaml). The
 * parsers are the frontend's boundary with the REST contract: they turn the
 * documented stream text into typed lines and reject anything the contract
 * does not document, with a message naming the line.
 */

import { describe, expect, it } from 'vitest'

import {
  StreamParseError,
  parseContentsStream,
  parseEntityStream,
  type ContentsStream,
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

// --------------------------------------------------------------------------
// Entity contents stream (GET /api/v1/{category}/{entityRef}).
// --------------------------------------------------------------------------

const TRAVEL_FILE = {
  title: 'Travel Checklist',
  relativePath: 'Files/Checklist.pdf',
  sourceUrl: 'sample://files/checklist',
  createdAt: '2024-01-15T09:30:00+00:00',
  lastModifiedAt: '2024-02-20T16:45:00+00:00',
  downloadUrl: '/api/v1/projects/travel/files/alpha/Files/Checklist.pdf',
  sizeBytes: 687,
  mimeType: 'application/pdf',
}

const TRAVEL_NOTE = {
  title: 'Travel Index',
  relativePath: 'Notes/Index.md',
  bodyUrl: '/api/v1/projects/travel/notes/alpha/Notes/Index.md',
}

const TRAVEL_TASK_LIST = {
  name: 'Travel Tasks',
  tasks: [
    {
      title: 'First step',
      relativePath: 'Tasks/first-step.md',
      status: 'open',
      dueDate: '2024-03-01',
      children: [
        {
          title: 'Nested detail',
          relativePath: 'Tasks/nested-detail.md',
          status: 'completed',
          children: [],
        },
      ],
    },
  ],
}

describe('parseContentsStream', () => {
  it('parses files, notes, and nested tasks into typed lines', () => {
    const text = stream(
      line('start', { providers: [ALPHA_SUMMARY, GHOST_SUMMARY] }),
      line('provider', {
        providerId: 'alpha',
        status: 'success',
        files: [TRAVEL_FILE],
        notes: [TRAVEL_NOTE],
        taskLists: [TRAVEL_TASK_LIST],
        errors: [],
      }),
      line('end', { status: 'success' }),
    )

    const parsed: ContentsStream = parseContentsStream(text)
    expect(parsed.providers).toEqual([ALPHA_SUMMARY, GHOST_SUMMARY])
    expect(parsed.results).toEqual([
      {
        providerId: 'alpha',
        status: 'success',
        files: [TRAVEL_FILE],
        notes: [TRAVEL_NOTE],
        taskLists: [TRAVEL_TASK_LIST],
        errors: [],
      },
    ])
    expect(parsed.end).toEqual({ status: 'success' })
  })

  it('keeps optional item fields absent unless the Provider reported them', () => {
    const text = stream(
      line('start', { providers: [ALPHA_SUMMARY] }),
      line('provider', {
        providerId: 'alpha',
        status: 'success',
        files: [
          {
            title: 'Plain data',
            relativePath: 'Files/Plain.bin',
            downloadUrl: '/api/v1/projects/travel/files/alpha/Files/Plain.bin',
          },
        ],
        notes: [],
        taskLists: [],
        errors: [],
      }),
      line('end', { status: 'success' }),
    )

    const parsed = parseContentsStream(text)
    expect(parsed.results[0].files[0]).toEqual({
      title: 'Plain data',
      relativePath: 'Files/Plain.bin',
      downloadUrl: '/api/v1/projects/travel/files/alpha/Files/Plain.bin',
    })
    expect('sizeBytes' in parsed.results[0].files[0]).toBe(false)
    expect('mimeType' in parsed.results[0].files[0]).toBe(false)
  })

  it('keeps result lines in stream order (completion order)', () => {
    const text = stream(
      line('start', { providers: [ALPHA_SUMMARY, GHOST_SUMMARY] }),
      line('provider', {
        providerId: 'alpha',
        status: 'success',
        files: [],
        notes: [],
        taskLists: [],
        errors: [],
      }),
      line('provider', {
        providerId: 'ghost',
        status: 'failed',
        files: [],
        notes: [],
        taskLists: [],
        errors: [
          {
            code: 'provider_timeout',
            message: 'The Provider did not answer in time.',
          },
        ],
      }),
      line('end', { status: 'partial' }),
    )

    const parsed = parseContentsStream(text)
    expect(parsed.results.map((result) => result.providerId)).toEqual([
      'alpha',
      'ghost',
    ])
    expect(parsed.end).toEqual({ status: 'partial' })
  })

  it('parses an absent result and the absent end status', () => {
    const text = stream(
      line('start', { providers: [ALPHA_SUMMARY] }),
      line('provider', {
        providerId: 'alpha',
        status: 'absent',
        files: [],
        notes: [],
        taskLists: [],
        errors: [],
      }),
      line('end', { status: 'absent' }),
    )

    const parsed = parseContentsStream(text)
    expect(parsed.results[0].status).toBe('absent')
    expect(parsed.end).toEqual({ status: 'absent' })
  })

  it('parses a section-scoped contents error', () => {
    const text = stream(
      line('start', { providers: [ALPHA_SUMMARY] }),
      line('provider', {
        providerId: 'alpha',
        status: 'partial',
        files: [],
        notes: [TRAVEL_NOTE],
        taskLists: [],
        errors: [
          {
            code: 'provider_read_failed',
            message: 'The notes section could not be read.',
            section: 'notes',
          },
        ],
      }),
      line('end', { status: 'partial' }),
    )

    const parsed = parseContentsStream(text)
    expect(parsed.results[0].errors[0]).toEqual({
      code: 'provider_read_failed',
      message: 'The notes section could not be read.',
      section: 'notes',
    })
  })

  it('rejects a contents result line with an undocumented status', () => {
    expect(() =>
      parseContentsStream(
        stream(
          line('start', { providers: [] }),
          line('provider', {
            providerId: 'alpha',
            status: 'bogus',
            files: [],
            notes: [],
            taskLists: [],
            errors: [],
          }),
          line('end', { status: 'success' }),
        ),
      ),
    ).toThrow('invalid status')
  })

  it('rejects a file without a downloadUrl', () => {
    expect(() =>
      parseContentsStream(
        stream(
          line('start', { providers: [] }),
          line('provider', {
            providerId: 'alpha',
            status: 'success',
            files: [{ title: 'Plain', relativePath: 'Files/Plain.bin' }],
            notes: [],
            taskLists: [],
            errors: [],
          }),
          line('end', { status: 'success' }),
        ),
      ),
    ).toThrow('missing required field "downloadUrl"')
  })

  it('rejects a note without a bodyUrl', () => {
    expect(() =>
      parseContentsStream(
        stream(
          line('start', { providers: [] }),
          line('provider', {
            providerId: 'alpha',
            status: 'success',
            files: [],
            notes: [{ title: 'Index', relativePath: 'Notes/Index.md' }],
            taskLists: [],
            errors: [],
          }),
          line('end', { status: 'success' }),
        ),
      ),
    ).toThrow('missing required field "bodyUrl"')
  })

  it('rejects a task without children', () => {
    expect(() =>
      parseContentsStream(
        stream(
          line('start', { providers: [] }),
          line('provider', {
            providerId: 'alpha',
            status: 'success',
            files: [],
            notes: [],
            taskLists: [
              {
                name: 'Tasks',
                tasks: [
                  { title: 'First', relativePath: 'Tasks/first.md', status: 'open' },
                ],
              },
            ],
            errors: [],
          }),
          line('end', { status: 'success' }),
        ),
      ),
    ).toThrow('missing required field "children"')
  })

  it('rejects a contents error with an undocumented section', () => {
    expect(() =>
      parseContentsStream(
        stream(
          line('start', { providers: [] }),
          line('provider', {
            providerId: 'alpha',
            status: 'partial',
            files: [],
            notes: [],
            taskLists: [],
            errors: [
              {
                code: 'provider_read_failed',
                message: 'unreadable',
                section: 'bodies',
              },
            ],
          }),
          line('end', { status: 'partial' }),
        ),
      ),
    ).toThrow('invalid section')
  })

  it('rejects a contents stream without an end line', () => {
    expect(() =>
      parseContentsStream(stream(line('start', { providers: [] }))),
    ).toThrow('stream ended without an end line')
  })
})
