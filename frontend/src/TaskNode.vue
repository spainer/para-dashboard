<script setup lang="ts">
/**
 * One task row and its direct subtasks (issue #23; the overdue indicator and
 * the Source App link per issue #26). The contract nests tasks to any depth,
 * so the row renders itself recursively by its own name. The status is the
 * Provider's own, independent of child statuses. An open task past its
 * calendar due date is flagged overdue — a completed task's past due date is
 * history, not overdue. The Source App link appears only when the Provider
 * reported one.
 */
import { computed } from 'vue'
import type { ContentsTask } from './stream'

const props = defineProps<{ task: ContentsTask }>()

/**
 * Today's local calendar date, YYYY-MM-DD — the due date's own format, so
 * the comparison is a plain lexicographic one. Captured once at setup: the
 * row's lifetime is one render, and the tree it belongs to arrives whole.
 */
const today = (() => {
  const now = new Date()
  const month = String(now.getMonth() + 1).padStart(2, '0')
  const day = String(now.getDate()).padStart(2, '0')
  return `${now.getFullYear()}-${month}-${day}`
})()

/**
 * Overdue is this row's own status meeting a past calendar due date: an open
 * task only. The status is the Provider's own and independent of child
 * statuses, so the indicator reads the row's status alone.
 */
const overdue = computed(
  () =>
    props.task.status === 'open' &&
    props.task.dueDate !== undefined &&
    props.task.dueDate < today,
)
</script>

<template>
  <li class="flex flex-wrap items-center gap-2">
    <span>{{ task.title }}</span>
    <span class="text-sm opacity-70">{{ task.status }}</span>
    <span v-if="task.dueDate !== undefined" class="text-sm opacity-70">
      due {{ task.dueDate }}
    </span>
    <span v-if="overdue" class="text-sm font-medium text-red-600">
      overdue
    </span>
    <a
      v-if="task.sourceUrl !== undefined"
      :href="task.sourceUrl"
      target="_blank"
      rel="noopener noreferrer"
      class="text-sm underline"
      >Open in source</a
    >
    <ul
      v-if="task.children.length > 0"
      class="flex w-full flex-col gap-1 pl-4"
    >
      <TaskNode
        v-for="(child, index) in task.children"
        :key="index"
        :task="child"
      />
    </ul>
  </li>
</template>