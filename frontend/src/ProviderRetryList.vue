<script setup lang="ts">
/**
 * The per-Provider retry rows (issue #27), shared by the entity list and the
 * entity contents view. Renders one row per retryable Provider: its display
 * name, a Retry button that re-reads just that Provider, and the scoped error
 * from the last failed attempt. Retry stays hidden while a stream is still
 * reading (the caller guards that with ``v-if``).
 */
import UButton from '@nuxt/ui/components/Button.vue'
import type { ProviderSummary } from './stream'
import type { ProviderRetry } from './providerRetry'

defineProps<{
  providers: ProviderSummary[]
  retryState: Record<string, ProviderRetry>
}>()

const emit = defineEmits<{ retry: [providerId: string] }>()
</script>

<template>
  <div v-if="providers.length > 0" class="flex flex-col gap-1.5">
    <div
      v-for="provider in providers"
      :key="provider.id"
      class="flex flex-wrap items-center gap-2 text-sm"
    >
      <span class="font-medium">{{ provider.displayName }}</span>
      <UButton
        size="xs"
        variant="outline"
        :aria-label="`Retry ${provider.displayName}`"
        :disabled="retryState[provider.id]?.retrying === true"
        @click="emit('retry', provider.id)"
      >
        {{ retryState[provider.id]?.retrying === true ? 'Retrying…' : 'Retry' }}
      </UButton>
      <span v-if="retryState[provider.id]?.error !== undefined" class="text-red-600">
        {{ retryState[provider.id]?.error }}
      </span>
    </div>
  </div>
</template>