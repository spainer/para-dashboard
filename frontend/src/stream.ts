/**
 * Parser for the ``GET /api/v1/entities`` NDJSON stream.
 *
 * The oracle is ``docs/openapi.yaml``: a start line listing the selected
 * Providers, one result line per Provider in completion order, and an end
 * line. This module is the frontend's boundary with that contract: it turns
 * the documented stream text into typed lines and rejects anything the
 * contract does not document, with a message naming the offending line.
 *
 * Issue #27 owns progressive rendering; this slice parses the whole stream
 * once the response text is complete.
 */

export type Category = 'projects' | 'areas' | 'resources' | 'archives'

/** Result and end status of the list stream (never ``absent``). */
export type ListStatus = 'success' | 'partial' | 'failed'

/** The Provider error codes documented in the contract. */
export type ProviderErrorCode =
  | 'provider_unavailable'
  | 'provider_timeout'
  | 'provider_read_failed'
  | 'provider_contract_error'

/** One Provider on the start line; ``sourceAppName`` is omitted when unknown. */
export interface ProviderSummary {
  id: string
  displayName: string
  sourceAppName?: string
}

/** One entity as reported by one Provider. */
export interface Entity {
  category: Category
  entityRef: string
  name: string
  contentsUrl: string
}

/** One enumeration error; ``entity`` appears only when it is scoped. */
export interface StreamError {
  code: ProviderErrorCode
  message: string
  entity?: { category: Category; entityRef: string }
}

/** One Provider's result line, in stream (completion) order. */
export interface ProviderResult {
  providerId: string
  status: ListStatus
  entities: Entity[]
  errors: StreamError[]
}

/** The fully parsed stream. */
export interface EntityStream {
  providers: ProviderSummary[]
  results: ProviderResult[]
  end: { status: ListStatus }
}

/** The stream text does not follow the documented contract. */
export class StreamParseError extends Error {
  constructor(message: string) {
    super(message)
    this.name = 'StreamParseError'
  }
}

const CATEGORIES = ['projects', 'areas', 'resources', 'archives'] as const
const RESULT_STATUSES = ['success', 'partial', 'failed'] as const
const END_STATUSES = ['success', 'partial', 'failed'] as const
const ERROR_CODES = [
  'provider_unavailable',
  'provider_timeout',
  'provider_read_failed',
  'provider_contract_error',
] as const

function fail(line: number, detail: string): never {
  throw new StreamParseError(`line ${line} ${detail}`)
}

function asObject(value: unknown, line: number): Record<string, unknown> {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) {
    fail(line, 'is not a JSON object')
  }
  return value as Record<string, unknown>
}

function requireField(
  object: Record<string, unknown>,
  name: string,
  line: number,
): unknown {
  if (!(name in object) || object[name] === undefined) {
    fail(line, `is missing required field "${name}"`)
  }
  return object[name]
}

function asString(value: unknown, field: string, line: number): string {
  if (typeof value !== 'string' || value === '') {
    fail(line, `has ${field} that is not a non-empty string`)
  }
  return value
}

function asArray(value: unknown, field: string, line: number): unknown[] {
  if (!Array.isArray(value)) {
    fail(line, `has ${field} that is not an array`)
  }
  return value
}

function asEnum<T extends string>(
  value: unknown,
  allowed: readonly T[],
  field: string,
  line: number,
): T {
  if (typeof value !== 'string' || !allowed.includes(value as T)) {
    fail(line, `has invalid ${field} ${JSON.stringify(value)}`)
  }
  return value as T
}

function parseProviderSummary(
  value: unknown,
  line: number,
): ProviderSummary {
  const object = asObject(value, line)
  const summary: ProviderSummary = {
    id: asString(requireField(object, 'id', line), 'id', line),
    displayName: asString(
      requireField(object, 'displayName', line),
      'displayName',
      line,
    ),
  }
  if (object.sourceAppName !== undefined) {
    summary.sourceAppName = asString(object.sourceAppName, 'sourceAppName', line)
  }
  return summary
}

function parseEntity(value: unknown, line: number): Entity {
  const object = asObject(value, line)
  return {
    category: asEnum(
      requireField(object, 'category', line),
      CATEGORIES,
      'category',
      line,
    ),
    entityRef: asString(
      requireField(object, 'entityRef', line),
      'entityRef',
      line,
    ),
    name: asString(requireField(object, 'name', line), 'name', line),
    contentsUrl: asString(
      requireField(object, 'contentsUrl', line),
      'contentsUrl',
      line,
    ),
  }
}

function parseStreamError(value: unknown, line: number): StreamError {
  const object = asObject(value, line)
  const error: StreamError = {
    code: asEnum(
      requireField(object, 'code', line),
      ERROR_CODES,
      'code',
      line,
    ),
    message: asString(
      requireField(object, 'message', line),
      'message',
      line,
    ),
  }
  if (object.entity !== undefined) {
    const scoped = asObject(object.entity, line)
    error.entity = {
      category: asEnum(
        requireField(scoped, 'category', line),
        CATEGORIES,
        'category',
        line,
      ),
      entityRef: asString(
        requireField(scoped, 'entityRef', line),
        'entityRef',
        line,
      ),
    }
  }
  return error
}

function parseResult(value: unknown, line: number): ProviderResult {
  const object = asObject(value, line)
  return {
    providerId: asString(
      requireField(object, 'providerId', line),
      'providerId',
      line,
    ),
    status: asEnum(
      requireField(object, 'status', line),
      RESULT_STATUSES,
      'status',
      line,
    ),
    entities: asArray(
      requireField(object, 'entities', line),
      'entities',
      line,
    ).map((entity) => parseEntity(entity, line)),
    errors: asArray(
      requireField(object, 'errors', line),
      'errors',
      line,
    ).map((error) => parseStreamError(error, line)),
  }
}

/**
 * Parse the full stream text into typed lines. Blank lines are ignored;
 * every other line must be one of the three documented types, and a stream
 * must carry a start line and an end line.
 */
export function parseEntityStream(text: string): EntityStream {
  let providers: ProviderSummary[] | undefined
  let end: { status: ListStatus } | undefined
  const results: ProviderResult[] = []

  const lines = text.split('\n')
  for (let index = 0; index < lines.length; index += 1) {
    const line = index + 1
    const trimmed = lines[index].trim()
    if (trimmed === '') {
      continue
    }
    let parsed: unknown
    try {
      parsed = JSON.parse(trimmed)
    } catch {
      fail(line, 'is not valid JSON')
    }
    const object = asObject(parsed, line)
    const type = requireField(object, 'type', line)
    if (type === 'start') {
      if (providers !== undefined) {
        fail(line, 'repeats the start line')
      }
      providers = asArray(
        requireField(object, 'providers', line),
        'providers',
        line,
      ).map((provider) => parseProviderSummary(provider, line))
    } else if (type === 'provider') {
      results.push(parseResult(object, line))
    } else if (type === 'end') {
      if (end !== undefined) {
        fail(line, 'repeats the end line')
      }
      end = {
        status: asEnum(
          requireField(object, 'status', line),
          END_STATUSES,
          'status',
          line,
        ),
      }
    } else {
      fail(line, `has unknown line type ${JSON.stringify(type)}`)
    }
  }

  if (providers === undefined) {
    throw new StreamParseError('stream ended without a start line')
  }
  if (end === undefined) {
    // The contract treats a stream that ends without an end line as
    // interrupted: retain the results that arrived, and do not infer the
    // missing Providers' results or dashboard-wide absence. This slice
    // buffers the whole response before parsing (progressive rendering is
    // #27), so an interrupted stream fails the whole read here; retaining
    // partial results lands with #27.
    throw new StreamParseError('stream ended without an end line')
  }
  return { providers, results, end }
}
