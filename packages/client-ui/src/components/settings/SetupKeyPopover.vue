<template>
  <div ref="root" class="setup-key-disclosure" @keydown="onKeydown">
    <button
      ref="trigger"
      data-action="toggle-setup-key"
      class="setup-key-toggle"
      type="button"
      aria-haspopup="dialog"
      :aria-expanded="open"
      aria-controls="totp-setup-key-popover"
      @click="toggle"
    >{{ t('settings.totp.setupKeyToggle') }}</button>
    <dialog
      v-if="open"
      id="totp-setup-key-popover"
      ref="popoverEl"
      popover="manual"
      class="setup-key-popover"
      aria-labelledby="totp-setup-key-title"
      :style="popoverStyle"
    >
      <h3 id="totp-setup-key-title">{{ t('settings.totp.setupKeyTitle') }}</h3>
      <code data-setup-key>{{ setupKey }}</code>
      <button
        data-action="copy-setup-key"
        class="compact-secondary-button"
        type="button"
        @click="$emit('copy')"
      >{{ copied ? t('common.copied') : t('settings.totp.copyKey') }}</button>
    </dialog>
  </div>
</template>

<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import { useI18n } from '../../i18n'

const { t } = useI18n()

defineProps<{
  setupKey: string
  copied: boolean
}>()

defineEmits<{
  copy: []
}>()

const root = ref<HTMLElement | null>(null)
const trigger = ref<HTMLButtonElement | null>(null)
const popoverEl = ref<HTMLDialogElement | null>(null)
const open = ref(false)
const popoverStyle = ref<Record<string, string>>({})

function positionPopover() {
  const button = trigger.value
  const dialog = popoverEl.value
  if (!button || !dialog) return
  const rect = button.getBoundingClientRect()
  const box = dialog.getBoundingClientRect()
  const vw = window.innerWidth || 1024
  const margin = 16
  const width = box.width || Math.min(288, Math.max(0, vw - 2 * margin))
  const left = Math.max(margin, Math.min(rect.left + (rect.width - width) / 2, vw - width - margin))
  const top = rect.bottom + 8
  popoverStyle.value = { left: `${Math.round(left)}px`, top: `${Math.round(top)}px` }
}

function close() {
  if (!open.value) return
  const dialog = popoverEl.value
  try {
    dialog?.hidePopover?.()
  } catch {
    // Ignore already-closed popover.
  }
  if (dialog) dialog.returnValue = ''
  open.value = false
  void nextTick(() => trigger.value?.focus())
}

function toggle() {
  if (open.value) {
    close()
    return
  }
  open.value = true
  void nextTick(() => {
    const dialog = popoverEl.value
    if (!dialog) return
    dialog.returnValue = ''
    try {
      dialog.showPopover?.()
    } catch {
      // Ignore already-open popover.
    }
    positionPopover()
  })
}

function onKeydown(event: KeyboardEvent) {
  if (event.key !== 'Escape' || !open.value) return
  event.preventDefault()
  event.stopPropagation()
  close()
}

function onDocumentPointerDown(event: Event) {
  if (!open.value || !(event.target instanceof Node)) return
  if (root.value?.contains(event.target)) return
  close()
}

function onViewportResize() {
  if (open.value) positionPopover()
}

onMounted(() => {
  document.addEventListener('pointerdown', onDocumentPointerDown)
  window.addEventListener('resize', onViewportResize, { passive: true })
})
onBeforeUnmount(() => {
  document.removeEventListener('pointerdown', onDocumentPointerDown)
  window.removeEventListener('resize', onViewportResize)
  try {
    popoverEl.value?.hidePopover?.()
  } catch {
    // Ignore detached popover.
  }
})
</script>
