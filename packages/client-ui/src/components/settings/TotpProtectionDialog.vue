<template>
  <dialog
    v-if="open"
    ref="dialogEl"
    class="native-modal dialog-panel protection-dialog"
    aria-labelledby="protection-dialog-title"
    @cancel.prevent="onCancel"
    @close="onClose"
    @click="onBackdropClick"
  >
    <div class="dialog-surface">
      <header>
        <div>
          <p class="eyebrow">{{ t('settings.totp.securityCheckEyebrow') }}</p>
          <h2 id="protection-dialog-title">{{ targetEnabled ? t('settings.totp.protectionLabel') : t('settings.totp.disableTitle') }}</h2>
        </div>
        <HoverTooltip :text="t('common.close')">
          <template #default="{ triggerProps }">
            <button
              v-bind="triggerProps"
              data-action="close-protection-dialog"
              class="icon-button icon-only"
              type="button"
              :aria-label="t('common.close')"
              @click="close"
            ><X :size="18" aria-hidden="true" /></button>
          </template>
        </HoverTooltip>
      </header>
      <form class="security-form" @submit.prevent="submit">
        <label for="protection-admin-token">{{ t('settings.totp.adminToken') }}</label>
        <input id="protection-admin-token" ref="adminInput" v-model="adminToken" name="admin-token" type="password" autocomplete="off" required />
        <label for="protection-totp-code">{{ t('settings.totp.code') }}</label>
        <input id="protection-totp-code" v-model="code" name="totp-code" inputmode="numeric" autocomplete="one-time-code" pattern="[0-9]{6}" maxlength="6" required />
        <p v-if="message" class="form-error" role="alert">{{ message }}</p>
        <div class="dialog-actions">
          <button class="secondary-button" type="button" :disabled="busy" @click="close">{{ t('common.cancel') }}</button>
          <button class="primary-button" type="submit" :disabled="busy">{{ busy ? t('settings.totp.verifying') : t('common.confirm') }}</button>
        </div>
      </form>
    </div>
  </dialog>
</template>

<script setup lang="ts">
import type { TotpStatusResponse } from '@termflow/client-contracts'
import { X } from '@lucide/vue'
import { computed, ref, watch } from 'vue'
import { useModalDialog } from '../../composables/useModalDialog'
import { useI18n } from '../../i18n'
import { useClientRuntime } from '../../runtime'
import HoverTooltip from '../common/HoverTooltip.vue'

const { t, locale } = useI18n()
const props = defineProps<{
  open: boolean
  targetEnabled: boolean
  returnFocus?: HTMLElement | null
}>()
const emit = defineEmits<{ close: []; confirmed: [TotpStatusResponse] }>()
const runtime = useClientRuntime()
const adminToken = ref('')
const code = ref('')
const errorKey = ref('')
const message = computed(() => {
  void locale.value
  return errorKey.value ? t(errorKey.value) : ''
})
const busy = ref(false)
const dialogEl = ref<HTMLDialogElement | null>(null)
const adminInput = ref<HTMLInputElement | null>(null)

function clearSecrets() {
  adminToken.value = ''
  code.value = ''
  errorKey.value = ''
}

const { closeDialog, onCancel, onClose, onBackdropClick } = useModalDialog({
  dialogRef: dialogEl,
  open: () => props.open,
  onDismiss: close,
  initialFocus: () => adminInput.value,
  returnFocus: () => props.returnFocus ?? null,
})

function close() {
  clearSecrets()
  closeDialog(true)
  emit('close')
}

async function submit() {
  if (busy.value) return
  busy.value = true
  errorKey.value = ''
  try {
    const credentials = { adminToken: adminToken.value, totpCode: code.value }
    const status = props.targetEnabled
      ? await runtime.api.security.enableTotpProtection(credentials)
      : await runtime.api.security.disableTotpProtection(credentials)
    clearSecrets()
    closeDialog(true)
    emit('confirmed', status)
    emit('close')
  } catch {
    errorKey.value = 'settings.totp.verifyFailed'
  } finally {
    busy.value = false
  }
}

watch(() => props.open, (open) => {
  if (!open) clearSecrets()
})
</script>
