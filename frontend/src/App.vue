<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import UAlert from '@nuxt/ui/components/Alert.vue'
import UApp from '@nuxt/ui/components/App.vue'
import UButton from '@nuxt/ui/components/Button.vue'

import EntityContents from './EntityContents.vue'
import {
  CATEGORIES,
  listEndStatus,
  providerDisplayName,
  readEntityStream,
  type Category,
  type EntityStream,
  type ProviderResult,
} from './stream'
import { mergeEntities, type CategoryBranch, type MergedEntity } from './merge'
import { problemMessage } from './problem'

type LoadState =
  | { phase: 'loading' }
  | {
      phase: 'ready'
      stream: EntityStream
      branches: CategoryBranch[]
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

/** The entity whose contents view is open, if any (issue #23). */
interface Selection {
  category: Category
  entityRef: string
  name: string
}

const selection = ref<Selection | null>(null)

/**
 * The open selection lives in the URL hash (``#/projects/travel``) so a
 * reload restores it. The frontend treats ``entityRef`` as the opaque
 * reference the contract defines, so restoration looks the ref up in the
 * merged tree; a selection the tree no longer enumerates drops its stale
 * hash instead of leaving the URL pointing at nothing.
 */
function readHash(): { category: Category; entityRef: string } | null {
  const hash = window.location.hash
  if (!hash.startsWith('#/')) {
    return null
  }
  const parts = hash.slice(2).split('/')
  if (parts.length !== 2 || parts[0] === '' || parts[1] === '') {
    return null
  }
  const category = parts[0] as Category
  if (!CATEGORIES.includes(category)) {
    return null
  }
  return { category, entityRef: decodeURIComponent(parts[1]) }
}

function writeHash(category: Category, entityRef: string): void {
  window.history.replaceState(
    null,
    '',
    `#/${category}/${encodeURIComponent(entityRef)}`,
  )
}

function clearHash(): void {
  window.history.replaceState(
    null,
    '',
    window.location.pathname + window.location.search,
  )
}

/**
 * Open one entity's contents view. The view is keyed by the selection, so
 * opening another entity (or closing and reopening) mounts a fresh read and
 * discards the previous view by construction — no stale contents can
 * outlive the selection they belonged to.
 */
function openEntity(entity: MergedEntity): void {
  selection.value = {
    category: entity.category,
    entityRef: entity.entityRef,
    name: entity.name,
  }
  writeHash(entity.category, entity.entityRef)
}

function closeEntity(): void {
  selection.value = null
  clearHash()
}

/** Restore the hash selection once the tree it names has loaded. */
function restoreSelection(): void {
  if (state.value.phase !== 'ready') {
    return
  }
  const restored = readHash()
  if (restored === null) {
    return
  }
  const entity = state.value.branches
    .flatMap((branch) => branch.entities)
    .find(
      (candidate) =>
        candidate.category === restored.category &&
        candidate.entityRef === restored.entityRef,
    )
  if (entity === undefined) {
    clearHash()
    return
  }
  openEntity(entity)
}

/** Categories start expanded; the toggle collapses one at a time. */
const collapsed = ref<Record<Category, boolean>>({
  projects: false,
  areas: false,
  resources: false,
  archives: false,
})

const CATEGORY_LABELS: Record<Category, string> = {
  projects: 'Projects',
  areas: 'Areas',
  resources: 'Resources',
  archives: 'Archives',
}

/** Contributor dot colors, assigned by position on the start line. */
const DOT_COLORS = [
  '#6366f1',
  '#10b981',
  '#f59e0b',
  '#ef4444',
  '#06b6d4',
  '#8b5cf6',
]
const FALLBACK_COLOR = '#9ca3af'

/**
 * Read the entity list over a relative, same-origin request and render it
 * progressively (issue #27): every completed contribution lands as soon as
 * its result line arrives, merged into the category tree. A stream that
 * ends without its end line keeps the results read so far, and each
 * Provider whose contribution is missing or degraded can be retried on its
 * own.
 *
 * Every successful load ends by honoring the URL hash, so a reload — or a
 * Retry after a failed first load — restores the open selection (issue #23).
 */
async function load(): Promise<void> {
  state.value = { phase: 'loading' }
  retrying.value = {}
  retryErrors.value = {}
  try {
    const response = await fetch('/api/v1/entities')
    if (!response.ok) {
      throw new Error(problemMessage(await response.text(), response.status))
    }
    const stream = await readEntityStream(response, (snapshot) => {
      state.value = {
        phase: 'ready',
        stream: snapshot,
        branches: mergeEntities(snapshot.results),
        reading: true,
      }
    })
    state.value = {
      phase: 'ready',
      stream,
      branches: mergeEntities(stream.results),
      reading: false,
    }
    restoreSelection()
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
      `/api/v1/entities?providerId=${encodeURIComponent(providerId)}`,
    )
    if (!response.ok) {
      throw new Error(problemMessage(await response.text(), response.status))
    }
    const stream = await readEntityStream(response)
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
  retry: ProviderResult | undefined,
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
      end: covered ? { status: listEndStatus(results) } : current.end,
    },
    branches: mergeEntities(results),
    reading: false,
  }
}

onMounted(load)

function isExpanded(category: Category): boolean {
  return !collapsed.value[category]
}

function toggle(category: Category): void {
  collapsed.value[category] = !collapsed.value[category]
}

/** The display name behind a Provider ID, for dot tooltips. */
function providerLabel(id: string): string {
  if (state.value.phase !== 'ready') {
    return id
  }
  return providerDisplayName(state.value.stream.providers, id)
}

function dotColor(id: string): string {
  if (state.value.phase !== 'ready') {
    return FALLBACK_COLOR
  }
  const index = state.value.stream.providers.findIndex(
    (provider) => provider.id === id,
  )
  return index === -1
    ? FALLBACK_COLOR
    : DOT_COLORS[index % DOT_COLORS.length]
}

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
  <UApp>
    <main class="mx-auto flex max-w-2xl flex-col gap-4 p-6">
      <header class="flex flex-col gap-1">
        <h1 class="text-2xl font-semibold">PARA Dashboard</h1>
        <p class="text-sm opacity-70">
          Browse the entities reported by the configured Providers.
        </p>
      </header>

      <!-- The browse tree; the entity-contents view replaces it while a
           selection is open (issue #23). -->
      <template v-if="selection === null">
        <p v-if="state.phase === 'loading'" class="text-sm opacity-70">
          Loading entities…
        </p>

        <template v-else-if="state.phase === 'failed'">
          <UAlert
            color="error"
            title="Could not load entities"
            :description="state.message"
          />
          <div>
            <UButton @click="load">Retry</UButton>
          </div>
        </template>

        <template v-else>
          <p v-if="state.reading" class="text-sm opacity-70">
            Loading entities…
          </p>

          <UAlert
            v-if="state.stream.providers.length === 0"
            color="info"
            title="No Providers are configured."
            description="Set PARA_PROVIDERS to connect Source Apps, then restart the backend."
          />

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

          <!-- An interrupted stream (issue #27): the results read so far
               stay visible, and no outcome is inferred for the Providers
               whose results never arrived. -->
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

          <!-- The Provider legend explains the contributor dots below. -->
          <div
            v-if="state.stream.providers.length > 0"
            class="flex flex-wrap items-center gap-3 text-sm"
          >
            <span
              v-for="provider in state.stream.providers"
              :key="provider.id"
              class="inline-flex items-center gap-1.5"
              :title="
                provider.sourceAppName
                  ? `${provider.displayName} (${provider.sourceAppName})`
                  : provider.displayName
              "
            >
              <span
                class="inline-block h-2.5 w-2.5 rounded-full"
                :style="{ backgroundColor: dotColor(provider.id) }"
              />
              {{ provider.displayName }}
            </span>
          </div>

          <section
            v-for="branch in state.branches"
            :key="branch.category"
            class="flex flex-col gap-1"
          >
            <button
              type="button"
              class="flex items-center gap-2 text-left font-medium"
              :aria-expanded="isExpanded(branch.category)"
              :aria-controls="`category-${branch.category}`"
              @click="toggle(branch.category)"
            >
              <span aria-hidden="true">{{
                isExpanded(branch.category) ? '▾' : '▸'
              }}</span>
              {{ CATEGORY_LABELS[branch.category] }} ({{
                branch.entities.length
              }})
            </button>
            <ul
              v-show="isExpanded(branch.category)"
              :id="`category-${branch.category}`"
              class="flex flex-col gap-1 pl-6"
            >
              <li
                v-for="entity in branch.entities"
                :key="entity.entityRef"
                class="flex items-center gap-2"
              >
                <button
                  type="button"
                  class="text-left hover:underline"
                  @click="openEntity(entity)"
                >
                  {{ entity.name }}
                </button>
                <span class="inline-flex items-center gap-1">
                  <span
                    v-for="contributor in entity.contributors"
                    :key="contributor"
                    role="img"
                    class="inline-block h-2.5 w-2.5 rounded-full"
                    :style="{ backgroundColor: dotColor(contributor) }"
                    :title="providerLabel(contributor)"
                    :aria-label="`Contributed by ${providerLabel(contributor)}`"
                  />
                </span>
              </li>
              <li
                v-if="branch.entities.length === 0"
                class="text-sm opacity-70"
              >
                No entities in this category.
              </li>
            </ul>
          </section>
        </template>
      </template>

      <EntityContents
        v-else
        :key="`${selection.category}/${selection.entityRef}`"
        :category="selection.category"
        :entity-ref="selection.entityRef"
        :name="selection.name"
        @close="closeEntity"
      />
    </main>
  </UApp>
</template>
