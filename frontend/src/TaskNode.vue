<script setup lang="ts">
/**
 * One task row and its direct subtasks (issue #23). The contract nests tasks
 * to any depth, so the row renders itself recursively by its own name. The
 * status is the Provider's own, independent of child statuses.
 */
import type { ContentsTask } from './stream'

defineProps<{ task: ContentsTask }>()
</script>

<template>
  <li class="flex flex-wrap items-center gap-2">
    <span>{{ task.title }}</span>
    <span class="text-sm opacity-70">{{ task.status }}</span>
    <span v-if="task.dueDate !== undefined" class="text-sm opacity-70">
      due {{ task.dueDate }}
    </span>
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