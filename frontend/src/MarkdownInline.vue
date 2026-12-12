<script setup lang="ts">
/**
 * Renders one parsed inline sequence (issue #25). Container nodes render
 * themselves recursively by this component's own name; every node is a
 * plain element with interpolated text, never v-html, so note content can
 * never become an executable node. Links only exist for the destinations
 * the parser deems safe (http, https, mailto) and always open in a new
 * tab without opener access.
 */
import type { InlineNode } from './markdown'

defineProps<{ nodes: InlineNode[] }>()
</script>

<template>
  <template v-for="(node, index) in nodes" :key="index">
    <template v-if="node.kind === 'text'">{{ node.text }}</template>
    <code
      v-else-if="node.kind === 'code'"
      class="rounded bg-neutral-500/10 px-1 py-0.5 font-mono text-[0.9em]"
      >{{ node.text }}</code
    >
    <strong v-else-if="node.kind === 'strong'">
      <MarkdownInline :nodes="node.children" />
    </strong>
    <em v-else-if="node.kind === 'emphasis'">
      <MarkdownInline :nodes="node.children" />
    </em>
    <del v-else-if="node.kind === 'strike'">
      <MarkdownInline :nodes="node.children" />
    </del>
    <a
      v-else-if="node.kind === 'link'"
      :href="node.href"
      target="_blank"
      rel="noopener noreferrer"
      class="underline"
    >
      <MarkdownInline :nodes="node.children" />
    </a>
  </template>
</template>