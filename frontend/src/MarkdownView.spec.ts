/**
 * Rendering tests for MarkdownView.vue (issue #25): the parsed block tree
 * becomes plain elements — headings, paragraphs, code, blockquotes, lists
 * with read-only checkboxes, rules — with no v-html anywhere, so raw HTML
 * and unresolved Obsidian syntax stay legible literal text. Mounting also
 * proves the recursive self-reference: blockquotes and nested lists render
 * MarkdownView by its own name.
 */

import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import MarkdownView from './MarkdownView.vue'
import { parseMarkdown } from './markdown'

function render(source: string) {
  return mount(MarkdownView, { props: { blocks: parseMarkdown(source) } })
}

describe('MarkdownView blocks', () => {
  it('renders ATX headings at every level', () => {
    const wrapper = render('# One\n\n## Two\n\n### Three\n\n#### Four\n\n##### Five\n\n###### Six')
    expect(wrapper.findAll('h1')).toHaveLength(1)
    expect(wrapper.findAll('h2')).toHaveLength(1)
    expect(wrapper.findAll('h3')).toHaveLength(1)
    expect(wrapper.findAll('h4')).toHaveLength(1)
    expect(wrapper.findAll('h5')).toHaveLength(1)
    expect(wrapper.findAll('h6')).toHaveLength(1)
    expect(wrapper.get('h1').text()).toBe('One')
    expect(wrapper.get('h6').text()).toBe('Six')
  })

  it('renders setext headings', () => {
    const wrapper = render('Title\n=====\n\nSub\n---')
    expect(wrapper.get('h1').text()).toBe('Title')
    expect(wrapper.get('h2').text()).toBe('Sub')
  })

  it('keeps soft breaks inside paragraphs', () => {
    const wrapper = render('one\ntwo')
    const paragraph = wrapper.get('p')
    expect(paragraph.classes()).toContain('whitespace-pre-line')
    expect(paragraph.text()).toContain('one')
    expect(paragraph.text()).toContain('two')
  })

  it('renders fenced and indented code as literal text', () => {
    const wrapper = render('```\n<b>raw</b> & "quotes"\n```\n\n    indented <em>code</em>')
    const blocks = wrapper.findAll('pre code')
    expect(blocks).toHaveLength(2)
    expect(blocks[0]!.text()).toContain('<b>raw</b> & "quotes"')
    expect(blocks[1]!.text()).toContain('indented <em>code</em>')
    // The markup stayed text: no real elements were created from it.
    expect(wrapper.find('b').exists()).toBe(false)
    expect(wrapper.find('em').exists()).toBe(false)
  })

  it('renders blockquotes with their nested blocks', () => {
    const wrapper = render('> quoted **text**\n>\n> second line')
    const quote = wrapper.get('blockquote')
    expect(quote.find('p').text()).toBe('quoted text')
    expect(quote.findAll('p')).toHaveLength(2)
    expect(quote.find('strong').exists()).toBe(true)
  })

  it('renders thematic breaks', () => {
    const wrapper = render('before\n\n---\n\nafter')
    expect(wrapper.find('hr').exists()).toBe(true)
    expect(wrapper.findAll('p')).toHaveLength(2)
  })
})

describe('MarkdownView lists', () => {
  it('renders bullet and ordered lists, honoring a non-1 start', () => {
    const bullets = render('- a\n- b')
    expect(bullets.find('ul').exists()).toBe(true)
    expect(bullets.findAll('li')).toHaveLength(2)

    const ordered = render('3. c\n4. d')
    expect(ordered.find('ol').exists()).toBe(true)
    expect(ordered.get('ol').attributes('start')).toBe('3')
    expect(ordered.findAll('li')).toHaveLength(2)
  })

  it('nests lists recursively', () => {
    // The nested lists render MarkdownView by its own name; this proves
    // the self-reference resolves.
    const wrapper = render('- a\n  - b\n    - c')
    const outer = wrapper.get('ul')
    const middle = outer.find('li ul')
    expect(middle.exists()).toBe(true)
    const inner = middle.find('li ul')
    expect(inner.exists()).toBe(true)
    const text = wrapper.text()
    expect(text).toContain('a')
    expect(text).toContain('b')
    expect(text).toContain('c')
  })

  it('renders task checkboxes as disabled, checked-state inputs', () => {
    const wrapper = render('- [x] done\n- [ ] todo\n- plain')
    const checkboxes = wrapper.findAll('input[type="checkbox"]')
    expect(checkboxes).toHaveLength(2)
    // Read-only: the inputs never accept interaction.
    for (const checkbox of checkboxes) {
      expect(checkbox.attributes('disabled')).toBeDefined()
    }
    expect((checkboxes[0]!.element as HTMLInputElement).checked).toBe(true)
    expect((checkboxes[1]!.element as HTMLInputElement).checked).toBe(false)
    // The plain item stays without a checkbox.
    expect(wrapper.findAll('li')).toHaveLength(3)
    expect(wrapper.findAll('li')[2]!.find('input').exists()).toBe(false)
  })

  it('renders multi-block list items (paragraph plus nested list)', () => {
    const wrapper = render('- a\n\n  - b')
    const item = wrapper.get('li')
    // The item's own paragraph stays inline; the nested list follows.
    expect(item.text()).toContain('a')
    expect(item.find('ul').exists()).toBe(true)
  })
})

describe('MarkdownView inline nodes', () => {
  it('renders strong, emphasis, strike, and code spans', () => {
    const wrapper = render('**bold** *em* ~~gone~~ `code`')
    expect(wrapper.get('strong').text()).toBe('bold')
    expect(wrapper.get('em').text()).toBe('em')
    expect(wrapper.get('del').text()).toBe('gone')
    expect(wrapper.get('code').text()).toBe('code')
  })

  it('renders safe links as new-tab anchors without opener access', () => {
    const wrapper = render('[Site](https://example.dev/page)')
    const link = wrapper.get('a')
    expect(link.attributes('href')).toBe('https://example.dev/page')
    expect(link.attributes('target')).toBe('_blank')
    expect(link.attributes('rel')).toContain('noopener')
    expect(link.text()).toBe('Site')
  })

  it('keeps unsafe and vault-relative links as literal text', () => {
    const wrapper = render(
      '[Vault](Some/Note.md) [JS](javascript:alert(1)) ![img](https://x.dev/i.png)',
    )
    expect(wrapper.find('a').exists()).toBe(false)
    expect(wrapper.find('img').exists()).toBe(false)
    expect(wrapper.text()).toContain('[Vault](Some/Note.md)')
    expect(wrapper.text()).toContain('[JS](javascript:alert(1))')
    expect(wrapper.text()).toContain('![img](https://x.dev/i.png)')
  })

  it('preserves unresolved Obsidian syntax as legible literal text', () => {
    const wrapper = render(
      'See [[Travel Index]] and ![[map.png]]. Tag #rain, ==highlight==, %%hidden%%.',
    )
    const text = wrapper.text()
    expect(text).toContain('[[Travel Index]]')
    expect(text).toContain('![[map.png]]')
    expect(text).toContain('#rain')
    expect(text).toContain('==highlight==')
    expect(text).toContain('%%hidden%%')
    expect(wrapper.find('a').exists()).toBe(false)
  })

  it('renders an Obsidian callout marker as literal text in its quote', () => {
    const wrapper = render('> [!note]\n> Body text')
    const quote = wrapper.get('blockquote')
    expect(quote.text()).toContain('[!note]')
    expect(quote.text()).toContain('Body text')
  })

  it('never creates elements from note markup', () => {
    // No v-html anywhere: every element in the tree comes from the parser's
    // block/inline kinds, so a raw-HTML line can only ever be text.
    const wrapper = render('<script>alert(1)</script>\n\n<div onclick="x()">hi</div>')
    expect(wrapper.find('script').exists()).toBe(false)
    expect(wrapper.find('div[onclick]').exists()).toBe(false)
    expect(wrapper.text()).toContain('<script>alert(1)</script>')
  })
})