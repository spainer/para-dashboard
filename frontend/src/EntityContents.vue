<script setup lang="ts">
/**
 * The entity-contents view for one selected PARA entity (issue #23).
 *
 * Every open reads all configured Providers fresh — including Providers
 * that did not list the entity. Files arrive as download links; notes as
 * metadata whose titles open a read-only overlay (issue #25) that fetches
 * the note body on demand; task lists as trees. The parent remounts this
 * component per selection, so a previous view can never outlive the
 * selection it belonged to, and the view keeps loading, explicit
 * emptiness, and confirmed absence distinct.
 */
import { computed, onMounted, ref } from 'vue'
import UAlert from '@nuxt/ui/components/Alert.vue'
import UButton from '@nuxt/ui/components/Button.vue'

import NoteDialog from './NoteDialog.vue'
import TaskNode from './TaskNode.vue'
import {
  contentsEndStatus,
  providerDisplayName,
  readContentsStream,
  type Category,
  type ContentsNote,
  type ContentsResult,
  type ContentsStream,
  type ContentsTask,
} from './stream'
import { problemMessage } from './problem'

const props = defineProps<{
  category: Category
  entityRef: string
  name: string
}>()

const emit = defineEmits<{ close: [] }>()

type LoadState =
  | { phase: 'loading' }
  | {
      phase: 'ready'
      stream: ContentsStream
      /** True while the stream is still arriving: results render
       * progressively and retry stays out of the way. */
      reading: boolean
    }
  | { phase: 'failed'; message: string }

const state = ref<LoadState>({ phase: 'loading' })

/** Per-Provider retry progress and scoped errors, keyed by Provider ID.
 * Kept beside ``state`` because progressive snapshots replace it wholesale. */
const retrying = ref<Record<string, boolean>>({})
const retryErrors = ref<Record<string, string>>({})

const CATEGORY_LABELS: Record<Category, string> = {
  projects: 'Projects',
  areas: 'Areas',
  resources: 'Resources',
  archives: 'Archives',
}

/**
 * Read the entity's contents fresh over a relative, same-origin request —
 * the documented contents route, never a cached view — and render it
 * progressively (issue #27): every completed contribution lands as soon as
 * its result line arrives. A stream that ends without its end line keeps
 * the results read so far, and each Provider whose contribution is missing
 * or degraded can be retried on its own.
 */
async function load(): Promise<void> {
  state.value = { phase: 'loading' }
  retrying.value = {}
  retryErrors.value = {}
  try {
    const response = await fetch(`/api/v1/${props.category}/${props.entityRef}`)
    if (!response.ok) {
      throw new Error(problemMessage(await response.text(), response.status))
    }
    const stream = await readContentsStream(response, (snapshot) => {
      state.value = { phase: 'ready', stream: snapshot, reading: true }
    })
    state.value = { phase: 'ready', stream, reading: false }
  } catch (error) {
    state.value = {
      phase: 'failed',
      message: error instanceof Error ? error.message : String(error),
    }
  }
}

/** Providers whose contribution is missing or degraded: partial, failed,
 * or absent from the results entirely. ``success`` is never retryable. */
const retryableProviders = computed(() => {
  const current = state.value
  if (current.phase !== 'ready') {
    return []
  }
  return current.stream.providers.filter((provider) => {
    const result = current.stream.results.find(
      (entry) => entry.providerId === provider.id,
    )
    return (
      result === undefined ||
      result.status === 'partial' ||
      result.status === 'failed'
    )
  })
})

/**
 * Re-read one Provider on its own (``?providerId=``) and replace its slot
 * in the results, leaving every other contribution visible. A retry that
 * fails keeps the previous result and reports a scoped error; a retry
 * whose stream carries no line for the Provider drops the stale slot
 * instead of restoring stale data.
 */
async function retryProvider(providerId: string): Promise<void> {
  if (state.value.phase !== 'ready' || retrying.value[providerId] === true) {
    return
  }
  retrying.value = { ...retrying.value, [providerId]: true }
  try {
    const response = await fetch(
      `/api/v1/${props.category}/${props.entityRef}?providerId=${encodeURIComponent(
        providerId,
      )}`,
    )
    if (!response.ok) {
      throw new Error(problemMessage(await response.text(), response.status))
    }
    const stream = await readContentsStream(response)
    applyRetry(
      providerId,
      stream.results.find((entry) => entry.providerId === providerId),
    )
  } catch (error) {
    retryErrors.value = {
      ...retryErrors.value,
      [providerId]: `Retry failed: ${
        error instanceof Error ? error.message : String(error)
      }`,
    }
  } finally {
    const pending = { ...retrying.value }
    delete pending[providerId]
    retrying.value = pending
  }
}

/** Merge one retry outcome into the current results, in place. */
function applyRetry(
  providerId: string,
  retry: ContentsResult | undefined,
): void {
  if (state.value.phase !== 'ready') {
    return
  }
  const current = state.value.stream
  const results = [...current.results]
  const index = results.findIndex((entry) => entry.providerId === providerId)
  if (retry !== undefined) {
    if (index === -1) {
      results.push(retry)
    } else {
      results[index] = retry
    }
  } else if (index !== -1) {
    // The retry stream had no line for this Provider: drop the stale slot
    // rather than restoring stale data.
    results.splice(index, 1)
  }
  // An interrupted stream never sent its end line. Once every Provider the
  // start line announced has a result, the end status can be derived from
  // the merged results — otherwise the stream stays interrupted. A complete
  // stream re-derives its end status so a retry can clear a stale one.
  const covered = current.providers.every((provider) =>
    results.some((entry) => entry.providerId === provider.id),
  )
  const errors = { ...retryErrors.value }
  delete errors[providerId]
  retryErrors.value = errors
  state.value = {
    phase: 'ready',
    stream: {
      providers: current.providers,
      results,
      end: covered ? { status: contentsEndStatus(results) } : current.end,
    },
    reading: false,
  }
}

onMounted(load)

/** The display name behind a Provider ID on this stream's start line. */
function providerLabel(id: string): string {
  if (state.value.phase !== 'ready') {
    return id
  }
  return providerDisplayName(state.value.stream.providers, id)
}

const results = computed<ContentsResult[]>(() =>
  state.value.phase === 'ready' ? state.value.stream.results : [],
)

/** One item attributed to the Provider that contributed it. */
function entries<T>(
  pick: (result: ContentsResult) => T[],
): { providerId: string; item: T }[] {
  return results.value.flatMap((result) =>
    pick(result).map((item) => ({ providerId: result.providerId, item })),
  )
}

const fileEntries = computed(() => entries((result) => result.files))
const noteEntries = computed(() => entries((result) => result.notes))
const taskListEntries = computed(() => entries((result) => result.taskLists))

/**
 * The note whose read-only overlay is open, if any (issue #25). The
 * overlay is mounted per open (v-if below), so every open — and every
 * reopen — fetches the note body fresh.
 */
const openNote = ref<ContentsNote | null>(null)

function openNoteDialog(note: ContentsNote): void {
  openNote.value = note
}

function closeNoteDialog(): void {
  openNote.value = null
}

const hasContents = computed(
  () =>
    fileEntries.value.length > 0 ||
    noteEntries.value.length > 0 ||
    taskListEntries.value.length > 0,
)

function countTasks(tasks: ContentsTask[]): number {
  return tasks.reduce(
    (total, task) => total + 1 + countTasks(task.children),
    0,
  )
}

const taskCount = computed(() =>
  taskListEntries.value.reduce(
    (total, entry) => total + countTasks(entry.item.tasks),
    0,
  ),
)

/** One line per Provider error, for the partial/failed alerts. */
const problemDescription = computed(() => {
  if (state.value.phase !== 'ready') {
    return ''
  }
  return state.value.stream.results
    .flatMap((result) =>
      result.errors.map((error) => `${result.providerId}: ${error.message}`),
    )
    .join('; ')
})
</script>

<template>
  <div class="flex flex-col gap-4">
    <div class="flex flex-col gap-1">
      <button
        type="button"
        class="self-start text-sm underline"
        @click="emit('close')"
      >
        ← All categories
      </button>
      <h2 class="text-xl font-semibold">{{ props.name }}</h2>
      <p class="text-sm opacity-70">{{ CATEGORY_LABELS[props.category] }}</p>
    </div>

    <p v-if="state.phase === 'loading'" class="text-sm opacity-70">
      Loading contents…
    </p>

    <template v-else-if="state.phase === 'failed'">
      <UAlert
        color="error"
        title="Could not load contents"
        :description="state.message"
      />
      <div>
        <UButton @click="load">Retry</UButton>
      </div>
    </template>

    <template v-else>
      <p v-if="state.reading" class="text-sm opacity-70">
        Loading contents…
      </p>

      <!-- Confirmed absence: every Provider answered, none reports the
           entity. Only a completed stream confirms absence — an interrupted
           stream keeps ``end`` unset and never claims it. -->
      <UAlert
        v-if="state.stream.end?.status === 'absent'"
        color="info"
        title="No Provider reports this entity."
        description="Every configured Provider confirmed the entity does not exist."
      />

      <template v-else>
        <!-- An interrupted stream (issue #27): the results read so far stay
             visible, and no outcome is inferred for the Providers whose
             results never arrived. -->
        <UAlert
          v-if="!state.reading && state.stream.end === undefined"
          color="warning"
          title="Stream interrupted — showing the results read so far"
          description="The stream ended before its end line. The contributions read so far stay visible."
        />

        <!-- Per-Provider retry (issue #27): replace one Provider's
             contribution without re-reading the others. -->
        <div
          v-if="!state.reading && retryableProviders.length > 0"
          class="flex flex-col gap-1.5"
        >
          <div
            v-for="provider in retryableProviders"
            :key="provider.id"
            class="flex flex-wrap items-center gap-2 text-sm"
          >
            <span class="font-medium">{{ provider.displayName }}</span>
            <UButton
              size="xs"
              variant="outline"
              :aria-label="`Retry ${provider.displayName}`"
              :disabled="retrying[provider.id] === true"
              @click="retryProvider(provider.id)"
            >
              {{ retrying[provider.id] === true ? 'Retrying…' : 'Retry' }}
            </UButton>
            <span
              v-if="retryErrors[provider.id] !== undefined"
              class="text-red-600"
            >
              {{ retryErrors[provider.id] }}
            </span>
          </div>
        </div>

        <UAlert
          v-if="state.stream.end?.status === 'partial'"
          color="warning"
          title="Stream ended with status &quot;partial&quot;"
          :description="problemDescription"
        />
        <UAlert
          v-if="state.stream.end?.status === 'failed'"
          color="error"
          title="Stream ended with status &quot;failed&quot;"
          :description="problemDescription"
        />

        <!-- Explicit emptiness: presence is confirmed, the contents are none.
             Distinct from confirmed absence above. -->
        <p
          v-if="state.stream.end?.status === 'success' && !hasContents"
          class="text-sm opacity-70"
        >
          This entity has no files, notes, or tasks.
        </p>

        <section v-if="fileEntries.length > 0" class="flex flex-col gap-1">
          <h3 class="font-medium">Files ({{ fileEntries.length }})</h3>
          <ul class="flex flex-col gap-1">
            <li
              v-for="entry in fileEntries"
              :key="`${entry.providerId}/${entry.item.relativePath}`"
              class="flex flex-wrap items-center gap-2"
            >
              <a :href="entry.item.downloadUrl" class="underline">
                {{ entry.item.title }}
              </a>
              <span class="text-sm opacity-70">
                {{ providerLabel(entry.providerId)
                }}<template v-if="entry.item.sizeBytes !== undefined">
                  · {{ entry.item.sizeBytes }} bytes</template
                >
              </span>
            </li>
          </ul>
        </section>

        <section v-if="noteEntries.length > 0" class="flex flex-col gap-1">
          <h3 class="font-medium">Notes ({{ noteEntries.length }})</h3>
          <ul class="flex flex-col gap-1">
            <li
              v-for="entry in noteEntries"
              :key="`${entry.providerId}/${entry.item.relativePath}`"
              class="flex flex-wrap items-center gap-2"
            >
              <button
                type="button"
                class="text-left underline"
                @click="openNoteDialog(entry.item)"
              >
                {{ entry.item.title }}
              </button>
              <span class="text-sm opacity-70">
                {{ entry.item.relativePath }} ·
                {{ providerLabel(entry.providerId) }}
              </span>
            </li>
          </ul>
        </section>

        <section v-if="taskListEntries.length > 0" class="flex flex-col gap-2">
          <h3 class="font-medium">Tasks ({{ taskCount }})</h3>
          <div
            v-for="entry in taskListEntries"
            :key="`${entry.providerId}/${entry.item.name}`"
            class="flex flex-col gap-1"
          >
            <h4 class="text-sm font-medium">
              {{ entry.item.name }}
              <span class="opacity-70">
                · {{ providerLabel(entry.providerId) }}
              </span>
            </h4>
            <ul class="flex flex-col gap-1">
              <TaskNode
                v-for="(task, index) in entry.item.tasks"
                :key="index"
                :task="task"
              />
            </ul>
          </div>
        </section>
      </template>
    </template>

    <!-- The read-only note overlay (issue #25), mounted per open so every
         open fetches the body fresh. -->
    <NoteDialog
      v-if="openNote !== null"
      :key="openNote.bodyUrl"
      :note="openNote"
      @close="closeNoteDialog"
    />
  </div>
</template>