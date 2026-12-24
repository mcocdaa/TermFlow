<template>
  <dialog
    ref="dialogEl"
    class="native-modal dialog-panel delete-term-dialog"
    role="alertdialog"
    aria-labelledby="delete-term-title"
    aria-describedby="delete-term-description"
    @cancel.prevent="onCancel"
    @close="onClose"
    @click="onBackdropClick"
  >
    <div class="dialog-surface">
      <h2 id="delete-term-title">{{ t('dashboard.deleteDialog.title') }}</h2>
      <div id="delete-term-description">
        <p>{{ t('dashboard.deleteDialog.desc1') }}<strong>{{ term.name }}</strong>{{ locale === 'en' ? ` (${term.instance_id}).` : `（${term.instance_id}）。` }}</p>
        <p>{{ t('dashboard.deleteDialog.desc2') }}</p>
        <p>{{ t('dashboard.deleteDialog.desc3') }}</p>
        <code class="delete-term-activation">termflow activate {{ term.instance_id }}</code>
      </div>
      <p v-if="error" class="form-error" role="alert">{{ error }}</p>
      <p v-if="cleanupJobId" role="status">{{ t('dashboard.deleteDialog.cleanupPending', { jobId: cleanupJobId.slice(0, 64) }) }}</p>
      <div class="dialog-actions">
        <button
          ref="cancelButton"
          data-action="cancel-delete-term"
          class="text-button"
          type="button"
          :disabled="pending"
          @click="cancel"
        >{{ t('common.cancel') }}</button>
        <button
          data-action="confirm-delete-term"
          class="danger-button"
          type="button"
          :disabled="pending || Boolean(cleanupJobId)"
          @click="$emit('confirm', term.instance_id)"
        >{{ pending ? t('dashboard.deleteDialog.deleting') : t('dashboard.deleteDialog.confirm') }}</button>
      </div>
    </div>
  </dialog>
</template>

<script setup lang="ts">
import { ref } from 'vue'
import { useModalDialog } from '../../composables/useModalDialog'
import { useI18n } from '../../i18n'
import type { TermSummary } from '../../types'
const { t, locale } = useI18n()

const props = defineProps<{ term: TermSummary; pending: boolean; error: string; cleanupJobId?: string }>()
const emit = defineEmits<{ confirm: [instanceId: string]; cancel: [] }>()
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
