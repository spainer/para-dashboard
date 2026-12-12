/**
 * Unit tests for the note renderer's parser (markdown.ts, issue #25). The
 * parser turns Obsidian Markdown text into a block/inline tree that
 * MarkdownView.vue renders without v-html; these tests pin the tree itself:
 * standard Markdown renders, unresolved Obsidian syntax is preserved as
 * legible literal text, and no note content can become an executable node.
 */

import { describe, expect, it } from 'vitest'
import {
  parseMarkdown,
  type InlineNode,
  type MarkdownBlock,
  type MarkdownListItem,
} from './markdown'

/** Flatten inline nodes to their visible text, for content assertions. */
function text(nodes: InlineNode[]): string {
  return nodes
    .map((node) => {
      switch (node.kind) {
        case 'text':
        case 'code':
          return node.text
        case 'strong':
        case 'emphasis':
        case 'strike':
        case 'link':
          return text(node.children)
      }
    })
    .join('')
}

/** Parse a source that must yield exactly one block. */
function parseOne(source: string): MarkdownBlock {
  const blocks = parseMarkdown(source)
  expect(blocks).toHaveLength(1)
  return blocks[0]!
}

/** Parse a source that must yield one list, and return its items. */
function listItems(source: string): MarkdownListItem[] {
  const block = parseOne(source)
  if (block.kind !== 'list') {
    throw new Error(`expected a list, got ${block.kind}`)
  }
  return block.items
}

describe('markdown blocks', () => {
  it('parses empty and blank input into no blocks', () => {
    expect(parseMarkdown('')).toEqual([])
    expect(parseMarkdown('\n   \n\t\n')).toEqual([])
  })

  it('parses ATX headings with their level', () => {
    expect(parseOne('# One')).toEqual({
      kind: 'heading',
      level: 1,
      inline: [{ kind: 'text', text: 'One' }],
    })
    expect(parseOne('###### Six')).toMatchObject({ kind: 'heading', level: 6 })
    // A lone "#" is an empty heading; seven "#" are plain text.
    expect(parseOne('#')).toEqual({ kind: 'heading', level: 1, inline: [] })
    expect(parseOne('####### Seven')).toMatchObject({ kind: 'paragraph' })
    // A "#" without a following space is not a heading.
    expect(parseOne('#NoSpace')).toMatchObject({ kind: 'paragraph' })
  })

  it('strips a closing # sequence from ATX headings', () => {
    expect(parseOne('## Closed ##')).toEqual({
      kind: 'heading',
      level: 2,
      inline: [{ kind: 'text', text: 'Closed' }],
    })
    // Without the separating space the hashes are content.
    expect(parseOne('## Tight##')).toMatchObject({
      kind: 'heading',
      level: 2,
      inline: [{ kind: 'text', text: 'Tight##' }],
    })
  })

  it('parses paragraphs and keeps soft line breaks', () => {
    expect(parseOne('Hello world')).toEqual({
      kind: 'paragraph',
      inline: [{ kind: 'text', text: 'Hello world' }],
    })
    // Two lines join into one paragraph with the break preserved as \n;
    // the renderer shows it as a line break (GFM/Obsidian behavior).
    expect(parseOne('one\ntwo')).toMatchObject({
      kind: 'paragraph',
      inline: [{ kind: 'text', text: 'one\ntwo' }],
    })
  })

  it('normalizes CRLF line endings', () => {
    expect(parseOne('one\r\ntwo')).toMatchObject({
      kind: 'paragraph',
      inline: [{ kind: 'text', text: 'one\ntwo' }],
    })
  })

  it('parses setext headings from underlined paragraphs', () => {
    expect(parseMarkdown('Title\n===')).toEqual([
      { kind: 'heading', level: 1, inline: [{ kind: 'text', text: 'Title' }] },
    ])
    expect(parseMarkdown('Title\n---')).toEqual([
      { kind: 'heading', level: 2, inline: [{ kind: 'text', text: 'Title' }] },
    ])
    // An underline with no paragraph above it is not a heading.
    expect(parseMarkdown('---\nTitle')).toEqual([
      { kind: 'rule' },
      { kind: 'paragraph', inline: [{ kind: 'text', text: 'Title' }] },
    ])
  })

  it('parses thematic breaks and keeps shorter dashes as text', () => {
    for (const source of ['---', '***', '___', '- - -', '* * *']) {
      expect(parseOne(source)).toEqual({ kind: 'rule' })
    }
    // A bullet marker whose content is a lone dash is a list item, not
    // a rule: a thematic break needs three characters.
    expect(parseOne('- -')).toMatchObject({ kind: 'list' })
    expect(parseOne('--')).toMatchObject({ kind: 'paragraph' })
  })

  it('parses fenced code blocks verbatim', () => {
    expect(parseOne('```\ncode\n```')).toEqual({
      kind: 'code',
      text: 'code',
    })
    // No inline parsing happens inside a fence.
    expect(parseOne('```\n**not bold**\n```')).toEqual({
      kind: 'code',
      text: '**not bold**',
    })
    // A tilde fence works the same.
    expect(parseOne('~~~\nalso code\n~~~')).toEqual({
      kind: 'code',
      text: 'also code',
    })
    // An unclosed fence runs to the end of the input.
    expect(parseOne('```\nunclosed')).toEqual({ kind: 'code', text: 'unclosed' })
  })

  it('keeps a fence info string as the language', () => {
    expect(parseOne('```ts\nconst a = 1\n```')).toEqual({
      kind: 'code',
      text: 'const a = 1',
      language: 'ts',
    })
  })

  it('parses blockquotes and nests them', () => {
    expect(parseOne('> quoted')).toEqual({
      kind: 'blockquote',
      children: [
        { kind: 'paragraph', inline: [{ kind: 'text', text: 'quoted' }] },
      ],
    })
    expect(parseOne('>> deeper')).toMatchObject({
      kind: 'blockquote',
      children: [
        {
          kind: 'blockquote',
          children: [
            { kind: 'paragraph', inline: [{ kind: 'text', text: 'deeper' }] },
          ],
        },
      ],
    })
  })

  it('parses several blocks inside one blockquote', () => {
    const block = parseOne('> one\n>\n> two')
    expect(block.kind).toBe('blockquote')
    if (block.kind !== 'blockquote') throw new Error('unreachable')
    expect(block.children).toHaveLength(2)
    expect(block.children[0]).toMatchObject({ kind: 'paragraph' })
    expect(block.children[1]).toMatchObject({ kind: 'paragraph' })
  })

  it('preserves a callout marker as literal text', () => {
    const block = parseOne('> [!note] heads up')
    expect(block.kind).toBe('blockquote')
    if (block.kind !== 'blockquote') throw new Error('unreachable')
    expect(block.children).toEqual([
      {
        kind: 'paragraph',
        inline: [{ kind: 'text', text: '[!note] heads up' }],
      },
    ])
  })

  it('parses unordered and ordered lists', () => {
    expect(listItems('- a\n- b')).toHaveLength(2)
    expect(listItems('* a')).toHaveLength(1)
    expect(listItems('+ a')).toHaveLength(1)
    const ordered = listItems('1. a\n2. b')
    expect(ordered).toHaveLength(2)
    const block = parseOne('1. a')
    expect(block).toMatchObject({ kind: 'list', ordered: true })
    // A list not starting at 1 carries its start number.
    expect(parseOne('3. a')).toMatchObject({ kind: 'list', start: 3 })
    // The first number of a list starting at 1 is not rendered.
    expect(parseOne('1. a')).not.toMatchObject({ start: expect.anything() })
    // A ")" delimiter is an ordered list too.
    expect(parseOne('1) a')).toMatchObject({ kind: 'list', ordered: true })
  })

  it('gives every list item its blocks', () => {
    const items = listItems('- a\n- b')
    expect(items[0]).toEqual({
      blocks: [{ kind: 'paragraph', inline: [{ kind: 'text', text: 'a' }] }],
    })
    expect(items[1]).toEqual({
      blocks: [{ kind: 'paragraph', inline: [{ kind: 'text', text: 'b' }] }],
    })
  })

  it('parses task checkboxes and keeps plain items plain', () => {
    expect(listItems('- [ ] todo')[0]).toMatchObject({ checked: false })
    expect(listItems('- [x] done')[0]).toMatchObject({ checked: true })
    expect(listItems('- [X] caps')[0]).toMatchObject({ checked: true })
    // A task marker without content is still a task.
    expect(listItems('- [ ]')[0]).toEqual({ checked: false, blocks: [] })
    // Only the exact [ ], [x], [X] markers are checkboxes.
    expect(listItems('- [maybe] text')[0]).toMatchObject({
      blocks: [
        { kind: 'paragraph', inline: [{ kind: 'text', text: '[maybe] text' }] },
      ],
    })
    expect(listItems('- [maybe] text')[0]).not.toHaveProperty('checked')
  })

  it('nests lists by indentation', () => {
    const items = listItems('- a\n  - b')
    expect(items).toHaveLength(1)
    expect(items[0]!.blocks).toHaveLength(2)
    expect(items[0]!.blocks[1]).toMatchObject({
      kind: 'list',
      items: [
        { blocks: [{ kind: 'paragraph', inline: [{ kind: 'text', text: 'b' }] }] },
      ],
    })
    // Three levels nest the same way.
    const deep = listItems('- a\n  - b\n    - c')
    expect(deep[0]!.blocks[1]).toMatchObject({ kind: 'list' })
  })

  it('keeps continuation lines inside their list item', () => {
    const items = listItems('- one\n  two')
    expect(items[0]).toEqual({
      blocks: [
        { kind: 'paragraph', inline: [{ kind: 'text', text: 'one\ntwo' }] },
      ],
    })
  })

  it('ends a list when the marker kind changes', () => {
    // A different bullet char at the same indent starts a new list.
    const blocks = parseMarkdown('- a\n* b')
    expect(blocks).toHaveLength(2)
    expect(blocks[0]).toMatchObject({ kind: 'list' })
    expect(blocks[1]).toMatchObject({ kind: 'list' })
    // Changing the ordered delimiter also starts a new list.
    expect(parseMarkdown('1. a\n2) b')).toHaveLength(2)
    // Indent alone does not split a list: items of the same type stay
    // together even when the indent changes, dedents included
    // (CommonMark: '- a\n - b\n- c' is one flat list).
    expect(parseMarkdown('  - a\n- b')).toHaveLength(1)
    expect(parseMarkdown('- a\n - b\n- c')).toHaveLength(1)
  })

  it('lets a bullet list interrupt a paragraph but not an ordered list past 1', () => {
    expect(parseMarkdown('text\n- item')).toEqual([
      { kind: 'paragraph', inline: [{ kind: 'text', text: 'text' }] },
      { kind: 'list', ordered: false, items: expect.any(Array) },
    ])
    // An ordered list whose first number is not 1 cannot interrupt:
    // the line stays paragraph text.
    expect(parseMarkdown('text\n2. item')).toEqual([
      {
        kind: 'paragraph',
        inline: [{ kind: 'text', text: 'text\n2. item' }],
      },
    ])
  })
})

describe('markdown inline nodes', () => {
  it('parses strong and emphasis', () => {
    expect(parseOne('**bold**')).toMatchObject({
      kind: 'paragraph',
      inline: [
        { kind: 'strong', children: [{ kind: 'text', text: 'bold' }] },
      ],
    })
    expect(parseOne('__bold__')).toMatchObject({
      kind: 'paragraph',
      inline: [{ kind: 'strong', children: expect.any(Array) }],
    })
    expect(parseOne('*em*')).toMatchObject({
      kind: 'paragraph',
      inline: [{ kind: 'emphasis', children: [{ kind: 'text', text: 'em' }] }],
    })
    expect(parseOne('_em_')).toMatchObject({
      kind: 'paragraph',
      inline: [{ kind: 'emphasis', children: expect.any(Array) }],
    })
    // *** wraps both: strong inside emphasis (order is visual only).
    expect(parseOne('***both***')).toMatchObject({
      kind: 'paragraph',
      inline: [
        { kind: 'strong', children: [{ kind: 'emphasis', children: expect.any(Array) }] },
      ],
    })
    expect(parseOne('~~strike~~')).toMatchObject({
      kind: 'paragraph',
      inline: [{ kind: 'strike', children: [{ kind: 'text', text: 'strike' }] }],
    })
  })

  it('keeps underscores inside words as literal text', () => {
    // snake_case identifiers must not turn into emphasis.
    expect(parseOne('snake_case_name')).toEqual({
      kind: 'paragraph',
      inline: [{ kind: 'text', text: 'snake_case_name' }],
    })
  })

  it('leaves delimiters that wrap spaces or never close as text', () => {
    const block = parseOne('** bold **')
    expect(block.kind).toBe('paragraph')
    if (block.kind !== 'paragraph') throw new Error('unreachable')
    expect(text(block.inline)).toBe('** bold **')
    expect(parseOne('**oops')).toMatchObject({ kind: 'paragraph' })
    expect(parseOne('a * b * c')).toMatchObject({ kind: 'paragraph' })
  })

  it('parses inline code spans', () => {
    expect(parseOne('`code`')).toMatchObject({
      kind: 'paragraph',
      inline: [{ kind: 'code', text: 'code' }],
    })
    // A double-backtick span may contain single backticks.
    expect(parseOne('``a ` b``')).toMatchObject({
      kind: 'paragraph',
      inline: [{ kind: 'code', text: 'a ` b' }],
    })
    // An unterminated span stays literal text.
    expect(parseOne('`oops')).toMatchObject({
      kind: 'paragraph',
      inline: [{ kind: 'text', text: '`oops' }],
    })
    // A span closes only at a run of exactly the same length; a shorter
    // or longer run inside stays literal (CommonMark).
    expect(parseOne('`a``b`')).toMatchObject({
      kind: 'paragraph',
      inline: [{ kind: 'code', text: 'a``b' }],
    })
    expect(parseOne('``a`b``')).toMatchObject({
      kind: 'paragraph',
      inline: [{ kind: 'code', text: 'a`b' }],
    })
    expect(parseOne('``a```b``')).toMatchObject({
      kind: 'paragraph',
      inline: [{ kind: 'code', text: 'a```b' }],
    })
    // With no closer of the same length, every backtick stays literal.
    expect(parseOne('`a``')).toMatchObject({
      kind: 'paragraph',
      inline: [{ kind: 'text', text: '`a``' }],
    })
  })

  it('parses links only for http, https, and mailto destinations', () => {
    expect(parseOne('[text](https://example.com)')).toMatchObject({
      kind: 'paragraph',
      inline: [
        {
          kind: 'link',
          href: 'https://example.com',
          children: [{ kind: 'text', text: 'text' }],
        },
      ],
    })
    expect(parseOne('[mail](mailto:a@b.c)')).toMatchObject({
      kind: 'paragraph',
      inline: [{ kind: 'link', href: 'mailto:a@b.c', children: expect.any(Array) }],
    })
    // A title after the destination is accepted and ignored.
    expect(parseOne('[t](https://x.dev "title")')).toMatchObject({
      kind: 'paragraph',
      inline: [{ kind: 'link', href: 'https://x.dev', children: expect.any(Array) }],
    })
  })

  it('preserves relative, dangerous, and empty link destinations as text', () => {
    // Relative destinations would navigate away from the single-page app,
    // so they stay legible literal text instead of becoming links.
    expect(parseOne('[note](../other.md)')).toMatchObject({
      kind: 'paragraph',
      inline: [{ kind: 'text', text: '[note](../other.md)' }],
    })
    expect(parseOne('[x](javascript:alert(1))')).toMatchObject({
      kind: 'paragraph',
      inline: [{ kind: 'text', text: '[x](javascript:alert(1))' }],
    })
    expect(parseOne('[x](data:text/html,hi)')).toMatchObject({
      kind: 'paragraph',
      inline: [{ kind: 'text', text: '[x](data:text/html,hi)' }],
    })
    expect(parseOne('[](https://x.dev)')).toMatchObject({ kind: 'paragraph' })
  })

  it('preserves Obsidian wiki links, embeds, comments, highlights, and tags', () => {
    for (const source of [
      '[[Wiki Link]]',
      '[[Note|Alias]]',
      '![[image.png]]',
      '%%a hidden comment%%',
      '==a highlight==',
      'a #tag inline',
    ]) {
      expect(parseOne(source)).toEqual({
        kind: 'paragraph',
        inline: [{ kind: 'text', text: source }],
      })
    }
  })

  it('preserves image syntax as literal text instead of fetching it', () => {
    expect(parseOne('![alt](https://x.dev/i.png)')).toMatchObject({
      kind: 'paragraph',
      inline: [{ kind: 'text', text: '![alt](https://x.dev/i.png)' }],
    })
  })

  it('honors backslash escapes for ASCII punctuation', () => {
    expect(parseOne('\\*not em\\*')).toMatchObject({
      kind: 'paragraph',
      inline: [{ kind: 'text', text: '*not em*' }],
    })
    // Escaping a backslash itself yields a literal backslash.
    expect(parseOne('\\\\')).toMatchObject({
      kind: 'paragraph',
      inline: [{ kind: 'text', text: '\\' }],
    })
  })

  it('nests inline constructs', () => {
    expect(parseOne('**bold with `code`**')).toMatchObject({
      kind: 'paragraph',
      inline: [
        {
          kind: 'strong',
          children: [
            { kind: 'text', text: 'bold with ' },
            { kind: 'code', text: 'code' },
          ],
        },
      ],
    })
    expect(parseOne('[**bold** text](https://x.dev)')).toMatchObject({
      kind: 'paragraph',
      inline: [
        {
          kind: 'link',
          href: 'https://x.dev',
          children: [
            { kind: 'strong', children: [{ kind: 'text', text: 'bold' }] },
            { kind: 'text', text: ' text' },
          ],
        },
      ],
    })
  })

  it('never turns raw HTML into anything but text', () => {
    // The renderer has no v-html; the parser must not create nodes that
    // could carry markup. Everything below stays one literal text node.
    const block = parseOne('<script>alert(1)</script>')
    expect(block).toEqual({
      kind: 'paragraph',
      inline: [{ kind: 'text', text: '<script>alert(1)</script>' }],
    })
  })
})

describe('markdown documents', () => {
  it('parses a mixed note into an ordered block sequence', () => {
    const blocks = parseMarkdown(
      ['# Trip\n', '\n', 'See [[Notes/Packing]] and **bring** gear.\n', '\n', '- [x] passport\n', '- [ ] tickets\n'].join(''),
    )
    expect(blocks.map((block) => block.kind)).toEqual([
      'heading',
      'paragraph',
      'list',
    ])
    const heading = blocks[0]
    const paragraph = blocks[1]
    const list = blocks[2]
    if (heading?.kind !== 'heading' || paragraph?.kind !== 'paragraph' || list?.kind !== 'list') {
      throw new Error('unexpected block shapes')
    }
    expect(heading.level).toBe(1)
    expect(text(heading.inline)).toBe('Trip')
    expect(text(paragraph.inline)).toBe('See [[Notes/Packing]] and bring gear.')
    expect(list.items.map((item) => item.checked)).toEqual([true, false])
  })
})