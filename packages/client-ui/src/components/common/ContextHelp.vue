<template>
  <span data-context-help class="help-tooltip">
    <HoverTooltip :text="text">
      <template #default="{ triggerProps }">
        <button
          v-bind="{ ...$attrs, ...triggerProps }"
          class="icon-button icon-only help-tooltip-trigger"
          type="button"
          :aria-label="label"
        >
          <CircleHelp :size="17" aria-hidden="true" />
        </button>
      </template>
    </HoverTooltip>
  </span>
</template>

<script setup lang="ts">
import { CircleHelp } from '@lucide/vue'
import HoverTooltip from './HoverTooltip.vue'

defineOptions({ inheritAttrs: false })
defineProps<{ label: string; text: string }>()
</script>
