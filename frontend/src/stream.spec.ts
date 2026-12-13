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
  contentsEndStatus,
  listEndStatus,
  parseContentsStream,
  parseEntityStream,
  readContentsStream,
  readEntityStream,
  type ContentsResult,
  type ContentsStatus,
  type ContentsStream,
  type EntityStream,
  type ProviderResult,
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

  it('keeps the results read so far when the stream has no end line', () => {
    const parsed = parseEntityStream(
      stream(
        line('start', { providers: [ALPHA_SUMMARY] }),
        line('provider', {
          providerId: 'alpha',
          status: 'success',
          entities: [TRAVEL_ENTITY],
          errors: [],
        }),
      ),
    )
    expect(parsed.providers).toEqual([ALPHA_SUMMARY])
    expect(parsed.results).toEqual([
      {
        providerId: 'alpha',
        status: 'success',
        entities: [TRAVEL_ENTITY],
        errors: [],
      },
    ])
    expect(parsed.end).toBeUndefined()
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

  it('keeps the results read so far when the contents stream has no end line', () => {
    const parsed = parseContentsStream(
      stream(
        line('start', { providers: [ALPHA_SUMMARY] }),
        line('provider', {
          providerId: 'alpha',
          status: 'success',
          files: [],
          notes: [],
          taskLists: [],
          errors: [],
        }),
      ),
    )
    expect(parsed.providers).toEqual([ALPHA_SUMMARY])
    expect(parsed.results).toEqual([
      {
        providerId: 'alpha',
        status: 'success',
        files: [],
        notes: [],
        taskLists: [],
        errors: [],
      },
    ])
    expect(parsed.end).toBeUndefined()
  })
})

// --------------------------------------------------------------------------
// Progressive reading (issue #27).
// --------------------------------------------------------------------------

function byteStream(chunks: Uint8Array[]): ReadableStream<Uint8Array> {
  return new ReadableStream({
    start(controller) {
      for (const chunk of chunks) {
        controller.enqueue(chunk)
      }
      controller.close()
    },
  })
}

function responseOfBytes(chunks: Uint8Array[]) {
  return {
    body: byteStream(chunks),
    text: () =>
      Promise.reject(new Error('the reader must not fall back to text()')),
  }
}

function responseOf(chunks: string[]) {
  const encoder = new TextEncoder()
  return responseOfBytes(chunks.map((chunk) => encoder.encode(chunk)))
}

describe('readEntityStream', () => {
  it('reports a snapshot after every parsed line', async () => {
    const snapshots: EntityStream[] = []
    const result = await readEntityStream(
      responseOf([
        line('start', { providers: [ALPHA_SUMMARY, GHOST_SUMMARY] }) + '\n',
        line('provider', {
          providerId: 'ghost',
          status: 'failed',
          entities: [],
          errors: [
            {
              code: 'provider_unavailable',
              message: 'The Provider could not be loaded or initialized.',
            },
          ],
        }) + '\n',
        line('provider', {
          providerId: 'alpha',
          status: 'success',
          entities: [TRAVEL_ENTITY],
          errors: [],
        }) + '\n',
        line('end', { status: 'partial' }) + '\n',
      ]),
      (snapshot) => snapshots.push(snapshot),
    )

    expect(result.end).toEqual({ status: 'partial' })
    expect(snapshots).toHaveLength(4)
    expect(snapshots[0]).toEqual({
      providers: [ALPHA_SUMMARY, GHOST_SUMMARY],
      results: [],
      end: undefined,
    })
    expect(snapshots[1].results.map((entry) => entry.providerId)).toEqual(['ghost'])
    expect(snapshots[1].end).toBeUndefined()
    expect(snapshots[2].results.map((entry) => entry.providerId)).toEqual([
      'ghost',
      'alpha',
    ])
    expect(snapshots[3].end).toEqual({ status: 'partial' })
  })

  it('reassembles lines split across chunks, including multi-byte characters', async () => {
    const text = stream(
      line('start', { providers: [ALPHA_SUMMARY] }),
      line('provider', {
        providerId: 'alpha',
        status: 'success',
        entities: [{ ...TRAVEL_ENTITY, name: 'Travel — été' }],
        errors: [],
      }),
      line('end', { status: 'success' }),
    )
    const bytes = new TextEncoder().encode(text)
    // Split every 7 bytes so lines and multi-byte characters break
    // mid-chunk; the reader must not corrupt or drop any of them.
    const chunks: Uint8Array[] = []
    for (let index = 0; index < bytes.length; index += 7) {
      chunks.push(bytes.slice(index, index + 7))
    }

    const result = await readEntityStream(responseOfBytes(chunks))
    expect(result.results[0].entities[0].name).toBe('Travel — été')
    expect(result.end).toEqual({ status: 'success' })
  })

  it('resolves with the results read so far when the stream has no end line', async () => {
    const result = await readEntityStream(
      responseOf([
        line('start', { providers: [ALPHA_SUMMARY] }) + '\n',
        line('provider', {
          providerId: 'alpha',
          status: 'success',
          entities: [],
          errors: [],
        }) + '\n',
      ]),
    )
    expect(result.providers).toEqual([ALPHA_SUMMARY])
    expect(result.results).toHaveLength(1)
    expect(result.end).toBeUndefined()
  })

  it('rejects a malformed line after reporting the lines parsed so far', async () => {
    const snapshots: EntityStream[] = []
    await expect(
      readEntityStream(
        responseOf([
          line('start', { providers: [ALPHA_SUMMARY] }) + '\n',
          'not json\n',
        ]),
        (snapshot) => snapshots.push(snapshot),
      ),
    ).rejects.toThrow('line 2 is not valid JSON')
    expect(snapshots).toHaveLength(1)
  })

  it('falls back to the whole text when the response has no readable body', async () => {
    const text = stream(
      line('start', { providers: [] }),
      line('end', { status: 'success' }),
    )
    const result = await readEntityStream({
      body: null,
      text: () => Promise.resolve(text),
    })
    expect(result).toEqual({ providers: [], results: [], end: { status: 'success' } })
  })
})

describe('readContentsStream', () => {
  it('reports a snapshot after every parsed line', async () => {
    const snapshots: ContentsStream[] = []
    const result = await readContentsStream(
      responseOf([
        line('start', { providers: [ALPHA_SUMMARY] }) + '\n',
        line('provider', {
          providerId: 'alpha',
          status: 'success',
          files: [],
          notes: [],
          taskLists: [],
          errors: [],
        }) + '\n',
        line('end', { status: 'success' }) + '\n',
      ]),
      (snapshot) => snapshots.push(snapshot),
    )

    expect(result.end).toEqual({ status: 'success' })
    expect(snapshots).toHaveLength(3)
    expect(snapshots[1].results).toEqual([
      {
        providerId: 'alpha',
        status: 'success',
        files: [],
        notes: [],
        taskLists: [],
        errors: [],
      },
    ])
    expect(snapshots[1].end).toBeUndefined()
  })
})

describe('listEndStatus', () => {
  function result(
    providerId: string,
    status: ProviderResult['status'],
  ): ProviderResult {
    return { providerId, status, entities: [], errors: [] }
  }

  it('is success with no results or when every Provider succeeded', () => {
    expect(listEndStatus([])).toBe('success')
    expect(listEndStatus([result('a', 'success'), result('b', 'success')])).toBe(
      'success',
    )
  })

  it('is failed when every Provider failed', () => {
    expect(listEndStatus([result('a', 'failed'), result('b', 'failed')])).toBe(
      'failed',
    )
  })

  it('is partial for any other combination', () => {
    expect(listEndStatus([result('a', 'success'), result('b', 'failed')])).toBe(
      'partial',
    )
    expect(listEndStatus([result('a', 'partial')])).toBe('partial')
    expect(listEndStatus([result('a', 'failed'), result('b', 'partial')])).toBe(
      'partial',
    )
  })
})

describe('contentsEndStatus', () => {
  function result(
    providerId: string,
    status: ContentsStatus,
  ): ContentsResult {
    return {
      providerId,
      status,
      files: [],
      notes: [],
      taskLists: [],
      errors: [],
    }
  }

  it('is absent with no results', () => {
    expect(contentsEndStatus([])).toBe('absent')
  })

  it('is failed when every Provider failed', () => {
    expect(contentsEndStatus([result('a', 'failed')])).toBe('failed')
    expect(contentsEndStatus([result('a', 'failed'), result('b', 'failed')])).toBe(
      'failed',
    )
  })

  it('is partial when any Provider errored, even with others confirming absence', () => {
    expect(
      contentsEndStatus([result('a', 'partial'), result('b', 'absent')]),
    ).toBe('partial')
    expect(
      contentsEndStatus([result('a', 'failed'), result('b', 'success')]),
    ).toBe('partial')
  })

  it('is success when any Provider reported the entity', () => {
    expect(contentsEndStatus([result('a', 'success')])).toBe('success')
    expect(
      contentsEndStatus([result('a', 'success'), result('b', 'absent')]),
    ).toBe('success')
  })

  it('is absent when every Provider confirmed absence', () => {
    expect(
      contentsEndStatus([result('a', 'absent'), result('b', 'absent')]),
    ).toBe('absent')
  })
})
