<template>
  <dialog
    v-if="open"
    ref="dialogEl"
    class="native-modal dialog-panel qr-dialog-panel"
    :aria-labelledby="titleId"
    :aria-describedby="description ? descriptionId : undefined"
    @cancel.prevent="onCancel"
    @close="onClose"
    @click="onBackdropClick"
  >
    <div class="dialog-surface">
      <header class="qr-dialog-heading">
        <h2 :id="titleId">{{ title }}</h2>
        <HoverTooltip :text="t('settings.qr.closeAria')">
          <template #default="{ triggerProps }">
            <button
              ref="closeButton"
              v-bind="triggerProps"
              data-action="close-qr"
              class="icon-button icon-only"
              type="button"
              :aria-label="t('settings.qr.closeAria')"
              @click="requestClose"
            >
              <X :size="18" aria-hidden="true" />
            </button>
          </template>
        </HoverTooltip>
      </header>
      <ThemedQrCode :value="value" :alt="title" />
      <p v-if="description" :id="descriptionId">{{ description }}</p>
    </div>
  </dialog>
</template>

<script setup lang="ts">
import { X } from '@lucide/vue'
import { ref } from 'vue'
import { useModalDialog } from '../../composables/useModalDialog'
import { useI18n } from '../../i18n'
import HoverTooltip from './HoverTooltip.vue'
import ThemedQrCode from './ThemedQrCode.vue'

const { t } = useI18n()

const props = defineProps<{
  open: boolean
  title: string
  value: string
  description?: string
  returnFocus?: HTMLElement | null
}>()
const emit = defineEmits<{ close: [] }>()
const dialogEl = ref<HTMLDialogElement | null>(null)
const closeButton = ref<HTMLButtonElement | null>(null)
const titleId = `qr-title-${crypto.randomUUID()}`
const descriptionId = `qr-description-${crypto.randomUUID()}`

const { closeDialog, onCancel, onClose, onBackdropClick } = useModalDialog({
  dialogRef: dialogEl,
  open: () => props.open,
  onDismiss: requestClose,
  initialFocus: () => closeButton.value,
  returnFocus: () => props.returnFocus ?? null,
})

function requestClose() {
  closeDialog(true)
  emit('close')
}
</script>
