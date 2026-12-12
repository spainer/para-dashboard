/**
 * Parser for the note renderer (issue #25). Turns Obsidian-flavored
 * Markdown text into a block/inline tree that MarkdownView.vue renders
 * without v-html, so no note content can ever become an executable node.
 *
 * Scope, deliberately small:
 * - standard Markdown blocks: ATX and setext headings, paragraphs, fenced
 *   and indented code, blockquotes, ordered/unordered/task lists (nested
 *   by indent), thematic breaks;
 * - standard inline nodes: strong, emphasis, strike, code spans, links,
 *   backslash escapes;
 * - unresolved Obsidian syntax ([[wiki links]], ![[embeds]], %%comments%%,
 *   ==highlights==, #tags, > [!callout] markers) stays legible literal
 *   text; the parser never tries to resolve it.
 *
 * Deliberately not supported (stays literal text): raw HTML, images
 * (![]() would fetch remote content), autolinks of bare URLs, tables,
 * link reference definitions. Only http, https, and mailto link
 * destinations become real anchors; anything else (relative vault paths,
 * javascript:, data:) stays text.
 *
 * List rules follow CommonMark: items of the same type (same bullet
 * char, or same ordered delimiter) continue one list at any indent of
 * 0--3 spaces; changing the char starts a new list; a thematic break
 * line is never a list item.
 *
 * Hand-rolled on purpose: see
 * docs/adr/0002-hand-rolled-markdown-parser.md — evaluate replacing
 * this parser with a library before extending its scope.
 */

export type InlineNode =
  | { kind: 'text'; text: string }
  | { kind: 'code'; text: string }
  | { kind: 'strong'; children: InlineNode[] }
  | { kind: 'emphasis'; children: InlineNode[] }
  | { kind: 'strike'; children: InlineNode[] }
  | { kind: 'link'; href: string; children: InlineNode[] }

export type MarkdownListItem = {
  /** Blocks of the item: paragraphs, or nested lists, after the marker. */
  blocks: MarkdownBlock[]
  /** Present only for task items: the checkbox state. */
  checked?: boolean
}

export type MarkdownBlock =
  | { kind: 'heading'; level: number; inline: InlineNode[] }
  | { kind: 'paragraph'; inline: InlineNode[] }
  | { kind: 'code'; text: string; language?: string }
  | { kind: 'blockquote'; children: MarkdownBlock[] }
  | {
      kind: 'list'
      ordered: boolean
      /** Omitted when the list starts at 1 (the rendered default). */
      start?: number
      items: MarkdownListItem[]
    }
  | { kind: 'rule' }

// ---------------------------------------------------------------------------
// Block parsing
// ---------------------------------------------------------------------------

const BULLET = /^([ \t]*)([*+-])([ \t]+)(.*)$/
const ORDERED = /^([ \t]*)(\d{1,9})([.)])([ \t]+)(.*)$/
const FENCE = /^([ \t]*)(`{3,}|~{3,})(.*)$/
const BLOCKQUOTE = /^([ \t]*)>[ \t]?(.*)$/
const RULE =
  /^([ \t]*)(?:\*[ \t]*){3,}$|^([ \t]*)(?:-[ \t]*){3,}$|^([ \t]*)(?:_[ \t]*){3,}$/
const ATX = /^([ \t]*)(#{1,6})(.*)$/
const SETEXT_H1 = /^[ \t]*=+[ \t]*$/
const SETEXT_H2 = /^[ \t]*-+[ \t]*$/
const INDENTED_CODE = /^ {4,}/
const TASK = /^\[([ xX])\][ \t]?(.*)$/

/** Width one leading tab occupies when expanding to spaces. */
const TAB = 4

/** Expand leading tabs to spaces, keeping column math uniform. */
function expandTabs(line: string): string {
  return line.replace(/^[ \t]+/, (prefix) =>
    prefix.replace(/\t/g, ' '.repeat(TAB)),
  )
}

/** Indent column of a line with leading tabs expanded. */
function expandedIndent(line: string): number {
  return /^[ \t]*/.exec(expandTabs(line))![0].length
}

type ListKind = {
  ordered: boolean
  /** Start number of an ordered list; 1 for bullet lists. */
  start: number
  /** Bullet char ("-", "+", "*") or ordered delimiter (".", ")"). */
  char: string
  indent: number
  /** Columns the marker and its spaces occupy. */
  markerLen: number
}

/** Identify the list a line starts: either marker kind, indent 0--3. */
function listKindFromLine(line: string): ListKind | null {
  const b = BULLET.exec(line)
  if (b && b[1]!.length <= 3) {
    return {
      ordered: false,
      start: 1,
      char: b[2]!,
      indent: b[1]!.length,
      markerLen: 1 + b[3]!.length,
    }
  }
  const o = ORDERED.exec(line)
  if (o && o[1]!.length <= 3) {
    return {
      ordered: true,
      start: Number(o[2]),
      char: o[3]!,
      indent: o[1]!.length,
      markerLen: o[2]!.length + 1 + o[4]!.length,
    }
  }
  return null
}

/**
 * Match a line as an item of an existing list: same kind and char, at an
 * indent of 0--3. Changing the bullet char or delimiter starts a new
 * list; indentation alone does not (CommonMark).
 */
function matchListMarker(line: string, kind: ListKind): ListKind | null {
  const m = kind.ordered ? ORDERED.exec(line) : BULLET.exec(line)
  if (!m || m[1]!.length > 3) return null
  const char = kind.ordered ? m[3]! : m[2]!
  if (char !== kind.char) return null
  return {
    ordered: kind.ordered,
    start: kind.ordered ? Number(m[2]) : 1,
    char,
    indent: m[1]!.length,
    markerLen: kind.ordered ? m[2]!.length + 1 + m[4]!.length : 1 + m[3]!.length,
  }
}

/**
 * Parse the list starting at lines[start]. Returns the list block and the
 * index of the first line after it, or null when no items parse.
 */
function parseListAt(
  lines: string[],
  start: number,
  kind: ListKind,
): { block: MarkdownBlock; next: number } | null {
  const items: MarkdownListItem[] = []
  let i = start
  while (i < lines.length) {
    const line = expandTabs(lines[i]!)
    if (line.trim() === '') {
      // Blank lines between items are allowed; the list continues only
      // when a marker of the same kind follows.
      let j = i
      while (j < lines.length && expandTabs(lines[j]!).trim() === '') j++
      const next = j < lines.length ? expandTabs(lines[j]!) : undefined
      if (next === undefined || RULE.test(next) || !matchListMarker(next, kind)) {
        break
      }
      i = j
      continue
    }
    // A thematic break line is never a list item.
    if (RULE.test(line)) break
    const marker = matchListMarker(line, kind)
    if (!marker) break

    // Collect this item's raw lines: the marker line plus every line
    // indented at least to the content column, until the next marker at
    // this level, a dedent, or a blank line.
    const contentIndent = marker.indent + marker.markerLen
    const raw: string[] = [line.slice(contentIndent)]
    i++
    while (i < lines.length) {
      const next = expandTabs(lines[i]!)
      if (next.trim() === '') {
        // Blank lines stay inside the item only when an indented
        // continuation line follows before the next marker.
        let j = i
        while (j < lines.length && expandTabs(lines[j]!).trim() === '') j++
        const look = j < lines.length ? expandTabs(lines[j]!) : undefined
        if (look !== undefined && expandedIndent(look) >= contentIndent) {
          raw.push(...Array(j - i).fill(''), look.slice(contentIndent))
          i = j + 1
          continue
        }
        break
      }
      if (expandedIndent(next) >= contentIndent) {
        raw.push(next.slice(contentIndent))
        i++
        continue
      }
      break
    }
    // First raw line: a task marker becomes the checkbox state.
    const first = raw[0] ?? ''
    const task = TASK.exec(first)
    if (task) {
      const item: MarkdownListItem = {
        checked: task[1]!.toLowerCase() === 'x',
        blocks: [],
      }
      const rest = task[2] ?? ''
      if (rest.trim() !== '' || raw.length > 1) {
        item.blocks = parseBlockLines([rest, ...raw.slice(1)])
      }
      items.push(item)
    } else {
      items.push({ blocks: parseBlockLines(raw) })
    }
  }
  if (items.length === 0) return null
  const block: MarkdownBlock = {
    kind: 'list',
    ordered: kind.ordered,
    items,
  }
  if (kind.ordered && kind.start !== 1) block.start = kind.start
  return { block, next: i }
}

/** True when a line opens a block that ends a lazy blockquote continuation. */
function startsOtherBlock(line: string): boolean {
  return (
    FENCE.test(line) ||
    RULE.test(line) ||
    ATX.test(line) ||
    listKindFromLine(line) !== null
  )
}

/**
 * Parse a sequence of lines into blocks. Used recursively for list item
 * bodies and blockquote contents.
 */
function parseBlockLines(lines: string[]): MarkdownBlock[] {
  const blocks: MarkdownBlock[] = []
  let i = 0
  let paragraph: string[] = []

  const flushParagraph = () => {
    if (paragraph.length > 0) {
      blocks.push({ kind: 'paragraph', inline: parseInline(paragraph.join('\n')) })
      paragraph = []
    }
  }

  while (i < lines.length) {
    const raw = lines[i]!
    const line = expandTabs(raw)

    if (line.trim() === '') {
      flushParagraph()
      i++
      continue
    }

    // Fenced code: the fence line itself decides the body and the close.
    const fence = FENCE.exec(line)
    if (fence && fence[1]!.length <= 3) {
      flushParagraph()
      const marker = fence[2]!
      const info = fence[3]!.trim()
      const body: string[] = []
      i++
      while (i < lines.length) {
        const candidate = expandTabs(lines[i]!)
        const close = FENCE.exec(candidate)
        if (
          close &&
          close[2]![0] === marker[0] &&
          close[2]!.length >= marker.length &&
          close[3]!.trim() === ''
        ) {
          i++
          break
        }
        body.push(lines[i]!)
        i++
      }
      const block: MarkdownBlock = { kind: 'code', text: body.join('\n') }
      if (info !== '') block.language = info
      blocks.push(block)
      continue
    }

    // Setext heading: an open paragraph underlined with = or -. Checked
    // before thematic breaks because "Title\n---" is an H2, not a rule.
    if (paragraph.length > 0) {
      if (SETEXT_H1.test(line)) {
        blocks.push({ kind: 'heading', level: 1, inline: parseInline(paragraph.join('\n')) })
        paragraph = []
        i++
        continue
      }
      if (SETEXT_H2.test(line)) {
        blocks.push({ kind: 'heading', level: 2, inline: parseInline(paragraph.join('\n')) })
        paragraph = []
        i++
        continue
      }
    }

    // Thematic break. Checked before list markers because "***" and
    // "---" would otherwise parse as list items.
    if (RULE.test(line)) {
      flushParagraph()
      blocks.push({ kind: 'rule' })
      i++
      continue
    }

    // ATX heading. The opening run needs 1--6 "#"; what follows must be
    // the end of the line, whitespace, or (for over-long runs) nothing:
    // "## Tight##" keeps the hashes as content, "####### x" is a
    // paragraph.
    const atx = ATX.exec(line)
    if (atx && atx[1]!.length <= 3 && (atx[3] === '' || /^[ \t]/.test(atx[3]))) {
      flushParagraph()
      const level = atx[2]!.length
      let inline: InlineNode[] = []
      // The whole remainder being a closing # sequence empties the
      // heading ("## #"); otherwise strip an optional closing sequence
      // that is preceded by whitespace.
      if (!/^[ \t]+#+[ \t]*$/.test(atx[3])) {
        const content = atx[3]!
          .replace(/^[ \t]+/, '')
          .replace(/[ \t]+$/, '')
          .replace(/[ \t]+#+[ \t]*$/, '')
        inline = parseInline(content)
      }
      blocks.push({ kind: 'heading', level, inline })
      i++
      continue
    }

    // Blockquote: strip one ">" per level and recurse.
    const quote = BLOCKQUOTE.exec(line)
    if (quote && quote[1]!.length <= 3) {
      flushParagraph()
      const inner: string[] = [quote[2]!]
      i++
      while (i < lines.length) {
        const next = expandTabs(lines[i]!)
        const again = BLOCKQUOTE.exec(next)
        if (again && again[1]!.length <= 3) {
          inner.push(again[2]!)
          i++
          continue
        }
        // Lazy continuation: a plain paragraph line keeps the quote open.
        if (next.trim() !== '' && !startsOtherBlock(next)) {
          inner.push(next)
          i++
          continue
        }
        break
      }
      blocks.push({ kind: 'blockquote', children: parseBlockLines(inner) })
      continue
    }

    // List marker: start a list of this kind at this indent. An ordered
    // list whose first number is not 1 cannot interrupt a paragraph; a
    // bullet list can.
    const marker = listKindFromLine(line)
    if (
      marker !== null &&
      marker.indent <= 3 &&
      (marker.ordered ? marker.start === 1 || paragraph.length === 0 : true)
    ) {
      flushParagraph()
      const parsed = parseListAt(lines, i, marker)
      if (parsed) {
        blocks.push(parsed.block)
        i = parsed.next
        continue
      }
    }

    // Indented code block (4+ spaces), only where a paragraph is not open.
    if (INDENTED_CODE.test(line) && paragraph.length === 0) {
      const body: string[] = []
      while (i < lines.length) {
        const candidate = lines[i]!
        if (INDENTED_CODE.test(candidate)) {
          body.push(candidate.slice(4))
          i++
          continue
        }
        if (candidate.trim() === '') {
          // Tentatively include; a non-indented non-blank line ends it.
          let j = i
          while (j < lines.length && lines[j]!.trim() === '') j++
          if (j < lines.length && INDENTED_CODE.test(lines[j]!)) {
            body.push(...Array(j - i).fill(''))
            i = j
            continue
          }
          break
        }
        break
      }
      blocks.push({ kind: 'code', text: body.join('\n').replace(/\n+$/, '') })
      continue
    }

    paragraph.push(line)
    i++
  }
  flushParagraph()
  return blocks
}

// ---------------------------------------------------------------------------
// Inline parsing
// ---------------------------------------------------------------------------

const ESCAPABLE = '\\\\[\\]`*_{}()#+.!<>&~-|"\'$%:;=?/@^,'

function isPunct(ch: string | undefined): boolean {
  return ch !== undefined && !/\s/.test(ch) && !/[\w]/.test(ch)
}

/**
 * Parse inline Markdown into nodes. Everything the parser does not
 * understand (raw HTML, wiki links, embeds, comments, highlights, tags,
 * images, bare URLs) falls through as literal text.
 */
function parseInline(source: string): InlineNode[] {
  const nodes: InlineNode[] = []
  let text = ''
  const flush = () => {
    if (text !== '') {
      nodes.push({ kind: 'text', text })
      text = ''
    }
  }

  let i = 0
  while (i < source.length) {
    const ch = source[i]!

    // Backslash escapes for ASCII punctuation.
    if (ch === '\\' && i + 1 < source.length && ESCAPABLE.includes(source[i + 1]!)) {
      text += source[i + 1]
      i += 2
      continue
    }

    // Code spans: an opening backtick run closes at the next run of
    // exactly the same length (CommonMark); a shorter or longer run
    // inside stays literal text.
    if (ch === '`') {
      const open = /^`+/.exec(source.slice(i))![0]
      let closeIndex = -1
      let j = i + open.length
      while (j < source.length) {
        const tick = source.indexOf('`', j)
        if (tick === -1) break
        let runLength = 1
        while (
          tick + runLength < source.length &&
          source[tick + runLength] === '`'
        ) {
          runLength++
        }
        if (runLength === open.length) {
          closeIndex = tick
          break
        }
        j = tick + runLength
      }
      if (closeIndex !== -1) {
        const inner = source.slice(i + open.length, closeIndex)
        // One space at both ends is stripped, per CommonMark.
        const content =
          inner.length >= 2 && inner.startsWith(' ') && inner.endsWith(' ') && inner.trim() !== ''
            ? inner.slice(1, -1)
            : inner
        flush()
        nodes.push({ kind: 'code', text: content })
        i = closeIndex + open.length
        continue
      }
      // No closer of the same length: the opening run is literal text.
      text += open
      i += open.length
      continue
    }

    // Images never become nodes: the renderer would have to fetch remote
    // content, so ![alt](dest) stays literal text.
    if (ch === '!' && source[i + 1] === '[') {
      const image = parseLink(source, i + 1)
      if (image) {
        text += source.slice(i, image.end)
        i = image.end
        continue
      }
    }

    // Strong + emphasis combos first: ***both***.
    if (ch === '*' && source.startsWith('***', i)) {
      const close = source.indexOf('***', i + 3)
      if (
        close !== -1 &&
        source[close + 3] !== '*' &&
        !/\s/.test(source[i + 3]!) &&
        !/\s/.test(source[close - 1]!)
      ) {
        flush()
        nodes.push({
          kind: 'strong',
          children: [{ kind: 'emphasis', children: parseInline(source.slice(i + 3, close)) }],
        })
        i = close + 3
        continue
      }
    }
    if ((ch === '*' || ch === '_') && source.startsWith(ch.repeat(2), i)) {
      const marker = ch.repeat(2)
      const close = source.indexOf(marker, i + 2)
      if (
        close !== -1 &&
        !/\s/.test(source[i + 2]!) &&
        !/\s/.test(source[close - 1]!) &&
        source[close + 2] !== ch
      ) {
        flush()
        nodes.push({ kind: 'strong', children: parseInline(source.slice(i + 2, close)) })
        i = close + 2
        continue
      }
    }
    // Strike: ~~text~~.
    if (ch === '~' && source.startsWith('~~', i)) {
      const close = source.indexOf('~~', i + 2)
      if (close !== -1 && !/\s/.test(source[i + 2]!) && !/\s/.test(source[close - 1]!)) {
        flush()
        nodes.push({ kind: 'strike', children: parseInline(source.slice(i + 2, close)) })
        i = close + 2
        continue
      }
    }
    // Emphasis: *text* or _text_. The opener must not be followed by
    // whitespace or the delimiter itself; the closer must be
    // right-flanking (see findEmphasisClose). Intraword underscores stay
    // literal (snake_case).
    if (
      (ch === '*' || ch === '_') &&
      source[i + 1] !== undefined &&
      !/\s/.test(source[i + 1]!) &&
      source[i + 1] !== ch
    ) {
      const prev = i > 0 ? source[i - 1] : undefined
      if (ch === '_' && prev !== undefined && /[\w]/.test(prev)) {
        text += ch
        i++
        continue
      }
      const close = findEmphasisClose(source, i + 1, ch)
      if (close !== -1) {
        flush()
        nodes.push({ kind: 'emphasis', children: parseInline(source.slice(i + 1, close)) })
        i = close + 1
        continue
      }
    }

    // Links: [text](destination "title"). Only http, https, and mailto
    // destinations become anchors; everything else stays literal text.
    if (ch === '[') {
      const parsed = parseLink(source, i)
      if (parsed) {
        flush()
        nodes.push(parsed.node)
        i = parsed.end
        continue
      }
    }

    text += ch
    i++
  }
  flush()
  return nodes
}

/**
 * Find the closing delimiter of an emphasis run opened before index
 * start. The closer must be right-flanking: not preceded by whitespace,
 * and either not preceded by punctuation or followed by whitespace,
 * punctuation, or the end of the input.
 */
function findEmphasisClose(source: string, start: number, ch: string): number {
  for (let j = start; j < source.length; j++) {
    if (source[j] !== ch || source[j + 1] === ch) continue
    const prev = source[j - 1]
    if (prev !== undefined && /\s/.test(prev)) continue
    const next = source[j + 1]
    if (isPunct(prev) && next !== undefined && !/\s/.test(next) && !isPunct(next)) continue
    // A closing _ between word characters does not close: snake_case
    // identifiers stay literal.
    if (ch === '_' && next !== undefined && /[\w]/.test(next)) continue
    return j
  }
  return -1
}

/**
 * Try to parse a link at source[start] (a "[" character). Returns the
 * node and the index just past the link, or null when the syntax does not
 * match or the destination is not a safe scheme.
 */
function parseLink(
  source: string,
  start: number,
): { node: InlineNode; end: number } | null {
  // Find the matching "]" for the opening "[".
  let depth = 0
  let j = start
  let labelEnd = -1
  while (j < source.length) {
    const ch = source[j]
    if (ch === '\\' && j + 1 < source.length) {
      j += 2
      continue
    }
    if (ch === '[') depth++
    if (ch === ']') {
      depth--
      if (depth === 0) {
        labelEnd = j
        break
      }
    }
    j++
  }
  if (labelEnd === -1 || source[labelEnd + 1] !== '(') return null

  // Destination: up to the matching ")", allowing one balanced pair.
  let k = labelEnd + 2
  let parens = 1
  const destStart = k
  while (k < source.length && parens > 0) {
    const ch = source[k]
    if (ch === '\\' && k + 1 < source.length) {
      k += 2
      continue
    }
    if (ch === '(') parens++
    if (ch === ')') parens--
    k++
  }
  if (parens > 0) return null
  let dest = source.slice(destStart, k - 1)
  // A title in quotes after the destination is accepted and ignored.
  const titleMatch = /\s+"[^"]*"$/.exec(dest) ?? /\s+'[^']*'$/.exec(dest)
  if (titleMatch) dest = dest.slice(0, titleMatch.index)
  dest = dest.trim()
  if (dest === '') return null

  const href = safeHref(dest)
  if (href === null) return null

  const label = source.slice(start + 1, labelEnd)
  const children = parseInline(label)
  if (children.length === 0) return null
  return {
    node: { kind: 'link', href, children },
    end: k,
  }
}

/**
 * Return the destination when it uses a scheme safe to hand to an anchor,
 * or null otherwise. Relative vault paths and javascript:/data: URLs stay
 * literal text.
 */
function safeHref(dest: string): string | null {
  // Angle-bracketed destinations: <https://x.dev>.
  const inner = /^<(.*)>$/.test(dest) ? dest.slice(1, -1) : dest
  if (/^[A-Za-z][A-Za-z0-9+.-]*:/.test(inner)) {
    const scheme = /^([A-Za-z][A-Za-z0-9+.-]*):/i.exec(inner)![1]!.toLowerCase()
    if (scheme === 'http' || scheme === 'https' || scheme === 'mailto') return inner
    return null
  }
  // No scheme: only protocol-relative and fragment-free relative paths
  // could work, and both would navigate away from the SPA, so they stay
  // literal text.
  return null
}

/** Parse a whole note into the block tree MarkdownView renders. */
export function parseMarkdown(text: string): MarkdownBlock[] {
  return parseBlockLines(text.replace(/\r\n?/g, '\n').split('\n'))
}