/**
 * Parsers for the NDJSON streams of ``GET /api/v1/entities`` and
 * ``GET /api/v1/{category}/{entityRef}``.
 *
 * The oracle is ``docs/openapi.yaml``: a start line listing the selected
 * Providers, one result line per Provider in completion order, and an end
 * line. This module is the frontend's boundary with that contract: it turns
 * the documented stream text into typed lines and rejects anything the
 * contract does not document, with a message naming the offending line.
 * The contents stream additionally distinguishes ``success``, ``partial``,
 * ``failed``, and confirmed ``absent`` on result and end lines.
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

export const CATEGORIES = ['projects', 'areas', 'resources', 'archives'] as const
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
      providers = parseStreamStart(object, line)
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

// --------------------------------------------------------------------------
// Entity contents stream (GET /api/v1/{category}/{entityRef}).
// --------------------------------------------------------------------------

/** Result and end status of the contents stream (``absent`` confirms absence). */
export type ContentsStatus = 'success' | 'partial' | 'failed' | 'absent'

/** The content kinds a scoped contents error can name. */
export type ContentsSection = 'files' | 'notes' | 'tasks'

/** The fields every contents item shares (the contract's ``Item``). */
export interface ContentsItem {
  title: string
  relativePath: string
  sourceUrl?: string
  createdAt?: string
  lastModifiedAt?: string
}

/** One contents file; ``downloadUrl`` opens the owning Provider's download. */
export interface ContentsFile extends ContentsItem {
  downloadUrl: string
  sizeBytes?: number
  mimeType?: string
}

/** One contents note; ``bodyUrl`` reads the owning Provider's Markdown. */
export interface ContentsNote extends ContentsItem {
  bodyUrl: string
}

/** One task; ``children`` holds its direct subtasks, in Provider order. */
export interface ContentsTask extends ContentsItem {
  status: 'open' | 'completed'
  dueDate?: string
  children: ContentsTask[]
}

/** One task list, in Provider order. */
export interface ContentsTaskList {
  name: string
  tasks: ContentsTask[]
}

/** One contents error; ``section`` appears only when it is scoped. */
export interface ContentsError {
  code: ProviderErrorCode
  message: string
  section?: ContentsSection
}

/** One Provider's contents result line, in stream (completion) order. */
export interface ContentsResult {
  providerId: string
  status: ContentsStatus
  files: ContentsFile[]
  notes: ContentsNote[]
  taskLists: ContentsTaskList[]
  errors: ContentsError[]
}

/** The fully parsed contents stream. */
export interface ContentsStream {
  providers: ProviderSummary[]
  results: ContentsResult[]
  end: { status: ContentsStatus }
}

const CONTENTS_STATUSES = ['success', 'partial', 'failed', 'absent'] as const
const CONTENTS_SECTIONS = ['files', 'notes', 'tasks'] as const
const TASK_STATUSES = ['open', 'completed'] as const

function asOptionalString(
  object: Record<string, unknown>,
  name: string,
  line: number,
): string | undefined {
  if (object[name] === undefined) {
    return undefined
  }
  return asString(object[name], name, line)
}

/** ``title`` and ``name`` carry no minLength in the contract, so any string
 * passes; the remaining fields keep the non-empty-string rule. */
function asAnyString(value: unknown, field: string, line: number): string {
  if (typeof value !== 'string') {
    fail(line, `has ${field} that is not a string`)
  }
  return value
}

function asOptionalSize(value: unknown, line: number): number | undefined {
  if (value === undefined) {
    return undefined
  }
  if (
    typeof value !== 'number' ||
    !Number.isInteger(value) ||
    value < 0 ||
    value > Number.MAX_SAFE_INTEGER
  ) {
    fail(line, 'has sizeBytes that is not a non-negative integer')
  }
  return value
}

function parseStreamStart(
  object: Record<string, unknown>,
  line: number,
): ProviderSummary[] {
  return asArray(requireField(object, 'providers', line), 'providers', line).map(
    (provider) => parseProviderSummary(provider, line),
  )
}

function parseContentsItem(
  object: Record<string, unknown>,
  line: number,
): ContentsItem {
  const item: ContentsItem = {
    title: asAnyString(requireField(object, 'title', line), 'title', line),
    relativePath: asString(
      requireField(object, 'relativePath', line),
      'relativePath',
      line,
    ),
  }
  const sourceUrl = asOptionalString(object, 'sourceUrl', line)
  if (sourceUrl !== undefined) {
    item.sourceUrl = sourceUrl
  }
  const createdAt = asOptionalString(object, 'createdAt', line)
  if (createdAt !== undefined) {
    item.createdAt = createdAt
  }
  const lastModifiedAt = asOptionalString(object, 'lastModifiedAt', line)
  if (lastModifiedAt !== undefined) {
    item.lastModifiedAt = lastModifiedAt
  }
  return item
}

function parseContentsFile(value: unknown, line: number): ContentsFile {
  const object = asObject(value, line)
  const file: ContentsFile = {
    ...parseContentsItem(object, line),
    downloadUrl: asString(
      requireField(object, 'downloadUrl', line),
      'downloadUrl',
      line,
    ),
  }
  const sizeBytes = asOptionalSize(object.sizeBytes, line)
  if (sizeBytes !== undefined) {
    file.sizeBytes = sizeBytes
  }
  const mimeType = asOptionalString(object, 'mimeType', line)
  if (mimeType !== undefined) {
    file.mimeType = mimeType
  }
  return file
}

function parseContentsNote(value: unknown, line: number): ContentsNote {
  const object = asObject(value, line)
  return {
    ...parseContentsItem(object, line),
    bodyUrl: asString(requireField(object, 'bodyUrl', line), 'bodyUrl', line),
  }
}

function parseContentsTask(value: unknown, line: number): ContentsTask {
  const object = asObject(value, line)
  const task: ContentsTask = {
    ...parseContentsItem(object, line),
    status: asEnum(
      requireField(object, 'status', line),
      TASK_STATUSES,
      'status',
      line,
    ),
    children: asArray(
      requireField(object, 'children', line),
      'children',
      line,
    ).map((child) => parseContentsTask(child, line)),
  }
  const dueDate = asOptionalString(object, 'dueDate', line)
  if (dueDate !== undefined) {
    task.dueDate = dueDate
  }
  return task
}

function parseContentsTaskList(
  value: unknown,
  line: number,
): ContentsTaskList {
  const object = asObject(value, line)
  return {
    name: asAnyString(requireField(object, 'name', line), 'name', line),
    tasks: asArray(requireField(object, 'tasks', line), 'tasks', line).map(
      (task) => parseContentsTask(task, line),
    ),
  }
}

function parseContentsError(
  value: unknown,
  line: number,
): ContentsError {
  const object = asObject(value, line)
  const error: ContentsError = {
    code: asEnum(
      requireField(object, 'code', line),
      ERROR_CODES,
      'code',
      line,
    ),
    message: asString(requireField(object, 'message', line), 'message', line),
  }
  if (object.section !== undefined) {
    error.section = asEnum(object.section, CONTENTS_SECTIONS, 'section', line)
  }
  return error
}

function parseContentsResult(
  value: unknown,
  line: number,
): ContentsResult {
  const object = asObject(value, line)
  return {
    providerId: asString(
      requireField(object, 'providerId', line),
      'providerId',
      line,
    ),
    status: asEnum(
      requireField(object, 'status', line),
      CONTENTS_STATUSES,
      'status',
      line,
    ),
    files: asArray(requireField(object, 'files', line), 'files', line).map(
      (file) => parseContentsFile(file, line),
    ),
    notes: asArray(requireField(object, 'notes', line), 'notes', line).map(
      (note) => parseContentsNote(note, line),
    ),
    taskLists: asArray(
      requireField(object, 'taskLists', line),
      'taskLists',
      line,
    ).map((taskList) => parseContentsTaskList(taskList, line)),
    errors: asArray(requireField(object, 'errors', line), 'errors', line).map(
      (error) => parseContentsError(error, line),
    ),
  }
}

/**
 * Parse a full contents stream into typed lines. Blank lines are ignored;
 * every other line must be one of the three documented types, and a stream
 * must carry a start line and an end line. The contents end status may be
 * ``absent`` — confirmed absence — which the list stream never carries.
 */
export function parseContentsStream(text: string): ContentsStream {
  let providers: ProviderSummary[] | undefined
  let end: { status: ContentsStatus } | undefined
  const results: ContentsResult[] = []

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
      providers = parseStreamStart(object, line)
    } else if (type === 'provider') {
      results.push(parseContentsResult(object, line))
    } else if (type === 'end') {
      if (end !== undefined) {
        fail(line, 'repeats the end line')
      }
      end = {
        status: asEnum(
          requireField(object, 'status', line),
          CONTENTS_STATUSES,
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
    // As the list parser: an interrupted stream fails the whole read here;
    // retaining partial results lands with #27.
    throw new StreamParseError('stream ended without an end line')
  }
  return { providers, results, end }
}
