<template>
  <dialog
    ref="dialogEl"
    data-action="device-approval-dialog"
    class="native-modal dialog-panel device-approval-dialog"
    aria-labelledby="device-approval-title"
    @cancel.prevent="onCancel"
    @close="onClose"
  >
    <div class="dialog-surface">
      <header>
        <div>
          <p class="eyebrow">{{ t('settings.deviceApproval.eyebrow') }}</p>
          <h2 id="device-approval-title">{{ t('settings.clients.authorizeNew') }}</h2>
        </div>
        <HoverTooltip :text="t('common.close')">
          <template #default="{ triggerProps }">
            <button
              v-bind="triggerProps"
              class="icon-button icon-only"
              type="button"
              :aria-label="t('common.close')"
              @click="requestClose"
            ><X :size="18" aria-hidden="true" /></button>
          </template>
        </HoverTooltip>
      </header>
      <form v-if="preview === null" data-action="lookup-device-approval" class="security-form" @submit.prevent="lookup()">
        <label for="device-approval-code">{{ t('settings.deviceApproval.codeLabel') }}</label>
        <input id="device-approval-code" ref="codeInput" v-model="userCode" inputmode="text" autocomplete="off" placeholder="ABCD-EFGH" required />
        <p v-if="error" role="alert" class="form-error">{{ error }}</p>
        <button class="primary-button" type="submit" :disabled="busy">{{ busy ? t('settings.deviceApproval.lookingUp') : t('common.continue') }}</button>
      </form>
      <template v-else>
        <dl class="consent-details device-approval-details">
          <div><dt>{{ t('settings.deviceApproval.client') }}</dt><dd>{{ preview.client_name }}</dd></div>
          <div><dt>{{ t('settings.deviceApproval.platform') }}</dt><dd>{{ preview.platform }}{{ preview.client_version ? ` · ${preview.client_version}` : '' }}</dd></div>
          <div><dt>{{ t('settings.deviceApproval.scopes') }}</dt><dd>{{ preview.scopes.join(' · ') }}</dd></div>
          <div><dt>{{ t('settings.deviceApproval.expiresAt') }}</dt><dd>{{ formatExpiry(preview.expires_at) }}</dd></div>
        </dl>
        <form class="security-form" @submit.prevent="approve('allow')">
          <template v-if="preview.totp_required"><label for="device-approval-totp">{{ t('settings.totp.code') }}</label><input id="device-approval-totp" v-model="totpCode" inputmode="numeric" autocomplete="one-time-code" pattern="[0-9]{6}" maxlength="6" required /></template>
          <p v-if="error" role="alert" class="form-error">{{ error }}</p>
          <div class="dialog-actions"><button class="secondary-button" type="button" :disabled="busy" @click="approve('deny')">{{ t('settings.deviceApproval.deny') }}</button><button data-action="approve-device" class="primary-button" type="submit" :disabled="busy">{{ t('settings.deviceApproval.allow') }}</button></div>
        </form>
      </template>
    </div>
  </dialog>
</template>

<script setup lang="ts">
import { X } from '@lucide/vue'
import { ref } from 'vue'
import { useBottomToast } from '../../composables/useBottomToast'
import { useDeviceAuthorizationApproval } from '../../composables/useDeviceAuthorizationApproval'
import { useModalDialog } from '../../composables/useModalDialog'
import { useI18n } from '../../i18n'
import { useClientRuntime } from '../../runtime'
import HoverTooltip from '../common/HoverTooltip.vue'

const { t } = useI18n()
const emit = defineEmits<{ approved: []; closed: [] }>()
const runtime = useClientRuntime()
const toast = useBottomToast()
const dialogEl = ref<HTMLDialogElement | null>(null)
const codeInput = ref<HTMLInputElement | null>(null)
const { preview, userCode, totpCode, busy, error, success, lookup, decide } = useDeviceAuthorizationApproval(runtime.api.oauth)

const { closeDialog, onCancel, onClose } = useModalDialog({
  dialogRef: dialogEl,
  open: () => true,
  onDismiss: requestClose,
  initialFocus: () => codeInput.value,
  backdropDismiss: () => false,
})

function requestClose() {
  closeDialog(true)
  emit('closed')
}

function formatExpiry(value: string) { const date = new Date(value); return Number.isNaN(date.getTime()) ? value : date.toLocaleString() }
async function approve(decision: 'allow' | 'deny') {
  await decide(decision)
  if (success.value === 'approved') {
    toast.show({ text: t('settings.deviceApproval.approvedToast'), tone: 'success' })
    closeDialog(true)
    emit('approved')
  } else if (success.value === 'denied') {
    requestClose()
  }
}
</script>
