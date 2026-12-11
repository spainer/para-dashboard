<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import UAlert from '@nuxt/ui/components/Alert.vue'
import UApp from '@nuxt/ui/components/App.vue'
import UButton from '@nuxt/ui/components/Button.vue'

import {
  parseEntityStream,
  type Category,
  type EntityStream,
} from './stream'
import { mergeEntities, type CategoryBranch } from './merge'

type LoadState =
  | { phase: 'loading' }
  | { phase: 'ready'; stream: EntityStream; branches: CategoryBranch[] }
  | { phase: 'failed'; message: string }

const state = ref<LoadState>({ phase: 'loading' })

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
 * Read the entity list over a relative, same-origin request, parse the
 * documented stream, and merge it into the category tree. Issue #27 owns
 * progressive rendering; this slice parses the whole stream once it lands.
 */
async function load(): Promise<void> {
  state.value = { phase: 'loading' }
  try {
    const response = await fetch('/api/v1/entities')
    const text = await response.text()
    if (!response.ok) {
      throw new Error(`Request failed with HTTP ${response.status}.`)
    }
    const stream = parseEntityStream(text)
    state.value = {
      phase: 'ready',
      stream,
      branches: mergeEntities(stream.results),
    }
  } catch (error) {
    state.value = {
      phase: 'failed',
      message: error instanceof Error ? error.message : String(error),
    }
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
  const summary = state.value.stream.providers.find(
    (provider) => provider.id === id,
  )
  return summary ? summary.displayName : id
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
        <UAlert
          v-if="state.stream.providers.length === 0"
          color="info"
          title="No Providers are configured."
          description="Set PARA_PROVIDERS to connect Source Apps, then restart the backend."
        />

        <UAlert
          v-if="state.stream.end.status === 'partial'"
          color="warning"
          title="Stream ended with status &quot;partial&quot;"
          :description="problemDescription"
        />
        <UAlert
          v-if="state.stream.end.status === 'failed'"
          color="error"
          title="Stream ended with status &quot;failed&quot;"
          :description="problemDescription"
        />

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
              <span>{{ entity.name }}</span>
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
            <li v-if="branch.entities.length === 0" class="text-sm opacity-70">
              No entities in this category.
            </li>
          </ul>
        </section>
      </template>
    </main>
  </UApp>
</template>
