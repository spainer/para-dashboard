<script setup lang="ts">
import { onMounted, ref } from 'vue'
import UAlert from '@nuxt/ui/components/Alert.vue'
import UApp from '@nuxt/ui/components/App.vue'
import UButton from '@nuxt/ui/components/Button.vue'

type SmokeOutcome = {
  ok: boolean
  detail: string
  streamText: string
}

const outcome = ref<SmokeOutcome | null>(null)
const checking = ref(false)

/**
 * Read the entity list over a relative, same-origin request and report the
 * NDJSON stream outcome. With no Providers configured the contract expects a
 * start line with no Providers and an end line with status "success".
 */
async function runSmokeRead(): Promise<void> {
  checking.value = true
  outcome.value = null
  try {
    const response = await fetch('/api/v1/entities')
    const streamText = await response.text()
    if (!response.ok) {
      outcome.value = {
        ok: false,
        detail: `Request failed with HTTP ${response.status}.`,
        streamText,
      }
      return
    }
    const lines = streamText
      .split('\n')
      .filter((line) => line.length > 0)
      .map((line) => JSON.parse(line) as Record<string, unknown>)
    const start = lines.find((line) => line.type === 'start')
    const end = lines.find((line) => line.type === 'end')
    if (!start || !end) {
      outcome.value = {
        ok: false,
        detail: 'Stream ended without a start or end line.',
        streamText,
      }
      return
    }
    const providers = Array.isArray(start.providers) ? start.providers : []
    outcome.value = {
      ok: end.status === 'success',
      detail: `Stream ended with status "${String(end.status)}" and ${providers.length} Provider(s) selected.`,
      streamText,
    }
  } catch (error) {
    outcome.value = {
      ok: false,
      detail: error instanceof Error ? error.message : String(error),
      streamText: '',
    }
  } finally {
    checking.value = false
  }
}

onMounted(runSmokeRead)
</script>

<template>
  <UApp>
    <main class="mx-auto flex max-w-2xl flex-col gap-4 p-6">
      <h1 class="text-2xl font-semibold">PARA Dashboard</h1>
      <p class="text-sm opacity-70">
        Bootstrap smoke read of <code>/api/v1/entities</code> over a relative,
        same-origin request.
      </p>
      <div>
        <UButton :loading="checking" @click="runSmokeRead">
          Run smoke read
        </UButton>
      </div>
      <UAlert
        v-if="outcome"
        :color="outcome.ok ? 'success' : 'error'"
        :title="outcome.ok ? 'Smoke read succeeded' : 'Smoke read failed'"
        :description="outcome.detail"
      />
      <pre
        v-if="outcome && outcome.streamText"
        class="whitespace-pre-wrap break-all text-xs opacity-70"
      >{{ outcome.streamText }}</pre>
    </main>
  </UApp>
</template>
