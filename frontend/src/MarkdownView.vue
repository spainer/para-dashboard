<script setup lang="ts">
/**
 * Renders a parsed Markdown block tree (issue #25) as plain elements:
 * headings, paragraphs, code blocks, blockquotes, lists with read-only
 * task checkboxes, and thematic breaks. Blockquotes and list items
 * render themselves recursively by this component's own name; nothing
 * here uses v-html, so note content can never become an executable node.
 * Soft breaks keep their line breaks through whitespace-pre-line.
 */
import type { MarkdownBlock } from './markdown'

import MarkdownInline from './MarkdownInline.vue'

defineProps<{ blocks: MarkdownBlock[] }>()

/** Heading size per level; the overlay keeps headings modest. */
const HEADING_CLASSES: Record<number, string> = {
  1: 'text-xl font-semibold',
  2: 'text-lg font-semibold',
  3: 'text-base font-semibold',
  4: 'text-base font-medium',
  5: 'text-sm font-medium',
  6: 'text-sm font-medium opacity-70',
}
</script>

<template>
  <div class="flex flex-col gap-3">
    <template v-for="(block, index) in blocks" :key="index">
      <component
        :is="`h${block.level}`"
        v-if="block.kind === 'heading'"
        class="whitespace-pre-line"
        :class="HEADING_CLASSES[block.level]"
      >
        <MarkdownInline :nodes="block.inline" />
      </component>
      <p v-else-if="block.kind === 'paragraph'" class="whitespace-pre-line">
        <MarkdownInline :nodes="block.inline" />
      </p>
      <pre
        v-else-if="block.kind === 'code'"
        class="overflow-x-auto rounded border border-neutral-500/20 bg-neutral-500/10 p-3 font-mono text-sm"
        ><code>{{ block.text }}</code></pre
      >
      <blockquote
        v-else-if="block.kind === 'blockquote'"
        class="border-l-2 border-neutral-500/30 pl-3"
      >
        <MarkdownView :blocks="block.children" />
      </blockquote>
      <component
        :is="block.ordered ? 'ol' : 'ul'"
        v-else-if="block.kind === 'list'"
        class="flex flex-col gap-1 pl-5"
        :class="block.ordered ? 'list-decimal' : 'list-disc'"
        :start="block.ordered ? block.start : undefined"
      >
        <li v-for="(item, itemIndex) in block.items" :key="itemIndex">
          <input
            v-if="item.checked !== undefined"
            type="checkbox"
            :checked="item.checked"
            disabled
            class="mr-1 align-middle"
          />
          <template
            v-for="(child, childIndex) in item.blocks"
            :key="childIndex"
          >
            <span v-if="child.kind === 'paragraph'" class="whitespace-pre-line">
              <MarkdownInline :nodes="child.inline" />
            </span>
            <MarkdownView v-else :blocks="[child]" />
          </template>
        </li>
      </component>
      <hr v-else-if="block.kind === 'rule'" class="border-neutral-500/30" />
    </template>
  </div>
</template>