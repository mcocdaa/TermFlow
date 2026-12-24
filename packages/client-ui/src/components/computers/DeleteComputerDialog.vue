<template>
  <dialog
    ref="dialogEl"
    class="native-modal dialog-panel delete-computer-dialog"
    role="alertdialog"
    aria-labelledby="delete-computer-title"
    aria-describedby="delete-computer-description"
    @cancel.prevent="onCancel"
    @close="onClose"
    @click="onBackdropClick"
  >
    <div class="dialog-surface">
      <h2 id="delete-computer-title">{{ t('computers.deleteDialog.title') }}</h2>
      <div id="delete-computer-description">
        <p>{{ t('computers.deleteDialog.desc1') }}<strong>{{ computer.display_name }}</strong>{{ locale === 'en' ? '.' : '。' }}</p>
        <p>{{ t('computers.deleteDialog.desc2') }}</p>
      </div>
      <p v-if="error" class="form-error" role="alert">{{ error }}</p>
      <p v-if="cleanupJobId" role="status">{{ t('dashboard.deleteDialog.cleanupPending', { jobId: cleanupJobId.slice(0, 64) }) }}</p>
      <div class="dialog-actions">
        <button
          ref="cancelButton"
          data-action="cancel-delete-computer"
          class="text-button"
          type="button"
          :disabled="pending"
          @click="cancel"
        >{{ t('common.cancel') }}</button>
        <button
          data-action="confirm-delete-computer"
          class="danger-button"
          type="button"
          :disabled="pending || Boolean(cleanupJobId)"
          @click="$emit('confirm', computer.installation_id)"
        >{{ pending ? t('dashboard.deleteDialog.deleting') : t('computers.deleteDialog.confirm') }}</button>
      </div>
    </div>
  </dialog>
</template>

<script setup lang="ts">
import { ref } from 'vue'
import { useModalDialog } from '../../composables/useModalDialog'
import { useI18n } from '../../i18n'
import type { ComputerSummary } from '../../types'
const { t, locale } = useI18n()

const props = defineProps<{ computer: ComputerSummary; pending: boolean; error: string; cleanupJobId?: string }>()
const emit = defineEmits<{ confirm: [installationId: string]; cancel: [] }>()
const dialogEl = ref<HTMLDialogElement | null>(null)
const cancelButton = ref<HTMLButtonElement | null>(null)

const { closeDialog, onCancel, onClose, onBackdropClick } = useModalDialog({
  dialogRef: dialogEl,
  open: () => true,
  onDismiss: cancel,
  initialFocus: () => cancelButton.value,
  backdropDismiss: () => !props.pending,
})

function cancel() {
  if (props.pending) return
  closeDialog(true)
  emit('cancel')
}
</script>
