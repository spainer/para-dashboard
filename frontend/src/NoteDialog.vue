<script setup lang="ts">
/**
 * The read-only note overlay (issue #25): opening a note fetches the
 * owning Provider's Markdown body over the documented note route, once per
 * open, and renders it with MarkdownView. The outcomes stay distinct — a
 * body that loaded, a note the Provider confirmed absent (no retry: the
 * read cannot bring it back), and a failed read (with retry). An empty
 * Markdown string is valid explicit emptiness, not absence. The parent
 * mounts this component per open (v-if), so reopening reads the body
 * fresh; Escape, the backdrop, and the Close button all dismiss it, and
 * focus moves into the dialog and back to the trigger on close.
 */
import { computed, onBeforeUnmount, onMounted, ref, useId } from 'vue'
import UButton from '@nuxt/ui/components/Button.vue'

import MarkdownView from './MarkdownView.vue'
import { parseMarkdown } from './markdown'
import type { ContentsNote } from './stream'

const props = defineProps<{ note: ContentsNote }>()

const emit = defineEmits<{ close: [] }>()

type BodyState =
  | { phase: 'loading' }
  | { phase: 'ready'; markdown: string }
  | { phase: 'absent'; message: string }
  | { phase: 'failed'; message: string }

const state = ref<BodyState>({ phase: 'loading' })

const uid = useId()

/** The Problem document's detail when the error response carries one. */
function problemMessage(text: string, status: number): string {
  try {
    const parsed: unknown = JSON.parse(text)
    if (
      typeof parsed === 'object' &&
      parsed !== null &&
      typeof (parsed as { detail?: unknown }).detail === 'string' &&
      (parsed as { detail: string }).detail !== ''
    ) {
      return (parsed as { detail: string }).detail
    }
  } catch {
    // Not a Problem document; fall back to the status line.
  }
  return `Request failed with HTTP ${status}.`
}

/**
 * Read the note body fresh over a relative, same-origin request. 404 is
 * confirmed absence; every other non-OK status is a failure the user can
 * retry. A 200 whose body is not the documented NoteBody fails like any
 * other contract violation.
 */
async function load(): Promise<void> {
  state.value = { phase: 'loading' }
  try {
    const response = await fetch(props.note.bodyUrl)
    const text = await response.text()
    if (response.status === 404) {
      state.value = {
        phase: 'absent',
        message: problemMessage(text, response.status),
      }
      return
    }
    if (!response.ok) {
      throw new Error(problemMessage(text, response.status))
    }
    const parsed: unknown = JSON.parse(text)
    const markdown =
      typeof parsed === 'object' && parsed !== null
        ? (parsed as { markdown?: unknown }).markdown
        : undefined
    if (typeof markdown !== 'string') {
      throw new Error('Response body is not a valid note body.')
    }
    state.value = { phase: 'ready', markdown }
  } catch (error) {
    state.value = {
      phase: 'failed',
      message: error instanceof Error ? error.message : String(error),
    }
  }
}

// Focus moves into the dialog on open and back to the trigger on close,
// so keyboard users land in the dialog and leave it where they were.
const panel = ref<HTMLElement | null>(null)
let previouslyFocused: HTMLElement | null = null

// Escape closes the dialog wherever focus sits: a state change can remove
// the focused element (Retry unmounts with the failed view), and focus
// then falls outside the panel, so the listener lives on the document
// while the dialog is mounted.
function onDocumentKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape') {
    emit('close')
  }
}

onMounted(() => {
  previouslyFocused =
    document.activeElement instanceof HTMLElement ? document.activeElement : null
  panel.value?.focus()
  document.addEventListener('keydown', onDocumentKeydown)
  load()
})

onBeforeUnmount(() => {
  document.removeEventListener('keydown', onDocumentKeydown)
  if (previouslyFocused !== null && previouslyFocused.isConnected) {
    previouslyFocused.focus()
  }
})

/** Retry keeps keyboard focus inside the dialog while the view changes. */
async function retry(): Promise<void> {
  panel.value?.focus()
  await load()
}

const blocks = computed(() =>
  state.value.phase === 'ready' ? parseMarkdown(state.value.markdown) : [],
)
</script>

<template>
  <div
    class="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4"
    @click.self="emit('close')"
  >
    <div
      ref="panel"
      role="dialog"
      aria-modal="true"
      :aria-labelledby="`${uid}-title`"
      tabindex="-1"
      class="flex max-h-full w-full max-w-2xl flex-col gap-3 overflow-y-auto rounded-lg border border-[var(--ui-border)] bg-[var(--ui-bg-elevated)] p-5 shadow-lg outline-none"
    >
      <div class="flex items-start justify-between gap-3">
        <div class="flex flex-col gap-0.5">
          <h2 :id="`${uid}-title`" class="text-lg font-semibold">
            {{ props.note.title }}
          </h2>
          <p class="text-sm opacity-70">{{ props.note.relativePath }}</p>
        </div>
        <div class="flex shrink-0 items-center gap-3">
          <a
            v-if="props.note.sourceUrl !== undefined"
            :href="props.note.sourceUrl"
            target="_blank"
            rel="noopener noreferrer"
            class="text-sm underline"
            >Open in source</a
          >
          <button
            type="button"
            class="text-sm underline"
            @click="emit('close')"
          >
            Close
          </button>
        </div>
      </div>

      <p v-if="state.phase === 'loading'" class="text-sm opacity-70">
        Loading note…
      </p>

      <p v-else-if="state.phase === 'absent'" class="text-sm opacity-70">
        {{ state.message }}
      </p>

      <template v-else-if="state.phase === 'failed'">
        <p class="text-sm">{{ state.message }}</p>
        <div>
          <UButton @click="retry">Retry</UButton>
        </div>
      </template>

      <p v-else-if="state.markdown === ''" class="text-sm opacity-70">
        This note is empty.
      </p>

      <MarkdownView v-else :blocks="blocks" />
    </div>
  </div>
</template>