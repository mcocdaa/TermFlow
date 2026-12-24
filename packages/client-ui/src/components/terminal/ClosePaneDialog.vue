<template>
  <dialog
    ref="dialogEl"
    class="native-modal dialog-panel close-pane-dialog"
    role="alertdialog"
    aria-labelledby="close-pane-title"
    aria-describedby="close-pane-description"
    @cancel.prevent="onCancel"
    @close="onClose"
    @click="onBackdropClick"
  >
    <div class="dialog-surface">
      <h2 id="close-pane-title">{{ t('terminal.closePane.title') }}</h2>
      <p id="close-pane-description">{{ t('terminal.closePane.desc', { name: paneName, id: paneId }) }}</p>
      <div class="dialog-actions">
        <button ref="cancelButton" class="text-button" type="button" @click="cancel">{{ t('common.cancel') }}</button>
        <button data-action="confirm-close-pane" class="danger-button" type="button" @click="confirm">{{ t('terminal.closePane.confirm') }}</button>
      </div>
    </div>
  </dialog>
</template>

<script setup lang="ts">
import { ref } from 'vue'
import { useModalDialog } from '../../composables/useModalDialog'
import { useI18n } from '../../i18n'

const { t } = useI18n()
const props = defineProps<{ paneId: string; paneName: string; returnFocus?: HTMLElement | null }>()
const emit = defineEmits<{ confirm: [payload: { paneId: string; confirmed: true }]; cancel: [] }>()
const dialogEl = ref<HTMLDialogElement | null>(null)
const cancelButton = ref<HTMLButtonElement | null>(null)

const { closeDialog, onCancel, onClose, onBackdropClick } = useModalDialog({
  dialogRef: dialogEl,
  open: () => true,
  onDismiss: cancel,
  initialFocus: () => cancelButton.value,
  returnFocus: () => props.returnFocus ?? null,
})

function cancel() {
  closeDialog(true)
  emit('cancel')
}

function confirm() {
  closeDialog(true)
  emit('confirm', { paneId: props.paneId, confirmed: true })
}
</script>
