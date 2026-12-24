<template>
  <span
    v-if="wrap"
    ref="wrapEl"
    class="hover-tooltip-wrap"
    @mouseenter="onTriggerEnter"
    @mouseleave="scheduleHide"
    @focusin="onTriggerEnter"
    @focusout="hideNow"
  >
    <slot :trigger-props="wrappedTriggerProps" />
  </span>
  <slot v-else :trigger-props="triggerProps" />
  <Teleport to="body" :disabled="!teleport">
    <span
      :id="tooltipId"
      ref="popoverEl"
      popover="manual"
      role="tooltip"
      class="hover-tooltip-popover"
      :style="popoverStyle"
      @mouseenter="cancelHide"
      @mouseleave="scheduleHide"
    >{{ text }}</span>
  </Teleport>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'

const props = withDefaults(defineProps<{
  text: string
  placement?: 'top' | 'bottom'
  wrap?: boolean
  teleport?: boolean
}>(), {
  placement: 'top',
  wrap: false,
  teleport: false,
})

const tooltipId = `tf-tooltip-${crypto.randomUUID()}`
const wrapEl = ref<HTMLElement | null>(null)
const popoverEl = ref<HTMLElement | null>(null)
const open = ref(false)
const popoverStyle = ref<Record<string, string>>({})
let anchorEl: HTMLElement | null = null
let hideTimer: ReturnType<typeof setTimeout> | null = null

function cancelHide() {
  if (hideTimer !== null) {
    clearTimeout(hideTimer)
    hideTimer = null
  }
}

function positionPopover() {
  const anchor = anchorEl
  const tip = popoverEl.value
  if (!anchor || !tip) return
  const rect = anchor.getBoundingClientRect()
  const tipRect = tip.getBoundingClientRect()
  const gap = 8
  const margin = 8
  const vw = window.innerWidth || 1024
  const vh = window.innerHeight || 768
  const width = tipRect.width || 160
  const height = tipRect.height || 32
  let top = props.placement === 'bottom' ? rect.bottom + gap : rect.top - height - gap
  if (props.placement !== 'bottom' && top < margin) {
    top = rect.bottom + gap
  } else if (props.placement === 'bottom' && top + height > vh - margin) {
    top = rect.top - height - gap
  }
  top = Math.max(margin, Math.min(top, vh - height - margin))
  const left = Math.max(margin, Math.min(rect.left + (rect.width - width) / 2, vw - width - margin))
  popoverStyle.value = { left: `${Math.round(left)}px`, top: `${Math.round(top)}px` }
}

function onEscape(event: KeyboardEvent) {
  if (event.key !== 'Escape' || !open.value) return
  // WCAG 1.4.13: Escape dismisses only the tooltip without closing a parent <dialog>.
  event.preventDefault()
  event.stopPropagation()
  hideNow()
}

function onViewportChange() {
  if (open.value) hideNow()
}

function attachGlobalListeners() {
  window.addEventListener('keydown', onEscape, { capture: true })
  window.addEventListener('scroll', onViewportChange, { capture: true, passive: true })
  window.addEventListener('resize', onViewportChange, { passive: true })
}

function detachGlobalListeners() {
  window.removeEventListener('keydown', onEscape, { capture: true })
  window.removeEventListener('scroll', onViewportChange, { capture: true })
  window.removeEventListener('resize', onViewportChange)
}

function show(target: HTMLElement | null) {
  cancelHide()
  if (!props.text || !target) return
  anchorEl = target
  const tip = popoverEl.value
  if (!tip) return
  if (!open.value) {
    open.value = true
    attachGlobalListeners()
    try {
      tip.showPopover?.()
    } catch {
      // Ignore already-open or detached popover errors.
    }
  }
  void nextTick(positionPopover)
}

function hideNow() {
  cancelHide()
  if (!open.value) return
  open.value = false
  detachGlobalListeners()
  try {
    popoverEl.value?.hidePopover?.()
  } catch {
    // Ignore already-closed or detached popover errors.
  }
}

function scheduleHide() {
  cancelHide()
  hideTimer = setTimeout(hideNow, 80)
}

function onTriggerEnter(event: Event) {
  const target = (props.wrap ? wrapEl.value : event.currentTarget) as HTMLElement | null
  show(target)
}

const triggerProps = computed(() => ({
  'aria-describedby': props.text ? tooltipId : undefined,
  onMouseenter: onTriggerEnter,
  onMouseleave: scheduleHide,
  onFocus: onTriggerEnter,
  onBlur: hideNow,
}))

const wrappedTriggerProps = computed(() => ({
  'aria-describedby': props.text ? tooltipId : undefined,
}))

watch(() => props.text, (value) => {
  if (!value) hideNow()
  else if (open.value) void nextTick(positionPopover)
})

onBeforeUnmount(() => {
  hideNow()
})
</script>
